"""Bounded family-specific IOL reference collector for RC6.

Read-only only.  Complements PPI metadata without execution/account tools.
Persists evidence with provenance; missing terms remain missing.
"""
from __future__ import annotations
import json, os, sqlite3, math, re, time
from contextlib import closing
from decimal import Decimal, DecimalException
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from bs_instrument_contracts import CASH_CURRENCIES
from rc6_iol_debt_nominals import (
    ADAPTIVE_FLOW_SOURCE, ADAPTIVE_METADATA, LEGACY_FLOW_SOURCE, LEGACY_METADATA,
    investment_evidence, number as _debt_number, read_simulation, returned_nominals,
    single_payment_reference,
)
from iol_rest_readonly_rc6 import SOURCE as REST_SOURCE, SYMBOL as REST_SYMBOL
from rc6_multisource_discovery import (
    FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256, canonical_family, canonical_market,
    canonical_settlement, dated_family_source_record,
)
from rc6_ppi_option_contract_policy import BYMA_OPTION_REFERENCE_LOTS, OPTION_DESCRIPTION

SCHEMA="rc6-iol-family-reference-v1"
DEFAULT_ROOT=Path(os.getenv("POROTA_IOL_SHADOW_ROOT","/opt/porota-trading/data/market"))
DEFAULT_DB=os.getenv("POROTA_IOL_OPERATIONAL_DB","/opt/porota-trading/data/paper_v17/observer_v17.db")
MAX_OPTION_UNDERLYINGS=4
MAX_OPTION_SERIES_INFO=1
_RETRYABLE_HTTP=frozenset({408,425,429})
_AUTH_HTTP=frozenset({401,403})
_AUTH_BOOTSTRAP_ERRORS=frozenset({
    "IOL_MCP_OAUTH_STORE_UNAVAILABLE", "IOL_MCP_OAUTH_NOT_READY",
    "IOL_MCP_OAUTH_REFRESH_UNAVAILABLE", "IOL_MCP_OAUTH_STORE_WRITE_FAILED",
})
_FUND_SOURCE_HOLDS = frozenset({
    "IOL_GATEWAY_MARKET_WINDOW_CLOSED", "IOL_GATEWAY_LATE_REFERENCE_SCOPE_DENIED",
    "IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_SCHEDULER_HOLD", "IOL_GATEWAY_READ_DEADLINE",
    "IOL_GATEWAY_OWNER_CHANGED", "IOL_GATEWAY_UNREGISTERED_CLIENT", "IOL_REST_AUTH_ON_HOLD",
    "IOL_REFERENCE_SOURCE_CIRCUIT_OPEN",
})


class IOLReferenceCircuitOpen(RuntimeError):
    """One source-cycle has exhausted provider authorization or retry budget."""


def _http_status(exc: Exception) -> int | None:
    value=getattr(exc,"status_code",None)
    return value if type(value) is int and 100<=value<=599 else None


def _auth_failure(exc: Exception) -> bool:
    status=_http_status(exc)
    code=str(exc).split(":",1)[0]
    return (status in _AUTH_HTTP or code in _AUTH_BOOTSTRAP_ERRORS or
            code=="IOL_MCP_OAUTH_REFRESH_FAILED" and status==400)


def _transient(exc: Exception) -> bool:
    status=_http_status(exc)
    return (status in _RETRYABLE_HTTP or status is not None and 500<=status<=599 or
            str(exc)=="IOL_MCP_TRANSPORT_UNAVAILABLE" or
            getattr(exc,"failure_class",None)=="TRANSPORT" or isinstance(exc,TimeoutError))


def _retry_delay(exc: Exception) -> float | None:
    """Do not sleep through a provider-directed long Retry-After in a 1m job."""
    after=getattr(exc,"retry_after",None)
    if after is not None:
        if type(after) not in (int,float) or not math.isfinite(after) or after>2:
            return None
        return max(.5,float(after))
    return 1.0 if _http_status(exc)==429 else .5


class _CycleReadClient:
    """Share an auth/rate-limit circuit across all fields of this one cache cycle."""

    def __init__(self,client):
        self._client=client
        self._blocked=False
        self.repo_observation = None

    def trip(self):
        self._blocked=True

    def call(self,name,arguments):
        repo = name == "get_caucion_rates"
        if repo:
            self.repo_observation = None
        if self._blocked:
            raise IOLReferenceCircuitOpen("IOL_REFERENCE_SOURCE_CIRCUIT_OPEN")
        prior = getattr(self._client, "repo_observation", None) if repo else None
        try:
            return self._client.call(name,arguments)
        except Exception as exc:
            if _auth_failure(exc):
                self.trip()
            raise
        finally:
            # The gateway replaces this evidence for each request, even on
            # partial failure. Never re-date it when the circuit is open.
            if repo:
                current = getattr(self._client, "repo_observation", None)
                if current is not prior:
                    self.repo_observation = current


def _brief_call(client, name, arguments):
    """At most one short retry for transient reads, never for OAuth 400/401/403."""
    try:
        return client.call(name, arguments)
    except Exception as exc:
        if not _transient(exc):
            raise
        delay=_retry_delay(exc)
        if delay is None:
            if isinstance(client,_CycleReadClient):
                client.trip()
            raise
        time.sleep(delay)
        try:
            return client.call(name,arguments)
        except Exception as repeated:
            if _transient(repeated) and isinstance(client,_CycleReadClient):
                client.trip()
            raise


def _response_rows(payload):
    """Normalize MCP/tool envelopes without interpreting absence as zero."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("result", "structuredContent", "items", "rates", "funds", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        if isinstance(value, dict):
            nested = _response_rows(value)
            if nested:
                return nested
    content = payload.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    nested = _response_rows(json.loads(item["text"]))
                except (ValueError, TypeError):
                    nested = []
                if nested:
                    return nested
    return []


def _lkg_section_state(prior, section, has_value, now):
    if not has_value:
        return "SOURCE_UNAVAILABLE_NO_LKG"
    seen = (prior.get("section_observed_at") or {}).get(section)
    try:
        age = (now-datetime.fromisoformat(str(seen).replace("Z","+00:00"))).total_seconds()
    except (TypeError, ValueError):
        age = None
    return "LKG_FRESH_SOURCE_UNAVAILABLE" if age is not None and 0 <= age <= 86400 else "LKG_STALE_SOURCE_UNAVAILABLE"

def _atomic(path:Path,value:dict):
    path.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile("w",encoding="utf-8",dir=path.parent,prefix=".iol-family-",suffix=".tmp",delete=False) as h:
        json.dump(value,h,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        h.write("\n");h.flush();os.fsync(h.fileno());tmp=Path(h.name)
    os.chmod(tmp,0o644);os.replace(tmp,path)

def _load(path:Path):
    try:
        x=json.loads(path.read_text(encoding="utf-8"));return x if isinstance(x,dict) else {}
    except (OSError,ValueError,json.JSONDecodeError):return {}

def _catalog(db:str):
    try:
        c=sqlite3.connect(f"file:{db}?mode=ro",uri=True,timeout=5);c.row_factory=sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        columns={str(r[1]) for r in c.execute("PRAGMA table_info(financial_instrument_catalog)")}
        description="description" if "description" in columns else "'' AS description"
        rows=[dict(r) for r in c.execute(f"""SELECT ticker,instrument_type,market,currency,settlement,status,{description}
          FROM financial_instrument_catalog
          WHERE upper(COALESCE(status,'')) IN ('AVAILABLE','STALE','OBSERVED_SHADOW')
             OR (upper(instrument_type)='OPCIONES' AND upper(status)='PAUSED_EXPLICIT')
          ORDER BY instrument_type,ticker""")]
        c.close();return rows
    except sqlite3.Error:return []


def _fund_catalog(db):
    """Read only the BYMA candidates the native fund adapter can consume.

    Resolve the distinct stored labels with the same family mapper as the
    mixed collector. No need for descriptions, option chains or metadata.
    """
    try:
        with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
            c.execute("PRAGMA query_only=ON")
            c.execute("BEGIN")
            families = [row[0] for row in c.execute(
                "SELECT DISTINCT instrument_type FROM financial_instrument_catalog WHERE market='BYMA'")
                if canonical_family(row[0]) == "FCI"]
            if not families:
                return []
            c.row_factory = sqlite3.Row
            slots = ",".join("?" for _ in families)
            return [dict(row) for row in c.execute(f"""SELECT ticker,instrument_type,market,currency,settlement
                FROM financial_instrument_catalog WHERE instrument_type IN ({slots}) AND market='BYMA'
                  AND currency IN ('ARS','USD') AND upper(status) IN ('AVAILABLE','STALE','OBSERVED_SHADOW')""",
                families)]
    except (OSError, sqlite3.Error):
        return []


def _rotate(values:list[str], state:dict, key:str):
    vals=sorted(set(values))
    if not vals:return None
    idx=int(state.get(key,0))%len(vals)
    state[key]=(idx+1)%len(vals)
    return vals[idx]

def _iol_shadow(root:Path):
    p=_load(root/"iol_shadow_latest.json")
    return {str(r.get("symbol") or "").upper():r for r in p.get("symbols",[]) if isinstance(r,dict)}


def _prior_fund_seeds(at):
    """Only names/currencies to query. The dated inventory cannot refresh a fund."""
    try:
        receipt = dated_family_source_record(FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256)
        if datetime.fromisoformat(receipt["source_collection_through_utc"].replace("Z", "+00:00")) > at:
            return []
        return [{"asset": row["asset"], "currency": row["currency"], "market": "BCBA"}
                for row in receipt["families"]["FCI"]["iol_catalog"]]
    except (OSError, TypeError, ValueError, KeyError):
        return []


def _fund_asset_candidate(catalog, inventory, state, *, due=None):
    """Broker discovery may precede exact identity in the local PAPER catalogue."""
    from rc6_iol_market_data import TERMS

    broker, local = {}, {}
    for row in inventory:
        if (isinstance(row, dict) and isinstance(row.get("asset"), str) and REST_SYMBOL.fullmatch(row["asset"])
                and row.get("market") in (None, "BCBA")
                and row.get("currency") in {"ARS", "USD", "USD_MEP", "USD_CCL"}):
            broker.setdefault(row["asset"], set()).add((row["currency"], None))
    for row in catalog:
        if canonical_family(row.get("instrument_type")) != "FCI" or row.get("market") != "BYMA":
            continue
        if (isinstance(row.get("ticker"), str) and REST_SYMBOL.fullmatch(row["ticker"]) and row["ticker"] not in broker
                and row.get("currency") in {"ARS", "USD"}):
            local.setdefault(row["ticker"], set()).add((row["currency"], TERMS.get(row.get("settlement"))))
    pools = [(key, rows) for key, rows in (("broker", broker), ("catalog", local)) if rows]
    if not pools:
        return None, set()
    source_index = int(state.get("fund_source_index", 0)) % len(pools)
    for source_offset in range(len(pools)):
        index = (source_index + source_offset) % len(pools)
        key, candidates = pools[index]
        symbols = sorted(candidates)
        cursor_key = "fund_asset_index_" + key
        cursor = int(state.get(cursor_key, 0)) % len(symbols)
        for offset in range(len(symbols)):
            position = (cursor + offset) % len(symbols)
            symbol = symbols[position]
            if due is not None and not due(symbol, candidates[symbol]):
                continue
            state["fund_source_index"] = (index + 1) % len(pools)
            state[cursor_key] = (position + 1) % len(symbols)
            return symbol, candidates[symbol]
    return None, set()


def _fund_asset_reference(client, symbol, variants, now):
    from rc6_cafci_fci_reference import fund_class_observation

    asset = _brief_call(client, "get_fci_asset_info", {"symbol": symbol, "market": "BCBA"})
    currency, term = asset.get("currency"), asset.get("term")
    if (asset.get("symbol") != symbol or asset.get("market") != "BCBA"
            or canonical_family(asset.get("type")) != "FCI" or currency not in {c for c, _ in variants}):
        raise ValueError("IOL_FUND_ASSET_IDENTITY_MISMATCH")
    captured_at = (now or datetime.now(timezone.utc)).isoformat()
    description = asset.get("description") if isinstance(asset.get("description"), str) else ""
    reference = {"asset": symbol, "market": "BCBA", "currency": asset["currency"],
                 "term": term, "description": description,
                 "transport": REST_SOURCE, "observed_at": captured_at,
                 "provider_trading_info": asset.get("provider_trading_info") or {}}
    match = fund_class_observation(symbol, currency, captured_at, broker_description=description)
    if match:
        reference["observed_class_candidate"] = match
    return reference


def _prior_exact_close_rejection(read):
    from rc6_fund_nav_history import EXACT_NAV_WINDOW_POLICY, NAV_CLOCK_REJECTED

    diagnostic = read.get("normalization_diagnostic")
    proof = read.get("nav_close_rejection")
    if (read.get("stage") == "DAILY_BARS" and read.get("state") == "READ_FAILED"
            and read.get("reason") == NAV_CLOCK_REJECTED and isinstance(proof, dict)
            and read.get("requested_valuation_date") == proof.get("valuation_date")
            and "bar_sha256" not in proof):
        # The preceding release did not compare repeated dated reads. Give
        # that observation one ordinary collector turn under the new policy.
        return True
    return (read.get("stage") == "DAILY_BARS" and read.get("state") == "READ_FAILED"
            and bool(read.get("requested_valuation_date")) and isinstance(diagnostic, dict)
            and diagnostic.get("specific_validation_reason") == "FCI_DAILY_NAV_PROVENANCE_INVALID"
            and read.get("nav_window_policy") != EXACT_NAV_WINDOW_POLICY)


def _fund_retry_not_before(read, at):
    from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION

    if not isinstance(read, dict) or read.get("state") not in {"SYMBOL_NOT_FOUND", "HISTORY_NOT_FOUND", "READ_FAILED"}:
        return at
    last = datetime.fromisoformat(read["attempted_at"])
    if last > at:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_REWIND")
    if read.get("reason") in {"IOL_GATEWAY_MARKET_WINDOW_CLOSED", "IOL_GATEWAY_LATE_REFERENCE_SCOPE_DENIED",
                              "IOL_GATEWAY_RATE_HOLD", "IOL_REST_AUTH_ON_HOLD"}:
        return at  # Reevaluate the unchanged gateway window/reservation at the next tick.
    if read["state"] in {"SYMBOL_NOT_FOUND", "HISTORY_NOT_FOUND"}:
        zone = ZoneInfo("America/Argentina/Buenos_Aires")
        return datetime.combine(last.astimezone(zone).date() + timedelta(days=1), datetime.min.time(), zone)
    if (_prior_exact_close_rejection(read) or
            (read.get("stage") == "DAILY_BARS" and read.get("reason") in _FUND_NORMALIZATION_FAILURES
             and read.get("normalization_policy") != DAILY_BAR_POLICY_VERSION)):
        # A previous parser's rejection is not a new parser's negative source
        # observation. Retry once through the same owner/quota; any new failure
        # is stamped below and keeps the existing one-hour suppression.
        return at
    return last + timedelta(hours=1)


def _fund_retry_pending(read, at):
    return _fund_retry_not_before(read, at) > at


def _fund_asset_reference_valid(asset, symbol, variants, at):
    if (not isinstance(asset, dict) or (asset.get("asset"), asset.get("market"), asset.get("transport")) !=
            (symbol, "BCBA", REST_SOURCE) or asset.get("currency") not in {c for c, _ in variants}
            or not isinstance(asset.get("description"), str)):
        return False
    try:
        observed = datetime.fromisoformat(asset["observed_at"].replace("Z", "+00:00"))
        return observed.tzinfo is not None and observed <= at
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _fund_read_reference_due(read, history):
    if not isinstance(history, dict) or not isinstance(read, dict):
        return True
    if (read.get("symbol"), read.get("market")) != (history.get("symbol"), "BCBA"):
        return True
    if read.get("state") == "DEFERRED":
        return (read.get("scope") != "SHARED_SOURCE" or read.get("retry_policy") != "NEXT_NORMAL_COLLECTOR_TICK"
                or read.get("currency", history.get("currency")) != history.get("currency"))
    return ((read.get("currency"), read.get("state"), read.get("response_sha256"), read.get("attempted_at")) !=
            (history.get("currency"), history.get("last_read_state"), history.get("last_response_sha256"),
             history.get("last_read_at")))


def _fund_due(prior, symbol, variants, at):
    """A bad row affects only its native symbol; a recent failed read stays bounded."""
    from rc6_fund_nav_history import daily_read_due

    reads = prior.get("fci_nav_reads")
    read = reads.get(symbol) if isinstance(reads, dict) else None
    try:
        if _fund_retry_pending(read, at):
            return False
    except (AttributeError, KeyError, TypeError, ValueError):
        pass  # An invalid receipt cannot keep an otherwise due symbol permanently suppressed.
    assets = prior.get("fci_asset_references")
    asset = assets.get(symbol) if isinstance(assets, dict) else None
    if not _fund_asset_reference_valid(asset, symbol, variants, at):
        return True
    histories = prior.get("fci_nav_histories")
    history = histories.get(symbol) if isinstance(histories, dict) else None
    try:
        from rc6_fund_nav_history import same_fund_description
        if history and not same_fund_description(asset["description"], history.get("broker_description")):
            return True
        return daily_read_due(history, at) or _fund_read_reference_due(read, history)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
        return True


class _FundLedgerUnavailable(Exception):
    """The collector cannot tell which symbols require exact-date confirmation."""


_LEDGER_HOLD = "FCI_OBLIGATION_LEDGER_UNAVAILABLE"


def _fund_valuation_obligation(db_path, prior, at, *, reserved=None, waiting=None, pending_only=False):
    """Prefer the missing official mark of an open native PAPER obligation."""
    from bs_instrument_contracts import aware_datetime
    from rc6_fund_nav_history import (exact_nav_conflict_receipt, observed_history, required_valuation_date,
                                      valuation_complete)
    from rc6_fund_paper_runtime import NATIVE_SCHEMA

    zone = ZoneInfo("America/Argentina/Buenos_Aires")
    try:
        path = Path(db_path).resolve()
        # Standalone discovery can start from a reference inventory or a
        # catalogue without PAPER tables. Never infer that from a failed query.
        standalone = not pending_only and path != Path(DEFAULT_DB).resolve()
        if standalone:
            try:
                path.stat()
            except FileNotFoundError:
                return None
        uri = path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as connection:
            connection.execute("PRAGMA query_only=ON")
            if standalone:
                tables = {name for (name,) in connection.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND "
                    "name IN ('financial_instrument_catalog','observer_state',"
                    "'paper_family_lifecycle','paper_family_lifecycle_events')")}
                if tables == {"financial_instrument_catalog"}:
                    return None
            rows = connection.execute("""SELECT l.instrument, e.occurred_at, l.state, l.updated_at
                FROM paper_family_lifecycle l
                JOIN paper_family_lifecycle_events opening ON opening.lifecycle_id=l.lifecycle_id
                    AND opening.family='FCI' AND opening.to_state='SUBSCRIBE_REQUESTED'
                JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id AND e.family='FCI'
                    AND e.to_state=CASE WHEN l.state='REDEEM_REQUESTED'
                        THEN 'REDEEM_REQUESTED' ELSE 'SUBSCRIBE_REQUESTED' END
                WHERE l.family='FCI' AND l.currency='ARS'
                    AND l.state IN ('SUBSCRIBE_REQUESTED','PENDING','REDEEM_REQUESTED','SETTLED','NAV_MARKED')
                    AND CASE WHEN json_valid(opening.detail_json)
                        THEN json_extract(opening.detail_json,'$.fci_entry_v1.schema') = ?
                            AND json_extract(opening.detail_json,'$.fci_entry_v1.symbol') = l.instrument
                            AND json_extract(opening.detail_json,'$.fci_entry_v1.currency') = l.currency
                            AND json_extract(opening.detail_json,'$.fci_entry_v1.market') = 'BCBA' END
                ORDER BY l.state IN ('SETTLED','NAV_MARKED'), e.occurred_at, l.lifecycle_id
                LIMIT 65""", (NATIVE_SCHEMA,)).fetchall()
            if len(rows) > 64:
                raise _FundLedgerUnavailable  # A partial reservation set is unsafe.
    except (OSError, sqlite3.Error) as exc:
        raise _FundLedgerUnavailable from exc

    histories = prior.get("fci_nav_histories") or {}
    reads = prior.get("fci_nav_reads") or {}
    due = []
    for symbol, requested_at, state, updated_at in rows:
        held = state in {"SETTLED", "NAV_MARKED"}
        try:
            opened = aware_datetime(requested_at)
            requested = opened.astimezone(zone).date()
            if held:
                # Stage the latest completed session for the next review.
                # Only native_advancement can apply the mark or move cash.
                if not opened <= aware_datetime(updated_at) <= at:
                    continue
                today = at.astimezone(zone).date()
                completed = today if valuation_complete(today, at) else required_valuation_date(at)
                if completed < requested:
                    continue
                requested = completed
        except (KeyError, OSError, ValueError, TypeError):
            continue
        if not isinstance(symbol, str) or not REST_SYMBOL.fullmatch(symbol) or not valuation_complete(requested, at):
            continue
        day = requested.isoformat()
        history = histories.get(symbol) if isinstance(histories, dict) else None
        read = reads.get(symbol) if isinstance(reads, dict) else None
        if history:
            try:
                if (day in observed_history(history, symbol, "ARS", at)
                        and not exact_nav_conflict_receipt(read, symbol, "ARS", day, at)):
                    continue
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
        # The range collector becomes due at midnight even when a late empty
        # exact read is still cooling down. Keep this obligation in its own
        # lane so a single range read cannot bypass exact NAV confirmation.
        if reserved is not None:
            reserved.add(symbol)
        attempted = ""
        if isinstance(read, dict):
            try:
                retry = _fund_retry_not_before(read, at)
                if read.get("requested_valuation_date") == day:
                    last = aware_datetime(read["attempted_at"])
                    if last > at:
                        continue
                    if read.get("state") != "DEFERRED" and not _prior_exact_close_rejection(read):
                        retry = max(retry, last + timedelta(hours=1))
                    attempted = last.astimezone(timezone.utc).isoformat()
                if retry > at:
                    if waiting is not None:
                        waiting.append((retry, day, symbol))
                    continue
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
        due.append((held, attempted, day, symbol))
    if due:
        _, _, day, symbol = min(due)
        return symbol, day
    return None


def fund_daily_read_due(*, root:Path|str|None=None, db_path:str|None=None, now=None, pending_only=False):
    """Plan one existing collector turn locally, before constructing a gateway client."""
    from rc6_fund_nav_history import required_valuation_date

    at = now or datetime.now(timezone.utc)
    try:
        required = required_valuation_date(at).isoformat()
    except (KeyError, TypeError, ValueError, OSError):
        return {"due": False, "status": "BLOCKED", "reason": "FCI_VALUATION_CALENDAR_UNVERIFIED"}
    base = Path(root) if root is not None else DEFAULT_ROOT
    prior = _load(base / "iol_family_reference_latest.json")
    db = db_path or DEFAULT_DB
    reserved, waiting = set(), []
    try:
        obligation = _fund_valuation_obligation(db, prior, at, reserved=reserved, waiting=waiting,
                                                pending_only=pending_only)
    except _FundLedgerUnavailable:
        return {"due": False, "status": "BLOCKED", "reason": _LEDGER_HOLD}
    inventory = prior.get("fci") if isinstance(prior.get("fci"), list) else []
    if obligation:
        symbol, required = obligation
        reason = "FCI_PAPER_EXACT_VALUATION_DUE"
    elif not pending_only:
        seeds = inventory or _prior_fund_seeds(at)
        symbol, _ = _fund_asset_candidate(_fund_catalog(db), seeds, dict(prior.get("rotation") or {}),
            due=lambda symbol, variants: symbol not in reserved and _fund_due(prior, symbol, variants, at))
        reason = "FCI_NATIVE_IDENTITY_OR_VALUATION_DUE" if symbol else "FCI_NATIVE_VALUATION_RETAINED_OR_RETRY_PENDING"
    else:
        symbol, reason = None, "FCI_NO_DATED_OBLIGATION_DUE"
    retry = {}
    if not symbol and waiting:
        # A read on cooldown is still a dated obligation. Do not replace its
        # valuation date by yesterday's generic discovery floor.
        next_at, required, pending_symbol = min(waiting)
        reason = "FCI_PAPER_EXACT_VALUATION_RETRY_PENDING"
        retry = dict(pending_symbol=pending_symbol, retry_not_before=next_at.isoformat(),
                     waiting_obligations=len(waiting))
    return {"due": symbol is not None, "status": "DUE" if symbol else "NOT_DUE",
            "reason": reason, **retry,
            "symbol": symbol, "required_valuation_date": required, "maximum_symbols": 1,
            "maximum_market_calls": 3, "retry_interval_seconds": 3600}


def funds_reference_due(*, root:Path|str|None=None, db_path:str|None=None, now=None):
    """Boolean local-only plan used by the normal source-cycle entry point."""
    return fund_daily_read_due(root=root, db_path=db_path, now=now)["due"]


def _caucion_sweep_window(at):
    from di_caucion_cash_sweep_runtime_hf6 import configured_paper_schedule

    try:
        schedule = configured_paper_schedule(at)
    except ValueError:
        return False  # The sweep worker reports its invalid settings.
    return bool(schedule and schedule["sweep_start_at"] <= at < schedule["order_cutoff_at"])


def cash_reference_priority(*, root, db_path, now):
    """Keep an expiring book or an exact NAV obligation ahead of discovery."""
    if _caucion_sweep_window(now):
        return True
    prior = _load(Path(root) / "iol_family_reference_latest.json")
    try:
        return _fund_valuation_obligation(db_path, prior, now) is not None
    except _FundLedgerUnavailable:
        return False  # No priority over other families. collect() checks again.


def _collect_caucion_reference(client, collection, states, clocks, errors, *, currency, at, rest,
                                observations=None):
    key = "caucion:" + currency
    clock = at.isoformat()
    try:
        response = _brief_call(client, "get_caucion_rates", {"currency": currency, "caucion_type": "colocadora"})
        rows = _response_rows(response)
        if rows:
            collection[currency] = rows
            clocks[key] = clock
            states[key] = "REST_BOOK_REFERENCE_ONLY" if rest else "LIVE_FRESH"
            return not rest
        observation = response.get("observation") if isinstance(response, dict) else None
        if rest and observation in ("REST_NO_VERIFIED_REPO_TERMS", "REST_NO_REPO_BOOK"):
            states[key] = observation
            # A successful empty observation supersedes the previous book,
            # unlike a transport failure. Never re-date a previous offer.
            collection[currency] = []
            clocks.pop(key, None)  # The attempt clock lives in caucion_observations.
        else:
            errors.append("CAUCION_" + currency + ":EMPTY_UNEXPECTED")
            states[key] = "EMPTY_UNEXPECTED"
    except Exception as exc:
        errors.append("CAUCION_" + currency + ":" + type(exc).__name__)
        states[key] = _lkg_section_state({"section_observed_at": clocks}, key, bool(collection.get(currency)), at)
    finally:
        if rest and observations is not None:
            receipt = getattr(client, "repo_observation", None)
            details = receipt if isinstance(receipt, dict) and receipt.get("currency") == currency else {}
            observations[currency] = {"currency": currency, "side": "COLOCADORA",
                                      "cycle_at": clock, "status": states.get(key),
                                      "terms": details.get("terms", []), "entry_authority": False}
            cause = details.get("failure")
            if isinstance(cause, str) and re.fullmatch("(TERMS|BOOK)_(AUTH|RATE_LIMIT|SERVER|UNVERIFIED)", cause):
                observations[currency]["failure"] = cause
    return False


def _shadow_debt_case_need(db, at):
    """Read the same live debt obligation keys as the downstream SHADOW owner.

    Only a bound, current journal with zero unresolved cases proves that a
    direct SHADOW book is unnecessary. Unknown/missing evidence preserves the
    previous acquisition. The OPEN worker may finish existing cases, but
    cannot seed new ones; there is no need to inspect historical payloads.
    """
    from co_market_sessions_hf6 import byma_paper_spot_open
    from cg_paper_workspace import artifact_root, checked_path
    from rc6_paper_selection_contract import ledger_source_identity
    from rc6_shadow_runtime.family_execution import JOURNAL

    if not byma_paper_spot_open(at):
        return "OUTSIDE_OPEN"
    try:
        dataset = ledger_source_identity(db)
        path = checked_path(artifact_root(db) / "dynamic-shadow" / JOURNAL)
        before = path.stat()
        deadline = time.monotonic() + .1
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            connection.execute("BEGIN")
            fields = [(r[1], r[2], r[3], r[5]) for r in connection.execute("PRAGMA table_info(family_cases)")]
            if fields != [(name, "TEXT", 1, i) for i, name in enumerate(
                    ("dataset", "family", "instrument", "currency", "reference", "state"), 1)
                    ] + [("payload", "TEXT", 1, 0)]:
                return "JOURNAL_UNVERIFIED"
            # Absence of the current dataset cannot prove that the journal is
            # bound to this release's ledger (also protects replaced journals).
            if not connection.execute("SELECT 1 FROM family_cases WHERE dataset=? LIMIT 1",
                                      (dataset,)).fetchone():
                return "JOURNAL_UNVERIFIED"
            outstanding = connection.execute("""
                SELECT 1 FROM family_cases AS o
                WHERE o.dataset=? AND o.state='OPEN' AND o.family IN ('BONOS','LETRAS','OBLIGACIONES')
                  AND NOT EXISTS (SELECT 1 FROM family_cases AS c
                    WHERE (c.dataset,c.family,c.instrument,c.currency,c.reference,c.state)=
                      (o.dataset,o.family,o.instrument,o.currency,o.reference,'CLOSED'))
                LIMIT 1""", (dataset,)).fetchone()
        after = checked_path(path).stat()
        if ((before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
                or time.monotonic() >= deadline or ledger_source_identity(db) != dataset):
            return "JOURNAL_UNVERIFIED"
        return "LEGACY_CASES_EXIST" if outstanding else "NO_EXISTING_CASES"
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return "JOURNAL_UNVERIFIED"


def _collect_debt_references(client, rows, prior, state, now, errors, *, capture_book=True):
    from rc6_shadow_runtime.debt_execution import collect_debt_book

    try:
        return collect_debt_book(client, rows, prior, state, now, capture_book=capture_book)
    except (ValueError, RuntimeError, OSError, TypeError, KeyError) as exc:
        errors.append("FIXED_SHADOW_BOOK:" + type(exc).__name__)
        return dict(prior.get("fixed_income_shadow_books") or {})


_FUND_NORMALIZATION_FAILURES = frozenset({"IOL_FUND_DAILY_BARS_UNVERIFIED", "IOL_FUND_DAILY_BARS_IDENTITY_MISMATCH",
    "IOL_REST_HISTORICAL_IDENTITY_MISMATCH", "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED", "FCI_DAILY_NAV_PROVENANCE_INVALID"})


class _FundCloseRejected(ValueError):
    """Hold the first exact historical observation until independently reread."""
    def __init__(self, day, native, received, response_sha, bar_sha):
        from co_market_sessions_hf6 import byma_eod_publication_floor
        from rc6_fund_nav_history import NAV_CLOCK_REJECTED

        super().__init__(NAV_CLOCK_REJECTED)
        self.proof = {"valuation_date": day.isoformat(), "provider_bar_at": native.isoformat(),
                      "publication_floor": byma_eod_publication_floor(day).isoformat(),
                      "received_at": received.isoformat(), "response_sha256": response_sha, "bar_sha256": bar_sha}


def _fund_error_read(symbol, stage, exc, at, *, currency=None, variants=()):
    from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION, valid_normalization_diagnostic
    from rc6_fund_nav_history import EXACT_NAV_WINDOW_POLICY
    reason = str(exc) if re.fullmatch(r"[A-Z0-9_]{1,100}", str(exc)) else type(exc).__name__
    deferred = reason in _FUND_SOURCE_HOLDS or _transient(exc) or _auth_failure(exc)
    state = ("DEFERRED" if deferred else
             "SYMBOL_NOT_FOUND" if stage == "ASSET_INFO" and _http_status(exc) == 404 else
             "HISTORY_NOT_FOUND" if stage == "DAILY_BARS" and _http_status(exc) == 404 else "READ_FAILED")
    read = {"symbol": symbol, "market": "BCBA", "attempted_at": at.isoformat(),
            "state": state, "stage": stage, "reason": reason}
    if state == "READ_FAILED" and stage == "DAILY_BARS" and reason in _FUND_NORMALIZATION_FAILURES:
        read.update(normalization_policy=DAILY_BAR_POLICY_VERSION, nav_window_policy=EXACT_NAV_WINDOW_POLICY)
    diagnostic = getattr(exc, "normalization_diagnostic", None)
    if valid_normalization_diagnostic(diagnostic):
        read["normalization_diagnostic"] = diagnostic
    if isinstance(exc, _FundCloseRejected):
        read["nav_close_rejection"] = exc.proof
    requested_currencies = {c for c, _ in variants}
    if len(requested_currencies) == 1:
        read["requested_currency"] = requested_currencies.pop()
    if currency:
        read["currency"] = currency  # Only the exact native asset response attests this field.
    if deferred:
        read.update(scope="SHARED_SOURCE", retry_policy="NEXT_NORMAL_COLLECTOR_TICK")
    return read


def _fund_daily_reference(client, symbol, currency, history, valuation_date=None, *, paper_obligation=False,
                          prior_read=None):
    from bs_instrument_contracts import aware_datetime
    from rc6_fund_nav_history import (confirm_historical_nav, merge_history, nav_bar_digest,
                                      observed_history, valuation_complete)

    # The gateway binds this single GET to the preceding exact fund read.
    arguments = {"symbol": symbol, "market": "BCBA"}
    if valuation_date is not None:
        arguments["valuation_date"] = valuation_date
    fresh = client.call("get_fci_daily_closes", arguments)
    if (fresh.get("symbol"), fresh.get("market"), fresh.get("currency")) != (symbol, "BCBA", currency):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_CHANGED")
    if paper_obligation:
        day = date.fromisoformat(valuation_date)
        received = aware_datetime(fresh["last_read_at"])
        if (fresh.get("requested_from"), fresh.get("requested_to")) != (valuation_date, valuation_date):
            raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID")
        marks = observed_history(fresh, symbol, currency, received)
        if set(fresh["marks"]) - {valuation_date} or fresh.get("last_read_bar_count") != len(fresh["marks"]):
            raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID")
        if valuation_date in fresh["marks"]:
            mark = marks.get(valuation_date)
            if (not mark or mark["reference"] != f'{fresh["last_response_sha256"]}:{symbol}:{valuation_date}'
                    or aware_datetime(mark["known_at"]) != received):
                raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")
            native = aware_datetime(mark["provider_bar_at"])
            if not valuation_complete(day, native):
                # The EOD attempt floor does not dictate IOL's bar timestamp.
                # Never promote a same-day snapshot or choose among duplicates.
                if (fresh.get("response_selection", {}).get("in_window_rows") != 1
                        or mark.get("equivalent_source_rows") != 1):
                    raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID")
                confirmed = confirm_historical_nav(prior_read, symbol, currency, mark)
                if confirmed is None:
                    raise _FundCloseRejected(day, native, received, fresh["last_response_sha256"],
                                             nav_bar_digest(symbol, currency, mark))
                fresh = {**fresh, "marks": {valuation_date: confirmed}}
    combined = merge_history(history, fresh)
    read = {"symbol": symbol, "market": "BCBA", "currency": currency, "attempted_at": fresh["last_read_at"],
            "state": fresh["last_read_state"], "stage": "DAILY_BARS", "response_sha256": fresh["last_response_sha256"]}
    return combined, read

def _number(value):
    if isinstance(value, dict):
        value = value.get("value")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _quote_price_bases(quote: dict):
    """Return explicit IOL unit and quoted-lot prices without conflating them."""
    q = quote if isinstance(quote, dict) else {}
    trade = q.get("trade") if isinstance(q.get("trade"), dict) else {}
    unit = _number(q.get("unit_price"))
    if unit is None:
        unit = _number(trade.get("unit_price"))
    lot = _number(q.get("lot_price"))
    if lot is None:
        lot = _number(trade.get("lot_price"))
    return unit, lot


def iol_payment_currency(value):
    """Keep the native IOL payment venue separate from the ARS trading currency."""
    if not isinstance(value, str):
        return None
    currency = {"MEP": "USD_MEP", "CCL": "USD_CCL"}.get(value, value)
    return currency if currency in CASH_CURRENCIES else None


def _fixed_flow_reference(analytics: dict, simulation: dict, units_per_lot: object,
                          *, received_at: str, identity_key=None) -> dict:
    """Reconcile two IOL calculation units; never certify an issuer cashflow.

    Analytics reports flows for the quoted lot, while simulation cash amounts
    cover the actual returned nominal count. A calculation clock is not a trade/book
    clock and two responses from the same provider are not independent terms.
    """
    base = {"status": "NO_VERIFICADO", "entry_authority": False,
            "contractual_authority": "ISSUER_TERMS_NOT_VERIFIED",
            "market_quote_freshness": "NO_VERIFICADO"}

    def reject(reason):
        return {**base, "reason": reason}

    decimal = _debt_number

    def day(value):
        if not isinstance(value, str):
            raise ValueError("DATE_MISSING")
        try:
            return date.fromisoformat(value)
        except ValueError:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()

    try:
        lot = decimal(units_per_lot)
        if lot != lot.to_integral_value() or not 1 <= lot <= 1000000:
            return reject("LOT_UNIT_UNVERIFIED")
        try:
            nominal = returned_nominals(simulation.get("nominals"))
        except (ValueError, DecimalException):
            return reject("SIMULATED_NOMINALS_UNVERIFIED")
        payment_currency = iol_payment_currency(simulation.get("payment_currency"))
        if payment_currency is None:
            return reject("PAYMENT_CURRENCY_UNVERIFIED")
        calc_times = []
        capture = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
        if capture.tzinfo is None:
            return reject("CAPTURE_CLOCK_UNVERIFIED")
        # The analytics endpoint can return a cached calculation while the
        # nominal simulator refreshes. These are schedule references, not
        # synchronous executable quotes; preserve their separate ages.
        for response in (analytics, simulation):
            clock = datetime.fromisoformat(str(response["calculation_date"]).replace("Z", "+00:00"))
            if clock.tzinfo is None or not 0 <= (capture-clock).total_seconds() <= 86400:
                return reject("CALCULATION_CLOCK_UNVERIFIED")
            calc_times.append(clock)
        if abs((calc_times[0]-calc_times[1]).total_seconds()) > 86400:
            return reject("CALCULATION_COHORT_MISMATCH")
        inputs = analytics.get("calculation_inputs") or {}
        maturity = day(inputs.get("maturity_date"))
        if day(simulation.get("maturity_date")) != maturity:
            return reject("MATURITY_MISMATCH")
        settlement = day(simulation.get("settlement_date"))
        if inputs.get("settlement_date") is not None and day(inputs["settlement_date"]) != settlement:
            return reject("FLOW_SETTLEMENT_MISMATCH")
        analytic_rows, simulated_rows = analytics.get("cashflow"), simulation.get("cash_flows")
        if analytic_rows is None and analytics.get("instrument_type") == "BILL":
            bullet = single_payment_reference(identity_key, capture, analytics, simulation, lot)
            if not bullet:
                return reject("FLOW_SINGLE_PAYMENT_UNVERIFIED")
            analytic_rows = [bullet]
            base["flow_basis"] = "IOL_EXPLICIT_FINAL_AMOUNT_AND_DATED_ISSUER_TERMS"
        if (not isinstance(analytic_rows, list) or not isinstance(simulated_rows, list)
                or not 0 < len(analytic_rows) == len(simulated_rows) <= 250):
            return reject("FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED")
        prior = settlement
        previous_balance = None
        previous_period = None
        flows = []
        for a, s in zip(analytic_rows, simulated_rows):
            if not isinstance(a, dict) or not isinstance(s, dict):
                return reject("FLOW_ROW_INVALID")
            payable = day(a.get("date"))
            if payable != day(s.get("date")) or a.get("period_number") != s.get("period_number"):
                return reject("FLOW_DATE_OR_PERIOD_MISMATCH")
            if not settlement < payable <= maturity:
                return reject("FLOW_DATE_OUTSIDE_CONTRACT")
            if payable <= prior:
                return reject("FLOW_DATE_OR_PERIOD_MISMATCH")
            period = s.get("period_number")
            if (type(period) is not int or period < 1 or
                    (previous_period is not None and period != previous_period + 1)):
                return reject("FLOW_PERIOD_SEQUENCE_INVALID")
            unit = {}
            for field in ("opening_balance", "interest", "amortization", "cash_flow", "residual_balance"):
                left, right = decimal(a.get(field)) / lot, decimal(s.get(field)) / nominal
                if left < 0 or right < 0 or abs(left - right) > Decimal("0.000001"):
                    return reject("FLOW_UNIT_MISMATCH")
                unit[field] = right
            opening, interest = unit["opening_balance"], unit["interest"]
            amortization, amount, residual = unit["amortization"], unit["cash_flow"], unit["residual_balance"]
            if (opening <= 0 or amortization > opening or
                    abs(opening-amortization-residual) > Decimal("0.000001") or
                    (previous_balance is not None and
                     abs(previous_balance-opening) > Decimal("0.000001"))):
                return reject("FLOW_BALANCE_CONSERVATION_INVALID")
            if abs(interest+amortization-amount) > Decimal("0.000001"):
                return reject("FLOW_COMPONENT_MISMATCH")
            flows.append({"payment_date": payable.isoformat(), "amount": str(amount),
                          "currency": payment_currency})
            prior = payable
            previous_balance = residual
            previous_period = period
        if prior != maturity:
            return reject("TERMINAL_FLOW_UNVERIFIED")
        # Unit conversion tolerances cannot turn a non-zero terminal balance
        # on either of the two provider schedules into a full redemption.
        if (decimal(analytic_rows[-1]["residual_balance"]) != 0 or
                decimal(simulated_rows[-1]["residual_balance"]) != 0):
            return reject("TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH")
        # Check the original totals before scaling: dividing a missing cent by
        # 10,000 would otherwise let it disappear into a per-unit tolerance.
        for field, aggregate in (("cash_flow", "total_to_collect"), ("interest", "total_interest"),
                                 ("amortization", "total_amortization")):
            if aggregate != "total_to_collect" and simulation.get(aggregate) is None:
                continue
            raw_sum = sum((decimal(row[field]) for row in simulated_rows), Decimal(0))
            if abs(raw_sum - decimal(simulation.get(aggregate))) > Decimal("0.000001"):
                return reject("FLOW_TOTAL_MISMATCH")
        if nominal != 1:
            base["simulated_nominals"] = simulation["nominals"]
            base["source_total_to_collect"] = simulation["total_to_collect"]
    except (AttributeError, ValueError, TypeError, KeyError, OverflowError, DecimalException):
        return reject("FLOW_EVIDENCE_INCOMPLETE")
    return {**base, "status": "RECONCILED_PROVIDER_CALCULATION", "reason": "",
            "payment_currency": payment_currency, "nominal_unit": "CASH_PER_NOMINAL",
            # TTL starts with the older calculation, never the convenient
            # newer simulation that could extend a stale analytics schedule.
            "source_calculated_at": min(calc_times).isoformat(),
            "analytics_calculated_at": calc_times[0].isoformat(),
            "simulation_calculated_at": calc_times[1].isoformat(),
            "calculation_gap_seconds": int(abs((calc_times[0]-calc_times[1]).total_seconds())),
            "received_at": capture.isoformat(), "flows": flows,
            "provider_independence": "SAME_IOL_PROVIDER_ONLY"}


def _fixed_contract(symbol:str, asset:dict, analytics:dict, simulation:dict, quote:dict,
                    *, identity_family:str|None=None, identity_currency:str|None=None,
                    identity_settlement:str|None=None):
    """Build a fixed-income PAPER contract only from dimensionally proven IOL data.

    IOL exposes two price bases for fixed income: unit_price (cash for one
    nominal) and lot_price (the quoted per-lot/per-100 market price).  The
    contract is accepted only when the live quote, normalized simulation and
    units_per_lot agree.  No ticker convention is used as contract evidence.
    """
    expected_family = canonical_family(identity_family or asset.get("type"))
    observed_family = canonical_family(asset.get("type"))
    if expected_family not in {"BONOS","LETRAS","OBLIGACIONES"}:
        return None
    if observed_family != expected_family:
        return None
    currency = str(identity_currency or asset.get("currency") or "").upper()
    settlement = canonical_settlement(identity_settlement or asset.get("term"))
    if canonical_market(asset.get("market")) != "BYMA" or settlement not in {"INMEDIATA", "A-24HS"}:
        return None
    asset_currency = str(asset.get("currency") or "").upper()
    if currency in {"USD_MEP", "USD_CCL"}:
        from rc6_iol_market_data import _wire_currency
        from iol_rest_readonly_rc6 import IOLRestError
        try:
            _wire_currency(asset, (symbol, expected_family, "BYMA", currency, settlement))
        except IOLRestError:
            return None
        if iol_payment_currency(simulation.get("payment_currency")) not in ("USD", currency):
            return None
    elif asset_currency != currency:
        return None
    if asset.get("symbol") and str(asset["symbol"]).upper() != symbol.upper():
        return None
    if canonical_settlement(asset.get("term")) != settlement:
        return None
    try:
        nominal = returned_nominals(simulation.get("nominals"))
        investment = investment_evidence(simulation, nominal)
        dirty = float(simulation.get("dirty_price_per100"))
        lot = Decimal(str(asset.get("units_per_lot")))
        if (not lot.is_finite() or
                not 1 <= lot <= 1000000 or lot != lot.to_integral_value()):
            return None
        units_per_lot = int(lot)
    except (TypeError, ValueError, OverflowError, DecimalException):
        return None
    unit_price, lot_price = _quote_price_bases(quote)
    if currency == "ARS":
        simulated_unit = _number(investment.get("amount_invested_ars"))
    elif currency in {"USD", "USD_MEP", "USD_CCL"}:
        simulated_unit = _number(investment.get("amount_invested"))
    else:
        simulated_unit = None
    if (dirty <= 0 or units_per_lot <= 0 or
            unit_price is None or unit_price <= 0 or
            lot_price is None or lot_price <= 0 or
            simulated_unit is None or simulated_unit <= 0):
        return None
    # Prove that IOL's two quote bases really differ by the explicit lot size,
    # and that investment per returned nominal agrees with the unit quote.
    lot_ratio = lot_price / unit_price
    unit_ratio = simulated_unit / unit_price
    if not (abs(lot_ratio - units_per_lot) <= max(0.01, units_per_lot * 0.005)
            and 0.98 <= unit_ratio <= 1.02):
        return None
    if not all(math.isfinite(x) for x in (dirty, unit_price, lot_price, simulated_unit)):
        return None
    multiplier = 1.0 / units_per_lot
    maturity=(analytics.get("calculation_inputs") or {}).get("maturity_date") or simulation.get("maturity_date")
    return {
      "family":expected_family,"currency":currency,
      "market":canonical_market(asset["market"]),"settlement":settlement,
      "cash_multiplier":format(multiplier, ".12g"),"quantity_step":"1",
      "minimum_quantity":"1",
      "paper_quantity_min":"1","paper_quantity_step":"1",
      "broker_minimum_quantity":"NO_VERIFICADO","broker_quantity_step":"NO_VERIFICADO",
      "paper_quantity_policy":"ONE_NOMINAL_SIMULATION_UNIT" if nominal == 1 else "NORMALIZED_CASH_PER_NOMINAL",
      "metadata_source":LEGACY_METADATA if nominal == 1 else ADAPTIVE_METADATA,
      "fixed_income_evidence":{
        "quote_basis":"EXPLICIT_IOL_LOT_PRICE_WITH_UNIT_PRICE_CROSSCHECK",
        **investment,
        "quote_basis_nominal":str(units_per_lot),
        "paper_quantity_step_nominal":"1",
        "paper_minimum_nominal":"1",
        "dirty_price_per100":simulation.get("dirty_price_per100"),
        "iol_unit_price":unit_price,"iol_lot_price":lot_price,
        "maturity_date":maturity,
      }
    }


def fixed_reference_row(identity, asset, analytics, simulation, quote, *, observed_at, received_at, related_asset=None):
    """Use the ARS series for price and a verified IOL series for projected payments."""
    symbol = str(identity["ticker"]).strip().upper()
    family = canonical_family(identity.get("instrument_type"))
    currency = str(identity.get("currency") or "").upper()
    settlement = canonical_settlement(identity.get("settlement"))
    if (not symbol or asset.get("symbol") != symbol or not settlement or
            canonical_market(identity.get("market")) != canonical_market(asset.get("market"))):
        raise ValueError("FIXED_EXACT_IDENTITY_UNVERIFIED")
    trade = quote.get("trade") or {}
    for view in (quote, trade):
        for field in ("lot_price", "unit_price"):
            price = view.get(field)
            if isinstance(price, dict) and price.get("currency") not in (None, asset.get("currency")):
                raise ValueError("FIXED_QUOTE_CURRENCY_MISMATCH")
        if (view.get("units_per_lot") is not None
                and _debt_number(view["units_per_lot"]) != _debt_number(asset.get("units_per_lot"))):
            raise ValueError("FIXED_QUOTE_LOT_MISMATCH")
    sources = {analytics.get("ticker", symbol), simulation.get("ticker", symbol)}
    if sources - {symbol}:
        linked = asset.get("related_symbols") or {}
        dollar = linked.get("dollar")
        if (not dollar or not related_asset or sources - {symbol, dollar}
                or asset.get("symbol") != symbol or linked.get("ars") != symbol
                or (asset.get("market"), currency) != ("BCBA", "ARS")
                or related_asset.get("related_symbols") != linked or related_asset.get("symbol") != dollar
                or (related_asset.get("market"), related_asset.get("currency")) != ("BCBA", "USD")
                or canonical_family(related_asset.get("type")) != family
                or canonical_settlement(related_asset.get("term")) != settlement
                or related_asset.get("units_per_lot") != asset.get("units_per_lot")):
            raise ValueError("FIXED_RELATED_SERIES_UNVERIFIED")
    contract = _fixed_contract(symbol, asset, analytics, simulation, quote, identity_family=family,
                               identity_currency=currency, identity_settlement=settlement)
    if not contract:
        raise ValueError("FIXED_CONTRACT_INCOMPLETE")
    if contract["metadata_source"] == ADAPTIVE_METADATA and (not analytics.get("ticker") or not simulation.get("ticker")):
        raise ValueError("FIXED_EXACT_IDENTITY_UNVERIFIED")
    key = (symbol, family, canonical_market(identity.get("market")), currency, settlement)
    result = _fixed_flow_reference(analytics, simulation, asset.get("units_per_lot"), received_at=received_at,
                                   identity_key=key)
    prices = (analytics.get("prices") or {}) if analytics.get("ticker", symbol) == symbol else {}
    financial = {"provider_flow_status": result["status"], "provider_flow_reason": result["reason"],
                 "provider_flow_received_at": received_at,
                 "provider_flow_authority": "IOL_SAME_PROVIDER_REFERENCE_ONLY",
                 "analytics_symbol": analytics.get("ticker", symbol), "simulation_symbol": simulation.get("ticker", symbol),
                 "maturity_date": (analytics.get("calculation_inputs") or {}).get("maturity_date") or simulation.get("maturity_date"),
                 "dirty_price": prices.get("dirty_price"), "technical_value": prices.get("technical_value"),
                 "simulation_payment_currency": iol_payment_currency(simulation.get("payment_currency")),
                 "provider_payment_currency": simulation.get("payment_currency")}
    if result["status"] == "RECONCILED_PROVIDER_CALCULATION":
        financial["flows"] = {key: result[key] for key in ("analytics_calculated_at", "simulation_calculated_at",
                    "calculation_gap_seconds", "received_at", "payment_currency", "provider_independence",
                    "contractual_authority", "entry_authority")}
        for field in ("simulated_nominals", "source_total_to_collect", "flow_basis"):
            if field in result:
                financial["flows"][field] = result[field]
        source = ADAPTIVE_FLOW_SOURCE if "simulated_nominals" in result else LEGACY_FLOW_SOURCE
        financial["flows"].update(value=result["flows"], source=source,
                                  source_at=result["source_calculated_at"], clock_basis="FEATURE_COMPUTED_AT",
                                  unit=result["nominal_unit"])
        if simulation.get("ticker") == symbol:
            # A related trading series may provide projected coupon terms, but
            # its investment price cannot establish a yield for this series.
            tir = simulation.get("tir")
            if isinstance(tir, (float, int)) and not isinstance(tir, bool) and math.isfinite(tir):
                financial["model_tir"] = tir
    return {"ticker": symbol, "instrument_type": family,
            "market": canonical_market(identity.get("market") or asset.get("market") or "BYMA"),
            "currency": currency, "settlement": settlement, "description": str(asset.get("description") or ""),
            "source": "IOL_COMPLEMENTARY", "transport": "IOL_MCP", "observed_at": observed_at,
            "units_per_lot": asset.get("units_per_lot"), "financial_contract_v17": contract, "fixed_income_analytics": financial}


def _option_expiry(value):
    """Normalize IOL's local BYMA expiry timestamp to an aware ISO instant.

    IOL currently returns option expiries without an offset (for example
    2026-10-16T15:30:00).  BYMA publishes the expiration-day trading cutoff
    in Argentina local time, so a naive provider value is explicitly bound to
    America/Argentina/Buenos_Aires rather than silently treated as UTC.
    """
    if not value:
        return None
    try:
        parsed=datetime.fromisoformat(str(value).replace("Z","+00:00"))
    except (TypeError,ValueError):
        return None
    if parsed.tzinfo is None:
        parsed=parsed.replace(tzinfo=ZoneInfo("America/Argentina/Buenos_Aires"))
    return parsed.isoformat()


def _option_records(chain:dict, infos:dict[str,dict], observed_at:str, *,
                    underlying_info:dict|None=None):
    """Preserve option-chain observations without certifying a series contract.

    The chain has no currency or adjustment state per series. Asset info can
    identify an exact series, but does not establish that its strike and lot
    survived corporate actions unchanged. A contract needs independent,
    effective-dated series adjustment evidence; this IOL path has none.
    """
    underlying=str(chain.get("underlying") or "").upper()
    underlying_info=underlying_info if isinstance(underlying_info,dict) else {}
    underlying_family=canonical_family(underlying_info.get("type") or underlying_info.get("asset_type"))
    underlying_exact=str(underlying_info.get("symbol") or "").strip().upper()==underlying
    lot = BYMA_OPTION_REFERENCE_LOTS.get(underlying_family) if underlying_exact else None
    contract_lot = int(lot) if lot else None
    rows=[]
    options=[r for r in chain.get("options",[]) if isinstance(r,dict)]
    options.sort(key=lambda r:(bool(r.get("is_stale")), -(float(r.get("volume") or 0))))
    for raw in options:
        symbol=str(raw.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        info=infos.get(symbol,{}) if isinstance(infos,dict) else {}
        info=info if isinstance(info,dict) else {}
        exact_info=(str(info.get("symbol") or "").strip().upper()==symbol
                    and bool(symbol) and canonical_family(info.get("type"))=="OPCIONES")
        expiry=_option_expiry(raw.get("expiration"))
        market=canonical_market(info.get("market")) if exact_info and info.get("market") else None
        currency=str(info.get("currency") or "").strip().upper() if exact_info else None
        if currency not in {"ARS","USD","USD_MEP","USD_CCL"}:
            currency=None
        # BYMA option premium settles T+0 under the current clearing contract.
        settlement="INMEDIATA"
        rows.append({
          "ticker":symbol,"instrument_type":"OPCIONES","market":market,
          "currency":currency,"settlement":settlement,
          "description":str(info.get("description") or "") if exact_info else "",
          "source":"IOL_COMPLEMENTARY","observed_at":observed_at,
          "quote":{"bid":raw.get("bid_price"),"ask":raw.get("ask_price"),
                   "volume":raw.get("volume"),"is_stale":raw.get("is_stale")},
          "financial_contract_v17":None,
          "option_chain_evidence":{
              **{k:raw.get(k) for k in ("option_id","option_type","strike_price","expiration",
                                        "implied_volatility","delta","gamma","theta","vega","rho")},
              "underlying":underlying,
              "expires_at":expiry,
              "underlying_family":underlying_family,
              # The standard exchange lot is a reference, not an assertion
              # about this series after an extraordinary adjustment.
              "standard_lot_reference":contract_lot,
              "standard_lot_reference_source":"BYMA_OPTION_LOT_POLICY_2026" if contract_lot else None,
              "series_identity_state":"EXACT_IOL_ASSET_INFO" if exact_info and market=="BYMA" and currency else "NO_VERIFICADO",
              "series_adjustment_state":"NO_VERIFICADO",
              "contract_state":"NO_VERIFICADO",
          },
        })
    return rows


def _sanitize_prior_option(row:dict):
    """Never carry a formerly inferred option identity/contract through LKG."""
    safe=dict(row)
    prior_evidence=safe.get("option_chain_evidence")
    evidence=dict(prior_evidence) if isinstance(prior_evidence,dict) else {}
    if safe.get("financial_contract_v17") is not None:
        evidence["legacy_financial_contract_unverified"]=safe["financial_contract_v17"]
    if safe.get("market") is not None:
        evidence["legacy_market_unverified"]=safe["market"]
    if safe.get("currency") is not None:
        evidence["legacy_currency_unverified"]=safe["currency"]
    if "contract_lot" in evidence:
        evidence["legacy_contract_lot_unverified"]=evidence.pop("contract_lot")
    if "contract_lot_source" in evidence:
        evidence["legacy_contract_lot_source_unverified"]=evidence.pop("contract_lot_source")
    evidence.update(series_identity_state="NO_VERIFICADO",
                    series_adjustment_state="NO_VERIFICADO",
                    contract_state="NO_VERIFICADO")
    safe["option_chain_evidence"]=evidence
    safe.update(market=None,currency=None,financial_contract_v17=None)
    quote=safe.get("quote")
    if isinstance(quote,dict):
        safe["quote"]={**quote,"is_stale":True}
    return safe


def collect(client, *, root:Path|str|None=None, db_path:str|None=None, now=None,
            funds_only=False, pending_only=False):
    # An OAuth 403, long Retry-After or exhausted transient budget cannot
    # fan out into dozens of equivalent refresh attempts across family tools.
    transport = getattr(client, "source", "IOL_MCP")
    rest = transport == REST_SOURCE
    if type(funds_only) is not bool or (funds_only and not rest) or (pending_only and not funds_only):
        raise ValueError("IOL_FUND_COLLECTION_REST_REQUIRED")
    client=_CycleReadClient(client)
    root=Path(root) if root is not None else DEFAULT_ROOT
    db=db_path or DEFAULT_DB
    clock = now or datetime.now(timezone.utc)
    at=clock.isoformat()
    path=root/"iol_family_reference_latest.json"
    prior=_load(path)
    reserved = set()
    ledger_hold = None
    try:
        obligation = (_fund_valuation_obligation(db, prior, clock, reserved=reserved,
                                                 pending_only=pending_only) if rest else None)
    except _FundLedgerUnavailable:
        ledger_hold = {"state": "DEFERRED", "symbol": None, "reason": _LEDGER_HOLD}
        if funds_only:
            return {"fci_collection": ledger_hold}
        obligation = None
    if pending_only and obligation is None:
        return {"fci_collection": {"state": "NOT_DUE", "symbol": None}}
    prior_transport = prior.get("source", "IOL_MCP")
    state=dict(prior.get("rotation") or {})
    # A fund-only publication must not erase a different family's original
    # source proof. Its observation clock remains the one from that read.
    section_states=(dict(prior.get("section_states") or {})
                    if funds_only and prior_transport == transport else {})
    section_observed_at=dict(prior.get("section_observed_at") or {})
    # An exact PAPER obligation already has a ledger symbol and date.
    # A general fund-only warmup never evaluates unrelated option chains.
    catalog = ([] if obligation else _fund_catalog(db)) if funds_only else _catalog(db)
    fixed_rows=[r for r in catalog if not funds_only
                if canonical_family(r.get("instrument_type")) in {"BONOS","LETRAS","OBLIGACIONES"}]
    fixed_by_identity={"|".join(str(r.get(k) or "").upper() for k in ("ticker","instrument_type","market","currency","settlement")):r for r in fixed_rows if r.get("ticker")}
    prior_record_tickers={str(r.get("ticker") or "").upper()
                          for r in prior.get("records",[]) if isinstance(r,dict)}
    seeded_key=next((key for preferred in ("AL30","YMCJO")
                     for key,row in fixed_by_identity.items()
                     if str(row.get("ticker") or "").upper()==preferred
                     and preferred not in prior_record_tickers),None)
    fixed_key=seeded_key or _rotate(list(fixed_by_identity),state,"fixed_index")
    fixed_symbol=str(fixed_by_identity[fixed_key]["ticker"]).upper() if fixed_key else None

    # Option chains are keyed by their underlying, not by the option ticker.
    # Rotate provider-confirmed underlyings across every BYMA family for which
    # BYMA currently lists standardized options.
    # get_options_chain carries a symbol only. Two settlements can share a
    # chain, but two families or currencies cannot choose each other's lot.
    variants = {}
    for row in catalog:
        family = canonical_family(row.get("instrument_type"))
        symbol = str(row.get("ticker") or "").strip().upper()
        if symbol and canonical_market(row.get("market")) == "BYMA" and family in BYMA_OPTION_REFERENCE_LOTS:
            variants.setdefault(symbol, set()).add((family, str(row.get("currency") or "").upper()))
    underlying_catalog = {}
    for symbol, choices in variants.items():
        if len(choices) != 1:
            section_states["options:" + symbol] = "IOL_OPTION_UNDERLYING_AMBIGUOUS"
            continue
        underlying_catalog[symbol] = next(iter(choices))
    described=[]
    for row in catalog:
        if canonical_family(row.get("instrument_type")) != "OPCIONES":
            continue
        description = str(row.get("description") or "").strip()
        native = OPTION_DESCRIPTION.fullmatch(description)
        alias = re.search(r"\b(?:CALL|PUT)\s+([A-Z0-9.]+)\b", description.upper())
        symbol = native["underlying"] if native else (alias[1] if alias else None)
        if symbol in underlying_catalog:
            described.append(symbol)
    underlyings=sorted(set(described)) or sorted(
        symbol for symbol, (family, _) in underlying_catalog.items() if rest or family == "ACCIONES")
    if "GGAL" in underlyings:
        underlyings=["GGAL"]+[item for item in underlyings if item!="GGAL"]
    option_underlyings=[]
    if not funds_only:
        start=int(state.get("option_underlying_index",0)) % max(1,len(underlyings))
        option_underlyings=(underlyings[start:]+underlyings[:start])[:MAX_OPTION_UNDERLYINGS]
        state["option_underlying_index"]=(start+len(option_underlyings))%max(1,len(underlyings))

    records=[{**(_sanitize_prior_option(r) if not funds_only and canonical_family(r.get("instrument_type"))=="OPCIONES" else r),
              "transport": r.get("transport", prior_transport)}
             for r in prior.get("records",[]) if isinstance(r,dict)]
    by_key={(r.get("instrument_type"),r.get("ticker"),r.get("market"),r.get("currency"),r.get("settlement")):r for r in records}
    errors=[]

    successful_sections = []
    cauciones = prior.get("cauciones", {})
    repo_observations = dict(prior.get("caucion_observations") or {}) if rest else {}
    if rest:
        cauciones = {currency: [{**row, "transport": row.get("transport", prior_transport)}
                                for row in rows if isinstance(row, dict)]
                     for currency, rows in cauciones.items() if isinstance(rows, list)}
    repo_first = rest and not funds_only and _caucion_sweep_window(clock)
    defer_debt = not funds_only and (repo_first or obligation is not None)
    if repo_first:
        _collect_caucion_reference(client, cauciones, section_states, section_observed_at, errors,
                                   currency="ARS", at=clock, rest=True, observations=repo_observations)
    debt_books = dict(prior.get("fixed_income_shadow_books") or {})
    debt_collection = prior.get("fixed_income_shadow_book_collection")
    if funds_only:
        section_states.setdefault("fixed_income", "NOT_REQUESTED_FCI_ONLY")
    elif rest:
        section_states["fixed_income"] = "REST_ANALYTICS_UNVERIFIED"
        # A dated schedule can be projected in SHADOW against a fresh market
        # observation. Never publish that observation as certified PAPER terms.
        if not defer_debt:
            need = _shadow_debt_case_need(db, clock)
            capture = need not in {"NO_EXISTING_CASES", "OUTSIDE_OPEN"}
            debt_books = _collect_debt_references(client, fixed_rows, prior, state, now, errors,
                                                  capture_book=capture)
            debt_collection = {"checked_at": at, "entry_authority": False,
                "state": {"NO_EXISTING_CASES": "DEFERRED_NO_EXISTING_SHADOW_DEBT_CASES",
                          "OUTSIDE_OPEN": "NOT_DUE_OUTSIDE_OPEN"}.get(need, "CAPTURE_PERMITTED"),
                "case_need": need, "direct_shadow_book_enabled": capture}
        else:
            debt_collection = {"checked_at": at, "entry_authority": False,
                "state": "DEFERRED_NATIVE_REFERENCE_PRIORITY", "direct_shadow_book_enabled": False}
    elif fixed_symbol:
        identity=fixed_by_identity[fixed_key]
        try:
            family=canonical_family(identity.get("instrument_type"))
            currency=str(identity.get("currency") or "").upper()
            settlement=canonical_settlement(identity.get("settlement"),family)
            asset=_brief_call(client,"get_asset_info",{"symbol":fixed_symbol,"market":"BCBA"})
            analytics=_brief_call(client,"get_fixed_income_analytics",{"ticker":fixed_symbol})
            if (not isinstance(analytics, dict) or analytics.get("error_code") or analytics.get("error")
                    or analytics.get("ticker", fixed_symbol) != fixed_symbol):
                raise ValueError("FIXED_ANALYTICS_UNAVAILABLE")
            simulation=read_simulation(lambda method, args: _brief_call(client, method, args),
                                       fixed_symbol, currency)
            quote=_brief_call(client,"get_asset_quote",{
                "symbol":fixed_symbol,"market":"BCBA",
                "term":"t0" if settlement=="INMEDIATA" else "t1"})
            row = fixed_reference_row(identity, asset, analytics, simulation, quote, observed_at=at,
                                      received_at=(now or datetime.now(timezone.utc)).isoformat())
            by_key[(family,fixed_symbol,row["market"],currency,settlement)]=row
            successful_sections=["fixed_income"]
            section_states["fixed_income"]="LIVE_FRESH"
            section_observed_at["fixed_income"]=at
        except Exception as exc:
            errors.append("FIXED:"+fixed_symbol+":"+type(exc).__name__)
            prior_fixed = any(canonical_family(r.get("instrument_type")) in
                              {"BONOS","LETRAS","OBLIGACIONES"}
                              for r in prior.get("records",[]) if isinstance(r,dict))
            section_states["fixed_income"]=_lkg_section_state(
                prior,"fixed_income",prior_fixed,now or datetime.now(timezone.utc))
            successful_sections=[]
    else:
        successful_sections=[]

    # Broad family discovery/reference calls. They do not authorize execution.
    fci=prior.get("fci",[])
    fund_assets = dict(prior["fci_asset_references"]) if isinstance(prior.get("fci_asset_references"), dict) else {}
    fund_history = dict(prior["fci_nav_histories"]) if isinstance(prior.get("fci_nav_histories"), dict) else {}
    fund_reads = dict(prior["fci_nav_reads"]) if isinstance(prior.get("fci_nav_reads"), dict) else {}
    fund_collection = {"state": "NOT_REQUESTED", "symbol": None, "maximum_symbols": 1}
    if ledger_hold:
        # Continue unrelated references without replacing the last NAV,
        # its attempt clock, or the first half of an exact confirmation.
        fund_collection = ledger_hold
        section_states["fci"] = _LEDGER_HOLD
        errors.append("FCI:" + _LEDGER_HOLD)
    elif rest:
        fci=[{**row, "transport": row.get("transport", prior_transport)}
             for row in fci if isinstance(row, dict)]
        section_states["fci"] = "REST_CATALOGUE_UNVERIFIED"
        valuation_date = None
        if obligation:
            symbol, valuation_date = obligation
            variants = {("ARS", None)}
        else:
            seeds = fci or _prior_fund_seeds(clock)
            symbol, variants = _fund_asset_candidate(catalog, seeds, state,
                due=lambda symbol, variants: symbol not in reserved and (
                    not funds_only or _fund_due(prior, symbol, variants, clock)))
        if symbol:
            from rc6_fund_nav_history import (daily_read_due, nav_attempt, required_valuation_date,
                                              retain_exact_nav_conflict, same_day_nav_conflict, same_fund_description)

            section = "fci:" + symbol
            nav_section = "fci_nav:" + symbol
            prior_read = fund_reads.get(symbol)
            # A shared quota deferral supplies no new value. Preserve the
            # previous exact receipt across such turns, never across a new
            # empty response, changed bar, failed normalization or conflict.
            prior_nav = prior_read
            if isinstance(prior_read, dict) and prior_read.get("state") == "DEFERRED":
                prior_nav = prior_read.get("pending_confirmation")
            history = fund_history.get(symbol) or {}
            try:
                retry_pending = _fund_retry_pending(prior_read, clock)
                try:
                    daily_due = (valuation_date is not None or daily_read_due(history, clock)
                                 or _fund_read_reference_due(prior_read, history))
                    prior_asset = fund_assets.get(symbol)
                    if history and isinstance(prior_asset, dict) and not same_fund_description(
                            prior_asset.get("description"), history.get("broker_description")):
                        daily_due = True
                except (KeyError, TypeError, ValueError):
                    # Recertify the native asset; merge_history reports invalid NAV evidence separately.
                    daily_due = True
                if retry_pending and prior_read["stage"] == "ASSET_INFO":
                    section_states[section] = prior_read["state"]
                elif _fund_asset_reference_valid(fund_assets.get(symbol), symbol, variants, clock) and (not daily_due or retry_pending and (
                        history or prior_read["state"] == "HISTORY_NOT_FOUND")):
                    section_states[section] = "REST_CACHED_ASSET_REFERENCE_ONLY"
                else:
                    fund_assets[symbol] = _fund_asset_reference(client, symbol, variants, now)
                    section_states[section] = "REST_ASSET_REFERENCE_ONLY"
                    section_observed_at[section] = fund_assets[symbol]["observed_at"]
                    if history and isinstance(history, dict) and not same_fund_description(
                            fund_assets[symbol]["description"], history.get("broker_description")):
                        daily_due = True
                if daily_due and not retry_pending:
                    try:
                        currency = fund_assets[symbol]["currency"]
                        if valuation_date is None and same_day_nav_conflict(prior_read, symbol, currency, clock):
                            # The preceding range was ambiguous. Qualify the needed NAV through the same gateway.
                            valuation_date = required_valuation_date(clock).isoformat()
                        fund_history[symbol], fund_reads[symbol] = _fund_daily_reference(
                            client, symbol, currency, history, valuation_date, paper_obligation=obligation is not None,
                            prior_read=prior_nav)
                        section_observed_at[nav_section] = fund_reads[symbol]["attempted_at"]
                    except Exception as exc:
                        fund_reads[symbol] = _fund_error_read(symbol, "DAILY_BARS", exc, now or datetime.now(timezone.utc),
                                                             currency=fund_assets[symbol]["currency"])
                        errors.append(nav_section + ":" + fund_reads[symbol]["reason"])
            except Exception as exc:
                fund_reads[symbol] = _fund_error_read(symbol, "ASSET_INFO", exc, now or datetime.now(timezone.utc), variants=variants)
                errors.append(section + ":" + fund_reads[symbol]["reason"])
                section_states[section] = _lkg_section_state(
                    prior, section, symbol in fund_assets, now or datetime.now(timezone.utc))
            if symbol in fund_reads:
                if valuation_date is not None:
                    fund_reads[symbol]["requested_valuation_date"] = valuation_date
                    if obligation:
                        # Keep this date reserved until a new exact source read
                        # actually establishes one usable mark. A failed read
                        # cannot turn a previously contradicted cache into GO.
                        fund_reads[symbol] = retain_exact_nav_conflict(
                            prior_read, fund_reads[symbol], fund_history.get(symbol), symbol, "ARS",
                            valuation_date, now or datetime.now(timezone.utc))
                    if (obligation and fund_reads[symbol]["state"] == "DEFERRED"
                            and nav_attempt(prior_nav, symbol, "ARS", clock, None).get("nav_attempt_provider_at")
                            and prior_nav.get("requested_valuation_date") == valuation_date):
                        fund_reads[symbol]["pending_confirmation"] = prior_nav
                section_states[nav_section] = fund_reads[symbol]["state"]
        latest_read = fund_reads.get(symbol) if symbol else None
        fund_collection = {"symbol": symbol, "maximum_symbols": 1,
            "state": ("DEFERRED" if isinstance(latest_read, dict) and latest_read.get("state") == "DEFERRED" else
                      "INSTRUMENT_HOLD" if isinstance(latest_read, dict) and latest_read.get("state") in
                          {"SYMBOL_NOT_FOUND", "HISTORY_NOT_FOUND", "READ_FAILED"} else
                      "OBSERVED" if symbol else "NOT_DUE")}
        if isinstance(latest_read, dict) and latest_read.get("reason"):
            fund_collection.update(reason=latest_read["reason"], stage=latest_read.get("stage"))
        if valuation_date is not None:
            fund_collection["required_valuation_date"] = valuation_date
    else:
        try:
            fresh=_response_rows(_brief_call(client,"get_fci_funds",{}))
            if fresh:
                fci=fresh; successful_sections.append("fci")
                section_states["fci"]="LIVE_FRESH";section_observed_at["fci"]=at
            else:
                errors.append("FCI:EMPTY_UNEXPECTED");section_states["fci"]="EMPTY_UNEXPECTED"
        except Exception as exc:
            errors.append("FCI:"+type(exc).__name__);section_states["fci"]=_lkg_section_state(
                prior,"fci",bool(fci),now or datetime.now(timezone.utc))
    if defer_debt:
        debt_books = _collect_debt_references(client, fixed_rows, prior, state, now, errors)
    currencies = ("USD",) if repo_first else ("ARS", "USD")
    for currency in () if funds_only else currencies:
        if _collect_caucion_reference(client, cauciones, section_states, section_observed_at, errors,
                                      currency=currency, at=clock, rest=rest, observations=repo_observations):
            successful_sections.append("caucion:" + currency)

    # Resolve the bounded fund, debt and repo inputs before optional chains
    # request per-series metadata from the same scheduled collector budget.
    for underlying in option_underlyings:
        try:
            chain=_brief_call(client,"get_options_chain",{"symbol":underlying})
            chain_underlying=str(chain.get("underlying") or "").strip().upper()
            if chain_underlying != str(underlying).strip().upper():
                raise ValueError("IOL_OPTION_CHAIN_UNDERLYING_MISMATCH")
            if rest and chain.get("options") == []:
                section_states["options:"+underlying] = "REST_NO_SERIES_RETURNED"
                section_observed_at["options_empty:"+underlying] = at
                continue
            underlying_info=_brief_call(client,"get_asset_info",{"symbol":underlying,"market":"BCBA"})
            observed = (canonical_family(underlying_info.get("type") or underlying_info.get("asset_type")),
                        str(underlying_info.get("currency") or "").strip().upper())
            if (str(underlying_info.get("symbol") or "").strip().upper() != chain_underlying or
                    canonical_market(underlying_info.get("market")) != "BYMA" or
                    observed != underlying_catalog[underlying] or observed[1] not in CASH_CURRENCIES):
                section_states["options:" + underlying] = "IOL_OPTION_UNDERLYING_INFO_MISMATCH"
                errors.append("OPTIONS:" + underlying + ":IOL_OPTION_UNDERLYING_INFO_MISMATCH")
                continue
            candidates=[r for r in chain.get("options",[]) if isinstance(r,dict) and r.get("symbol")]
            candidates.sort(key=lambda r:(bool(r.get("is_stale")), -(float(r.get("volume") or 0))))
            infos={}
            for candidate in candidates:
                symbol=str(candidate["symbol"]).strip().upper()
                if not symbol:
                    continue
                if symbol in infos:
                    continue
                if len(infos)>=MAX_OPTION_SERIES_INFO:
                    break
                try:
                    # One identity read per underlying, without retry. A
                    # failed optional lookup must not amplify provider load.
                    infos[symbol]=client.call("get_asset_info",{
                        "symbol":symbol,"market":"BCBA"})
                except Exception:
                    infos[symbol]={}
                    errors.append("OPTIONS:"+underlying+":SERIES_INFO_UNAVAILABLE:"+symbol)
            option_rows=_option_records(chain,infos,at,underlying_info=underlying_info)
            if not option_rows:
                errors.append("OPTIONS:"+underlying+":EMPTY_UNEXPECTED")
                section_states["options:"+underlying]="EMPTY_UNEXPECTED"
                continue
            # A fresh chain supersedes old rows for this underlying, including
            # legacy records keyed with currency inherited from the share.
            by_key={key:row for key,row in by_key.items()
                    if not (canonical_family(row.get("instrument_type"))=="OPCIONES"
                            and str((row.get("option_chain_evidence") or {}).get("underlying") or "").upper()==underlying)}
            for row in option_rows:
                by_key[("OPCIONES",row["ticker"],row["market"],row["currency"],row["settlement"])]=dict(row, transport=transport)
            if not rest:
                successful_sections.append("options:"+underlying)
            section_states["options:"+underlying]="REST_CHAIN_REFERENCE_ONLY" if rest else "LIVE_FRESH"
            section_observed_at["options:"+underlying]=at
        except Exception as exc:
            errors.append("OPTIONS:"+underlying+":"+type(exc).__name__)
            section="options:"+underlying
            prior_options=any(str(r.get("instrument_type") or "").upper()=="OPCIONES"
                              and str((r.get("option_chain_evidence") or {}).get("underlying") or "").upper()==underlying
                              for r in prior.get("records",[]) if isinstance(r,dict))
            section_states[section]=_lkg_section_state(
                prior,section,prior_options,now or datetime.now(timezone.utc))

    prior_cauciones=prior.get("cauciones") if isinstance(prior.get("cauciones"),dict) else {}
    prior_usable=(bool(prior.get("records")) or bool(prior.get("fci")) or
                  any(bool(rows) for rows in prior_cauciones.values()))
    # A refresh timestamp alone is not LKG evidence.  Old v1 payloads could be
    # freshly rewritten while every IOL section was unavailable.
    prior_good=prior.get("last_known_good_at") if prior_usable else None
    try:
        prior_age=((now or datetime.now(timezone.utc))-datetime.fromisoformat(
            str(prior_good).replace("Z","+00:00"))).total_seconds()
    except (TypeError,ValueError):
        prior_age=None
    native_reference = any(value in {"REST_ASSET_REFERENCE_ONLY", "REST_CACHED_ASSET_REFERENCE_ONLY", "REST_CHAIN_REFERENCE_ONLY", "REST_NO_SERIES_RETURNED",
                                     "REST_BOOK_REFERENCE_ONLY"} for value in section_states.values())
    cache_state=("LIVE_FRESH" if successful_sections else "REFERENCE_ONLY" if native_reference else
                 "CACHE_FRESH" if prior and prior_age is not None and 0<=prior_age<=86400 else
                 "CACHE_STALE" if prior_usable and prior_good else "SOURCE_UNAVAILABLE")
    payload={"schema":SCHEMA,"refreshed_at":at,"source":transport,"decision_effect":"OBSERVE_ONLY",
             "collection_scope":"FCI_ONLY" if funds_only else "FAMILY_ROTATION",
             "real_money_authorized":False,"rotation":state,"records":list(by_key.values()),
             "fci":fci if isinstance(fci,list) else [],"fci_asset_references":fund_assets,
             "fci_nav_histories":fund_history,"fci_nav_reads":fund_reads,"fci_collection":fund_collection,
             "cauciones":cauciones if isinstance(cauciones,dict) else {},
             "cache_state":cache_state,"live_sections":successful_sections,
             "section_states":section_states,"section_observed_at":section_observed_at,
             "fallback_order":["IOL_LIVE_BOUNDED_RETRY","IOL_LAST_KNOWN_GOOD",
                               "PPI_PRIMARY","BYMA_PUBLIC_COMPLEMENTARY"],
             "continuation_state":"CONTINUE_WITH_PROVENANCE_NEVER_ZERO_FILL",
             "last_known_good_at":at if successful_sections else prior.get("last_known_good_at"),
             "errors":errors}
    if debt_books:
        payload["fixed_income_shadow_books"] = debt_books
    if isinstance(debt_collection, dict):
        payload["fixed_income_shadow_book_collection"] = debt_collection
    if repo_observations:
        payload["caucion_observations"] = repo_observations
    _atomic(path,payload)
    return payload

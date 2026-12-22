"""Independent buy-and-hold price scenarios. No order or PAPER cash interface."""
from calendar import monthrange
from collections import Counter
from contextlib import closing
from decimal import Decimal
import os
import re
import sqlite3
import time

from bs_instrument_contracts import decimal_value
from co_market_sessions_hf6 import byma_paper_spot_open, TZ
from porota_mode_manager import PAPER_DEFAULTS
from rc6_dynamic_universe.common import identity, stamp, digest
from rc6_performance.costs import paper_quote_cost_contract

FILE = "investment-tenure.json.gz"
SCHEMA = "rc6.shadow.buy-hold.v1"
TERMS = (1, 3, 12)
ELIGIBLE = {"ACCIONES", "CEDEARS", "ETFS"}
# Same proportional slip as the PAPER spot baseline, adverse on both sides.
SLIP = Decimal("0.0002")
# The existing 3,000 slots and 4 MiB read budget apply to each horizon.
# Reserve a full set for each identity, including any partially recorded v1 set.
MAX_IDENTITIES = 3000
REPORT_BYTES = len(TERMS) * 4 * 1024**2
# Legacy due-only catch-up never scans every market book on a hot tick.
LEGACY_DUE_PER_TICK = 128


def anniversary(day, months):
    if months not in TERMS:
        raise ValueError("TENURE_MONTHS")
    year, m = divmod(day.month - 1 + months, 12)
    return day.replace(year=day.year + year, month=m+1,
                       day=min(day.day, monthrange(day.year + year, m+1)[1]))


def _limit(currency):
    def setting(k):
        return decimal_value(os.getenv(k, PAPER_DEFAULTS.get(k)), k, positive=True)
    fraction = min(setting("PAPER_MAX_POSITION_PCT"), setting("PAPER_MAX_TOTAL_EXPOSURE_PCT"))
    if fraction > 1:
        raise ValueError("TENURE_FRACTION")
    return setting("PAPER_INITIAL_CAPITAL_" + currency) * fraction


def _pair(key, quote, at):
    contract = quote.contract
    if (key[1] not in ELIGIBLE or key[2] != "BYMA" or quote.metadata_source != "IOL_REST"
            or quote.opening_block_reason or quote.time_error(at.isoformat(), require_trade=True)
            or key != (quote.symbol, quote.asset_class, quote.market, quote.currency, quote.settlement)
            or not 0 < quote.bid <= quote.ask):
        raise ValueError("TENURE_BOOK")
    if not contract or contract.key != key or contract.expires_at:
        raise ValueError("TENURE_CONTRACT")
    qty = contract.quantity(contract.minimum_quantity or contract.quantity_step)
    if min(quote.ask_size, quote.bid_size) < qty:
        raise ValueError("TENURE_DEPTH")
    costs = paper_quote_cost_contract(quote, at.isoformat())
    if costs.binding_error(at.isoformat()):
        raise ValueError("TENURE_COST")
    if contract.price_tick is not None:
        grid = contract.execution_price_terms()
        if any(grid[k] and stamp(grid[k]) > at for k in ("known_at", "effective_at")):
            raise ValueError("TENURE_GRID")
    def leg(price, side):
        raw = price * (1 + SLIP if side == "BUY" else 1 - SLIP)
        px = (contract.executable_fill(raw, side=side) if contract.price_tick is not None
              else raw.quantize(Decimal(".0001")))
        nominal = contract.notional(px, qty)
        fee = costs.leg_cost(nominal, decision_at=at.isoformat(), rebated=False)
        if nominal <= 0 or not 0 <= fee < nominal:
            raise ValueError("TENURE_COST")
        return {"price": str(px), "fee": str(fee), "cash": str(nominal + fee if side == "BUY" else nominal - fee),
                "policy": costs.policy_version, "book_at": quote.book_at, "received_at": quote.observed_at,
                "at": at.isoformat()}
    return (digest([key, qty, contract.cash_multiplier, contract.underlying, contract.metadata_source]), str(qty),
            leg(quote.ask, "BUY"), leg(quote.bid, "SELL"))


def advance(previous, catalog, quotes, at, dataset, *, continuation_only=False):
    """First eligible observation only. An overdue case waits for a comparable bid."""
    at = stamp(at)
    day = at.astimezone(TZ).date()
    if previous is not None:
        if (previous["schema"] != SCHEMA or previous["dataset"] != dataset or stamp(previous["as_of"]) > at
                or previous["entry_authority"] is not False or previous["real_routes_used"] != []
                or not isinstance(previous["cases"], dict) or len(previous["cases"]) > MAX_IDENTITIES * len(TERMS)):
            raise ValueError("TENURE_CONTINUITY")
    cases = {k: dict(r) for k, r in (previous or {}).get("cases", {}).items()}
    reserved = {tuple(r["identity"]) for r in cases.values()}
    if len(reserved) > MAX_IDENTITIES:
        raise ValueError("TENURE_CONTINUITY")
    issues = Counter()
    updated = 0
    ready = Counter(identity(r) for r in catalog if r["instrument_type"] in ELIGIBLE
                    and r["status"] == "AVAILABLE" and r["capability"].upper().startswith("READY_PAPER"))
    active = byma_paper_spot_open(at)
    for key, n in sorted(ready.items()):
        if not active:
            issues["MARKET_CLOSED"] += 1
            continue
        if n != 1 or key not in quotes:
            issues["AMBIGUOUS" if n != 1 else "NO_ELIGIBLE_BOOK"] += 1
            continue
        try:
            contract, qty, buy, sale = _pair(key, quotes[key], at)
            limit = _limit(key[3])
        except (ArithmeticError, TypeError, ValueError, KeyError) as exc:
            reason = str(exc)
            issues[reason if re.fullmatch("TENURE_[A-Z]+", reason) else "INVALID_INPUT"] += 1
            continue
        # Capacity and capital apply to new entries only. Existing cases must
        # continue to observe prices and close even when the book is full.
        reason = ("TENURE_CAPITAL" if Decimal(buy["cash"]) > limit else
                  "TENURE_CAPACITY" if key not in reserved and len(reserved) >= MAX_IDENTITIES else None)
        counted = False
        for months in TERMS:
            case_id = digest([dataset, SCHEMA, key, months])
            case = cases.get(case_id)
            if case is None:
                if continuation_only:
                    continue
                if reason:
                    if not counted:
                        issues[reason] += 1
                        counted = True
                    continue
                reserved.add(key)
                case = cases[case_id] = {"identity": list(key), "months": months, "entry": buy, "qty": qty,
                    "due": anniversary(day, months).isoformat(), "contract": contract, "cap": str(limit),
                    "state": "OPEN", "observations": 0}
            if case["state"] == "CLOSED" or (continuation_only and day.isoformat() < case["due"]):
                continue
            if case["contract"] != contract or case["identity"] != list(key):
                issues["CHANGED_CONTRACT"] += 1
                continue
            if "mark" in case and stamp(case["mark"]["book_at"]) >= stamp(sale["book_at"]):
                continue
            result = Decimal(sale["cash"]) - Decimal(case["entry"]["cash"])
            case.update(mark=sale, net=str(result), observations=case["observations"]+1,
                        net_pct=str(100*result / Decimal(case["entry"]["cash"])))
            if day.isoformat() >= case["due"]:
                case["state"] = "CLOSED"
            updated += 1
    return {"schema": SCHEMA, "mode": "SHADOW", "entry_authority": False, "real_routes_used": [],
            "as_of": at.isoformat(), "dataset": dataset, "cases": cases, "updates": updated,
            "eligible_identities": len(ready), "reserved_identities": len(reserved),
            "identity_capacity": MAX_IDENTITIES, "issues": dict(issues), "session_open": active,
            "source_sha": os.getenv("POROTA_BUILD_SHA"), "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA")}


def continue_due(files, database, at, dataset):
    """Read exact latest native books for existing due cases only; no new scenarios."""
    from be_paper_engine import PaperStore
    from cg_paper_workspace import checked_path, identity_from_connection
    from rc6_paper_admission_gate import iol_market_quote_reason
    from .persistence import EvidenceFiles
    from .timing import POLL_SECONDS
    if files.root.name != "dynamic-shadow":
        raise ValueError("SHADOW_LEGACY_TENURE_OWNER_REQUIRED")
    at = stamp(at)
    result = {"due": 0, "updated": 0}
    if not byma_paper_spot_open(at) or not files.path(FILE).is_file():
        return result
    previous = EvidenceFiles(files.root, protected=files.protected, payload_limit=REPORT_BYTES).read(FILE)
    if previous is None:
        return result
    if (previous["schema"] != SCHEMA or previous["dataset"] != dataset or stamp(previous["as_of"]) > at
            or previous["entry_authority"] is not False or previous["real_routes_used"] != []
            or not isinstance(previous["cases"], dict) or len(previous["cases"]) > MAX_IDENTITIES*len(TERMS)):
        raise ValueError("TENURE_CONTINUITY")
    day = at.astimezone(TZ).date().isoformat()
    due = set()
    for case_id,r in previous["cases"].items():
        key = tuple(r["identity"])
        if case_id != digest([dataset,SCHEMA,key,r["months"]]) or r["months"] not in TERMS:
            raise ValueError("TENURE_CONTINUITY")
        if r["state"] == "OPEN" and r["due"] <= day:
            due.add(key)
    if not due:
        return result
    if len(due) > MAX_IDENTITIES or any(len(k) != 5 or k[1] not in ELIGIBLE or k[2] != "BYMA" for k in due):
        raise ValueError("TENURE_CONTINUITY")
    result["due"] = len(due)
    keys = sorted(due)
    if len(keys) > LEGACY_DUE_PER_TICK:
        # Shuffle the starting offset by the existing tick clock so missing
        # books at the head cannot permanently starve other due positions.
        start = (int(at.timestamp()) // POLL_SECONDS * LEGACY_DUE_PER_TICK) % len(keys)
        keys = (keys[start:] + keys[:start])[:LEGACY_DUE_PER_TICK]
    result["examined"] = len(keys)
    path = checked_path(database)
    before = path.stat()
    deadline = time.monotonic() + 2.0
    catalog, quotes = [], {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        c.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        c.execute("BEGIN")
        safety = c.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if safety is None or tuple(safety) != ("PRODUCTION_PAPER", 0):
            raise ValueError("TENURE_LEDGER_SAFETY")
        source = digest({"dataset": identity_from_connection(c)["dataset_id"], "path": str(path),
                         "inode": before.st_ino, "device": before.st_dev})
        if dataset != source:
            raise ValueError("TENURE_LEDGER_REPLACED")
        # Only exact catalog identities and newest quote IDs; no historical or
        # catalog scan. Quote validity is checked after, never before, LIMIT 1.
        for k in keys:
            if time.monotonic() > deadline:
                raise ValueError("TENURE_LEGACY_CASE_BUDGET_EXCEEDED")
            row = c.execute("""SELECT ticker,instrument_type,market,currency,settlement,status,capability
                               FROM financial_instrument_catalog
                               WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)""", k).fetchone()
            if row is None:
                continue
            catalog.append(dict(row))
            record = c.execute("""SELECT q.symbol,q.asset_class,q.market,q.currency,q.settlement,
                   q.last,q.trade_at,q.book_at,q.observed_at,q.bid,q.ask,q.bid_size,q.ask_size,
                   q.last_kind,q.metadata_source,q.contract_json,q.iol_trade_evidence,q.opening_block_reason
                FROM market_snapshots q WHERE q.id=(
                    SELECT x.id FROM market_snapshots x WHERE
                    (x.symbol,x.asset_class,x.market,x.currency,x.settlement)=(?,?,?,?,?)
                    ORDER BY x.id DESC LIMIT 1)
                AND length(q.contract_json)<=65536 AND length(q.iol_trade_evidence)<=65536""", k).fetchone()
            if record is None:
                continue
            try:
                quote = PaperStore.quote_from_snapshot(record)
                if quote.contract and quote.contract.key == k and not iol_market_quote_reason(quote, at):
                    quotes[k] = quote
            except (TypeError, KeyError, ArithmeticError, ValueError, OverflowError, AttributeError, RecursionError):
                continue
    after = checked_path(path).stat()
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError("TENURE_LEDGER_REPLACED")
    if not quotes:
        return result
    report = advance(previous, catalog, quotes, at, dataset, continuation_only=True)
    if time.monotonic() > deadline:
        raise ValueError("TENURE_LEGACY_CASE_BUDGET_EXCEEDED")
    result["updated"] = report["updates"]
    if report["updates"]:
        report.update(observation_scope="LEGACY_DUE_CASE_CONTINUATION_ONLY",
                      prospective_intraday_replay="NO_VERIFICADO_NO_DURABLE_OPEN_INPUT")
        files.write(FILE, report, payload_limit=REPORT_BYTES)
    return result


def publish(files, catalog, quotes, at, dataset, *, closed_observation=False):
    from co_market_sessions_hf6 import byma_paper_spot_phase
    if files.root.name=="paper-operational-selection":raise ValueError("PAPER_EXPERIMENTAL_MODEL_OWNER_FORBIDDEN")
    if type(closed_observation) is not bool or closed_observation and byma_paper_spot_phase(stamp(at))!="CLOSED":
        raise ValueError("SHADOW_TENURE_OBSERVATION_CLOCK_INVALID")
    previous = files.read(FILE)
    report = advance(previous, catalog, quotes, at, dataset)
    if closed_observation:
        # This preserves the prior case history and its exact clocks, but
        # cannot invent an eligible OPEN observation or due-date exit.
        report.update(observation_scope="CLOSED_STATE_PRESERVATION_ONLY",
                      prospective_intraday_replay="NO_VERIFICADO_NO_DURABLE_OPEN_INPUT")
    files.write(FILE, report, payload_limit=REPORT_BYTES)


def read(root, now):
    from .persistence import EvidenceFiles
    try:
        report = EvidenceFiles(root, payload_limit=REPORT_BYTES).read(FILE)
        if not report or report["schema"] != SCHEMA or stamp(report["as_of"]) > stamp(now):
            return None
        for k, env in (("source_sha", "POROTA_BUILD_SHA"), ("source_tree", "POROTA_CANDIDATE_TREE_SHA")):
            if not re.fullmatch("[a-f0-9]{40}", os.getenv(env, "")) or report[k] != os.environ[env]:
                return None
        if (report["mode"] != "SHADOW" or report["entry_authority"] is not False or report["real_routes_used"] != []
                or not isinstance(report["cases"], dict) or len(report["cases"]) > MAX_IDENTITIES * len(TERMS)
                or len({tuple(r["identity"]) for r in report["cases"].values()}) > MAX_IDENTITIES):
            return None
        return report
    except (ValueError, ArithmeticError, TypeError, KeyError, OSError, EOFError):
        return None

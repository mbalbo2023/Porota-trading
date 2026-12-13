"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
now = datetime.now(timezone.utc)
path = database_path()
assert now.date().isoformat()=="2026-12-13"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    from collections import Counter
    from rc6_iol_market_gateway import iol_gateway_identities
    inventory={}
    for table in ("financial_instrument_catalog","candidate_identity_v2"):
        if not db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]:
            continue
        items=db.execute("SELECT ticker,instrument_type,market,currency,settlement FROM "+table+"").fetchall()
        identities=iol_gateway_identities(items,daily_reference=True)
        def families(pool):
            return dict(Counter(market+"|"+family for symbol,family,market in set(row[:3] for row in pool)
              if all(type(s)==str and re.fullmatch("[A-Z0-9_]{1,25}",s) for s in (market,family))))
        inventory[table]={"rows":len(items),"distinct":families(items),"gateway":families(identities)}
info = read_receipt(path, now)
raw = _read(receipt_path(path))
assert info["source_sha"] == sys.argv[1] and info["receipt_sha256"] == raw["receipt_sha256"]
assert raw["session"] == "2026-12-11" and not info["paper_entry_authority"]
CHECKSUM='a964777d63347f554bd0ae3456dbf79cb7c36cb020f4ba7aa32df519bdc174f0'
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import time

import ak_byma_calendar as calendar
from bs_instrument_contracts import aware_datetime
from cg_paper_workspace import artifact_root, checked_path, identity_from_connection
from co_market_sessions_hf6 import (TZ, BYMA_PAPER_SPOT_CLOSE, byma_eod_publication_floor,
                                    byma_source_session_for)
from iol_rest_readonly_rc6 import RESPONSE_LIMIT
from rc6_iol_daily_bar import (DAILY_BAR_POLICY_VERSION, MAX_DAILY_SOURCE_ROWS, daily_bar_clock, session_zone,
                               bar_interval as _interval,
                               daily_rows_in_window, normalization_diagnostic, valid_daily_selection,
                               valid_normalization_diagnostic)


CAPTURE_SCHEMA = "rc6.iol.daily-eod.capture.v1"
SCHEMA = "rc6.iol.daily-eod.receipt.v1"
SCOPE = "NATIVE_IOL_SYMBOL_MARKET_DAILY"
FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"})
REFERENCE_FAMILIES = FAMILIES | {"INDICES"}
CURRENCIES = frozenset({"ARS", "USD", "USD_MEP", "USD_CCL"})
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,39}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
MAX_KEYS = 2048
MAX_STEPS = 16
FILE_LIMIT = 4 * 1024 * 1024
RETRY_SECONDS = 30 * 60
EOD_QUERY_POLICY = DAILY_BAR_POLICY_VERSION + ".completed-session-selection.v4"
INTRADAY = "IOL_EOD_INTRADAY_NOT_NATIVE_DAILY"
PREVIOUS_INTRADAY = "IOL_EOD_PREVIOUS_DATE_INTRADAY_IN_ENVELOPE"
NORMALIZATION_FAILURES = frozenset({INTRADAY, PREVIOUS_INTRADAY, "IOL_GATEWAY_MARKET_PAYLOAD_INVALID", "IOL_EOD_DAILY_BARS_UNVERIFIED",
    "IOL_REST_HISTORICAL_IDENTITY_MISMATCH", "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED", "IOL_EOD_CAPTURE_UNVERIFIED"})
FILENAME = "iol_daily_eod_latest.json"
CAPTURE_FIELDS = frozenset({"schema", "source", "scope", "symbol", "market", "type", "currency",
    "settlement", "session", "asset_observed_at", "known_at", "asset_sha256", "response_sha256", "bar",
    "state", "readiness", "density_authority", "price_basis", "adjustment_basis"})


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def latest_complete_session(now, market="BCBA"):
    if market in ("NYSE", "NASDAQ"):
        from am_us_equity_calendar_rc6 import AUDITED_YEAR, NY_TZ, us_equity_business_day
        local = aware_datetime(now).astimezone(NY_TZ)
        if local.year != AUDITED_YEAR:
            raise ValueError("IOL_EOD_CALENDAR_UNVERIFIED")
        for offset in range(15):
            day = local.date() - timedelta(days=offset)
            if us_equity_business_day(day) and local >= _source_close(day, "ACCIONES", market):
                return day
        raise ValueError("IOL_EOD_SESSION_UNVERIFIED")
    if market != "BCBA":
        raise ValueError("IOL_EOD_SESSION_UNVERIFIED")
    local = aware_datetime(now).astimezone(TZ)
    day = local.date()
    if day.year not in calendar.ANIOS_AUDITADOS:
        raise ValueError("IOL_EOD_CALENDAR_UNVERIFIED")
    if local < byma_eod_publication_floor(local):
        day -= timedelta(days=1)
    for _ in range(15):
        if day.year not in calendar.ANIOS_AUDITADOS:
            break
        if calendar.es_dia_habil_operativo(day):
            return day
        day -= timedelta(days=1)
    raise ValueError("IOL_EOD_SESSION_UNVERIFIED")


def _amount(value, *, positive=False):
    if isinstance(value, bool):
        raise ValueError("IOL_EOD_BAR_NUMBER_UNVERIFIED")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("IOL_EOD_BAR_NUMBER_UNVERIFIED") from None
    if not result.is_finite() or result < 0 or positive and result <= 0 or abs(result.adjusted()) > 100:
        raise ValueError("IOL_EOD_BAR_NUMBER_UNVERIFIED")
    return result


def read_session_envelope(client, symbol, market, session):
    """One bounded GET for the completed date. Never search a diagnostic sample."""
    from iol_rest_readonly_rc6 import IOLRestError
    raw = client.read_eod_session(symbol, market, session)
    if market != "BCBA" or len(raw["bars"]) <= MAX_DAILY_SOURCE_ROWS:
        return raw

    # Preserve the original wire diagnostics for oversized, purely intraday
    # replies. Even an ordered prefix made up entirely of yesterday's rows
    # cannot rule out a daily record later in the response.
    reason = "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED"
    first = {}
    multiple = set()
    try:
        for row in raw["bars"]:
            local = daily_bar_clock(row).astimezone(TZ)
            day = local.date()
            if day == session and (_interval(row) == "DAILY" or local.time() >= BYMA_PAPER_SPOT_CLOSE):
                return raw  # Only a possibility. market_capture validates every row.
            if day in (session, session - timedelta(days=1)) and first.setdefault(day, local) != local:
                multiple.add(day)
        if session in multiple:
            reason = INTRADAY
        elif session - timedelta(days=1) in multiple:
            reason = PREVIOUS_INTRADAY
    except (ValueError, TypeError, OverflowError):
        pass
    raise IOLRestError(reason, normalization_diagnostic=normalization_diagnostic(raw, reason))


def _source_close(session, family, market="BCBA"):
    if market in ("NYSE", "NASDAQ"):
        from am_us_equity_calendar_rc6 import (NY_TZ, us_equity_business_day, EARLY_CLOSE,
            REGULAR_CLOSE, US_EQUITY_EARLY_CLOSES_2026)
        if family not in {"ACCIONES", "ETFS"} or not us_equity_business_day(session):
            raise ValueError("IOL_EOD_SESSION_UNVERIFIED")
        end = EARLY_CLOSE if session.isoformat() in US_EQUITY_EARLY_CLOSES_2026 else REGULAR_CLOSE
        return datetime.combine(session, end, NY_TZ)
    if market != "BCBA":
        raise ValueError("IOL_EOD_SESSION_UNVERIFIED")
    if family in {"OPCIONES", "INDICES"}:
        # The venue-wide last source close is a conservative cutoff for
        # unlabelled references. It grants no trading or settlement rights.
        family = "ACCIONES"
    # /bars has no settlement. Wait through the latest applicable venue
    # close, without attaching a settlement label to the source observation.
    windows = (byma_source_session_for(session, market="BYMA", family=family, settlement=term)
               for term in ("INMEDIATA", "A-24HS"))
    end = max((window.regular_close for window in windows if window), default=None)
    if end is None:
        raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    return datetime.combine(session, end, TZ)


def _values(row):
    values = {key: _amount(row.get(key), positive=key != "volume")
              for key in ("open", "high", "low", "close", "volume")}
    if (values["high"] < max(values["open"], values["close"], values["low"])
            or values["low"] > min(values["open"], values["close"])):
        raise ValueError("IOL_EOD_BAR_RANGE_UNVERIFIED")
    return values


def _update(row):
    """A print can carry a price alone or repeat it across O/H/L."""
    price = _amount(row.get("close"), positive=True)
    volume = _amount(row.get("volume"))
    prices = {price}
    for name in ("open", "high", "low"):
        value = _amount(row.get(name, 0))
        if value:
            prices.add(value)
    return price, volume, prices


def _split_volume_snapshots(possible, updates, close):
    """Separate trade sizes from a terminal day total on a mixed tape.

    The same OHLC can accompany an individual print and a session snapshot,
    including within the same second. Require actual pre-close price variation
    across clocks, identical terminal prices, a unique dominating total and
    no later superseding observation. Two bare daily rows never suffice.
    """
    conflict = "IOL_EOD_CONFLICTING_SAME_SESSION_BARS"
    if len({tuple(v[k] for k in ("open", "high", "low", "close")) for _, _, v in possible}) != 1:
        raise ValueError(conflict)
    tape = [(stamp, _update(row)) for stamp, row in updates if stamp < close and _interval(row) is None]
    trades = [(stamp, price) for stamp, (price, size, _) in tape if size > 0]
    if (len({t for t, _ in trades}) < 2 or len({p for _, p in trades}) < 2
            or any(v["volume"] <= 0 for _, _, v in possible)):
        raise ValueError(conflict)
    total = max(v["volume"] for _, _, v in possible)
    summaries = [item for item in possible if item[2]["volume"] == total]
    published = min(t for t, _, _ in summaries)
    prints = [(t, row) for t, row, v in possible if v["volume"] < total]
    # The common session guard below also checks *every* intraday clock,
    # range and volume against the selected native row.
    if not prints or any(t > published for t, _ in prints):
        raise ValueError(conflict)
    return summaries, updates + prints


def _session_rows(asset, bars, session, at, *, root_interval=None):
    """Select an actual provider row. No lookup by symbol, date or price."""
    rows = []
    zone = session_zone(asset["market"])
    for row in bars:
        if not isinstance(row, dict):
            raise ValueError("IOL_EOD_BAR_CLOCK_UNVERIFIED")
        if any(k in row and row[k] != asset[k] for k in ("symbol", "market", "currency", "type")) or (
                "asset_type" in row and row["asset_type"] != asset["type"]):
            raise ValueError("IOL_EOD_BAR_IDENTITY_MISMATCH")
        stamp = daily_bar_clock(row, zone=zone)
        if stamp > at:
            raise ValueError("IOL_DAILY_BAR_FUTURE_SOURCE_CLOCK")
        kind = _interval(row) or root_interval
        if stamp.astimezone(zone).date() == session:
            rows.append((stamp, kind, row))

    declared = [r for _, kind, r in rows if kind == "DAILY"]
    if not rows:
        return (bars if len(bars) <= MAX_DAILY_SOURCE_ROWS else []), None
    if declared:
        candidates, method = declared, "EXPLICIT_DAILY"
    else:
        close = _source_close(session, asset["type"], asset["market"])
        # A lone row or identical copies must still prove the session closed.
        # A mixed feed can include late prints even in the publication second.
        # Separate these by shape before comparing complete native summaries.
        possible, updates = [], []
        for stamp, kind, row in rows:
            if kind == "INTRADAY" or stamp < close:
                updates.append((stamp, row))
                continue
            # A tick may carry an opening price but no range. It still needs
            # an independent complete summary covering both prices and size.
            if len(rows) > 1 and (len(_update(row)[2]) == 1 or (
                    _amount(row.get("high", 0)) == 0 and _amount(row.get("low", 0)) == 0)):
                updates.append((stamp, row))
                continue
            possible.append((stamp, row, _values(row)))
        if not possible and len(rows) > 1 and all(
                stamp >= close and kind is None for stamp, kind, _ in rows):
            # Illiquid sessions may have identical, flat full-day observations.
            possible = [(stamp, r, _values(r)) for stamp, _, r in rows]
            updates = []
        if not possible:
            raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
        first = possible[0][2]
        volume_snapshot = any(values != first for _, _, values in possible[1:])
        if volume_snapshot:
            possible, updates = _split_volume_snapshots(possible, updates, close)
            first = possible[0][2]
        candidates = [r for _, r, _ in possible]
        if updates:
            published = min(stamp for stamp, _, _ in possible)
            if first["high"] == first["low"] or first["volume"] <= 0:
                raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
            for stamp, row in updates:
                _, size, prices = _update(row)
                if (stamp > published or size >= first["volume"]
                        or min(prices) < first["low"] or max(prices) > first["high"]):
                    raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
            method = "SESSION_VOLUME_SNAPSHOT" if volume_snapshot else "SESSION_SUMMARY"
        else:
            method = "NATIVE_SESSION_CLOSE"
    if len(candidates) > MAX_DAILY_SOURCE_ROWS:
        raise ValueError("IOL_EOD_BAR_COUNT_UNVERIFIED")
    proof = {"policy": EOD_QUERY_POLICY, "method": method, "wire_rows": len(bars),
             "outside_session_rows": len(bars)-len(rows), "excluded_session_rows": len(rows)-len(candidates)}
    # Retain the original small-window audit (including padded dates).
    if len(candidates) == len(rows) and len(bars) <= MAX_DAILY_SOURCE_ROWS:
        return bars, proof
    return candidates, proof


def _selection_digest(capture):
    """Seal the result after selection. This is never an input to selection."""
    return digest([capture[k] for k in ("asset_sha256", "response_sha256", "session",
                                      "source_bar_clocks", "bar", "response_selection")] +
                  [{k:v for k,v in capture["session_selection"].items() if k != "result_sha256"}])


def _valid_session_selection(proof, selection, bar, asset, session):
    fields = {"policy", "method", "wire_rows", "outside_session_rows", "excluded_session_rows", "result_sha256"}
    if not isinstance(proof, dict) or set(proof) != fields:
        return False
    if (proof["policy"] != EOD_QUERY_POLICY or not bar or proof["result_sha256"] != _selection_digest(asset)
            or any(type(proof[k]) is not int or not 0 <= proof[k] <= RESPONSE_LIMIT
                   for k in ("wire_rows", "outside_session_rows", "excluded_session_rows"))
            or selection["outside_window_rows"] not in (0, proof["outside_session_rows"])
            or proof["wire_rows"] != proof["outside_session_rows"] + proof["excluded_session_rows"] + selection["in_window_rows"]):
        return False
    if proof["method"] == "EXPLICIT_DAILY":
        return True
    if aware_datetime(bar["provider_bar_at"]) < _source_close(date.fromisoformat(session), asset["type"], asset["market"]):
        return False
    if proof["method"] == "NATIVE_SESSION_CLOSE":
        return proof["excluded_session_rows"] == 0
    return ((proof["method"] == "SESSION_SUMMARY" and proof["excluded_session_rows"] > 0
             or proof["method"] == "SESSION_VOLUME_SNAPSHOT" and proof["excluded_session_rows"] >= 3)
            and _amount(bar["volume"]) > 0 and _amount(bar["high"]) > _amount(bar["low"]))


def market_capture(asset, raw, session, *, received_at, identity=None):
    """Normalize only allowlisted native fields after the owner's two GETs."""
    at = aware_datetime(received_at)
    if (not isinstance(asset, dict) or type(session) is not date
            or session != latest_complete_session(at, asset.get("market"))):
        raise ValueError("IOL_EOD_SESSION_NOT_COMPLETE")
    if (not isinstance(asset, dict) or not isinstance(raw, dict)
            or not isinstance(asset.get("symbol"), str) or not SYMBOL.fullmatch(asset["symbol"])
            or asset.get("type") not in REFERENCE_FAMILIES
            or (asset["market"] != "BCBA" and (asset["type"] not in {"ACCIONES", "ETFS"}
                                               or asset.get("currency") != "USD"))
            or asset.get("currency") not in CURRENCIES
            or (raw.get("symbol"), raw.get("market")) != (asset["symbol"], asset["market"])
            or raw.get("currency", asset["currency"]) != asset["currency"]
            or any(raw.get(k, asset["type"]) != asset["type"] for k in ("type", "asset_type"))):
        raise ValueError("IOL_EOD_NATIVE_IDENTITY_MISMATCH")
    asset_at = aware_datetime(asset["observed_at"])
    if asset_at > at:
        raise ValueError("IOL_EOD_ASSET_CLOCK_UNVERIFIED")
    if _interval(raw) == "INTRADAY":
        raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    bars = raw.get("bars")
    if (not isinstance(bars, list) or type(raw.get("total_bars")) is not int
            or raw["total_bars"] != len(bars)):
        raise ValueError("IOL_EOD_BAR_COUNT_UNVERIFIED")
    daily, proof = _session_rows(asset, bars, session, at, root_interval=_interval(raw))
    selected, selection = daily_rows_in_window(daily, session, session, at, zone=session_zone(asset["market"]))
    native = {key: asset[key] for key in ("symbol", "market", "type", "currency")}
    if identity is not None:
        from rc6_iol_market_data import validate_asset_identity
        validate_asset_identity(asset, identity)
    if identity is not None and identity[3] != asset["currency"]:
        # Retain both the venue proof and the provider USD denomination.
        # Never rewrite historical raw prices or claim a settlement from OHLC.
        native.update(currency=identity[3], provider_currency=asset["currency"],
                      related_symbols={k: asset["related_symbols"].get(k) for k in ("ars","dollar","cable")})
    capture = {"schema": CAPTURE_SCHEMA, "source": "IOL_REST", "scope": SCOPE,
        **native, "settlement": "UNREPORTED", "session": session.isoformat(),
        "asset_observed_at": asset_at.isoformat(), "known_at": at.isoformat(),
        "asset_sha256": digest(native), "response_sha256": digest(raw), "bar": None,
        "state": "NO_BARS_RETURNED", "readiness": "NONE", "density_authority": False,
        "price_basis":"SOURCE_REPORTED", "adjustment_basis":"UNREPORTED",
        "response_selection": selection, "source_bar_clocks": []}
    if proof:
        capture["session_selection"] = proof
    representative, representative_key, clocks = None, None, set()
    for _day, provider_at, row in selected:
        values = _values(row)
        if representative is not None and representative != values:
            raise ValueError("IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
        key = (provider_at, tuple(str(value) for value in values.values()))
        if representative_key is None or key < representative_key:
            representative, representative_key = values, key
        clocks.add(provider_at)
    if representative is not None:
        source_clocks = [stamp.isoformat() for stamp in sorted(clocks)]
        capture.update(state="NATIVE_BAR_OBSERVED", source_bar_clocks=source_clocks,
            bar={**{k: str(v) for k, v in representative.items()}, "provider_bar_at": source_clocks[0]})
    if proof:
        proof["result_sha256"] = _selection_digest(capture)
    return capture


def _valid_capture(capture, target, session, at, *, historical=False):
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_data import MARKETS, validate_asset_identity
    fields = CAPTURE_FIELDS | {"response_selection", "source_bar_clocks"}
    venue = {"provider_currency", "related_symbols"}
    if not isinstance(capture, dict) or set(capture) not in (
            CAPTURE_FIELDS, fields, fields | venue, fields | {"session_selection"}, fields | venue | {"session_selection"}):
        return False
    try:
        native = {k: capture[k] for k in ("symbol", "market", "type", "currency")}
        if (native["type"] not in REFERENCE_FAMILIES or native["currency"] not in CURRENCIES
                or not SYMBOL.fullmatch(native["symbol"])
                or any(len(k) != 5 or k[0] != native["symbol"] or MARKETS[k[2]] != native["market"]
                       for k in target["keys"])
                or (not historical and latest_complete_session(
                    aware_datetime(capture["known_at"]), native["market"]).isoformat() != session)):
            return False
        if "provider_currency" in capture:
            if capture["provider_currency"] != "USD" or capture["currency"] not in ("USD_MEP", "USD_CCL"):
                return False
            native.update({k: capture[k] for k in venue})
            validate_asset_identity(dict(native, currency="USD"), target["keys"][0])
        pairs = {(key[1], key[3]) for key in target["keys"]}
        valid = (capture.get("schema") == CAPTURE_SCHEMA and capture.get("source") == "IOL_REST"
            and capture.get("scope") == SCOPE and capture.get("settlement") == "UNREPORTED"
            and capture.get("price_basis") == "SOURCE_REPORTED" and capture.get("adjustment_basis") == "UNREPORTED"
            and capture.get("readiness") == "NONE" and capture.get("density_authority") is False
            and capture.get("session") == session and capture.get("symbol") == target["symbol"]
            and capture.get("market") == target["market"]
            and len(pairs) == 1 and (capture.get("type"), capture.get("currency")) in pairs
            and capture.get("asset_sha256") == digest(native)
            and HASH.fullmatch(str(capture.get("response_sha256"))) is not None
            and aware_datetime(capture["asset_observed_at"]) <= aware_datetime(capture["known_at"]) <= at)
        if not valid:
            return False
        zone = session_zone(capture["market"])
        bar = capture.get("bar")
        if not historical and (not fields <= set(capture) or (bar is not None and "session_selection" not in capture)):
            return False
        if "response_selection" in capture:
            if not valid_daily_selection(capture["response_selection"], start=session, end=session,
                                         selected_dates=0 if capture.get("state") == "NO_BARS_RETURNED" else 1):
                return False
            if not historical and "session_selection" in capture and not _valid_session_selection(
                    capture["session_selection"], capture["response_selection"], bar, capture, session):
                return False
            clocks = capture["source_bar_clocks"]
            if not isinstance(clocks, list) or len(clocks) > MAX_DAILY_SOURCE_ROWS:
                return False
            instants = [aware_datetime(value) for value in clocks]
            if (instants != sorted(set(instants)) or any(stamp > aware_datetime(capture["known_at"])
                    or stamp.astimezone(zone).date().isoformat() != session for stamp in instants)):
                return False
            if bar is not None and (not clocks or clocks[0] != bar.get("provider_bar_at")
                    or len(clocks) > capture["response_selection"]["in_window_rows"]):
                return False
            if bar is None and clocks:
                return False
        if capture.get("state") == "NO_BARS_RETURNED":
            return bar is None
        if capture.get("state") != "NATIVE_BAR_OBSERVED" or not isinstance(bar, dict) or set(bar) != {
                "open", "high", "low", "close", "volume", "provider_bar_at"}:
            return False
        provider_at = aware_datetime(bar["provider_bar_at"])
        values = {key: _amount(bar[key], positive=key != "volume") for key in ("open", "high", "low", "close", "volume")}
        return (provider_at.astimezone(zone).date().isoformat() == session
                and provider_at <= aware_datetime(capture["known_at"])
                and values["high"] >= max(values["open"], values["close"], values["low"])
                and values["low"] <= min(values["open"], values["close"]))
    except (KeyError, TypeError, ValueError, IndexError, IOLRestError):
        return False


from rc6_iol_market_gateway import iol_gateway_socket_path
from rc6_iol_market_data import validate_asset_identity
from iol_rest_readonly_rc6 import IOLRestReadOnly,IOLRestError
from iol_shadow_collector_rc6 import RateGovernor,CollectionPolicy
from ak_byma_calendar import es_dia_habil_operativo
assert not es_dia_habil_operativo(now.date())
day=date.fromisoformat(raw["session"])
assert day==latest_complete_session(now)
def observed_cash_references():
    DEFAULT_ROOT = Path("/app/data/market")
    from rc6_fund_nav_history import observed_history
    p=DEFAULT_ROOT/"iol_family_reference_latest.json"
    if not p.is_file() or p.is_symlink() or p.stat().st_size>4*1024**2:
        return dict(state="NO_VERIFICADO")
    data=_read(p)
    assert data.get("real_money_authorized") is False and data.get("decision_effect")=="OBSERVE_ONLY"
    funds=data.get("fci_nav_histories",{})
    counts=Counter()
    for symbol,history in funds.items():
        try:
            output=observed_history(history,symbol,history["currency"],now)
            counts["history_read"]+=1
            counts["marked_friday"]+=int("2026-12-11" in output)
        except (ValueError,TypeError,KeyError,AttributeError):
            counts["history_unverified"]+=1
    books=data.get("cauciones",{})
    return dict(state="OBSERVED",asof=data.get("refreshed_at"),histories=len(funds),nav=dict(counts),
        repo_reference_rows={k:len(books.get(k) or []) for k in ("ARS","USD")},
        trading_authority=False)

try:
    overview=observed_cash_references()
except Exception as exc:
    overview=dict(state="NO_VERIFICADO",failure=type(exc).__name__)
from rc6_iol_eod_catalog import _inventory
from rc6_iol_market_data import MARKETS
from collections import defaultdict
scan,keys=_inventory(path,now,False,Counter())
classes=defaultdict(set)
for symbol,family,market,currency,term in keys:
    classes[(symbol,MARKETS[market])].add((family,currency))
conflicts=Counter()
for key,group in classes.items():
    if len(group)>1:
        conflicts["|".join(sorted({family for family,currency in group}))]+=1
reader=IOLRestReadOnly(iol_gateway_socket_path(path).parent/"rest-session",allow_renew=False,
   governor=RateGovernor(CollectionPolicy(max_calls_per_minute=12,min_interval_seconds=1.25),max_wait_seconds=2.5))
result={}
# Previously independently observed market references. Require a matching catalog key.
samples=[("BMA","ACCIONES"),("AAPL","CEDEARS"),("S29E7","LETRAS"),("YMCJO","OBLIGACIONES"),
    ("GFGC5000DI","OPCIONES"),("MERV","ETFS"),("GFGC4800DI","OPCIONES")]
used=0
for sym,family in samples:
    if used>=6:break
    mkt="BCBA"
    label=sym+"|BCBA"
    group=classes.get((sym,mkt),set())
    match=sorted(k for k in keys if k[:4]==(sym,family,"BYMA","ARS"))
    if len(group)!=1 or not match:
        result[label]=dict(state="NO_UNIQUE_CATALOG_KEY",variants=len(group))
        continue
    used+=1
    target=dict(symbol=sym,market=mkt,keys=[list(k) for k in match])
    entry=raw["entries"].get(label,{})
    response=result[label]={}
    try:
        data=reader.call("get_asset_info",dict(symbol=sym,market=mkt))
        identity=tuple(target["keys"][0])
        validate_asset_identity(data,identity)
        asset={**data,"type":identity[1],"observed_at":datetime.now(timezone.utc).isoformat()}
        wire=read_session_envelope(reader,sym,mkt,day)
        old_hash=entry.get("normalization_diagnostic",entry.get("capture",{})).get("response_sha256")
        response.update(wire_rows=len(wire["bars"]),same_body=old_hash==digest(wire) if old_hash else None)
        for attempt in ("provider_order","reversed"):
            moment=datetime.now(timezone.utc)
            window=dict(wire,bars=wire["bars"][::-1]) if attempt=="reversed" else wire
            selected=market_capture(asset,window,day,received_at=moment,identity=identity)
            assert _valid_capture(selected,target,str(day),moment)
            row=selected["bar"]
            time=int(datetime.fromisoformat(row["provider_bar_at"]).timestamp())
            result_hash=digest([sym,mkt,str(day),time,*[format(Decimal(row[k]).normalize(),"f") for k in ("open","high","low","close","volume")]])
            response[attempt]=dict(comparison=result_hash,method=selected["session_selection"]["method"],
                                    no_authority=selected["readiness"]=="NONE" and not selected["density_authority"])
    except Exception as exc:
        response["hold"]=str(exc) if re.fullmatch("IOL_[A-Z0-9_]{1,70}",str(exc)) else type(exc).__name__
        if getattr(exc,"status_code",None) in (401,403,429) or reader.auth_blocked:break
assert reader.oauth_attempts==0 and reader.wire_attempts<=12
print(json.dumps(dict(page=0,query_only=True,real_orders_sent=0,observed_at_utc=now.isoformat(),
    provider_requests=reader.wire_attempts,oauth_attempts=reader.oauth_attempts,
    installed_policy=info["query_policy"],tested_policy=EOD_QUERY_POLICY,isolated_selector_sha256=CHECKSUM,
    results=result,cash_summary=overview,ambiguities=dict(conflicts),used_for_trading=False),allow_nan=False))
'''
def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if (source/"ops/policy/rc6-iol-daily-reconciliation-v1.json").exists():
        raise ValueError("OLD_POLICY_PRESENT")
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            if manager.check_role(current, role)["State"].get("Running") is not True:
                raise ValueError("ROLE_NOT_RUNNING")
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=50)
            if result.returncode:
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=page['provider_requests'],
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def main():
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3] == "inspect"
    check_continuity = False
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "3e094d97a27b1092a307d5c1a5bf3ed7b07f7833" and coordinates["source_tree"] == "49784ed283f44b7d8c327e947c7a5367f18e8249"
    assert coordinates["source_sha"] == "dbd64c84a287107729885eaeb5b907c6ca1d7dcd" and coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>65536:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

"""Bounded native IOL daily references, separate from local sampled candles.

The API identifies a symbol and market, not a settlement variant or an
exchange-official OHLC series. Native asset metadata supplies family/currency;
none of these receipts grants entry, canonical RAW, or intraday density.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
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
from rc6_iol_daily_bar import (DAILY_BAR_POLICY_VERSION, MAX_DAILY_SOURCE_ROWS, daily_bar_clock,
                               daily_rows_in_window, normalization_diagnostic, valid_daily_selection,
                               valid_normalization_diagnostic)


CAPTURE_SCHEMA = "rc6.iol.daily-eod.capture.v1"
SCHEMA = "rc6.iol.daily-eod.receipt.v1"
SCOPE = "NATIVE_IOL_SYMBOL_MARKET_DAILY"
FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"})
CURRENCIES = frozenset({"ARS", "USD", "USD_MEP", "USD_CCL"})
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,39}\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
MAX_KEYS = 2048
MAX_STEPS = 16
FILE_LIMIT = 4 * 1024 * 1024
RETRY_SECONDS = 30 * 60
EOD_QUERY_POLICY = DAILY_BAR_POLICY_VERSION + ".completed-session-selection.v2"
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


def latest_complete_session(now):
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


def _interval(row):
    intervals = set()
    for key in ("interval", "granularity", "resolution", "timeframe"):
        if key not in row:
            continue
        text = str(row[key]).strip().lower()
        if text in ("d", "1d", "day", "daily"):
            intervals.add("DAILY")
        elif re.fullmatch(r"[1-9][0-9]*(?:s|m|h|sec|min)|intraday|minute|hour", text):
            intervals.add("INTRADAY")
        else:
            raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    if len(intervals) > 1:
        raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
    return next(iter(intervals), None)


def read_session_envelope(client, symbol, market, session):
    """One bounded GET for the completed date. Never search a diagnostic sample."""
    from iol_rest_readonly_rc6 import IOLRestError
    raw = client.read_eod_session(symbol, market, session)
    if len(raw["bars"]) <= MAX_DAILY_SOURCE_ROWS:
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


def _source_close(session, family):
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


@lru_cache(maxsize=1)
def _comparison_file():
    """Reviewed, release-bound hashes only. No prices or runtime data."""
    path = Path(__file__).parent / "ops/policy/rc6-iol-daily-reconciliation-v1.json"
    data = json.loads(path.read_bytes())
    if (data["schema"] != "rc6.iol.daily-comparison.v1" or data["source"] != "IOL_MCP.get_price_history"
            or not isinstance(data["rows"], dict)
            or any(not HASH.fullmatch(value) for value in data["rows"].values())):
        raise ValueError("IOL_EOD_COMPARISON_INVALID")
    return aware_datetime(data["recorded_at"]), data["rows"]


def _comparison(asset, session, at):
    recorded, rows = _comparison_file()
    key = "|".join((asset["symbol"], asset["market"], asset["type"], asset["currency"], session))
    return rows.get(key) if recorded <= at else None


def _bar_hash(asset, session, stamp, row):
    """Match all values at source precision, without rounding a decimal or a clock."""
    if stamp.microsecond:
        return None
    try:
        values = _values(row)
    except ValueError:
        return None

    def canonical(value):
        number = format(value, "f")
        return number.rstrip("0").rstrip(".") if "." in number else number

    return digest([asset["symbol"], asset["market"], session, int(stamp.timestamp()),
                   *(canonical(values[k]) for k in ("open", "high", "low", "close", "volume"))])


def _session_rows(asset, bars, session, at):
    """Separate native summaries from updates, without constructing OHLCV."""
    rows = []
    for row in bars:
        if not isinstance(row, dict):
            raise ValueError("IOL_EOD_BAR_CLOCK_UNVERIFIED")
        if any(key in row and row[key] != expected for key, expected in (
                ("symbol", asset["symbol"]), ("market", "BCBA"), ("currency", asset["currency"]))):
            raise ValueError("IOL_EOD_BAR_IDENTITY_MISMATCH")
        stamp = daily_bar_clock(row)
        if stamp > at:
            raise ValueError("IOL_DAILY_BAR_FUTURE_SOURCE_CLOCK")
        kind = _interval(row)
        if stamp.astimezone(TZ).date() == session:
            rows.append((stamp, kind, row))

    # Keep the existing native daily and equal-duplicate paths and v1 proof.
    # A tagged non-daily record is never a daily candidate.
    declared = [r for _, kind, r in rows if kind == "DAILY"]
    if not rows and len(bars) <= MAX_DAILY_SOURCE_ROWS:
        return bars, None
    comparison = _comparison(asset, session.isoformat(), at)
    if not comparison and not any(kind for _, kind, _ in rows) and len(bars) <= MAX_DAILY_SOURCE_ROWS:
        if len(rows) <= 1:
            return bars, None
        try:
            first = _values(rows[0][2])
            if all(_values(r) == first for _, _, r in rows[1:]):
                return bars, None
        except ValueError:
            pass  # In an update stream, only the daily row must be a full candle.

    if comparison:
        # With e.g. two updates in the same second, neither the time nor
        # the price proves volume. The separate daily read may disambiguate
        # an actual REST row, never supply missing values or replace a GET.
        candidates = [r for stamp, kind, r in rows if kind == ("DAILY" if declared else None)
                      and _bar_hash(asset, session.isoformat(), stamp, r) == comparison]
        if not candidates or (declared and len(declared) != len(candidates)):
            raise ValueError("IOL_EOD_DAILY_COMPARISON_MISMATCH")
        method = "IOL_DAILY_EXACT_MATCH"
    elif declared:
        candidates, method = declared, "EXPLICIT_DAILY"
    elif len(rows) == 1 and rows[0][1] is None:
        candidates, method = [rows[0][2]], "SINGLE_SESSION_ROW"
    else:
        close = _source_close(session, asset["type"])
        candidates, updates = [], []
        for stamp, kind, row in rows:
            if stamp >= close and kind is None:
                candidates.append(row)
            else:
                updates.append((stamp, row))
        if not candidates:
            if any(kind == "INTRADAY" for _, kind, _ in rows):
                raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
            raise ValueError("IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
        if not updates:
            raise ValueError("IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
        # The native summary must cover the observed session, be published
        # after trading, and be distinct from a single trade. Never pick the
        # last row, sum volume, or arbitrate two contradictory summaries.
        value = _values(candidates[0])
        if any(_values(r) != value for r in candidates[1:]):
            raise ValueError("IOL_EOD_CONFLICTING_SAME_SESSION_BARS")
        if (value["volume"] <= 0 or value["high"] == value["low"]
                or any(stamp >= close or not value["low"] <= _amount(r.get("close"), positive=True) <= value["high"]
                       or _amount(r.get("volume")) >= value["volume"] for stamp, r in updates)):
            raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
        for _, update in updates:
            for field in ("open", "high", "low"):
                reported = _amount(update.get(field, 0))
                if reported and not value["low"] <= reported <= value["high"]:
                    raise ValueError("IOL_EOD_GRANULARITY_UNVERIFIED")
        method = "SESSION_SUMMARY"
    if not candidates or len(candidates) > MAX_DAILY_SOURCE_ROWS:
        raise ValueError("IOL_EOD_BAR_COUNT_UNVERIFIED")
    proof = {"policy": EOD_QUERY_POLICY, "method": method, "wire_rows": len(bars),
             "outside_session_rows": len(bars)-len(rows), "excluded_session_rows": len(rows)-len(candidates)}
    if method == "IOL_DAILY_EXACT_MATCH":
        proof["daily_sha256"] = comparison
    return candidates, proof


def _valid_session_selection(proof, selection, bar, asset, session):
    if not isinstance(proof, dict):
        return False
    fields = {"policy", "method", "wire_rows", "outside_session_rows", "excluded_session_rows"}
    if proof.get("method") == "IOL_DAILY_EXACT_MATCH":
        fields.add("daily_sha256")
    if set(proof) != fields:
        return False
    if (proof["policy"] != EOD_QUERY_POLICY or not bar
            or any(type(proof[k]) is not int or not 0 <= proof[k] <= RESPONSE_LIMIT
                   for k in ("wire_rows", "outside_session_rows", "excluded_session_rows"))
            or selection["outside_window_rows"] != 0
            or proof["wire_rows"] != proof["outside_session_rows"] + proof["excluded_session_rows"] + selection["raw_rows"]):
        return False
    if proof["method"] == "SINGLE_SESSION_ROW":
        return selection["raw_rows"] == 1 and proof["excluded_session_rows"] == 0
    if proof["method"] == "IOL_DAILY_EXACT_MATCH":
        source = dict(asset, currency=asset.get("provider_currency", asset["currency"]))
        expected = _comparison(source, session, aware_datetime(asset["known_at"]))
        return (expected is not None and proof["daily_sha256"] == expected
                and _bar_hash(source, session, aware_datetime(bar["provider_bar_at"]), bar) == expected)
    if proof["method"] == "SESSION_SUMMARY":
        return (proof["excluded_session_rows"] > 0 and _amount(bar["volume"]) > 0
                and _amount(bar["high"]) > _amount(bar["low"])
                and aware_datetime(bar["provider_bar_at"]) >= _source_close(date.fromisoformat(session), asset["type"]))
    return proof["method"] == "EXPLICIT_DAILY"


def market_capture(asset, raw, session, *, received_at, identity=None):
    """Normalize only allowlisted native fields after the owner's two GETs."""
    at = aware_datetime(received_at)
    if type(session) is not date or session != latest_complete_session(at):
        raise ValueError("IOL_EOD_SESSION_NOT_COMPLETE")
    if (not isinstance(asset, dict) or not isinstance(raw, dict)
            or not isinstance(asset.get("symbol"), str) or not SYMBOL.fullmatch(asset["symbol"])
            or asset.get("market") != "BCBA" or asset.get("type") not in FAMILIES
            or asset.get("currency") not in CURRENCIES
            or (raw.get("symbol"), raw.get("market")) != (asset["symbol"], "BCBA")
            or raw.get("currency", asset["currency"]) != asset["currency"]):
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
    daily, proof = _session_rows(asset, bars, session, at)
    selected, selection = daily_rows_in_window(daily, session, session, at)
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
    return capture


def receipt_path(database):
    return artifact_root(database) / FILENAME


def _read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("IOL_EOD_RECEIPT_NOT_REGULAR")
        raw = stream.read(FILE_LIMIT + 1)
    if len(raw) > FILE_LIMIT:
        raise ValueError("IOL_EOD_RECEIPT_READ_BUDGET")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("IOL_EOD_RECEIPT_INVALID")
    return value


def _write(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or any(parent.is_symlink() for parent in (path.parent, *path.parent.parents)):
        raise ValueError("IOL_EOD_RECEIPT_ALIAS")
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > FILE_LIMIT:
        raise ValueError("IOL_EOD_RECEIPT_WRITE_BUDGET")
    descriptor, temporary = tempfile.mkstemp(prefix=".iol-eod-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _cohort(database, session):
    """Required business cohort and independent, bounded catalog extension."""
    deadline = time.monotonic() + 2
    start = datetime.combine(date.fromisoformat(session), datetime.min.time(), TZ)
    end = start + timedelta(days=1)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as read:
        read.execute("PRAGMA query_only=ON")
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("BEGIN")
        safety = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if safety != ("PRODUCTION_PAPER", 0) or type(safety[1]) is not int:
            raise ValueError("IOL_EOD_PAPER_SAFETY_REQUIRED")
        dataset = identity_from_connection(read)["dataset_id"]
        tables = {row[0] for row in read.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required, reference = set(), set()
        if "paper_positions" in tables:
            # These positions existed during the completed session, including
            # carry and partials. No arbitrary tail of 128 tickets substitutes
            # for that business denominator.
            rows = read.execute("""SELECT DISTINCT symbol,asset_class,market,currency,settlement
                FROM paper_positions WHERE source='PRODUCTION_PAPER' AND market='BYMA'
                AND julianday(opened_at)<julianday(?)
                AND (closed_at IS NULL OR julianday(closed_at)>=julianday(?))""",
                (end.isoformat(), start.isoformat()))
            required.update(tuple(row) for row in rows)
        if {"paper_positions", "paper_fills"} <= tables:
            rows = read.execute("""SELECT DISTINCT p.symbol,p.asset_class,p.market,p.currency,p.settlement
                FROM paper_fills f JOIN paper_positions p USING(paper_id)
                WHERE f.source='PRODUCTION_PAPER' AND p.source='PRODUCTION_PAPER' AND p.market='BYMA'
                AND julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?)""",
                (start.isoformat(), end.isoformat()))
            required.update(tuple(row) for row in rows)
        catalog_truncated = False
        if "candidate_identity_v2" in tables:
            rows = read.execute("""SELECT ticker,instrument_type,market,currency,settlement FROM candidate_identity_v2
                WHERE can_simulate=1 AND status='AVAILABLE' AND market='BYMA'
                ORDER BY ticker,instrument_type,market,currency,settlement LIMIT ?""", (MAX_KEYS + 1,)).fetchall()
            catalog_truncated = len(rows) > MAX_KEYS
            reference.update(tuple(row) for row in rows[:MAX_KEYS])
    def eligible(key):
        return (key[1] in FAMILIES and key[3] in CURRENCIES and isinstance(key[0], str)
                and SYMBOL.fullmatch(key[0]) is not None)
    required, reference = {k for k in required if eligible(k)}, {k for k in reference if eligible(k)}
    targets = {}
    for key in sorted(required):
        item = targets.setdefault(key[0] + "|BCBA", {"symbol":key[0], "market":"BCBA", "keys":[], "required":True})
        item["keys"].append(list(key))
    required_count = len(targets)
    reference_conflicts = 0
    for key in sorted(reference):
        series = key[0] + "|BCBA"
        if series in targets and targets[series]["required"]:
            # An extension cannot overwrite the identity of business already
            # recorded in the ledger, or add a settlement claim to the bar.
            reference_conflicts += int((key[1], key[3]) not in {(k[1], k[3]) for k in targets[series]["keys"]})
            continue
        if series not in targets and len(targets) >= max(MAX_KEYS, required_count):
            catalog_truncated = True
            continue
        item = targets.setdefault(series, {"symbol":key[0], "market":"BCBA", "keys":[], "required":False})
        item["keys"].append(list(key))
    return dataset, targets, len(required), {
        "obligatory_scope":"OPERATED_OR_MANAGED_COMPLETED_SESSION",
        "required_native_series":required_count, "reference_required_native_series":len(targets)-required_count,
        "reference_catalog_truncated":catalog_truncated,
        "reference_catalog_keys_observed":len(reference), "reference_identity_conflicts":reference_conflicts,
        "reference_scope":"BOUNDED_CATALOG_ELIGIBLE_EXTENSION_ONLY"}


def _valid_capture(capture, target, session, at):
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_data import validate_asset_identity
    fields = CAPTURE_FIELDS | {"response_selection", "source_bar_clocks"}
    venue = {"provider_currency", "related_symbols"}
    if not isinstance(capture, dict) or set(capture) not in (
            CAPTURE_FIELDS, fields, fields | venue, fields | {"session_selection"}, fields | venue | {"session_selection"}):
        return False
    try:
        native = {k: capture[k] for k in ("symbol", "market", "type", "currency")}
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
        bar = capture.get("bar")
        if "response_selection" in capture:
            if not valid_daily_selection(capture["response_selection"], start=session, end=session,
                                         selected_dates=0 if capture.get("state") == "NO_BARS_RETURNED" else 1):
                return False
            if "session_selection" in capture and not _valid_session_selection(
                    capture["session_selection"], capture["response_selection"], bar, capture, session):
                return False
            clocks = capture["source_bar_clocks"]
            if not isinstance(clocks, list) or len(clocks) > MAX_DAILY_SOURCE_ROWS:
                return False
            instants = [aware_datetime(value) for value in clocks]
            if (instants != sorted(set(instants)) or any(stamp > aware_datetime(capture["known_at"])
                    or stamp.astimezone(TZ).date().isoformat() != session for stamp in instants)):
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
        return (provider_at.astimezone(TZ).date().isoformat() == session
                and provider_at <= aware_datetime(capture["known_at"])
                and values["high"] >= max(values["open"], values["close"], values["low"])
                and values["low"] <= min(values["open"], values["close"]))
    except (KeyError, TypeError, ValueError, IndexError, IOLRestError):
        return False


def _collect(*, db_path, now=None, clock=None, client=None, max_steps=MAX_STEPS, budget_seconds=8):
    """Resume native references under the existing owner's budget and checkpoint."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import IOLGatewayReferenceClient

    clock = clock or ((lambda: now) if now is not None else (lambda: datetime.now(timezone.utc)))
    at = aware_datetime(now or clock())
    session = latest_complete_session(at).isoformat()
    if type(max_steps) is not int or not 1 <= max_steps <= MAX_STEPS or not 0 < budget_seconds <= 30:
        raise ValueError("IOL_EOD_BATCH_BOUND_INVALID")
    database = checked_path(db_path)
    before = database.stat()
    dataset, targets, key_count, scope = _cohort(database, session)
    target_hash = digest(targets)
    path = receipt_path(database)
    try:
        previous = _read(path)
    except (OSError, ValueError):
        previous = {}
    keep = (previous.get("schema") == SCHEMA and previous.get("paper_dataset_id") == dataset
            and previous.get("session") == session
            and isinstance(previous.get("entries"), dict) and previous.get("receipt_sha256") == digest(
                {key: value for key, value in previous.items() if key != "receipt_sha256"}))
    entries = {key: value for key, value in previous.get("entries", {}).items() if key in targets} if keep else {}
    deadline, attempted = time.monotonic() + budget_seconds, 0
    for key, target in targets.items():
        if attempted >= max_steps or time.monotonic() >= deadline:
            break
        old = entries.get(key, {})
        if _valid_capture(old.get("capture"), target, session, at):
            capture = old["capture"]
            if capture.get("state") == "NATIVE_BAR_OBSERVED" and capture.get("bar"):
                continue
        try:
            old_parser_failure = (old.get("state") == "HOLD" and old.get("reason") in NORMALIZATION_FAILURES
                                  and old.get("normalization_policy") != DAILY_BAR_POLICY_VERSION)
            old_envelope = (old.get("state") == "HOLD"
                            and old.get("reason") in {"IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED", INTRADAY,
                                                      PREVIOUS_INTRADAY, "IOL_EOD_DAILY_BARS_UNVERIFIED"}
                            and old.get("query_policy") != EOD_QUERY_POLICY)
            if old.get("retry_after") and aware_datetime(old["retry_after"]) > at and not (old_parser_failure or old_envelope):
                continue
        except (TypeError, ValueError):
            pass
        attempted += 1
        if len({(k[1], k[3]) for k in target["keys"]}) != 1:
            entries[key] = {"state": "HOLD", "reason": "IOL_EOD_AMBIGUOUS_NATIVE_IDENTITY",
                            "last_query_at": None}
            continue
        if client is None:
            client = IOLGatewayReferenceClient(database, consumer="collector", allow_renew=True)
        try:
            capture = client.call("get_daily_eod_reference", {
                "symbol": target["symbol"], "market": target["market"], "session": session})
            queried_at = aware_datetime(clock())
            if not _valid_capture(capture, target, session, queried_at):
                raise ValueError("IOL_EOD_CAPTURE_UNVERIFIED")
            entry = {"state": capture["state"], "capture": capture, "capture_sha256": digest(capture),
                     "first_known_at": capture["known_at"], "last_query_at": queried_at.isoformat()}
            record = path.parent / "iol_daily_eod_records" / (entry["capture_sha256"] + ".json")
            if record.exists():
                if _read(record) != capture:
                    raise ValueError("IOL_EOD_IMMUTABLE_RECORD_CHANGED")
            else:
                _write(record, capture)
            if capture["state"] == "NO_BARS_RETURNED":
                entry.update(reason="IOL_EOD_NO_NATIVE_BAR_RETURNED",
                             retry_after=(at + timedelta(seconds=RETRY_SECONDS)).isoformat())
            entries[key] = entry
        except (IOLRestError, OSError, ValueError, sqlite3.Error) as exc:
            reason = str(exc) if re.fullmatch(r"IOL_[A-Z0-9_]{1,100}", str(exc)) else "IOL_EOD_REFERENCE_UNAVAILABLE"
            if reason in {"IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_READ_DEADLINE", "IOL_GATEWAY_SCHEDULER_HOLD"}:
                # Shared source capacity is not a negative observation about
                # this instrument. Retry on the existing next tick, leaving
                # prior records and the remaining keys untouched.
                entries[key] = {"state":"DEFERRED", "reason":reason, "last_query_at":at.isoformat()}
                break
            entries[key] = {"state": "HOLD", "reason": reason, "last_query_at": at.isoformat(),
                           "retry_after": (at + timedelta(seconds=RETRY_SECONDS)).isoformat()}
            if reason in NORMALIZATION_FAILURES:
                entries[key]["normalization_policy"] = DAILY_BAR_POLICY_VERSION
                entries[key]["query_policy"] = EOD_QUERY_POLICY
            diagnostic = getattr(exc, "normalization_diagnostic", None)
            if valid_normalization_diagnostic(diagnostic):
                entries[key]["normalization_diagnostic"] = diagnostic
                specific = diagnostic["specific_validation_reason"]
                if specific in {INTRADAY, PREVIOUS_INTRADAY, "IOL_EOD_DAILY_COMPARISON_MISMATCH",
                                "IOL_EOD_CONFLICTING_SAME_SESSION_BARS",
                                "IOL_EOD_GRANULARITY_UNVERIFIED"}:
                    entries[key]["granularity_hold"] = specific
            if getattr(exc, "status_code", None) in (401, 403, 429) or reason == "IOL_GATEWAY_IPC_UNAVAILABLE":
                break
    at = aware_datetime(clock())
    observed = {key for key, target in targets.items()
                if _valid_capture(entries.get(key, {}).get("capture"), target, session, at)
                and entries[key]["capture"].get("state") == "NATIVE_BAR_OBSERVED"
                and bool(entries[key]["capture"].get("bar"))}
    verified = sum(targets[key]["required"] for key in observed)
    required_count = scope["required_native_series"]
    reasons, reference_reasons = Counter(), Counter()
    for key, target in targets.items():
        if key not in observed:
            counts = reasons if target["required"] else reference_reasons
            counts[entries.get(key, {}).get("reason", "NOT_QUERIED")] += 1
    holds = Counter(entry["granularity_hold"] for entry in entries.values()
                    if entry.get("state") == "HOLD" and entry.get("granularity_hold"))
    payload = {"schema": SCHEMA, "source": "IOL_REST", "scope": SCOPE, "session": session,
        "query_policy": EOD_QUERY_POLICY, "granularity_holds": dict(holds),
        "paper_dataset_id": dataset, "source_cohort_sha256": target_hash,
        "known_at": at.isoformat(), "source_sha": os.getenv("POROTA_BUILD_SHA"),
        "targets": targets, "entries": entries, "target_exact_keys": key_count,
        **scope, "verified_native_series": verified,
        "reference_verified_native_series": len(observed)-verified,
        "coverage_state": "COMPLETE" if verified and verified == required_count else "PARTIAL",
        "reference_coverage_state": "COMPLETE" if len(observed)-verified == scope["reference_required_native_series"] else "PARTIAL",
        "state": "NATIVE_BARS_OBSERVED" if verified else "NO_VERIFICADO",
        "attempted_this_run": attempted, "pending_series": required_count - verified,
        "reason_counts": dict(reasons), "reference_reason_counts": dict(reference_reasons),
        "required_cohort_state": "OPERATED_SERIES" if required_count else "NO_OPERATED_SERIES",
        "settlement": "UNREPORTED", "density_authority": False,
        "all_families_approved": False, "paper_entry_authority": False}
    payload["receipt_sha256"] = digest(payload)
    after = database.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise ValueError("IOL_EOD_DATASET_CHANGED")
    _write(path, payload)
    return {key: value for key, value in payload.items() if key not in {"entries", "targets", "paper_dataset_id"}}


def collect(*, db_path, **kwargs):
    database = checked_path(db_path)
    lock = receipt_path(database).with_suffix(".lock")
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(parent.is_symlink() for parent in (lock.parent, *lock.parent.parents)):
        raise ValueError("IOL_EOD_RECEIPT_ALIAS")
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "r+") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("IOL_EOD_LOCK_UNSAFE")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"schema": SCHEMA, "source": "IOL_REST", "scope": SCOPE,
                    "state": "DEFERRED", "reason": "IOL_EOD_PRODUCER_BUSY", "attempted_this_run": 0}
        return _collect(db_path=database, **kwargs)


def read_receipt(database, at):
    database = checked_path(database)
    now = aware_datetime(at)
    payload = _read(receipt_path(database))
    dataset, current_targets, _, _ = _cohort(database, payload['session'])
    expected = payload.get("receipt_sha256")
    body = {key: value for key, value in payload.items() if key != "receipt_sha256"}
    if (payload.get("schema") != SCHEMA or payload.get("scope") != SCOPE
            or payload.get("source") != "IOL_REST" or payload.get("paper_dataset_id") != dataset
            or payload.get("settlement") != "UNREPORTED" or payload.get("density_authority") is not False
            or payload.get("all_families_approved") is not False or payload.get("paper_entry_authority") is not False
            or digest(body) != expected or payload.get("source_cohort_sha256") != digest(payload.get("targets"))
            or not re.fullmatch(r"[0-9a-f]{40}", str(payload.get("source_sha")))
            or aware_datetime(payload["known_at"]) > now):
        raise ValueError("IOL_EOD_RECEIPT_UNVERIFIED")
    targets, entries = payload.get("targets"), payload.get("entries")
    if (not isinstance(targets, dict) or not isinstance(entries, dict) or not 0 < len(targets) <= MAX_KEYS
            or any(not isinstance(target, dict) or set(target) != {'symbol','market','keys','required'}
                   or type(target['required']) is not bool for target in targets.values())):
        raise ValueError("IOL_EOD_RECEIPT_SCOPE_UNVERIFIED")
    required_scope = lambda rows: {key:target for key,target in rows.items() if target.get('required') is True}
    if required_scope(current_targets) != required_scope(targets):
        raise ValueError("IOL_EOD_REQUIRED_COHORT_CHANGED")
    verified = reference_verified = 0
    required = sum(target.get("required") is True for target in targets.values())
    clocks = []
    for key, target in targets.items():
        entry = entries.get(key, {})
        capture = entry.get("capture")
        if capture is None:
            continue
        if (not _valid_capture(capture, target, payload["session"], aware_datetime(payload["known_at"]))
                or digest(capture) != entry.get("capture_sha256")
                or entry.get("first_known_at") != capture.get("known_at")
                or not aware_datetime(capture["known_at"]) <= aware_datetime(entry["last_query_at"]) <= now):
            raise ValueError("IOL_EOD_CAPTURE_UNVERIFIED")
        if capture.get("state") == "NATIVE_BAR_OBSERVED" and capture.get("bar"):
            if target.get("required") is True:
                verified += 1
                clocks.append(aware_datetime(capture["known_at"]))
            else:
                reference_verified += 1
    complete = "COMPLETE" if verified and verified == required else "PARTIAL"
    if (payload.get("verified_native_series") != verified or payload.get("required_native_series") != required
            or payload.get("reference_verified_native_series") != reference_verified
            or payload.get("reference_required_native_series") != len(targets)-required
            or payload.get("obligatory_scope") != "OPERATED_OR_MANAGED_COMPLETED_SESSION"
            or payload.get("coverage_state") != complete):
        raise ValueError("IOL_EOD_COVERAGE_UNVERIFIED")
    return {key: value for key, value in payload.items() if key not in {"entries", "targets"}} | {
        "source_success_at": max(clocks).isoformat() if clocks else None}


def main():
    from cg_paper_workspace import database_path
    result = collect(db_path=database_path())
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

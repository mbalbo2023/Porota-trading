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
                               KINDS, _kind as _field_kind, bar_interval as _interval,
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
_CHECKED_IDENTITY = frozenset({"symbol", "market", "type", "asset_type", "currency"})
_NATIVE_FIELDS = _CHECKED_IDENTITY | {"instrument_type", "settlement_term", "settlement", "term", "plazo",
    "price_basis", "priceBasis", "adjustment_basis", "adjustmentBasis", "adjusted", "is_adjusted"}
_JSON_TYPES = KINDS - {"OTHER", "ABSENT"}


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


def _native_field_types(raw, selected):
    """Sparse wire types only. ABSENT marks partial presence across selected daily rows."""
    root = {key: _field_kind(raw[key]) for key in _NATIVE_FIELDS if key in raw}
    bars = {}
    for key in _NATIVE_FIELDS:
        kinds = {_field_kind(row[key]) if key in row else "ABSENT" for _, _, row in selected}
        if kinds != {"ABSENT"}:
            bars[key] = sorted(kinds)
    return {"root": root, "selected_bars": bars}


def _valid_native_field_types(profile, count):
    if not isinstance(profile, dict) or set(profile) != {"root", "selected_bars"}:
        return False
    root, bars = profile["root"], profile["selected_bars"]
    if (not isinstance(root, dict) or not {"symbol", "market"} <= root.keys() <= _NATIVE_FIELDS
            or not isinstance(bars, dict) or not bars.keys() <= _NATIVE_FIELDS):
        return False
    for key, kind in root.items():
        if type(kind) is not str or kind not in _JSON_TYPES or key in _CHECKED_IDENTITY and kind != "STRING":
            return False
    for key, kinds in bars.items():
        allowed = {"STRING", "ABSENT"} if key in _CHECKED_IDENTITY else _JSON_TYPES | {"ABSENT"}
        if (not isinstance(kinds, list) or not 1 <= len(kinds) <= min(count, len(allowed))
                or any(type(kind) is not str or kind not in allowed for kind in kinds)
                or kinds == ["ABSENT"] or kinds != sorted(set(kinds))):
            return False
    return True


def _valid_session_selection(proof, selection, bar, asset, session):
    fields = {"policy", "method", "wire_rows", "outside_session_rows", "excluded_session_rows", "result_sha256"}
    if not isinstance(proof, dict) or set(proof) not in (fields, fields | {"native_field_types"}):
        return False
    if "native_field_types" in proof and (asset["market"] != "BCBA" or asset["type"] not in {"ACCIONES", "CEDEARS"}
            or not _valid_native_field_types(proof["native_field_types"], selection["in_window_rows"])):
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
        if asset["market"] == "BCBA" and asset["type"] in {"ACCIONES", "CEDEARS"}:
            proof["native_field_types"] = _native_field_types(raw, selected)
        proof["result_sha256"] = _selection_digest(capture)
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


def _paper_safety_dataset(read):
    safety = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    if safety != ("PRODUCTION_PAPER", 0) or type(safety[1]) is not int:
        raise ValueError("IOL_EOD_PAPER_SAFETY_REQUIRED")
    return identity_from_connection(read)["dataset_id"]


def _probe_paper_dataset(database):
    """No cohort scan when an idle worker cannot resume the existing archive."""
    deadline = time.monotonic() + .2
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as read:
        read.execute("PRAGMA query_only=ON")
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("BEGIN")
        return _paper_safety_dataset(read)


def _cohort(database, session):
    """Required business cohort and independent, bounded catalog extension."""
    deadline = time.monotonic() + 2
    start = datetime.combine(date.fromisoformat(session), datetime.min.time(), TZ)
    end = start + timedelta(days=1)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.2)) as read:
        read.execute("PRAGMA query_only=ON")
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("BEGIN")
        dataset = _paper_safety_dataset(read)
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
                ORDER BY ticker,instrument_type,market,currency,settlement LIMIT ?""", (MAX_STEPS + 1,)).fetchall()
            # Keep a small business reference set stable across retries.
            # A larger one enters the same rotating queue as the inventory.
            # Never pin the first N symbols ahead of all other families.
            catalog_truncated = len(rows) > MAX_STEPS
            if not catalog_truncated:
                reference.update(tuple(row) for row in rows)
    def eligible(keys):
        from rc6_multisource_discovery import canonical_family
        for symbol, raw_family, market, currency, term in keys:
            family = canonical_family(raw_family)
            if (family in FAMILIES and currency in CURRENCIES and isinstance(symbol, str)
                    and SYMBOL.fullmatch(symbol) is not None):
                yield symbol, family, market, currency, term
    required, reference = set(eligible(required)), set(eligible(reference))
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
            if "session_selection" in capture:
                proof = capture["session_selection"]
                # Legacy archives predate selection proofs. A typed wire
                # profile, if present, must also be sealed on archive reads.
                if (not historical or "native_field_types" in proof) and not _valid_session_selection(
                        proof, capture["response_selection"], bar, capture, session):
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


def _first_record(path, original, capture, target, session):
    """Historical provenance only. Called after the new selection succeeded."""
    if not capture.get("bar") or not isinstance(original, str) or not HASH.fullmatch(original):
        return None
    try:
        old = _read(path.parent / "iol_daily_eod_records" / (original + ".json"))
        if (digest(old) == original and old.get("bar")
                and _valid_capture(old, target, session, aware_datetime(capture["known_at"]), historical=True)
                and old["asset_sha256"] == capture["asset_sha256"] and _values(old["bar"]) == _values(capture["bar"])
                and aware_datetime(old["bar"]["provider_bar_at"]) == aware_datetime(capture["bar"]["provider_bar_at"])):
            return old["known_at"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def _shared_pause(payload, at, *, release):
    """An account pause outlives the batch, session and release that saw it."""
    batch = payload.get("batch_diagnostic", {})
    pause = batch.get("resume_after")
    until = aware_datetime(pause) if pause else None
    if until is None or until <= at:
        return None
    status = batch.get("http_status")
    known = aware_datetime(payload["known_at"])
    if (payload.get("source") != "IOL_REST" or payload.get("scope") != SCOPE
            or batch.get("backpressure") is not True or type(status) is not int or status not in (401, 403, 429)
            or known > at or (until - known).total_seconds() > 86400
            or not any(isinstance(row, dict) and row.get("state") == "DEFERRED"
                       and row.get("http_status") == status and row.get("retry_after") == pause
                       for row in payload["entries"].values())):
        raise ValueError("IOL_EOD_SHARED_PAUSE_UNVERIFIED")
    result = dict(state="NOT_DUE", reason="SHARED_COOLDOWN", resume_after=pause, attempted_this_run=0)
    if release:
        # Link the old receipt without reissuing its coverage under a new SHA.
        result.update(state="DEFERRED", schema=SCHEMA, source="IOL_REST", scope=SCOPE,
                      source_sha=os.getenv("POROTA_BUILD_SHA"), observed_at=at.isoformat(), http_status=status,
                      prior_receipt_sha256=payload["receipt_sha256"], prior_source_sha=payload["source_sha"],
                      prior_known_at=payload["known_at"])
    return result


def _resume_pending(payload, at):
    """A deferred read or a due retry still needs a turn after the first sweep."""
    pause = payload.get("batch_diagnostic", {}).get("resume_after")
    if pause and aware_datetime(pause) > at:
        return False
    ext = payload.get("catalog_extension", {})
    if ext.get("state") == "UNVERIFIED":
        # No optional batch was selected. Even a complete fixed cohort
        # must let the idle worker retry the inventory on its next poll.
        return True
    if ext.get("state") == "OBSERVED":
        if ext.get("unqueried") or ext.get("retry_due"):
            return True
        if ext.get("next_retry_at") and aware_datetime(ext["next_retry_at"]) <= at:
            return True
    for label in payload.get("targets", {}):
        entry = payload["entries"].get(label, {})
        if entry.get("state") == "NATIVE_BAR_OBSERVED":
            continue
        if not entry.get("retry_after") or aware_datetime(entry["retry_after"]) <= at:
            return True
    return False


def _catalog_asset_retry(entry, previous, failed_at):
    """Confirm a missing optional asset twice before daily negative caching.

    Catalog.progress already matches the session and full set of identities.
    A previously valid asset, ambiguous legacy error, absent bars, changed
    identity or other incident cannot attest consecutive asset misses.
    """
    if entry.get("http_status") != 404 or entry["reason"] != "IOL_EOD_ASSET_NOT_FOUND":
        return False
    day = failed_at.astimezone(TZ).date()
    if previous is not None and not (len(previous) == 5 and previous[1] == entry["reason"]
                                     and previous[3] == 404):
        return False
    entry["asset_absence_date"] = day.isoformat()
    if previous is None or previous[4] != day.isoformat():
        return False
    # Same next-ART-day boundary as missing native fund identities. A new
    # session or new identity discards this optional checkpoint earlier.
    midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), TZ)
    entry["retry_after"] = max(aware_datetime(entry["retry_after"]), midnight).isoformat()
    return True


def _reference_coverage(verified, selected, extension):
    # Losing the rotating inventory must not turn a partial batch into a
    # successful one simply because the fixed reference rows were retained.
    if not isinstance(extension, dict) or extension.get("state") != "OBSERVED":
        return "NO_VERIFICADO"
    return "COMPLETE" if verified == selected else "PARTIAL"


def _same_dataset_receipt(previous, dataset):
    return (previous.get("schema") == SCHEMA and previous.get("paper_dataset_id") == dataset
            and previous.get("source") == "IOL_REST" and previous.get("scope") == SCOPE
            and isinstance(previous.get("entries"), dict) and previous.get("receipt_sha256") == digest(
                {key: value for key, value in previous.items() if key != "receipt_sha256"}))


def _check_database_inode(database, before):
    after = database.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise ValueError("IOL_EOD_DATASET_CHANGED")


def _collect(*, db_path, now=None, clock=None, client=None, max_steps=MAX_STEPS, budget_seconds=8,
             periodic=False, resume=False):
    """Resume native references under the existing owner's budget and checkpoint."""
    from iol_rest_readonly_rc6 import IOLRestError
    from rc6_iol_market_gateway import DAILY_RATE_CAUSES, IOLGatewayReferenceClient

    clock = clock or ((lambda: now) if now is not None else (lambda: datetime.now(timezone.utc)))
    at = aware_datetime(now or clock())
    session = latest_complete_session(at).isoformat()
    if type(max_steps) is not int or not 1 <= max_steps <= MAX_STEPS or not 0 < budget_seconds <= 30:
        raise ValueError("IOL_EOD_BATCH_BOUND_INVALID")
    database = checked_path(db_path)
    before = database.stat()
    path = receipt_path(database)
    try:
        previous = _read(path)
    except (OSError, ValueError):
        previous = {}

    # The candle idle loop is a follower, not a new archive producer. Old
    # release/session, dry-run, foreign-dataset and shared cooldown receipts
    # cannot authorize a resume. Prove the current SQLite safety/identity
    # first, then leave these receipts untouched without enumerating the
    # historical positions/fills and candidate catalog every idle poll.
    if resume:
        current_dataset = _probe_paper_dataset(database)
        same_dataset = _same_dataset_receipt(previous, current_dataset)
        if same_dataset:
            paused = _shared_pause(previous, at, release=False)
            if paused:
                _check_database_inode(database, before)
                return paused
        if not (same_dataset and previous.get("session") == session
                and previous.get("periodic_archive") is True
                and previous.get("source_sha") == os.environ.get("POROTA_BUILD_SHA")
                and HASH.fullmatch(str(previous.get("receipt_sha256")))
                and previous.get("query_policy") == EOD_QUERY_POLICY
                and aware_datetime(previous["known_at"]) <= at):
            _check_database_inode(database, before)
            return {"state": "NOT_DUE"}

    dataset, targets, key_count, scope = _cohort(database, session)
    # Full cohort uses its own read snapshot. Never cross datasets between
    # the lightweight admission check and that snapshot.
    if resume and dataset != current_dataset:
        raise ValueError("IOL_EOD_DATASET_CHANGED")
    _check_database_inode(database, before)
    same_dataset = _same_dataset_receipt(previous, dataset)
    if same_dataset and not resume:
        paused = _shared_pause(previous, at, release=not periodic)
        if paused:
            return paused
    keep = same_dataset and previous.get("session") == session
    fixed_cohort_sha256 = digest([targets, key_count, scope])
    if resume and not _resume_pending(previous, at):
        # A same-session receipt with no remaining due turn must still
        # reconcile its fixed business denominator. A late fill/position or
        # new small reference cohort may turn a completed batch into pending
        # work. Rotating inventory/readiness never inherits a new authority
        # from this hash; its existing periodic producer remains responsible.
        if previous.get("fixed_cohort_sha256") == fixed_cohort_sha256:
            return {"state": "NOT_DUE"}
    prior = previous["entries"] if keep else {}
    from rc6_iol_eod_catalog import Catalog
    catalog = Catalog(database, at, targets, previous if same_dataset and previous.get(
        "query_policy") == EOD_QUERY_POLICY else {}, min(max_steps, MAX_KEYS-len(targets)),
        include_candidates=scope["reference_catalog_truncated"])
    targets.update(catalog.batch)
    scope["reference_required_native_series"] += len(catalog.batch)
    scope["reference_catalog_truncated"] |= len(catalog.series) > len(catalog.batch) or catalog.state != "OBSERVED"
    target_hash = digest(targets)

    def target_day(key):
        return catalog.sessions[targets[key]["market"]] if key in catalog.batch else session

    entries = {}
    for key, value in prior.items():
        if key not in targets:
            continue
        if "capture" in value:
            if (not _valid_capture(value["capture"], targets[key], target_day(key), at)
                    or digest(value["capture"]) != value.get("capture_sha256")):
                continue
        elif (previous.get("targets", {}).get(key) != targets[key]
              or key in catalog.batch and key not in catalog.progress):
            # A retry clock is scoped to the old identity and session.
            continue
        entries[key] = value
    deadline, attempted = time.monotonic() + budget_seconds, set()
    batch = dict(stop_reason="BATCH_COMPLETE", http_status=None, rate_cause=None, resume_after=None,
                 retried=0, gateway_requests=0, deferred=0, held=0, observed=0, catalog_asset_404_deferred=0,
                 http_status_counts=Counter(), backpressure=False)
    for key, target in targets.items():
        if len(attempted) >= max_steps or time.monotonic() >= deadline:
            batch["stop_reason"] = "STEP_LIMIT" if len(attempted) >= max_steps else "TIME_LIMIT"
            break
        day = target_day(key)
        old = entries.get(key, {})
        if _valid_capture(old.get("capture"), target, day, at):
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
        attempted.add(key)
        batch["retried"] += int(bool(old) or key in catalog.progress)
        if len({(k[1], k[3]) for k in target["keys"]}) != 1:
            entries[key] = {"state": "HOLD", "reason": "IOL_EOD_AMBIGUOUS_NATIVE_IDENTITY",
                            "last_query_at": None, "retry_after": (at + timedelta(seconds=RETRY_SECONDS)).isoformat()}
            continue
        if client is None:
            client = IOLGatewayReferenceClient(database, consumer="collector", allow_renew=True)
        try:
            batch["gateway_requests"] += 1
            capture = client.call("get_daily_eod_reference", {
                "symbol": target["symbol"], "market": target["market"], "session": day})
            queried_at = aware_datetime(clock())
            if not _valid_capture(capture, target, day, queried_at):
                raise ValueError("IOL_EOD_CAPTURE_UNVERIFIED")
            entry = {"state": capture["state"], "capture": capture, "capture_sha256": digest(capture),
                     "first_known_at": capture["known_at"], "last_query_at": queried_at.isoformat()}
            original = prior.get(key, {})
            first_hash = original.get("first_capture_sha256", original.get("capture_sha256"))
            first_known = _first_record(path, first_hash, capture, target, day)
            if first_known:
                entry.update(first_known_at=first_known, first_capture_sha256=first_hash)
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
            status = getattr(exc, "status_code", None)
            if type(status) is not int or not 100 <= status < 600:
                status = None
            failed_at = aware_datetime(clock())
            error = {"reason": reason, "last_query_at": failed_at.isoformat()}
            if status is not None:
                error["http_status"] = status
                batch["http_status_counts"][str(status)] += 1
            if status in (401, 403, 429) or reason in {
                    "IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_READ_DEADLINE", "IOL_GATEWAY_SCHEDULER_HOLD",
                    "IOL_GATEWAY_IPC_UNAVAILABLE", "IOL_GATEWAY_OWNER_CHANGED", "IOL_REST_AUTH_ON_HOLD"}:
                # A shared admission failure is not a negative observation
                # about the instrument. Stop now and yield to the normal poll.
                cause = getattr(exc, "failure_class", None)
                if reason == "IOL_GATEWAY_RATE_HOLD":
                    error["rate_cause"] = cause if isinstance(cause, str) and cause in DAILY_RATE_CAUSES else "UNVERIFIED"
                    error["daily_asset_pending"] = getattr(exc, "daily_asset_pending", None) is True
                    batch["resume_stage"] = "BARS" if error["daily_asset_pending"] else "ASSET"
                if status in (401, 403, 429):
                    retry = getattr(exc, "retry_after", None)
                    delay = retry if type(retry) is int and 0 < retry <= 86400 else RETRY_SECONDS
                    batch["resume_after"] = error["retry_after"] = (failed_at + timedelta(seconds=delay)).isoformat()
                batch.update(stop_reason=reason, http_status=status, rate_cause=error.get("rate_cause"),
                             backpressure=True, wire_budget=getattr(exc, "daily_wire_budget", None))
                entries[key] = {"state": "DEFERRED", **error}
                break
            entries[key] = {"state": "HOLD", **error,
                            "retry_after": (failed_at + timedelta(seconds=RETRY_SECONDS)).isoformat()}
            if key in catalog.batch and _catalog_asset_retry(entries[key], catalog.progress.get(key), failed_at):
                batch["catalog_asset_404_deferred"] += 1
            if reason in NORMALIZATION_FAILURES:
                entries[key]["normalization_policy"] = DAILY_BAR_POLICY_VERSION
                entries[key]["query_policy"] = EOD_QUERY_POLICY
            diagnostic = getattr(exc, "normalization_diagnostic", None)
            if valid_normalization_diagnostic(diagnostic):
                entries[key]["normalization_diagnostic"] = diagnostic
                specific = diagnostic["specific_validation_reason"]
                if specific in {INTRADAY, PREVIOUS_INTRADAY,
                                "IOL_EOD_CONFLICTING_SAME_SESSION_BARS",
                                "IOL_EOD_GRANULARITY_UNVERIFIED"}:
                    entries[key]["granularity_hold"] = specific
    at = aware_datetime(clock())
    observed = {key for key, target in targets.items()
                if _valid_capture(entries.get(key, {}).get("capture"), target, target_day(key), at)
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
    batch["attempted"] = len(attempted)
    batch["observed"] = len(attempted & observed)
    batch["deferred"] = sum(entries[key]["state"] == "DEFERRED" for key in attempted)
    batch["held"] = len(attempted) - batch["observed"] - batch["deferred"]
    batch["catalog_selected"] = len(catalog.batch)
    batch["catalog_attempted"] = len(attempted.intersection(catalog.batch))
    batch["catalog_unattempted"] = len(catalog.batch) - batch["catalog_attempted"]
    checkpoint = catalog.checkpoint(entries, observed, attempted, at)
    extension = checkpoint["catalog_extension"]
    batch["last_family"] = catalog.cursor.get("last")
    batch["next_family"] = extension.get("next_family") if catalog.state == "OBSERVED" else None
    if batch["resume_after"]:
        batch["next_turn"] = "SHARED_COOLDOWN"
    elif not (periodic or resume):
        batch["next_turn"] = "PERIODIC_ARCHIVE_REQUIRED"
    elif batch["backpressure"]:
        batch["next_turn"] = "NEXT_NORMAL_POLL"
    elif catalog.state != "OBSERVED":
        batch["next_turn"] = "NEXT_NORMAL_POLL"
    elif batch["next_family"]:
        batch["next_turn"] = "NEXT_IDLE_BATCH"
    elif extension.get("next_retry_at"):
        batch["next_turn"] = "RETRY_WAIT"
    else:
        batch["next_turn"] = "PERIODIC_ARCHIVE"
    payload = {**checkpoint, "schema": SCHEMA, "source": "IOL_REST", "scope": SCOPE, "session": session,
        "periodic_archive": bool(periodic or resume),
        "query_policy": EOD_QUERY_POLICY, "granularity_holds": dict(holds),
        "paper_dataset_id": dataset, "source_cohort_sha256": target_hash,
        "fixed_cohort_sha256": fixed_cohort_sha256,
        "known_at": at.isoformat(), "source_sha": os.getenv("POROTA_BUILD_SHA"),
        "targets": targets, "entries": entries, "target_exact_keys": key_count,
        **scope, "verified_native_series": verified,
        "reference_verified_native_series": len(observed)-verified,
        "coverage_state": "COMPLETE" if verified and verified == required_count else "PARTIAL",
        "reference_coverage_state": _reference_coverage(
            len(observed)-verified, scope["reference_required_native_series"], extension),
        "state": "NATIVE_BARS_OBSERVED" if verified else "NO_VERIFICADO",
        "attempted_this_run": len(attempted), "batch_diagnostic": batch, "pending_series": required_count - verified,
        "reason_counts": dict(reasons), "reference_reason_counts": dict(reference_reasons),
        "required_cohort_state": "OPERATED_SERIES" if required_count else "NO_OPERATED_SERIES",
        "settlement": "UNREPORTED", "density_authority": False,
        "all_families_approved": False, "paper_entry_authority": False}
    payload["receipt_sha256"] = digest(payload)
    _check_database_inode(database, before)
    _write(path, payload)
    return {key: value for key, value in payload.items() if key not in {"entries", "targets", "paper_dataset_id", "catalog_progress", "catalog_cursor"}}


def resume_references(database, clock, *, client=None):
    """Continue a real periodic archive only while the candle worker is idle.

    Never originate a run from a release check, an old session or a dry run.
    Revalidate under the same nonblocking producer lock. The shared Gateway
    owns authentication, reservations and rate limits for every read.
    """
    now = aware_datetime(clock())
    local = now.astimezone(TZ)
    if (os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST"
            or not re.fullmatch(r"[0-9a-f]{40}", os.getenv("POROTA_BUILD_SHA",""))
            or local.hour >= 23 or local < byma_eod_publication_floor(local)
            or not calendar.es_dia_habil_operativo(local.date())):
        return False
    remaining = (local.replace(hour=23,minute=0,second=0,microsecond=0) - local).total_seconds()
    if remaining <= 5:
        return False
    database = checked_path(database)
    if not receipt_path(database).is_file():
        return False
    result = collect(db_path=database, now=now, clock=clock, client=client, resume=True,
                     budget_seconds=min(8, remaining-5))
    ext = result.get("catalog_extension", {})
    return bool(result.get("attempted_this_run") and not result["batch_diagnostic"]["backpressure"]
                and ext.get("state") == "OBSERVED" and (ext.get("unqueried") or ext.get("retry_due")))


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
    if (payload.get("schema") != SCHEMA or payload.get("scope") != SCOPE or payload.get("query_policy") != EOD_QUERY_POLICY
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
        day = (payload["session"] if target["market"] == "BCBA" else
               latest_complete_session(aware_datetime(payload["known_at"]), target["market"]).isoformat())
        if (not _valid_capture(capture, target, day, aware_datetime(payload["known_at"]))
                or digest(capture) != entry.get("capture_sha256")
                or not entry.get("first_known_at")
                or entry["first_known_at"] != (_first_record(receipt_path(database), entry["first_capture_sha256"],
                    capture, target, day) if "first_capture_sha256" in entry else capture.get("known_at"))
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
    return {key: value for key, value in payload.items() if key not in {"entries", "targets", "catalog_progress", "catalog_cursor"}} | {
        # Compute only after all native captures, identities, counts, clocks and
        # the wire digest passed. Extra catalog pages have a separate lifecycle.
        "required_native_sha256": digest({
            "session": payload["session"], "dataset": dataset, "source": payload["source_sha"],
            "required": {k: [v, entries.get(k)] for k, v in required_scope(targets).items()},
        }),
        "source_success_at": max(clocks).isoformat() if clocks else None,
        "reference_coverage_state": _reference_coverage(
            reference_verified, len(targets)-required, payload.get("catalog_extension"))}


def main():
    from cg_paper_workspace import database_path
    # Dedicated release check has a 30 s deadline. Leave room for the
    # last wire operation and atomic checkpoint. Periodic jobs retain 8 s.
    result = collect(db_path=database_path(), budget_seconds=18)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

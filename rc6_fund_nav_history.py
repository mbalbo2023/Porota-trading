"""Dated FCI closes from the scheduled IOL read-only collector and the frozen class comparison."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ, byma_eod_publication_floor
from iol_rest_readonly_rc6 import CURRENCIES, SYMBOL
from rc6_cafci_fci_reference import FCI_COMPARISON_SHA256, dated_iol_fund_comparison, fund_class_observation
from rc6_iol_daily_bar import (DAILY_BAR_POLICY_VERSION, MAX_DAILY_SOURCE_ROWS, bar_interval, daily_rows_in_window, valid_daily_selection,
                               valid_normalization_diagnostic)


SCHEMA = "rc6.fci.daily-nav-history.v2"
LEGACY_SCHEMA = "rc6.fci.daily-nav-history.v1"
MAX_MARKS = 64
NATIVE_NAV_REFERENCE_POLICY = "LAST_KNOWN_NAV_PAPER_MODEL"
SAME_DAY_NAV_CONFLICT = "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
NAV_CLOCK_REJECTED = "FCI_DAILY_NAV_PROVENANCE_INVALID"
ARCHIVE_FILE = Path(__file__).parent / "reference_data/financial/fci_iol_history_20261205.json"
# The independent IOL receipt is also recorded in the dated IOL/CAFCI comparison.
ARCHIVE_SHA256 = "7a7b28f59c58ff17009bd87205f9af273e2bf2552791c982bebaae8cde64f562"
ARCHIVE_KNOWN_AT = "2026-12-05T14:04:41.031000+00:00"
TERMS_FILE = Path(__file__).parent / "reference_data/financial/fci_cafci_terms_20261204.json"
TERMS_SHA256 = "e242d4e8ba24465857b0f5c2ae969286d14dc0dc5688d8588c8b75cc6f584929"
IOL_REDEMPTION_FILE = Path(__file__).parent / "reference_data/financial/fci_iol_redemption_20261205.json"
IOL_REDEMPTION_SHA256 = "a9c291fff7523fd5b8102e56f8bfa21a9bb88b30e42a88cdb0dc2acd6f406853"
_DECIMAL = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,16})?\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def nav_text(value):
    text = str(value)
    if not _DECIMAL.fullmatch(text) or Decimal(text) <= 0:
        raise ValueError("FCI_DAILY_NAV_INVALID")
    return text


def same_fund_description(first, second):
    return (isinstance(first, str) and isinstance(second, str)
            and first.casefold().split() == second.casefold().split())


def same_day_nav_conflict(read, symbol, currency, at):
    """Recognize a causal normalization failure for this exact native fund."""
    if (not isinstance(read, dict)
            or (read.get("symbol"), read.get("market"), read.get("currency")) != (symbol, "BCBA", currency)
            or (read.get("state"), read.get("stage"), read.get("reason")) != (
                "READ_FAILED", "DAILY_BARS", "IOL_FUND_DAILY_BARS_UNVERIFIED")):
        return False
    diagnostic = read.get("normalization_diagnostic")
    if not valid_normalization_diagnostic(diagnostic) or diagnostic["specific_validation_reason"] != SAME_DAY_NAV_CONFLICT:
        return False
    try:
        return aware_datetime(read["attempted_at"]) <= at
    except (KeyError, TypeError, ValueError):
        return False


_EXACT_CONFLICT_FIELDS = ("symbol", "market", "currency", "attempted_at", "state", "stage",
                          "reason", "requested_valuation_date", "normalization_diagnostic")


def exact_nav_conflict_receipt(read, symbol, currency, day, at):
    """Return an unresolved exact-date conflict, never a NAV/entry authority.

    A transient or empty follow-up can carry the prior negative proof without
    rewriting its attempt clock or mistaking it for the current read's status.
    A conflict on another date is not a veto on this obligation.
    """
    try:
        day = day.isoformat() if type(day) is date else day
        if (not isinstance(day, str) or date.fromisoformat(day).isoformat() != day
                or not isinstance(read, dict)
                or (read.get("symbol"), read.get("market"), read.get("requested_valuation_date"))
                   != (symbol, "BCBA", day)
                or read.get("currency", read.get("requested_currency")) != currency
                or read.get("requested_currency", currency) != currency):
            return None
        attempted = aware_datetime(read["attempted_at"])
        if not valuation_complete(date.fromisoformat(day), attempted) or attempted > at:
            return None
        if same_day_nav_conflict(read, symbol, currency, at):
            proof = read
        else:
            proof = read.get("pending_nav_conflict")
        if (not same_day_nav_conflict(proof, symbol, currency, at)
                or proof.get("requested_valuation_date") != day
                or not valuation_complete(date.fromisoformat(day), aware_datetime(proof["attempted_at"]))
                or aware_datetime(proof["attempted_at"]) > attempted):
            return None
        return {key: proof[key] for key in _EXACT_CONFLICT_FIELDS}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def retain_exact_nav_conflict(prior, read, history, symbol, currency, day, at):
    """Clear attempt-level ambiguity only on a positively verified exact-day reread."""
    conflict = exact_nav_conflict_receipt(prior, symbol, currency, day, at)
    if not conflict or exact_nav_conflict_receipt(read, symbol, currency, day, at):
        return read
    try:
        fresh = ((read.get("symbol"), read.get("market"), read.get("currency")) == (symbol, "BCBA", currency)
                 and read.get("requested_currency", currency) == currency
                 and (read.get("state"), read.get("stage"), read.get("requested_valuation_date")) ==
                 ("BARS_OBSERVED", "DAILY_BARS", day)
                 and (history.get("requested_from"), history.get("requested_to"), history.get("last_read_state"),
                      history.get("last_read_bar_count")) == (day, day, "BARS_OBSERVED", 1)
                 and (read.get("attempted_at"), read.get("response_sha256")) ==
                     (history["last_read_at"], history["last_response_sha256"])
                 and aware_datetime(conflict["attempted_at"]) < aware_datetime(read["attempted_at"]) <= at
                 and day in observed_history(history, symbol, currency, at))
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        fresh = False
    return read if fresh else {**read, "pending_nav_conflict": conflict}


def valid_nav_attempt_kind(stage, state, reason=None):
    """Only publish whitelisted daily rejection codes from verified diagnostics."""
    if reason is not None:
        return ((stage, state) == ("DAILY_BARS", "READ_FAILED") and
                reason in (SAME_DAY_NAV_CONFLICT, NAV_CLOCK_REJECTED))
    return ((stage == "DAILY_BARS" and state in ("BARS_OBSERVED", "NO_BARS_RETURNED", "HISTORY_NOT_FOUND",
                                                "READ_FAILED", "DEFERRED"))
            or (stage == "ASSET_INFO" and state in ("SYMBOL_NOT_FOUND", "READ_FAILED", "DEFERRED")))


def _exact_close_rejected(read, attempted):
    """The collector can reject a normalized history row after the ART date change."""
    if ((read.get("normalization_policy"), read.get("nav_window_policy")) !=
            (DAILY_BAR_POLICY_VERSION, EXACT_NAV_WINDOW_POLICY) or "normalization_diagnostic" in read):
        return False
    day = date.fromisoformat(read["requested_valuation_date"])
    if day.isoformat() != read["requested_valuation_date"] or day >= attempted.astimezone(TZ).date():
        return False
    if "nav_close_rejection" not in read:
        # Prior collector receipts identify the exact failed check but no source time.
        return True
    proof = read["nav_close_rejection"]
    fields = {"valuation_date", "provider_bar_at", "publication_floor", "received_at", "response_sha256"}
    if (not isinstance(proof, dict) or set(proof) not in (fields, fields | {"bar_sha256"})
            or "bar_sha256" in proof and (not isinstance(proof["bar_sha256"], str)
                                          or not _SHA.fullmatch(proof["bar_sha256"]))):
        return False
    native = aware_datetime(proof["provider_bar_at"])
    received = aware_datetime(proof["received_at"])
    floor = byma_eod_publication_floor(day)
    return (proof["valuation_date"] == day.isoformat() and native.astimezone(TZ).date() == day
            and aware_datetime(proof["publication_floor"]) == floor and native < floor <= received <= attempted
            and received.astimezone(TZ).date() > day and isinstance(proof["response_sha256"], str)
            and bool(_SHA.fullmatch(proof["response_sha256"])))


def nav_attempt(read, symbol, currency, at, history):
    """Describe the latest collector attempt separately from the validated history, if any."""
    if (not isinstance(read, dict) or (read.get("symbol"), read.get("market")) != (symbol, "BCBA")
            or not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or currency not in CURRENCIES):
        return {}
    stage, state = read.get("stage"), read.get("state")
    if (not valid_nav_attempt_kind(stage, state)
            or read.get("currency" if stage == "DAILY_BARS" else "requested_currency") != currency
            or read.get("currency", currency) != currency or read.get("requested_currency", currency) != currency):
        return {}
    try:
        stamp = aware_datetime(read["attempted_at"])
        if stamp > at or (history is not None and stamp < aware_datetime(history["last_read_at"])):
            return {}
        if state in ("BARS_OBSERVED", "NO_BARS_RETURNED"):
            if (not history or (state, read["attempted_at"], read["response_sha256"]) !=
                    (history["last_read_state"], history["last_read_at"], history["last_response_sha256"])):
                return {}
        if state == "DEFERRED" and (read.get("scope"), read.get("retry_policy")) != (
                "SHARED_SOURCE", "NEXT_NORMAL_COLLECTOR_TICK"):
            return {}
        result = {"nav_attempt_at": stamp.isoformat(), "nav_attempt_stage": stage, "nav_attempt_state": state}
        if same_day_nav_conflict(read, symbol, currency, at):
            result["nav_attempt_reason"] = SAME_DAY_NAV_CONFLICT
        elif ((stage, state, read.get("reason")) ==
              ("DAILY_BARS", "READ_FAILED", "IOL_FUND_DAILY_BARS_UNVERIFIED")):
            diagnostic = read.get("normalization_diagnostic")
            if (valid_normalization_diagnostic(diagnostic)
                    and diagnostic["specific_validation_reason"] == NAV_CLOCK_REJECTED):
                result["nav_attempt_reason"] = diagnostic["specific_validation_reason"]
        elif ((stage, state, read.get("reason")) == ("DAILY_BARS", "READ_FAILED", NAV_CLOCK_REJECTED)
              and _exact_close_rejected(read, stamp)):
            result["nav_attempt_reason"] = NAV_CLOCK_REJECTED
            if "nav_close_rejection" in read:
                result["nav_attempt_provider_at"] = aware_datetime(read["nav_close_rejection"]["provider_bar_at"]).isoformat()
        if "nav_attempt_reason" in result and read.get("requested_valuation_date"):
            day = date.fromisoformat(read["requested_valuation_date"])
            if valuation_complete(day, stamp):
                result["nav_attempt_valuation_date"] = day.isoformat()
                # Only summarize a complete, verified diagnostic for the exact obligation.
                diagnostic = read.get("normalization_diagnostic", {})
                layout = diagnostic.get("bar_layout", {})
                if (layout.get("truncated") is False and not layout["invalid_clock_rows"]
                        and diagnostic["response_sha256"] and diagnostic["declared_row_count"] == diagnostic["row_count"]
                        == layout["scanned_rows"] == sum(r["rows"] for r in layout["dates"])):
                    matching = [r for r in layout["dates"] if r["valuation_date"] == day.isoformat()]
                    if len(matching) == 1 and matching[0]["rows"] == matching[0].get("before_publication_rows"):
                        result["nav_attempt_preliminary_rows"] = matching[0]["rows"]
        return result
    except (KeyError, TypeError, ValueError, OverflowError):
        return {}


@lru_cache(maxsize=1)
def _iol_redemption_terms():
    raw = IOL_REDEMPTION_FILE.read_bytes()
    if sha256(raw).hexdigest() != IOL_REDEMPTION_SHA256:
        raise ValueError("FCI_IOL_REDEMPTION_PANEL_DIGEST_INVALID")
    panel = json.loads(raw)
    if (panel.get("schema") != "rc6.iol-fund-channel-redemption.v1"
            or not isinstance(panel.get("funds"), dict)
            or panel.get("source_url") != "https://iol.invertironline.com/mercado/cotizaciones/argentina/fondos"):
        raise ValueError("FCI_IOL_REDEMPTION_PANEL_SCHEMA_INVALID")
    aware_datetime(panel["known_at"])
    return panel


def observed_iol_redemption_terms(symbol, currency, at):
    """The exact native symbol's published channel term, from its first receipt.

    A default market settlement in an asset response and a CAFCI class term
    cannot establish the IOL subscription/redemption channel's lead time.
    """
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or currency not in CURRENCIES:
        raise ValueError("FCI_IOL_REDEMPTION_IDENTITY_INVALID")
    panel = _iol_redemption_terms()
    known = aware_datetime(panel["known_at"])
    row = panel["funds"].get(symbol)
    if known > aware_datetime(at) or not isinstance(row, dict) or row.get("currency") != currency:
        return None
    days = row.get("business_days")
    if type(days) is not int or days not in (0, 1, 2):
        raise ValueError("FCI_IOL_REDEMPTION_DAYS_INVALID")
    return {"symbol": symbol, "market": "BCBA", "currency": currency, "business_days": days,
            "source": "IOL_PUBLIC_CHANNEL_DATED", "known_at": known.isoformat(),
            "source_reference": panel["source_url"], "source_sha256": IOL_REDEMPTION_SHA256}


def business_date(day, sessions):
    """Advance (or look back) across only audited local settlement days."""
    direction = 1 if sessions >= 0 else -1
    for _ in range(abs(sessions)):
        for _ in range(32):
            day += timedelta(days=direction)
            if day.year not in ANIOS_AUDITADOS:
                raise ValueError("FCI_SETTLEMENT_CALENDAR_UNKNOWN")
            if es_dia_habil_operativo(day):
                break
        else:
            raise ValueError("FCI_SETTLEMENT_CALENDAR_UNKNOWN")
    return day


@lru_cache(maxsize=1)
def frozen_class_terms():
    raw = TERMS_FILE.read_bytes()
    if sha256(raw).hexdigest() != TERMS_SHA256:
        raise ValueError("FCI_DATED_CLASS_TERMS_DIGEST_MISMATCH")
    terms = json.loads(raw)
    comparison = dated_iol_fund_comparison()
    if (terms["schema"] != "rc6.cafci-shadow-terms.v1" or terms["source_sha256"] != comparison["cafci_sha256"]
            or terms["known_at"] != comparison["cafci_known_at"] or terms["report_date"] != comparison["report_date"]):
        raise ValueError("FCI_DATED_CLASS_TERMS_SOURCE_MISMATCH")
    return terms


@lru_cache(maxsize=1)
def _frozen_native_rows():
    rows = json.loads(ARCHIVE_FILE.read_bytes())
    if digest(rows) != ARCHIVE_SHA256:
        raise ValueError("FCI_DATED_BROKER_HISTORY_DIGEST_MISMATCH")
    return rows


@lru_cache(maxsize=1)
def frozen_native_assets():
    return {row["symbol"]: {"currency": row["currency"], "description": row["description"]}
            for row in _frozen_native_rows()}


@lru_cache(maxsize=1)
def frozen_histories():
    """Native IOL history, including successful empty responses, with its own first receipt."""
    try:
        comparison = dated_iol_fund_comparison()
    except (OSError, KeyError, TypeError, ValueError):
        comparison = {}
    if comparison and (comparison["broker_observation_sha256"], comparison["broker_known_at"]) != (ARCHIVE_SHA256, ARCHIVE_KNOWN_AT):
        raise ValueError("FCI_DATED_BROKER_RECEIPT_MISMATCH")
    series = {}
    for row in _frozen_native_rows():
        symbol, currency = row["symbol"], row["currency"]
        marks = {}
        for bar in row["bars"]:
            day = bar["date"]
            if day in marks:
                raise ValueError("FCI_DUPLICATE_ARCHIVE_VALUATION_DATE")
            marks[day] = {"valuation_date": day, "nav": nav_text(bar["close"]), "known_at": ARCHIVE_KNOWN_AT,
                          "reference": f"{ARCHIVE_SHA256}:{symbol}:{day}"}
        match = (fund_class_observation(symbol, currency, comparison["known_at"], broker_description=row["description"])
                 if comparison else None)
        if match and (Decimal(marks[comparison["previous_date"]]["nav"]) != Decimal(match["previous_nav"]) or
                      Decimal(marks[comparison["report_date"]]["nav"]) != Decimal(match["nav"])):
            raise ValueError("FCI_DATED_CLASS_COMPARISON_MISMATCH")
        series[symbol] = marks
    return series


def valuation_complete(day, at):
    """Earliest local attempt for a same-date read. It never proves an IOL publication."""
    local = at.astimezone(TZ)
    return day < local.date() or (
        day == local.date() and day.year in ANIOS_AUDITADOS
        and es_dia_habil_operativo(day) and local >= byma_eod_publication_floor(day)
    )


def valid_nav_clock(day, native, known):
    """Keep the source clock and first receipt causal, including on valuation day."""
    return (day == native.astimezone(TZ).date() and native <= known
            and (day < known.astimezone(TZ).date() or valuation_complete(day, native)))


def nav_bar_digest(symbol, currency, mark):
    """Bind the selected IOL bar independently of padding or decimal formatting."""
    return digest([symbol, "BCBA", "FCI", currency, mark["valuation_date"],
                   aware_datetime(mark["provider_bar_at"]).astimezone(timezone.utc).isoformat(),
                   Decimal(nav_text(mark["nav"])).as_integer_ratio()])


def valid_nav_confirmation(symbol, currency, mark):
    """Verify a repeated early-stamped daily value on cache read and ledger replay."""
    if "nav_confirmation" not in mark:
        return True  # Ordinary marks and immutable prior releases.
    try:
        proof = mark["nav_confirmation"]
        if not isinstance(proof, dict) or set(proof) != {
                "first_received_at", "first_response_sha256", "bar_sha256", "match"}:
            return False
        day = date.fromisoformat(mark["valuation_date"])
        native = aware_datetime(mark["provider_bar_at"])
        first = aware_datetime(proof["first_received_at"])
        response = proof["first_response_sha256"]
        return (day.year in ANIOS_AUDITADOS and es_dia_habil_operativo(day)
                and native.astimezone(TZ).date() == day < first.astimezone(TZ).date()
                and native < byma_eod_publication_floor(day) and first < aware_datetime(mark["known_at"])
                and type(mark["equivalent_source_rows"]) is int and mark["equivalent_source_rows"] == 1
                and mark["provider_bar_clocks"] == [mark["provider_bar_at"]]
                and isinstance(response, str) and bool(_SHA.fullmatch(response))
                and proof["bar_sha256"] == nav_bar_digest(symbol, currency, mark)
                and (proof["match"] == "DAILY_BAR" or proof["match"] == "EXACT_RESPONSE"
                     and mark["reference"] == f"{response}:{symbol}:{day}"))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


def confirm_historical_nav(prior, symbol, currency, mark):
    """A second exact-day GET can confirm a pre-floor bar only after the date ends.

    Release 298 stored the digest of the full response. Its first observation
    is usable only with an identical response. New receipts also bind the bar,
    so changing out-of-window dates cannot block an unchanged valuation.
    """
    received = aware_datetime(mark["known_at"])
    attempt = nav_attempt(prior, symbol, currency, received, None)
    if (attempt.get("nav_attempt_valuation_date") != mark["valuation_date"]
            or attempt.get("nav_attempt_reason") != NAV_CLOCK_REJECTED
            or not attempt.get("nav_attempt_provider_at")
            or aware_datetime(attempt["nav_attempt_provider_at"]) != aware_datetime(mark["provider_bar_at"])
            or aware_datetime(attempt["nav_attempt_at"]) >= received):
        return None
    previous = prior["nav_close_rejection"]
    proof = {"first_received_at": previous["received_at"], "first_response_sha256": previous["response_sha256"],
             "bar_sha256": previous.get("bar_sha256", nav_bar_digest(symbol, currency, mark)),
             "match": "DAILY_BAR" if "bar_sha256" in previous else "EXACT_RESPONSE"}
    confirmed = {**mark, "nav_confirmation": proof}
    return confirmed if valid_nav_confirmation(symbol, currency, confirmed) else None


EXACT_NAV_WINDOW_POLICY = "rc6.fci.exact-valuation-window.v1"


def exact_closing_rows(rows, start, end, selection):
    """When an exact response contains final rows, exclude its intraday snapshots."""
    if start != end:
        return rows, selection, []
    closing = [row for row in rows if valuation_complete(end, row[1])]
    if not closing or len(closing) == len(rows):
        return rows, selection, []
    provisional = sorted(stamp.isoformat() for _, stamp, _ in rows
                         if not valuation_complete(end, stamp))
    return closing, {**selection, "in_window_rows": len(closing),
                     "equivalent_rows_coalesced": len(closing) - 1}, provisional


def market_capture(asset, raw, start, end, *, received_at):
    """Normalize a completed daily bar after a native fund master-data read."""
    def fund_type(row):
        # The family classifier also groups foreign funds. A domestic NAV
        # receipt requires the provider's domestic identity at both levels.
        return all(str(row[k]).strip().upper() in {"FCI", "FONDO COMÚN DE INVERSIÓN", "FDOS.INV"}
                   for k in ("type", "asset_type") if k in row)

    at = aware_datetime(received_at)
    symbol, currency = asset["symbol"], asset["currency"]
    if ((asset["type"], asset["market"]) != ("FCI", "BCBA") or not isinstance(raw, dict)
            or not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or currency not in CURRENCIES
            or (raw.get("symbol"), raw.get("market")) != (symbol, "BCBA")
            or raw.get("currency", currency) != currency or not fund_type(raw)):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_MISMATCH")
    if (not isinstance(raw.get("bars"), list) or type(raw.get("total_bars")) is not int or raw["total_bars"] != len(raw["bars"])
            or not 0 <= (end - start).days <= 14 or not valuation_complete(end, at)
            or (end == at.astimezone(TZ).date() and start != end)
            or len(raw["bars"]) > MAX_DAILY_SOURCE_ROWS):
        raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID")
    response_sha = digest(raw)
    # Validate identities across the full envelope, including rows outside
    # the requested dates. Window padding cannot conceal another instrument.
    for bar in raw["bars"]:
        if not isinstance(bar, dict):
            raise ValueError("FCI_DAILY_BAR_CLOCK_UNVERIFIED")
        if not fund_type(bar) or any(key in bar and bar[key] != expected for key, expected in (
                ("symbol", symbol), ("market", "BCBA"), ("currency", currency))):
            raise ValueError("FCI_DAILY_BAR_IDENTITY_MISMATCH")
    selected, selection = daily_rows_in_window(raw["bars"], start, end, at)
    if bar_interval(raw) == "INTRADAY":
        raise ValueError("FCI_DAILY_NAV_INTERVAL_INVALID")
    intraday = [stamp.isoformat() for _, stamp, row in selected if bar_interval(row) == "INTRADAY"]
    if intraday:
        daily = [item for item in selected if bar_interval(item[2]) != "INTRADAY"]
        if {item[0] for item in daily} != {item[0] for item in selected}:
            raise ValueError("FCI_DAILY_NAV_INTERVAL_INVALID")
        selection.update(in_window_rows=len(daily), equivalent_rows_coalesced=
                         len(daily)-selection["unique_selected_dates"])
        selected = daily
    selected, selection, provisional = exact_closing_rows(selected, start, end, selection)
    for record in [raw, *(row for _, _, row in selected)]:
        if (record.get("is_final", True) is not True or record.get("is_provisional", False) is not False
                or record.get("provisional", False) is not False or record.get("is_partial", False) is not False):
            raise ValueError(NAV_CLOCK_REJECTED)
    groups = {}
    for key, native, bar in selected:
        if not valid_nav_clock(date.fromisoformat(key), native, at):
            raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
        value = nav_text(bar["close"])
        # Keep a representation actually received with the earliest clock.
        # A lexical tie-break only applies after checking economic equality.
        candidate = (native, value)
        group = groups.setdefault(key, {"representative": candidate, "clocks": set(), "rows": 0})
        if Decimal(group["representative"][1]) != Decimal(value):
            raise ValueError(SAME_DAY_NAV_CONFLICT)
        group["representative"] = min(group["representative"], candidate)
        group["clocks"].add(native)
        group["rows"] += 1
    marks = {}
    for key, group in sorted(groups.items()):
        clocks = [stamp.isoformat() for stamp in sorted(group["clocks"])]
        marks[key] = {"valuation_date": key, "nav": group["representative"][1], "provider_bar_at": clocks[0],
                      "provider_bar_clocks": clocks, "equivalent_source_rows": group["rows"],
                      "known_at": at.isoformat(), "reference": f"{response_sha}:{symbol}:{key}"}
    description = asset.get("description") if isinstance(asset.get("description"), str) else ""
    # The optional comparison returns None when its static receipt, date or class is unavailable.
    match = fund_class_observation(symbol, currency, at, broker_description=description)
    discarded = {"provisional_provider_clocks": provisional, "nav_window_policy": EXACT_NAV_WINDOW_POLICY} if provisional else {}
    if intraday:
        discarded["intraday_provider_clocks"] = sorted(intraday)
    return {"schema": SCHEMA, "source": "IOL_REST", "symbol": symbol, "market": "BCBA", "currency": currency,
            "asset_type": "FCI", "cafci_class_id": match["cafci_class_id"] if match else None,
            "class_match_sha256": FCI_COMPARISON_SHA256 if match else None,
            "broker_description": description, "last_read_at": at.isoformat(),
            "last_read_state": "BARS_OBSERVED" if marks else "NO_BARS_RETURNED",
            "last_read_bar_count": len(marks), "last_response_sha256": response_sha,
            "requested_from": start.isoformat(), "requested_to": end.isoformat(), "response_selection": selection,
            "marks": marks, **discarded}


def required_valuation_date(at):
    """Conservative PAPER requirement under the audited BYMA settlement model."""
    day = aware_datetime(at).astimezone(TZ).date()
    if day.year not in ANIOS_AUDITADOS:
        raise ValueError("FCI_SETTLEMENT_CALENDAR_UNKNOWN")
    return business_date(day, -1)


def _canonical_nav_date(key):
    try:
        day = date.fromisoformat(key)
        if type(key) is str and key == day.isoformat():
            return day
    except (TypeError, ValueError):
        pass
    # Python's ISO parser also accepts week dates and YYYYMMDD. The ledger
    # key/reference and the ordering contract both use YYYY-MM-DD only.
    raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")


def latest_eligible_nav(marks, at, *, minimum_date=None):
    """Select one causal native NAV above the settlement model's age floor.

    Consumers first use observed_history to verify exact symbol/currency and
    capture provenance. This shared selection still checks valuation/knowledge
    clocks and known conflicts, so a newer nonsettlement-date NAV never needs
    an artificial bar on the BYMA floor, or a same-day/future substitute.
    """
    at = aware_datetime(at)
    floor = required_valuation_date(at)
    if minimum_date is not None:
        if type(minimum_date) is not date:
            raise ValueError("FCI_NAV_REFERENCE_FLOOR_INVALID")
        floor = max(floor, minimum_date)
    today = at.astimezone(TZ).date()
    eligible = []
    for key, mark in marks.items():
        day = _canonical_nav_date(key)
        known, native = aware_datetime(mark["known_at"]), aware_datetime(mark["provider_bar_at"])
        if (mark["valuation_date"] != key or native.astimezone(TZ).date() != day or native > known):
            raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
        nav_text(mark["nav"])
        conflict = mark.get("conflict_known_at")
        if (floor <= day < today and known <= at
                and (not conflict or aware_datetime(conflict) > at)):
            eligible.append(key)
    return marks[max(eligible)] if eligible else None


def daily_read_due(history, now):
    now = aware_datetime(now)
    required_valuation_date(now)  # Keep the audited-calendar guard on empty history.
    if not history:
        return True
    last = aware_datetime(history["last_read_at"])
    day = now.astimezone(TZ).date()
    if last > now:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_REWIND")
    marks = observed_history(history, history["symbol"], history["currency"], now)
    if latest_eligible_nav(marks, now) is not None:
        return False
    return (last.astimezone(TZ).date() < day or
            (now - last).total_seconds() >= 3600)


def _validate_fresh_capture(capture, read_at):
    # A retained cache can legitimately contain older marks from earlier
    # responses, including after a successful empty read. A fresh v2 gateway
    # capture cannot: its marks must bind to this exact read and request.
    if capture["schema"] != SCHEMA:
        return  # Retain the historical v1 exact-class compatibility path.
    try:
        start = _canonical_nav_date(capture["requested_from"])
        end = _canonical_nav_date(capture["requested_to"])
        if (not 0 <= (end - start).days <= 14 or not valuation_complete(end, read_at)
                or (end == read_at.astimezone(TZ).date() and start != end)
                or capture["last_read_bar_count"] != len(capture["marks"])
                or any(not start <= _canonical_nav_date(key) <= end for key in capture["marks"])):
            raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID")
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("FCI_DAILY_HISTORY_WINDOW_OR_COUNT_INVALID") from None
    response = capture["last_response_sha256"]
    if not isinstance(response, str):
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")
    for key, mark in capture["marks"].items():
        if (aware_datetime(mark["known_at"]) != read_at
                or mark["reference"] != f'{response}:{capture["symbol"]}:{key}'
                or "conflict_known_at" in mark or "conflicting_reference" in mark):
            raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")


def merge_history(previous, capture):
    """Keep first knowledge per dated NAV. Expose a later conflicting close without picking either."""
    identity = ("source", "symbol", "market", "currency")
    if previous:
        old_class, new_class = previous.get("cafci_class_id"), capture.get("cafci_class_id")
        if (any(previous.get(k) != capture[k] for k in identity)
                or not same_fund_description(previous.get("broker_description"), capture.get("broker_description"))
                or (old_class is not None and new_class is not None and old_class != new_class)):
            raise ValueError("FCI_DAILY_HISTORY_IDENTITY_CHANGED")
    current_at = aware_datetime(capture["last_read_at"])
    if previous and aware_datetime(previous["last_read_at"]) > current_at:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_REWIND")
    observed_history(capture, capture["symbol"], capture["currency"], current_at)
    _validate_fresh_capture(capture, current_at)
    if previous:
        observed_history(previous, capture["symbol"], capture["currency"], current_at)
    marks = dict(previous["marks"]) if previous else {}
    archive = {}
    try:
        asset = frozen_native_assets().get(capture["symbol"], {})
        if (asset.get("currency") == capture["currency"]
                and same_fund_description(asset.get("description"), capture["broker_description"])):
            archive = frozen_histories().get(capture["symbol"], {})
    except (ValueError, OSError, TypeError, KeyError):
        pass  # Native marks remain usable when the optional archive is unavailable.
    for key, new in capture["marks"].items():
        old = marks.get(key)
        if not old:
            marks[key] = new
            if key in archive and Decimal(archive[key]["nav"]) != Decimal(new["nav"]):
                conflict_at = max(aware_datetime(archive[key]["known_at"]), aware_datetime(new["known_at"]))
                marks[key] = {**new, "conflict_known_at": conflict_at.isoformat(), "conflicting_reference": archive[key]["reference"]}
        elif Decimal(old["nav"]) != Decimal(new["nav"]) and "conflict_known_at" not in old:
            marks[key] = {**old, "conflict_known_at": new["known_at"], "conflicting_reference": new["reference"]}
    return {**capture, "marks": {k: marks[k] for k in sorted(marks)[-MAX_MARKS:]}}


def observed_history(history, symbol, currency, at):
    """Read the local typed history at the worker cutoff. Envelope refresh never dates a NAV."""
    if (not isinstance(history, dict) or history.get("schema") not in (SCHEMA, LEGACY_SCHEMA) or history.get("source") != "IOL_REST"
            or (history.get("symbol"), history.get("currency"), history.get("market")) != (symbol, currency, "BCBA")
            or not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or currency not in CURRENCIES
            or not isinstance(history.get("broker_description"), str)):
        raise ValueError("FCI_DAILY_HISTORY_IDENTITY_OR_SOURCE_MISMATCH")
    read_at, marks = aware_datetime(history["last_read_at"]), history["marks"]
    if read_at > at or not isinstance(marks, dict) or len(marks) > MAX_MARKS:
        raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")
    if history["schema"] == LEGACY_SCHEMA:
        # A v1 series was emitted only for an attested class. A v1 object missing
        # that proof cannot masquerade as a new unclassified native observation.
        old_class = history.get("cafci_class_id")
        if (type(old_class) is not int or old_class <= 0
                or history.get("class_match_sha256") != FCI_COMPARISON_SHA256):
            raise ValueError("FCI_DAILY_CLASS_IDENTITY_MISMATCH")
    else:
        count = history.get("last_read_bar_count")
        if (history.get("asset_type") != "FCI" or type(count) is not int or not 0 <= count <= MAX_MARKS
                or history.get("last_read_state") != ("BARS_OBSERVED" if count else "NO_BARS_RETURNED")
                or not _SHA.fullmatch(str(history.get("last_response_sha256", "")))):
            raise ValueError("FCI_DAILY_HISTORY_CAPTURE_INVALID")
        selection = history.get("response_selection")
        provisional = history.get("provisional_provider_clocks", [])
        if not isinstance(provisional, list) or len(provisional) >= MAX_DAILY_SOURCE_ROWS:
            raise ValueError("FCI_NAV_PROVISIONAL_CLOCKS_INVALID")
        if provisional:
            day = date.fromisoformat(history["requested_from"])
            clocks = [aware_datetime(clock) for clock in provisional]
            if (history.get("nav_window_policy") != EXACT_NAV_WINDOW_POLICY or history["requested_to"] != day.isoformat()
                    or selection is None or count != 1
                    or any(clock.astimezone(TZ).date() != day or clock > read_at
                           or valuation_complete(day, clock) for clock in clocks)):
                raise ValueError("FCI_NAV_PROVISIONAL_CLOCKS_INVALID")
        intraday = history.get("intraday_provider_clocks", [])
        if not isinstance(intraday, list) or len(intraday) >= MAX_DAILY_SOURCE_ROWS:
            raise ValueError("FCI_DAILY_NAV_INTERVAL_INVALID")
        if intraday and (not selection or not count or any(aware_datetime(c) > read_at or
                not history["requested_from"] <= aware_datetime(c).astimezone(TZ).date().isoformat()
                <= history["requested_to"] for c in intraday)):
            raise ValueError("FCI_DAILY_NAV_INTERVAL_INVALID")
        if selection is not None and not valid_daily_selection(selection, start=history.get("requested_from"),
                end=history.get("requested_to"), selected_dates=count, provisional_rows=len(provisional)+len(intraday)):
            raise ValueError("FCI_DAILY_HISTORY_SELECTION_INVALID")
    output = {}
    for key, mark in marks.items():
        day = _canonical_nav_date(key)
        known, native = aware_datetime(mark["known_at"]), aware_datetime(mark["provider_bar_at"])
        pieces = mark["reference"].split(":")
        if (pieces[1:] != [symbol, key] or not _SHA.fullmatch(pieces[0]) or mark["valuation_date"] != key
                or not valid_nav_clock(day, native, known) or known > read_at
                or not valid_nav_confirmation(symbol, currency, mark)):
            raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
        nav_text(mark["nav"])
        if "provider_bar_clocks" in mark or "equivalent_source_rows" in mark:
            clocks, rows = mark.get("provider_bar_clocks"), mark.get("equivalent_source_rows")
            if (not isinstance(clocks, list) or not 1 <= len(clocks) <= MAX_DAILY_SOURCE_ROWS
                    or type(rows) is not int or not len(clocks) <= rows <= MAX_DAILY_SOURCE_ROWS):
                raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
            instants = [aware_datetime(value) for value in clocks]
            if (instants != sorted(set(instants)) or instants[0] != native
                    or any(stamp > known or stamp.astimezone(TZ).date() != day for stamp in instants)):
                raise ValueError("FCI_DAILY_NAV_PROVENANCE_INVALID")
        conflict = mark.get("conflict_known_at")
        if conflict and aware_datetime(conflict) <= at:
            continue
        output[key] = mark
    return output

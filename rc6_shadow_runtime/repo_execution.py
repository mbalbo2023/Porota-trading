"""SHADOW colocadora decisions using the worker's market cache and case journal."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from ak_byma_calendar import es_dia_habil_operativo
from bs_instrument_contracts import aware_datetime, decimal_value
from bt_caucion_paper import CaucionOffer, TZ, caucion_cash_amounts, money
from df_caucion_end_of_day_sweep_hf6 import plan_sweep
from rc6_caucion_horizon import compare_terms, reference_deadline as _deadline
from rc6_caucion_repo_book import MAX_BOOK_AGE_SECONDS, reference_maximum
from rc6_cauciones_contract import (COLOCADORA_CLOSE, COLOCADORA_OPEN, gross_interest,
                                    parse_ticker, theoretical_liquidity_date)


FAMILY = "CAUCIONES"
# Separate scenario balances in their own currency. No FX conversion or broker funds.
FUNDING = {"ARS": (Decimal("200000"), Decimal("100000")),
           "USD": (Decimal("2000"), Decimal("1000"))}
PREFIX = {"ARS": "PESOS", "USD": "DOLAR"}
PARTICIPATION = Decimal("0.10")
ARCHIVE = "docs/audit/ws14_iol_mcp_sanitized_evidence.json"
ARCHIVE_SHA256 = "554c8e2e92327e8fd08f5e5abd807d7eda0f6e2f23e49893e6f8c5f07abc0b20"
IOL_TARIFF_URL = "https://www.invertironline.com/servicios/tarifas"
TARIFF_OBSERVED_AT = datetime.fromisoformat("2026-12-05T16:09:50+00:00")
IOL_COMMISSION_PCT = {"ARS": Decimal("1.8"), "USD": Decimal("0.4")}


class _Hold(ValueError):
    pass


def _amount(value, reason):
    try:
        return decimal_value(value, reason, positive=True)
    except ValueError:
        raise _Hold(reason) from None


def _clock(value, reason):
    try:
        return aware_datetime(value).astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise _Hold(reason) from None


def _hold(currency, reason, *, instrument=None, reference=None, observed=None):
    return {"family": FAMILY, "currency": currency, "instrument": instrument or FAMILY,
            "state": "HOLD", "reason": reason, "reference": reference or f"REPO:{currency}:{reason}",
            "source_at": observed.isoformat() if observed else None}


def _fees(currency, ticker, amount, rate, days):
    # IOL supplies its own minimum. A PPI amount validator must not impose
    # PPI's 100,000 ARS floor while calculating the IOL public fee model.
    identity = parse_ticker(ticker)
    if identity.currency_prefix != PREFIX[currency] or identity.term_days != days:
        raise _Hold("REPO_TERM_IDENTITY_UNVERIFIED")
    gross = money(gross_interest(amount, rate, days))
    commission = gross_interest(amount, IOL_COMMISSION_PCT[currency], days)
    # IOL publishes one combined charge at 0.045% per 90 days. Model its base
    # conservatively at maturity value and VAT at 21% on both taxable items.
    rights = (amount + gross) * Decimal("0.00045") * days / 90
    fees = money((commission + rights) * Decimal("1.21"))
    return fees, {
        "cost_model": "IOL_PUBLIC_COLOCADORA_CEILING_V1", "cost_source_url": IOL_TARIFF_URL,
        "cost_observed_at": TARIFF_OBSERVED_AT.isoformat(),
        "commission_annual_percent": str(IOL_COMMISSION_PCT[currency]), "commission_basis": "PRINCIPAL_ACT_365",
        "market_rights_90_day_percent": "0.045", "market_rights_basis": "MODELED_MATURITY_VALUE_ACT_90",
        "vat_percent": "21", "vat_basis": "COMMISSION_AND_MARKET_RIGHTS", "rounding": "TOTAL_HALF_UP_CENTS",
        "unverified_costs": ["ACCOUNT_SPECIFIC_CUSTODY_OR_OTHER_CHARGES"]}


def _plan(offers, at, currency, participation, deadline):
    funds, reserve = FUNDING[currency]
    start = at.astimezone(TZ).date()
    return plan_sweep(
        offers=offers, currency=currency, as_of=at, available_cash=funds,
        required_reserve=reserve, maximum_principal=funds - reserve,
        sweep_start_at=datetime.combine(start, COLOCADORA_OPEN, TZ),
        order_cutoff_at=datetime.combine(start, COLOCADORA_CLOSE, TZ),
        liquidity_deadline=deadline, schedule_source="SHADOW_COLOCADORA_SESSION",
        participation=participation, max_quote_age_seconds=MAX_BOOK_AGE_SECONDS,
    )


def _allocation(currency, days, due, rate, minimum, capacity, observation, entry, *,
                basis, reference, provenance, maximum=None):
    ticker = PREFIX[currency] + str(days)
    funds, reserve = FUNDING[currency]
    start = observation.astimezone(TZ).date()
    if (not es_dia_habil_operativo(start) or not es_dia_habil_operativo(due)
            or due != theoretical_liquidity_date(start, ticker)):
        raise _Hold("REPO_TENOR_OR_CALENDAR_MISMATCH")
    # The provider supplies a civil date. The credit time is our close-of-day assumption.
    maturity = datetime.combine(due, COLOCADORA_CLOSE, TZ)
    deadline = _deadline(start)
    if (not deadline or entry.astimezone(TZ).date() != start or
            not COLOCADORA_OPEN <= observation.astimezone(TZ).time() < COLOCADORA_CLOSE):
        raise _Hold("REPO_OUTSIDE_SHADOW_SESSION")
    if maturity > deadline:
        raise _Hold("REPO_BEYOND_THREE_SETTLEMENT_SESSIONS")
    participation = Decimal(1) if basis == "HISTORICAL_REPLAY" else PARTICIPATION
    if minimum > funds - reserve:
        raise _Hold("REPO_MINIMUM_EXCEEDS_FREE_CASH")
    if capacity * participation < minimum:
        raise _Hold("REPO_BID_PARTICIPATION_BELOW_MINIMUM")
    capital = min(funds - reserve, capacity * participation)
    if maximum is not None:
        capital = min(capital, maximum)
        provenance = {**provenance, "provider_maximum_principal": str(maximum)}
    principal = capital.to_integral_value(rounding=ROUND_DOWN)
    fee, cost_provenance = _fees(currency, ticker, principal, rate, days)
    # A fixed scenario fee for this exact principal lets the pure allocator check
    # affordability in either currency. The source and journal identify it as modeled.
    offer = CaucionOffer(
        instrument_id=ticker, currency=currency, annual_rate_fraction=rate / 100,
        start_date=start.isoformat(), maturity_at=maturity.isoformat(),
        quoted_at=observation.isoformat(), available_principal=capacity,
        minimum_principal=minimum, principal_step=Decimal(1), day_count_basis=365,
        fee_payment="MATURITY", metadata_source=basis, fee_quote_principal=principal, quoted_total_fees=fee,
    )
    plan = _plan([offer], entry, currency, participation, deadline)
    if plan.state != "PAPER_CANDIDATE":
        raise _Hold("REPO_SHADOW_" + plan.reason)
    debit, net = caucion_cash_amounts(plan.principal, plan.gross_interest, plan.total_fees, offer.fee_payment)
    return {
        "family": FAMILY, "instrument": ticker, "currency": currency, "basis": basis,
        "state": "OPEN", "reason": "REPO_SHADOW_PLACED", "reference": reference,
        "source_at": observation.isoformat(), "entry_at": entry.isoformat(), "entry_cash": str(debit),
        "maturity_at": maturity.isoformat(), "term_days": days, "tna_percent": str(rate),
        "principal": str(plan.principal), "gross_interest": str(plan.gross_interest),
        "fees": str(plan.total_fees), "fee_payment": offer.fee_payment,
        "projected_net_pnl": str(net), "projected_maturity_cash": str(debit + net),
        "funding": {"scope": "ISOLATED_SHADOW_CASH", "currency": currency, "cash_before": str(funds),
                    "required_reserve": str(reserve), "cash_after_entry": str(funds - debit),
                    "participation": str(participation), "liquidity_deadline": deadline.isoformat()},
        "provenance": {**provenance, "provider_book_at": None, "provider_book_clock_verified": False,
                       "maturity_clock": "LOCAL_MODEL_BYMA_REGULAR_CLOSE", "side": "COLOCADORA",
                       "minimum_principal": str(minimum), **cost_provenance, "account_costs_verified": False,
                       "day_count": "ACT/365", "paper_entry_authority": False,
                       "ticker_basis": "CURRENCY_AND_CALENDAR_TENOR_SHADOW_LABEL"},
        "events": [{"event": "PLACEMENT", "at": entry.isoformat(), "cash_delta": str(-debit), "currency": currency}],
    }, offer


def _advance(opened, at):
    """Settle from the stored opening economics, even after the rate cache rotates."""
    entry = _clock(opened["entry_at"], "REPO_OPENING_CLOCK_INVALID")
    maturity = _clock(opened["maturity_at"], "REPO_MATURITY_CLOCK_INVALID")
    source = _clock(opened["source_at"], "REPO_OPENING_CLOCK_INVALID")
    retrospective = opened.get("basis") == "HISTORICAL_REPLAY"
    if source > at or entry > at or maturity <= entry or (not retrospective and source > entry):
        raise _Hold("REPO_OPENING_CLOCK_INVALID")
    contract = parse_ticker(opened["instrument"])
    due = maturity.astimezone(TZ)
    if (contract.currency_prefix != PREFIX[opened["currency"]] or contract.term_days != opened["term_days"]
            or due.date() != theoretical_liquidity_date(entry.astimezone(TZ).date(), contract.ticker)
            or not es_dia_habil_operativo(due.date()) or due.time() != COLOCADORA_CLOSE):
        raise _Hold("REPO_OPENING_TERM_INVALID")
    principal, gross, fees = (Decimal(opened[key]) for key in ("principal", "gross_interest", "fees"))
    debit, net = caucion_cash_amounts(principal, gross, fees, opened["fee_payment"])
    if (opened["fee_payment"] != "MATURITY" or debit != Decimal(opened["entry_cash"])
            or gross != money(gross_interest(principal, opened["tna_percent"], contract.term_days))
            or not fees.is_finite() or fees < 0 or not net.is_finite() or net <= 0):
        raise _Hold("REPO_OPENING_CASH_INVALID")
    if at < maturity:
        return opened
    credit = debit + net
    return {**opened, "state": "CLOSED", "reason": "REPO_SHADOW_MATURED",
            "exit_cash": str(credit), "net_pnl": str(net), "exit_at": maturity.isoformat(),
            "events": [*opened["events"], {"event": "MATURITY", "at": maturity.isoformat(),
                       "currency": opened["currency"], "cash_delta": str(credit)}]}


@lru_cache(maxsize=1)
def _archived_observation():
    raw = (Path(__file__).resolve().parents[1] / ARCHIVE).read_bytes()
    if sha256(raw).hexdigest() != ARCHIVE_SHA256:
        raise _Hold("REPO_ARCHIVE_DIGEST_MISMATCH")
    record = json.loads(raw)
    observed = _clock(record["revalidated_at"], "REPO_ARCHIVE_CLOCK_INVALID")
    return observed, record["observations"]["cauciones_ars_colocadora"]


@lru_cache(maxsize=1)
def _public_panel():
    return json.loads(Path(__file__).with_name("repo_panel_20261205.json").read_bytes())


def _panel_replay(at):
    record = _public_panel()
    captured = _clock(record["captured_at"], "REPO_PANEL_CAPTURE_INVALID")
    if at < captured:
        return []
    row = record["row"]
    days = row["plazo_dias"]
    if row["moneda"] != "PESOS" or type(days) is not int or not 1 <= days <= 90:
        raise _Hold("REPO_PANEL_IDENTITY_INVALID")
    balance = _amount(row["monto_contado"], "REPO_PANEL_AMOUNT_INVALID")
    future = _amount(row["monto_futuro"], "REPO_PANEL_AMOUNT_INVALID")
    # The table's separate rate column is for borrowers. Use the observed cash
    # ratio as a market benchmark for a retrospective simulated placement only.
    implied = ((future / balance - 1) * 36500 / days).quantize(Decimal("0.000001"))
    local = datetime.fromisoformat(row["fecha_hora_local"]).replace(tzinfo=TZ)
    due = theoretical_liquidity_date(local.date(), "PESOS" + str(days))
    amount = FUNDING["ARS"][0] - FUNDING["ARS"][1]
    case, _ = _allocation(
        "ARS", days, due, implied, amount, amount, local, local, basis="HISTORICAL_REPLAY",
        reference=f"IOL_PUBLIC:{local.date()}:ARS:{days}:CONTADO_FUTURO",
        provenance={"source": record["source"], "source_url": record["url"],
                    "source_sha256": record["response_sha256"], "captured_at": captured.isoformat(),
                    "clock_basis": "PUBLIC_HTTP_CAPTURE", "panel_clock_basis": "MARKET_TABLE_LOCAL_TIME_ART",
                    "panel_at": local.isoformat(),
                    "term_id": None, "provider_due_date": row["fecha_vencimiento"], "observed_bid_amount": None,
                    "maturity_date_basis": "OBSERVED_TENOR_PLUS_CALENDAR",
                    "rate_basis": "100*(MONTO_FUTURO/MONTO_CONTADO-1)*365/DIAS",
                    "panel_spot_amount": str(balance), "panel_future_amount": str(future),
                    "panel_borrower_rate_pct_unused": row["tasa_tomadora_pct"],
                    "fill_assumption": "MODELED_NOTIONAL_WITHOUT_BOOK_DEPTH",
                    "minimum_basis": "MODEL_NOTIONAL_ONLY"},
    )
    # This market row first became known to this replay on the Saturday capture.
    case["source_at"] = captured.isoformat()
    return [_advance(case, at)]


def _history(at):
    # Never expose the retrospective fee model before its actual source capture.
    if at < TARIFF_OBSERVED_AT:
        return []
    observed, rates = _archived_observation()
    days = 1
    rate = Decimal(str(rates["rates_percent"][rates["terms_days"].index(days)]))
    minimum = Decimal(str(rates["minimum_amount"]))
    due = theoretical_liquidity_date(observed.astimezone(TZ).date(), "PESOS1")
    opened, _ = _allocation(
        "ARS", days, due, rate, minimum, minimum, observed, observed,
        basis="HISTORICAL_REPLAY", reference="WS14:IOL_MCP:2026-09-29:ARS:1:COLOCADORA",
        provenance={"source": "IOL_MCP_ARCHIVED_PLACEMENT_RATE", "source_path": ARCHIVE,
                    "source_sha256": ARCHIVE_SHA256, "clock_basis": "ARCHIVE_REVALIDATED_AT",
                    "term_id": None, "observed_bid_amount": None, "provider_due_date": None,
                    "maturity_date_basis": "OBSERVED_TENOR_PLUS_CALENDAR",
                    "fill_assumption": "PUBLISHED_MINIMUM_ONCE_WITH_UNOBSERVED_DEPTH"},
    )
    # One historical placement. Compare the other observed rates on the
    # same notional without claiming their unrecorded depth or crediting cash.
    alternatives = []
    for term, quoted in zip(rates["terms_days"], rates["rates_percent"], strict=True):
        tna = Decimal(str(quoted))
        ticker = "PESOS" + str(term)
        maturity = theoretical_liquidity_date(observed.astimezone(TZ).date(), ticker)
        if not es_dia_habil_operativo(maturity):
            continue
        fees, _ = _fees("ARS", ticker, minimum, tna, term)
        net = money(gross_interest(minimum, tna, term)) - fees
        if net > 0:
            alternatives.append((term, tna, minimum, net))
    opened["tenor_comparison"] = compare_terms(alternatives)
    return [_advance(opened, at)]


def _observed(row, currency, section, at):
    if row.get("transport") != "IOL_REST" or row.get("reference_only") is not True:
        raise _Hold("REPO_REFERENCE_SOURCE_UNVERIFIED")
    if (row.get("currency") != currency or row.get("side") != "COLOCADORA"
            or type(row.get("term_id")) is not int or row["term_id"] <= 0
            or type(row.get("term_days")) is not int or not 1 <= row["term_days"] <= 90):
        raise _Hold("REPO_TERM_IDENTITY_UNVERIFIED")
    ticker = PREFIX[currency] + str(row["term_days"])
    if any(row.get(field) not in (None, ticker) for field in ("instrument", "ticker")):
        raise _Hold("REPO_TERM_IDENTITY_UNVERIFIED")
    if type(row.get("book_position")) is not int or row["book_position"] != 1:
        raise _Hold("REPO_BEST_BID_UNVERIFIED")
    observed = _clock(row.get("received_at"), "REPO_RECEIPT_CLOCK_UNVERIFIED")
    if not section <= observed <= at or (at - observed).total_seconds() > MAX_BOOK_AGE_SECONDS:
        raise _Hold("REPO_OBSERVATION_STALE_OR_FUTURE")
    if at < TARIFF_OBSERVED_AT:
        raise _Hold("REPO_COST_MODEL_NOT_YET_OBSERVED")
    sides = row.get("provider_book_sides")
    bid = sides.get("bid") if isinstance(sides, dict) else None
    if not isinstance(bid, dict):
        raise _Hold("REPO_COLOCADORA_BID_MISSING")
    rate = _amount(bid.get("rate"), "REPO_BID_RATE_MISSING")
    available = _amount(bid.get("amount"), "REPO_BID_AMOUNT_MISSING")
    if (_amount(row.get("tna"), "REPO_BID_RATE_MISSING") != rate
            or _amount(row.get("available_amount"), "REPO_BID_AMOUNT_MISSING") != available):
        raise _Hold("REPO_BID_FIELDS_DISAGREE")
    minimum = _amount(row.get("minimum_amount"), "REPO_MINIMUM_UNVERIFIED")
    try:
        maximum = reference_maximum(row, minimum)
    except ValueError as exc:
        raise _Hold(str(exc)) from None
    try:
        due = datetime.fromisoformat(row["due_date"].replace("Z", "+00:00")).date()
    except (TypeError, ValueError, AttributeError, KeyError):
        raise _Hold("REPO_MATURITY_UNVERIFIED") from None
    native_id, days = row["term_id"], row["term_days"]
    reference = f"IOL_REST:{currency}:{observed.astimezone(TZ).date()}:{native_id}:{due}:COLOCADORA"
    return _allocation(
        currency, days, due, rate, minimum, available, observed, at,
        basis="OBSERVED_INPUT_MODEL", reference=reference, maximum=maximum,
        provenance={"source": "IOL_REST", "source_path": "/broker/market-data/repos/quotes",
                    "clock_basis": "LOCAL_HTTP_RECEIPT", "section_at": section.isoformat(),
                    "term_id": native_id, "provider_due_date": row["due_date"],
                    "maturity_date_basis": "PROVIDER_CIVIL_DATE", "observed_bid_amount": str(available),
                    "observed_bid_rate": str(rate), "fill_assumption": "TEN_PERCENT_OF_OBSERVED_BID"},
    )


def _new_cases(snapshot, currency, at):
    section_key = "caucion:" + currency
    rates = snapshot.get("cauciones") or {}
    rows = rates.get(currency) if isinstance(rates, dict) else None
    states = snapshot.get("section_states")
    if snapshot.get("source") != "IOL_REST" or not isinstance(states, dict):
        return [_hold(currency, "REPO_REFERENCE_UNAVAILABLE")]
    state = states.get(section_key)
    if state == "REST_NO_VERIFIED_REPO_TERMS":
        return [_hold(currency, "IOL_REPO_NO_VERIFIED_TERMS")]
    if state == "REST_NO_REPO_BOOK":
        return [_hold(currency, "IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS")]
    if state != "REST_BOOK_REFERENCE_ONLY" or not rows:
        return [_hold(currency, "REPO_REFERENCE_UNAVAILABLE")]
    if not isinstance(rows, list) or len(rows) > 32 or any(not isinstance(row, dict) for row in rows):
        return [_hold(currency, "REPO_REFERENCE_ROWS_INVALID")]
    stamps = snapshot.get("section_observed_at")
    section = _clock(stamps.get(section_key) if isinstance(stamps, dict) else None,
                     "REPO_SECTION_CLOCK_UNVERIFIED")
    ids = Counter(row["term_id"] for row in rows if type(row.get("term_id")) is int)
    terms = Counter(row["term_days"] for row in rows if type(row.get("term_days")) is int)
    output, candidates = [], []
    for row in rows:
        days, native = row.get("term_days"), row.get("term_id")
        ticker = PREFIX[currency] + str(days) if type(days) is int else FAMILY
        try:
            if (type(days) is int and terms[days] > 1) or (type(native) is int and ids[native] > 1):
                raise _Hold("REPO_AMBIGUOUS_TENOR_OR_ID")
            candidates.append(_observed(row, currency, section, at))
        except _Hold as exc:
            output.append(_hold(currency, str(exc), instrument=ticker, observed=section if section <= at else None))
        except (ValueError, TypeError, ArithmeticError, OverflowError):
            output.append(_hold(currency, "REPO_OFFER_ECONOMICS_INVALID", instrument=ticker))
    if not candidates:
        return output
    selected = _plan([offer for _, offer in candidates], at, currency, PARTICIPATION,
                     _deadline(at.astimezone(TZ).date())).instrument_id
    comparison = compare_terms((offer.interest_days, offer.annual_rate_fraction * 100,
                                Decimal(case["entry_cash"]), Decimal(case["projected_net_pnl"]))
                               for case, offer in candidates)
    for opened, offer in candidates:
        if offer.instrument_id == selected:
            # Preserve the existing gross-horizon baseline as a distinct sleeve.
            output.append({**opened, "tenor_comparison": comparison})
        else:
            output.append({k: opened[k] for k in ("family", "instrument", "currency", "basis", "reference",
                                                   "source_at", "term_days", "tna_percent", "provenance")} |
                          {"state": "EVALUATED", "reason": "REPO_FREE_CASH_ASSIGNED_TO_BEST_NET",
                           "selected_instrument": selected, "projected_net_pnl": str(
                               Decimal(opened["gross_interest"]) - Decimal(opened["fees"]))})
    return output


def evaluate(sources, as_of):
    at = _clock(as_of, "REPO_AS_OF_CLOCK_REQUIRED")
    try:
        output = _history(at)
    except (OSError, ValueError, ArithmeticError):
        output = [_hold("ARS", "REPO_HISTORICAL_REFERENCE_UNAVAILABLE")]
    try:
        output.extend(_panel_replay(at))
    except (OSError, KeyError, TypeError, ValueError, ArithmeticError):
        output.append(_hold("ARS", "REPO_PUBLIC_PANEL_REFERENCE_UNAVAILABLE"))
    previous = [case for case in sources.get("OPEN_FAMILY_CASES", [])
                if isinstance(case, dict) and case.get("family") == FAMILY and case.get("state") == "OPEN"]
    frozen = {case.get("reference") for case in previous}
    output = [row for row in output if row["reference"] not in frozen]
    occupied = set()
    for case in previous:
        currency = case.get("currency")
        try:
            latest = _advance(case, at)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            latest = _hold(currency, "REPO_OPENING_RECEIPT_INVALID", instrument=case.get("instrument"),
                           reference=case.get("reference"))
        output.append(latest)
        if latest["state"] != "CLOSED" and case.get("basis") != "HISTORICAL_REPLAY":
            occupied.add(currency)
    snapshot = sources.get("IOL_FAMILY_REFERENCE")
    for currency in ("ARS", "USD"):
        if currency in occupied:
            continue
        try:
            output.extend(_new_cases(snapshot if isinstance(snapshot, dict) else {}, currency, at))
        except _Hold as exc:
            output.append(_hold(currency, str(exc)))
    return output

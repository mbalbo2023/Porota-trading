"""Dated independent checks for debt. An issuer reference grants no entry or cash."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal, localcontext
from functools import lru_cache
from pathlib import Path

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import TZ

ISSUER_FILE = Path(__file__).with_name("debt_issuer_terms_20261212.json")
ISSUER_SHA256 = "9d5a33b1b39041be4f57a00bb35c6439b1b4f1077bdb7b54eff79cfb17831c8e"
DEC15_FILE = Path(__file__).with_name("debt_issuer_terms_20261215.json")
DEC15_SHA256 = "18e71e64678c3fe8bfca737607068cc89513add437bf521c2dfef0af93c3a514"
_TREASURY_KEYS = frozenset((symbol, "LETRAS", "BYMA", "ARS", "A-24HS") for symbol in ("S26F7", "S29E7"))


@lru_cache(maxsize=1)
def _registry():
    terms = {}
    for path, pin in ((ISSUER_FILE, ISSUER_SHA256), (DEC15_FILE, DEC15_SHA256)):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != pin:
            raise ValueError("FI_SHADOW_ISSUER_REFERENCE_DIGEST")
        for row in json.loads(raw)["instruments"]:
            key = tuple(row["identity"])
            if len(key) != 5 or key in terms:
                raise ValueError("FI_SHADOW_ISSUER_IDENTITY_CONFLICT")
            terms[key] = {**row, "issuer_digest": pin}
    return terms


def _known(key, at):
    item = _registry().get(tuple(key))
    if item and aware_datetime(item["known_at"]) <= aware_datetime(at):
        return item
    return None


def single_payment(key, at):
    """Independent Treasury capitalization per original VN for dated fixed-rate LECAPs."""
    if tuple(key) not in _TREASURY_KEYS:
        return None
    ref = _known(key, at)
    if not ref:
        return None
    days = _days_30_360(date.fromisoformat(ref["issue_date"]), date.fromisoformat(ref["maturity"]))
    payment = _expected(ref)[0][1]
    return {**ref, "sources": list(ref["sources"]), "identity": list(key),
            "days_30_360": days, "final_per_vn": payment, "entry_authority": False}


class IssuerConflict(ValueError):
    """An independent inconsistency blocks this identity, including model admission."""

    def __init__(self, kind, terms, expected, actual, payment_date=None):
        self.known_at = terms["known_at"]
        self.reference = terms["reference"]
        self.comparison = {"expected": str(expected), "observed": str(actual),
                           "payment_date": payment_date}
        reason = "DAY_COUNT_UNVERIFIED" if kind == "DAY_COUNT" else kind + "_CONFLICT"
        super().__init__("FI_SHADOW_ISSUER_" + reason)


def _days_30_360(start, end):
    # The dated references exclude ambiguous end-of-February coupons.
    return (end.year-start.year)*360 + (end.month-start.month)*30 + min(30, end.day)-min(30, start.day)


def _expected(ref):
    """Unadjusted contractual calendar, never an ex-date, entitlement or cash posting."""
    if "tem" in ref:
        start, end = date.fromisoformat(ref["issue_date"]), date.fromisoformat(ref["maturity"])
        days = _days_30_360(start, end)
        with localcontext() as ctx:
            ctx.prec = 32
            payment = (1 + Decimal(ref["tem"])) ** (Decimal(days) / 30)
        return [(ref["maturity"], payment)]
    if not ref.get("accrual_from"):
        return []
    start = date.fromisoformat(ref["accrual_from"])
    end = date.fromisoformat(ref["maturity"])
    repayments = ref.get("amortization")
    rows, balance = [], Decimal(1)
    while start < end:
        year, month0 = divmod(start.month - 1 + ref["period_months"], 12)
        stop = min(start.replace(year=start.year + year, month=month0 + 1), end)
        payment = None
        if repayments:
            principal = Decimal(repayments.get(stop.isoformat(), "0"))
            rate = Decimal(ref["annual_rate"])
            if ref.get("day_count") == "ACT/365":
                accrued = rate * (stop-start).days / 365
            elif ref.get("day_count") == "30/360":
                accrued = rate * _days_30_360(start, stop) / 360
            else:
                # Explicit comparison scenario only. An unknown day count
                # never supports an independent coupon estimate or a credit.
                accrued = rate * ((stop.year-start.year)*12 + stop.month-start.month) / 12
            payment = balance * accrued + principal
            balance -= principal
            if balance < 0:
                raise ValueError("FI_SHADOW_ISSUER_PRINCIPAL_CONFLICT")
        rows.append((stop.isoformat(), payment))
        start = stop
    if repayments and balance:
        raise ValueError("FI_SHADOW_ISSUER_PRINCIPAL_CONFLICT")
    return rows


def check_terms(key, terms, at):
    """A provider and its own simulator are not independent issuer evidence."""
    ref = _known(key, at)
    if not ref:
        return terms
    for label in ("analytics_symbol", "simulation_symbol"):
        if terms.get(label) and terms[label] != key[0]:
            raise IssuerConflict("IDENTITY", terms, key[0], terms[label])
    if terms.get("isin") and ref.get("isin") and terms["isin"] not in ref["isin"]:
        raise IssuerConflict("IDENTITY", terms, ref["isin"], terms["isin"])
    maturity = ref.get("maturity") or ref["maturity_month"]
    if terms["maturity"][:len(maturity)] != maturity:
        raise IssuerConflict("MATURITY", terms, maturity, terms["maturity"])
    rows = terms["flows"]
    currency = ref.get("payment_currency")
    if currency and any(flow["currency"] != currency for flow in rows):
        raise IssuerConflict("CURRENCY", terms, currency, next(
            flow["currency"] for flow in rows if flow["currency"] != currency))
    if terms["lot"] != Decimal(ref["quote_vn"]):
        raise IssuerConflict("IDENTITY", terms, ref["quote_vn"], terms["lot"])
    # Compare the entire remaining schedule, including the first coupon,
    # from the calculation date. Do not age out an omission on later replays.
    calculation = aware_datetime(terms["source_at"]).astimezone(TZ).date().isoformat()
    schedule = _expected(ref)
    due = [(day, amount) for day, amount in schedule if day > calculation]
    if schedule and len(due) != len(rows):
        raise IssuerConflict("FREQUENCY", terms, len(due), len(rows))
    for (day, amount), row in zip(due, rows):
        if day != row["payment_date"]:
            raise IssuerConflict("DATE", terms, day, row["payment_date"])
        if amount is not None:
            # The published IOL presentations retain about 12 decimal places per VN.
            actual = Decimal(str(row["amount"]))
            if not actual.is_finite() or abs(amount - actual) > Decimal("1e-12"):
                kind = "AMOUNT" if ref.get("day_count") else "DAY_COUNT"
                raise IssuerConflict(kind, terms, amount, actual, day)
    return {**terms, "issuer_check": {"digest": ref["issuer_digest"], "known_at": ref["known_at"],
                                     "status": "PARTIAL_CHECK", "entry_authority": False}}


def investment_review(key, at, day, terms, receipt, reason, conflict=None):
    """Describe investable evidence without mixing quote and servicing currencies."""
    ref = _known(key, at)
    flows = terms.get("flows", []) if terms and not conflict else []
    upcoming = next((flow for flow in flows if flow["payment_date"] >= day), {})
    status = "PROVIDER_ONLY" if flows else "MISSING"
    risk = ("Estimación de IOL sin conciliación contractual completa. No acredita caja."
            if flows else "Falta un cronograma conciliado para valorar la tenencia.")
    clocks = [v for v in ((terms or {}).get("known_at"), (receipt or {}).get("known_at"))
              if v and aware_datetime(v) <= at]
    result = {"status": status, "quote_currency": key[3],
              "payment_currency": flows[0]["currency"] if flows else None,
              "next_payment_date": upcoming.get("payment_date"), "next_payment_per_vn": upcoming.get("amount"),
              "maturity": (terms or {}).get("maturity"), "risk": risk, "hold_reason": reason,
              "entry_authority": False, "sources": [], "coupon_cash_booked": False}
    if ref:
        clocks.append(ref["known_at"])
        result.update(issuer=ref["issuer"], series=ref.get("series"), sources=list(ref["sources"]),
                      maturity=ref.get("maturity"), maturity_month=ref.get("maturity_month"),
                      issuer_reference_sha256=ref["issuer_digest"], day_count=ref.get("day_count"),
                      issuer_known_at=ref["known_at"], annual_rate=ref.get("annual_rate"), tem=ref.get("tem"),
                      payment_currency=ref.get("payment_currency") or result["payment_currency"])
        if conflict:
            clocks.append(conflict.known_at)
            result.update(status="CONTRADICTION", comparison=conflict.comparison,
                          risk="El cálculo de IOL difiere de la referencia independiente. Sin autorización de entrada.")
            if str(conflict) == "FI_SHADOW_ISSUER_DAY_COUNT_UNVERIFIED":
                result["risk"] = ("El importe difiere del prorrateo por meses a la tasa publicada. "
                                  "Falta confirmar la base de días. No se usa el importe para decidir.")
        elif flows:
            result.update(status="PARTIAL_CHECK",
                          risk="Coinciden los datos contrastados. Capital, fechas de corte y pagos efectivos sujetos a validación.")
        # Only report an independent amount for a verified accrual convention.
        # A contractual due date can shift on a non-working day.
        projected = next(((d, a) for d, a in _expected(ref) if d >= day), None)
        if projected and not flows:
            result["next_payment_date"] = projected[0]
            result["payment_basis"] = "UNADJUSTED_ISSUER_DATE"
            if ref.get("day_count") and projected[1] is not None:
                result["next_payment_per_vn"] = str(projected[1].quantize(Decimal("1e-12")))
        payment = (receipt or {}).get("payment_reference")
        if ref.get("indexation") == "CER" and not conflict and not flows:
            result.update(next_payment_date=ref["maturity"], payment_basis="CER_INDEXED",
                          risk="El capital se ajusta por CER hasta diez días hábiles antes del vencimiento. "
                               "El valor técnico de hoy es una estimación y falta conciliar el importe final.")
        if (tuple(key) in _TREASURY_KEYS and not conflict and not flows and projected
                and isinstance(payment, dict) and payment.get("entry_authority") is False
                and receipt.get("identity") == list(key) and aware_datetime(receipt["known_at"]) <= at
                and aware_datetime(payment["received_at"]) <= at
                and payment.get("nominal_unit") == "CASH_PER_NOMINAL" and len(payment.get("flows", ())) == 1):
            verified = payment["flows"][0]
            if (verified["payment_date"] == projected[0] and verified["currency"] == ref["payment_currency"]
                    and abs(Decimal(verified["amount"]) - projected[1]) <= Decimal("1e-12")):
                result.update(status="TREASURY_PAYMENT_ONLY", next_payment_per_vn=verified["amount"],
                              risk="Capitalización del Tesoro conciliada. Falta precio verificable para evaluar la compra.")
    result["known_at"] = max(clocks, key=aware_datetime) if clocks else None
    return result

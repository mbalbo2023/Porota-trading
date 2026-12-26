"""Reviewed A3 CEM DLR terms and conservative PAPER session policy (no broker)."""
from __future__ import annotations
from datetime import datetime, time
from decimal import Decimal
import re
from zoneinfo import ZoneInfo
from bs_instrument_contracts import utc_microseconds

A3_TZ = ZoneInfo("America/Argentina/Buenos_Aires")
STANDARD_DLR = re.compile(
    r"^DLR/(?P<month>ENE|FEB|MAR|ABR|MAY|JUN|JUL|AGO|SEP|OCT|NOV|DIC)26$"
)
DLR_2026_EXPIRY_DAYS = {
    "ENE": "2026-01-30",
    "FEB": "2026-02-27",
    "MAR": "2026-03-31",
    "ABR": "2026-04-30",
    "MAY": "2026-05-29",
    "JUN": "2026-06-30",
    "JUL": "2026-07-31",
    "AGO": "2026-08-31",
    "SEP": "2026-09-30",
    "OCT": "2026-10-30",
    "NOV": "2026-11-30",
    "DIC": "2026-12-30",
}
# Exact CEM reference data observed in the 11-Dec-2026 session. The
# historical standard series dates keep their originally reviewed 2026 scope.
VISOR_DLR_EXPIRY_DAYS = {
    "DLR/DIC26": "2026-12-30",
    "DLR/ENE27": "2027-01-29",
    "DLR/FEB27": "2027-02-26",
}
VISOR_CONTRACT_SOURCE = "A3_CEM:DLR_REFERENCE_20261211"
VISOR_CONTRACT_KNOWN_AT = "2026-12-11T17:04:57.511729+00:00"
A3_DLR_SOURCE_REF = (
    "A3_DOLAR_PRODUCT_CURRENT+A3_FUTURES_OPTIONS_CALENDAR_2026+"
    "POROTA_PAPER_FULL_NOTIONAL_RESERVE:v1"
)
A3_DLR_PRICE_TICK_SOURCE = (
    "A3:Guia de Producto FyO DOLAR [VIGENTE]:p4:2.b:"
    "sha256:11c8a2ac9cc2b050bee36c70c8c5f95e8007bc21ec1d6d41984bbdf99ee0c506"
)
# This is the documented retrieval instant, not a guessed publication date.
A3_DLR_PRICE_TICK_KNOWN_AT = "2026-10-04T23:01:53+00:00"
PAPER_OPEN = time(10, 0)
PAPER_CLOSE = time(15, 0)
PAPER_NO_ENTRY_MINUTES = 30
PAPER_EXIT_MINUTES = 10
# A3 publishes its FyO 2026 holiday/expiry calendar, but publication of a
# yearly PDF does not prove that no subsequent special circular changed a
# particular trading session. BCRA's updated 2026 *banking* holiday table is
# an independent, conservative PAPER no-entry floor for Argentine closures;
# it is NOT a claim that every such day was separately authenticated as an A3
# exchange closure. This suppresses entries, never Deploy V2 or CI 24x7.
# A3 primary: https://a3mercados.com.ar/wp-content/uploads/2025/12/Calendario-Futuros-y-Opciones-2026-2-2.pdf
# BCRA primary: https://www.bcra.gob.ar/consulta-feriados-bancarios-2026/
# BCRA listed the 09/10-Nov special dates in the 01-Oct-2026 update.
_BCRA_2026_CONSERVATIVE_NO_ENTRY = frozenset({
    "2026-01-01", "2026-02-16", "2026-02-17", "2026-03-23", "2026-03-24",
    "2026-04-02", "2026-04-03", "2026-05-01", "2026-05-25", "2026-06-15",
    "2026-07-09", "2026-07-10", "2026-08-17", "2026-10-12",
    "2026-11-09", "2026-11-10", "2026-11-23", "2026-12-07",
    "2026-12-08", "2026-12-25",
})
def _upper(value):
    return str(value or "").strip().upper()


def standard_dlr_terms(ticker, *, visor=False):
    """Use the reviewed dates for the applicable market data contract."""
    symbol = _upper(ticker)
    if visor:
        day = VISOR_DLR_EXPIRY_DAYS.get(symbol)
    else:
        match = STANDARD_DLR.fullmatch(symbol)
        day = DLR_2026_EXPIRY_DAYS.get(match.group("month")) if match else None
    if not day:
        return None
    # A3 publishes the regular DLR trading window through 15:00 ART. The
    # timestamp is an execution cutoff in PAPER, not a claim about settlement.
    expiry = datetime.combine(datetime.fromisoformat(day).date(), PAPER_CLOSE, A3_TZ)
    return {
        "expires_at": expiry.isoformat(),
        "underlying": "DOLAR_A3500",
        "price_tick": "0.5",
        "price_tick_source": A3_DLR_PRICE_TICK_SOURCE,
        "price_tick_known_at": A3_DLR_PRICE_TICK_KNOWN_AT,
        "price_tick_effective_at": None,
    }


def future_contract_terms(contract):
    return standard_dlr_terms(
        getattr(contract, "symbol", None),
        visor=getattr(contract, "metadata_source", None) == VISOR_CONTRACT_SOURCE,
    )


def standard_dlr_cem_symbol(ticker):
    """Resolve the CEM code only for a reviewed standard DLR series."""
    terms = standard_dlr_terms(ticker)
    if terms is None:
        return None
    year, month = terms["expires_at"][:7].split("-")
    return f"DLR{month}{year}"


def paper_session_state(at, contract=None):
    """Conservative A3 DLR PAPER window, independent of the book source."""
    value = at if isinstance(at, datetime) else datetime.fromisoformat(
        str(at).replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("FUTURES_SESSION_TIME_NAIVE")
    local = value.astimezone(A3_TZ)
    if local.weekday() >= 5:
        return "MARKET_CLOSED_OR_CALENDAR_UNKNOWN"
    # A weekday alone never proves an A3 trading session. Without a verified
    # per-day override, a documented Argentine banking holiday stays closed
    # for simulated DLR entries even if a stale/fake PPI book arrives.
    if local.date().isoformat() in _BCRA_2026_CONSERVATIVE_NO_ENTRY:
        return "MARKET_CLOSED_OR_CALENDAR_UNKNOWN"
    if contract is not None:
        # A session clock is not an escape hatch for unsupported yearly,
        # spread or mini series. Exact contract policy still gates opening.
        terms = future_contract_terms(contract)
        if (terms is None or getattr(contract, "family", None) != "FUTUROS"
                or getattr(contract, "market", None) != "A3"
                or getattr(contract, "currency", None) != "ARS"
                or getattr(contract, "settlement", None) != "INMEDIATA"
                or getattr(contract, "cash_multiplier", None) != Decimal("1000")
                or getattr(contract, "quantity_step", None) != Decimal("1")
                or getattr(contract, "minimum_quantity", None) != Decimal("1")
                or getattr(contract, "underlying", None) != "DOLAR_A3500"
                or utc_microseconds(getattr(contract, "expires_at", None))
                   != utc_microseconds(terms["expires_at"])):
            return "FUTURE_SERIES_CONTRACT_NOT_REVIEWED"
        expiry = datetime.fromisoformat(str(contract.expires_at).replace("Z", "+00:00"))
        if local >= expiry.astimezone(A3_TZ):
            return "FUTURE_EXPIRED"
    current = local.time().replace(tzinfo=None)
    if not PAPER_OPEN <= current < PAPER_CLOSE:
        return "OUTSIDE_FUTURES_PAPER_WINDOW"
    return ""


def admission_error(at, contract):
    if contract is None:
        return "FUTURE_EXACT_CONTRACT_REQUIRED"
    error = paper_session_state(at, contract)
    if error:
        return error
    value = at if isinstance(at, datetime) else datetime.fromisoformat(
        str(at).replace("Z", "+00:00"))
    local = value.astimezone(A3_TZ)
    # CEM expiry dates are not a session calendar. Until the next full
    # BCRA/A3 year is reviewed, block new entries without blocking reference
    # observations or the existing-position exit/expiry path.
    if local.year != 2026:
        return "FUTURES_CALENDAR_YEAR_UNVERIFIED"
    cutoff_minutes = PAPER_CLOSE.hour * 60 + PAPER_CLOSE.minute - PAPER_NO_ENTRY_MINUTES
    if local.hour * 60 + local.minute >= cutoff_minutes:
        return "FUTURES_EOD_NO_NEW_ENTRIES"
    return ""


def exit_due(at, contract):
    value = at if isinstance(at, datetime) else datetime.fromisoformat(
        str(at).replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("FUTURES_SESSION_TIME_NAIVE")
    local = value.astimezone(A3_TZ)
    expiry = datetime.fromisoformat(str(contract.expires_at).replace("Z", "+00:00")).astimezone(A3_TZ)
    cutoff_minutes = PAPER_CLOSE.hour * 60 + PAPER_CLOSE.minute - PAPER_EXIT_MINUTES
    return (local >= expiry
            or local.hour * 60 + local.minute >= cutoff_minutes)


def assert_paper_only_invariants():
    assert STANDARD_DLR.fullmatch("DLR/OCT26")
    assert not STANDARD_DLR.fullmatch("DLR/OCT26M")
    assert not STANDARD_DLR.fullmatch("DLR/OCT26-DLR/NOV26")
    assert not STANDARD_DLR.fullmatch("DLR/ENE27")

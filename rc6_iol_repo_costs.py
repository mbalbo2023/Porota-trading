"""Dated IOL public collateral placement tariff for PAPER valuation only."""
from datetime import datetime
from decimal import Decimal

from bt_caucion_paper import money
from rc6_cauciones_contract import gross_interest, parse_ticker

PREFIX = {"ARS": "PESOS", "USD": "DOLAR"}
IOL_TARIFF_URL = "https://www.invertironline.com/servicios/tarifas"
TARIFF_OBSERVED_AT = datetime.fromisoformat("2026-12-05T16:09:50+00:00")
IOL_COMMISSION_PCT = {"ARS": Decimal("1.8"), "USD": Decimal("0.4")}


def iol_repo_fees(currency, ticker, amount, rate, days):
    # IOL supplies its own minimum. A PPI amount validator must not impose
    # PPI's 100,000 ARS floor while calculating the IOL public fee model.
    identity = parse_ticker(ticker)
    if identity.currency_prefix != PREFIX[currency] or identity.term_days != days:
        raise ValueError("REPO_TERM_IDENTITY_UNVERIFIED")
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

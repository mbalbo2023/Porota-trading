"""Real native receipt construction from synthetic, independently dated calculator rows."""
from datetime import datetime,timedelta,timezone
import rc6_iol_family_reference as reference

AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
KEY = ("S29E7", "LETRAS", "BYMA", "ARS", "A-24HS")


def letter_record():
    known = (AT - timedelta(minutes=15)).isoformat()
    maturity = "2027-01-29"
    identity = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    asset = {"symbol": KEY[0], "type": KEY[1], "market": "BCBA", "currency": "ARS",
             "term": "T1", "units_per_lot": 100}

    def flow(nominal):
        return {"period_number": 1, "date": maturity, "opening_balance": nominal,
                "amortization": nominal, "interest": 0, "cash_flow": nominal,
                "residual_balance": 0}

    analytics = {"ticker": KEY[0], "calculation_date": known,
                 "calculation_inputs": {"maturity_date": maturity}, "cashflow": [flow(100)]}
    simulation = {"ticker": KEY[0], "calculation_date": known,
                  "maturity_date": maturity, "settlement_date": "2026-12-10",
                  "nominals": 1, "dirty_price_per100": 99,
                  "amount_invested_ars": .99, "amount_invested": .99,
                  "payment_currency": "ARS", "total_to_collect": 1, "cash_flows": [flow(1)]}
    result = reference.fixed_reference_row(
        identity, asset, analytics, simulation,
        {"unit_price": .99, "trade": {"lot_price": {"currency": "ARS", "value": 99}}},
        observed_at=known, received_at=known)
    assert result["fixed_income_analytics"]["provider_flow_status"] == "RECONCILED_PROVIDER_CALCULATION"
    return result

"""Pure IOL wire identity validation; never calls a provider or touches PAPER."""
import re
from bs_instrument_contracts import CASH_CURRENCIES

SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,39}\Z")


def iol_payment_currency(value):
    """Keep the native IOL payment venue separate from the ARS trading currency."""
    if not isinstance(value, str):
        return None
    currency = {"MEP": "USD_MEP", "CCL": "USD_CCL"}.get(value, value)
    return currency if currency in CASH_CURRENCIES else None

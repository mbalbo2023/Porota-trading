"""Evidence-only native-currency wealth diagnostics; no financial authority.

Inputs are the reconciled equity receipt and its already-read capital breakdown.
A scenario is an arithmetic loss on those carrying amounts, not a forecast,
factor model, counterparty stress, liquidation price, or entry/exit mandate.
"""
from datetime import datetime, timezone
from decimal import Decimal, DecimalException

from bs_instrument_contracts import CASH_CURRENCIES

UNKNOWN = "NO_VERIFICADO"
SPOT_MARKDOWN = Decimal("0.10")
FUND_MARKDOWN = Decimal("0.05")
FUTURES_ADVERSE_MOVE = Decimal("0.10")


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _amount(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("MISSING_AMOUNT")
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("INVALID_AMOUNT")
    return amount


def _valid_receipt(row, now):
    cut = _stamp(row.get("measured_at"))
    quality = _stamp(row.get("qualification_as_of"))
    if not cut or not quality or cut != quality or cut > now:
        return False
    if row.get("valuation_state") != "CURRENT" or row.get("reconciliation_state") != "Conciliado":
        return False
    try:
        return _amount(row.get("reconciliation_delta")) == 0 and _amount(row.get("stale_positions")) == 0
    except (ValueError, TypeError, DecimalException):
        return False


def portfolio_cut_status(rows, now):
    """A common clock does not authorize FX conversion or current prices."""
    known = {}
    duplicate = False
    for row in rows:
        currency = row.get("currency")
        if currency not in CASH_CURRENCIES or currency in known:
            duplicate = True
            continue
        known[currency] = row
    missing = sorted(CASH_CURRENCIES - set(known))
    cuts = [_stamp(row.get("measured_at")) for row in known.values()]
    aligned = (not duplicate and not missing and len(cuts) == len(CASH_CURRENCIES)
               and all(cut is not None and cut <= now for cut in cuts)
               and len(set(cuts)) == 1)
    valid = bool(aligned and all(_valid_receipt(row, now) for row in known.values()))
    current = valid and all(row.get("freshness") == "FRESH" for row in known.values())
    state = ("Corte común: conciliado y vigente" if current else
             "Corte común histórico: conciliado" if valid else
             "Corte común, valuación no verificada" if aligned else
             "NO_VERIFICADO · cortes incompletos o distintos")
    return {"cut_state": state, "common_cut": cuts[0].isoformat() if aligned else None,
            "observed_currencies": ", ".join(sorted(known)) or UNKNOWN,
            "missing_currencies": ", ".join(missing) or "Ninguna",
            "common_cut_reason": "Se exigen los cuatro asientos y el mismo reloj, no el último asiento de cada moneda por separado.",
            "fx_consolidation": UNKNOWN, "aligned": aligned, "valid": valid,
            "fresh": current}


def currency_risk(balance, parts, now):
    """A deterministic per-currency stress, preserving native NAV accounting."""
    failed = {
        "scenario_state": UNKNOWN,
        "scenario_nav_reason": "Faltan valuación, recibo o desglose íntegros al mismo corte.",
        "scenario_loss_reason": "No se presupone cero frente a evidencia incompleta.",
    }
    if balance.get("currency") not in CASH_CURRENCIES or not _valid_receipt(balance, now):
        return failed
    try:
        equity = _amount(balance.get("equity"))
        cash = _amount(balance.get("cash"))
        receivable = _amount(balance.get("pending_proceeds"))
        caucion_principal = _amount(balance.get("caucion_principal"))
        caucion_accrued = _amount(balance.get("caucion_accrued"))
        capital = _amount(balance.get("exposure"))
        unrealized = _amount(balance.get("futures_unrealized_pnl"))
        spot, pending, held, redeeming, collateral, futures_notional, margin_deficit = (
            _amount(parts.get(key)) for key in ("spot_residual", "fund_pending", "fund_assets",
                  "fund_redeeming", "future_margin", "future_notional", "future_margin_deficit"))
        native_unrealized = _amount(parts.get("future_unrealized"))
        if (min(receivable, caucion_principal, capital, spot, pending, held, redeeming,
                collateral, futures_notional, margin_deficit) < 0
                or capital != spot + pending + held + redeeming + collateral
                or unrealized != native_unrealized
                or equity != cash + receivable + capital + caucion_principal + caucion_accrued + unrealized
                or parts.get("fund_unpriced") is not False or parts.get("fund_stale") is not False
                or parts.get("future_stale") is not False or parts.get("future_carry") is not False):
            return failed
        # No addition of gross notional to NAV. Adverse futures price changes
        # use gross exposure (both long and short), without netting sides or
        # assuming an actual common underlying move. Variation is applied once.
        spot_loss = spot * SPOT_MARKDOWN
        fund_loss = (held + redeeming) * FUND_MARKDOWN
        future_loss = futures_notional * FUTURES_ADVERSE_MOVE
        loss = spot_loss + fund_loss + future_loss
        return {
            "scenario_state": ("Sensibilidad del corte vigente" if balance.get("freshness") == "FRESH"
                               else "Sensibilidad del corte histórico · no exposición actual"),
            "scenario_spot_loss": str(spot_loss), "scenario_fund_loss": str(fund_loss),
            "scenario_future_loss": str(future_loss), "scenario_loss": str(loss),
            "scenario_nav": str(equity - loss),
            # Cash does not include contract assets or pending proceeds. A
            # negative cash balance remains visible, not clipped to zero.
            "liquid_cash": str(cash), "nonspendable_receivables": str(receivable),
            "fund_subscriptions_not_cash": str(pending),
            "future_variation_beyond_collateral": str(max(Decimal(0), future_loss - collateral)),
            "scenario_loss_percent": str(loss * 100 / equity) if equity > 0 else None,
            "scenario_loss_percent_reason": "El patrimonio del asiento debe ser positivo.",
        }
    except (ValueError, TypeError, KeyError, DecimalException, ArithmeticError):
        return failed

"""Counterfactual sizing for a rejected native intraday debt proposal.

Pure calculation on the original gate inputs. A different lot would require
a new independent decision, exit review and all admission checks. Never
change a reviewed plan, apply this to a redemption, or synthesize a sale.
"""
from decimal import Decimal

from bs_instrument_contracts import decimal_value
from rc6_shadow_runtime.debt_execution import MAX_CASH_ARS, MAX_QUANTITY


def preselect(*, contract, cost, at, entry_price, model, sizing):
    base = {"mode": "SHADOW", "entry_authority": False, "quantity_vn": None,
            "state": "HOLD", "reason": "FI_SHADOW_CAPACITY_UNVERIFIED"}
    try:
        identity = tuple(model["identity"])
        step = contract.quantity_step
        minimum = contract.quantity(contract.minimum_quantity)
        reviewed = contract.quantity(sizing["reviewed_quantity_vn"])
        lot = decimal_value(model["lot_vn"], "nominal basis", positive=True)
        price = decimal_value(entry_price, "modeled buy", positive=True)
        if (identity != contract.key or identity != cost.market_data_identity
                or identity[1] not in ("BONOS", "LETRAS", "OBLIGACIONES")
                or identity[2:] != ("BYMA", "ARS", "A-24HS")
                or step != step.to_integral_value() or step != decimal_value(sizing["quantity_step"], "step")
                or reviewed > MAX_QUANTITY or reviewed != contract.quantity(model["quantity_vn"])
                or lot * contract.cash_multiplier != 1 or cost.binding_error(at)):
            return base
        limits = {name: decimal_value(sizing["qty_by_" + name], name, nonnegative=True)
                  for name in ("risk", "cash", "liquidity", "position_cap", "total_cap")}
        capacity = (min(limits.values()) // step) * step
        if (any(value != value.to_integral_value() for value in limits.values())
                or capacity != decimal_value(sizing["max_quantity_vn"], "capacity")
                or capacity >= reviewed):
            return base
        budgets = {"per_trade": decimal_value(sizing["per_trade_risk_budget"], "trade", positive=True),
                   "concurrent": decimal_value(sizing["concurrent_risk_remaining"], "concurrent", positive=True)}

        def outlay(qty):
            gross = price * contract.cash_multiplier * qty
            return gross + cost.leg_cost(gross, decision_at=at)

        # Cross-check the original risk boundary, including the fee at each
        # quantity. A lower principal is not a pro-rata share of rounded fees.
        risk_qty = min(reviewed, limits["risk"])
        risk = min(budgets.values())
        if ((risk_qty and outlay(risk_qty) > risk)
                or (risk_qty < reviewed and outlay(risk_qty + 1) <= risk)):
            return base
        full = outlay(reviewed)
        result = {**base, "reason": "FI_SHADOW_MINIMUM_LOT_EXCEEDS_CAPACITY",
                  "entry_price": str(price), "minimum_quantity_vn": str(minimum),
                  "minimum_cash": str(outlay(minimum)), "reviewed_cash": str(full),
                  "reviewed_shortfalls": [k for k, v in budgets.items() if full > v]
                  + [k for k, v in limits.items() if k != "risk" and reviewed > v]}
        if capacity < minimum:
            return result
        qty = contract.quantity(capacity)
        principal = outlay(qty)
        if principal > MAX_CASH_ARS:
            return {**result, "reason": "FI_SHADOW_ALLOCATION_LIMIT"}
        if principal > risk:
            return base
        return {**result, "state": "REVIEW_REQUIRED", "reason": "FI_SHADOW_NEW_LOT_REQUIRES_REVIEW",
                "quantity_vn": str(qty), "principal_at_risk": str(principal)}
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        return base

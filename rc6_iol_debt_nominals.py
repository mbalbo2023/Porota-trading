"""Read-only IOL debt simulations. Probe sizes are neither positions nor broker rules."""
from __future__ import annotations

from decimal import Decimal, DecimalException

LEGACY_FLOW_SOURCE = "IOL_FIXED_INCOME_ANALYTICS+ONE_NOMINAL_SIMULATION"
ADAPTIVE_FLOW_SOURCE = "IOL_FIXED_INCOME_ANALYTICS+RETURNED_NOMINALS_SIMULATION"
LEGACY_METADATA = "IOL_ASSET_INFO+IOL_QUOTE_PRICE_BASES+IOL_FIXED_INCOME_SIMULATION_1_NOMINAL"
ADAPTIVE_METADATA = "IOL_ASSET_INFO+IOL_QUOTE_PRICE_BASES+IOL_FIXED_INCOME_SIMULATION_RETURNED_NOMINALS"
# Observed successful reference sizes (#1093, 12 Dec). Stop at first usable result.
_PROBES = (1, 100, 1000, 10000)


def number(value):
    try:
        result = Decimal(str(value))
    except DecimalException:
        raise ValueError("INVALID_NUMERIC_INPUT") from None
    if not result.is_finite():
        raise ValueError("NONFINITE")
    return result


def returned_nominals(value):
    quantity = number(value)
    if quantity <= 0 or quantity != quantity.to_integral_value():
        raise ValueError("SIMULATED_NOMINALS_UNVERIFIED")
    return quantity


def read_simulation(read, symbol, currency):
    """Advance only on explicit invalid argument, never on auth/transport errors."""
    if currency not in {"ARS", "USD_MEP", "USD_CCL"}:
        raise ValueError("SIMULATION_CURRENCY_UNVERIFIED")
    for request in _PROBES:
        try:
            response = read("simulate_fixed_income_by_nominals",
                            {"ticker": symbol, "currency": currency, "nominals": request})
        except Exception as exc:
            if (getattr(exc, "failure_class", None) == "INVALID_ARGUMENT" and
                    getattr(exc, "status_code", None) in (None, 400)):
                continue
            raise
        if isinstance(response, dict) and response.get("error_code") == "INVALID_ARGUMENT":
            continue
        if (not isinstance(response, dict) or response.get("error_code") or response.get("error")
                or response.get("ticker", symbol) != symbol):
            raise ValueError("SIMULATION_UNAVAILABLE")
        actual = returned_nominals(response.get("nominals"))
        if (request != 1 or actual != 1) and response.get("ticker") != symbol:
            raise ValueError("SIMULATION_IDENTITY_UNVERIFIED")
        return {**response, "requested_nominals": request}
    raise ValueError("SIMULATION_NOMINAL_PROBES_REJECTED")


def investment_evidence(simulation, quantity):
    """Preserve the original amounts alongside the unit prices used in cross-checks."""
    result = {"simulated_nominals": simulation["nominals"]}
    if "requested_nominals" in simulation:
        returned_nominals(simulation["requested_nominals"])
        result["requested_nominals"] = simulation["requested_nominals"]
    for field in ("amount_invested", "amount_invested_ars"):
        amount = simulation.get(field)
        if quantity != 1 and amount is not None:
            result["source_" + field] = amount
            amount = number(amount) / quantity
            if amount <= 0:
                raise ValueError("SIMULATION_INVESTMENT_INVALID")
            # The IOL price is per 100 VN in payment currency, never an ARS
            # price to be divided by a currency conversion or a lot again.
            if (field == "amount_invested" and
                    abs(number(simulation.get("dirty_price_per100")) / 100 - amount) > Decimal("1e-6")):
                raise ValueError("SIMULATION_DIRTY_PRICE_MISMATCH")
            amount = str(amount)
        result[field] = amount
    return result


def valid_nominal_provenance(analytics, contract):
    """Fail closed on mixed old/new proofs or a rescaled investment or schedule."""
    try:
        flows = analytics["flows"]
        if flows["source"] == LEGACY_FLOW_SOURCE:
            if returned_nominals(flows.get("simulated_nominals", 1)) != 1 or "source_total_to_collect" in flows:
                return False
            if contract is None:
                return True
            proof = contract["fixed_income_evidence"]
            return (contract["metadata_source"] == LEGACY_METADATA
                    and returned_nominals(proof["simulated_nominals"]) == 1)
        if flows["source"] != ADAPTIVE_FLOW_SOURCE or contract["metadata_source"] != ADAPTIVE_METADATA:
            return False
        proof = contract["fixed_income_evidence"]
        quantity = returned_nominals(proof["simulated_nominals"])
        if (quantity <= 1 or returned_nominals(flows["simulated_nominals"]) != quantity
                or flows["entry_authority"] is not False
                or contract["paper_quantity_policy"] != "NORMALIZED_CASH_PER_NOMINAL"
                or any(contract[k] != "NO_VERIFICADO" for k in ("broker_minimum_quantity", "broker_quantity_step"))
                or any(number(contract[k]) != 1 for k in ("minimum_quantity", "quantity_step",
                                                          "paper_quantity_min", "paper_quantity_step"))
                or any(number(proof[k]) != 1 for k in ("paper_minimum_nominal", "paper_quantity_step_nominal"))):
            return False
        field = "amount_invested_ars" if contract["currency"] == "ARS" else "amount_invested"
        if number(proof[field]) <= 0:
            return False
        for k in ("amount_invested_ars", "amount_invested"):
            if proof.get(k) is not None or proof.get("source_" + k) is not None:
                if number(proof[k]) <= 0 or number(proof[k]) != number(proof["source_" + k]) / quantity:
                    return False
        if (proof.get("amount_invested") is not None and
                abs(number(proof["dirty_price_per100"]) / 100 - number(proof["amount_invested"])) > Decimal("1e-6")):
            return False
        total = sum((number(row["amount"]) for row in flows["value"]), Decimal(0))
        return total > 0 and abs(total * quantity - number(flows["source_total_to_collect"])) <= Decimal("0.000001")
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
        return False


def single_payment_reference(key, capture, analytics, simulation, lot):
    """Compare a BILL's explicit final amount with dated independent terms.

    Only a verified single bullet is eligible when analytics has no coupon rows.
    The simulation must still prove principal, dates and interest separately.
    """
    from rc6_shadow_runtime.debt_issuer import single_payment
    if not key or analytics.get("instrument_type") != "BILL" or simulation.get("instrument_type") != "BILL":
        return None
    terms = single_payment(key, capture)
    if not terms:
        return None
    try:
        inputs = analytics["calculation_inputs"]
        final = number(analytics["prices"]["final_amount"])
        paid = number(simulation["total_to_collect"]) / returned_nominals(simulation["nominals"])
        if (analytics["ticker"] != key[0] or simulation["ticker"] != key[0]
                or terms["payment_currency"] != simulation["payment_currency"]
                or inputs["issue_date"].split("T")[0] != terms["issue_date"]
                or inputs["maturity_date"].split("T")[0] != terms["maturity"]
                or number(analytics["yields"]["rate"]) != number(terms["tem"])
                or number(terms["quote_vn"]) != lot or number(inputs["nominal_value"]) != lot
                or number(analytics["prices"]["nominal_value"]) != lot
                or abs(paid - terms["final_per_vn"]) > Decimal("1e-12")
                or abs(final / lot - terms["final_per_vn"]) > Decimal("1e-12")):
            return None
        return {"period_number": 1, "date": terms["maturity"], "opening_balance": lot,
                "interest": final - lot, "amortization": lot, "cash_flow": final, "residual_balance": 0}
    except (AttributeError, DecimalException, KeyError, TypeError, ValueError):
        return None

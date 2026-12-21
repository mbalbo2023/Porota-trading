"""Offhost illustrative ask-side cash/interest arithmetic, never a placement.

IOL OpenAPI GET repos/quotes: bid belongs to colocador, ask to tomador.
No native book timestamp or matching/queue contract is proven by that schema.
Do not use this PoC as the production matching authority.
"""
from decimal import Decimal, ROUND_DOWN
from datetime import datetime, time
from bs_instrument_contracts import decimal_value
from iol_rest_readonly_rc6 import _repo_first_level
from rc6_cauciones_contract import COLOCADORA_OPEN, COLOCADORA_CLOSE, theoretical_liquidity_date
from rc6_shadow_runtime.repo_execution import TZ, _fees, PARTICIPATION
from ak_byma_calendar import es_dia_habil_operativo

D = Decimal

def scenario(levels, *, term, at, cash_after_reserve, participation=PARTICIPATION):
    result = dict(scope="SYNTHETIC_ASK_SIDE_SCENARIO_ONLY", state="HOLD",
                  entry_authority=False, execution_verified=False, projected_fill=None,
                  provider_book_clock_verified=False, real_orders_sent=0, real_routes_used=[],
                  hypothetical_principal=None, hypothetical_net=None)
    try:
        if not isinstance(levels,list) or not levels:
            raise ValueError("REPO_EMPTY_RESPONSE")
        first = [r for r in levels if isinstance(r,dict) and type(r.get("position")) is int and r["position"] == 1]
        top, reason = _repo_first_level(first)
        if not top:
            raise ValueError(reason)
        # Explicitly require the two complete, normalized sides. Preserve the
        # existing crossed-book veto; do not infer actual rate matching from it.
        bid, ask = top.get("bid"), top.get("ask")
        if not isinstance(bid,dict) or not isinstance(ask,dict):
            raise ValueError("REPO_BOTH_SIDES_REQUIRED")
        amount = lambda x, n: decimal_value(x,n,positive=True)
        bid_rate, bid_size = (amount(bid[k], "bid_"+k) for k in ("rate","amount"))
        ask_rate, ask_size = (amount(ask[k], "ask_"+k) for k in ("rate","amount"))
        if bid_rate > ask_rate:
            raise ValueError("REPO_CROSSED_BID_ASK")
        days = term["term_days"]
        if type(days) is not int or not 1 <= days <= 90 or type(term["term_id"]) is not int:
            raise ValueError("REPO_TERMS_INVALID")
        if any(k in top and top[k]!=val for k,val in
               (("term_days",days),("term_id",term["term_id"]),("currency","ARS"))):
            raise ValueError("REPO_IDENTITY_MISMATCH")
        local = at.astimezone(TZ)
        due = datetime.fromisoformat(term["due_date"]).date()
        if (not es_dia_habil_operativo(local.date()) or not es_dia_habil_operativo(due)
                or due != theoretical_liquidity_date(local.date(),"PESOS"+str(days))
                or not COLOCADORA_OPEN <= local.time() < COLOCADORA_CLOSE):
            raise ValueError("REPO_CALENDAR_OR_WINDOW_INVALID")
        minimum = amount(term["min_amount"],"minimum")
        max_amount = amount(term["max_amount"],"maximum") if "max_amount" in term else None
        fraction = amount(participation,"participation")
        cash = decimal_value(cash_after_reserve,"cash",nonnegative=True)
        if fraction > 1 or (max_amount is not None and max_amount < minimum):
            raise ValueError("REPO_LIMIT_INVALID")
        # Reuse existing sensitivity assumption; does not imply this liquidity
        # is matched or executable. Bid size is not part of the calculation.
        cap = min(cash, ask_size*fraction)
        if max_amount is not None:
            cap = min(cap,max_amount)
        principal = cap.to_integral_value(rounding=ROUND_DOWN)
        result.update(observed_fixture_bid_rate=str(bid_rate),observed_fixture_bid_amount=str(bid_size),
                      observed_fixture_ask_rate=str(ask_rate),observed_fixture_ask_amount=str(ask_size),
                      participation_assumption=str(fraction), matching_authority=False)
        if principal < minimum:
            raise ValueError("REPO_ASK_SCENARIO_BELOW_MINIMUM")
        gross = (principal*ask_rate/100*days/D(365)).quantize(D(".01"),rounding="ROUND_HALF_UP")
        fees, _ = _fees("ARS","PESOS"+str(days),principal,ask_rate,days)
        result.update(state="HYPOTHETICAL_ECONOMICS_NO_FILL",hypothetical_principal=str(principal),
                      hypothetical_gross=str(gross),hypothetical_fees=str(fees),hypothetical_net=str(gross-fees),
                      reason="COUNTERPARTY_MATCHING_AND_CLOCK_UNVERIFIED")
    except (TypeError,ValueError,KeyError,ArithmeticError,AttributeError) as exc:
        result["reason"]=str(exc)
    return result

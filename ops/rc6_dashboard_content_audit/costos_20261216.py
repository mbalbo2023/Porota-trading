"""Replay the 16 Dec FI review and fee receipts in #292. No database or provider.

PYTHONPATH=/path/to/product python -B costos_20261216.py 292.zip
The export omits target prices and the full sequence before review. Check the
selected books with three target sensitivities, never infer a missing triple.
Counterfactual tariffs retain the actual fills and cannot establish execution.
"""
from collections import Counter
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from be_paper_engine import PaperBroker
from bs_instrument_contracts import InstrumentContract
from rc6_fixed_income_horizon import scenario
from rc6_performance.costs import paper_cost_contract
from rc6_shadow_runtime import debt_execution as debt


PIN = "0429abe008978c364f9a32b6a27dba6215fa1fea77b21cd7d8671e65000d3728"
SOURCE = "08f9a136deb51a80b087960865fd1d7a6cb4c71b"
CAPS = ("0.02", "0.035", "0.05")
clock = datetime.fromisoformat


class Proxy:
    _spot_fill_price = PaperBroker._spot_fill_price
    slippage = D(".0002")
    participation = D(".10")


def replay(path):
    if not __debug__:
        raise RuntimeError("Assertions required")
    raw = Path(path).read_bytes()
    assert sha256(raw).hexdigest() == PIN
    with ZipFile(BytesIO(raw)) as bundle:
        src = json.loads(bundle.read("inspect.json"))
    chunk, = src["chunks"]
    r = chunk["report"]
    f = r["fi_proof"]
    assert src["source_sha"] == SOURCE and src["state"] == "OBSERVED"
    assert src["read_only"] and chunk["query_only"] and src["shadow_isolated"]
    assert src["operating_mode"] == "PRODUCTION_PAPER" and src["execution_mode"] == "SIMULATION"
    assert src["orders_guard"] == "BLOCKED" and src["postflight"]["orders"] == src["provider_requests"] == 0
    assert chunk["real_orders_sent"] == f["real_orders_sent"] == 0 and not f["entry_authority"]
    assert (f["age"], f["depth_pct"], f["slip_bps"]) == (120, 10, 2)
    rows = [x for x in f["rows"] if (x.get("actual") or {}).get("closed")]
    sales = {v["ref"]: v for v in r["gates_cut"]["sales"]}
    assert len(rows) == len(sales) == len(r["gates_cut"]["sales"]) == 17
    assert {x["actual"]["ref"] for x in rows} == sales.keys()
    fees, positive, missing = Counter(), Counter(), []
    results, delays, waits, gaps = [], [], [], []
    earlier_books = 0
    for x in rows:
        assert x["stage"] == "VERIFIED" and x["gate"] == "OPENED_SIMULATED"
        symbol, family, market, unit, term = x["key"]
        a = x["actual"]
        s, = a["scenario"]
        sale = sales[a["ref"]]
        assert sale["key"] == x["key"] and sale["cause"] == a["cause"] == "MAX_HOLD_PAPER"
        model, opened, due = map(clock, (x["model_at"], a["opened"], x["planned"]))
        at, deadline, closed = map(clock, (s["evaluated_at"], s["deadline_at"], a["closed"]))
        assert due == model + debt.HORIZON == clock(s["review_at"])
        assert model <= opened < due <= at < closed < deadline and s["decision"] == "EXIT"
        assert deadline == clock(x["deadline"]) and closed == clock(sale["sale"])
        delays.append((at - due).total_seconds())
        waits.append((closed - at).total_seconds())
        # The stored SELL decided_at is the observed quote, not the writer clock.
        earlier_books += clock(sale["at"]) < at
        qty, factor, entry = map(D, (x["vn"], x["multiplier"], x["entry"]))
        assert D(x["risk"]["candidate_stop_risk"]) == D(x["debit"])
        spec = InstrumentContract(symbol, family, unit, market, term, factor, D(x["step"]),
                                  "PAPER_SHADOW_VN", minimum_quantity=D(x["minimum"]))
        def cost(instant, channel=None):
            return paper_cost_contract(family, unit, instant, symbol=symbol, market=market,
                                       settlement=term, market_data_channel=channel)
        proposed, bought = cost(model, "IOL_REST"), cost(opened, "IOL_REST")
        reviewed, sold = cost(at), cost(closed)
        assert proposed.diagnostic()["policy_sha256"] == x["fee_digest"] == bought.diagnostic()["policy_sha256"]
        assert (proposed.diagnostic()["schedule_sha256"] == reviewed.diagnostic()["policy_sha256"]
                == sold.diagnostic()["policy_sha256"])
        legs = [z for z in r["decisions_today"]["fills"] if z["ref"] == a["ref"]]
        buy, sell = sorted(legs, key=lambda z: z["side"])
        assert (buy["side"], sell["side"]) == ("BUY_SIMULATED", "SELL_SIMULATED")
        assert all(z["key"] == [symbol, family, term, unit, market] and D(z["quantity"]) == qty for z in legs)
        assert clock(buy["at"]) == opened and clock(sell["at"]) == closed and D(buy["price"]) == entry
        debit, gross = entry * factor * qty, D(sell["price"]) * factor * qty
        assert bought.leg_cost(debit, decision_at=opened) == D(x["entry_fee"]) == D(buy["costs"])
        assert sold.leg_cost(gross, decision_at=closed) == D(sell["costs"])
        fees[family] += 2
        _, rebate = sold.sale_cost(buy_notional=debit, sell_notional=gross, buy_quantity=qty,
                                   sell_quantity=qty, bought_at=opened, decision_at=closed,
                                   intraday_eligible=True)
        shadow, _ = debt._fee_contract(x["key"], closed)
        other = (gross - debit - shadow.leg_cost(debit, decision_at=opened)
                 - shadow.leg_cost(gross, decision_at=closed, rebated=True))
        positive.update(actual=D(a["net"]) > 0, smaller_leg_rebate=D(a["net"]) + rebate > 0,
                        shadow_tariff=other > 0, before_fees=gross > debit)
        if not s["books"]:
            assert s["reason"] == "FI_REVIEW_BIDS_UNVERIFIED" and int(s["spaced"]) == 0
            missing.append((x["id"], symbol, int(s["distinct_bids"])))
            continue
        assert s["reason"] == "FI_REVIEW_NET_INSUFFICIENT" and int(s["spaced"]) == len(s["books"]) == 3
        stamps = [clock(b[1]) for b in s["books"]]
        intervals = [(b-a).total_seconds() for a, b in zip(stamps, stamps[1:])]
        assert all(60 <= gap <= f["age"] for gap in intervals)
        assert all(opened <= clock(b[1]) <= clock(b[2]) <= at and D(b[5])*Proxy.participation >= qty
                   for b in s["books"])
        gaps.extend(intervals)
        broker = Proxy()
        for cap in CAPS:
            broker.target_gain_pct = D(cap)
            replayed = scenario([D(b[3]) for b in s["books"]], D(s["books"][-1][4]),
                elapsed_s=intervals, remaining_s=(deadline-at).total_seconds(), entry_price=entry,
                entry_cost=D(x["entry_fee"]), quantity=qty, contract=spec, at=at, broker=broker, costs=reviewed)
            for k, v in replayed.items():
                assert (s[k] is v if type(v) is bool else D(v) == D(s[k])), (x["id"], k)
        assert replayed["qualified"] is False
        results.append((x["id"], symbol, D(s["projected_move"]), D(s["net_advantage_after_stress"])))
    assert sum(fees.values()) == 34 and len(results) == 15 and len(missing) == 2
    return dict(source_sha=SOURCE, sales=len(rows), fee_legs=fees, scenarios=len(results),
                books=3*len(results), missing_series=missing, positive_move=sum(x[2] > 0 for x in results),
                best_advantage=max(results, key=lambda x: x[3]), target_sensitivities=CAPS,
                gap_seconds=[min(gaps), max(gaps)], review_delay_seconds=[min(delays), max(delays)],
                review_to_sale_seconds=[min(waits), max(waits)], earlier_sell_quotes=earlier_books,
                positive_same_fills=positive, entry_authority=False, real_orders_sent=0)


if __name__ == "__main__":
    print(json.dumps(replay(sys.argv[1]), sort_keys=True, allow_nan=False, default=str))

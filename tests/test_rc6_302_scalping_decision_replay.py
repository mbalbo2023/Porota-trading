"""SHADOW comparison on a fictitious one-position PAPER ledger."""
from decimal import Decimal
from hashlib import sha256

import pytest

from scripts.rc6_scalping_decision_replay import compare


AT = "2026-12-15T15:00:00+00:00"
END = "2026-12-15T15:05:00+00:00"
KEY = "SCALPING:SAMPLE:CEDEARS:BYMA:ARS:A-24HS:" + AT


def example():
    signal = dict(id=1, binding=True, inputs_agree=True, gate="APPROVE", mode="SHADOW", passed=False,
                  engine="SCALPING", art=AT, family="CEDEARS", symbol="SAMPLE", ratio="0.67", threshold="1.2")
    link = [1, "SAMPLE", "CEDEARS", sha256(b"example").hexdigest(), True]
    data = dict(equity=[signal, dict(signal, id=2, gate="BLOCKED")], links=[link], integrity={})
    chunk = dict(query_only=True, real_orders_sent=0, observed_at_utc=END, report=dict(causal=data))
    probe = dict(chunks=[chunk], state="OBSERVED", read_only=True, orders_guard="BLOCKED",
                 operating_mode="PRODUCTION_PAPER", execution_mode="SIMULATION",
                 source_sha="a"*40, shadow_isolated=True)
    gate = dict(evaluated_at=AT, technical_gate="APPROVE", patrimonial_gate="APPROVE",
                final_result="OPENED_SIMULATED", decision_key=KEY)
    entry = dict(gate_receipts=[gate], gate_receipts_truncated=False, state="RECORDED_ATOMIC_ADMISSION",
                 atomic_admission_key="PAPER_ADMISSION:" + KEY, captured_at=AT, admission_at=AT,
                 recorded_economics=dict(passed=False))
    buy = dict(id=1, paper_id="example", side="BUY_SIMULATED", quantity="2", price="100",
               costs="1", slippage="0.1", filled_at=AT, source="PRODUCTION_PAPER")
    sale = dict(buy, id=2, side="SELL_SIMULATED", quantity="1", filled_at=END, price="101")
    trade = dict(entry_assessment=entry, paper_id="example", symbol="SAMPLE", asset_class="CEDEARS",
                 market="BYMA", currency="ARS", settlement="A-24HS", opened_at=AT, closed_at=END,
                 source="PRODUCTION_PAPER", ledger_state="RECONCILED", effective_state="CLOSED",
                 quantity="2", realized_fees="3", realized_gross_pnl="2", realized_net_pnl="-1",
                 exit_assessment=dict(original_exit_reason="EOD_PAPER"), fills=[buy, sale, dict(sale, id=3)])
    ledger = dict(operations=[trade], known_at=END, safety=dict(mode="PRODUCTION_PAPER", native_real_orders_sent=0),
                  release_sha=probe["source_sha"], state="COMPLETE", coverage=dict(all_retained_rows_read=True))
    return probe, ledger


@pytest.mark.parametrize("exit_price,net", [("101", "-1"), ("105", "7")])
def test_outcome_cannot_influence_entry_and_slippage_is_not_charged_twice(exit_price, net):
    probe, ledger = example()
    row = ledger["operations"][0]
    for fill in row["fills"][1:]:
        fill["price"] = exit_price
    row.update(realized_gross_pnl=str(Decimal(net) + 3), realized_net_pnl=net)
    result = compare(probe, ledger)
    assert not result["entry_authority"] and result["opportunity_on_blocked_signals"] == "NO_VERIFICADO"
    assert (result["approved_signals"], result["observed_signals"]) == (1, 2)
    groups = result["by_currency"]["ARS"]
    assert groups["vetoed"] == groups["SCALPING"] == groups["EOD_PAPER"] == groups["observed"]
    assert groups["observed"]["net"] == Decimal(net)
    assert groups["observed"]["slippage_in_gross"] == Decimal("0.4")
    assert groups["observed"]["fills"] == 3


@pytest.mark.parametrize("fault", ["mixed_release", "future", "duplicate", "missing", "economic", "clock", "fee"])
def test_unreconciled_cohort_is_not_scored(fault):
    probe, ledger = example()
    data = probe["chunks"][0]["report"]["causal"]
    row = ledger["operations"][0]
    if fault == "mixed_release":
        ledger["release_sha"] = "b"*40
    elif fault == "future":
        ledger["known_at"] = AT
    elif fault == "duplicate":
        row["fills"][2]["id"] = 2
    elif fault == "missing":
        data["links"] = []
    elif fault == "economic":
        data["equity"][0]["passed"] = True
    elif fault == "clock":
        entry = row["entry_assessment"]
        entry["gate_receipts"][0]["decision_key"] = KEY.replace(AT, END)
        entry["atomic_admission_key"] = "PAPER_ADMISSION:" + KEY.replace(AT, END)
    else:
        row["fills"][2]["costs"] = "0"
    with pytest.raises(ValueError):
        compare(probe, ledger)


def test_time_exits_preceding_admission_coverage_are_reconciled_separately():
    probe, ledger = example()
    sample = ledger["operations"][0]
    older = dict(sample, paper_id="old", currency="USD_MEP", entry_assessment={},
                 fills=[dict(f, id=f["id"]+3, paper_id="old") for f in sample["fills"]],
                 exit_assessment=dict(original_exit_reason="MAX_HOLD_PAPER"))
    ledger["operations"].append(older)
    result = compare(probe, ledger)
    assert set(result["by_currency"]) == {"ARS"}
    history = result["temporal_history"]
    assert history["counterfactual_exit_pnl"] == "NO_VERIFICADO"
    for unit, reason in [("USD_MEP","MAX_HOLD_PAPER"),("ARS","EOD_PAPER")]:
        cohort = history["by_currency"][unit][reason]
        assert cohort["positions"] == cohort["losses"] == cohort["gross_positive_net_nonpositive"] == 1
        assert cohort["original_assessments"] == 0
        assert cohort["net"] == -1
    older["fills"][1]["costs"] = "0"
    with pytest.raises(ValueError, match="FILL_SUM_MISMATCH"):
        compare(probe, ledger)

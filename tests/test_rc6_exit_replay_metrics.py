import sys
from pathlib import Path
from decimal import Decimal as D

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rc6_performance.replay import ExitPolicy, ExitReplay
from rc6_performance.metrics import decision_funnel, exit_latencies
from test_rc6_performance_costs import fees


def book(at="2026-09-09T14:00:00Z", bid="100", size="100"):
    return dict(symbol="GGAL", asset_class="ACCIONES", settlement="A-24HS", currency="ARS", market="BYMA",
                bid=bid, ask=str(D(bid)+1), bid_size=size, ask_size=size,
                observed_at=at, book_at=at, source="PPI_PRIMARY")


def entry():
    return {k: v for k, v in book().items() if k in {"symbol", "asset_class", "settlement", "currency", "market"}} | {
        "opened_at": "2026-09-09T14:00:00Z", "decision_at": "2026-09-09T14:00:00Z",
        "entry_price": "100", "quantity": "3", "score": ".7"}


def replay(policy=None):
    return ExitReplay(entry(), policy or ExitPolicy("BASELINE", D(".02"), D(".05"), 3600), fees(),
                      eod_at="2026-09-09T19:50:00Z", session_close_at="2026-09-09T20:00:00Z", slippage="0")


def test_same_entry_stop_partial_fills_and_repeated_book_budget():
    state = replay()
    q = book("2026-09-09T14:01:00Z", "97", "10")
    first = state.advance(q, as_of=q["observed_at"])
    assert first["state"] == "EXIT_PENDING" and first["remaining"] == 2
    assert state.advance(q, as_of=q["observed_at"])["remaining"] == 2
    second = book("2026-09-09T14:02:00Z", "103", "20")
    final = state.advance(second, as_of=second["observed_at"])
    assert final["state"] == "CLOSED" and final["reason"] == "STOP_PAPER"
    assert len(final["fills"]) == 2 and final["real_order_routes"] == []
    assert final["schema"] == "rc6.exit-counterfactual.v2"
    assert final["mode"] == "PAPER_COUNTERFACTUAL"
    assert final["decision_effect"] == "NONE" and final["entry_authority"] is False
    assert final["evidence_scope"] == "HYPOTHETICAL_EXIT_ONLY"


def test_eod_precedes_stop_and_target_and_never_executes_overnight():
    state = replay(ExitPolicy("factual", D(".02"), D(".05"), 99999))
    q = book("2026-09-09T19:50:00Z", "90")
    assert state.advance(q, as_of=q["observed_at"])["reason"] == "EOD_PAPER"
    state = replay(ExitPolicy("factual", D(".02"), D(".05"), 99999))
    assert state.advance(None, as_of="2026-09-09T19:50:00Z")["state"] == "EXIT_PENDING"
    q = book("2026-09-10T14:00:00Z", "110")
    assert state.advance(q, as_of=q["observed_at"])["fills"] == []


def test_max_hold_detects_without_quote_and_future_book_cannot_execute():
    state = replay()
    result = state.advance(None, as_of="2026-09-09T15:00:00Z")
    assert result["reason"] == "MAX_HOLD_PAPER"
    q = book("2026-09-09T15:01:00Z", "110")
    assert state.advance(q, as_of="2026-09-09T15:00:00Z")["fills"] == []
    with pytest.raises(ValueError, match="TIME_REVERSED"):
        state.advance(None, as_of="2026-09-09T14:00:00Z")


def test_factual_and_candidate_are_deterministic_and_do_not_promote():
    policies = [ExitPolicy("BASELINE", D(".02"), D(".05"), 3600), ExitPolicy("TP_DIAGNOSTIC", D(".02"), D(".01"), 3600)]
    def run():
        states = [replay(p) for p in policies]
        for q in [book("2026-09-09T14:10:00Z", "102"), book("2026-09-09T15:00:00Z", "101")]:
            for state in states: state.advance(q, as_of=q["observed_at"])
        return [s.result() for s in states]
    assert run() == run()
    factual, candidate = run()
    assert factual["reason"] == "MAX_HOLD_PAPER" and candidate["reason"] == "TAKE_PROFIT_PAPER"
    assert factual["factual_entry"] == candidate["factual_entry"]


def test_break_even_once_armed_survives_pullback_and_trailing_uses_only_observed_high():
    state = replay(ExitPolicy("BE_DIAGNOSTIC", D(".02"), D(".05"), 3600, minimum_net_lock=D(".001")))
    q = book("2026-09-09T14:01:00Z", "102")
    assert state.advance(q, as_of=q["observed_at"])["state"] == "OPEN"
    q = book("2026-09-09T14:02:00Z", "100.5")
    result = state.advance(q, as_of=q["observed_at"])
    assert result["state"] == "CLOSED" and result["reason"] == "STOP_PAPER"
    # A gap through modeled break-even is not a guaranteed nonnegative net fill.
    assert result["net"] < 0 and not result["economic_edge_validated"]
    trailing = replay(ExitPolicy("TRAIL_DIAGNOSTIC", D(".02"), D(".05"), 3600, trailing_fraction=D(".01")))
    q = book("2026-09-09T14:01:00Z", "102")
    assert trailing.advance(q, as_of=q["observed_at"])["state"] == "OPEN"
    q = book("2026-09-09T14:02:00Z", "100.9")
    assert trailing.advance(q, as_of=q["observed_at"])["reason"] == "STOP_PAPER"


def test_missing_lineage_is_exposed_without_quote_time_becoming_decision_time():
    snapshots = [{"decision_key": "a", "captured_at": book()["observed_at"], "quote_used": book(),
                  "decision": {"technical_gate": "APPROVE", "final_result": "BLOCKED", "reason": "risk_limit"},
                  "runtime": {"strategy_version": "old"}}]
    report = decision_funnel(snapshots * 2)
    assert report["decisions"] == 1 and report["stages"]["REJECTED"] == 1
    assert report["lineage"][0]["decision_at"] is None
    assert report["evidence_gaps"]["git_sha"] == 1


def test_exit_latencies_separate_phases_and_unknown_final_fill():
    probes = [dict(paper_id="p", stage="CONDITION", at="2026-09-09T14:00:00Z"),
              dict(paper_id="p", stage="INTENT_COMMITTED", at="2026-09-09T14:00:01Z"),
              dict(paper_id="p", stage="FINAL_FILL", at="2026-09-09T14:00:10Z")]
    fs = [dict(paper_id="p", side="SELL_SIMULATED", filled_at="2026-09-09T14:00:03Z")]
    result = exit_latencies(probes, fs)
    assert result["seconds"]["condition_to_intent"]["p99"] == 1
    assert result["seconds"]["first_fill_to_final_fill"]["max"] == 7
    assert result["causal_sqlite_attribution"] == "NO_VERIFICADO"

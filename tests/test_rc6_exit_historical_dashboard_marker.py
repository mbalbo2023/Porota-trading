"""Historical auxiliary receipts must not create current native turns, signals or fills."""
from rc6_dynamic_universe.iol_coverage import scanner_turns
from rc6_trader_dashboard.capacity import _turns


def test_unavailable_counterfactual_is_not_counted_as_buy_or_negative_signal():
    family = "ACCIONES"
    row = {"request": ["GGAL", family, "A-24HS"], "stage": "PAPER_ENTRY",
           "reason": "PAPER_BROKER_CALLED", "priority": "HOT",
           "allow_new_openings": True, "fresh_pair": True, "read_started": True,
           "decision_state": "RECORDED", "action": "HOLD",
           "signal_veto": "EXIT_READER_UNAVAILABLE",
           "exit_signal_shadow": {"mode": "SHADOW", "entry_authority": False,
                                  "decision_effect": "NONE", "state": "NO_VERIFICADO",
                                  "replay_state": "EXACT_REPLAY_UNAVAILABLE"}}
    row["exit_shadow_recovery"] = {"mode": "SHADOW", "entry_authority": False,
                                   "decision_effect": "NONE", "state": "SIGNAL_REOBSERVED",
                                   "reader_heartbeat_at": "fixture", "gateway_generation": "fixture",
                                   "prior_decision_key": "old"}
    turns = scanner_turns([row], {})
    assert turns[family] == {"ENTRY_EVALUATION": 1, "DECISIONS": 1}
    _, status = _turns({"scanner_turns": turns}, family, {"selected": 1, "fresh_pairs": 1})
    assert "compras PAPER simuladas 0" in status
    assert "Shadow" not in status and "favorables verificados" not in status
    row.update(action="BUY", decision_key="current")
    row["exit_signal_shadow"].update(state="OBSERVED", signal="BUY")
    assert scanner_turns([row], {})[family] == {
        "ENTRY_EVALUATION": 1, "NATIVE_BUY": 1, "DECISIONS": 1}

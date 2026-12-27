"""Historical offline recovery algorithm and current native scanner isolation.

The legacy observer is deliberately called by this fixture only, after native
PAPER has completed. Live PAPER no longer evaluates retrospective diagnostics.
"""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from test_rc6_exit_signal_shadow import AT, native
import rc6_exit_signal_shadow as shadow


def stamp(seconds):
    return (datetime.fromisoformat(AT) + timedelta(seconds=seconds)).isoformat()


@pytest.fixture
def scanner(tmp_path, monkeypatch):
    # Only the IOL transport and economic model are synthetic. Existing EXIT
    # snapshots, decision keys, gates and scanner receipts are used as-is.
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    clock = [AT]
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store, clock_fn=lambda: clock[0], require_supervisor=True,
                         daily_loss_pct=None)
    calls = []
    pending, latest_admitted = {}, [{}]
    policy = dict(state="PASS", open_positions=1, limit=2)

    def buy(q, at):
        calls.append(at)
        return "BUY", Decimal(1), "FI_NATIVE_INTRADAY_MODEL_CANDIDATE", {}

    def refuse(q, score, features):
        # A valid signal and capacity can still be refused by a later gate.
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _, error = broker._timed_admission(q, connection=db, features=features)
            assert not error
            features["sector_locked"] = policy.copy()
        latest_admitted[0] = features
        return False, "SYNTHETIC_LATER_VETO", None

    monkeypatch.setattr(broker, "_decide_fixed_income", buy)
    monkeypatch.setattr(broker, "_candidate_economics", lambda *a: {"passed": True})
    monkeypatch.setattr(broker, "admit_paper_candidate", refuse)
    monkeypatch.setattr(shadow, "_sector", lambda *_: dict(state=policy["state"],
                        positions=policy["open_positions"], limit=policy["limit"]))

    def tick(second, *, ready=True, generation="a", event=None, reader=None,
             funded=True, fresh=True, settlement="A-24HS", legacy_observer=True):
        clock[0] = at = stamp(second)
        event_at = stamp(second if event is None else event)
        with store.connect() as db:
            db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (at,))
            db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,?,'')",
                       (stamp(reader) if reader is not None else at, "READY" if ready else "DEGRADED"))
        original = native("BONOS")
        identity = [original.symbol, "BONOS", original.market, original.currency, settlement]
        evidence = dict(original.iol_trade_evidence, gateway_generation=generation * 64, identity=identity,
                        trade_at=event_at, received_at=event_at, quote_received_at=at)
        q = replace(original, settlement=settlement, observed_at=at, book_at=event_at, trade_at=event_at,
                    iol_trade_evidence=evidence)
        row = dict(identity=identity, fresh_pair=fresh, read_started=True,
                   trade_at=event_at, book_at=event_at, quote_at=at)
        broker.on_quote(q, scanner_receipt=row, allow_new_openings=funded,
                        opening_block_reason="" if funded else "NO_BUDGET", observation_only=not funded)
        if not legacy_observer:
            return row
        # The historical algorithm is retained only as an isolated offline
        # diagnostic. The native scanner now leaves an honest unknown marker.
        features = {}
        with store.connect() as db:
            if row.get("decision_key"):
                raw = db.execute("SELECT features_json FROM paper_decisions WHERE decision_key=?",
                                 (row["decision_key"],)).fetchone()
                if raw:
                    features = json.loads(raw[0])
        if not ready:
            if not features:
                features = broker.decide(q)[3]
            if features.get("exit_signal_shadow"):
                features["exit_signal_shadow"] = shadow.observe(store, q, at, lambda: buy(q, at))
                if row.get("decision_state") == "RECORDED":
                    row["exit_signal_shadow"] = features["exit_signal_shadow"]
        elif row.get("action") == "BUY":
            features = latest_admitted[0]
        shadow.follow(pending, q, row, features, funded=funded)
        return row
    return tick, store, policy, calls


def test_recovery_only_links_new_native_turn_preserving_the_actual_veto(scanner):
    tick, store, _, calls = scanner
    first = tick(0, ready=False)
    assert first["action"] == "HOLD" and first["exit_signal_shadow"]["signal"] == "BUY"
    assert first["exit_shadow_recovery"]["state"] == "TRACKING"
    current = tick(10)
    trace = current["exit_shadow_recovery"]
    assert current["action"] == "BUY"
    assert trace["state"] == "SIGNAL_REOBSERVED"
    assert trace["prior_decision_key"] == first["decision_key"] != current["decision_key"]
    assert trace["entry_authority"] is False and trace["decision_effect"] == "NONE"
    assert trace["reader_heartbeat_at"] == stamp(10)
    assert calls == [stamp(0), stamp(10)]
    assert not store.open_positions()
    with store.connect() as db:
        rows = db.execute("SELECT action FROM paper_decisions ORDER BY id").fetchall()
        assert [r[0] for r in rows] == ["HOLD", "BUY"]
        assert [tuple(r) for r in db.execute("SELECT final_result,reason FROM trade_gate_evaluations")] == [
            ("BLOCKED", "SYNTHETIC_LATER_VETO")]
    assert "exit_shadow_recovery" not in tick(65)


def test_reobserved_signal_is_not_an_extra_turn_or_a_fill(scanner):
    from rc6_dynamic_universe.iol_coverage import scanner_turns
    from rc6_trader_dashboard.capacity import _turns
    tick, _, _, _ = scanner
    tick(0, ready=False)
    row = tick(10)
    key = row["identity"]
    row.update(stage="PAPER_ENTRY", priority="WARM", allow_new_openings=True,
               reason="PAPER_BROKER_CALLED", request=[key[0], key[1], key[4]])
    turns = scanner_turns([row], {})
    assert turns[key[1]] == {"ENTRY_EVALUATION": 1, "NATIVE_BUY": 1, "DECISIONS": 1,
                             "EXIT_SHADOW_REOBSERVED": 1}
    _, status = _turns({"scanner_turns": turns}, key[1], {"selected": 1, "fresh_pairs": 1})
    assert "otra vez" in status and "no confirma una compra" in status
    row["exit_shadow_recovery"]["prior_decision_key"] = row["decision_key"]
    assert "EXIT_SHADOW_REOBSERVED" not in scanner_turns([row], {})[key[1]]


@pytest.mark.parametrize("changes", [
    {"generation": "b"}, {"fresh": False}, {"funded": False}, {"event": 0},
    {"reader": 0}, {"settlement": "INMEDIATA"},
])
def test_discard_invalid_or_unfunded_transitions(scanner, changes):
    tick, _, _, _ = scanner
    tick(0, ready=False)
    result = tick(10, **changes).get("exit_shadow_recovery", {})
    assert result.get("state") != "SIGNAL_REOBSERVED"


def test_latest_block_supersedes_older_pair_and_keeps_its_own_clock(scanner):
    tick, _, _, _ = scanner
    first = tick(0, ready=False)
    duplicate = tick(1, ready=False, event=0)
    assert duplicate["decision_state"] == "NO_NEW_DECISION"
    second = tick(60, ready=False)
    assert second["exit_shadow_recovery"]["state"] == "REPLACED"
    assert second["exit_shadow_recovery"]["prior_decision_key"] == first["decision_key"]
    assert tick(130)["exit_shadow_recovery"]["prior_decision_key"] == second["decision_key"]


def test_repeated_receipt_does_not_reset_original_expiry(scanner):
    tick, _, _, _ = scanner
    tick(0, ready=False)
    tick(60, ready=False, event=0)
    assert tick(121)["exit_shadow_recovery"]["state"] == "EXPIRED"


@pytest.mark.parametrize("during_veto", [False, True])
def test_full_sector_disallows_shadow_recovery(scanner, during_veto):
    tick, _, policy, _ = scanner
    if not during_veto:
        tick(0, ready=False)
    policy.update(state="FAIL", open_positions=2)
    assert tick(10, ready=not during_veto)["exit_shadow_recovery"]["state"] == "SECTOR_BLOCKED"
    policy.update(state="PASS", open_positions=1)
    assert "exit_shadow_recovery" not in tick(75)


def test_unfunded_turn_consumes_pending_without_replaying_again(scanner):
    tick, _, _, _ = scanner
    tick(0, ready=False)
    assert tick(10, funded=False)["exit_shadow_recovery"]["state"] == "NO_FUNDED_TURN"
    assert "exit_shadow_recovery" not in tick(60)


def test_failed_comparison_cannot_replace_a_committed_native_veto(scanner, monkeypatch):
    tick, store, _, _ = scanner
    tick(0, ready=False)

    def fail(*args):
        raise ValueError("private")

    monkeypatch.setattr(shadow, "_recheck", fail)
    row = tick(10)
    trace = row["exit_shadow_recovery"]
    assert trace["state"] == "NO_VERIFICADO" and trace["diagnostic_error"] == "ValueError"
    assert "private" not in str(trace)
    assert not store.open_positions()
    with store.connect() as db:
        assert db.execute("SELECT reason FROM trade_gate_evaluations").fetchone()[0] == "SYNTHETIC_LATER_VETO"


def test_signal_requires_independent_second_exit_recheck(scanner, monkeypatch):
    tick, _, _, _ = scanner
    tick(0, ready=False)
    original = PaperBroker._timed_admission

    def lose_lock(self, *args, **kwargs):
        at, error = original(self, *args, **kwargs)
        if kwargs.get("connection") is not None:
            kwargs["features"]["exit_admission"]["locked"] = False
        return at, error

    monkeypatch.setattr(PaperBroker, "_timed_admission", lose_lock)
    assert tick(10)["exit_shadow_recovery"]["state"] == "EXIT_UNVERIFIED"



def test_native_veto_and_fresh_recheck_do_not_run_legacy_observer(scanner, monkeypatch):
    tick, store, _, calls = scanner
    monkeypatch.setattr(shadow, "observe", lambda *a, **kw: pytest.fail("inline learning"))
    monkeypatch.setattr(shadow, "follow", lambda *a, **kw: pytest.fail("inline correlation"))
    blocked = tick(0, ready=False, legacy_observer=False)
    assert blocked["action"] == "HOLD"
    assert blocked["exit_signal_shadow"]["state"] == "NO_VERIFICADO"
    assert "exit_shadow_recovery" not in blocked
    assert calls == []
    recovered = tick(10, legacy_observer=False)
    assert recovered["action"] == "BUY"
    assert "exit_shadow_recovery" not in recovered
    assert calls == [stamp(10)]
    with store.connect() as db:
        assert [r[0] for r in db.execute("SELECT action FROM paper_decisions ORDER BY id")] == ["HOLD", "BUY"]
        assert db.execute("SELECT reason FROM trade_gate_evaluations").fetchone()[0] == "SYNTHETIC_LATER_VETO"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

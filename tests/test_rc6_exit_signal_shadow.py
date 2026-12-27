from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from test_production_paper_v1634 import quote


AT = datetime(2026, 12, 14, 16, tzinfo=timezone.utc).isoformat()


def native(family="ACCIONES"):
    q = quote(at=AT)
    evidence = dict(identity=[q.symbol, family, q.market, q.currency, q.settlement],
                    gateway_generation="a"*64, trade_at=AT, received_at=AT,
                    quote_received_at=AT, price=str(q.last))
    return replace(q, asset_class=family, metadata_source="IOL_REST", iol_trade_evidence=evidence)


@pytest.fixture
def broker(tmp_path, monkeypatch):
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    store = PaperStore(str(tmp_path / "ledger.db"))
    with store.connect() as c:
        c.execute("INSERT INTO paper_supervisor_state VALUES (1,?,'RUNNING','')", (AT,))
        c.execute("INSERT INTO paper_exit_reader_state VALUES (1,?,'DEGRADED','open_positions=2, verified_books=1')", (AT,))
    return PaperBroker(store, clock_fn=lambda: AT, require_supervisor=True, daily_loss_pct=None)


@pytest.mark.parametrize("shadow", [False, True])
def test_shared_equity_signal_keeps_the_retired_source_excluded(broker, monkeypatch, shadow):
    q = native()
    prices = [Decimal(94)] * 17 + [Decimal(100)] * 3
    monkeypatch.setattr(broker.store, "signal_prices", lambda *a, **kw: prices)
    monkeypatch.setattr(broker, "_signal_prices_for_scoring",
                        lambda values, *_: (values, {"temporal_ready": True}))
    action, _, _, data = broker._signal_at(
        q, AT, q.asset_class, q.currency, {}, lambda gate, passed, **kw: passed,
        lambda *a, **kw: pytest.fail("expected eligible synthetic signal"), shadow=shadow)
    assert action == "BUY"
    assert data["gdelt_risk_shadow"] == {
        "mode": "RETIRED", "state": "DEPRECATED_EXCLUDED",
        "reason": "RETIRED_OPERATOR_DECISION_2026-10-02",
        "decision_effect": "EXCLUDED", "source": "NONE"}
    assert not broker.store.open_positions()


def test_exit_veto_preserves_fact_without_scoring_a_counterfactual(broker, monkeypatch):
    monkeypatch.setattr(broker.store, "signal_prices", lambda *a, **kw: pytest.fail("learning queried the signal vector"))
    q = native()
    action, score, reason, data = broker.decide(q)
    assert (action, score, reason) == ("HOLD", Decimal(0), "EXIT_READER_UNAVAILABLE")
    shadow = data["exit_signal_shadow"]
    assert shadow["reason"] == "EXIT_WITHHELD_EXACT_CAUSAL_INPUTS_NOT_CAPTURED"
    assert shadow["state"] == "NO_VERIFICADO" and "signal" not in shadow
    assert shadow["replay_state"] == "EXACT_REPLAY_UNAVAILABLE"
    assert "SECTOR_CENSUS_AT_VETO" in shadow["missing_inputs"]
    assert shadow["entry_authority"] is False and "candidate" not in data
    assert data["entry_gate_trace"]["checks"][-1]["gate"] == "MARKET_ADMISSION"
    assert data["entry_gate_trace"]["first_veto"] == reason
    assert data["exit_admission"]["reader_state"] == "DEGRADED"
    assert not broker.store.open_positions()


@pytest.mark.parametrize("observe_only", [False, True])
def test_even_a_candidate_is_only_one_hold_and_has_no_trade_effect(broker, monkeypatch, observe_only):
    import rc6_exit_signal_shadow as module
    q = native("BONOS")
    calls = []
    def candidate(q, at):
        calls.append(at)
        return "BUY", Decimal(1), "FI_NATIVE_INTRADAY_MODEL_CANDIDATE", {"candidate": {"action":"BUY"}}
    monkeypatch.setattr(broker, "_decide_fixed_income", candidate)
    monkeypatch.setattr(module, "observe", lambda *_: pytest.fail("inline observation"))
    monkeypatch.setattr(module, "_sector", lambda *_: pytest.fail("inline sector query"))
    monkeypatch.setattr(module, "follow", lambda *a, **kw: pytest.fail("inline correlation"))
    monkeypatch.setattr(broker, "_open", lambda *_: pytest.fail("attempted admission"))
    receipt = {}
    broker.on_quote(q, observation_only=observe_only, opening_block_reason="OBSERVE" if observe_only else "",
                    scanner_receipt=receipt)
    assert calls == []
    assert receipt["action"] == "HOLD" and receipt["exit_signal_shadow"]["state"] == "NO_VERIFICADO"
    assert "signal" not in receipt["exit_signal_shadow"]
    assert "exit_shadow_recovery" not in receipt
    from rc6_dynamic_universe.iol_coverage import scanner_turns
    row = dict(receipt, request=[q.symbol, q.asset_class, q.settlement], priority="WARM",
               observation_only=observe_only, stage="PAPER_ENTRY", fresh_pair=True,
               reason="PAPER_BROKER_CALLED", allow_new_openings=not observe_only)
    totals = scanner_turns([row], {})["BONOS"]
    assert totals == {"OBSERVATION_ONLY" if observe_only else "ENTRY_EVALUATION": 1,
                      "DECISIONS": 1, "EXIT_SHADOW_UNVERIFIED": 1}
    assert "NATIVE_BUY" not in totals and "BUY_SIMULATED" not in totals
    receipt["exit_signal_shadow"]["entry_authority"] = True
    assert scanner_turns([row], {})["BONOS"]["EXIT_SHADOW_UNVERIFIED"] == 1
    with broker.store.connect() as c:
        rows = c.execute("select action,features_json from paper_decisions").fetchall()
        assert len(rows) == 1 and rows[0][0] == "HOLD"
        data = json.loads(rows[0][1])
        assert "sector" not in data["exit_signal_shadow"]
        assert data["exit_admission"]["reader_state"] == "DEGRADED"
        frozen = json.loads(c.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchone()[0])
        assert frozen["quote_used"]["iol_trade_evidence"]["gateway_generation"] == "a"*64
        assert frozen["inputs_used"]["exit_signal_shadow"]["replay_state"] == "EXACT_REPLAY_UNAVAILABLE"
        assert frozen["inputs_used"]["exit_admission"]["reason"] == "EXIT_READER_UNAVAILABLE"
        assert "candidate" not in data and not data["exit_signal_shadow"]["entry_authority"]
        assert c.execute("select count(*) from trade_gate_evaluations").fetchone()[0] == 0
    assert not broker.store.open_positions()


def test_mismatched_native_receipt_and_established_quote_veto(broker, monkeypatch):
    monkeypatch.setattr(broker, "_signal_at", lambda *_a, **_kw: pytest.fail("not an observed trade"))
    q = replace(native(), iol_trade_evidence={})
    assert broker.decide(q)[3]["exit_signal_shadow"]["reason"] == "IOL_LAST_TRADE_EVIDENCE_MISSING"
    assert "exit_signal_shadow" not in broker.decide(replace(q, opening_block_reason="HOLD"))[3]
    assert "exit_signal_shadow" not in broker.decide(quote(at=AT))[3]


def test_observer_error_is_inert_and_redacted(broker, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("private")
    monkeypatch.setattr(broker, "_signal_at", fail)
    action, score, reason, data = broker.decide(native())
    assert (action, score, reason) == ("HOLD", Decimal(0), "EXIT_READER_UNAVAILABLE")
    assert data["exit_signal_shadow"]["state"] == "NO_VERIFICADO"
    assert "diagnostic_error" not in data["exit_signal_shadow"]
    assert "private" not in str(data)
    # Historical offline observer retains its own exception-redaction semantics.
    from rc6_exit_signal_shadow import observe
    previous = observe(broker.store, native(), AT, fail)
    assert previous["diagnostic_error"] == "ValueError"
    assert "private" not in str(previous)


def test_sector_observation_never_manufactures_capacity(broker):
    from rc6_exit_signal_shadow import _sector
    q = replace(native("BONOS"), symbol="UNRESOLVEDX")
    sector = _sector(broker.store, q, AT)
    assert sector["state"] == "INSUFFICIENT_EVIDENCE"
    assert sector["positions"] is None

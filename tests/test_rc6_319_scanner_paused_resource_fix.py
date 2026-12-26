"""NO_GO reduces computation, not market observations, EXIT or durable evidence."""
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

import be_paper_engine as engine
import bf_production_paper_observer as scanner
import iol_shadow_decision_input_rc6 as shadow_input
import rc6_paper_admission_gate as admission

from be_paper_engine import PaperBroker, PaperStore, Quote

PAUSE = "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"
AT = datetime.fromisoformat("2026-12-23T14:00:00-03:00")
KEY = ("GGAL", "ACCIONES", "A-24HS")


def quote():
    return Quote(*KEY, Decimal("100"), Decimal("99"), Decimal("101"),
                 Decimal("10"), Decimal("12"), AT.isoformat(),
                 currency="ARS", market="BYMA", metadata_source="IOL_REST",
                 book_at=AT.isoformat(), trade_at=AT.isoformat(), last_kind="TRADE")


def options(*, native=True):
    return scanner._scanner_quote_entry_options(
        KEY, focus={"matched": [KEY]},
        feasibility={"feasible": True, "active_plan": {"opening_identities": [KEY]}},
        confirmed_pair=True, cedear_window=(True, ""), iol_session=native)


def test_operator_pause_is_read_per_quote_and_never_caches_go(monkeypatch):
    states = iter([PAUSE, "", PAUSE])
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: next(states))
    withheld = options()
    assert withheld == dict(allow_new_openings=False, opening_block_reason=PAUSE,
                            evaluate_when_blocked=False, observation_only=False,
                            scanner_opening_block_reason=PAUSE)
    assert options()["allow_new_openings"] is True
    assert options() == withheld
    # The legacy PPI/comparator path does not use this IOL-only optimization.
    assert options(native=False)["allow_new_openings"] is True


def test_pause_does_not_reclassify_other_technical_hold_reason(monkeypatch):
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: "OPERATOR_PAUSE_CLOCK_INVALID")
    # Full admission remains the broker's own separate mandatory check; only
    # the explicit operator NO_GO gets the pre-signal fast path.
    assert options()["allow_new_openings"] is True


def test_paused_broker_retains_one_causal_hold_and_rearm_can_evaluate_same_minute(tmp_path, monkeypatch):
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: PAUSE)
    calls = []
    orig = engine._decision_evidence_payload

    def counted(*args, **kwargs):
        calls.append(kwargs["include_iol"])
        return orig(*args, **kwargs)

    monkeypatch.setattr(engine, "_decision_evidence_payload", counted)
    shadow_calls = []
    monkeypatch.setattr(shadow_input, "read_for_decision",
                        lambda symbol: shadow_calls.append(symbol) or {})
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store, clock_fn=lambda: AT + timedelta(seconds=3))
    q = quote()

    def must_not_decide(_):
        pytest.fail("operator pause reached strategy evaluation")

    monkeypatch.setattr(broker, "decide", must_not_decide)
    first, duplicate = {}, {}
    broker.on_quote(q, **options(), scanner_receipt=first)
    broker.on_quote(q, **options(), scanner_receipt=duplicate)
    assert first["decision_state"] == "RECORDED"
    assert duplicate["decision_state"] == "NO_NEW_DECISION"
    assert calls == [False] and shadow_calls == []
    with store.connect() as db:
        rows = db.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchall()
        assert len(rows) == 1
        evidence = json.loads(rows[0]["payload_json"])
        assert evidence["decision"]["action"] == "HOLD"
        assert evidence["decision"]["reason"] == PAUSE
        assert evidence["quote_used"]["observed_at"] == q.observed_at
        assert evidence["inputs_used"]["entry_gate_trace"]["first_veto"] == PAUSE
        assert evidence["inputs_used"]["iol"]["state"] == "NOT_CAPTURED"
        assert evidence["signal_at"] is None
        assert not db.execute("SELECT * FROM paper_fills").fetchall()
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: "")
    signal_calls = []
    monkeypatch.setattr(broker, "decide", lambda q: (
        signal_calls.append(q) or ("HOLD", Decimal("0"), "NATIVE_FIXTURE", {})))
    resumed = {}
    broker.on_quote(q, **options(), scanner_receipt=resumed)
    assert signal_calls == [q]
    assert resumed["decision_state"] == "RECORDED"
    assert resumed["decision_key"] != first["decision_key"]
    assert shadow_calls == [q.symbol]


def test_paused_quote_still_runs_exit_first(tmp_path, monkeypatch):
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: PAUSE)
    broker = PaperBroker(PaperStore(str(tmp_path / "paper.db")))
    q = quote()
    calls = []
    monkeypatch.setattr(broker, "_maybe_close", lambda q: calls.append(q) or True)
    monkeypatch.setattr(broker, "decide", lambda _: pytest.fail("unexpected entry evaluation"))
    receipt = {}
    broker.on_quote(q, **options(), scanner_receipt=receipt)
    assert calls == [q]
    assert receipt == {"decision_state": "EXIT_HANDLED"}


def test_gateway_ipc_receipt_preserves_only_fixed_numeric_counters():
    counters = {"calls": 1, "wall_ms": 4, "thread_cpu_ms": 2, "max_wall_ms": 4}
    metrics = {"local_ipc": {"scope": "IPC_DISPATCH_THREAD_NOT_NATIVE_ROUTER_CPU",
                             "dispatch_cost": {"owner_status": {**counters, "private": "not copied"},
                                               "untrusted label": counters,
                                               "other": {**counters, "calls": True}}}}
    assert scanner._scanner_gateway_dispatch_cost(metrics) == {"owner_status": counters}
    assert scanner._scanner_gateway_dispatch_cost({"local_ipc": {}}) is None


def test_duplicate_flat_valuation_requires_recent_complete_cut_and_no_go(tmp_path, monkeypatch):
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: PAUSE)
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store, clock_fn=lambda: AT)
    broker.mark_equity({}, as_of=AT.isoformat())
    with store.connect() as c:
        c.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','fixture')",
                  ((AT + timedelta(seconds=5)).isoformat(),))
    reuse = lambda seconds=10: scanner._scanner_pause_valuation_reuse(
        store, iol=True, checked_at=AT + timedelta(seconds=seconds))
    result = reuse()
    assert result["entry_authority"] is False
    assert result["state"] == "REUSED_RECENT_COHERENT_FLAT_MARK_NO_GO"
    assert result["measured_at"] == AT.isoformat()
    assert reuse(31) is None
    assert scanner._scanner_pause_valuation_reuse(store, iol=False, checked_at=AT) is None
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: "")
    assert reuse() is None
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: PAUSE)
    with store.connect() as c:
        c.execute("UPDATE paper_valuation_quality SET state='STALE_MARKS',stale_positions=1 WHERE currency='USD'")
    assert reuse() is None
    with store.connect() as c:
        c.execute("UPDATE paper_valuation_quality SET state='CURRENT',stale_positions=0 WHERE currency='USD'")
        c.execute("DELETE FROM paper_equity_reconciliation WHERE currency='USD'")
    assert reuse() is None


from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors

def test_recent_mark_not_reused_if_spot_exposure_exists(tmp_path, monkeypatch, reviewed_spot_sectors):
    from tests.test_rc6_a652_scanner_exit_only_fresh_book import spot_quote
    at = datetime.fromisoformat("2026-08-28T11:00:00-03:00")
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store)
    assert broker._open(spot_quote(at.isoformat()), Decimal("0.8"), {})[0]
    broker.mark_equity({}, as_of=at.isoformat())
    with store.connect() as c:
        c.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','fixture')", (at.isoformat(),))
    monkeypatch.setattr(admission, "operator_pause_reason", lambda _: PAUSE)
    assert store.open_positions()
    assert scanner._scanner_pause_valuation_reuse(
        store, iol=True, checked_at=at + timedelta(seconds=5)) is None

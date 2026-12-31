"""Prospective learning uses identical, immutable evidence in the UI and at close."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
import rc6_counterfactual_close as close
from rc6_decision_evidence_report import _canonical_hash
from rc6_dynamic_universe.common import digest
from rc6_counterfactual_profiles import (ENTRY_RECEIPT, CF_AGGRESSIVE_V1, CF_CONSERVATIVE_V1,
                                 frozen_profiles,
                                 materialize_deferred, DEFERRED_RECEIPT)
from rc6_native_entry_evidence import native_entry_snapshot
from rc6_trader_dashboard.counterfactuals import profile_decisions
from rc6_deferred_profile_capture_contract import defer_at_decision
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_analytics import render
from test_rc6_counterfactual_close import source, add, FIRST, NOW
from test_decision_evidence_snapshots_rc6 import quote


def spot(payload):
    at = payload["captured_at"]
    runtime = dict(strategy_id="SPOT_MOMENTUM_BASELINE", signal_at=at, decision_at=at, clock_mode="NATIVE",
                   real_money_authorized=False, execution_mode="PRODUCTION_PAPER_SIMULATED")
    payload.update(runtime=runtime, signal_at=at, decision_at=at)
    payload["inputs_used"]["candidate"]["score"] = ".55"
    payload["inputs_used"]["entry_gate_trace"] = {"first_veto": "BASELINE_SCORE_THRESHOLD"}
    payload["decision"].update(action="HOLD", reason="BASELINE_SCORE_THRESHOLD")
    defer_at_decision(payload)


def scalping(*, observed=".03", score=".62", reason="SCALPING_SCORE_BELOW_THRESHOLD", count=16):
    stamp = FIRST.isoformat()
    five = ("AMAT", "CEDEARS", "BYMA", "ARS", "A-24HS")
    book = dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), five))
    book.update(observed_at=stamp, book_at=stamp)
    config = dict(version="SCALPING_HF3_NATIVE_V2", samples=15, score_threshold=".68",
                  max_spread=".005", min_net_margin=".005")
    key = f"scalping-native:{digest(five)}:{stamp}:{stamp}"
    samples = [{"price": "100", "received_at": stamp, "source_at": (FIRST - timedelta(minutes=i)).isoformat()}
               for i in reversed(range(count))]
    payload = native_entry_snapshot(decision_key=key, quote=book,
        action="BUY_CANDIDATE" if reason == "VALIDATED_SCALPING_CANDIDATE" else "HOLD",
        score=score, reason=reason, strategy_id="SCALPING_BASELINE", strategy_version=config["version"],
        signal_at=stamp, decision_at=stamp, configuration_fingerprint=digest(config),
        entry_signal_inputs={"price_samples": samples, "samples": count},
        economics=dict(temporal_contract={"passed": True}, spread_fraction=".001", binding=True,
                       observed_event_window_range_fraction=observed, required_move_fraction=".016"))
    before = deepcopy(payload)
    defer_at_decision(payload, scalping_config=config)
    without = deepcopy(payload)
    without["inputs_used"].pop(DEFERRED_RECEIPT)
    assert before == without
    return payload


def test_live_profiles_and_close_use_native_results_without_replay(source, monkeypatch):
    path, db = source
    add(db, "spot", change=spot)
    data = scalping()
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
               (data["decision_key"], data["captured_at"], _canonical_hash(data), json.dumps(data)))
    db.commit()
    before = db.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key").fetchall()
    def no_replay(*args, **kwargs):
        pytest.fail("A reader tried to recompute a decision")
    with monkeypatch.context() as blocked:
        blocked.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_replay)
        with Store(path, now=FIRST) as store:
            p = Projection(store, {"channel": "momento"})
            assert not profile_decisions(p).rows
            html = render(p, None, "contrafactuales")
            assert "tras el cierre" in html
            assert "Consideraría abrir" not in html
    close.materialize(at=NOW)
    monkeypatch.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_replay)
    result = close.read_page(as_of=NOW, offset=0)
    assert len(result["decision_rows"]) == 2
    for row in result["decision_rows"]:
        assert row["aggressive"] == "CANDIDATE_OPEN" and row["conservative"] == "HOLD"
        assert row["aggressive_evidence"] != row["conservative_evidence"]
        assert row["entry_authority"] is False
    with Store(path, now=NOW) as store:
        assert profile_decisions(Projection(store)).rows == result["decision_rows"]
    assert db.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key").fetchall() == before
    assert close.materialize(at=NOW)["daily_admission"] == "ALREADY_PUBLISHED"


def test_observation_turn_defers_profiles_without_altering_the_hold(tmp_path, monkeypatch):
    s = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(s, clock_fn=lambda: FIRST + timedelta(seconds=1))
    stamp = FIRST.isoformat()
    q = replace(quote(), observed_at=stamp, book_at=stamp, trade_at=stamp)
    details = {"performance_lineage": {"signal_at": stamp},
               "candidate": {"action": "BUY", "score": ".75", "score_threshold": ".68",
                             "spread_bps": "90", "max_spread_bps": "200", "confirmation_count": 9,
                             "required_confirmations": 8},
               "hard_safety": {"real_orders_blocked": True, "market_admission": True}}
    def no_replay(*args, **kwargs):
        pytest.fail("PAPER attempted counterfactual computation")
    with monkeypatch.context() as m:
        m.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_replay)
        broker.record_observation_rejection(q, "OBSERVATION_ONLY",
            observed_signal=("BUY", Decimal(".75"), "OK", details))
    with s.connect() as db:
        raw = db.execute("SELECT * FROM decision_evidence_snapshots").fetchone()
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
    data = json.loads(raw["payload_json"])
    assert _canonical_hash(data) == raw["payload_sha256"]
    assert data["decision"]["final_result"] == "HOLD"
    # Rebuild only the frozen capture receipt, not the native decision.
    control = deepcopy(data)
    control["inputs_used"].pop(DEFERRED_RECEIPT)
    defer_at_decision(control)
    assert json.dumps(control, ensure_ascii=False, sort_keys=True, separators=(",", ":")) == raw["payload_json"]
    assert _canonical_hash(control) == raw["payload_sha256"]
    assert ENTRY_RECEIPT not in data["inputs_used"]
    assert data["inputs_used"][DEFERRED_RECEIPT]["entry_authority"] is False
    with pytest.raises(ValueError, match="OUTSIDE_POSTCLOSE"):
        materialize_deferred(data, FIRST + timedelta(seconds=2))
    live = frozen_profiles(materialize_deferred(data, NOW))
    assert _canonical_hash(data) == raw["payload_sha256"]
    assert live["observed_action"] == "BUY" and live["first_veto"] == "OBSERVATION_ONLY"
    assert live["profiles"][CF_AGGRESSIVE_V1]["action"] == "CANDIDATE_OPEN"
    assert live["profiles"][CF_CONSERVATIVE_V1]["action"] == "HOLD"


def test_costs_warmup_and_policy_hash_are_never_relaxed():
    data = scalping(observed=".015", score=".98", reason="ECONOMICS_BINDING_RANGE_BELOW_COST")
    materialized = materialize_deferred(data, NOW)
    profiles = frozen_profiles(materialized)["profiles"]
    assert all(p["action"] == "HOLD" and "ECONOMICS_BINDING_RANGE_BELOW_COST" in p["reason"]
               for p in profiles.values())
    assert all(p["action"] == "CANDIDATE_OPEN" for p in frozen_profiles(materialize_deferred(
        scalping(score=".99", reason="VALIDATED_SCALPING_CANDIDATE"), NOW))["profiles"].values())
    assert all(p["state"] == "INSUFFICIENT_EVIDENCE" and p["action"] is None for p in frozen_profiles(materialize_deferred(
        scalping(reason="INSUFFICIENT_INTRADAY_POINTS", count=5), NOW))["profiles"].values())
    profiles[CF_AGGRESSIVE_V1]["policy_sha256"] = "bad"
    assert frozen_profiles(materialized) == {}


def test_reject_hash_or_future_and_do_not_synthesize_history(source):
    path, db = source
    add(db, "bad", change=spot, wrong_hash=True)
    add(db, "future", at=NOW + timedelta(seconds=1), change=spot)
    add(db, "historical")
    db.commit()
    with Store(path, now=FIRST) as store:
        assert not profile_decisions(Projection(store)).rows
    with pytest.raises(ValueError, match="DECISION_CLOCK_AFTER_CLOSE_CUT"):
        close.materialize(at=NOW)
    assert close.read_page(as_of=NOW, offset=0)["total"] is None
    db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key='future'")
    db.commit()
    close.materialize(at=NOW)
    rows = close.read_page(as_of=NOW, offset=0)["decision_rows"]
    assert all(r["aggressive"] is None for r in rows)
    db.execute("UPDATE observer_state SET real_orders_sent=1")
    db.commit()
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        close.materialize(at=NOW)


def test_writer_native_scalping_receipt_is_signed_in_original_snapshot(tmp_path, monkeypatch):
    from cf_intraday_scalping import _record_native_entry_snapshot
    s = PaperStore(str(tmp_path / "paper.db"))
    monkeypatch.setenv("PAPER_SCALPING_SCORE_THRESHOLD", "0.68")
    data = scalping()
    stamp = FIRST.isoformat()
    points = [dict(event_at=(FIRST - timedelta(minutes=i)).isoformat(), price="100", volume=100,
                   first_received_at=stamp, last_verified_at=stamp, source="PPI") for i in reversed(range(16))]
    record = dict(ticker="AMAT", instrument_type="CEDEARS", market="BYMA", currency="ARS", settlement="A-24HS")
    def no_historical_capture(*args, **kwargs):
        pytest.fail("Scalping attempted counterfactual calculation")
    with monkeypatch.context() as blocked, s.connect() as db:
        blocked.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_historical_capture)
        _record_native_entry_snapshot(db, record, points, data["quote_used"], {}, action="HOLD",
            score=Decimal(".62"), reason="SCALPING_SCORE_BELOW_THRESHOLD",
            economics=data["inputs_used"]["economics"], evaluated=stamp)
        raw = db.execute("SELECT * FROM decision_evidence_snapshots").fetchone()
    payload = json.loads(raw["payload_json"])
    from rc6_counterfactual_profiles import deferred_status
    assert deferred_status(payload) == "DEFERRED_UNTIL_POSTCLOSE"
    control = deepcopy(payload)
    config = control["inputs_used"].pop(DEFERRED_RECEIPT)["scalping_config"]
    # Local alias is the immutable v1 control, not the active writer.
    defer_at_decision(control, scalping_config=config)
    assert json.dumps(control, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) == raw["payload_json"]
    assert _canonical_hash(control) == raw["payload_sha256"]
    receipt = frozen_profiles(materialize_deferred(payload, NOW))
    assert receipt["profiles"][CF_AGGRESSIVE_V1]["action"] == "CANDIDATE_OPEN"
    assert receipt["profiles"][CF_CONSERVATIVE_V1]["action"] == "HOLD"
    assert receipt["entry_authority"] is False
    assert receipt["candidate"]["spread_bps"] == "10.000"
    assert _canonical_hash(payload) == raw["payload_sha256"]


@pytest.mark.parametrize("bad", ["BOOK_DEPTH_INVALID", "future", "oversized_score"])
def test_no_open_profile_on_invalid_depth_future_quote_or_malformed_score(source, bad):
    _, db = source
    def inject(payload):
        spot(payload)
        inputs = payload["inputs_used"]
        del inputs[DEFERRED_RECEIPT]
        if bad == "BOOK_DEPTH_INVALID":
            inputs["entry_gate_trace"]["first_veto"] = bad
        elif bad == "future":
            payload["quote_used"]["book_at"] = (FIRST + timedelta(milliseconds=1)).isoformat()
        else:
            inputs["candidate"]["score"] = "2"
        defer_at_decision(payload)
        profiles = frozen_profiles(materialize_deferred(payload, NOW))["profiles"]
        assert all(p["action"] == ("HOLD" if bad == "BOOK_DEPTH_INVALID" else None)
                   for p in profiles.values())
    add(db, bad, change=inject)


def test_deferred_profiles_no_live_calculation_then_identical_closed_results(source, monkeypatch):
    path, db = source
    add(db, "deferred", change=spot)
    db.commit()
    def no_replay(*args, **kwargs):
        pytest.fail("A live reader tried to execute deferred hypotheses")
    with monkeypatch.context() as blocked:
        blocked.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_replay)
        with Store(path, now=FIRST) as store:
            assert not profile_decisions(Projection(store)).rows
    _, _, source_hash, source_json = db.execute("SELECT * FROM decision_evidence_snapshots").fetchone()
    payload = json.loads(source_json)
    control = deepcopy(payload)
    control["inputs_used"].pop(DEFERRED_RECEIPT)
    defer_at_decision(control)
    assert _canonical_hash(control) == source_hash
    close.materialize(at=NOW)
    result = close.read_page(as_of=NOW, offset=0)
    assert len(result["decision_rows"]) == 1
    row = result["decision_rows"][0]
    assert row["aggressive"] == "CANDIDATE_OPEN" and row["conservative"] == "HOLD"
    assert row["source_hash"] == source_hash == _canonical_hash(payload)
    assert row["entry_authority"] is False
    bad = deepcopy(payload)
    bad["inputs_used"][DEFERRED_RECEIPT]["policy_hashes"] = {}
    with pytest.raises(ValueError, match="MANIFEST_INVALID"):
        materialize_deferred(bad, NOW)

def test_deferred_manifest_invalid_runtime_does_not_break_paper_capture():
    t = FIRST.isoformat()
    payload = {"schema": "rc6.decision-inputs.v1", "decision_key": "malformed",
        "decision_at": t, "captured_at": t, "runtime": {"strategy_id": [],
        "clock_mode": "NATIVE", "real_money_authorized": False,
        "execution_mode": "PRODUCTION_PAPER_SIMULATED"}, "inputs_used": {}}
    defer_at_decision(payload)
    assert DEFERRED_RECEIPT not in payload["inputs_used"]


def test_deferred_manifest_rejects_evaluator_drift():
    native = scalping()
    native["inputs_used"].pop(DEFERRED_RECEIPT)
    config = dict(version="SCALPING_HF3_NATIVE_V2", samples=15, score_threshold=".68",
                  max_spread=".005", min_net_margin=".005")
    defer_at_decision(native, scalping_config=config)
    native["inputs_used"][DEFERRED_RECEIPT]["evaluator_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="MANIFEST_INVALID"):
        materialize_deferred(native, NOW)


# The original evaluator is retained as immutable v1 custody. The producer
# contract below must have no runtime dependency on the evaluator.
FROZEN_EVALUATOR_V2_SHA256 = "4d072b3765c09d072ba2e687ab6f9112977b965313e1ccb0b7c11e57b5266c92"


def _capture_input(strategy="SPOT_MOMENTUM_BASELINE"):
    stamp = FIRST.isoformat()
    return {"schema": "rc6.decision-inputs.v1", "decision_key": "evidence:1",
            "decision_at": stamp, "captured_at": stamp,
            "runtime": {"strategy_id": strategy, "clock_mode": "NATIVE",
                        "real_money_authorized": False,
                        "execution_mode": "PRODUCTION_PAPER_SIMULATED"},
            "quote_used": {"asset_class": "CEDEARS"}, "inputs_used": {}}


def _capture_cases():
    payload = _capture_input()
    yield payload, None
    payload = _capture_input("SCALPING_BASELINE")
    config = {"version": "SCALPING_HF3_NATIVE_V2", "samples": 15}
    payload["runtime"].update(strategy_version=config["version"], configuration_fingerprint=digest(config))
    yield payload, config
    yield payload, None
    for field, value in (("clock_mode", "LEGACY"), ("real_money_authorized", True),
                         ("execution_mode", "REAL"), ("strategy_id", []),
                         ("strategy_id", "FI_NATIVE")):
        payload = _capture_input()
        payload["runtime"][field] = value
        yield payload, None
    for phase in ("ADMISSION", "PRE_SIGNAL"):
        yield dict(_capture_input(), capture_phase=phase), None
    for key, value in (("signal_snapshot_key", "native:prior"), (ENTRY_RECEIPT, {}),
                       (DEFERRED_RECEIPT, {"retained": "immutable"})):
        yield dict(_capture_input(), inputs_used={key: value}), None
    yield dict(_capture_input(), quote_used={"asset_class": "BONOS"}), None
    yield dict(_capture_input(), schema="invalid"), None
    yield dict(_capture_input(), inputs_used=[]), None
    yield dict(_capture_input(), runtime=None), None
    yield dict(_capture_input(), quote_used=None), None


@pytest.mark.parametrize("payload,config", list(_capture_cases()))
def test_neutral_capture_exact_v2_wire_and_digest(payload, config):
    from rc6_counterfactual_profiles import deferred_status, _profile_policy_hashes
    before = deepcopy(payload)
    current = deepcopy(payload)
    defer_at_decision(current, scalping_config=config)
    repeat = deepcopy(payload)
    defer_at_decision(repeat, scalping_config=config)
    assert _canonical_hash(repeat) == _canonical_hash(current)
    if isinstance(before.get("inputs_used"), dict) and DEFERRED_RECEIPT not in before["inputs_used"] and DEFERRED_RECEIPT in current["inputs_used"]:
        assert deferred_status(current) == "DEFERRED_UNTIL_POSTCLOSE"
        receipt = current["inputs_used"].pop(DEFERRED_RECEIPT)
        assert receipt["evaluator_sha256"] == FROZEN_EVALUATOR_V2_SHA256
        assert receipt["policy_hashes"] == _profile_policy_hashes()
        assert receipt["entry_authority"] is False
        assert not {"action", "result", "profiles"} & receipt.keys()
    assert current == before


def test_neutral_capture_is_frozen_generated_v2_contract():
    import ast
    import hashlib
    from pathlib import Path
    import rc6_deferred_profile_capture_contract as capture
    import rc6_counterfactual_profiles as frozen
    raw = Path(frozen.__file__).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == FROZEN_EVALUATOR_V2_SHA256
    assert frozen.DEFERRED_EVALUATOR_SHA256 == capture.DEFERRED_EVALUATOR_SHA256 == FROZEN_EVALUATOR_V2_SHA256
    assert capture._profile_policy_hashes() == frozen._profile_policy_hashes()
    # This is frozen v1 capture code, not a separately edited hypothesis
    # implementation. No imports, evaluator access, dynamic policy/IO path.
    old_tree = ast.parse(raw)
    new_tree = ast.parse(Path(capture.__file__).read_bytes())
    assert not [node for node in ast.walk(new_tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert {node.name for node in new_tree.body if isinstance(node, ast.FunctionDef)} == {
        "profile_scope_error", "_profile_policy_hashes", "defer_at_decision"}
    for name in ("profile_scope_error",):
        old = next(node for node in old_tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        new = next(node for node in new_tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        assert ast.dump(old) == ast.dump(new)
    for name in ("ENTRY_RECEIPT", "DEFERRED_RECEIPT", "DEFERRED_SCHEMA", "ENTRY_FAMILIES", "ENTRY_STRATEGIES"):
        assert getattr(capture, name) == getattr(frozen, name)


def test_neutral_capture_no_import_of_historical_evaluator():
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-B", "-c", """
import sys
from importlib.abc import MetaPathFinder
class DenyEvaluator(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'rc6_counterfactual_profiles':
            raise RuntimeError('Counterfactual evaluator forbidden during PAPER capture')
sys.meta_path.insert(0, DenyEvaluator())
from rc6_deferred_profile_capture_contract import defer_at_decision, DEFERRED_RECEIPT
from be_paper_engine import _insert_evidence_snapshot
import cf_intraday_scalping
import sqlite3
payload = {'schema': 'rc6.decision-inputs.v1', 'decision_at':'2026-12-17T13:00:00+00:00',
 'captured_at':'2026-12-17T13:00:00+00:00', 'decision_key':'key',
 'runtime': {'strategy_id':'SPOT_MOMENTUM_BASELINE','clock_mode':'NATIVE',
 'real_money_authorized':False,'execution_mode':'PRODUCTION_PAPER_SIMULATED'},
 'quote_used':{'asset_class':'CEDEARS'},'inputs_used':{}}
conn = sqlite3.connect(':memory:')
conn.execute('CREATE TABLE decision_evidence_snapshots (decision_key TEXT PRIMARY KEY, captured_at TEXT, schema_version TEXT, payload_sha256 TEXT, payload_json TEXT)')
_insert_evidence_snapshot(conn,payload)
if not (DEFERRED_RECEIPT in payload['inputs_used']):
    raise AssertionError("RC6_CHILD_CHECK_FAILED: DEFERRED_RECEIPT in payload['inputs_used']")
if not (conn.execute('SELECT count(*) FROM decision_evidence_snapshots').fetchone()[0] == 1):
    raise AssertionError("RC6_CHILD_CHECK_FAILED: conn.execute('SELECT count(*) FROM decision_evidence_snapshots').fetchone()[0] == 1")
stamp=payload['decision_at']
record=dict(ticker='AMAT', instrument_type='CEDEARS', market='BYMA', currency='ARS', settlement='A-24HS')
quote=dict(symbol='AMAT', asset_class='CEDEARS', market='BYMA', currency='ARS', settlement='A-24HS',
           observed_at=stamp,book_at=stamp)
from decimal import Decimal
cf_intraday_scalping._record_native_entry_snapshot(conn,record,[],quote,{},action='HOLD',
    score=Decimal('.1'),reason='INSUFFICIENT_INTRADAY_POINTS',economics={},evaluated=stamp)
import json
rows=[json.loads(row[0]) for row in conn.execute('SELECT payload_json FROM decision_evidence_snapshots')]
if not (len(rows)==2):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: len(rows)==2')
if not ({row['inputs_used'][DEFERRED_RECEIPT]['strategy_id'] for row in rows} == {'SPOT_MOMENTUM_BASELINE','SCALPING_BASELINE'}):
    raise AssertionError("RC6_CHILD_CHECK_FAILED: {row['inputs_used'][DEFERRED_RECEIPT]['strategy_id'] for row in rows} == {'SPOT_MOMENTUM_BASELINE','SCALPING_BASELINE'}")
if not ('rc6_counterfactual_profiles' not in sys.modules):
    raise AssertionError("RC6_CHILD_CHECK_FAILED: 'rc6_counterfactual_profiles' not in sys.modules")
"""], cwd=root, check=True)

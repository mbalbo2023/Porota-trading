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
from rc6_shadow_profiles import (ENTRY_RECEIPT, SHADOW_AGGRESSIVE_V1, SHADOW_CONSERVATIVE_V1,
                                 freeze_at_decision, frozen_profiles, defer_at_decision,
                                 materialize_deferred, DEFERRED_RECEIPT)
from rc6_shadow_runtime.entry_signals import native_entry_snapshot
from rc6_trader_dashboard.counterfactuals import current_profiles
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
    freeze_at_decision(payload)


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
    freeze_at_decision(payload, scalping_config=config)
    without = deepcopy(payload)
    without["inputs_used"].pop(ENTRY_RECEIPT)
    assert before == without
    return payload


def test_live_profiles_and_close_use_native_results_without_replay(source, monkeypatch):
    path, db = source
    add(db, "spot", change=spot)
    data = scalping()
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
               (data["decision_key"], data["captured_at"], _canonical_hash(data), json.dumps(data)))
    db.commit()
    def no_replay(*args, **kwargs):
        pytest.fail("A reader tried to recompute a decision")
    monkeypatch.setattr("rc6_decision_evidence_report.evaluate_profiles", no_replay)
    monkeypatch.setattr("rc6_shadow_profiles.evaluate_profiles", no_replay)
    with Store(path, now=NOW) as store:
        p = Projection(store, {"channel": "momento"})
        page = current_profiles(p)
        assert page.total == len(page.rows) == 2
        html = render(p, None, "contrafactuales")
        assert "Scalping · HOLD" in html and "Consideraría abrir" in html
        assert "BASELINE_SCORE_THRESHOLD" in html and "SCALPING_SCORE_BELOW_THRESHOLD" in html
    close.materialize(at=NOW)
    result = close.read_page(as_of=NOW, offset=0)
    assert len(result["decision_rows"]) == 2
    for row in result["decision_rows"]:
        live = next(r for r in page.rows if r["decision_key"] == row["decision_key"])
        assert row["aggressive"] == "CANDIDATE_OPEN" and row["conservative"] == "HOLD"
        assert row["aggressive_evidence"] != row["conservative_evidence"]
        assert row["entry_authority"] is False
        for key in ("aggressive_evidence", "conservative_evidence", "native_profile", "source_hash"):
            assert live[key] == row[key]
    assert all(r["compared_at"] == FIRST.isoformat() for r in result["rows"])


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
        pytest.fail("PAPER attempted SHADOW computation")
    with monkeypatch.context() as m:
        m.setattr("rc6_shadow_profiles.evaluate_profiles", no_replay)
        m.setattr("rc6_shadow_profiles.defer_at_decision", no_replay)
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
    assert live["profiles"][SHADOW_AGGRESSIVE_V1]["action"] == "CANDIDATE_OPEN"
    assert live["profiles"][SHADOW_CONSERVATIVE_V1]["action"] == "HOLD"


def test_costs_warmup_and_policy_hash_are_never_relaxed():
    data = scalping(observed=".015", score=".98", reason="ECONOMICS_BINDING_RANGE_BELOW_COST")
    profiles = frozen_profiles(data)["profiles"]
    assert all(p["action"] == "HOLD" and "ECONOMICS_BINDING_RANGE_BELOW_COST" in p["reason"]
               for p in profiles.values())
    assert all(p["action"] == "CANDIDATE_OPEN" for p in frozen_profiles(
        scalping(score=".99", reason="VALIDATED_SCALPING_CANDIDATE"))["profiles"].values())
    assert all(p["state"] == "INSUFFICIENT_EVIDENCE" and p["action"] is None for p in frozen_profiles(
        scalping(reason="INSUFFICIENT_INTRADAY_POINTS", count=5))["profiles"].values())
    profiles[SHADOW_AGGRESSIVE_V1]["policy_sha256"] = "bad"
    assert frozen_profiles(data) == {}


def test_reject_hash_or_future_and_do_not_synthesize_history(source):
    path, db = source
    add(db, "bad", change=spot, wrong_hash=True)
    add(db, "future", at=NOW + timedelta(seconds=1), change=spot)
    add(db, "historical")
    db.commit()
    with Store(path, now=NOW) as store:
        assert current_profiles(Projection(store)).rows == []
    db.execute("UPDATE observer_state SET real_orders_sent=1")
    db.commit()
    with Store(path, now=NOW) as store:
        assert "cero órdenes" in current_profiles(Projection(store)).reason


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
        pytest.fail("Scalping attempted historical SHADOW capture")
    monkeypatch.setattr("rc6_shadow_profiles.defer_at_decision", no_historical_capture)
    with s.connect() as db:
        _record_native_entry_snapshot(db, record, points, data["quote_used"], {}, action="HOLD",
            score=Decimal(".62"), reason="SCALPING_SCORE_BELOW_THRESHOLD",
            economics=data["inputs_used"]["economics"], evaluated=stamp)
        raw = db.execute("SELECT * FROM decision_evidence_snapshots").fetchone()
    assert close.inspect_live_decision(raw, NOW) == (None, "DEFERRED_UNTIL_POSTCLOSE")
    payload = json.loads(raw["payload_json"])
    control = deepcopy(payload)
    config = control["inputs_used"].pop(DEFERRED_RECEIPT)["scalping_config"]
    # Local alias is the immutable v1 control, not the active writer.
    defer_at_decision(control, scalping_config=config)
    assert json.dumps(control, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) == raw["payload_json"]
    assert _canonical_hash(control) == raw["payload_sha256"]
    receipt = frozen_profiles(materialize_deferred(payload, NOW))
    assert receipt["profiles"][SHADOW_AGGRESSIVE_V1]["action"] == "CANDIDATE_OPEN"
    assert receipt["profiles"][SHADOW_CONSERVATIVE_V1]["action"] == "HOLD"
    assert receipt["entry_authority"] is False
    assert receipt["candidate"]["spread_bps"] == "10.000"
    assert _canonical_hash(payload) == raw["payload_sha256"]


@pytest.mark.parametrize("bad", ["BOOK_DEPTH_INVALID", "future", "oversized_score"])
def test_no_open_profile_on_invalid_depth_future_quote_or_malformed_score(source, bad):
    _, db = source
    def inject(payload):
        spot(payload)
        inputs = payload["inputs_used"]
        del inputs[ENTRY_RECEIPT]
        if bad == "BOOK_DEPTH_INVALID":
            inputs["entry_gate_trace"]["first_veto"] = bad
        elif bad == "future":
            payload["quote_used"]["book_at"] = (FIRST + timedelta(milliseconds=1)).isoformat()
        else:
            inputs["candidate"]["score"] = "2"
        freeze_at_decision(payload)
        profiles = frozen_profiles(payload)["profiles"]
        assert all(p["action"] == ("HOLD" if bad == "BOOK_DEPTH_INVALID" else None)
                   for p in profiles.values())
    add(db, bad, change=inject)


def test_deferred_profiles_no_live_calculation_then_identical_closed_results(source, monkeypatch):
    path, db = source
    def mark(payload):
        spot(payload)
        del payload["inputs_used"][ENTRY_RECEIPT]
        defer_at_decision(payload)
    add(db, "deferred", change=mark)
    db.commit()
    def no_replay(*args, **kwargs):
        pytest.fail("A live reader tried to execute deferred SHADOW")
    with monkeypatch.context() as m:
        m.setattr("rc6_shadow_profiles.evaluate_profiles", no_replay)
        m.setattr("rc6_decision_evidence_report.evaluate_profiles", no_replay)
        with Store(path, now=NOW) as store:
            page = current_profiles(Projection(store))
            assert not page.rows
            assert "DEFERRED_UNTIL_POSTCLOSE" in page.reason
    _, _, source_hash, source_json = db.execute("SELECT * FROM decision_evidence_snapshots").fetchone()
    payload = json.loads(source_json)
    # Compare only the same frozen inputs, not a current-source reconstruction.
    control = deepcopy(payload)
    control["inputs_used"].pop(DEFERRED_RECEIPT)
    freeze_at_decision(control)
    assert frozen_profiles(materialize_deferred(payload, NOW)) == frozen_profiles(control)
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
    native["inputs_used"].pop(ENTRY_RECEIPT)
    config = dict(version="SCALPING_HF3_NATIVE_V2", samples=15, score_threshold=".68",
                  max_spread=".005", min_net_margin=".005")
    defer_at_decision(native, scalping_config=config)
    native["inputs_used"][DEFERRED_RECEIPT]["evaluator_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="MANIFEST_INVALID"):
        materialize_deferred(native, NOW)


# The original evaluator is retained as immutable v1 custody. The producer
# contract below must have no runtime dependency on the evaluator.
FROZEN_EVALUATOR_V1_SHA256 = "b1c6a0022e7c8742b50062bf1e24e60df09894848f027d64d7100befbe9009d9"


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
def test_neutral_capture_exact_v1_wire_and_digest(payload, config):
    from rc6_deferred_profile_capture_contract import defer_at_decision as capture
    from rc6_shadow_profiles import deferred_status
    before = deepcopy(payload)
    legacy, current = deepcopy(payload), deepcopy(payload)
    defer_at_decision(legacy, scalping_config=config)
    capture(current, scalping_config=config)
    assert json.dumps(legacy, ensure_ascii=False, sort_keys=True, separators=(",", ":")) == json.dumps(
        current, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert _canonical_hash(legacy) == _canonical_hash(current)
    assert deferred_status(legacy) == deferred_status(current)
    if DEFERRED_RECEIPT not in before.get("inputs_used", {}):
        if isinstance(current["inputs_used"], dict) and DEFERRED_RECEIPT in current["inputs_used"]:
            receipt = current["inputs_used"].pop(DEFERRED_RECEIPT)
            assert receipt["evaluator_sha256"] == FROZEN_EVALUATOR_V1_SHA256
            assert receipt["entry_authority"] is False
            assert "action" not in receipt
    assert current == before


def test_neutral_capture_is_frozen_generated_v1_contract():
    import ast
    import hashlib
    from pathlib import Path
    import rc6_deferred_profile_capture_contract as capture
    import rc6_shadow_profiles as frozen
    raw = Path(frozen.__file__).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == FROZEN_EVALUATOR_V1_SHA256
    assert frozen.DEFERRED_EVALUATOR_SHA256 == capture.DEFERRED_EVALUATOR_SHA256 == FROZEN_EVALUATOR_V1_SHA256
    assert capture._profile_policy_hashes() == frozen._profile_policy_hashes()
    # This is frozen v1 capture code, not a separately edited hypothesis
    # implementation. No imports, evaluator access, dynamic policy/IO path.
    old_tree = ast.parse(raw)
    new_tree = ast.parse(Path(capture.__file__).read_bytes())
    assert not [node for node in ast.walk(new_tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert {node.name for node in new_tree.body if isinstance(node, ast.FunctionDef)} == {
        "profile_scope_error", "_profile_policy_hashes", "defer_at_decision"}
    for name in ("profile_scope_error", "defer_at_decision"):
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
        if fullname == 'rc6_shadow_profiles':
            raise RuntimeError('SHADOW evaluator forbidden during PAPER capture')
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
assert DEFERRED_RECEIPT in payload['inputs_used']
assert conn.execute('SELECT count(*) FROM decision_evidence_snapshots').fetchone()[0] == 1
stamp=payload['decision_at']
record=dict(ticker='AMAT', instrument_type='CEDEARS', market='BYMA', currency='ARS', settlement='A-24HS')
quote=dict(symbol='AMAT', asset_class='CEDEARS', market='BYMA', currency='ARS', settlement='A-24HS',
           observed_at=stamp,book_at=stamp)
from decimal import Decimal
cf_intraday_scalping._record_native_entry_snapshot(conn,record,[],quote,{},action='HOLD',
    score=Decimal('.1'),reason='INSUFFICIENT_INTRADAY_POINTS',economics={},evaluated=stamp)
import json
rows=[json.loads(row[0]) for row in conn.execute('SELECT payload_json FROM decision_evidence_snapshots')]
assert len(rows)==2
assert {row['inputs_used'][DEFERRED_RECEIPT]['strategy_id'] for row in rows} == {'SPOT_MOMENTUM_BASELINE','SCALPING_BASELINE'}
assert 'rc6_shadow_profiles' not in sys.modules
"""], cwd=root, check=True)

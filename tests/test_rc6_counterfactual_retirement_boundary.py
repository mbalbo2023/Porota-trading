"""Only frozen PAPER inputs may enter postclose counterfactual evaluation."""
import ast
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import pytest
import rc6_counterfactual_profiles as evaluator
import rc6_deferred_profile_capture_contract as capture
import rc6_counterfactual_close as close
from rc6_counterfactual_learning import read_bounded
from rc6_decision_evidence_report import _canonical_hash, build
from cg_paper_workspace import mark_new_database

FIRST=datetime(2026,12,28,14,tzinfo=timezone.utc)
CLOSE=datetime(2026,12,28,21,24,tzinfo=timezone.utc)

def payload(key="x",safety=True):
    t=FIRST.isoformat()
    return dict(schema="rc6.decision-inputs.v1",capture_phase="NATIVE_DECISION",
      decision_key=key,captured_at=t,decision_at=t,signal_at=t,
      decision=dict(symbol="GGAL",final_result="HOLD",action="HOLD",reason="BASELINE_SCORE_THRESHOLD"),
      quote_used=dict(symbol="GGAL",asset_class="ACCIONES",market="BYMA",currency="ARS",settlement="A-24HS",observed_at=t),
      runtime=dict(strategy_id="SPOT_MOMENTUM_BASELINE",signal_at=t,decision_at=t,clock_mode="NATIVE",
         real_money_authorized=False,execution_mode="PRODUCTION_PAPER_SIMULATED"),
      inputs_used=dict(hard_safety=dict(real_orders_blocked=True,market_admission=safety),
         candidate=dict(action="BUY",score=".55",score_threshold=".65",spread_bps=90,max_spread_bps=200,
            confirmation_count=8,required_confirmations=8),
         entry_gate_trace=dict(first_veto="BASELINE_SCORE_THRESHOLD")))

@pytest.fixture
def source(tmp_path,monkeypatch):
    path=tmp_path/"paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH",str(path))
    monkeypatch.setenv("ALLOW_REAL_ORDERS","false")
    monkeypatch.setenv("REAL_ORDER_CAPABILITY","BLOCKED")
    monkeypatch.setenv("EXECUTION_MODE","SIMULATION")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        mark_new_database(db)
        db.executescript("""
        CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER,session_state TEXT);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'MARKET_CLOSED');
        CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,payload_sha256 TEXT,payload_json TEXT);
        CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key);
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT);
        """)
        yield db

def insert(db,p):
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
        (p["decision_key"],p["captured_at"],_canonical_hash(p),json.dumps(p)))
    db.commit()

def test_capture_digest_and_policy_provenance():
    assert capture.DEFERRED_EVALUATOR_SHA256==sha256(Path(evaluator.__file__).read_bytes()).hexdigest()
    assert capture._profile_policy_hashes()==evaluator._profile_policy_hashes()
    assert not any(isinstance(n,(ast.Import,ast.ImportFrom)) for n in ast.walk(ast.parse(Path(capture.__file__).read_text())))
    p=payload();before=deepcopy(p);capture.defer_at_decision(p)
    receipt=p["inputs_used"].pop(capture.DEFERRED_RECEIPT)
    assert p==before and receipt["entry_authority"] is False
    assert not {"action","result","profiles"} & receipt.keys()

def test_no_early_or_legacy_calculation():
    p=payload();capture.defer_at_decision(p)
    with pytest.raises(ValueError,match="OUTSIDE_POSTCLOSE"):
        evaluator.materialize_deferred(p,FIRST)
    old=payload();old["inputs_used"]["entry_profiles_deferred_v1"]={"state":"DEFERRED_UNTIL_POSTCLOSE"}
    with pytest.raises(ValueError,match="NOT_CAPTURED"):
        evaluator.materialize_deferred(old,CLOSE)
    corrupt=deepcopy(p);corrupt["inputs_used"][capture.DEFERRED_RECEIPT]["evaluator_sha256"]="0"*64
    with pytest.raises(ValueError,match="MANIFEST_INVALID"):
        evaluator.materialize_deferred(corrupt,CLOSE)

def test_no_live_report_and_no_legacy_fallback(source,monkeypatch,tmp_path):
    p=payload();capture.defer_at_decision(p);insert(source,p)
    monkeypatch.setattr(evaluator,"evaluate_profiles",lambda *a,**k:pytest.fail("live computation"))
    report=build(as_of=FIRST)
    assert report["decisions"][0]["state"]=="VERIFIED"
    assert "profiles" not in report["decisions"][0]
    (tmp_path/"counterfactual_learning_rc6.json").write_text('{"entries":[{"outcome":"WOULD_CONFIRM"}]}')
    view=read_bounded(as_of=FIRST,root=tmp_path)
    assert view["state"]=="NO_VERIFICADO" and view["total"] is None

def test_current_close_once_no_authority_preserves_paper(source,monkeypatch):
    calls=[]
    real=evaluator.evaluate_profiles
    def counted(*args,**kwargs):
        calls.append(1)
        return real(*args,**kwargs)
    monkeypatch.setattr(evaluator,"evaluate_profiles",counted)
    p=payload("factual");capture.defer_at_decision(p);insert(source,p)
    blocked=payload("blocked",False);capture.defer_at_decision(blocked);insert(source,blocked)
    insert(source,payload("legacy"))
    before=tuple(source.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key"))
    cut=close.materialize(at=CLOSE,scheduled=True)
    page=read_bounded(as_of=CLOSE)
    assert cut["rules"]==close.RULES and page["decision_total"]==3 and page["total"]==9
    rows={r["decision_key"]:r for r in page["decision_rows"]}
    assert rows["factual"]["aggressive"]=="CANDIDATE_OPEN" and rows["factual"]["conservative"]=="HOLD"
    assert all(rows["blocked"][k]=="HOLD" for k in ("balanced","aggressive","conservative"))
    assert all(rows["legacy"][k+"_state"]=="INSUFFICIENT_EVIDENCE" for k in ("balanced","aggressive","conservative"))
    assert all(r["entry_authority"] is False for r in rows.values())
    assert close.materialize(at=CLOSE,scheduled=True)["daily_admission"]=="ALREADY_PUBLISHED"
    assert len(calls)==2  # two signed captures, one evaluation each; no duplicate results compute
    from rc6_counterfactual_results import read_page
    results=read_page(as_of=CLOSE)
    assert results["total"]==2
    assert tuple(source.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key"))==before
    assert source.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0


def test_unscheduled_materialization_is_denied_before_writer(monkeypatch):
    monkeypatch.setattr(close,"_writer",lambda *a:pytest.fail("unscheduled write"))
    with pytest.raises(ValueError,match="SCHEDULE_REQUIRED"):
        close.materialize(at=CLOSE,scheduled=False)


def test_exact_prior_capture_evaluates_identically_after_calendar_owner_extraction():
    original = payload()
    capture.defer_at_decision(original)
    predecessor = deepcopy(original)
    predecessor["inputs_used"][capture.DEFERRED_RECEIPT]["evaluator_sha256"] = evaluator.COMPATIBLE_CLOCK_SEPARATION_SHA256
    assert evaluator.deferred_status(predecessor) == "DEFERRED_UNTIL_POSTCLOSE"
    assert evaluator.materialize_deferred(predecessor, CLOSE) == evaluator.materialize_deferred(original, CLOSE)
    assert predecessor["inputs_used"][capture.DEFERRED_RECEIPT]["evaluator_sha256"] != capture.DEFERRED_EVALUATOR_SHA256
    predecessor["inputs_used"][capture.DEFERRED_RECEIPT]["evaluator_sha256"] = "a" * 64
    assert evaluator.deferred_status(predecessor) == "DEFERRED_PROFILE_MANIFEST_INVALID"


def test_previous_evaluator_is_compatible_only_with_exact_calendar_extraction():
    # Never silently keep a grandfathered evaluator identity after a semantic
    # edit: reconstruct the previous bytes by undoing only reviewed changes.
    raw = Path(evaluator.__file__).read_text()
    block = ("# Exact prior evaluator; its sole evaluation change is replacing the identical\n"
             "# postclose_window implementation with the neutral calendar owner. Existing\n"
             "# immutable v2 receipts must not be re-signed or skipped on this source change.\n"
             'COMPATIBLE_CLOCK_SEPARATION_SHA256 = "' + evaluator.COMPATIBLE_CLOCK_SEPARATION_SHA256 + '"\n')
    new_guard = "receipt.get(\"evaluator_sha256\") not in (DEFERRED_EVALUATOR_SHA256, COMPATIBLE_CLOCK_SEPARATION_SHA256)"
    old_guard = "receipt.get(\"evaluator_sha256\") != DEFERRED_EVALUATOR_SHA256"
    assert raw.count(block) == raw.count(new_guard) == 1
    reconstructed = raw.replace(block, "").replace(new_guard, old_guard).replace(
        "from co_market_sessions_hf6 import postclose_window",
        "from scripts.rc6_source_cycle_dispatch import postclose_window")
    assert sha256(reconstructed.encode()).hexdigest() == evaluator.COMPATIBLE_CLOCK_SEPARATION_SHA256

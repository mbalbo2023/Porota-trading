import hashlib,sqlite3
from unittest.mock import patch
import pytest
from rc6_performance.common import canonical
from rc6_shadow_runtime import entry_signals as entry,lab
from tests.test_rc6_shadow_lab_runtime import source,clock,quote,add_quote,add_entry,CONFIG,dump
from rc6_shadow_runtime.deferred_learning import Journal

BINDING={'source_sha':'a'*40,'source_tree':'b'*40,'session':'2026-10-05',
         'source_identity':'fixture','runtime_configuration':'fixture'}

def add_signal(path,at):
    payload=entry.native_entry_snapshot(decision_key='fixture-native-signal',quote=quote(clock(at-2)),
        action='BUY',score='.7',reason='TEST',strategy_id='SPOT_MOMENTUM_BASELINE',strategy_version='v1',
        signal_at=clock(at-1),decision_at=clock(at),configuration_fingerprint='fixture-cfg',
        entry_signal_inputs={'schema':entry.NATIVE_INPUT_SCHEMA,'momentum':'0.02','samples':3},git_sha='a'*40)
    text=canonical(payload)
    with sqlite3.connect(path) as c:
        c.execute('INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)',(payload['decision_key'],payload['captured_at'],payload['schema'],hashlib.sha256(text.encode()).hexdigest(),text))

def capture(j,db,at):
    return j.capture(db,at,planned_sequence=j._last()[0]+1,selector_as_of=at,selector_digest="c"*64)

def journal(tmp_path,protected=None,**kwargs):
    private=tmp_path/'journal';private.mkdir(mode=0o700,exist_ok=True)
    return Journal(private/'shadow-cuts.sqlite',binding=BINDING,lab_config=CONFIG,protected=protected or (tmp_path/'paper.sqlite',),**kwargs)

def test_real_evaluators_parity_original_cut_mutable_ledger_and_resume(tmp_path):
    db=source(tmp_path)
    j=journal(tmp_path)
    expected=[];ec=lc=None
    def cut(seconds):
        nonlocal ec,lc
        at=clock(seconds)
        before=dump(db)
        j.capture(db,at,planned_sequence=len(expected)+1,selector_as_of=at,selector_digest="c"*64)
        er,ec=entry.evaluate_runtime_entry_signals(db,as_of=at,previous=ec)
        lr,lc=lab.evaluate_runtime_lab(db,as_of=at,previous=lc,runtime_config=CONFIG)
        expected.append((er,lr,{'entry':ec,'lab':lc}))
        assert dump(db)==before
    cut(0)
    for seconds, price in ((30,'99'),(90,'100'),(150,'99.5'),(210,'100.5'),(270,'99.8'),(330,'100.1')):
        add_quote(db,quote(clock(seconds),price));cut(seconds)
    add_entry(db);add_signal(db,390);cut(391)
    assert expected[-1][1]['new_registrations']==1
    assert expected[-1][2]['entry']['registered']==2
    # Mutable position changed *after* original registration. It cannot affect replay.
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_positions SET status='CLOSED',stop_price='1',features_json='{}'")
    for seconds,price in ((400,'106'),(410,'104'),(700,'102'),(1000,'99')):
        add_quote(db,quote(clock(seconds),price));cut(seconds)
    j.close()
    # Remove source DB entirely: deferred evaluator cannot touch current state.
    db.rename(db.with_name('source-unavailable.sqlite'))
    j=journal(tmp_path)
    for i,value in enumerate(expected):
        assert j.replay_one(guard=lambda: True,generated_at=clock(20000))==value
        if i==3:j.close();j=journal(tmp_path)
    assert j.replay_one(guard=lambda: True,generated_at=clock(20000)) is None
    j.close()

def test_capture_truncation_cursors_and_replay_censoring(tmp_path):
    db=source(tmp_path);j=journal(tmp_path,row_limit=2)
    capture(j,db,clock(0))
    for s in (1,2,3,4):add_quote(db,quote(clock(s)))
    capture(j,db,clock(5));capture(j,db,clock(6))
    assert j.replay_one(guard=lambda: True,generated_at=clock(20000))
    e,l,state=j.replay_one(guard=lambda: True,generated_at=clock(20000));assert e['source_read_truncated'] and l['source_read_truncated']
    assert state['entry']['cursors']['market_snapshots']==2
    e,l,state=j.replay_one(guard=lambda: True,generated_at=clock(20000));assert state['entry']['cursors']['market_snapshots']==4
    assert not e['source_read_truncated'] and not l['source_read_truncated']
    j.close()

def test_tamper_gap_binding_and_bounded_storage_fail_closed(tmp_path):
    db=source(tmp_path);j=journal(tmp_path)
    capture(j,db,clock(0));capture(j,db,clock(1));capture(j,db,clock(2))
    assert j.replay_one(guard=lambda: True,generated_at=clock(20000))
    with j.db:j.db.execute('DELETE FROM cuts WHERE seq=2')
    with pytest.raises(ValueError,match='DEFERRED_CUT_GAP'):j.replay_one(guard=lambda: True,generated_at=clock(20000))
    assert j.db.execute('SELECT seq FROM progress').fetchone()[0]==1
    j.close()
    with pytest.raises(ValueError,match='DEFERRED_BINDING_CHANGED'):
        Journal(tmp_path/'journal'/'shadow-cuts.sqlite',binding=dict(BINDING,session='different'),lab_config=CONFIG,protected=(db,))
    j=journal(tmp_path)
    with patch('rc6_shadow_runtime.deferred_learning.CAP_BYTES',1):
        with pytest.raises(ValueError,match='DEFERRED_PAYLOAD_INTEGRITY'):capture(j,db,clock(3))
    j.close()

def test_capture_byte_limit_and_checkpoint_does_not_advance_on_eval_failure(tmp_path):
    db=source(tmp_path);j=journal(tmp_path)
    with patch('rc6_shadow_runtime.deferred_learning.CAP_BYTES',1):
        with pytest.raises(ValueError,match='DEFERRED_CUT_PAYLOAD_CAP'):capture(j,db,clock(0))
    assert j.db.execute('SELECT COUNT(*) FROM cuts').fetchone()[0]==0
    j.close();j=journal(tmp_path)
    with pytest.raises(ValueError,match='DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED'):capture(j,db,clock(1))
    with pytest.raises(ValueError,match='DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED'):j.replay_one(guard=lambda: True,generated_at=clock(20000))
    j.close()
    # New explicitly distinct generation; never hide previous unresolved cut.
    second=tmp_path/'new-generation';second.mkdir()
    j=journal(second,protected=(db,))
    capture(j,db,clock(0));capture(j,db,clock(1))
    assert j.replay_one(guard=lambda: True,generated_at=clock(20000))
    with patch.object(lab,'evaluate_runtime_lab',side_effect=ValueError('fixture failed')):
        with pytest.raises(ValueError,match='fixture failed'):j.replay_one(guard=lambda: True,generated_at=clock(20000))
    assert j.db.execute('SELECT seq FROM progress').fetchone()[0]==1
    assert j.replay_one(guard=lambda: True,generated_at=clock(20000))
    assert j.db.execute('SELECT seq FROM last_report WHERE id=1').fetchone()[0]==2
    j.close()


def test_retention_anchor_and_unseen_row_gap_fail_closed(tmp_path):
    for mode in ("anchor","gap"):
        folder=tmp_path/mode;folder.mkdir(mode=0o700);db=source(folder);j=journal(folder)
        capture(j,db,clock(0))
        add_quote(db,quote(clock(1)));capture(j,db,clock(1))
        add_quote(db,quote(clock(2)));add_quote(db,quote(clock(3)))
        with sqlite3.connect(db) as c:
            c.execute("DELETE FROM market_snapshots WHERE id=?",(1 if mode=="anchor" else 2,))
        expected="DEFERRED_RETENTION_ANCHOR_UNAVAILABLE" if mode=="anchor" else "DEFERRED_NATIVE_ROWID_GAP"
        with pytest.raises(ValueError,match=expected):
            capture(j,db,clock(4))
        state=j.status()
        assert state["captured"]==2 and state["unresolved_reason"]==expected and state["unresolved_sequence"]==3
        with pytest.raises(ValueError,match="DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED"):
            capture(j,db,clock(5))
        j.close()


def test_missing_planned_cut_persists_and_postclose_guard_no_advance(tmp_path):
    db=source(tmp_path); j=journal(tmp_path);capture(j,db,clock(0))
    with pytest.raises(ValueError,match="DEFERRED_PLANNED_CUT_GAP"):
        j.capture(db,clock(3),planned_sequence=3,selector_as_of=clock(3),selector_digest="c"*64)
    assert j.status()["unresolved_reason"]=="DEFERRED_PLANNED_CUT_GAP"
    with pytest.raises(ValueError,match="DEFERRED_POSTCLOSE_GUARD"):
        j.replay_one(guard=lambda: False,generated_at=clock(20000))
    assert j.status()["processed"]==0
    j.replay_one(guard=lambda:True,generated_at=clock(20000))
    with pytest.raises(ValueError,match="DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED"):
        j.replay_one(guard=lambda:True,generated_at=clock(20000))
    assert j.status()["processed"]==1
    j.close()


def test_exact_handoff_anchor_native_output_and_seeded_replay(tmp_path):
    from rc6_shadow_runtime.deferred_learning import HandoffReadGuard,handoff_seed
    db=source(tmp_path);er,ec=entry.evaluate_runtime_entry_signals(db,as_of=clock(0))
    lr,lc=lab.evaluate_runtime_lab(db,as_of=clock(0),runtime_config=CONFIG)
    add_quote(db,quote(clock(10)))
    expected_e=entry.evaluate_runtime_entry_signals(db,as_of=clock(10),previous=ec)
    expected_l=lab.evaluate_runtime_lab(db,as_of=clock(10),previous=lc,runtime_config=CONFIG)
    eg,lg=HandoffReadGuard(),HandoffReadGuard()
    def read_e(database,**kwargs):return entry._read_rows(database,**kwargs,_capture=eg)
    def read_l(database,at,previous,row_limit):return lab._read(database,at,previous,row_limit,_capture=lg)
    e=entry.evaluate_runtime_entry_signals(db,as_of=clock(10),previous=ec,_source_reader=read_e)
    l=lab.evaluate_runtime_lab(db,as_of=clock(10),previous=lc,runtime_config=CONFIG,_source_reader=read_l)
    assert e==expected_e and l==expected_l
    seed,anchors=handoff_seed(eg,lg,e[1],l[1])
    with pytest.raises(ValueError,match="DEFERRED_SEED_ANCHOR_REQUIRED"):
        journal(tmp_path,seed=seed)
    j=journal(tmp_path,seed=seed,seed_anchors=anchors)
    add_quote(db,quote(clock(20)));capture(j,db,clock(20))
    e2=entry.evaluate_runtime_entry_signals(db,as_of=clock(20),previous=e[1])
    l2=lab.evaluate_runtime_lab(db,as_of=clock(20),previous=l[1],runtime_config=CONFIG)
    assert j.replay_one(guard=lambda:True,generated_at=clock(20000))==(e2[0],l2[0],{'entry':e2[1],'lab':l2[1]})
    j.close()


def test_publication_guard_changes_mid_replay_and_private_path(tmp_path):
    db=source(tmp_path);j=journal(tmp_path);capture(j,db,clock(0))
    checks=iter((True,False))
    with pytest.raises(ValueError,match="DEFERRED_POSTCLOSE_GUARD"):
        j.replay_one(guard=lambda:next(checks),generated_at=clock(20000))
    assert j.status()["processed"]==0
    assert j.replay_one(guard=lambda:True,generated_at=clock(20000))
    j.close()
    alias=tmp_path/'alias';alias.mkdir(mode=0o700)
    (alias/'journal').mkdir(mode=0o700)
    (alias/'journal'/'shadow-cuts.sqlite').symlink_to(db)
    with pytest.raises(ValueError,match="DEFERRED_PATH_UNVERIFIED"):journal(alias)


def test_wrapper_capture_no_evaluation_postclose_guard_and_clock(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from threading import Event
    from datetime import date,timedelta
    from rc6_shadow_runtime import live_learning
    from scripts.rc6_source_cycle_dispatch import postclose_window
    db=source(tmp_path);j=journal(tmp_path)
    worker=SimpleNamespace(database=db)
    stop=Event()
    for key,value in {"POROTA_BUILD_SHA":"a"*40,"POROTA_CANDIDATE_TREE_SHA":"b"*40,
            "EXECUTION_MODE":"SIMULATION","REAL_ORDER_CAPABILITY":"BLOCKED","ALLOW_REAL_ORDERS":"false"}.items():
        monkeypatch.setenv(key,value)
    now=clock(0)
    selector={k:BINDING[k] for k in live_learning.BINDINGS}
    selector.update(as_of=now,phase="OPEN",mode="PRODUCTION_PAPER",status="PAPER_SELECTION_OBSERVED",
            entry_authority=False,selection_authority="OBSERVATION_PRIORITY_ONLY",factual_execution="NOT_CALLED",
            source_database_effect="READ_ONLY",real_orders_sent=0,provider_requests=0,real_routes="NOT_CALLED",production_limits_modified=False)
    selection={"state":"PAPER_OPERATIONAL_SELECTION","report":selector,"pointer":{"generation_id":live_learning.digest(selector)}}
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value="fixture"):
        with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("must not run live")), \
             patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("must not run live")):
            s=live_learning.capture_deferred(worker,selection,journal=j,planned_sequence=1,clock=lambda:now,stop=stop)
            assert s["captured"]==1 and s["backlog"]==1,s
        with sqlite3.connect(db) as c:
            c.execute("ALTER TABLE observer_state ADD COLUMN session_state TEXT NOT NULL DEFAULT 'OPEN'")
        spot_close=postclose_window(date(2026,10,5))[0]+timedelta(seconds=1)
        close=spot_close+timedelta(hours=1)
        assert live_learning.replay_deferred(worker,journal=j,clock=lambda:close,stop=stop)["status"]=="DEFERRED_POSTCLOSE_GUARD"
        assert j.status()["processed"]==0
        with sqlite3.connect(db) as c:c.execute("UPDATE observer_state SET session_state='CLOSED'")
        # A native spot close is not a global all-family close (A3).
        assert live_learning.replay_deferred(worker,journal=j,clock=lambda:spot_close,stop=stop)["status"]=="DEFERRED_POSTCLOSE_GUARD"
        status=live_learning.replay_deferred(worker,journal=j,clock=lambda:close,stop=stop)
        assert status["processed"]==1 and status["backlog"]==0,status
        blob,sha=j.db.execute("SELECT blob,sha FROM last_report").fetchone()
        import json
        report=json.loads(blob)
        assert report["effective_as_of"]==now and entry.stamp(report["generated_at"])==entry.stamp(close)
    j.close()


def test_foreign_sqlite_database_never_opened_writable(tmp_path):
    db=source(tmp_path)
    dest=tmp_path/'foreign';dest.mkdir(mode=0o700)
    foreign=dest/'shadow-cuts.sqlite'
    with sqlite3.connect(foreign) as c:
        c.execute("CREATE TABLE paper_ledger_protected(value TEXT)")
        c.execute("INSERT INTO paper_ledger_protected VALUES('original')")
    foreign.chmod(0o600)
    original=dump(foreign)
    with pytest.raises(ValueError,match="DEFERRED_FOREIGN_DATABASE"):
        Journal(foreign,binding=BINDING,lab_config=CONFIG,protected=(db,))
    assert dump(foreign)==original

def test_lossless_cut_compression_and_bounded_decoder(monkeypatch):
    import zlib
    from rc6_shadow_runtime import deferred_learning as d
    raw=d.pack({"rows":["native fixture repetitive data"]*100})
    encoded=d.encode_cut(raw)
    assert encoded.startswith(b"Z1") and len(encoded)<len(raw)
    assert d.decode_cut(encoded,d.sha(raw))==d.decode(raw,d.sha(raw),d.CAP_BYTES)
    for invalid in (encoded+b"surplus",encoded[:-1],b"Z1corrupt"):
        with pytest.raises(ValueError,match="DEFERRED_PAYLOAD_INTEGRITY"):
            d.decode_cut(invalid,d.sha(raw))
    monkeypatch.setattr(d,"CAP_BYTES",len(raw)-1)
    with pytest.raises(ValueError,match="DEFERRED_PAYLOAD_INTEGRITY"):
        d.decode_cut(encoded,d.sha(raw))

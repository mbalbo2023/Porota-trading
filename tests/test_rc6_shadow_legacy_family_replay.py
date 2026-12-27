"""Exact legacy OPEN compatibility, evaluated only on CLOSED replay."""
from datetime import timedelta
import json
import sqlite3

import pytest

from rc6_shadow_runtime import family_execution as family, fund_execution as fund, debt_execution as debt
from rc6_shadow_runtime import legacy_family as spool
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_shadow_fund_execution import noon, native_history
from tests.test_rc6_shadow_debt_execution import AT, quote

DATASET = "a" * 64


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", "b" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "c" * 40)


def _sources(history):
    return {"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {"PRCPPEB":history}}}


def _publish(path, sources):
    path.write_text(json.dumps(sources["IOL_FAMILY_REFERENCE"]))


def _rows(files):
    with sqlite3.connect(files.path(family.JOURNAL)) as connection:
        return connection.execute("SELECT * FROM family_cases ORDER BY dataset,family,instrument,currency,reference,state").fetchall()


def _cuts(files):
    with sqlite3.connect(files.path(family.JOURNAL)) as connection:
        return connection.execute("SELECT state,reason,at FROM legacy_family_cut ORDER BY id").fetchall()


def test_fci_exact_parity_original_observation_after_restart(tmp_path,monkeypatch):
    source = tmp_path/"source.json"
    fallback = tmp_path/"invalid.json"
    fallback.write_text("{fragment")  # the old _sources fallback chooses source
    paths = {"IOL_FAMILY_REFERENCE":[fallback,source]}
    first=native_history("PRCPPEB","2026-12-09",[("2026-12-04","173.709006")])
    second=native_history("PRCPPEB","2026-12-10",[("2026-12-09","173.70")],first)
    third=native_history("PRCPPEB","2026-12-11",[("2026-12-10","172.22")],second)
    expected = EvidenceFiles(tmp_path/"old"/"dynamic-shadow")
    deferred = EvidenceFiles(tmp_path/"new"/"dynamic-shadow")
    for files in (expected,deferred):
        with files:
            family.run(files,_sources(first),noon("2026-12-09"),dataset=DATASET,
                       evaluators=[(("FCI",),fund.evaluate)])
    start = _rows(deferred)
    for at, history in [(noon("2026-12-10"),second),(noon("2026-12-11"),third)]:
        with expected:
            family.continue_open_cases(expected,lambda:_sources(history),at,dataset=DATASET)
        _publish(source,_sources(history))
        with deferred:
            with monkeypatch.context() as m:
                m.setattr(family,"_evaluators",lambda:pytest.fail("OPEN model forbidden"))
                m.setattr(spool.json,"loads",lambda *a:pytest.fail("OPEN input decoded"))
                assert spool.capture(deferred,paths,at,dataset=DATASET)["capture"]=="CAPTURED"
            assert _rows(deferred)==start
            assert spool.capture(deferred,paths,at,dataset=DATASET)["capture"]=="ALREADY_CAPTURED"
            assert spool.drain(deferred,at,dataset=DATASET)["status"]=="NOT_DUE"
    source.unlink()
    fallback.unlink()
    at=noon("2026-12-11")+timedelta(hours=8)
    # New process owns the same durable journal; no native re-observation.
    with EvidenceFiles(deferred.root) as restarted:
        partial = spool.drain(restarted,at,dataset=DATASET,max_cuts=1)
        assert partial["backlog"]==1
        done=spool.drain(restarted,at,dataset=DATASET)
        assert done["status"]=="DRAINED" and done["applied"]==2
        assert _rows(restarted)==_rows(expected)
        assert spool.drain(restarted,at,dataset=DATASET)==done
        visible=family.publish(restarted,{},at,DATASET,closed_observation=True)
        assert any(row.get("legacy_continuation")==family.LEGACY_CLOSE_SCOPE for row in visible["rows"])


def _seed_debt(files):
    sources={"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",AT,89990,90000)}}}
    family.run(files,sources,AT,dataset=DATASET,evaluators=[(debt.FAMILIES,debt.evaluate)])


def test_debt_capture_exact_book_future_file_overwrite_and_replay_parity(tmp_path):
    actual=EvidenceFiles(tmp_path/"new"/"dynamic-shadow")
    expected=EvidenceFiles(tmp_path/"old"/"dynamic-shadow")
    source=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    src={"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}}
    for files in (actual,expected):
        with files:
            _seed_debt(files)
    with expected:
        result=family.continue_open_cases(expected,lambda:src,at,dataset=DATASET)
        assert result["updated"]>=1
    with actual:
        _publish(source,src)
        spool.capture(actual,{"IOL_FAMILY_REFERENCE":[source]},at,dataset=DATASET)
        _publish(source,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at+timedelta(minutes=5),50000,50001)}}})
        assert spool.drain(actual,AT+timedelta(hours=8),dataset=DATASET)["status"]=="DRAINED"
        assert _rows(actual)==_rows(expected)


@pytest.mark.parametrize("fault",["release","content","baseline","limit"])
def test_typed_gap_no_financial_result(tmp_path,monkeypatch,fault):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    _publish(path,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}})
    with files:
        _seed_debt(files)
        before=_rows(files)
        if fault=="limit":
            monkeypatch.setattr(spool,"CUT_BYTES",1)
        result=spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at,dataset=DATASET)
        if fault=="release":
            monkeypatch.setenv("POROTA_BUILD_SHA","d"*40)
        if fault=="content":
            with sqlite3.connect(files.path(family.JOURNAL)) as c:
                c.execute("UPDATE legacy_family_blob SET stored=?",(b"bad",))
        if fault=="baseline":
            with sqlite3.connect(files.path(family.JOURNAL)) as c:
                c.execute("UPDATE family_cases SET payload=payload")
        done=spool.drain(files,AT+timedelta(hours=8),dataset=DATASET)
        assert done["status"]=="PARTIAL_GAP" and done["gaps"]==1 and done["backlog"]==0
        assert _rows(files)==before and _cuts(files)[0][0]=="GAP"
        assert _cuts(files)[0][1]=={"release":"RELEASE_MISMATCH","content":"CUT_UNVERIFIED",
                                  "baseline":"BASELINE_CHANGED","limit":"SOURCE_BUDGET"}[fault]


def test_crash_atomically_rolls_back_financial_mutation_and_cursor(tmp_path,monkeypatch):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    _publish(path,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}})
    with files:
        _seed_debt(files)
        before=_rows(files)
        spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at,dataset=DATASET)
        original=family._continue_on_connection
        def crash(*args,**kw):
            result=original(*args,**kw)
            assert result["updated"]
            raise RuntimeError("simulated process crash")
        with monkeypatch.context() as m:
            m.setattr(family,"_continue_on_connection",crash)
            with pytest.raises(RuntimeError,match="crash"):
                spool.drain(files,AT+timedelta(hours=8),dataset=DATASET)
        assert _rows(files)==before and _cuts(files)[0][0]=="CAPTURED"
        assert spool.drain(files,AT+timedelta(hours=8),dataset=DATASET)["status"]=="DRAINED"
        assert _rows(files)!=before


def test_no_journal_no_sources_and_owner_guard(tmp_path):
    with EvidenceFiles(tmp_path/"dynamic-shadow") as files:
        assert spool.capture(files,{},AT,dataset=DATASET)["status"]=="NOT_DUE"
        assert not files.path(family.JOURNAL).exists()
    with EvidenceFiles(tmp_path/"paper-operational-selection") as files:
        with pytest.raises(ValueError,match="OWNER_REQUIRED"):
            spool.capture(files,{},AT,dataset=DATASET)


def test_global_learning_clock_and_clock_crossing_no_financial_commit(tmp_path):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    open_at=AT+timedelta(minutes=35)
    closed_at=AT+timedelta(hours=8)
    _publish(path,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",open_at,89990,90000)}}})
    with files:
        _seed_debt(files)
        before=_rows(files)
        spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},open_at,dataset=DATASET)
        # BYMA is closed at 17 ART, but A3/US are not all closed yet.
        assert spool.drain(files,AT+timedelta(hours=5),dataset=DATASET)["status"]=="NOT_DUE"
        later_open=AT+timedelta(days=1)
        clock=iter((closed_at,closed_at,later_open))
        report=spool.drain(files,closed_at,dataset=DATASET,clock=lambda:next(clock))
        assert report["backlog"]==1 and _rows(files)==before
        assert spool.drain(files,closed_at,dataset=DATASET)["status"]=="DRAINED"


def test_capture_content_addressing_and_gap_does_not_block_later_observation(tmp_path,monkeypatch):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    _publish(path,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}})
    with files:
        _seed_debt(files)
        with monkeypatch.context() as m:
            m.setattr(spool,"CUT_BYTES",1)
            assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at,dataset=DATASET)["capture"]=="GAP"
        for seconds in (1,2):
            assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at+timedelta(seconds=seconds),dataset=DATASET)["capture"]=="CAPTURED"
        with sqlite3.connect(files.path(family.JOURNAL)) as connection:
            assert connection.execute("SELECT COUNT(*) FROM legacy_family_blob").fetchone()[0]==1
            size=connection.execute("SELECT SUM(length(stored)) FROM legacy_family_blob").fetchone()[0]
            assert connection.execute("SELECT stored_bytes FROM legacy_family_meta").fetchone()[0]==size
        done=spool.drain(files,AT+timedelta(hours=8),dataset=DATASET)
        assert done["status"]=="PARTIAL_GAP" and done["applied"]==2 and done["gaps"]==1 and not done["active"]
        assert any(json.loads(row[-1])["state"]=="CLOSED" for row in _rows(files))


def test_unchanged_kernel_descriptor_reuses_only_persisted_blob_not_clock(tmp_path,monkeypatch):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    src={"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}}
    _publish(path,src)
    with files:
        _seed_debt(files)
        spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at,dataset=DATASET)
        with monkeypatch.context() as m:
            m.setattr(spool,"_sha",lambda *a:pytest.fail("unchanged kernel token must not rehash bytes"))
            m.setattr(spool.zlib,"compress",lambda *a:pytest.fail("unchanged kernel token must not recompress"))
            assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at+timedelta(seconds=1),dataset=DATASET)["capture"]=="CAPTURED"
        assert _cuts(files)[0][-1]!=_cuts(files)[1][-1]
        # An in-place update with a restored mtime must not reuse the old
        # digest: ctime remains different and replay sees the new bytes.
        before=path.stat()
        src["IOL_FAMILY_REFERENCE"]["fixed_income_shadow_books"]["AL30"]["quote"]["bid"]="89991"
        _publish(path,src)
        import os
        os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
        assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at+timedelta(seconds=2),dataset=DATASET)["capture"]=="CAPTURED"
        with sqlite3.connect(files.path(family.JOURNAL)) as c:
            assert c.execute("SELECT COUNT(*) FROM legacy_family_blob").fetchone()[0]==2


def test_terminal_capacity_exact_unchanged_file_not_recompressed(tmp_path,monkeypatch):
    files=EvidenceFiles(tmp_path/"dynamic-shadow")
    path=tmp_path/"ref.json"
    at=AT+timedelta(minutes=35)
    _publish(path,{"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books":{"AL30":quote("AL30",at,89990,90000)}}})
    monkeypatch.setattr(spool,"STORED_BYTES",1)
    with files:
        _seed_debt(files)
        assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at,dataset=DATASET)["reason"]=="STORED_CAP"
        with monkeypatch.context() as m:
            m.setattr(spool,"_sha",lambda *a:pytest.fail("terminal identical source rehashed"))
            m.setattr(spool.zlib,"compress",lambda *a:pytest.fail("terminal identical source recompressed"))
            assert spool.capture(files,{"IOL_FAMILY_REFERENCE":[path]},at+timedelta(seconds=1),dataset=DATASET)["reason"]=="STORED_CAP"
        done=spool.drain(files,AT+timedelta(hours=8),dataset=DATASET)
        assert done["status"]=="PARTIAL_GAP" and done["gaps"]==2

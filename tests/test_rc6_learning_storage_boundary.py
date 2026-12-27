"""Factual report producers cannot instantiate or import a counterfactual owner."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from rc6_learning_storage import DB_NAME, error_code, source_reader, writer
from co_market_sessions_hf6 import postclose_window, postclose_phase_status, TZ
from scripts.rc6_source_cycle_dispatch import phase_status
from tests.test_rc6_scalping_retrospective import setup

# Actual shared-file schema names. No evaluator import in the subprocess.
CF_TABLES = {"closures", "evidence", "comparisons", "decision_receipts_v3", "factual_followups",
             "close_profile_policies", "close_revisions", "attempts", "scheduled_daily_receipts",
             "profile_result_cuts", "profile_result_rows"}
AT = datetime(2026, 12, 4, 21, 24, tzinfo=timezone.utc)


def test_factual_producers_on_real_source_wal_without_cf_module_or_ddl(tmp_path, monkeypatch):
    from cg_paper_workspace import runtime_store
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(tmp_path / "paper.db"))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    runtime_store(tmp_path / "paper.db")
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
    with closing(store.connect()) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    root = tmp_path / "reports"
    source_before = store.path.stat()
    original_db = sha256(store.path.read_bytes()).hexdigest()
    cmd = """
import importlib.abc, json, sys, sqlite3
from pathlib import Path
from datetime import datetime
class Ban(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in ('rc6_counterfactual_close','rc6_counterfactual_results','rc6_counterfactual_profiles'):
            raise AssertionError('Unexpected evaluator import: '+fullname)
sys.meta_path.insert(0,Ban())
import rc6_monthly_learning as monthly
import rc6_scalping_retrospective as scalping
import rc6_paper_retrospective as retrospective
import bi_operational_services as services
from types import SimpleNamespace
at=datetime.fromisoformat(sys.argv[1]); path=Path(sys.argv[2]); root=Path(sys.argv[3])
assert monthly.materialize(at=at, db_path=path, root=root)['state']=='COMPLETE'
assert scalping.materialize_until_complete(at=at, db_path=path, root=root)['state']=='OBSERVED'
assert retrospective.materialize(at=at, db_path=path, root=root)['state']=='COMPLETE'
# Sanitized failed IPC path must not load the evaluator either.
assert services._publish_monthly_benchmarks(SimpleNamespace(path=path.with_name('foreign.db'))) == {
    'state':'BLOCKED','reason':'MONTHLY_PAPER_SOURCE_UNVERIFIED','published':0}
print('FACTUAL_PRODUCERS_WITHOUT_CF_IMPORT=PASS')
"""
    completed = subprocess.run([sys.executable, "-B", "-c", cmd, AT.isoformat(), str(store.path), str(root)],
                               cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, timeout=60)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    with closing(sqlite3.connect(root / DB_NAME)) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"monthly_performance", "monthly_benchmarks", "scalping_audit_runs"} <= names
        assert not CF_TABLES & names
    assert (source_before.st_dev, source_before.st_ino) == (store.path.stat().st_dev, store.path.stat().st_ino)
    assert sha256(store.path.read_bytes()).hexdigest() == original_db


def test_shared_writer_preserves_historical_cf_rows_and_inode(tmp_path):
    # Only the actual CF owner may provision its schema.
    from rc6_counterfactual_close import _writer
    target = tmp_path / DB_NAME
    with closing(_writer(target)) as db:
        db.execute("INSERT INTO attempts VALUES(1,'2026-12-04','2026-12-04T21:24:00+00:00','RETAINED')")
        db.commit()
        before = tuple(db.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
        rows = tuple(db.execute("SELECT * FROM attempts"))
    original = target.stat()
    with closing(writer(target, schema="CREATE TABLE factual(value TEXT)")) as db:
        db.execute("INSERT INTO factual VALUES('evidence')")
        db.commit()
        after = tuple(db.execute("SELECT name,sql FROM sqlite_master WHERE name!='factual' ORDER BY name"))
        assert after == before
        assert tuple(db.execute("SELECT * FROM attempts")) == rows
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert (target.stat().st_dev, target.stat().st_ino) == (original.st_dev, original.st_ino)
    assert target.stat().st_mode & 0o777 == 0o600


def test_source_reader_rejects_foreign_path_and_orphan_wal(tmp_path, monkeypatch):
    source = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(source))
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE paper(value INTEGER)")
        db.execute("INSERT INTO paper VALUES(1)")
        db.commit()
    with source_reader(source) as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        assert db.execute("SELECT value FROM paper").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            db.execute("INSERT INTO paper VALUES(2)")
    with pytest.raises(ValueError, match="PAPER_SOURCE_DATABASE_UNVERIFIED"):
        with source_reader(source.with_name("other.db")):
            pytest.fail("foreign source admitted")
    wal = Path(str(source) + "-wal")
    wal.write_bytes(b"nonempty WAL evidence")
    with pytest.raises(ValueError, match="PAPER_WAL_INDEX_UNAVAILABLE"):
        with source_reader(source):
            pytest.fail("orphan WAL admitted")
    assert not Path(str(source) + "-shm").exists()
    assert error_code(ValueError("SAFE_REASON")) == "SAFE_REASON"
    assert error_code(ValueError("/private/source/path")) == "VALUEERROR"


def test_calendar_one_owner_exact_boundary_and_fail_closed():
    for day, hour in ((date(2026,10,30),17), (date(2026,11,2),18), (date(2026,12,8),18)):
        start, end = postclose_window(day)
        assert start == datetime.combine(day, datetime.strptime(f"{hour}:23","%H:%M").time(),TZ)
        assert end-start == timedelta(minutes=7)
        for cut in (start-timedelta(microseconds=1),start,end-timedelta(microseconds=1),end):
            assert postclose_phase_status(cut) == phase_status(cut, "postclose_snapshot")
        if day == date(2026,12,8):
            assert postclose_phase_status(start) == (False,"NON_TRADING_DAY")
        else:
            assert postclose_phase_status(start) == (True,"VERIFIED_PPT_CLOSE")
            assert postclose_phase_status(end) == (False,"PPT_STILL_OPEN_OR_TOO_LATE")
    assert postclose_phase_status(datetime(2026,12,4)) == (False,"CLOCK_MISSING_TIMEZONE")

"""Offhost SQLite fixtures: exact one-time index transition, no runtime host."""
from contextlib import closing
from hashlib import sha256
import sqlite3

import pytest

from rc6_sqlite_index_contract import (
    execute_exact_index_transition, inspect_index_transition,
    initialize_fresh_indexes, require_schema_owner_ready,
)

# Independent original physical DDL; only synthetic test databases execute it.
LEGACY_INDEX_FIXTURES = (
    ("idx_shadow_snapshot_observed_jd","idx_rc6_market_snapshot_observed_jd",
     "market_snapshots","julianday(observed_at),id"),
    ("idx_shadow_event_type_at_jd","idx_rc6_paper_event_type_at_jd",
     "paper_events","event_type,julianday(event_at)"),
    ("idx_shadow_catalog_order","idx_rc6_catalog_contract_order",
     "financial_instrument_catalog","instrument_type,market,currency,ticker,settlement,status,capability"),
    ("idx_shadow_intraday_event_jd","idx_rc6_intraday_event_jd",
     "ppi_intraday_points","julianday(event_at) DESC"),
    ("idx_shadow_candidate_evaluated_jd","idx_rc6_scalping_candidate_evaluated_jd",
     "scalping_candidates","julianday(evaluated_at),id"),
)


@pytest.fixture
def installed(tmp_path):
    path=tmp_path/"synthetic.sqlite"
    with closing(sqlite3.connect(path)) as c:
        c.executescript("""
          CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, observed_at TEXT);
          INSERT INTO market_snapshots VALUES(1,'2026-12-24T15:00:00+00:00');
          CREATE TABLE paper_events(id INTEGER PRIMARY KEY, event_type TEXT,event_at TEXT);
          INSERT INTO paper_events VALUES(1,'SCANNER_FAILURE','2026-12-24T15:00:00+00:00');
          CREATE TABLE financial_instrument_catalog(instrument_type TEXT,market TEXT,currency TEXT,
             ticker TEXT,settlement TEXT,status TEXT,capability TEXT);
          INSERT INTO financial_instrument_catalog VALUES('ACCIONES','BYMA','ARS','GGAL','A-24HS','AVAILABLE','READY');
          CREATE TABLE ppi_intraday_points(event_at TEXT, price TEXT);
          INSERT INTO ppi_intraday_points VALUES('2026-12-24T15:00:00+00:00','100');
          CREATE TABLE scalping_candidates(id INTEGER PRIMARY KEY,evaluated_at TEXT);
          INSERT INTO scalping_candidates VALUES(1,'2026-12-24T15:00:00+00:00');
        """)
        for old,_,table,expr in LEGACY_INDEX_FIXTURES:
            c.execute(f"CREATE INDEX {old} ON {table}({expr})")
        c.commit()
        yield path,c


def _rows(c):
    return {table:c.execute(f"SELECT * FROM {table}").fetchall()
            for _,_,table,_ in LEGACY_INDEX_FIXTURES}


def _migrate(c):
    plan=inspect_index_transition(c,measure=True)
    return execute_exact_index_transition(c,expected_plan_sha256=plan["plan_sha256"],
                                           verify_external_authorization=lambda exact:exact==plan)


def test_installed_old_schema_is_read_only_blocked_without_authority(installed):
    path,c=installed
    before=sha256(path.read_bytes()).hexdigest()
    plan=inspect_index_transition(c,measure=True)
    assert {row["state"] for row in plan["indexes"]}=={"LEGACY_EXACT"}
    with pytest.raises(ValueError,match="DEPLOY_TRANSITION_REQUIRED"):
        require_schema_owner_ready(c)
    with pytest.raises(ValueError,match="EXTERNAL_AUTHORITY_REQUIRED"):
        execute_exact_index_transition(c,expected_plan_sha256=plan["plan_sha256"],
                                       verify_external_authorization=None)
    from be_paper_engine import PaperStore
    with pytest.raises(ValueError,match="DEPLOY_TRANSITION_REQUIRED"):
        PaperStore(str(path))
    assert sha256(path.read_bytes()).hexdigest()==before


def test_exact_transition_preserves_every_row_and_search_plan(installed):
    _,c=installed
    before=_rows(c)
    after=_migrate(c)
    assert _rows(c)==before
    assert all(row["state"]=="NATIVE_EXACT" and row["legacy_sql"] is None
               and any("SEARCH" in item for item in row["native_plan"]) for row in after["indexes"])
    assert _migrate(c)["indexes"]==after["indexes"] # idempotent


def test_both_exact_only_removes_old_duplicate(installed):
    _,c=installed
    old,new,table,expr=LEGACY_INDEX_FIXTURES[0]
    c.execute(f"CREATE INDEX {new} ON {table}({expr})")
    assert inspect_index_transition(c)["indexes"][0]["state"]=="BOTH_EXACT"
    before=_rows(c)
    after=_migrate(c)
    assert after["indexes"][0]["state"]=="NATIVE_EXACT" and _rows(c)==before
    assert c.execute("SELECT name FROM sqlite_schema WHERE name=?",(old,)).fetchone() is None


def test_mismatched_old_definition_never_dropped(installed):
    _,c=installed
    old,_,table,_=LEGACY_INDEX_FIXTURES[0]
    c.execute(f"DROP INDEX {old}")
    c.execute(f"CREATE INDEX {old} ON {table}(observed_at)")
    with pytest.raises(ValueError,match="DEFINITION_MISMATCH"):
        inspect_index_transition(c)
    assert c.execute("SELECT sql FROM sqlite_schema WHERE name=?",(old,)).fetchone()[0].endswith("(observed_at)")


def test_populated_missing_index_requires_explicit_transition(installed):
    _,c=installed
    old,_,_,_=LEGACY_INDEX_FIXTURES[0]
    c.execute(f"DROP INDEX {old}")
    assert inspect_index_transition(c)["indexes"][0]["state"]=="MISSING_POPULATED"
    with pytest.raises(ValueError,match="DEPLOY_TRANSITION_REQUIRED"):
        initialize_fresh_indexes(c,"PAPER")


def test_fresh_native_owners_create_five_indexes_without_legacy(tmp_path):
    from be_paper_engine import PaperStore
    from bu_instrument_catalog import init_schema as catalog
    from cf_intraday_scalping import init_schema as intraday
    store=PaperStore(str(tmp_path/"fresh.sqlite"))
    catalog(store)
    intraday(store)
    with closing(store.connect()) as c:
        plan=inspect_index_transition(c)
        assert all(row["state"]=="NATIVE_EXACT" and row["legacy_sql"] is None for row in plan["indexes"])


def test_schema_change_between_review_and_write_is_blocked(installed):
    _,c=installed
    plan=inspect_index_transition(c,measure=True)
    c.execute("CREATE TABLE unrelated_fixture(x TEXT)")
    with pytest.raises(ValueError,match="PLAN_CHANGED"):
        execute_exact_index_transition(c,expected_plan_sha256=plan["plan_sha256"],
                                       verify_external_authorization=lambda _:True)
    assert all(row["state"]=="LEGACY_EXACT" for row in inspect_index_transition(c)["indexes"])


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_deploy_handoff_excludes_real_sqlite_reader(installed, monkeypatch, journal):
    from scripts import rc6_sqlite_index_deploy as deploy
    from types import SimpleNamespace
    path, c = installed
    c.execute("PRAGMA journal_mode="+journal)
    before = _rows(c)
    meta = path.stat()
    expected = {"device": meta.st_dev, "inode": meta.st_ino}
    monkeypatch.setattr(deploy.shutil, "disk_usage", lambda _: SimpleNamespace(free=10*1024**3))
    plan = deploy.preflight(path, expected)
    assert plan["state"] == "DRAIN_REQUIRED"
    assert plan["reserve"]["measured_rebuild_bytes"] > 0
    c.execute("BEGIN")
    c.execute("SELECT * FROM market_snapshots").fetchall()
    with pytest.raises(ValueError, match="SQLITE_DRAIN_UNVERIFIED"):
        deploy.perform(path, expected, plan, verify_deploy_fence=lambda: None)
    c.rollback()
    c.close()
    calls = []
    receipt = deploy.perform(path, expected, plan, verify_deploy_fence=lambda: calls.append(True))
    assert len(calls) == 3 and receipt["sqlite_exclusive_reader_probe"] == "BLOCKED"
    assert receipt["state"] == "SCHEMA_TRANSITION_COMMITTED"
    with closing(sqlite3.connect(path)) as current:
        assert _rows(current) == before
        assert all(row["state"] == "NATIVE_EXACT" for row in inspect_index_transition(current)["indexes"])


def test_wrong_native_definition_cannot_destroy_correct_old_index(installed):
    _,c=installed
    old,new,table,_=LEGACY_INDEX_FIXTURES[0]
    c.execute(f"CREATE INDEX {new} ON {table}(observed_at)")
    old_sql=c.execute("SELECT sql FROM sqlite_schema WHERE name=?",(old,)).fetchone()[0]
    with pytest.raises(ValueError,match="DEFINITION_MISMATCH"):
        inspect_index_transition(c)
    assert c.execute("SELECT sql FROM sqlite_schema WHERE name=?",(old,)).fetchone()[0]==old_sql


def test_late_query_plan_error_aborts_atomic_schema_change(installed,monkeypatch):
    import rc6_sqlite_index_contract as contract
    _,c=installed
    before=_rows(c)
    plan=inspect_index_transition(c,measure=True)
    actual=contract._search_plan
    calls=[]
    def fail_second(connection,spec):
        calls.append(spec[1])
        if len(calls)==2:
            raise ValueError("SYNTHETIC_PLAN_REJECTED")
        return actual(connection,spec)
    monkeypatch.setattr(contract,"_search_plan",fail_second)
    with pytest.raises(ValueError,match="SYNTHETIC_PLAN_REJECTED"):
        execute_exact_index_transition(c,expected_plan_sha256=plan["plan_sha256"],
                                       verify_external_authorization=lambda _:True)
    assert _rows(c)==before
    assert all(row["state"]=="LEGACY_EXACT" for row in inspect_index_transition(c)["indexes"])


def test_deploy_index_disk_deficit_is_preflight_only(installed, monkeypatch):
    from scripts import rc6_sqlite_index_deploy as deploy
    from types import SimpleNamespace
    path, c = installed
    meta = path.stat()
    expected = {"device": meta.st_dev, "inode": meta.st_ino}
    before = sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(deploy.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
    with pytest.raises(deploy.IndexDeployHold, match="DISK_RESERVE"):
        deploy.preflight(path, expected)
    assert sha256(path.read_bytes()).hexdigest() == before
    assert all(row["state"] == "LEGACY_EXACT" for row in inspect_index_transition(c)["indexes"])

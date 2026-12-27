"""The EOD reader spends its database allowance only while connected."""
from contextlib import closing
from types import SimpleNamespace
from datetime import datetime, timezone
import sqlite3

import pytest
import rc6_iol_eod_catalog as eod


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / 'inventory.sqlite'
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE financial_instrument_catalog(ticker)")
        db.execute("INSERT INTO financial_instrument_catalog VALUES ('TEST')")
        db.commit()
    clock = [0.0]
    monkeypatch.setattr(eod, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    return path, clock


def scan(db):
    return db.execute("""WITH RECURSIVE seq(x) AS (VALUES(1) UNION ALL
        SELECT x+1 FROM seq WHERE x<3000) SELECT max(x) FROM seq""").fetchone()[0]


def test_offline_identity_work_does_not_spend_the_next_sqlite_read(database):
    path, clock = database
    reader = eod._Reader(path)
    with closing(reader.connect()) as db:
        assert db.execute("PRAGMA query_only").fetchone()[0] == 1
        assert scan(db) == 3000
        clock[0] = .55
    clock[0] = 2.13
    with closing(reader.connect()) as db:
        assert scan(db) == 3000
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM financial_instrument_catalog")
        assert db.execute("SELECT count(*) FROM financial_instrument_catalog").fetchone()[0] == 1


def test_budget_is_cumulative_and_slow_sql_is_interrupted(database):
    path, clock = database
    reader = eod._Reader(path)
    first = reader.connect()
    clock[0] = 1.3
    first.close()
    clock[0] = 1.7
    first.close()
    with closing(reader.connect()) as db:
        clock[0] = 2.2
        assert scan(db) == 3000
        clock[0] = 2.5
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            scan(db)
    with pytest.raises(sqlite3.OperationalError):
        reader.connect()


def test_total_wall_clock_bound_and_no_partial_progress(database, monkeypatch):
    import bv_paper_runtime
    path, clock = database
    def blocked(store, **kwargs):
        kwargs['routes']['NATIVE_OHLCV'] += 1
        clock[0] = 4.1
        return set(), {('TEST','ACCIONES','BYMA','ARS','A-24HS')}, ()
    monkeypatch.setattr(bv_paper_runtime, "iol_reference_inventory", blocked)
    previous = dict(catalog_cursor={'last':'BCBA|ACCIONES'},
                    catalog_progress={'TEST|BCBA':['known','OK','record']},
                    catalog_extension={'state':'OBSERVED','series':1})
    now = datetime.now(timezone.utc)
    catalog = eod.Catalog(path, now, {}, previous, 10)
    assert not catalog.series and not catalog.batch
    saved = catalog.checkpoint({}, set(), set(), now)
    assert saved['catalog_progress'] == previous['catalog_progress']
    assert saved['catalog_cursor'] == previous['catalog_cursor']
    assert saved['catalog_extension']['state'] == 'UNVERIFIED'
    assert saved['catalog_extension']['inventory_reason'] == 'EOD_INVENTORY_WALL_LIMIT'
    assert saved['catalog_extension']['series'] == 1
    reader = eod._Reader(path)
    clock[0] += 4.1
    with pytest.raises(sqlite3.OperationalError):
        reader.connect()


@pytest.mark.parametrize("before,during,expected", [
    (0., 2.1, 'EOD_INVENTORY_READ_LIMIT'),
    (3.6, .5, 'EOD_INVENTORY_WALL_LIMIT'),
])
def test_read_expiry_not_reported_as_a_gateway_rate_hold(database, monkeypatch, before, during, expected):
    import bv_paper_runtime
    path, clock = database
    def blocked(store, **kwargs):
        clock[0] = before
        with closing(store.connect()) as db:
            clock[0] += during
            scan(db)
    monkeypatch.setattr(bv_paper_runtime, "iol_reference_inventory", blocked)
    now = datetime.now(timezone.utc)
    catalog = eod.Catalog(path, now, {}, {}, 10)
    ext = catalog.checkpoint({}, set(), set(), now)['catalog_extension']
    assert ext['state'] == 'UNVERIFIED'
    assert ext['inventory_reason'] == expected

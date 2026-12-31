"""Exact singleton PAPER proof before native and sampled EOD processing."""
from datetime import datetime
import sqlite3

import pytest

from cg_paper_workspace import mark_new_database
from rc6_iol_daily_eod import _cohort, _probe_paper_dataset
from rc6_local_eod_history import consolidate


AT = datetime.fromisoformat("2026-12-04T18:30:00-03:00")


def _database(path, rows):
    with sqlite3.connect(path) as db:
        mark_new_database(db)
        # Deliberately lack the normally present singleton constraint. An
        # unexpected schema must not become authority through WHERE id=1.
        db.execute("""CREATE TABLE observer_state(id,mode,real_orders_sent,
                    session_state,heartbeat_at)""")
        db.executemany("INSERT INTO observer_state VALUES(?,?,?,?,?)",
                       [(i, mode, count, "MARKET_CLOSED", AT.isoformat())
                        for i, mode, count in rows])
        db.execute("""CREATE TABLE paper_positions(status TEXT,source TEXT,market TEXT,
                    symbol TEXT,asset_class TEXT,currency TEXT,settlement TEXT,
                    opened_at TEXT,closed_at TEXT)""")
        db.execute("CREATE TABLE candle_versions(id INTEGER PRIMARY KEY)")
    return path


GOOD = (1, "PRODUCTION_PAPER", 0)


@pytest.mark.parametrize("rows", [
    [GOOD, (2, "PRODUCTION_PAPER", 1)],
    [GOOD, (2, "PRODUCTION_PAPER", 0)],
    [(1.0, "PRODUCTION_PAPER", 0)],
    [(1, "PRODUCTION_PAPER", 0.0)],
    [(1, "SHADOW", 0)],
    [],
], ids=["unsafe_extra_row", "even_safe_second_row", "real_id",
        "real_zero", "nonpaper", "missing"])
@pytest.mark.parametrize("reader", ["native_probe", "native_cohort", "sampled_archive"])
def test_both_postclose_readers_fail_closed_before_cold_writes(tmp_path, rows, reader):
    hot = _database(tmp_path / "paper.db", rows)
    cold = tmp_path / "cold.db"
    before = hot.read_bytes()

    # Real SQLite entry points, independently exercised: no mocked counter,
    # and no gateway/broker/provider call or persistent dataset.
    if reader == "native_probe":
        with pytest.raises(ValueError, match="IOL_EOD_PAPER_SAFETY_REQUIRED"):
            _probe_paper_dataset(hot)
    elif reader == "native_cohort":
        with pytest.raises(ValueError, match="IOL_EOD_PAPER_SAFETY_REQUIRED"):
            _cohort(hot, "2026-12-04")
    else:
        with pytest.raises(ValueError, match="LOCAL_EOD_PAPER_SAFETY_REQUIRED"):
            consolidate(hot, cold, as_of=AT, free_bytes=0)
    assert not cold.exists()
    assert hot.read_bytes() == before


def test_valid_singleton_still_admits_native_cohort(tmp_path):
    hot = _database(tmp_path / "paper.db", [GOOD])
    before = hot.read_bytes()
    identifier = _probe_paper_dataset(hot)
    dataset, targets, required, _ = _cohort(hot, "2026-12-04")
    assert dataset == identifier
    assert targets == {} and required == 0
    assert hot.read_bytes() == before

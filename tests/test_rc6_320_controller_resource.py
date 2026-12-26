"""Offline controller/projection regressions; no transport, no host load test."""
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_fund_paper_runtime import validate_native_lifecycle
from rc6_paper_family_lifecycle import fund_risk_snapshot
from test_daily_risk_outbox_v17 import seed_closed
from test_rc6_304_fund_daily_risk import FundFixtureBook, PAID, seed


AT = "2026-08-28T11:02:00-03:00"
NEW_INDEXES = (
    "idx_paper_position_risk_currency_clock",
    "idx_exit_position_scope",
    "idx_exit_admin_cancel_scope",
    "idx_paper_family_events_lifecycle",
    "idx_paper_family_lifecycle_currency",
    "idx_future_positions_currency_clock",
)


def vm_steps(db, sql, args=()):
    # Progress callback counts SQLite virtual-machine operations, not an
    # environment-dependent wall clock or alleged production benchmark.
    count = 0

    def tick():
        nonlocal count
        count += 1
        return 0

    db.set_progress_handler(tick, 1)
    try:
        rows = [tuple(row) for row in db.execute(sql, args)]
    finally:
        db.set_progress_handler(None, 0)
    return rows, count


def test_native_lifecycle_seek_keeps_row_order_and_cross_family_corruption(tmp_path):
    book = PaperStore(str(tmp_path / "paper.db"))
    with closing(book.connect()) as db, db:
        # Native validator intentionally queries lifecycle_id without a
        # family clause. Include another family under the target ID.
        db.executemany("INSERT INTO paper_family_lifecycle VALUES(?, 'FCI', 'FIXTURE', 'ARS',"
                       " 'PENDING', ?, '0', '{}')",
                       ((str(i), AT) for i in range(3000)))
        db.executemany("INSERT INTO paper_family_lifecycle_events VALUES(?,?,'FCI',NULL,"
                       " 'PENDING','0',?,'{}')",
                       ((str(i), str(i), AT) for i in range(3000)))
        db.execute("INSERT INTO paper_family_lifecycle_events VALUES('wrong-family','100',"
                   " 'FUTUROS','PENDING','CLOSED','0',?,'{}')", (AT,))
        sql = "SELECT * FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid"
        indexed_rows, indexed_steps = vm_steps(db, sql, ("100",))
        assert [row[2] for row in indexed_rows] == ["FCI", "FUTUROS"]
        db.execute("DROP INDEX idx_paper_family_events_lifecycle")
        old_rows, old_steps = vm_steps(db, sql, ("100",))
        assert old_rows == indexed_rows
        assert indexed_steps < old_steps / 10


def test_controller_clock_and_exit_queries_do_not_scan_closed_other_currency(tmp_path):
    book = PaperStore(str(tmp_path / "paper.db"))
    with closing(book.connect()) as db, db:
        db.executemany("""INSERT INTO paper_positions
          (paper_id,source,strategy_version,symbol,asset_class,settlement,status,
           quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
           features_json,currency,market)
          VALUES(?,'PRODUCTION_PAPER','fixture',?,'ACCIONES','CI',?,'1','1000','0',
                 '980','1040',?,?,?,?,'BYMA')""",
            ((str(i), str(i), "CLOSED" if i else "UNVERIFIED", AT,
              AT if i else None, '{"fixture":"' + "x" * 512 + '"}',
              "USD" if i else "ARS") for i in range(3000)))
        clocks = "SELECT opened_at,closed_at FROM paper_positions WHERE currency=?"
        exits = ("SELECT * FROM paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN') "
                 "ORDER BY opened_at,paper_id")
        indexed_clock, clock_steps = vm_steps(db, clocks, ("ARS",))
        indexed_scope, scope_steps = vm_steps(db, exits)
        assert len(indexed_scope) == len(indexed_clock) == 1
        assert indexed_scope[0][0] == "0"
        db.execute("DROP INDEX idx_paper_position_risk_currency_clock")
        db.execute("DROP INDEX idx_exit_position_scope")
        old_clock, old_clock_steps = vm_steps(db, clocks, ("ARS",))
        old_scope, old_scope_steps = vm_steps(db, exits)
        assert indexed_clock == old_clock and indexed_scope == old_scope
        assert clock_steps < old_clock_steps / 10
        assert scope_steps < old_scope_steps / 10


def test_native_fci_financial_receipt_and_malformed_family_unchanged(tmp_path):
    book = FundFixtureBook(tmp_path / "fund.db")
    try:
        seed(book, "PRCPPEB", "10.07", "9.93")
        key = book.db.execute("SELECT lifecycle_id FROM paper_family_lifecycle").fetchone()[0]
        indexed = fund_risk_snapshot(book, "ARS", PAID, connection=book.db)
        native = validate_native_lifecycle(book.db, key, PAID)
        book.db.execute("SAVEPOINT pre_index")
        for name in NEW_INDEXES:
            book.db.execute("DROP INDEX " + name)
        assert fund_risk_snapshot(book, "ARS", PAID, connection=book.db) == indexed
        assert validate_native_lifecycle(book.db, key, PAID) == native
        book.db.execute("ROLLBACK TO pre_index")
        book.db.execute("RELEASE pre_index")
        # Deliberately malformed event family must be detected with either
        # schema, not removed from the validator's input by the new index.
        book.db.execute("UPDATE paper_family_lifecycle_events SET family='FUTUROS' "
                        "WHERE lifecycle_id=? AND to_state='REDEEMED'", (key,))
        with pytest.raises(ValueError, match="FCI_NATIVE_EVENT_INVALID"):
            validate_native_lifecycle(book.db, key, PAID)
        book.db.execute("DROP INDEX idx_paper_family_events_lifecycle")
        with pytest.raises(ValueError, match="FCI_NATIVE_EVENT_INVALID"):
            validate_native_lifecycle(book.db, key, PAID)
    finally:
        book.db.close()


def test_exits_include_invalid_status_and_admin_receipt_after_indexing(tmp_path):
    book = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(book, daily_loss_pct="1")
    seed_closed(book, key="closed")
    seed_closed(book, key="unknown")
    seed_closed(book, key="admin")
    with closing(book.connect()) as db, db:
        db.execute("UPDATE paper_positions SET status='UNVERIFIED' WHERE paper_id='unknown'")
        db.execute("UPDATE paper_positions SET status='CANCELLED_ADMIN' WHERE paper_id='admin'")
    exits = book.exit_positions()
    risk = broker.daily_risk.evaluate(AT)
    assert not exits[0]
    assert {position["paper_id"] for position, _ in exits[1]} == {"unknown", "admin"}
    assert risk["ARS"]["state"] == "INVALID_LEDGER"
    with closing(book.connect()) as db, db:
        for name in NEW_INDEXES:
            db.execute("DROP INDEX " + name)
    assert book.exit_positions() == exits
    assert broker.daily_risk.evaluate(AT) == risk


def test_busy_snapshot_avoids_one_known_duplicate_but_rechecks_real_loss(tmp_path, monkeypatch):
    book = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(book, initial_cash="10000", daily_loss_pct="1")
    risk = broker.daily_risk
    risk.evaluate("2026-08-28T11:00:00-03:00")
    original = broker._positions_at
    phases = []

    def contend(at, db):
        ro = db.execute("PRAGMA query_only").fetchone()[0]
        phases.append(ro)
        rows = original(at, db)
        if len(phases) == 1:
            # Unrelated committed writer invalidates SQLite snapshot upgrade.
            with closing(book.connect()) as other, other:
                other.execute("UPDATE observer_state SET detail='contender' WHERE id=1")
        return rows

    monkeypatch.setattr(broker, "_positions_at", contend)
    assert risk.evaluate(AT, periodic=True)["ARS"]["state"] == "READY"
    assert phases == [1, 0]
    # Newly realized loss is NOT hidden by the hint; all ledger and latch
    # controls on the next locked round remain authoritative.
    seed_closed(book, net="-120")
    phases.clear()
    next_at = (datetime.fromisoformat(AT) + timedelta(seconds=5)).isoformat()
    assert risk._periodic_locked_next
    # Stop injecting the unrelated contender: now the optimistic path can
    # be tried again after one locked round.
    monkeypatch.setattr(broker, "_positions_at",
        lambda at, db: (phases.append(db.execute("PRAGMA query_only").fetchone()[0]),
                        original(at, db))[1])
    assert risk.evaluate(next_at, periodic=True)["ARS"]["state"] == "LATCHED"
    assert phases and set(phases) == {0}
    phases.clear()
    assert risk.evaluate((datetime.fromisoformat(next_at) + timedelta(seconds=5)).isoformat(),
                         periodic=True)["ARS"]["state"] == "LATCHED"
    assert phases == [1]
    with closing(book.connect()) as db:
        assert db.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_DAILY_LOSS'").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_controller_skips_only_repeated_future_entry_scope_not_exits(monkeypatch, capsys):
    import bv_paper_runtime as runtime
    import rc6_futures_visor as visor

    counter = dict(entry_scope=0, round=0, future_exits=0, spot_exits=0, adds=0, entries=0)

    class Feed:
        def __init__(self, **_): pass
        def serve(self, _): pass  # no transport
        def invalidate(self, _): pass
        def observation(self, _):
            if counter["round"] == 0:
                return "READY", {}
            q = SimpleNamespace(a3_book_evidence={"session": "fixture", "sequence": 7})
            return "READY", {"DLR/FIXTURE": q}

    def inc(name):
        counter[name] += 1

    def entry_scope():
        inc("entry_scope")
        return []

    class Supervisor:
        def __init__(self, *_a, **_kw): pass
        def tick(self): inc("spot_exits")
        def heartbeat(self, *_args, **_kw): pass

    class Stop:
        def is_set(self): return counter["round"] >= 3
        def wait(self, _): inc("round")

    broker = SimpleNamespace(session_policy=None, quote_max_age_seconds=120, trade_max_age_seconds=900,
                             supervise_futures=lambda _: inc("future_exits"),
                             mark_equity=lambda *_a, **_kw: None, on_quote=lambda _: inc("entries"))
    store = SimpleNamespace(active_future_positions=entry_scope, add_quote=lambda _: inc("adds"))
    children = SimpleNamespace(gateway_role="iol_gateway", poll=lambda: None, close=lambda: None)
    monkeypatch.setattr(runtime, "broker_from_environment", lambda *_a, **_kw: broker)
    monkeypatch.setattr(runtime, "PositionExitSupervisor", Supervisor)
    monkeypatch.setattr(runtime, "_best_effort_runtime_event", lambda *_: True)
    monkeypatch.setattr(runtime, "publish_child_health", lambda *_, **_kw: None)
    monkeypatch.setattr(visor, "VisorFuturesFeed", Feed)
    runtime.run_clock(store, children, Stop(), clock_fn=lambda: AT, interval=0)
    assert counter == dict(entry_scope=1, round=3, future_exits=3, spot_exits=3, adds=1, entries=1)
    receipts = [json.loads(line) for line in capsys.readouterr().err.splitlines()
                if line.startswith('{"event":"PAPER_CONTROLLER_STAGE_TIMING_V1"')]
    assert len(receipts) == 1
    assert set(receipts[0]["controller"]) >= {"spot_supervisor", "future_feed", "future_supervisor"}
    assert "DLR/FIXTURE" not in json.dumps(receipts)

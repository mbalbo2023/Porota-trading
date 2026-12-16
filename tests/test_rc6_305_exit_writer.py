"""EXIT writer telemetry against a real WAL and the in-process IOL replay."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
import json
import sqlite3
from threading import Event
from time import sleep
from types import SimpleNamespace

import pytest

import bv_paper_runtime as runtime
from be_paper_engine import PaperStore
from bq_exit_policy import PaperSessionPolicy
from rc6_iol_market_gateway import EXIT_POLL_SECONDS, IOLGatewayMarketReader
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests.test_rc6_native_fixed_income_paper_model import contract


@pytest.fixture
def market(tmp_path, tmp_path_factory, monkeypatch):
    monkeypatch.delenv("POROTA_IOL_OFFHOST_IPC", raising=False)
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    store = PaperStore(str(tmp_path / "exit.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    specs = (contract("AO27", "BONOS"), contract("AO28", "BONOS"),
             contract("YM34O", "OBLIGACIONES"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, specs[0].key, rate=120) as replay:
        server, client, http, tick = replay
        server.refresh_scope(server.allowed, opened=[spec.key for spec in specs])
        register(client, "exit_reader")
        tick(5)
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        with closing(store.connect()) as db, db:
            for spec in specs:
                db.execute("""INSERT INTO paper_positions
                    (paper_id,source,strategy_version,symbol,asset_class,market,currency,settlement,status,
                     quantity,entry_price,entry_cost,stop_price,target_price,opened_at,features_json)
                    VALUES(?,'PRODUCTION_PAPER','fixture',?,?,?,?,?,'OPEN','1','100','1','99','101',?,'{}')""",
                    ("PAPER-" + spec.symbol, *spec.key, http.now.isoformat()))
        yield store, reader, specs, http, client


@pytest.fixture
def book(market):
    store, reader, specs, _, _ = market
    observed = reader.observe(specs[0].key, contract=specs[0], priority="EXIT_CRITICAL", exit_only=True)

    def persist():
        return store.add_quote(observed.quote, iol_exit_observation=("PAPER-AO27", observed))

    return store, persist


def counts(db):
    return (db.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM paper_events WHERE event_type='IOL_EXIT_BOOK_PERSISTED'").fetchone()[0])


@pytest.mark.parametrize("change", [
    "status='CLOSED',closed_at=opened_at", "closed_at=opened_at", "status='CANCELLED_ADMIN'",
    "source='SHADOW'", "symbol='AO28'", "asset_class='LETRAS'", "market='A3'",
    "currency='USD'", "settlement='INMEDIATA'", "opened_at='2099-01-01T00:00:00+00:00'",
    "paper_id='NEW-AO27'",
])
def test_late_book_cannot_claim_a_closed_or_replaced_lot(book, change):
    store, persist = book
    with closing(store.connect()) as db, db:
        db.execute("UPDATE paper_positions SET " + change + " WHERE paper_id='PAPER-AO27'")
    assert persist() is False
    with closing(store.connect()) as db:
        assert counts(db) == (0, 0)
        assert db.execute("""SELECT count(*) FROM paper_events WHERE paper_id='PAPER-AO27'
            AND event_type='IOL_EXIT_BOOK_SCOPE_CHANGED'""").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_seller_commits_while_the_reader_is_waiting_for_the_writer(book, monkeypatch):
    store, persist = book
    connect = store.connect
    waiting = Event()
    with closing(connect()) as seller:
        seller.execute("BEGIN IMMEDIATE")
        seller.execute("""UPDATE paper_positions SET status='CLOSED',closed_at=opened_at
            WHERE paper_id='PAPER-AO27'""")

        def traced():
            conn = connect()
            conn.set_trace_callback(lambda sql: waiting.set() if sql == 'PRAGMA busy_timeout=20000' else None)
            return conn

        monkeypatch.setattr(store, "connect", traced)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(persist)
            try:
                assert waiting.wait(5)
            finally:
                seller.commit()
            assert future.result(timeout=5) is False
        assert counts(seller) == (0, 0)
        assert seller.execute("SELECT status FROM paper_positions WHERE paper_id='PAPER-AO27'").fetchone()[0] == 'CLOSED'


def test_exit_round_excludes_a_book_observed_after_the_sale(market, monkeypatch):
    store, reader, specs, http, _ = market
    spec = specs[0]
    p = dict(paper_id="PAPER-AO27",symbol=spec.symbol,asset_class=spec.family,market=spec.market,
             currency=spec.currency,settlement=spec.settlement,
             features_json=json.dumps({"financial_contract": asdict(spec)}, default=str))
    observe = reader.observe

    def closes(*args, **kwargs):
        result = observe(*args, **kwargs)
        with closing(store.connect()) as db, db:
            db.execute("UPDATE paper_positions SET status='CLOSED',closed_at=? WHERE paper_id=?",
                       (http.now.isoformat(), p["paper_id"]))
        return result

    monkeypatch.setattr(reader, "observe", closes)
    verified, expiries = set(), []
    failures = runtime.collect_exit_books(reader, store, PaperSessionPolicy(), http.now.isoformat(),
        portfolio=([p],[]), verified=verified, book_expiries=expiries)
    assert failures == 1 and not verified and not expiries
    with closing(store.connect()) as db:
        assert counts(db) == (0, 0)


def check_timing(proof, busy):
    assert set(proof["store_us"]) == {"connect", "serialize", "insert"}
    assert proof["writer_busy"] is busy
    phases = proof["writer_us"]
    assert set(phases) == {"acquire", "execute"}
    assert all(type(us) is int and us >= 0 for us in phases.values())
    # Truncating both monotonic intervals independently can lose one microsecond.
    assert proof["store_us"]["insert"] - sum(phases.values()) in (0, 1)


def test_real_wal_contender_waits_only_before_the_single_snapshot(book, monkeypatch):
    store, persist = book
    connect = store.connect
    c = connect()
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 20000
    held, retrying = Event(), Event()
    statements = []

    def trace(sql):
        statements.append(sql)
        if sql == "PRAGMA busy_timeout=20000" or sql.startswith("INSERT INTO market_snapshots"):
            retrying.set()

    def competing_writer():
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE observer_state SET mode=mode WHERE id=1")
            held.set()
            assert retrying.wait(5)
            assert counts(db) == (0, 0)
            sleep(.05)
            db.rollback()

    c.set_trace_callback(trace)
    monkeypatch.setattr(store, "connect", lambda: c)
    with ThreadPoolExecutor(max_workers=1) as worker:
        blocker = worker.submit(competing_writer)
        assert held.wait(5)
        try:
            persist()
        finally:
            retrying.set()
            blocker.result(timeout=5)

    assert statements.count("BEGIN IMMEDIATE") == 2
    assert statements.count("PRAGMA busy_timeout=20000") == 1
    assert statements[-1] == "COMMIT"
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        c.execute("SELECT 1")
    with closing(connect()) as db:
        assert counts(db) == (1, 1)
        proof = json.loads(db.execute("""SELECT detail FROM paper_events
            WHERE event_type='IOL_EXIT_BOOK_PERSISTED' AND paper_id='PAPER-AO27'""").fetchone()[0])
        check_timing(proof, True)
        assert proof["writer_us"]["acquire"] >= 40000
        row = db.execute("SELECT id,book_at,observed_at FROM market_snapshots").fetchone()
        assert tuple(row) == (proof["snapshot_id"], proof["book_at"], proof["received_at"])
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_abort_event_rolls_back_snapshot_and_closes_writer(book, monkeypatch):
    store, persist = book
    connect = store.connect
    c = connect()
    c.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON paper_events
        WHEN NEW.event_type='IOL_EXIT_BOOK_PERSISTED'
        BEGIN SELECT RAISE(ABORT, 'forced receipt failure'); END""")
    statements = []
    c.set_trace_callback(statements.append)
    monkeypatch.setattr(store, "connect", lambda: c)
    with pytest.raises(sqlite3.IntegrityError, match="forced receipt failure"):
        persist()
    assert statements.count("BEGIN IMMEDIATE") == 1
    assert statements[-1] == "ROLLBACK"
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        c.execute("SELECT 1")
    with closing(connect()) as db:
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN IMMEDIATE")
        assert counts(db) == (0, 0)
        db.rollback()


def test_snapshot_execution_has_its_own_clock_before_event_and_commit(book, monkeypatch):
    store, persist = book
    connect = store.connect
    c = connect()
    now = [0]

    def trace(sql):
        if sql == "BEGIN IMMEDIATE":
            now[0] = 100_000
        elif sql.startswith("INSERT INTO market_snapshots"):
            now[0] = 300_000
        elif sql.startswith("INSERT INTO paper_events"):
            now[0] = 5_000_000
        elif sql == "COMMIT":
            now[0] = 10_000_000

    c.set_trace_callback(trace)
    monkeypatch.setattr(store, "connect", lambda: c)
    monkeypatch.setattr("be_paper_engine.monotonic_ns", lambda: now[0])
    persist()
    assert now[0] == 10_000_000
    with closing(connect()) as db:
        proof = json.loads(db.execute("""SELECT detail FROM paper_events
            WHERE event_type='IOL_EXIT_BOOK_PERSISTED'""").fetchone()[0])
        check_timing(proof, False)
        assert proof["writer_us"] == {"acquire": 100, "execute": 200}
        assert proof["store_us"]["insert"] == 300


def test_existing_transaction_remains_owned_by_caller(book, monkeypatch):
    store, persist = book
    with closing(store.connect()) as db:
        db.execute("PRAGMA busy_timeout=137")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE caller_pending(id INTEGER)")
        monkeypatch.setattr(store, "connect", lambda: db)
        with pytest.raises(ValueError, match="IOL_EXIT_WRITER_TRANSACTION_ALREADY_OPEN"):
            persist()
        assert db.in_transaction and db.execute("PRAGMA busy_timeout").fetchone()[0] == 137
        assert db.execute("SELECT COUNT(*) FROM caller_pending").fetchone()[0] == 0
        assert counts(db) == (0, 0)
        db.rollback()
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='caller_pending'").fetchone()


def test_readonly_failure_is_not_retried_or_labeled_busy(book):
    store, _ = book
    with closing(store.connect()) as db:
        db.execute("PRAGMA query_only=ON")
        statements = []
        db.set_trace_callback(statements.append)
        with pytest.raises(sqlite3.OperationalError) as error:
            store._acquire_exit_writer(db)
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_READONLY
        assert statements.count("BEGIN IMMEDIATE") == 1
        assert not db.in_transaction and db.execute("PRAGMA busy_timeout").fetchone()[0] == 20000


@pytest.mark.parametrize("timeout", [0, 12])
def test_timeout_restored_before_bounded_failure(book, timeout):
    store, _ = book
    with closing(store.connect()) as db, closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        db.execute(f"PRAGMA busy_timeout={timeout}")
        with pytest.raises(sqlite3.OperationalError) as error:
            store._acquire_exit_writer(db)
        assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert not db.in_transaction and db.execute("PRAGMA busy_timeout").fetchone()[0] == timeout
        blocker.rollback()
        assert store._acquire_exit_writer(db) is False
        assert db.in_transaction and db.execute("PRAGMA busy_timeout").fetchone()[0] == timeout
        db.rollback()


@pytest.mark.parametrize("duration,expected", [(5.0, "READY"), (5.000001, "DEGRADED")])
def test_three_committed_books_keep_strict_cadence_and_wire_reserve(market, monkeypatch, duration, expected):
    store, reader, specs, http, client = market
    positions = [{"paper_id": "PAPER-" + spec.symbol, "symbol": spec.symbol,
                  "asset_class": spec.family, "market": spec.market, "currency": spec.currency,
                  "settlement": spec.settlement,
                  "features_json": json.dumps({"financial_contract": asdict(spec)}, default=str)}
                 for spec in specs]
    monkeypatch.setattr(store, "exit_positions", lambda: (positions, []))
    observe, persist = reader.observe, store.add_quote
    committed = []
    elapsed = [0.0]

    def read(identity, **kwargs):
        http.symbol, http.family = identity[:2]
        return observe(identity, **kwargs)

    def timed_persist(quote, **kwargs):
        persist(quote, **kwargs)
        committed.append(quote.symbol)
        if len(committed) == len(positions):
            elapsed[0] = duration

    # Inject only the traversal clock. The writer still uses monotonic_ns.
    monkeypatch.setattr(reader, "observe", read)
    monkeypatch.setattr(store, "add_quote", timed_persist)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: elapsed[0]))
    assert EXIT_POLL_SECONDS == 5
    state, detail, elapsed_seconds = runtime._collect_iol_exit_round(
        reader, store, PaperSessionPolicy(), http.now.isoformat(), Event(),
        beat=lambda: None, deadline_seconds=EXIT_POLL_SECONDS)
    assert (state, elapsed_seconds) == (expected, duration)
    assert "open_positions=3; verified_books=3" in detail
    assert committed == ["AO27", "AO28", "YM34O"] and http.calls.count("depth") == 3
    plan = client.owner_status()["exit_wire_plan"]
    assert plan["uncached_calls"] == plan["protected_calls"] == 72
    with closing(store.connect()) as db:
        assert counts(db) == (3, 3)
        for row in db.execute("SELECT detail FROM paper_events WHERE event_type='IOL_EXIT_BOOK_PERSISTED'"):
            proof = json.loads(row[0])
            check_timing(proof, False)
            assert [entry["endpoint"] for entry in proof["reads"]] == ["asset", "depth"]
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

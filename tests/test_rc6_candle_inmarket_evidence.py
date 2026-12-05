import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import hashlib
import io
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.rc6_candle_inmarket_evidence import (
    IOL_SAMPLE_SOURCE, atomic_write_json, build_summary, collect_inputs, is_fresh, main,
)


def _scope_store(path):
    with sqlite3.connect(path) as conn:
        conn.executescript("""
          CREATE TABLE candle_worker_state(id INTEGER PRIMARY KEY,cursor INTEGER,heartbeat_at TEXT,state TEXT);
          CREATE TABLE candle_dirty(series_id TEXT,bar_start TEXT,bar_end TEXT);
          CREATE INDEX dirty_end ON candle_dirty(bar_end);
          CREATE TABLE observer_state(id INTEGER PRIMARY KEY,real_orders_sent INTEGER,session_state TEXT);
          CREATE TABLE unrelated_history(id INTEGER PRIMARY KEY,payload TEXT NOT NULL);
          INSERT INTO candle_worker_state VALUES(1,118741,'2026-09-17T14:30:00+00:00','RUNNING');
          INSERT INTO candle_dirty VALUES('x','2026-09-17T14:30:00+00:00','2026-09-17T14:31:00+00:00');
          INSERT INTO observer_state VALUES(1,0,'MARKET_CLOSED');
        """)
        conn.executemany('INSERT INTO unrelated_history(payload) VALUES(?)', [('unrelated'*16,)]*50000)


def _corrupt_root(path, table):
    with sqlite3.connect(path) as conn:
        page=conn.execute('SELECT rootpage FROM sqlite_master WHERE name=?',(table,)).fetchone()[0]
        size=conn.execute('PRAGMA page_size').fetchone()[0]
    with Path(path).open('r+b') as stream:
        stream.seek((page-1)*size+(100 if page==1 else 0))
        stream.write(b'\xff')


@patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "PPI"})
class CandleIntegrityScopeRegressionTests(unittest.TestCase):
    def test_only_owned_table_btrees_are_checked_and_global_scope_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'scope.db';_scope_store(db)
            original=sqlite3.connect;statements=[]
            def traced(*args,**kwargs):
                conn=original(*args,**kwargs);conn.set_trace_callback(statements.append);return conn
            before=hashlib.sha256(db.read_bytes()).hexdigest()
            with patch('scripts.rc6_candle_inmarket_evidence.sqlite3.connect',traced):
                collected=collect_inputs(db_path=str(db),observed_at='2026-09-17T14:30:30+00:00')
            checks=[v.lower().strip() for v in statements if 'quick_check' in v.lower()]
            self.assertEqual(set(checks),{"pragma quick_check('candle_dirty')","pragma quick_check('candle_worker_state')"})
            self.assertEqual(collected['table_quick_checks'],{'candle_dirty':'ok','candle_worker_state':'ok'})
            self.assertEqual(collected['quick_check'],'DELEGATED_TO_RC6_FULL_DB_INTEGRITY')
            result=build_summary(baseline_cursor=118740,observed_at='2026-09-17T14:30:30+00:00',**collected)
            self.assertEqual(result['status'],'GREEN')
            self.assertEqual(result['integrity_scope'],'CANDLE_EVIDENCE_TABLES')
            self.assertEqual(result['schema_version'],3)
            self.assertNotEqual(result['sqlite_quick_check'],'ok')
            self.assertEqual(result['current_cursor'],118741)
            self.assertEqual(result['dirty_open_bars'],1)
            self.assertEqual(result['dirty_due_bars'],0)
            self.assertEqual(before,hashlib.sha256(db.read_bytes()).hexdigest())

    def _assert_owned_btree_corruption_cannot_produce_green(self, table):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'corrupt.db';_scope_store(db);_corrupt_root(db,table)
            try:
                value=collect_inputs(db_path=str(db),observed_at='2026-09-17T14:30:30+00:00')
            except sqlite3.DatabaseError:
                return  # Actual SQLite corruption is an equally safe rejection.
            result=build_summary(baseline_cursor=118740,observed_at='2026-09-17T14:30:30+00:00',**value)
            self.assertEqual(result['status'],'RED')

    def test_real_corruption_of_candle_dirty_cannot_produce_green(self):
        self._assert_owned_btree_corruption_cannot_produce_green('candle_dirty')

    def test_real_corruption_of_candle_worker_state_cannot_produce_green(self):
        self._assert_owned_btree_corruption_cannot_produce_green('candle_worker_state')

    def test_unrelated_corruption_remains_the_full_integrity_owners_failure(self):
        from rc6_full_db_integrity import probe
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'unrelated.db';_scope_store(db);_corrupt_root(db,'unrelated_history')
            value=collect_inputs(db_path=str(db),observed_at='2026-09-17T14:30:30+00:00')
            result=build_summary(baseline_cursor=118740,observed_at='2026-09-17T14:30:30+00:00',**value)
            self.assertEqual(result['status'],'GREEN')
            self.assertEqual(result['sqlite_quick_check'],'DELEGATED_TO_RC6_FULL_DB_INTEGRITY')
            self.assertEqual(probe(str(db))['status'],'RED')

    def _assert_bad_partial_results_cannot_produce_green(self, values):
        result=build_summary(baseline_cursor=1,current_cursor=2,worker_state='RUNNING',
            heartbeat_at='2026-09-17T14:30:00+00:00',quick_check='DELEGATED_TO_RC6_FULL_DB_INTEGRITY',
            dirty_due_bars=0,dirty_open_bars=0,invalid_dirty_timestamp_count=0,
            observed_at='2026-09-17T14:30:30+00:00',table_quick_checks=values)
        self.assertEqual(result['status'],'RED')

    def test_missing_partial_results_cannot_produce_green(self):
        self._assert_bad_partial_results_cannot_produce_green({})

    def test_incomplete_partial_results_cannot_produce_green(self):
        self._assert_bad_partial_results_cannot_produce_green({'candle_dirty':'ok'})

    def test_corrupt_partial_results_cannot_produce_green(self):
        self._assert_bad_partial_results_cannot_produce_green({
            'candle_dirty':'bad page','candle_worker_state':'ok'})

    def test_real_sqlite_progress_budget_aborts_without_source_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'budget.db';_scope_store(db)
            with sqlite3.connect(db) as conn:
                conn.executemany('INSERT INTO candle_dirty VALUES(?,?,?)',[('x','a','2026-09-17T14:31:00+00:00')]*20000)
            before=hashlib.sha256(db.read_bytes()).hexdigest()
            with self.assertRaises(sqlite3.OperationalError):
                collect_inputs(db_path=str(db),observed_at='2026-09-17T14:30:30+00:00',query_budget_seconds=.000001)
            self.assertEqual(before,hashlib.sha256(db.read_bytes()).hexdigest())

    def test_failed_producer_publishes_explicit_partial_scope_without_global_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'failed.db';_scope_store(db);_corrupt_root(db,'candle_dirty')
            output=Path(directory)/'evidence.json'
            argv=['candle-evidence','--db-path',str(db),'--baseline-cursor','118740',
                  '--summary-path',str(output),'--observed-at','2026-09-17T14:30:30+00:00']
            with patch.object(sys,'argv',argv),redirect_stdout(io.StringIO()):
                self.assertEqual(main(),1)
            result=json.loads(output.read_text())
            self.assertEqual(result['status'],'RED')
            self.assertEqual(result['integrity_scope'],'CANDLE_EVIDENCE_TABLES')
            self.assertEqual(result['global_database_integrity_status'],'NOT_ASSERTED_BY_THIS_EVIDENCE')

    def test_journal_collection_failure_omits_private_paths_and_fallback_measurements(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "private-database"
            latest = Path(directory) / "private-latest"
            argv = ["verify", "--sample-source", IOL_SAMPLE_SOURCE, "--db-path", str(db),
                    "--summary-path", str(latest), "--journal-receipt"]
            for reason in ("SQLITE_CANTOPEN", "MISSING_REQUIRED_TABLES"):
                stream = io.StringIO()
                with patch.object(sys, "argv", argv), redirect_stdout(stream):
                    self.assertEqual(main(), 1)
                receipt = json.loads(stream.getvalue())
                self.assertEqual(receipt["status"], "RED")
                self.assertFalse(receipt["checks"]["schema_collected"])
                self.assertEqual(receipt["collection_failure"], reason)
                self.assertNotIn("current_cursor", receipt)
                self.assertNotIn("dirty_due_bars", receipt)
                self.assertNotIn("private", stream.getvalue())
                db.touch()


@patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "PPI"})
class CandleInmarketEvidenceTests(unittest.TestCase):
    def summary(self, **overrides):
        values = dict(
            baseline_cursor=118740, current_cursor=118741, worker_state="RUNNING",
            heartbeat_at="2026-09-17T14:30:01+00:00", quick_check="ok",
            dirty_due_bars=0, dirty_open_bars=1, invalid_dirty_timestamp_count=0,
            observed_at="2026-09-17T14:30:02+00:00",
        )
        values.update(overrides)
        return build_summary(**values)

    def test_green_requires_cursor_running_integrity_and_no_overdue_dirty_bars(self):
        summary = self.summary()
        self.assertEqual(summary["status"], "GREEN")
        self.assertTrue(summary["checks"]["dirty_due_bars_zero"])
        self.assertEqual(summary["dirty_open_bars"], 1)

    def test_overdue_dirty_bar_prevents_green(self):
        summary = self.summary(dirty_due_bars=1)
        self.assertEqual(summary["status"], "RED")
        self.assertFalse(summary["checks"]["dirty_due_bars_zero"])

    def test_freshness_is_not_latched(self):
        summary = self.summary()
        now = datetime.fromisoformat(summary["observed_at"]) + timedelta(seconds=901)
        self.assertFalse(is_fresh(summary, now=now))
        self.assertTrue(is_fresh(summary, now=datetime.fromisoformat(summary["observed_at"])))

    def test_collect_uses_real_candle_dirty_schema_and_excludes_open_bar(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "observer.db"
            c = sqlite3.connect(db)
            c.executescript("""
                CREATE TABLE candle_worker_state(
                  id INTEGER PRIMARY KEY, cursor INTEGER, heartbeat_at TEXT, state TEXT, detail TEXT);
                CREATE TABLE candle_dirty(series_id TEXT, bar_start TEXT, bar_end TEXT);
                INSERT INTO candle_worker_state VALUES(1,118741,'2026-09-17T14:30:00+00:00','RUNNING','ok');
                INSERT INTO candle_dirty VALUES('x','2026-09-17T14:29:00+00:00','2026-09-17T14:30:00+00:00');
                INSERT INTO candle_dirty VALUES('x','2026-09-17T14:30:00+00:00','2026-09-17T14:31:00+00:00');
            """)
            c.commit(); c.close()
            collected = collect_inputs(db_path=str(db), observed_at="2026-09-17T14:30:30+00:00")
            self.assertEqual(collected["dirty_due_bars"], 1)
            self.assertEqual(collected["dirty_open_bars"], 1)

    def test_atomic_file_has_complete_non_secret_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "status.json"
            atomic_write_json(target, self.summary())
            stored = json.loads(target.read_text())
            self.assertEqual(stored["status"], "GREEN")
            self.assertNotIn("token", json.dumps(stored).lower())


def test_cli_without_source_uses_observer_provider_even_when_snapshot_cursor_advanced(tmp_path, monkeypatch):
    path = tmp_path / "observer.db"
    output = tmp_path / "evidence.json"
    _scope_store(path)
    monkeypatch.setattr(sys, "argv", ["verify-candles", "--db-path", str(path), "--baseline-cursor", "118740",
                                      "--summary-path", str(output), "--observed-at", "2026-09-17T14:30:30+00:00"])
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    assert main() == 1
    iol = json.loads(output.read_text())
    assert iol["sample_source"] == IOL_SAMPLE_SOURCE
    assert iol["checks"]["iol_receipts_both_resolutions"] is False
    observed = iol["observed_at"]
    collected = collect_inputs(db_path=str(path), observed_at=observed)
    assert collected["sample_source"] == IOL_SAMPLE_SOURCE
    summary = build_summary(baseline_cursor=118740, observed_at=observed,
                            **{key: value for key, value in collected.items() if key != "sample_source"})
    assert summary["checks"]["iol_receipts_both_resolutions"] is False
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    assert main() == 0
    assert json.loads(output.read_text())["checks"]["cursor_strictly_advanced"] is True


def test_missing_baseline_is_only_valid_for_receipt_based_iol_evidence(tmp_path, monkeypatch):
    path = tmp_path / "observer.db"
    output = tmp_path / "evidence.json"
    _scope_store(path)
    args = ["verify-candles", "--db-path", str(path), "--summary-path", str(output),
            "--observed-at", "2026-09-17T14:30:30+00:00"]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    assert main() == 1
    iol = json.loads(output.read_text())
    assert iol["baseline_cursor"] is None
    assert iol["current_cursor"] == 118741
    assert iol["checks"]["iol_receipts_both_resolutions"] is False
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    with pytest.raises(SystemExit) as missing:
        main()
    assert missing.value.code == 2


@pytest.mark.parametrize("session", [None, "b" * 64], ids=["generation", "generation-and-session"])
def test_iol_candles_accept_archived_day_counter_and_still_bind_price_to_receipt(tmp_path, session):
    from be_paper_engine import PaperStore
    from bl_candle_engine import SampleMaterializer, canonical, fingerprint, record_iol_trade_sample
    from tests.test_rc6_iol_migration_offhost import AT, GGAL, reader

    store = PaperStore(str(tmp_path / "sample.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    market, _ = reader(tmp_path, GGAL)
    observation = market.observe(GGAL)
    trade = {"identity": list(GGAL), "trade_at": observation.current.provider_at,
             "day_nominals": "1800", "gateway_generation": "a" * 64}
    if session is not None:
        trade["stream_session"] = session
    observation = replace(observation, quote=replace(observation.quote, iol_trade_evidence=trade))
    assert record_iol_trade_sample(store, observation, as_of=AT)
    observed = (AT + timedelta(minutes=5)).isoformat()
    assert SampleMaterializer(store).tick(observed)["versions"] == 2

    def evidence():
        inputs = collect_inputs(db_path=store.path, observed_at=observed, sample_source=IOL_SAMPLE_SOURCE)
        return build_summary(baseline_cursor=None, observed_at=observed, **inputs)

    with store.connect() as db:
        receipt = json.loads(db.execute("SELECT body_json FROM historical_raw_archive").fetchone()[0])
        assert receipt["iol_day_counter"]["nominals"] == "1800"
        assert receipt["iol_day_counter"].get("stream_session") == session
    result = evidence()
    assert result["status"] == "GREEN"
    assert result["iol_sampled_progress"] == {
        "identity": list(GGAL), "known_at_by_resolution": {"1m": observed, "5m": observed}}
    with store.connect() as db:
        receipt["iol_day_counter"]["nominals"] = "1801"
        db.execute("UPDATE historical_raw_archive SET body_json=?", (canonical(receipt),))
    assert evidence()["status"] == "RED"
    with store.connect() as db:
        receipt["price"] = "9999"
        db.execute("UPDATE historical_raw_archive SET body_json=?,body_hash=?", (canonical(receipt), fingerprint(receipt)))
        db.execute("UPDATE candle_worker_state SET cursor=5")
    result = evidence()
    assert result["status"] == "RED"
    assert result["checks"]["iol_receipts_both_resolutions"] is False


if __name__ == "__main__":
    unittest.main()

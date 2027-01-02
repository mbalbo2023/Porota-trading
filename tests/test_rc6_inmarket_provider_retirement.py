"""PPI retired for operational candle evidence; archival source identity retained."""
import argparse
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import porota_rootless_jobs as jobs
from scripts import porota_rootless_host as host
from scripts import rc6_candle_inmarket_evidence as candles

CUTOVER = "2026-12-26T03:00:00+00:00"
HISTORICAL = "2026-12-26T02:59:59.999999+00:00"


class DispatcherRetirementTests(unittest.TestCase):
    def _dispatch(self, provider):
        current = {"source_sha": "a" * 40, "image_id": "sha256:" + "b" * 64,
                   "roles": {"observer": "c" * 64}}
        current.update(provider)
        self.calls = []
        def command(*args, **kwargs):
            self.calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, stdout="")
        manager = SimpleNamespace(docker=SimpleNamespace(command_result=command),
                                  check_role=lambda *_: {"State": {"Running": True}})
        with tempfile.TemporaryDirectory() as path:
            identity = SimpleNamespace(state=Path(path))
            (identity.state / "inmarket-baseline-20260917").write_text("42\n")
            with patch.object(jobs, "scheduler_lock", return_value=nullcontext()), \
                 patch.object(jobs, "scheduled_phase_denial", return_value=None), \
                 patch.object(jobs, "verified_host", return_value=(manager, current, {})), \
                 patch.object(jobs, "database_snapshot", return_value={}):
                return jobs.run_job(jobs.INMARKET, root=Path(path), identity=identity)

    def test_missing_unknown_or_retired_provider_cannot_dispatch(self):
        for provider in ({}, {"market_provider": "PPI"}, {"market_provider": None},
                         {"market_provider": ""}, {"market_provider": "iol_rest"},
                         {"market_provider": "UNKNOWN"}):
            with self.subTest(provider=provider):
                with self.assertRaisesRegex(host.Hold, "INMARKET_MARKET_PROVIDER_UNVERIFIED"):
                    self._dispatch(provider)
                self.assertEqual(self.calls, [])

    def test_explicit_iol_dispatch_has_no_legacy_baseline(self):
        with patch.object(jobs, "read_regular", side_effect=AssertionError("unexpected cursor read")):
            result = self._dispatch({"market_provider": "IOL_REST"})
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["real_orders_sent"], 0)
        self.assertEqual(self.calls, [(("container", "exec", "c" * 64, "python",
            "/app/scripts/rc6_candle_inmarket_evidence.py", "--sample-source", candles.IOL_SAMPLE_SOURCE,
            "--summary-path", "/app/data/validation/candle_inmarket_latest.json", "--journal-receipt"),
            {"timeout": 600})])


class EvidenceProviderRetirementTests(unittest.TestCase):
    def _summary(self, observed, source=None):
        return candles.build_summary(
            baseline_cursor=1, current_cursor=2, worker_state="RUNNING", heartbeat_at=observed,
            quick_check="ok", dirty_due_bars=0, dirty_open_bars=0,
            invalid_dirty_timestamp_count=0, observed_at=observed, sample_source=source)

    def _run_cli(self, argv):
        with patch.object(sys, "argv", ["verify"] + argv), redirect_stderr(io.StringIO()), \
                redirect_stdout(io.StringIO()):
            return candles.main()

    def test_missing_provider_fails_before_sqlite_open(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(candles.sqlite3, "connect") as connect:
            for observed in (HISTORICAL, CUTOVER):
                with self.subTest(observed=observed):
                    with self.assertRaisesRegex(ValueError, "CANDLE_EVIDENCE_MARKET_PROVIDER_UNVERIFIED"):
                        candles.collect_inputs(db_path="/not/opened.db", observed_at=observed)
                    with self.assertRaisesRegex(ValueError, "CANDLE_EVIDENCE_MARKET_PROVIDER_UNVERIFIED"):
                        self._summary(observed)
            connect.assert_not_called()

    def test_ppi_at_cutover_and_after_rejected_before_sqlite_open(self):
        for observed in (CUTOVER, "2026-12-26T00:00:00-03:00",
                         "2026-12-26T04:00:00+00:00", "2026-12-28T12:00:00-03:00"):
            for source in (None, candles.PPI_SAMPLE_SOURCE):
                with self.subTest(observed=observed, source=source), \
                        patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "PPI"}, clear=True), \
                        patch.object(candles.sqlite3, "connect") as connect:
                    with self.assertRaisesRegex(ValueError, "CANDLE_EVIDENCE_PPI_SOURCE_RETIRED"):
                        candles.collect_inputs(db_path="/not/opened.db", observed_at=observed, sample_source=source)
                    with self.assertRaisesRegex(ValueError, "CANDLE_EVIDENCE_PPI_SOURCE_RETIRED"):
                        self._summary(observed, source)
                    connect.assert_not_called()

    def test_ppi_historical_summary_retains_cursor_semantics(self):
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "PPI"}, clear=True):
            for source in (None, candles.PPI_SAMPLE_SOURCE):
                with self.subTest(source=source):
                    result = self._summary(HISTORICAL, source)
                    self.assertEqual(result["status"], "GREEN")
                    self.assertTrue(result["checks"]["cursor_strictly_advanced"])
                    self.assertNotIn("iol_sampled_progress", result)

    def test_iol_explicit_or_environment_has_no_cursor_shortcut(self):
        for env, source in (({"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}, None),
                            ({}, candles.IOL_SAMPLE_SOURCE)):
            with self.subTest(env=env, source=source), patch.dict(os.environ, env, clear=True):
                result = self._summary(CUTOVER, source)
                self.assertEqual(result["status"], "RED")
                self.assertFalse(result["checks"]["iol_receipts_both_resolutions"])
                self.assertEqual(result["sample_source"], candles.IOL_SAMPLE_SOURCE)

    def test_cli_missing_or_ppi_current_fails_before_publication(self):
        cases = (({}, []), ({"POROTA_RC6_MARKET_PROVIDER": "PPI"}, []),
                 ({}, ["--sample-source", candles.PPI_SAMPLE_SOURCE, "--observed-at", CUTOVER]),
                 ({"POROTA_RC6_MARKET_PROVIDER": "PPI"}, ["--observed-at", CUTOVER]))
        with tempfile.TemporaryDirectory() as directory:
            latest = Path(directory) / "candle_inmarket_latest.json"
            latest.write_bytes(b"immutable prior evidence\n")
            for env, flags in cases:
                with self.subTest(env=env, flags=flags), patch.dict(os.environ, env, clear=True), \
                        patch.object(candles.sqlite3, "connect") as connect:
                    with self.assertRaises(SystemExit) as stopped:
                        self._run_cli(["--baseline-cursor", "1", "--summary-path", str(latest)] + flags)
                    self.assertEqual(stopped.exception.code, 2)
                    self.assertEqual(latest.read_bytes(), b"immutable prior evidence\n")
                    connect.assert_not_called()

    def test_ppi_replay_cannot_publish_current_summary_or_scheduler_receipt(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            latest = Path(directory) / "candle_inmarket_latest.json"
            archive = Path(directory) / "archive.json"
            latest.write_bytes(b"immutable prior evidence\n")
            for output, flags in ((latest, []), (archive, ["--journal-receipt"])):
                with self.subTest(output=output), patch.object(candles.sqlite3, "connect") as connect:
                    with self.assertRaises(SystemExit) as stopped:
                        self._run_cli(["--baseline-cursor", "1", "--summary-path", str(output),
                            "--sample-source", candles.PPI_SAMPLE_SOURCE, "--observed-at", HISTORICAL] + flags)
                    self.assertEqual(stopped.exception.code, 2)
                    self.assertEqual(latest.read_bytes(), b"immutable prior evidence\n")
                    self.assertFalse(archive.exists())
                    connect.assert_not_called()

    def test_ppi_archival_cli_remains_available_with_explicit_pre_cutover_date(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            db, output = Path(directory) / "archive.db", Path(directory) / "archive.json"
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE candle_worker_state(id INTEGER PRIMARY KEY,cursor INTEGER,heartbeat_at TEXT,state TEXT)")
                conn.execute("CREATE TABLE candle_dirty(series_id TEXT,bar_start TEXT,bar_end TEXT)")
                conn.execute("INSERT INTO candle_worker_state VALUES(1,2,?,'RUNNING')", (HISTORICAL,))
            original = db.read_bytes()
            result = self._run_cli(["--baseline-cursor", "1", "--db-path", str(db),
                                    "--summary-path", str(output), "--sample-source", candles.PPI_SAMPLE_SOURCE,
                                    "--observed-at", HISTORICAL])
            self.assertEqual(result, 0)
            self.assertTrue(json.loads(output.read_text())["checks"]["cursor_strictly_advanced"])
            self.assertEqual(db.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()

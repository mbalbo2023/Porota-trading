from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.rc6_supervision_readonly import history_read_metadata, shadow_failure_metadata


class SupervisionEvidenceTest(unittest.TestCase):
    def test_failed_cold_receipt_keeps_first_failure_and_checks_binding(self):
        snapshot = "a" * 32
        digest = "b" * 64
        queue = {"state": "FAILED", "snapshot_id": snapshot, "manifest_sha256": digest}
        receipt = {**queue, "failed_at": 100030.25,
                   "error_phase": "REPORT_VERIFY", "error_code": "SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED"}
        manifest = {"sealed_at": 100000.0, "deadline_at": 100030.0, "pack_bytes": 512}
        with (patch("scripts.porota_rootless_host.no_alias", side_effect=lambda path: path),
              patch("rc6_shadow_runtime.cold_audit._manifest", return_value=manifest),
              patch("rc6_shadow_runtime.cold_audit.Directory") as directory):
            folder = directory.return_value.__enter__.return_value
            folder.read.side_effect = [queue, receipt, queue, {**receipt, "manifest_sha256": "c" * 64}]
            row = shadow_failure_metadata(Path("/test/paper/observer.db"))
            self.assertEqual(row["error_phase"], "REPORT_VERIFY")
            self.assertEqual(row["deadline_comparison"], "EXPIRED")
            self.assertEqual(row["first_failure_at"], "1970-01-02T03:47:10.250000+00:00")
            mismatch = shadow_failure_metadata(Path("/test/paper/observer.db"))
            self.assertEqual(mismatch["reason"], "SHADOW_FIRST_FAILURE_BINDING")

    def test_historical_receipt_reports_a_local_read_only_sample(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with sqlite3.connect(root / "market_history.db") as connection:
                connection.execute("CREATE TABLE history_local_daily_v1 (session,known_at,body_json)")
                connection.execute("CREATE TABLE local_eod_cursor_v1 (state,as_of)")
                connection.execute("INSERT INTO history_local_daily_v1 VALUES(?,?,?)",
                                   ("2026-11-27", "2026-11-27T20:01:00Z", '{"quality":"SAMPLED"}'))
            with patch("scripts.porota_rootless_host.no_alias", side_effect=lambda path: path):
                row = history_read_metadata(root / "paper_v17" / "observer.db")
            self.assertEqual(row["state"], "OBSERVED")
            self.assertEqual(row["rows"][0]["session"], "2026-11-27")
            self.assertEqual(row["rows"][0]["quality"], "SAMPLED")

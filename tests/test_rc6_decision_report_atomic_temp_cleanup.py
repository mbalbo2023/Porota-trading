"""Failure-path budget for the scheduled decision-evidence writer: no orphan temp."""

import errno
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import rc6_decision_evidence_report as report


class DecisionReportAtomicTempCleanupTests(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.target = report.output_path(self.root)
        self.old = b'{"prior":"verified"}\n'
        self.target.write_bytes(self.old)

    def temps(self):
        return list(self.root.glob(".decision-evidence-*.tmp"))

    def assert_pristine(self):
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(self.temps(), [])

    def test_repeated_replace_failure_preserves_previous_and_does_not_accumulate(self):
        blocked = OSError(errno.ENOSPC, "synthetic disk capacity")
        for _ in range(8):
            with patch.object(report.os, "replace", side_effect=blocked):
                with self.assertRaises(OSError) as caught:
                    report.write({"new": "á" * 16_000}, root=self.root)
                self.assertIs(caught.exception, blocked)
                self.assertEqual(self.target.read_bytes(), self.old)
        self.assert_pristine()

    def test_fsync_failure_preserves_previous_and_removes_private_temp(self):
        blocked = OSError(errno.EIO, "synthetic fsync failure")
        with patch.object(report.os, "fsync", side_effect=blocked):
            with self.assertRaises(OSError) as caught:
                report.write({"new": "contenido"}, root=self.root)
            self.assertIs(caught.exception, blocked)
        self.assert_pristine()

    def test_serialization_failure_does_not_leave_partial_json(self):
        with self.assertRaises(TypeError):
            report.write({"a": "first", "z": object()}, root=self.root)
        self.assert_pristine()

    def test_first_publication_failure_never_creates_final_or_orphan(self):
        self.target.unlink()
        blocked = OSError(errno.ENOSPC, "synthetic first publication capacity")
        with patch.object(report.os, "replace", side_effect=blocked):
            with self.assertRaises(OSError):
                report.write({"new": True}, root=self.root)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.temps(), [])

    def test_success_retains_exact_serialization_and_leaves_no_temp(self):
        payload = {"ñ": [1, True], "a": "contenido"}
        expected = (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")) + "\n").encode()
        self.assertEqual(report.write(payload, root=self.root), self.target)
        self.assertEqual(self.target.read_bytes(), expected)
        self.assertEqual(self.temps(), [])

    def test_cleanup_error_reports_original_failure_without_deleting_other_files(self):
        other = self.root / ".decision-evidence-unrelated.tmp"
        other.write_bytes(b"unrelated ownership")
        blocked = OSError(errno.EIO, "synthetic primary failure")
        unlink_failure = PermissionError(errno.EACCES, "synthetic cleanup failure")
        # Test that a secondary failure does not replace the primary error.
        with patch.object(report.os, "replace", side_effect=blocked), \
             patch.object(report.Path, "unlink", side_effect=unlink_failure):
            with self.assertRaises(OSError) as caught:
                report.write({"new": True}, root=self.root)
        self.assertIs(caught.exception, blocked)
        self.assertIn("DECISION_EVIDENCE_TEMP_CLEANUP_FAILED", blocked.__notes__)
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(other.read_bytes(), b"unrelated ownership")
        self.assertEqual(len(self.temps()), 2)

    def test_other_temporary_files_are_not_swept(self):
        other = self.root / ".decision-evidence-unrelated.tmp"
        other.write_bytes(b"unrelated ownership")
        with patch.object(report.os, "replace", side_effect=OSError(errno.EIO, "synthetic failure")):
            with self.assertRaises(OSError):
                report.write({"new": True}, root=self.root)
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(self.temps(), [other])
        self.assertEqual(other.read_bytes(), b"unrelated ownership")


if __name__ == "__main__":
    unittest.main()

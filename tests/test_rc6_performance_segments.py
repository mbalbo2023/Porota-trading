"""Static historical segments and fail-closed manifest/reader regressions."""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rc6_performance.common import canonical
from rc6_performance.report import evidence_report
from rc6_performance.segments import evidence_paths, manifest_path
from tests.performance_archive_fixture import AT, make_archive, insert_event


class EvidenceSegmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.evidence = make_archive(self.root / "evidence.db")

    def make_two_segments(self):
        successor = make_archive(Path(str(self.evidence) + ".segment.000001.sqlite"))
        manifest_path(self.evidence).write_text(json.dumps({
            "schema": "rc6.performance-segments.v1", "segments": [self.evidence.name, successor.name],
            "active": successor.name}))
        return successor

    def test_late_old_shard_probe_and_committed_wal_remain_visible(self):
        successor = self.make_two_segments()
        with closing(sqlite3.connect(self.evidence)) as old:
            old.execute("PRAGMA wal_autocheckpoint=0")
            insert_event(old, "old-wal-key", "market_snapshots", -77, {"value": "committed_in_WAL"})
            old.execute("INSERT INTO exit_probes VALUES(?,?,?,?)", ("paper-late", "CONDITION", AT, canonical({"from": "OLD"})))
            old.commit()
            with closing(sqlite3.connect(successor)) as new, new:
                insert_event(new, "new-key", "market_snapshots", -76, {"value": "new"})
                new.execute("INSERT INTO exit_probes VALUES(?,?,?,?)",
                            ("paper-late", "CONDITION", "2026-11-02T16:26:00-03:00", canonical({"from":"NEW"})))
            before = self.evidence.read_bytes()
            before_wal = Path(str(self.evidence) + "-wal").read_bytes()
            with patch("rc6_performance.report.exit_latencies", return_value={}) as metrics:
                report = evidence_report(self.evidence)
            assert self.evidence.read_bytes() == before
            assert Path(str(self.evidence) + "-wal").read_bytes() == before_wal
        assert report["selection"]["captured_events"] == 2
        assert report["selection"]["evidence_segments"] == 2
        assert report["selection"]["cross_segment_probe_duplicates"] == 1
        visible = [probe for probe in metrics.call_args.args[0] if probe["paper_id"] == "paper-late"]
        assert len(visible) == 1
        assert json.loads(visible[0]["detail_json"])["from"] == "OLD"

    def test_cross_segment_duplicate_capture_key_fails_closed(self):
        successor = self.make_two_segments()
        for shard in (self.evidence, successor):
            with closing(sqlite3.connect(shard)) as db, db:
                insert_event(db, "duplicate-key", "market_snapshots", 1, {"_rowid": 1})
        with self.assertRaisesRegex(ValueError, "DUPLICATE_EVENT_KEY"):
            evidence_report(self.evidence)

    def test_missing_or_ambiguous_manifest_shards_fail_closed(self):
        manifest = manifest_path(self.evidence)
        manifest.write_text(json.dumps({
            "schema": "rc6.performance-segments.v1",
            "segments": [self.evidence.name, "../untrusted.db"],
            "active": "../untrusted.db"
        }))
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_report(self.evidence)
        manifest.write_text("{bad-json")
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)
        manifest.unlink()
        target = self.root / "other.json"
        target.write_text("{}")
        manifest.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "SYMLINK"):
            evidence_paths(self.evidence)


    def test_manifest_switch_during_report_is_rejected(self):
        legitimate = evidence_paths(self.evidence)
        with patch("rc6_performance.report.evidence_paths",
                   side_effect=[legitimate, legitimate + legitimate]):
            with self.assertRaisesRegex(ValueError, "CHANGED_DURING_REPORT"):
                evidence_report(self.evidence)


    def test_missing_manifest_listed_segment_is_never_silently_skipped(self):
        successor = self.evidence.name + ".segment.000001.sqlite"
        manifest_path(self.evidence).write_text(json.dumps({
            "schema": "rc6.performance-segments.v1",
            "segments": [self.evidence.name, successor],
            "active": successor,
        }))
        with self.assertRaisesRegex(ValueError, "MISSING_OR_SYMLINK"):
            evidence_report(self.evidence)


    def test_manifest_size_budget_and_json_depth_fail_closed(self):
        manifest = manifest_path(self.evidence)
        for content in (b" " * 16385, b"[" * 1010 + b"0" + b"]" * 1010, b""):
            with self.subTest(bytes=len(content)):
                manifest.write_bytes(content)
                with self.assertRaisesRegex(ValueError, "MANIFEST"):
                    evidence_paths(self.evidence)
        self.assertTrue(self.evidence.exists())


    def test_manifest_shard_budget_and_name_budget(self):
        names = [self.evidence.name] + [
            self.evidence.name + f".segment.{number:06d}.sqlite" for number in range(127)]
        for name in names[1:]:
            (self.root / name).touch()
        manifest = manifest_path(self.evidence)
        payload = {"schema": "rc6.performance-segments.v1", "segments": names,
                   "active": names[-1]}
        manifest.write_text(json.dumps(payload))
        self.assertEqual(len(evidence_paths(self.evidence)), 128)
        too_many = names + [self.evidence.name + ".segment.000127.sqlite"]
        manifest.write_text(json.dumps({**payload, "segments": too_many,
                                        "active": too_many[-1]}))
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)
        long_name = self.evidence.name + ".segment." + "0" * 130 + ".sqlite"
        manifest.write_text(json.dumps({**payload, "segments": [names[0], long_name],
                                        "active": long_name}))
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)


    def test_manifest_requires_single_regular_inode_and_stable_fd(self):
        manifest = manifest_path(self.evidence)
        payload = {"schema": "rc6.performance-segments.v1",
                   "segments": [self.evidence.name], "active": self.evidence.name}
        manifest.write_text(json.dumps(payload))
        linked = self.root / "manifest-hardlink.json"
        os.link(manifest, linked)
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)
        linked.unlink()
        before = manifest.lstat()
        changed_inode = SimpleNamespace(st_dev=before.st_dev, st_ino=before.st_ino + 1,
                                        st_mode=before.st_mode, st_nlink=before.st_nlink,
                                        st_size=before.st_size, st_mtime_ns=before.st_mtime_ns,
                                        st_ctime_ns=before.st_ctime_ns)
        with patch("rc6_performance.segments.os.fstat", return_value=changed_inode):
            with self.assertRaisesRegex(ValueError, "MANIFEST"):
                evidence_paths(self.evidence)


    def test_manifest_symlink_swap_between_lstat_and_open_is_rejected(self):
        manifest = manifest_path(self.evidence)
        payload = {"schema": "rc6.performance-segments.v1",
                   "segments": [self.evidence.name], "active": self.evidence.name}
        manifest.write_text(json.dumps(payload))
        target = self.root / "alternative-manifest.json"
        target.write_text(json.dumps(payload))
        genuine_open = os.open
        observed = []

        def swap_before_open(path, flags, *args, **kwargs):
            observed.append(flags)
            manifest.unlink()
            manifest.symlink_to(target)
            return genuine_open(path, flags, *args, **kwargs)

        with patch("rc6_performance.segments.os.open", side_effect=swap_before_open):
            with self.assertRaisesRegex(ValueError, "MANIFEST"):
                evidence_paths(self.evidence)
        self.assertTrue(observed)
        self.assertTrue(observed[0] & os.O_NOFOLLOW)


    def test_manifest_inode_swap_after_read_is_rejected(self):
        manifest = manifest_path(self.evidence)
        payload = {"schema": "rc6.performance-segments.v1",
                   "segments": [self.evidence.name], "active": self.evidence.name}
        manifest.write_text(json.dumps(payload))
        replacement = self.root / "replacement-manifest.json"
        replacement.write_text(json.dumps(payload))
        genuine_loads = json.loads

        def replace_then_parse(value):
            os.replace(replacement, manifest)
            return genuine_loads(value)

        with patch("rc6_performance.segments.json.loads", side_effect=replace_then_parse):
            with self.assertRaisesRegex(ValueError, "MANIFEST"):
                evidence_paths(self.evidence)

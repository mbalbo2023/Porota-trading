"""Control-only retired-manifest parser; no historical report or SQLite reader."""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import rc6_retired_performance_manifest as parser
from scripts.rc6_retired_performance_manifest import evidence_paths, manifest_path

ROOT = Path(__file__).resolve().parents[1]


def test_retired_performance_segment_reader_and_duplicate_fixture_are_absent():
    for path in ("rc6_performance/segments.py", "tests/performance_archive_fixture.py"):
        assert not (ROOT / path).exists()
    assert importlib.util.find_spec("rc6_performance.segments") is None
    assert not hasattr(parser, "evidence_bytes")


class EvidenceSegmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.evidence = self.root / "evidence.db"
        self.evidence.touch()

    def make_two_segments(self):
        successor = Path(str(self.evidence) + ".segment.000001.sqlite")
        successor.touch()
        manifest_path(self.evidence).write_text(json.dumps({
            "schema": "rc6.performance-segments.v1", "segments": [self.evidence.name, successor.name],
            "active": successor.name}))
        return successor



    def test_control_parser_returns_ordered_membership_without_reading_shards(self):
        successor = self.make_two_segments()
        original_open = os.open
        opened = []

        def record_open(path, flags, *args, **kwargs):
            opened.append(Path(path))
            return original_open(path, flags, *args, **kwargs)

        with patch("scripts.rc6_retired_performance_manifest.os.open", side_effect=record_open):
            self.assertEqual(evidence_paths(self.evidence), (self.evidence, successor))
        self.assertEqual(opened, [manifest_path(self.evidence)])

    def test_missing_or_ambiguous_manifest_shards_fail_closed(self):
        manifest = manifest_path(self.evidence)
        manifest.write_text(json.dumps({
            "schema": "rc6.performance-segments.v1",
            "segments": [self.evidence.name, "../untrusted.db"],
            "active": "../untrusted.db"
        }))
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)
        manifest.write_text("{bad-json")
        with self.assertRaisesRegex(ValueError, "MANIFEST"):
            evidence_paths(self.evidence)
        manifest.unlink()
        target = self.root / "other.json"
        target.write_text("{}")
        manifest.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "SYMLINK"):
            evidence_paths(self.evidence)




    def test_missing_manifest_listed_segment_is_never_silently_skipped(self):
        successor = self.evidence.name + ".segment.000001.sqlite"
        manifest_path(self.evidence).write_text(json.dumps({
            "schema": "rc6.performance-segments.v1",
            "segments": [self.evidence.name, successor],
            "active": successor,
        }))
        with self.assertRaisesRegex(ValueError, "MISSING_OR_SYMLINK"):
            evidence_paths(self.evidence)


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
        with patch("scripts.rc6_retired_performance_manifest.os.fstat", return_value=changed_inode):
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

        with patch("scripts.rc6_retired_performance_manifest.os.open", side_effect=swap_before_open):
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

        with patch("scripts.rc6_retired_performance_manifest.json.loads", side_effect=replace_then_parse):
            with self.assertRaisesRegex(ValueError, "MANIFEST"):
                evidence_paths(self.evidence)

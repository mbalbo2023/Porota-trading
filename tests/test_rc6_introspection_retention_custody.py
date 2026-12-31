"""The publisher's sanitized daily view is not a byte-equivalent archive."""
import importlib
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch


MODULES = (
    ("ops_publish_introspection_rc6", "porota_introspection_rc6_"),
    ("ops_publish_introspection_hf6", "porota_introspection_hf6_"),
)
NOW = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
DAY = "2026-07-01"


class IntrospectionRetentionCustodyTests(TestCase):
    def test_daily_same_day_other_hour_or_sanitized_view_never_authorizes_raw_delete(self):
        for module, prefix in MODULES:
            publisher = importlib.import_module(module)
            for same_hour in (False, True):
                with self.subTest(module=module, same_hour=same_hour), TemporaryDirectory() as d:
                    root = Path(d)
                    source = root / (prefix + "20260701_101000.json")
                    companion = source.with_suffix(".md")
                    raw = {"timestamp": DAY + "T10:10:00+00:00", "verdict": "GREEN",
                           "private_raw_evidence": {"not_in_public_daily": 17}}
                    source.write_text(json.dumps(raw), encoding="utf-8")
                    companion.write_bytes(b"raw Markdown report not copied to sanitized daily")
                    original = source.read_bytes(), companion.read_bytes()
                    daily = root / "public" / "daily" / (DAY + ".json")
                    daily.parent.mkdir(parents=True)
                    sanitized = publisher.sanitize(raw) if same_hour else {
                        "timestamp": DAY + "T11:00:00+00:00"}
                    daily.write_text(json.dumps({"schema": "porota-introspection-daily-v1",
                        "date": DAY, "snapshots": [sanitized]}), encoding="utf-8")
                    self.assertTrue(publisher._valid_daily_consolidation(daily, DAY))
                    reply = publisher.prune_hourly(root, root / "public", retention_days=90, now=NOW)
                    self.assertEqual(reply["status"], "BLOCKED_EXACT_ARCHIVE_UNVERIFIED")
                    self.assertEqual(reply["deleted_files"], 0)
                    self.assertEqual(reply["deleted_bytes"], 0)
                    self.assertEqual((source.read_bytes(), companion.read_bytes()), original)

    def test_unqualified_hourly_timer_does_not_walk_or_hash_files(self):
        for module, _ in MODULES:
            publisher = importlib.import_module(module)
            with self.subTest(module=module), patch.object(Path, "glob", side_effect=AssertionError("unexpected scan")):
                result = publisher.prune_hourly(Path("unused"), Path("unused"), now=NOW)
                self.assertEqual(result["inventory"], "NOT_REQUESTED")
                self.assertEqual(result["deleted_files"], 0)

    def test_invalid_retention_or_clock_fails_closed(self):
        for module, _ in MODULES:
            publisher = importlib.import_module(module)
            for days, now in ((0, NOW), (-1, NOW), (True, NOW), (1, NOW.replace(tzinfo=None))):
                with self.subTest(module=module, days=days, now=now):
                    with self.assertRaises(ValueError):
                        publisher.prune_hourly(Path("unused"), Path("unused"), days, now)

    def test_original_publication_keeps_view_and_summary_without_raw_extra_data(self):
        for module, prefix in MODULES:
            publisher = importlib.import_module(module)
            with self.subTest(module=module), TemporaryDirectory() as d:
                root = Path(d)
                source = root / (prefix + "20260701_101000.json")
                source.write_text(json.dumps({"timestamp": DAY + "T10:10:00+00:00",
                    "private_raw_evidence": {"sensitive": "not copied"}}), encoding="utf-8")
                published, latest, daily = publisher.publish(root, root / "public")
                self.assertEqual(published, source)
                current = json.loads(latest.read_text())
                self.assertNotIn("private_raw_evidence", current)
                self.assertTrue(publisher._valid_daily_consolidation(daily, DAY))
                self.assertEqual(json.loads(daily.read_text())["snapshots"], [current])
                self.assertTrue(source.exists())

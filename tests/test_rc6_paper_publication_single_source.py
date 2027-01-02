"""One source of PAPER observation publication safety, with no entry authority."""
from datetime import datetime, timedelta, timezone
import gzip
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rc6_dynamic_universe.common import digest
import rc6_paper_selection_contract as publisher
import rc6_paper_selection_reader as reader

AT = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
SHA, TREE, IDENTITY = "b" * 40, "c" * 40, "a" * 64
_MISSING = object()


def _report():
    return {"schema": publisher.REPORT_SCHEMA, "mode": "PRODUCTION_PAPER",
            "status": publisher.READY, "selection_authority": publisher.AUTHORITY,
            "entry_authority": False, "source_identity": IDENTITY,
            "source_database_effect": "READ_ONLY", "factual_execution": "NOT_CALLED",
            "real_routes": "NOT_CALLED", "real_orders_sent": 0, "provider_requests": 0,
            "production_limits_modified": False, "phase": "OPEN", "as_of": AT.isoformat(),
            "session": "2026-12-14"}


class PublicationSingleSource(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / reader.DIRECTORY
        self.root.mkdir()
        release = patch.dict(os.environ, {"POROTA_BUILD_SHA": SHA,
                                         "POROTA_CANDIDATE_TREE_SHA": TREE})
        release.start()
        self.addCleanup(release.stop)

    def _envelope(self, report):
        return publisher.envelope(report, {"status": "RETENTION_UNAVAILABLE"},
                                  source_sha=SHA, source_tree=TREE)

    def _write(self, payload):
        with gzip.open(self.root / reader.FILENAME, "wt", encoding="utf-8") as stream:
            json.dump({"digest": digest(payload), "payload": payload}, stream)

    def _exact_digest_report(self, report):
        payload = self._envelope(_report())
        payload["report"] = report
        payload["sha256"] = digest(report)
        self._write(payload)

    def _read(self, **kwargs):
        return reader.read_paper_operational_selection(
            self.root, as_of=kwargs.pop("as_of", AT),
            expected_source_identity=kwargs.pop("expected_source_identity", IDENTITY), **kwargs)

    def test_single_source_fail_closed_on_canonical_safety_policy(self):
        # A pre-existing, digest-exact artifact must not bypass a stricter canonical
        # publication safety decision. Patch only the canonical predicate, not I/O.
        report = _report()
        self._write(self._envelope(report))
        self.assertEqual(self._read()["state"], reader.STATE)
        with patch.object(publisher, "_safe", return_value=False):
            with self.assertRaisesRegex(ValueError, "^PAPER_SELECTION_PUBLICATION_INVALID$"):
                self._envelope(report)
            result = self._read()
            self.assertEqual(result["state"], "NO_VERIFICADO")
            self.assertEqual(result["reason"], "PAPER_SELECTION_SAFETY_UNVERIFIED")
            self.assertEqual(result["report"], {})

    def test_common_publication_rejections(self):
        invalid = {
            "schema": ["different", None, _MISSING],
            "mode": ["SHADOW", "REAL", None, _MISSING],
            "selection_authority": ["ENTRY", None, _MISSING],
            "entry_authority": [True, 0, None, _MISSING],
            "source_database_effect": ["WRITE", None, _MISSING],
            "factual_execution": ["CALLED", None, _MISSING],
            "real_routes": ["CALLED", None, _MISSING],
            "production_limits_modified": [True, 0, None, _MISSING],
            "real_orders_sent": [1, -1, False, 0.0, "0", None, _MISSING],
            "provider_requests": [1, -1, False, 0.0, "0", None, _MISSING],
        }
        for field, values in invalid.items():
            for index, value in enumerate(values):
                with self.subTest(field=field, index=index):
                    report = _report()
                    if value is _MISSING:
                        del report[field]
                    else:
                        report[field] = value
                    with self.assertRaisesRegex(ValueError, "^PAPER_SELECTION_PUBLICATION_INVALID$"):
                        self._envelope(report)
                    self.assertFalse(reader.report_authority(report))
                    self._exact_digest_report(report)
                    result = self._read()
                    self.assertEqual(result["state"], "NO_VERIFICADO")
                    self.assertEqual(result["report"], {})
                    self.assertEqual(result["reason"], "PAPER_SELECTION_SAFETY_UNVERIFIED")

    def test_reader_identity_and_clock_remain_independently_required(self):
        for identity in ("bad", "F" * 64, 0, None):
            with self.subTest(identity=identity):
                self._exact_digest_report({**_report(), "source_identity": identity})
                result = self._read()
                self.assertEqual(result["reason"], "PAPER_SELECTION_SAFETY_UNVERIFIED")
        self._write(self._envelope(_report()))
        self.assertEqual(self._read(expected_source_identity="d" * 64)["reason"],
                         "PAPER_SELECTION_DATASET_MISMATCH")
        self.assertEqual(self._read(as_of=AT - timedelta(seconds=1))["reason"],
                         "PAPER_SELECTION_FUTURE_CLOCK")
        self.assertEqual(self._read(as_of=AT + timedelta(seconds=121))["reason"],
                         "PAPER_SELECTION_STALE")

    def test_preserved_coordinates_and_observation_only_roundtrip(self):
        self.assertEqual((reader.DIRECTORY, reader.FILENAME, reader.SCHEMA,
                          reader.REPORT_SCHEMA, reader.PUBLISHER, reader.CAPACITY_STATUS,
                          reader._MAX_BYTES),
                         (publisher.DIRECTORY, publisher.FILE, publisher.SCHEMA,
                          publisher.REPORT_SCHEMA, publisher.PUBLISHER, publisher.CAPACITY_READY,
                          publisher.PAYLOAD_LIMIT))
        self.assertEqual(reader._MAX_BYTES, 4 * 1024 ** 2)
        report = _report()
        self._write(self._envelope(report))
        result = self._read()
        self.assertEqual(result["state"], reader.STATE)
        self.assertEqual(result["report"], report)
        self.assertEqual(result["pointer"], {"generation_id": digest(report)})
        self.assertIs(result["report"]["entry_authority"], False)
        self.assertEqual(result["report"]["selection_authority"], "OBSERVATION_PRIORITY_ONLY")
        self.assertEqual(result["report"]["real_orders_sent"], 0)


if __name__ == "__main__":
    unittest.main()

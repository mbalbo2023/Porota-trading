"""Promotion requires the code receipt bound to the reviewed SDK split policy."""
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts.porota_release import _verify_receipts


class ReleaseSdkPartitionTest(TestCase):
    def test_release_rejects_incomplete_or_unbound_sdk_partition_and_keeps_old_evidence(self):
        with TemporaryDirectory() as directory:
            tmp_path = Path(directory)
            release = {"source_sha": "a" * 40, "source_tree": "b" * 40, "image_id": "sha256:" + "c" * 64}
            code = dict(release, schema="porota.code-tests.v1", status="PASS",
                        collected=7, executed=7, failed=0, errors=0, skipped=0)
            functional = dict(release, schema="porota.functional.v1", status="PASS",
                              paper_mode="PRODUCTION_PAPER", real_orders_sent=0,
                              order_routes_blocked=True, sqlite_integrity="ok",
                              http={"/health": 200, "/api/dashboard/truth": 200})
            policy_sha = "d" * 64
            def write(receipt):
                (tmp_path / "code-tests.json").write_text(json.dumps(receipt))
                (tmp_path / "functional.json").write_text(json.dumps(functional))
            write(code)
            _verify_receipts(tmp_path, release)  # historical evidence has no split policy
            with self.assertRaisesRegex(ValueError, "SDK_PARTITION_PROOF_INCOMPLETE"):
                _verify_receipts(tmp_path, release, sdk_policy_sha=policy_sha)
            proof = {"schema": "rc6.ci.sdk-partition.v1", "policy_sha256": policy_sha,
                     "active_collected_executed": 5, "archive_collected_executed": 2,
                     "active_collection_sha256": "e" * 64, "archive_collection_sha256": "f" * 64,
                     "focused_archive_collected_executed": 1, "focused_archive_sha256": "9" * 64,
                     "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                     "active_scope_verified": "SDK_ABSENT",
                     "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY"}
            write(dict(code, sdk_partition=proof))
            _verify_receipts(tmp_path, release, sdk_policy_sha=policy_sha)
            for key, bad in (("policy_sha256", "0" * 64), ("active_scope_verified", "SDK_PRESENT"),
                             ("archive_collected_executed", 1), ("active_collected_executed", True),
                             ("archive_collection_sha256", None), ("focused_archive_collected_executed", 3),
                             ("focused_archive_sha256", None)):
                broken = deepcopy(proof)
                broken[key] = bad
                write(dict(code, sdk_partition=broken))
                with self.assertRaisesRegex(ValueError, "SDK_PARTITION_PROOF_INCOMPLETE"):
                    _verify_receipts(tmp_path, release, sdk_policy_sha=policy_sha)

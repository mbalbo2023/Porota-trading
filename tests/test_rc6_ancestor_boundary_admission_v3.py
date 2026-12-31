"""Offline read-only custody fixtures. Never a physical/runtime authorization."""
import base64
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
import os

from scripts import rc6_ancestor_boundary_admission_v3 as auth
from scripts import rc6_pre_repair_v3_predecessor as spent

# Exact sanitized 757B V2 public proof ZIP (only fixed enums/hash/run IDs;
# no raw REST records, host credentials, paths, DB contents or payload).
ZIP64 = "UEsDBBQACAAIAA4Xn10AAAAAAAAAAAAAAAAlAAAAcmM2LWFuY2VzdG9yLXByZS1yZXBhaXItdjItcHJvb2YuanNvbm2SUW/bIBSF/wvPSWUwGMibl7hqpCqusrRa94KuuZcEybEjbHfqpv33KdnWVmpeDwfud8/hF4Np7I8wRu/2PVsEaAeaMT+lRN3omthh7PZswTa1e6q269v1slzVbMYCxJbQQRpjAD+6iGzBjbDc5FxI8dkwHECogi0YUbCCBw3egM+sQA4hcGV9gbZQWgVAnnsU6ENTGAxCaYUkUalgDUp8H44R9l0/nNnT1F0QlDCaa2OMekdI5CmePhAI1MqgzJXQQRqJOgSLspBSKSsyjtyo4AttQ95QyCSSKoSwuWoEVxkisBmL3TBCe3596KfkyflpGHt8vSS1c+Xj7q7a7NbLclet2IwdpxHG2HcOpvHQpzi+vkV9ghMld+yR2KKb2vasTAO90f7TDq9D9NCeFx3jka40ckr0Evtp+NSJ0Vpn1hTXLG+ZSNIyzxovmyY3GBC8JUtUAKpMGCIQWgllOGaZArTCW1SZhBwVCKND+AhwvZciz21hlf5g/NRMbkPhucw9V5gLC7oAazHLOYhM89wXgF5iQSSsABEIGtBcekHK54C+YTOWCFrXJ6Q0uIG68X+CiVqCga40kOgEMV076Ntz0NW3crlz5WZZfd3VW/ewrdy2eijXW/dQPn6t3PdqW7uHbV3funpz/+yeBJuxwR/oCGzBki9uoPM0jH2anxLN/46bX1qe/6TUz3/ERDcvl1uUXig56kKf/OXrArq+a9+ZhhH2Z6gv9eNmVW6f2UUaz9Jdfb9iv/8AUEsHCM/a25U5AgAA0gMAAFBLAQItAxQACAAIAA4Xn13P2tuVOQIAANIDAAAlAAAAAAAAAAAAIACAgQAAAAByYzYtYW5jZXN0b3ItcHJlLXJlcGFpci12Mi1wcm9vZi5qc29uUEsFBgAAAAABAAEAUwAAAIwCAAAAAA=="
RAW = base64.b64decode(ZIP64, validate=True)
ROOT = Path(__file__).resolve().parents[1]


def run():
    return {
        "id": spent.RUN,
        "workflow_id": spent.WORKFLOW,
        "run_number": 1,
        "run_attempt": 1,
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "failure",
        "name": spent.contract.NAME,
        "path": spent.contract.WORKFLOW,
        "head_sha": spent.SOURCE,
        "head_branch": "main",
        **spent.TIMES,
        "actor": deepcopy(spent.ACTOR),
        "triggering_actor": deepcopy(spent.ACTOR),
        "repository": {"id": spent.REPO, "full_name": "mbalbo2023/Porota-trading"},
        "head_repository": {"id": spent.REPO, "full_name": "mbalbo2023/Porota-trading"},
    }


def records():
    file = (ROOT / auth.OLD_PATH).read_bytes()
    data = {
        "commit": {"sha": spent.SOURCE, "commit": {"tree": {"sha": spent.TREE}}},
        "run_record": run(),
        "attempt": run(),
        "jobs_record": {"total_count": 2, "jobs": deepcopy(spent.EXPECTED_JOBS)},
        "artifacts": {"total_count": 1, "artifacts": [{
            "id": spent.ARTIFACT, "name": f"rc6-ancestor-pre-repair-v2-proof-{spent.RUN}-1",
            "size_in_bytes": spent.SIZE, "expired": False, "digest": "sha256:" + spent.ZIP_SHA,
            "created_at": "2026-12-31T02:56:30Z", "updated_at": "2026-12-31T02:56:30Z",
            "expires_at": "2027-01-07T02:56:29Z",
            "workflow_run": {"id": spent.RUN, "repository_id": spent.REPO, "head_repository_id": spent.REPO,
                             "head_branch": "main", "head_sha": spent.SOURCE},
        }]},
        "workflow_record": {"id": spent.WORKFLOW, "name": spent.contract.NAME,
                            "path": spent.contract.WORKFLOW, "state": "active"},
        "workflow_listing": {"total_count": 1, "workflow_runs": [run()]},
    }
    result = {auth.PREFIX + route: data[key] for key, route in auth.ROUTES.items()}
    result[auth.PREFIX + auth.CONTENT_PATH] = {
        "path": auth.OLD_PATH, "name": auth.OLD_PATH.rsplit("/", 1)[-1],
        "type": "file", "encoding": "base64", "sha": auth.OLD_BLOB_SHA1,
        "size": len(file), "content": base64.encodebytes(file).decode("ascii"),
    }
    return result


class FixtureREST:
    def __init__(self):
        self.data = records()
        self.calls = []
        self.changes = {}
        self.zip_change = None

    def get_json(self, path):
        self.calls.append(path)
        count = self.calls.count(path)
        data = deepcopy(self.data[path])
        mutation = self.changes.get((path, count))
        if mutation:
            mutation(data)
        return data

    def get_zip(self, artifact_id):
        self.calls.append(("zip", artifact_id))
        if artifact_id != spent.ARTIFACT:
            raise AssertionError("not the pinned V2 artifact")
        if self.zip_change and self.calls.count(("zip", artifact_id)) == 2:
            return self.zip_change
        return RAW


class TestExactCustody(unittest.TestCase):
    def test_both_complete_fixed_routes_and_no_authority(self):
        client = FixtureREST()
        got = auth.authenticate_exact_predecessor(client)
        expected = [auth.PREFIX + route for route in auth.ROUTES.values()]
        expected += [auth.PREFIX + auth.CONTENT_PATH, ("zip", spent.ARTIFACT)]
        self.assertEqual(client.calls, expected * 2)
        self.assertEqual(got["state"], "V2_CUSTODY_MATCH_ONLY")
        self.assertEqual(got["rest_origin"], "CALLER_MUST_AUTHENTICATE")
        self.assertEqual(got["physical_runtime"], "NO_VERIFICADO")
        self.assertIsNone(got["real_orders_sent"])
        self.assertFalse(got["rerun_v2_allowed"])
        for k in auth.FALSE_FIELDS:
            self.assertIs(got[k], False)

    def test_listing_endpoint_rejected_no_repo_fallback(self):
        client = FixtureREST()
        path = auth.PREFIX + auth.LISTING_PATH
        del client.data[path]  # models HTTP failure on real client
        with self.assertRaisesRegex(auth.Hold, "REST_UNVERIFIED"):
            auth.authenticate_exact_predecessor(client)
        self.assertNotIn(auth.PREFIX + "/actions/runs?per_page=100", client.calls)
        self.assertNotIn(("zip", spent.ARTIFACT), client.calls)

    def test_listing_partial_or_extra_or_forged_attempt_is_hold(self):
        path = auth.PREFIX + auth.LISTING_PATH
        for edit in (
            lambda row: row.update(total_count=2),
            lambda row: row["workflow_runs"].append(run()),
            lambda row: row.update(total_count=True),
            lambda row: row.update(workflow_runs=[]),
            lambda row: row["workflow_runs"][0].update(run_attempt=2),
            lambda row: row["workflow_runs"][0].update(run_number=2),
            lambda row: row["workflow_runs"][0].update(workflow_id=999),
        ):
            with self.subTest(edit=edit):
                client = FixtureREST()
                edit(client.data[path])
                with self.assertRaisesRegex(auth.Hold, "PREDECESSOR_UNVERIFIED"):
                    auth.authenticate_exact_predecessor(client)

    def test_listing_second_capture_detects_drift_even_with_valid_identity(self):
        client = FixtureREST()
        path = auth.PREFIX + auth.LISTING_PATH
        client.changes[(path, 2)] = lambda row: row["workflow_runs"][0].update(api_field="changed")
        with self.assertRaisesRegex(auth.Hold, "REST_DRIFT"):
            auth.authenticate_exact_predecessor(client)

    def test_second_zip_retrieval_detects_drift(self):
        client = FixtureREST()
        client.zip_change = RAW[:-1] + bytes([RAW[-1] ^ 1])
        with self.assertRaisesRegex(auth.Hold, "PREDECESSOR_UNVERIFIED"):
            auth.authenticate_exact_predecessor(client)
        self.assertEqual(client.calls.count(("zip", spent.ARTIFACT)), 2)

    def test_workflow_exact_source_bound_on_both_captures(self):
        path = auth.PREFIX + auth.CONTENT_PATH
        for edit in (
            lambda row: row.update(sha="1"*40),
            lambda row: row.update(size=1),
            lambda row: row.update(encoding="utf-8"),
            lambda row: row.update(content=base64.b64encode(b"changed").decode("ascii")),
            lambda row: row.update(path="unexpected.yml"),
        ):
            client = FixtureREST()
            client.changes[(path, 2)] = edit
            with self.assertRaisesRegex(auth.Hold, "WORKFLOW_"):
                auth.authenticate_exact_predecessor(client)

    def test_runner_context_requires_protected_main_owner_and_fresh_coordinates(self):
        env = {**auth.ENV, "GITHUB_JOB": "admit", "GITHUB_SHA": "1"*40,
               "GITHUB_WORKFLOW_SHA": "1"*40, "GITHUB_RUN_ID": "52900000000"}
        auth.require_runner_context(env, phase="admit")
        for delta in (
            {"GITHUB_REF_PROTECTED": "false"},
            {"RUNNER_ENVIRONMENT": "self-hosted"},
            {"GITHUB_TRIGGERING_ACTOR": "other"},
            {"GITHUB_RUN_NUMBER": "2"},
            {"GITHUB_RUN_ATTEMPT": "2"},
            {"GITHUB_WORKFLOW_SHA": "2"*40},
            {"GITHUB_RUN_ID": str(spent.RUN)},
            {"GITHUB_RUN_ID": "9"*5000},
            {"GITHUB_RUN_ID": "01"},
            {"GITHUB_JOB": "observe"},
        ):
            with self.assertRaises(auth.Hold):
                auth.require_runner_context(env | delta, phase="admit")
        with self.assertRaisesRegex(auth.Hold, "EARLY_HOST_CREDENTIAL"):
            auth.require_runner_context(env | {"DO_SSH_KEY": "synthetic"}, phase="admit")
        auth.require_runner_context(env | {"GITHUB_JOB": "observe"}, phase="refresh")

    def test_bad_refresh_digest_rejected_before_importing_rest_client(self):
        env = {**auth.ENV, "GITHUB_JOB": "observe", "GITHUB_SHA": "1"*40,
               "GITHUB_WORKFLOW_SHA": "1"*40, "GITHUB_RUN_ID": "52900000000"}
        with patch.dict(os.environ, env, clear=True):
            for digest in (None, "short", "0"*64):
                with self.assertRaisesRegex(auth.Hold, "ADMIT_DIGEST"):
                    auth.authenticate_official_runner(phase="refresh", expected_admit_digest=digest)
            with self.assertRaisesRegex(auth.Hold, "TOKEN_MISSING"):
                auth.authenticate_official_runner(phase="refresh", expected_admit_digest="1"*64)

    def test_independent_refresh_digest_checks_same_full_capture(self):
        import sys
        import types
        env = {**auth.ENV, "GITHUB_JOB": "admit", "GITHUB_SHA": "1"*40,
               "GITHUB_WORKFLOW_SHA": "1"*40, "GITHUB_RUN_ID": "52900000000",
               "GITHUB_TOKEN": "fixture-never-network"}
        module = types.ModuleType("scripts.rc6_r163_trusted_postrun_byte_audit")
        clients = []
        def fake_ctor(token):
            self.assertEqual(token, env["GITHUB_TOKEN"])
            client = FixtureREST()
            clients.append(client)
            return client
        module.GitHubReadOnlyREST = fake_ctor
        with patch.dict(sys.modules, {module.__name__: module}), patch.dict(os.environ, env, clear=True):
            admit, digest = auth.authenticate_official_runner(phase="admit")
            os.environ["GITHUB_JOB"] = "observe"
            refreshed, digest2 = auth.authenticate_official_runner(phase="refresh", expected_admit_digest=digest)
            self.assertEqual((admit,digest),(refreshed,digest2))
            with self.assertRaisesRegex(auth.Hold, "ADMIT_DRIFT"):
                auth.authenticate_official_runner(phase="refresh", expected_admit_digest="1"*64)
        self.assertEqual(len(clients), 3)
        for c in clients:
            self.assertEqual(c.calls.count(auth.PREFIX + auth.LISTING_PATH), 2)


if __name__ == "__main__":
    unittest.main()

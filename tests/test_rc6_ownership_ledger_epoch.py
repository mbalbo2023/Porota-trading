"""Synthetic transport only. Neither test issue nor fixture seal is production authority."""
import copy
from pathlib import Path
import re
import unittest

from scripts import rc6_ownership_ledger_epoch as g

ROOT = Path(__file__).resolve().parents[1]
TS = "2027-01-02T04:00:00Z"
NEXT_TS = "2027-01-02T04:01:00Z"
REPO = {"full_name": "mbalbo2023/Porota-trading", "id": 1338680554}
# Authentic issue coordinates, but all comments, timestamps and seal are fixture-only.
CURRENT_NUMBER, CURRENT_ID = 1502, 7442707285
BRANCH = "fix/maintenance"
BASE = "a" * 40
SCOPE = {"scripts/a.py"}
WORKSTREAM = "MAINTENANCE_OWNER"


def guard():
    source = (ROOT / ".github/workflows/checkpoint-attestation.yml").read_text()
    marker = "          python3 - <<'PY'\n"
    start = source.index(marker, source.index("- name: Require current main PR workstream declaration")) + len(marker)
    end = source.index("\n          PY", start)
    namespace = {"__name__": "epoch_test"}
    exec(compile("\n".join(line.removeprefix("          ")
                 for line in source[start:end].splitlines()), "checkpoint", "exec"), namespace)
    return namespace


def owner_body(stream, scope, *, branch=BRANCH, base=BASE):
    return "\n".join(("Workstream ID: " + stream, "Ownership status: ACTIVE",
                      "Ownership role: WRITE_OWNER", "Work branch: " + branch,
                      "Base SHA: " + base, "Scope paths: " + scope))


def comment(number, cid, body):
    return {"id": cid, "node_id": f"IC_{cid}",
            "issue_url": f"{g.REPO_API}/issues/{number}",
            "html_url": f"{g.REPO_WEB}/issues/{number}#issuecomment-{cid}",
            "created_at": TS, "updated_at": TS, "author_association": "OWNER",
            "user": {"login": g.OWNER, "id": g.OWNER_ID}, "body": body}


def issue(number, identity, body):
    return {"id": identity, "number": number,
            "url": f"{g.REPO_API}/issues/{number}",
            "repository_url": g.REPO_API, "html_url": f"{g.REPO_WEB}/issues/{number}",
            "user": {"login": g.OWNER, "id": g.OWNER_ID}, "author_association": "OWNER",
            "created_at": TS, "updated_at": TS, "state": "open", "body": body}


def event(receipt):
    body = "\n".join(("Workstream ID: " + WORKSTREAM,
                      "Owner declaration URL: " + receipt["html_url"],
                      "Work branch: " + BRANCH, "Base SHA: " + BASE,
                      "Scope paths: " + ", ".join(sorted(SCOPE))))
    return {"pull_request": {"number": 1555, "body": body, "changed_files": 1,
                              "state": "open", "head": {"ref": BRANCH, "sha": "b" * 40,
                                                       "repo": dict(REPO)},
                              "base": {"ref": "main", "sha": BASE, "repo": dict(REPO)}}}


class FixtureTransport:
    def __init__(self):
        self.issues = {g.ROOT_ISSUE: issue(g.ROOT_ISSUE, g.ROOT_ISSUE_ID, "original")}
        self.comments = {g.ROOT_ISSUE: [
            comment(g.ROOT_ISSUE, 10, owner_body("OLD_WORKSTREAM", "scripts/a.py")),
            comment(g.ROOT_ISSUE, 11, owner_body("OLD_RELEASED", "scripts")),
            comment(g.ROOT_ISSUE, 12, "Workstream ID: OLD_RELEASED\nOwnership status: RELEASED"),
            comment(g.ROOT_ISSUE, 13, owner_body("UNRELATED_OWNER", "docs"))]}
        self.requested = []
        self.override = {}
        census = g.epoch_census(self.get, g.ROOT_ISSUE, g.ROOT_ISSUE_ID)
        predecessor = g.ClosedEpoch(g.ROOT_ISSUE, g.ROOT_ISSUE_ID,
                                    len(census.comments), census.sha256)
        self.issues[CURRENT_NUMBER] = issue(CURRENT_NUMBER, CURRENT_ID,
                                            g.successor_body(predecessor))
        self.comments[CURRENT_NUMBER] = [
            comment(CURRENT_NUMBER, 20, "Workstream ID: OLD_WORKSTREAM\nOwnership status: RELEASED"),
            comment(CURRENT_NUMBER, 21, owner_body(WORKSTREAM, "scripts/a.py"))]
        self.policy = {"schema": "rc6.ownership-ledger-epoch.v1",
                       "closed": [{"number": predecessor.number, "issue_id": predecessor.issue_id,
                                   "count": predecessor.count, "sha256": predecessor.sha256}],
                       "active_number": CURRENT_NUMBER, "active_issue_id": CURRENT_ID}
        self.requested.clear()

    def get(self, path, limit):
        self.requested.append((path, limit))
        if path in self.override:
            override = self.override[path]
            return copy.deepcopy(override() if callable(override) else override)
        m = re.fullmatch(r"/issues/(\d+)", path)
        if m:
            num = int(m.group(1))
            return copy.deepcopy(self.issues[num] | {"comments": len(self.comments[num])})
        m = re.fullmatch(r"/issues/(\d+)/comments\?per_page=100&page=(\d+)", path)
        if m:
            num, page = map(int, m.groups())
            return copy.deepcopy(self.comments[num][(page - 1)*100:page*100])
        raise AssertionError(path)


class LedgerEpochTest(unittest.TestCase):
    def authorize(self, f):
        snapshot = g.load_ledger(f.policy, f.get)
        receipt = f.comments[CURRENT_NUMBER][-1]
        snapshot.verify_current_receipt(receipt)
        n = guard()
        n["validate"](event(receipt), receipt, SCOPE)
        n["validate_lease"](event(receipt), receipt, snapshot.comments, SCOPE,
                            active_issue=snapshot.current.number)
        return snapshot

    def test_all_old_decisions_preserved_real_release_then_new_lease(self):
        f = FixtureTransport()
        snap = self.authorize(f)
        self.assertEqual([x["id"] for x in snap.comments], [10, 11, 12, 13, 20, 21])
        self.assertEqual(snap.current.number, CURRENT_NUMBER)
        snap.verify_current_unchanged(f.get)
        # One explicit empty terminal page for both the four-comment and two-comment census.
        for number in (g.ROOT_ISSUE, CURRENT_NUMBER):
            self.assertIn((f"/issues/{number}/comments?per_page=100&page=2", 6*1024*1024),
                          f.requested)

    def test_old_active_owner_cannot_be_omitted_by_rollover(self):
        f = FixtureTransport()
        f.comments[CURRENT_NUMBER].pop(0)
        with self.assertRaisesRegex(ValueError, "OVERLAPPING_ACTIVE"):
            self.authorize(f)

    def test_older_current_lease_cannot_survive_later_release(self):
        f = FixtureTransport()
        old = copy.deepcopy(f.comments[CURRENT_NUMBER][-1])
        f.comments[CURRENT_NUMBER].append(comment(CURRENT_NUMBER, 22,
                                       "Workstream ID: " + WORKSTREAM + "\nOwnership status: RELEASED"))
        snap = g.load_ledger(f.policy, f.get)
        snap.verify_current_receipt(old)
        with self.assertRaisesRegex(ValueError, "LATER_DECISION"):
            guard()["validate_lease"](event(old), old, snap.comments, SCOPE,
                                      active_issue=CURRENT_NUMBER)

    def test_old_receipt_and_other_issue_and_changed_get_list_rejected(self):
        f = FixtureTransport()
        snap = g.load_ledger(f.policy, f.get)
        with self.assertRaisesRegex(ValueError, "COMMENT_LOCATION"):
            snap.verify_current_receipt(f.comments[g.ROOT_ISSUE][0])
        actual = copy.deepcopy(f.comments[CURRENT_NUMBER][-1])
        actual["body"] += "\nchanged"
        with self.assertRaisesRegex(ValueError, "CURRENT_RECEIPT"):
            snap.verify_current_receipt(actual)

    def test_mutation_or_removal_of_old_comment_fails_frozen_census(self):
        for defect in ("body", "timestamp", "removed"):
            f = FixtureTransport()
            if defect == "body":
                f.comments[g.ROOT_ISSUE][0]["body"] += "\nchange"
            elif defect == "timestamp":
                f.comments[g.ROOT_ISSUE][0]["updated_at"] = NEXT_TS
            else:
                f.comments[g.ROOT_ISSUE].pop(0)
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, "FROZEN_EPOCH_DRIFT"):
                g.load_ledger(f.policy, f.get)

    def test_missing_reordered_duplicate_or_cross_epoch_replay(self):
        for defect in ("missing", "duplicate", "reordered", "replay"):
            f = FixtureTransport()
            if defect == "missing":
                f.override[f"/issues/{CURRENT_NUMBER}/comments?per_page=100&page=1"] = []
                reason = "PAGINATION_DRIFT"
            elif defect == "duplicate":
                f.comments[CURRENT_NUMBER].append(copy.deepcopy(f.comments[CURRENT_NUMBER][-1]))
                reason = "COMMENT_ORDER_OR_DUPLICATE"
            elif defect == "reordered":
                f.comments[CURRENT_NUMBER].reverse()
                reason = "COMMENT_ORDER_OR_DUPLICATE"
            else:
                f.comments[CURRENT_NUMBER][0] = comment(CURRENT_NUMBER, 13, "forged cross-epoch id")
                reason = "CROSS_EPOCH_REPLAY"
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, reason):
                g.load_ledger(f.policy, f.get)

    def test_rolling_page_boundary_and_complete_terminal(self):
        f = FixtureTransport()
        f.comments[CURRENT_NUMBER] = [comment(CURRENT_NUMBER, 20+i, "note") for i in range(101)]
        snap = g.load_ledger(f.policy, f.get)
        self.assertEqual(len(snap.current.comments), 101)
        terminal = f"/issues/{CURRENT_NUMBER}/comments?per_page=100&page=3"
        self.assertIn((terminal, 6*1024*1024), f.requested)
        f.override[terminal] = [comment(CURRENT_NUMBER, 999, "unreported")]
        with self.assertRaisesRegex(ValueError, "PAGINATION_DRIFT"):
            g.load_ledger(f.policy, f.get)

    def test_wrong_issue_owner_ancestry_identifiers_inactive(self):
        for defect in ("creator", "repo", "id", "body", "closed", "owner_id"):
            f = FixtureTransport()
            target = f.issues[CURRENT_NUMBER]
            if defect == "creator":
                target["user"]["login"] = "wrong"
            elif defect == "repo":
                target["repository_url"] += "/wrong"
            elif defect == "id":
                target["id"] += 1
            elif defect == "body":
                target["body"] += "\nunreviewed"
            elif defect == "closed":
                target["state"] = "closed"
            else:
                f.comments[CURRENT_NUMBER][-1]["user"]["id"] += 1
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, "MAIN_PR_LEDGER"):
                g.load_ledger(f.policy, f.get)

    def test_current_epoch_changed_after_authorization_is_rejected(self):
        f = FixtureTransport()
        snap = self.authorize(f)
        # Edit same ID, same count: issue metadata may not change on a comment edit.
        f.comments[CURRENT_NUMBER][-1]["body"] += "\nmodified"
        with self.assertRaisesRegex(ValueError, "CURRENT_EPOCH_DRIFT"):
            snap.verify_current_unchanged(f.get)

    def test_typed_configuration_rejects_missing_seal_or_root(self):
        f = FixtureTransport()
        for defect in ("no_seal", "wrong_root", "same_epoch", "wrong_hash", "bool_issue", "extra"):
            policy = copy.deepcopy(f.policy)
            if defect == "no_seal":
                policy["closed"] = []
            elif defect == "wrong_root":
                policy["closed"][0]["number"] += 1
            elif defect == "same_epoch":
                policy["active_number"] = g.ROOT_ISSUE
            elif defect == "wrong_hash":
                policy["closed"][0]["sha256"] = "PENDING"
            elif defect == "bool_issue":
                policy["active_issue_id"] = True
            else:
                policy["unknown"] = "permission"
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, "MAIN_PR_LEDGER"):
                g.LedgerPolicy.parse(policy)

    def test_second_rollover_preserves_first_successor_decisions(self):
        f = FixtureTransport()
        predecessor = g.ClosedEpoch(**f.policy["closed"][0])
        census = g.epoch_census(f.get, CURRENT_NUMBER, CURRENT_ID, predecessor)
        next_seal = g.ClosedEpoch(CURRENT_NUMBER, CURRENT_ID, len(census.comments), census.sha256)
        # Deliberately synthetic future issue, test only. Production never assumes this ID.
        future_num, future_id = 1600, 8000000000
        f.issues[future_num] = issue(future_num, future_id, g.successor_body(next_seal))
        f.comments[future_num] = [comment(future_num, 40, owner_body("NEW_OWNER", "scripts/a.py"))]
        f.policy["closed"].append({"number": CURRENT_NUMBER, "issue_id": CURRENT_ID,
                                   "count": next_seal.count, "sha256": next_seal.sha256})
        f.policy["active_number"], f.policy["active_issue_id"] = future_num, future_id
        snap = g.load_ledger(f.policy, f.get)
        self.assertEqual([row["id"] for row in snap.comments], [10,11,12,13,20,21,40])
        self.assertEqual(snap.current.number, future_num)

    def test_issue_metadata_moves_during_bounded_census(self):
        f = FixtureTransport()
        count = 0

        def unstable():
            nonlocal count
            count += 1
            value = copy.deepcopy(f.issues[CURRENT_NUMBER])
            value["comments"] = len(f.comments[CURRENT_NUMBER])
            value["updated_at"] = TS if count == 1 else NEXT_TS
            return value

        f.override[f"/issues/{CURRENT_NUMBER}"] = unstable
        with self.assertRaisesRegex(ValueError, "ISSUE_SNAPSHOT_DRIFT"):
            g.load_ledger(f.policy, f.get)

    def test_injected_main_flow_uses_only_pinned_epoch_and_rechecks(self):
        import contextlib
        import io
        import json
        import os
        import sys
        import tempfile
        from unittest.mock import patch

        f = FixtureTransport()
        receipt = f.comments[CURRENT_NUMBER][-1]
        e = event(receipt)
        n = guard()
        n["OWNERSHIP_EPOCH_POLICY"] = f.policy

        def mocked_get(url, token, bound):
            self.assertEqual(token, "synthetic-fixture")
            self.assertTrue(url.startswith(g.REPO_API))
            path = url.removeprefix(g.REPO_API)
            if path == "/issues/comments/21":
                return copy.deepcopy(receipt)
            if path == "/pulls/1555/files?per_page=100&page=1":
                return [{"filename": "scripts/a.py", "status": "modified"}]
            if path == "/pulls/1555":
                return copy.deepcopy(e["pull_request"])
            return f.get(path, bound)

        n["fetch_json"] = mocked_get
        with tempfile.TemporaryDirectory() as d:
            ep = Path(d) / "event.json"
            ep.write_text(json.dumps(e))
            with patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(ep), "GH_TOKEN": "synthetic-fixture"}), patch.object(
                    sys, "path", list(sys.path)), contextlib.redirect_stdout(io.StringIO()) as out:
                n["main"]()
        self.assertIn("MAIN_PR_OWNERSHIP_METADATA=GREEN", out.getvalue())
        # First complete active census plus mandatory second complete active census.
        self.assertEqual(sum(path == f"/issues/{CURRENT_NUMBER}/comments?per_page=100&page=1"
                             for path, _ in f.requested), 2)

    def test_epoch_guard_requires_pinned_policy_and_preserves_legacy_receipt_rejection(self):
        n = guard()
        policy = g.LedgerPolicy.parse(n["OWNERSHIP_EPOCH_POLICY"])
        self.assertEqual((policy.closed[0].number, policy.closed[0].issue_id),
                         (g.ROOT_ISSUE, g.ROOT_ISSUE_ID))
        self.assertEqual((policy.active_number, policy.active_issue_id),
                         (CURRENT_NUMBER, CURRENT_ID))
        f = FixtureTransport()
        receipt = f.comments[CURRENT_NUMBER][-1]
        e = event(receipt)
        # Existing default issue 980 still rejects receipt even valid-looking #1502.
        with self.assertRaisesRegex(ValueError, "CURRENT_LEASE_REQUIRED"):
            n["validate_lease"](e, receipt, [receipt], SCOPE)
        current = copy.deepcopy(e["pull_request"])
        n["verify_current_snapshot"](e, current, epoch_active=True)
        for mutation in ("body", "state", "repo"):
            changed = copy.deepcopy(current)
            if mutation == "body":
                changed["body"] += "\nextra"
            elif mutation == "state":
                changed["state"] = "closed"
            else:
                changed["head"]["repo"]["id"] += 1
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, "LEDGER_METADATA_DRIFT"):
                n["verify_current_snapshot"](e, changed, epoch_active=True)


class ExactAuthorityProjectionTest(unittest.TestCase):
    def authority(self):
        # Execute reviewed pure projection in isolation without unrelated
        # runtime or authority imports, never against GitHub or host.
        import ast
        import hashlib
        src = ast.parse((ROOT / "scripts/rc6_workflow_authority_guard.py").read_bytes())
        wanted = {"WorkflowAuthorityRed", "require",
                  "_checkpoint_scope_expansion_project", "_checkpoint_epoch_source_pins"}
        nodes = []
        for node in src.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted:
                nodes.append(node)
            elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and
                    t.id.startswith("CHECKPOINT_SCOPE_EXPANSION_") for t in node.targets):
                nodes.append(node)
        ns = {"hashlib": hashlib, "Path": Path}
        exec(compile(ast.Module(nodes, type_ignores=[]), "reviewed-checkpoint-projection", "exec"), ns)
        return ns

    def test_exact_new_workflow_and_both_epoch_files_project_to_old_pin(self):
        import hashlib
        import tempfile

        a = self.authority()
        raw = ROOT / ".github/workflows/checkpoint-attestation.yml"
        required = a["CHECKPOINT_SCOPE_EXPANSION_EPOCH_SOURCE_PINS"]
        expected = a["CHECKPOINT_SCOPE_EXPANSION_OLD_SHA256"]
        self.assertEqual(set(required), {"scripts/rc6_ownership_ledger_epoch.py",
                                          "tests/test_rc6_ownership_ledger_epoch.py"})
        a["_checkpoint_epoch_source_pins"](ROOT)
        self.assertEqual(hashlib.sha256(a["_checkpoint_scope_expansion_project"](
            ROOT, raw, expected)).hexdigest(), expected)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in required:
                f = root / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes((ROOT / rel).read_bytes())
            a["_checkpoint_epoch_source_pins"](root)
            for rel in required:
                f = root / rel
                original = f.read_bytes()
                f.write_bytes(original + b"# altered")
                with self.assertRaises(a["WorkflowAuthorityRed"]):
                    a["_checkpoint_epoch_source_pins"](root)
                f.unlink()
                with self.assertRaises(a["WorkflowAuthorityRed"]):
                    a["_checkpoint_epoch_source_pins"](root)
                f.symlink_to(ROOT / rel)
                with self.assertRaises(a["WorkflowAuthorityRed"]):
                    a["_checkpoint_epoch_source_pins"](root)
                f.unlink()
                f.write_bytes(original)

    def test_rotation_early_advisory_never_changes_lease_authority(self):
        from dataclasses import replace
        f = FixtureTransport()
        snapshot = g.load_ledger(f.policy, f.get)
        for n, expected in ((0, "BELOW_THRESHOLD"), (1999, "BELOW_THRESHOLD"),
                            (2000, "PLAN_PROTECTED_SUCCESSOR"), (2199, "PLAN_PROTECTED_SUCCESSOR"),
                            (2200, "PROTECTED_SUCCESSOR_REQUIRED"), (2500, "PROTECTED_SUCCESSOR_REQUIRED")):
            # Synthetic counts only; this is an advisory, not a ledger loader.
            current = replace(snapshot.current, comments=tuple([None] * n))
            with self.subTest(n=n):
                self.assertEqual(replace(snapshot, current=current).rotation_status(), expected)
        policy = replace(snapshot.policy, closed=tuple([snapshot.policy.closed[0]] * (g.MAX_EPOCHS-1)))
        current = replace(snapshot.current, comments=tuple([None] * 2200))
        self.assertEqual(replace(snapshot, policy=policy, current=current).rotation_status(),
                         "POLICY_CAPACITY_REVIEW_REQUIRED")


if __name__ == "__main__":
    unittest.main()

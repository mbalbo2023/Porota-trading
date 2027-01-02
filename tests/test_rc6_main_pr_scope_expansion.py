"""Verify the exact PR #1499-only governed scope successor; no network or host calls."""
import ast
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHECKPOINT = ".github/workflows/checkpoint-attestation.yml"
AUTHORITY = "scripts/rc6_workflow_authority_guard.py"
OLD = "d74314f894b701348ce4051480102cfd01cace948da397ae9a2e516d4ddbde52"
REPO = {"full_name": "mbalbo2023/Porota-trading", "id": 1338680554}
BRANCH = "rc6/323-integracion-unica-fix-forward-20261231"
WORKSTREAM = "RC6_323_STAGEZP_UNIFIED_FIX_FORWARD_20270101"
URL = "https://github.com/mbalbo2023/Porota-trading/issues/980#issuecomment-8295816769"


def guard():
    source = (ROOT / CHECKPOINT).read_text()
    marker = "          python3 - <<'PY'\n"
    start = source.index(marker, source.index("- name: Require current main PR workstream declaration")) + len(marker)
    end = source.index("\n          PY", start)
    code = "\n".join(line.removeprefix("          ") for line in source[start:end].splitlines())
    namespace = {"__name__": "scope_expansion_test"}
    exec(compile(code, CHECKPOINT, "exec"), namespace)
    return namespace


def authority():
    # Execute the precise reviewed pure projection and require() from the
    # actual guard source. No GitHub/host API, other modules or monkeypatches.
    source = ast.parse((ROOT / AUTHORITY).read_bytes())
    wanted = {"WorkflowAuthorityRed", "require", "_checkpoint_scope_expansion_project", "_UniqueLoader", "_unique_map",
              "_yaml", "_compact_role", "_inspect_jobs", "_permissions", "_reject_unscoped", "_secrets_in", "_host_env_in"}
    constants = {"ROLE_JOBS", "HOST_STEPS", "HOST_KEYS", "PRODUCTION_HOST_SECRET_MAP", "PROMOTE_IDENTITY_SECRET_MAP",
                 "PRODUCTION_HOST_ROLES", "LEGACY_HOST_SECRET_NAMES", "PRODUCTION_SECRET_NAMES", "TEMPORARY_ROTATION_SECRET",
                 "EXPR", "SECRET", "SECURITY_METADATA_ROLE", "COMPACT_JOBS", "COMPACT_HOST_STEPS"}
    nodes = []
    for node in source.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign):
            if all(isinstance(target, ast.Name) and (
                    target.id.startswith("CHECKPOINT_SCOPE_EXPANSION_") or target.id in constants)
                    for target in node.targets):
                nodes.append(node)
            elif any(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                     and target.value.id == "_UniqueLoader" for target in node.targets):
                nodes.append(node)
        elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Attribute) and isinstance(node.value.func.value, ast.Name)
              and node.value.func.value.id == "_UniqueLoader"):
            nodes.append(node)
    namespace = {"hashlib": hashlib, "Path": Path, "re": re, "yaml": yaml}
    exec(compile(ast.Module(nodes, type_ignores=[]), AUTHORITY, "exec"), namespace)
    return namespace


def scenario(count):
    rows = [{"filename": f"scope/file-{i:04d}.py", "status": "modified"} for i in range(count)]
    rows[-1].update(status="renamed", previous_filename="scope/predecessor.py")
    changed = {row["filename"] for row in rows} | {"scope/predecessor.py"}
    body = "\n".join(("Workstream ID: " + WORKSTREAM, "Owner declaration URL: " + URL,
                      "Work branch: " + BRANCH, "Base SHA: " + "a" * 40,
                      "Scope paths: " + ", ".join(sorted(changed))))
    event = {"pull_request": {"number": 1499, "changed_files": count, "body": body,
             "base": {"ref": "main", "sha": "a" * 40, "repo": dict(REPO)},
             "head": {"ref": BRANCH, "sha": "b" * 40, "repo": dict(REPO)}}}
    declaration = {"id": 10, "html_url": URL, "issue_url": "https://api.github.com/repos/mbalbo2023/Porota-trading/issues/980",
                   "user": {"login": "mbalbo2023", "id": 151845499},
                   "body": body + "\nOwnership status: ACTIVE\nWRITE_OWNER"}
    return event, rows, changed, declaration


class ScopeExpansionTest(unittest.TestCase):
    def test_unified_scope_paginates_exact_set_and_owner(self):
        g = guard()
        for count in (301, 1000):
            event, rows, changed, declaration = scenario(count)
            pages = []
            def fetch(page):
                pages.append(page)
                return rows[(page - 1) * 100:page * 100]
            observed = g["changed_paths"](event, fetch)
            self.assertEqual(observed, changed)
            self.assertEqual(pages, list(range(1, (count + 99)//100 + 2)))
            self.assertEqual(g["validate"](event, declaration, observed), WORKSTREAM)
            g["validate_lease"](event, declaration, [declaration], observed)
            g["verify_current_snapshot"](event, deepcopy(event["pull_request"]))

    def test_scope_is_not_transferable_and_1001_is_denied(self):
        g = guard()
        e, _, _, _ = scenario(301)
        for defect in ("number", "numeric_type", "branch", "base", "workstream", "duplicate_workstream",
                       "fork", "head_repo_id", "base_repo_id", "head_repo_name", "count_boolean", "count_limit"):
            bad = deepcopy(e)
            p = bad["pull_request"]
            if defect == "number": p["number"] += 1
            elif defect == "numeric_type": p["number"] = 1499.0
            elif defect == "branch": p["head"]["ref"] += "-other"
            elif defect == "base": p["base"]["ref"] = "other"
            elif defect == "workstream": p["body"] = p["body"].replace(WORKSTREAM, WORKSTREAM + "_OTHER")
            elif defect == "duplicate_workstream": p["body"] += "\nWorkstream ID: " + WORKSTREAM
            elif defect == "fork": p["head"]["repo"] = None
            elif defect == "head_repo_id": p["head"]["repo"]["id"] += 1
            elif defect == "base_repo_id": p["base"]["repo"]["id"] += 1
            elif defect == "head_repo_name": p["head"]["repo"]["full_name"] = "other/Porota-trading"
            elif defect == "count_boolean": p["changed_files"] = True
            else: p["changed_files"] = 1001
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                g["changed_paths"](bad, lambda _: self.fail("unapproved pagination"))

    def test_incomplete_duplicate_or_extra_pages_denied(self):
        g = guard()
        e, rows, _, _ = scenario(301)
        for defect in ("missing_page", "short_page", "duplicate", "bad_entry", "missing_rename", "extra_terminal", "bad_terminal"):
            def fetch(page):
                batch = deepcopy(rows[(page - 1)*100:page*100])
                if page == 2:
                    if defect == "missing_page": return []
                    if defect == "short_page": return batch[:-1]
                    if defect == "duplicate": batch[0] = rows[0]
                    if defect == "bad_entry": batch[0] = {"status": "modified"}
                if page == 4 and defect == "missing_rename": batch[0].pop("previous_filename")
                if page == 5 and defect == "extra_terminal": return [{"filename": "extra.py"}]
                if page == 5 and defect == "bad_terminal": return {"files": []}
                return batch
            with self.subTest(defect=defect), self.assertRaises(ValueError):
                g["changed_paths"](e, fetch)

    def test_exact_owner_scope_lease_and_conflict_controls_preserved(self):
        g = guard()
        e, rows, changed, declaration = scenario(301)
        actual = g["changed_paths"](e, lambda p: rows[(p-1)*100:p*100])
        with self.assertRaisesRegex(ValueError, "CHANGED_PATHS_OUTSIDE_OWNER_SCOPE"):
            g["validate"](e, declaration, actual - {"scope/predecessor.py"})
        for invalid in (dict(declaration, user={"login": "other"}),
                        dict(declaration, body=declaration["body"].replace("WRITE_OWNER", "READ_ONLY")),
                        dict(declaration, body=declaration["body"].replace("scope/predecessor.py", "elsewhere.py"))):
            with self.assertRaisesRegex(ValueError, "OWNER_RECEIPT_UNVERIFIED"):
                g["validate"](e, invalid, actual)
        for invalid in (dict(declaration, body=declaration["body"].replace("Ownership status: ACTIVE", "Ownership status: RELEASED")),
                        dict(declaration, body=declaration["body"].replace("Base SHA: "+"a"*40, "Base SHA: "+"f"*40)),
                        dict(declaration, body=declaration["body"].replace("scope/predecessor.py", "elsewhere.py"))):
            with self.assertRaises(ValueError):
                g["validate_lease"](e, invalid, [invalid], changed)
        for status in ("ACTIVE", "RELEASED", "SUPERSEDED"):
            later = dict(declaration, id=11, body="Workstream ID: "+WORKSTREAM+"\nOwnership status: "+status)
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "LATER_DECISION"):
                g["validate_lease"](e, declaration, [declaration, later], changed)
        overlap = dict(declaration, id=9, body="Workstream ID: OTHER_ACTIVE\nOwnership status: ACTIVE\nScope paths: scope\nWRITE_OWNER")
        with self.assertRaisesRegex(ValueError, "OVERLAPPING_ACTIVE"):
            g["validate_lease"](e, declaration, [overlap, declaration], changed)

    def test_fresh_snapshot_must_match_roster_and_both_refs(self):
        g = guard()
        e, _, _, _ = scenario(301)
        for defect in ("head_sha", "base_sha", "count", "body", "head_ref", "head_repo", "base_repo", "number"):
            current = deepcopy(e["pull_request"])
            if defect in ("head_sha", "base_sha"): current[defect.split("_")[0]]["sha"] = "f"*40
            elif defect == "count": current["changed_files"] += 1
            elif defect == "body": current["body"] += "\nchanged"
            elif defect == "head_ref": current["head"]["ref"] += "-other"
            elif defect in ("head_repo", "base_repo"): current[defect.split("_")[0]]["repo"]["id"] -= 1
            else: current["number"] += 1
            code = "BASE_OR_HEAD_MOVED" if defect.endswith("_sha") else "UNIFIED_METADATA_DRIFT"
            with self.subTest(defect=defect), self.assertRaisesRegex(ValueError, code):
                g["verify_current_snapshot"](e, current)

    def test_raw_authority_projection_preserves_exact_predecessor_and_semantics(self):
        a = authority()
        actual = ROOT / CHECKPOINT
        doc = a["_yaml"](actual)
        a["_compact_role"]("CHECKPOINT_ATTESTATION", doc)
        for defect in ("event", "base", "history", "permission", "credential"):
            altered = deepcopy(doc)
            if defect == "event": altered["on"]["pull_request_target"] = {}
            elif defect == "base": altered["jobs"]["checkpoint-attestation"]["steps"][0]["with"]["ref"] = "head"
            elif defect == "history": altered["jobs"]["checkpoint-attestation"]["steps"][1]["with"]["fetch-depth"] = 0
            elif defect == "permission": altered["permissions"]["contents"] = "write"
            else: altered["jobs"]["checkpoint-attestation"]["steps"][6]["env"]["X"] = "${{ secrets.DUMMY }}"
            with self.subTest(defect=defect), self.assertRaises(a["WorkflowAuthorityRed"]):
                a["_compact_role"]("CHECKPOINT_ATTESTATION", altered)
        projected = a["_checkpoint_scope_expansion_project"](ROOT, actual, OLD)
        self.assertEqual(hashlib.sha256(projected).hexdigest(), OLD)
        old, new = [yaml.load(raw, Loader=yaml.BaseLoader) for raw in (projected, actual.read_bytes())]
        self.assertEqual(old["on"], new["on"])
        self.assertEqual(old["permissions"], new["permissions"])
        old_job = old["jobs"]["checkpoint-attestation"]
        new_job = new["jobs"]["checkpoint-attestation"]
        self.assertEqual({k:v for k,v in old_job.items() if k!="steps"}, {k:v for k,v in new_job.items() if k!="steps"})
        self.assertEqual(old_job["steps"][:5], new_job["steps"][:5])
        for index in (5, 6):
            self.assertEqual({k:v for k,v in old_job["steps"][index].items() if k!="run"},
                             {k:v for k,v in new_job["steps"][index].items() if k!="run"})
        self.assertEqual(len(new_job["steps"]), 7)

    def test_raw_authority_rejects_unreviewed_drift_and_missing_fixture(self):
        a = authority()
        project = a["_checkpoint_scope_expansion_project"]
        error = a["WorkflowAuthorityRed"]
        raw = (ROOT / CHECKPOINT).read_bytes()
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            target = root / CHECKPOINT
            target.parent.mkdir(parents=True)
            fixture = root / a["CHECKPOINT_SCOPE_EXPANSION_TEST_PATH"]
            fixture.parent.mkdir(parents=True)
            target.write_bytes(raw)
            with self.assertRaises(error): project(root, target, OLD)
            fixture.write_bytes((ROOT / a["CHECKPOINT_SCOPE_EXPANSION_TEST_PATH"]).read_bytes())
            self.assertEqual(hashlib.sha256(project(root, target, OLD)).hexdigest(), OLD)
            for old, new in ((b"UNIFIED_MAX_FILES = 1000", b"UNIFIED_MAX_FILES = 3000"),
                             (b"pull_request:", b"pull_request_target:"),
                             (b"contents: read", b"contents: write"),
                             (b"22937d5d15ad3b5c02784cc2e286f34785234cf1", b"a"*40),
                             (b"verify_current_snapshot(event, current)", b"pass"),
                             (b"terminal = fetch_page(page + 1)", b"terminal = []")):
                self.assertIn(old, raw)
                target.write_bytes(raw.replace(old, new, 1))
                with self.subTest(old=old), self.assertRaises(error): project(root, target, OLD)
            target.write_bytes(raw)
            with self.assertRaises(error): project(root, target, "f"*64)
            fixture.write_bytes(b"tampered")
            with self.assertRaises(error): project(root, target, OLD)
            fixture.unlink()
            fixture.symlink_to(ROOT / a["CHECKPOINT_SCOPE_EXPANSION_TEST_PATH"])
            with self.assertRaises(error): project(root, target, OLD)


if __name__ == "__main__":
    unittest.main()

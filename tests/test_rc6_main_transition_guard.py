"""One-time baseline #322 bridge; source-only, no host/remote requests."""
from copy import deepcopy
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import os
from unittest.mock import patch

from scripts import rc6_main_transition_guard as g

def field(body, name):
    matches = [line.split(": ", 1)[1] for line in body.splitlines() if line.startswith(name + ": ")]
    if len(matches) != 1:
        raise ValueError("MISSING_OR_DUPLICATE")
    return matches[0]

def fixture():
    base_sha, head_sha = "b" * 40, "h" * 40
    # Valid hex only; fake API responses have exact SHA/canonical keys.
    head_sha = "c" * 40
    bt, ht = "d" * 40, "e" * 40
    base = {path: ("100644", "a" * 40) for path in g.MAIN_OVERLAP}
    base["main_only.py"] = ("100644", "a" * 40)
    product = {path: ("100644", "b" * 40) for path in g.MAIN_OVERLAP}
    product.update({path: ("100644", "c" * 40) for path in
                    ("entrypoint.py", "requirements.txt", "be_paper_engine.py")})
    product.update({f"fixture{i}.py": ("100644", "c" * 40) for i in range(310)})
    blobs = {}
    def add_blob(tree, path, raw):
        sha = g.git_blob_sha(raw)
        blobs[sha] = raw
        tree[path] = ("100644", sha)
    catalog = deepcopy(g.WORKFLOW_CATALOG)
    for source, workflow_set in catalog.items():
        tree = base if source == "base" else product
        for path, (_, jobs) in workflow_set.items():
            raw = b"permissions:\n  issues: write\n" if path == g.WATCHDOG else b""
            if path in g.BRIDGE_DORMANT_DIAGNOSTICS:
                raw += (b"on:\n  pull_request:\n    branches: [main]\n"
                        b"  push:\n    paths: [fixture.py]\n"
                        b"  workflow_dispatch:\n    inputs:\n      exact:\n        type: string\n"
                        b"  schedule:\n    - cron: '0 1 * * *'\n")
            elif path in g.BRIDGE_AUTO_CONTROL_EVENTS:
                raw += b"on:\n" + b"".join(f"  {event}:\n".encode()
                                             for event in sorted(g.BRIDGE_AUTO_CONTROL_EVENTS[path]))
            elif path in g.BRIDGE_LEGACY_AUTO_EVENTS:
                raw += b"on:\n" + g.BRIDGE_LEGACY_AUTO_EVENTS[path]
            else:
                raw += b"on:\n  workflow_dispatch:\n"
            raw += b"jobs:\n"
            for job, (disposition, credentials, id_token) in jobs.items():
                raw += f"  {job}:\n".encode()
                if disposition == "ALREADY_HOLD":
                    raw += b"    if: false\n"
                else:
                    raw += b"    if: >-\n      original valid guard\n"
                raw += b"    runs-on: ubuntu-latest\n"
                if id_token:
                    raw += b"    permissions:\n      id-token: write\n"
                if path == g.WATCHDOG:
                    raw += b"    env:\n" + g.WATCHDOG_NOTIFY
                if credentials:
                    alias = (path.endswith("rc6-r295-host-bootstrap-trusted.yml")
                             and job == "approved_genesis_custodian_only")
                    if alias:
                        credentials = tuple(c for c in credentials if c not in ("DO_SSH_KEY", "DO_USER"))
                    raw += b"    env:\n"
                    for credential in credentials:
                        raw += ("      " + credential + ": ${{ secrets." + credential + " }}\n").encode()
                    if alias:
                        raw += b"    steps:\n      - env: *genesis_publication_credentials\n"
                # Topology and credentials are independently checked against
                # the production catalog; only synthetic blob SHA differs.
            add_blob(tree, path, raw)
            workflow_set[path] = (g.git_blob_sha(raw), jobs)
    add_blob(product, g.POLICY_PATH, b"policy: 1\ndeployment:\n  strategy: FIX_FORWARD_ONLY\n")
    with patch.object(g, "WORKFLOW_CATALOG", catalog):
        head = g.expected_entries(base, product, blobs.__getitem__)
    count, digest = g.transition_diff(base, head)
    url = "https://github.com/mbalbo2023/Porota-trading/issues/980#issuecomment-1"
    fields = {
        "Workstream ID": g.WORKSTREAM, "Owner declaration URL": url,
        "Work branch": g.BRANCH, "Base SHA": base_sha, "Scope paths": g.MARKER,
        "Bridge head SHA": head_sha, "Bridge tree SHA": ht,
        "Bridge change count": str(count), "Bridge change SHA256": digest,
        "Physical artifact SHA256": g.ZIP_SHA,
    }
    body = "\n".join(f"{k}: {v}" for k, v in fields.items())
    pr = {"pull_request": {
        "head": {"ref": g.BRANCH, "sha": head_sha, "repo": {"full_name": g.REPO}},
        "base": {"ref": "main", "sha": base_sha, "repo": {"full_name": g.REPO}},
        "draft": True, "state": "open", "body": body,
    }}
    receipt = {"id": 1, "html_url": url, "issue_url": "api/issues/980",
               "user": {"login": g.OWNER, "id": 77},
               "body": body + "\nOwnership status: ACTIVE\nWRITE_OWNER"}
    api = {"/git/blobs/" + sha: {"sha": sha, "size": len(raw), "encoding": "base64",
                                 "content": base64.b64encode(raw).decode()}
           for sha, raw in blobs.items()}
    for sha, tree, parents, entries in (
            (base_sha, bt, [], base), (g.PRODUCT, g.PRODUCT_TREE, [], product),
            (head_sha, ht, [base_sha, g.PRODUCT], head)):
        api["/git/commits/" + sha] = {"sha": sha, "tree": {"sha": tree},
                                     "parents": [{"sha": p} for p in parents]}
        api["/git/trees/" + tree + "?recursive=1"] = {
            "sha": tree, "truncated": False,
            "tree": [{"path": p, "mode": m, "sha": s, "type": "blob"}
                     for p, (m, s) in entries.items()]}
    api["__test_catalog__"] = catalog
    return pr, receipt, api


def validate_fixture_source(event, api):
    with patch.object(g, "WORKFLOW_CATALOG", api["__test_catalog__"]):
        return g.validate_source(event, api.__getitem__, field)


def change_fixture_blob(api, source, path, transform):
    """Deliberately re-pin source bytes to exercise independent topology checks."""
    catalog = api["__test_catalog__"][source]
    pin, jobs = catalog[path]
    old_blob = api["/git/blobs/" + pin]
    new = transform(base64.b64decode(old_blob["content"]))
    sha = g.git_blob_sha(new)
    api["/git/blobs/" + sha] = {"sha": sha, "size": len(new), "encoding": "base64",
                               "content": base64.b64encode(new).decode()}
    catalog[path] = (sha, jobs)
    tree = g.PRODUCT_TREE if source == "product" else "d" * 40
    row = next(x for x in api["/git/trees/" + tree + "?recursive=1"]["tree"] if x["path"] == path)
    row["sha"] = sha

class BridgeTests(unittest.TestCase):
    def test_exact_draft_source_bridge_and_owner(self):
        event, owner, api = fixture()
        self.assertEqual(validate_fixture_source(event, api)[0], int(field(event["pull_request"]["body"], "Bridge change count")))
        g.validate_owner(event, owner, [owner], field)
        event["pull_request"]["draft"] = False
        self.assertEqual(validate_fixture_source(event, api)[0], int(field(event["pull_request"]["body"], "Bridge change count")))

    def test_reject_wrong_parent_product_overlay_replay_fork_and_truncated_tree(self):
        for attack in ("parent", "product", "main", "replay", "fork", "truncate", "wrong_diff"):
            event, owner, api = fixture()
            head = api["/git/commits/" + "c" * 40]
            headtree = api["/git/trees/" + "e" * 40 + "?recursive=1"]
            basetree = api["/git/trees/" + "d" * 40 + "?recursive=1"]
            if attack == "parent":
                head["parents"].reverse()
            elif attack == "product":
                next(x for x in headtree["tree"] if x["path"] == "be_paper_engine.py")["sha"] = "f" * 40
            elif attack == "main":
                next(x for x in headtree["tree"] if x["path"] == "main_only.py")["sha"] = "f" * 40
            elif attack == "replay":
                basetree["tree"].append({"path": "requirements.txt", "mode": "100644", "sha": "f" * 40, "type": "blob"})
            elif attack == "fork":
                event["pull_request"]["head"]["repo"]["full_name"] = "fork/repo"
            elif attack == "truncate":
                headtree["truncated"] = True
            else:
                event["pull_request"]["body"] += "\nBridge change SHA256: " + "f" * 64
            with self.subTest(attack=attack), self.assertRaises(ValueError):
                validate_fixture_source(event, api)

    def test_current_base_product_ref_and_pr_state_cannot_move(self):
        event, _, api = fixture()
        current = deepcopy(event["pull_request"])
        api["/git/ref/heads/main"] = {"ref": "refs/heads/main",
            "object": {"type": "commit", "sha": current["base"]["sha"]}}
        api["/git/ref/heads/" + g.PRODUCT_REF] = {"ref": "refs/heads/" + g.PRODUCT_REF,
            "object": {"type": "commit", "sha": g.PRODUCT}}
        g.verify_current_refs(event, current, api.__getitem__)
        for key, value in (("body", "edited"), ("draft", False), ("state", "closed")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                g.verify_current_refs(event, dict(current, **{key: value}), api.__getitem__)
        api["/git/ref/heads/" + g.PRODUCT_REF]["object"]["sha"] = "e" * 40
        with self.assertRaisesRegex(ValueError, "CURRENT_REF_MOVED"):
            g.verify_current_refs(event, current, api.__getitem__)

    def test_every_bridge_activation_job_is_false_and_policy_has_only_exact_hold_fields(self):
        original = b"x: 1\ndeployment:\n  strategy: FIX_FORWARD_ONLY\n"
        held = g.hold_policy(original)
        self.assertEqual(held.replace(
            b"  release_authority_state: SOURCE_BRIDGE_HOLD\n  canonical_release_ref: null\n", b""), original)
        with self.assertRaises(ValueError):
            g.hold_policy(held)
        for job_if in (b"    if: >-\n      unchanged predicate\n", b"    if: ${{ always() }}\n",
                       b"    if: false\n", b""):
            raw = b"jobs:\n  test-job:\n" + job_if + b"    runs-on: ubuntu-latest\n  other:\n    if: true\n"
            value = g.hold_workflow(raw, "test-job")
            self.assertEqual(value, b"jobs:\n  test-job:\n    if: false\n"
                                    b"    runs-on: ubuntu-latest\n  other:\n    if: true\n")
            self.assertTrue(g.literal_job_hold(value, "test-job"))
        event, _, api = fixture()
        selected = {path: (source, jobs) for source, rows in api["__test_catalog__"].items()
                    for path, (_, jobs) in rows.items() if any(v[0] != "NOT_SELECTED" for v in jobs.values())}
        paths = {g.POLICY_PATH, g.WATCHDOG} | g.BRIDGE_DORMANT_DIAGNOSTICS
        paths.update(path for path, (_, jobs) in selected.items() if any(v[0] == "HOLD" for v in jobs.values()))
        for path in sorted(paths):
            altered = deepcopy(api)
            headtree = altered["/git/trees/" + "e" * 40 + "?recursive=1"]
            next(x for x in headtree["tree"] if x["path"] == path)["sha"] = "f" * 40
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "OVERLAY_MISMATCH"):
                validate_fixture_source(event, altered)
        watchdog = b"permissions:\n  issues: write\njobs:\n  check-and-report:\n    env:\n" + g.WATCHDOG_NOTIFY
        original = g.github_only_watchdog(watchdog)
        self.assertIn(b"issues: read\n", original)
        self.assertIn(b"NOTIFY_REQUESTED: 'false'\n", original)
        with self.assertRaisesRegex(ValueError, "WATCHDOG_PERMISSION_SHAPE"):
            g.github_only_watchdog(original)

    def test_catalog_inventory_topology_and_credential_drift_fail_closed(self):
        self.assertEqual(len(g.WORKFLOW_CATALOG["base"]), 34)
        self.assertEqual(len(g.WORKFLOW_CATALOG["product"]), 6)
        selected = [(p, j, v) for rows in g.WORKFLOW_CATALOG.values() for p, (_, jobs) in rows.items()
                    for j, v in jobs.items() if v[0] != "NOT_SELECTED"]
        self.assertEqual(len({p for p, _, _ in selected}), 36)
        self.assertEqual(len(selected), 77)
        self.assertEqual(sum(v[0] in {"HOLD", "ALREADY_HOLD"} for _, _, v in selected), 42)
        self.assertEqual(len(g.BRIDGE_DORMANT_DIAGNOSTICS), 22)
        self.assertEqual(sum(g.workflow_job_is_held(p, v[0]) for p, _, v in selected), 66)
        for attack in ("unknown_path", "missing_path", "unknown_job", "wrong_secret", "dynamic_secret",
                       "oidc", "global_secret", "untrusted_blob"):
            event, _, api = fixture()
            p = ".github/workflows/ci.yml"
            tree = api["/git/trees/" + "d" * 40 + "?recursive=1"]["tree"]
            if attack == "unknown_path":
                tree.append({"path": ".github/workflows/rogue.yml", "mode": "100644",
                             "sha": "f" * 40, "type": "blob"})
            elif attack == "missing_path":
                tree[:] = [r for r in tree if r["path"] != ".github/workflows/rc6-market-watch-readonly.yml"]
            elif attack == "unknown_job":
                change_fixture_blob(api, "base", p, lambda raw: raw + b"  unknown-job:\n    runs-on: ubuntu-latest\n")
            elif attack == "wrong_secret":
                change_fixture_blob(api, "base", p, lambda raw: raw + b"    env:\n      BAD: ${{ secrets.NEW_TOKEN }}\n")
            elif attack == "dynamic_secret":
                change_fixture_blob(api, "base", p, lambda raw: raw + b"    env:\n      BAD: ${{ secrets[inputs.key] }}\n")
            elif attack == "oidc":
                change_fixture_blob(api, "base", p, lambda raw: raw + b"    permissions:\n      id-token: write\n")
            elif attack == "global_secret":
                change_fixture_blob(api, "base", p, lambda raw: b"env:\n  BAD: ${{ secrets.X }}\n" + raw)
            else:
                next(r for r in tree if r["path"] == p)["sha"] = "f" * 40
            with self.subTest(attack=attack), self.assertRaisesRegex(ValueError, "WORKFLOW_"):
                validate_fixture_source(event, api)
        # The already-literal-false exception cannot become newly enabled.
        event, _, api = fixture()
        p = ".github/workflows/rc6-a669-ppi-current-book-20261105.yml"
        change_fixture_blob(api, "base", p, lambda raw: raw.replace(b"    if: false\n", b"    if: true\n"))
        with self.assertRaisesRegex(ValueError, "WORKFLOW_MISSING_HOLD"):
            validate_fixture_source(event, api)

    def test_dormant_diagnostics_remove_only_auto_event_blocks_and_fail_closed(self):
        old = (b"name: fixture\non:\n  pull_request:\n    branches: [main]\n"
               b"    paths: [fixture.py]\n  workflow_dispatch:\n    inputs:\n"
               b"      exact:\n        type: string\n  push:\n    branches: [main]\n"
               b"  schedule:\n    - cron: '0 1 * * *'\n\n"
               b"permissions:\n  contents: read\njobs:\n  tests:\n"
               b"    runs-on: ubuntu-latest\n")
        expected = (b"name: fixture\non:\n  workflow_dispatch:\n    inputs:\n"
                    b"      exact:\n        type: string\n  schedule:\n"
                    b"    - cron: '0 1 * * *'\n\n"
                    b"permissions:\n  contents: read\njobs:\n  tests:\n"
                    b"    runs-on: ubuntu-latest\n")
        self.assertEqual(g.suppress_diagnostic_auto_events(old), expected)
        for attacked in (
                old.replace(b"  push:", b"  pull_request_target:"),
                old.replace(b"  workflow_dispatch:", b"  repository_dispatch:"),
                old.replace(b"  push:", b"  pull_request:"),
                old.replace(b"  push:", b"  push: [main]"),
                expected,
        ):
            with self.subTest(attack=attacked.splitlines()[:4]), self.assertRaisesRegex(
                    ValueError, "WORKFLOW_(?:EVENT|DIAGNOSTIC_EVENTS)"):
                g.suppress_diagnostic_auto_events(attacked)
        event, _, api = fixture()
        missing = ".github/workflows/rc6-a311-history-pit-replay-offhost.yml"
        with patch.object(g, "BRIDGE_DORMANT_DIAGNOSTICS", g.BRIDGE_DORMANT_DIAGNOSTICS - {missing}):
            with self.assertRaisesRegex(ValueError, "WORKFLOW_UNCLASSIFIED_AUTO_EVENT"):
                validate_fixture_source(event, api)
        for path, event_bytes in g.BRIDGE_LEGACY_AUTO_EVENTS.items():
            drifted = b"on:\n" + event_bytes.replace(b"branches: [", b"branches: [main, ")
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "WORKFLOW_LEGACY_EVENT_SCOPE"):
                g.validate_bridge_event_authority(path, drifted)
        with self.assertRaisesRegex(ValueError, "WORKFLOW_UNCLASSIFIED_AUTO_EVENT"):
            g.validate_bridge_event_authority(".github/workflows/porota-rootless-host.yml", old)
        altered = deepcopy(event)
        altered["pull_request"]["head"]["ref"] = "transition/rc6-baseline322-main"
        with self.assertRaisesRegex(ValueError, "PR_IDENTITY"):
            validate_fixture_source(altered, api)

    def test_untrusted_or_changed_owner_and_active_competitor_fail(self):
        event, receipt, _ = fixture()
        competitor = dict(receipt, id=2, body="Workstream ID: OTHER\nOwnership status: ACTIVE")
        for comments in ([], [receipt, competitor], [receipt, dict(receipt, id=2)]):
            with self.subTest(comments=len(comments)), self.assertRaises(ValueError):
                g.validate_owner(event, receipt, comments, field)
        altered = deepcopy(receipt)
        altered["body"] = altered["body"].replace(g.ZIP_SHA, "f" * 64)
        with self.assertRaises(ValueError):
            g.validate_owner(event, altered, [altered], field)

    def test_exact_successful_deploy_run_and_attempt(self):
        run = {"id": g.RUN, "run_number": 322, "run_attempt": 1,
               "workflow_id": 367852515, "name": "Porota Deploy V2 Promote",
               "event": "workflow_dispatch", "head_sha": g.PRODUCT,
               "head_branch": g.PRODUCT_REF, "status": "completed", "conclusion": "success"}
        g.validate_runtime_run(run)
        for k, bad in (("run_attempt", 2), ("conclusion", "cancelled"), ("head_sha", "0" * 40),
                       ("event", "pull_request"), ("run_number", 323)):
            with self.subTest(key=k), self.assertRaisesRegex(ValueError, "PHYSICAL_RUN_IDENTITY"):
                g.validate_runtime_run(dict(run, **{k: bad}))

    def test_integral_runtime_requires_exact_six_checks_and_iol(self):
        checks = {key: True for key in ("critical_scheduler_bindings", "dashboard_playwright",
                  "installed_inventory", "isolated_replay", "physical_and_initial_health", "release_evidence")}
        receipt = {"market_provider": "IOL_REST", "deployment_phases": {
            "integral_audit": {"state": "VALIDADO_RUNTIME", "scope": "DEPLOY_V2_POSTFLIGHT", "checks": checks}}}
        g.validate_integral_runtime(receipt)
        for key in checks:
            for value in (False, 1, None):
                forged = deepcopy(receipt)
                forged["deployment_phases"]["integral_audit"]["checks"][key] = value
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "PHYSICAL_INTEGRAL_AUDIT"):
                    g.validate_integral_runtime(forged)
        for provider in ("PPI", None, "IOL"):
            with self.subTest(provider=provider), self.assertRaisesRegex(ValueError, "PHYSICAL_MARKET_PROVIDER"):
                g.validate_integral_runtime(dict(receipt, market_provider=provider))

    def test_immutable_physical_artifact_metadata_and_zip_rejection(self):
        artifact = {"id": g.RUNTIME_ARTIFACT, "name": f"porota-runtime-{g.RUN}-1",
                    "expired": False, "digest": "sha256:" + g.ZIP_SHA, "size_in_bytes": 803036,
                    "workflow_run": {"id": g.RUN, "head_sha": g.PRODUCT,
                                     "head_branch": g.PRODUCT_REF,
                                     "repository_id": 1338680554, "head_repository_id": 1338680554}}
        g.validate_artifact_metadata(artifact)
        for k, bad in (("expired", True), ("id", 123), ("digest", "sha256:" + "f" * 64)):
            with self.subTest(key=k), self.assertRaises(ValueError):
                g.validate_artifact_metadata(dict(artifact, **{k: bad}))
        with self.assertRaisesRegex(ValueError, "PHYSICAL_ZIP_DIGEST"):
            g.validate_physical_zip(b"not the exact artifact")

    def test_normal_guard_budget_and_transition_global_exclusivity_are_preserved(self):
        from test_rc6_main_pr_governance import guard, event, receipt, FILES, BODY
        validate = guard()["validate_lease"]
        normal = receipt(issue="980")
        normal.update(id=10, body=BODY + "\nOwnership status: ACTIVE\nWRITE_OWNER")
        bridge = dict(normal, id=11, body="Workstream ID: " + g.WORKSTREAM +
                      "\nOwnership status: ACTIVE\nWRITE_OWNER\nScope paths: " + g.MARKER)
        with self.assertRaisesRegex(ValueError, "OVERLAPPING_ACTIVE_TRANSITION_LEASE"):
            validate(event(), normal, [normal, bridge], FILES)
        with self.assertRaisesRegex(ValueError, "BUDGET"):
            invalid = event()
            invalid["pull_request"]["changed_files"] = 301
            guard()["changed_paths"](invalid, lambda _: [])

class SourceBridgeControlTests(unittest.TestCase):
    def test_legacy_operations_held_before_secrets_and_rescue(self):
        import yaml
        from scripts import rc6_main_legacy_hold as hold
        from unittest.mock import patch
        root = Path(__file__).resolve().parents[1]
        base = "a" * 40
        with patch.object(hold.subprocess, "check_output", side_effect=[
            base + "\n", "entrypoint.py\nrequirements.txt\n",
        ] * 6):
            for operation in sorted(hold.SUPPORTED):
                result = hold.authorize(root, operation, "refs/heads/main", "mbalbo2023",
                                        "mbalbo2023", base)
                self.assertEqual(result, "HOLD_LEGACY_CONTROL_SOURCE_ONLY_BRIDGE")
        for operation, ref, actor, trigger in (
            ("deploy", "refs/heads/main", g.OWNER, g.OWNER),
            ("inspect", "refs/heads/other", g.OWNER, g.OWNER),
            ("inspect", "refs/heads/main", "attacker", g.OWNER),
            ("inspect", "refs/heads/main", g.OWNER, "attacker"),
        ):
            with self.subTest(operation=operation, ref=ref, actor=actor, trigger=trigger):
                with patch.object(hold.subprocess, "check_output") as git:
                    self.assertEqual(hold.authorize(root, operation, ref, actor, trigger, base),
                                     "HOLD_LEGACY_CONTROL_IDENTITY")
                    git.assert_not_called()
        for paths, result in (("", "LEGACY_CONTROL_ADMITTED"),
                              ("requirements.txt\n", "HOLD_LEGACY_CONTROL_PARTIAL_APPLICATION")):
            with patch.object(hold.subprocess, "check_output", side_effect=[base + "\n", paths]):
                self.assertEqual(hold.authorize(root, "cold_recover", "refs/heads/main",
                                                g.OWNER, g.OWNER, base), result)
        with patch.object(hold.subprocess, "check_output", return_value="f" * 40 + "\n"):
            self.assertEqual(hold.authorize(root, "inspect", "refs/heads/main",
                                            g.OWNER, g.OWNER, base), "HOLD_LEGACY_CONTROL_SOURCE")
        # The legacy source-HOLD contract remains tested from its exact
        # immutable workflow bytes. The current managed inspect-only route
        # is independently checked by the current workflow authority guard.
        import hashlib
        held = (root / "tests/fixtures/rc6_exact_rootless_hold_workflow_20270101.yml").read_bytes()
        self.assertEqual(hashlib.sha256(held).hexdigest(), "eb46c512742e721a772b5fa45c595cf75ae65effa9713252b8ec2b069df4d85d")
        workflow = yaml.load(held, Loader=yaml.BaseLoader)
        steps = workflow["jobs"]["host"]["steps"]
        admission = next(i for i, s in enumerate(steps) if s.get("id") == "legacy_admission")
        privileged = [i for i, s in enumerate(steps) if any(
            "secrets." in str(v) for v in s.get("env", {}).values())]
        self.assertTrue(privileged and admission < min(privileged))
        # Source-bridge HOLD now has no historical rescue producer. The
        # admission ordering remains mandatory, and any future attempt to add
        # the withdrawn mutation or enable the host job must fail this check.
        self.assertEqual(workflow["jobs"]["host"]["if"], "false")
        self.assertEqual(workflow["on"]["workflow_dispatch"]["inputs"]["operation"]["options"],
                         ["inspect", "prepare", "config_parent_repair"])
        host_step = next(s for s in steps if s.get("id") == "host_operation")
        self.assertIn('[[ "$OPERATION" == inspect || "$OPERATION" == prepare || "$OPERATION" == config_parent_repair ]]',
                      host_step["run"])
        self.assertFalse(any("Resolve uncertain" in s.get("name", "") for s in steps))
        self.assertFalse(any("cold_recover" in str(s.get("run", "")) for s in steps))

    def test_exact_inventory_covers_94_and_rejects_missing_or_duplicate(self):
        import json
        from scripts import rc6_main_ci_scope as scope
        from unittest.mock import patch
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / ".github/control-ci-scopes.json").read_text())
        old_paths = manifest["current_control"] + manifest["historical_control"]
        self.assertEqual(len(set(old_paths)), 94)
        self.assertEqual(len(manifest["historical_control"]), 19)
        with tempfile.TemporaryDirectory() as scratch:
            active = Path(scratch) / "active"
            old = Path(scratch) / "old"
            for path in old_paths + manifest["added_current_control"]:
                for base in (active, old):
                    target = base / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.touch()
            # Match the real reviewed source stage when copying its exact product fixture.
            policy = active / "ops/policy/porota-policy.yaml"
            policy.parent.mkdir(parents=True, exist_ok=True)
            policy.write_bytes((root / "ops/policy/porota-policy.yaml").read_bytes())
            for name in scope._RESTORED_PRODUCT_BLOBS:
                target = active / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((root / name).read_bytes())
            mf = active / ".github/control-ci-scopes.json"
            mf.parent.mkdir()
            mf.write_text(json.dumps(manifest))
            def git(_, *args):
                if args == ("rev-parse", "HEAD"):
                    return scope._HISTORICAL_MAIN
                if args == ("rev-parse", "HEAD^{tree}"):
                    return scope._HISTORICAL_TREE
                if args[0] == "status":
                    return ""
                return "\n".join(old_paths)
            with patch.object(scope, "classify", return_value="CONTROL_PLANE_ONLY"), \
                 patch.object(scope, "_git_output", side_effect=git):
                current, history = scope.control_scope_inventory(active, old)
                self.assertEqual(len(current), 78)
                self.assertIn("tests/test_porota_docs_authority.py", current)
                self.assertEqual(set(history), scope._HISTORICAL_ONLY)
                for bad in (dict(manifest, current_control=manifest["current_control"][:-1]),
                            dict(manifest, historical_control=manifest["historical_control"] * 2),
                            dict(manifest, added_current_control=[])):
                    mf.write_text(json.dumps(bad))
                    with self.assertRaisesRegex(ValueError, "SCOPE_INVENTORY_UNVERIFIED"):
                        scope.control_scope_inventory(active, old)


    def test_collision_scope_rejects_changed_current_product_or_legacy_source(self):
        from scripts import rc6_main_ci_scope as scope
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as scratch:
            active, old = Path(scratch) / "current", Path(scratch) / "old"
            # Match the real reviewed source stage when copying its exact product fixture.
            policy = active / "ops/policy/porota-policy.yaml"
            policy.parent.mkdir(parents=True, exist_ok=True)
            policy.write_bytes((root / "ops/policy/porota-policy.yaml").read_bytes())
            for name in scope._RESTORED_PRODUCT_BLOBS:
                target = active / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((root / name).read_bytes())
            for name in scope._COLLISION_HISTORICAL_MODULES - scope._RESTORED_PRODUCT_BLOBS.keys():
                for base in (active, old):
                    target = base / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("original historical test")
            scope.verify_collision_source(active, old)
            # New source fixture is allowed only in the exact managed stage,
            # never by removing the old historical pin or omitting the policy.
            import yaml
            active_pin = scope.restored_product_blobs(active)
            if active_pin != scope._RESTORED_PRODUCT_BLOBS:
                policy_raw = policy.read_bytes()
                document = yaml.safe_load(policy_raw)
                document["deployment"].update(release_authority_state="SOURCE_BRIDGE_HOLD",
                                              canonical_release_ref=None)
                document["deployment"].pop("release_provenance_mode", None)
                policy.write_text(yaml.safe_dump(document))
                self.assertEqual(scope.restored_product_blobs(active), scope._RESTORED_PRODUCT_BLOBS)
                with self.assertRaisesRegex(ValueError, "RESTORED_PRODUCT_BLOB_DRIFT"):
                    scope.verify_collision_source(active, old)
                policy.write_bytes(policy_raw)
                scope.verify_collision_source(active, old)
            product = active / next(iter(scope._RESTORED_PRODUCT_BLOBS))
            before = product.read_bytes()
            product.write_bytes(before + b"# drift")
            with self.assertRaisesRegex(ValueError, "RESTORED_PRODUCT_BLOB_DRIFT"):
                scope.verify_collision_source(active, old)
            product.write_bytes(before)
            legacy = active / next(iter(scope._COLLISION_HISTORICAL_MODULES - scope._RESTORED_PRODUCT_BLOBS.keys()))
            legacy.write_text("new current test is not covered by the historical blob")
            with self.assertRaisesRegex(ValueError, "LEGACY_COLLISION_SOURCE_DRIFT"):
                scope.verify_collision_source(active, old)

    def test_dual_suite_source_plan_rejects_stale_or_hidden_current_product(self):
        import json
        import shutil
        from scripts import rc6_dual_suite_plan as dual
        from scripts import rc6_main_ci_scope as scope
        root = Path(__file__).resolve().parents[1]
        plan = dual.strict_json((root / dual.POLICY).read_bytes())
        report = dual.verify_source(root)
        self.assertEqual((report["current_modules"], report["historical_whole_modules"],
                          report["historical_explicit_nodes"], report["historical_nodes_inside_whole_module"]),
                         (78, 19, 95, 9))
        self.assertFalse(report["application_exclusions_activated"])
        proposed = set(dual.local_diagnostic_args(root))
        self.assertEqual(len(proposed), 91)
        self.assertFalse(proposed & {"--ignore=" + p for p in plan["product_shared_preserved"]})
        from scripts import porota_ci, rc6_ci_parallel_runner as parallel
        direct, retired = porota_ci._policy(root)
        self.assertEqual(parallel._test_args(root), [".", *direct])
        self.assertEqual(set(direct), proposed | {"--ignore=tests/test_rc6_fund_native_paper.py"})
        self.assertTrue(retired)
        self.assertTrue(dual.release_receipt_blocked(root))
        self.assertIn("tests/test_rc6_main_pr_governance.py", plan["future_control"]["current_modules"])
        with tempfile.TemporaryDirectory() as scratch:
            fixture = Path(scratch)
            paths = {r["path"] for r in plan["source_inventory"]} | set(scope._RESTORED_PRODUCT_BLOBS)
            paths |= {dual.POLICY, dual.CONTROL, "ops/policy/porota-policy.yaml",
                      "ops/policy/test-policy.yaml", "ops/policy/retired-release-tests.json",
                      "ops/policy/sdk-archive-tests.json"}
            paths |= {entry["successor"] for entry in retired.values()}
            import yaml
            exemptions = yaml.safe_load((root / "ops/policy/test-policy.yaml").read_text())["productive_scope"]["exclusions"]
            paths |= {entry[field] for entry in exemptions for field in ("path", "successor")}
            for name in paths:
                dst = fixture / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / name, dst)
            self.assertEqual(dual.verify_source(fixture), report)
            self.assertEqual(dual.source_engineering_retired(fixture), sorted(retired))
            from unittest.mock import patch
            receipt_path = fixture / "source-only-must-not-grant-release.json"
            identity = {"source_sha": "a" * 40, "source_tree": "b" * 40,
                        "image_id": "sha256:" + "c" * 64}
            with patch.object(porota_ci.subprocess, "run") as execute:
                blocked = porota_ci.run_code_tests(fixture, receipt_path, identity)
            execute.assert_not_called()
            self.assertEqual(blocked["status"], "FAIL")
            deployment = yaml.safe_load((root / "ops/policy/porota-policy.yaml").read_text())["deployment"]
            managed = deployment.get("release_provenance_mode") == "GITHUB_MANAGED_V1"
            self.assertEqual(blocked["runner_phase"], "MANAGED_CI_RECEIPT_UNVERIFIED" if managed
                             else "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED")
            # Not even exact source planning can self-admit the release runner.
            self.assertEqual(json.loads(receipt_path.read_text()), blocked)
            path = fixture / "tests/test_rc6_main_pr_governance.py"
            original = path.read_bytes()
            path.write_bytes(original + b"\n# drift")
            with self.assertRaisesRegex(dual.PartitionHold, "PLAN_MISMATCH"):
                dual.verify_source(fixture)
            path.write_bytes(original)
            manifest = fixture / dual.POLICY
            altered = dual.strict_json(manifest.read_bytes())
            altered["application_discovery"]["proposed_control_only"].append(
                "tests/test_rc6_ci_release_required_guard.py")
            manifest.write_text(json.dumps(altered))
            with self.assertRaisesRegex(dual.PartitionHold, "PLAN_MISMATCH"):
                dual.verify_source(fixture)
            shutil.copyfile(root / dual.POLICY, manifest)
            policy = fixture / "ops/policy/test-policy.yaml"
            policy.write_text(policy.read_text().replace(
                "tests/test_rc6_fund_native_paper.py", "tests/test_rc6_ci_release_required_guard.py"))
            with self.assertRaisesRegex(dual.PartitionHold, "EXCLUSIONS_ACTIVATED_OR_DRIFT"):
                dual.verify_source(fixture)

    def test_selector_fingerprint_independent_of_parser_abi_and_preserves_bytes(self):
        import ast
        from scripts import rc6_dual_suite_plan as dual
        path = "tests/test_example.py"
        source = (b"class TestOuter:\r\n"
                  b"    @decorate(1)\r\n"
                  b"    async def test_case(self):\r\n"
                  b"        assert 1 == 1\r\n"
                  b"def test_top():\r\n"
                  b"    pass\r\n")
        expected = {path + "::TestOuter::test_case": dual.digest(b"".join(source.splitlines(True)[1:4])),
                    path + "::test_top": dual.digest(b"".join(source.splitlines(True)[4:6]))}
        self.assertEqual(dual.selectors(path, source), expected)
        # Reproduce the CPython 3.11 AST field geometry on newer interpreters.
        # Adding/removing a non-semantic empty AST field must never change a
        # source attestation; no substitution of the source bytes is permitted.
        for node_type in (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef):
            original = node_type._fields
            other = tuple(key for key in original if key != "type_params")
            if other == original:
                other += ("type_params",)
            with patch.object(node_type, "_fields", other):
                self.assertEqual(dual.selectors(path, source), expected)
        for changed in (source.replace(b"decorate(1)", b"decorate(2)"),
                        source.replace(b"1 == 1", b"1 == 2")):
            result = dual.selectors(path, changed)
            self.assertEqual(result.keys(), expected.keys())
            self.assertNotEqual(result[path + "::TestOuter::test_case"], expected[path + "::TestOuter::test_case"])
            self.assertEqual(result[path + "::test_top"], expected[path + "::test_top"])
        with self.assertRaisesRegex(dual.PartitionHold, "TEST_DEFINITION_UNVERIFIED"):
            dual.selectors(path, b"def test_generic[T](): pass\n")

    def test_dual_suite_repin_uses_durable_origins_and_preserves_partition(self):
        from scripts import rc6_dual_suite_plan as dual
        from scripts import rc6_main_ci_scope as scope
        root = Path(__file__).resolve().parents[1]
        plan = dual.strict_json((root / dual.POLICY).read_bytes())
        historical = {row["path"]: row["source_blob"] for row in plan["source_inventory"]}
        # Real GitHub #322 product overlap is four paths; two reviewed current
        # control guards deliberately have dual coverage. A repin must not
        # alter either set, even if the previous ephemeral workspace is lost.
        product = {path: "a" * 40 for path in dual.OVERLAP - dual.ADDED_DUAL_COVERAGE}
        compact = {path: "b" * 40 for path in dual.OVERLAP}
        previous = deepcopy(plan)
        previous["schema"] = "rc6.dual-suite-plan.v2"
        origins = {
            (dual.HISTORY, dual.HISTORY_TREE): historical,
            (dual.PRODUCT, dual.PRODUCT_TREE): product,
            (dual.COMPACT, dual.COMPACT_TREE): compact,
            (dual.SOURCE, dual.SOURCE_TREE): {},
        }
        self.assertEqual(dual.PRODUCT, "f7cdd37b0c8d73d7ad56a4572742714acb1141d3")
        self.assertEqual(dual.COMPACT, "825e0de344424d472569d41fbe764f8a823b77af")
        self.assertEqual(dual.SOURCE, "9c763a93659d5dd8e11d33af1f7f40ca71ae5251")
        # This test mocks the Git tree origins. Mock the exact immutable blob
        # reads too, not JSON bytes from the previous-plan Git stub. Real
        # two-sided mixed-source pins are independently tested against history.
        fixture_blobs = {row["source_blob"]: (root / row["path"]).read_bytes()
                         for row in plan["source_inventory"] if row["historical_exact_nodes"]}
        fixture_pins = {row["path"]: (digest, digest)
                        for row in plan["source_inventory"] if row["historical_exact_nodes"]
                        for digest in [hashlib.sha256(fixture_blobs[row["source_blob"]]).hexdigest()]}
        def regenerate(prior):
            with patch.object(dual, "_tree", side_effect=lambda _, sha, tree: origins[(sha, tree)]) as trees, \
                    patch.object(dual, "_git", return_value=json.dumps(prior).encode()) as git, \
                    patch.object(dual, "_blob", side_effect=lambda _, sha: fixture_blobs[sha]), \
                    patch.object(scope, "_MIXED_CONTROL_SOURCE_PINS", fixture_pins), \
                    patch.object(dual, "PREVIOUS_PLAN_SHA256", dual.canonical_digest(prior)), \
                    patch.object(dual, "_source_bound_plan", return_value=plan):
                result = dual.build_plan(root)
                self.assertEqual(trees.call_count, 4)
                git.assert_called_once_with(root, "show", dual.SOURCE + ":" + dual.POLICY)
                return result
        self.assertEqual(regenerate(previous), plan)
        altered = deepcopy(previous)
        altered["future_control"]["current_modules"].pop()
        with self.assertRaisesRegex(dual.PartitionHold, "PRIOR_SCOPE_CHANGED"):
            regenerate(altered)
        product["tests/test_rc6_main_pr_governance.py"] = "f" * 40
        with self.assertRaisesRegex(dual.PartitionHold, "PRODUCT_OVERLAP_CHANGED"):
            regenerate(previous)

    def test_partition_custody_first_and_both_attempted_with_no_false_green(self):
        from scripts import rc6_main_ci_scope as scope
        from unittest.mock import patch
        root, history = Path("/active"), Path("/history")
        for first, second in ((1, 2), (scope.ScopeError("RED"), 2), (1, scope.ScopeError("RED"))):
            with self.subTest(first=type(first), second=type(second)):
                with patch.object(scope, "classify", return_value="APPLICATION"), \
                     patch.object(scope, "control_scope_inventory", return_value=(["current"], ["historical"])), \
                     patch.object(scope, "historical_workflow_cases", return_value=()), \
                     patch.object(scope, "_run_control_suite", side_effect=[first, second]) as run:
                    if isinstance(first, int) and isinstance(second, int):
                        self.assertEqual(scope.run_control_tests(root, history), 3)
                    else:
                        with self.assertRaisesRegex(ValueError, "CI_CONTROL_PARTITION_FAILED"):
                            scope.run_control_tests(root, history)
                    self.assertEqual(run.call_count, 2)
                    self.assertEqual(run.call_args_list[0].args, (history, ["historical"]))
                    self.assertEqual(run.call_args_list[1].args, (root, ["current"]))


    def test_actual_worktree_catalog_and_hold_stage(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        paths = set(subprocess.check_output(["git", "ls-files", ".github/workflows"], cwd=root,
                                            text=True).splitlines())
        if not (root / "entrypoint.py").is_file():
            self.assertEqual(paths, set(g.WORKFLOW_CATALOG["base"]))
            for path, (pin, jobs) in g.WORKFLOW_CATALOG["base"].items():
                raw = (root / path).read_bytes()
                self.assertEqual(g.git_blob_sha(raw), pin, path)
                g.validate_workflow(raw, jobs, path)
            return
        policy = yaml.safe_load((root / g.POLICY_PATH).read_text())["deployment"]
        # The original bridge admission fixture still checks 36 exact paths;
        # the later compaction and explicit managed revision are separately
        # reviewed. A mere policy flip remains denied by source authority.
        from scripts import rc6_workflow_authority_guard as authority
        manifest = json.loads((root / "ops/policy/retired-workflows.json").read_text())
        managed = authority.MANAGED_REVISION in manifest
        expected_stage = "CONFIGURED_MAIN" if managed else "SOURCE_BRIDGE_HOLD"
        self.assertEqual(policy["release_authority_state"], expected_stage)
        self.assertEqual(policy["canonical_release_ref"], "main" if managed else None)
        self.assertEqual(policy.get("release_provenance_mode"), "GITHUB_MANAGED_V1" if managed else None)
        if "post_bridge_compaction" in manifest:
            receipt = authority.verify(root)
            self.assertEqual(receipt["stage"], expected_stage)
            if managed:
                self.assertEqual(receipt["configured_ref"], "main")
                self.assertEqual(receipt["provenance_mode"], "GITHUB_MANAGED_V1")
                self.assertEqual(receipt["scope"], "SOURCE_ONLY")
                self.assertFalse(receipt["release_admission"])
                self.assertEqual(receipt["runtime"], "NO_VERIFICADO")
            # The distinct access inspection replaces, never adds to, the
            # consumed preclaim coordinate. Historical HOLD remains 15.
            preclaim = authority.PRECLAIM_REVISION in manifest
            access = authority.ACCESS_REVISION in manifest
            if preclaim:
                self.assertTrue(managed)
                self.assertTrue(access)
                self.assertEqual(manifest[authority.PRECLAIM_REVISION]["workflow"],
                                 authority.PRECLAIM_WORKFLOW_PATH)
                self.assertNotIn(authority.PRECLAIM_WORKFLOW_PATH, paths)
                self.assertEqual(manifest[authority.ACCESS_REVISION]["workflow"],
                                 ".github/workflows/" + authority.ACCESS_NAME)
            retired = authority.ACCESS_RETIREMENT in manifest
            if access:
                self.assertTrue(retired)
                self.assertNotIn(authority.ACCESS_WORKFLOW_PATH, paths)
            diagnostic = {authority.ACCESS_NAME} if access and not retired else set()
            fci = authority.FCI_NAMESPACE_REVISION in manifest
            if fci:
                self.assertTrue(managed)
                self.assertEqual(authority.FCI_NAMESPACE_WORKFLOW, "rc6-fci-namespace-diagnostic.yml")
                diagnostic.add(authority.FCI_NAMESPACE_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-namespace-diagnostic.yml", paths)
            fci_v2 = authority.FCI_NAMESPACE_V2_REVISION in manifest
            if fci_v2:
                self.assertTrue(managed and fci)
                self.assertEqual(authority.FCI_NAMESPACE_V2_WORKFLOW, "rc6-fci-namespace-diagnostic-v2.yml")
                diagnostic.add(authority.FCI_NAMESPACE_V2_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-namespace-diagnostic-v2.yml", paths)
            broad = authority.CURRENT_METADATA_BROAD_REVISION in manifest
            if broad:
                self.assertTrue(managed and fci_v2)
                self.assertEqual(authority.CURRENT_METADATA_BROAD_WORKFLOW, "rc6-current-metadata-broad-diagnostic.yml")
                diagnostic.add(authority.CURRENT_METADATA_BROAD_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-current-metadata-broad-diagnostic.yml", paths)
            promote6 = authority.FCI_PROMOTE6_NAMESPACE_REVISION in manifest
            if promote6:
                self.assertTrue(managed and fci_v2 and broad)
                from scripts import rc6_fci_promote6_namespace_authority as promote6_authority
                self.assertEqual(promote6_authority.FILENAME, "rc6-fci-promote6-namespace-diagnostic.yml")
                diagnostic.add(promote6_authority.FILENAME)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-promote6-namespace-diagnostic.yml", paths)
            ancestor = authority.ANCESTOR_METADATA_REVISION in manifest
            if ancestor:
                self.assertTrue(managed and fci_v2 and broad and promote6)
                self.assertEqual(authority.ancestor_metadata_authority.FILENAME, "rc6-ancestor-metadata-diagnostic.yml")
                diagnostic.add(authority.ancestor_metadata_authority.FILENAME)
                self.assertIn(authority.ancestor_metadata_authority.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-metadata-diagnostic.yml", paths)
            pre_repair = authority.ANCESTOR_PRE_REPAIR_REVISION in manifest
            if pre_repair:
                self.assertTrue(managed and ancestor and promote6 and broad and fci_v2 and fci)
                self.assertEqual(authority.ancestor_pre_repair_authority.FILENAME, "rc6-ancestor-pre-repair-proof.yml")
                diagnostic.add(authority.ancestor_pre_repair_authority.FILENAME)
                self.assertIn(authority.ancestor_pre_repair_authority.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-pre-repair-proof.yml", paths)
            pre_repair_v2 = authority.ANCESTOR_PRE_REPAIR_V2_REVISION in manifest
            if pre_repair_v2:
                self.assertTrue(managed and pre_repair)
                self.assertEqual(authority.ancestor_pre_repair_authority_v2.FILENAME, "rc6-ancestor-pre-repair-proof-v2.yml")
                diagnostic.add(authority.ancestor_pre_repair_authority_v2.FILENAME)
                self.assertIn(authority.ancestor_pre_repair_authority_v2.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-pre-repair-proof-v2.yml", paths)
            self.assertEqual(receipt["catalog_size"], 15 + len(diagnostic))
            self.assertEqual(receipt["compacted"], 29)
            self.assertEqual(len(authority.COMPACT_CATALOG), 7)
            # Historical names remain pinned in COMPACT_CATALOG. Assert the
            # independently reviewed effective coordinates, not that the
            # historical catalogue has been rewritten to match the worktree.
            migration = {
                "porota-deploy-v2-promote.yml": ("porota-deploy-v2-promote-production.yml", 367852515),
                "porota-rootless-host.yml": ("porota-rootless-host-production.yml", 418814242),
                "rc6-paper-rearm.yml": ("rc6-paper-rearm-production.yml", 401188487),
            }
            self.assertEqual(authority.PRODUCTION_PATH_MIGRATION, migration)
            self.assertTrue(set(migration) <= set(authority.COMPACT_CATALOG))
            effective = (set(authority.COMPACT_CATALOG) - set(migration)) | {
                target for target, _ in migration.values()} | {
                    authority.SECURITY_METADATA_NAME, authority.CONTROL_CANARY_NAME,
                    "rc6-security-local-provider-binding-readonly.yml", authority.NEW_KEY_PROBE_NAME, authority.DIRECT_NAMESPACE_NAME} | set(authority.ATTESTED_KEY_CATALOG) | diagnostic
            self.assertEqual(len(effective), 15 + len(diagnostic))
            self.assertEqual(paths, {".github/workflows/" + name for name in effective})
            self.assertFalse(paths & {".github/workflows/" + name for name in migration})
            self.assertEqual(receipt["remote_exclusivity"], "NO_VERIFICADO")
            self.assertFalse(receipt["automatic_go"])
            return
        selected = {path: jobs for rows in g.WORKFLOW_CATALOG.values()
                    for path, (_, jobs) in rows.items() if any(v[0] != "NOT_SELECTED" for v in jobs.values())}
        self.assertEqual(paths, set(selected))
        holds = 0
        for path, jobs in selected.items():
            raw = (root / path).read_bytes()
            g.validate_workflow(raw, jobs, path)
            g.validate_bridge_event_authority(path, raw)
            if path in g.BRIDGE_DORMANT_DIAGNOSTICS:
                transformed_doc = yaml.safe_load(raw)
                events = transformed_doc[True]
                self.assertIn("workflow_dispatch", events)
                self.assertLessEqual(set(events), {"workflow_dispatch", "schedule"})
                self.assertFalse(set(events) & {"pull_request", "push"}, path)
                pin = g.WORKFLOW_CATALOG["base"][path][0]
                history = os.environ.get("RC6_CONTROL_HISTORICAL_ROOT")
                original = ((Path(history) / path).read_bytes() if history else
                            subprocess.check_output(["git", "cat-file", "blob", pin], cwd=root))
                self.assertEqual(g.git_blob_sha(original), pin, path)
                original_doc = yaml.safe_load(original)
                self.assertEqual(events, {event: config for event, config in
                                           original_doc[True].items()
                                           if event not in {"pull_request", "push"}}, path)
                # Independently compare entire YAML documents after removing
                # only the reviewed event keys and replacing job-level if.
                original_doc[True] = events
                for name in jobs:
                    original_doc["jobs"][name]["if"] = False
                self.assertEqual(original_doc, transformed_doc, path)
            for job, (disposition, _, _) in jobs.items():
                if g.workflow_job_is_held(path, disposition):
                    self.assertTrue(g.literal_job_hold(raw, job), (path, job))
                    holds += 1
        self.assertEqual(holds, 66)
        self.assertEqual(len(selected), 36)
        watchdog = yaml.safe_load((root / g.WATCHDOG).read_text())
        self.assertEqual(watchdog["permissions"]["issues"], "read")
        self.assertEqual(watchdog["jobs"]["check-and-report"]["env"]["NOTIFY_REQUESTED"], "false")

    def test_historical_workflow_nodes_are_exact_and_no_current_prefix_is_hidden(self):
        from scripts import rc6_main_ci_scope as scope
        from types import SimpleNamespace
        import json
        nodes = scope._HISTORICAL_WORKFLOW_CASES
        self.assertEqual(len(nodes), 95)
        self.assertEqual(len(set(nodes)), 95)
        original = scope._ORIGINAL_HISTORICAL_WORKFLOW_CASES
        self.assertEqual(len(set(original)), 104)
        whole = set(original) - set(nodes)
        self.assertEqual(len(whole), 9)
        self.assertTrue(all(n.split("::", 1)[0] in scope._COLLISION_HISTORICAL_MODULES
                            for n in whole))
        manifest = json.loads((Path(__file__).resolve().parents[1] /
                               ".github/control-ci-scopes.json").read_text())
        self.assertEqual(manifest["historical_workflow_contracts"], list(original))
        suffix = SimpleNamespace(nodeid=nodes[0] + "_other_test")
        items = [SimpleNamespace(nodeid=n) for n in nodes] + [suffix]
        observed = []
        config = SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: observed.extend(items)))
        with patch.dict(os.environ, {"RC6_CONTROL_HISTORICAL_NODEIDS": json.dumps(list(nodes))}):
            scope.pytest_collection_modifyitems(config, items)
            self.assertEqual(items, [suffix])
            self.assertEqual([i.nodeid for i in observed], list(nodes))
            with self.assertRaisesRegex(ValueError, "HISTORICAL_NODE_COLLECTION_UNVERIFIED"):
                scope.pytest_collection_modifyitems(config, [suffix])
        with patch.dict(os.environ, {"RC6_CONTROL_HISTORICAL_NODEIDS": json.dumps(list(nodes[1:]))}):
            with self.assertRaisesRegex(ValueError, "HISTORICAL_NODE_COLLECTION_UNVERIFIED"):
                scope.pytest_collection_modifyitems(config, [SimpleNamespace(nodeid=n) for n in nodes])

    def test_bridge_only_partition_verifies_every_old_static_node_and_exact_source(self):
        from scripts import rc6_main_ci_scope as scope
        nodes = scope._HISTORICAL_WORKFLOW_CASES
        files = {}
        for node in nodes:
            path, *parts = node.split("::")
            if len(parts) == 2:
                files.setdefault(path, {}).setdefault(parts[0], []).append(parts[1])
            else:
                files.setdefault(path, {}).setdefault(None, []).append(parts[0])
        with tempfile.TemporaryDirectory() as scratch:
            root, old = Path(scratch) / "current", Path(scratch) / "old"
            for path, definitions in files.items():
                code = ""
                for cls, methods in definitions.items():
                    if cls:
                        code += f"class {cls}:\n"
                    for method in methods:
                        code += f"{'    ' if cls else ''}def {method}(): pass\n"
                for base in (root, old):
                    target = base / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(code)
            policy = root / "ops/policy/porota-policy.yaml"
            policy.parent.mkdir(parents=True)
            policy.write_text("deployment:\n  release_authority_state: SOURCE_BRIDGE_HOLD\n  canonical_release_ref: null\n")
            pins = {name: (digest, digest) for name in scope._MIXED_CONTROL_SOURCE_PINS if name in files
                    for digest in [hashlib.sha256((old / name).read_bytes()).hexdigest()]}
            hold = "deployment:\n  release_authority_state: SOURCE_BRIDGE_HOLD\n  canonical_release_ref: null\n"
            configured = "deployment:\n  release_authority_state: CONFIGURED_MAIN\n  canonical_release_ref: main\n"
            managed = configured + "  release_provenance_mode: GITHUB_MANAGED_V1\n"
            # The same exact historical nodes remain historical on both reviewed
            # source stages; their result grants no admission or runtime authority.
            # This synthetic fixture must explicitly bind the additive A386
            # pair too, without changing the production two-sided pin.
            a386_path = "tests/test_rc6_a386_schedule_canary.py"
            self.assertIn(a386_path, files)
            a386_digest = hashlib.sha256((old / a386_path).read_bytes()).hexdigest()
            with patch.object(scope, "_MIXED_CONTROL_SOURCE_PINS", pins), \
                    patch.object(scope, "_A386_MIXED_CONTROL_SOURCE_PIN", (a386_digest, a386_digest)):
                for source_policy in (hold, managed):
                    policy.write_text(source_policy)
                    with self.subTest(policy=source_policy):
                        self.assertEqual(scope.historical_workflow_cases(root, old, list(files)), nodes)
                altered = root / nodes[0].split("::")[0]
                original = altered.read_bytes()
                altered.write_bytes(original + b"# drift")
                for source_policy in (hold, managed):
                    policy.write_text(source_policy)
                    with self.subTest(drift=source_policy):
                        with self.assertRaisesRegex(ValueError, "HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED"):
                            scope.historical_workflow_cases(root, old, list(files))
                altered.write_bytes(original)
                a386 = root / a386_path
                a386_original = a386.read_bytes()
                a386.write_bytes(a386_original + b"# A386 drift")
                for source_policy in (hold, managed):
                    policy.write_text(source_policy)
                    with self.subTest(a386_drift=source_policy):
                        with self.assertRaisesRegex(ValueError, "HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED"):
                            scope.historical_workflow_cases(root, old, list(files))
                a386.write_bytes(a386_original)
                for source_policy in (configured, configured + "  release_provenance_mode: UNKNOWN\n"):
                    policy.write_text(source_policy)
                    with self.subTest(legacy=source_policy):
                        with self.assertRaisesRegex(ValueError, "CONFIGURED_MAIN_TEST_MIGRATION_REQUIRED"):
                            scope.historical_workflow_cases(root, old, list(files))
                for source_policy in (hold.replace("null", "main"),
                                      hold + "  release_provenance_mode: GITHUB_MANAGED_V1\n",
                                      managed.replace("canonical_release_ref: main", "canonical_release_ref: other"),
                                      managed.replace("CONFIGURED_MAIN", "UNKNOWN")):
                    policy.write_text(source_policy)
                    with self.subTest(invalid=source_policy):
                        with self.assertRaisesRegex(ValueError, "HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED"):
                            scope.historical_workflow_cases(root, old, list(files))
                policy.write_text(managed)
                with self.assertRaisesRegex(ValueError, "HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED"):
                    scope.historical_workflow_cases(root, old, list(files)[1:])

    def test_both_exact_partitions_exec_and_historical_node_accounting(self):
        from scripts import rc6_main_ci_scope as scope
        nodes = scope._HISTORICAL_WORKFLOW_CASES
        root, old = Path("/active"), Path("/historical")
        with patch.object(scope, "classify", return_value="APPLICATION"), \
             patch.object(scope, "control_scope_inventory", return_value=(["current"], ["historical"])), \
             patch.object(scope, "historical_workflow_cases", return_value=nodes), \
             patch.object(scope, "_run_control_suite", side_effect=[41, 500]) as run:
            self.assertEqual(scope.run_control_tests(root, old), 541)
            self.assertEqual(run.call_args_list[0].args, (old, ["historical"] + list(nodes)))
            self.assertEqual(run.call_args_list[1].kwargs["moved"], nodes)


class SameRunControlProvenanceTests(unittest.TestCase):
    """Offline REST/ZIP contract fixtures, never a release or a live issuer."""

    def fixture(self, *, plan=None, counts=None, plan_bytes=None):
        import io
        import zipfile
        from scripts import rc6_dual_suite_plan as dual
        if plan is None:
            plan = {"schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
                    "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
                    "application_partition_activated": False, "automatic_go": False,
                    "historical_commit": dual.HISTORY, "historical_tree": dual.HISTORY_TREE,
                    "future_control": {"current_modules": ["tests/test_current.py"],
                                       "historical_modules": ["tests/test_history.py"],
                                       "historical_exact_nodes": [],
                                       "historical_whole_module_nodes": ["tests/test_history.py::test_whole"]}}
        counts = counts or {"HISTORICAL": 7, "CURRENT": 7}
        expected = {"repository": dual.REPO, "workflow_path": ".github/workflows/porota-predeploy-v2.yml",
                    "candidate_sha": "c" * 40, "candidate_tree_sha": "d" * 40,
                    "run_id": 712, "run_attempt": 3}
        def content(path, raw):
            sha = g.git_blob_sha(raw)
            return {"path": path, "name": path.rsplit("/", 1)[-1], "type": "file",
                    "encoding": "base64", "size": len(raw), "sha": sha,
                    "content": base64.b64encode(raw).decode()}
        # A reviewed workflow fixture only, no real GitHub workflow activated.
        workflow = b"name: Porota Predeploy V2\n# offline reviewed identity fixture\n"
        src = content(expected["workflow_path"], workflow)
        trust = {"main_sha": "a" * 40, "main_tree_sha": "b" * 40, "workflow_id": 18,
                 "workflow_blob_sha": src["sha"], "workflow_sha256": hashlib.sha256(workflow).hexdigest(),
                 "plan_sha256": dual.canonical_digest(plan), "consumer_job_id": 44}
        receipt = {**expected, "schema": "rc6.control-ci-partition.v1",
                   "plan_sha256": trust["plan_sha256"], "automatic_go": False,
                   "artifact_admission": False, "partitions": []}
        for phase in ("HISTORICAL", "CURRENT"):
            history = phase == "HISTORICAL"
            receipt["partitions"].append({
                "phase": phase, "source_sha": dual.HISTORY if history else expected["candidate_sha"],
                "source_tree_sha": dual.HISTORY_TREE if history else expected["candidate_tree_sha"],
                "scope_sha256": dual._scope_digest(plan, phase),
                "collected": counts[phase], "executed": counts[phase],
                "failed": 0, "errors": 0, "skipped": 0, "collected_nodeids_sha256": "1" * 64,
                "executed_nodeids_sha256": "1" * 64, "status": "PASS"})
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("rc6-control-ci-partition.json", json.dumps(receipt))
        zipped = archive.getvalue()
        repo = {"full_name": dual.REPO}
        def timestamp(minute):
            return f"2026-12-27T20:{minute:02d}:00Z"
        run = {"id": expected["run_id"], "run_attempt": expected["run_attempt"],
               "workflow_id": trust["workflow_id"], "name": "Porota Predeploy V2",
               "path": expected["workflow_path"] + "@refs/heads/main", "head_branch": "main",
               "head_sha": trust["main_sha"], "repository": repo, "head_repository": repo,
               "event": "workflow_dispatch", "status": "in_progress", "conclusion": None,
               "created_at": timestamp(0), "run_started_at": timestamp(1), "updated_at": timestamp(11)}
        jobs = []
        for identity, name, start, end in (
            (41, "Historical control evidence", 2, 3),
            (42, "Current control evidence", 4, 5),
            (43, "Independent control receipt issuer", 6, 9),
            (44, "Exact artifact predeploy gate", 10, None),
        ):
            jobs.append({"id": identity, "name": name, "run_id": run["id"],
                         "run_attempt": run["run_attempt"], "head_sha": run["head_sha"],
                         "status": "completed" if end else "in_progress",
                         "conclusion": "success" if end else None,
                         "started_at": timestamp(start), "completed_at": timestamp(end) if end else None})
        for job, phase in zip(jobs, ("HISTORICAL", "CURRENT", "ISSUER")):
            job["steps"] = [{"name": name, "number": number, "status": "completed", "conclusion": "success"}
                            for number, name in enumerate(dual.CONTROL_REQUIRED_STEPS[phase], 1)]
        art = {"id": 991, "name": f"rc6-control-ci-partition-712-3-{expected['candidate_sha']}",
               "expired": False, "size_in_bytes": len(zipped), "digest": "sha256:" + hashlib.sha256(zipped).hexdigest(),
               "workflow_run": {"id": run["id"], "head_sha": run["head_sha"]},
               "created_at": timestamp(7), "updated_at": timestamp(8)}
        prefix = f"/repos/{dual.REPO}"
        rp = f"{prefix}/actions/runs/{run['id']}"
        ap = f"{rp}/attempts/{run['run_attempt']}"
        data = {
            rp: run, ap: deepcopy(run), ap + "/jobs?per_page=100": {"total_count": 4, "jobs": jobs},
            prefix + "/git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": trust["main_sha"]}},
            f"{prefix}/actions/workflows/{trust['workflow_id']}": {"id": trust["workflow_id"],
                         "path": expected["workflow_path"], "name": run["name"], "state": "active"},
            f"{prefix}/git/commits/{trust['main_sha']}": {"sha": trust["main_sha"], "tree": {"sha": trust["main_tree_sha"]}},
            f"{prefix}/git/commits/{expected['candidate_sha']}": {"sha": expected["candidate_sha"],
                                                                   "tree": {"sha": expected["candidate_tree_sha"]}},
            f"{prefix}/contents/{expected['workflow_path']}?ref={trust['main_sha']}": src,
            f"{prefix}/contents/{dual.POLICY}?ref={expected['candidate_sha']}": content(dual.POLICY, plan_bytes if plan_bytes is not None else json.dumps(plan).encode()),
            rp + "/artifacts?per_page=100": {"total_count": 1, "artifacts": [deepcopy(art)]},
            f"{prefix}/actions/artifacts/{art['id']}": art}
        class Client:
            def __init__(self):
                self.data, self.raw, self.calls, self.zip_calls = data, zipped, [], []
                self.race = None
            def get_json(self, path):
                if path in self.calls and self.race == path:
                    changed = deepcopy(self.data[path])
                    changed["drift"] = True
                    return changed
                self.calls.append(path)
                return deepcopy(self.data[path])
            def get_zip(self, identity):
                self.zip_calls.append(identity)
                if identity != art["id"]:
                    raise AssertionError("unexpected artifact")
                return self.raw
        return plan, expected, trust, Client(), rp, ap, prefix

    def verify(self, fixture):
        from scripts import rc6_dual_suite_plan as dual
        plan, expected, trust, client, *_ = fixture
        return dual.verify_same_run_control_provenance(client, plan=plan, expected=expected, trust=trust)

    def test_same_run_metadata_and_bytes_match_never_release_authority(self):
        fixture = self.fixture()
        result = self.verify(fixture)
        self.assertEqual(result["status"], "SAME_RUN_REST_AND_BYTES_MATCH_ONLY")
        self.assertEqual(result["control_job_ids"], {"HISTORICAL": 41, "CURRENT": 42, "ISSUER": 43})
        self.assertEqual(result["artifact_id"], 991)
        self.assertEqual(fixture[3].zip_calls, [991])
        for key in ("application_exclusions_activated", "artifact_admission", "runtime_authority",
                    "automatic_go", "release_authority", "physical_custody_certified"):
            self.assertIs(result[key], False)
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        from scripts import rc6_dual_suite_plan as dual
        self.assertTrue(dual.release_receipt_blocked(Path(__file__).resolve().parents[1]))

    def test_same_run_rejects_remote_identity_and_temporal_substitutions(self):
        from scripts import rc6_dual_suite_plan as dual
        cases = (
            ("run", "run_attempt", 2), ("run", "head_branch", "legacy"),
            ("run", "path", ".github/workflows/fake.yml"), ("run", "event", "pull_request"),
            ("run", "head_sha", "e"*40), ("run", "workflow_id", True),
            ("run", "status", "completed"), ("attempt", "run_attempt", 1),
            ("attempt", "head_sha", "e"*40), ("attempt", "run_started_at", "2026-12-27T20:08:00Z"),
            ("job", "run_attempt", 1), ("job", "conclusion", "skipped"),
            ("job", "id", 42), ("job", "head_sha", "e"*40), ("job", "steps", []),
            ("issuer", "steps", [{"name": "Verify independent control evidence", "number": 1,
                                   "status": "completed", "conclusion": "skipped"}]),
            ("issuer", "started_at", "2026-12-27T20:04:00Z"),
            ("consumer", "started_at", "2026-12-27T20:08:00Z"),
            ("consumer", "id", 48),
            ("artifact", "created_at", "2026-12-27T20:05:00Z"),
            ("artifact", "expired", True), ("artifact", "digest", "sha256:" + "a"*64),
            ("main", "object", {"type": "commit", "sha": "e"*40}),
            ("workflow", "state", "disabled_manually"),
            ("source", "content", "YQ=="),
            ("candidate", "tree", {"sha": "f"*40}),
            ("plan", "content", "e30="),
        )
        for role, key, value in cases:
            with self.subTest(role=role, key=key, value=value):
                f = self.fixture()
                plan, expected, trust, client, rp, ap, prefix = f
                jobs = client.data[ap + "/jobs?per_page=100"]["jobs"]
                paths = {
                    "run": rp, "attempt": ap, "artifact": prefix + "/actions/artifacts/991",
                    "main": prefix + "/git/ref/heads/main",
                    "workflow": prefix + "/actions/workflows/18",
                    "source": f"{prefix}/contents/{expected['workflow_path']}?ref={trust['main_sha']}",
                    "candidate": f"{prefix}/git/commits/{expected['candidate_sha']}",
                    "plan": f"{prefix}/contents/{dual.POLICY}?ref={expected['candidate_sha']}",
                }
                row = ({"job": jobs[0], "issuer": jobs[2], "consumer": jobs[3]}[role]
                       if role in ("job", "issuer", "consumer") else client.data[paths[role]])
                row[key] = value
                with self.assertRaises(dual.PartitionHold):
                    self.verify(f)
                self.assertEqual(client.zip_calls, [])

    def test_same_run_rejects_artifact_ambiguity_tampering_and_rest_race(self):
        from scripts import rc6_dual_suite_plan as dual
        f = self.fixture()
        client, rp = f[3], f[4]
        listing = client.data[rp + "/artifacts?per_page=100"]
        listing["total_count"] += 1
        listing["artifacts"].append(dict(listing["artifacts"][0], id=992))
        with self.assertRaises(dual.PartitionHold):
            self.verify(f)
        self.assertEqual(client.zip_calls, [])
        f = self.fixture()
        f[3].raw += b"tampered"
        with self.assertRaisesRegex(dual.PartitionHold, "ZIP"):
            self.verify(f)
        f = self.fixture()
        f[3].race = f[4]
        with self.assertRaisesRegex(dual.PartitionHold, "REST_RACE"):
            self.verify(f)

    def test_same_run_rejects_plan_or_trusted_pin_supplied_by_candidate(self):
        from scripts import rc6_dual_suite_plan as dual
        for key, value in (("plan_sha256", "f"*64), ("workflow_blob_sha", "f"*40),
                           ("workflow_sha256", "f"*64), ("main_tree_sha", "f"*40)):
            f = self.fixture()
            f[2][key] = value
            with self.subTest(key=key), self.assertRaises(dual.PartitionHold):
                self.verify(f)
            self.assertEqual(f[3].zip_calls, [])

    def test_same_run_rejects_resealed_receipt_substitutions_and_zip_framing(self):
        import io
        import zipfile
        from scripts import rc6_dual_suite_plan as dual
        transforms = (
            lambda r: dict(r, run_attempt=2),
            lambda r: dict(r, candidate_tree_sha="e"*40),
            lambda r: dict(r, automatic_go=True),
            lambda r: dict(r, artifact_admission=True),
            lambda r: dict(r, partitions=[dict(r["partitions"][0], skipped=1), r["partitions"][1]]),
            lambda r: dict(r, partitions=[dict(r["partitions"][0], collected=8), r["partitions"][1]]),
            lambda r: dict(r, partitions=[dict(r["partitions"][0], scope_sha256="e"*64), r["partitions"][1]]),
            lambda r: dict(r, partitions=r["partitions"][::-1]),
        )
        for mode in range(len(transforms) + 4):
            with self.subTest(mode=mode):
                f = self.fixture()
                client, rp, prefix = f[3], f[4], f[6]
                with zipfile.ZipFile(io.BytesIO(client.raw)) as z:
                    receipt = json.loads(z.read(dual.CONTROL_RECEIPT_FILENAME))
                data = json.dumps(transforms[mode](receipt) if mode < len(transforms) else receipt)
                if mode == len(transforms):
                    data = '{"automatic_go":true,' + data[1:]  # duplicate key, even if same final value
                target = io.BytesIO()
                with zipfile.ZipFile(target, "w") as z:
                    z.writestr(dual.CONTROL_RECEIPT_FILENAME if mode != len(transforms) + 1 else
                               "../rc6-control-ci-partition.json", data)
                    if mode == len(transforms) + 2:
                        z.writestr("extra.txt", "extra")
                client.raw = target.getvalue()
                if mode == len(transforms) + 3:
                    client.raw += b"unclaimed bytes"
                # Even if a replacement were resealed with internally
                # agreeing REST list + detail, shape/framing cannot pass.
                updated = {"size_in_bytes": len(client.raw), "digest": "sha256:" + hashlib.sha256(client.raw).hexdigest()}
                client.data[prefix + "/actions/artifacts/991"].update(updated)
                client.data[rp + "/artifacts?per_page=100"]["artifacts"][0].update(updated)
                with self.assertRaises(dual.PartitionHold):
                    self.verify(f)
                self.assertEqual(client.zip_calls, [991])

    def test_same_run_exact_real_plan_rejects_impossible_denominators_and_null_digest(self):
        import io
        import zipfile
        from scripts import rc6_dual_suite_plan as dual

        # Use the exact reviewed candidate's actual plan bytes, not a
        # miniature plan or an inferred count of real pytest execution.
        plan_bytes = (Path(__file__).resolve().parents[1] / dual.POLICY).read_bytes()
        plan = dual.strict_json(plan_bytes)
        scope = plan["future_control"]
        explicit = set(scope["historical_exact_nodes"]) | set(scope["historical_whole_module_nodes"])
        historical_min = len(explicit) + len(set(scope["historical_modules"]) - {
            node.split("::", 1)[0] for node in explicit})
        current_min = len(set(scope["current_modules"]))
        self.assertEqual((historical_min, current_min), (120, 78))
        counts = {"HISTORICAL": historical_min, "CURRENT": current_min}
        positive = self.fixture(plan=plan, counts=counts, plan_bytes=plan_bytes)
        # Exact lower bounds only: even a shape match must never certify trust.
        self.assertEqual(self.verify(positive)["status"], "SAME_RUN_REST_AND_BYTES_MATCH_ONLY")
        cases = (("HISTORICAL", 1), ("HISTORICAL", historical_min - 1),
                 ("CURRENT", 1), ("CURRENT", current_min - 1),
                 ("HISTORICAL", 100_001), ("CURRENT", 100_001),
                 ("HISTORICAL", None), ("CURRENT", None))
        for phase, count in cases:
            with self.subTest(phase=phase, count=count):
                f = self.fixture(plan=plan, counts=counts, plan_bytes=plan_bytes)
                client, rp, prefix = f[3], f[4], f[6]
                with zipfile.ZipFile(io.BytesIO(client.raw)) as archive:
                    receipt = json.loads(archive.read(dual.CONTROL_RECEIPT_FILENAME))
                part = next(p for p in receipt["partitions"] if p["phase"] == phase)
                if count is None:
                    part.update(collected_nodeids_sha256="0" * 64, executed_nodeids_sha256="0" * 64)
                else:
                    part.update(collected=count, executed=count)
                target = io.BytesIO()
                with zipfile.ZipFile(target, "w") as archive:
                    archive.writestr(dual.CONTROL_RECEIPT_FILENAME, json.dumps(receipt))
                # Both authenticated REST projections agree with the new raw
                # ZIP; these contradictions are within the receipt itself.
                client.raw = target.getvalue()
                updated = {"size_in_bytes": len(client.raw), "digest": "sha256:" + hashlib.sha256(client.raw).hexdigest()}
                client.data[prefix + "/actions/artifacts/991"].update(updated)
                client.data[rp + "/artifacts?per_page=100"]["artifacts"][0].update(updated)
                with self.assertRaisesRegex(dual.PartitionHold, "PARTITION_RED"):
                    self.verify(f)
                self.assertEqual(client.zip_calls, [991])


class SameRunControlTopologyV2Tests(unittest.TestCase):
    """Source-only six-role topology; no live API or custody claims."""

    def fixture(self):
        from scripts import rc6_dual_suite_plan as dual
        roles = (
            ("COLLECTOR", "Independent control collection", 51,
             ("Collect exact historical control partition", "Collect exact current control partition",
              "Seal independent collection pair", "Upload immutable collection evidence")),
            ("CUSTODIAN", "Independent collection custody", 52,
             ("Verify immutable collection evidence", "Pin independent collection anchor",
              "Publish immutable collection anchor")),
            ("EXECUTOR", "Independent control execution", 53,
             ("Run exact historical control partition", "Run exact current control partition",
              "Seal exact control execution pair", "Upload immutable execution evidence")),
            ("ISSUER", "Independent control receipt issuer", 54,
             ("Verify independent control evidence", "Upload immutable same-run control receipt")),
            ("CONSUMER", "Exact artifact predeploy gate", 55, ()),
            ("SUMMARY", "RC6 required release evidence (offhost)", 56, ()),
        )
        plan = {"historical_commit": dual.HISTORY, "historical_tree": dual.HISTORY_TREE}
        expected = {"repository": dual.REPO, "workflow_path": dual.CONTROL_WORKFLOW,
                    "candidate_sha": "c"*40, "candidate_tree_sha": "d"*40,
                    "run_id": 712, "run_attempt": 1}
        trust = {"schema": "rc6.control-topology-trust.v2", "identity": deepcopy(expected),
                 "main_sha": "a"*40, "main_tree_sha": "b"*40, "workflow_id": 18,
                 "workflow_blob_sha": "e"*40, "workflow_sha256": "f"*64,
                 "plan_sha256": dual.canonical_digest(plan),
                 "role_job_ids": {role: job_id for role, name, job_id, steps in roles}}
        keys=("control-collector","collection-custodian","control-executor","control-issuer",
              "artifact-gate","release-evidence-required")
        workflow={"name":"Porota Predeploy V2","on":{"workflow_dispatch":{}},"jobs":{}}
        for i,((role,name,job_id,steps),job_key) in enumerate(zip(roles,keys)):
            essential=steps or (("Verify immutable same-run control receipt",) if role=="CONSUMER"
                                else ("Require the evidence appropriate to the verified change",))
            job={"name":name,"runs-on":"ubuntu-24.04",
                 "steps":[{"name":step,"run":"echo synthetic fixture"} for step in essential]}
            if i:job["needs"]=keys[i-1]
            if role=="SUMMARY":job["if"]="${{ always() }}"
            workflow["jobs"][job_key]=job
        workflow_source=json.dumps(workflow,sort_keys=True).encode()
        trust["workflow_blob_sha"]=g.git_blob_sha(workflow_source)
        trust["workflow_sha256"]=hashlib.sha256(workflow_source).hexdigest()
        def stamp(minute):
            return f"2026-12-27T20:{minute:02d}:00Z"
        repo = {"full_name": dual.REPO}
        run = {"id":712,"run_attempt":1,"workflow_id":18,"name":"Porota Predeploy V2",
               "path":dual.CONTROL_WORKFLOW+"@refs/heads/main","head_branch":"main",
               "head_sha":"a"*40,"repository":repo,"head_repository":repo,"event":"workflow_dispatch",
               "status":"in_progress","conclusion":None,"created_at":stamp(0),
               "run_started_at":stamp(1),"updated_at":stamp(12)}
        rows = []
        for i,(role,name,job_id,steps) in enumerate(roles):
            job = {"id":job_id,"name":name,"run_id":712,"run_attempt":1,
                   "head_sha":"a"*40,"workflow_name":"Porota Predeploy V2",
                   "status":"completed","conclusion":"success","started_at":stamp(2+2*i),
                   "completed_at":stamp(3+2*i),"steps":[{"name":step,"number":j,"status":"completed",
                     "conclusion":"success"} for j,step in enumerate(steps,1)]}
            if role=="CONSUMER":
                job.update(status="in_progress",conclusion=None,completed_at=None,
                           steps=[{"name":"Verify immutable same-run control receipt","number":1,
                                   "status":"in_progress","conclusion":None}])
            if role=="SUMMARY":
                job.update(status="queued",conclusion=None,started_at=None,completed_at=None,steps=[])
            rows.append(job)
        return {"plan":plan,"expected":expected,"trust":trust,"run":run,"attempt":deepcopy(run),
                "workflow_source":workflow_source,"jobs":{"total_count":6,"jobs":rows}}

    def verify(self, f):
        from scripts import rc6_dual_suite_plan as dual
        return dual.verify_same_run_topology_v2(**f)

    def test_topology_v2_exact_six_roles_and_pending_summary(self):
        f=self.fixture()
        result=self.verify(f)
        self.assertEqual(result["status"],"SAME_RUN_TOPOLOGY_V2_MATCH_ONLY")
        self.assertEqual(result["role_job_ids"],f["trust"]["role_job_ids"])
        self.assertEqual(result["summary_state"],"QUEUED_NOT_STARTED")
        self.assertEqual(result["trusted_provenance"],"NO_VERIFICADO")
        self.assertIs(result["source_workflow_bytes_match"],True)
        self.assertIs(result["source_workflow_graph_match"],True)
        for key in ("physical_custody_certified","release_authority","artifact_admission",
                    "application_exclusions_activated","runtime_authority","automatic_go",
                    "hosted_identity_verified","source_workflow_origin_authenticated","same_run_artifact_verified"):
            self.assertIs(result[key],False)
        # REST list order is not the dependency graph: chronology and roles
        # remain exact even when transport returns the rows in reverse order.
        f["jobs"]["jobs"].reverse()
        self.assertEqual(self.verify(f),result)

    def test_topology_v2_refuses_wrong_role_ids_counts_and_names(self):
        from scripts import rc6_dual_suite_plan as dual
        cases=(
            ("extra",lambda f:f["jobs"]["jobs"].append(dict(f["jobs"]["jobs"][0],id=91,name="extra"))),
            ("duplicate",lambda f:f["jobs"]["jobs"][1].update(id=51)),
            ("role_name_duplicate",lambda f:f["jobs"]["jobs"][1].update(name=f["jobs"]["jobs"][0]["name"])),
            ("role_swap",lambda f:(f["jobs"]["jobs"][0].update(id=52),f["jobs"]["jobs"][1].update(id=51))),
            ("missing_predecessor",lambda f:f["jobs"]["jobs"].pop(0)),
            ("reported_count",lambda f:f["jobs"].update(total_count=7)),
            ("renamed",lambda f:f["jobs"]["jobs"][1].update(name="Current control evidence")),
            ("missing_external_id",lambda f:f["trust"]["role_job_ids"].pop("SUMMARY")),
            ("self_asserted_id",lambda f:f["trust"]["role_job_ids"].update(EXECUTOR=54)),
            ("summary_id_drift",lambda f:f["jobs"]["jobs"][-1].update(id=57)),
            ("bool_id",lambda f:f["trust"]["role_job_ids"].update(EXECUTOR=True)),
        )
        for label,change in cases:
            with self.subTest(label=label):
                f=self.fixture();change(f)
                with self.assertRaises(dual.PartitionHold):self.verify(f)

    def test_topology_v2_rejects_replayed_or_substituted_run_source(self):
        from scripts import rc6_dual_suite_plan as dual
        for target,key,value in (
            ("run","id",713),("attempt","run_attempt",2),("run","head_sha","9"*40),
            ("run","head_branch","legacy"),("run","event","push"),("run","workflow_id",19),
            ("attempt","path",".github/workflows/other.yml"),("attempt","status","completed"),
            ("attempt","run_started_at","2026-12-27T20:02:00Z"),
            ("expected","candidate_sha","1"*40),("expected","run_id",714),
            ("trust","schema","rc6.control-topology-trust.v1"),("trust","plan_sha256","1"*64),
        ):
            with self.subTest(target=target,key=key):
                f=self.fixture();f[target][key]=value
                with self.assertRaises(dual.PartitionHold):self.verify(f)
        for key,value in (("run_id",713),("run_attempt",2),("head_sha","9"*40),("workflow_name","other")):
            with self.subTest(job=key):
                f=self.fixture();f["jobs"]["jobs"][2][key]=value
                with self.assertRaises(dual.PartitionHold):self.verify(f)
        f=self.fixture()
        # Self-consistent rerun is still outside the first-attempt contract.
        f["expected"]["run_attempt"]=f["trust"]["identity"]["run_attempt"]=2
        f["run"]["run_attempt"]=f["attempt"]["run_attempt"]=2
        for job in f["jobs"]["jobs"]:job["run_attempt"]=2
        with self.assertRaisesRegex(dual.PartitionHold,"FIRST_ATTEMPT"):self.verify(f)

    def test_topology_v2_rejects_permuted_chronology_and_essential_steps(self):
        from scripts import rc6_dual_suite_plan as dual
        f=self.fixture();rows=f["jobs"]["jobs"]
        rows[0]["started_at"],rows[1]["started_at"]=rows[1]["started_at"],rows[0]["started_at"]
        with self.assertRaisesRegex(dual.PartitionHold,"JOB_WINDOW"):self.verify(f)
        for index in range(4):
            for mutation in ("overlap","reordered","missing","skipped","duplicate"):
                with self.subTest(role=index,mutation=mutation):
                    f=self.fixture();rows=f["jobs"]["jobs"];job=rows[index];steps=job["steps"]
                    if mutation=="overlap":
                        job["started_at"]=f["attempt"]["run_started_at"] if index==0 else rows[index-1]["completed_at"]
                    elif mutation=="reordered":steps[0]["number"],steps[1]["number"]=steps[1]["number"],steps[0]["number"]
                    elif mutation=="missing":steps.pop()
                    elif mutation=="skipped":steps[0]["conclusion"]="skipped"
                    else:steps.append(deepcopy(steps[0]))
                    with self.assertRaises(dual.PartitionHold):self.verify(f)

    def test_topology_v2_summary_absent_only_preconsumer_with_exact_source_graph(self):
        from scripts import rc6_dual_suite_plan as dual
        f=self.fixture();f["jobs"]["jobs"].pop();f["jobs"]["total_count"]=5
        # A previously pinned/observed summary disappearing is not pending.
        with self.assertRaisesRegex(dual.PartitionHold,"EXTERNAL_JOB_PINS"):self.verify(f)
        del f["trust"]["role_job_ids"]["SUMMARY"]
        result=self.verify(f)
        self.assertEqual(result["summary_state"],"NOT_YET_MATERIALIZED")
        self.assertEqual(set(result["role_job_ids"]),{"COLLECTOR","CUSTODIAN","EXECUTOR","ISSUER","CONSUMER"})
        self.assertIs(result["release_authority"],False)
        f["jobs"]["jobs"].pop(0);f["jobs"]["total_count"]=4
        with self.assertRaisesRegex(dual.PartitionHold,"JOB_SET"):self.verify(f)

    def test_topology_v2_summary_visible_skipped_or_started_is_hold(self):
        from scripts import rc6_dual_suite_plan as dual
        for mutation,reason in (
            ({"status":"completed","conclusion":"skipped"},"SUMMARY_SKIPPED"),
            ({"status":"in_progress"},"SUMMARY_NOT_PENDING"),
            ({"status":"waiting"},"SUMMARY_NOT_PENDING"),
            ({"started_at":"2026-12-27T20:10:00Z"},"SUMMARY_NOT_PENDING"),
            ({"completed_at":"2026-12-27T20:10:00Z"},"SUMMARY_NOT_PENDING"),
            ({"conclusion":"success"},"SUMMARY_NOT_PENDING"),
            ({"steps": [{"name":"unexpected","status":"in_progress"}]},"SUMMARY_NOT_PENDING"),
        ):
            with self.subTest(mutation=mutation):
                f=self.fixture();f["jobs"]["jobs"][-1].update(mutation)
                with self.assertRaisesRegex(dual.PartitionHold,reason):self.verify(f)
        f=self.fixture();f["jobs"]["jobs"][-1].pop("started_at")
        with self.assertRaisesRegex(dual.PartitionHold,"SUMMARY_NOT_PENDING"):self.verify(f)

    def test_topology_v2_requires_active_exact_consumer_gate_before_candidate(self):
        from scripts import rc6_dual_suite_plan as dual
        for mutation in (
            {"status":"completed","conclusion":"success"},
            {"started_at":"2026-12-27T20:09:00Z"},
            {"completed_at":"2026-12-27T20:12:00Z"},
            {"steps":[]},
            {"steps":[{"name":"Build candidate exactly once","number":1,"status":"in_progress","conclusion":None}]},
            {"steps":[{"name":"Verify immutable same-run control receipt","number":1,"status":"completed","conclusion":"success"}]},
            {"steps":[{"name":"Verify immutable same-run control receipt","number":1,"status":"in_progress","conclusion":None},
                      {"name":"Build candidate exactly once","number":2,"status":"completed","conclusion":"success"}]},
        ):
            with self.subTest(mutation=mutation):
                f=self.fixture();f["jobs"]["jobs"][-2].update(mutation)
                with self.assertRaisesRegex(dual.PartitionHold,"CONSUMER"):self.verify(f)


    def test_topology_v2_source_graph_independently_pinned_exact_dag(self):
        from scripts import rc6_dual_suite_plan as dual
        f=self.fixture();f["workflow_source"]+=b" "
        with self.assertRaisesRegex(dual.PartitionHold,"WORKFLOW_PIN"):self.verify(f)
        cases=(
            lambda w:w["jobs"]["release-evidence-required"].update(needs="control-issuer"),
            lambda w:w["jobs"]["release-evidence-required"].update({"if":"false"}),
            lambda w:w["jobs"]["control-executor"].update(needs="control-collector"),
            lambda w:w["jobs"]["control-executor"].update(strategy={"matrix":{"x":[1,2]}}),
            lambda w:w["jobs"]["control-executor"].update(uses="other/workflow"),
            lambda w:w["jobs"].pop("release-evidence-required"),
            lambda w:w["jobs"].update({"extra":{}}),
            lambda w:w["on"].update(push={}),
            lambda w:w["jobs"]["control-collector"]["steps"].reverse(),
        )
        for i,change in enumerate(cases):
            with self.subTest(i=i):
                f=self.fixture();doc=json.loads(f["workflow_source"]);change(doc)
                # Even matching external byte pins cannot change topology.
                raw=json.dumps(doc,sort_keys=True).encode()
                f["workflow_source"]=raw
                f["trust"]["workflow_blob_sha"]=g.git_blob_sha(raw)
                f["trust"]["workflow_sha256"]=hashlib.sha256(raw).hexdigest()
                f["jobs"]["jobs"].pop();f["jobs"]["total_count"]=5
                del f["trust"]["role_job_ids"]["SUMMARY"]
                with self.assertRaisesRegex(dual.PartitionHold,"WORKFLOW"):self.verify(f)
        f=self.fixture()
        raw=f["workflow_source"].replace(b'"name": "Porota Predeploy V2"',b'"name": "ignored", "name": "Porota Predeploy V2"')
        f["workflow_source"]=raw;f["trust"]["workflow_blob_sha"]=g.git_blob_sha(raw)
        f["trust"]["workflow_sha256"]=hashlib.sha256(raw).hexdigest()
        with self.assertRaisesRegex(dual.PartitionHold,"WORKFLOW_AMBIGUOUS"):self.verify(f)

    def post_fixture(self):
        f=self.fixture();f["observation_phase"]="POST_CONSUMER"
        for row in (f["run"],f["attempt"]):
            row.update(status="completed",conclusion="success",updated_at="2026-12-27T20:14:00Z")
        consumer,summary=f["jobs"]["jobs"][-2:]
        consumer.update(status="completed",conclusion="success",completed_at="2026-12-27T20:11:00Z")
        consumer["steps"][0].update(status="completed",conclusion="success")
        summary.update(status="completed",conclusion="success",started_at="2026-12-27T20:12:00Z",
                       completed_at="2026-12-27T20:13:00Z",
                       steps=[{"name":"Require the evidence appropriate to the verified change","number":1,
                               "status":"completed","conclusion":"success"}])
        return f

    def test_topology_v2_postconsumer_requires_complete_summary_success(self):
        from scripts import rc6_dual_suite_plan as dual
        result=self.verify(self.post_fixture())
        self.assertEqual(result["summary_state"],"COMPLETED_SUCCESS")
        self.assertEqual(result["observation_phase"],"POST_CONSUMER")
        self.assertIs(result["release_authority"],False)
        f=self.post_fixture();f["jobs"]["jobs"].pop();f["jobs"]["total_count"]=5
        with self.assertRaisesRegex(dual.PartitionHold,"SUMMARY_ABSENT"):self.verify(f)
        for mutation in (
            {"status":"queued","conclusion":None},{"conclusion":"skipped"},
            {"started_at":"2026-12-27T20:11:00Z"},{"steps":[]},
            {"steps":[{"name":"Require the evidence appropriate to the verified change","number":1,
                       "status":"completed","conclusion":"skipped"}]},
        ):
            with self.subTest(mutation=mutation):
                f=self.post_fixture();f["jobs"]["jobs"][-1].update(mutation)
                with self.assertRaises(dual.PartitionHold):self.verify(f)


# PRE_CONSUMER V2 immutable issuer receipt regressions; existing independent control scope.
import io
import stat
import zipfile
import pytest
from scripts import rc6_dual_suite_plan as dual

def preconsumer_content(path, raw):
    return {"type": "file", "name": path.rsplit("/", 1)[-1], "path": path,
            "encoding": "base64", "size": len(raw), "sha": g.git_blob_sha(raw),
            "content": base64.b64encode(raw).decode()}


def preconsumer_fixture(*, summary=True, same_main=False, exact_plan=False):
    # Reuse the established synthetic V1 receipt and V2 six-role topology,
    # not a second set of hand-written role/scope expectations.
    kwargs = {}
    if exact_plan:
        raw = (Path(__file__).resolve().parents[1] / dual.POLICY).read_bytes()
        plan = dual.strict_json(raw)
        current, historical, moved, whole = dual.control_scope(plan, dual.canonical_digest(plan))
        covered = {dual.control_scope_node_parts(node)[0] for node in moved | whole}
        kwargs = dict(plan=plan, plan_bytes=raw,
                      counts={"HISTORICAL": len(moved | whole) + len(historical - covered),
                              "CURRENT": len(current)})
    plan, _, _, client, rp, old_ap, prefix = SameRunControlProvenanceTests().fixture(**kwargs)
    topo = SameRunControlTopologyV2Tests().fixture()
    expected, pins = topo["expected"], topo["trust"]
    pins["plan_sha256"] = dual.canonical_digest(plan)
    if same_main:
        expected.update(candidate_sha=pins["main_sha"], candidate_tree_sha=pins["main_tree_sha"])
        pins["identity"] = deepcopy(expected)
    if not summary:
        topo["jobs"]["jobs"].pop()
        topo["jobs"]["total_count"] -= 1
        del pins["role_job_ids"]["SUMMARY"]
    with zipfile.ZipFile(io.BytesIO(client.raw)) as z:
        receipt = json.loads(z.read(dual.CONTROL_RECEIPT_FILENAME))
    receipt.update(expected)
    for part in receipt["partitions"]:
        if part["phase"] == "CURRENT":
            part.update(source_sha=expected["candidate_sha"], source_tree_sha=expected["candidate_tree_sha"])
    ap = rp + "/attempts/1"
    listing_path = rp + "/artifacts?per_page=100"
    artifact_path = prefix + "/actions/artifacts/991"
    client.data[rp] = topo["run"]
    client.data[ap] = topo["attempt"]
    client.data[ap + "/jobs?per_page=100"] = topo["jobs"]
    del client.data[old_ap], client.data[old_ap + "/jobs?per_page=100"]
    client.data[prefix + "/contents/" + dual.CONTROL_WORKFLOW + "?ref=" + pins["main_sha"]] = preconsumer_content(
        dual.CONTROL_WORKFLOW, topo["workflow_source"])
    client.data[prefix + "/contents/" + dual.POLICY + "?ref=" + expected["candidate_sha"]] = preconsumer_content(
        dual.POLICY, json.dumps(plan).encode())
    art = client.data[artifact_path]
    art.update(name=f"rc6-control-ci-partition-712-1-{expected['candidate_sha']}",
               created_at="2026-12-27T20:08:20Z", updated_at="2026-12-27T20:08:40Z")
    trust = {"schema": "rc6.control-preconsumer-trust.v2", "topology": pins,
             "issuer_artifact": {"artifact_id": 991}}
    def reseal(raw=None, *, members=None):
        raw = json.dumps(receipt).encode() if raw is None else raw
        target = io.BytesIO()
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as z:
            if members is None:
                z.writestr(dual.CONTROL_RECEIPT_FILENAME, raw)
            else:
                members(z, raw)
        client.raw = target.getvalue()
        art.update(size_in_bytes=len(client.raw), digest="sha256:" + hashlib.sha256(client.raw).hexdigest())
        client.data[listing_path] = {"total_count": 1, "artifacts": [deepcopy(art)]}
        trust["issuer_artifact"].update(artifact_size_bytes=len(client.raw), artifact_digest=art["digest"],
                                        receipt_sha256=hashlib.sha256(raw).hexdigest())
    reseal()
    stream_calls = []
    def stream(identity, target, *, expected_size, max_bytes):
        stream_calls.append((identity, expected_size, max_bytes))
        target.write(client.get_zip(identity))
    client.download_zip_into = stream
    return dict(plan=plan, expected=expected, trust=trust, client=client, rp=rp, ap=ap, prefix=prefix,
                listing_path=listing_path, artifact_path=artifact_path, receipt=receipt, reseal=reseal,
                stream_calls=stream_calls)


def preconsumer_verify(f):
    return dual.verify_same_run_control_provenance_v2(
        f["client"], plan=f["plan"], expected=f["expected"], trust=f["trust"])


@pytest.mark.parametrize("summary,same_main", [(True,False), (False,False), (True,True)])
def test_v2_exact_preconsumer_bytes_only(summary,same_main):
    f = preconsumer_fixture(summary=summary, same_main=same_main)
    result = preconsumer_verify(f)
    assert result["schema"] == "rc6.control-preconsumer-provenance.v2"
    assert result["status"] == "SAME_RUN_TOPOLOGY_V2_REST_AND_RECEIPT_BYTES_MATCH_ONLY"
    assert result["archive_bytes_verified"] is True
    assert result["receipt_bytes_verified"] is True
    assert result["role_job_ids"] == f["trust"]["topology"]["role_job_ids"]
    assert result["summary_state"] == ("QUEUED_NOT_STARTED" if summary else "NOT_YET_MATERIALIZED")
    assert result["trusted_provenance"] == "NO_VERIFICADO"
    assert result["receipt_sha256"] == f["trust"]["issuer_artifact"]["receipt_sha256"]
    for key in ("same_run_artifact_verified", "hosted_identity_verified", "source_workflow_origin_authenticated",
                "physical_custody_certified", "release_authority", "artifact_admission",
                "application_exclusions_activated", "runtime_authority", "automatic_go"):
        assert result[key] is False
    assert f["stream_calls"] == [(991, len(f["client"].raw), dual.MAX_CONTROL_RECEIPT)]
    assert f["client"].zip_calls == [991]
    assert f["client"].calls[-3:] == [f["ap"], f["rp"], f["prefix"] + "/git/ref/heads/main"]


@pytest.mark.parametrize("mutation", ["issuer_pin", "role_pin", "digest_zero", "size_bool", "raw_sha_zero",
                                      "role_alias", "trust_extra", "attempt_two"])
def test_v2_external_pins_fail_before_zip(mutation):
    f = preconsumer_fixture()
    issuer = f["trust"]["issuer_artifact"]
    topo = f["trust"]["topology"]
    if mutation == "issuer_pin": issuer["artifact_id"] = 992
    elif mutation == "role_pin": topo["role_job_ids"]["ISSUER"] += 10
    elif mutation == "digest_zero": issuer["artifact_digest"] = "sha256:" + "0"*64
    elif mutation == "size_bool": issuer["artifact_size_bytes"] = True
    elif mutation == "raw_sha_zero": issuer["receipt_sha256"] = "0"*64
    elif mutation == "role_alias": topo["role_job_ids"]["CUSTODIAN"] = topo["role_job_ids"]["ISSUER"]
    elif mutation == "trust_extra": f["trust"]["other"] = True
    elif mutation == "attempt_two":
        f["expected"]["run_attempt"] = 2
        topo["identity"] = deepcopy(f["expected"])
    with pytest.raises(dual.PartitionHold):
        preconsumer_verify(f)
    assert not f["stream_calls"]


@pytest.mark.parametrize("mutation", ["list_run", "list_size_bool", "detail_head", "wrong_window", "duplicate",
                                      "expired", "not_active", "wrong_tree", "plan_changed",
                                      "role_step_skipped", "gate_complete", "main_drift", "workflow_source"])
def test_v2_rejects_rest_substitutions_before_zip(mutation):
    f = preconsumer_fixture()
    data = f["client"].data
    art, listed = data[f["artifact_path"]], data[f["listing_path"]]["artifacts"][0]
    jobs = data[f["ap"] + "/jobs?per_page=100"]["jobs"]
    if mutation == "list_run": listed["workflow_run"]["id"] = 713
    elif mutation == "list_size_bool": listed["size_in_bytes"] = True
    elif mutation == "detail_head": art["workflow_run"]["head_sha"] = f["expected"]["candidate_sha"]
    elif mutation == "wrong_window":
        art["created_at"] = listed["created_at"] = "2026-12-27T20:07:50Z"
    elif mutation == "duplicate":
        duplicate = deepcopy(listed)
        duplicate["id"] = 992
        data[f["listing_path"]]["artifacts"].append(duplicate)
        data[f["listing_path"]]["total_count"] += 1
    elif mutation == "expired": art["expired"] = listed["expired"] = True
    elif mutation == "not_active": data[f["prefix"] + "/actions/workflows/18"]["state"] = "disabled_manually"
    elif mutation == "wrong_tree": data[f["prefix"] + "/git/commits/" + f["expected"]["candidate_sha"]]["tree"]["sha"] = "e"*40
    elif mutation == "plan_changed":
        path = dual.POLICY
        data[f["prefix"] + "/contents/" + path + "?ref=" + f["expected"]["candidate_sha"]] = preconsumer_content(path,b"{}")
    elif mutation == "role_step_skipped": jobs[3]["steps"][1]["conclusion"] = "skipped"
    elif mutation == "gate_complete": jobs[4]["steps"][0].update(status="completed", conclusion="success")
    elif mutation == "main_drift": data[f["prefix"] + "/git/ref/heads/main"]["object"]["sha"] = "d"*40
    elif mutation == "workflow_source":
        path = dual.CONTROL_WORKFLOW
        data[f["prefix"] + "/contents/" + path + "?ref=" + f["trust"]["topology"]["main_sha"]] = preconsumer_content(path,b"{}")
    with pytest.raises(dual.PartitionHold):
        preconsumer_verify(f)
    assert not f["stream_calls"]


@pytest.mark.parametrize("mutation", ["bad_zip", "raw_pin", "duplicate_json", "extra_member", "symlink",
                                      "receipt_identity", "receipt_skips", "receipt_admission"])
def test_v2_rejects_zip_and_receipt_substitutions(mutation):
    f = preconsumer_fixture()
    if mutation == "bad_zip": f["client"].raw = f["client"].raw[:-1] + b"x"
    elif mutation == "raw_pin": f["trust"]["issuer_artifact"]["receipt_sha256"] = "e"*64
    elif mutation == "duplicate_json":
        raw = json.dumps(f["receipt"]).encode()
        f["reseal"](raw[:-1] + b',"automatic_go":false}')
    elif mutation == "extra_member":
        def members(z, raw):
            z.writestr(dual.CONTROL_RECEIPT_FILENAME,raw)
            z.writestr("extra.json", b"{}")
        f["reseal"](members=members)
    elif mutation == "symlink":
        def members(z, raw):
            item = zipfile.ZipInfo(dual.CONTROL_RECEIPT_FILENAME)
            item.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(item,raw)
        f["reseal"](members=members)
    elif mutation == "receipt_identity":
        f["receipt"]["candidate_sha"] = "a"*40
        f["reseal"]()
    elif mutation == "receipt_skips":
        f["receipt"]["partitions"][0]["skipped"] = 1
        f["reseal"]()
    elif mutation == "receipt_admission":
        f["receipt"]["artifact_admission"] = True
        f["reseal"]()
    with pytest.raises(dual.PartitionHold):
        preconsumer_verify(f)
    assert len(f["stream_calls"]) == 1


@pytest.mark.parametrize("target", ["run", "attempt", "jobs", "artifact", "listing", "main", "type", "alias"])
def test_v2_reobservation_rejects_drift(target):
    f = preconsumer_fixture()
    client = f["client"]
    paths = {"run": f["rp"], "attempt":f["ap"], "jobs": f["ap"] + "/jobs?per_page=100",
             "artifact": f["artifact_path"],"listing": f["listing_path"],
             "main": f["prefix"] + "/git/ref/heads/main"}
    if target in paths:
        client.race = paths[target]
    else:
        real_get = client.get_json
        real_stream = client.download_zip_into
        if target == "alias":
            # Fake clients can return the same mapping object and mutate it
            # mid-fetch. Re-observation must compare an immutable snapshot.
            client.get_json = lambda path: client.data[path]
        def stream(*a,**kw):
            real_stream(*a,**kw)
            if target == "type":
                client.data[f["rp"]]["run_attempt"] = True
            else:
                client.data[f["rp"]]["updated_at"] = "2026-12-27T20:13:00Z"
        client.download_zip_into = stream
    with pytest.raises(dual.PartitionHold, match="REST_RACE"):
        preconsumer_verify(f)
    assert len(f["stream_calls"]) == 1


def test_v2_real_plan_receipt_denominator_shape_only():
    f = preconsumer_fixture(exact_plan=True)
    # Exact real scope lower bounds, *not* observed pytest counts or custody.
    assert preconsumer_verify(f)["physical_custody_certified"] is False
    f = preconsumer_fixture(exact_plan=True)
    part = f["receipt"]["partitions"][1]
    part["collected"] -= 1
    part["executed"] -= 1
    f["reseal"]()
    with pytest.raises(dual.PartitionHold, match="PARTITION_RED"):
        preconsumer_verify(f)


@pytest.mark.parametrize("mutation", ["oversize", "truncated", "no_r163_stream"])
def test_v2_rejects_stream_size_or_missing_transport(mutation):
    f = preconsumer_fixture()
    client = f["client"]
    if mutation == "no_r163_stream":
        del client.download_zip_into
    else:
        original = client.raw
        client.raw = original[:1] if mutation == "truncated" else original + b"x"*dual.MAX_CONTROL_RECEIPT
    with pytest.raises(dual.PartitionHold):
        preconsumer_verify(f)
    # V2 must never silently fall back to the V1 get_zip contract.
    if mutation == "no_r163_stream":
        assert client.zip_calls == []


# Documentary held role-handshake regressions; no physical attestation.
from scripts import rc6_control_role_key_handshake as h


def role_handshake_encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def role_handshake_content(path, raw):
    return {"type":"file","name":path.rsplit("/",1)[-1],"path":path,
            "encoding":"base64","size":len(raw),
            "sha":hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest(),
            "content":base64.b64encode(raw).decode()}


def role_handshake_fixture():
    plan = {"purpose":"fictional-synthetic-only"}
    identity = {"repository":h.REPO,"repository_id":h.REPO_ID,"main_sha":"a"*40,
                "main_tree_sha":"b"*40,"candidate_sha":"c"*40,"candidate_tree_sha":"d"*40,
                "plan_sha256":hashlib.sha256(role_handshake_encoded(plan)).hexdigest(),"run_id":712,"run_attempt":1}
    ids={role:51+i for i,role in enumerate(h.ROLES)}
    names={role:"Hypothetical caller / "+role for role in h.ROLES}
    wf={"name":h.WORKFLOW_NAME,"on":{"workflow_dispatch":{}},"jobs":{}}
    sources={}
    for role in h.ROLES:
        job={"name":"Synthetic "+role,"uses":"./"+h.ROLE_PATHS[role]}
        if h.NEEDS[role]:job["needs"]=[r.lower() for r in h.NEEDS[role]]
        if role=="SUMMARY": job["if"]="${{ always() }}"
        wf["jobs"][role.lower()]=job
        steps=[{"name":name,"run":"echo synthetic"} for name in h.STEPS[role]]
        if role=="SUMMARY": steps[-1]["run"]="exit 79"
        source={"name":"Synthetic "+role,"on":{"workflow_call":{}},"jobs":{
            "role":{"name":"Synthetic "+role,"runs-on":"ubuntu-26.04","steps":steps}}}
        raw=role_handshake_encoded(source)
        sources[h.ROLE_PATHS[role]]=role_handshake_content(h.ROLE_PATHS[role],raw)
    raw=role_handshake_encoded(wf)
    sources[h.WORKFLOW_PATH]=role_handshake_content(h.WORKFLOW_PATH,raw)
    trust={"schema":h.TRUST_SCHEMA,"identity":deepcopy(identity),"workflow_id":18,
           "role_job_ids":ids,"role_job_names":names,"source_pins":{
               path:{"blob_sha":row["sha"],"sha256":hashlib.sha256(base64.b64decode(row["content"])).hexdigest()}
               for path,row in sources.items()}}
    def stamp(t):
        return f"2026-12-28T13:{t//60:02d}:{t%60:02d}Z"
    repo={"full_name":h.REPO,"id":h.REPO_ID}
    actor={"login":h.OWNER,"id":h.OWNER_ID}
    run={"id":712,"run_attempt":1,"workflow_id":18,"name":h.WORKFLOW_NAME,
         "path":h.WORKFLOW_PATH+"@refs/heads/main","head_sha":identity["main_sha"],
         "head_branch":"main","event":"workflow_dispatch","repository":repo,"head_repository":repo,
         "actor":actor,"triggering_actor":actor,"status":"completed","conclusion":"failure",
         "created_at":stamp(0),"run_started_at":stamp(1),"updated_at":stamp(70)}
    times={
        "COLLECTOR":(2,18,[(8,13),(14,17)]),
        "CUSTODIAN":(3,34,[(4,6),(19,23),(29,33)]),
        "EXECUTOR":(19,49,[(20,22),(35,41),(44,48)]),
        "ISSUER":(35,60,[(36,38),(50,54),(55,59)]),
        "CONSUMER":(61,65,[(62,64)]),
        "SUMMARY":(66,69,[(67,68)]),
    }
    rows=[]
    for role,(start,end,windows) in times.items():
        result="failure" if role=="SUMMARY" else "success"
        rows.append({"id":ids[role],"name":names[role],"run_id":712,"run_attempt":1,
                     "head_sha":identity["main_sha"],"status":"completed","conclusion":result,
                     "started_at":stamp(start),"completed_at":stamp(end),
                     "steps":[{"name":step,"number":i+1,"status":"completed","conclusion":result,
                               "started_at":stamp(begin),"completed_at":stamp(done)}
                              for i,(step,(begin,done)) in enumerate(zip(h.STEPS[role],windows))]})
    subjects={}; claims={}
    def subject(role,kind,fields,at):
        name=h.subject_name(role,kind)
        value={"schema":h.SUBJECT_SCHEMA,"purpose":h.PURPOSE,"identity":deepcopy(identity),
               "role":role,"role_job_id":ids[role],"kind":kind,
               "role_workflow_path":h.ROLE_PATHS[role],**fields}
        raw=role_handshake_encoded(value)
        subjects[name]=raw
        claims[name]={"schema":h.CLAIM_SCHEMA,"signature_state":"NO_VERIFICADO",
                      "subject_name":name,"subject_sha256":hashlib.sha256(raw).hexdigest(),
                      "signer_workflow":h.REPO+"/"+h.ROLE_PATHS[role],
                      "signer_digest":identity["main_sha"],"source_repository":h.REPO,
                      "source_repository_id":h.REPO_ID,"source_ref":"refs/heads/main",
                      "source_digest":identity["main_sha"],"caller_workflow":h.REPO+"/"+h.WORKFLOW_PATH,
                      "run_invocation_uri":f"https://github.com/{h.REPO}/actions/runs/712/attempts/1",
                      "oidc_issuer":"https://token.actions.githubusercontent.com",
                      "runner_environment":"github-hosted","claimed_at":stamp(at)}
    for i,role in enumerate(h.KEY_ROLES):
        # Arbitrary public fixture bytes, never actual X25519 keys.
        keys={ph:bytes([20+2*i+j])*32 for j,ph in enumerate(h.PHASES)}
        subject(role,"KEY_READY",{"public_fixture_keys":{ph:{"hex":raw.hex(),
                    "sha256":hashlib.sha256(raw).hexdigest()} for ph,raw in keys.items()}},
                times[role][2][0][1])
    previous=None
    for i,role in enumerate(h.PRODUCERS):
        recipient=h.NEXT[role]
        recipient_sha=(hashlib.sha256(subjects[h.subject_name(recipient,"KEY_READY")]).hexdigest()
                       if recipient else None)
        subject(role,"PUBLISHED_FIXTURE",{"recipient_role":recipient,"recipient_key_subject_sha256":recipient_sha,
                 "predecessor_subject_sha256":previous,"fixture_payload_sha256":str(i+1)*64},
                times[role][2][-1][1])
        previous=hashlib.sha256(subjects[h.subject_name(role,"PUBLISHED_FIXTURE")]).hexdigest()
    trust["subject_pins"]={name:hashlib.sha256(value).hexdigest() for name,value in subjects.items()}
    obs={"sources":sources,"main_ref":{"ref":"refs/heads/main","object":{"type":"commit","sha":identity["main_sha"]}},
         "main_commit":{"sha":identity["main_sha"],"tree":{"sha":identity["main_tree_sha"]}},
         "candidate_commit":{"sha":identity["candidate_sha"],"tree":{"sha":identity["candidate_tree_sha"]}},
         "plan_source":role_handshake_content(h.dual.POLICY,role_handshake_encoded(plan)),
         "workflow":{"id":18,"path":h.WORKFLOW_PATH,"name":h.WORKFLOW_NAME,"state":"active"},
         "run":run,"attempt":deepcopy(run),"jobs":{"total_count":6,"jobs":rows},
         "subjects":subjects,"signer_claims":claims}
    return identity,trust,obs


def role_handshake_verify(f):
    identity,trust,obs=f
    return h.compare_role_key_handshake(expected=identity,trust=trust,observed=obs)


def role_handshake_resign_documentarily(f,name,mutator):
    _,trust,obs=f
    value=json.loads(obs["subjects"][name])
    mutator(value)
    raw=role_handshake_encoded(value)
    obs["subjects"][name]=raw
    obs["signer_claims"][name]["subject_sha256"]=hashlib.sha256(raw).hexdigest()
    # Deliberately replace the separate synthetic expectation so semantic
    # substitutions reach deeper checks. This never emulates real trust.
    trust["subject_pins"][name]=hashlib.sha256(raw).hexdigest()


def role_handshake_replace_source(f,path,mutator):
    _,trust,obs=f
    value=json.loads(base64.b64decode(obs["sources"][path]["content"]))
    mutator(value)
    raw=role_handshake_encoded(value)
    obs["sources"][path]=role_handshake_content(path,raw)
    trust["source_pins"][path]={"blob_sha":obs["sources"][path]["sha"],"sha256":hashlib.sha256(raw).hexdigest()}


def test_exact_synthetic_overlap_documentary_only():
    result=role_handshake_verify(role_handshake_fixture())
    assert result["status"]=="SYNTHETIC_ROLE_KEY_HANDSHAKE_DOCUMENTARY_MATCH_ONLY"
    assert result["observed_maximum_role_overlap"]==2
    assert result["source_bytes_match"] and result["processing_windows_match"]
    assert result["claimed_signer_subject_fields_match"]
    assert result["trusted_provenance"]=="NO_VERIFICADO"
    for key in ("attestation_signature_verified","attestation_origin_authenticated","numeric_job_certificate_verified",
                "artifact_zip_verified","recipient_key_authenticity_verified","physical_custody_certified",
                "hosted_identity_verified","candidate_execution_verified","online_key_admission","release_authority",
                "artifact_admission","runtime_authority","automatic_go"):
        assert result[key] is False


@pytest.mark.parametrize("mutation",["rerun","run_sha","run_actor","workflow_id","main_drift","tree","plan",
                                    "role_alias","job_alias","job_name","job_count","job_attempt","summary_green",
                                    "consumer_early","key_late","process_early","executor_early","issuer_early",
                                    "step_skipped","step_duplicate","key_step_absent","third_overlap"])
def test_rejects_wrong_source_attempt_and_chronology(mutation):
    f=role_handshake_fixture(); identity,trust,obs=f; jobs=obs["jobs"]["jobs"]
    if mutation=="rerun": obs["run"]["run_attempt"]=2
    elif mutation=="run_sha": obs["run"]["head_sha"]="f"*40
    elif mutation=="run_actor": obs["attempt"]["actor"]={"login":"other","id":9}
    elif mutation=="workflow_id": obs["run"]["workflow_id"]=999
    elif mutation=="main_drift": obs["main_ref"]["object"]["sha"]="e"*40
    elif mutation=="tree": obs["candidate_commit"]["tree"]["sha"]="e"*40
    elif mutation=="plan": obs["plan_source"]=role_handshake_content(h.dual.POLICY,b"{}")
    elif mutation=="role_alias": trust["role_job_ids"]["ISSUER"]=trust["role_job_ids"]["EXECUTOR"]
    elif mutation=="job_alias": jobs[3]["id"]=jobs[2]["id"]
    elif mutation=="job_name": jobs[3]["name"]="claimed issuer"
    elif mutation=="job_count": obs["jobs"]["total_count"]=7
    elif mutation=="job_attempt": jobs[0]["run_attempt"]=True
    elif mutation=="summary_green": jobs[-1]["conclusion"]="success"
    elif mutation=="consumer_early": jobs[4]["started_at"]="2026-12-28T13:00:59Z"
    elif mutation=="key_late": jobs[2]["steps"][0]["completed_at"]="2026-12-28T13:00:32Z"
    elif mutation=="process_early": jobs[1]["steps"][1]["started_at"]="2026-12-28T13:00:17Z"
    elif mutation=="executor_early": jobs[2]["started_at"]="2026-12-28T13:00:17Z"
    elif mutation=="issuer_early": jobs[3]["started_at"]="2026-12-28T13:00:33Z"
    elif mutation=="step_skipped": jobs[3]["steps"][0]["conclusion"]="skipped"
    elif mutation=="step_duplicate": jobs[1]["steps"].append(deepcopy(jobs[1]["steps"][0]))
    elif mutation=="key_step_absent": jobs[1]["steps"].pop(0)
    elif mutation=="third_overlap": jobs[2]["started_at"]="2026-12-28T13:00:04Z"
    with pytest.raises(h.HandshakeHold): role_handshake_verify(f)


@pytest.mark.parametrize("mutation",["bad_source_bytes","wrong_needs","role_workflow_alias","summary_no_hold",
                                    "wrong_reusable_trigger","wrong_runner","extra_role"])
def test_source_pins_and_proposed_graph(mutation):
    f=role_handshake_fixture(); _,_,obs=f
    if mutation=="bad_source_bytes": obs["sources"][h.WORKFLOW_PATH]["sha"]="1"*40
    elif mutation=="wrong_needs": role_handshake_replace_source(f,h.WORKFLOW_PATH,lambda v:v["jobs"]["executor"].update(needs=["custodian"]))
    elif mutation=="role_workflow_alias": role_handshake_replace_source(f,h.WORKFLOW_PATH,lambda v:v["jobs"]["custodian"].update(uses="./"+h.ROLE_PATHS["EXECUTOR"]))
    elif mutation=="summary_no_hold": role_handshake_replace_source(f,h.ROLE_PATHS["SUMMARY"],lambda v:v["jobs"]["role"]["steps"][-1].update(run="echo GO"))
    elif mutation=="wrong_reusable_trigger": role_handshake_replace_source(f,h.ROLE_PATHS["CUSTODIAN"],lambda v:v.update(on={"workflow_dispatch":{}}))
    elif mutation=="wrong_runner": role_handshake_replace_source(f,h.ROLE_PATHS["EXECUTOR"],lambda v:v["jobs"]["role"].update(**{"runs-on":"self-hosted"}))
    elif mutation=="extra_role": role_handshake_replace_source(f,h.WORKFLOW_PATH,lambda v:v["jobs"].update(extra=v["jobs"]["collector"]))
    with pytest.raises(h.HandshakeHold):role_handshake_verify(f)


@pytest.mark.parametrize("mutation",["name_time_only","signature_claimed","wrong_signer","wrong_signer_digest","wrong_run",
                                    "wrong_attempt","wrong_ref","wrong_source","wrong_oidc","selfhosted","wrong_subject",
                                    "wrong_subject_name","claim_outside_step","numeric_job_proof","missing_claim","extra_claim"])
def test_reject_attestation_claim_substitutions_never_authenticate(mutation):
    f=role_handshake_fixture(); _,_,obs=f
    name=h.subject_name("CUSTODIAN","KEY_READY"); claim=obs["signer_claims"][name]
    if mutation=="name_time_only": obs["signer_claims"][name]={"subject_name":name,"claimed_at":claim["claimed_at"]}
    elif mutation=="signature_claimed": claim["signature_state"]="VERIFIED"
    elif mutation=="wrong_signer": claim["signer_workflow"]=h.REPO+"/"+h.ROLE_PATHS["EXECUTOR"]
    elif mutation=="wrong_signer_digest": claim["signer_digest"]="e"*40
    elif mutation=="wrong_run": claim["run_invocation_uri"]=claim["run_invocation_uri"].replace("/712/","/713/")
    elif mutation=="wrong_attempt": claim["run_invocation_uri"]=claim["run_invocation_uri"].replace("/attempts/1","/attempts/2")
    elif mutation=="wrong_ref": claim["source_ref"]="refs/heads/other"
    elif mutation=="wrong_source": claim["source_digest"]="e"*40
    elif mutation=="wrong_oidc": claim["oidc_issuer"]="https://evil.invalid"
    elif mutation=="selfhosted": claim["runner_environment"]="self-hosted"
    elif mutation=="wrong_subject": claim["subject_sha256"]="e"*64
    elif mutation=="wrong_subject_name": claim["subject_name"]="another"
    elif mutation=="claim_outside_step": claim["claimed_at"]="2026-12-28T13:00:08Z"
    elif mutation=="numeric_job_proof": claim["check_run_id"]=52
    elif mutation=="missing_claim": del obs["signer_claims"][name]
    elif mutation=="extra_claim": obs["signer_claims"]["extra"]=deepcopy(claim)
    with pytest.raises(h.HandshakeHold):role_handshake_verify(f)


@pytest.mark.parametrize("mutation",["private_extra","key_digest","zero_key","duplicate_key","wrong_role_job",
                                    "wrong_candidate","key_recipient_hash","predecessor_hash","fixture_go","malformed"])
def test_reject_subject_rebinding_even_when_claim_digest_resealed(mutation):
    f=role_handshake_fixture();_,_,obs=f
    name=h.subject_name("CUSTODIAN","KEY_READY")
    if mutation=="private_extra": role_handshake_resign_documentarily(f,name,lambda v:v.update(private_key="never"))
    elif mutation=="key_digest": role_handshake_resign_documentarily(f,name,lambda v:v["public_fixture_keys"]["HISTORICAL"].update(sha256="e"*64))
    elif mutation=="zero_key":
        raw=bytes(32)
        role_handshake_resign_documentarily(f,name,lambda v:v["public_fixture_keys"]["HISTORICAL"].update(hex=raw.hex(),sha256=hashlib.sha256(raw).hexdigest()))
    elif mutation=="duplicate_key":
        role_handshake_resign_documentarily(f,name,lambda v:v["public_fixture_keys"].update(CURRENT=deepcopy(v["public_fixture_keys"]["HISTORICAL"])))
    elif mutation=="wrong_role_job": role_handshake_resign_documentarily(f,name,lambda v:v.update(role_job_id=53))
    elif mutation=="wrong_candidate": role_handshake_resign_documentarily(f,name,lambda v:v["identity"].update(candidate_sha="e"*40))
    elif mutation=="key_recipient_hash":
        name=h.subject_name("COLLECTOR","PUBLISHED_FIXTURE")
        role_handshake_resign_documentarily(f,name,lambda v:v.update(recipient_key_subject_sha256="e"*64))
    elif mutation=="predecessor_hash":
        name=h.subject_name("EXECUTOR","PUBLISHED_FIXTURE")
        role_handshake_resign_documentarily(f,name,lambda v:v.update(predecessor_subject_sha256="e"*64))
    elif mutation=="fixture_go": role_handshake_resign_documentarily(f,name,lambda v:v.update(automatic_go=True))
    elif mutation=="malformed":
        raw=obs["subjects"][name][:-1]+b',"role":"CUSTODIAN"}'
        obs["subjects"][name]=raw
        obs["signer_claims"][name]["subject_sha256"]=hashlib.sha256(raw).hexdigest()
        f[1]["subject_pins"][name]=hashlib.sha256(raw).hexdigest()
    with pytest.raises(h.HandshakeHold):role_handshake_verify(f)



def test_claim_digest_self_computed_from_substituted_key_is_not_separate_pin():
    f=role_handshake_fixture(); _,trust,obs=f
    name=h.subject_name("CUSTODIAN","KEY_READY")
    original=trust["subject_pins"][name]
    key=bytes([222])*32
    role_handshake_resign_documentarily(f,name,lambda v:v["public_fixture_keys"]["HISTORICAL"].update(
        hex=key.hex(),sha256=hashlib.sha256(key).hexdigest()))
    trust["subject_pins"][name]=original
    with pytest.raises(h.HandshakeHold,match="SUBJECT_PIN"):
        role_handshake_verify(f)


@pytest.mark.parametrize("raw", [b"jobs: [", b"on: &x [workflow_call]\njobs: *x", b"name: a\nname: b"])
def test_malformed_yaml_fails_sanitized_even_if_new_fixture_pin_matches(raw):
    f=role_handshake_fixture();_,trust,obs=f
    path=h.WORKFLOW_PATH
    obs["sources"][path]=role_handshake_content(path,raw)
    trust["source_pins"][path]={"blob_sha":obs["sources"][path]["sha"],"sha256":hashlib.sha256(raw).hexdigest()}
    with pytest.raises(h.HandshakeHold):
        role_handshake_verify(f)

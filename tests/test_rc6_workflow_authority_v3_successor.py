"""Actual-source and adversarial static workflow inventory regression tests."""
import base64
import json
import hashlib
import zlib
from pathlib import Path
import shutil

import pytest
import yaml

from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
PROMOTE = "porota-deploy-v2-promote-production.yml"
PREDEPLOY = "porota-predeploy-v2.yml"
ROOTLESS = "porota-rootless-host-production.yml"
REARM = "rc6-paper-rearm-production.yml"
LOCAL_BINDING = "rc6-security-local-provider-binding-readonly.yml"
LOCAL_EXTENSION = "source_hold_local_provider_binding_revision_20261227"

# Last exact protected-main HOLD tree. These saved bytes are data, never
# imported or run. Pin each decoded member independently of fixture metadata.
_HOLD_FIXTURE = ROOT / "tests/fixtures/rc6_github_managed_predecessor_20261228.json"
_HOLD_FILES = {
    'scripts/porota_actions_host.py': (85011, "d9e85d107f3c18df45355f8524200230dc95042fb403050af30fb548b08d64bf"),
    'tests/test_porota_actions_host.py': (86718, "426a7963642317c0199ecabff4dc2d2798bc002bb024964472b907fc86849948"),
    'tests/test_rc6_trader_bounded_postflight.py': (13273, "533712d11d2a10b2ae44c30edc517ac739b7212f1b60dc6145a600b9a4a28186"),
    "scripts/rc6_trader_bounded_postflight.py": (32708, "29d145d34c2e328091996e1218543c9aeacf0c2a3fbdf092fcc92efb355b0d65"),
    "scripts/rc6_dashboard_playwright_postdeploy.py": (117268, "5255331ff1f7b580e70387fd74f7c0ded84d62b9b96dfe8ddcd2b5944f654dc2"),
    "tests/test_rc6_302_dashboard_volume.py": (34199, "3fc1bb7a417a6abbd665f5317edae680703e824855fe5e8ee64832640532a5cb"),
    "tests/test_rc6_control_attested_key_canary.py": (23267, "ab53f0bc33f488698bd4e3ba50009e330cdf6c569180f11b1fa6ea34f1a40880"),
    ".github/workflows/porota-predeploy-v2.yml": (28693, "94e3ff5a844038b6f8a718a270f1d88297f8f44220cf675f725e83e860a50698"),
    ".github/workflows/porota-deploy-v2-promote-production.yml": (8498, "f00b69c972bf1cb19d80fce6ff163bf62360ca991cee4c942bed56bd01d0cd39"),
    "ops/policy/retired-workflows.json": (195526, "d6de0745dc1b8349b47ed595b721ded8002f87bdaa98e951fdd6f6594667579e"),
    "ops/policy/porota-policy.yaml": (7418, "e050dfe915c5c8e69696763eb63a9f5e07c9fd952088c318038e194e8bbf6645"),
    "scripts/rc6_dual_suite_plan.py": (70698, "9f906591bba956ef089b3ce78a4af5dbcea75baee7912f932406f8be4b97fe4b"),
    "tests/test_rc6_control_provenance_canary.py": (29359, "cfb224e6e067339e119931ce0f650c6f5e2e5665ea1601849acdb45fecfa5be6"),
}


def restore_exact_hold_fixture(destination):
    raw = _HOLD_FIXTURE.read_bytes()
    assert len(raw) <= 256 * 1024  # exact additional archived bounded source, not a runtime payload limit
    fixture = json.loads(raw)
    assert set(fixture) == {"schema", "commit", "tree", "files"}
    assert fixture["schema"] == "rc6.exact-hold-predecessor-fixture.v1"
    assert fixture["commit"] == "298ad896e289dfac82b5ed779e3a3e82cb1e1cad"
    assert fixture["tree"] == "2fa85d0508379d437a114bd63d8ec0bf859042f5"
    assert set(fixture["files"]) == set(_HOLD_FILES)
    for name, (size, expected_sha256) in _HOLD_FILES.items():
        row = fixture["files"][name]
        assert set(row) == {"size", "sha256", "zlib_base64"}
        assert (row["size"], row["sha256"]) == (size, expected_sha256)
        packed = base64.b64decode(row["zlib_base64"], validate=True)
        inflater = zlib.decompressobj()
        data = inflater.decompress(packed, size + 1)
        assert inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
        assert len(data) == size and hashlib.sha256(data).hexdigest() == expected_sha256
        (destination / name).write_bytes(data)


# Two predecessor files changed by V3 are independently pinned to the exact
# immutable V2 tree. Keep the original archived HOLD fixture untouched. These
# are test fixture bytes only, not an alternative current custody verifier.
_PRE_V3_FIXTURE = ROOT / "tests/fixtures/rc6_exact_pre_v3_legacy_fixture_20261231.json"
_PRE_V3_FILES = {
    ".github/workflows/ci.yml": (31782, "8176feff02f4c85076c384b8b42b093d06a69155644cfbcf952c674f30e807f2"),
    "tests/test_rc6_main_ci_scope.py": (89485, "62b3a9ab64280b800859631169fe79acb6994343a68199594e7458bb670b7517"),
}


def restore_exact_pre_v3_fixture(destination):
    raw = _PRE_V3_FIXTURE.read_bytes()
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("PRE_V3_FIXTURE_BYTES")
    fixture = json.loads(raw)
    if (set(fixture) != {"schema", "commit", "tree", "files"}
            or fixture["schema"] != "rc6.exact-pre-v3-fixture-source.v1"
            or fixture["commit"] != "22937d5d15ad3b5c02784cc2e286f34785234cf1"
            or fixture["tree"] != "6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
            or set(fixture["files"]) != set(_PRE_V3_FILES)):
        raise ValueError("PRE_V3_FIXTURE_IDENTITY")
    validated = {}
    for name, (size, expected_sha256) in _PRE_V3_FILES.items():
        row = fixture["files"][name]
        if (set(row) != {"size", "sha256", "zlib_base64"}
                or type(row["size"]) is not int
                or (row["size"], row["sha256"]) != (size, expected_sha256)):
            raise ValueError("PRE_V3_FIXTURE_PIN")
        inflater = zlib.decompressobj()
        data = inflater.decompress(base64.b64decode(row["zlib_base64"], validate=True), size + 1)
        if (not inflater.eof or inflater.unused_data or inflater.unconsumed_tail
                or len(data) != size or hashlib.sha256(data).hexdigest() != expected_sha256):
            raise ValueError("PRE_V3_FIXTURE_BYTES")
        validated[name] = data
    # Validate every member before writing either of the two fixed fixture paths.
    for name, data in validated.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


# Exact pre-P1/B4 main bytes, for the historical temporary fixture ONLY.
# Current-source checks still see ROOT; never change historical custody pins.
_PRE_P1_B4_FIXTURE = ROOT / "tests/fixtures/rc6_exact_pre_p1_b4_hold_fixture_20270101.json"
_PRE_P1_B4_FILES = {'scripts/porota_rootless_host.py': (177701, '1f580167cacd9d1dee251e3b797c2ccc17fff317d5cc75ccc4506286a140a630', '6f975081219692c20a1de8839fb2c618dce44c63'), 'tests/test_porota_rootless_host.py': (155297, 'b1d02c812226f88312bd3d4db4859568f4349e6f5ce4b56971d80ab0c4ce3bc8', '1c821c5c6cda460b89de7c5c6c5872a1997743b2')}


def restore_exact_pre_p1_b4_fixture(destination):
    with _PRE_P1_B4_FIXTURE.open("rb") as stream:
        raw = stream.read(256 * 1024 + 1)
    if not 0 < len(raw) <= 256 * 1024:
        raise ValueError("PRE_P1_B4_FIXTURE_SIZE")
    fixture = json.loads(raw)
    if (set(fixture) != {"schema", "commit", "tree", "files"}
            or fixture["schema"] != "rc6.exact-pre-p1-b4-hold-fixture-source.v1"
            or fixture["commit"] != "22937d5d15ad3b5c02784cc2e286f34785234cf1"
            or fixture["tree"] != "6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
            or set(fixture["files"]) != set(_PRE_P1_B4_FILES)):
        raise ValueError("PRE_P1_B4_FIXTURE_IDENTITY")
    validated = {}
    for name, (size, digest, blob) in _PRE_P1_B4_FILES.items():
        row = fixture["files"][name]
        if (set(row) != {"size", "sha256", "git_blob", "zlib_base64"}
                or type(row["size"]) is not int
                or (row["size"], row["sha256"], row["git_blob"]) != (size, digest, blob)):
            raise ValueError("PRE_P1_B4_FIXTURE_PIN")
        inflater = zlib.decompressobj()
        data = inflater.decompress(base64.b64decode(row["zlib_base64"], validate=True), size + 1)
        actual_blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if (not inflater.eof or inflater.unused_data or inflater.unconsumed_tail
                or len(data) != size or hashlib.sha256(data).hexdigest() != digest
                or actual_blob != blob):
            raise ValueError("PRE_P1_B4_FIXTURE_BYTES")
        validated[name] = data
    # Both fixed members must validate before either synthetic path is written.
    destination = Path(destination)
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("PRE_P1_B4_FIXTURE_DESTINATION")
    for name in validated:
        path = destination / name
        if (path.parent.is_symlink() or not path.parent.is_dir()
                or path.is_symlink() or not path.is_file()
                or path.stat().st_nlink != 1):
            raise ValueError("PRE_P1_B4_FIXTURE_DESTINATION")
    for name, data in validated.items():
        (destination / name).write_bytes(data)


def restore_exact_pre_inspect_fixture(destination):
    from scripts import rc6_managed_inspect_authority as inspection
    fixture_path = ROOT / "tests/fixtures/rc6_exact_pre_inspect_hold_tests_20270101.json"
    raw = fixture_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != "7bcff0c1536e8ce0e8ef126f2c37dda4c15c04cfed1213ad685de50dcadb7941":
        raise ValueError("PRE_INSPECT_FIXTURE_PIN")
    payload = json.loads(raw)
    expected = {p: pair[0] for p, pair in inspection.PAIRS.items() if p.startswith("tests/")}
    if set(payload["files"]) != set(expected):
        raise ValueError("PRE_INSPECT_FIXTURE_SCOPE")
    for path,pin in expected.items():
        row=payload["files"][path]
        inflater=zlib.decompressobj()
        data=inflater.decompress(base64.b64decode(row["zlib_base64"],validate=True),row["size"]+1)
        if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail or len(data)!=row["size"] or hashlib.sha256(data).hexdigest()!=pin:
            raise ValueError("PRE_INSPECT_FIXTURE_BYTES")
        (destination/path).write_bytes(data)
    workflow=(ROOT/inspection.FIXTURE).read_bytes()
    if hashlib.sha256(workflow).hexdigest()!=inspection.WORKFLOW_PREVIOUS_SHA256:
        raise ValueError("PRE_INSPECT_WORKFLOW_BYTES")
    (destination/inspection.WORKFLOW).write_bytes(workflow)


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / guard.WORKFLOWS
    shutil.copytree(ROOT / guard.WORKFLOWS, work)
    shutil.copyfile(ROOT / ".github/dependabot.yml", tmp_path / ".github/dependabot.yml")
    policy = tmp_path / "ops/policy"
    policy.mkdir(parents=True)
    for name in ("retired-workflows.json", "porota-policy.yaml"):
        shutil.copyfile(ROOT / "ops/policy" / name, policy / name)
    (tmp_path / "scripts").mkdir()
    for path in guard.SOURCE_HOLD_FIXTURE_FILES:
        destination = tmp_path / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, destination)
    # Managed source is tested independently below. Every historical negative
    # still runs against exact predecessor HOLD bytes, not YAML regenerated
    # by flipping booleans or removing the current authority controls.
    restore_exact_hold_fixture(tmp_path)
    restore_exact_pre_v3_fixture(tmp_path)
    restore_exact_pre_p1_b4_fixture(tmp_path)
    restore_exact_pre_inspect_fixture(tmp_path)
    # The historical HOLD catalogue has no V3 actor or custody row. Remove
    # only the one successor workflow from this synthetic temporary tree.
    (tmp_path / guard.ancestor_boundary_v3.WORKFLOW).unlink(missing_ok=True)
    # Archived exact old Predeploy and manifest restored above. Only modern
    # managed fixture copies the successor source inventories: the prior HOLD
    # verifier does not bind these successor-only paths.
    for path in (*guard.MANAGED_SCHEDULE_DIAGNOSTIC_NEW_SOURCE,
                 *guard.MANAGED_SCHEDULE_DIAGNOSTIC_PRIOR_SOURCE,
                 *[p for p in guard.fci_namespace_authority.SOURCE_FILES if p.startswith("scripts/rc6_fci_namespace_")],
                 "tests/test_rc6_fci_namespace_diagnostic.py",
                 guard.fci_namespace_authority.WORKFLOW,
                 *guard.fci_namespace_authority_v2.NEW_PATHS,
                 *guard.current_metadata_broad_authority.NEW_PATHS,
                 *guard.fci_promote6_namespace_authority.NEW_PATHS,
                 *guard.ancestor_metadata_authority.NEW_PATHS,
                 *guard.ancestor_catalog_custody.NEW_PINS,
                 *guard.ancestor_pre_repair_authority.NEW_PATHS,
                 *guard.pre_repair_catalog_custody.NEW_PINS,
                 *guard.ancestor_pre_repair_authority_v2.NEW_PATHS,
                 *guard.pre_repair_v2_custody.NEW_PINS,
                 guard.a386_custody.MODULE, guard.a386_custody.REGRESSION,
                 guard.fci_namespace_authority_v2.PLAN):
        (tmp_path/path).unlink(missing_ok=True)
    # This is the exact historical HOLD fixture, not the new managed catalogue.
    # The newly introduced workflow and source paths did not exist in HOLD.
    for path in (*guard.PRECLAIM_NEW_FILES, *guard.ACCESS_NEW_FILES, guard.ACCESS_ARCHIVE):
        (tmp_path / path).unlink(missing_ok=True)
    return tmp_path


def edit(repo, name, update):
    path = repo / guard.WORKFLOWS / name
    doc = guard._yaml(path)
    update(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return path


def policy_stage(repo, stage, ref):
    path = repo / "ops/policy/porota-policy.yaml"
    doc = guard._yaml(path)
    doc["deployment"].update(release_authority_state=stage, canonical_release_ref=ref)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))


def check_red(repo, code):
    with pytest.raises(guard.WorkflowAuthorityRed, match=code):
        guard.verify(repo)


def test_exact_real_source_catalog():
    evidence = guard.verify(ROOT)
    current = json.loads((ROOT / "ops/policy/retired-workflows.json").read_text())
    if guard.ANCESTOR_BOUNDARY_V3_REVISION in current:
        # Exactly one independently sealed V3 actor; the preceding catalogue
        # stays pinned at 22. Source custody does not admit the selector.
        assert guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION in current
        assert (ROOT / guard.ancestor_boundary_v3.WORKFLOW).is_file()
        assert evidence["catalog_size"] == 22 + 1
        assert evidence["ancestor_boundary_v3_source_custody"] is True
        assert evidence["ancestor_boundary_v3_selector_admitted"] is False
        assert evidence["ancestor_boundary_v3_selector_state"] == guard.ancestor_boundary_v3_custody.SELECTOR_STATE
    else:
        assert evidence["catalog_size"] == 22
    assert not (ROOT / guard.PRECLAIM_WORKFLOW_PATH).exists()
    assert not (ROOT / guard.WORKFLOWS / guard.ACCESS_NAME).exists()
    assert (ROOT / guard.ACCESS_ARCHIVE).is_file()
    assert len(guard.COMPACT_CATALOG) == 7
    assert evidence["compacted"] == 29
    assert evidence["physical_monitor"] == "NO_VERIFICADO"
    assert evidence["retired_count"] >= 164
    assert evidence["remote_exclusivity"] == "NO_VERIFICADO"
    assert evidence["runtime"] == "NO_VERIFICADO"
    assert evidence["automatic_go"] is False
    if guard.MANAGED_REVISION in current:
        assert evidence["stage"] == "CONFIGURED_MAIN"
        assert evidence["configured_ref"] == "main"
        assert evidence["provenance_mode"] == "GITHUB_MANAGED_V1"
        assert evidence["scope"] == "SOURCE_ONLY"
        assert evidence["release_admission"] is False
    else:
        assert evidence["stage"] == "SOURCE_BRIDGE_HOLD"
        assert evidence["configured_ref"] is None









def test_managed_retired_runtime_window_revision_rejected_in_hold(repo):
    current = json.loads((ROOT / "ops/policy/retired-workflows.json").read_text())
    if guard.MANAGED_RETIRED_RUNTIME_WINDOW_REVISION not in current:
        assert guard.verify(repo)["automatic_go"] is False
        return
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    manifest[guard.MANAGED_RETIRED_RUNTIME_WINDOW_REVISION] = current[guard.MANAGED_RETIRED_RUNTIME_WINDOW_REVISION]
    path.write_text(json.dumps(manifest))
    check_red(repo, "MANAGED_RETIRED_RUNTIME_WINDOW_STAGE_DENIED")






def test_managed_suspended_runtime_transition_is_mandatory(monkeypatch):
    evidence = guard.verify(ROOT)
    if evidence["stage"] != "CONFIGURED_MAIN":
        assert evidence["automatic_go"] is False
        return
    path = ROOT / "ops/policy/retired-workflows.json"
    original_read_text = Path.read_text

    def without_successor(self, *args, **kwargs):
        source = original_read_text(self, *args, **kwargs)
        if self == path:
            source = json.loads(source)
            source.pop(guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION)
            return json.dumps(source)
        return source

    # Test the old invariant through its genuine authenticated projection,
    # as well as the newer outer V3 seal which rejects edits even earlier.
    current = json.loads(path.read_text())
    actual = {p.name for p in (ROOT / guard.WORKFLOWS).iterdir() if p.suffix.lower() in {".yml", ".yaml"}}
    historical, historical_actual, has_v3 = guard._ancestor_boundary_v3_projection(
        ROOT, current, actual, managed=True)
    if has_v3:
        from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as selector
        custody = current[guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION]
        ci_path = guard.ancestor_boundary_v3_custody.CI_WORKFLOW
        ci_raw = (ROOT / ci_path).read_bytes()
        from scripts import rc6_a14_guard_transition as a14
        a14_transition = guard._a14_route_transition(ROOT, managed=True)
        ci_pin = a14.effective(custody["current_source_sha256"], a14_transition)[ci_path]
        assert hashlib.sha256(ci_raw).hexdigest() == ci_pin
        old_ci = selector.project_previous_ci_bytes(ci_raw)
        selector.verify_ci_extension(guard._ancestor_boundary_v3_yaml_bytes(old_ci),
                                     guard._ancestor_boundary_v3_yaml_bytes(ci_raw))
        def transition(path):
            return custody["prior_source_sha256"][path], custody["current_source_sha256"][path]
        context = dict(v3_ci_projection=(old_ci, ci_pin),
                       v3_scope_test_transition=transition(guard.ancestor_boundary_v3_custody.CURRENT_SCOPE_TEST),
                       v3_plan_transition=transition(guard.ancestor_boundary_v3_custody.DUAL_PLAN),
                       a14_transition=a14_transition,
                       host_transition=guard.p1_b4_source_transition.observe(
                           ROOT, managed=True, has_v3=has_v3,
                           expected_digest=guard.P1_B4_SOURCE_TRANSITION_SHA256))
        def verify_projected(manifest):
            return guard._compact_verify(ROOT, manifest, "CONFIGURED_MAIN", "main",
                historical_actual, current["workflow_catalog"], managed=True, **context)
        assert verify_projected(historical)["automatic_go"] is False
        broken = dict(historical)
        del broken[guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION]
        with pytest.raises(guard.WorkflowAuthorityRed, match="MANAGED_SUSPENDED_RUNTIME_TRANSITION_SOURCE_REVISION_INVALID"):
            verify_projected(broken)
        with monkeypatch.context() as outer:
            outer.setattr(Path, "read_text", without_successor)
            with pytest.raises(guard.WorkflowAuthorityRed, match="WORKFLOW_AUTHORITY_V3_CUSTODY_DENIED"):
                guard.verify(ROOT)
    else:
        monkeypatch.setattr(Path, "read_text", without_successor)
        with pytest.raises(guard.WorkflowAuthorityRed, match="MANAGED_SUSPENDED_RUNTIME_TRANSITION_SOURCE_REVISION_INVALID"):
            guard.verify(ROOT)


def test_managed_suspended_runtime_transition_revision_rejected_in_hold(repo):
    current = json.loads((ROOT / "ops/policy/retired-workflows.json").read_text())
    if guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION not in current:
        assert guard.verify(repo)["automatic_go"] is False
        return
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    manifest[guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION] = current[guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION]
    path.write_text(json.dumps(manifest))
    check_red(repo, "MANAGED_SUSPENDED_RUNTIME_TRANSITION_STAGE_DENIED")


def test_pinned_hold_fixture_keeps_historical_stage(repo):
    for path, (size, sha) in _HOLD_FILES.items():
        data = (repo / path).read_bytes()
        assert len(data) == size and hashlib.sha256(data).hexdigest() == sha
    assert guard.verify(repo)["stage"] == "SOURCE_BRIDGE_HOLD"
    assert guard.verify(repo)["automatic_go"] is False


def test_retired_workflow_cannot_reenter_actions_but_history_is_inert(repo):
    manifest = json.loads((repo / "ops/policy/retired-workflows.json").read_text())
    filename = Path(manifest["retired"][0]["path"]).name
    history = repo / "docs/history" / filename
    history.parent.mkdir(parents=True)
    history.write_text("name: inert records\non: workflow_dispatch\n")
    guard.verify(repo)
    shutil.copyfile(history, repo / guard.WORKFLOWS / filename)
    check_red(repo, "RETIRED_REINTRODUCED")


def test_unclassified_mutating_workflow_denied(repo):
    (repo / guard.WORKFLOWS / "unexpected.yaml").write_text(
        "on: workflow_dispatch\npermissions: write-all\njobs: {}\n")
    check_red(repo, "CATALOG_EXACT_MISMATCH")




def test_required_workflow_cannot_disappear(repo):
    (repo / guard.WORKFLOWS / REARM).unlink()
    check_red(repo, "CATALOG_EXACT_MISMATCH")


@pytest.mark.parametrize("filename,job", [(PROMOTE,"promote"),(REARM,"intent"),(ROOTLESS,"host")])
def test_owner_ref_gate_cannot_be_weakened(repo, filename, job):
    edit(repo, filename, lambda d: d["jobs"][job].update({"if": "github.actor == 'mbalbo2023'"}))
    check_red(repo, "SOURCE_HOLD_WRITER_DENIED")


@pytest.mark.parametrize("delta", [{"cancel-in-progress": True}, {"group": "per-branch"}, {"cancel-in-progress": 0}])
def test_promote_requires_single_mutex_and_literal_false(repo, delta):
    edit(repo, PROMOTE, lambda d: d["concurrency"].update(delta))
    check_red(repo, "WRITER_MUTEX_INVALID")


def test_promote_not_triggerable_by_push(repo):
    edit(repo, PROMOTE, lambda d: d["on"].update({"push": {"branches": ["main"]}}))
    check_red(repo, "EVENT_SET_INVALID")


@pytest.mark.parametrize("value", [
    "${{ secrets.DO_SSH_KEY }}", "${{ secrets['DO_SSH_KEY'] }}",
    "${{ toJSON(secrets) }}", "${{ secrets[inputs.foo] }}", "${{ secrets.PPI_HISTORY_READONLY_API_KEY }}",
])
def test_host_or_retired_provider_secret_denied_offhost(repo, value):
    edit(repo, "ci.yml", lambda d: d["jobs"]["infrastructure"]["steps"][0].update(env={"SECRET": value}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_host_environment_cannot_be_injected_from_vars(repo):
    edit(repo, PREDEPLOY, lambda d: d["jobs"]["artifact-gate"].update(env={"DO_HOST": "${{ vars.HOST }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_host_secret_denied_before_provenance_step(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"]["steps"][0].update(env={"KEY": "${{ secrets.DO_SSH_KEY }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_credentials_are_not_global_to_host_writer_job(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"].update(env={"DO_HOST": "${{ secrets.DO_HOST }}"}))
    check_red(repo, "CREDENTIAL_SCOPE_DENIED")


def test_writable_permissions_and_reusable_job_rejected(repo):
    edit(repo, "ci.yml", lambda d: d["permissions"].update(issues="write"))
    check_red(repo, "PERMISSION_DENIED")
    edit(repo, "ci.yml", lambda d: d["permissions"].pop("issues"))
    edit(repo, "ci.yml", lambda d: d["jobs"]["application"].update(uses="./.github/workflows/other.yml"))
    check_red(repo, "REUSABLE_JOB_DENIED")


def test_duplicate_yaml_key_fail_closed(repo):
    path = repo / guard.WORKFLOWS / PROMOTE
    path.write_text(path.read_text() + "\npermissions: write-all\n")
    check_red(repo, "DUPLICATE_OR_INVALID_KEY")


def test_main_configured_requires_all_release_routes_coherent(repo):
    # A mere policy flip cannot activate compact HOLD, even with coherent
    # main name. A separate external authority design must change this guard.
    policy_stage(repo, "CONFIGURED_MAIN", "main")
    check_red(repo, "COMPACT_ACTIVATION_NOT_ADMITTED")




def test_source_bridge_hold_never_admits_host_or_release(repo):
    assert guard.verify(repo)["stage"] == "SOURCE_BRIDGE_HOLD"
    assert guard.verify(repo)["configured_ref"] is None
    edit(repo, PREDEPLOY, lambda d: d["jobs"]["artifact-gate"].update({"if": True}))
    check_red(repo, "SOURCE_HOLD_RELEASE_DENIED")


def test_hold_never_starts_predeploy_on_main_pr(repo):
    assert guard.verify(repo)["configured_ref"] is None
    edit(repo, PREDEPLOY, lambda d: d["on"].update(pull_request={"branches": ["main"]}))
    check_red(repo, "SOURCE_HOLD_RELEASE_DENIED")


def test_canonical_ci_does_not_accept_competing_base_refs(repo):
    edit(repo, "ci.yml", lambda d: d["on"]["pull_request"].update(branches=["main", "develop"]))
    check_red(repo, "EVENT_SET_INVALID")


def test_version_updates_cannot_fan_out_during_source_hold(repo):
    path = repo / ".github/dependabot.yml"
    doc = guard._yaml(path)
    doc["updates"][0]["open-pull-requests-limit"] = 3
    path.write_text(yaml.safe_dump(doc))
    check_red(repo, "SOURCE_HOLD_VERSION_UPDATE_FANOUT_DENIED")


def test_hold_cannot_use_expression_that_evaluates_true(repo):
    edit(repo, PROMOTE, lambda d: d["jobs"]["promote"].update({"if": "false || true"}))
    check_red(repo, "SOURCE_HOLD_WRITER_DENIED")


def test_retain_checkpoint_base_and_ci_contexts(repo):
    edit(repo, "checkpoint-attestation.yml", lambda d: d["jobs"]["checkpoint-attestation"]["steps"][0]["with"].update(ref="head"))
    check_red(repo, "CHECKPOINT_TRUST_BOUNDARY")


def test_canary_does_not_reintroduce_pr_fanout(repo):
    edit(repo, "rc6-a386-schedule-canary-readonly.yml", lambda d:d["on"].update(pull_request={"branches":["main"]}))
    check_red(repo, "CANARY_EVENT_INVALID")


def test_no_offhost_environment_admission(repo):
    edit(repo, "ci.yml", lambda d:d["jobs"]["application"].update(environment="production"))
    check_red(repo, "SOURCE_HOLD_ENVIRONMENT_OR_RUNNER_DENIED")


def test_history_custody_cannot_be_erased_or_relabeled(repo):
    p=repo/"ops/policy/retired-workflows.json"
    data=json.loads(p.read_text());data["retired"].pop()
    p.write_text(json.dumps(data))
    check_red(repo, "RETIREMENT_EVIDENCE_CHANGED")


def test_retained_bytes_drift_does_not_self_approve(repo):
    p=repo/guard.WORKFLOWS/"ci.yml"
    p.write_text(p.read_text()+"\n# unreviewed source bytes\n")
    check_red(repo, "RETAINED_BYTES_DRIFT")



def test_changing_source_and_manifest_pin_cannot_self_authorize(repo):
    file = repo / guard.WORKFLOWS / "ci.yml"
    file.write_text(file.read_text() + "\n# source changed\n")
    manifest = repo / "ops/policy/retired-workflows.json"
    data = json.loads(manifest.read_text())
    data["post_bridge_compaction"]["retained_sha256"]["ci.yml"] = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    check_red(repo, "RETAINED_PIN_SET_INVALID")


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[1]["with"].update(ref="main"),
    lambda rows: rows[1]["with"].update({"persist-credentials": True}),
    lambda rows: rows[1]["with"].update(path="trusted-base"),
    lambda rows: rows[1]["with"].update({"fetch-depth": 0}),
    lambda rows: rows.pop(2),
    lambda rows: rows[2].update(env={}),
    lambda rows: rows[3]["with"].update({"python-version": "3.14"}),
    lambda rows: rows[3]["with"].update({"cache-dependency-path": ".github/requirements-control-ci.txt"}),
    lambda rows: rows[4].update({"working-directory": "trusted-control-history"}),
    lambda rows: rows[5].update({"working-directory": "trusted-control-history"}),
    lambda rows: rows[5].update(env={}),
])
def test_checkpoint_history_custody_cannot_be_unpinned_or_bypassed(repo, mutate):
    edit(repo, "checkpoint-attestation.yml",
         lambda d: mutate(d["jobs"]["checkpoint-attestation"]["steps"]))
    check_red(repo, "CHECKPOINT_HISTORY_CUSTODY")


@pytest.mark.parametrize("mutate,code", [
    (lambda jobs: jobs["product-source"].update({"if": "false"}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][0]["with"].update(ref="main"), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][2]["with"].update({"python-version": "3.11"}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["product-source"]["steps"][3].update({"continue-on-error": True}), "CI_SOURCE_PRODUCT_REQUIRED"),
    (lambda jobs: jobs["control-source"].update(needs="product-source"), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"].update({"if": "false"}), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"]["steps"][2]["with"].update(ref="main"), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["control-source"]["steps"][8].update({"continue-on-error": True}), "CI_SOURCE_CONTROL_REQUIRED"),
    (lambda jobs: jobs["application"].update(needs=["infrastructure", "product-source"]), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"].update(needs="infrastructure"), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"].pop("if"), "REQUIRED_CI_CONTEXT_INVALID"),
    (lambda jobs: jobs["application"]["steps"][0].update({"if": "false"}), "CI_SOURCE_AGGREGATE_REQUIRED"),
    (lambda jobs: jobs["infrastructure"]["steps"][-1].update({"if": "false"}), "CI_SOURCE_SCANNER_REQUIRED"),
])
def test_source_product_required_context_cannot_skip_or_retarget(repo, mutate, code):
    edit(repo, "ci.yml", lambda d: mutate(d["jobs"]))
    check_red(repo, code)


def test_actual_aggregate_shell_rejects_red_cancelled_skipped_and_mismatched_scope(tmp_path):
    import os
    import subprocess
    doc = guard._yaml(ROOT / ".github/workflows/ci.yml")
    command = doc["jobs"]["application"]["steps"][0]["run"]
    good = {
        "INFRA_RESULT": "success", "PRODUCT_RESULT": "success", "CONTROL_RESULT": "success",
        "PRODUCT_SCOPE": "APPLICATION", "CONTROL_SCOPE": "APPLICATION",
        "EXPECTED_SHA": "a" * 40, "PRODUCT_SHA": "a" * 40, "CONTROL_SHA": "a" * 40,
        "PRODUCT_TREE": "b" * 40, "CONTROL_TREE": "b" * 40,
        # Synthetic values exercise the actual shell; not a selector receipt.
        "V3_SELECTOR_RESULT": "success", "V3_SELECTOR_SHA": "a" * 40,
        "V3_SELECTOR_TREE": "b" * 40, "V3_SELECTOR_WITNESS_SHA256": "d" * 64,
        "V3_SELECTOR_ARTIFACT_ID": "17", "V3_SELECTOR_ARTIFACT_DIGEST": "e" * 64,
    }
    cases = [({}, True), ({"PRODUCT_SCOPE": "CONTROL_PLANE_ONLY",
                           "CONTROL_SCOPE": "CONTROL_PLANE_ONLY"}, True)]
    cases += [({name: result}, False)
              for name in ("INFRA_RESULT", "PRODUCT_RESULT", "CONTROL_RESULT")
              for result in ("failure", "cancelled", "skipped", "")]
    cases += [({name: value}, False) for name, value in (
        ("PRODUCT_SCOPE", ""), ("CONTROL_SCOPE", "CONTROL_PLANE_ONLY"),
        ("PRODUCT_SHA", "c" * 40), ("CONTROL_SHA", "c" * 40),
        ("EXPECTED_SHA", ""), ("PRODUCT_TREE", ""), ("CONTROL_TREE", "c" * 40),
    )]
    cases += [({"V3_SELECTOR_RESULT": result}, False)
              for result in ("failure", "cancelled", "skipped", "")]
    cases += [({name: value}, False) for name, value in (
        ("V3_SELECTOR_SHA", ""), ("V3_SELECTOR_SHA", "c" * 40),
        ("V3_SELECTOR_TREE", ""), ("V3_SELECTOR_TREE", "c" * 40),
        ("V3_SELECTOR_WITNESS_SHA256", ""), ("V3_SELECTOR_WITNESS_SHA256", "g" * 64),
        ("V3_SELECTOR_WITNESS_SHA256", "d" * 63),
        ("V3_SELECTOR_ARTIFACT_ID", ""), ("V3_SELECTOR_ARTIFACT_ID", "0"),
        ("V3_SELECTOR_ARTIFACT_ID", "017"), ("V3_SELECTOR_ARTIFACT_ID", "1.0"),
        ("V3_SELECTOR_ARTIFACT_DIGEST", ""), ("V3_SELECTOR_ARTIFACT_DIGEST", "g" * 64),
        ("V3_SELECTOR_ARTIFACT_DIGEST", "e" * 63),
    )]
    # Missing variables are denied independently of wrong values.
    cases += [({name: None}, False) for name in good if name.startswith("V3_SELECTOR_")]
    marker = "SOURCE_REGRESSION_QUORUM=GREEN|release=NO_VERIFICADO|runtime=NO_VERIFICADO"
    for index, (changes, expected) in enumerate(cases):
        summary = tmp_path / ("summary-" + str(index))
        environment = {key: value for key, value in {**good, **changes}.items() if value is not None}
        result = subprocess.run(["bash", "-c", command], env={
            **environment, "GITHUB_STEP_SUMMARY": str(summary)}, capture_output=True, text=True)
        assert (result.returncode == 0) == expected, (changes, result.stderr)
        assert (summary.is_file() and summary.read_text().splitlines() == [marker]) == expected


def test_source_product_cannot_drop_explicit_locale_policy(repo):
    def mutate(doc):
        step = doc["jobs"]["product-source"]["steps"][3]
        step["run"] = step["run"].replace("LC_ALL=C.UTF-8 LANG=C.UTF-8", "")
    edit(repo, "ci.yml", mutate)
    check_red(repo, "CI_SOURCE_PRODUCT_REQUIRED")


def test_hold_denies_legacy_release_ref_trigger(repo):
    edit(repo, PREDEPLOY, lambda d: d["on"].update(pull_request={"branches": [guard.PRODUCT]}))
    check_red(repo, "SOURCE_HOLD_RELEASE_DENIED")


def test_reviewed_hold_revision_cannot_authorize_its_own_new_bytes(repo):
    path = repo / "ops/policy/retired-workflows.json"
    data = json.loads(path.read_text())
    data["source_hold_revision_20261227"]["replacement_sha256"][PREDEPLOY] = "0" * 64
    path.write_text(json.dumps(data))
    check_red(repo, "REVIEWED_HOLD_REVISION_INVALID")


def test_visual_revision_cannot_self_repin_or_enable_release(repo):
    policy = repo / "ops/policy/retired-workflows.json"
    obj = json.loads(policy.read_text())
    obj["source_hold_visual_revision_20261227"]["current_sha256"] = "a" * 64
    policy.write_text(json.dumps(obj))
    check_red(repo, "REVIEWED_HOLD_VISUAL_REVISION_INVALID")


def _remote_fixture():
    return {
        "schema": guard.REMOTE_OBSERVATION_SCHEMA,
        "repository": "mbalbo2023/Porota-trading",
        "observed_at_utc": "2026-01-01T00:00:00Z",
        "main": {
            "sha": "1" * 40, "protected": True, "required_pull_request": True,
            "strict_checks": True, "administrator_bypass_allowed": False,
            "force_push_allowed": False, "deletions_allowed": False,
            "required_checks": [{"context": c, "app_id": a}
                                for c, a in sorted(guard._REMOTE_MAIN_CHECKS)],
        },
        "production_environment": {"selected_branches_and_tags": True,
            "branches": ["main"], "tags": [], "administrator_bypass_allowed": False,
            "environment_secrets_present": False},
        "legacy_routes": [{"ref": "refs/heads/historical-release", "head_sha": "2" * 40,
            "workflow_name": "legacy.yml", "workflow_blob_sha": "3" * 40,
            "workflow_state": "active", "ref_gate_admits_ref": True,
            "host_credential_references": True, "job_environment_binding": "NONE"}],
    }




















@pytest.mark.parametrize('mutation', ['missing-environment','wrong-environment','legacy-key','repository-fallback-variable'])
def test_credential_scope_credentials_cannot_escape_production_even_within_held_writer(repo,mutation):
    def mutate(doc):
        job=doc['jobs']['promote']
        if mutation=='missing-environment': job.pop('environment',None)
        elif mutation=='wrong-environment': job['environment']='development'
        else:
            step=next(step for step in job['steps'] if guard.HOST_KEYS <= set(step.get('env',{})))
            step['env']['DO_SSH_KEY'] = '${{ secrets.DO_SSH_KEY }}' if mutation=='legacy-key' else '${{ vars.RC6_PRODUCTION_SSH_KEY }}'
    edit(repo,PROMOTE,mutate)
    check_red(repo,'SOURCE_HOLD_ENVIRONMENT_OR_RUNNER_DENIED' if 'environment' in mutation else 'HOST_STEP_SCOPE_INVALID')







# Additive metadata-only observation: this is not the future guest precheck.
@pytest.mark.parametrize("mutate", [
    lambda d: d["on"].update(push={"branches": ["main"]}),
    lambda d: d["on"].update(workflow_dispatch={"inputs": {"approval": {"type": "string"}}}),
    lambda d: d["permissions"].update(actions="write"),
    lambda d: d["jobs"]["observe-metadata"].update(environment="production"),
    lambda d: d["jobs"]["observe-metadata"].update({"if": "true"}),
    lambda d: d["jobs"]["observe-metadata"]["steps"][1]["env"].update(
        DO_SSH_KEY="${{ secrets.DO_SSH_KEY }}"),
    lambda d: d["jobs"]["observe-metadata"]["steps"][1].update(run="ssh guest"),
    lambda d: d["jobs"]["observe-metadata"]["steps"][0]["with"].update(
        {"persist-credentials": True}),
    lambda d: d["jobs"]["observe-metadata"]["steps"][1].update({"continue-on-error": True}),
])
def test_security_metadata_role_cannot_become_guest_or_active_authority(repo, mutate):
    edit(repo, guard.SECURITY_METADATA_NAME, mutate)
    check_red(repo, "SECURITY_METADATA_")


def test_security_metadata_mandatory_separate_exact_pin(repo):
    manifest_path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(manifest_path.read_text())
    assert guard.SECURITY_METADATA_NAME not in manifest["workflow_catalog"]
    assert guard.SECURITY_METADATA_NAME not in manifest["operating_workflows"]
    assert manifest["post_bridge_compaction"]["retained_workflow_count"] == 7
    assert not (repo / guard.WORKFLOWS / "rc6-security-credential-rotation-precheck.yml").exists()
    guard.verify(repo)
    script = repo / guard.SECURITY_METADATA_SCRIPT
    script.write_text(script.read_text() + "\n# drift\n")
    check_red(repo, "SECURITY_METADATA_BYTES_DRIFT")
    manifest[guard.SECURITY_METADATA_EXTENSION]["observer_sha256"] = hashlib.sha256(
        script.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    check_red(repo, "SECURITY_METADATA_EXTENSION_INVALID")
    manifest.pop(guard.SECURITY_METADATA_EXTENSION)
    (repo / guard.WORKFLOWS / guard.SECURITY_METADATA_NAME).unlink()
    script.unlink()
    manifest_path.write_text(json.dumps(manifest))
    check_red(repo, "SECURITY_METADATA_EXTENSION_INVALID")


def _metadata_fixture():
    from scripts import rc6_rotation_metadata_observer as m
    sha, tree, workflow_digest = "a" * 40, "b" * 40, "c" * 64
    run_id = 12345
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": m.REPO,
           "GITHUB_REPOSITORY_ID": str(m.REPO_ID), "GITHUB_ACTOR": m.OWNER,
           "GITHUB_ACTOR_ID": str(m.OWNER_ID), "GITHUB_TRIGGERING_ACTOR": m.OWNER,
           "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
           "GITHUB_REF_PROTECTED": "true", "RUNNER_ENVIRONMENT": "github-hosted",
           "GITHUB_WORKFLOW_REF": m.WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1",
           "GITHUB_SHA": sha, "GITHUB_WORKFLOW_SHA": sha, "GITHUB_RUN_ID": str(run_id)}
    owner = {"id": m.OWNER_ID, "login": m.OWNER}
    identity = {"id": m.REPO_ID, "full_name": m.REPO}
    run_path = f"/actions/runs/{run_id}/attempts/1"
    data = {
        "": dict(identity, owner=owner, default_branch="main"),
        run_path: {"id": run_id, "run_attempt": 1, "head_sha": sha, "head_branch": "main",
                   "event": "workflow_dispatch", "status": "in_progress", "conclusion": None,
                   "name": m.WORKFLOW_NAME, "workflow_id": 987,
                   "path": m.WORKFLOW_PATH + "@main", "repository": identity,
                   "head_repository": identity, "actor": owner.copy(), "triggering_actor": owner.copy()},
        "/branches/main": {"name": "main", "commit": {"sha": sha}, "protected": True},
        m.HISTORICAL_BRANCH_PATH: {"name": m.HISTORICAL_REF, "commit": {"sha": m.HISTORICAL_SHA},
                                   "protected": True},
    }
    for workflow_id, path in m.KNOWN_ROUTES.items():
        endpoint = f"/actions/workflows/{workflow_id}"
        data[endpoint] = {"id": workflow_id, "path": path, "state": "disabled_manually"}
        for status in m.RUN_STATES:
            data[endpoint + f"/runs?status={status}&per_page=1"] = {
                "total_count": 0, "workflow_runs": []}
    class Client:
        def get(self, path):
            return data[path]
    return m, env, data, Client(), lambda got: (tree, workflow_digest), run_path














def test_source_only_production_role_migration_preserves_historical_pins(repo):
    manifest = json.loads((repo / "ops/policy/retired-workflows.json").read_text())
    extension = manifest["source_hold_production_paths_revision_20261227"]
    expected = {
        "porota-deploy-v2-promote.yml": "porota-deploy-v2-promote-production.yml",
        "porota-rootless-host.yml": "porota-rootless-host-production.yml",
        "rc6-paper-rearm.yml": "rc6-paper-rearm-production.yml",
    }
    assert {old: row["path"] for old, row in extension["paths"].items()} == expected
    assert guard._digest_rows(manifest["post_bridge_compaction"]["retained_sha256"]) == guard.COMPACT_RETAINED_PINS_SHA256
    actual = {p.name for p in (repo / guard.WORKFLOWS).glob("*.yml")}
    retired = {Path(r["path"]).name for r in manifest["retired"]}
    assert len(actual) == 15 and not actual & (retired | set(expected))
    for old, new in expected.items():
        assert manifest["workflow_catalog"][old] in guard.PRODUCTION_HOST_ROLES
        previous = manifest["source_hold_credential_scope_revision_20261227"]["replacement_sha256"][old]
        assert extension["paths"][old]["sha256"] == previous
        pin = previous
        if old == "porota-deploy-v2-promote.yml":
            successor = manifest["source_hold_promote_identity_pin_revision_20261228"]
            assert successor["previous_sha256"] == previous and successor["path"] == new
            assert successor["release_authority"] is False and successor["automatic_go"] is False
            pin = successor["current_sha256"]
        assert hashlib.sha256((repo / guard.WORKFLOWS / new).read_bytes()).hexdigest() == pin
    assert guard.verify(repo)["automatic_go"] is False




@pytest.mark.parametrize("mutation", ["extra-secret", "credential-in-metadata", "unprotected-ref",
                                      "guest-command", "extra-job", "wrong-pin-file",
                                      "credential-in-isolation", "credential-in-report",
                                      "approval-pin-removal", "permission-escalation",
                                      "drop-workflow-extension", "drop-extension-only", "helper-drift",
                                      "local-only-helper-drift", "repin"])
def test_local_provider_binding_cannot_expand_authority(repo, mutation):
    manifest_path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(manifest_path.read_text())
    if mutation == "extra-secret":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"]["local-provider-binding"]["steps"][2]["env"].update(
            EXTRA="${{ secrets.EXTRA }}"))
    elif mutation in {"credential-in-metadata", "credential-in-isolation", "credential-in-report"}:
        job, step = {"credential-in-metadata": ("metadata", 1),
                     "credential-in-isolation": ("local-provider-binding", 1),
                     "credential-in-report": ("report", 2)}[mutation]
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"][job]["steps"][step]["env"].update(
            DO_SSH_KEY="${{ secrets.DO_SSH_KEY }}"))
    elif mutation == "approval-pin-removal":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"]["metadata"]["steps"][1]["env"].pop(
            "RC6_LOCAL_APPROVAL_SHA256"))
    elif mutation == "permission-escalation":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"]["local-provider-binding"]["permissions"].update(
            issues="write"))
    elif mutation == "unprotected-ref":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"]["local-provider-binding"].update(
            {"if": "${{ github.actor == 'mbalbo2023' }}"}))
    elif mutation == "guest-command":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"]["local-provider-binding"]["steps"][2].update(
            {"run": "echo unexpected-command"}))
    elif mutation == "extra-job":
        edit(repo, LOCAL_BINDING, lambda d: d["jobs"].update({"unknown": {}}))
    elif mutation == "wrong-pin-file":
        p = repo / "ops/policy/rc6-rotation-provider-pin-v1.json"
        p.write_bytes(p.read_bytes() + b" ")
    elif mutation == "helper-drift":
        p = repo / "scripts/rc6_hosted_binding_toolchain.py"
        p.write_bytes(p.read_bytes() + b" ")
    elif mutation == "local-only-helper-drift":
        p = repo / "scripts/rc6_rotation_local_binding.py"
        p.write_bytes(p.read_bytes() + b" ")
    elif mutation == "drop-workflow-extension":
        manifest.pop(LOCAL_EXTENSION)
        (repo / guard.WORKFLOWS / LOCAL_BINDING).unlink()
    elif mutation == "drop-extension-only":
        manifest.pop(LOCAL_EXTENSION)
    else:
        manifest[LOCAL_EXTENSION]["automatic_go"] = True
    manifest_path.write_text(json.dumps(manifest))
    # The shared package helper is now pinned by both independent consumers;
    # the synthetic hosted guard runs first. Local-only drift still fails its
    # original guard, with neither authority admitted.
    check_red(repo, "CONTROL_CANARY_HOSTED_BYTES_DRIFT" if mutation == "helper-drift"
              else "LOCAL_PROVIDER_BINDING_")






def _previous_observer_ci_document():
    # Current source is checked before obtaining the exact pre-V3 workflow
    # projection. No edits to the actual CI quorum, selector, or pins.
    from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as selector
    evidence = guard.verify(ROOT)
    assert evidence["ancestor_boundary_v3_source_custody"] is True
    assert evidence["ancestor_boundary_v3_selector_admitted"] is False
    assert evidence["automatic_go"] is False and evidence["release_admission"] is False
    raw = (ROOT / guard.WORKFLOWS / "ci.yml").read_bytes()
    previous = selector.project_previous_ci_bytes(raw)
    old = guard._ancestor_boundary_v3_yaml_bytes(previous)
    current = guard._ancestor_boundary_v3_yaml_bytes(raw)
    selector.verify_ci_extension(old, current)
    assert current["jobs"]["application"]["needs"] == [
        "infrastructure", "product-source", "control-source", selector.JOB]
    assert old["jobs"]["application"]["needs"] == [
        "infrastructure", "product-source", "control-source"]
    guard._control_custody_observation_contract(old)
    return old


def test_control_custody_observation_exact_protected_main_only():
    doc = _previous_observer_ci_document()
    guard._control_custody_observation_contract(doc)
    assert "control-custody-observation" not in doc["jobs"]["application"]["needs"]
    job = doc["jobs"]["control-custody-observation"]
    assert " --inspect-archive --archive-layout-v2 --authenticated-metadata " in job["steps"][1]["run"]
    assert "--archive-layout-v2" not in job["steps"][3]["run"]
    assert " --observe-abi " in job["steps"][3]["run"]
    assert "--observe-abi" not in job["steps"][1]["run"]
    assert job["steps"][5]["run"].endswith('scripts.rc6_cp311_metadata_lineage_observation --output "$RUNNER_TEMP/rc6-cp311-metadata-lineage-observation.json"')
    assert job["steps"][5]["env"] == {"RC6_PUBLIC_METADATA_TOKEN": "${{ github.token }}"}
    assert "asset" not in job["steps"][5]["run"]



@pytest.mark.parametrize("mutant", ["unprotected", "new-runner-on-product", "credentials", "run-tool",
                                   "upload-directory", "aggregate-authority", "wrong-runner",
                                   "signed-step-extra-install", "signed-step-token", "signed-artifact-directory",
                                   "signed-step-wrong-module"])
def test_resolute_observation_cannot_expand_source_hold(mutant):
    doc = _previous_observer_ci_document()
    job = doc["jobs"]["control-resolute-observation"]
    guard._control_custody_observation_contract(doc)
    guard._inspect_jobs("CI_OFFHOST", doc, compact=True)
    if mutant == "unprotected":
        job["if"] = "${{ always() }}"
    elif mutant == "new-runner-on-product":
        doc["jobs"]["product-source"]["runs-on"] = "ubuntu-26.04"
    elif mutant == "credentials":
        job["steps"][1]["env"] = {"GH_TOKEN": "${{ secrets.TEST_TOKEN }}"}
    elif mutant == "run-tool":
        job["steps"][1]["run"] += "\nbwrap --version\n"
    elif mutant == "upload-directory":
        job["steps"][2]["with"]["path"] = "${{ runner.temp }}"
    elif mutant == "aggregate-authority":
        doc["jobs"]["application"]["needs"].append("control-resolute-observation")
    elif mutant == "signed-step-extra-install":
        job["steps"][3]["run"] += "\napt-get install bubblewrap\n"
    elif mutant == "signed-step-token":
        job["steps"][3]["env"] = {"GH_TOKEN": "${{ github.token }}"}
    elif mutant == "signed-artifact-directory":
        job["steps"][4]["with"]["path"] = "${{ runner.temp }}"
    elif mutant == "signed-step-wrong-module":
        job["steps"][3]["run"] = job["steps"][3]["run"].replace("rc6_resolute_signed_toolchain_observation", "rc6_hosted_toolchain_measurement")
    else:
        job["runs-on"] = "ubuntu-24.04"
    with pytest.raises(guard.WorkflowAuthorityRed):
        guard._control_custody_observation_contract(doc)
        guard._inspect_jobs("CI_OFFHOST", doc, compact=True)






def test_promote_identity_revision_cannot_self_repin_or_activate(repo):
    path=repo/'ops/policy/retired-workflows.json';data=json.loads(path.read_text())
    data['source_hold_promote_identity_pin_revision_20261228']['automatic_go']=True
    path.write_text(json.dumps(data))
    check_red(repo,'PROMOTE_IDENTITY_REVISION_INVALID')


@pytest.mark.parametrize("mutation", ["missing", "auto-go", "previous-pin", "extra-path",
                                      "hosted-byte-drift", "measurement-byte-drift"])
def test_p0ab_successor_preserves_previous_pins_and_hold(repo, mutation):
    path = repo / "ops/policy/retired-workflows.json"
    data = json.loads(path.read_text())
    successor = data[guard.P0AB_SOURCE_REVISION]
    code = "P0AB_SOURCE_REVISION_INVALID"
    if mutation == "missing":
        del data[guard.P0AB_SOURCE_REVISION]
    elif mutation == "auto-go":
        successor["automatic_go"] = True
    elif mutation == "previous-pin":
        successor["hosted"]["previous_sha256"][guard.P0AB_HOSTED_PATHS[0]] = "a" * 64
    elif mutation == "extra-path":
        successor["measurement"]["current_sha256"]["unreviewed.py"] = "b" * 64
    elif mutation == "hosted-byte-drift":
        target = repo / guard.P0AB_HOSTED_PATHS[0]
        target.write_bytes(target.read_bytes() + b" ")
        code = "CONTROL_CANARY_HOSTED_BYTES_DRIFT"
    else:
        target = repo / guard.P0AB_MEASUREMENT_PATHS[0]
        target.write_bytes(target.read_bytes() + b" ")
        code = "TOOLCHAIN_MEASUREMENT_BYTES_DRIFT"
    path.write_text(json.dumps(data))
    check_red(repo, code)

@pytest.mark.parametrize('mutate', [
    lambda d: d['on'].update(push={'branches':['main']}),
    lambda d: d['concurrency'].update({'cancel-in-progress': True}),
    lambda d: d['jobs']['metadata'].update(environment='production'),
    lambda d: d['jobs']['new-key-probe'].update({'if': True}),
    lambda d: d['jobs']['new-key-probe']['steps'][2]['env'].update(RC6_PRODUCTION_SSH_KEY='${{ secrets.DO_SSH_KEY }}'),
    lambda d: d['jobs']['new-key-probe']['steps'][2]['env'].update(GH_TOKEN='${{ github.token }}'),
    lambda d: d['jobs']['new-key-probe']['permissions'].update(contents='write'),
    lambda d: d['jobs']['new-key-probe']['steps'][2].update(run='ssh user@host arbitrary'),
    lambda d: d['jobs']['new-key-probe']['steps'][1]['env'].update(RC6_PRODUCTION_SSH_KEY='${{ secrets.RC6_PRODUCTION_SSH_KEY }}'),
    lambda d: d['jobs']['new-key-probe']['steps'][2].update({'if': True}),
    lambda d: d['jobs']['report']['steps'][-1].update(run='exit 0'),
])
def test_new_key_observation_workflow_contract_mutation_is_red(repo, mutate):
    edit(repo, guard.NEW_KEY_PROBE_NAME, mutate)
    check_red(repo, 'NEW_KEY_PROBE_WORKFLOW_CONTRACT')


def test_new_key_observation_not_a_release_workflow(repo):
    manifest = json.loads((repo / 'ops/policy/retired-workflows.json').read_text())
    assert guard.NEW_KEY_PROBE_NAME not in manifest['operating_workflows']
    assert guard.NEW_KEY_PROBE_NAME not in manifest['workflow_catalog']
    assert guard.verify(repo)['automatic_go'] is False
    (repo / guard.NEW_KEY_PROBE_SCRIPT).write_text('# changed source; no access\n')
    check_red(repo, 'NEW_KEY_PROBE_BYTES_DRIFT')


@pytest.mark.parametrize('mutate', [
    lambda d: d['on'].update(push={'branches':['main']}),
    lambda d: d.update(permissions={'contents':'write'}),
    lambda d: d['jobs']['probe'].update(environment='production'),
    lambda d: d['jobs']['probe']['steps'][2].update(env={'TOKEN':'${{ secrets.TOKEN }}'}),
    lambda d: d['jobs']['probe']['steps'][-1].update(run='exit 0'),
])
def test_direct_namespace_diagnostic_exact_read_only_hold(repo, mutate):
    edit(repo, guard.DIRECT_NAMESPACE_NAME, mutate)
    check_red(repo, 'DIRECT_NAMESPACE_WORKFLOW_CONTRACT')

def test_direct_namespace_diagnostic_is_not_release_authority(repo):
    manifest = json.loads((repo / 'ops/policy/retired-workflows.json').read_text())
    assert guard.DIRECT_NAMESPACE_NAME not in manifest['operating_workflows']
    assert guard.DIRECT_NAMESPACE_NAME not in manifest['workflow_catalog']
    assert guard.verify(repo)['automatic_go'] is False
    (repo / guard.DIRECT_NAMESPACE_SCRIPT).write_text('# changed provider-pinned source\n')
    check_red(repo, 'DIRECT_NAMESPACE_BYTES_DRIFT')


@pytest.mark.parametrize("mutant", ["missing", "authority", "previous", "wheel_bytes", "r163_bytes"])
def test_measurement_successor_preserves_hold_chain(repo, mutant):
    manifest_path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(manifest_path.read_text())
    if mutant == "missing":
        del manifest[guard.MEASUREMENT_SUCCESSOR]
    elif mutant == "authority":
        manifest[guard.MEASUREMENT_SUCCESSOR]["release_authority"] = True
    elif mutant == "previous":
        manifest[guard.MEASUREMENT_SUCCESSOR]["previous_ci_sha256"] = "0" * 64
    else:
        path = repo / guard.MEASUREMENT_SUCCESSOR_PATHS[0 if mutant == "wheel_bytes" else 1]
        path.write_bytes(path.read_bytes() + b" ")
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match="MEASUREMENT_SUCCESSOR_INVALID|TOOLCHAIN_MEASUREMENT_BYTES_DRIFT"):
        guard.verify(repo)

@pytest.mark.parametrize("mutant", ["missing", "authority", "chain", "hosted", "direct", "wheel", "new_metadata"])
def test_live_rca_successor_is_exact_and_non_authorizing(repo, mutant):
    manifest_path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(manifest_path.read_text())
    if mutant == "missing":
        del manifest[guard.LIVE_RCA_SUCCESSOR]
    elif mutant == "authority":
        manifest[guard.LIVE_RCA_SUCCESSOR]["release_authority"] = True
    elif mutant == "chain":
        manifest[guard.LIVE_RCA_SUCCESSOR]["previous_measurement_successor_sha256"] = "0" * 64
    else:
        path = {"hosted": guard.LIVE_RCA_HOSTED_PATHS[0],
                "direct": guard.LIVE_RCA_DIRECT_PATHS[0],
                "wheel": guard.LIVE_RCA_MEASUREMENT_PATHS[0],
                "new_metadata": guard.LIVE_RCA_NEW_MEASUREMENT_FILES[0]}[mutant]
        f = repo / path
        f.write_bytes(f.read_bytes() + b" ")
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match="LIVE_RCA_SUCCESSOR_INVALID|CONTROL_CANARY_HOSTED_BYTES_DRIFT|DIRECT_NAMESPACE_BYTES_DRIFT|TOOLCHAIN_MEASUREMENT_BYTES_DRIFT"):
        guard.verify(repo)


@pytest.mark.parametrize("mutant", ["missing", "authority", "chain", "previous", "receipt", "wheel"])
def test_verneed_layout_successor_preserves_prior_authority(repo, mutant):
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    if mutant == "missing":
        del manifest[guard.VERNEED_LAYOUT_SUCCESSOR]
    elif mutant == "wheel":
        wheel = repo / guard.VERNEED_LAYOUT_PATH
        wheel.write_bytes(wheel.read_bytes() + b" ")
    else:
        field, value = {
            "authority": ("release_authority", True),
            "chain": ("previous_live_rca_sha256", "0" * 64),
            "previous": ("previous_sha256", "0" * 64),
            "receipt": ("wheel_receipt_sha256", "0" * 64),
        }[mutant]
        manifest[guard.VERNEED_LAYOUT_SUCCESSOR][field] = value
    path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match="VERNEED_LAYOUT_SUCCESSOR_INVALID|TOOLCHAIN_MEASUREMENT_BYTES_DRIFT"):
        guard.verify(repo)


def test_attested_key_catalog_and_provider_observation_is_hold_only(repo):
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_text())
    successor=manifest[guard.ATTESTED_KEY_SUCCESSOR]
    assert successor["previous_live_rca_sha256"]==guard.LIVE_RCA_SUCCESSOR_SHA256
    assert successor["previous_verneed_layout_sha256"]==guard.VERNEED_LAYOUT_SUCCESSOR_SHA256
    assert successor["previous_ci_sha256"]==manifest[guard.LIVE_RCA_SUCCESSOR]["current_ci_sha256"]
    assert set(successor["workflow_catalog_additions"])==set(guard.ATTESTED_KEY_CATALOG)
    assert not set(successor["workflow_catalog_additions"]) & (set(manifest["workflow_catalog"]) |
                                                               set(manifest["operating_workflows"]))
    assert all(successor[k] is False for k in ("automatic_go","release_authority","guest_access","mutation_authority",
                                               "physical_custody","numeric_job_attestation"))
    assert guard.verify(repo)["catalog_size"]==15


@pytest.mark.parametrize("role,defect", [
    ("caller","push"),("caller","unprotected"),("caller","summary_success"),
    ("caller","extra_role"),("caller","repository_write"),("caller","secret_inherit"),
    ("caller","role_dependency"),("producer","manual"),("producer","wrong_source"),
    ("producer","host_environment"),("producer","extra_permission"),
    ("producer","unpin_action"),("producer","private_upload"),("producer","secret_token"),
    ("recipient","push"),("recipient","guest_command"),("recipient","remove_consume"),
    ("recipient","widen_artifact"),("recipient","output_permission"),("recipient","cleanup_removed")])
def test_attested_key_workflow_contract_is_fail_closed(repo,role,defect):
    name=guard.ATTESTED_KEY_CALLER if role=="caller" else guard.ATTESTED_KEY_ROLE_NAMES[role]
    def change(doc):
        if defect=="push":doc["on"]["push"]={"branches":["main"]}
        elif defect=="manual":doc["on"]["workflow_dispatch"]={}
        elif defect=="unprotected":doc["jobs"]["recipient"]["if"]="${{ always() }}"
        elif defect=="summary_success":doc["jobs"]["summary"]["steps"][0]["run"]="exit 0"
        elif defect=="extra_role":doc["jobs"]["host"]={"runs-on":"ubuntu-latest","steps":[{"run":"exit 0"}]}
        elif defect=="repository_write":doc["jobs"]["recipient"]["permissions"]["contents"]="write"
        elif defect=="secret_inherit":doc["jobs"]["recipient"]["secrets"]="inherit"
        elif defect=="role_dependency":doc["jobs"]["producer"]["needs"]="recipient"
        else:
            job=doc["jobs"][role]
            if defect=="wrong_source":job["if"]="${{ github.ref == 'refs/heads/other' }}"
            elif defect=="host_environment":job["environment"]="production"
            elif defect=="extra_permission":job["permissions"]["issues"]="write"
            elif defect=="unpin_action":job["steps"][2]["uses"]="actions/attest@v4"
            elif defect=="private_upload":job["steps"][3]["with"]["path"]="${{ runner.temp }}/private.pem"
            elif defect=="secret_token":job["steps"][1]["env"]["GH_TOKEN"]="${{ secrets.OTHER_TOKEN }}"
            elif defect=="guest_command":job["steps"][1]["run"]+="\nssh guest true"
            elif defect=="remove_consume":job["steps"].pop(4)
            elif defect=="widen_artifact":job["steps"][3]["with"]["path"]="${{ runner.temp }}"
            elif defect=="output_permission":job["permissions"]["attestations"]="read"
            elif defect=="cleanup_removed":job["steps"].pop()
    edit(repo,name,change)
    check_red(repo,"ATTESTED_KEY_WORKFLOW_CONTRACT")


@pytest.mark.parametrize("defect", ["missing","previous","previous_ci","authority","metadata_pin","helper_pin",
                                   "metadata_drift","helper_drift","test_drift","old_pin"])
def test_attested_key_successor_preserves_prior_exact_custody(repo,defect):
    p=repo/"ops/policy/retired-workflows.json";doc=json.loads(p.read_text())
    successor=doc[guard.ATTESTED_KEY_SUCCESSOR]
    code="ATTESTED_KEY_SUCCESSOR_INVALID"
    if defect=="missing":del doc[guard.ATTESTED_KEY_SUCCESSOR]
    elif defect=="previous":successor["previous_live_rca_sha256"]="a"*64
    elif defect=="previous_ci":successor["previous_ci_sha256"]="a"*64
    elif defect=="authority":successor["release_authority"]=True
    elif defect=="metadata_pin":successor["files_sha256"][guard.PROVIDER_METADATA_SCRIPT]="a"*64
    elif defect=="helper_pin":successor["files_sha256"][guard.ATTESTED_KEY_SCRIPT]="a"*64
    elif defect in ("metadata_drift","helper_drift","test_drift"):
        name={"metadata_drift":guard.PROVIDER_METADATA_SCRIPT,"helper_drift":guard.ATTESTED_KEY_SCRIPT,
              "test_drift":guard.ATTESTED_KEY_TEST}[defect]
        path=repo/name;path.write_bytes(path.read_bytes()+b"\n# source drift\n")
        code="ATTESTED_KEY_SOURCE_BYTES_DRIFT"
    elif defect=="old_pin":
        doc[guard.LIVE_RCA_SUCCESSOR]["current_ci_sha256"]="a"*64
        code="LIVE_RCA_SUCCESSOR_INVALID"
    p.write_text(json.dumps(doc))
    check_red(repo,code)


@pytest.mark.parametrize("defect", ["token","secret","command","download","upload_directory","overwrite","fatal","missing","quorum"])
def test_provider_metadata_observer_exact_nonfatal_public_only(defect):
    doc = _previous_observer_ci_document()
    job=doc["jobs"]["control-custody-observation"]
    guard._control_custody_observation_contract(doc)
    step,upload=job["steps"][-2:]
    if defect=="token":step["env"]={"GH_TOKEN":"${{ github.token }}"}
    elif defect=="secret":step["env"]={"GH_TOKEN":"${{ secrets.TOKEN }}"}
    elif defect=="command":step["run"]+="\nssh guest true"
    elif defect=="download":step["run"]+="\ncurl https://fixture.invalid/archive.zip"
    elif defect=="upload_directory":upload["with"]["path"]="${{ runner.temp }}"
    elif defect=="overwrite":upload["with"]["overwrite"]=True
    elif defect=="fatal":step["continue-on-error"]=False
    elif defect=="missing":job["steps"].pop()
    elif defect=="quorum":doc["jobs"]["application"]["needs"].append("control-custody-observation")
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CUSTODY_OBSERVATION_"):
        guard._control_custody_observation_contract(doc)


def test_provider_elf_observation_successor_exact_and_non_authorizing(repo):
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_text())
    successor=manifest[guard.PROVIDER_ELF_SUCCESSOR]
    attested=manifest[guard.ATTESTED_KEY_SUCCESSOR]
    assert successor["previous_attested_key_successor_sha256"] == guard.ATTESTED_KEY_SUCCESSOR_SHA256
    assert successor["previous_ci_sha256"] == attested["current_ci_sha256"]
    assert set(successor["files_sha256"]) == set(guard.PROVIDER_ELF_FILES)
    assert successor["strict_stock_ownership_required"] is True
    assert successor["cli_hold_exit"]==79 and successor["observer_budget_seconds"]==45
    assert all(successor[key] is False for key in ("automatic_go","release_authority","guest_access",
                                                   "mutation_authority","physical_custody","artifact_admission","network_access","payload_execution"))
    receipt=guard.verify(repo)
    assert receipt["catalog_size"]==15 and receipt["retired_count"]==193
    assert receipt["automatic_go"] is False and receipt["stage"]=="SOURCE_BRIDGE_HOLD"


@pytest.mark.parametrize("defect", ["missing_successor", "prior_pin", "loader_admit", "mutated_bytes"])
def test_provider_raw_tag_successor_rejects_authority_or_drift(repo, defect):
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    name = guard.PROVIDER_ELF_RAW_TAG_SUCCESSOR
    prior = manifest[guard.PROVIDER_ELF_SUCCESSOR]
    row = manifest[name]
    assert row["prior_files_sha256"] == {p: prior["files_sha256"][p] for p in
                                            (guard.PROVIDER_ELF_SCRIPT, guard.PROVIDER_ELF_TEST)}
    assert row["loader_compatibility"] is False and row["artifact_admission"] is False
    assert guard.verify(repo)["stage"] == "SOURCE_BRIDGE_HOLD"
    if defect == "missing_successor":
        del manifest[name]
    elif defect == "prior_pin":
        row["prior_files_sha256"][guard.PROVIDER_ELF_SCRIPT] = "0" * 64
    elif defect == "loader_admit":
        row["loader_compatibility"] = True
    else:
        p = repo / guard.PROVIDER_ELF_SCRIPT
        p.write_bytes(p.read_bytes() + b"\n# unreviewed\n")
    path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match="PROVIDER_ELF_(RAW_TAG_SUCCESSOR_INVALID|SOURCE_BYTES_DRIFT)"):
        guard.verify(repo)


@pytest.mark.parametrize("defect", ["missing", "prior_pin", "extra_download", "causal_claim", "bytes"])
def test_signed_elf_differential_successor_is_static_only(repo, defect):
    path = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(path.read_text())
    name = guard.SIGNED_ELF_DIFFERENTIAL_SUCCESSOR
    row = manifest[name]
    assert row["prior_files_sha256"] == manifest[guard.P0AB_SOURCE_REVISION]["measurement"]["current_sha256"]
    assert row["additional_download"] is False and row["transformation_cause_verified"] is False
    assert guard.verify(repo)["automatic_go"] is False
    if defect == "missing":
        del manifest[name]
    elif defect == "prior_pin":
        row["prior_files_sha256"][guard.P0AB_MEASUREMENT_PATHS[0]] = "0" * 64
    elif defect == "extra_download":
        row["additional_download"] = True
    elif defect == "causal_claim":
        row["transformation_cause_verified"] = True
    else:
        p = repo / guard.P0AB_MEASUREMENT_PATHS[0]
        p.write_bytes(p.read_bytes() + b"\n# unreviewed\n")
    path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match="SIGNED_ELF_DIFFERENTIAL_SUCCESSOR_INVALID|TOOLCHAIN_MEASUREMENT_BYTES_DRIFT"):
        guard.verify(repo)


@pytest.mark.parametrize("defect", ["unprotected","wrong_runner","job_auth","job_env","new_timeout",
    "step_token","step_fatal","step_budget","exec_payload","fetch_payload","cli_args","wrong_module",
    "output_dir","overwrite","upload_token","upload_fatal","missing_step","extra_quorum"])
def test_provider_elf_step_exact_readonly_nonfatal_observer(defect):
    doc = _previous_observer_ci_document()
    guard._control_custody_observation_contract(doc)
    job=doc["jobs"]["control-resolute-observation"]
    step,upload=job["steps"][-2:]
    if defect=="unprotected":job["if"]="${{ always() }}"
    elif defect=="wrong_runner":job["runs-on"]="ubuntu-24.04"
    elif defect=="job_auth":job["permissions"]["id-token"]="write"
    elif defect=="job_env":job["environment"]="production"
    elif defect=="new_timeout":job["timeout-minutes"]=60
    elif defect=="step_token":step["env"]={"GH_TOKEN":"${{ github.token }}"}
    elif defect=="step_fatal":step["continue-on-error"]=False
    elif defect=="step_budget":step["timeout-minutes"]=9
    elif defect=="exec_payload":step["run"]+="\nldd ./candidate.so"
    elif defect=="fetch_payload":step["run"]+="\ncurl https://fixture.invalid/package.zip"
    elif defect=="cli_args":step["run"]=step["run"].replace("scripts.rc6_cp311_provider_elf_observation", "scripts.rc6_cp311_provider_elf_observation --root /var")
    elif defect=="wrong_module":step["run"]=step["run"].replace("scripts.rc6_cp311_provider_elf_observation","scripts.rc6_control_ci_wheel_acquisition")
    elif defect=="output_dir":upload["with"]["path"]="${{ runner.temp }}"
    elif defect=="overwrite":upload["with"]["overwrite"]=True
    elif defect=="upload_token":upload["env"]={"GH_TOKEN":"${{ secrets.TOKEN }}"}
    elif defect=="upload_fatal":upload["continue-on-error"]=False
    elif defect=="missing_step":job["steps"].pop()
    elif defect=="extra_quorum":doc["jobs"]["application"]["needs"].append("control-resolute-observation")
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_(RESOLUTE|CUSTODY)_OBSERVATION_"):
        guard._control_custody_observation_contract(doc)


@pytest.mark.parametrize("defect", ["missing","previous","previous_ci","authority","helper_pin","helper_drift",
                                   "test_drift","union_drift","old_pin","hosted_old_pin","hosted_new_pin","strict_mode","exit_zero","network"])
def test_provider_elf_successor_preserves_previous_pins(repo,defect):
    p=repo/"ops/policy/retired-workflows.json"
    doc=json.loads(p.read_text()); successor=doc[guard.PROVIDER_ELF_SUCCESSOR]
    code="PROVIDER_ELF_SUCCESSOR_INVALID"
    if defect=="missing":del doc[guard.PROVIDER_ELF_SUCCESSOR]
    elif defect=="previous":successor["previous_attested_key_successor_sha256"]="d"*64
    elif defect=="previous_ci":successor["previous_ci_sha256"]="d"*64
    elif defect=="authority":successor["artifact_admission"]=True
    elif defect=="helper_pin":successor["files_sha256"][guard.PROVIDER_ELF_SCRIPT]="d"*64
    elif defect=="hosted_old_pin":successor["previous_hosted_canary_test_sha256"]="d"*64
    elif defect=="hosted_new_pin":successor["current_hosted_canary_test_sha256"]="d"*64
    elif defect=="strict_mode":successor["strict_stock_ownership_required"]=False
    elif defect=="exit_zero":successor["cli_hold_exit"]=0
    elif defect=="network":successor["network_access"]=True
    elif defect in ("helper_drift","test_drift","union_drift"):
        name={"helper_drift":guard.PROVIDER_ELF_SCRIPT,"test_drift":guard.PROVIDER_ELF_TEST,
              "union_drift":guard.PROVIDER_ELF_UNION}[defect]
        path=repo/name;path.write_bytes(path.read_bytes()+b"\nsource drift\n")
        code="PROVIDER_ELF_SOURCE_BYTES_DRIFT"
    elif defect=="old_pin":
        doc[guard.ATTESTED_KEY_SUCCESSOR]["current_ci_sha256"]="d"*64
        code="ATTESTED_KEY_SUCCESSOR_INVALID"
    p.write_text(json.dumps(doc))
    check_red(repo,code)


@pytest.mark.parametrize('defect', ['missing', 'prior_pin', 'loader_admit', 'relocation_admit', 'plt_semantics', 'source_bytes'])
def test_provider_plt_successor_preserves_prior_evidence_and_denies_authority(repo, defect):
    path = repo / 'ops/policy/retired-workflows.json'
    manifest = json.loads(path.read_text()); name = guard.PROVIDER_ELF_PLT_SUCCESSOR
    row = manifest[name]
    assert row['prior_files_sha256'] == manifest[guard.PROVIDER_ELF_RAW_TAG_SUCCESSOR]['current_files_sha256']
    assert row['loader_compatibility'] is row['relocation_binding'] is row['plt_contents_semantics'] is False
    assert guard.verify(repo)['automatic_go'] is False
    if defect == 'missing': del manifest[name]
    elif defect == 'prior_pin': row['prior_files_sha256'][guard.PROVIDER_ELF_SCRIPT] = '0'*64
    elif defect == 'loader_admit': row['loader_compatibility'] = True
    elif defect == 'relocation_admit': row['relocation_binding'] = True
    elif defect == 'plt_semantics': row['plt_contents_semantics'] = True
    else:
        p = repo / guard.PROVIDER_ELF_SCRIPT
        p.write_bytes(p.read_bytes()+b'\n# unreviewed\n')
    path.write_text(json.dumps(manifest))
    with pytest.raises(guard.WorkflowAuthorityRed, match='PROVIDER_ELF_(PLT_SUCCESSOR_INVALID|SOURCE_BYTES_DRIFT)'):
        guard.verify(repo)


@pytest.mark.parametrize("defect", ["missing", "prior_host", "runtime", "universal", "same_document", "host_bytes", "case_bytes", "transport_bytes"])
def test_bounded_postflight_successor_preserves_both_prior_roles(repo, defect):
    p = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(p.read_text()); row = manifest[guard.BOUNDED_POSTFLIGHT_SUCCESSOR]
    assert row["prior_host_sha256"] == manifest[guard.LOCAL_BINDING_EXTENSION]["files_sha256"][guard.BOUNDED_POSTFLIGHT_HOST]
    assert row["prior_host_sha256"] == manifest[guard.NEW_KEY_PROBE_EXTENSION]["files_sha256"][guard.BOUNDED_POSTFLIGHT_HOST]
    assert guard.verify(repo)["automatic_go"] is False
    if defect == "missing": del manifest[guard.BOUNDED_POSTFLIGHT_SUCCESSOR]
    elif defect == "prior_host": row["prior_host_sha256"] = "0" * 64
    elif defect in {"runtime", "universal", "same_document"}:
        key = {"runtime": "runtime_authority", "universal": "universal_sql_authority", "same_document": "same_document_authority"}[defect]
        row[key] = True
    else:
        path = repo / {"host_bytes": guard.BOUNDED_POSTFLIGHT_HOST,
                       "case_bytes": "scripts/rc6_trader_bounded_postflight.py",
                       "transport_bytes": "scripts/rc6_dashboard_playwright_postdeploy.py"}[defect]
        path.write_bytes(path.read_bytes() + b"\n# drift\n")
    p.write_text(json.dumps(manifest))
    check_red(repo, "BOUNDED_POSTFLIGHT_(SUCCESSOR_INVALID|SOURCE_BYTES_DRIFT)")


@pytest.mark.parametrize("defect", ["missing", "prior", "runtime", "live_readiness", "universal", "test_bytes"])
def test_family_historical_successor_remains_bounded_source_only(repo, defect):
    p = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(p.read_text()); row = manifest[guard.FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR]
    prior = manifest[guard.BOUNDED_POSTFLIGHT_SUCCESSOR]["current_files_sha256"]
    assert row["prior_files_sha256"] == {name: prior[name] for name in guard.FAMILY_HISTORICAL_FIRST_PAGE_FILES}
    assert guard.verify(repo)["automatic_go"] is False
    if defect == "missing": del manifest[guard.FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR]
    elif defect == "prior": row["prior_files_sha256"][guard.FAMILY_HISTORICAL_FIRST_PAGE_FILES[0]] = "0" * 64
    elif defect in {"runtime", "live_readiness", "universal"}:
        key = {"runtime": "runtime_authority", "live_readiness": "live_readiness_authority", "universal": "universal_sql_authority"}[defect]
        row[key] = True
    else:
        path = repo / guard.FAMILY_HISTORICAL_FIRST_PAGE_FILES[1]
        path.write_bytes(path.read_bytes() + b"\n# drift\n")
    p.write_text(json.dumps(manifest))
    check_red(repo, "(FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_INVALID|BOUNDED_POSTFLIGHT_SOURCE_BYTES_DRIFT)")


@pytest.mark.parametrize("defect", ["missing", "prior", "release", "test_bytes"])
def test_shared_catalog_fixture_cannot_drop_reviewed_pins(repo, defect):
    p = repo / "ops/policy/retired-workflows.json"
    manifest = json.loads(p.read_text()); row = manifest[guard.SHARED_CATALOG_FIXTURE_SUCCESSOR]
    reviewed = {*guard.BOUNDED_POSTFLIGHT_FILES, *guard.MANAGED_SAME_DOCUMENT_FILES,
                *guard.MANAGED_SUSPENDED_RUNTIME_TRANSITION_FILES}
    assert reviewed <= set(guard.SOURCE_HOLD_FIXTURE_FILES)
    assert row["previous_canary_test_sha256"] == manifest[guard.PROVIDER_ELF_SUCCESSOR]["current_hosted_canary_test_sha256"]
    assert guard.verify(repo)["automatic_go"] is False
    if defect == "missing": del manifest[guard.SHARED_CATALOG_FIXTURE_SUCCESSOR]
    elif defect == "prior": row["previous_canary_test_sha256"] = "0" * 64
    elif defect == "release": row["release_authority"] = True
    else:
        path = repo / guard.ATTESTED_KEY_HOSTED_TEST
        path.write_bytes(path.read_bytes() + b"\n# drift\n")
    p.write_text(json.dumps(manifest))
    check_red(repo, "(SHARED_CATALOG_FIXTURE_SUCCESSOR_INVALID|CONTROL_CANARY_HOSTED_BYTES_DRIFT)")




def test_current_ci_cannot_be_misrepresented_as_historical_observer_contract():
    from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as selector
    from scripts.rc6_ancestor_boundary_ci_constants_v3 import Hold
    raw = (ROOT / guard.WORKFLOWS / "ci.yml").read_bytes()
    current = guard._ancestor_boundary_v3_yaml_bytes(raw)
    with pytest.raises(guard.WorkflowAuthorityRed, match="CONTROL_CUSTODY_OBSERVATION_QUORUM_DENIED"):
        guard._control_custody_observation_contract(current)
    old = _previous_observer_ci_document()
    current["jobs"]["application"]["needs"].remove(selector.JOB)
    with pytest.raises(Hold):
        selector.verify_ci_extension(old, current)

"""Monotonic source-only V3 catalogue: canonical 53-to-51 projection.

Previous rows and source pins remain unchanged. The caller must supply the
independently sealed actor, custody and workflow digests. Never use a digest
computed from untrusted input as approval. No host or dispatch authority.
"""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat

from scripts import rc6_ancestor_boundary_contract_v3 as actor

REVISION = "github_managed_ancestor_boundary_metadata_v3_source_custody_20261231"
SCHEMA = "rc6.ancestor-boundary-v3-catalog-source-custody.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
MODULE = "scripts/rc6_ancestor_boundary_catalog_custody_v3.py"
SELECTOR_MODULE = "scripts/rc6_ancestor_boundary_ci_selector_v3.py"
SELECTOR_TEST = "tests/test_rc6_ancestor_boundary_ci_selector_v3.py"
DECLARATION_MODULE = "scripts/rc6_ancestor_boundary_declaration_quorum_v3.py"
DIAGNOSTIC_MODULES = frozenset({"scripts/rc6_ancestor_boundary_ci_constants_v3.py",
    "scripts/rc6_ancestor_boundary_ci_workflow_contract_v3.py","scripts/rc6_ancestor_boundary_route_diagnostic_v3.py",
    "scripts/rc6_ancestor_boundary_node_routes_v3.py", "scripts/rc6_ancestor_boundary_diagnostic_ci_jobs_v3.py",
    "scripts/rc6_ancestor_boundary_diagnostic_receipt_v3.py","scripts/rc6_ancestor_boundary_prior_receipt_job_v3.py"})
REST_CONSUMER_MODULE = "scripts/rc6_ancestor_boundary_ci_witness_receipt_v3.py"
REST_DEPENDENCY_MODULE = "scripts/rc6_r163_trusted_postrun_byte_audit.py"
REST_DEPENDENCY_SHA256 = "dbb155348c00288c5d634ced26782d23fa60fc03fb55e35feac2ae0fe24c3ebe"
IDENTITY_MODULE = "scripts/rc6_control_selector_identity.py"
IDENTITY_SHA256 = "a4c730fa7de13fc4c38a4a8d06729e20440c598c1f88de2b1a3d5365ef5e8af8"
CI_WORKFLOW = ".github/workflows/ci.yml"
CI_PREVIOUS_RAW_SHA = "8176feff02f4c85076c384b8b42b093d06a69155644cfbcf952c674f30e807f2"
# The historical measurement test source pin remains immutable; V3
# explicitly transitions only this current test to the additive CI graph.
CURRENT_SCOPE_TEST="tests/test_rc6_main_ci_scope.py"
CURRENT_SCOPE_TEST_PRIOR_SHA="62b3a9ab64280b800859631169fe79acb6994343a68199594e7458bb670b7517"
CURRENT_SCOPE_TEST_PRIOR_ROW="source_hold_hosted_toolchain_measurement_revision_20261227"
DUAL_PLAN="ops/policy/rc6-dual-suite-plan-v1.json"
DUAL_PLAN_PRIOR_SHA="5360ac47bfb8a94771e752a117053cee0a8c812ec1589c0160bab976e796cecf"
DUAL_PLAN_CURRENT_SHA="8a8d02d938ef5f7a386a59ea9cdf2748c4f2ef945e0f3fc515f1ea28a3deaa51"
_DUAL_PLAN_PRIOR_SCOPE_ROW={
    "classification":"CONTROL_ONLY_SOURCE_BOUND","declared_selector_count":60,
    "declared_selector_sha256":"420220d7288f6be95f07c36137a177b34aa062da5827280501fa7ee8647e97f0",
    "historical_exact_nodes":[],"path":CURRENT_SCOPE_TEST,
    "source_blob":"15bf8bf6180930f13ef3b6d5474dab98d11bc0f8",
    "source_sha256":CURRENT_SCOPE_TEST_PRIOR_SHA,"whole_historical":False,
}

NEW_PINS = frozenset({MODULE, "tests/test_rc6_ancestor_boundary_catalog_custody_v3.py", SELECTOR_MODULE, SELECTOR_TEST, DECLARATION_MODULE, REST_CONSUMER_MODULE}) | DIAGNOSTIC_MODULES
FALSE_FIELDS = actor.FALSE_FIELDS
Hold = actor.Hold
digest = actor.digest_row
hex_digest = actor.hex_digest
# No migration of any immutable V2 legacy fixture. The only reviewed
# current test transition is the source-only topology test outside that set.
TRANSITION = frozenset({CI_WORKFLOW,CURRENT_SCOPE_TEST,DUAL_PLAN})
MAX_SOURCE_BYTES = 2 * 1024 * 1024
CURRENT_V3_TEST_PATHS = frozenset(p for p in (actor.NEW_PATHS | NEW_PINS) if p.startswith("tests/"))
# Exact V2 fixture files whose old catalog/manifest assertions must still
# execute at the immutable V2 SHA, not against an altered 53-row fixture.
LEGACY_V2_TEST_PATHS = frozenset({
    "tests/test_rc6_a386_source_custody_successor.py", "tests/test_rc6_ancestor_catalog_custody.py",
    "tests/test_rc6_ancestor_pre_repair_authority.py", "tests/test_rc6_ci_schedule_diagnostic_authority.py",
    "tests/test_rc6_control_provenance_canary.py", "tests/test_rc6_current_metadata_broad_authority.py",
    "tests/test_rc6_fci_namespace_authority_v2.py", "tests/test_rc6_main_transition_guard.py",
    "tests/test_rc6_pre_repair_catalog_custody.py", "tests/test_rc6_pre_repair_v2_guard_extension.py",
    "tests/test_rc6_workflow_authority_guard.py",
    # HEAD81/85 official canonical product scan identified additional
    # predecessor-only assertions. Both exact bytes also exist at BASE_SOURCE.
    "tests/test_rc6_ancestor_pre_repair_authority_v2.py",
    "tests/test_rc6_retired_history_preclaim_readonly.py",
})
RETIRED_LEGACY_TEST="tests/test_rc6_retired_history_preclaim_readonly.py"
RETIRED_LEGACY_TEST_SHA="79bbbea14d801f8622da9b10d1f8551a0321f1dc0495823474af75c814995e4d"
RETIRED_LEGACY_TEST_ROW="github_managed_retired_history_budget_successor_20261230"
V2_ACTOR_LEGACY_TEST="tests/test_rc6_ancestor_pre_repair_authority_v2.py"
V2_ACTOR_LEGACY_TEST_SHA="8f0017ca6e01f9178987c2ae68251f698130294d13f82481aa115d1c522be381"
SELECTOR_STATE = "HISTORICAL_FIXTURE_EXECUTION_AND_CURRENT_CONTROL_RECEIPT_REQUIRED"


def exact_selector_fields():
    return {"state": SELECTOR_STATE, "current_v3_tests": sorted(CURRENT_V3_TEST_PATHS),
            "historical_v2_tests": sorted(LEGACY_V2_TEST_PATHS),
            "historical_source_sha": actor.BASE_SOURCE, "historical_source_tree": actor.BASE_TREE,
            "current_product_coverage_preserved": True, "exact_same_run_receipt_required": True,
            "declaration_quorum_schema": "rc6.v3-declaration-quorum.v2",
            "route_diagnostics": ["ancestor-boundary-v3-control-route-diagnostic", "ancestor-boundary-v3-product-route-diagnostic"],
            "route_diagnostic_authority": False,
            "prior_route_receipt_role":"OBSERVATION_ONLY",
            "prior_route_receipt_job":"ancestor-boundary-v3-prior-route-receipt",
            "prior_route_receipt_authority":False,
            "selector_identity_source_sha256": {IDENTITY_MODULE: IDENTITY_SHA256, REST_DEPENDENCY_MODULE: REST_DEPENDENCY_SHA256},
            "delegation_authority": False, "skip_authority": False, "selector_activation": False}


def legacy_fixture_pins(base):
    b = actor.historical_manifest(base)
    old_actor = b[actor.PREVIOUS_REVISION]["new_files_sha256"]
    effective = b[actor.PREVIOUS_CUSTODY_REVISION]["current_source_sha256"]
    pins = {p: h for p,h in {**old_actor, **effective}.items() if p in LEGACY_V2_TEST_PATHS}
    retired=b[RETIRED_LEGACY_TEST_ROW]["current_files_sha256"][RETIRED_LEGACY_TEST]
    need(RETIRED_LEGACY_TEST not in pins and retired==RETIRED_LEGACY_TEST_SHA
         and pins.get(V2_ACTOR_LEGACY_TEST)==V2_ACTOR_LEGACY_TEST_SHA,"LEGACY_EXTRA_PINS")
    pins[RETIRED_LEGACY_TEST]=retired
    need(set(pins) == LEGACY_V2_TEST_PATHS and all(hex_digest(v) for v in pins.values()), "LEGACY_FIXTURE_PINS")
    return pins


def selector_inventory(manifest, *, current_v3_tests, historical_v2_tests, **verification):
    """Authenticate exact selector inventory, NOT execution or skip authority.

    CI must run the 13 old test modules in exact independently authenticated V2
    checkout, and eight new modules under current+product controls. Until
    same-run exact execution/quorum is integrated no legacy exclusion is legal.
    """
    row, _, _, old = validate_row(manifest, **verification)
    need(type(current_v3_tests) is list and current_v3_tests == sorted(CURRENT_V3_TEST_PATHS)
         and type(historical_v2_tests) is list and historical_v2_tests == sorted(LEGACY_V2_TEST_PATHS), "SELECTOR_INVENTORY")
    return {**row["selector_scope"], "historical_fixture_pins": legacy_fixture_pins(old)}



def need(ok, reason):
    if not ok:
        raise Hold("ANCESTOR_BOUNDARY_V3_CATALOG_" + reason)


def row_fields(*, actor_sha256, new_pins, current_ci_sha256, current_scope_test_sha256, current_dual_plan_sha256):
    return {"schema": SCHEMA, "role": ROLE, "source_stage": "CONFIGURED_MAIN",
            "provenance_mode": "GITHUB_MANAGED_V1", "base_manifest_sha256": actor.BASE_MANIFEST_CANONICAL_SHA,
            "previous_custody_revision_sha256": actor.PREVIOUS_CUSTODY_SHA256,
            "actor_revision_sha256": actor_sha256, "new_files_sha256": dict(new_pins),
            "prior_source_sha256": {CI_WORKFLOW: CI_PREVIOUS_RAW_SHA,CURRENT_SCOPE_TEST:CURRENT_SCOPE_TEST_PRIOR_SHA,DUAL_PLAN:DUAL_PLAN_PRIOR_SHA},
            "current_source_sha256": {CI_WORKFLOW: current_ci_sha256,CURRENT_SCOPE_TEST:current_scope_test_sha256,DUAL_PLAN:current_dual_plan_sha256}, "selector_scope": exact_selector_fields(),
            **{k: False for k in FALSE_FIELDS}}


def validate_row(manifest, *, expected_revision_sha256, expected_actor_revision_sha256,
                 expected_workflow_semantic_sha256, managed_stage):
    need(managed_stage is True and type(manifest) is dict and len(manifest) == actor.BASE_COUNT + 2,
         "STAGE_OR_COUNT")
    need(all(hex_digest(v) for v in (expected_revision_sha256, expected_actor_revision_sha256,
                                   expected_workflow_semantic_sha256)), "INDEPENDENT_PINS_REQUIRED")
    # Copy entire document before projecting; no mutable nested row aliases.
    snapshot = json.loads(actor.canonical(manifest))
    row = snapshot.get(REVISION)
    need(type(row) is dict and digest(row) == expected_revision_sha256, "ROW_PIN")
    new_pins = row.get("new_files_sha256")
    need(type(new_pins) is dict and set(new_pins) == NEW_PINS and all(hex_digest(v) for v in new_pins.values()),
         "NEW_PINS")
    current_ci = row.get("current_source_sha256")
    need(type(current_ci) is dict and set(current_ci)==TRANSITION
         and all(hex_digest(v) for v in current_ci.values())
         and current_ci[CI_WORKFLOW]!=CI_PREVIOUS_RAW_SHA
         and current_ci[CURRENT_SCOPE_TEST]!=CURRENT_SCOPE_TEST_PRIOR_SHA
         and current_ci[DUAL_PLAN]==DUAL_PLAN_CURRENT_SHA,"CI_TRANSITION_PIN")
    need(actor.canonical(row) == actor.canonical(row_fields(actor_sha256=expected_actor_revision_sha256,
                         new_pins=new_pins,current_ci_sha256=current_ci[CI_WORKFLOW],
                         current_scope_test_sha256=current_ci[CURRENT_SCOPE_TEST],current_dual_plan_sha256=current_ci[DUAL_PLAN])), "ROLE_OR_TRANSITION")
    actor_manifest = {k: v for k,v in snapshot.items() if k != REVISION}
    actor_row = actor.validate_row(actor_manifest, expected_revision_sha256=expected_actor_revision_sha256,
                                   expected_workflow_semantic_sha256=expected_workflow_semantic_sha256,
                                   managed_stage=managed_stage)
    prior_manifest = actor.historical_manifest({k:v for k,v in actor_manifest.items() if k != actor.REVISION})
    need(prior_manifest[CURRENT_SCOPE_TEST_PRIOR_ROW]["files_sha256"][CURRENT_SCOPE_TEST]
         ==CURRENT_SCOPE_TEST_PRIOR_SHA and CURRENT_SCOPE_TEST not in LEGACY_V2_TEST_PATHS,"CURRENT_SCOPE_PRIOR_PIN")
    need(prior_manifest[actor.PREVIOUS_CUSTODY_REVISION]["current_source_sha256"][DUAL_PLAN]
         ==DUAL_PLAN_PRIOR_SHA,"DUAL_PLAN_PRIOR_PIN")
    historical = prior_manifest[actor.PREVIOUS_REVISION]["new_files_sha256"]
    need(type(historical) is dict and len(historical) == 15 and all(hex_digest(v) for v in historical.values()),
         "V2_PIN_SET")
    need(not (NEW_PINS & actor.NEW_PATHS) and not (NEW_PINS | actor.NEW_PATHS) & historical.keys()
         and not (NEW_PINS | actor.NEW_PATHS) & actor.HISTORICAL_SOURCE_PINS.keys(), "PATH_CONFLICT")
    # Each returned projection is independently detached from input and siblings.
    return (json.loads(actor.canonical(row)), json.loads(actor.canonical(actor_row)),
            json.loads(actor.canonical(actor_manifest)), json.loads(actor.canonical(prior_manifest)))


def validate(manifest, **verification):
    """Public exact historical projection; never remove rows without both pins."""
    return validate_row(manifest, **verification)[3]


def _stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _source_bytes(root, path, allowed):
    # Descriptor-relative, exact caller-owned source paths only. O_NONBLOCK
    # before fstat avoids FIFO blocking. All FDs closed independently on fault.
    need(type(path) is str and path in allowed and all(p not in ("", ".", "..") for p in path.split("/")), "PATH")
    root = Path(root).absolute()
    need(not any(p.is_symlink() for p in (root, *root.parents)), "ROOT")
    dirs = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            current = os.open(root, dirs)
            stack.callback(os.close, current)
            root_fd = current
            root_pin = _stamp(os.fstat(root_fd))
            need(root_pin == _stamp(root.lstat()), "ROOT_ALIAS")
            ancestry = []
            parts = path.split("/")
            for part in parts[:-1]:
                parent = current
                current = os.open(part, dirs, dir_fd=parent)
                stack.callback(os.close, current)
                before = _stamp(os.fstat(current))
                need(before == _stamp(os.stat(part, dir_fd=parent, follow_symlinks=False)), "PATH_ALIAS")
                ancestry.append((parent, part, current, before))
            leaf = os.open(parts[-1], flags, dir_fd=current)
            stack.callback(os.close, leaf)
            st = os.fstat(leaf)
            before = _stamp(st)
            need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= MAX_SOURCE_BYTES and
                 before == _stamp(os.stat(parts[-1], dir_fd=current, follow_symlinks=False)), "SOURCE")
            raw = bytearray()
            while len(raw) <= MAX_SOURCE_BYTES:
                chunk = os.read(leaf, min(8192, MAX_SOURCE_BYTES+1-len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            need(len(raw) == st.st_size and before == _stamp(os.fstat(leaf)) ==
                 _stamp(os.stat(parts[-1], dir_fd=current, follow_symlinks=False)), "SOURCE_DRIFT")
            for parent, part, fd, pin in ancestry:
                need(pin == _stamp(os.fstat(fd)) == _stamp(os.stat(part, dir_fd=parent, follow_symlinks=False)), "PATH_ALIAS")
            need(root_pin == _stamp(os.fstat(root_fd)) == _stamp(root.lstat()), "ROOT_DRIFT")
            return bytes(raw)
    except OSError:
        raise Hold("ANCESTOR_BOUNDARY_V3_CATALOG_SOURCE_IO") from None


def project_previous_dual_plan(raw, current_test):
    """Authenticate exact one-row repin, not a changed collection partition.

    Derive the reviewed current declaration row from actual source bytes.
    Invert it byte-exactly, requiring original immutable V2 plan digest.
    Every other byte, classification, historical route and selector count
    is fixed. No new exclusions or delegation authority can result.
    """
    from scripts.rc6_control_selector_identity import selectors
    need(type(raw) is bytes and hashlib.sha256(raw).hexdigest()==DUAL_PLAN_CURRENT_SHA
         and type(current_test) is bytes,"DUAL_PLAN_CURRENT_PIN")
    value=json.loads(raw)
    need(type(value) is dict and type(value.get("source_inventory")) is list,"DUAL_PLAN_SHAPE")
    rows=value["source_inventory"]
    matched=[i for i,row in enumerate(rows) if type(row) is dict and row.get("path")==CURRENT_SCOPE_TEST]
    need(len(rows)==97 and len(matched)==1,"DUAL_PLAN_INVENTORY")
    declared=selectors(CURRENT_SCOPE_TEST,current_test)
    expected={**_DUAL_PLAN_PRIOR_SCOPE_ROW,"declared_selector_count":len(declared),
              "declared_selector_sha256":digest(declared),
              "source_sha256":hashlib.sha256(current_test).hexdigest(),
              "source_blob":hashlib.sha1(b"blob "+str(len(current_test)).encode()+b"\0"+current_test).hexdigest()}
    need(len(declared)==_DUAL_PLAN_PRIOR_SCOPE_ROW["declared_selector_count"]
         and rows[matched[0]]==expected,"DUAL_PLAN_SCOPE_ROW")
    rows[matched[0]]=dict(_DUAL_PLAN_PRIOR_SCOPE_ROW)
    old=(json.dumps(value,sort_keys=True,indent=2,ensure_ascii=True)+"\n").encode("ascii")
    need(hashlib.sha256(old).hexdigest()==DUAL_PLAN_PRIOR_SHA,"DUAL_PLAN_PREVIOUS_PIN")
    return old


def effective_dual_plan_pins(pins, transition=None):
    """Apply only the already authenticated V3 plan successor to a pin map."""
    if transition is None:return pins
    need(transition==(DUAL_PLAN_PRIOR_SHA,DUAL_PLAN_CURRENT_SHA),"DUAL_PLAN_TRANSITION")
    if DUAL_PLAN not in pins:return pins
    need(pins[DUAL_PLAN]==DUAL_PLAN_PRIOR_SHA,"DUAL_PLAN_PREDECESSOR")
    return {**pins,DUAL_PLAN:DUAL_PLAN_CURRENT_SHA}


def verify_sources(root, manifest, *, yaml_load_bytes, **verification):
    row, actor_row, _, historical = validate_row(manifest, **verification)
    pins = {**legacy_fixture_pins(historical), **historical[actor.PREVIOUS_REVISION]["new_files_sha256"], **actor.HISTORICAL_SOURCE_PINS,
            **actor_row["new_files_sha256"], **row["new_files_sha256"], **row["current_source_sha256"],
            **row["selector_scope"]["selector_identity_source_sha256"]}
    from scripts import rc6_a14_guard_transition as a14
    if (Path(root)/a14.MARKER).exists() or (Path(root)/a14.MARKER).is_symlink():
        from scripts import rc6_workflow_authority_guard as guard
        pins=a14.effective(pins,guard._a14_route_transition(root,managed=verification["managed_stage"]))
    allowed = frozenset(pins)
    workflow_raw = None
    ci_raw = None
    plan_raw = None
    test_raw = None
    for path, pin in sorted(pins.items()):
        raw = _source_bytes(root, path, allowed)
        need(hashlib.sha256(raw).hexdigest() == pin, "SOURCE_BYTES")
        if path == actor.WORKFLOW:
            workflow_raw = raw
        if path == CI_WORKFLOW:
            ci_raw = raw
        if path == DUAL_PLAN:
            plan_raw = raw
        if path == CURRENT_SCOPE_TEST:
            test_raw = raw
    if hashlib.sha256(plan_raw).hexdigest()==a14.COMBINED_PLAN_SHA:
        plan_raw=a14.project_v3_plan(plan_raw)
    project_previous_dual_plan(plan_raw,test_raw)
    # Parse exact pinned bytes, never reopen a potentially changed path.
    try:
        parsed = yaml_load_bytes(workflow_raw)
        need(type(parsed) is dict and parsed.get("name") == actor.NAME
             and digest(parsed) == actor_row["workflow_semantic_sha256"], "WORKFLOW_SEMANTICS")
    except Hold:
        raise
    except Exception:
        raise Hold("ANCESTOR_BOUNDARY_V3_CATALOG_WORKFLOW_PARSE") from None
    # Pure source contract has no dependency on selector execution. New CI raw bytes were
    # independently pinned above. Recover exact old raw and full YAML to keep
    # every historical CI guard invariant; the new role is additive only.
    from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as selector
    need(type(ci_raw) is bytes,"CI_RAW_MISSING")
    previous_ci=selector.project_previous_ci_bytes(ci_raw)
    selector.verify_ci_extension(yaml_load_bytes(previous_ci),yaml_load_bytes(ci_raw))
    need(actor.FILENAME not in historical["workflow_catalog"] and actor.FILENAME not in historical["operating_workflows"],
         "NO_OPERATING_ROLE")
    return historical

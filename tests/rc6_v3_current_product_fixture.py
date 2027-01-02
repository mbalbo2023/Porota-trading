"""Current-only fixture adapters; independently authenticate V3 before projecting.

Historical original test modules remain immutable. These local helpers supply
the source-only predecessor projection and the exact V3 plan transition to
current successor regressions, never admission or runtime authority.
"""
import json
import shutil
from pathlib import Path
from scripts import rc6_ancestor_boundary_contract_v3 as A
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as C
from scripts import rc6_workflow_authority_guard as G

ROOT = Path(__file__).resolve().parents[1]

def _authenticated():
    m=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    opts=G._ancestor_boundary_v3_validation(managed=True)
    prior=C.verify_sources(ROOT,m,yaml_load_bytes=G._ancestor_boundary_v3_yaml_bytes,
                           expected_a14_module_sha256=G.A14_ROUTE_TRANSITION_SHA256,**opts)
    assert A.digest_row(prior)==A.BASE_MANIFEST_CANONICAL_SHA
    row=m[C.REVISION]
    transition=(row["prior_source_sha256"][C.DUAL_PLAN],row["current_source_sha256"][C.DUAL_PLAN])
    assert transition==(C.DUAL_PLAN_PRIOR_SHA,C.DUAL_PLAN_CURRENT_SHA)
    return prior, transition

def current_prior():
    return _authenticated()[0]

def current_plan_transition():
    return _authenticated()[1]

def current_a14_transition():
    _authenticated()
    transition=G._a14_route_transition(ROOT,managed=True)
    if transition is None:
        raise ValueError("A14_CURRENT_TEST_TRANSITION_REQUIRED")
    return transition


def current_host_transition(root):
    # Real source-only observation; private test fixtures must carry all seven
    # exact postimages and the same sealed transition intent.
    _authenticated()
    transition = G.p1_b4_source_transition.observe(
        root, managed=True, has_v3=True,
        expected_digest=G.P1_B4_SOURCE_TRANSITION_SHA256)
    if transition is None:
        raise G.p1_b4_source_transition.Hold("CURRENT_TEST_TRANSITION_MISSING")
    return transition


def copy_current_host_fixture(root):
    root = Path(root)
    module = G.p1_b4_source_transition
    current_host_transition(ROOT)
    for name in sorted(module.PATHS | {module.INTENT}):
        source = ROOT / name
        target = root / name
        if target.is_symlink():
            raise module.Hold("CURRENT_TEST_FIXTURE_ALIAS")
        if target.exists():
            if target.read_bytes() != source.read_bytes():
                raise module.Hold("CURRENT_TEST_FIXTURE_DRIFT")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return current_host_transition(root)


def current_v2_catalog(root, manifest, *, yaml_load, **verification):
    # Preserve the caller's exact historical row and structural validation; the
    # current verifier separately enforces its independently sealed pin.
    G.pre_repair_v2_custody.validate_row(manifest, **verification)
    return G._v3_pre_repair_v2_catalog_extensions(root,manifest,
        v3_plan_transition=current_plan_transition(),managed=verification["managed_stage"],
        host_transition=current_host_transition(root), a14_transition=current_a14_transition())

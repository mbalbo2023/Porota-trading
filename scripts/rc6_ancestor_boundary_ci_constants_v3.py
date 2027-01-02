"""Immutable V3 CI source contract values; no runner, catalogue or guard imports."""
from scripts import rc6_ancestor_boundary_contract_v3 as actor

MODULE = "scripts/rc6_ancestor_boundary_ci_selector_v3.py"
TEST = "tests/test_rc6_ancestor_boundary_ci_selector_v3.py"
JOB = "ancestor-boundary-v3-selector"
WORKFLOW = ".github/workflows/ci.yml"
CURRENT_DIR = ".rc6-v3-current-control"
HISTORICAL_DIR = ".rc6-v3-immutable-v2"
WITNESS_FILE = "rc6-ancestor-boundary-v3-ci-witness.json"
PREVIOUS_CI_SHA256 = "8176feff02f4c85076c384b8b42b093d06a69155644cfbcf952c674f30e807f2"
PREVIOUS_CI_SEMANTIC_SHA256 = "9ad341349c318b19934133eee230222301a9284a90b94ab162a66be9c5598c94"
CHECKOUT = "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"
SETUP = "actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065"
UPLOAD = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
REFERENCE = "${{ github.event_name == 'pull_request' && github.event.pull_request.head.sha || github.sha }}"
FALSE_FIELDS = ("automatic_go", "runtime_authority", "artifact_admission", "release_authority",
                "selector_admission", "skip_authority", "delegation_authority")

class Hold(ValueError):
    pass

def need(ok, reason):
    if not ok:
        raise Hold("V3_CI_SELECTOR_" + reason)

def canonical(value): return actor.canonical(value)
def digest(value): return actor.digest_row(value)

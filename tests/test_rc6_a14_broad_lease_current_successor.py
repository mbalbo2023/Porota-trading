"""Current counterpart of the two archived exact broad REST lease cases.

Historical positive roundtrip remains immutable; the spent source must not
reacquire authority from current bytes. All REST/host context below is synthetic.
"""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock
import pytest
from scripts import rc6_current_metadata_broad_authority as a
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("created,started,canonical_created,canonical_started",[
    ("2026-12-30T15:00:00Z","2026-12-30T15:01:00Z",
     "2026-12-30T15:00:00Z","2026-12-30T15:01:00Z"),
    ("2026-12-30T15:00:00.1Z","2026-12-30T15:00:00.123456Z",
     "2026-12-30T15:00:00.100000Z","2026-12-30T15:00:00.123456Z"),
])
def test_spent_broad_lease_cannot_reacquire_current_authority(monkeypatch,created,started,canonical_created,canonical_started):
    source,tree,run,wid="a"*40,"b"*40,123,456
    row={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
         "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
         "repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "head_repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "triggering_actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "status":"in_progress","conclusion":None,"created_at":created,"run_started_at":started}
    identity={"source":source,"workflow_id":wid,"run_id":run}
    canonical=a._identity(row,**identity)
    assert canonical=={"created_at":canonical_created,"run_started_at":canonical_started}
    for changes in ({"created_at":"2026-12-31T15:00:00Z"},
                    {"run_attempt":2},{"run_number":True}):
        with pytest.raises(a.Hold):
            a._identity(dict(row,**changes),**identity)
    for changes in ({"created_at":"2026-12-30T15:00:00+00:00"},
                    {"run_started_at":"2026-12-30T15:00:00-03:00"}):
        with pytest.raises(a.managed.rest.PostrunEvidenceRed,match="MANAGED_RELEASE_TIMESTAMP"):
            a._identity(dict(row,**changes),**identity)

    m=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    v2_pin=guard.FCI_NAMESPACE_V2_REVISION_SHA256
    revision_pin=guard.CURRENT_METADATA_BROAD_REVISION_SHA256
    authority_row=a.validate_row(m,expected_revision_sha256=revision_pin,
                                 expected_v2_revision_sha256=v2_pin,managed_stage=True)
    v2_row=a.v2.validate_row(m,expected_revision_sha256=v2_pin,managed_stage=True)
    fci,schedule=a.v2.predecessor_rows(m)
    pins={**a.v2.effective_fixture_pins(fci["files_sha256"],v2_row),
          **a.v2.effective_fixture_pins(schedule["current_source_sha256"],v2_row),
          **v2_row["new_files_sha256"],**v2_row["current_fixture_sha256"],
          a.v2.PLAN:v2_row["current_plan_sha256"]}
    # This is a real old expected digest versus actual current bytes, not a
    # missing-source mock or a synthesized assertion failure.
    name="scripts/porota_actions_host.py"
    path=ROOT/name
    assert path.is_file() and not path.is_symlink()
    assert hashlib.sha256(path.read_bytes()).hexdigest()!=pins[name]

    monkeypatch.setattr(a,"context",lambda repo,phase:(repo,source,tree,run))
    for name,pair in a.first.HOST_ALIASES.items():
        monkeypatch.delenv(name,raising=False)
        monkeypatch.delenv(pair,raising=False)
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    client=Mock()
    kwargs=dict(client=client,control_repository=ROOT,historical_repository=ROOT,
                manifest=m,expected_revision_sha256=revision_pin,
                expected_v2_revision_sha256=v2_pin,yaml_load=guard._yaml)
    for phase in ("admit","observe"):
        with pytest.raises(a.Hold,match="FCI_NAMESPACE_AUTHORITY_SOURCE"):
            a.authenticate(phase=phase,**kwargs)
    assert client.mock_calls==[]

    # A deliberately source-mismatched predecessor proof cannot cross the
    # consumer boundary despite matching all remaining synthetic lease fields.
    expected={"synthetic_binding":True}
    proof={"schema":"rc6.broad-current-exact-one-shot-proof.v1",
           "lease":{"workflow_id":wid,"run_id":run,"run_attempt":1,"run_number":1,
                    "source_sha":"c"*40,"source_tree":tree,**canonical},
           "prior_failed_diagnostic_sha256":a.digest_row(a.v2.PREVIOUS_FAILURE),
           "historical_retired_declaration_sha256":a.digest_row(a.HISTORY),
           "authority_revision_sha256":a.digest_row(authority_row),
           "expected_sha256":a.digest_row(expected),"mutation_authority":False,
           "automatic_go":False,"integral_audit_authority":False}
    with pytest.raises(a.Hold,match="CURRENT_METADATA_BROAD_AUTHORITY_LEASE"):
        a.verify_host_context(ROOT,authority_row,expected,proof)

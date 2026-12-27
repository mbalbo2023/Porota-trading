import pytest
from scripts import rc6_rca_learning as rca
from scripts.rc6_rca_workflow_observation import metadata, JOB_NAMES

def args(kind="predeploy"):
    return dict(kind=kind, jobs={"jobs": [{"name": JOB_NAMES[kind], "id": 33,
                "run_id": 10, "run_attempt": 2}]}, run=10, attempt=2,
                source="a"*40, tree="b"*40, image="sha256:"+"c"*64,
                receipt=b"{}", observed_at="2026-12-26T23:00:00Z")

@pytest.mark.parametrize("kind", list(JOB_NAMES))
def test_exact_actions_job_and_receipt_digest(kind):
    result=metadata(**args(kind))
    assert result["job_id"] == 33 and result["run_attempt"] == 2
    assert result["evidence_sha256"] == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"

@pytest.mark.parametrize("field,value", [("run_id",11),("run_attempt",1),
                                        ("name","wrong"),("id",True)])
def test_unverified_job_rejected(field,value):
    data=args()
    data["jobs"]["jobs"][0][field]=value
    with pytest.raises(rca.UnsafeRCAInput):
        metadata(**data)

def test_ambiguous_job_rejected():
    data=args()
    data["jobs"]["jobs"] *= 2
    with pytest.raises(rca.UnsafeRCAInput):
        metadata(**data)

@pytest.mark.parametrize("filename,job,step,artifact", [
    ("porota-predeploy-v2.yml", "artifact-gate",
     "Observe typed RCA evidence (diagnostic only)",
     "Preserve sanitized RCA diagnostic (not a release artifact)"),
    ("porota-deploy-v2-promote.yml", "promote",
     "Observe typed runtime RCA evidence (diagnostic only)",
     "Preserve sanitized runtime RCA diagnostic (not a release artifact)")])
def test_workflow_observation_has_no_gate_authority(filename,job,step,artifact):
    from pathlib import Path
    import yaml
    p=Path(__file__).resolve().parents[1]/".github/workflows"/filename
    workflow=yaml.safe_load(p.read_text())
    steps=workflow["jobs"][job]["steps"]
    a=next(s for s in steps if s["name"]==step)
    b=next(s for s in steps if s["name"]==artifact)
    assert "always()" in a["if"] and "always()" in b["if"]
    assert a["continue-on-error"] is True and b["continue-on-error"] is True
    assert "rc6_rca_workflow_observation" in a["run"]
    assert "attempts/$GITHUB_RUN_ATTEMPT/jobs" in a["run"]
    assert "rca.json" in b["with"]["path"] and "rca-" in b["with"]["name"]
    assert "id" not in a and "id" not in b
    permissions = workflow["jobs"][job].get("permissions", workflow["permissions"])
    assert permissions["actions"] == "read"
    assert all(level == "read" for level in permissions.values())

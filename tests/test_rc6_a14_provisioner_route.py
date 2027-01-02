"""Supplemental exact current route; no external authority in fixtures."""
import hashlib
from pathlib import Path
import pytest
from scripts import rc6_a14_canonical_route as route
from scripts import rc6_a14_provisioner_supplement as supplement
from scripts import rc6_a14_phase_capture_plugin as phase

ROOT=Path(__file__).resolve().parents[1]

def test_unchanged_parent_plan_product_control_geometry():
    mapping=route.parse_plan((ROOT/route.PLAN).read_bytes())
    assert (len(mapping["control"]),len(mapping["product"]))==(258,353)
    assert supplement.OLD_NODE not in mapping["product"]
    assert supplement.NEW_NODE not in mapping["product"].values()
    assert supplement.OLD_NODE not in mapping["control"]
    assert supplement.NEW_NODE not in mapping["control"].values()

def test_missing_or_changed_member_or_control_proof_denied(tmp_path):
    with pytest.raises((supplement.Hold,OSError)):
        supplement.verify_acquired_member(tmp_path/"missing.json")
    p=tmp_path/"changed.json";p.write_bytes(b"{}\n");p.chmod(0o600)
    with pytest.raises(supplement.Hold):
        supplement.verify_acquired_member(p)
    historical={"schema":"rc6.a14.source-ci-route-observation.v1","role":"control",
       "history_sha":route.HISTORY,"history_tree":route.TREE,"route_plan_sha256":route.PLAN_SHA256,
       "routed":258,"historical_count":503,"node_census_sha256":route.CENSUSES["control"][1],
       "current_selected":1000,"current_execution_verified":False,"automatic_go":False,
       "release_authority":False}
    assert route.complete_current(historical,role="control",executed=1000)["current_execution_verified"]
    with pytest.raises(route.Hold):
       route.complete_current({**historical,"supplemental_provisioner":{}},role="control",executed=1000)

def test_exact_pinned_geometry_and_deny_extra_parent():
    proof=supplement.expected_proof()
    assert len(proof["nodes"])==14 and supplement.OLD_NODE_SHA256==phase.digest(supplement.OLD_NODE)
    assert sum(len(row["phases"]) for row in proof["nodes"])==42
    assert sum(len(row["subtests"]) for row in proof["nodes"])==6
    with pytest.raises(supplement.Hold):
        supplement.validate_reduction({**proof,"nodes":proof["nodes"]+proof["nodes"][:1]})

@pytest.mark.parametrize("remove",[supplement.OLD_NODE,supplement.NEW_NODE])
def test_exact_current_geometry_no_dropped_neighbor(remove):
    # Pure geometry unit tests, no patch or synthetic route authority.
    neighbor=supplement.OLD_NODE+"[neighbor]"
    current=[neighbor,supplement.OLD_NODE,supplement.NEW_NODE]
    with pytest.raises(supplement.Hold):
        supplement._project_one([x for x in current if x!=remove])
    with pytest.raises(supplement.Hold):
        supplement._project_one(current+current[:1])
    remaining=supplement._project_one(current)
    assert remaining==[neighbor,supplement.NEW_NODE]

def test_sealed_receipt_exact_fields_and_current_quorum_are_non_authorizing():
    # Static seal/receipt invariants only; this does not exercise API or claim
    # the successful execution of any historical test.
    seal=supplement._official_seal()
    assert seal["context"]["run_id"]==53240979217
    assert seal["job_id"]==164876026386 and seal["artifact_id"]==18441744004
    assert seal["run_conclusion"]=="failure" and seal["context"]["run_attempt"]==1
    exact=supplement.acquired_receipt_fields()
    assert exact["old_node_sha256"]==supplement.OLD_NODE_SHA256
    assert exact["current_node_sha256"]==phase.digest(supplement.NEW_NODE)
    assert exact["parent_count"]==14 and exact["subtest_count"]==6
    assert exact["release_authority"] is exact["automatic_go"] is False
    base={"schema":"rc6.a14.source-ci-route-observation.v1","role":"product",
          "history_sha":route.HISTORY,"history_tree":route.TREE,
          "route_plan_sha256":route.PLAN_SHA256,"routed":354,
          "historical_count":659,"node_census_sha256":route.CENSUSES["product"][1],
          "current_selected":1000,"current_execution_verified":False,
          "release_authority":False,"automatic_go":False,
          "supplemental_provisioner":exact}
    assert route.complete_current(base,role="product",executed=1000)["current_execution_verified"]
    for field,value in (("member_sha256","0"*64),("historic_run_id",53240979218),
                        ("current_node_sha256","f"*64),("parent_count",13),
                        ("subtest_count",0),("release_authority",True)):
        with pytest.raises(route.Hold):
            route.complete_current({**base,"supplemental_provisioner":{**exact,field:value}},
                                   role="product",executed=1000)
    with pytest.raises(route.Hold):
        route.complete_current({**base,"routed":353},role="product",executed=1000)
    with pytest.raises(route.Hold):
        route.complete_current(base,role="product",executed=999)

def test_real_official_member_fixture_exact_private_copy_and_neighbors(tmp_path):
    # Exact real official sanitized archive member, not a generated proof.
    raw=(ROOT/"tests/fixtures/rc6_a14_provisioner_official_member_18441744004.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest()==supplement.OFFICIAL["member_sha256"]
    member=tmp_path/supplement.ACQUIRED_MEMBER_NAME
    member.write_bytes(raw);member.chmod(0o600)
    nodes=list(supplement.NODES)+[supplement.NEW_NODE,supplement.OLD_NODE+"[adjacent]"]
    remaining,proof=supplement.project_one(nodes,member)
    assert remaining==[n for n in nodes if n!=supplement.OLD_NODE]
    assert proof==supplement.acquired_receipt_fields()
    assert proof["release_authority"] is proof["automatic_go"] is False
    for changed in (raw+b" ",raw.replace(b'"release_authority":false',b'"release_authority":true',1)):
        member.write_bytes(changed)
        with pytest.raises(supplement.Hold):
            supplement.project_one(nodes,member)

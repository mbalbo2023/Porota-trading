"""Offline credential transition contracts: synthetic digests only."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from scripts import rc6_host_credential_rotation as rotation


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fixture(mode="TEMP_ENVIRONMENT_WRITE_PAT", *, host_uid=1000):
    names = sorted(rotation.PRODUCTION_NAMES)
    legacy = sorted(rotation.LEGACY_REPOSITORY_NAMES)
    initial_env = [rotation.TEMP_TOKEN_NAME] if mode == "TEMP_ENVIRONMENT_WRITE_PAT" else []
    initial_repo = sorted(legacy + ["UNRELATED_METADATA"])
    old, other, new = sha("old-fp"), sha("other-fp"), sha("new-fp")
    def inventory(fps):
        return sorted([{"fingerprint_sha256": fp, "authorization_record_sha256": sha(fp+"entry")}
                       for fp in fps], key=lambda row: row["fingerprint_sha256"])
    before, both, after = inventory([old, other]), inventory([old, other, new]), inventory([other,new])
    plan = {"schema": rotation.PLAN_SCHEMA, "repository": rotation.REPO, "owner_issue": 980,
            "owner_lease_comment": 8129927222, "main_sha": "a"*40, "main_tree_sha": "b"*40,
            "workflow_sha256": sha("workflow"), "migration_id_sha256": sha("rotation-id"),
            "host_identity_sha256": sha("host"), "host_account": "porotaadmin", "host_account_uid": host_uid,
            "authorized_keys_policy_sha256": sha("policy"), "legacy_key_fingerprint_sha256": old,
            "initial_authorizations": before, "initial_environment_names": initial_env,
            "initial_repository_names": initial_repo, "provisioning_mode": mode, "max_probe_age_seconds": 600}
    env, clean_repo = sorted(initial_env + names), ["UNRELATED_METADATA"]
    def host(entries):
        return {"host_identity_sha256": plan["host_identity_sha256"], "host_account": "porotaadmin",
                "host_account_uid": host_uid, "authorized_keys_policy_sha256": plan["authorized_keys_policy_sha256"],
                "authorizations": entries}
    def probe(entries, environment):
        return {"host": host(entries), "new_key_fingerprint_sha256": new, "environment": "production",
                "environment_names": environment, "environment_only": True, "main_only": True,
                "key_auth_only": True, "no_fallback": True, "read_only": True, "verified_host_identity": True,
                 "runner_ephemeral": True, "accepted_fingerprint_observed": True, "temporary_token_not_used": True}
    facts = [
        {"host": host(before), "repository_names": initial_repo, "environment_names": initial_env,
         "main_protected": True, "production_main_only": True, "owner_exclusive": True,
          "legacy_routes_quiescent": True, "legacy_routes_frozen": True, "prior_host_sessions_closed": True, "security_cutover_approved": True, "legacy_fingerprint_exclusive_to_account": True},
        {"new_key_fingerprint_sha256": new, "algorithm": "SSH_ED25519", "runner_ephemeral": True,
         "freshly_generated": True, "old_private_not_read": True, "private_not_logged_or_artifacted": True},
        {"new_key_fingerprint_sha256": new, "environment": "production", "before_names": initial_env,
         "after_names": env, "encrypted_environment_only": True, "no_repository_write": True,
         "private_not_disclosed": True, "mode": mode, "temporary_pat_scope_verified": mode == "TEMP_ENVIRONMENT_WRITE_PAT",
         "secure_break_glass_transfer_verified": mode == "BREAK_GLASS"},
        {"before": host(before), "after": host(both), "new_key_fingerprint_sha256": new, "public_key_only": True,
         "atomic_authorized_keys_update": True, "other_accounts_unchanged": True, "exact_authorized_keys_policy_verified": True},
        probe(both, env),
        {"before": host(both), "after": host(after), "revoked_key_fingerprint_sha256": old,
         "atomic_authorized_keys_update": True, "other_accounts_unchanged": True,
          "old_sessions_closed": True, "no_old_credential_invocation": True, "revocation_approved_after_new_probe": True},
        probe(after, env),
        {"before_names": initial_repo, "after_names": clean_repo, "environment_names": env,
         "authority": "AUTHORIZED_REPOSITORY_SECRETS_ADMIN", "metadata_only": True},
        {"before_names": env, "after_names": names, "repository_names": clean_repo,
         "temporary_pat_revoked": mode == "TEMP_ENVIRONMENT_WRITE_PAT",
         "break_glass_session_closed": mode == "BREAK_GLASS",  "bootstrap_sessions_closed": True, "legacy_routes_quiescent": True, "legacy_routes_frozen": True},
        probe(after, names),
    ]
    return plan, deepcopy(facts)


def sealed(plan, facts):
    start = datetime(2026,12,27,20,0,tzinfo=timezone.utc)
    def timestamp(s):
        return (start+timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    chain, anchors = [], []
    for index,(phase,data) in enumerate(zip(rotation.PHASES,facts)):
        receipt = {"schema": rotation.RECEIPT_SCHEMA, "sequence": index+1, "phase": phase,
                   "plan_sha256": rotation.canonical_digest(plan), "previous_receipt_sha256": hashlib.sha256(chain[-1]).hexdigest() if chain else None,
                   "event_at_utc": timestamp(index*60), "facts": data}
        raw=json.dumps(receipt,sort_keys=True,separators=(",",":")).encode()
        chain.append(raw)
        action=phase in rotation.ACTION_PHASES
        job=11 if index in (1,2) else 10 if index==0 else 11+index
        anchors.append({"receipt_sha256": hashlib.sha256(raw).hexdigest(), "observed_at_utc": timestamp(index*60+5),
                        "authority": rotation.expected_anchor_authority(phase,plan["provisioning_mode"]),
                        "main_sha": plan["main_sha"], "main_tree_sha": plan["main_tree_sha"],
                        "owner_lease_comment": plan["owner_lease_comment"],
                        "workflow_sha256": plan["workflow_sha256"] if action else None,
                        "run_id": 500+job if action else None, "run_attempt": 1 if action else None,
                        "job_id": job if action else None, "artifact_id": 100+index if action else None,
                        "evidence_id_sha256": sha("independent-source-"+str(index))})
    return chain,anchors,timestamp(650)


def verify(plan,facts):
    chain,anchors,as_of=sealed(plan,facts)
    return rotation.verify_rotation_chain(plan,chain,anchors,as_of_utc=as_of)


def test_complete_and_prefix_match_only_never_grant_authority():
    for mode in ("TEMP_ENVIRONMENT_WRITE_PAT",):
        plan,facts=fixture(mode)
        for count in range(len(facts)+1):
            result=verify(plan,facts[:count])
            assert result["matched_receipts"]==count
            assert result["next_expected_event"]==(rotation.PHASES[count] if count<len(facts) else None)
            assert result["status"]==("ROTATION_SEQUENCE_MATCH_ONLY" if count==len(facts) else "ROTATION_PREFIX_MATCH_ONLY")
            assert result["credential_custody"]=="NO_VERIFICADO"
            for k in ("automatic_go","release_authority","runtime_authority","mutation_authority"):
                assert result[k] is False

@pytest.mark.parametrize("uid", [1001, 0, -1, True, 1000.0, "1000", None])
def test_exact_fixed_account_uid_rejects_coherently_resealed_chain(uid):
    # Change both the external plan and every host observation, then reseal
    # all receipt/anchor digests. The physical guest contract is still UID 1000.
    plan, facts = fixture(host_uid=uid)
    with pytest.raises(rotation.RotationHold, match="ROTATION_EXTERNAL_PLAN"):
        verify(plan, facts)
    with pytest.raises(rotation.RotationHold, match="ROTATION_EXTERNAL_PLAN"):
        verify(plan, [])


@pytest.mark.parametrize("index,key,new_value",[
    (0,"security_cutover_approved",False),(0,"legacy_routes_quiescent",False),(0,"legacy_routes_frozen",False),
    (0,"legacy_fingerprint_exclusive_to_account",False),
    (1,"runner_ephemeral",False),(1,"old_private_not_read",False),(2,"private_not_disclosed",False),
    (2,"environment","testing"),(2,"no_repository_write",False),(3,"public_key_only",False),
    (3,"other_accounts_unchanged",False),(4,"environment_only",False),(4,"no_fallback",False),
    (5,"old_sessions_closed",False),(5,"no_old_credential_invocation",False),(5,"revocation_approved_after_new_probe",False),
    (6,"verified_host_identity",False),(6,"temporary_token_not_used",False),
    (7,"authority","TEMP_ENVIRONMENT_WRITE_PAT"),(8,"temporary_pat_revoked",False),(9,"read_only",False)])
def test_resealed_unsafe_phase_rejected(index,key,new_value):
    plan,facts=fixture()
    facts[index][key]=new_value
    with pytest.raises(rotation.RotationHold):
        verify(plan,facts)

def test_premature_revocation_missing_probe_stale_anchor_and_job_fallback_rejected():
    plan,facts=fixture()
    chain,anchors,as_of=sealed(plan,facts)
    for remove in (4,6):
        with pytest.raises(rotation.RotationHold):
            rotation.verify_rotation_chain(plan,chain[:remove]+chain[remove+1:],anchors[:remove]+anchors[remove+1:],as_of_utc=as_of)
    anchors[4]["observed_at_utc"]="2026-12-27T20:05:00Z"
    with pytest.raises(rotation.RotationHold):
        rotation.verify_rotation_chain(plan,chain,anchors,as_of_utc=as_of)
    plan,facts=fixture(); plan["max_probe_age_seconds"]=30
    with pytest.raises(rotation.RotationHold):
        verify(plan,facts)
    plan,facts=fixture(); chain,anchors,as_of=sealed(plan,facts)
    anchors[4]["job_id"]=anchors[1]["job_id"]
    with pytest.raises(rotation.RotationHold):
        rotation.verify_rotation_chain(plan,chain,anchors,as_of_utc=as_of)

def test_exact_host_user_and_authorized_record_preservation():
    cases=((3,"before","host_account","root"),(3,"after","host_account_uid",0),
           (4,"host","host_identity_sha256",sha("wrong-host")),(5,"after","authorized_keys_policy_sha256",sha("other-policy")),
           (5,"after","authorizations",[]),(6,"host","authorizations",[]))
    for index,side,key,value in cases:
        plan,facts=fixture(); facts[index][side][key]=value
        with pytest.raises(rotation.RotationHold):
            verify(plan,facts)
    plan,facts=fixture()
    facts[3]["after"]["authorizations"][0]["authorization_record_sha256"]=sha("changed-key-options")
    with pytest.raises(rotation.RotationHold):
        verify(plan,facts)

def test_secret_scope_exact_chain_external_anchor_and_payload_rejected():
    plan,facts=fixture()
    for index,field,value in ((2,"after_names",sorted(rotation.PRODUCTION_NAMES)),
                              (7,"after_names",["DO_SSH_KEY","UNRELATED_METADATA"]),
                              (8,"after_names",sorted(rotation.PRODUCTION_NAMES|{rotation.TEMP_TOKEN_NAME})),
                              (1,"private_key","forbidden synthetic material")):
        mutated=deepcopy(facts); mutated[index][field]=value
        with pytest.raises(rotation.RotationHold):
            verify(plan,mutated)
    chain,anchors,as_of=sealed(plan,facts)
    for index,field,value in ((1,"receipt_sha256","f"*64),(2,"job_id",99),(4,"main_sha","f"*40),(4,"artifact_id",101),
                              (5,"owner_lease_comment",1),(5,"authority","AUTHORIZED_GUEST_ENROLLMENT"),(7,"authority","GITHUB_ACTIONS_MAIN")):
        mutated=deepcopy(anchors);mutated[index][field]=value
        with pytest.raises(rotation.RotationHold):
            rotation.verify_rotation_chain(plan,chain,mutated,as_of_utc=as_of)
    with pytest.raises(rotation.RotationHold):
        rotation.verify_rotation_chain(plan,chain,[*anchors[:-1],anchors[0]],as_of_utc=as_of)


def test_guest_steps_require_exact_main_actions_coordinates_and_no_break_glass():
    plan,facts=fixture("BREAK_GLASS")
    with pytest.raises(rotation.RotationHold,match="EXTERNAL_PLAN"):
        verify(plan,facts)
    plan,facts=fixture()
    chain,anchors,as_of=sealed(plan,facts)
    for index in (0,3,5):
        mutated=deepcopy(anchors)
        for field in ("run_id","run_attempt","job_id","artifact_id","workflow_sha256"):
            mutated[index][field]=None
        with pytest.raises(rotation.RotationHold,match="ACTIONS_IDENTITY"):
            rotation.verify_rotation_chain(plan,chain,mutated,as_of_utc=as_of)

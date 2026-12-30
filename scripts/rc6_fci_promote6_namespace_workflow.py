"""Distinct Promote6 FCI successor launcher; one exact fixed observation after independent admission."""
import hashlib
import json
import os
from pathlib import Path
import sys

from scripts import rc6_fci_promote6_namespace_authority as authority
from scripts import rc6_fci_namespace_failure_v2 as failure
from scripts import rc6_fci_namespace_workflow as prior
from scripts import rc6_workflow_authority_guard as guard

SUCCESS="rc6.fci-promote6-namespace-host-wire.v1"
HOST_HOLD="rc6.fci-promote6-namespace-host-hold.v1"
TRANSPORT_HOLD="rc6.fci-promote6-namespace-transport-hold.v1"

def need(ok):
    if not ok:
        raise ValueError("FCI_PROMOTE6_METADATA_WORKFLOW_UNVERIFIED")

def row_for(repo):
    guard.verify(repo)
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    row=authority.validate_row(manifest,expected_revision_sha256=guard.FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
        expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
        expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
    return manifest,row

def launcher_hold(stage,run_id,source,tree):
    # Reuse strictly typed runner-only shape, NEVER its role or authority.
    result=failure.receipt(stage,run_id,source,tree)
    result.update(schema="rc6.fci-promote6-namespace-launcher-hold.v1",role=authority.ROLE)
    return result

def main(argv):
    stage="RUNNER_CONTEXT"; coords=None; temp=None; output=None
    try:
        need(argv in (["admit"],["refresh"],["observe"]))
        mode=argv[0];repo=Path.cwd().resolve()
        need(repo.name==".rc6-fci-promote6-control")
        _,source,tree,run=authority.context(repo,"admit" if mode=="admit" else "observe")
        coords=(run,source,tree)
        temp=prior.runner_temp()
        output=temp/("rc6-fci-promote6-admit-hold.json" if mode=="admit" else "rc6-fci-promote6.json")
        stage="SOURCE_AUTHORITY"
        manifest,row=row_for(repo)
        proof_path=temp/"rc6-fci-promote6-private-admission.json"
        if mode in {"admit","refresh"}:
            stage="ORIGINAL_AND_LEASE_ADMISSION"
            from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
            proof,expected=authority.authenticate(client=GitHubReadOnlyREST(os.environ["GITHUB_TOKEN"]),
                 control_repository=repo,historical_repository=repo.parent/".rc6-fci-promote6-historical",
                 manifest=manifest,expected_revision_sha256=guard.FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
        expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
                 expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
                 phase="admit" if mode=="admit" else "observe",yaml_load=guard._yaml)
            digest=hashlib.sha256(prior.canonical(proof)).hexdigest()
            stage="PRIVATE_PROOF"
            if mode=="admit":
                with open(os.environ["GITHUB_OUTPUT"],"a",encoding="ascii") as f:f.write("proof="+digest+"\n")
            else:
                need(os.environ["RC6_FCI_PROMOTE6_ADMIT_PROOF"]==digest)
                prior.write_private(proof_path,prior.canonical({"proof":proof,"expected":expected}))
            return 0
        stage="CREDENTIAL_SCOPE"
        need(not os.environ.get("GITHUB_TOKEN"))
        env={k:os.environ[k] for k in authority.first.HOST_ALIASES}
        stage="PRIVATE_PROOF"
        pending=prior.read_private(proof_path)
        need(type(pending) is dict and set(pending)=={"proof","expected"})
        # Consume current lease private material once, even on failure.
        proof_path.unlink()
        stage="FIXED_TRANSPORT"
        from scripts.rc6_fci_promote6_namespace_transport import acquire
        result=acquire(control_repository=repo,manifest=manifest,row=row,expected=pending["expected"],
                        env=env,proof=pending["proof"])
        stage="WIRE_VALIDATION"
        need(type(result) is dict and result.get("role")==authority.ROLE)
        if result.get("schema") in {HOST_HOLD,TRANSPORT_HOLD}:
            need(result.get("state")=="HOLD" and result.get("real_orders_sent","MISSING") is None
                 and result.get("current_binding")=="NO_VERIFICADO"
                 and result.get("automatic_go") is False and result.get("mutation_authority") is False)
            stage="RECEIPT_ARTIFACT"
            prior.write_private(output,prior.canonical(result))
            print("FCI_PROMOTE6_METADATA=HOLD:"+("HOST_REPORTED" if result["schema"]==HOST_HOLD else "TRANSPORT"))
            return 2
        need(result.get("schema")==SUCCESS and "state" not in result
             and type(result.get("real_orders_sent")) is int and result["real_orders_sent"]==0
             and result.get("automatic_go") is False and result.get("mutation_authority") is False)
        stage="RECEIPT_ARTIFACT"
        prior.write_private(output,prior.canonical(result))
        return 0
    except BaseException:
        # Never log raw input/exception, secret, host path, raw wire or stack.
        if coords is not None and output is not None:
            try:prior.write_private(output,prior.canonical(launcher_hold(stage,*coords)))
            except BaseException:pass
        print("FCI_PROMOTE6_METADATA=HOLD:"+stage)
        return 2

if __name__=="__main__":raise SystemExit(main(sys.argv[1:]))

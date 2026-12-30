"""Fresh protected one-shot launcher with independent admit/refresh/consume."""
import hashlib
import json
import os
from pathlib import Path
import sys
from scripts import rc6_ancestor_metadata_authority as authority
from scripts import rc6_ancestor_metadata_host as host
from scripts import rc6_fci_namespace_workflow as io_contract
from scripts import rc6_workflow_authority_guard as guard

def need(ok):
    if not ok:raise ValueError("ANCESTOR_METADATA_WORKFLOW_UNVERIFIED")

def row_for(repo):
    guard.verify(repo)
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    row=authority.validate_row(manifest,expected_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
        expected_previous_revision_sha256=guard.FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,managed_stage=True)
    return manifest,row

def main(argv):
    stage="RUNNER_CONTEXT";coordinates=None;output=None
    try:
        need(argv in (["admit"],["refresh"],["observe"]))
        mode=argv[0];repo=Path.cwd().resolve();need(repo.name==".rc6-ancestor-control")
        _,source,tree,run=authority.context(repo,"admit" if mode=="admit" else "observe")
        coordinates=(source,tree,run)
        temp=io_contract.runner_temp()
        output=temp/("rc6-ancestor-metadata-admit-hold.json" if mode=="admit" else "rc6-ancestor-metadata.json")
        stage="SOURCE_AUTHORITY";manifest,row=row_for(repo)
        proof_path=temp/"rc6-ancestor-metadata-private-admission.json"
        if mode in ("admit","refresh"):
            stage="PREDECESSOR_AND_LEASE_ADMISSION"
            from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
            proof=authority.authenticate(client=GitHubReadOnlyREST(os.environ["GITHUB_TOKEN"]),control_repository=repo,
                manifest=manifest,expected_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
                expected_previous_revision_sha256=guard.FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
                phase="admit" if mode=="admit" else "observe",yaml_load=guard._yaml)
            digest=hashlib.sha256(authority.canonical(proof)).hexdigest()
            stage="PRIVATE_PROOF"
            if mode=="admit":
                with open(os.environ["GITHUB_OUTPUT"],"a",encoding="ascii") as f:f.write("proof="+digest+"\n")
            else:
                need(os.environ["RC6_ANCESTOR_ADMIT_PROOF"]==digest)
                io_contract.write_private(proof_path,authority.canonical(proof))
            return 0
        stage="CREDENTIAL_SCOPE";need(not os.environ.get("GITHUB_TOKEN"))
        env={k:os.environ[k] for k in authority.source_contract.HOST_ALIASES}
        stage="PRIVATE_PROOF";proof=io_contract.read_private(proof_path)
        proof_path.unlink() # consume even on transport failure
        stage="FIXED_TRANSPORT"
        from scripts.rc6_ancestor_metadata_transport import acquire,TRANSPORT_HOLD_SCHEMA
        result=acquire(control_repository=repo,manifest=manifest,row=row,env=env,proof=proof)
        stage="WIRE_VALIDATION"
        need(type(result) is dict and result.get("role")==authority.ROLE and result.get("schema") in
            {host.SCHEMA,host.HOLD_SCHEMA,TRANSPORT_HOLD_SCHEMA} and result.get("state") in ("HOLD","OBSERVED_METADATA_ONLY")
            and result.get("current_binding")=="NO_VERIFICADO" and result.get("real_orders_sent","MISSING") is None
            and all(result.get(k) is False for k in ("mutation_authority","repair_authority","release_authority","automatic_go")))
        stage="RECEIPT_ARTIFACT";io_contract.write_private(output,authority.canonical(result))
        return 2 if result["state"]=="HOLD" else 0
    except BaseException:
        if coordinates is not None and output is not None:
            try:
                source,tree,run=coordinates
                hold={**host._fixed("rc6.ancestor-metadata-launcher-hold.v1","HOLD"),"stage":stage,"reason":stage+"_UNVERIFIED",
                      "run_id":run,"control_source_sha":source,"control_source_tree":tree}
                io_contract.write_private(output,authority.canonical(hold))
            except BaseException:pass
        print("ANCESTOR_METADATA=HOLD:"+stage)
        return 2

if __name__=="__main__":raise SystemExit(main(sys.argv[1:]))

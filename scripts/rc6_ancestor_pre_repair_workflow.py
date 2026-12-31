"""Fresh protected admit/refresh/consume launcher for pre-repair observation only."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from scripts import rc6_ancestor_pre_repair_authority as authority
from scripts import rc6_fci_namespace_workflow as io_contract
from scripts import rc6_workflow_authority_guard as guard

def need(ok):
    if not ok:raise ValueError("PRE_REPAIR_WORKFLOW_UNVERIFIED")

def row_for(repo):
    guard.verify(repo)
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    row=authority.validate_row(manifest,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
        expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,managed_stage=True)
    return manifest,row

def _packet(proof,ancestor,original):
    return {"proof":proof,"ancestor_zip":base64.b64encode(ancestor).decode("ascii"),
            "original_zip":base64.b64encode(original).decode("ascii")}

def unpack(packet):
    need(type(packet) is dict and set(packet)=={"proof","ancestor_zip","original_zip"})
    proof=packet["proof"]
    ancestor=base64.b64decode(packet["ancestor_zip"],validate=True)
    original=base64.b64decode(packet["original_zip"],validate=True)
    need(_packet(proof,ancestor,original)==packet)
    a,r,b=authority.extract_raw(ancestor,original)
    need(authority.digest_row(b)==proof["original_binding_sha256"])
    return proof,a,r

def main(argv):
    stage="RUNNER_CONTEXT";coordinates=None;output=None
    try:
        need(argv in (["admit"],["refresh"],["observe"]))
        mode=argv[0];repo=Path.cwd().resolve();need(repo.name==".rc6-ancestor-pre-repair-control")
        _,source,tree,run=authority.context(repo,"admit" if mode=="admit" else "observe")
        coordinates=(source,tree,run)
        temp=io_contract.runner_temp()
        output=temp/("rc6-ancestor-pre-repair-admit-hold.json" if mode=="admit" else "rc6-ancestor-pre-repair-proof.json")
        stage="SOURCE_AUTHORITY";manifest,row=row_for(repo)
        proof_path=temp/"rc6-ancestor-pre-repair-private-admission.json"
        if mode in ("admit","refresh"):
            stage="PREDECESSOR_AND_LEASE_ADMISSION"
            from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
            proof,ancestor,original=authority.authenticate(client=GitHubReadOnlyREST(os.environ["GITHUB_TOKEN"]),
                control_repository=repo,manifest=manifest,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
                expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
                phase="admit" if mode=="admit" else "observe",yaml_load=guard._yaml)
            packet=authority.canonical(_packet(proof,ancestor,original))
            digest=hashlib.sha256(packet).hexdigest()
            stage="PRIVATE_PROOF"
            if mode=="admit":
                with open(os.environ["GITHUB_OUTPUT"],"a",encoding="ascii") as f:f.write("proof="+digest+"\n")
            else:
                need(os.environ["RC6_ANCESTOR_PRE_REPAIR_ADMIT_PROOF"]==digest)
                io_contract.write_private(proof_path,packet)
            return 0
        stage="CREDENTIAL_SCOPE";need(not os.environ.get("GITHUB_TOKEN"))
        env={k:os.environ[k] for k in authority.source_contract.HOST_ALIASES}
        stage="PRIVATE_PROOF";packet=io_contract.read_private(proof_path)
        proof_path.unlink()
        proof,ancestor_raw,runtime_raw=unpack(packet)
        authority.verify_host_context(repo,row,proof)
        stage="FIXED_TRANSPORT"
        from scripts import rc6_pre_repair_pause_zero_transport as transport
        result=transport.acquire(control_repository=repo,manifest=manifest,row=row,env=env,proof=proof,
                ancestor_raw=ancestor_raw,runtime_raw=runtime_raw,canonical_sources=authority.canonical_sources(repo))
        stage="WIRE_VALIDATION"
        rc=2 if result["state"]=="HOLD" else 0
        wire=authority.canonical(result)
        need(transport.decode_wire(wire,rc,allow_transport=True)==result)
        stage="RECEIPT_ARTIFACT";io_contract.write_private(output,wire)
        return rc
    except BaseException:
        if coordinates is not None and output is not None:
            try:
                source,tree,run=coordinates
                hold={"schema":"rc6.ancestor-pre-repair-launcher-hold.v1","role":authority.ROLE,"state":"HOLD",
                    "stage":stage,"run_id":run,"control_source_sha":source,"control_source_tree":tree,
                    "current_binding":"NO_VERIFICADO","physical_runtime":"NO_VERIFICADO","real_orders_sent":None,
                    **{k:False for k in authority.FALSE_FIELDS}}
                io_contract.write_private(output,authority.canonical(hold))
            except BaseException:pass
        print("ANCESTOR_PRE_REPAIR=HOLD:"+stage)
        return 2

if __name__=="__main__":raise SystemExit(main(sys.argv[1:]))

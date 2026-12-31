"""Protected one-shot admit/refresh/consume launcher for observation alone."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys

from scripts import rc6_ancestor_pre_repair_authority_v2 as authority
from scripts import rc6_fci_namespace_workflow as io_contract
from scripts import rc6_workflow_authority_guard as guard

CONTROL_DIR=".rc6-ancestor-pre-repair-v2-control"
ADMIT_ENV="RC6_ANCESTOR_PRE_REPAIR_V2_ADMIT_PROOF"
ADMIT_HOLD="rc6-ancestor-pre-repair-v2-admit-hold.json"
RECEIPT="rc6-ancestor-pre-repair-v2-proof.json"
PRIVATE="rc6-ancestor-pre-repair-v2-private-admission.json"

def need(ok):
    if not ok:
        raise ValueError("PRE_REPAIR_V2_WORKFLOW_UNVERIFIED")


def row_for(repo):
    guard.verify(repo)
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    manifest=guard.pre_repair_v2_actor_manifest(manifest)
    row=authority.validate_row(manifest,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
                               managed_stage=True)
    return manifest,row


def packet(proof,ancestor,original,failed):
    return {"proof":proof,**{k:base64.b64encode(v).decode("ascii") for k,v in
            (("ancestor_zip",ancestor),("original_zip",original),("failed_zip",failed))}}


def unpack(data):
    need(type(data) is dict and set(data)=={"proof","ancestor_zip","original_zip","failed_zip"})
    proof=data["proof"]
    ancestor,original,failed=(base64.b64decode(data[k],validate=True)
                              for k in ("ancestor_zip","original_zip","failed_zip"))
    need(packet(proof,ancestor,original,failed)==data)
    a,r,f,b=authority.extract_raw(ancestor,original,failed)
    need(authority.digest_row(b)==proof["original_binding_sha256"])
    return proof,a,r,f


def main(argv):
    stage="RUNNER_CONTEXT";coordinates=None;output=None
    try:
        need(argv in (["admit"],["refresh"],["observe"]))
        mode=argv[0];repo=Path.cwd().resolve();need(repo.name==CONTROL_DIR)
        _,source,tree,run=authority.context(repo,"admit" if mode=="admit" else "observe")
        coordinates=(source,tree,run)
        temp=io_contract.runner_temp()
        output=temp/(ADMIT_HOLD if mode=="admit" else RECEIPT)
        stage="SOURCE_AUTHORITY"
        manifest,row=row_for(repo)
        proof_path=temp/PRIVATE
        if mode in ("admit","refresh"):
            stage="PREDECESSOR_AND_LEASE_ADMISSION"
            from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
            proof,ancestor,original,failed=authority.authenticate(
                client=GitHubReadOnlyREST(os.environ["GITHUB_TOKEN"]),control_repository=repo,
                manifest=manifest,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
                phase="admit" if mode=="admit" else "observe",yaml_load=guard._yaml)
            raw=authority.canonical(packet(proof,ancestor,original,failed))
            need(0<len(raw)<=32768)
            digest=hashlib.sha256(raw).hexdigest()
            stage="PRIVATE_PROOF"
            if mode=="admit":
                with open(os.environ["GITHUB_OUTPUT"],"a",encoding="ascii") as f:
                    f.write("proof="+digest+"\n")
            else:
                need(os.environ[ADMIT_ENV]==digest)
                io_contract.write_private(proof_path,raw)
            return 0
        stage="CREDENTIAL_SCOPE";need(not os.environ.get("GITHUB_TOKEN"))
        env={k:os.environ[k] for k in authority._dependencies()[2].HOST_ALIASES}
        stage="PRIVATE_PROOF"
        data=io_contract.read_private(proof_path)
        proof_path.unlink()
        proof,ancestor_raw,runtime_raw,failed_raw=unpack(data)
        authority.verify_host_context(repo,row,proof)
        stage="FIXED_TRANSPORT"
        result=authority.acquire(control_repository=repo,manifest=manifest,row=row,env=env,proof=proof,
                                 ancestor_raw=ancestor_raw,runtime_raw=runtime_raw,failed_raw=failed_raw,
                                 canonical_sources=authority.canonical_sources(repo))
        stage="WIRE_VALIDATION";rc=2 if result["state"]=="HOLD" else 0
        raw=authority.canonical(result)
        need(authority.transport.decode_wire(raw,rc,allow_transport=True)==result)
        stage="RECEIPT_ARTIFACT";io_contract.write_private(output,raw)
        return rc
    except BaseException:
        if coordinates is not None and output is not None:
            try:
                source,tree,run=coordinates
                hold={"schema":"rc6.ancestor-pre-repair-launcher-hold.v2","role":authority.ROLE,
                      "state":"HOLD","stage":stage,"run_id":run,"control_source_sha":source,
                      "control_source_tree":tree,"current_binding":"NO_VERIFICADO",
                      "physical_runtime":"NO_VERIFICADO","real_orders_sent":None,
                      **{k:False for k in authority.FALSE_FIELDS}}
                io_contract.write_private(output,authority.canonical(hold))
            except BaseException:
                pass
        print("ANCESTOR_PRE_REPAIR_V2=HOLD:"+stage)
        return 2

if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))

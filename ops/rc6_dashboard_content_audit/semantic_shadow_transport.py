"""Single bounded exact-release COLD witness (read-only, results stay in RAM)."""
import json
import os
from pathlib import Path
import re

HOST=r'''
import json,os,pwd,sys
from pathlib import Path
expected=EXPECTED
identity=pwd.getpwuid(os.getuid())
assert identity.pw_name=="porotaadmin" and os.getuid()==os.geteuid()>0
root=Path("/opt/porota-trading")
source=Path(identity.pw_dir)/".local/state/porota-rc6/releases"/expected["source_sha"]/"source"
assert source.is_dir() and not any(x.is_symlink() for x in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import Identity,read_release_state,DB_RELATIVE,database_snapshot
from scripts.porota_rootless_jobs import verified_host,scheduler_lock
user=Identity.current()
def bound(state):
    return (all(state.get(k)==expected[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt","roles"))
        and state.get("operating_mode")=="PRODUCTION_PAPER"
        and state.get("execution_mode")=="SIMULATION" and state.get("shadow_isolated") is True
        and type(state.get("real_orders_sent")) is int and state["real_orders_sent"]==0
        and state.get("health",{}).get("orders_guard")=="BLOCKED")
with scheduler_lock(user):
    initial,_=read_release_state(user)
    assert bound(initial)
manager,state,_=verified_host(root,user)
assert state==initial and bound(state)
for role in ("observer","dashboard","shadow"):
    ctr=manager.check_role(state,role)
    assert ctr["State"]["Running"] and ctr["Image"]==expected["image_id"]
result=manager.docker.command_result("container","exec",state["roles"]["dashboard"],"python","-B","-c",WITNESS,
    expected["source_sha"],expected["source_tree"],expected["generation_id"],timeout=15)
assert not result.returncode and len(result.stdout)<=262144
receipt=json.loads(result.stdout)
assert type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"]==0 and receipt.get("state")==receipt.get("status")
if receipt["state"]=="OBSERVED":
    assert receipt["source_sha"]==expected["source_sha"] and receipt["source_tree"]==expected["source_tree"]
with scheduler_lock(user):
    after,_=read_release_state(user)
    assert after==state and bound(after) and database_snapshot(root/DB_RELATIVE)==state["database"]
print(json.dumps(receipt,allow_nan=False))
'''

def shadow_cut(runtime,generation):
    from scripts.porota_actions_host import connection,ssh_run
    expected={k:runtime[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt","roles")}
    if any(re.fullmatch(r"[a-f0-9]{40}",expected[k]) is None for k in ("deployment_sha","source_sha","source_tree")):
        raise ValueError("SHADOW_WITNESS_RELEASE")
    if not isinstance(generation,str) or re.fullmatch(r"[0-9a-f]{64}",generation) is None:
        return {"status":"NO_VERIFICADO","state":"NO_VERIFICADO","reason":"UI_GENERATION_UNVERIFIED"}
    expected["generation_id"]=generation
    witness=Path(__file__).with_name("semantic_shadow_witness.py").read_text()
    if len(witness.encode())>65536:
        raise ValueError("SHADOW_WITNESS_SOURCE_BOUND")
    script="EXPECTED="+repr(expected)+"\nWITNESS="+repr(witness)+"\n"+HOST
    with connection(os.environ) as (ssh,_,_target):
        received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=script.encode(),timeout=30)
    if received.returncode or len(received.stdout)>262144:
        return {"status":"NO_VERIFICADO","state":"NO_VERIFICADO",
                "reason":"SOURCE_TRANSPORT_FAILED" if received.returncode else "SOURCE_RESPONSE_TOO_LARGE"}
    result=json.loads(received.stdout)
    if result.get("status")=="OBSERVED" and (result.get("source_sha"),result.get("source_tree"))!=(expected["source_sha"],expected["source_tree"]):
        raise ValueError("SHADOW_WITNESS_RELEASE")
    if result.get("status")=="OBSERVED" and result.get("generation_id")!=generation:
        raise ValueError("SHADOW_WITNESS_GENERATION")
    result["requested_generation"]=generation
    return result


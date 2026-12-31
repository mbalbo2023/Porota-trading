"""Exact successor for one bounded PAUSE/zero observation; never repair/release authority.

The V1 HOLD is a consumed predecessor, not an authority. This actor authenticates
all its immutable evidence (including full workflow listing) and the original
ancestor/terminal release through existing sealed validators, obtains a fresh
first-run lease, and binds the exact protected source. No generic host command.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import time

from scripts import rc6_pre_repair_v2_predecessor as failed
from scripts import rc6_pre_repair_pause_zero_host_v2 as host
from scripts import rc6_pre_repair_pause_zero_transport_v2 as transport
from scripts import rc6_fci_namespace_transport as ssh

from scripts import rc6_ancestor_pre_repair_contract_v2 as contract
from scripts.rc6_ancestor_pre_repair_contract_v2 import (
    BASE_SOURCE, BASE_TREE, BASE_COUNT, BASE_MANIFEST_CANONICAL_SHA,
    PREVIOUS_REVISION, PREVIOUS_REVISION_SHA256, REVISION, SCHEMA, NAME, ROLE,
    FILENAME, WORKFLOW, WORKFLOW_SHA256, SCOPE, FALSE_FIELDS, NEW_PATHS,
    ORIGINAL_BINDING_SHA, PRIOR, PROOF_SCHEMA, Hold, need, digest_bytes,
    canonical, digest_row, fields, _hex, row_fields, validate_row)


def _dependencies():
    # Same exact immutable consumed validators; never call V1's workflow/context/transport.
    from scripts import rc6_ancestor_pre_repair_authority as v1
    from scripts import rc6_ancestor_metadata_authority as ancestor
    from scripts import rc6_fci_namespace_authority as source_contract
    from scripts import rc6_managed_release as managed
    return v1,ancestor,source_contract,managed


def verify_sources(root,manifest,row,*,yaml_load):
    return contract.verify_sources(root,manifest,row,yaml_load=yaml_load,
        source_verify=_dependencies()[2].verify_source)


def catalog_extension(root,manifest,*,expected_revision_sha256,managed_stage,yaml_load,
                      expected_previous_revision_sha256=PREVIOUS_REVISION_SHA256):
    return contract.catalog_extension(root,manifest,expected_revision_sha256=expected_revision_sha256,
        expected_previous_revision_sha256=expected_previous_revision_sha256,
        managed_stage=managed_stage,yaml_load=yaml_load,source_verify=_dependencies()[2].verify_source)


def _sealed_row(repository,manifest,*,expected_revision_sha256=None,row=None):
    """Authenticate the disk authority before either read-only REST or SSH."""
    from scripts import rc6_workflow_authority_guard as guard
    guard.verify(repository)
    full=json.loads((Path(repository)/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    projected=guard.pre_repair_v2_actor_manifest(full)
    need(type(manifest) is dict and digest_row(manifest)==digest_row(projected),"MANIFEST_DRIFT")
    expected=guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256
    if row is None:
        need(type(expected_revision_sha256) is str and expected_revision_sha256==expected,"AUTHORITY_PIN")
    else:
        need(expected_revision_sha256 is None and type(row) is dict,"AUTHORITY_REQUIRED")
    actual=validate_row(projected,expected_revision_sha256=expected,managed_stage=True)
    if row is not None:
        need(digest_row(row)==digest_row(actual),"AUTHORITY_REQUIRED")
    return actual


def spent_ids():
    v1,_,_,_=_dependencies()
    return v1.SPENT_RUNS|{failed.RUN},v1.SPENT_WORKFLOW_IDS|{failed.WORKFLOW}


def context(repo,phase):
    _,_,source_contract,managed=_dependencies()
    env=os.environ
    expected={**source_contract.ENV,"GITHUB_WORKFLOW_REF":managed.REPO+"/"+WORKFLOW+"@refs/heads/main"}
    need(phase in ("admit","observe") and all(env.get(k)==v for k,v in expected.items()) and env.get("GITHUB_JOB")==phase,"CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and source!=BASE_SOURCE and env.get("GITHUB_WORKFLOW_SHA")==source,"CONTROL")
    run=source_contract._ids(env.get("GITHUB_RUN_ID"))
    need(run not in spent_ids()[0],"SPENT_RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",BASE_SOURCE+"^{tree}").decode().strip()==BASE_TREE
         and managed._git(repository,"merge-base",BASE_SOURCE,source).decode().strip()==BASE_SOURCE,"ANCESTRY")
    return repository,source,tree,run


def observe_lease(client,repo,source,tree,run_id):
    _,ancestor,_,managed=_dependencies()
    cap=ancestor._LeaseCapture(client)
    managed._main(cap,repo,source,tree)
    wid=managed._workflow(cap,repo,source,WORKFLOW,NAME)
    spent_runs,spent_workflows=spent_ids()
    need(wid not in spent_workflows and run_id not in spent_runs,"SPENT")
    prefix=f"/actions/runs/{run_id}"
    listing=managed.PREFIX+f"/actions/workflows/{wid}/runs?per_page=100"

    def identity(x):
        return ancestor._run_identity(x,source=source,workflow_id=wid,run_id=run_id,name=NAME,
                workflow=WORKFLOW,status="in_progress",conclusion=None)

    def listed():
        x=client.get_json(listing)
        need(fields(x,{"total_count":1}) and type(x.get("workflow_runs")) is list
             and len(x["workflow_runs"])==1,"LEASE_SET")
        return identity(x["workflow_runs"][0])

    ri=identity(cap.get(prefix,volatile=True));ai=identity(cap.get(prefix+"/attempts/1",volatile=True))
    need(listed()==ri,"LEASE_IDENTITY")
    ancestor._lease_window(ri,ai)
    for path,value in ((prefix,ri),(prefix+"/attempts/1",ai)):
        need(identity(client.get_json(managed.PREFIX+path))==value,"LEASE_DRIFT")
    need(listed()==ri,"LEASE_DRIFT")
    cap.reobserve()
    return {"workflow_id":wid,"run_id":run_id,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
            **ri,"attempt_created_at":ai["created_at"],"attempt_run_started_at":ai["run_started_at"]}


def authenticate_failed(client,repo):
    _,_,_,managed=_dependencies()
    cap=managed._Capture(client)
    need(managed._workflow(cap,repo,BASE_SOURCE,failed.PATH,failed.NAME)==failed.WORKFLOW,"FAILED_WORKFLOW")
    prefix=f"/actions/runs/{failed.RUN}"
    archive=client.get_zip(host.FAILED_ARTIFACT)
    record=failed.verify(commit=cap.get("/git/commits/"+BASE_SOURCE),run_record=cap.get(prefix),
         attempt=cap.get(prefix+"/attempts/1"),jobs_record=cap.get(prefix+"/attempts/1/jobs?per_page=100"),
         artifacts=cap.get(prefix+"/artifacts?per_page=100"),raw=archive,
         workflow_listing=cap.get(f"/actions/workflows/{failed.WORKFLOW}/runs?per_page=100"))
    cap.reobserve()
    return record,archive


def authenticate(*,client,control_repository,manifest,expected_revision_sha256,phase,yaml_load):
    v1,_,source_contract,_=_dependencies()
    row=_sealed_row(control_repository,manifest,expected_revision_sha256=expected_revision_sha256)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in source_contract.HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run)
    failed_result,failed_zip=authenticate_failed(client,repo)
    ancestor_result,ancestor_zip=v1.authenticate_predecessor(client,repo)
    binding,original_zip=v1.authenticate_original(client,repo)
    need(digest_row(binding)==ORIGINAL_BINDING_SHA,"ORIGINAL_BINDING")
    need(authenticate_failed(client,repo)==(failed_result,failed_zip)
         and v1.authenticate_predecessor(client,repo)==(ancestor_result,ancestor_zip)
         and observe_lease(client,repo,source,tree,run)==lease,"LEASE_DRIFT")
    proof={"schema":PROOF_SCHEMA,"lease":lease,"prior_sha256":digest_row(PRIOR),
           "authority_revision_sha256":digest_row(row),"original_binding_sha256":digest_row(binding),
           **{k:False for k in FALSE_FIELDS}}
    return proof,ancestor_zip,original_zip,failed_zip


def verify_host_context(repository,row,proof):
    _,ancestor,_,managed=_dependencies()
    _,source,tree,run=context(repository,"observe")
    keys={"schema","lease","prior_sha256","authority_revision_sha256","original_binding_sha256",*FALSE_FIELDS}
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and set(proof)==keys
         and fields(proof,{"schema":PROOF_SCHEMA,"prior_sha256":digest_row(PRIOR),
              "authority_revision_sha256":digest_row(row),"original_binding_sha256":ORIGINAL_BINDING_SHA,
              **{k:False for k in FALSE_FIELDS}}),"PROOF")
    l=proof["lease"]
    need(type(l) is dict and set(l)=={"workflow_id","run_id","run_attempt","run_number","source_sha","source_tree",
          "created_at","run_started_at","attempt_created_at","attempt_run_started_at"}
         and fields(l,{"source_sha":source,"source_tree":tree,"run_id":run,"run_attempt":1,"run_number":1})
         and managed._id(l["workflow_id"]) and l["workflow_id"] not in spent_ids()[1],"LEASE")
    ancestor._lease_window(l,{"created_at":l["attempt_created_at"],"run_started_at":l["attempt_run_started_at"]})


def extract_raw(ancestor_archive,original_archive,failed_archive):
    v1,_,_,_=_dependencies()
    ancestor_raw,runtime_raw,binding=v1.extract_raw(ancestor_archive,original_archive)
    failed_raw=failed.archive(failed_archive)
    need(digest_row(binding)==ORIGINAL_BINDING_SHA,"ORIGINAL_BINDING")
    return ancestor_raw,runtime_raw,failed_raw,binding


def canonical_sources(repo):
    v1,_,_,_=_dependencies()
    return v1.canonical_sources(repo)


def _bounded_exchange(argv,payload,*,_popen=subprocess.Popen):
    """Only canonical fixed SSH command. Bounded I/O and owned child-group cleanup.

    No Popen context manager: __exit__ can wait without a deadline. On error
    send SIGKILL before any reap/poll (child PID is still reserved), close only
    local endpoints, and give reaping a separate 2-second bound. Remote timeout
    also bounds the remote fixed Python actor; no signal/cleanup of Droplet roles.
    """
    flags=ssh.SSH_FLAGS
    transport.need(type(argv) is tuple and argv[:1+len(flags)]==("/usr/bin/ssh",*flags)
        and len(argv)==1+len(flags)+7 and argv[-2].startswith("porotaadmin@")
        and argv[-3]=="--" and argv[-4].startswith("UserKnownHostsFile=/tmp/rc6-audit-ssh-")
        and argv[-5]=="-o" and argv[-6].startswith("/tmp/rc6-audit-ssh-") and argv[-7]=="-i"
        and argv[-1]==shlex.join(ssh.REMOTE_COMMAND),"TRANSPORT_SSH_COMMAND")
    transport.need(type(payload) is bytes and 0<len(payload)<=transport.MAX_STDIN,"TRANSPORT_PAYLOAD")
    deadline=time.monotonic()+ssh.LOCAL_TIMEOUT
    p=None
    waited=False
    try:
        p=_popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                 start_new_session=True,env={"PATH":"/usr/bin:/bin","LC_ALL":"C"},cwd="/")
        with selectors.DefaultSelector() as sel:
            os.set_blocking(p.stdin.fileno(),False);os.set_blocking(p.stdout.fileno(),False)
            sel.register(p.stdin,selectors.EVENT_WRITE,"in");sel.register(p.stdout,selectors.EVENT_READ,"out")
            pos=0;out=bytearray()
            while sel.get_map():
                wait=deadline-time.monotonic()
                transport.need(wait>0,"TRANSPORT_SSH_TIMEOUT")
                for event,_ in sel.select(wait):
                    if event.data=="in":
                        try:
                            written=os.write(p.stdin.fileno(),payload[pos:pos+8192])
                        except BlockingIOError:
                            continue
                        transport.need(written>0,"TRANSPORT_SSH_IO")
                        pos+=written
                        if pos==len(payload):sel.unregister(p.stdin);p.stdin.close()
                    else:
                        try:raw=os.read(p.stdout.fileno(),8192)
                        except BlockingIOError:continue
                        if not raw:sel.unregister(p.stdout);p.stdout.close()
                        else:
                            out.extend(raw)
                            transport.need(len(out)<=host.MAX_WIRE,"TRANSPORT_SSH_STDOUT_BOUND")
        transport.need(pos==len(payload),"TRANSPORT_SSH_IO")
        remaining=deadline-time.monotonic()
        transport.need(remaining>0,"TRANSPORT_SSH_TIMEOUT")
        rc=p.wait(timeout=remaining);waited=True
        transport.need(type(rc) is int and rc in (0,2),"TRANSPORT_REMOTE_EXIT")
        transport.need(bool(out),"TRANSPORT_REMOTE_OUTPUT")
        return rc,bytes(out)
    except transport.TransportHold:raise
    except subprocess.TimeoutExpired:raise transport.TransportHold("TRANSPORT_SSH_TIMEOUT") from None
    except (OSError,subprocess.SubprocessError):raise transport.TransportHold("TRANSPORT_SSH_IO") from None
    finally:
        if p is not None:
            if not waited:
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                except OSError:pass
            for pipe in (p.stdin,p.stdout):
                if pipe is not None:
                    try:pipe.close()
                    except OSError:pass
            if not waited:
                try:p.wait(timeout=2)
                except (subprocess.TimeoutExpired,OSError,subprocess.SubprocessError):
                    # No unbounded wait; never emit success if cleanup failed.
                    raise transport.TransportHold("TRANSPORT_SSH_TIMEOUT") from None


def acquire(*,control_repository,manifest,row,env,proof,ancestor_raw,runtime_raw,failed_raw,canonical_sources):
    row=_sealed_row(control_repository,manifest,row=row)
    verify_host_context(control_repository,row,proof)
    stage="TRANSPORT_PAYLOAD"
    try:
        transport.need(type(env) is dict and set(env)==ssh.HOST_ALIASES,stage)
        metadata=(env["RC6_EXPECTED_DO_ID"],env["RC6_EXPECTED_DO_REGION"])
        payload=transport.build_payload(control_repository,row["new_files_sha256"],metadata,ancestor_raw,
                                        runtime_raw,failed_raw,canonical_sources)
        stage="TRANSPORT_CREDENTIALS"
        remote,user,key,known,verified_metadata=ssh._transport_env(env)
        transport.need(verified_metadata==metadata,stage)
        stage="TRANSPORT_SSH_SETUP"
        with ssh._ssh_command(remote,user,key,known) as argv:
            stage="TRANSPORT_SSH_IO"
            rc,raw=_bounded_exchange(argv,payload)
        stage="TRANSPORT_WIRE_VALIDATION"
        return transport.decode_wire(raw,rc)
    except transport.TransportHold as exc:return transport.transport_hold(exc.stage)
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        return transport.transport_hold(stage)

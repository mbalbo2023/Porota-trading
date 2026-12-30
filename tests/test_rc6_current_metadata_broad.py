"""Local-only synthetic fixed actor/receiver/census tests, no host transport."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import pytest

from scripts import rc6_current_metadata_broad_host as h
from scripts import rc6_current_metadata_broad_receiver as r
from scripts import rc6_current_metadata_broad_transport as t
from scripts import rc6_failed_physical_current_metadata as meta
from scripts import rc6_failed_physical_current_metadata_producer as p
from scripts import rc6_retired_v3_metadata_census_max as c
from scripts import rc6_fci_namespace_probe as fci_probe
import rc6_iol_observation_paths as fci_paths

ROOT=Path(__file__).resolve().parents[1]
def expected():
    return {"schema":"rc6.fci-failed-physical-diagnostic-admission.v1",
            "role":"EXACT_FCI_NAMESPACE_FAILURE_METADATA_ONLY","state":"BLOCKED_RELEASE_PHYSICAL_ONLY",
            "source_sha":meta.SOURCE,"source_tree":meta.TREE,"runtime_receipt_sha256":meta.ORIGINAL,
            "original_promotion_run_id":meta.RUN,"host_procedure":"BLOQUEADO","integral_audit":"BLOQUEADO",
            "current_runtime_state":"NO_VERIFICADO","release_authority":False,"admission_authority":False,
            "mutation_authority":False,"automatic_go":False,"image_id":"sha256:"+"a"*64,
            "attempt":str(meta.RUN)+"-1","physical_installation":"DESPLEGADO","initial_health":"VALIDADO_RUNTIME",
            "release_manifest_sha256":"b"*64,"roles":{"observer":"c"*64,"dashboard":"d"*64},
            "database":{"device":1,"inode":2,"dataset_sha256":"e"*64,"paper_mode":"PRODUCTION_PAPER","real_orders_sent":0},
            "operator_pause":{"intent":{"status":"PAPER_PAUSED_BY_OPERATOR","receipt_sha256":meta.EXPECTED_PAUSE,
                              "candidate_sha":"a"*40,"candidate_tree_sha":"b"*40,"operator_comment_id":1,"rearm_run_id":2,
                              "issued_at_ar":"2026-12-29T10:00:00-03:00"},"predecessor_gate":"OBSERVER_STOPPED",
                              "successor_gate":"OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"}}
def configured():
    return {role:{"running":True,"docker_health":"healthy",
      "configured_limits":{"memory_bytes":0,"nano_cpus":0,"cpu_quota":0,"cpu_shares":shares,"pids_limit":128},
      "effective_cgroup_limits":"NO_VERIFICADO","instantaneous_host_counters":"NO_VERIFICADO","worker_health":"NO_VERIFICADO"}
      for role,shares in (("observer",1024),("dashboard",512))}
def effective():
    return {role:{"cpu_max":"max 100000","memory_max":"max","cpu_weight":weight}
            for role,weight in (("observer",40),("dashboard",20))}
def bound():
    return ("private daemon",{"observer":(100,"2026-12-30T12:00:00Z",0),
                              "dashboard":(101,"2026-12-30T12:00:00Z",0)})
def fci_wire():
    return {"schema":fci_probe.SCHEMA,"state":"OBSERVED_METADATA_ONLY",
            "files":{n:{"present":False,"kind":"MISSING","single_link":None,"owner_matches":None}
                     for n in (*fci_probe.FILES,*fci_probe.LEGACY_FILES)},
            "legacy_env_present":{n:False for n in fci_probe.LEGACY_ENV},
            "observer_root_config":"DEFAULT","collector_root_effective":"FORCED_CANONICAL", "observer_cache_config":"DEFAULT",
            "possible_writer_root_blockers":[],"effective_fci_failure_cause":"NO_VERIFICADO",
            "content_reads":0,"content_hashes":0,"writes":0,"provider_calls":0,
            "refresh_authority":False,"archive_authority":False,"deletion_authority":False,"runtime_authority":False,
            "server_enforced_read_only":False,"automatic_go":False}
def wire(census):
    b=bound()
    out=p.assemble(expected(),"2026-12-30T12:01:00Z","2026-12-30T12:01:01Z",b,b,
                   (None,b"",None,None),configured(),effective(),census)
    return {"schema":h.SUCCESS_SCHEMA,"role":h.ROLE,"receipt":out,"fci_namespace":fci_wire(),**h.ORIGINAL,
            "current_binding":"OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE","real_orders_sent":0,
            "historical_integral_audit":"BLOQUEADO"}

def test_broad_receiver_exact_success_and_hold_exit_pairing_no_leak():
    x=wire({**c.fixed_receipt(),"state":"BLOQUEADO","reason":"ACCESS_DENIED"})
    assert r.decode_wire(r.canonical(x),0)==x
    assert x["receipt"]["retired_declaration_comparison"]["counts_equal"] is None
    assert x["receipt"]["current_runtime_state"]=="NO_VERIFICADO"
    for stage in h.HOST_STAGES:
        hold=h.host_hold(stage)
        assert r.decode_wire(r.canonical(hold),2)==hold
        with pytest.raises(r.BroadHold):r.decode_wire(r.canonical(hold),0)
    with pytest.raises(r.BroadHold):r.decode_wire(r.canonical(x),2)
    for change in (
        lambda q:q["receipt"].update(secret="private"),
        lambda q:q["receipt"]["byma"].update(reason="secret"),
        lambda q:q["receipt"]["container_effective_cgroup_metadata"]["dashboard"].update(cpu_weight=100),
        lambda q:q["receipt"].update(current_real_orders_sent=0),
        lambda q:q["receipt"]["retired_declaration_comparison"].update(counts_equal=True),
        lambda q:q["receipt"]["historical_retired_declaration"]["inventory"].update(bytes=0),
        lambda q:q["receipt"]["container_configured_metadata"]["observer"]["configured_limits"].update(cpu_shares=True),
        lambda q:q.pop("fci_namespace"),
        lambda q:q.update(schema="rc6.current-metadata-host-wire.v1"),
        lambda q:q["fci_namespace"].update(effective_fci_failure_cause="CONFIRMED"),
        lambda q:q["fci_namespace"].update(content_reads=1),
        lambda q:q["fci_namespace"].update(provider_calls=1),
        lambda q:q["fci_namespace"].update(archive_authority=True),
        lambda q:q["fci_namespace"].update(possible_writer_root_blockers=["IOL_OBSERVATION_CUSTODY_REQUIRED"]),
        lambda q:q["fci_namespace"]["files"].update(arbitrary_path="SECRET"),
    ):
        y=deepcopy(x);change(y)
        with pytest.raises(r.BroadHold):r.decode_wire(r.canonical(y),0)

def test_bound_namespace_actual_probe_and_receiver_no_content_or_new_authority(tmp_path,monkeypatch):
    # Actual pinned metadata helper against a synthetic filesystem and fixed
    # observer config; no Docker, provider, SQLite or source bytes read.
    monkeypatch.setattr(fci_probe,"ROOT",tmp_path)
    monkeypatch.setattr(fci_paths,"HOST_ROOT",tmp_path)
    (tmp_path/fci_probe.LEGACY_FILES[0]).write_bytes(b"NOT_EXPORTED")
    (tmp_path/fci_probe.FILES[0]).symlink_to("never-followed")
    observer={"Config":{"Env":[fci_probe.LEGACY_ENV[0]+"=SECRET_VALUE",fci_probe.CACHE_ENV+"=/legacy/cache"]}}
    import builtins
    def disallow(*args,**kwargs):raise AssertionError("read/write not permitted")
    # capture needs only lstat; any application content open would fail.
    with patch.object(builtins,"open",disallow),patch.object(os,"open",disallow):
        a=h.capture_fci_namespace(fci_probe,fci_paths,1000,observer)
        b=h.capture_fci_namespace(fci_probe,fci_paths,1000,observer)
    assert a==b and a["possible_writer_root_blockers"]==[
        "IOL_OBSERVATION_RETIRED_CONFIGURATION","IOL_OBSERVATION_WRITER_CACHE_CONFLICT_OR_RETIRED_PATH",
        "IOL_OBSERVATION_CUSTODY_REQUIRED","IOL_OBSERVATION_CANONICAL_PATH_UNSAFE"]
    x=wire({**c.fixed_receipt(),"state":"BLOQUEADO","reason":"ACCESS_DENIED"});x["fci_namespace"]=a
    raw=r.canonical(x);assert len(raw)<r.MAX_WIRE and b"NOT_EXPORTED" not in raw and b"SECRET_VALUE" not in raw
    assert r.decode_wire(raw,0)==x
    monkeypatch.setattr(fci_paths,"HOST_ROOT",tmp_path/"other")
    with pytest.raises(h.Hold):h.capture_fci_namespace(fci_probe,fci_paths,1000,observer)

def test_census_same_traversal_max_count_disagrees_no_custody(tmp_path):
    db=tmp_path/c.DB_RELATIVE;db.parent.mkdir(parents=True);db.write_bytes(b"native")
    s=db.stat();bound_db={"device":s.st_dev,"inode":s.st_ino,"dataset_sha256":"a"*64,
                         "paper_mode":"PRODUCTION_PAPER","real_orders_sent":0}
    large=db.parent/(db.name+".performance.sqlite")
    with large.open("wb") as f:f.truncate(2*1024**3+1)
    small=db.parent/(db.name+".performance.sqlite-wal");small.write_bytes(b"data")
    x=c.observe(tmp_path,bound_db,os.geteuid())
    assert x["state"]=="OBSERVED_METADATA_ONLY"
    assert x["total"]["max_file_logical_bytes"]==2*1024**3+1
    assert x["total"]["max_file_allocated_bytes"]==max(large.stat().st_blocks,small.stat().st_blocks)*512
    observed=wire(x)
    assert r.decode_wire(r.canonical(observed),0)==observed
    compare=observed["receipt"]["retired_declaration_comparison"]
    assert compare=={"comparison":"DECLARATION_COUNTS_DIFFER","counts_equal":False,"hash_custody":False}
    assert not x["deletion_authority"]
    observed["receipt"]["retired_metadata_census"]["total"]["max_file_logical_bytes"]=0
    with pytest.raises(r.BroadHold):r.decode_wire(r.canonical(observed),0)

def test_retired_history_declaration_requires_exact_previous_scope():
    row={"retired_runtime_history":{**p.RETIREMENT,"inventory":dict(p.INVENTORY),"predecessor":{"private":"not emitted"}}}
    x=p.historical_declaration(row)
    assert "predecessor" not in x
    for change in ({"historical_files_modified":True},{"inventory":dict(p.INVENTORY,bytes=0)}):
        bad=deepcopy(row);bad["retired_runtime_history"].update(change)
        with pytest.raises(meta.MetadataHold):p.historical_declaration(bad)

def test_effective_resource_allowlist_exact_role_and_source_no_exec():
    from scripts import porota_rootless_host as canonical
    assert hashlib.sha256(canonical.RESOURCE_PROBE.encode()).hexdigest()==h.RESOURCE_PIN
    roles={"dashboard":"d"*64,"observer":"o"*64};socket="unix:///synthetic-only"
    with patch.object(h,"_RESOURCE_PROBE",canonical.RESOURCE_PROBE),patch.object(h,"_SOCKET",socket),patch.object(h,"_EXPECTED_ROLES",roles):
        argv=("/usr/bin/docker","--host",socket,"container","exec",roles["dashboard"],
              "/usr/bin/timeout","--signal=TERM","--kill-after=2s","12s","python","-B","-c",canonical.RESOURCE_PROBE,"dashboard")
        assert h.exact_docker_argv(argv)
        for bad in (argv[:-1]+("observer",),argv[:-2]+("raw arbitrary code","dashboard"),
                    argv[:6]+("/bin/sh","-c","echo"),argv[:-1]+("other",)):
            assert not h.exact_docker_argv(bad)
    assert p.verify_resource_profiles(effective())==effective()

def test_payload_fixed_exact_source_bytes_and_malformed_actor_hold():
    m=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    old=m["github_managed_exact_fci_namespace_diagnostic_20261230"]["files_sha256"]
    v2=m["github_managed_exact_fci_namespace_diagnostic_v2_successor_20261230"]["new_files_sha256"]
    names={t.ACTOR,*[n.replace(".","/")+".py" for n in h.CONTROL_PINS]}
    new={n:hashlib.sha256((ROOT/n).read_bytes()).hexdigest() for n in names}
    payload=t.build_payload(ROOT,old,v2,new,expected(),("123456","nyc3"))
    # Actual exact-source payload; only this role receives the minimal fixed
    # larger envelope and the probe must come from immutable V1 pins.
    assert 80*1024<len(payload)<=t.MAX_STDIN==88*1024
    assert h.PROBE_PIN==old[t.prior.PROBE]
    for invalid_old in ({**old,t.prior.PROBE:"0"*64}, {k:v for k,v in old.items() if k!=t.prior.PROBE}):
        with pytest.raises(ValueError):t.build_payload(ROOT,invalid_old,v2,new,expected(),("123456","nyc3"))
    with pytest.raises(ValueError):t.build_payload(ROOT,old,v2,dict(new,**{t.prior.PROBE:h.PROBE_PIN}),expected(),("123456","nyc3"))
    fake_popen=lambda *a,**k:pytest.fail("oversized input cannot execute")
    flags=t.prior.SSH_FLAGS
    import shlex
    argv=("/usr/bin/ssh",*flags,"-i","/tmp/rc6-audit-ssh-test/key","-o","UserKnownHostsFile=/tmp/rc6-audit-ssh-test/known","--","porotaadmin@example.invalid",shlex.join(t.prior.REMOTE_COMMAND))
    with pytest.raises(t.TransportHold):t._bounded_exchange(argv,b"x"*(t.MAX_STDIN+1),_popen=fake_popen)
    # Nothing executes on real host: malformed request stops before fixed host identity.
    raw=b"RC6_FIXED_REQUEST={}\n"+(ROOT/t.ACTOR).read_bytes()
    proc=subprocess.run([sys.executable,"-I","-B","-S","-"],input=raw,capture_output=True,timeout=5)
    assert proc.returncode==2 and proc.stderr==b""
    hold=t.decode_wire(proc.stdout,proc.returncode)
    assert hold["stage"]=="REQUEST" and hold["real_orders_sent"] is None
    with pytest.raises(ValueError):t.build_payload(ROOT,old,v2,dict(new,**{t.ACTOR:"0"*64}),expected(),("123456","nyc3"))

def test_present_byma_t10_reference_valid_wire_and_no_private_content():
    policy=(ROOT/"ops/policy/rc6-byma-reviewed-authority-v1.json").read_bytes()
    assert meta.digest(policy)==meta.POLICY
    reviewed=json.loads(policy)
    pages={n:{"status":"OK","url":meta.URLS[n],"scope":"h1-to-footer-v2","sha256":reviewed["pages"][n]["sha256"],
              "private_marker":"NOT_EXPORTED"} for n in meta.CRITICAL};pages["CALENDAR"]["sha256"]="f"*64
    watch={"schema":meta.BYMA,"observed_at":"2026-12-30T12:30:00Z","state":"NO_CHANGE","decision_effect":"OBSERVE_ONLY",
           "real_money_authorized":False,"changed_components":[],"pages":pages,
           "pending_review":{"CALENDAR":{"sha256":"f"*64,"detected_at":"2026-12-30T12:00:00Z"}}}
    e=expected()
    receipt={"schema":meta.T10,"phase":"T_MINUS_10","state":"RED","session_date_ar":"2026-12-30",
             "started_at":"2026-12-30T13:22:00Z","generated_at":"2026-12-30T10:22:05-03:00","exit_code":2,
             **{k:e[k] for k in ("source_sha","source_tree","image_id","attempt")},
             "admission_result":"NO_GO_PAPER_SCALPING","preopen_red_reasons":{"byma_morning_watch":"BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED"}}
    ref={"schema":meta.RENEW,"sources":{"BYMA_CALENDAR":{"target":2027,"url":meta.URLS["CALENDAR"],
         "status":"SOURCE_INCOMPLETE","attempted_at":"2026-12-30T13:40:00Z",
         "accepted":{"target":2026,"url":meta.URLS["CALENDAR"],"sha256":"a"*64,"semantic_sha256":"b"*64,
                     "captured_at":"2026-12-20T15:00:00Z","etag":"NOT_EXPORTED"}}}}
    b=bound();out=p.assemble(e,"2026-12-30T14:41:00Z","2026-12-30T14:42:00Z",b,b,
      (json.dumps(watch).encode(),policy,json.dumps(receipt).encode(),json.dumps(ref).encode()),configured(),effective(),
      {**c.fixed_receipt(),"state":"BLOQUEADO","reason":"ACCESS_DENIED"})
    assert out["byma"]["requires_review"] is True and out["scheduled_t10"]["receipt_state"]=="RED"
    assert out["reference"]["accepted_target_matches_requested"] is False
    assert "NOT_EXPORTED" not in json.dumps(out)
    x=wire({**c.fixed_receipt(),"state":"BLOQUEADO","reason":"ACCESS_DENIED"});x["receipt"]=out
    assert r.decode_wire(r.canonical(x),0)==x
    with pytest.raises(meta.MetadataHold):meta.validate_expected(dict(e,secret="NOT_EXPORTED"))

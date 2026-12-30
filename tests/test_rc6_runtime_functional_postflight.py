"""Operational health has no performance sampling authority (offhost fixtures)."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import rc6_installed_runtime_metrics as metrics
from scripts import porota_rootless_host as host

PARENT_PID = 42
PARENT_TICKS = 100
INIT_TICKS = 80
STAMP = "2026-12-29T18:00:00+00:00"
NOW = datetime.fromisoformat(STAMP)
START = "2026-12-29T17:59:50+00:00"
PAUSE_GATE = "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"


def functional_case(tmp_path=None):
    current = dict(state="VALIDADO_RUNTIME", market_provider="IOL_REST", runtime_topology="PAPER_ONLY_V1",
                   source_sha="a"*40, source_tree="b"*40, image_id="sha256:"+"c"*64, attempt="99-1",
                   roles={"observer":"d"*64,"dashboard":"e"*64}, database={"real_orders_sent":0},
                   iol_reads_per_minute=30, iol_read_rate_mode="FIXED",
                   deployment_phases={"physical_installation":{"state":"DESPLEGADO","containers_started_at":START}},
                   operator_pause={"intent":{"fixture":"opaque"}, "successor_gate":PAUSE_GATE})
    names=host.controller_roles("IOL_REST",paper_only=True)
    children={name:{"state":"RUNNING","pid":pid,"alive":True,"started_at":START}
              for pid,name in enumerate(names,2)}
    identities={name:{"pid":child["pid"],"parent_pid":PARENT_PID,"parent_parent_pid":1,
                      "parent_start_ticks":PARENT_TICKS,"init_start_ticks":INIT_TICKS,
                      "start_ticks":1000+child["pid"],
                      "kernel_started_unix_s":datetime.fromisoformat(START).timestamp()}
                for name,child in children.items()}
    sale={"model":"VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS","variants":1,
          "release_sha256":"f"*64,"policy_sha256":"a"*64}
    controller={"schema":"rc6.runtime-child-health.v1","source_sha":current["source_sha"],
                "candidate_tree_sha":current["source_tree"],"recorded_at":STAMP,
                "market_provider":"IOL_REST","roles_match":True,"children":children,
                "fixed_income_sale":{**sale,"state":"ACTIVE_PAPER","signer_pid":children["exit_reader"]["pid"],
                                      "signer_key_sha256":"b"*64}}
    owner={"owner_pid":children["iol_gateway"]["pid"],
           "registered":{n:children[n]["pid"] for n in ("scanner","exit_reader")},
           "authenticated":True,"reads_per_minute":30,"initial_reads_per_minute":30,"rate_mode":"FIXED"}
    selector={"state":"PAPER_SELECTION_NOT_DUE","phase":"CLOSED","source_sha":current["source_sha"],
              "source_tree":current["source_tree"],"observed_at":STAMP,"worker_started_at":START,
              "current_worker_bound":True,"source_observation_required":False,"at":None,"age_s":None}
    row={"mode":"PRODUCTION_PAPER","real_orders_sent":0,"ppi_auth":"NOT_ATTEMPTED",
         "heartbeat_at":STAMP,"process_state":"WAITING_MARKET","session_state":"MARKET_CLOSED",
         "controller":controller,"worker_identities":identities,"iol_gateway":owner,
         "paper_operational_selection":selector,"expected_fixed_income_sale":sale}
    inventory={**{k:current[k] for k in ("source_sha","source_tree","image_id","attempt")},
               "read_only":True,"real_orders_sent":0,
               "dashboard":{"state":"OBSERVED","running":True,"health":"healthy","loopback_8000_published":True}}
    manager=SimpleNamespace(root=tmp_path, docker=SimpleNamespace(json=Mock(return_value=row)),
                            read_operator_pause=Mock(return_value=current["operator_pause"]["intent"]),
                            observe_transition_pause=Mock(return_value=PAUSE_GATE))
    return manager,current,inventory,row


def test_functional_probe_has_no_performance_samples_and_one_canonical_runtime_call(tmp_path, monkeypatch):
    manager,current,inventory,row=functional_case(tmp_path)
    monkeypatch.setattr(metrics,"database_snapshot",lambda _path:current["database"])
    proof=metrics.observe_runtime_functional_health(manager,current,installed_inventory=inventory,now=NOW)
    assert metrics.runtime_functional_health_complete(proof,current)
    assert proof["performance_measurement"]=={"state":"NO_VERIFICADO","reason":"OPERATOR_PERFORMANCE_MEASUREMENT_RETIRED"}
    assert proof["real_orders_sent"]==0
    assert proof["operator_pause"]["gate"]==PAUSE_GATE
    assert set(proof["worker_identities"])==set(host.controller_roles("IOL_REST",paper_only=True))
    manager.docker.json.assert_called_once_with("container","exec",current["roles"]["observer"],
                                               "timeout","--kill-after=1s","9s","python","-B","-c",host.RUNTIME_PROBE,
                                               metrics.FUNCTIONAL_PROBE_ARG,timeout=11)
    manager.observe_transition_pause.assert_called_once_with(current,current["operator_pause"]["intent"])
    assert "cpu_cores_mean" not in str(proof)
    assert "rss_bytes" not in str(proof)
    assert "container_exec_ms" not in str(proof)


@pytest.mark.parametrize("mutation",["missing_worker","pid_recycled","wrong_parent","wrong_owner","real_order",
                                     "stale_heartbeat","dashboard_unhealthy","pause_drift","selector_missing",
                                     "wrong_release","db_identity_changed","controller_missing"])
def test_functional_probe_fails_closed_without_fabricating_measurements(tmp_path,monkeypatch,mutation):
    manager,current,inventory,row=functional_case(tmp_path)
    monkeypatch.setattr(metrics,"database_snapshot",lambda _path:current["database"])
    if mutation=="missing_worker": row["worker_identities"].pop("scanner")
    elif mutation=="pid_recycled": row["worker_identities"]["scanner"]["kernel_started_unix_s"]-=60
    elif mutation=="wrong_parent": row["worker_identities"]["scanner"]["parent_pid"]=99
    elif mutation=="wrong_owner": row["iol_gateway"]["registered"]["exit_reader"]=99
    elif mutation=="real_order": row["real_orders_sent"]=1
    elif mutation=="stale_heartbeat": row["heartbeat_at"]="2026-12-29T17:50:00+00:00"
    elif mutation=="dashboard_unhealthy": inventory["dashboard"]["health"]="unhealthy"
    elif mutation=="pause_drift": manager.read_operator_pause.return_value=None
    elif mutation=="selector_missing": row["paper_operational_selection"]={}
    elif mutation=="wrong_release":inventory["source_tree"]="f"*40
    elif mutation=="db_identity_changed":monkeypatch.setattr(metrics,"database_snapshot",lambda _path:{"real_orders_sent":0,"inode":2})
    elif mutation=="controller_missing":row["controller"]=None
    with pytest.raises(host.Hold):
        metrics.observe_runtime_functional_health(manager,current,installed_inventory=inventory,now=NOW)


def test_legacy_active_performance_entrypoint_cannot_execute(tmp_path):
    manager,current,inventory,row=functional_case(tmp_path)
    with pytest.raises(host.Hold, match="OPERATOR_PERFORMANCE_MEASUREMENT_RETIRED"):
        metrics.observe_runtime_metrics(manager,current)
    manager.docker.json.assert_not_called()


def _write_proc(proc, pid, parent, ticks, *, state=b"S", command=None):
    directory=proc/str(pid)
    directory.mkdir(exist_ok=True)
    fields=[b"0"]*22
    fields[0],fields[1],fields[19]=state,str(parent).encode(),str(ticks).encode()
    # No /proc/status or utilization evidence; CPU field is deliberately invalid.
    fields[11]=b"NOT_READ"
    (directory/"stat").write_bytes(str(pid).encode()+b" (worker ) name) "+b" ".join(fields))
    if command is not None:
        (directory/"cmdline").write_bytes(command)


def _controller_proc(proc):
    _write_proc(proc,1,0,INIT_TICKS,command=b"/sbin/docker-init\0--\0python\0bv_paper_runtime.py\0")
    _write_proc(proc,PARENT_PID,1,PARENT_TICKS,command=b"python\0bv_paper_runtime.py\0")


def test_worker_identity_only_rejects_generation_and_parent_changes(tmp_path):
    _controller_proc(tmp_path)
    pid=43
    _write_proc(tmp_path,pid,PARENT_PID,200)
    started=datetime.fromtimestamp(1002,timezone.utc).isoformat()
    args=dict(proc=tmp_path,wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100)
    assert metrics.worker_functional_identity(pid,started,**args)=={
        "pid":pid,"parent_pid":PARENT_PID,"parent_parent_pid":1,
        "parent_start_ticks":PARENT_TICKS,"init_start_ticks":INIT_TICKS,
        "start_ticks":200,"kernel_started_unix_s":1002.}
    _write_proc(tmp_path,pid,PARENT_PID,800)
    assert metrics.worker_functional_identity(pid,started,**args) is None
    _write_proc(tmp_path,pid,1,200)  # orphan adopted by init
    assert metrics.worker_functional_identity(pid,started,**args) is None
    _write_proc(tmp_path,pid,99,200)
    assert metrics.worker_functional_identity(pid,started,**args) is None
    _write_proc(tmp_path,pid,PARENT_PID,200,state=b"Z")
    assert metrics.worker_functional_identity(pid,started,**args) is None


@pytest.mark.parametrize("mutation", ["valid","foreign","worker_as_parent","orphan_parent",
                                      "zombie_parent","parent_newer_than_child","init_dead"])
def test_worker_identity_binds_exact_live_controller_command(tmp_path,mutation):
    _controller_proc(tmp_path)
    pid=43
    _write_proc(tmp_path,pid,PARENT_PID,200)
    if mutation=="foreign":
        _write_proc(tmp_path,PARENT_PID,1,PARENT_TICKS,command=b"python\0foreign.py\0")
    elif mutation=="worker_as_parent":
        _write_proc(tmp_path,PARENT_PID,1,PARENT_TICKS,
                    command=b"python\0bv_paper_runtime.py\0--exit-reader\0")
    elif mutation=="orphan_parent":
        _write_proc(tmp_path,PARENT_PID,99,PARENT_TICKS)
    elif mutation=="zombie_parent":
        _write_proc(tmp_path,PARENT_PID,1,PARENT_TICKS,state=b"Z")
    elif mutation=="parent_newer_than_child":
        _write_proc(tmp_path,PARENT_PID,1,300)
    elif mutation=="init_dead":
        _write_proc(tmp_path,1,0,INIT_TICKS,state=b"Z")
    identity=metrics.worker_functional_identity(pid,datetime.fromtimestamp(1002,timezone.utc).isoformat(),
                      proc=tmp_path,wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100)
    assert (identity is not None)==(mutation=="valid")


def test_worker_identity_rejects_recycled_controller_generation_mid_read(tmp_path,monkeypatch):
    _controller_proc(tmp_path)
    pid=43
    _write_proc(tmp_path,pid,PARENT_PID,200)
    original=metrics._read_process_identity
    reads=0
    def recycle(process_pid,proc):
        nonlocal reads
        if process_pid==PARENT_PID:
            reads+=1
            if reads==2:
                _write_proc(tmp_path,PARENT_PID,1,PARENT_TICKS+1)
        return original(process_pid,proc)
    monkeypatch.setattr(metrics,"_read_process_identity",recycle)
    assert metrics.worker_functional_identity(pid,datetime.fromtimestamp(1002,timezone.utc).isoformat(),
                    proc=tmp_path,wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100) is None
    assert reads>=2


@pytest.mark.parametrize("mutation", ["valid","foreign_parent","parent_recycled","worker_recycled"])
def test_controller_workers_share_one_stable_generation(tmp_path,monkeypatch,mutation):
    _controller_proc(tmp_path)
    _,_,_,row=functional_case()
    children=row["controller"]["children"]
    for child in children.values():
        _write_proc(tmp_path,child["pid"],PARENT_PID,200)
        child["started_at"]=datetime.fromtimestamp(1002,timezone.utc).isoformat()
    if mutation=="foreign_parent":
        _write_proc(tmp_path,45,1,PARENT_TICKS,command=b"python\0bv_paper_runtime.py\0")
        _write_proc(tmp_path,children["exit_reader"]["pid"],45,200)
    original=metrics.worker_functional_identity
    count=0
    def after_one(*args,**kwargs):
        nonlocal count
        identity=original(*args,**kwargs)
        count+=1
        if count==1:
            if mutation=="parent_recycled":
                _write_proc(tmp_path,PARENT_PID,1,PARENT_TICKS+1)
            elif mutation=="worker_recycled":
                _write_proc(tmp_path,args[0],PARENT_PID,201)
        return identity
    monkeypatch.setattr(metrics,"worker_functional_identity",after_one)
    identities=metrics.controller_worker_identities(row["controller"],proc=tmp_path,
                                     wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100)
    assert bool(identities)==(mutation=="valid")
    if mutation=="valid":
        assert set(identities)==set(children)
        assert metrics._functional_workers_complete(row["controller"],identities)


@pytest.mark.parametrize("mutation", ["old_schema", "performance_green", "legacy_metric_payload",
                                      "false_zero", "foreign_role", "controller_tree",
                                      "missing_worker", "parent_generation", "parent_init", "init_generation",
                                      "parent_is_worker", "orphaned_workers", "parent_newer_than_worker",
                                      "pause_missing", "managed_pause_omitted",
                                      "selector_wrong_source", "false_dashboard_boolean"])
def test_functional_consumer_rejects_incomplete_legacy_or_fabricated_receipts(tmp_path,monkeypatch,mutation):
    manager,current,inventory,row=functional_case(tmp_path)
    monkeypatch.setattr(metrics,"database_snapshot",lambda _path:current["database"])
    proof=metrics.observe_runtime_functional_health(manager,current,installed_inventory=inventory,now=NOW)
    if mutation=="old_schema":proof["schema"]="porota.rc6.installed-runtime-metrics.v1"
    elif mutation=="performance_green":proof["performance_measurement"]["state"]="OBSERVED"
    elif mutation=="legacy_metric_payload":proof["cgroup"]={}
    elif mutation=="false_zero":proof["real_orders_sent"]=False
    elif mutation=="foreign_role":proof["roles"]["observer"]="f"*64
    elif mutation=="controller_tree":proof["controller"]["candidate_tree_sha"]="f"*40
    elif mutation=="missing_worker":proof["worker_identities"].pop("exit_reader")
    elif mutation=="parent_generation":proof["worker_identities"]["scanner"]["parent_start_ticks"]+=1
    elif mutation=="parent_init":proof["worker_identities"]["scanner"]["parent_parent_pid"]=99
    elif mutation=="init_generation":proof["worker_identities"]["scanner"]["init_start_ticks"]+=1
    elif mutation=="parent_is_worker":
        for item in proof["worker_identities"].values():
            item["parent_pid"]=proof["controller"]["children"]["scanner"]["pid"]
    elif mutation=="orphaned_workers":
        for item in proof["worker_identities"].values():item["parent_pid"]=1
    elif mutation=="parent_newer_than_worker":
        for item in proof["worker_identities"].values():item["parent_start_ticks"]=2000
    elif mutation=="pause_missing":proof.pop("operator_pause")
    elif mutation=="managed_pause_omitted":
        current["managed_promotion_claim"]={"state":"RESERVED"}
        current.pop("operator_pause")
        proof["operator_pause"]={"state":"NO_VERIFICADO","reason":"NO_TRANSITION_PAUSE_RECEIPT"}
    elif mutation=="selector_wrong_source":proof["paper_operational_selection"]["source_sha"]="f"*40
    elif mutation=="false_dashboard_boolean":proof["dashboard"]["running"]=1
    assert not metrics.runtime_functional_health_complete(proof,current)


def test_legacy_performance_capture_source_absent_from_product_module():
    # An unavailable measurement cannot be recreated by importing an old
    # probe string or historical resource-window decoder from product code.
    from pathlib import Path
    assert not hasattr(metrics,"CONTAINER_PROBE")
    assert not hasattr(metrics,"measurement_phase")
    assert not hasattr(metrics,"role_resource_metrics_complete")
    source=Path(metrics.__file__).read_text(encoding="utf8")
    for retired in ("cpu_cores_mean","rss_bytes","def cgroup(","def hot_metrics(","def cold_metrics(",
                    "def process_sample(","time.sleep(", "/sys/fs/cgroup"):
        assert retired not in source

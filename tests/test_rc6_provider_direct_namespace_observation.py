"""Synthetic source regressions; no bwrap, provider, guest or actual namespace."""
from copy import deepcopy
import json
import re
import sys

import pytest

from scripts import rc6_provider_direct_namespace_observation as p


SHA = "a" * 40
TREE = "b" * 40
WF = "c" * 64
PARENT = {n: f"{n}:[{100+i}]" for i, n in enumerate(p.namespace.NS)}
EXPECTED_ENV = {
    "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
    "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64",
    "GITHUB_REPOSITORY": "mbalbo2023/Porota-trading", "GITHUB_REPOSITORY_ID": "1338680554",
    "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
    "GITHUB_ACTOR": "mbalbo2023", "GITHUB_ACTOR_ID": "151845499",
    "GITHUB_TRIGGERING_ACTOR": "mbalbo2023", "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SHA, "GITHUB_WORKFLOW_SHA": SHA,
    "GITHUB_WORKFLOW_REF": p.WORKFLOW_REF, "GITHUB_RUN_ID": "1234",
    "GITHUB_JOB": p.JOB, "ImageOS": "ubuntu26", "ImageVersion": p.PROVIDER_IMAGE_VERSION,
    "LC_ALL": "C.UTF-8",
}


@pytest.fixture
def fixed(monkeypatch):
    # A fake provider snapshot equal to the independently published pins.
    files = {path: {"state": "FILESYSTEM_OBSERVED_ONLY", "owner_uid": 0,
                     "mode": item["mode"], "size": item["size"], "sha256": item["sha256"]}
             for path, item in p.PROVIDER_FILES.items()}
    packages = {name: {"state": "INSTALLED_DB_OBSERVED_ONLY",
                       "architecture": "amd64", "version": version}
                for name, version in p.PROVIDER_PACKAGES.items()}
    def fake_file(path, *, content=True):
        if path == p.capability.OS_RELEASE:
            return {"state": "FILESYSTEM_OBSERVED_ONLY"}, b"ID=ubuntu\nVERSION_ID=26.04\nVERSION_CODENAME=resolute\n"
        if path == p.capability.PACKAGE_STATUS:
            return {"state": "FILESYSTEM_OBSERVED_ONLY"}, b"synthetic"
        return deepcopy(files.get(path, {"state": "ABSENT"})), None
    monkeypatch.setattr(p.capability, "_fixed_file", fake_file)
    monkeypatch.setattr(p.capability, "_packages", lambda _: deepcopy(packages))
    monkeypatch.setattr(p.capability, "_membership", lambda _: {path: "LISTED" for path in files})
    monkeypatch.setattr(p.capability, "_system_python", lambda: {"state":"SYSTEM_PYTHON_OBSERVED_ONLY","version":"3.14.4"})
    monkeypatch.setattr(p, "checkout", lambda sha: (TREE, WF))
    monkeypatch.setattr(p, "verify_outer_identity", lambda: (1001, 1001))
    monkeypatch.setattr(p, "parent_namespaces", lambda: PARENT.copy())
    monkeypatch.setattr(p.namespace, "_runtime_mounts", lambda: ([p.Path("/usr")], ["--ro-bind", "/usr", "/usr"]))
    def kernel(path, limit):
        return {p.apparmor.ENABLED:b"Y\n", p.apparmor.RESTRICTED:b"1\n",
                p.apparmor.PROCESS_LABEL:b"unconfined\n", p.apparmor.LOADED:None}.get(path)
    monkeypatch.setattr(p.apparmor, "_read_kernel", kernel)
    monkeypatch.setattr(p, "host_userns_limit", lambda: 100)
    # Default forbids all provider subprocess calls.
    def forbidden(*args, **kwargs):
        raise AssertionError("no actual bwrap in synthetic tests")
    monkeypatch.setattr(p, "execute_fixed", forbidden)
    return files, packages


def execution(stage):
    if stage == "transition":
        return p.Execution(0, p.TRANSITION_MARKER, b"", False, True)
    if stage == "drain":
        return p.Execution(0, p.STRICT_MARKER+p.DAEMON_MARKER, b"", False, True)
    if stage == "timeout":
        return p.Execution(137, p.STRICT_MARKER+p.DAEMON_MARKER, b"", True, True, True, True, True)
    raise AssertionError(stage)


def test_exact_independent_provider_identity_and_inert_argv(fixed):
    assert p.PROVIDER_SBOM_ZIP_SHA256 == "c43cc5031dc9d5f5e3e69f3755e50eb41808a0f3a56819c18d5855039c23235c"
    assert p.PROVIDER_FILES["/usr/bin/bwrap"]["sha256"] == "a85b0ff8664c52ab923e0daf7e20cbc394272cd3831cc492ab144105d8091361"
    snap = p.host_snapshot(EXPECTED_ENV)
    assert snap["apparmor_enabled"] == snap["restrict_unprivileged_userns"] == "YES"
    assert set(snap["files"]) == set(p.PROVIDER_FILES)
    argv = p.command("transition", PARENT, (1001,1001))
    assert argv[0] == "/usr/bin/bwrap"
    assert "--unshare-user" in argv and "--unshare-net" in argv and "--unshare-ipc" in argv
    assert "--unshare-pid" in argv and "--as-pid-1" in argv
    assert "--die-with-parent" in argv and "--new-session" in argv
    assert "--cap-drop" in argv and "--clearenv" in argv
    assert "--bind" not in argv and "--disable-userns" not in argv
    assert [argv[i+1:i+3] for i, v in enumerate(argv) if v=="--ro-bind"] == [["/usr","/usr"]]
    assert "/usr/bin/setpriv" in argv and "--no-new-privs" in argv
    assert "/usr/bin/python3.14" in argv and "-I" in argv and "-B" in argv and "-S" in argv
    assert p.namespace.CHECK in argv[argv.index("-c")+1]
    for stage in ("drain","timeout"):
        strict = p.command(stage, PARENT, (1001,1001))
        assert "--disable-userns" in strict and "--assert-userns-disabled" in strict
    for bad in ("/tmp/arbitrary", "candidate", "shell"):
        with pytest.raises(p.Hold):
            p.command(bad, PARENT, (1001,1001))


@pytest.mark.parametrize("bad", [{"GH_TOKEN":"synthetic"}, {"DO_HOST":"synthetic"},
    {"SSH_AUTH_SOCK":"synthetic"}, {"LD_PRELOAD":"synthetic"},
    {"ImageVersion":"20261215.1.1"}, {"ImageOS":"ubuntu24"},
    {"GITHUB_REF_PROTECTED":"false"}, {"GITHUB_EVENT_NAME":"push"},
    {"GITHUB_RUN_ATTEMPT":"2"}, {"GITHUB_WORKFLOW_REF":"other"}, {"GITHUB_WORKFLOW_SHA":"d"*40},
    {"GITHUB_ACTOR":"other"}, {"GITHUB_JOB":"other"}])
def test_untrusted_context_rejected_before_any_host_probe(fixed,monkeypatch,bad):
    monkeypatch.setattr(p,"host_snapshot",lambda _: pytest.fail("must gate before file/capability probe"))
    result=p.observe({**EXPECTED_ENV,**bad})
    assert result["namespace_execution_attempted"] is False
    assert result["reason"] == "CONTEXT"
    assert result["release_authority"] is False
    assert "synthetic" not in json.dumps(result)


@pytest.mark.parametrize("defect", ["sha256","mode","size","owner_uid","state","package"])
def test_provider_mismatch_never_executes(fixed,defect):
    files, packages = fixed
    if defect == "package":
        packages["bubblewrap"]["version"] = "0.0"
    else:
        row=files["/usr/bin/bwrap"]
        row[defect]="f"*64 if defect=="sha256" else {"mode":"04755","size":1,"owner_uid":1000,"state":"UNSAFE"}[defect]
    result=p.observe(EXPECTED_ENV)
    assert result["reason"] == "PROVIDER_IDENTITY"
    assert result["namespace_execution_attempted"] is False


def test_three_inert_stages_are_held_not_authority(fixed,monkeypatch):
    seen=[]
    def run(stage, parent, ids):
        assert parent == PARENT and ids == (1001,1001)
        seen.append(stage)
        return execution(stage)
    monkeypatch.setattr(p,"execute_fixed",run)
    result=p.observe(EXPECTED_ENV)
    assert seen == ["transition","drain","timeout"]
    assert result["schema"] == "rc6.runner.resolute-direct-bwrap-probe.v2"
    assert result["state"] == "DIRECT_NAMESPACE_OBSERVATION_ONLY_HOLD"
    assert result["reason"] == "INERT_PROBES_OBSERVED"
    assert result["loaded_enforcing_transition"] == "OBSERVED"
    assert result["namespace_capability"] == "INERT_KERNEL_OBSERVED_ONLY"
    assert result["descendant_drain_observed"] is True and result["timeout_drain_observed"] is True
    assert result["loaded_policy_byte_identity"] == result["runner_custody"] == "NO_VERIFICADO"
    assert result["release_authority"] is result["automatic_go"] is False
    assert result["provider_pre_post_match"] is True
    assert result["stage_observations"]["timeout"]=={"exit_code":137,"timed_out":True,"pipe_eof_observed":True,
        "timeout_identity_verified":True,"timeout_signal_sent":True,"timeout_pidfd_exit_observed":True}
    assert result["host_settings_unchanged_observed"] is True
    assert result["source_sha"] == SHA and result["source_tree"] == TREE
    assert result["workflow_sha256"] == WF and result["run_id"] == 1234
    assert "unconfined" not in json.dumps(result) and "bwrap//&unpriv_bwrap" not in json.dumps(result)


@pytest.mark.parametrize("stage,defect", [("transition","permission"),("transition","unknown_marker"),
    ("transition","overflow"),("drain","late"),("drain","linger"),("timeout","no_timeout"),
    ("timeout","no_eof"),("timeout","no_marker")])
def test_fixed_diagnostic_failures_cannot_promote(fixed,monkeypatch,stage,defect):
    seen=[]
    def fail_at(current,parent,ids):
        seen.append(current)
        good=execution(current)
        if current!=stage: return good
        if defect=="permission": return p.Execution(1,b"",b"bwrap: No permissions to create namespace\nRAW",False,True)
        if defect=="unknown_marker": return p.Execution(0,b"RAW",b"",False,True)
        if defect=="overflow": return p.Execution(0,None,None,False,True)
        if defect=="late": return p.Execution(0,good.stdout+b"LATE\n",b"",False,True)
        if defect=="linger": return p.Execution(-9,good.stdout,b"",True,False)
        if defect=="no_timeout": return p.Execution(0,good.stdout,b"",False,True)
        if defect=="no_eof": return p.Execution(-9,good.stdout,b"",True,False)
        return p.Execution(-9,b"",b"",True,True)
    monkeypatch.setattr(p,"execute_fixed",fail_at)
    result=p.observe(EXPECTED_ENV)
    assert seen[-1]==stage
    assert result["namespace_capability"] != "INERT_KERNEL_OBSERVED_ONLY"
    assert result["timeout_drain_observed"] is False
    assert result["release_authority"] is False and "RAW" not in json.dumps(result)


def test_pre_post_drift_stops_next_stage(fixed,monkeypatch):
    files,_=fixed
    seen=[]
    def drift(stage,parent,ids):
        seen.append(stage)
        files["/usr/bin/setpriv"]["sha256"]="d"*64
        return execution(stage)
    monkeypatch.setattr(p,"execute_fixed",drift)
    result=p.observe(EXPECTED_ENV)
    assert seen==["transition"]
    assert result["reason"]=="PROVIDER_IDENTITY"
    assert result["provider_pre_post_match"] is False
    assert result["host_settings_unchanged_observed"] is False
    assert result["namespace_capability"]=="NO_VERIFICADO"


def test_loaded_enforcement_required_but_global_list_can_be_unavailable(fixed,monkeypatch):
    run=p.apparmor._read_kernel
    monkeypatch.setattr(p.apparmor,"_read_kernel",lambda path,limit:
        b"bwrap (complain)\nunpriv_bwrap (enforce)\n" if path==p.apparmor.LOADED else run(path,limit))
    result=p.observe(EXPECTED_ENV)
    assert result["reason"]=="APPARMOR_STATE"
    assert result["namespace_execution_attempted"] is False


def test_terminal_cli_hold_and_no_untrusted_args(fixed,monkeypatch,capsys):
    monkeypatch.setattr(p,"execute_fixed",lambda stage,parent,ids:execution(stage))
    assert p.main([],EXPECTED_ENV)==79
    result=json.loads(capsys.readouterr().out)
    assert result["release_authority"] is False
    assert p.main(["secret-like"],EXPECTED_ENV)==79
    assert "secret-like" not in capsys.readouterr().out


def test_bounded_reader_synthetic_no_provider_execution():
    # Only this local, credential-free toy Python child; never bwrap.
    code = "import os; os.write(1,b'x'*5000); os.write(2,b'y'*5000)"
    result=p.run_bounded([sys.executable,"-I","-B","-c",code],timeout=2)
    assert result.stdout is None and result.stderr is None and result.eof
    code="import os,time;os.write(1,b'READY\\n');time.sleep(5)"
    result=p.run_bounded([sys.executable,"-I","-B","-c",code],timeout=0.4)
    assert result.timed_out and result.eof and result.stdout==b"READY\n" and result.code<0

def test_fixture_code_is_fixed_and_compiles_without_execution(fixed):
    for stage,code in p.STAGES.items():
        compile(code,"<inert-fixture-"+stage+">","exec")
    with pytest.raises(p.Hold):
        p.command("transition", {**PARENT,"pid":"pid:[0]"}, (1001,1001))
    with pytest.raises(p.Hold):
        p.command("transition", PARENT, (0,1001))


def test_mount_scope_cannot_be_expanded_even_if_helper_changes(fixed,monkeypatch):
    for mounts in (
        ["--ro-bind","/usr","/usr","--ro-bind","/home","/home"],
        ["--ro-bind","/usr","/usr","--bind","/lib","/lib"],
        ["--ro-bind","/usr","/usr","--symlink","/run","/lib"],
        ["--ro-bind","/usr","/usr","--ro-bind","/usr","/usr"],
    ):
        monkeypatch.setattr(p.namespace,"_runtime_mounts",lambda:([p.Path("/usr")],mounts))
        with pytest.raises(p.Hold,match="SYSTEM_MOUNTS"):
            p.command("transition",PARENT,(1001,1001))


def test_optional_strict_drain_stops_without_readable_host_setting(fixed,monkeypatch):
    monkeypatch.setattr(p,"host_userns_limit",lambda:None)
    stages=[]
    def run(stage,parent,ids):
        stages.append(stage)
        return execution(stage)
    monkeypatch.setattr(p,"execute_fixed",run)
    result=p.observe(EXPECTED_ENV)
    assert result["reason"]=="DRAIN_PRECONDITION" and stages==["transition"]
    assert result["loaded_enforcing_transition"]=="OBSERVED"
    assert result["namespace_capability"]=="NO_VERIFICADO"
    assert result["host_settings_unchanged_observed"] is False
    assert not result["descendant_drain_observed"] and not result["release_authority"]


def test_host_setting_drift_within_probe_never_accepts_observation(fixed,monkeypatch):
    limit=[100]
    monkeypatch.setattr(p,"host_userns_limit",lambda:limit[0])
    stages=[]
    def drift(stage,parent,ids):
        stages.append(stage)
        limit[0]+=1
        return execution(stage)
    monkeypatch.setattr(p,"execute_fixed",drift)
    result=p.observe(EXPECTED_ENV)
    assert stages==["transition"] and result["reason"]=="PROVIDER_IDENTITY"
    assert result["loaded_enforcing_transition"]=="NO_VERIFICADO"
    assert result["host_settings_unchanged_observed"] is False


def test_stateless_cli_only_accepts_no_arguments_and_no_authority():
    assert p.BOARD["loaded_policy_byte_identity"]=="NO_VERIFICADO"
    for flag in ("runtime_authority","artifact_admission","release_authority","automatic_go"):
        assert p.BOARD[flag] is False


# The workflow belongs to the next reviewed source successor, not current
# release/predeploy admission. Its exact contract is validated independently
# here; the enclosing catalogue/plan pins still require integrator review.
WORKFLOW_GATE = ("github.repository == 'mbalbo2023/Porota-trading' && "
    "github.repository_id == '1338680554' && github.ref == 'refs/heads/main' && "
    "github.ref_protected == true && github.event_name == 'workflow_dispatch' && "
    "github.actor == 'mbalbo2023' && github.actor_id == '151845499' && "
    "github.triggering_actor == 'mbalbo2023' && github.run_attempt == 1")
CHECKOUT_RUN = r'''set -Eeuo pipefail
umask 077
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$(pwd -P)" = "$GITHUB_WORKSPACE"
[[ "$GITHUB_SHA" =~ ^[a-f0-9]{40}$ ]]
test -z "$( /usr/bin/find . -mindepth 1 -maxdepth 1 -print -quit )"
git_clean=(/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8
  GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0
  /usr/bin/git -c core.hooksPath=/dev/null -c credential.helper= -c http.followRedirects=false)
"${git_clean[@]}" init -q --template= .
"${git_clean[@]}" fetch -q --no-tags --depth=1 --no-recurse-submodules --no-auto-maintenance -- https://github.com/mbalbo2023/Porota-trading.git "$GITHUB_SHA"
"${git_clean[@]}" checkout -q --detach --no-recurse-submodules "$GITHUB_SHA"
test "$("${git_clean[@]}" rev-parse HEAD)" = "$GITHUB_SHA"
test -z "$("${git_clean[@]}" status --porcelain --untracked-files=all --ignored=matching)"
'''
PROBE_RUN = r'''set -Eeuo pipefail
/usr/bin/env -i LC_ALL=C.UTF-8 \
  GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \
  RUNNER_OS="$RUNNER_OS" RUNNER_ARCH="$RUNNER_ARCH" \
  GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REPOSITORY_ID="$GITHUB_REPOSITORY_ID" \
  GITHUB_REF="$GITHUB_REF" GITHUB_REF_PROTECTED="$GITHUB_REF_PROTECTED" \
  GITHUB_ACTOR="$GITHUB_ACTOR" GITHUB_ACTOR_ID="$GITHUB_ACTOR_ID" \
  GITHUB_TRIGGERING_ACTOR="$GITHUB_TRIGGERING_ACTOR" GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" \
  GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
  GITHUB_SHA="$GITHUB_SHA" GITHUB_WORKFLOW_SHA="$GITHUB_WORKFLOW_SHA" \
  GITHUB_WORKFLOW_REF="$GITHUB_WORKFLOW_REF" GITHUB_JOB="$GITHUB_JOB" \
  ImageOS="${ImageOS:-}" ImageVersion="${ImageVersion:-}" \
  /usr/bin/python3.14 -B -E -s -S -m scripts.rc6_provider_direct_namespace_observation
'''


def assert_workflow_contract(doc):
    expected={"name":"RC6 provider direct namespace observation only (HOLD)",
        "on":{"workflow_dispatch":{}},"permissions":{},"jobs":{
        p.JOB:{"name":"Inert provider-pinned runner diagnostic (HOLD)",
            "runs-on":"ubuntu-26.04","timeout-minutes":5,"permissions":{},
            "steps":[
                {"name":"Reject any non-owner or unprotected main context",
                 "if":"${{ !("+WORKFLOW_GATE+") }}","shell":"bash","run":"exit 79"},
                {"name":"Fetch exact public protected-main source without credentials",
                 "timeout-minutes":2,"shell":"bash","run":CHECKOUT_RUN},
                {"name":"Observe inert direct Bubblewrap namespaces only",
                 "timeout-minutes":2,"shell":"bash","run":PROBE_RUN},
                {"name":"Terminal HOLD, never release authority","if":"${{ always() }}",
                 "shell":"bash","run":"exit 79"},
            ]}}}
    assert doc==expected
    # The explicit env -i allowlist MUST remain consistent with the helper.
    names=set(re.findall(r'\b([A-Za-z_][A-Za-z0-9_]*)=',PROBE_RUN))
    assert names==set(p.CONTEXT)|{"GITHUB_RUN_ID","GITHUB_SHA","GITHUB_WORKFLOW_SHA","LC_ALL"}
    assert names<=p.ENV_KEYS


def test_workflow_exact_public_credential_free_held_contract():
    from scripts import rc6_workflow_authority_guard as guard
    doc=guard._yaml(p.ROOT/p.WORKFLOW_PATH)
    assert_workflow_contract(doc)


@pytest.mark.parametrize("defect",["push","arbitrary_input","write","job_contents","job_environment","secret",
    "token","artifact","deploy_mutex","owner","ref","attempt","step_bypass","command","terminal","no_hold",
    "runner","remote","git_credential","mount","extra_env"])
def test_workflow_contract_rejects_scope_escape(defect):
    from scripts import rc6_workflow_authority_guard as guard
    doc=guard._yaml(p.ROOT/p.WORKFLOW_PATH)
    job=doc["jobs"][p.JOB]
    steps=job["steps"]
    if defect=="push":doc["on"]["push"]={}
    if defect=="arbitrary_input":doc["on"]["workflow_dispatch"]["inputs"]={"payload":{}}
    if defect=="write":doc["permissions"]={"contents":"write"}
    if defect=="job_contents":job["permissions"]={"contents":"read"}
    if defect=="job_environment":job["environment"]="production"
    if defect=="secret":steps[2]["env"]={"DO_SSH_KEY":"${{ secrets.DO_SSH_KEY }}"}
    if defect=="token":steps[2]["env"]={"GH_TOKEN":"${{ github.token }}"}
    if defect=="artifact":steps.insert(3,{"uses":"actions/upload-artifact@v4"})
    if defect=="deploy_mutex":doc["concurrency"]={"group":"rc6-unified-paper-deploy","cancel-in-progress":False}
    if defect=="owner":steps[0]["if"]=steps[0]["if"].replace("github.actor == 'mbalbo2023'","true")
    if defect=="ref":steps[0]["if"]=steps[0]["if"].replace("github.ref_protected == true","true")
    if defect=="attempt":steps[0]["if"]=steps[0]["if"].replace("github.run_attempt == 1","true")
    if defect=="step_bypass":steps[2]["if"]="${{ always() }}"
    if defect=="command":steps[2]["run"]+="sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0\n"
    if defect=="terminal":steps[3]["run"]="exit 0"
    if defect=="no_hold":steps.pop()
    if defect=="runner":job["runs-on"]="ubuntu-latest"
    if defect=="remote":steps[1]["run"]=steps[1]["run"].replace("mbalbo2023/Porota-trading","other/repo")
    if defect=="git_credential":steps[1]["run"]=steps[1]["run"].replace(" -c credential.helper=","")
    if defect=="mount":steps[2]["run"]+="bwrap --bind / / /bin/true\n"
    if defect=="extra_env":steps[2]["run"]=steps[2]["run"].replace("LC_ALL=C.UTF-8","LC_ALL=C.UTF-8 LD_PRELOAD=synthetic")
    with pytest.raises(AssertionError):
        assert_workflow_contract(doc)


def test_timeout_launcher_kill_is_not_namespace_drain_even_with_eof():
    old = p.Execution(-9, p.STRICT_MARKER+p.DAEMON_MARKER,b"",True,True)
    assert p.result_category("timeout", old) == "TIMEOUT_DRAIN_UNVERIFIED"


def test_escaped_session_keeps_pipe_open_after_launcher_group_kill(monkeypatch):
    # Toy direct child self-terminates on its own after the bounded observation.
    # No bwrap, actual namespace, process scan or host PID signal.
    import time
    monkeypatch.setattr(p,"CLEANUP_TIMEOUT",0.2)
    code = ("import os,time\n"
            "if os.fork()==0:\n"
            " os.setsid(); os.write(1,b'READY\\n'); time.sleep(0.8); os._exit(0)\n"
            "time.sleep(0.8)\n")
    try:
        result=p.run_bounded([sys.executable,"-I","-B","-c",code],timeout=0.15)
        assert result.timed_out and result.code < 0 and not result.eof
        assert result.stdout == b"READY\n"
    finally:
        time.sleep(0.85)


@pytest.mark.parametrize("raw", [b"", b"{}", b'{"child-pid":true,"pid-namespace":1}',
    b'{"child-pid":7,"child-pid":8,"pid-namespace":1}',
    b'{"child-pid":7,"pid-namespace":"8"}', b'{"child-pid":7,"pid-namespace":0}',
    b'{"child-pid":7,"pid-namespace":8}{"child-pid":8}',
    b'{"child-pid":7,"pid-namespace":8,"other":NaN}', b"x"*(p.MAX_OUTPUT+1)])
def test_info_document_rejects_ambiguous_or_unbounded_identity(raw):
    with pytest.raises((p.Hold,ValueError)):
        p._info_document(raw)


@pytest.mark.parametrize("defect", ["parent","start","uid","host_pidns","pid_not_one","recycled","monitor_drift",
                                     "monitor_reaped","status_namespace","pidfd_ready"])
def test_namespace_identity_defect_never_signals(monkeypatch,defect):
    from dataclasses import replace
    import os
    monitor=p.ProcessIdentity(111,os.getpid(),100,(os.getuid(),)*4,(111,),"pid:[100]")
    child=p.ProcessIdentity(112,111,101,monitor.uid,(112,1),"pid:[101]")
    initial_monitor,initial_child=monitor,child
    if defect=="parent": child=replace(child,ppid=99)
    elif defect=="start": child=replace(child,start_ticks=99)
    elif defect=="uid": child=replace(child,uid=(998,)*4)
    elif defect=="host_pidns": child=replace(child,pid_namespace=monitor.pid_namespace)
    elif defect=="pid_not_one": child=replace(child,nspid=(112,2))
    elif defect=="monitor_drift": monitor=replace(monitor,start_ticks=101)
    elif defect=="status_namespace": child=replace(child,pid_namespace="pid:[102]")
    class Monitor:
        pid=111
        def poll(self): return 0 if defect=="monitor_reaped" else None
    counts={111:0,112:0}
    def identity(pid):
        counts[pid]+=1
        if pid==111:return monitor
        if defect=="recycled" and counts[pid]>1:return replace(initial_child,start_ticks=102)
        return child
    monkeypatch.setattr(p,"_proc_identity",identity)
    r,w=os.pipe()
    opened=[]
    def open_fd(pid,flags):
        assert pid==112 and flags==0
        fd=os.dup(r)
        opened.append(fd)
        return fd
    monkeypatch.setattr(p.os,"pidfd_open",open_fd)
    monkeypatch.setattr(p,"_pidfd_ready",lambda fd: defect=="pidfd_ready")
    sent=[]
    monkeypatch.setattr(p.signal,"pidfd_send_signal",lambda *args: sent.append(args))
    try:
        with pytest.raises(p.Hold):
            p._bind_namespace_target(b'{"child-pid":112,"pid-namespace":101}',Monitor(),initial_monitor,{"pid":"pid:[100]"})
        assert not sent
        for fd in opened:
            with pytest.raises(OSError): os.fstat(fd)
    finally:
        os.close(r);os.close(w)


def test_pidfd_signal_rechecks_original_child_start_and_monitor(monkeypatch):
    from dataclasses import replace
    import os
    monitor=p.ProcessIdentity(111,os.getpid(),100,(os.getuid(),)*4,(111,),"pid:[100]")
    child=p.ProcessIdentity(112,111,101,monitor.uid,(112,1),"pid:[101]")
    class Monitor:
        pid=111
        def poll(self): return None
    now={111:monitor,112:child}
    monkeypatch.setattr(p,"_proc_identity",lambda pid:now[pid])
    monkeypatch.setattr(p,"_pidfd_ready",lambda fd:False)
    sent=[]
    monkeypatch.setattr(p.signal,"pidfd_send_signal",lambda *args:sent.append(args))
    target=p.NamespaceTarget(123,child,monitor)
    p._signal_namespace_target(target,Monitor(),{"pid":"pid:[100]"})
    assert sent==[(123,p.signal.SIGKILL,None,0)]
    now[112]=replace(child,start_ticks=999)
    with pytest.raises(p.Hold):
        p._signal_namespace_target(target,Monitor(),{"pid":"pid:[100]"})
    assert len(sent)==1


@pytest.mark.skipif(not hasattr(p.os,"pidfd_open") or not hasattr(p.signal,"pidfd_send_signal"),
                    reason="local kernel/Python lacks pidfd support")
def test_hermetic_owned_child_pidfd_drains_detached_session(monkeypatch):
    # Real local pidfd signal, but only a toy owned direct child with a
    # self-terminating fallback. Mock namespace identity only (no namespace,
    # actual bwrap, provider, credentials, arbitrary PID or process scan).
    from dataclasses import replace
    import os
    import subprocess
    import time
    real_spawn=subprocess.Popen
    real_identity=p._proc_identity
    monitor_pid=[]
    parent_ns=os.readlink("/proc/self/ns/pid")
    synthetic_ns=99999999999
    assert parent_ns!=f"pid:[{synthetic_ns}]"
    # The mock bwrap monitor reports exactly its own direct-child identity
    # from the parent side of fork. Child creates another session and retains
    # the stdout pipe. It self-terminates if signalling fails.
    code=("import os,time,json,sys\n"
          "fd=int(sys.argv[1]); ns=int(sys.argv[2]); child=os.fork()\n"
          "if child==0:\n"
          " os.close(fd); os.setsid(); os.write(1,b'READY\\n'); time.sleep(1.5); os._exit(0)\n"
          "os.write(fd,json.dumps({'child-pid':child,'pid-namespace':ns}).encode()); os.close(fd)\n"
          "_,status=os.waitpid(child,0); sys.exit(128+os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status))\n")
    def spawn(argv,**kw):
        assert argv[:2]==["/usr/bin/bwrap","--info-fd"] and kw["pass_fds"]==(int(argv[2]),)
        proc=real_spawn([sys.executable,"-I","-B","-c",code,argv[2],str(synthetic_ns)],**kw)
        monitor_pid.append(proc.pid)
        return proc
    def identity(pid):
        actual=real_identity(pid)
        if monitor_pid and actual.ppid==monitor_pid[0]:
            return replace(actual,nspid=(pid,1),pid_namespace=f"pid:[{synthetic_ns}]")
        return actual
    monkeypatch.setattr(p.subprocess,"Popen",spawn)
    monkeypatch.setattr(p,"_proc_identity",identity)
    monkeypatch.setattr(p,"CLEANUP_TIMEOUT",0.6)
    result=p.run_bounded(["/usr/bin/bwrap","fixed-fixture-only"],timeout=0.35,
                         namespace_parent={"pid":parent_ns})
    try:
        assert result.code==137 and result.timed_out and result.eof
        assert result.stdout==b"READY\n" and result.stderr==b""
        assert result.timeout_identity_verified and result.timeout_signal_sent and result.timeout_pidfd_exit_observed
    finally:
        if not result.eof:
            time.sleep(1.6)


@pytest.mark.parametrize("proof", [(False,True,True),(True,False,True),(True,True,False)])
def test_137_and_eof_without_full_pidfd_proof_stays_hold(proof):
    result=p.Execution(137,p.STRICT_MARKER+p.DAEMON_MARKER,b"",True,True,*proof)
    assert p.result_category("timeout",result)=="TIMEOUT_DRAIN_UNVERIFIED"

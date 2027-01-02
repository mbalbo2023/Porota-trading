"""Exact historical replay + current successor routing for existing source CI.

No release authority. The trusted caller must be the reviewed source CI, not
candidate-supplied evidence. This is test routing, not cryptographic protection
from malicious Python inside a test process. Existing complete CI and source
review remain necessary. A role is a test profile, not a new identity.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from scripts import rc6_a14_phase_capture_plugin as phase

HISTORY = "22937d5d15ad3b5c02784cc2e286f34785234cf1"
TREE = "6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
PLAN = "ops/policy/rc6-a14-historical-current-route-intent.json"
PLAN_SHA256 = "c91bab406887509f2c902487f806c9e2197fc56be7deaafc59d995028e2161b7"
CENSUSES = {"control": (503, "6721f6767320f2f0d3e161ef897ab794d1055d6d75d152b42ec04a7a226e281c"),
            "product": (659, "522ace782cb6038503e241dbb80977e9e19ceede252893b8f3edd777cc8a8956")}
COUNTS = {"control": 258, "product": 353}
P1_REQUIRED = frozenset(('tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_actual_deploy_orders_both_inode_gates_around_load_before_mapping', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_actual_host_binds_policy_before_any_host_mutation', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_actual_marker_publication_keeps_release_manifest_and_paper_guards', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_policy_is_the_source_and_guard_uses_available_not_total_free', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_release_policy_must_match_manifest_exact_bytes_and_size', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_rootless_guard_measures_actual_filesystem_and_fails_closed', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_stage_accepts_exact_floor_preserving_byte_gate', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_stage_blocks_low_available_inodes_despite_ample_bytes_and_ffree', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_stage_only_mode_checks_actual_staging_not_store', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_stage_unknown_inodes_unusable', 'tests/test_rc6_canonical_inode_reserve.py::CanonicalInodeReserveTest::test_unrelated_checkout_cannot_choose_policy_or_connect'))
ROOT = Path(__file__).resolve().parents[1]
class Hold(ValueError): pass

def need(ok, code):
    if not ok:
        raise Hold("A14_ROUTE_" + code)

def sha(raw): return hashlib.sha256(raw).hexdigest()

def parse_plan(raw):
    need(type(raw) is bytes and sha(raw) == PLAN_SHA256, "EXACT_INTENT_PIN")
    try:
        value = json.loads(raw)
        need(value["schema"] == "rc6.a14.historical-current-route-intent.v1" and
             value["historical_sha"] == HISTORY and value["historical_tree"] == TREE, "HISTORY")
        result = {role: {} for role in COUNTS}
        for role, (count, digest) in CENSUSES.items():
            row = value["historical_censuses"][role]
            need((row["count"],row["historical_census_sha256"],row["source_sha"],row["source_tree"])
                 == (count,digest,HISTORY,TREE), "CENSUS_PIN")
        for row in value["rows"]:
            r, old, current = row["role"], row["old_nodeid"], row["current_successor"]
            phase.valid_nodeid(old); phase.valid_nodeid(current)
            need(r in COUNTS and old not in result[r] and old != current and
                 phase.digest(old) == row["old_node_sha256"], "MAP")
            result[r][old] = current
        c,p=result["control"],result["product"]
        need({r:len(x) for r,x in result.items()} == COUNTS and len(set(c)|set(p)) == 354 and
             len(set(c)&set(p)) == 257 and all(c[n]==p[n] for n in set(c)&set(p)), "ROLE_GEOMETRY")
        all_map={**c,**p}
        need(len(set(all_map.values()))==354 and not set(all_map)&set(all_map.values()), "ONE_TO_ONE")
        return result
    except Hold: raise
    except (ValueError,KeyError,TypeError,AttributeError): raise Hold("A14_ROUTE_PLAN") from None

def _nodes(value):
    # Parent product collection can legitimately contain longer unrelated IDs.
    need(type(value) is list and 0<len(value)<=100000 and all(
         type(n) is str and 0<len(n.encode("utf-8"))<=65535 and n.isprintable()
         for n in value) and len(set(value))==len(value), "PARENT_COLLECTION")
    return set(value)

def project_current(nodes, mapping):
    """Pure set projection (not evidence or authorization). Preserve every neighbor."""
    parent=_nodes(nodes)
    old,current=set(mapping),set(mapping.values())
    need(bool(old) and len(old)==len(current) and not old&current and old|current<=parent, "CURRENT_COVERAGE")
    remaining=[n for n in nodes if n not in old]
    need(set(remaining)|old==parent and set(remaining)&old==set() and current<=set(remaining), "CURRENT_PROJECTION")
    return remaining

def check_history_census(role,nodes,mapping):
    expected=_nodes(nodes)
    need(role in CENSUSES and set(mapping)<=expected, "HISTORICAL_ROLE")
    count,digest=CENSUSES[role]
    census=[{"base":n.split("[",1)[0],"node_sha256":phase.digest(n)}
            for n in sorted(expected,key=phase.digest)]
    need(len(expected)==count and phase.digest(census)==digest, "HISTORICAL_CENSUS")
    return sorted(expected)

def verify_history_capture(role,raw,junit,process_exit,mapping):
    try:
        need(type(process_exit) is int and process_exit==0, "HISTORICAL_EXIT")
        observed=phase.read_capture(raw)
        nodes=check_history_census(role, observed["collected"],mapping)
        proof=phase.reduce_capture(raw,junit_raw=junit,expected_nodes=nodes,
                                  subprocess_exit=process_exit,historical=True)
        need(proof["node_census_sha256"]==CENSUSES[role][1], "HISTORY_PROOF")
        return {k:proof[k] for k in ("node_census_sha256","phase_sha256","subtests_sha256")}
    except Hold: raise
    except (ValueError,KeyError,TypeError,AttributeError): raise Hold("A14_ROUTE_HISTORY_CAPTURE") from None

def _git(root,*args):
    # Explicitly disable global/system Git configuration, inherited GIT_* and hooks.
    env={"PATH":"/usr/bin:/bin","HOME":"/nonexistent","LC_ALL":"C",
         "GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0"}
    return subprocess.check_output(["/usr/bin/git","-c","core.hooksPath=/dev/null",
          "-C",str(root),*args],env=env,stderr=subprocess.DEVNULL,timeout=90)

def _historical_identity(root):
    need(root.is_dir() and not root.is_symlink() and
         _git(root,"rev-parse","HEAD").strip()==HISTORY.encode() and
         _git(root,"rev-parse","HEAD^{tree}").strip()==TREE.encode() and
         not _git(root,"status","--porcelain","--untracked-files=all").strip(), "HISTORY_CHECKOUT")

def _read_private(path, maximum):
    import stat
    info=path.lstat()
    need(stat.S_ISREG(info.st_mode) and not path.is_symlink() and info.st_nlink==1 and
         0<info.st_size<=maximum, "PRIVATE_REPORT")
    return path.read_bytes()

def _replay_history(role,historical,mapping,scratch,env):
    """Actual same-profile historical subprocess. No role proof input accepted."""
    historical=Path(historical).absolute()
    _historical_identity(historical)
    modules=sorted({n.split("::",1)[0] for n in mapping})
    need(all((historical/m).is_file() and not (historical/m).is_symlink() for m in modules),
         "HISTORY_MODULES")
    # The repo itself is deliberately importable only in the child. The prior
    # native capture implementation is loaded from the reviewed current runner.
    with tempfile.TemporaryDirectory(prefix="a14h-",dir=scratch) as directory:
        d=Path(directory); capture=d/"c.json"; junit=d/"j.xml"
        plugin=Path(phase.__file__).resolve(strict=True)
        cmd=[sys.executable,"-I","-B","-c",
             "import importlib.util,sys;from pathlib import Path;"
             "p=Path(sys.argv.pop(1));o=Path(sys.argv.pop(1));root=sys.argv.pop(1);"
             "s=importlib.util.spec_from_file_location('a14_capture',p);m=importlib.util.module_from_spec(s);"
             "sys.modules[s.name]=m;s.loader.exec_module(m);sys.path.insert(0,root);"
             "import pytest;raise SystemExit(pytest.main(sys.argv[1:],plugins=[m.CapturePlugin(o)]))",
             str(plugin),str(capture),str(historical),"-q","-p","no:cacheprovider",
             "--junitxml="+str(junit),"--basetemp="+str(d/"t")]
        if role=="control":
            cmd.extend(["--rootdir",str(historical),"-c",str(historical/".github/control-ci-pytest.ini"),"--noconftest"])
        cmd.extend(modules)
        # No token, runner command file, git credential/SSH, pytest override,
        # arbitrary PYTHONPATH or inherited credentials in historical execution.
        allow=("PATH","HOME","LANG","LC_ALL","TZ","TMPDIR","RUNNER_TEMP","OMP_NUM_THREADS",
               "OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","XDG_CACHE_HOME","XDG_CONFIG_HOME",
               "XDG_RUNTIME_DIR","MPLCONFIGDIR","POROTA_MODE","POROTA_EXECUTION_MODE",
               "GITHUB_ACTIONS","RUNNER_ENVIRONMENT","GITHUB_REPOSITORY")
        clean={k:env[k] for k in allow if k in env}
        clean.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",PYTHONDONTWRITEBYTECODE="1",PYTHONNOUSERSITE="1",PYTHONHASHSEED="0")
        try:
            run=subprocess.run(cmd,cwd=historical,env=clean,stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=600,check=False)
            need(run.returncode==0,"HISTORY_EXECUTION_RED")
            proof=verify_history_capture(role,_read_private(capture,phase.MAX_JSON),
                                         _read_private(junit,phase.MAX_JUNIT),run.returncode,mapping)
            _historical_identity(historical)
            return proof
        except (OSError,subprocess.SubprocessError): raise Hold("A14_ROUTE_HISTORY_EXECUTION") from None

def replay_and_project(role, *, current_nodes, historical=None, prior_archive=None, scratch, reviewed_root, env):
    """Called by existing complete CI after collect, before routing exact IDs.

    The historical checkout must be the fixed previous reviewed source. No
    passed-in proof, approval flag, claimed census or skip list can activate it.
    Successful current *execution* is still required by the caller.
    """
    root=Path(reviewed_root).resolve(strict=True)
    need(role in COUNTS and ((historical is None)!=(prior_archive is None)), "HISTORY_SOURCE")
    if historical is not None:
        need(root!=Path(historical).resolve(strict=True), "ROLE_ROOTS")
    map_path=root/PLAN
    need(map_path.is_file() and not map_path.is_symlink(), "PLAN_PATH")
    mapping=parse_plan(map_path.read_bytes())[role]
    remaining=project_current(current_nodes,mapping)
    if prior_archive is not None:
        from scripts import rc6_a14_prior_archive as prior
        try:
            history=prior.verify_projection(role,_read_private(Path(prior_archive),2*1024*1024),mapping,CENSUSES[role])
        except (ValueError,OSError):
            raise Hold("A14_ROUTE_PRIOR_ARCHIVE_UNVERIFIED") from None
    else:
        history=_replay_history(role,historical,mapping,scratch,env)
    supplemental=None
    if role=="product":
        # The 353/258 parent route and archive projections remain immutable.
        # The fourth-party supplemental acquisition is a distinct exact seal.
        from scripts import rc6_a14_provisioner_supplement as provisioner
        need(prior_archive is not None,"SUPPLEMENT_ACQUISITION_REQUIRED")
        need(provisioner.OLD_NODE not in mapping and provisioner.NEW_NODE not in mapping.values(),
             "SUPPLEMENT_ROUTE_OVERLAP")
        remaining,supplemental=provisioner.project_one(
            remaining,Path(prior_archive).with_name(provisioner.ACQUIRED_MEMBER_NAME))
        need(P1_REQUIRED<=set(remaining), "P1_ELEVEN_MISSING")
    return remaining, {"schema":"rc6.a14.source-ci-route-observation.v1","role":role,
           "history_sha":HISTORY,"history_tree":TREE,"historical_count":CENSUSES[role][0],
           **history,**({"supplemental_provisioner":supplemental} if supplemental is not None else {}),
           "routed":len(mapping)+(supplemental is not None),"full_current":len(current_nodes),
           "current_selected":len(remaining),"route_plan_sha256":PLAN_SHA256,
           "current_execution_verified":False,"release_authority":False,"automatic_go":False}


def complete_current(proof, *, role, executed, prior_historical=0):
    """Mark current success only after the caller's actual exact JUnit quorum."""
    # Legacy base completion remains independently testable, but the active
    # source product receipt verifier requires the supplemental field below.
    extra=0
    if type(proof) is dict and "supplemental_provisioner" in proof:
        from scripts import rc6_a14_provisioner_supplement as provisioner
        need(role=="product" and phase.canonical(proof["supplemental_provisioner"])==
             phase.canonical(provisioner.acquired_receipt_fields()),"SUPPLEMENT_RECEIPT")
        extra=1
    need(type(proof) is dict and proof.get("schema")=="rc6.a14.source-ci-route-observation.v1"
         and proof.get("role")==role and role in COUNTS and
         proof.get("history_sha")==HISTORY and proof.get("history_tree")==TREE and
         proof.get("route_plan_sha256")==PLAN_SHA256 and proof.get("routed")==COUNTS[role]+extra and
         proof.get("historical_count")==CENSUSES[role][0] and
         proof.get("node_census_sha256")==CENSUSES[role][1] and
         proof.get("current_execution_verified") is False and
         proof.get("automatic_go") is proof.get("release_authority") is False and
         type(executed) is int and type(prior_historical) is int and
         prior_historical in ((0,95) if role=="control" else (0,)) and
         executed+prior_historical==proof.get("current_selected"),
         "CURRENT_EXECUTION_QUORUM")
    return {**proof,"current_execution_verified":True, "current_executed":executed,
            "prior_historical_executed":prior_historical}

def reviewed_archive(root, role, *, acquired=None, replay_root=None):
    """Exact acquired sanitized projection only; raw archives stay private."""
    root=Path(root)
    need(role in COUNTS,"ROLE")
    plan=root/PLAN
    if not plan.exists() and not plan.is_symlink():
        need(acquired is None and replay_root is None,"UNEXPECTED_HISTORY_INPUT")
        return None
    need(plan.is_file() and not plan.is_symlink(),"PLAN_PATH")
    parse_plan(plan.read_bytes())
    need((acquired is None)!=(replay_root is None),"REVIEWED_HISTORY_INPUT_REQUIRED")
    if replay_root is not None:
        return None
    archive=Path(acquired)
    need(archive.is_file() and not archive.is_symlink(),"REVIEWED_HISTORY_ARCHIVE_MISSING")
    from scripts import rc6_a14_prior_archive as prior
    from scripts import rc6_a14_prior_acquisition as acquisition
    data=_read_private(archive,2*1024*1024)
    need(sha(data)==acquisition.CERT_SHA,"REVIEWED_HISTORY_ARCHIVE_PIN")
    if role=="product":
        from scripts import rc6_a14_provisioner_supplement as provisioner
        provisioner.verify_acquired_member(archive.with_name(provisioner.ACQUIRED_MEMBER_NAME))
    return archive

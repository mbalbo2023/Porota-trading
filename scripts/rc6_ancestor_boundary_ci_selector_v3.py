"""Source-only same-run V3 historical/current test witness. No selector skip/GO.

Fixed checkout roles and complete pytest collection/execution accounting. This
producer is never a trusted remote receipt by itself. Canonical CI/source
custody, remote job/artifact provenance and exact coverage-equivalence gate
must be reviewed separately before delegating any old product/control test.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from scripts import rc6_ancestor_boundary_contract_v3 as actor
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as catalog
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as declarations

from scripts.rc6_ancestor_boundary_ci_constants_v3 import (
    MODULE, TEST, JOB, WORKFLOW, CURRENT_DIR, HISTORICAL_DIR, WITNESS_FILE,
    PREVIOUS_CI_SHA256, PREVIOUS_CI_SEMANTIC_SHA256, CHECKOUT, SETUP, UPLOAD,
    REFERENCE, FALSE_FIELDS, Hold, need, canonical, digest,
)
from scripts.rc6_ancestor_boundary_ci_workflow_contract_v3 import (
    workflow_job, extend_ci_workflow, project_previous_ci_bytes,
    project_previous_ci, verify_ci_extension,
)
CURRENT_PATHS = tuple(sorted(catalog.CURRENT_V3_TEST_PATHS | {TEST}))
HISTORICAL_PATHS = tuple(sorted(catalog.LEGACY_V2_TEST_PATHS))
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
BRANCH = re.compile(r"[A-Za-z0-9_./-]{1,200}\Z")
MODULE_RE = re.compile(r"tests/test_[A-Za-z0-9_]+[.]py\Z")
MAX_REPORT = 8 * 1024 * 1024
MAX_NODES = 10000
HOST_ALIASES = ("DO_HOST","DO_USER","DO_SSH_KEY","DO_KNOWN_HOSTS","RC6_PRODUCTION_HOST",
                "RC6_PRODUCTION_USER","RC6_PRODUCTION_SSH_KEY","RC6_PRODUCTION_KNOWN_HOSTS",
                "RC6_EXPECTED_DO_ID","RC6_EXPECTED_DO_REGION","RC6_PRODUCTION_EXPECTED_DO_ID",
                "RC6_PRODUCTION_EXPECTED_DO_REGION")

# No arbitrary exception text, traceback, report body, nodeid, path or
# credentials. Partition markers are finite labels only, never receipts.
_PUBLIC_HOLD_REASONS=frozenset((
    'AGGREGATE_MARKER',
    'BRANCH',
    'CHECKOUT_DIR',
    'CHECKOUT_DIRTY',
    'CHECKOUT_ROLE',
    'CI_DEPENDENCY_DRIFT',
    'CI_EXTENSION_DRIFT',
    'CI_EXTENSION_SHAPE',
    'CI_JOB_DRIFT',
    'CI_OLD_RAW_PIN',
    'CI_RAW_AGGREGATE',
    'CI_RAW_BOUND',
    'CI_RAW_ENV',
    'CI_RAW_JOB',
    'CI_RAW_NEEDS',
    'COLLECTION_QUORUM',
    'CONTEXT',
    'CONTROL_TEST_CONFIG',
    'CURRENT_CHECKOUT_DRIFT',
    'CURRENT_SOURCE',
    'DECLARATION_SCOPE',
    'DIAGNOSTIC_JOB_DRIFT',
    'DIAGNOSTIC_JOB_EXISTS',
    'EXECUTION_RED',
    'EXTRA_MODULE',
    'GIT_BOUND',
    'HISTORICAL_CHECKOUT_DRIFT',
    'HISTORICAL_FIXTURE_DRIFT',
    'HISTORICAL_SOURCE',
    'IDENTITY',
    'JOB_EXISTS',
    'MISSING_MODULE',
    'MODULE_SET',
    'NODE',
    'NODE_SCOPE',
    'PARTITION_RED',
    'PHASE_COUNT',
    'PHASE_RED',
    'PHASE_SET',
    'PREVIOUS_CI_PIN',
    'PULL_REF',
    'PUSH_REF',
    'REPORT_CUSTODY',
    'REPORT_DRIFT',
    'REPORT_DUPLICATE_KEY',
    'REPORT_SHAPE',
    'RUNNER_OUTPUT',
    'RUN_COORDINATE',
    'SELECTOR_SOURCE_PIN',
    'SUMMARY_QUORUM',
    'SUMMARY_SHAPE',
    'UNEXPECTED_CREDENTIAL',
    'WITNESS',
    'WITNESS_BINDING',
    'WORKFLOW_REF',
    'WORKFLOW_SHA',
    'GIT_UNVERIFIED',
    'PARTITION_UNVERIFIED',
    'PYTEST_TEST_RED',
    'PYTEST_COLLECTION_RED',
    'PYTEST_INTERNAL_RED',
    'PYTEST_USAGE_RED',
    'PYTEST_NO_TESTS',
))
class PartitionHold(Hold):
    def __init__(self,failed):
        super().__init__("V3_CI_SELECTOR_PARTITION_RED")
        self.failed=tuple(failed)


def safe_reason(exc):
    value=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
    prefix="V3_CI_SELECTOR_"
    if type(exc) is Hold and value and value.startswith(prefix):
        code=value[len(prefix):]
        if code in _PUBLIC_HOLD_REASONS:return code
    return "UNEXPECTED"


def hold_marker(exc):
    marker="V3_CI_SELECTOR_HOLD"
    if type(exc) is PartitionHold:
        pairs=exc.failed
        if (type(pairs) is tuple and 0<len(pairs)<=2
                and all(type(p) is tuple and len(p)==2 and type(p[0]) is str
                        and p[0] in ("historical","current") and type(p[1]) is str
                        and p[1] in _PUBLIC_HOLD_REASONS|{"UNEXPECTED"} for p in pairs)
                and len({p[0] for p in pairs})==len(pairs)):
            return marker+"|stage=PARTITION|"+"|".join(role+"="+reason for role,reason in pairs)
    return marker+"|stage=RUNNER|reason="+safe_reason(exc)

def positive(value): return type(value) is int and 0 < value < 2**63
def sha(value): return type(value) is str and SHA40.fullmatch(value) and value != "0"*40

def exact_plan():
    return {"schema":"rc6.v3-ci-selector-scope.v2","workflow":WORKFLOW,"job":JOB,
        "legacy_source_sha":actor.BASE_SOURCE,"legacy_source_tree":actor.BASE_TREE,
        "legacy_modules":list(HISTORICAL_PATHS),"current_modules":list(CURRENT_PATHS),
        "previous_ci_raw_sha256":PREVIOUS_CI_SHA256,"previous_ci_semantic_sha256":PREVIOUS_CI_SEMANTIC_SHA256,
        "coverage":"ALL_PINNED_DECLARATIONS_AND_COLLECTED_NODES_EXECUTED_ZERO_SKIPS_NO_DESELECTION",
        "declaration_quorum_schema":"rc6.v3-declaration-quorum.v2",
        "selector_identity_source_sha256":{catalog.IDENTITY_MODULE:catalog.IDENTITY_SHA256,
            catalog.REST_DEPENDENCY_MODULE:catalog.REST_DEPENDENCY_SHA256},
        "route_diagnostics":"ADDITIVE_OBSERVATION_ONLY_NOT_AGGREGATE",
        "legacy_product_coverage_change":"NOT_ADMITTED", "same_run_witness_required":True,
        **dict.fromkeys(FALSE_FIELDS,False)}


def module_of(node):
    need(type(node) is str and 0 < len(node) <= 4096 and all(ord(c)>=32 and c!="\x7f" for c in node), "NODE")
    path, sep, name = node.partition("::")
    need(sep=="::" and bool(name) and MODULE_RE.fullmatch(path),"NODE_SCOPE")
    return path


def summarize_partition(report, expected_modules, *, sources, pins):
    """Input is private raw pytest accounting; output only sanitized digests/counts."""
    need(type(expected_modules) in (list,tuple) and list(expected_modules) in (list(HISTORICAL_PATHS),list(CURRENT_PATHS)), "MODULE_SET")
    need(type(report) is dict and set(report)=={"schema","collected","selected","phases","deselected","collect_errors","log_failures","exit_code"}
        and report["schema"]=="rc6.v3-pytest-accounting.v1", "REPORT_SHAPE")
    need(all(type(report[k]) is int and report[k]==0 for k in ("deselected","collect_errors","log_failures","exit_code")), "EXECUTION_RED")
    collected, selected, phases = report["collected"],report["selected"],report["phases"]
    need(type(collected) is list and type(selected) is list and 0<len(collected)<=MAX_NODES
         and all(type(n) is str for n in collected+selected) and collected==selected
         and len(set(collected))==len(collected), "COLLECTION_QUORUM")
    modules = {path:0 for path in expected_modules}
    for node in collected:
        path=module_of(node)
        need(path in modules,"EXTRA_MODULE")
        modules[path]+=1
    need(all(positive(v) for v in modules.values()),"MISSING_MODULE")
    need(type(phases) is list and len(phases)==3*len(collected),"PHASE_COUNT")
    wanted={(node,phase) for node in collected for phase in ("setup","call","teardown")}
    seen=set()
    for entry in phases:
        need(type(entry) is list and len(entry)==4 and type(entry[0]) is str and type(entry[1]) is str
             and entry[2]=="passed" and entry[3] is False,"PHASE_RED")
        key=(entry[0],entry[1]);need(key in wanted and key not in seen,"PHASE_SET");seen.add(key)
    need(seen==wanted,"PHASE_SET")
    need(type(pins) is dict and set(pins)==set(expected_modules), "DECLARATION_SCOPE")
    quorum=declarations.verify_declarations(collected, selected, sources=sources, pins=pins)
    # Never return raw node IDs, pytest names/parameters or failure detail.
    return {"modules":modules,"collected":len(collected),"executed":len(collected),"skipped":0,"deselected":0,
        "collection_sha256":digest(collected),"execution_sha256":digest(sorted(phases)),"declaration_quorum":quorum}


def identity(env, *, current_sha, current_tree):
    # Environment is source-run context, not independently authenticated REST.
    fixed={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","GITHUB_REPOSITORY":"mbalbo2023/Porota-trading",
           "GITHUB_REPOSITORY_ID":"1338680554","GITHUB_JOB":JOB,"EXPECTED_CANDIDATE_SHA":current_sha}
    need(all(env.get(k)==v for k,v in fixed.items()) and env.get("GITHUB_EVENT_NAME") in ("push","pull_request")
         and sha(current_sha) and sha(current_tree),"CONTEXT")
    need(not any(env.get(k) for k in HOST_ALIASES+("GITHUB_TOKEN","GH_TOKEN")),"UNEXPECTED_CREDENTIAL")
    ref=env.get("GITHUB_WORKFLOW_REF")
    need(type(ref) is str and ref.startswith("mbalbo2023/Porota-trading/"+WORKFLOW+"@refs/")
         and "\n" not in ref and "\r" not in ref,"WORKFLOW_REF")
    event=env["GITHUB_EVENT_NAME"]; workflow_sha=env.get("GITHUB_WORKFLOW_SHA"); event_sha=env.get("GITHUB_SHA")
    need(sha(workflow_sha) and workflow_sha==event_sha,"WORKFLOW_SHA")
    branch=env.get("GITHUB_HEAD_REF") if event=="pull_request" else env.get("GITHUB_REF_NAME")
    need(type(branch) is str and BRANCH.fullmatch(branch) and ".." not in branch,"BRANCH")
    pull=0
    if event=="pull_request":
        match=re.fullmatch(r"refs/pull/([1-9][0-9]{0,9})/merge",env.get("GITHUB_REF",""))
        need(match is not None and ref.endswith("@"+match.group(0)),"PULL_REF")
        pull=int(match.group(1))
    else:
        need(branch=="main" and env.get("GITHUB_REF")=="refs/heads/main" and ref.endswith("@refs/heads/main") and workflow_sha==current_sha,"PUSH_REF")
    def integer(k):
        v=env.get(k);need(type(v) is str and 0<len(v)<=19 and v.isascii() and v.isdecimal(),"RUN_COORDINATE")
        n=int(v);need(positive(n) and str(n)==v,"RUN_COORDINATE");return n
    return {"repository":"mbalbo2023/Porota-trading","repository_id":1338680554,"workflow":WORKFLOW,"job":JOB,
            "candidate_sha":current_sha,"candidate_tree":current_tree,"workflow_sha":workflow_sha,
            "event":event,"head_branch":branch,"pull_number":pull,"run_id":integer("GITHUB_RUN_ID"),
            "run_attempt":integer("GITHUB_RUN_ATTEMPT")}


def validate_identity(expected):
    need(type(expected) is dict and set(expected)=={"repository","repository_id","workflow","job","candidate_sha","candidate_tree","workflow_sha","event","head_branch","pull_number","run_id","run_attempt"}
         and expected["repository"]=="mbalbo2023/Porota-trading" and type(expected["repository_id"]) is int and expected["repository_id"]==1338680554
         and expected["workflow"]==WORKFLOW and expected["job"]==JOB and sha(expected["candidate_sha"]) and sha(expected["candidate_tree"])
         and sha(expected["workflow_sha"]) and type(expected["head_branch"]) is str and BRANCH.fullmatch(expected["head_branch"])
         and ".." not in expected["head_branch"] and ((expected["event"]=="push" and expected["head_branch"]=="main"
         and expected["workflow_sha"]==expected["candidate_sha"] and type(expected["pull_number"]) is int and expected["pull_number"]==0)
         or (expected["event"]=="pull_request" and positive(expected["pull_number"]) and expected["pull_number"]<10**10))
         and positive(expected["run_id"]) and positive(expected["run_attempt"]),"IDENTITY")


def _summary(summary, paths, *, sources, pins):
    need(type(summary) is dict and set(summary)=={"modules","collected","executed","skipped","deselected","collection_sha256","execution_sha256","declaration_quorum"},"SUMMARY_SHAPE")
    modules=summary["modules"]
    need(type(modules) is dict and set(modules)==set(paths) and all(positive(x) for x in modules.values())
         and positive(summary["collected"]) and type(summary["executed"]) is int and summary["executed"]==summary["collected"]==sum(modules.values())
         and all(type(summary[k]) is int and summary[k]==0 for k in ("skipped","deselected"))
         and all(actor.hex_digest(summary[k]) for k in ("collection_sha256","execution_sha256")),"SUMMARY_QUORUM")
    need(type(pins) is dict and set(pins)==set(paths), "DECLARATION_SCOPE")
    declarations.verify_summary(summary["declaration_quorum"],sources=sources,pins=pins,module_nodes=modules,
         collection_sha256=summary["collection_sha256"])


def exact_partition_pins(manifest, *, verification,a14_transition=None):
    """Independent reviewed custody; no witness or report-supplied pins."""
    row, actor_row, _, prior = catalog.validate_row(manifest, **verification)
    merged={**actor_row["new_files_sha256"],**row["new_files_sha256"]}
    from scripts import rc6_a14_guard_transition as a14
    current=a14.effective({p:merged[p] for p in CURRENT_PATHS},a14_transition)
    historical=catalog.legacy_fixture_pins(prior)
    need(set(current)==set(CURRENT_PATHS) and set(historical)==set(HISTORICAL_PATHS), "DECLARATION_SCOPE")
    return {"historical":historical,"current":current}


def read_partition_sources(root, pins):
    return {p:catalog._source_bytes(root,p,frozenset(pins)) for p in pins}


def witness(expected, historical, current, *, sources, pins):
    validate_identity(expected)
    need(type(sources) is dict and set(sources)=={"historical","current"}
         and type(pins) is dict and set(pins)==set(sources), "DECLARATION_SCOPE")
    _summary(historical,HISTORICAL_PATHS,sources=sources["historical"],pins=pins["historical"])
    _summary(current,CURRENT_PATHS,sources=sources["current"],pins=pins["current"])
    return {"schema":"rc6.v3-ci-selector-witness.v2","state":"SOURCE_FIXTURE_EXECUTION_MATCH_ONLY",
        "identity":deepcopy(expected),"plan_sha256":digest(exact_plan()),
        "historical_source_sha":actor.BASE_SOURCE,"historical_source_tree":actor.BASE_TREE,
        "historical":deepcopy(historical),"current":deepcopy(current),"provenance":"REMOTE_REST_WITNESS_REQUIRED",
        "runtime":"NO_VERIFICADO",**dict.fromkeys(FALSE_FIELDS,False)}


def verify_witness(value, *, expected, manifest, verification, sources):
    """Re-derive exact source declarations from independent custody; not REST auth."""
    need(type(value) is dict and type(value.get("historical")) is dict and type(value.get("current")) is dict,"WITNESS")
    from scripts import rc6_a14_guard_transition as a14
    transition=a14.selector_transition(sources)
    need(canonical(value)==canonical(witness(expected,value["historical"],value["current"],sources=sources,
         pins=exact_partition_pins(manifest,verification=verification,a14_transition=transition))),"WITNESS_BINDING")
    return {"state":"WITNESS_PINNED_DECLARATIONS_MATCH_ONLY","runtime":"NO_VERIFICADO",**dict.fromkeys(FALSE_FIELDS,False)}


# Private runner-local pytest plugin. It never imports candidate modules into
# the historical checkout: only this fixed accounting plugin is on PYTHONPATH.
# Pytest 9.1.1 invokes makereport for each native unittest subtest.
# Use exact parent TestReport log events only; SubtestReport can add red
# evidence but cannot multiply/substitute the three parent phases.
PLUGIN = r'''
import json, os
from _pytest.reports import TestReport
from _pytest.subtests import SubtestReport
_collected=[]; _selected=[]; _phases=[]; _deselected=0; _collect_errors=0; _log_failures=0

def pytest_itemcollected(item):
    _collected.append(item.nodeid)

def pytest_collection_finish(session):
    _selected.extend(item.nodeid for item in session.items)

def pytest_deselected(items):
    global _deselected; _deselected+=len(items)

def pytest_collectreport(report):
    global _collect_errors
    if report.failed or report.skipped: _collect_errors+=1

def pytest_runtest_logreport(report):
    global _log_failures
    if type(report) is TestReport:
        _phases.append([report.nodeid,report.when,report.outcome,hasattr(report,"wasxfail")])
    elif type(report) is not SubtestReport:
        _log_failures+=1
    if report.outcome!="passed" or hasattr(report,"wasxfail"):_log_failures+=1

def pytest_sessionfinish(session,exitstatus):
    value={"schema":"rc6.v3-pytest-accounting.v1","collected":_collected,"selected":_selected,"phases":_phases,
        "deselected":_deselected,"collect_errors":_collect_errors,"log_failures":_log_failures,"exit_code":int(exitstatus)}
    raw=json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode("ascii")
    if len(raw)>8*1024*1024:raise ValueError("ACCOUNTING_BOUND")
    fd=os.open(os.environ["RC6_V3_ACCOUNTING_REPORT"],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    with os.fdopen(fd,"wb") as f:f.write(raw)
'''


def _exact_dir(path):
    p=Path(path).absolute()
    need(p.is_dir() and not any(x.is_symlink() for x in (p,*p.parents)) and p.resolve(strict=True)==p,"CHECKOUT_DIR")
    return p


def _git(root, args):
    # Caller uses only fixed read-only HEAD/tree/status commands. Never fetch.
    try:
        result=subprocess.run(["git",*args],cwd=root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            check=True,timeout=15,env={**os.environ,"GIT_OPTIONAL_LOCKS":"0","GIT_TERMINAL_PROMPT":"0"})
        need(len(result.stdout)<=65536,"GIT_BOUND")
        return result.stdout.decode("utf-8","strict").strip()
    except (OSError,subprocess.SubprocessError,UnicodeError):raise Hold("V3_CI_SELECTOR_GIT_UNVERIFIED") from None


def checkout_identity(root):
    root=_exact_dir(root)
    source,tree=_git(root,["rev-parse","HEAD"]),_git(root,["rev-parse","HEAD^{tree}"])
    need(sha(source) and sha(tree) and not _git(root,["status","--porcelain","--untracked-files=all"]),"CHECKOUT_DIRTY")
    return source,tree


def _private_report(path):
    path=Path(path); s=path.lstat()
    need(not path.is_symlink() and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==os.geteuid()
         and stat.S_IMODE(s.st_mode)==0o600 and 0<s.st_size<=MAX_REPORT,"REPORT_CUSTODY")
    def stamp(st):return (st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        need(stamp(os.fstat(fd))==stamp(s),"REPORT_DRIFT")
        parts=[];size=0
        while size<=MAX_REPORT:
            chunk=os.read(fd,min(65536,MAX_REPORT+1-size))
            if not chunk:break
            parts.append(chunk);size+=len(chunk)
        raw=b"".join(parts);need(len(raw)==s.st_size and stamp(os.fstat(fd))==stamp(path.lstat())==stamp(s),"REPORT_DRIFT")
    finally:os.close(fd)
    def pairs(rows):
        out={}
        for k,v in rows:need(k not in out,"REPORT_DUPLICATE_KEY");out[k]=v
        return out
    return json.loads(raw,object_pairs_hook=pairs)


def control_child_environment(env):
    """Exact reviewed control-accounting subprocess allowlist; no credential env."""
    return {k:v for k,v in env.items() if k in ("PATH","HOME","LANG","LC_ALL","TZ","TMPDIR","TMP","TEMP","SYSTEMROOT") or k.startswith("LC_")}


def run_partition(root, paths, temp, *, current, sources, pins):
    need(tuple(paths)==(CURRENT_PATHS if current else HISTORICAL_PATHS),"MODULE_SET")
    scratch=Path(temp); scratch.mkdir(mode=0o700)
    plugin=scratch/"rc6_v3_private_accounting.py"; plugin.write_text(PLUGIN,encoding="utf-8"); plugin.chmod(0o600)
    report=scratch/"private-report.json"
    # Use the exact reviewed current pytest config, but do not disable the old
    # source's normal conftest/fixtures: doing so could weaken old modules.
    extra=[]
    if current:
        config=root/".github/control-ci-pytest.ini"
        need(config.is_file() and not config.is_symlink(),"CONTROL_TEST_CONFIG")
        extra=["--rootdir",str(root),"-c",str(config),"--noconftest"]
    # Tests receive only ordinary local runtime settings, never GitHub or
    # host/cloud credential variables or caller-injected pytest switches.
    env=control_child_environment(os.environ)
    env.update(PYTHONPATH=str(scratch),PYTHONDONTWRITEBYTECODE="1",RC6_V3_ACCOUNTING_REPORT=str(report))
    try:
        result=subprocess.run([sys.executable,"-B","-m","pytest","-q","-p","no:cacheprovider","-p","rc6_v3_private_accounting",*extra,*paths],
            cwd=root,env=env,timeout=420,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)
        if result.returncode!=0:
            code={1:"PYTEST_TEST_RED",2:"PYTEST_COLLECTION_RED",3:"PYTEST_INTERNAL_RED",
                  4:"PYTEST_USAGE_RED",5:"PYTEST_NO_TESTS"}.get(result.returncode,"PARTITION_RED")
            raise Hold("V3_CI_SELECTOR_"+code)
        return summarize_partition(_private_report(report),paths,sources=sources,pins=pins)
    except Hold:raise
    except Exception:raise Hold("V3_CI_SELECTOR_PARTITION_UNVERIFIED") from None


def execute_runner():
    # No arbitrary checkout or output argument; sibling exact checkout roles.
    env=os.environ; ws=_exact_dir(env.get("GITHUB_WORKSPACE","")); rt=_exact_dir(env.get("RUNNER_TEMP",""))
    current,old=_exact_dir(ws/CURRENT_DIR),_exact_dir(ws/HISTORICAL_DIR)
    need(current!=old and current not in old.parents and old not in current.parents,"CHECKOUT_ROLE")
    source,tree=checkout_identity(current); ident=identity(env,current_sha=source,current_tree=tree)
    need(checkout_identity(old)==(actor.BASE_SOURCE,actor.BASE_TREE),"HISTORICAL_SOURCE")
    from scripts import rc6_workflow_authority_guard as guard
    require_source=lambda:guard.verify(current)
    result=require_source(); need(result.get("ancestor_boundary_v3_source_custody") is True and result.get("automatic_go") is False and result.get("release_admission") is False,"CURRENT_SOURCE")
    manifest=json.loads((current/"ops/policy/retired-workflows.json").read_bytes(),object_pairs_hook=guard._json_map)
    opts=guard._ancestor_boundary_v3_validation(managed=True)
    row,_,_,prior=catalog.validate_row(manifest,**opts)
    # The proposed module AND its tests must be independently pinned in the
    # future custody row before this executable runner can operate. Previous
    # local seal deliberately fails this check; do not auto-admit a module.
    from scripts import rc6_a14_guard_transition as a14
    transition=guard._a14_route_transition(current,managed=True)
    effective=a14.effective(row["new_files_sha256"],transition)
    for path in (MODULE,TEST,catalog.DECLARATION_MODULE,catalog.REST_CONSUMER_MODULE):
        pin=effective.get(path)
        need(actor.hex_digest(pin) and hashlib.sha256(catalog._source_bytes(current,path,frozenset((MODULE,TEST,catalog.DECLARATION_MODULE,catalog.REST_CONSUMER_MODULE)))).hexdigest()==pin,"SELECTOR_SOURCE_PIN")
    partition_pins=exact_partition_pins(manifest,verification=opts,a14_transition=transition)
    old_pins=partition_pins["historical"]
    sources={"historical":read_partition_sources(old,old_pins),
             "current":read_partition_sources(current,partition_pins["current"])}
    for label in sources:
        declarations.declaration_inventory(sources[label],partition_pins[label])
    def old_check():
        need(checkout_identity(old)==(actor.BASE_SOURCE,actor.BASE_TREE),"HISTORICAL_CHECKOUT_DRIFT")
        for path,pin in old_pins.items():
            need(hashlib.sha256(catalog._source_bytes(old,path,frozenset(old_pins))).hexdigest()==pin,"HISTORICAL_FIXTURE_DRIFT")
    old_check()
    with tempfile.TemporaryDirectory(prefix="rc6-v3-ci-selector-",dir=rt) as tmp:
        r={}; failed=[]
        for label,root,paths,is_current in (("historical",old,HISTORICAL_PATHS,False),("current",current,CURRENT_PATHS,True)):
            try:r[label]=run_partition(root,paths,Path(tmp)/label,current=is_current,sources=sources[label],pins=partition_pins[label])
            except Hold as exc:failed.append((label,safe_reason(exc)))
        if failed:raise PartitionHold(failed)
    old_check();need(checkout_identity(current)==(source,tree) and require_source()==result,"CURRENT_CHECKOUT_DRIFT")
    record=witness(ident,r["historical"],r["current"],sources=sources,pins=partition_pins)
    verify_witness(record,expected=ident,manifest=manifest,verification=opts,sources=sources)
    raw=canonical(record); p=rt/WITNESS_FILE
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    with os.fdopen(fd,"wb") as f:f.write(raw)
    # Output path comes from GitHub runner, not command-line input. Refuse
    # symlink/non-regular/multiple-link files; no arbitrary stdout data.
    output=Path(env.get("GITHUB_OUTPUT","")); s=output.lstat()
    need(output.is_absolute() and rt in output.resolve(strict=True).parents and not output.is_symlink()
         and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==os.geteuid(),"RUNNER_OUTPUT")
    fd=os.open(output,os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd,"a",encoding="ascii") as f:
        f.write("source_sha="+source+"\nsource_tree="+tree+"\nwitness_sha256="+hashlib.sha256(raw).hexdigest()+"\n")


if __name__=="__main__":
    try:execute_runner()
    except Exception as exc:
        print(hold_marker(exc),file=sys.stderr);raise SystemExit(2) from None

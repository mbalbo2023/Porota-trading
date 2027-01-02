"""Exact read-only emergency root storage bootstrap; no release authority."""
import argparse
from contextlib import ExitStack
from copy import deepcopy
import hashlib,json,os,stat
from pathlib import Path

WORKFLOW=".github/workflows/porota-rootless-host-production.yml"
MODULE="scripts/rc6_root_storage_bootstrap_authority.py"
ROOT_AUDIT="scripts/rc6_managed_root_disk_audit.py"
ROOT_AUDIT_TEST="tests/test_rc6_managed_root_disk_audit.py"
WORKFLOW_PREVIOUS_SHA256="eb46c512742e721a772b5fa45c595cf75ae65effa9713252b8ec2b069df4d85d"
WORKFLOW_CURRENT_SHA256="15823c8a02ffb6303d4d995c48d2cca34a61c9707882a0b8b66dbb7456666b17"
ROOT_AUDIT_SHA256="bfaffed624a3887aa7b9771cf5c5e1395dd2007bc88792cfd7ad745c1ec3acf1"
ROOT_AUDIT_SIZE=50023
ROOT_AUDIT_TEST_SHA256="7d813561cc89e26ab3f150a20a5c53491a893261aa02248ea1d17ff1e824e37e"
EXPECTED_ROOT_JOB={'environment': 'production',
 'if': "${{ github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && github.ref == "
       "'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && github.actor "
       "== 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
       "github.run_attempt == 1 && inputs.operation == 'inspect-root-storage' }}",
 'runs-on': 'ubuntu-24.04',
 'steps': [{'name': 'Checkout exact inspected source',
            'timeout-minutes': 2,
            'uses': 'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
            'with': {'fetch-depth': 1, 'persist-credentials': False, 'ref': '${{ github.sha }}'}},
           {'name': 'Verify exact root audit source before host credentials',
            'run': 'set -Eeuo pipefail\n'
                   'test "$RUNNER_ENVIRONMENT" = github-hosted\n'
                   'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"\n'
                   'test "$(sha256sum scripts/rc6_managed_root_disk_audit.py | cut -d\' \' -f1)" = '
                   '"bfaffed624a3887aa7b9771cf5c5e1395dd2007bc88792cfd7ad745c1ec3acf1"\n'
                   '\n'
                   'python3 -B -m scripts.rc6_root_storage_bootstrap_authority --verify\n',
            'shell': 'bash'},
           {'env': {'DO_HOST': '${{ secrets.RC6_PRODUCTION_HOST }}',
                    'DO_KNOWN_HOSTS': '${{ secrets.RC6_PRODUCTION_KNOWN_HOSTS }}',
                    'DO_SSH_KEY': '${{ secrets.RC6_PRODUCTION_SSH_KEY }}',
                    'DO_USER': '${{ secrets.RC6_PRODUCTION_USER }}',
                    'RC6_EXPECTED_DO_ID': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_ID }}',
                    'RC6_EXPECTED_DO_REGION': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_REGION }}'},
            'name': 'Observe root storage through exact read-only authorization',
            'run': 'set -Eeuo pipefail\n'
                   'python3 -B -m scripts.rc6_managed_root_disk_audit --receipt "$RUNNER_TEMP/root-storage.json" '
                   '--capacity-receipt "$RUNNER_TEMP/disk-capacity.json"\n',
            'shell': 'bash'},
           {'if': 'always()',
            'name': 'Preserve diagnostic storage evidence',
            'uses': 'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02',
            'with': {'if-no-files-found': 'error',
                     'name': 'porota-root-storage-${{ github.run_id }}-${{ github.run_attempt }}',
                     'path': '${{ runner.temp }}/root-storage.json\n${{ runner.temp }}/disk-capacity.json\n',
                     'retention-days': 30}}],
 'timeout-minutes': 5}

PIN_PAIRS={'tests/test_rc6_workflow_authority_guard.py': ('953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', '48cda6160a67ca901f71812c15d003c52d42a4c907e975cb41cd1c2c5093388d'), 'tests/test_rc6_main_transition_guard.py': ('89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', '9d3b8057bf877cafbd3ac240066bae8e3b269fa3ac5401bf5163114435d1b43c'), 'ops/policy/rc6-dual-suite-plan-v1.json': ('5360ac47bfb8a94771e752a117053cee0a8c812ec1589c0160bab976e796cecf', 'ce3b446d315f9c3a9d9b320cd773ad5de8d808960aa654676fc49c0fa931c461')}
PLAN_ROWS=(({'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': '80dc04a3e22d699c8813b2f3d15ddeaa7ed2c97b', 'source_sha256': '953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'whole_historical': False}, {'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': 'be417c6da76d42b18a9538291fd1733e8d27e1fd', 'source_sha256': '48cda6160a67ca901f71812c15d003c52d42a4c907e975cb41cd1c2c5093388d', 'whole_historical': False}), ({'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': '135f1c73a03b576b789b052c094cf49b6bad80284a4aaa77b8b4a4aab0eae4d9', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'ff22765ec5ddcade4195ae9569e9048fd8ff8eb3', 'source_sha256': '89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', 'whole_historical': False}, {'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': '814eb6d232eca554b87f80f3d2067cf81890b4db14e90fc22e8baca94479bf89', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'efb3025367b298151700632a4cd82debfc045ef3', 'source_sha256': '9d3b8057bf877cafbd3ac240066bae8e3b269fa3ac5401bf5163114435d1b43c', 'whole_historical': False}))
TEST_INVERSES={'tests/test_rc6_workflow_authority_guard.py': (b'        (destination / name).write_bytes(data)\n    # The emergency diagnostic successor is independently sealed. The old\n    # HOLD fixture must restore exact predecessor workflow bytes rather\n    # than accidentally exercise a new active job on historical policy.\n    from scripts import rc6_root_storage_bootstrap_authority as bootstrap\n    workflow = destination / bootstrap.WORKFLOW\n    workflow.write_bytes(bootstrap.project_previous(workflow.read_bytes()))\n', b'        (destination / name).write_bytes(data)\n'), 'tests/test_rc6_main_transition_guard.py': (b'        from scripts import rc6_root_storage_bootstrap_authority as bootstrap\n        workflow = yaml.load(bootstrap.project_previous((root / bootstrap.WORKFLOW).read_bytes()),\n                             Loader=yaml.BaseLoader)\n', b'        workflow = yaml.load((root / ".github/workflows/porota-rootless-host-production.yml").read_text(),\n                             Loader=yaml.BaseLoader)\n')}

class Hold(ValueError):pass
def need(value,reason):
    if not value:raise Hold("ROOT_STORAGE_BOOTSTRAP_"+reason)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def canonical(v):return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)

def read(root,name):
    need(name in {WORKFLOW,MODULE,ROOT_AUDIT,ROOT_AUDIT_TEST,*PIN_PAIRS},"PATH")
    root=Path(root).absolute()
    need(not any(p.is_symlink() for p in (root,*root.parents)),"ROOT")
    dirs=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            fd=os.open(root,dirs);stack.callback(os.close,fd)
            parts=name.split("/")
            for part in parts[:-1]:
                fd=os.open(part,dirs,dir_fd=fd);stack.callback(os.close,fd)
            leaf=os.open(parts[-1],flags,dir_fd=fd);stack.callback(os.close,leaf)
            before=os.fstat(leaf)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and 0<before.st_size<=2*1024*1024,"REGULAR")
            with os.fdopen(leaf,"rb",closefd=False) as stream:raw=stream.read(2*1024*1024+1)
            after=os.fstat(leaf)
            stamp=lambda st:(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
            need(len(raw)==before.st_size and stamp(before)==stamp(after),"DRIFT")
            return raw
    except OSError:raise Hold("ROOT_STORAGE_BOOTSTRAP_IO") from None

def project_previous(raw):
    need(type(raw) is bytes and sha(raw)==WORKFLOW_CURRENT_SHA256,"CURRENT_WORKFLOW")
    marker=b"\n  root-storage:\n"
    need(raw.count(marker)==1,"BOUNDARY")
    prior=raw.split(marker,1)[0]
    current=b"options: [inspect, prepare, config_parent_repair, inspect-root-storage]"
    previous=b"options: [inspect, prepare, config_parent_repair]"
    need(prior.count(current)==1,"OPERATION")
    prior=prior.replace(current,previous,1)
    need(sha(prior)==WORKFLOW_PREVIOUS_SHA256,"PREDECESSOR")
    return prior

def project_graph(doc,previous):
    need(type(doc) is dict and type(previous) is dict and
         set(previous.get("jobs",{}))=={"host"} and previous["jobs"]["host"].get("if") is False,"HELD_HOST")
    expected=deepcopy(previous)
    expected["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("inspect-root-storage")
    expected["jobs"]["root-storage"]=deepcopy(EXPECTED_ROOT_JOB)
    need(canonical(doc)==canonical(expected),"SEMANTICS")
    inverse=deepcopy(doc);del inverse["jobs"]["root-storage"]
    inverse["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].remove("inspect-root-storage")
    need(canonical(inverse)==canonical(previous),"INVERSE")
    return inverse

def effective(pins,transition):
    if transition is None:return pins
    need(transition==PIN_PAIRS and type(pins) is dict,"TRANSITION_SCOPE")
    selected=set(pins)&set(PIN_PAIRS)
    need(all(pins[p]==PIN_PAIRS[p][0] for p in selected),"TRANSITION_PREDECESSOR")
    return {**pins,**{p:PIN_PAIRS[p][1] for p in selected}}


def project_source(path,raw):
    need(path in PIN_PAIRS and type(raw) is bytes and sha(raw)==PIN_PAIRS[path][1],"CURRENT_SOURCE")
    if path in TEST_INVERSES:
        current,prior=TEST_INVERSES[path]
        need(raw.count(current)==1,"TEST_INVERSE")
        old=raw.replace(current,prior,1)
    else:
        doc=json.loads(raw)
        rows=doc["source_inventory"]
        for previous,current in PLAN_ROWS:
            matched=[i for i,row in enumerate(rows) if row["path"]==current["path"]]
            need(len(matched)==1 and rows[matched[0]]==current,"PLAN_ROW")
            rows[matched[0]]=previous
        old=(json.dumps(doc,sort_keys=True,indent=2,ensure_ascii=True)+"\n").encode("ascii")
    need(sha(old)==PIN_PAIRS[path][0],"SOURCE_PREDECESSOR")
    return old


def verify_sources(root, *, expected_module_sha256=None):
    root=Path(root)
    if expected_module_sha256 is not None:need(sha(read(root,MODULE))==expected_module_sha256,"MODULE")
    raw=read(root,ROOT_AUDIT)
    need(len(raw)==ROOT_AUDIT_SIZE and sha(raw)==ROOT_AUDIT_SHA256,"PAYLOAD")
    need(sha(read(root,ROOT_AUDIT_TEST))==ROOT_AUDIT_TEST_SHA256,"TEST")
    for name in PIN_PAIRS:project_source(name,read(root,name))
    return project_previous(read(root,WORKFLOW))

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--verify",action="store_true",required=True);ap.parse_args()
    verify_sources(Path.cwd())
    print("RC6_ROOT_STORAGE_BOOTSTRAP_SOURCE=GREEN|diagnostic_only|automatic_go=NO")
    return 0

if __name__=="__main__":raise SystemExit(main())

"""Exact managed inspect-only successor to the held rootless workflow.

Immutable historical manifest and fixture retain old pins. No operation
prepare, repair, release, mutation or admission is granted by static checks.
"""
from copy import deepcopy
from pathlib import Path
from contextlib import ExitStack
import hashlib,json,os,stat

WORKFLOW=".github/workflows/porota-rootless-host-production.yml"
FIXTURE="tests/fixtures/rc6_exact_rootless_hold_workflow_20270101.yml"
INSPECTOR="scripts/rc6_managed_host_inspect.py"
INSPECTOR_TEST="tests/test_rc6_managed_host_inspect.py"
INSPECTOR_TEST_SHA256="e3af94ec2cdfb8784c7bea2f923fa09aa64b2e2ba79a17adfd9a4f98709c72ad"
MODULE="scripts/rc6_managed_inspect_authority.py"
REGRESSION="tests/test_rc6_managed_inspect_authority.py"
WORKFLOW_PREVIOUS_SHA256="eb46c512742e721a772b5fa45c595cf75ae65effa9713252b8ec2b069df4d85d"
WORKFLOW_INSPECT_ONLY_SHA256="1a002542a18a33ad6b06a3403cd2db961bcd8a68d2c5c1bd5eca872a46b4512f"
WORKFLOW_AAH_PREVIOUS_SHA256="0dc5d767ec363c26e3c19ca4af7167f266fb57ef84a8f585fb47251499653325"
WORKFLOW_CURRENT_SHA256="3be4ed613594a529de7d40d8a946c6da644d48d9bab42dada1fc2985ee599ee2"
ACCOUNT_STAGE_PINS={'scripts/rc6_account_stage_remote_envelope.py': '163d79c9d4a2be4fccca1f7282552b98ab282c4b26afa319e099c650cc994ffb',
 'scripts/rc6_account_stage_runner.py': '4d58dfd168e08c0acc4107fe54953fd38c79d0e62c2a60628e7b79d3f0b2884d',
 'scripts/rc6_account_stage_transport.py': '5eb898eeb260d0c587897740ae73b096be7da03e319224ee3ef36fc6e7adfa1e',
 'scripts/rc6_droplet_identity_guard.py': 'b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc',
 'scripts/rc6_managed_account_stage_metadata.py': '7e4ddc14249389884df93f7ca62603e46d8ebcbc5e7cd5016e240954e8d15830',
 'tests/test_rc6_account_stage_main_transition.py': 'f2e341b5832587763aa2ebd6169af51d48968c2d18708e49aa2f91a96c74ea32',
 'tests/test_rc6_account_stage_transport.py': 'a3b2ef7b9a2fe8ef4870e602f9b767d6111688c9372b306f07c40c33143a987e',
 'tests/test_rc6_managed_account_stage_metadata.py': '23174d3187f57f0582175c35f62af635c653489fd40b045eb7e31473bd4803bb'}
MAIN_MAINTENANCE_FIXTURE="tests/fixtures/rc6_main_account_stage_bootstrap_postimages_20270102.json"
MAIN_MAINTENANCE_FIXTURE_SHA256="098f4fdcc03ce88b9f411822c104194f8113692aadfa2f2939a1f1eca1c7ae4f"
MAIN_MAINTENANCE_SCOPE=('.github/workflows/porota-rootless-host-production.yml',
 'scripts/rc6_account_stage_remote_envelope.py',
 'scripts/rc6_account_stage_runner.py',
 'scripts/rc6_account_stage_transport.py',
 'scripts/rc6_managed_account_stage_metadata.py',
 'scripts/rc6_root_storage_bootstrap_authority.py',
 'scripts/rc6_workflow_authority_guard.py',
 'tests/test_rc6_account_stage_main_transition.py',
 'tests/test_rc6_account_stage_transport.py',
 'tests/test_rc6_managed_account_stage_metadata.py')
MAIN_MAINTENANCE_BOOTSTRAP_SHA256="76f74c8d075482649cd5d5fbaa80fbcb4042e1808ffdd411eab10a53c80d8307"
EXPECTED_ACCOUNT_STAGE_JOB={'environment': 'production',
 'if': "${{ github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && github.ref == "
       "'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && github.actor "
       "== 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
       "github.run_attempt == 1 && inputs.operation == 'inspect-account-stage-metadata' }}",
 'runs-on': 'ubuntu-24.04',
 'steps': [{'name': 'Checkout exact inspected source',
            'timeout-minutes': 2,
            'uses': 'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
            'with': {'fetch-depth': 1, 'persist-credentials': False, 'ref': '${{ github.sha }}'}},
           {'name': 'Verify exact account diagnostic source before host credentials',
            'run': 'set -Eeuo pipefail\n'
                   'test "$RUNNER_ENVIRONMENT" = github-hosted\n'
                   'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"\n'
                   'python3 -B -m scripts.rc6_managed_inspect_authority --verify-diagnostic\n',
            'shell': 'bash'},
           {'env': {'DO_HOST': '${{ secrets.RC6_PRODUCTION_HOST }}',
                    'DO_KNOWN_HOSTS': '${{ secrets.RC6_PRODUCTION_KNOWN_HOSTS }}',
                    'DO_SSH_KEY': '${{ secrets.RC6_PRODUCTION_SSH_KEY }}',
                    'DO_USER': '${{ secrets.RC6_PRODUCTION_USER }}',
                    'RC6_EXPECTED_DO_ID': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_ID }}',
                    'RC6_EXPECTED_DO_REGION': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_REGION }}'},
            'name': 'Observe account stage metadata without sudo or mutation',
            'run': 'set -Eeuo pipefail\npython3 -B -m scripts.rc6_account_stage_runner\n',
            'shell': 'bash'},
           {'if': 'always()',
            'name': 'Preserve sanitized bounded account-stage receipt',
            'uses': 'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02',
            'with': {'if-no-files-found': 'error',
                     'name': 'porota-account-stage-metadata-${{ github.run_id }}-${{ github.run_attempt }}',
                     'path': '${{ runner.temp }}/account-stage-metadata.json',
                     'retention-days': 30}}],
 'timeout-minutes': 5}
ROOT_AUDIT="scripts/rc6_managed_root_disk_audit.py"
ROOT_AUDIT_SHA256="bfaffed624a3887aa7b9771cf5c5e1395dd2007bc88792cfd7ad745c1ec3acf1"
ROOT_AUDIT_SIZE=50023
ROOT_AUDIT_TEST="tests/test_rc6_managed_root_disk_audit.py"
BOOTSTRAP_MUTEX='tests/test_rc6_deploy_host_mutex.py'
BOOTSTRAP_MODULE='scripts/rc6_root_storage_bootstrap_authority.py'
BOOTSTRAP_MODULE_SHA256='e473538106aef33fe66644b896d681bb7117f4e7f59d871453953f2ceaf45aa4'
BOOTSTRAP_FIXTURE='tests/fixtures/rc6_exact_root_storage_bootstrap_postimages_20270102.json'
BOOTSTRAP_FIXTURE_SHA256='8b48ca6e597b91eb8b1cc44bd6e1adea76b6cf2e22b121be42a8359ed20f273b'
ROOT_AUDIT_TEST_SHA256="8967e675318d1114ec6917cfef9686011e7b004c9b8ec2b3514ea750685cf699"
REGRESSION_SHA256="272e8d6f9ca53abfffdd7bbb5223973dd138565cc65e351e7676fd32714ec78b"
PAIRS={'tests/test_rc6_main_transition_guard.py': ('89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', 'a74b48800747ffb4559113ba262435a75f7ab9931bffd014bec8063391c38c1f'), 'tests/test_rc6_workflow_authority_guard.py': ('953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'e1d4f07633c8667ef82d4d70eae90705b4c76403a1148bcc15212488a9c680ed'), 'ops/policy/rc6-dual-suite-plan-v1.json': ('5360ac47bfb8a94771e752a117053cee0a8c812ec1589c0160bab976e796cecf', '03d7496b55498b95bd667947f303f1b726a06f8f090e86cd5c46437e4ddf3459')}
PLAN_ROWS=(({'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': '135f1c73a03b576b789b052c094cf49b6bad80284a4aaa77b8b4a4aab0eae4d9', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'ff22765ec5ddcade4195ae9569e9048fd8ff8eb3', 'source_sha256': '89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', 'whole_historical': False}, {'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': 'e27008365600fc2449026d4f3c13bbf4f4a4719af68a3ac11ba68b95adbd10c9', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'c7147d39b5ab45ea4d9449c22f68b9b429440f34', 'source_sha256': 'a74b48800747ffb4559113ba262435a75f7ab9931bffd014bec8063391c38c1f', 'whole_historical': False}), ({'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': '80dc04a3e22d699c8813b2f3d15ddeaa7ed2c97b', 'source_sha256': '953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'whole_historical': False}, {'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': 'fe9cbfbddbcd885f706a8a8efebcd31e592e2590', 'source_sha256': 'e1d4f07633c8667ef82d4d70eae90705b4c76403a1148bcc15212488a9c680ed', 'whole_historical': False}))
EXPECTED={'name': 'Porota rootless host', 'on': {'workflow_dispatch': {'inputs': {'operation': {'description': 'Read-only rootless physical inspection', 'type': 'choice', 'options': ['inspect'], 'default': 'inspect', 'required': True}}}}, 'permissions': {'contents': 'read'}, 'concurrency': {'group': 'porota-inspect-${{ github.run_id }}', 'cancel-in-progress': False}, 'jobs': {'host': {'environment': 'production', 'if': "${{ github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && github.run_attempt == 1 && inputs.operation == 'inspect' }}", 'runs-on': 'ubuntu-24.04', 'timeout-minutes': 5, 'steps': [{'name': 'Checkout exact inspected source', 'uses': 'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683', 'timeout-minutes': 2, 'with': {'ref': '${{ github.sha }}', 'fetch-depth': 1, 'persist-credentials': False}}, {'name': 'Verify source before host credentials', 'shell': 'bash', 'run': 'set -Eeuo pipefail\ntest "$RUNNER_ENVIRONMENT" = github-hosted\ntest "$(git rev-parse HEAD)" = "$GITHUB_SHA"\n'}, {'name': 'Observe rootless host without mutation', 'env': {'DO_HOST': '${{ secrets.RC6_PRODUCTION_HOST }}', 'DO_USER': '${{ secrets.RC6_PRODUCTION_USER }}', 'DO_SSH_KEY': '${{ secrets.RC6_PRODUCTION_SSH_KEY }}', 'DO_KNOWN_HOSTS': '${{ secrets.RC6_PRODUCTION_KNOWN_HOSTS }}', 'RC6_EXPECTED_DO_ID': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_ID }}', 'RC6_EXPECTED_DO_REGION': '${{ secrets.RC6_PRODUCTION_EXPECTED_DO_REGION }}'}, 'shell': 'bash', 'run': 'set -Eeuo pipefail\npython3 -B -m scripts.rc6_managed_host_inspect --receipt "$RUNNER_TEMP/rootless-host.json"\n'}, {'name': 'Preserve bounded inspection evidence', 'if': 'always()', 'uses': 'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02', 'with': {'name': 'porota-rootless-host-${{ github.run_id }}-${{ github.run_attempt }}', 'path': '${{ runner.temp }}/rootless-host.json', 'retention-days': 30, 'if-no-files-found': 'error'}}]}}}

def root_storage_successor():
    # Existing inspected graph is preserved untouched. Add only a separately
    # dispatched, read-only root diagnostics operation and global deploy mutex.
    d=deepcopy(EXPECTED)
    operation=d["on"]["workflow_dispatch"]["inputs"]["operation"]
    operation["description"]="Read-only rootless or root storage inspection"
    operation["options"]=["inspect","inspect-root-storage"]
    d["concurrency"]["group"]="${{ inputs.operation == 'inspect-root-storage' && 'rc6-unified-paper-deploy' || format('porota-inspect-{0}', github.run_id) }}"
    job=deepcopy(EXPECTED["jobs"]["host"])
    job["if"]=job["if"].replace("inputs.operation == 'inspect'","inputs.operation == 'inspect-root-storage'")
    job["steps"][1]["name"]="Verify exact root audit source before host credentials"
    job["steps"][1]["run"]+='test "$(sha256sum scripts/rc6_managed_root_disk_audit.py | cut -d\' \' -f1)" = "'+ROOT_AUDIT_SHA256+'"\npython3 -B -m scripts.rc6_managed_inspect_authority --verify-diagnostic\n'
    job["steps"][2]["name"]="Observe root storage through exact read-only authorization"
    job["steps"][2]["run"]=job["steps"][2]["run"].replace("scripts.rc6_managed_host_inspect","scripts.rc6_managed_root_disk_audit").replace("rootless-host.json","root-storage.json").rstrip("\n")+' --capacity-receipt "$RUNNER_TEMP/disk-capacity.json"\n'
    job["steps"][3]["name"]="Preserve diagnostic storage evidence"
    job["steps"][3]["with"]["name"]="porota-root-storage-${{ github.run_id }}-${{ github.run_attempt }}"
    job["steps"][3]["with"]["path"]="${{ runner.temp }}/root-storage.json\n${{ runner.temp }}/disk-capacity.json\n"
    d["jobs"]["root-storage"]=job
    return d

def project_account_stage_previous(raw):
    need(type(raw) is bytes and sha(raw)==WORKFLOW_CURRENT_SHA256,"ACCOUNT_STAGE_CURRENT_WORKFLOW")
    marker=b"\n  account-stage-metadata:\n"
    need(raw.count(marker)==1,"ACCOUNT_STAGE_BOUNDARY")
    prior=raw.split(marker,1)[0]
    for current,old in (
      (b"options: [inspect, inspect-root-storage, inspect-account-stage-metadata]",b"options: [inspect, inspect-root-storage]"),
      (b"${{ (inputs.operation == 'inspect-root-storage' || inputs.operation == 'inspect-account-stage-metadata') && 'rc6-unified-paper-deploy' || format('porota-inspect-{0}', github.run_id) }}",
       b"${{ inputs.operation == 'inspect-root-storage' && 'rc6-unified-paper-deploy' || format('porota-inspect-{0}', github.run_id) }}"),
    ):
        need(prior.count(current)==1,"ACCOUNT_STAGE_HEADER")
        prior=prior.replace(current,old,1)
    need(sha(prior)==WORKFLOW_AAH_PREVIOUS_SHA256,"ACCOUNT_STAGE_PREVIOUS")
    return prior

def project_inspect_workflow_bytes(raw):
    raw=project_account_stage_previous(raw)
    # Raw successor seal plus exact inverse of only three reviewed header
    # changes and one trailing job. Prior inspect and older held SHA remain.
    need(type(raw) is bytes and sha(raw)==WORKFLOW_AAH_PREVIOUS_SHA256,"WORKFLOW_CURRENT")
    boundary=b"\n  root-storage:\n"
    need(raw.count(boundary)==1,"ROOT_STORAGE_BOUNDARY")
    predecessor=raw.split(boundary,1)[0]
    for current,prior in (
        (b"Read-only rootless or root storage inspection",b"Read-only rootless physical inspection"),
        (b"options: [inspect, inspect-root-storage]",b"options: [inspect]"),
        (b"${{ inputs.operation == 'inspect-root-storage' && 'rc6-unified-paper-deploy' || format('porota-inspect-{0}', github.run_id) }}",b"porota-inspect-${{ github.run_id }}"),
    ):
        need(predecessor.count(current)==1,"ROOT_STORAGE_INVERSE")
        predecessor=predecessor.replace(current,prior,1)
    need(sha(predecessor)==WORKFLOW_INSPECT_ONLY_SHA256,"WORKFLOW_INSPECT_PREDECESSOR")
    return predecessor


def account_stage_successor():
    doc=root_storage_successor()
    doc["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("inspect-account-stage-metadata")
    doc["concurrency"]["group"]="${{ (inputs.operation == 'inspect-root-storage' || inputs.operation == 'inspect-account-stage-metadata') && 'rc6-unified-paper-deploy' || format('porota-inspect-{0}', github.run_id) }}"
    doc["jobs"]["account-stage-metadata"]=deepcopy(EXPECTED_ACCOUNT_STAGE_JOB)
    return doc

def project_inspect_only(doc):
    need(type(doc) is dict and canonical(doc)==canonical(account_stage_successor()),"ACCOUNT_STAGE_SEMANTICS")
    doc=deepcopy(doc)
    del doc["jobs"]["account-stage-metadata"]
    doc["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].remove("inspect-account-stage-metadata")
    doc["concurrency"]=deepcopy(root_storage_successor()["concurrency"])
    # Check complete successor first, then exact inverse of new operation.
    need(type(doc) is dict and canonical(doc)==canonical(root_storage_successor()),"ROOT_STORAGE_SEMANTICS")
    old=deepcopy(doc)
    del old["jobs"]["root-storage"]
    old["on"]["workflow_dispatch"]["inputs"]["operation"]=deepcopy(EXPECTED["on"]["workflow_dispatch"]["inputs"]["operation"])
    old["concurrency"]=deepcopy(EXPECTED["concurrency"])
    need(canonical(old)==canonical(EXPECTED),"INSPECT_PREDECESSOR")
    return old

class Hold(ValueError):pass

def need(ok,code):
    if not ok:raise Hold("MANAGED_INSPECT_SOURCE_"+code)

def sha(raw):return hashlib.sha256(raw).hexdigest()
def canonical(value):return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")

def verify_document(doc):
    # Exact expected graph, including types, actor/ref, operation choice,
    # pinned action SHAs, four ordered steps, only six step-local aliases,
    # exact inspect command, bounded receipt and independent per-run mutex.
    project_inspect_only(doc)
    return {"scope":"MANAGED_SOURCE_INSPECTION_ONLY","release_authority":False,
            "mutation_authority":False,"artifact_admission":False,"automatic_go":False,
            "runtime":"NO_VERIFICADO"}

def read(root,name):
    # Descriptor-relative, no symlink/alias or FIFO while verifying the
    # exact active source bytes. Caller has no arbitrary paths.
    allowed={WORKFLOW,FIXTURE,INSPECTOR,INSPECTOR_TEST,MODULE,REGRESSION,ROOT_AUDIT,ROOT_AUDIT_TEST,BOOTSTRAP_MODULE,BOOTSTRAP_FIXTURE,BOOTSTRAP_MUTEX,MAIN_MAINTENANCE_FIXTURE,*ACCOUNT_STAGE_PINS,*PAIRS}
    need(name in allowed,"PATH")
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
            st=os.fstat(leaf)
            need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=2*1024*1024,"REGULAR")
            with os.fdopen(leaf,"rb",closefd=False) as stream:raw=stream.read(2*1024*1024+1)
            end=os.fstat(leaf)
            need(len(raw)==st.st_size and (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)==(end.st_dev,end.st_ino,end.st_size,end.st_mtime_ns,end.st_ctime_ns),"SOURCE_DRIFT")
            return raw
    except OSError:raise Hold("MANAGED_INSPECT_SOURCE_IO") from None

def effective(pins,transition):
    if transition is None:return pins
    need(type(pins) is dict and transition==PAIRS,"SCOPE")
    paths=set(pins)&set(PAIRS)
    need(all(pins[p]==PAIRS[p][0] for p in paths),"PREDECESSOR")
    return {**pins,**{p:PAIRS[p][1] for p in paths}}

def project_plan(raw):
    path="ops/policy/rc6-dual-suite-plan-v1.json"
    need(type(raw) is bytes and sha(raw)==PAIRS[path][1],"PLAN_CURRENT")
    doc=json.loads(raw);rows=doc["source_inventory"]
    for prior,current in PLAN_ROWS:
        matched=[i for i,row in enumerate(rows) if row["path"]==current["path"]]
        need(len(matched)==1 and rows[matched[0]]==current,"PLAN_ROW")
        rows[matched[0]]=prior
    old=(json.dumps(doc,sort_keys=True,indent=2,ensure_ascii=True)+"\n").encode("ascii")
    need(sha(old)==PAIRS[path][0],"PLAN_PREDECESSOR")
    return old

def observe(root, *, managed, inspector_sha256, module_sha256, yaml_load):
    root=Path(root)
    path=root/INSPECTOR
    if not path.exists() and not path.is_symlink():return None
    need(managed is True,"STAGE")
    pins={WORKFLOW:WORKFLOW_CURRENT_SHA256,FIXTURE:WORKFLOW_PREVIOUS_SHA256,
          INSPECTOR:inspector_sha256,INSPECTOR_TEST:INSPECTOR_TEST_SHA256,MODULE:module_sha256,REGRESSION:REGRESSION_SHA256,
          ROOT_AUDIT:ROOT_AUDIT_SHA256,ROOT_AUDIT_TEST:ROOT_AUDIT_TEST_SHA256,
          **{name:pair[1] for name,pair in PAIRS.items()},
          **ACCOUNT_STAGE_PINS,MAIN_MAINTENANCE_FIXTURE:MAIN_MAINTENANCE_FIXTURE_SHA256}
    for name,pin in pins.items():
        need(type(pin) is str and len(pin)==64 and all(c in "0123456789abcdef" for c in pin)
             and sha(read(root,name))==pin,"PIN")
    verify_bootstrap_ancestor(root)
    verify_main_maintenance_ancestor(root)
    project_inspect_workflow_bytes(read(root,WORKFLOW))
    verify_document(yaml_load(root/WORKFLOW))
    project_plan(read(root,"ops/policy/rc6-dual-suite-plan-v1.json"))
    return dict(PAIRS)

def verify_bootstrap_ancestor(root):
    """Bind reviewed support postimages without admitting them as current source."""
    import base64,types,zlib
    need(sha(read(root,BOOTSTRAP_MODULE))==MAIN_MAINTENANCE_BOOTSTRAP_SHA256,"BOOTSTRAP_CURRENT_PIN")
    fixture_raw=read(root,BOOTSTRAP_FIXTURE)
    need(sha(fixture_raw)==BOOTSTRAP_FIXTURE_SHA256,"BOOTSTRAP_PIN")
    fixture=json.loads(fixture_raw)
    # The historical bootstrap is preserved inside the already-pinned exact
    # fixture, not relabeled as the post-maintenance active source.
    old_row=fixture["files"][BOOTSTRAP_MODULE]
    need(type(old_row) is dict and set(old_row)=={"blob","sha256","size","zlib_base64"}
         and old_row["sha256"]==BOOTSTRAP_MODULE_SHA256 and type(old_row["size"]) is int
         and 0<old_row["size"]<=2*1024*1024,"BOOTSTRAP_HISTORICAL_ROW")
    inflater=zlib.decompressobj()
    helper_raw=inflater.decompress(base64.b64decode(old_row["zlib_base64"],validate=True),old_row["size"]+1)
    need(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
         and len(helper_raw)==old_row["size"] and sha(helper_raw)==BOOTSTRAP_MODULE_SHA256
         and hashlib.sha1(b"blob "+str(len(helper_raw)).encode()+bytes([0])+helper_raw).hexdigest()==old_row["blob"],
         "BOOTSTRAP_HISTORICAL_BYTES")
    helper=types.ModuleType("_rc6_pinned_bootstrap_ancestor")
    exec(compile(helper_raw,"<pinned-storage-bootstrap-ancestor>","exec"),helper.__dict__)
    need(type(fixture) is dict and set(fixture)=={"schema","base_main_sha","support_head","support_tree","files"}
         and fixture["schema"]=="rc6.root-storage-bootstrap-proposal.v1"
         and fixture["base_main_sha"]=="80585afce2887328bb4e4448e096856375199c1b"
         and fixture["support_head"]=="2b57bfaa0604884aabbc8197e826eb1b47d5e3e6"
         and fixture["support_tree"]=="941868ed16a721b88c67199ebb70b3880cebfa20","BOOTSTRAP_FIXTURE")
    files=fixture["files"]
    need(type(files) is dict and set(files)=={helper.WORKFLOW,helper.ROOT_AUDIT_TEST,*helper.PIN_PAIRS,ROOT_AUDIT,BOOTSTRAP_MODULE,BOOTSTRAP_MUTEX,"scripts/rc6_workflow_authority_guard.py"},"BOOTSTRAP_SCOPE")
    decoded={}
    for name,row in files.items():
        need(type(row) is dict and set(row)=={"blob","sha256","size","zlib_base64"}
             and type(row["size"]) is int and 0<row["size"]<=2*1024*1024,"BOOTSTRAP_ROW")
        inflater=zlib.decompressobj()
        raw=inflater.decompress(base64.b64decode(row["zlib_base64"],validate=True),row["size"]+1)
        need(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
             and len(raw)==row["size"] and sha(raw)==row["sha256"]
             and hashlib.sha1(b"blob "+str(len(raw)).encode()+bytes([0])+raw).hexdigest()==row["blob"],"BOOTSTRAP_BYTES")
        decoded[name]=raw
    for name in helper.PIN_PAIRS:helper.project_source(name,decoded[name])
    need(sha(helper.project_previous(decoded[helper.WORKFLOW]))==WORKFLOW_PREVIOUS_SHA256
         and sha(decoded[helper.ROOT_AUDIT_TEST])==helper.ROOT_AUDIT_TEST_SHA256
         and sha(read(root,ROOT_AUDIT))==helper.ROOT_AUDIT_SHA256==ROOT_AUDIT_SHA256
         and len(read(root,ROOT_AUDIT))==helper.ROOT_AUDIT_SIZE==ROOT_AUDIT_SIZE
         and decoded[ROOT_AUDIT]==read(root,ROOT_AUDIT)
         and decoded[BOOTSTRAP_MODULE]==helper_raw
         and decoded[BOOTSTRAP_MUTEX]==read(root,BOOTSTRAP_MUTEX),"BOOTSTRAP_ANCESTRY")
    return {"scope":"HISTORICAL_PROPOSAL_SOURCE_ONLY","runtime":"NO_VERIFICADO"}


def verify_main_maintenance_ancestor(root):
    # Independent exact source ancestry of the MAIN-only maintenance
    # successor. Keep the product workflow projection separate from
    # MAIN's held-host authority graph; this is source custody, not a GO.
    import base64,types,zlib
    raw=read(root,MAIN_MAINTENANCE_FIXTURE)
    need(sha(raw)==MAIN_MAINTENANCE_FIXTURE_SHA256,"MAIN_MAINTENANCE_FIXTURE_PIN")
    f=json.loads(raw)
    need(type(f) is dict and set(f)=={"schema","base_main","maintenance_head","maintenance_tree","protected_main_merge","protected_main_parents","files"}
         and f["schema"]=="rc6.main-account-stage-bootstrap-proposal.v1"
         and f["base_main"]=="ce4deac91ec91bc7f905385873e9d4b96e35451f"
         and f["maintenance_head"]=="9acb499ef37e48ae7257c3790f72b38927c90d46"
         and f["maintenance_tree"]=="4bfb28239480cc9cf63fc9fee541b190c951d3fb"
         and f["protected_main_merge"]=="45cbad9dba1c4c42c1a3d55ab65a85177e7b5f1f"
         and f["protected_main_parents"]==[f["base_main"],f["maintenance_head"]],"MAIN_MAINTENANCE_COORDINATES")
    files=f["files"];need(type(files) is dict and set(files)==set(MAIN_MAINTENANCE_SCOPE),"MAIN_MAINTENANCE_SCOPE")
    decoded={}
    for name,row in files.items():
        need(type(row) is dict and set(row)=={"blob","sha256","size","zlib_base64"}
             and type(row["size"]) is int and 0<row["size"]<=2*1024*1024,"MAIN_MAINTENANCE_ROW")
        inflater=zlib.decompressobj()
        data=inflater.decompress(base64.b64decode(row["zlib_base64"],validate=True),row["size"]+1)
        need(inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail
             and len(data)==row["size"] and sha(data)==row["sha256"]
             and hashlib.sha1(b"blob "+str(len(data)).encode()+bytes([0])+data).hexdigest()==row["blob"],
             "MAIN_MAINTENANCE_BYTES")
        decoded[name]=data
    current=read(root,BOOTSTRAP_MODULE)
    need(current==decoded[BOOTSTRAP_MODULE] and sha(current)==MAIN_MAINTENANCE_BOOTSTRAP_SHA256,"MAIN_MAINTENANCE_BOOTSTRAP")
    helper=types.ModuleType("_rc6_exact_main_maintenance_bootstrap")
    exec(compile(current,"<verified-main-maintenance-bootstrap>","exec"),helper.__dict__)
    need(sha(helper.project_account_stage_previous(decoded[WORKFLOW]))==helper.WORKFLOW_MAIN_PREVIOUS_SHA256
         and sha(helper.project_previous(decoded[WORKFLOW]))==WORKFLOW_PREVIOUS_SHA256,
         "MAIN_MAINTENANCE_WORKFLOW_ANCESTRY")
    for path,pin in helper.ACCOUNT_STAGE_PINS.items():
        data=decoded[path] if path in decoded else read(root,path)
        need(sha(data)==pin,"MAIN_MAINTENANCE_ACCOUNT_PIN")
    for path,pin in ACCOUNT_STAGE_PINS.items():
        need(sha(read(root,path))==pin,"ACCOUNT_STAGE_CURRENT_SOURCE")
    return {"scope":"MAIN_MAINTENANCE_SOURCE_ANCESTOR_ONLY","runtime":"NO_VERIFICADO"}


def verify_diagnostic_sources(root):
    """Credential-free exact source gate; no host or release authority."""
    pins={WORKFLOW:WORKFLOW_CURRENT_SHA256,FIXTURE:WORKFLOW_PREVIOUS_SHA256,
          ROOT_AUDIT:ROOT_AUDIT_SHA256,ROOT_AUDIT_TEST:ROOT_AUDIT_TEST_SHA256,
          BOOTSTRAP_MODULE:MAIN_MAINTENANCE_BOOTSTRAP_SHA256,BOOTSTRAP_FIXTURE:BOOTSTRAP_FIXTURE_SHA256,
          MAIN_MAINTENANCE_FIXTURE:MAIN_MAINTENANCE_FIXTURE_SHA256,**ACCOUNT_STAGE_PINS}
    for name,pin in pins.items():need(sha(read(root,name))==pin,"DIAGNOSTIC_PIN")
    project_inspect_workflow_bytes(read(root,WORKFLOW))
    verify_bootstrap_ancestor(root)
    verify_main_maintenance_ancestor(root)
    return {"scope":"DIAGNOSTIC_SOURCE_ONLY","runtime":"NO_VERIFICADO","automatic_go":False}


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--verify-diagnostic",action="store_true",required=True)
    parser.parse_args()
    verify_diagnostic_sources(Path.cwd())
    print("RC6_ROOT_STORAGE_DIAGNOSTIC_SOURCE=GREEN|diagnostic_only|automatic_go=NO")

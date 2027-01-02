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
WORKFLOW_MAIN_PREVIOUS_SHA256="15823c8a02ffb6303d4d995c48d2cca34a61c9707882a0b8b66dbb7456666b17"
WORKFLOW_CURRENT_SHA256="c68041d04e8802a206234205cb3d96438d4e81e49b2ddc7fa6b12c069388bfc7"
ACCOUNT_STAGE_PINS={'scripts/rc6_account_stage_remote_envelope.py': '163d79c9d4a2be4fccca1f7282552b98ab282c4b26afa319e099c650cc994ffb',
 'scripts/rc6_account_stage_runner.py': 'bb7db8106df8ba714dd57849540c769e6e0bd2df9f72cb4b89be62b138ea0331',
 'scripts/rc6_account_stage_transport.py': '5eb898eeb260d0c587897740ae73b096be7da03e319224ee3ef36fc6e7adfa1e',
 'scripts/rc6_droplet_identity_guard.py': 'b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc',
 'scripts/rc6_managed_account_stage_metadata.py': '7e4ddc14249389884df93f7ca62603e46d8ebcbc5e7cd5016e240954e8d15830',
 'tests/test_rc6_account_stage_main_transition.py': '25463ced0423a95f379ed378d2e168d9b92fecdd79a627ea94d02c6ae72bb03b',
 'tests/test_rc6_account_stage_transport.py': '6848481606ad2fb759f14c887f167e4de97eae1a3c775c4eb55dab334668d991',
 'tests/test_rc6_managed_account_stage_metadata.py': '23174d3187f57f0582175c35f62af635c653489fd40b045eb7e31473bd4803bb'}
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
                   'python3 -B -m scripts.rc6_root_storage_bootstrap_authority --verify\n',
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

PIN_PAIRS={'tests/test_rc6_workflow_authority_guard.py': ('953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'c19471ef471f2f5ca4cb7b55201d87170506f452e5538121f5b74ae72082bf4c'), 'tests/test_rc6_main_transition_guard.py': ('89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', '9d3b8057bf877cafbd3ac240066bae8e3b269fa3ac5401bf5163114435d1b43c'), 'ops/policy/rc6-dual-suite-plan-v1.json': ('5360ac47bfb8a94771e752a117053cee0a8c812ec1589c0160bab976e796cecf', 'a8fc8149e3caf02fb45496f2e2f1273420114ef3e987c09b323f54b849a91828')}
PLAN_ROWS=(({'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': '80dc04a3e22d699c8813b2f3d15ddeaa7ed2c97b', 'source_sha256': '953321159541ac48574f033e8a97d36a664bf9a488a3987ae1b5f3fb3d365a71', 'whole_historical': False}, {'classification': 'PRODUCT_APPLICATION_DISCOVERY_PRESERVED', 'declared_selector_count': 98, 'declared_selector_sha256': '41f35a7623436156382b09b0ab0f6c16a0f3e9a385299faef0459441ffa68249', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_workflow_authority_guard.py', 'source_blob': 'efe1fcb477cddc2cfffaa5b6dfd599227a5c65fe', 'source_sha256': 'c19471ef471f2f5ca4cb7b55201d87170506f452e5538121f5b74ae72082bf4c', 'whole_historical': False}), ({'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': '135f1c73a03b576b789b052c094cf49b6bad80284a4aaa77b8b4a4aab0eae4d9', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'ff22765ec5ddcade4195ae9569e9048fd8ff8eb3', 'source_sha256': '89ad1da25f71fb616e0b7e4628bb7f534dba442fba39ed339c420904a3f511ed', 'whole_historical': False}, {'classification': 'CONTROL_ONLY_SOURCE_BOUND', 'declared_selector_count': 51, 'declared_selector_sha256': '814eb6d232eca554b87f80f3d2067cf81890b4db14e90fc22e8baca94479bf89', 'historical_exact_nodes': [], 'path': 'tests/test_rc6_main_transition_guard.py', 'source_blob': 'efb3025367b298151700632a4cd82debfc045ef3', 'source_sha256': '9d3b8057bf877cafbd3ac240066bae8e3b269fa3ac5401bf5163114435d1b43c', 'whole_historical': False}))
TEST_INVERSES={'tests/test_rc6_workflow_authority_guard.py': (b'        (destination / name).write_bytes(data)\n    # The emergency diagnostic successor is independently sealed. The old\n    # HOLD fixture must restore exact predecessor workflow bytes rather\n    # than accidentally exercise a new active job on historical policy.\n    from scripts import rc6_root_storage_bootstrap_authority as bootstrap\n    workflow = destination / bootstrap.WORKFLOW\n    # A partial attested-key fixture restores only _HOLD_FILES and has no\n    # host workflow. The full catalogue restores the pinned prior bytes.\n    if workflow.exists():\n        workflow.write_bytes(bootstrap.project_previous(workflow.read_bytes()))\n    # Bootstrap source paths are only in the current diagnostic catalogue.\n    # Neither full nor partial historical test fixtures carry this successor.\n    for path in guard.ROOT_STORAGE_BOOTSTRAP_PATHS:\n        (destination / path).unlink(missing_ok=True)\n', b'        (destination / name).write_bytes(data)\n'), 'tests/test_rc6_main_transition_guard.py': (b'        from scripts import rc6_root_storage_bootstrap_authority as bootstrap\n        workflow = yaml.load(bootstrap.project_previous((root / bootstrap.WORKFLOW).read_bytes()),\n                             Loader=yaml.BaseLoader)\n', b'        workflow = yaml.load((root / ".github/workflows/porota-rootless-host-production.yml").read_text(),\n                             Loader=yaml.BaseLoader)\n')}

# Exact historical-harness repair; original actor source and manifest pins stay unchanged.
PIN_PAIRS.update({'tests/test_rc6_a386_source_custody_successor.py': ('a04b79c77cdbffc2b3f275bc140650c2af58bdb24369a7a622aa0a6d4ca17ce0', 'a9f8c1cd859382f59e653d6f13fc2e26e3d797e71e3d516e2769817e069e870b'), 'tests/test_rc6_ancestor_catalog_custody.py': ('d9dda35a04f074be20299ac3c5c1bfe072c6afaee39e41c6f416a71616dbe19a', '78993fe85bedcd2be96c98a74e97795eb2594903bce462677e5a9064680d2498'), 'tests/test_rc6_current_metadata_broad_authority.py': ('958b4ec933c0a9c84ac4fbcae6949399b60a11f1353f6747b0c1f152662951ff', '88b05e2b90bf061f76a8f0beccb148fcad1e8e5b69d37fbdb3aa72d617aa1884'), 'tests/test_rc6_fci_namespace_authority_v2.py': ('3c6b67927f9e420565a30daab111cf2558c12c098890ce1bd2747467413d116e', 'b0eaf0c14a550bbd2671e7cd445097ddbea6f71ee1722409d73ab7ab1874b80a'), 'tests/test_rc6_pre_repair_catalog_custody.py': ('f2e98420cacbfc1d05f7e15203ce9986d9c53a3ce392c52455447993f0ccdb15', 'aa3c7f04d91707a4c6a67f52773abe1199acceb38ea763f25ceded2e8106ebf4'), 'tests/test_rc6_pre_repair_v2_guard_extension.py': ('e683a2f90c12a1a08c94546e058bb2b84209146d9a40ad58320b6cc436daf45f', '60af7e47b1700522d8dab5e8a21e781aa9243ee765253a1a085a564322d6f792'), 'tests/test_rc6_retired_history_preclaim_readonly.py': ('79bbbea14d801f8622da9b10d1f8551a0321f1dc0495823474af75c814995e4d', '3e963d82f46c336d204780feb47273583798fd3f7d67dbcd54fa991488ca6fa0')})
SUPPORT_TEST_INVERSES={'tests/test_rc6_a386_source_custody_successor.py': ((b'        helper = guard._root_storage_bootstrap_module(ROOT)\n        helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)\n        for p in self.current_pins:\n            dst = self.root/p\n            dst.parent.mkdir(parents=True, exist_ok=True)\n            raw=(ROOT/p).read_bytes()\n            dst.write_bytes(helper.project_source(p,raw) if p in helper.PIN_PAIRS else raw)', b'        for p in self.current_pins:\n            dst = self.root/p\n            dst.parent.mkdir(parents=True, exist_ok=True)\n            shutil.copyfile(ROOT/p, dst)'),), 'tests/test_rc6_ancestor_catalog_custody.py': ((b'    helper = guard._root_storage_bootstrap_module(ROOT)\n    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)\n    for name in paths:\n        destination = tmp_path/name\n        destination.parent.mkdir(parents=True, exist_ok=True)\n        raw=(ROOT/name).read_bytes()\n        destination.write_bytes(helper.project_source(name,raw) if name in helper.PIN_PAIRS else raw)', b'    for name in paths:\n        destination = tmp_path/name\n        destination.parent.mkdir(parents=True, exist_ok=True)\n        shutil.copyfile(ROOT/name, destination)'), (b'guard._root_storage_pre_repair_catalog_extensions(ROOT, full_manifest(), managed=True,\n        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))', b'guard.pre_repair_v2_custody.catalog_extensions(ROOT, full_manifest(), yaml_load=guard._yaml,\n        **guard._pre_repair_v2_custody_validation(managed=True))')), 'tests/test_rc6_current_metadata_broad_authority.py': ((b'guard._root_storage_pre_repair_catalog_extensions(ROOT,m,managed=True,\n        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))', b'guard.pre_repair_v2_custody.catalog_extensions(ROOT,m,yaml_load=guard._yaml,\n        **guard._pre_repair_v2_custody_validation(managed=True))'),), 'tests/test_rc6_fci_namespace_authority_v2.py': ((b'guard._root_storage_pre_repair_catalog_extensions(ROOT,m,managed=True,\n        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))', b'guard.pre_repair_v2_custody.catalog_extensions(ROOT,m,yaml_load=guard._yaml,\n        **guard._pre_repair_v2_custody_validation(managed=True))'),), 'tests/test_rc6_pre_repair_catalog_custody.py': ((b'    helper = guard._root_storage_bootstrap_module(ROOT)\n    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)\n    for name in paths:\n        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True)\n        raw=(ROOT/name).read_bytes()\n        dst.write_bytes(helper.project_source(name,raw) if name in helper.PIN_PAIRS else raw)', b'    for name in paths:\n        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True)\n        shutil.copyfile(ROOT/name,dst)'), (b'guard._root_storage_pre_repair_catalog_extensions(ROOT,full_manifest(),managed=True,\n        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))', b'guard.pre_repair_v2_custody.catalog_extensions(ROOT,full_manifest(),yaml_load=guard._yaml,**guard._pre_repair_v2_custody_validation(managed=True))')), 'tests/test_rc6_pre_repair_v2_guard_extension.py': ((b'    helper = guard._root_storage_bootstrap_module(ROOT)\n    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)\n    for path in pins:\n        p = tmp_path / path\n        p.parent.mkdir(parents=True, exist_ok=True)\n        raw=(ROOT/path).read_bytes()\n        p.write_bytes(helper.project_source(path,raw) if path in helper.PIN_PAIRS else raw)', b'    for path in pins:\n        p = tmp_path / path\n        p.parent.mkdir(parents=True, exist_ok=True)\n        p.write_bytes((ROOT / path).read_bytes())'),), 'tests/test_rc6_retired_history_preclaim_readonly.py': ((b'    helper=guard._root_storage_bootstrap_module(ROOT)\n    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)\n    for rel in guard.ACCESS_RETIREMENT_FILES:\n        destination=tmp_path/rel\n        destination.parent.mkdir(parents=True,exist_ok=True)\n        raw=(ROOT/rel).read_bytes()\n        destination.write_bytes(helper.project_source(rel,raw) if rel in helper.PIN_PAIRS else raw)\n', b'    import shutil\n    for rel in guard.ACCESS_RETIREMENT_FILES:\n        destination=tmp_path/rel\n        destination.parent.mkdir(parents=True,exist_ok=True)\n        shutil.copyfile(ROOT/rel,destination)\n'), (b'    assert guard._preclaim_catalog_contract(ROOT,manifest,managed=True,\n        bootstrap_transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))==set()\n', b'    assert guard._preclaim_catalog_contract(ROOT,manifest,managed=True)==set()\n'))}

class Hold(ValueError):pass
def need(value,reason):
    if not value:raise Hold("ROOT_STORAGE_BOOTSTRAP_"+reason)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def canonical(v):return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)

def read(root,name):
    need(name in {WORKFLOW,MODULE,ROOT_AUDIT,ROOT_AUDIT_TEST,*PIN_PAIRS,*ACCOUNT_STAGE_PINS},"PATH")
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

def project_account_stage_previous(raw):
    # Exact inverse of choice addition and appended fixed account job. The
    # previous held host and root-storage job remain byte-identical.
    need(type(raw) is bytes and sha(raw)==WORKFLOW_CURRENT_SHA256,"ACCOUNT_STAGE_WORKFLOW")
    marker=b"\n  account-stage-metadata:\n"
    need(raw.count(marker)==1,"ACCOUNT_STAGE_BOUNDARY")
    prior=raw.split(marker,1)[0]
    current=b"options: [inspect, prepare, config_parent_repair, inspect-root-storage, inspect-account-stage-metadata]"
    previous=b"options: [inspect, prepare, config_parent_repair, inspect-root-storage]"
    need(prior.count(current)==1,"ACCOUNT_STAGE_OPERATION")
    prior=prior.replace(current,previous,1)
    need(sha(prior)==WORKFLOW_MAIN_PREVIOUS_SHA256,"ACCOUNT_STAGE_PREDECESSOR")
    return prior

def project_previous(raw):
    raw=project_account_stage_previous(raw)
    need(type(raw) is bytes and sha(raw)==WORKFLOW_MAIN_PREVIOUS_SHA256,"CURRENT_WORKFLOW")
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
    expected["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].append("inspect-account-stage-metadata")
    expected["jobs"]["account-stage-metadata"]=deepcopy(EXPECTED_ACCOUNT_STAGE_JOB)
    need(canonical(doc)==canonical(expected),"SEMANTICS")
    inverse=deepcopy(doc);del inverse["jobs"]["account-stage-metadata"]
    inverse["on"]["workflow_dispatch"]["inputs"]["operation"]["options"].remove("inspect-account-stage-metadata")
    del inverse["jobs"]["root-storage"]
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
    elif path in SUPPORT_TEST_INVERSES:
        old=raw
        for current,prior in SUPPORT_TEST_INVERSES[path]:
            need(old.count(current)==1,"TEST_INVERSE")
            old=old.replace(current,prior,1)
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
    for name,pin in ACCOUNT_STAGE_PINS.items():need(sha(read(root,name))==pin,"ACCOUNT_STAGE_SOURCE_PIN")
    return project_previous(read(root,WORKFLOW))

def main():
    ap=argparse.ArgumentParser();ap.add_argument("--verify",action="store_true",required=True);ap.parse_args()
    verify_sources(Path.cwd())
    print("RC6_ROOT_STORAGE_BOOTSTRAP_SOURCE=GREEN|diagnostic_only|automatic_go=NO")
    return 0

if __name__=="__main__":raise SystemExit(main())

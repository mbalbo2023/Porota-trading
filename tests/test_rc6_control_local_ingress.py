"""Miniature local Git inputs only; no collection/execution or authority."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess

import pytest

from scripts import rc6_control_partition_runner as runner
from scripts import rc6_dual_suite_plan as dual


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def git(root, *args):
    return subprocess.check_output(["/usr/bin/git", "-C", str(root), *args],
                                   text=True, stderr=subprocess.DEVNULL).strip()


def mini_bundle(base, name, files):
    root = base / name
    root.mkdir()
    git(root, "init", "-q", "--template=")
    git(root, "config", "user.name", "Synthetic")
    git(root, "config", "user.email", "synthetic@example.invalid")
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", name)
    bundle = base / (name + ".bundle")
    git(root, "bundle", "create", str(bundle), "HEAD")
    return bundle, git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    forbidden = "raise AssertionError('PREPARATION MUST NEVER EXECUTE')\n"
    historical, hsha, htree = mini_bundle(tmp_path, "old", {
        "tests/test_old.py": forbidden, "tests/test_current.py": forbidden})
    # Fixture uses two real local Git commits, not the production historical pin.
    monkeypatch.setattr(dual, "HISTORY", hsha)
    monkeypatch.setattr(dual, "HISTORY_TREE", htree)
    plan = {"schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
            "historical_commit": hsha, "historical_tree": htree,
            "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
            "application_partition_activated": False, "automatic_go": False,
            "future_control": {"current_modules": ["tests/test_current.py"],
                               "historical_modules": ["tests/test_old.py"],
                               "historical_exact_nodes": ["tests/test_current.py::test_moved"],
                               "historical_whole_module_nodes": ["tests/test_old.py::test_whole"]}}
    current, csha, ctree = mini_bundle(tmp_path, "new", {
        "tests/test_current.py": forbidden, dual.POLICY: json.dumps(plan),
        ".github/control-ci-pytest.ini": "[pytest]\n"})
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    pins = {"schema": "rc6.control-local-ingress-pins.v1", "purpose": "OFFHOST_PREPARATION_ONLY",
            "identity": {"repository": dual.REPO, "workflow_path": dual.CONTROL_WORKFLOW,
                         "candidate_sha": csha, "candidate_tree_sha": ctree, "run_id": 17, "run_attempt": 1},
            "plan_sha256": dual.canonical_digest(plan),
            "bundle_sha256": {"HISTORICAL": digest(historical.read_bytes()), "CURRENT": digest(current.read_bytes())},
            "plugin_sha256": {name: digest((Path(runner.__file__).parent / name).read_bytes())
                              for name in runner.TRUSTED_PLUGIN_FILES},
            "namespace_tool_sha256": {"unshare": "a"*64, "bwrap": "b"*64, "setpriv": "c"*64}}
    monkeypatch.setattr(runner, "_run_pytest", lambda *a, **k: pytest.fail("no candidate execution"))
    monkeypatch.setattr(runner.namespace, "verify_tools", lambda *a, **k: pytest.fail("not a tool attestation"))
    return pins, {"HISTORICAL": historical, "CURRENT": current}, private


def prepare(inputs, **delta):
    from scripts import rc6_control_local_ingress as ingress
    pins, bundles, parent = inputs
    raw = canonical(pins)
    return ingress.prepare_local_control_ingress(**{
        "pins_json": raw, "expected_pins_sha256": digest(raw),
        "bundles": bundles, "private_parent": parent, **delta})


def test_real_two_phase_bundle_preparation_is_private_nonexecuting(inputs):
    pins, bundles, parent = inputs
    result = prepare(inputs)
    assert result["status"] == "LOCAL_CONTROL_INGRESS_PREPARED_MATCH_ONLY"
    assert result["trusted_provenance"] == "NO_VERIFICADO"
    assert result["plan_sha256"] == pins["plan_sha256"]
    assert result["expected_pins_sha256"] == digest(canonical(pins))
    for flag in ("collector_executed", "namespace_tools_verified", "runtime_dependencies_verified",
                 "hosted_identity_verified", "network_isolation_certified", "independent_collection_certified",
                 "physical_custody_certified", "artifact_admission", "release_authority",
                 "runtime_authority", "automatic_go"):
        assert result[flag] is False
    assert set(result["phases"]) == set(bundles)
    roots = []
    for phase, row in result["phases"].items():
        root, evidence = Path(row["local_source_root"]), Path(row["local_evidence_parent"])
        roots.extend([root, evidence])
        assert root.is_relative_to(parent) and evidence.is_relative_to(parent)
        assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(evidence.stat().st_mode) == 0o700
        assert not list(evidence.iterdir())
        assert git(root, "rev-parse", "HEAD") == row["source_sha"]
        assert git(root, "rev-parse", "HEAD^{tree}") == row["source_tree_sha"]
        assert git(root, "remote") == git(root, "for-each-ref") == ""
        assert (root / ".git" / "HEAD").read_text().strip() == row["source_sha"]
        assert row["bundle_sha256"] == pins["bundle_sha256"][phase]
    assert all(a != b and a not in b.parents and b not in a.parents
               for i, a in enumerate(roots) for b in roots[i+1:])
    assert "test_moved" not in json.dumps(result)
    assert len(list(parent.iterdir())) == 1


@pytest.mark.parametrize("mutation", ["digest", "oversize", "duplicate", "attempt", "plan",
                                      "plugin", "historical_bundle", "current_bundle", "alias",
                                      "historical_commit", "symlink", "private_mode", "extra", "namespace"])
def test_reject_bad_external_pins_or_phase_bytes_without_partial_workspace(inputs, mutation):
    from scripts import rc6_control_local_ingress as ingress
    pins, bundles, parent = inputs
    delta = {}
    if mutation == "digest":
        delta["expected_pins_sha256"] = "f"*64
    elif mutation == "oversize":
        raw = b" " * (ingress.MAX_PINS_BYTES + 1)
        delta.update(pins_json=raw, expected_pins_sha256=digest(raw))
    elif mutation == "duplicate":
        raw = canonical(pins).replace(b'"purpose":', b'"purpose":"wrong","purpose":')
        delta.update(pins_json=raw, expected_pins_sha256=digest(raw))
    elif mutation == "attempt":
        pins["identity"]["run_attempt"] = 2
    elif mutation == "plan":
        pins["plan_sha256"] = "f"*64
    elif mutation == "plugin":
        pins["plugin_sha256"]["rc6_ci_pytest_identity.py"] = "f"*64
    elif mutation == "historical_bundle":
        pins["bundle_sha256"]["HISTORICAL"] = "f"*64
    elif mutation == "current_bundle":
        pins["bundle_sha256"]["CURRENT"] = "f"*64
    elif mutation == "alias":
        bundles["HISTORICAL"] = bundles["CURRENT"]
        pins["bundle_sha256"]["HISTORICAL"] = pins["bundle_sha256"]["CURRENT"]
    elif mutation == "historical_commit":
        other, _, _ = mini_bundle(parent.parent, "other", {"tests/test_old.py": "raise AssertionError()"})
        bundles["HISTORICAL"] = other
        pins["bundle_sha256"]["HISTORICAL"] = digest(other.read_bytes())
    elif mutation == "symlink":
        link = parent.parent / "link.bundle"
        link.symlink_to(bundles["HISTORICAL"])
        bundles["HISTORICAL"] = link
    elif mutation == "private_mode":
        parent.chmod(0o755)
    elif mutation == "extra":
        pins["autoapprove"] = False
    elif mutation == "namespace":
        pins["namespace_tool_sha256"]["unshare"] = "0"*64
    with pytest.raises(ingress.IngressHold):
        prepare(inputs, **delta)
    assert list(parent.iterdir()) == []


def _role_fixture(inputs, monkeypatch):
    from scripts import rc6_control_python_root as private_python
    from scripts import rc6_ci_shard_quorum as shards
    pins, bundles, parent = inputs
    raw = canonical(pins)
    runtime = parent.parent / "runtime-fixture"
    runtime.mkdir(mode=0o700)
    wheel_stage = parent.parent / "wheel-fixture"
    wheel_stage.mkdir(mode=0o700)
    runtime_inputs = {"private_root": runtime, "staging_root": wheel_stage,
                      "inventory_bytes": b"synthetic inventory",
                      "expected_inventory_sha256": "1"*64, "expected_asset_sha256": "2"*64}
    verified = {"status": "PRIVATE_ROOT_BYTE_MATCH_ONLY", "python": "3.11.18", "platform": "linux-x86_64",
                "abi": private_python.ABI, "inventory_sha256": "1"*64, "expected_asset_sha256": "2"*64,
                "wheel_lock_sha256": private_python.wheelhouse.LOCK_SHA256, "wheels_verified": 9,
                "dependency_closure": "DECLARED_BASE_REQUIREMENTS_CLOSED", "runtime_inventory_content_match": True,
                "overlay_content_match": True, "wheel_record_payloads_match": True, "release_authority": False,
                "runtime_verified": False, "physical_custody_certified": False}
    monkeypatch.setattr(private_python, "verify_private_python_root", lambda **kw: verified)
    calls = []
    def adapter(*, role, role_job_id, runtime_root, runtime_binding_sha256, **kwargs):
        calls.append((role, kwargs["phase"], Path(kwargs["source_root"]), Path(kwargs["evidence_parent"])))
        assert runtime_root == runtime
        assert kwargs["namespace_tool_pins"] == pins["namespace_tool_sha256"]
        assert kwargs["trusted_plugin_pins"] == pins["plugin_sha256"]
        selected = runner.phase_selection(plan=kwargs["plan"], expected=kwargs["expected"],
            trusted_plan_sha256=kwargs["trusted_plan_sha256"], phase=kwargs["phase"])
        roots = {"HISTORICAL": ["tests/test_old.py::test_whole", "tests/test_current.py::test_moved"],
                 "CURRENT": ["tests/test_current.py::test_new"]}
        collection = shards.manifest(selected["source_sha"], selected["source_tree_sha"], roots[kwargs["phase"]])
        result = {"phase": kwargs["phase"], "source_sha": selected["source_sha"],
                  "source_tree_sha": selected["source_tree_sha"], "scope_sha256": selected["scope_sha256"],
                  "plan_sha256": kwargs["trusted_plan_sha256"], "collection_sha256": collection["collection_sha256"],
                  "namespace_drain_observed": True, "isolated_output_sealed": True,
                  "trusted_provenance": "NO_VERIFICADO", "physical_custody_certified": False,
                  "release_authority": False, "artifact_admission": False, "automatic_go": False,
                  "runtime_authority": False, "role_job_id": role_job_id, "runtime_binding_sha256": runtime_binding_sha256,
                  "collected": len(collection["nodeids"])}
        payloads = {"collected.json": canonical(collection)}
        if role == "COLLECT":
            result.update(status="LOCAL_CONTROL_COLLECTION_SEAL_ONLY", identity=kwargs["expected"],
                          collector_job_id=kwargs["collector_job_id"], collection_exit_code=0)
        else:
            assert kwargs["trusted_collection"] == collection
            result.update(status="LOCAL_PARTITION_EVIDENCE_MATCH_ONLY", executed=len(collection["nodeids"]))
            from xml.etree import ElementTree as ET
            from scripts import rc6_ci_pytest_identity as identity
            xml=ET.Element("testsuites")
            suite=ET.SubElement(xml,"testsuite",tests=str(len(collection["nodeids"])),failures="0",errors="0",skipped="0")
            for node in collection["nodeids"]:
                case=ET.SubElement(suite,"testcase",name="synthetic")
                properties=ET.SubElement(case,"properties")
                ET.SubElement(properties,"property",name=identity.PROPERTY,value=identity.nodeid_digest(node))
            payloads.update({"executed.json": canonical(collection), "junit.xml": ET.tostring(xml,encoding="utf-8")})
        evidence = Path(kwargs["evidence_parent"]) / "sealed"
        evidence.mkdir(mode=0o700)
        for name, data in payloads.items():
            path = evidence/name
            path.write_bytes(data)
            path.chmod(0o400)
        evidence.chmod(0o500)
        result.update(local_evidence_dir=str(evidence), file_sha256={n:digest(v) for n,v in payloads.items()})
        return result
    return {"pins_json": raw, "expected_pins_sha256": digest(raw), "bundles": bundles,
            "private_parent": parent, "runtime_inputs": runtime_inputs, "runtime_adapter": adapter}, calls


def _independent_anchor_fixture(pins, collection):
    # Synthetic custodian only: no production collector self-approval.
    anchor = {"schema": "rc6.control-local-collection-set.v1", "purpose": "OFFHOST_PHASE_EXECUTION_ONLY",
              "identity": pins["identity"], "plan_sha256": pins["plan_sha256"],
              "ingress_pins_sha256": digest(canonical(pins)), "runtime_binding_sha256": collection["runtime_binding_sha256"],
              "collector_job_id": 101, "execution_job_id": 102, "phases": {}}
    for phase, data in collection["phase_payloads"].items():
        raw = data["collected.json"]
        manifest = json.loads(raw)
        anchor["phases"][phase] = {"source_sha": manifest["source_sha"], "source_tree_sha": manifest["source_tree_sha"],
                                  "scope_sha256": collection["phases"][phase]["scope_sha256"],
                                  "collection_sha256": manifest["collection_sha256"],
                                  "bytes_sha256": digest(raw), "bytes_size": len(raw)}
    return anchor


def test_two_role_orchestration_uses_distinct_real_sterile_roots_and_pinned_collection(inputs, monkeypatch):
    from scripts import rc6_control_phase_orchestration as orchestration
    common, calls = _role_fixture(inputs, monkeypatch)
    collected = orchestration.collect_control_pair(**common, collector_job_id=101)
    assert collected["status"] == "LOCAL_CONTROL_COLLECTION_PAIR_MATCH_ONLY"
    assert collected["private_workspace_discarded"] is True
    assert not list(common["private_parent"].iterdir())
    anchor = _independent_anchor_fixture(inputs[0], collected)
    raw = canonical(anchor)
    execution_parent = common["private_parent"].parent/"execution-private"
    execution_parent.mkdir(mode=0o700)
    executed = orchestration.execute_control_pair(**{**common,"private_parent":execution_parent},
        collector_job_id=101, execution_job_id=102, collection_anchor_json=raw,
        expected_collection_anchor_sha256=digest(raw),
        collections={phase:data["collected.json"] for phase,data in collected["phase_payloads"].items()})
    assert executed["status"] == "LOCAL_CONTROL_EXECUTION_PAIR_MATCH_ONLY"
    assert executed["private_workspace_discarded"] is True
    assert [row[:2] for row in calls] == [("COLLECT","HISTORICAL"),("COLLECT","CURRENT"),
                                          ("EXECUTE","HISTORICAL"),("EXECUTE","CURRENT")]
    assert all(not path.exists() for _,_,source,evidence in calls for path in (source,evidence))
    assert len({row[2] for row in calls}) == 4
    assert set(executed["phase_payloads"]["CURRENT"]) == {"collected.json","executed.json","junit.xml"}
    for result in (collected,executed):
        for flag in ("release_authority","automatic_go","physical_custody_certified","trusted_runtime_adapter_authenticated",
                     "independent_collection_certified","actual_runner_execution_verified"):
            assert result[flag] is False


@pytest.mark.parametrize("defect", ["no_adapter","anchor_digest","same_job","wrong_scope","wrong_runtime","swapped_bytes",
                                     "wrong_run","wrong_collection_digest","missing_phase"])
def test_two_role_orchestration_holds_before_any_unanchored_execution(inputs, monkeypatch, defect):
    from scripts import rc6_control_phase_orchestration as orchestration
    common, calls = _role_fixture(inputs, monkeypatch)
    if defect == "no_adapter":
        with pytest.raises(orchestration.OrchestrationHold):
            orchestration.collect_control_pair(**{**common,"runtime_adapter":None},collector_job_id=101)
        assert not calls
        return
    collected = orchestration.collect_control_pair(**common,collector_job_id=101)
    calls.clear()
    anchor = _independent_anchor_fixture(inputs[0],collected)
    collections = {phase:data["collected.json"] for phase,data in collected["phase_payloads"].items()}
    job = 102
    if defect == "same_job": anchor["execution_job_id"]=job=101
    if defect == "wrong_scope": anchor["phases"]["CURRENT"]["scope_sha256"]="3"*64
    if defect == "wrong_runtime": anchor["runtime_binding_sha256"]="3"*64
    if defect == "swapped_bytes": collections["CURRENT"]=collections["HISTORICAL"]
    if defect == "wrong_run": anchor["identity"]["run_id"]+=1
    if defect == "wrong_collection_digest": anchor["phases"]["CURRENT"]["collection_sha256"]="3"*64
    if defect == "missing_phase": del anchor["phases"]["HISTORICAL"]
    raw=canonical(anchor)
    with pytest.raises(orchestration.OrchestrationHold):
        orchestration.execute_control_pair(**common,collector_job_id=101,execution_job_id=job,
            collection_anchor_json=raw,expected_collection_anchor_sha256=("9"*64 if defect=="anchor_digest" else digest(raw)),
            collections=collections)
    assert not calls
    assert not list(common["private_parent"].iterdir())


@pytest.mark.parametrize("defect", ["binding","namespace","authority","file_digest","role_job","path_escape","ambient_runner"])
def test_two_role_orchestration_refuses_unsealed_or_misbound_adapter_receipt(inputs, monkeypatch, defect):
    from scripts import rc6_control_phase_orchestration as orchestration
    common, calls = _role_fixture(inputs, monkeypatch)
    actual = common["runtime_adapter"]
    def malformed(**kwargs):
        receipt = actual(**kwargs)
        if defect == "binding": receipt["runtime_binding_sha256"] = "3"*64
        if defect == "namespace": receipt["namespace_drain_observed"] = False
        if defect == "authority": receipt["release_authority"] = True
        if defect == "file_digest": receipt["file_sha256"]["collected.json"] = "3"*64
        if defect == "role_job": receipt["role_job_id"] = 102
        if defect == "path_escape": receipt["local_evidence_dir"] = str(common["private_parent"])
        return receipt
    adapter = runner.collect_control_partition if defect == "ambient_runner" else malformed
    with pytest.raises(orchestration.OrchestrationHold):
        orchestration.collect_control_pair(**{**common,"runtime_adapter":adapter},collector_job_id=101)
    assert len(calls) == (0 if defect == "ambient_runner" else 1)
    assert not list(common["private_parent"].iterdir())


def test_two_role_orchestration_rejects_resealed_invalid_junit_before_export(inputs, monkeypatch):
    from scripts import rc6_control_phase_orchestration as orchestration
    common, calls = _role_fixture(inputs, monkeypatch)
    collection = orchestration.collect_control_pair(**common, collector_job_id=101)
    anchor = canonical(_independent_anchor_fixture(inputs[0], collection))
    actual = common["runtime_adapter"]
    def malformed(**kwargs):
        receipt = actual(**kwargs)
        junit = Path(receipt["local_evidence_dir"])/"junit.xml"
        junit.chmod(0o600)
        raw=b"<testsuite tests='0' failures='0' errors='0' skipped='0'/>"
        junit.write_bytes(raw)
        junit.chmod(0o400)
        receipt["file_sha256"]["junit.xml"] = digest(raw)
        return receipt
    calls.clear()
    with pytest.raises(orchestration.OrchestrationHold):
        orchestration.execute_control_pair(**{**common,"runtime_adapter":malformed},collector_job_id=101,execution_job_id=102,
            collection_anchor_json=anchor,expected_collection_anchor_sha256=digest(anchor),
            collections={phase:data["collected.json"] for phase,data in collection["phase_payloads"].items()})
    assert len(calls) == 1
    assert not list(common["private_parent"].iterdir())


def _cp311_fake_root(tmp_path):
    root=tmp_path/"cp311"
    root.mkdir(mode=0o700)
    (root/"python/bin").mkdir(parents=True)
    executable=root/"python/bin/python3.11"
    executable.write_bytes(b"not an executable, synthetic fixture only")
    executable.chmod(0o700)
    (root/"python/lib/python3.11/lib-dynload").mkdir(parents=True)
    (root/"python/lib/libpython3.11.so.1.0").write_bytes(b"synthetic libpython, never execute")
    (root/"site").mkdir()
    for name in ("pytest","_pytest"):
        directory=root/"site"/name
        directory.mkdir()
        (directory/"__init__.py").write_text("# synthetic only")
    return root


def test_cp311_launch_profile_composes_exact_existing_guard_and_bootstrap(tmp_path):
    from scripts import rc6_control_cp311_launch as launch
    from scripts import rc6_control_partition_namespace as namespace
    root=_cp311_fake_root(tmp_path)
    profile=launch.CP311LaunchProfile(root,"a"*64)
    parent=json.dumps({name:f"{name}:[123]" for name in namespace.NS})
    args=["plugin","{}","CURRENT","[]","[]"]
    argv=profile.python_argv(namespace_check=namespace.CHECK,runner_bootstrap=runner._BOOTSTRAP,
                             parent_namespace_json=parent,runner_args=args)
    assert profile.readonly_root == root
    assert profile.python_source == root/"python"
    assert profile.libpython_sha256 == digest(profile.private_libpython.read_bytes())
    profile.private_libpython.write_bytes(b"tampered synthetic library")
    with pytest.raises(launch.LaunchHold,match="LIBPYTHON_SOURCE_DRIFT"):
        profile.python_argv(namespace_check=namespace.CHECK,runner_bootstrap=runner._BOOTSTRAP,
                            parent_namespace_json=parent,runner_args=args)
    profile.private_libpython.write_bytes(b"synthetic libpython, never execute")
    assert argv[:5]==["/opt/hostedtoolcache/Python/3.11.18/x64/bin/python3.11","-I","-S","-B","-c"]
    code=argv[5]
    assert code==profile.startup_guard+namespace.CHECK+profile.overlay_guard+runner._BOOTSTRAP
    assert argv[6:]==[parent,*args]
    for check,boot,parents in ((namespace.CHECK+"\n",runner._BOOTSTRAP,parent),
                                (namespace.CHECK,runner._BOOTSTRAP+"\n",parent),
                                (namespace.CHECK,runner._BOOTSTRAP,"{}")):
        with pytest.raises(launch.LaunchHold):
            profile.python_argv(namespace_check=check,runner_bootstrap=boot,
                                parent_namespace_json=parents,runner_args=args)
    (root/"python/bin/python3.11").unlink()
    (root/"python/bin/python3.11").symlink_to("/usr/bin/python3")
    with pytest.raises(launch.LaunchHold):
        launch.CP311LaunchProfile(root,"a"*64)


@pytest.mark.parametrize("defect",["missing","symlink","writable","hardlink"])
def test_cp311_launch_profile_rejects_unsafe_private_library(tmp_path, defect):
    from scripts import rc6_control_cp311_launch as launch
    import os
    root=_cp311_fake_root(tmp_path)
    library=root/"python/lib/libpython3.11.so.1.0"
    if defect=="missing":
        library.unlink()
    elif defect=="symlink":
        library.unlink()
        library.symlink_to("/usr/lib/libpython3.11.so.1.0")
    elif defect=="writable":
        library.chmod(0o666)
    elif defect=="hardlink":
        os.link(library,library.parent/"other.so")
    with pytest.raises(launch.LaunchHold):
        launch.CP311LaunchProfile(root,"a"*64)


def _fake_cp311_bootstrap(profile, defect=None):
    """Execute trusted guard text only, with fake modules and local dummy paths."""
    import builtins
    import os
    import io
    import hashlib
    from types import SimpleNamespace as NS
    prefix=str(profile.python_prefix)
    overlay=str(profile.site_overlay)
    fake_sys=NS(version_info=NS(),implementation=NS(name="cpython",cache_tag="cpython-311",_multiarch="x86_64-linux-gnu"),
        flags=NS(isolated=1,no_site=1,dont_write_bytecode=1,ignore_environment=1,no_user_site=1,safe_path=True),
        executable=str(profile.executable),_base_executable=str(profile.executable),
        prefix=prefix,base_prefix=prefix,exec_prefix=prefix,base_exec_prefix=prefix,
        platform="linux",maxsize=2**63-1,byteorder="little",path=list(profile.stdlib_paths),modules={})
    from collections import namedtuple
    Version=namedtuple("Version","major minor micro releaselevel serial")
    fake_sys.version_info=Version(3,11,18,"final",0)
    library=str(profile.mapped_libpython)
    private_library=str(profile.private_libpython)
    info=os.stat(private_library)
    def fake_stat(path,**kwargs):
        if path == library and defect=="inode_alias":
            return NS(st_dev=info.st_dev,st_ino=info.st_ino+1,st_size=info.st_size,
                      st_mtime_ns=info.st_mtime_ns,st_ctime_ns=info.st_ctime_ns)
        return os.stat(private_library if path==library else path,**kwargs)
    fake_os=NS(path=os.path,statvfs=lambda path:NS(f_flag=os.ST_RDONLY),ST_RDONLY=os.ST_RDONLY,
               environ={"PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1"},stat=fake_stat,fstat=os.fstat,
               major=os.major,minor=os.minor)
    maps=f"7f00-7f10 r-xp 00000000 {os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x} {info.st_ino} {library}\n".encode()
    if defect=="missing_mapping":maps=b"7f00-7f10 r-xp 00000000 00:00 0 [vdso]\n"
    if defect=="ambient_mapping":maps=maps.replace(library.encode(),b"/usr/lib/libpython3.11.so.1.0")
    if defect=="deleted_mapping":maps=maps.rstrip()+b" (deleted)\n"
    if defect=="duplicate_ambient_mapping":maps+=maps.replace(library.encode(),b"/usr/lib/libpython3.11.so.1.0")
    if defect=="wrong_mapping_inode":maps=maps.replace(str(info.st_ino).encode(),str(info.st_ino+1).encode())
    if defect=="wrong_mapping_device":maps=maps.replace(f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}".encode(),b"fe:ff")
    if defect=="mapping_bound":maps=b"x"*(2*1024*1024+1)
    if defect=="lib_digest":profile.private_libpython.write_bytes(b"synthetic changed library bytes")
    def fake_open(path,*args,**kwargs):
        if path=="/proc/self/maps":
            return io.BytesIO(maps)
        return builtins.open(private_library if path==library else path,*args,**kwargs)
    fake_config=NS(get_platform=lambda:"linux-x86_64",get_config_var=lambda key:{
        "SOABI":"cpython-311-x86_64-linux-gnu","EXT_SUFFIX":".cpython-311-x86_64-linux-gnu.so",
        "MULTIARCH":"x86_64-linux-gnu"}.get(key))
    fake_pytest=NS(__file__=overlay+"/pytest/__init__.py")
    fake_internal=NS(__file__=overlay+"/_pytest/__init__.py")
    if defect=="version":fake_sys.version_info=Version(3,11,17,"final",0)
    if defect=="site_enabled":fake_sys.flags.no_site=0
    if defect=="ambient_path":fake_sys.path.insert(0,"/usr/lib/python3.11")
    if defect=="wrong_prefix":fake_sys.base_prefix="/usr"
    if defect=="ambient_import":fake_sys.modules["encodings"]=NS(__file__="/usr/lib/python3.11/encodings/__init__.py")
    if defect=="runtime_writable":fake_os.statvfs=lambda path:NS(f_flag=0)
    if defect=="ambient_pytest":fake_pytest.__file__="/usr/lib/python3.11/site-packages/pytest/__init__.py"
    if defect=="wrong_abi":fake_config.get_config_var=lambda key:"wrong"
    if defect=="python_env":fake_os.environ["PYTHONPATH"]="/tmp/untrusted"
    modules={"sys":fake_sys,"os":fake_os,"sysconfig":fake_config,"hashlib":NS(sha256=hashlib.sha256),"pytest":fake_pytest,"_pytest":fake_internal}
    def fake_import(name,*args,**kwargs):
        fake_sys.modules[name]=modules[name]
        return modules[name]
    state={"__builtins__":{**vars(builtins),"__import__":fake_import,"open":fake_open}}
    exec(compile(profile.startup_guard,"<synthetic-startup>","exec"),state)
    # The real integration must execute namespace.CHECK here. No namespace
    # probe or executable is launched by this synthetic guard fixture.
    exec(compile(profile.overlay_guard,"<synthetic-overlay>","exec"),state)
    return fake_sys


@pytest.mark.parametrize("defect",[None,"version","site_enabled","ambient_path","wrong_prefix","ambient_import",
                                    "runtime_writable","ambient_pytest","wrong_abi","python_env",
                                    "missing_mapping","ambient_mapping","deleted_mapping","duplicate_ambient_mapping",
                                    "wrong_mapping_inode","wrong_mapping_device","mapping_bound","inode_alias","lib_digest"])
def test_cp311_launch_binding_guard_rejects_ambient_imports_and_writable_runtime(tmp_path, defect):
    from scripts import rc6_control_cp311_launch as launch
    profile=launch.CP311LaunchProfile(_cp311_fake_root(tmp_path),"a"*64)
    if defect:
        with pytest.raises(SystemExit) as error:
            _fake_cp311_bootstrap(profile,defect)
        if defect in {"missing_mapping","ambient_mapping","deleted_mapping","duplicate_ambient_mapping",
                      "wrong_mapping_inode","wrong_mapping_device","mapping_bound","inode_alias","lib_digest"}:
            assert error.value.code==90
    else:
        state=_fake_cp311_bootstrap(profile)
        assert state.path==[*profile.stdlib_paths,str(profile.site_overlay)]


def test_cp311_adapter_requires_new_explicit_runner_hook_and_no_self_assertion(tmp_path):
    from scripts import rc6_control_cp311_launch as launch
    root=_cp311_fake_root(tmp_path)
    with pytest.raises(launch.LaunchHold):
        launch.make_runtime_adapter(None)
    calls=[]
    def hook(*,role,role_job_id,launch_profile,**kwargs):
        calls.append((role,role_job_id,launch_profile,kwargs))
        return {"status":"LOCAL_CONTROL_COLLECTION_SEAL_ONLY","role_job_id":role_job_id,
                "runtime_binding_sha256":launch_profile.runtime_binding_sha256,
                "cp311_launch_contract_sha256":launch_profile.contract_sha256,
                "namespace_drain_observed":True,"isolated_output_sealed":True,
                "trusted_provenance":"NO_VERIFICADO","release_authority":False,"automatic_go":False,
                "artifact_admission":False,"runtime_authority":False,"physical_custody_certified":False}
    adapter=launch.make_runtime_adapter(hook)
    runtime_args={"role":"COLLECT","role_job_id":101,"runtime_root":root,"runtime_binding_sha256":"a"*64,
                  "namespace_tool_pins":{"unshare":"1"*64,"bwrap":"2"*64,"setpriv":"3"*64}}
    result=adapter(**runtime_args)
    assert calls[0][2].readonly_root == root
    assert result["release_authority"] is False
    def forged(*,role,role_job_id,launch_profile,**kw):
        return {"status":"LOCAL_CONTROL_COLLECTION_SEAL_ONLY"}
    with pytest.raises(launch.LaunchHold):
        launch.make_runtime_adapter(forged)(**runtime_args)
    with pytest.raises(launch.LaunchHold):
        launch.make_runtime_adapter(runner.run_control_partition)
    with pytest.raises(launch.LaunchHold):
        adapter(**{**runtime_args,"namespace_tool_pins":None})
    assert len(calls)==1

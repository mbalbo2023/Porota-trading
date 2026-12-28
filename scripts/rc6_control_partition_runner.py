"""Unprivileged, offhost-only proposed evidence producer for one held phase.

The caller must isolate candidate execution from credentials, the issuer and
production, acquire authentic source/plan/collection and plugin pins, and
provide a sterile disposable subprocess/OS sandbox (including network and
descendant isolation). This code strips the child environment, checks local
content and keeps private read-only evidence. Local permissions and digests
are NOT physical custody, sandbox certification or release authority.
Never execute this producer in a trusted issuer/token context.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass

from scripts import rc6_ci_junit_quorum as junit
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_cp311_launch as cp311_launch
from scripts import rc6_control_partition_namespace as namespace
from scripts import rc6_dual_suite_plan as dual


TRUSTED_PLUGIN_FILES = ("rc6_ci_shard_quorum.py", "rc6_ci_pytest_identity.py")
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_PLUGIN_BYTES = 512 * 1024
TIMEOUT_SECONDS = 120

# -I removes cwd/user/PYTHONPATH from startup. Load only pinned identity
# plugin/dependency bytes in a temporary module namespace, REMOVE it before
# candidate tests import their own scripts, then register the trusted plugin
# object explicitly. The candidate cannot select the producer plugin by name.
# The external sandbox must still contain arbitrary code executed by pytest.
_BOOTSTRAP = r"""
import hashlib, json, os, pathlib, sys, types
import pytest
plugin_root, pin_json, phase, moved_json, argv_json = sys.argv[1:]
pins, moved, argv = json.loads(pin_json), set(json.loads(moved_json)), json.loads(argv_json)
os.umask(0o077)
names = ("rc6_ci_shard_quorum.py", "rc6_ci_pytest_identity.py")
if "scripts" in sys.modules:
    raise SystemExit(81)
package = types.ModuleType("scripts")
package.__path__ = []
sys.modules["scripts"] = package
for filename in names:
    p = pathlib.Path(plugin_root) / filename
    if p.is_symlink() or not p.is_file() or not 0 < p.stat().st_size <= 524288:
        raise SystemExit(81)
    raw = p.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pins[filename]:
        raise SystemExit(81)
    name = filename.removesuffix(".py")
    mod = types.ModuleType("scripts." + name)
    mod.__file__ = str(p)
    sys.modules[mod.__name__] = mod
    setattr(package, name, mod)
    exec(compile(raw, str(p), "exec"), mod.__dict__)
identity = package.rc6_ci_pytest_identity
for filename in names:
    del sys.modules["scripts." + filename.removesuffix(".py")]
del sys.modules["scripts"]

class Selection:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, config, items):
        if phase == "CURRENT":
            excluded = [item for item in items if item.nodeid in moved]
            if len(excluded) != len(moved) or {i.nodeid for i in excluded} != moved:
                raise pytest.UsageError("CONTROL_PHASE_MOVED_NODE_UNVERIFIED")
            items[:] = [i for i in items if i.nodeid not in moved]
            config.hook.pytest_deselected(items=excluded)

sys.path.insert(0, os.getcwd())
raise SystemExit(pytest.main(argv, plugins=[identity, Selection()]))
"""


class RunnerHold(ValueError):
    """Typed, sanitized local hold; never includes subprocess output."""


def require(condition, reason):
    if not condition:
        raise RunnerHold(reason)


def phase_selection(*, plan, expected, trusted_plan_sha256, phase):
    """Use the existing issuer's bound scope; exactly one phase, not both."""
    try:
        issuer._identity(expected)
        current, historical, moved, _ = issuer._scope(plan, trusted_plan_sha256)
        require(phase in issuer.PHASES, "CONTROL_RUNNER_PHASE_REQUIRED")
        historic = phase == "HISTORICAL"
        return {
            "phase": phase,
            "source_sha": dual.HISTORY if historic else expected["candidate_sha"],
            "source_tree_sha": dual.HISTORY_TREE if historic else expected["candidate_tree_sha"],
            "scope_sha256": dual._scope_digest(plan, phase),
            "selectors": sorted(historical) + sorted(moved) if historic else sorted(current),
            "excluded_exact_nodes": [] if historic else sorted(moved),
        }
    except RunnerHold:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise RunnerHold("CONTROL_RUNNER_PLAN_UNVERIFIED") from None


def _directory(value):
    path = Path(value).absolute()
    require(path.resolve(strict=True) == path and path.is_dir(),
            "CONTROL_RUNNER_DIRECTORY_UNVERIFIED")
    return path


def _read_regular(path, maximum, *, private=False, seal_digest=None):
    path = Path(path)
    require(path.resolve(strict=True) == path, "CONTROL_RUNNER_FILE_UNVERIFIED")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= maximum
                and (not private or (info.st_uid == os.getuid() and info.st_nlink == 1
                                     and not info.st_mode & 0o077)),
                "CONTROL_RUNNER_FILE_UNVERIFIED")
        raw = stream.read(maximum + 1)
        require(len(raw) == info.st_size, "CONTROL_RUNNER_FILE_CHANGED")
        if seal_digest is not None:
            require(hashlib.sha256(raw).hexdigest() == seal_digest,
                    "CONTROL_RUNNER_EVIDENCE_CHANGED")
            os.fchmod(stream.fileno(), 0o400)
        return raw


def _git(root, *args):
    # No inherited credentials, config, optional lock writes or fsmonitor.
    proc = subprocess.run(
        ["/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false",
         "-c", "core.untrackedCache=false", "-C", str(root), *args],
        check=False, capture_output=True, timeout=10,
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent",
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C.UTF-8"})
    require(proc.returncode == 0 and len(proc.stdout) <= 1024 * 1024,
            "CONTROL_RUNNER_GIT_UNVERIFIED")
    return proc.stdout.decode("utf-8", "strict").strip()


def _check_source(root, selected, plan):
    require((root / ".git").is_dir() and not (root / ".git").is_symlink()
            and _git(root, "rev-parse", "--show-toplevel") == str(root)
            and _git(root, "rev-parse", "HEAD") == selected["source_sha"]
            and _git(root, "rev-parse", "HEAD^{tree}") == selected["source_tree_sha"]
            and not _git(root, "status", "--porcelain", "--untracked-files=all",
                         "--ignored=matching"),
            "CONTROL_RUNNER_SOURCE_UNVERIFIED")
    for selector in selected["selectors"]:
        path = root / selector.split("::", 1)[0]
        _read_regular(path, 2 * 1024 * 1024)
    if selected["phase"] == "CURRENT":
        raw = _read_regular(root / dual.POLICY, 512 * 1024)
        require(dual.strict_json(raw) == plan, "CONTROL_RUNNER_PLAN_UNVERIFIED")
        _read_regular(root / ".github/control-ci-pytest.ini", 65536)


def _plugin_root(pins):
    require(type(pins) is dict and set(pins) == set(TRUSTED_PLUGIN_FILES),
            "CONTROL_RUNNER_PLUGIN_PINS_REQUIRED")
    root = Path(__file__).resolve().parent
    for name in TRUSTED_PLUGIN_FILES:
        raw = _read_regular(root / name, MAX_PLUGIN_BYTES)
        require(issuer._nonzero_hex(pins[name], dual.DIGEST)
                and hashlib.sha256(raw).hexdigest() == pins[name],
                "CONTROL_RUNNER_PLUGIN_PIN_MISMATCH")
    return root


@dataclass(frozen=True)
class ProfileStageSeal:
    stage: str
    drain: namespace.ProfileDrain


def _strict_profile_args(launch_profile, role_job_id, namespace_tool_pins):
    if launch_profile is None:
        require(role_job_id is None, "CONTROL_RUNNER_CP311_PROFILE_REQUIRED")
        return
    require(type(launch_profile) is cp311_launch.CP311LaunchProfile
            and type(role_job_id) is int and 0 < role_job_id < 10**19
            and type(namespace_tool_pins) is dict
            and set(namespace_tool_pins) == {"unshare","bwrap","setpriv"}
            and all(issuer._nonzero_hex(pin,dual.DIGEST) for pin in namespace_tool_pins.values()),
            "CONTROL_RUNNER_CP311_PROFILE_REQUIRED")


def _profile_paths(profile, root, parent):
    if profile is not None:
        require(not any(namespace._overlap(profile.readonly_root,path) for path in (root,parent)),
                "CONTROL_RUNNER_CP311_PATH_OVERLAP")


def _profile_drain(observed, profile):
    require(type(observed) is namespace.ProfileDrain
            and type(observed.exit_code) is int and observed.exit_code == 0
            and observed.contract_sha256 == profile.contract_sha256
            and observed.runtime_binding_sha256 == profile.runtime_binding_sha256,
            "CONTROL_RUNNER_CP311_DRAIN_UNVERIFIED")


def _phase_exit(observed, profile, stage):
    if profile is None:
        return observed
    require(type(observed) is ProfileStageSeal and observed.stage == stage,
            "CONTROL_RUNNER_CP311_STAGE_UNVERIFIED")
    _profile_drain(observed.drain,profile)
    return observed.drain.exit_code


def _profile_receipt(profile, role_job_id, observations, stages):
    if profile is None:
        return {}
    require(len(observations) == len(stages), "CONTROL_RUNNER_CP311_STAGE_UNVERIFIED")
    for observed, stage in zip(observations,stages):
        _phase_exit(observed,profile,stage)
    # Only called after the complete evidence directory is sealed readonly.
    # These fields bind local observations, NOT authenticated job identity,
    # source provenance, runtime custody or release authority.
    return {"role_job_id":role_job_id,"runtime_binding_sha256":profile.runtime_binding_sha256,
            "cp311_launch_contract_sha256":profile.contract_sha256,"cp311_launches_drained_sealed":len(stages)}


def _run_pytest(root, selected, plugin_root, pins, evidence, work, *, collect, namespace_tool_pins=None,
                launch_profile=None):
    require(launch_profile is None or (type(launch_profile) is cp311_launch.CP311LaunchProfile
            and type(namespace_tool_pins) is dict), "CONTROL_RUNNER_CP311_PROFILE_REQUIRED")
    home = work / ("collection-home" if collect else "execution-home")
    tmp = work / ("collection-tmp" if collect else "execution-tmp")
    home.mkdir(mode=0o700)
    tmp.mkdir(mode=0o700)
    output = evidence
    if namespace_tool_pins is not None:
        output = work / ("collection-output" if collect else "execution-output")
        output.mkdir(mode=0o700)
        info = output.lstat()
        output_identity = (info.st_dev, info.st_ino)
    manifest = output / ("collected.json" if collect else "executed.json")
    path = output / "junit.xml"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(tmp),
        "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "TZ": "UTC",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "RC6_CI_IDENTITY_PROOF": "1",
        "RC6_CI_SOURCE_SHA": selected["source_sha"],
        "RC6_CI_SOURCE_TREE_SHA": selected["source_tree_sha"],
        "RC6_CI_MANIFEST_PATH": str(manifest),
    }
    argv = ["-q", "-p", "no:cacheprovider", "--rootdir", str(root),
            "--basetemp", str(tmp / "pytest")]
    if selected["phase"] == "CURRENT":
        argv += ["-c", str(root / ".github/control-ci-pytest.ini"), "--noconftest"]
    # Historical phase preserves the old suite's default config; current
    # phase uses the existing independent control pytest config.
    argv += ["--collect-only"] if collect else ["--junitxml=" + str(path)]
    argv += selected["selectors"]
    encoded = json.dumps(argv)
    require(len(encoded.encode("utf-8")) < 120000,
            "CONTROL_RUNNER_ARGUMENT_BOUND")
    args = [str(plugin_root), json.dumps(pins), selected["phase"],
            json.dumps(selected["excluded_exact_nodes"]), encoded]
    if namespace_tool_pins is not None:
        code = namespace.run(timeout=TIMEOUT_SECONDS, env=env, pins=namespace_tool_pins,
                             root=root, plugin_files=[plugin_root / name for name in TRUSTED_PLUGIN_FILES],
                             writable=[home, tmp, output], python_code=_BOOTSTRAP, args=args,
                             **({} if launch_profile is None else {"launch_profile":launch_profile}))
        if launch_profile is not None:
            _profile_drain(code,launch_profile)
        # Namespace PID 1 has exited, killing all descendants. The independent
        # outer process owns final evidence, never mounted into either stage.
        _same_directory(output, output_identity)
        limits = {manifest.name: MAX_MANIFEST_BYTES}
        if not collect:
            limits["junit.xml"] = junit.MAX_XML_BYTES
        require(set(p.name for p in output.iterdir()) == limits.keys(),
                "CONTROL_NAMESPACE_OUTPUT_UNEXPECTED")
        for name, maximum in limits.items():
            raw = _read_regular(output / name, maximum, private=True)
            fd = os.open(evidence / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as stream:
                require(stream.write(raw) == len(raw), "CONTROL_NAMESPACE_SEALED_WRITE_UNVERIFIED")
        if launch_profile is not None:
            return ProfileStageSeal("COLLECTION" if collect else "EXECUTION",code)
        return code
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _BOOTSTRAP, *args],
        cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS, check=False)
    require(result.returncode == 0, "CONTROL_RUNNER_PYTEST_RED_OR_INCOMPLETE")
    return result.returncode


def _manifest(path):
    return shards._validate_manifest(dual.strict_json(
        _read_regular(path, MAX_MANIFEST_BYTES, private=True)))


def _same_directory(path, identity):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == identity
            and info.st_uid == os.getuid(), "CONTROL_RUNNER_EVIDENCE_DIRECTORY_CHANGED")


def _directory_mode(path, identity, mode):
    _same_directory(path, identity)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require((info.st_dev, info.st_ino) == identity, "CONTROL_RUNNER_EVIDENCE_DIRECTORY_CHANGED")
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def _phase_source_context(source_root, evidence_parent, selected, plan,
                          trusted_plugin_pins, namespace_tool_pins):
    root, parent = _directory(source_root), _directory(evidence_parent)
    info = parent.stat()
    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700
            and root != parent and root not in parent.parents,
            "CONTROL_RUNNER_PRIVATE_EVIDENCE_REQUIRED")
    _check_source(root, selected, plan)
    if namespace_tool_pins is not None:
        # The exact checkout is mounted readonly, INCLUDING .git for
        # historical controls. Require a sterile detached clone with no
        # persisted Git transport or credential config. Check names only;
        # never read/log possibly sensitive values. Not a secret scanner.
        config_names = _git(root, "config", "--local", "--no-includes", "--name-only", "--list")
        require(not any(name.lower().startswith(("http.", "credential.", "url.",
                                                 "remote.", "include.", "includeif.",
                                                 "core.sshcommand"))
                        for name in config_names.splitlines()),
                "CONTROL_NAMESPACE_CHECKOUT_CONFIG_UNVERIFIED")
    plugin_root = _plugin_root(trusted_plugin_pins)
    return root, parent, plugin_root


def _discard_evidence(evidence, identity):
    if evidence is not None and identity is not None:
        # Never chmod/delete a substituted path; leave it to sandbox disposal.
        with suppress(OSError, RunnerHold):
            _directory_mode(evidence, identity, 0o700)
            _same_directory(evidence, identity)
            shutil.rmtree(evidence)


def collect_control_partition(*, phase, plan, trusted_plan_sha256, expected,
                              collector_job_id, source_root, evidence_parent,
                              trusted_plugin_pins, namespace_tool_pins, launch_profile=None, role_job_id=None):
    """Collect and seal one phase, without executing its tests or granting trust.

    Run this entrypoint only in the separately acquired collector domain,
    never with issuer credentials. The expected identity and collector job ID
    are caller claims to be independently verified by the future custodian.
    A well-formed local sealed manifest is not an authenticated independent
    anchor. This function neither transfers it nor accepts it as authority.
    Explicit pinned namespace tools are mandatory; no local-only fallback.
    """
    evidence = evidence_identity = None
    try:
        require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0
                and 0 not in os.getgroups(), "CONTROL_RUNNER_UNPRIVILEGED_REQUIRED")
        require(type(collector_job_id) is int and collector_job_id > 0,
                "CONTROL_COLLECTION_JOB_ID_REQUIRED")
        require(type(namespace_tool_pins) is dict,
                "CONTROL_COLLECTION_NAMESPACE_REQUIRED")
        _strict_profile_args(launch_profile,role_job_id,namespace_tool_pins)
        require(launch_profile is None or collector_job_id == role_job_id, "CONTROL_COLLECTION_JOB_ID_REQUIRED")
        selected = phase_selection(plan=plan, expected=expected,
                                   trusted_plan_sha256=trusted_plan_sha256, phase=phase)
        root, parent, plugin_root = _phase_source_context(
            source_root, evidence_parent, selected, plan,
            trusted_plugin_pins, namespace_tool_pins)
        _profile_paths(launch_profile,root,parent)
        namespace.verify_tools(namespace_tool_pins)
        evidence = Path(tempfile.mkdtemp(prefix="rc6-control-collection-", dir=parent))
        initial = evidence.lstat()
        evidence_identity = (initial.st_dev, initial.st_ino)
        with tempfile.TemporaryDirectory(prefix="rc6-control-scratch-", dir=parent) as scratch:
            collection_observed = _run_pytest(root, selected, plugin_root, trusted_plugin_pins, evidence,
                               Path(scratch), collect=True, namespace_tool_pins=namespace_tool_pins,
                               **({} if launch_profile is None else {"launch_profile":launch_profile}))
            code = _phase_exit(collection_observed,launch_profile,"COLLECTION")
            require(type(code) is int and code == 0, "CONTROL_RUNNER_COLLECTION_RED_OR_INCOMPLETE")
            _check_source(root, selected, plan)
            _same_directory(evidence, evidence_identity)
            require({p.name for p in evidence.iterdir()} == {"collected.json"},
                    "CONTROL_COLLECTION_EVIDENCE_UNEXPECTED")
            path = evidence / "collected.json"
            raw = _read_regular(path, MAX_MANIFEST_BYTES, private=True)
            collected = shards._validate_manifest(dual.strict_json(raw))
            require((collected["source_sha"], collected["source_tree_sha"]) ==
                    (selected["source_sha"], selected["source_tree_sha"]),
                    "CONTROL_RUNNER_COLLECTION_IDENTITY_UNVERIFIED")
            issuer._check_node_scope(collected["nodeids"], phase,
                                     issuer._scope(plan, trusted_plan_sha256))
            digest = hashlib.sha256(raw).hexdigest()
        _same_directory(evidence, evidence_identity)
        require({p.name for p in evidence.iterdir()} == {"collected.json"},
                "CONTROL_COLLECTION_EVIDENCE_UNEXPECTED")
        _read_regular(path, MAX_MANIFEST_BYTES, private=True, seal_digest=digest)
        _directory_mode(evidence, evidence_identity, 0o500)
        return {"status": "LOCAL_CONTROL_COLLECTION_SEAL_ONLY", "identity": dict(expected),
                "collector_job_id": collector_job_id, "phase": phase,
                "source_sha": selected["source_sha"], "source_tree_sha": selected["source_tree_sha"],
                "scope_sha256": selected["scope_sha256"], "plan_sha256": trusted_plan_sha256,
                "collection_exit_code": code, "collected": len(collected["nodeids"]),
                "collection_sha256": collected["collection_sha256"],
                "file_sha256": {"collected.json": digest}, "local_evidence_dir": str(evidence),
                "trusted_provenance": "NO_VERIFICADO", "independent_collection_certified": False,
                "namespace_drain_observed": True, "isolated_output_sealed": True,
                "network_isolation_certified": False, "physical_custody_certified": False,
                "artifact_admission": False, "release_authority": False,
                "runtime_authority": False, "automatic_go": False,
                **_profile_receipt(launch_profile,role_job_id,[collection_observed],["COLLECTION"])}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RecursionError, subprocess.SubprocessError) as exc:
        _discard_evidence(evidence, evidence_identity)
        if isinstance(exc, RunnerHold):
            raise
        raise RunnerHold("CONTROL_COLLECTION_EVIDENCE_UNVERIFIED") from None


def run_control_partition(*, phase, plan, trusted_plan_sha256, expected,
                          source_root, evidence_parent, trusted_collection,
                          trusted_plugin_pins, namespace_tool_pins=None, launch_profile=None, role_job_id=None):
    """Execute one selected phase in a caller-isolated unprivileged QA runner.

    The independent full collection manifest is required before execution.
    Neither this manifest nor any producer evidence authenticates its origin;
    a separate independently authorized issuer must verify actual custody.
    Explicit independently pinned namespace tools enable strict Linux mode
    (no fallback), per-launch output isolation, and drain before outer sealing.
    Omission remains the existing local-only proposal, not hosted authority.
    """
    evidence = None
    evidence_identity = None
    try:
        require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0
                and 0 not in os.getgroups(), "CONTROL_RUNNER_UNPRIVILEGED_REQUIRED")
        _strict_profile_args(launch_profile,role_job_id,namespace_tool_pins)
        selected = phase_selection(plan=plan, expected=expected,
                                   trusted_plan_sha256=trusted_plan_sha256, phase=phase)
        anchor = shards._validate_manifest(trusted_collection)
        require((anchor["source_sha"], anchor["source_tree_sha"]) ==
                (selected["source_sha"], selected["source_tree_sha"]),
                "CONTROL_RUNNER_COLLECTION_IDENTITY_UNVERIFIED")
        issuer._check_node_scope(anchor["nodeids"], phase, issuer._scope(plan, trusted_plan_sha256))
        root, parent, plugin_root = _phase_source_context(
            source_root, evidence_parent, selected, plan,
            trusted_plugin_pins, namespace_tool_pins)
        _profile_paths(launch_profile,root,parent)
        if launch_profile is not None:
            namespace.verify_tools(namespace_tool_pins)
        evidence = Path(tempfile.mkdtemp(prefix="rc6-control-proof-", dir=parent))
        initial = evidence.lstat()
        evidence_identity = (initial.st_dev, initial.st_ino)
        with tempfile.TemporaryDirectory(prefix="rc6-control-scratch-", dir=parent) as scratch:
            work = Path(scratch)
            collection_observed = _run_pytest(
                root, selected, plugin_root, trusted_plugin_pins, evidence, work, collect=True,
                namespace_tool_pins=namespace_tool_pins,
                **({} if launch_profile is None else {"launch_profile":launch_profile}))
            collection_exit_code = _phase_exit(collection_observed,launch_profile,"COLLECTION")
            require(type(collection_exit_code) is int and collection_exit_code == 0,
                    "CONTROL_RUNNER_COLLECTION_RED_OR_INCOMPLETE")
            _check_source(root, selected, plan)
            _same_directory(evidence, evidence_identity)
            collected = _manifest(evidence / "collected.json")
            require(collected == anchor, "CONTROL_RUNNER_COLLECTION_MISMATCH")
            execution_observed = _run_pytest(root, selected, plugin_root, trusted_plugin_pins, evidence, work, collect=False,
                                    namespace_tool_pins=namespace_tool_pins,
                                    **({} if launch_profile is None else {"launch_profile":launch_profile}))
            exit_code = _phase_exit(execution_observed,launch_profile,"EXECUTION")
            _check_source(root, selected, plan)
            _same_directory(evidence, evidence_identity)
            require(_manifest(evidence / "collected.json") == anchor,
                    "CONTROL_RUNNER_COLLECTION_CHANGED")
            executed = _manifest(evidence / "executed.json")
            path = evidence / "junit.xml"
            raw_junit = _read_regular(path, junit.MAX_XML_BYTES, private=True)
            proof = junit.verify_junit(anchor, executed, path, exit_code)
            require(proof["junit_xml_sha256"] == hashlib.sha256(raw_junit).hexdigest(),
                    "CONTROL_RUNNER_JUNIT_CHANGED")
            issuer._check_junit_aggregates(path, proof)
        sizes = {"collected.json": MAX_MANIFEST_BYTES, "executed.json": MAX_MANIFEST_BYTES,
                 "junit.xml": junit.MAX_XML_BYTES}
        require(set(p.name for p in evidence.iterdir()) == sizes.keys(),
                "CONTROL_RUNNER_EVIDENCE_UNEXPECTED")
        digests = {name: hashlib.sha256(_read_regular(evidence / name, maximum, private=True)).hexdigest()
                   for name, maximum in sizes.items()}
        require(digests["junit.xml"] == proof["junit_xml_sha256"]
                and _manifest(evidence / "collected.json") == anchor
                and _manifest(evidence / "executed.json") == anchor,
                "CONTROL_RUNNER_EVIDENCE_CHANGED")
        _same_directory(evidence, evidence_identity)
        for name, maximum in sizes.items():
            _read_regular(evidence / name, maximum, private=True, seal_digest=digests[name])
        _directory_mode(evidence, evidence_identity, 0o500)
        return {"status": "LOCAL_PARTITION_EVIDENCE_MATCH_ONLY", "phase": phase,
                "source_sha": selected["source_sha"], "source_tree_sha": selected["source_tree_sha"],
                "scope_sha256": selected["scope_sha256"], "plan_sha256": trusted_plan_sha256,
                "collected": proof["discovered"], "executed": proof["executed"],
                "collection_sha256": anchor["collection_sha256"],
                "file_sha256": digests, "local_evidence_dir": str(evidence),
                "trusted_provenance": "NO_VERIFICADO", "physical_custody_certified": False,
                "namespace_drain_observed": namespace_tool_pins is not None,
                "isolated_output_sealed": namespace_tool_pins is not None,
                "network_isolation_certified": False, "release_authority": False,
                "artifact_admission": False, "runtime_authority": False, "automatic_go": False,
                **_profile_receipt(launch_profile,role_job_id,[collection_observed,execution_observed],
                                   ["COLLECTION","EXECUTION"])}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RecursionError, subprocess.SubprocessError) as exc:
        _discard_evidence(evidence, evidence_identity)
        if isinstance(exc, RunnerHold):
            raise
        raise RunnerHold("CONTROL_RUNNER_EVIDENCE_UNVERIFIED") from None


def launch_control_phase(*, role, role_job_id, launch_profile, **kwargs):
    """Explicit CP311 adapter hook. Never call the ambient legacy path."""
    require(type(launch_profile) is cp311_launch.CP311LaunchProfile
            and role in {"COLLECT","EXECUTE"}, "CONTROL_RUNNER_CP311_PROFILE_REQUIRED")
    _strict_profile_args(launch_profile,role_job_id,kwargs.get("namespace_tool_pins"))
    if role == "COLLECT":
        return collect_control_partition(launch_profile=launch_profile,role_job_id=role_job_id,**kwargs)
    return run_control_partition(launch_profile=launch_profile,role_job_id=role_job_id,**kwargs)

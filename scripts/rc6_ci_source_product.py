#!/usr/bin/env python3
"""Credential-free, network-isolated source product regression; never Predeploy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
from xml.etree import ElementTree as ET

from rc6_audit_evidence import sqlite_scratch
from scripts import rc6_ci_parallel_runner as parallel
from scripts import rc6_ci_sdk_partition as sdk
from scripts import rc6_dual_suite_plan as dual

ROOT = Path(__file__).resolve().parents[1]
SHA40 = re.compile(r"[0-9a-f]{40}\Z")
SHA64 = re.compile(r"[0-9a-f]{64}\Z")
ALLOWED_ENV = frozenset({
    "HOME", "PATH", "PWD", "SHLVL", "_", "LANG", "LC_ALL", "TZ",
    "RUNNER_TEMP", "TMPDIR", "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_REPOSITORY",
    "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE", "PYTHONHASHSEED",
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "MPLCONFIGDIR",
    "POROTA_MODE", "POROTA_EXECUTION_MODE",
})
FREE_FLOOR = 2 * 1024**3 + 2 * 192 * 1024**2 + sqlite_scratch.MAX_BYTES
SOCKET_SUFFIX = "rc6-ci-parallel-abcdefgh/t12a/test_stale_gateway_socket_recl0/gateway/market.sock"


class SourceProductRed(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise SourceProductRed(code)


def check_env(env):
    require(not (set(env) - ALLOWED_ENV), "SOURCE_PRODUCT_ENV_SCOPE_DENIED")
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("GITHUB_REPOSITORY") == "mbalbo2023/Porota-trading",
            "SOURCE_PRODUCT_HOSTED_CONTEXT_REQUIRED")
    require(env.get("POROTA_MODE") == "PRODUCTION_PAPER"
            and env.get("POROTA_EXECUTION_MODE") == "SIMULATION",
            "SOURCE_PRODUCT_PAPER_SCOPE_REQUIRED")
    require(env.get("PYTHONNOUSERSITE") == env.get("PYTHONDONTWRITEBYTECODE") == "1",
            "SOURCE_PRODUCT_PYTHON_SCOPE_REQUIRED")
    # CPython may otherwise inject LC_CTYPE during PEP 538 startup locale
    # coercion, defeating an otherwise exact env-i allowlist. Pin both
    # locale inputs; arbitrary LC_* variables are still denied.
    require(env.get("LC_ALL") == env.get("LANG") == "C.UTF-8",
            "SOURCE_PRODUCT_LOCALE_POLICY_REQUIRED")
    require(Path(env.get("HOME", "")).is_absolute() and bool(env.get("PATH")),
            "SOURCE_PRODUCT_ENV_SCOPE_DENIED")


def check_privileges(status, uid, gid, groups):
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    require(uid > 0 and gid > 0 and not groups, "SOURCE_PRODUCT_NONROOT_REQUIRED")
    require(uid == gid == 1000, "SOURCE_PRODUCT_UID_GID_REQUIRED")
    require(fields.get("NoNewPrivs", "").strip() == "1", "SOURCE_PRODUCT_PRIVILEGE_SCOPE_DENIED")
    for name in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        require(bool(re.fullmatch(r"0+", fields.get(name, "").strip())),
                "SOURCE_PRODUCT_PRIVILEGE_SCOPE_DENIED")


def check_network(interfaces, ipv4, ipv6):
    require({name for _, name in interfaces} == {"lo"}, "SOURCE_PRODUCT_NETWORK_NOT_ISOLATED")
    rows = ipv4.splitlines()
    require(bool(rows) and rows[0].split() and rows[0].split()[0] == "Iface",
            "SOURCE_PRODUCT_ROUTE_UNVERIFIED")
    require(all(row.split() and row.split()[0] == "lo" for row in rows[1:])
            and all(row.split() and row.split()[-1] == "lo" for row in ipv6.splitlines()),
            "SOURCE_PRODUCT_NETWORK_NOT_ISOLATED")


def check_docker_access(uid, home):
    for path in (Path("/run/docker.sock"), Path("/var/run/docker.sock"),
                 Path(f"/run/user/{uid}/docker.sock"), home / ".docker/run/docker.sock"):
        require(not os.access(path, os.W_OK), "SOURCE_PRODUCT_DOCKER_ACCESS_DENIED")


def check_scratch(repo, env):
    path = Path(env.get("RUNNER_TEMP", ""))
    require(str(path) == env.get("TMPDIR") and path.parent == Path("/var/tmp")
            and re.fullmatch(r"r6\.[A-Za-z0-9]{6}", path.name) is not None,
            "SOURCE_PRODUCT_SHORT_SCRATCH_REQUIRED")
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and info.st_gid == os.getegid()
            and stat.S_IMODE(info.st_mode) == 0o700
            and repo not in path.parents, "SOURCE_PRODUCT_SCRATCH_CUSTODY_DENIED")
    require(sqlite_scratch._storage_type(path) == "ext4", "SOURCE_PRODUCT_DISK_BACKED_SCRATCH_REQUIRED")
    require(shutil.disk_usage(path).free >= FREE_FLOOR, "SOURCE_PRODUCT_DISK_RESERVE_REQUIRED")
    require(len(os.fsencode(path / SOCKET_SUFFIX)) <= 107, "SOURCE_PRODUCT_SOCKET_PATH_TOO_LONG")
    return path


def check_source_copy(repo, scratch):
    # The normal runner checkout is never chowned or executed by the fixed
    # test identity. Require a detached, privately owned, independent copy.
    require(repo == scratch / "repo" and repo.resolve(strict=True) == repo,
            "SOURCE_PRODUCT_COPY_CUSTODY_DENIED")
    for path in (repo, repo / ".git"):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 1000
                and stat.S_IMODE(info.st_mode) == 0o700,
                "SOURCE_PRODUCT_COPY_CUSTODY_DENIED")
    for name in ("alternates", "http-alternates"):
        path = repo / ".git/objects/info" / name
        require(not path.exists() and not path.is_symlink(), "SOURCE_PRODUCT_COPY_CUSTODY_DENIED")
    remotes = quiet(repo, ["git", "remote"])
    head = quiet(repo, ["git", "symbolic-ref", "-q", "HEAD"])
    keys = quiet(repo, ["git", "config", "--local", "--name-only", "--list"])
    require(remotes.returncode == 0 and not remotes.stdout.strip() and head.returncode == 1
            and keys.returncode == 0 and not any(
                re.match(r"^(http\.|credential\.|url\.|core\.sshcommand$)", key, re.IGNORECASE)
                for key in keys.stdout.splitlines()),
            "SOURCE_PRODUCT_COPY_CUSTODY_DENIED")


def probe_sockets(path):
    """Actual AF_UNIX pathname and peer credentials; no model, retry, or skip."""
    try:
        with tempfile.TemporaryDirectory(prefix="rc6-ci-parallel-", dir=path) as folder:
            target = Path(folder) / "t12a/test_stale_gateway_socket_recl0/gateway/market.sock"
            target.parent.mkdir(parents=True)
            with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
                server.settimeout(2)
                client.settimeout(2)
                server.bind(str(target))
                server.listen(1)
                client.connect(str(target))
                conn, _ = server.accept()
                with conn:
                    peer = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    require(peer == (os.getpid(), os.geteuid(), os.getegid()),
                            "SOURCE_PRODUCT_PEER_CREDENTIAL_INVALID")
            with socket.socket(socket.AF_INET) as loopback:
                loopback.bind(("127.0.0.1", 0))
    except OSError:
        raise SourceProductRed("SOURCE_PRODUCT_NATIVE_SOCKET_UNAVAILABLE") from None


def quiet(repo, command, timeout=120):
    return subprocess.run(command, cwd=repo, capture_output=True, text=True,
                          timeout=timeout, check=False)


def verify_dependencies(repo):
    require(platform.python_version() == "3.12.16" and platform.machine() == "x86_64"
            and platform.system() == "Linux" and sys.prefix != sys.base_prefix
            and sysconfig.get_config_var("SOABI") == "cpython-312-x86_64-linux-gnu",
            "SOURCE_PRODUCT_PYTHON_VERSION_REQUIRED")
    script = str(repo / "scripts/porota_dependency_wheelhouse.py")
    for args in ([script, "verify", "--profile", "runtime"],
                 [script, "verify", "--profile", "archive", "--overlay", str(sdk.OVERLAY)],
                 ["-m", "pip", "check"]):
        require(quiet(repo, [sys.executable, "-B", *args]).returncode == 0,
                "SOURCE_PRODUCT_DEPENDENCY_SCOPE_DENIED")
    overlay = sdk.OVERLAY
    require(overlay.resolve(strict=True) == overlay and not os.access(overlay, os.W_OK),
            "SOURCE_PRODUCT_ARCHIVE_OVERLAY_MUTABLE")
    for path in overlay.rglob("*"):
        require(not path.is_symlink() and not os.access(path, os.W_OK),
                "SOURCE_PRODUCT_ARCHIVE_OVERLAY_MUTABLE")


def verify_native(repo):
    native = repo / "_rc6_json_bound.so"
    require(parallel._allow_image_generated_native_status(repo, "?? _rc6_json_bound.so"),
            "SOURCE_PRODUCT_NATIVE_CODEC_REQUIRED")
    outputs = []
    for args in (["-d"], ["--version-info"], ["--dyn-syms", "--wide"]):
        result = quiet(repo, ["readelf", *args, str(native)])
        require(result.returncode == 0, "SOURCE_PRODUCT_NATIVE_ABI_DENIED")
        outputs.append(result.stdout)
    und = [row.split()[7] for row in outputs[2].splitlines()
           if len(row.split()) >= 8 and row.split()[6] == "UND"]
    require("NEEDED" not in outputs[0] and "GLIBC_" not in outputs[1]
            and bool(und) and all(name.startswith(("Py", "_Py")) for name in und),
            "SOURCE_PRODUCT_NATIVE_ABI_DENIED")
    import rc6_json_codec as canonical
    codec = canonical._native_json_bound
    require(codec is not None and Path(codec.__file__).resolve() == native
            and codec.is_small({"actual": 1}, canonical.FrozenJSONDict) is True
            and codec.is_small(list(range(300)), canonical.FrozenJSONDict) is False
            and canonical.streamed_digest({"actual": 1}) == hashlib.sha256(b'{"actual":1}').hexdigest()
            and not hasattr(codec, "snapshot_encode") and not hasattr(codec, "snapshot_decode"),
            "SOURCE_PRODUCT_NATIVE_CODEC_REQUIRED")


def preflight(repo, sha, tree):
    require(repo.resolve(strict=True) == ROOT and repo == Path.cwd()
            and SHA40.fullmatch(sha) is not None and SHA40.fullmatch(tree) is not None,
            "SOURCE_PRODUCT_EXACT_SOURCE_REQUIRED")
    check_env(os.environ)
    check_privileges(Path("/proc/self/status").read_text(), os.geteuid(), os.getegid(), os.getgroups())
    check_network(socket.if_nameindex(), Path("/proc/net/route").read_text(),
                  Path("/proc/net/ipv6_route").read_text())
    check_docker_access(os.geteuid(), Path(os.environ["HOME"]))
    scratch = check_scratch(repo, os.environ)
    check_source_copy(repo, scratch)
    probe_sockets(scratch)
    parallel._verify_checkout(repo, sha, tree)
    dual.verify_source(repo)
    verify_dependencies(repo)
    verify_native(repo)
    return scratch


def positive(value):
    return type(value) is int and value > 0


FOUR_WORKER_MEMORY_RESERVE = 10 * 1024**3


def select_source_workers(cpu_count, memory_available):
    """Bound hosted source-only parallelism; unknown capacity keeps proven two."""
    if (type(cpu_count) is int and cpu_count >= 4 and
            type(memory_available) is int and memory_available >= FOUR_WORKER_MEMORY_RESERVE):
        return 4
    return parallel.SOURCE_ENGINEERING_WORKERS


def observed_source_capacity(proc=Path("/proc"), root=Path("/sys/fs/cgroup")):
    """Read effective Linux affinity, memory headroom and ancestor cgroup limits.

    No host mutation, allocation, network or load probe. Unknown/malformed
    capacity may not authorize the four-worker path.
    """
    try:
        cpus = len(os.sched_getaffinity(0))
        raw = (proc / "meminfo").read_text(encoding="ascii")
        available = re.findall(r"^MemAvailable:\s+([0-9]+) kB$", raw, re.MULTILINE)
        if len(available) != 1:
            return None, None
        memory = int(available[0]) * 1024
        groups = [line.split(":", 2)[2] for line in
                  (proc / "self/cgroup").read_text(encoding="utf-8").splitlines()
                  if line.startswith("0::")]
        if len(groups) != 1:
            return None, None
        relative = Path(groups[0])
        if not relative.is_absolute() or ".." in relative.parts:
            return None, None
        group = root.joinpath(*relative.parts[1:])
        if not group.is_dir() or root not in (group, *group.parents):
            return None, None
        for current in (group, *(p for p in group.parents if p == root or root in p.parents)):
            cpu = current / "cpu.max"
            if cpu.exists():
                quota, period = cpu.read_text(encoding="ascii").split()
                period = int(period)
                if period <= 0:
                    return None, None
                if quota != "max":
                    cpus = min(cpus, int(quota) // period)
            limit = current / "memory.max"
            if limit.exists():
                maximum = limit.read_text(encoding="ascii").strip()
                if maximum != "max":
                    used = int((current / "memory.current").read_text(encoding="ascii"))
                    memory = min(memory, max(0, int(maximum) - used))
        return cpus, memory
    except (OSError, ValueError, AttributeError, IndexError):
        return None, None


def verify_receipt(proof, sha, tree, junit, *, expected_workers=parallel.SOURCE_ENGINEERING_WORKERS, a14_required=False, a14_expected_history=None):
    require(type(proof) is dict and proof.get("schema_version") == 1
            and proof.get("status") == "SOURCE_ENGINEERING_PRODUCT_QUORUM_GREEN"
            and proof.get("source_sha") == sha and proof.get("source_tree_sha") == tree
            and proof.get("artifact_admission") is False and proof.get("automatic_go") is False
            and proof.get("runtime_authority") is False and proof.get("ci_activated") is False
            and proof.get("shards") == 16
            and type(proof.get("execution_workers")) is int
            and type(expected_workers) is int and expected_workers in parallel.SOURCE_ENGINEERING_WORKER_OPTIONS
            and proof["execution_workers"] == expected_workers
            and proof.get("worker_isolation") == "PRIVATE_CHECKOUT_PER_WORKER"
            and positive(proof.get("discovered")) and type(proof.get("executed")) is int
            and proof["executed"] == proof["discovered"], "SOURCE_PRODUCT_QUORUM_INVALID")
    phases = proof.get("phase_elapsed_ms")
    require(type(phases) is dict and set(phases) == {"collect", "parallel_test", "quorum"}
            and all(type(value) is int and 0 <= value <= 3600000 for value in phases.values()),
            "SOURCE_PRODUCT_QUORUM_INVALID")
    partition = proof.get("sdk_partition")
    require(type(partition) is dict and partition.get("schema") == "rc6.ci.sdk-partition.v1"
            and partition.get("active_scope_verified") == "SDK_ABSENT"
            and partition.get("archive_scope_verified") == "PINNED_OFFHOST_OVERLAY_ONLY"
            and partition.get("discovery_scope_verified") == "ARCHIVE_DISCOVERY_ONLY"
            and positive(partition.get("active_collected_executed"))
            and positive(partition.get("archive_collected_executed"))
            and partition["active_collected_executed"] + partition["archive_collected_executed"]
                == proof["discovered"], "SOURCE_PRODUCT_SDK_QUORUM_INVALID")
    routed = 0
    a14_observed = proof.get("a14_route")
    require(type(a14_required) is bool and (a14_observed is not None)==a14_required,
            "SOURCE_PRODUCT_A14_ROUTE_INVALID")
    if a14_required:
        from scripts import rc6_a14_canonical_route as a14
        require(type(a14_observed) is dict and a14_observed.get("current_execution_verified") is True,
                "SOURCE_PRODUCT_A14_ROUTE_INVALID")
        try:
            check = a14.complete_current({**a14_observed,"current_execution_verified":False},
                        role="product",executed=proof["executed"])
            require(check==a14_observed,"SOURCE_PRODUCT_A14_ROUTE_INVALID")
        except (ValueError,TypeError):
            raise SourceProductRed("SOURCE_PRODUCT_A14_ROUTE_INVALID") from None
        if a14_expected_history is not None:
            require(type(a14_expected_history) is dict and all(
                    a14_observed.get(k)==v for k,v in a14_expected_history.items()),
                    "SOURCE_PRODUCT_A14_ARCHIVE_MISMATCH")
        from scripts import rc6_a14_provisioner_supplement as provisioner
        require(a14_observed.get("supplemental_provisioner")==provisioner.acquired_receipt_fields(),
                "SOURCE_PRODUCT_A14_SUPPLEMENT_REQUIRED")
        routed = a14.COUNTS["product"] + 1
        require(a14_observed["full_current"] == proof["discovered"]+routed,
                "SOURCE_PRODUCT_A14_ROUTE_INVALID")
    require(type(proof.get("retired_testcases")) is int and proof["retired_testcases"] >= 0
            and type(proof.get("globally_discovered")) is int
            and proof["globally_discovered"] == proof["discovered"] + proof["retired_testcases"] + routed,
            "SOURCE_PRODUCT_QUORUM_INVALID")
    info = junit.lstat()
    require(junit.resolve(strict=True) == junit and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 64 * 1024**2, "SOURCE_PRODUCT_JUNIT_CUSTODY_DENIED")
    raw = junit.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    require(proof.get("combined_junit_sha256") == digest, "SOURCE_PRODUCT_JUNIT_CUSTODY_DENIED")
    try:
        require(b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper(),
                "SOURCE_PRODUCT_JUNIT_QUORUM_INVALID")
        xml = ET.fromstring(raw)
    except ET.ParseError:
        raise SourceProductRed("SOURCE_PRODUCT_JUNIT_QUORUM_INVALID") from None
    suites = list(xml)
    require(xml.tag == "testsuites" and len(suites) == 1 and suites[0].tag == "testsuite"
            and suites[0].get("tests") == str(proof["discovered"])
            and all(suites[0].get(name) == "0" for name in ("failures", "errors", "skipped"))
            and len(list(suites[0].iter("testcase"))) == proof["discovered"]
            and not any(node.tag in {"failure", "error", "skipped"} for node in xml.iter()),
            "SOURCE_PRODUCT_JUNIT_QUORUM_INVALID")
    require(isinstance(proof.get("collection_sha256"), str)
            and SHA64.fullmatch(proof["collection_sha256"]) is not None, "SOURCE_PRODUCT_QUORUM_INVALID")
    return {"schema": "rc6.source-product-regression.v1", "status": "SOURCE_ONLY_GREEN",
            "source_sha": sha, "source_tree_sha": tree, "discovered": proof["discovered"],
            "executed": proof["executed"], "globally_discovered": proof["globally_discovered"],
            "retired_testcases": proof["retired_testcases"],
            **({"a14_route":a14_observed} if a14_required else {}), "active": partition["active_collected_executed"],
            "archive": partition["archive_collected_executed"], "collection_sha256": proof["collection_sha256"],
            "junit_sha256": digest, "failures": 0, "errors": 0, "skipped": 0,
            "execution_workers": proof["execution_workers"], "worker_isolation": proof["worker_isolation"],
            "phase_elapsed_ms": phases,
            "image": "NOT_BUILT", "artifact": "NOT_CREATED",
            "native_fund_paper": "NOT_EXECUTED_ISOLATED_IMAGE_REQUIRED",
            "runtime": "NO_VERIFICADO", "real_orders_physical": "NO_VERIFICADO",
            "artifact_admission": False, "automatic_go": False}


def run(repo, sha, tree, *, a14_history=None, a14_archive=None):
    scratch = preflight(repo, sha, tree)
    from scripts import rc6_a14_canonical_route as a14
    archive=a14.reviewed_archive(repo,"product",acquired=a14_archive,replay_root=a14_history)
    require(archive is None or a14_history is None,"SOURCE_PRODUCT_A14_ROUTE_INVALID")
    archive_history=None
    if archive is not None:
        from scripts import rc6_a14_prior_archive as prior
        mapping=a14.parse_plan((repo/a14.PLAN).read_bytes())["product"]
        archive_history=prior.verify_projection("product",archive.read_bytes(),mapping,a14.CENSUSES["product"])
    workers = select_source_workers(*observed_source_capacity())
    with tempfile.TemporaryDirectory(prefix="rc6-source-proof-", dir=scratch) as temp:
        junit = Path(temp) / "product.junit.xml"
        result = quiet(repo, [sys.executable, "-B", "-m", "scripts.rc6_ci_parallel_runner",
                              "--source-engineering", "--source-workers", str(workers), "--schedule-diagnostic",
                              "--source-sha", sha, "--source-tree-sha", tree,
                              "--repo", str(repo), "--shards", "16", "--output-junit", str(junit),
                              *(["--a14-history",str(a14_history)] if a14_history is not None else []),
                              *(["--a14-prior-evidence",str(archive)] if archive is not None else [])],
                       timeout=3600)
        # No raw output or JUnit leaves the private runner.
        if result.returncode != 0:
            # Revalidate the bounded child receipt against the exact source;
            # never relay raw output or treat a red diagnostic as quorum.
            try:
                require(result.returncode == 2 and not result.stdout.strip(),
                        "SOURCE_PRODUCT_RUNNER_RED")
                diagnostic = parallel.parse_source_red_diagnostic(result.stderr, repo, sha, tree)
            except (ValueError, TypeError, OSError, subprocess.SubprocessError):
                raise SourceProductRed("SOURCE_PRODUCT_RUNNER_RED") from None
            print(parallel.SOURCE_RED_PREFIX + json.dumps(diagnostic, sort_keys=True, separators=(",", ":")),
                  file=sys.stderr)
            raise SourceProductRed("SOURCE_PRODUCT_RUNNER_RED")
        require(len(result.stdout) <= 256 * 1024, "SOURCE_PRODUCT_RUNNER_RED")
        lines = result.stdout.splitlines()
        require(len(lines) == 1 and lines[0].startswith("RC6_PARALLEL_PILOT="),
                "SOURCE_PRODUCT_QUORUM_INVALID")
        proof = verify_receipt(json.loads(lines[0].split("=", 1)[1]), sha, tree, junit, expected_workers=workers,
                               a14_required=a14_history is not None or archive is not None, a14_expected_history=archive_history)
        # Only after existing authenticated source-quorum checks. Never relay
        # raw child stderr, multiple lines, unknown keys, or test observations.
        try:
            from scripts.rc6_ci_shard_schedule_diagnostic import parse_source_capture, emit_report
            emit_report(parse_source_capture(getattr(result, "stderr", ""), expected_lanes=workers),
                        expected_lanes=workers)
        except Exception:
            pass
        return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-tree-sha", required=True)
    parser.add_argument("--a14-history", type=Path, default=None)
    parser.add_argument("--a14-prior-evidence", type=Path, default=None)
    args = parser.parse_args()
    try:
        proof = run(args.repo, args.source_sha, args.source_tree_sha, a14_history=args.a14_history,a14_archive=args.a14_prior_evidence)
    except SourceProductRed as exc:
        print("RC6_SOURCE_PRODUCT=RED|" + str(exc) + "|automatic_go=NO", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print("RC6_SOURCE_PRODUCT=RED|SOURCE_PRODUCT_CONTEXT_UNVERIFIED|automatic_go=NO", file=sys.stderr)
        return 2
    print("RC6_SOURCE_PRODUCT=" + json.dumps(proof, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

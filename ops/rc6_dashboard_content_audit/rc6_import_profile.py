"""OFFHOST measurement only, in an exact verified image with no network.

Imports named modules, never invokes application main, provider or role loop.
Results describe import-only residency, not closed runtime or live traffic.
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
import importlib
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
import threading
import time

DEFAULT_TARGETS = (
    "stdlib", "bv_paper_runtime", "be_paper_engine",
    "bf_production_paper_observer", "rc6_iol_market_gateway",
    "rc6_shadow_runtime.worker", "o_dashboard", "rc6_trader_dashboard.routes",
)
TARGETS = (*DEFAULT_TARGETS, "rc6_paper_operational_selector",
           "bn_telegram_bus", "bl_candle_engine", "cf_intraday_scalping",
           "di_caucion_cash_sweep_runtime_hf6", "rc6_performance.capture",
           "rc6_futures_visor")
SCHEMA = "rc6.import-only-profile.v1"
MAX_CHILD_OUTPUT = 512 * 1024
MARKER = b"RC6_IMPORT_PROFILE="
NATIVE_THREADS = {key: "1" for key in (
    "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
)}
SAFE_PROFILE = {
    "POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
    "POROTA_MODE": "PRODUCTION_PAPER",
    "DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER",
    "EXECUTION_MODE": "SIMULATION",
    "REAL_ORDER_CAPABILITY": "BLOCKED",
    "ALLOW_REAL_ORDERS": "false",
    "TZ": "America/Argentina/Buenos_Aires",
}
SMAPS = ("Rss", "Pss", "Private_Clean", "Private_Dirty",
         "Private_Hugetlb", "Swap", "SwapPss")


def memory():
    measured = {}
    try:
        with open("/proc/self/smaps_rollup", encoding="ascii") as stream:
            for line in stream:
                key, sep, rest = line.partition(":")
                if not sep or key not in SMAPS:
                    continue
                value, unit = rest.split()
                if unit != "kB":
                    raise ValueError("MEMORY_UNIT_UNVERIFIED")
                measured[key] = int(value)
    except (OSError, ValueError):
        return {"state": "NO_VERIFICADO"}
    if not {"Rss", "Pss", "Private_Clean", "Private_Dirty", "Swap"} <= measured.keys():
        return {"state": "NO_VERIFICADO"}
    try:
        with open("/proc/self/status", encoding="ascii") as stream:
            thread_count = next(int(line.split()[1]) for line in stream if line.startswith("Threads:"))
    except (OSError, ValueError, StopIteration):
        thread_count = None
    return {"state": "OBSERVED", "rss_kib": measured["Rss"], "pss_kib": measured["Pss"],
            "uss_kib": measured["Private_Clean"] + measured["Private_Dirty"],
            "private_hugetlb_kib": measured.get("Private_Hugetlb"),
            "swap_kib": measured["Swap"], "swap_pss_kib": measured.get("SwapPss"),
            "ru_maxrss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "native_threads": thread_count, "python_threads": threading.active_count()}


def package_root(path):
    if not isinstance(path, str):
        return None
    marker = "/site-packages/"
    if marker not in path:
        return None
    return path.split(marker, 1)[1].split("/", 1)[0] or None


def module_roots(names):
    roots = Counter()
    for name in names:
        module = sys.modules.get(name)
        # Vars() avoids invoking a lazy __getattr__ on a module during audit.
        attrs = vars(module) if module is not None else {}
        root = package_root(attrs.get("__file__"))
        if root:
            roots[root] += 1
    return dict(sorted(roots.items()))


def native_mapping_roots():
    roots = Counter()
    try:
        with open("/proc/self/maps", encoding="ascii", errors="replace") as stream:
            for line in stream:
                fields = line.rstrip("\n").split(maxsplit=5)
                if len(fields) != 6:
                    continue
                root = package_root(fields[5])
                if root:
                    roots[root] += 1
    except OSError:
        return {"state": "NO_VERIFICADO"}
    return {"state": "OBSERVED", "mapping_ranges_by_path_component": dict(sorted(roots.items()))}


class BoundedSink:
    """Suppress target module Python output without retaining its contents."""
    def __init__(self):
        self.characters = 0
    def write(self, text):
        self.characters += len(text)
        return len(text)
    def flush(self):
        pass


def side_effect_guard():
    attempts = Counter()
    network_events = {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                      "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto",
                      "socket.sendmsg", "socket.bind"}
    process_events = {"os.system", "os.exec", "os.posix_spawn", "os.fork", "os.forkpty",
                      "subprocess.Popen", "_posixsubprocess.fork_exec", "pty.spawn"}
    mutation_events = {"os.remove", "os.rmdir", "os.mkdir", "os.rename", "os.chmod",
                       "os.chown", "os.truncate", "os.link", "os.symlink", "os.utime",
                       "os.setxattr", "os.removexattr", "os.chdir", "os.fchdir",
                       "sqlite3.connect", "sqlite3.connect/handle"}
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    def guard(event, args):
        reason = None
        if event in network_events:
            reason = "NETWORK_ATTEMPT"
        elif event in process_events:
            reason = "PROCESS_ATTEMPT"
        elif event in mutation_events:
            reason = "MUTATION_OR_DB_OPEN_ATTEMPT"
        elif event == "open":
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else 0
            if ((isinstance(mode, str) and any(x in mode for x in "wax+")) or
                    (isinstance(flags, int) and flags & write_flags)):
                reason = "WRITABLE_OPEN_ATTEMPT"
        if reason:
            attempts[reason] += 1
            # Do not expose raw paths, payloads, endpoints, secret data or args.
            raise PermissionError(reason)
    sys.addaudithook(guard)
    return attempts


def child(target, app_root):
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_CHILD_OUTPUT, MAX_CHILD_OUTPUT))
    # -I and -B isolate startup; the caller supplies the verified source root.
    sys.path.insert(0, str(Path(app_root).resolve()))
    before_names = set(sys.modules)
    before = memory()
    before_native = native_mapping_roots()
    attempts = side_effect_guard()
    sink = BoundedSink()
    error_type = None
    t0 = time.monotonic_ns()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            if target != "stdlib":
                importlib.import_module(target)
        except Exception as exc:
            error_type = type(exc).__name__
    elapsed_ms = (time.monotonic_ns() - t0) / 1_000_000
    after_names = set(sys.modules)
    after = memory()
    after_native = native_mapping_roots()
    measured = before.get("state") == after.get("state") == "OBSERVED"
    # Threads or attempted side effects invalidate the import-only measurement
    # even if app catches the injected PermissionError and continues.
    threads_changed = (before.get("native_threads") != after.get("native_threads") or
                       before.get("python_threads") != after.get("python_threads"))
    state = ("SIDE_EFFECT_BLOCKED" if attempts else "IMPORT_ERROR" if error_type
             else "THREAD_COUNT_CHANGED" if threads_changed else
             "OBSERVED_IMPORT_ONLY" if measured else "NO_VERIFICADO")
    report = {
        "target": target, "state": state, "elapsed_ms": round(elapsed_ms, 3),
        "error_type": error_type, "side_effect_attempts": dict(attempts),
        "python_output_characters_suppressed": sink.characters,
        "modules_before": len(before_names), "modules_after": len(after_names),
        "new_module_count": len(after_names-before_names),
        "removed_module_count": len(before_names-after_names),
        "new_modules": sorted(after_names-before_names),
        "site_package_new_module_roots": module_roots(after_names-before_names),
        "site_package_all_module_roots": module_roots(after_names),
        "memory_before": before, "memory_after": after,
        "native_mappings_before": before_native, "native_mappings_after": after_native,
        "limits": "IMPORT_ONLY_NO_ROLE_LOOP_OR_PROVIDER; AUDIT_HOOK_BEST_EFFORT; EXTERNAL_SANDBOX_REQUIRED",
    }
    if measured:
        report["memory_delta_kib"] = {
            key: after[key]-before[key] for key in ("rss_kib", "pss_kib", "uss_kib",
                                                    "swap_kib", "ru_maxrss_kib")}
    # Single bounded marker. Native outputs are never relayed to the report.
    wire = MARKER + json.dumps(report, sort_keys=True).encode()
    if len(wire) > MAX_CHILD_OUTPUT//2:
        wire = MARKER + json.dumps({"target": target, "state": "RECEIPT_OVERSIZE"}).encode()
    print(wire.decode(), flush=True)


def isolated_environment(home):
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "TMPDIR": str(home),
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "XDG_CACHE_HOME": str(home / "cache"), "XDG_CONFIG_HOME": str(home / "config"),
            **SAFE_PROFILE, **NATIVE_THREADS}


def run_trial(target, app_root, timeout, script=None):
    script = Path(script or __file__).resolve()
    with tempfile.TemporaryDirectory(prefix="rc6-import-profile-") as path:
        home = Path(path)
        with (home/"output").open("w+b") as output:
            process = subprocess.Popen(
                [sys.executable, "-I", "-B", str(script), "--child", target,
                 "--app-root", str(app_root)],
                env=isolated_environment(home), cwd=home,
                stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                start_new_session=True,
            )
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                return {"target": target, "state": "TIMEOUT"}
            if process.returncode:
                return {"target": target, "state": "CHILD_FAILED",
                        "exit_code": process.returncode}
            output.seek(0)
            body = output.read(MAX_CHILD_OUTPUT+1)
            if len(body) > MAX_CHILD_OUTPUT:
                return {"target": target, "state": "RECEIPT_OVERSIZE"}
    markers = [line[len(MARKER):] for line in body.splitlines() if line.startswith(MARKER)]
    try:
        if len(markers) != 1:
            raise ValueError("marker")
        receipt = json.loads(markers[0])
        if receipt.get("target") != target:
            raise ValueError("target")
    except (ValueError, AttributeError):
        return {"target": target, "state": "RECEIPT_UNVERIFIED"}
    return receipt


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app-root", type=Path, default=Path("/app"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--source-tree")
    parser.add_argument("--image-id")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--target", action="append", choices=TARGETS,
                        help="repeat for an explicitly chosen allowed target; default core roles")
    parser.add_argument("--child")
    args = parser.parse_args()
    if args.child:
        if args.child not in TARGETS:
            parser.error("child target outside exact allowlist")
        return child(args.child, args.app_root)
    if not (1 <= args.repetitions <= 5 and 1 <= args.timeout <= 60):
        parser.error("1–5 repetitions; timeout 1–60s")
    if not args.output or not args.source_sha or not args.source_tree or not args.image_id:
        parser.error("required verification coordinates: source sha/tree, image-id and output")
    targets = tuple(args.target or DEFAULT_TARGETS)
    if len(set(targets)) != len(targets):
        parser.error("duplicate target")
    runs = []
    for repetition in range(args.repetitions):
        for target in targets:
            runs.append({"repetition": repetition+1,
                         **run_trial(target, args.app_root, args.timeout)})
    report = {"schema": SCHEMA, "scope": "OFFHOST_IMPORT_ONLY",
              "artifact_identity_supplied_by_runner": {
                  "source_sha": args.source_sha, "source_tree": args.source_tree,
                  "image_id": args.image_id,
              }, "isolated_environment": "CLEAN_NO_BROKER_OR_OPERATOR_CREDENTIALS",
              "fixed_safe_profile": SAFE_PROFILE, "fixed_native_thread_limits": NATIVE_THREADS,
              "targets": targets, "runs": runs, "limitations": [
                  "Disk or wheel bytes are not RSS/PSS/USS; process role was not started.",
                  "Native library side effects can evade Python audit hook: external read-only and network-none required.",
                  "Thread count changes indicate non-baseline behavior; no thread lifetime inference.",
                  "PSS is sample-time proportional sharing; no cross-process sum without same-time sample.",
                  "Import failure or side-effect block is not proof the role itself breaks in installed runtime.",
                  "Measured import-only residency does not equal CLOSED or OPEN runtime residency.",
              ]}
    args.output.write_text(json.dumps(report, sort_keys=True, indent=2)+"\n")


if __name__ == "__main__":
    main()

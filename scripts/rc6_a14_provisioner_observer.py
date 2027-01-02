"""Current-source supplemental provisioner observer, no route or GO.

The consumer validates the already sealed historical member independently of
CI orchestration. This producer exclusively owns isolation/preflight, exact
historical checkout verification and native observation subprocess execution.
The immutable historical producer remains at its original pinned source.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from scripts import rc6_a14_phase_capture_plugin as phase
from scripts.rc6_a14_provisioner_supplement import (
    HISTORIC_FILES, MODULE, MODULE_BLOB, PHASE_PIN, Hold, _checked_private,
    checked_context, make_observation, need, reduce_observation, sha,
)


def _verify_historical(root, scratch):
    from scripts import rc6_a14_canonical_route as route
    root = Path(root)
    need(root == scratch / "legacy" and root.resolve(strict=True) == root, "HISTORICAL_ROOT")
    for path in (root, root / ".git"):
        info = path.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 1000
             and stat.S_IMODE(info.st_mode) == 0o700, "HISTORICAL_COPY")
    for name in ("alternates", "http-alternates"):
        path = root / ".git/objects/info" / name
        need(not path.exists() and not path.is_symlink(), "HISTORICAL_COPY")
    route._historical_identity(root)
    need(not route._git(root, "remote").strip(), "HISTORICAL_REMOTE")
    keys = route._git(root, "config", "--local", "--name-only", "--list").decode("ascii")
    need(not any(re.match(r"^(http\.|credential\.|url\.|core\.sshcommand$)", k, re.I)
                 for k in keys.splitlines()), "HISTORICAL_CONFIG")
    for name, digest in HISTORIC_FILES.items():
        file = root / name
        need(file.resolve(strict=True) == file and file.is_file() and file.stat().st_nlink == 1
             and sha(file.read_bytes()) == digest, "HISTORICAL_SOURCE_PIN")
    need(route._git(root, "rev-parse", "HEAD:" + MODULE).decode().strip() == MODULE_BLOB,
         "HISTORICAL_BLOB")

def observe(context):
    """Actual hosted producer. No raw capture is exported and no REST here."""
    from scripts import rc6_ci_source_product as source
    repo = Path(__file__).resolve().parents[1]
    # Exact existing isolator checks identity, environment, nonroot/capability,
    # network, scratch, dependency and native runtime; no weaker local harness.
    scratch = source.preflight(repo, context["candidate_sha"], context["candidate_tree"])
    history = scratch / "legacy"
    _verify_historical(history, scratch)
    plugin = Path(phase.__file__).resolve(strict=True)
    need(plugin == repo / "scripts/rc6_a14_phase_capture_plugin.py"
         and sha(plugin.read_bytes()) == PHASE_PIN, "PLUGIN_PIN")
    with tempfile.TemporaryDirectory(prefix="a14p-", dir=scratch) as directory:
        temp = Path(directory)
        capture, junit = temp / "capture.json", temp / "junit.xml"
        cmd = [sys.executable, "-I", "-B", "-c",
               "import importlib.util,sys;from pathlib import Path;"
               "p=Path(sys.argv.pop(1));o=Path(sys.argv.pop(1));root=sys.argv.pop(1);"
               "s=importlib.util.spec_from_file_location('a14_capture',p);m=importlib.util.module_from_spec(s);"
               "sys.modules[s.name]=m;s.loader.exec_module(m);sys.path.insert(0,root);"
               "import pytest;raise SystemExit(pytest.main(sys.argv[1:],plugins=[m.CapturePlugin(o)]))",
               str(plugin), str(capture), str(history), "-q", "-p", "no:cacheprovider",
               "--rootdir=" + str(history), "-c", str(history / "pytest.ini"),
               "--junitxml=" + str(junit), "--basetemp=" + str(temp / "tmp"), MODULE]
        allow = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "RUNNER_TEMP",
                 "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "XDG_CACHE_HOME",
                 "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "MPLCONFIGDIR", "POROTA_MODE",
                 "POROTA_EXECUTION_MODE", "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "GITHUB_REPOSITORY")
        clean = {k: os.environ[k] for k in allow if k in os.environ}
        clean.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONDONTWRITEBYTECODE="1",
                     PYTHONNOUSERSITE="1", PYTHONHASHSEED="0")
        try:
            result = subprocess.run(cmd, cwd=history, env=clean, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=600, check=False)
            need(result.returncode == 0, "HISTORICAL_PROCESS")
            proof = reduce_observation(_checked_private(capture, phase.MAX_JSON),
                                       _checked_private(junit, phase.MAX_JUNIT), result.returncode)
            _verify_historical(history, scratch)
            source.parallel._verify_checkout(repo, context["candidate_sha"], context["candidate_tree"])
            need(sha(plugin.read_bytes()) == PHASE_PIN, "PLUGIN_DRIFT")
            return make_observation(context, proof)
        except (OSError, subprocess.SubprocessError):
            raise Hold("A14_PROVISIONER_SUPPLEMENT_HISTORICAL_PROCESS") from None

def main():
    parser = argparse.ArgumentParser(description="Hosted supplemental source-only observation")
    parser.add_argument("--source", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--workflow-sha", required=True)
    parser.add_argument("--event", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--attempt", required=True, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        context = checked_context(args.source, args.tree, args.workflow_sha, args.event,
                                  args.job, args.run_id, args.attempt)
        result = observe(context)
        sys.stdout.buffer.write(phase.canonical(result) + b"\n")
        return 0
    except Exception:
        # No traceback, token, paths, raw pytest output or fake result.
        print("A14_PROVISIONER_SUPPLEMENT=HOLD|runtime=NO_VERIFICADO", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

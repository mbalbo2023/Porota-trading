"""Source-only bridge: fail closed before credentials for unsupported old operations."""
import argparse
import re
import subprocess
import sys

LEGACY = frozenset({"config_parent_repair", "cold_inspect", "cold_recover", "cold_resume"})
SUPPORTED = LEGACY | {"inspect", "prepare"}


def authorize(root, operation, ref, actor, triggering_actor, expected_sha):
    if (operation not in SUPPORTED or ref != "refs/heads/main"
            or actor != "mbalbo2023" or triggering_actor != "mbalbo2023"):
        return "HOLD_LEGACY_CONTROL_IDENTITY"
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root,
                                      timeout=10, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return "HOLD_LEGACY_CONTROL_SOURCE"
    if not re.fullmatch(r"[a-f0-9]{40}", expected_sha) or sha != expected_sha:
        return "HOLD_LEGACY_CONTROL_SOURCE"
    try:
        paths = subprocess.check_output(["git", "ls-tree", "--name-only", "HEAD", "--",
                                         "entrypoint.py", "requirements.txt"], cwd=root,
                                        timeout=10, text=True).splitlines()
    except (OSError, subprocess.SubprocessError):
        return "HOLD_LEGACY_CONTROL_SOURCE"
    entrypoint, requirements = ("entrypoint.py" in paths, "requirements.txt" in paths)
    if entrypoint != requirements:
        return "HOLD_LEGACY_CONTROL_PARTIAL_APPLICATION"
    if entrypoint:
        return "HOLD_LEGACY_CONTROL_SOURCE_ONLY_BRIDGE"
    return "LEGACY_CONTROL_ADMITTED"


def main(argv=None):
    p = argparse.ArgumentParser()
    for name in ("root", "operation", "ref", "actor", "triggering-actor", "expected-sha"):
        p.add_argument("--" + name, required=True)
    a = p.parse_args(argv)
    result = authorize(a.root, a.operation, a.ref, a.actor, a.triggering_actor, a.expected_sha)
    print("RC6_LEGACY_HOST_ADMISSION=" + result + "|runtime=NO_VERIFICADO")
    return 0 if result == "LEGACY_CONTROL_ADMITTED" else 79


if __name__ == "__main__":
    sys.exit(main())

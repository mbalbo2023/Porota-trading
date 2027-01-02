"""Protected hosted supplemental archive acquisition, no release/route authority.

Run only from an independently reviewed, hash-pinned workflow with Python
-I -S. The unsealed bootstrap must HOLD before reading a token or invoking
transport. A later exact reviewed seal also requires re-pinning producer bytes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import types
import urllib.request


REPOSITORY = "mbalbo2023/Porota-trading"
RID = 1338680554
BRANCH = "rc6/323-integracion-unica-fix-forward-20261231"
PR = 1499
TOKEN = "RC6_A14_SUPPLEMENT_TOKEN"
PINS = {
    "rc6_a14_phase_capture_plugin": "2ac11af9c30b1fc269d9fe874193647e64fff02bdad1f2bfa178fc1680ffbbf2",
    "rc6_a14_provisioner_supplement": "03b7277369218873285db6f0e080de6b07df802f9f3fa48d5f324c2f98a1c82a",
    "rc6_a14_prior_acquisition": "5ff19fb4275aa0b8f4bac11ec251402b4e4a584af41b275a3cba891b505e10d4",
}
WORKFLOWS = (".github/workflows/ci.yml", ".github/workflows/porota-predeploy-v2.yml")


class Hold(ValueError):
    pass


def need(ok, code):
    if not ok:
        raise Hold("A14_PROVISIONER_ACQUISITION_" + code)


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _strict_pairs(pairs):
    out = {}
    for k, v in pairs:
        need(k not in out, "DUPLICATE_JSON")
        out[k] = v
    return out


def _bytes(path, bound):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        need(path.resolve(strict=True) == path and stat.S_ISREG(before.st_mode)
             and before.st_nlink == 1 and 0 < before.st_size <= bound, "FILE")
        with os.fdopen(os.dup(fd), "rb") as stream:
            raw = stream.read(bound + 1)
        after = os.fstat(fd)
        fields = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        need(len(raw) == before.st_size and fields(before) == fields(after) == fields(path.lstat()), "FILE_DRIFT")
        return raw
    finally:
        os.close(fd)


def _verified_sources(root):
    """Read exact reviewed bytes before executing any candidate module."""
    root = Path(root)
    need(root.resolve(strict=True) == root, "SOURCE_ROOT")
    raws = {name: _bytes(root / "scripts" / (name + ".py"), 512*1024) for name in PINS}
    need(all(_hash(raws[name]) == pin for name, pin in PINS.items()), "SOURCE_PIN")
    return raws


def _load_verified(raws):
    # No filesystem import from the candidate, no existing scripts namespace.
    need("scripts" not in sys.modules and not any("scripts."+name in sys.modules for name in PINS),
         "MODULE_NAMESPACE")
    package = types.ModuleType("scripts")
    package.__path__ = []
    sys.modules["scripts"] = package
    loaded = {}
    try:
        for name in PINS:
            qualified = "scripts." + name
            module = types.ModuleType(qualified)
            module.__package__ = "scripts"
            module.__file__ = "verified-a14/" + name + ".py"
            setattr(package, name, module)
            sys.modules[qualified] = module
            exec(compile(raws[name], module.__file__, "exec"), module.__dict__)
            loaded[name] = module
        return loaded
    except BaseException:
        for name in PINS:
            sys.modules.pop("scripts."+name, None)
        sys.modules.pop("scripts", None)
        raise


def _git(root, *args):
    env = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "LC_ALL": "C", "TZ": "UTC"}
    return subprocess.check_output(["/usr/bin/git", "-C", str(root), *args],
                                   env=env, timeout=15, stderr=subprocess.DEVNULL).decode("ascii").strip()


def _context(root, env, event):
    """Outer protected workflow supplies current exact candidate coordinates."""
    need(sys.flags.isolated and sys.flags.no_site and env.get("GITHUB_ACTIONS") == "true"
         and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
         and env.get("GITHUB_REPOSITORY") == REPOSITORY
         and env.get("GITHUB_REPOSITORY_ID") == str(RID)
         and env.get("GITHUB_RUN_ATTEMPT") == "1", "HOSTED_CONTEXT")
    wf = env.get("GITHUB_WORKFLOW_REF", "")
    kind = env.get("GITHUB_EVENT_NAME")
    event_repo = event.get("repository", {})
    need(type(event_repo.get("id")) is int and event_repo["id"] == RID
         and event_repo.get("full_name") == REPOSITORY, "EVENT_REPOSITORY")
    if kind == "pull_request":
        pr = event.get("pull_request", {})
        head, base = pr.get("head", {}), pr.get("base", {})
        need(type(pr.get("number")) is int and pr["number"] == PR
             and head.get("ref") == BRANCH and base.get("ref") == "main"
             and all(type(side.get("repo", {}).get("id")) is int
                     and side["repo"]["id"] == RID for side in (head, base))
             and wf == REPOSITORY + "/" + WORKFLOWS[0] + "@refs/pull/1499/merge", "PULL_CONTEXT")
        expected_sha = head.get("sha")
    elif kind in ("push", "workflow_dispatch"):
        expected_wf = WORKFLOWS[0] if kind == "push" else WORKFLOWS[1]
        need(env.get("GITHUB_REF") == "refs/heads/main"
             and env.get("GITHUB_REF_PROTECTED") == "true"
             and wf == REPOSITORY + "/" + expected_wf + "@refs/heads/main", "MAIN_CONTEXT")
        expected_sha = env.get("GITHUB_SHA")
        if kind == "push":
            need(event.get("ref") == "refs/heads/main" and event.get("after") == expected_sha
                 and event.get("forced") is False and event.get("deleted") is False, "PUSH_CONTEXT")
        else:
            need(event.get("inputs", {}).get("candidate_sha") == expected_sha, "DISPATCH_CONTEXT")
    else:
        raise Hold("A14_PROVISIONER_ACQUISITION_EVENT")
    need(type(expected_sha) is str and re.fullmatch("[0-9a-f]{40}", expected_sha)
         and _git(root, "rev-parse", "HEAD") == expected_sha
         and not _git(root, "status", "--porcelain", "--untracked-files=all"), "CANDIDATE_CONTEXT")


def _endpoints(supplement, seal):
    c = seal["context"]
    base = "/repos/" + REPOSITORY
    actions = base + "/actions/"
    run = actions + f"runs/{c['run_id']}/attempts/1"
    detail = actions + f"artifacts/{seal['artifact_id']}"
    contents = base + "/contents/"
    get = frozenset({
        run, run + "/jobs?per_page=100",
        actions + f"runs/{c['run_id']}/artifacts?per_page=100", detail,
        base + "/git/commits/" + c["candidate_sha"],
        base + "/git/commits/" + supplement.HISTORY,
        contents + supplement.WORKFLOW + "?ref=" + c["workflow_sha"],
        contents + supplement.WORKFLOW + "?ref=" + c["candidate_sha"],
        contents + "scripts/rc6_a14_provisioner_supplement.py?ref=" + c["candidate_sha"],
        contents + "scripts/rc6_a14_phase_capture_plugin.py?ref=" + c["candidate_sha"],
        contents + supplement.MODULE + "?ref=" + supplement.HISTORY,
    })
    return get, detail + "/zip"


def _readonly(prior, get, archive):
    """Inherited bounded transport, additionally deny every unsealed endpoint."""
    class SealedReadOnly(prior.ReadOnly):
        def request(self, path):
            need(type(path) is str and path in get | {archive}, "API_PATH")
            return urllib.request.Request("https://api.github.com"+path, headers={
                "Authorization": "Bearer "+self.token, "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "rc6-a14-supplement-readonly"},
                method="GET")

        def get(self, path):
            need(path in get, "API_PATH")
            return super().get(path)

        def archive(self, path, size):
            need(path == archive, "API_PATH")
            return super().archive(path, size)
    return SealedReadOnly


def acquire(root, env, event):
    """Acquire authenticated exact observation, never choose a seal from env."""
    raws = _verified_sources(root)
    # Production CLI -I -S starts with no scripts namespace.
    loaded = _load_verified(raws)
    supplement = loaded["rc6_a14_provisioner_supplement"]
    prior = loaded["rc6_a14_prior_acquisition"]
    phase = loaded["rc6_a14_phase_capture_plugin"]
    seal = supplement._official_seal()  # OFFICIAL=None => no token or REST.
    _context(root, env, event)
    get, archive = _endpoints(supplement, seal)
    token = env.pop(TOKEN, "")
    client_type = _readonly(prior, get, archive)
    row = supplement.acquire_official(client_type(token))
    del token
    raw = phase.canonical(row) + b"\n"
    need(_hash(raw) == seal["member_sha256"], "MEMBER_PIN")
    need(row["automatic_go"] is row["release_authority"] is row["route_admission"] is False
         and row["runtime"] == "NO_VERIFICADO", "NONAUTHORIZATION")
    prior.write_private(env["RUNNER_TEMP"], "provisioner-supplement", raw)
    return row


def main():
    try:
        root = Path(__file__).resolve().parents[1]
        # This event comes from the hosted workflow; it is not historical evidence.
        event_path = Path(os.environ["GITHUB_EVENT_PATH"]).resolve(strict=True)
        event = json.loads(_bytes(event_path, 2*1024*1024), object_pairs_hook=_strict_pairs)
        acquire(root, os.environ, event)
    except Exception:
        print("A14_PROVISIONER_SUPPLEMENT_ACQUISITION=HOLD|release=NO_VERIFICADO|runtime=NO_VERIFICADO",
              file=sys.stderr)
        return 2
    print("A14_PROVISIONER_SUPPLEMENT_ACQUISITION=OBSERVATION_VERIFIED_ONLY|route=HOLD|runtime=NO_VERIFICADO")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

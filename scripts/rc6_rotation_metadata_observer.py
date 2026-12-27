"""Protected-main, GitHub-hosted metadata observation only.

This is NOT the staged guest precheck or approval for it. No inputs, secret
inventory, guest transport, environment admission, artifact, or mutations.
Only a read-scoped ephemeral GitHub token in the single observation step is
used. Every CLI exit is HOLD; observations do not establish route exclusivity,
prior session closure, credential custody, or authorization to rotate/deploy.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.parse
import urllib.request

REPO = "mbalbo2023/Porota-trading"
REPO_ID = 1338680554
OWNER = "mbalbo2023"
OWNER_ID = 151845499
WORKFLOW_PATH = ".github/workflows/rc6-security-rotation-metadata-readonly.yml"
WORKFLOW_NAME = "RC6 security rotation metadata only (HOLD)"
WORKFLOW_REF = REPO + "/" + WORKFLOW_PATH + "@refs/heads/main"
HOLD = 79
ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com/repos/" + REPO
HISTORICAL_REF = "deploy/rc6-pr69-isolated-20260915"
HISTORICAL_SHA = "f7cdd37b0c8d73d7ad56a4572742714acb1141d3"
HISTORICAL_BRANCH_PATH = "/branches/" + urllib.parse.quote(HISTORICAL_REF, safe="")
# Previously evidenced coordinates; not a comprehensive route inventory.
KNOWN_ROUTES = {
    367852515: ".github/workflows/porota-deploy-v2-promote.yml",
    401188487: ".github/workflows/rc6-paper-rearm.yml",
}
WORKFLOW_STATES = {"active", "disabled_manually", "disabled_inactivity", "disabled_fork", "deleted"}
RUN_STATES = ("queued", "in_progress", "requested", "waiting", "pending")
MAX_JSON = 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}\Z")
DECIMAL = re.compile(r"[1-9][0-9]{0,18}\Z")


class MetadataHold(ValueError):
    """Fixed codes only; untrusted responses and tokens never reach output."""


def require(ok, code):
    if not ok:
        raise MetadataHold(code)


def sha_valid(value):
    return type(value) is str and SHA.fullmatch(value) and value != "0" * 40


def positive(value):
    return type(value) is int and value > 0


def object_pairs(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, "API_DUPLICATE_KEY")
        value[key] = item
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReadOnlyREST:
    """Allow-listed GitHub API GET URLs; no redirect or proxy token forwarding."""

    def __init__(self, token, run_id):
        require(type(token) is str and 0 < len(token) <= 1024 and
                not any(c.isspace() for c in token), "TOKEN_MISSING")
        require(positive(run_id), "RUN_ID_INVALID")
        self._token = token
        self._paths = {"", "/branches/main", HISTORICAL_BRANCH_PATH,
                       f"/actions/runs/{run_id}/attempts/1"}
        for workflow_id in KNOWN_ROUTES:
            path = f"/actions/workflows/{workflow_id}"
            self._paths.add(path)
            self._paths.update(path + f"/runs?status={status}&per_page=1" for status in RUN_STATES)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def get(self, path):
        require(type(path) is str and path in self._paths, "API_PATH_DENIED")
        request = urllib.request.Request(API + path, method="GET", headers={
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "rc6-security-rotation-metadata-readonly",
        })
        try:
            with self._opener.open(request, timeout=10) as response:
                require(response.status == 200 and response.geturl() == API + path,
                        "API_RESPONSE_INVALID")
                raw = response.read(MAX_JSON + 1)
            require(0 < len(raw) <= MAX_JSON, "API_RESPONSE_BUDGET")
            value = json.loads(raw, object_pairs_hook=object_pairs,
                               parse_constant=lambda _: require(False, "API_JSON_INVALID"))
            require(type(value) is dict, "API_RESPONSE_INVALID")
            return value
        except (OSError, ValueError, TypeError, RecursionError) as error:
            if isinstance(error, MetadataHold):
                raise
            raise MetadataHold("API_OBSERVATION_UNAVAILABLE") from None


def run_coords(env):
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO,
                "GITHUB_REPOSITORY_ID": str(REPO_ID), "GITHUB_ACTOR": OWNER,
                "GITHUB_ACTOR_ID": str(OWNER_ID), "GITHUB_TRIGGERING_ACTOR": OWNER,
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
                "GITHUB_REF_PROTECTED": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_WORKFLOW_REF": WORKFLOW_REF, "GITHUB_RUN_ATTEMPT": "1"}
    require(all(env.get(k) == v for k, v in expected.items()), "CONTEXT_INVALID")
    sha = env.get("GITHUB_SHA")
    run_id = env.get("GITHUB_RUN_ID")
    require(sha_valid(sha) and env.get("GITHUB_WORKFLOW_SHA") == sha and
            type(run_id) is str and DECIMAL.fullmatch(run_id), "SOURCE_COORDINATES_INVALID")
    return sha, int(run_id)


def repo_matches(row):
    return (type(row) is dict and type(row.get("id")) is int and row["id"] == REPO_ID
            and row.get("full_name") == REPO)


def actor_matches(row):
    return (type(row) is dict and type(row.get("id")) is int and row["id"] == OWNER_ID
            and row.get("login") == OWNER)


def verify_run(run, sha, run_id):
    require(run.get("id") == run_id and type(run.get("id")) is int
            and run.get("run_attempt") == 1 and type(run.get("run_attempt")) is int
            and run.get("head_sha") == sha and run.get("head_branch") == "main"
            and run.get("event") == "workflow_dispatch"
            and run.get("status") == "in_progress" and run.get("conclusion") is None
            and run.get("name") == WORKFLOW_NAME and positive(run.get("workflow_id"))
            and run.get("path") in {WORKFLOW_PATH, WORKFLOW_PATH + "@refs/heads/main",
                                    WORKFLOW_PATH + "@main", WORKFLOW_PATH + "@" + sha}
            and repo_matches(run.get("repository")) and repo_matches(run.get("head_repository"))
            and actor_matches(run.get("actor")) and actor_matches(run.get("triggering_actor")),
            "REMOTE_RUN_IDENTITY_INVALID")


def branch_sha(branch, name, protected_required=False):
    require(branch.get("name") == name and type(branch.get("commit")) is dict
            and sha_valid(branch["commit"].get("sha")) and type(branch.get("protected")) is bool
            and (not protected_required or branch["protected"] is True), "REMOTE_BRANCH_INVALID")
    return branch["commit"]["sha"]


def verify_checkout(sha, root=ROOT):
    def git(*args):
        process = subprocess.run(["/usr/bin/git", *args], cwd=root,
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                 env={"PATH": "/usr/bin:/bin", "LC_ALL": "C",
                                      "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        require(process.returncode == 0 and len(process.stdout) <= MAX_JSON, "CHECKOUT_UNVERIFIED")
        return process.stdout
    require(git("rev-parse", "HEAD") == (sha + "\n").encode()
            and git("status", "--porcelain", "--untracked-files=all") == b"",
            "CHECKOUT_UNVERIFIED")
    tree = git("rev-parse", "HEAD^{tree}").decode("ascii").strip()
    require(sha_valid(tree), "CHECKOUT_UNVERIFIED")
    workflow = git("show", "HEAD:" + WORKFLOW_PATH)
    path = root / WORKFLOW_PATH
    require(path.is_file() and not path.is_symlink() and path.read_bytes() == workflow,
            "CHECKOUT_UNVERIFIED")
    return tree, hashlib.sha256(workflow).hexdigest()


def count_run_state(client, path, workflow_id, status):
    row = client.get(path + f"/runs?status={status}&per_page=1")
    total, runs = row.get("total_count"), row.get("workflow_runs")
    require(type(total) is int and total >= 0 and type(runs) is list
            and len(runs) == min(total, 1), "ROUTE_RUN_COUNT_INVALID")
    if runs:
        one = runs[0]
        require(type(one) is dict and positive(one.get("id")) and
                one.get("workflow_id") == workflow_id and one.get("status") == status
                and repo_matches(one.get("repository")), "ROUTE_RUN_IDENTITY_INVALID")
    return total


def verify_route(row, workflow_id, workflow_path):
    require(type(row.get("id")) is int and row["id"] == workflow_id
            and row.get("path") == workflow_path and row.get("state") in WORKFLOW_STATES,
            "KNOWN_ROUTE_IDENTITY_INVALID")
    return row["state"]


def observe(env, client, *, checkout=verify_checkout):
    sha, run_id = run_coords(env)
    tree, workflow_digest = checkout(sha)
    run_path = f"/actions/runs/{run_id}/attempts/1"
    repo = client.get("")
    require(repo_matches(repo) and actor_matches(repo.get("owner")) and
            repo.get("default_branch") == "main", "REMOTE_REPO_IDENTITY_INVALID")
    verify_run(client.get(run_path), sha, run_id)
    require(branch_sha(client.get("/branches/main"), "main", True) == sha,
            "REMOTE_MAIN_SHA_DRIFT")
    historical_sha = branch_sha(client.get(HISTORICAL_BRANCH_PATH), HISTORICAL_REF)
    known = []
    for workflow_id, workflow_path in KNOWN_ROUTES.items():
        path = f"/actions/workflows/{workflow_id}"
        state = verify_route(client.get(path), workflow_id, workflow_path)
        counts = {}
        for status in RUN_STATES:
            counts[status] = count_run_state(client, path, workflow_id, status)
        # State is sampled before and after run counts. No claim of quiescence.
        require(state == verify_route(client.get(path), workflow_id, workflow_path),
                "KNOWN_ROUTE_STATE_DRIFT")
        known.append({"workflow_id": workflow_id, "state": state,
                      "nonterminal_run_counts": counts})
    require(branch_sha(client.get("/branches/main"), "main", True) == sha and
            branch_sha(client.get(HISTORICAL_BRANCH_PATH), HISTORICAL_REF) == historical_sha,
            "REMOTE_REF_SHA_DRIFT")
    verify_run(client.get(run_path), sha, run_id)
    return {"schema": "rc6.rotation.github-metadata-observation.v1",
            "state": "METADATA_OBSERVED_HOLD", "scope": "GITHUB_READ_ONLY",
            "repository": REPO, "run_id": run_id, "run_attempt": 1,
            "main_sha": sha, "main_tree_sha": tree, "workflow_sha256": workflow_digest,
            "observed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "main_protected_flag": True, "main_protection_details": "NO_VERIFICADO",
            "previous_historical_ref_sha": historical_sha,
            "historical_ref_matches_previously_evidenced_sha": historical_sha == HISTORICAL_SHA,
            "known_route_samples": known,
            "legacy_route_inventory_complete": "NO_VERIFICADO",
            "legacy_routes_frozen_and_quiescent": "NO_VERIFICADO",
            "production_environment": "NO_VERIFICADO",
            "credential_scope_and_custody": "NO_VERIFICADO",
            "prior_sessions_closed": "NO_VERIFICADO",
            "independent_approval": "NO_VERIFICADO", "guest_inventory": "NO_VERIFICADO",
            "runtime": "NO_VERIFICADO", "release_admission": False, "automatic_go": False}


def main():
    try:
        _, run_id = run_coords(os.environ)
        result = observe(os.environ, ReadOnlyREST(os.environ.get("GH_TOKEN"), run_id))
        safe = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
        print("RC6_SECURITY_ROTATION_METADATA=HOLD|" + safe)
    except (MetadataHold, OSError, ValueError, TypeError, KeyError, AttributeError,
            subprocess.SubprocessError, RecursionError):
        # No raw response/API exception, token, or untrusted environment output.
        print("RC6_SECURITY_ROTATION_METADATA=HOLD|reason=METADATA_UNVERIFIED")
    return HOLD


if __name__ == "__main__":
    raise SystemExit(main())

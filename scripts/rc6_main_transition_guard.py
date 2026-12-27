"""Source-only, one-time convergence of physically validated #322 into main.

Called only by checkpoint-attestation's immutable trusted base. A pass cannot
authorize deploy, activation of a new reference, or any host action.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from pathlib import PurePosixPath
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = "mbalbo2023/Porota-trading"
OWNER = "mbalbo2023"
WORKSTREAM = "RC6_MAIN_BASELINE322_BRIDGE_V1"
MARKER = WORKSTREAM
BRANCH = "transition/rc6-baseline322-main"
PRODUCT_REF = "deploy/rc6-pr69-isolated-20260915"
PRODUCT = "f7cdd37b0c8d73d7ad56a4572742714acb1141d3"
PRODUCT_TREE = "b71443d3fcf45095ad6e2bd3df20f7f98e80b732"
SOURCE = "1cd1b943057b2f35f17ebff7d7fb11c3e6615582"
RUN = 51943299218
RUNTIME_ARTIFACT = 17910712129
ZIP_SHA = "f1c5334eebebf3902d7003c3a32275c0b75749b204557340de94580eb7de394f"
IMAGE = "sha256:fd93135a37a5b7928654ca5d1b83f8524e42d98c31edc9538ee10b2e9070bfb3"
DOWNLOAD_SHA = "da801d7e41a8b1621619c0f9be8b0251cae3a6c872d94c3582f0c12736b3aee2"
RUNTIME_SHA = "11926d666ca77b4ff34382d36d09d7a12adec7876ba50aa94ff4b3b7252b970e"
DASHBOARD_SHA = "cb6cdf327eed22e82f77828534b7faecf307bd3a87fda13510eb222b7c0a1655"
RELEASE_ARTIFACT = 17897068364
RELEASE_DIGEST = "sha256:3f09cf0d3a299ec829197b0a358291bdc14f9265a1629fbfec78c00243d85fe7"
PREDEPLOY = 51906991239
# The control-plane overlay deliberately keeps existing main workflow bytes;
# source application modules remain exactly the physically deployed baseline.
MAIN_OVERLAP = frozenset({
    ".github/workflows/ci.yml",
    ".github/workflows/porota-deploy-v2-promote.yml",
    ".github/workflows/porota-rootless-host.yml",
    "AGENTS.md",
    "SECURITY.md",
    ".gitignore",
    # OFFHOST-only main control verifiers are supersets of the legacy product
    # modules, preserving the R251/R252 trust chain. Their control tests stay
    # exact from main as well; never overlay host/runtime modules.
    "scripts/rc6_ci_release_required_guard.py",
    "scripts/rc6_r163_artifact_byte_verifier.py",
    "tests/test_rc6_ci_release_required_guard.py",
    "tests/test_rc6_r163_artifact_byte_verifier.py",
})
POLICY_PATH = "ops/policy/porota-policy.yaml"
BRIDGE_JOBS = {
    ".github/workflows/porota-predeploy-v2.yml": ("product", "artifact-gate"),
    ".github/workflows/porota-deploy-v2-promote.yml": ("base", "promote"),
    ".github/workflows/porota-rootless-host.yml": ("base", "host"),
    ".github/workflows/rc6-paper-rearm.yml": ("product", "intent"),
}
SHA = re.compile(r"[a-f0-9]{40}\Z")
PATH = re.compile(r"[A-Za-z0-9_./@ -]{1,500}\Z")


class GuardError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise GuardError("RC6_MAIN_BRIDGE_" + reason)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_runtime_run(run):
    require(run.get("id") == RUN and run.get("run_number") == 322
            and run.get("run_attempt") == 1 and run.get("workflow_id") == 367852515
            and run.get("name") == "Porota Deploy V2 Promote"
            and run.get("event") == "workflow_dispatch"
            and run.get("head_sha") == PRODUCT and run.get("head_branch") == PRODUCT_REF
            and run.get("status") == "completed" and run.get("conclusion") == "success",
            "PHYSICAL_RUN_IDENTITY")


def validate_artifact_metadata(artifact):
    require(artifact.get("id") == RUNTIME_ARTIFACT
            and artifact.get("name") == f"porota-runtime-{RUN}-1"
            and artifact.get("expired") is False
            and artifact.get("size_in_bytes") == 803036
            and artifact.get("digest") == "sha256:" + ZIP_SHA,
            "PHYSICAL_ARTIFACT_METADATA")
    run = artifact.get("workflow_run") or {}
    require(run.get("id") == RUN and run.get("head_sha") == PRODUCT
            and run.get("head_branch") == PRODUCT_REF
            and run.get("repository_id") == 1338680554
            and run.get("head_repository_id") == 1338680554, "PHYSICAL_ARTIFACT_RUN")


def validate_physical_zip(raw):
    require(len(raw) == 803036 and sha256(raw) == ZIP_SHA, "PHYSICAL_ZIP_DIGEST")
    # ZIP digest is checked before any parse; per-entry byte limits also make
    # the source custody independent of a ZIP member's claimed size.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        docs = {}
        for name, digest in (("download.json", DOWNLOAD_SHA), ("runtime.json", RUNTIME_SHA),
                             ("dashboard-playwright.json", DASHBOARD_SHA)):
            require(archive.namelist().count(name) == 1, "PHYSICAL_RECEIPT_COUNT")
            info = archive.getinfo(name)
            require(info.file_size <= 2 * 1024 * 1024, "PHYSICAL_RECEIPT_SIZE")
            contents = archive.read(info)
            require(sha256(contents) == digest, "PHYSICAL_RECEIPT_DIGEST")
            docs[name] = json.loads(contents)
    d, r, b = (docs[k] for k in ("download.json", "runtime.json", "dashboard-playwright.json"))
    for obj in (d, r, b):
        require(obj.get("source_sha") == SOURCE and obj.get("source_tree") == PRODUCT_TREE
                and obj.get("image_id") == IMAGE, "PHYSICAL_SOURCE_MISMATCH")
    require(d.get("schema") == "porota.release.download.v1"
            and d.get("deployment_sha") == PRODUCT
            and d.get("run_id") == PREDEPLOY and d.get("run_attempt") == 1
            and d.get("artifact_id") == RELEASE_ARTIFACT
            and d.get("artifact_digest") == RELEASE_DIGEST, "PHYSICAL_DOWNLOAD")
    require(r.get("schema") == "porota.rootless.deploy.v1"
            and r.get("deployment_sha") == PRODUCT
            and r.get("download_receipt_sha256") == DOWNLOAD_SHA
            and r.get("attempt") == f"{RUN}-1"
            and r.get("state") == "VALIDADO_RUNTIME" and r.get("phase") == "COMPLETE"
            and r.get("operating_mode") == "PRODUCTION_PAPER"
            and r.get("execution_mode") == "SIMULATION"
            and type(r.get("real_orders_sent")) is int and r["real_orders_sent"] == 0
            and r.get("ppi_watch_touched") is False and r.get("boca_touched") is False
            and r.get("shadow_isolated") is True, "PHYSICAL_RUNTIME")
    require(b.get("schema") == "porota.dashboard.playwright.v1"
            and b.get("attempt") == f"{RUN}-1" and b.get("state") == "VERIFICADO"
            and b.get("read_only") is True
            and type(b.get("real_orders_sent")) is int and b["real_orders_sent"] == 0
            and b.get("javascript_error_count") == 0, "PHYSICAL_DASHBOARD")


def tree_entries(value, expected_sha):
    require(value.get("sha") == expected_sha and value.get("truncated") is False
            and isinstance(value.get("tree"), list) and len(value["tree"]) <= 10000,
            "TREE_RESPONSE")
    result = {}
    seen = set()
    for item in value["tree"]:
        path = item.get("path")
        kind = item.get("type")
        require(isinstance(path, str) and PATH.fullmatch(path) is not None
                and str(PurePosixPath(path)) == path and not path.startswith("/")
                and ".." not in path.split("/") and path not in seen, "TREE_PATH")
        seen.add(path)
        mode, sha = item.get("mode"), item.get("sha")
        require(isinstance(sha, str) and SHA.fullmatch(sha) is not None, "TREE_OBJECT")
        if kind == "tree":
            require(mode == "040000", "TREE_MODE")
            continue
        require(kind == "blob" and mode in {"100644", "100755", "120000"}, "TREE_MODE")
        result[path] = (mode, sha)
    return result


def git_blob_sha(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def authenticated_blob(fetch_json, sha):
    value = fetch_json("/git/blobs/" + sha)
    require(value.get("sha") == sha and value.get("encoding") == "base64"
            and type(value.get("size")) is int and 0 < value["size"] < 1024 * 1024
            and isinstance(value.get("content"), str), "SOURCE_BLOB_METADATA")
    try:
        raw = base64.b64decode(value["content"].replace("\n", ""), validate=True)
    except (ValueError, TypeError):
        raise GuardError("RC6_MAIN_BRIDGE_SOURCE_BLOB_ENCODING") from None
    require(len(raw) == value["size"] and git_blob_sha(raw) == sha, "SOURCE_BLOB_DIGEST")
    return raw


def hold_policy(raw):
    anchor = b"\ndeployment:\n"
    require(raw.count(anchor) == 1 and b"release_authority_state:" not in raw
            and b"canonical_release_ref:" not in raw, "SOURCE_POLICY_SHAPE")
    return raw.replace(anchor, anchor + b"  release_authority_state: SOURCE_BRIDGE_HOLD\n"
                       b"  canonical_release_ref: null\n", 1)


def hold_workflow(raw, job):
    pattern = (rb"(?m)(^  " + re.escape(job.encode()) + rb":\n(?:    name: [^\n]+\n)?)"
               rb"    if: >-\n(?:      [^\n]+\n)+")
    result, count = re.subn(pattern, rb"\g<1>    if: false\n", raw)
    require(count == 1, "SOURCE_WORKFLOW_SHAPE")
    return result


def bridge_transformed_blobs(base, product, read_blob):
    """Exactly five deterministic source-only policy/workflow edits; no other bytes."""
    changes = {}
    for path, (source, job) in BRIDGE_JOBS.items():
        tree = base if source == "base" else product
        require(path in tree and tree[path][0] == "100644", "SOURCE_WORKFLOW_MISSING")
        raw = read_blob(tree[path][1])
        require(git_blob_sha(raw) == tree[path][1], "SOURCE_BLOB_DIGEST")
        changes[path] = hold_workflow(raw, job)
    require(POLICY_PATH in product and product[POLICY_PATH][0] == "100644", "SOURCE_POLICY_MISSING")
    raw = read_blob(product[POLICY_PATH][1])
    require(git_blob_sha(raw) == product[POLICY_PATH][1], "SOURCE_BLOB_DIGEST")
    changes[POLICY_PATH] = hold_policy(raw)
    return changes


def expected_entries(base, product, read_blob):
    # Once source application has reached main, this authorization is spent;
    # never activate on a later base (including a later draft or rerun).
    require("entrypoint.py" not in base and "requirements.txt" not in base, "ALREADY_CONSUMED")
    require(all(path in product for path in ("entrypoint.py", "requirements.txt", "be_paper_engine.py")),
            "PRODUCT_INCOMPLETE")
    require(MAIN_OVERLAP <= base.keys() & product.keys(), "OVERLAY_MISSING")
    result = dict(base)
    result.update(product)
    result.update({p: base[p] for p in MAIN_OVERLAP})
    result.update({p: ("100644", git_blob_sha(raw))
                   for p, raw in bridge_transformed_blobs(base, product, read_blob).items()})
    return result


def transition_diff(base, head):
    # Include exact old and new mode+Git object SHA for every changed path.
    # Canonical no-renames diff; avoids paginated GitHub PR file list limits.
    records = [[p, base.get(p), head.get(p)] for p in sorted(base.keys() | head.keys())
               if base.get(p) != head.get(p)]
    require(300 < len(records) <= 3000, "DIFF_COUNT")
    return len(records), sha256(json.dumps(records, ensure_ascii=True,
                                          separators=(",", ":")).encode())


def validate_source(event, fetch_json, field):
    pr = event["pull_request"]
    require(pr.get("base", {}).get("ref") == "main"
            and pr.get("head", {}).get("ref") == BRANCH
            and pr.get("base", {}).get("repo", {}).get("full_name") == REPO
            and pr.get("head", {}).get("repo", {}).get("full_name") == REPO
            and pr.get("state") == "open", "PR_IDENTITY")
    body = pr.get("body") or ""
    require(field(body, "Workstream ID") == WORKSTREAM
            and field(body, "Work branch") == BRANCH
            and field(body, "Scope paths") == MARKER, "PR_SCOPE")
    base_sha, head_sha = pr["base"].get("sha"), pr["head"].get("sha")
    for sha in (base_sha, head_sha):
        require(isinstance(sha, str) and SHA.fullmatch(sha), "COMMIT_SHA")
    require(field(body, "Base SHA") == base_sha
            and field(body, "Bridge head SHA") == head_sha, "DECLARATION_SHA")
    trees = []
    for sha in (base_sha, PRODUCT, head_sha):
        commit = fetch_json("/git/commits/" + sha)
        require(commit.get("sha") == sha, "COMMIT_IDENTITY")
        tree = commit.get("tree", {}).get("sha")
        require(isinstance(tree, str) and SHA.fullmatch(tree), "COMMIT_TREE")
        if sha == PRODUCT:
            require(tree == PRODUCT_TREE, "PRODUCT_TREE")
        if sha == head_sha:
            require([p.get("sha") for p in commit.get("parents", [])]
                    == [base_sha, PRODUCT], "PARENTS")
            require(field(body, "Bridge tree SHA") == tree, "DECLARATION_TREE")
        trees.append(tree_entries(fetch_json("/git/trees/" + tree + "?recursive=1"), tree))
    base, product, head = trees
    require(head == expected_entries(base, product, lambda sha: authenticated_blob(fetch_json, sha)),
            "PRODUCT_OR_CONTROL_OVERLAY_MISMATCH")
    count, digest = transition_diff(base, head)
    require(field(body, "Bridge change count") == str(count)
            and field(body, "Bridge change SHA256") == digest
            and field(body, "Physical artifact SHA256") == ZIP_SHA, "DECLARATION_DIFF")
    return count, digest


def verify_current_refs(event, current, fetch_json):
    pr = event["pull_request"]
    require(current.get("state") == "open" and current.get("body") == pr.get("body")
            and current.get("draft") is pr.get("draft")
            and all(current.get(side, {}).get("sha") == pr[side]["sha"]
                    and current.get(side, {}).get("ref") == pr[side]["ref"] for side in ("base", "head")),
            "CURRENT_PR_MOVED")
    for ref, expected in (("main", pr["base"]["sha"]), (PRODUCT_REF, PRODUCT)):
        value = fetch_json("/git/ref/heads/" + ref)
        require(value.get("ref") == "refs/heads/" + ref
                and value.get("object", {}).get("type") == "commit"
                and value.get("object", {}).get("sha") == expected, "CURRENT_REF_MOVED")


def validate_owner(event, receipt, comments, field):
    body = receipt.get("body") or ""
    pr = event["pull_request"].get("body") or ""
    require(receipt.get("html_url") == field(pr, "Owner declaration URL")
            and receipt.get("issue_url", "").rsplit("/", 1)[-1] == "980"
            and receipt.get("user", {}).get("login") == OWNER
            and type(receipt.get("id")) is int
            and field(body, "Ownership status") == "ACTIVE"
            and "WRITE_OWNER" in body, "OWNER_IDENTITY")
    for name in ("Workstream ID", "Work branch", "Base SHA", "Scope paths",
                 "Bridge head SHA", "Bridge tree SHA", "Bridge change count",
                 "Bridge change SHA256", "Physical artifact SHA256"):
        require(field(body, name) == field(pr, name), "OWNER_BINDING")
    found = False
    decisions = {}
    for comment in comments:
        require(isinstance(comment, dict) and type(comment.get("id")) is int, "LEDGER_ENTRY")
        if comment.get("id") == receipt.get("id"):
            keys = ("id", "node_id", "html_url", "issue_url", "body", "created_at",
                    "updated_at", "author_association")
            found = all(comment.get(k) == receipt.get(k) for k in keys) and (
                comment.get("user", {}).get("id") == receipt.get("user", {}).get("id")
                and comment.get("user", {}).get("login") == OWNER)
        if comment.get("user", {}).get("login") != OWNER:
            continue
        text = comment.get("body") or ""
        if not (re.search(r"^Workstream ID:", text, re.M) and re.search(r"^Ownership status:", text, re.M)):
            continue
        stream, status = field(text, "Workstream ID"), field(text, "Ownership status")
        require(status in {"ACTIVE", "RELEASED", "SUPERSEDED"}, "LEDGER_STATUS")
        require(stream != WORKSTREAM or comment["id"] <= receipt["id"], "OWNER_LATER_DECISION")
        if stream not in decisions or comment["id"] > decisions[stream]["id"]:
            decisions[stream] = comment
    require(found, "OWNER_NOT_IN_LEDGER")
    # This is global-exclusive metadata custody, stronger than per-path lease:
    # no other write lease may be active during this one-time broad bridge.
    require(not any(stream != WORKSTREAM and field(c.get("body") or "", "Ownership status") == "ACTIVE"
                    for stream, c in decisions.items()), "OTHER_ACTIVE_LEASE")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download_physical_zip(token):
    # Never forward the credential to a CDN redirect.
    url = f"https://api.github.com/repos/{REPO}/actions/artifacts/{RUNTIME_ARTIFACT}/zip"
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                                                   "Accept": "application/vnd.github+json",
                                                   "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
            raw = response.read(803037)
    except urllib.error.HTTPError as error:
        require(error.code == 302, "PHYSICAL_ZIP_HTTP")
        target = error.headers.get("Location")
        parsed = urllib.parse.urlparse(target or "")
        require(parsed.scheme == "https" and parsed.hostname and parsed.username is None
                and parsed.password is None and not parsed.fragment
                and parsed.port in (None, 443), "PHYSICAL_ZIP_REDIRECT")
        try:
            with urllib.request.build_opener(NoRedirect).open(target, timeout=15) as response:
                raw = response.read(803037)
        except (urllib.error.URLError, OSError, ValueError):
            raise GuardError("RC6_MAIN_BRIDGE_PHYSICAL_ZIP_DOWNLOAD") from None
    return raw

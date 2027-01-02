"""Read-only acquisition of existing immutable official route ZIP.

Executed only as a reviewed, hash-pinned stdlib entrypoint by the two existing
hosted source CI jobs. No candidate imports; no token in subprocesses or output;
no raw ZIP publication; immutable run binding and digest required before use.
"""
import base64
import datetime
import hashlib
import ipaddress
import io
import json
import os
import re
import stat
import zipfile
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = "mbalbo2023/Porota-trading"
RID = 1338680554
RUN = 52982247380
SHA = "c5d37e95ca89a77c6171a21d4e50ea40492c9647"
WORKFLOW_ID = 339026861
PINS = {
    "control": (18335859433, 132038, "e2ac7f772130fa7294d250e82a6bc9e3055c6ae211cc84d869ec6a62ecc720d9", 164044125233),
    "product": (18337406244, 176761, "27e255b5677e659c05bec03f255d3aecc47b605a0c2c9accaff67bc63bd513ac", 164044125165),
}
SELECTOR_ID = 18336843553
REPO_ROOT = "/repos/" + REPO
ROOT = REPO_ROOT + "/actions/"
CERT = "ops/policy/rc6-a14-historical-parent-phase-projection.json"
CERT_SHA = "d509d489ee5948259da3c2e95a1dcb9878d0fb13ea545225248c3cb486c45e16"
CLOSURE = (CERT, ".github/workflows/ci.yml", "scripts/rc6_a14_prior_acquisition.py",
           "scripts/rc6_a14_prior_archive.py", "scripts/rc6_a14_phase_capture_plugin.py",
           "scripts/rc6_a14_canonical_route.py", "ops/policy/rc6-a14-historical-current-route-intent.json")
MEMBERS = {"control": ("v3-route-control.json", "367c20098fba4c2798439c183167014ea09e37e19cf0606aa60c6ddb409ffba9"),
           "product": ("v3-route-product.json", "1a41c776d5b57ca5f32d3f03dbddaea9436adf87e79383438ff5506579d5d655")}
BASE_CONTEXT = {"control": (503,"5d3384be7b89c8a88b37024ba864ae3fbfdf0071a538c867c2c6a6631482207e","4be5f49092dab7847d2b276cb9d16d07b133e8c71dab5095e2427b1c8f3f89d9"),
                "product": (659,"ce4d69cc63dbdcc7b0a882feabe250c4ad8c3967689312de408625fb67e6318f","ec61492946ded614b83490563ab8d35ef0047a231ec4cf7d418bebe50ba81ecc")}
TOKEN = "RC6_A14_PRIOR_TOKEN"


class Hold(ValueError):
    pass


def need(ok, code):
    if not ok:
        raise Hold("A14_PRIOR_ACQUISITION_" + code)


def fields(row, expected):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v for k, v in expected.items())


def pairs(rows):
    result = {}
    for key, value in rows:
        need(key not in result, "JSON_DUPLICATE")
        result[key] = value
    return result


def timestamp(value):
    need(type(value) is str and value.endswith("Z"), "TIME")
    try:
        return datetime.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Hold("A14_PRIOR_ACQUISITION_TIME") from None


def storage(url):
    try:
        need(type(url) is str and len(url) <= 8192 and not any(c in url for c in "\r\n"), "REDIRECT")
        p = urllib.parse.urlsplit(url)
        h = p.hostname or ""
        need(p.scheme == "https" and p.username is None and p.password is None and p.port in (None, 443) and not p.fragment, "REDIRECT")
        try:
            ipaddress.ip_address(h)
        except ValueError:
            pass
        else:
            return False
        return h == "objects.githubusercontent.com" or h.endswith((".actions.githubusercontent.com", ".blob.core.windows.net", ".s3.amazonaws.com"))
    except (ValueError, TypeError):
        return False


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ReadOnly:
    def __init__(self, token):
        need(type(token) is str and bool(token) and not any(c in token for c in "\r\n"), "TOKEN")
        self.token = token
        # No ambient proxies; token reaches only the authenticated API host.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path):
        allowed = path.startswith(ROOT) or path == REPO_ROOT + "/branches/main" or bool(
            re.fullmatch(re.escape(REPO_ROOT) + r"/git/commits/[0-9a-f]{40}", path)) or any(
            re.fullmatch(re.escape(REPO_ROOT + "/contents/" + name) + r"\?ref=[0-9a-f]{40}", path) for name in CLOSURE)
        need(allowed and ".." not in path and "#" not in path and "\r" not in path and "\n" not in path, "API_PATH")
        return urllib.request.Request("https://api.github.com" + path, headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "rc6-a14-existing-ci-readonly"})

    @staticmethod
    def bounded(response, limit):
        with response:
            need(response.status == 200, "HTTP")
            raw = response.read(limit + 1)
            need(0 < len(raw) <= limit, "RESPONSE_BOUND")
            return raw

    def get(self, path):
        raw = self.bounded(self.opener.open(self.request(path), timeout=30), 2 * 1024 * 1024)
        value = json.loads(raw, object_pairs_hook=pairs)
        need(type(value) is dict, "JSON_SHAPE")
        return value

    def optional_content(self, path):
        try:
            return self.get(path)
        except urllib.error.HTTPError as exc:
            # Only an absent exact declared certificate allows bootstrap.
            if exc.code == 404 and path.startswith(REPO_ROOT + "/contents/" + CERT + "?ref="):
                return None
            raise

    def archive(self, path, size):
        try:
            response = self.opener.open(self.request(path), timeout=30)
        except urllib.error.HTTPError as redirected:
            with redirected:
                need(redirected.code == 302, "HTTP")
                url = redirected.headers.get("Location")
                need(storage(url), "REDIRECT")
            # No authorization header on the signed storage URL.
            response = self.opener.open(urllib.request.Request(url, headers={
                "User-Agent": "rc6-a14-existing-ci-readonly"}), timeout=60)
        return self.bounded(response, size)


def acquisition(role, client):
    need(role in PINS, "ROLE")
    aid, size, digest, jid = PINS[role]
    run_path = ROOT + f"runs/{RUN}/attempts/1"
    list_path = ROOT + f"runs/{RUN}/artifacts?per_page=100"
    detail_path = ROOT + f"artifacts/{aid}"
    jobs_path = run_path + "/jobs?per_page=100"
    records = {path: client.get(path) for path in (run_path, list_path, detail_path, jobs_path)}
    run, listing, detail, jobs = [records[path] for path in (run_path, list_path, detail_path, jobs_path)]
    need(fields(run, {"id": RUN, "run_attempt": 1, "head_sha": SHA, "workflow_id": WORKFLOW_ID,
                     "event": "pull_request", "status": "completed", "conclusion": "failure",
                     "path": ".github/workflows/ci.yml"})
         and fields(run.get("repository"), {"id": RID}) and fields(run.get("head_repository"), {"id": RID}), "RUN")
    rows = listing.get("artifacts")
    need(type(rows) is list and fields(listing, {"total_count": 3})
         and len(rows) == 3 and all(type(r) is dict and type(r.get("id")) is int for r in rows)
         and {r["id"] for r in rows} == {PINS["control"][0], PINS["product"][0], SELECTOR_ID}, "LIST")
    listed = next(r for r in rows if r["id"] == aid)
    artifact_fields = {"id": aid, "name": f"rc6-v3-route-{role}-{RUN}-1", "expired": False,
                       "size_in_bytes": size, "digest": "sha256:" + digest}
    need(fields(listed, artifact_fields) and fields(detail, artifact_fields)
         and fields(detail.get("workflow_run"), {"id": RUN, "repository_id": RID, "head_repository_id": RID,
                                                 "head_sha": SHA})
         and all(listed.get(k) == detail.get(k) for k in ("created_at", "updated_at")), "ARTIFACT")
    job_rows = jobs.get("jobs")
    need(type(job_rows) is list and 1 <= len(job_rows) <= 100 and fields(jobs, {"total_count": len(job_rows)})
         and all(type(j) is dict and type(j.get("id")) is int for j in job_rows)
         and len({j["id"] for j in job_rows}) == len(job_rows), "JOBS")
    matches = [j for j in job_rows if j["id"] == jid]
    need(len(matches) == 1, "JOB")
    job = matches[0]
    need(fields(job, {"id": jid, "run_id": RUN, "head_sha": SHA, "run_attempt": 1,
                      "status": "completed", "conclusion": "success",
                      "name": f"Observe V3 legacy {role} routes only (HOLD)"}), "JOB")
    start, finish = timestamp(run.get("run_started_at")), timestamp(run.get("updated_at"))
    job_start, job_finish = timestamp(job.get("started_at")), timestamp(job.get("completed_at"))
    created, updated = timestamp(detail.get("created_at")), timestamp(detail.get("updated_at"))
    need(start <= job_start < created <= updated <= job_finish <= finish, "ATTEMPT_WINDOW")
    raw = client.archive(detail_path + "/zip", size)
    need(type(raw) is bytes and len(raw) == size and hashlib.sha256(raw).hexdigest() == digest, "ARCHIVE_PIN")
    need(all(client.get(path) == before for path, before in records.items()), "REST_DRIFT")
    return raw


def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def cert_role(raw, role):
    need(type(raw) is bytes and digest_bytes(raw) == CERT_SHA and role in PINS, "CERTIFICATE_PIN")
    value = json.loads(raw, object_pairs_hook=pairs)
    need(set(value) == {"schema", "roles"} and value["schema"] == "rc6.a14.historical-parent-phase-projection.v1"
         and set(value["roles"]) == set(PINS), "CERTIFICATE_SHAPE")
    row = value["roles"][role]
    n, node_digest, phase_digest = BASE_CONTEXT[role]
    need(set(row) == {"archive_sha256", "archive_size", "member_sha256", "node_fingerprints_sha256",
                     "phase_fingerprints_sha256", "nodes", "phase_order"}
         and fields(row, {"archive_sha256": PINS[role][2], "archive_size": PINS[role][1],
                          "member_sha256": MEMBERS[role][1], "node_fingerprints_sha256": node_digest,
                          "phase_fingerprints_sha256": phase_digest}), "CERTIFICATE_CONTEXT")
    clean = row["nodes"]
    order = row["phase_order"]
    need(type(clean) is list and len(clean) == n and all(type(x) is list and len(x) == 2 and
         type(x[0]) is str and re.fullmatch(r"tests/[A-Za-z0-9_./:-]+", x[0]) and ".." not in x[0]
         and type(x[1]) is str and re.fullmatch(r"[0-9a-f]{64}", x[1]) for x in clean)
         and len({x[1] for x in clean}) == n and type(order) is list and len(order) == n
         and all(type(i) is int for i in order) and sorted(order) == list(range(n)), "CERTIFICATE_GEOMETRY")
    nodes = [{"base": x[0], "node_sha256": x[1]} for x in clean]
    phases = [{**nodes[i], "phase": p, "outcome": "passed", "xfail": False}
              for i in order for p in ("setup", "call", "teardown")]
    need(digest_bytes(canonical(nodes)) == node_digest and digest_bytes(canonical(phases)) == phase_digest,
         "CERTIFICATE_EXACT_FINGERPRINTS")
    return nodes, phases


def compare_live(raw, certificate, role):
    # The authenticated old archive is opened only in memory. The exact original
    # member is pinned; no raw historic strings are emitted or copied to source.
    need(type(raw) is bytes and len(raw) == PINS[role][1] and digest_bytes(raw) == PINS[role][2], "ARCHIVE_PIN")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        member, pin = MEMBERS[role]
        infos = z.infolist()
        need(len(infos) == 1 and infos[0].filename == member and 0 < infos[0].file_size <= 2 * 1024 * 1024
             and not infos[0].is_dir() and not infos[0].flag_bits & 1
             and stat.S_IFMT(infos[0].external_attr >> 16) in (0, stat.S_IFREG), "MEMBER")
        payload = z.read(infos[0])
    need(digest_bytes(payload) == pin, "MEMBER_PIN")
    record = json.loads(payload, object_pairs_hook=pairs)
    old = record["immutable"]
    nodes, phases = cert_role(certificate, role)
    need(fields(record, {"schema": "rc6.v3-route-diagnostic.v2", "profile": role, "run_id": RUN,
                         "run_attempt": 1, "candidate_sha": SHA, "event": "pull_request"})
         and fields(old, {"state": "OBSERVED_ALL_PHASES_PASS", "process_exit_code": 0,
                          "selected": BASE_CONTEXT[role][0], "node_fingerprints_sha256": BASE_CONTEXT[role][1],
                          "phase_fingerprints_sha256": BASE_CONTEXT[role][2]})
         and old["failed_or_skipped"] == old["additional_log_fingerprints"] == []
         and old["node_fingerprints"] == nodes and old["phase_fingerprints"] == phases,
         "CERTIFICATE_LIVE_MISMATCH")


def content_path(name, sha):
    need(name in CLOSURE and type(sha) is str and re.fullmatch(r"[0-9a-f]{40}", sha), "BASE_PATH")
    return REPO_ROOT + "/contents/" + name + "?ref=" + sha


def content_bytes(row, name):
    need(type(row) is dict and fields(row, {"type": "file", "path": name, "encoding": "base64"})
         and type(row.get("size")) is int and 0 < row["size"] <= 1024 * 1024
         and type(row.get("content")) is str, "BASE_CONTENT")
    raw = base64.b64decode(row["content"].replace("\n", ""), validate=True)
    need(len(raw) == row["size"] and hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == row.get("sha"), "BASE_BLOB")
    return raw


def prior_base(client, env, event):
    branch = client.get(REPO_ROOT + "/branches/main")
    need(fields(branch, {"name": "main", "protected": True}), "PROTECTED_MAIN")
    tip = branch.get("commit", {}).get("sha")
    need(type(tip) is str and re.fullmatch(r"[0-9a-f]{40}", tip), "BASE_SHA")
    kind = env.get("GITHUB_EVENT_NAME")
    if kind == "push":
        need(env.get("GITHUB_REF") == "refs/heads/main" and env.get("GITHUB_REF_PROTECTED") == "true"
             and event.get("ref") == "refs/heads/main" and event.get("after") == env.get("GITHUB_SHA") == tip
             and event.get("forced") is False and event.get("deleted") is False, "PUSH_BASE")
        before = event.get("before")
        need(type(before) is str and re.fullmatch(r"[0-9a-f]{40}", before) and before != "0" * 40, "PUSH_BASE")
        commit = client.get(REPO_ROOT + "/git/commits/" + tip)
        need(fields(commit, {"sha": tip}) and type(commit.get("parents")) is list and bool(commit["parents"])
             and fields(commit["parents"][0], {"sha": before}), "PUSH_PARENT")
        return before, tip
    if kind == "pull_request":
        base = event.get("pull_request", {}).get("base", {})
        need(fields(base, {"sha": tip, "ref": "main"}) and fields(base.get("repo"), {"id": RID}), "PR_BASE")
    else:
        need(kind == "workflow_dispatch", "EVENT")
    return tip, tip


def green_base(client, base):
    # Existing required CI on independently protected main. Never use current
    # candidate result or a synthetic approval. No artifact/log download here.
    query = ROOT + f"workflows/{WORKFLOW_ID}/runs?branch=main&event=push&head_sha={base}&status=success&per_page=100"
    rows = client.get(query)
    runs = rows.get("workflow_runs")
    need(type(runs) is list and 1 <= len(runs) <= 100 and fields(rows, {"total_count": len(runs)}), "BASE_RUNS")
    need(all(type(r) is dict for r in runs), "BASE_RUN_SHAPE")
    run = runs[0]
    need(fields(run, {"workflow_id": WORKFLOW_ID, "head_sha": base, "head_branch": "main", "event": "push",
                      "status": "completed", "conclusion": "success", "path": ".github/workflows/ci.yml"})
         and fields(run.get("repository"), {"id": RID}) and fields(run.get("head_repository"), {"id": RID})
         and type(run.get("id")) is int and type(run.get("run_attempt")) is int and run["run_attempt"] > 0, "BASE_RUN")
    path = ROOT + f"runs/{run['id']}/attempts/{run['run_attempt']}"
    exact = client.get(path)
    need(all(exact.get(k) == run.get(k) for k in ("id", "run_attempt", "workflow_id", "head_sha", "head_branch", "event", "status", "conclusion", "path", "repository", "head_repository")), "BASE_ATTEMPT")
    listing = client.get(path + "/jobs?per_page=100")
    jobs = listing.get("jobs")
    need(type(jobs) is list and 1 <= len(jobs) <= 100 and fields(listing, {"total_count": len(jobs)}), "BASE_JOBS")
    required = {"Isolated source product regression (no release artifact)": "product",
                "Independent current and historical control regression": "control",
                "Repository tests / application when present": None}
    for name, role in required.items():
        matches = [j for j in jobs if type(j) is dict and j.get("name") == name]
        need(len(matches) == 1 and fields(matches[0], {"run_id": run["id"], "run_attempt": run["run_attempt"], "head_sha": base,
             "status": "completed", "conclusion": "success"}), "BASE_JOB")
        if role:
            steps = matches[0].get("steps")
            step_name = f"Acquire exact authenticated historical {role} source evidence"
            need(type(steps) is list and len([x for x in steps if fields(x, {"name": step_name,
                 "status": "completed", "conclusion": "success"})]) == 1, "BASE_ACQUISITION_STEP")
    need(client.get(path) == exact and client.get(path + "/jobs?per_page=100") == listing, "BASE_RUN_DRIFT")


def obtain(role, client, root, env, event):
    root = Path(root)
    certificate = (root / CERT).read_bytes()
    cert_role(certificate, role)
    base, tip = prior_base(client, env, event)
    path = content_path(CERT, base)
    old = client.optional_content(path)
    if old is None:
        # Only bootstrap: certificate does not yet exist at the independently
        # protected base. Must compare original live authenticated bytes now.
        compare_live(acquisition(role, client), certificate, role)
        mode = "LIVE_ARCHIVE_EXACT_COMPARISON"
    else:
        need(content_bytes(old, CERT) == certificate, "BASE_CERTIFICATE_DRIFT")
        for name in CLOSURE[1:]:
            need(content_bytes(client.get(content_path(name, base)), name) == (root / name).read_bytes(), "BASE_VERIFIER_DRIFT")
        green_base(client, base)
        mode = "PROTECTED_GREEN_BASE_EXACT_PROJECTION"
    branch = client.get(REPO_ROOT + "/branches/main")
    need(fields(branch, {"name": "main", "protected": True}) and fields(branch.get("commit"), {"sha": tip}), "BASE_DRIFT")
    return certificate, mode


def write_private(root, role, raw):
    root = Path(root).absolute()
    need(root.is_dir() and root.resolve(strict=True) == root, "ROOT")
    dfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fd = os.open(f"rc6-a14-prior-{role}.json", os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            st = os.fstat(out.fileno())
            need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
                 and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size == len(raw), "PRIVATE_FILE")
    finally:
        os.close(dfd)


def main():
    token = os.environ.pop(TOKEN, "")
    try:
        need(len(sys.argv) == 2 and sys.argv[1] in PINS
             and os.environ.get("GITHUB_ACTIONS") == "true"
             and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
             and os.environ.get("GITHUB_REPOSITORY") == REPO
             and os.environ.get("GITHUB_REPOSITORY_ID") == str(RID), "HOSTED_CONTEXT")
        role = sys.argv[1]
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=pairs)
        raw, mode = obtain(role, ReadOnly(token), Path(__file__).resolve().parents[1], os.environ, event)
        del token
        write_private(os.environ["RUNNER_TEMP"], role, raw)
        print("A14_PRIOR_EVIDENCE=VERIFIED|mode=" + mode + "|role=" + role + "|run=52982247380|runtime=NO_VERIFICADO")
    except Exception:
        # Never expose token, signed URL, raw historic parameter names or errors.
        print("A14_PRIOR_EVIDENCE=HOLD", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

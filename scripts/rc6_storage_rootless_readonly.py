"""Lossless conversion of owned legacy RC6 report JSON on a verified release."""
import json
import gzip
from hashlib import sha256
import os
import pwd
import re
import stat
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic
from urllib.parse import unquote
from zoneinfo import ZoneInfo


SCHEMA = "porota.rc6.storage.report_archive.read_verify.v1"
SHA = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
ROOT = Path("/opt/porota-trading")
def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def identity_key(meta):
    return meta.st_dev, meta.st_ino


def blocks(meta):
    return meta.st_blocks * 512


def load_installed_source_and_uid():
    uid = os.getuid()
    require(uid == os.geteuid() > 0, "NONROOT_USER_REQUIRED")
    user = pwd.getpwuid(uid)
    state = Path(user.pw_dir) / ".local/state/porota-rc6"
    require(all(not path.is_symlink() for path in (state, *state.parents)), "STATE_PATH_ALIAS")
    fd = os.open(state / "current.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o077 and info.st_size <= 131072, "CURRENT_STATE_CUSTODY")
        marker = json.loads(stream.read(131073))
    candidate = marker.get("source_sha", "")
    require(isinstance(candidate, str) and SHA.fullmatch(candidate), "INSTALLED_SOURCE_FORMAT")
    source = state / "releases" / candidate / "source"
    for path in (source, source.parent, source.parent.parent):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid
                and not info.st_mode & 0o022, "INSTALLED_SOURCE_CUSTODY")
    sys.path.insert(0, str(source))
    return uid, candidate


def pin(meta):
    return (meta.st_dev, meta.st_ino, meta.st_uid, meta.st_nlink, meta.st_mode,
            meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def lookup(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)



REPORT = re.compile(r"lecciones_ia_(diario|ia_semanal|semanal|mensual)_[0-9_-]{7,25}\.json")
SOURCE_SHA = "074416c24536c412b5b5bdfd1562bae202ff8992"
SOURCE_TREE = "bcb02728d30bf4b2aa9a388b18aa1466ef456418"
PRODUCT_SHA = "69632f6691fce66497cbe88e3aa60dffdbdfc811"
RELEASE_ATTEMPT = "46343211676-1"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
BLOCK = 128 * 1024
MAX_REPORT_BYTES = 64 * 1024**2
MAX_BATCH_BYTES = 1536 * 1024**2


def dashboard_get(path, token, limit):
    connection = HTTPConnection("127.0.0.1", 8000, timeout=4)
    try:
        connection.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        with connection.getresponse() as response:
            body = response.read(limit + 1)
            require(len(body) <= limit, "REPORT_DOWNLOAD_HTTP_BODY_BOUND")
            return response.status, response.getheaders(), body
    finally:
        connection.close()


def verify_archived_report_download(root, token, uid):
    require(bool(token) and "\r" not in token and "\n" not in token, "DASHBOARD_REPORT_AUTH_UNAVAILABLE")
    tested = set()
    scanned_views = 0
    encountered = Counter()
    for location in ("/analitica/reportes", "/analitica/reportes?offset=10", "/analitica/reportes?offset=20"):
        status, _, body = dashboard_get(location, token, 2 * 1024**2)
        require(status == 200, "DASHBOARD_REPORT_LIST_UNAVAILABLE")
        scanned_views += 1
        # Download links in this view can be suppressed by the provenance projection.
        # Use the visible versioned report identifier and let the actual AI endpoint authorize it.
        ids = re.findall(rb"""<td\s+data-label=['"]Reporte['"][^>]*>\s*([1-9][0-9]{0,9})\s*</td>""", body)
        for ident in list(dict.fromkeys(ids))[:8]:
            if ident in tested:
                continue
            tested.add(ident)
            result, headers, plain = dashboard_get(
                "/api/reports/" + ident.decode("ascii") + "/ai", token, 24 * 1024**2)
            encountered[str(result)] += 1
            if result != 200:
                continue
            headers = {key.lower(): value for key, value in headers}
            stored = re.search(r"(?:filename\*=UTF-8''|filename=\")([^\";\r\n]+)",
                               headers.get("content-disposition", ""))
            name = unquote(stored.group(1)) if stored else ""
            if REPORT.fullmatch(name) is None:
                continue
            raw_file, archive = root / name, root / (name + ".gz")
            if raw_file.exists():
                continue
            try:
                info = archive.lstat()
            except FileNotFoundError:
                continue
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid,
                    "REPORT_DASHBOARD_ARCHIVE_BOUNDARY")
            require(headers.get("content-type", "").startswith("application/json"),
                    "REPORT_DASHBOARD_CONTENT_TYPE")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC
            expected = sha256()
            size = 0
            with os.fdopen(os.open(archive, flags), "rb") as stream:
                require(pin(os.fstat(stream.fileno())) == pin(info), "REPORT_DASHBOARD_ARCHIVE_CHANGED")
                with gzip.GzipFile(fileobj=stream, mode="rb") as decoder:
                    while chunk := decoder.read(BLOCK):
                        size += len(chunk)
                        require(size <= len(plain), "REPORT_DASHBOARD_CONTENT_MISMATCH")
                        expected.update(chunk)
                require(pin(os.fstat(stream.fileno())) == pin(info), "REPORT_DASHBOARD_ARCHIVE_CHANGED")
            require(pin(archive.lstat()) == pin(info) and size == len(plain)
                    and expected.hexdigest() == sha256(plain).hexdigest(),
                    "REPORT_DASHBOARD_CONTENT_MISMATCH")
            return {"state": "VERIFICADO", "http_status": 200, "raw_json_bytes": size,
                    "archived_bytes": info.st_size, "restored_sha256": expected.hexdigest(),
                    "legacy_path_present": False, "visible_views_checked": scanned_views,
                    "download_status_counts": dict(encountered)}
    return {"state": "NO_VERIFICADO", "reason": "DASHBOARD_ARCHIVED_REPORT_NOT_VISIBLE",
            "visible_views_checked": scanned_views, "download_status_counts": dict(encountered)}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, parse_env, read_release_state, user_lock

    at = datetime.now(timezone.utc)
    require(byma_paper_spot_phase(at) == "CLOSED", "AUDIT_OUTSIDE_CLOSED_MARKET")
    os.nice(15)
    identity = Identity.current()
    lock_path = no_alias(identity.state / 'deploy.lock')
    require(lock_path.is_file(), 'DEPLOY_OWNER_LOCK_ABSENT')
    with user_lock(lock_path):
        current, _ = read_release_state(identity)
        require(current["source_sha"] == source and current["source_tree"] == tree
                and current.get("state") == "VALIDADO_RUNTIME", "INSTALLED_RELEASE_MISMATCH")
        require(current["health"]["orders_guard"] == "BLOCKED"
                and current["database"]["real_orders_sent"] == 0, "LAST_RELEASE_PAPER_SAFETY_UNVERIFIED")
        require(product == PRODUCT_SHA and source == SOURCE_SHA and tree == SOURCE_TREE
                and current['attempt'] == RELEASE_ATTEMPT, 'REPORT_ARCHIVE_RELEASE_NOT_REVIEWED')
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        reports = no_alias(hot.parent / "artifacts" / hot.name / "reports")
        dashboard_env = parse_env("\n".join(roles["dashboard"]["Config"]["Env"]))
        receipt = verify_archived_report_download(
            reports, dashboard_env.get("DASHBOARD_ACCESS_TOKEN", ""), uid)
        stable_roles = False
        try:
            stable_roles = all(manager.check_role(current, role)["State"].get("Running") is True
                               for role in ("observer", "dashboard"))
        except (OSError, ValueError, RuntimeError):
            pass
        return {
            "schema": SCHEMA, "state": "OBSERVED", "observed_at": at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(), "uid": uid, "rootless": True,
            "product_sha": product, "source_sha": source, "source_tree": tree,
            "image_id": current["image_id"], "release_attempt": current["attempt"],
            "read_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "archived_report_http": receipt, "same_release_roles_running": stable_roles,
            "result": "COMPLETE" if receipt["state"] == "VERIFICADO" and stable_roles else "PARTIAL",
            "ppi_watch_queried": False, "foreign_containers_inspected": 0,
        }


def failure(exc):
    reason = str(exc)
    return {"schema": SCHEMA, "state": "NO_VERIFICADO",
            "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason) else "STORAGE_SAMPLE_UNAVAILABLE",
            "error_class": type(exc).__name__, "errno": getattr(exc, "errno", None)}


def main():
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    product, tree, output = sys.argv[1:]
    try:
        require(SHA.fullmatch(product) and SHA.fullmatch(tree), "GITHUB_RELEASE_FORMAT")
        require(os.environ.get("DO_USER") != "root", "ROOT_LOGIN_FORBIDDEN")
        with connection(os.environ) as (ssh, _, __):
            proc = ssh_run(ssh, ("/usr/bin/timeout", "--kill-after=2s", "125s",
                                 "/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree),
                           data=Path(__file__).read_bytes(), timeout=140)
        require(proc.returncode == 0, "ROOTLESS_STORAGE_HOST_UNAVAILABLE")
        result = decode_receipt(proc.stdout)
        require(result.get("schema") == SCHEMA, "STORAGE_RECEIPT_SCHEMA")
        if result.get("state") == "OBSERVED":
            require(type(result.get("uid")) is int and result["uid"] > 0 and result.get("rootless") is True
                    and result.get("read_only") is True and result.get("live_sqlite_opened") is False
                    and result.get("provider_requests_generated") == 0
                    and result.get("foreign_containers_inspected") == 0 and result.get("ppi_watch_queried") is False
                    and result.get("product_sha") == product and result.get("source_tree") == tree,
                    "STORAGE_RECEIPT_BOUNDARY")
        else:
            require(result.get("state") == "NO_VERIFICADO" and
                    result.get("reason", "") == failure(ValueError(result.get("reason", "")))["reason"],
                    "STORAGE_RECEIPT_INVALID")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result = failure(exc)
    raw = json.dumps(result, sort_keys=True)
    Path(output).write_text(raw + "\n", encoding="utf-8")
    print("RC6_STORAGE_RECEIPT " + raw, flush=True)
    return 0 if result["state"] == "OBSERVED" and result["result"] == "COMPLETE" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            receipt = sample(*sys.argv[2:])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            receipt = failure(exc)
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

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


SCHEMA = "porota.rc6.storage.report_archive.apply.v1"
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


def report_file(info, uid):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
            and not info.st_mode & 0o027 and 0 < info.st_size <= MAX_REPORT_BYTES)


def input_digest(stream, expected_size, deadline):
    digest, count = sha256(), 0
    while chunk := stream.read(BLOCK):
        count += len(chunk)
        require(count <= expected_size and monotonic() < deadline, "REPORT_ARCHIVE_READ_BUDGET")
        digest.update(chunk)
    require(count == expected_size, "REPORT_ARCHIVE_SIZE_MISMATCH")
    return digest.hexdigest()


def store_gzip(stream, staged, expected_size, deadline):
    original, count = sha256(), 0
    with gzip.GzipFile(filename="", fileobj=staged, mode="wb", compresslevel=1, mtime=0) as encoder:
        while chunk := stream.read(BLOCK):
            count += len(chunk)
            require(count <= expected_size and monotonic() < deadline, "REPORT_ARCHIVE_WRITE_BUDGET")
            original.update(chunk)
            encoder.write(chunk)
    require(count == expected_size, "REPORT_ARCHIVE_SIZE_MISMATCH")
    return original.hexdigest()


def archive_report(directory, name, info, uid, deadline):
    destination = name + ".gz"
    readonly = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME
    with os.fdopen(os.open(name, readonly, dir_fd=directory), "rb") as original:
        require(pin(os.fstat(original.fileno())) == pin(info) and report_file(info, uid),
                "REPORT_ARCHIVE_SOURCE_MOVED")
        try:
            existing = os.open(destination, readonly, dir_fd=directory)
        except FileNotFoundError:
            existing = None

        if existing is None:
            # A killed runner releases this unpublished inode, including after ENOSPC.
            pending = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=directory)
            with os.fdopen(pending, "w+b") as staged:
                original_digest = store_gzip(original, staged, info.st_size, deadline)
                staged.flush()
                os.fchmod(staged.fileno(), stat.S_IMODE(info.st_mode))
                os.utime(staged.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
                os.fsync(staged.fileno())
                physical = os.fstat(staged.fileno())
                if blocks(physical) >= blocks(info):
                    return {"state": "NO_SAVINGS"}
                staged.seek(0)
                with gzip.GzipFile(fileobj=staged, mode="rb") as decoder:
                    require(input_digest(decoder, info.st_size, deadline) == original_digest,
                            "REPORT_ARCHIVE_RESTORE_MISMATCH")
                require(pin(lookup(directory, name)) == pin(info), "REPORT_ARCHIVE_SOURCE_MOVED")
                os.link("/proc/self/fd/" + str(staged.fileno()), destination,
                        dst_dir_fd=directory, follow_symlinks=True)
                os.fsync(directory)
                published = lookup(directory, destination)
                require(identity_key(published) == identity_key(physical)
                        and report_file(published, uid), "REPORT_ARCHIVE_PUBLISH_MISMATCH")
        else:
            with os.fdopen(existing, "rb") as sidecar:
                original_digest = input_digest(original, info.st_size, deadline)
                published = os.fstat(sidecar.fileno())
                require(report_file(published, uid), "REPORT_ARCHIVE_DESTINATION_CONFLICT")
                with gzip.GzipFile(fileobj=sidecar, mode="rb") as decoder:
                    require(input_digest(decoder, info.st_size, deadline) == original_digest,
                            "REPORT_ARCHIVE_DESTINATION_CONFLICT")
            os.fsync(directory)

        require(pin(os.fstat(original.fileno())) == pin(info)
                and pin(lookup(directory, name)) == pin(info)
                and pin(lookup(directory, destination)) == pin(published),
                "REPORT_ARCHIVE_SOURCE_OR_DESTINATION_MOVED")
        os.unlink(name, dir_fd=directory)
        os.fsync(directory)
    return {"state": "ARCHIVED", "original_bytes": info.st_size,
            "original_allocated_bytes": blocks(info), "archive_allocated_bytes": blocks(published),
            "digest": original_digest}


def convert_reports(root, uid, at, resolver, close_hour=17):
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        root_info = os.fstat(directory)
        require(root_info.st_uid == uid and not root_info.st_mode & 0o022, "REPORT_ARCHIVE_DIRECTORY_CUSTODY")
        names = os.listdir(directory)
        require(len(names) <= 1200, "REPORT_ARCHIVE_DIRECTORY_BOUND")
        expired_before = at.timestamp() - 4 * 3600
        targets, skipped = [], Counter()
        for name in sorted(names):
            if not REPORT.fullmatch(name):
                continue
            info = lookup(directory, name)
            if report_file(info, uid) and info.st_mtime < expired_before:
                targets.append((name, info))
            else:
                skipped["UNREVIEWED_FILE_OR_RECENT_WRITER"] += 1
        require(len(targets) <= 125 and sum(info.st_size for _, info in targets) <= MAX_BATCH_BYTES,
                "REPORT_ARCHIVE_BATCH_BOUND")
        before = os.fstatvfs(directory)
        require(before.f_bavail * before.f_frsize >= 2 * 1024**3, "REPORT_ARCHIVE_RESERVE")
        totals = Counter()
        report_digests = {}
        verification = sha256()
        deadline = monotonic() + 100
        for name, info in targets:
            try:
                require(identity_key(root.lstat()) == identity_key(root_info), "REPORT_ARCHIVE_DIRECTORY_MOVED")
                require(monotonic() < deadline, "REPORT_ARCHIVE_READ_BUDGET")
                cut_local = datetime.now(timezone.utc).astimezone(ART)
                require(cut_local.hour < close_hour or cut_local.weekday() >= 5,
                        "REPORT_ARCHIVE_WRITER_WINDOW_ENDED")
                result = archive_report(directory, name, info, uid, deadline)
                if result["state"] != "ARCHIVED":
                    skipped[result["state"]] += 1
                    continue
                totals["files_archived"] += 1
                for field in ("original_bytes", "original_allocated_bytes", "archive_allocated_bytes"):
                    totals[field] += result[field]
                verification.update(bytes.fromhex(result["digest"]))
                report_digests[name] = (result["original_bytes"], result["digest"])
                require(resolver(root / name) == root / (name + ".gz"), "REPORT_ARCHIVE_READ_PATH_MISMATCH")
                totals["legacy_paths_resolved"] += 1
            except (OSError, ValueError, EOFError) as exc:
                code = str(exc)
                skipped[code if re.fullmatch(r"REPORT_ARCHIVE_[A-Z_]{1,60}", code)
                        else "REPORT_ARCHIVE_IO_OR_FORMAT_ERROR"] += 1
                if code != "REPORT_ARCHIVE_DESTINATION_CONFLICT":
                    break
        after = os.fstatvfs(directory)
        return {
            "selected_files": len(targets), "files_archived": totals["files_archived"],
            "archive_verification_sha256": verification.hexdigest(), "original_bytes": totals["original_bytes"],
            "legacy_paths_resolved": totals["legacy_paths_resolved"],
            "original_allocated_bytes": totals["original_allocated_bytes"],
            "archive_allocated_bytes": totals["archive_allocated_bytes"],
            "net_allocated_bytes_recovered": totals["original_allocated_bytes"] - totals["archive_allocated_bytes"],
            "free_before": before.f_bavail * before.f_frsize,
            "free_after": after.f_bavail * after.f_frsize, "skipped_or_failed": dict(skipped),
            "_verified_locally": report_digests,
        }
    finally:
        os.close(directory)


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


def verify_dashboard_download(token, known):
    if not known:
        return {"state": "NO_APLICA", "reason": "NO_FILES_ARCHIVED"}
    if not token or "\n" in token or "\r" in token:
        return {"state": "NO_VERIFICADO", "reason": "DASHBOARD_REPORT_AUTH_UNAVAILABLE"}
    try:
        status, _, page = dashboard_get("/reportes", token, 2 * 1024**2)
        require(status == 200, "DASHBOARD_REPORT_LIST_UNAVAILABLE")
        links = re.findall(rb"href=['\"](/api/reports/[1-9][0-9]{0,9}/ai)['\"]", page)
        for link in list(dict.fromkeys(links))[:5]:
            status, headers, body = dashboard_get(link.decode("ascii"), token, 24 * 1024**2)
            if status != 200:
                continue
            disposition = dict((key.lower(), value) for key, value in headers).get("content-disposition", "")
            match = re.search(r"(?:filename\*=UTF-8''|filename=\")([^\";\r\n]+)", disposition)
            name = unquote(match.group(1)) if match else ""
            if name in known:
                require((len(body), sha256(body).hexdigest()) == known[name], "DASHBOARD_ARCHIVED_JSON_MISMATCH")
                return {"state": "VERIFICADO", "http_status": status}
        return {"state": "NO_VERIFICADO", "reason": "NO_VISIBLE_ARCHIVED_REPORT_SAMPLE"}
    except (OSError, ValueError, HTTPException) as exc:
        reason = str(exc)
        return {"state": "NO_VERIFICADO", "reason": reason if re.fullmatch("[A-Z_]{2,80}", reason)
                else "DASHBOARD_REPORT_READ_UNAVAILABLE"}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, parse_env, read_release_state, user_lock
    from rc6_report_retention import report_json_path

    at = datetime.now(timezone.utc)
    local = at.astimezone(ART)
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
        # Observer reports run on business days after the configured close hour.
        close_overrides = [item.split("=", 1)[1] for item in roles["observer"]["Config"]["Env"]
                           if item.startswith("MARKET_CLOSE_HOUR=")]
        require(len(close_overrides) <= 1, "REPORT_ARCHIVE_WRITER_WINDOW_AMBIGUOUS")
        close_hour = int(close_overrides[0]) if close_overrides else 17
        require(0 <= close_hour <= 23 and (local.hour < close_hour or local.weekday() >= 5),
                "REPORT_ARCHIVE_WRITER_WINDOW_ENDED")
        receipt = convert_reports(reports, uid, at, report_json_path, close_hour)
        report_digests = receipt.pop("_verified_locally")
        dashboard_env = parse_env("\n".join(roles["dashboard"]["Config"]["Env"]))
        receipt["dashboard_download_check"] = verify_dashboard_download(
            dashboard_env.get("DASHBOARD_ACCESS_TOKEN", ""), report_digests)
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
            "lossless_report_archive_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "cleanup": receipt, "same_release_roles_running": stable_roles,
            "result": ("COMPLETE" if receipt["selected_files"] == (receipt["legacy_paths_resolved"]
                           + receipt["skipped_or_failed"].get("NO_SAVINGS", 0)) and stable_roles else "PARTIAL"),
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
                    and result.get("lossless_report_archive_only") is True and result.get("live_sqlite_opened") is False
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

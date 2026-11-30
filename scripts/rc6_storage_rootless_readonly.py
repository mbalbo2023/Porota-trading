"""One bounded storage receipt for the dedicated Porota rootless release."""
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
from pathlib import Path
from time import monotonic


SCHEMA = "porota.rc6.storage.pack_and_report.read_only.v1"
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


PACK = re.compile(r"[a-f0-9]{32}\.pack")
REPORT = re.compile(r"lecciones_ia_(diario|ia_semanal|semanal|mensual)_[A-Za-z0-9_.-]{1,60}\.json")
STAGE = re.compile(r"\.computed-report\.[A-Za-z0-9_-]{5,24}\.tmp")
MAX_RECEIPT = 256 * 1024
MAX_REPORT = 16 * 1024**2
MAX_REPORT_TOTAL = 48 * 1024**2
APPROVED_STATES = {"COMPLETE", "FAILED", "ABORTED_UNPUBLISHED", "PENDING"}
CODE = re.compile(r"SHADOW_[A-Z0-9_]{1,120}")


def private_stat(info, uid):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
            and not info.st_mode & 0o077)


def read_payload(directory_fd, name, uid, digest):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(private_stat(before, uid) and before.st_size <= MAX_RECEIPT,
                "PACK_METADATA_BOUNDARY")
        raw = stream.read(MAX_RECEIPT + 1)
        after = os.fstat(stream.fileno())
        require(pin(before) == pin(after) and len(raw) == before.st_size,
                "PACK_METADATA_CHANGED")
    envelope = json.loads(raw)
    payload = envelope.get("payload")
    require(isinstance(payload, dict) and set(envelope) == {"payload", "sha256"}
            and digest(payload) == envelope["sha256"], "PACK_METADATA_HASH")
    return payload


def pack_metadata(directory_fd, name, uid, digest, approved_record):
    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    require(private_stat(info, uid), "PACK_FILE_CUSTODY")
    ident = name[:-5]
    manifest = read_payload(directory_fd, "manifest-" + ident + ".json", uid, digest)
    receipt = read_payload(directory_fd, "receipt-" + ident + ".json", uid, digest)
    queue = read_payload(directory_fd, "queue.json", uid, digest)
    manifest_ok = bool(manifest and manifest.get("snapshot_id") == ident
                       and manifest.get("pack") == name
                       and manifest.get("pack_bytes") == info.st_size)
    physical_match = bool(manifest_ok and manifest.get("pack_identity") ==
                          [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns])
    receipt_ok = bool(manifest_ok and receipt and receipt.get("snapshot_id") == ident
                      and receipt.get("manifest_sha256") == digest(manifest))
    state = (receipt.get("state") if receipt else
             queue.get("state") if queue and queue.get("snapshot_id") == ident else None)
    phase = receipt.get("error_phase") if receipt else None
    code = receipt.get("error_code", "") if receipt else ""
    return {
        "pack_identity": digest({"name": name})[:20], "allocated_bytes": blocks(info),
        "declared_state": state if state in APPROVED_STATES else "UNCLASSIFIED",
        "manifest_matches_pack_name_and_bytes": manifest_ok,
        "manifest_file_identity_matches": physical_match,
        "receipt_matches_manifest_digest": receipt_ok,
        "queue_references_pack": bool(queue and queue.get("snapshot_id") == ident),
        "complete_receipt_report_present_with_matching_size": bool(receipt_ok and state == "COMPLETE"
                                             and approved_record(receipt.get("computed_report") or {})),
        "failed_phase": phase if isinstance(phase, str) and re.fullmatch("[A-Z_]{1,50}", phase or "") else None,
        "failed_code": code if isinstance(code, str) and CODE.fullmatch(code) else None,
        "first_sealed_date_utc": (datetime.fromtimestamp(manifest["sealed_at"], timezone.utc).date().isoformat()
                                  if manifest_ok and type(manifest.get("sealed_at")) in (int, float)
                                  and 0 < manifest["sealed_at"] < 4_000_000_000 else None),
    }


def packs_at(root, uid, digest, approved_record):
    deadline = monotonic() + 2.5
    errors, rows = Counter(), []
    root_before = root.lstat()
    device = root_before.st_dev
    for _, dirs, names, dir_fd in os.fwalk(root, topdown=True, follow_symlinks=False,
                                          onerror=lambda _: errors.update(("UNREADABLE_SCOPE",))):
        if monotonic() > deadline or len(rows) >= 20:
            errors["BUDGET_REACHED"] += 1
            break
        if os.fstat(dir_fd).st_dev != device:
            dirs.clear()
            continue
        for name in sorted(names):
            if monotonic() > deadline or len(rows) >= 20:
                errors["BUDGET_REACHED"] += 1
                break
            if PACK.fullmatch(name):
                try:
                    rows.append(pack_metadata(dir_fd, name, uid, digest, approved_record))
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    errors[str(exc) if re.fullmatch(r"[A-Z][A-Z_]{2,60}", str(exc))
                           else "PACK_METADATA_UNAVAILABLE"] += 1
    # The top-level mount anchor must still be the one measured.
    require(identity_key(root.lstat()) == identity_key(root_before), "PACK_ROOT_MOVED")
    return {"packs": rows, "partial_reasons": dict(errors)}


class ByteCounter:
    def __init__(self):
        self.size = 0

    def write(self, data):
        self.size += len(data)
        return len(data)


def projected_report_gzip(fd, name, expected, deadline):
    sink, chunks = ByteCounter(), 0
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC, dir_fd=fd)
    with os.fdopen(source, "rb") as stream, gzip.GzipFile(filename="", fileobj=sink, mode="wb",
                                                           compresslevel=1, mtime=0) as encoder:
        require(pin(os.fstat(stream.fileno())) == pin(expected), "REPORT_SAMPLE_MOVED")
        while chunk := stream.read(128 * 1024):
            chunks += len(chunk)
            require(monotonic() < deadline and chunks <= expected.st_size, "REPORT_SAMPLE_BUDGET")
            encoder.write(chunk)
        require(chunks == expected.st_size and pin(os.fstat(stream.fileno())) == pin(expected)
                and pin(os.stat(name, dir_fd=fd, follow_symlinks=False)) == pin(expected),
                "REPORT_SAMPLE_MOVED")
    return sink.size


def report_projection(root, uid):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        deadline = monotonic() + 2.5
        names = os.listdir(fd)
        require(len(names) <= 1200, "REPORT_DIRECTORY_BOUND")
        totals, selected, examined, sampled = Counter(), {}, set(), []
        remaining = MAX_REPORT_TOTAL
        for name in names:
            match = REPORT.fullmatch(name)
            if match is None:
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != uid or info.st_mode & 0o022):
                totals["excluded_files"] += 1
                continue
            period = match.group(1)
            totals[period + "_files"] += 1
            totals[period + "_allocated_bytes"] += blocks(info)
            if 0 < info.st_size <= MAX_REPORT:
                selected.setdefault(period, []).append((name, info))
        for period, paths in sorted(selected.items()):
            for name, info in (max(paths, key=lambda p: p[1].st_mtime_ns),
                               min(paths, key=lambda p: p[1].st_mtime_ns)):
                if name in examined or info.st_size > remaining or monotonic() >= deadline:
                    continue
                examined.add(name)
                remaining -= info.st_size
                try:
                    projected = projected_report_gzip(fd, name, info, deadline)
                except (OSError, ValueError):
                    totals["sample_unavailable_files"] += 1
                    continue
                sampled.append({"period_type": period, "original_bytes": info.st_size,
                                "estimated_gzip_bytes": projected})
        return {"totals": dict(totals), "sample": sampled, "source_bytes_read_bound": MAX_REPORT_TOTAL - remaining,
                "method": "gzip-level-1-in-memory-no-files-written"}
    finally:
        os.close(fd)


def shadow_staging_count(root):
    names = os.listdir(root)
    require(len(names) <= 512, "SHADOW_ARTIFACT_NAMESPACE_BOUND")
    return sum(STAGE.fullmatch(name) is not None for name in names)


def kind(name):
    if re.fullmatch(r"computed-[a-f0-9]{64}\.json\.gz", name):
        return "computed_audit"
    if re.fullmatch(r"cut-[a-f0-9]{64}\.json\.gz", name):
        return "committed_cut"
    if re.fullmatch(r"\.computed-report\.[A-Za-z0-9_-]{5,24}\.tmp", name):
        return "computed_report_temporary"
    if re.fullmatch(r"\.capture-[a-f0-9]{32}\.tmp", name):
        return "cold_capture_temporary"
    if re.fullmatch(r"[a-f0-9]{32}\.pack", name):
        return "cold_pack"
    if re.fullmatch(r"(manifest|receipt)-[a-f0-9]{32}\.json", name):
        return "cold_" + name.split("-",1)[0]
    if re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}\.json\.gz", name):
        return "dated_preopen"
    if name.endswith(".tmp"):
        return "other_temporary"
    if name.endswith((".tar", ".tar.gz", ".tgz", ".zip", ".tar.zst")):
        return "package"
    if name.endswith((".db", ".sqlite", ".sqlite3", ".db.gz", ".db.zst")):
        return "sqlite"
    if name.endswith(".gz"):
        return "compressed_other"
    if name.endswith(".json"):
        return "json_other"
    return "other"


def number_of_references(data, uid):
    # Names are kept private. The receipt exposes counts and bytes only.
    root = data / "paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    try:
        if not root.is_dir() or any(path.is_symlink() for path in (root, *root.parents)):
            return {"state": "NO_VERIFICADO", "reason": "SHADOW_ARTIFACT_DIRECTORY_ABSENT"}
        from rc6_shadow_runtime.persistence import EvidenceFiles
        from rc6_shadow_runtime.cold_audit import Directory
        files = EvidenceFiles(root, payload_limit=4 * 1024**2)
        pointer1 = files.read("CURRENT.json")
        queue, active_ids, keep_reports = None, set(), set()
        receipt_states = Counter()
        active_cuts = list(root.glob("cut-*.json.gz"))
        require(len(active_cuts) <= 6, "SHADOW_CUT_COUNT_UNSAFE")
        with Directory(files) as cold:
            queue = cold.read("queue.json")
            for path in active_cuts:
                report = files.read(path.name)["report"].get("computed_report", {})
                if report.get("snapshot_id"):
                    active_ids.add(report["snapshot_id"])
                if report.get("file"):
                    keep_reports.add(report["file"])
            if queue:
                active_ids.add(queue["snapshot_id"])
            receipt_files = {}
            for name, info in cold.entries():
                if name.startswith("receipt-"):
                    r = cold.read(name)
                    state = r["state"]
                    require(state in ("COMPLETE","FAILED","ABORTED_UNPUBLISHED"), "COLD_RECEIPT_STATE_UNEXPECTED")
                    receipt_states[state] += 1
                    rec = r.get("computed_report") or (r.get("previous_receipt") or {}).get("computed_report") or {}
                    if rec.get("file"):
                        receipt_files[rec["file"]] = state
                        if r["snapshot_id"] in active_ids or state != "COMPLETE":
                            keep_reports.add(rec["file"])
        pointer2 = files.read("CURRENT.json")
        require(pointer1 == pointer2, "SHADOW_POINTER_MOVED_DURING_CENSUS")
        registered = Counter()
        for path in root.glob("computed-*.json.gz"):
            if kind(path.name) != "computed_audit":
                continue
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1,
                    "SHADOW_ARTIFACT_FILE_CUSTODY")
            label = ("protected" if path.name in keep_reports else
                     "superseded_receipt_reference" if path.name in receipt_files else "no_cold_receipt_reference")
            registered[label + "_files"] += 1
            registered[label + "_bytes"] += blocks(info)
        return {"state": "OBSERVED", "cut_count": len(active_cuts),
                "queue_state": queue.get("state") if queue else None,
                "receipt_states": dict(receipt_states), "computed_files": dict(registered)}
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, ImportError) as exc:
        reason = str(exc)
        return {"state": "NO_VERIFICADO", "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason)
                else "SHADOW_REFERENCE_INVENTORY_UNAVAILABLE"}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_release_state, user_lock
    from rc6_shadow_runtime.persistence import digest

    at = datetime.now(timezone.utc)
    require(byma_paper_spot_phase(at) == "CLOSED", "AUDIT_OUTSIDE_CLOSED_MARKET")
    os.nice(12)
    identity = Identity.current()
    lock_path = no_alias(identity.state / 'deploy.lock')
    require(lock_path.is_file(), 'DEPLOY_OWNER_LOCK_ABSENT')
    with user_lock(lock_path):
        current, _ = read_release_state(identity)
        require(current["source_sha"] == source and current["source_tree"] == tree
                and current.get("state") == "VALIDADO_RUNTIME", "INSTALLED_RELEASE_MISMATCH")
        require(current["health"]["orders_guard"] == "BLOCKED"
                and current["database"]["real_orders_sent"] == 0, "LAST_RELEASE_PAPER_SAFETY_UNVERIFIED")
        require(product == '122929e73d4a10690caa9a4ca1af88c08783a09c'
                and source == '02814b7a7c51c8e584020a746664443f5830865f'
                and current['attempt'] == '46321013458-1', 'AUDIT_RELEASE_NOT_REVIEWED')
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        data = no_alias(ROOT / "data")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        shadow_root = no_alias(hot.parent / "artifacts" / hot.name / "dynamic-shadow")
        def live_report_exists(record):
            name = record.get("file", "")
            if not isinstance(name, str) or kind(name) != "computed_audit" or name != (
                    "computed-" + str(record.get("sha256")) + ".json.gz"):
                return False
            try:
                info = (shadow_root / name).lstat()
            except FileNotFoundError:
                return False
            return private_stat(info, uid) and info.st_size == record.get("compressed_bytes")

        active_packs = packs_at(no_alias(shadow_root / "cold-audit"), uid, digest, live_report_exists)
        deploy_packs = packs_at(no_alias(data / "deploy"), uid, digest, live_report_exists)
        reports = report_projection(no_alias(shadow_root.parent / "reports"), uid)
        references = number_of_references(data, uid)
        stage_files = shadow_staging_count(shadow_root)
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
            "active_pack_inventory": active_packs, "deploy_pack_inventory": deploy_packs,
            "report_projection": reports, "shadow_references": references,
            "abandoned_staging_files": stage_files, "same_release_roles_running": stable_roles,
            "result": "COMPLETE" if stable_roles else "PARTIAL",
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
            proc = ssh_run(ssh, ("/usr/bin/timeout", "--kill-after=1s", "23s",
                                 "/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree),
                           data=Path(__file__).read_bytes(), timeout=39)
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

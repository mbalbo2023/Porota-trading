"""One bounded storage receipt for the dedicated Porota rootless release."""
import json
from hashlib import sha256
import os
import pwd
import re
import stat
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic


SCHEMA = "porota.rc6.storage.duplication.readonly.v1"
SHA = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
ROOT = Path("/opt/porota-trading")
DATA_GROUPS = frozenset(("paper_v17", "market", "history", "evidence", "logs",
                         "backups", "deploy", "reports", "snapshots", "artifacts"))
DOCKER_GROUPS = frozenset(("overlay2", "image", "containers", "volumes", "buildkit",
                           "containerd", "plugins", "network", "tmp"))
STATE_GROUPS = frozenset(("releases", "attempts", "archive", "backups", "staging"))
MAX_ENTRIES = 100_000
MIN_COPY_CANDIDATE = 8 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def identity_key(meta):
    return meta.st_dev, meta.st_ino


def blocks(meta):
    return meta.st_blocks * 512


def mount_paths():
    def decode(name):
        return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), name)
    with Path("/proc/self/mountinfo").open(encoding="utf-8") as contents:
        return {Path(decode(line.split()[4])) for line in contents}


def file_class(name):
    if name.endswith((".db", ".sqlite", ".sqlite3", ".db.gz", ".sqlite.gz", ".db.zst", ".sqlite.zst")):
        return "sqlite"
    if name.endswith((".tar", ".tar.gz", ".tar.zst", ".tgz", ".zip")):
        return "package"
    return None


def scan(root, labels, mounts, hardlinks, candidates, seconds):
    """Count allocated blocks from metadata only, excluding nested mounts and symlinks."""
    own = root.lstat()
    require(stat.S_ISDIR(own.st_mode), "AUDIT_ROOT_NOT_DIRECTORY")
    deadline = monotonic() + seconds
    totals, upper, counts = Counter(), Counter(), Counter()
    totals["root_directory"] = blocks(own)
    stack = [(os.scandir(root), (), "other")]
    budget_hit = False
    try:
        while stack:
            if counts["entries"] >= MAX_ENTRIES or monotonic() >= deadline:
                budget_hit = True
                break
            entries, parent, group = stack[-1]
            try:
                entry = next(entries, None)
            except OSError:
                counts["unreadable"] += 1
                entry = None
            if entry is None:
                entries.close()
                stack.pop()
                continue
            counts["entries"] += 1
            parts = (*parent, entry.name)
            path = Path(entry.path)
            if path in mounts or (len(parts) == 3 and parts[0] == "overlay2" and parts[2] == "merged"):
                counts["mounts_skipped"] += 1
                continue
            try:
                meta = entry.stat(follow_symlinks=False)
                if meta.st_dev != own.st_dev:
                    counts["mounts_skipped"] += 1
                    continue
                if stat.S_ISLNK(meta.st_mode):
                    counts["symlinks_skipped"] += 1
                    continue
                reg, directory = stat.S_ISREG(meta.st_mode), stat.S_ISDIR(meta.st_mode)
                if not (reg or directory):
                    continue
                if not parent:
                    group = entry.name if entry.name in labels else "other"
                    if entry.name.startswith("market_history.db"):
                        group = "market_history_sqlite"
                if reg and meta.st_nlink > 1:
                    key = identity_key(meta)
                    if key in hardlinks:
                        counts["hardlinks_counted_once"] += 1
                        counts["hardlink_double_count_avoided_bytes"] += blocks(meta)
                        continue
                    hardlinks.add(key)
                totals[group] += blocks(meta)
                if parts[0] == "overlay2" and len(parts) >= 3 and parts[2] == "diff":
                    upper[parts[1]] += blocks(meta)
                if reg and candidates is not None and meta.st_size >= MIN_COPY_CANDIDATE:
                    category = file_class(entry.name)
                    if category:
                        candidates[(category, meta.st_size)].append(blocks(meta))
                if directory:
                    stack.append((os.scandir(entry.path), parts, group))
            except OSError:
                counts["unreadable"] += 1
    finally:
        for entries, _, _ in stack:
            entries.close()
    return {
        "scan_state": "PARTIAL" if budget_hit or counts["unreadable"] else "COMPLETE",
        "budget_reached": budget_hit,
        "allocated_bytes": sum(totals.values()),
        "by_category_allocated_bytes": dict(totals.most_common()),
        "counts": dict(counts),
    }, upper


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


HISTORICAL_TABLES = (
    "history_versions_v2", "history_canonical_v2",
    "history_versions_v2_legacy", "history_canonical_v2_legacy",
    "history_close_versions_v1", "history_close_versions_v1_legacy",
    "local_eod_receipts_v1", "local_eod_provenance_v1", "history_local_daily_v1",
    "history_batch_rows_v2", "history_checks_v2", "history_source_conflicts_v2",
    "history_migration_map_v2", "history_migration_quarantine_v2",
    "candle_versions", "candle_series",
)
PAPER_GROUPS = frozenset((
    "observer_v17.db", "observer_v17.db-wal", "observer_v17.db-shm",
    "market", "archive", "archives", "artifacts", "backups", "evidence",
    "exports", "logs", "reports", "runtime", "shadow", "snapshots",
    "history", "scalping", "readiness", "shadow_runtime", "data",
))
CACHE_ID = re.compile(r"[0-9a-f]{64}")


def repeated_image_layers(manager, current, read_regular, no_alias):
    image_id = current["image_id"]
    require(IMAGE.fullmatch(image_id), "INSTALLED_IMAGE_ID_INVALID")
    docker = manager.docker
    private_ids = set(docker.call("image", "ls", "-aq", "--no-trunc", timeout=2).splitlines())
    require(image_id in private_ids and all(IMAGE.fullmatch(entry) for entry in private_ids),
            "PRIVATE_IMAGE_INVENTORY_MISMATCH")
    rows = json.loads(docker.call("image", "inspect", image_id, timeout=3))
    require(isinstance(rows, list) and len(rows) == 1 and rows[0]["Id"] == image_id,
            "INSTALLED_IMAGE_INSPECT_MISMATCH")
    layers = rows[0]["RootFS"]["Layers"]
    require(isinstance(layers, list) and 0 < len(layers) <= 100 and all(IMAGE.fullmatch(x) for x in layers),
            "INSTALLED_ROOTFS_LAYERS_INVALID")

    store = manager.identity.store
    store_layers = store / "image/overlay2/layerdb/sha256"
    occurrences = Counter(layers)
    groups = {digest: {"references": count, "cache_ids": set(), "unmatched": 0}
              for digest, count in occurrences.items() if count > 1}
    chain = ""
    for digest in layers:
        chain = digest if not chain else "sha256:" + sha256((chain + " " + digest).encode("ascii")).hexdigest()
        if digest not in groups:
            continue
        group = groups[digest]
        try:
            layer = store_layers / chain.split(":", 1)[1]
            require(read_regular(layer / "diff", 160).decode("ascii").strip() == digest,
                    "LAYER_DIFF_ID_MISMATCH")
            cache_id = read_regular(layer / "cache-id", 128).decode("ascii").strip()
            require(CACHE_ID.fullmatch(cache_id), "LAYER_CACHE_ID_INVALID")
            group["cache_ids"].add(cache_id)
        except (OSError, UnicodeError, ValueError, RuntimeError):
            group["unmatched"] += 1

    scans = {}
    deadline = monotonic() + 2.0
    mounts, hardlinks = mount_paths(), set()
    for group in groups.values():
        for cache_id in sorted(group["cache_ids"]):
            if cache_id in scans:
                continue
            if monotonic() >= deadline:
                break
            try:
                diff = no_alias(store / "overlay2" / cache_id / "diff")
                usage, _ = scan(diff, frozenset(), mounts, hardlinks, None,
                                max(0.0, deadline - monotonic()))
                scans[cache_id] = usage
            except (OSError, ValueError, RuntimeError):
                scans[cache_id] = None

    output = []
    for group in groups.values():
        directory_bytes = []
        for cache_id in group["cache_ids"]:
            detail = scans.get(cache_id)
            if detail and detail["scan_state"] == "COMPLETE":
                directory_bytes.append(detail["allocated_bytes"])
        complete = group["unmatched"] == 0 and len(directory_bytes) == len(group["cache_ids"])
        output.append({
            "image_references": group["references"],
            "distinct_layer_directories": len(group["cache_ids"]),
            "unmatched_chain_entries": group["unmatched"],
            "directories_measured": len(directory_bytes),
            "allocated_bytes_by_directory": sorted(directory_bytes, reverse=True),
            "repeat_allocation_after_one_directory_bytes": (
                sum(directory_bytes) - max(directory_bytes, default=0) if complete else None),
            "state": "OBSERVED" if complete else "PARTIAL",
        })
    return {
        "image_count": len(private_ids), "layer_references": len(layers),
        "distinct_layer_digests": len(occurrences), "repeat_digest_groups": output,
        "observed_repeat_directory_bytes": sum(g["repeat_allocation_after_one_directory_bytes"] or 0 for g in output),
        "state": "OBSERVED" if all(g["state"] == "OBSERVED" for g in output) else "PARTIAL",
    }


def uint(data, offset, width):
    require(0 <= offset <= len(data) - width, "SQLITE_PAGE_FIELD_BOUND")
    return int.from_bytes(data[offset:offset + width], "big")


def varint(data, offset, end):
    value = 0
    for index in range(9):
        require(offset < end, "SQLITE_RECORD_VARINT_BOUND")
        byte = data[offset]
        offset += 1
        if index == 8:
            return (value << 8) | byte, offset
        value = (value << 7) | (byte & 127)
        if byte < 128:
            return value, offset
    raise ValueError("SQLITE_RECORD_VARINT_BOUND")


class PageReadBudget(ValueError):
    pass


class SQLitePageMetadata:
    """Read the schema and B-tree headers from a stable main file, without SQLite."""
    def __init__(self, fd, size):
        self.fd = fd
        self.total_bytes = size
        self.deadline = monotonic() + 2.4
        self.cache = {}
        header = os.pread(fd, 100, 0)
        require(header[:16] == b"SQLite format 3\0", "SQLITE_HEADER_SIGNATURE")
        page_size = uint(header, 16, 2)
        self.page_size = 65536 if page_size == 1 else page_size
        require(512 <= self.page_size <= 65536 and self.page_size.bit_count() == 1
                and size % self.page_size == 0, "SQLITE_HEADER_PAGE_SIZE")
        self.page_count = size // self.page_size
        self.usable = self.page_size - header[20]
        self.freelist = uint(header, 36, 4)
        require(self.usable >= 480 and uint(header, 56, 4) == 1, "SQLITE_HEADER_FORMAT")

    def page(self, number):
        if number not in self.cache:
            if monotonic() >= self.deadline or len(self.cache) >= 1536 \
                    or len(self.cache) * self.page_size >= 6 * 1024**2:
                raise PageReadBudget("SQLITE_PAGE_READ_BUDGET")
            require(1 <= number <= self.page_count, "SQLITE_PAGE_POINTER_BOUND")
            page = os.pread(self.fd, self.page_size, (number - 1) * self.page_size)
            require(len(page) == self.page_size, "SQLITE_PAGE_READ_LENGTH")
            self.cache[number] = page
        return self.cache[number]

    def node(self, number):
        data = self.page(number)
        head = 100 if number == 1 else 0
        kind = data[head]
        require(kind in (2, 5, 10, 13), "SQLITE_BTREE_TYPE")
        interior = kind in (2, 5)
        count = uint(data, head + 3, 2)
        start = head + (12 if interior else 8)
        require(start + 2 * count <= self.usable, "SQLITE_BTREE_CELL_COUNT")
        pointers = tuple(uint(data, start + 2 * n, 2) for n in range(count))
        require(all(start + 2 * count <= p < self.usable for p in pointers), "SQLITE_BTREE_CELL_POINTER")
        if not interior:
            return kind, pointers
        require(all(p + 4 <= self.usable for p in pointers), "SQLITE_BTREE_CHILD_POINTER")
        children = (*[uint(data, p, 4) for p in pointers], uint(data, head + 8, 4))
        require(all(1 <= child <= self.page_count and child != number for child in children),
                "SQLITE_BTREE_CHILD_PAGE")
        return kind, children

    def schema_columns(self, page, cell):
        payload, start = varint(page, cell, self.usable)
        _, start = varint(page, start, self.usable)
        minimum = ((self.usable - 12) * 32 // 255) - 23
        maximum = self.usable - 35
        local = payload
        if payload > maximum:
            candidate = minimum + (payload - minimum) % (self.usable - 4)
            local = candidate if candidate <= maximum else minimum
        end = start + local
        require(end <= self.usable, "SQLITE_SCHEMA_LOCAL_LIMIT")
        header, serial_offset = varint(page, start, end)
        require(serial_offset < start + header <= end, "SQLITE_SCHEMA_HEADER_LIMIT")
        values, value_offset = [], start + header
        for _ in range(4):
            serial, serial_offset = varint(page, serial_offset, start + header)
            if serial >= 13 and serial % 2 == 1:
                size = (serial - 13) // 2
                require(value_offset + size <= end, "SQLITE_SCHEMA_FIELD_LIMIT")
                value = page[value_offset:value_offset + size].decode("utf-8")
            elif serial in (0, 1, 2, 3, 4, 5, 6, 8, 9):
                size = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 8, 8: 0, 9: 0}[serial]
                require(value_offset + size <= end, "SQLITE_SCHEMA_FIELD_LIMIT")
                value = serial - 8 if serial in (8, 9) else (
                    int.from_bytes(page[value_offset:value_offset + size], "big", signed=True) if size else None)
            else:
                raise ValueError("SQLITE_SCHEMA_COLUMN_TYPE")
            values.append(value)
            value_offset += size
        return values

    def schema(self):
        todo, seen, candidates = [1], set(), defaultdict(list)
        while todo:
            number = todo.pop()
            require(number not in seen and len(seen) < 64, "SQLITE_SCHEMA_PAGE_BUDGET")
            seen.add(number)
            kind, record = self.node(number)
            if kind == 5:
                todo.extend(record)
            else:
                require(kind == 13, "SQLITE_SCHEMA_BTREE_TYPE")
                page = self.page(number)
                for start in record:
                    object_type, name, owner, root = self.schema_columns(page, start)
                    if owner in HISTORICAL_TABLES and object_type in ("table", "index") and type(root) is int and root > 0:
                        candidates[owner].append((object_type, root))
        return candidates

    def pages_in_tree(self, root):
        # Find the common depth using one path. The final frontier is counted
        # from its parents; no per-row payload or leaf-page sweep is needed.
        current, depth = root, 0
        while True:
            kind, references = self.node(current)
            if kind in (10, 13):
                break
            require(depth < 9, "SQLITE_BTREE_DEPTH_BOUND")
            current = references[0]
            depth += 1
        leaf_kind = kind
        frontier = {root}
        seen = {root}
        for _ in range(depth):
            next_frontier = set()
            for number in sorted(frontier):
                kind, children = self.node(number)
                require(kind == (5 if leaf_kind == 13 else 2), "SQLITE_BTREE_BALANCE")
                for child in children:
                    require(child not in seen, "SQLITE_BTREE_REPEATED_CHILD")
                    seen.add(child)
                    next_frontier.add(child)
            frontier = next_frontier
        return len(seen)

    def layout(self):
        roots = self.schema()
        result = {
            table: {"primary_btree_bytes": None, "index_btree_bytes": 0, "indexes_measured": 0,
                    "indexes_present": sum(kind == "index" for kind, _ in roots[table])}
            for table in HISTORICAL_TABLES if table in roots
        }
        for wanted in ("table", "index"):
            for table, values in result.items():
                for kind, root in roots[table]:
                    if kind != wanted:
                        continue
                    try:
                        allocated = self.pages_in_tree(root) * self.page_size
                    except PageReadBudget:
                        break
                    if kind == "table":
                        values["primary_btree_bytes"] = allocated
                    else:
                        values["index_btree_bytes"] += allocated
                        values["indexes_measured"] += 1
        return {"state": "OBSERVED" if all(v["primary_btree_bytes"] is not None
                                          and v["indexes_measured"] == v["indexes_present"] for v in result.values()) else "PARTIAL",
                "method": "BTREE_PAGES_ONLY_EXCLUDES_OVERFLOW",
                "db_bytes": self.total_bytes, "page_size": self.page_size, "freelist_pages": self.freelist,
                "pages_read": len(self.cache), "metadata_read_bytes": len(self.cache) * self.page_size + 100,
                "tables": result, "legacy_tables_present": sorted(k for k in result if k.endswith("_legacy"))}


def file_pin(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, "SQLITE_FILE_CUSTODY")
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def historical_layout(path):
    paths = (path, Path(str(path) + "-wal"), Path(str(path) + "-journal"))
    try:
        before = tuple(file_pin(item) for item in paths)
        require(before[0] is not None, "HISTORICAL_FILE_MISSING")
        require(all(pin is None or pin[2] == 0 for pin in before[1:]), "HISTORICAL_WAL_OR_JOURNAL_NONEMPTY")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME)
        try:
            st = os.fstat(fd)
            require((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) == before[0],
                    "HISTORICAL_FILE_CHANGED")
            layout = SQLitePageMetadata(fd, st.st_size).layout()
        finally:
            os.close(fd)
        require(tuple(file_pin(item) for item in paths) == before, "HISTORICAL_FILE_CHANGED")
        return layout
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        why = str(exc)
        return {"state": "NO_VERIFICADO", "reason": why if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", why)
                else "HISTORICAL_METADATA_READ_UNAVAILABLE"}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_regular, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock

    at = datetime.now(timezone.utc)
    require(byma_paper_spot_phase(at) == "CLOSED", "AUDIT_OUTSIDE_CLOSED_MARKET")
    os.nice(12)
    identity = Identity.current()
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        require(current["source_sha"] == source and current["source_tree"] == tree
                and current.get("state") == "VALIDADO_RUNTIME", "INSTALLED_RELEASE_MISMATCH")
        require(current["health"]["orders_guard"] == "BLOCKED"
                and current["database"]["real_orders_sent"] == 0, "LAST_RELEASE_PAPER_SAFETY_UNVERIFIED")
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        data = no_alias(ROOT / "data")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        cold_file = no_alias(data / "market_history.db")
        layers = repeated_image_layers(manager, current, read_regular, no_alias)
        cold = historical_layout(cold_file)
        paper, _ = scan(hot.parent, PAPER_GROUPS, mount_paths(), set(), None, 1.5)
        return {
            "schema": SCHEMA, "state": "OBSERVED", "observed_at": at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(), "uid": uid, "rootless": True,
            "product_sha": product, "source_sha": source, "source_tree": tree,
            "image_id": current["image_id"], "release_attempt": current["attempt"],
            "read_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "image_repetitions": layers, "historical_sqlite_metadata": cold, "paper_directory": paper,
            "ppi_watch_queried": False, "foreign_containers_inspected": 0,
        }


def failure(exc):
    reason = str(exc)
    return {"schema": SCHEMA, "state": "NO_VERIFICADO",
            "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason) else "STORAGE_SAMPLE_UNAVAILABLE"}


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
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            receipt = sample(*sys.argv[2:])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            receipt = failure(exc)
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

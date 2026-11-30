"""One bounded storage receipt for the dedicated Porota rootless release."""
import json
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


SCHEMA = "porota.rc6.storage.paper_sqlite_checkpointed.v1"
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


PAPER_TABLES = (
    "trade_gate_evaluations", "paper_decisions", "market_snapshots", "candle_versions",
    "candle_samples", "paper_learning_samples", "paper_events", "paper_position_marks",
    "source_sync", "symbol_cycle_metrics", "production_history", "market_historical_ohlcv",
    "historical_raw_archive", "candle_series", "ppi_intraday_points", "iol_gateway_cache",
    "paper_positions", "paper_fills", "candidate_identity_v2", "scalping_candidates",
    "paper_notification_outbox", "worker_runs", "report_registry", "universe_cycle_metrics",
    "api_health", "sre_snapshots", "financial_news", "financial_series",
    "paper_cauciones", "history_versions_v2", "history_canonical_v2",
)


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
                    if owner in PAPER_TABLES and object_type in ("table", "index") and type(root) is int and root > 0:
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
            for table in PAPER_TABLES if table in roots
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


def checkpointed_layout(path):
    paths = (path, Path(str(path) + "-wal"), Path(str(path) + "-journal"))
    try:
        before = tuple(file_pin(item) for item in paths)
        require(before[0] is not None, "PAPER_MAIN_FILE_MISSING")
        require(before[2] is None or before[2][2] == 0, "PAPER_ROLLBACK_JOURNAL_NONEMPTY")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME)
        try:
            st = os.fstat(fd)
            require((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) == before[0],
                    "PAPER_MAIN_FILE_CHANGED")
            layout = SQLitePageMetadata(fd, st.st_size).layout()
        finally:
            os.close(fd)
        observed = tuple(file_pin(item) for item in paths)
        require(observed[0] == before[0] and observed[2] == before[2], "PAPER_MAIN_FILE_CHANGED")
        layout["observed_wal_bytes_at_start"] = before[1][2] if before[1] else 0
        layout["observed_wal_bytes_at_end"] = observed[1][2] if observed[1] else 0
        layout["wal_updated_during_read"] = observed[1] != before[1]
        layout["coverage"] = "CHECKPOINTED_MAIN_ONLY_WAL_NOT_APPLIED"
        return layout
    except (OSError, UnicodeError, ValueError, RuntimeError) as exc:
        why = str(exc)
        return {"state": "NO_VERIFICADO", "reason": why if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", why)
                else "PAPER_MAIN_METADATA_READ_UNAVAILABLE"}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_release_state, user_lock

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
                and current['attempt'] == '46321013458-1', 'PAPER_STORAGE_RELEASE_NOT_REVIEWED')
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        receipt = checkpointed_layout(hot)
        for _ in range(2):
            if receipt.get("reason") != "PAPER_MAIN_FILE_CHANGED":
                break
            receipt = checkpointed_layout(hot)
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
            "paper_sqlite_main": receipt, "same_release_roles_running": stable_roles,
            "result": ("OBSERVED" if receipt["state"] != "NO_VERIFICADO"
                       and stable_roles else "NO_VERIFICADO"),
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
    return 0 if result["state"] == "OBSERVED" and result["result"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            receipt = sample(*sys.argv[2:])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            receipt = failure(exc)
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

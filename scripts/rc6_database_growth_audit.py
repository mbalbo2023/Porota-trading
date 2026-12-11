"""Attribute the SQLite growth by b-tree and check the known data contracts."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import sys
import time


ROOT = Path("/opt/porota-trading")
SCHEMA = "rc6.database-growth-audit.v1"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
SAMPLE = 12000
SERIES = ("symbol", "instrument_type", "market", "currency", "settlement",
          "date", "price_basis", "adjustment_basis")
HISTORY_KEYS = (*SERIES, "source", "previous_version_id", "payload_hash")
SNAPSHOT_KEYS = ("source", "observed_at", "symbol", "asset_class", "settlement", "currency",
                 "market", "book_at", "trade_at", "last_kind", "last", "bid", "ask", "bid_size", "ask_size")
FILL_KEYS = ("paper_id", "source", "side", "filled_at", "quantity", "price", "costs", "slippage")
COUNT_TABLES = {
    "history": ("market_historical_ohlcv", "history_versions_v2", "history_canonical_v2",
                "history_versions_v2_legacy", "history_canonical_v2_legacy",
                "history_batch_rows_v2", "history_checks_v2", "history_migration_quarantine_v2",
                "historical_raw_archive", "history_local_daily_v1"),
    "paper": ("market_snapshots", "trade_gate_evaluations", "decision_evidence_snapshots",
              "paper_positions", "paper_fills", "paper_decisions", "paper_events"),
}


def required(condition, message):
    if not condition:
        raise ValueError(message)


def ident(value):
    required(NAME.fullmatch(value), "SQLITE_OBJECT_NAME_UNVERIFIED")
    return '"' + value + '"'


def bounded(db, statement, limit=2):
    deadline = time.monotonic() + limit
    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
    try:
        return db.execute(statement).fetchall()
    finally:
        db.set_progress_handler(None, 0)


def measure_btree(db, objects):
    rows = bounded(db, "SELECT name, pgsize, payload, unused FROM dbstat('main', 1)", 19)
    totals = defaultdict(lambda: dict(table_bytes=0, index_bytes=0, payload_bytes=0, unused_bytes=0))
    for name, size, payload, unused in rows:
        owner, kind = objects.get(name, (name, "table"))
        entry = totals[owner]
        entry["table_bytes" if kind == "table" else "index_bytes"] += size
        entry["payload_bytes"] += payload
        entry["unused_bytes"] += unused
    return {name: dict(values) for name, values in totals.items()}


def columns(db, table):
    return {r[1] for r in db.execute("PRAGMA table_info(" + ident(table) + ")")}


def sample_equal_rows(db, table, key, tables):
    if table not in tables or not (set(key) | {"id"}) <= columns(db, table):
        return {"state": "SCHEMA_UNAVAILABLE"}
    fields = ", ".join(map(ident, key))
    sql = f"SELECT {fields} FROM {ident(table)} ORDER BY id DESC LIMIT {SAMPLE}"
    try:
        rows = bounded(db, sql, 4)
    except sqlite3.OperationalError:
        return {"state": "BOUNDED_OR_UNAVAILABLE"}
    counts = Counter(rows)
    return {"state": "SAMPLED", "sampled_rows": len(rows),
            "duplicate_rows": len(rows) - len(counts),
            "duplicate_groups": sum(count > 1 for count in counts.values())}


def counts(db, tables, role):
    results = {}
    for name in COUNT_TABLES[role]:
        if name in tables:
            try:
                results[name] = bounded(db, f"SELECT count(*) FROM {ident(name)}")[0][0]
            except sqlite3.OperationalError:
                results[name] = "BOUNDED_OR_UNAVAILABLE"
    return results


def duplicate_indexes(db, tables):
    groups = []
    for table in sorted(tables):
        equivalent = defaultdict(list)
        for _, index, unique, origin, partial in db.execute("PRAGMA index_list(" + ident(table) + ")"):
            if partial or not NAME.fullmatch(index):
                continue
            parts = [part[1:5] for part in db.execute("PRAGMA index_xinfo(" + ident(index) + ")") if part[5]]
            if any(part[0] == -2 for part in parts):  # Expression indexes need their SQL compared too.
                continue
            equivalent[tuple(parts)].append({"name": index, "unique": bool(unique), "origin": origin})
        groups.extend({"table": table, "indexes": members} for members in equivalent.values() if len(members) > 1)
    return groups


def consistency(db, tables, role):
    if role == "history":
        if not {"history_canonical_v2", "history_versions_v2"} <= tables or any(
            not set(SERIES) <= columns(db, name) for name in ("history_canonical_v2", "history_versions_v2")
        ):
            return {"state": "SCHEMA_UNAVAILABLE"}
        fields = ", ".join(map(ident, SERIES))
        mismatch = " OR ".join(f"h.{ident(key)} IS NOT v.{ident(key)}" for key in (*SERIES, "close", "source"))
        sql = f"""WITH recent AS MATERIALIZED (
                    SELECT {fields}, close, source, version_id FROM history_canonical_v2
                    ORDER BY rowid DESC LIMIT {SAMPLE})
                  SELECT count(*), sum(v.id IS NULL), sum(v.id IS NOT NULL AND ({mismatch}))
                  FROM recent h LEFT JOIN history_versions_v2 v ON v.id = h.version_id"""
    else:
        if not {"paper_fills", "paper_positions"} <= tables:
            return {"state": "SCHEMA_UNAVAILABLE"}
        sql = """SELECT count(*), sum(p.paper_id IS NULL), 0
                 FROM paper_fills f LEFT JOIN paper_positions p ON f.paper_id = p.paper_id"""
    try:
        n, orphan, mismatch = bounded(db, sql, 4)[0]
    except sqlite3.OperationalError:
        return {"state": "BOUNDED_OR_UNAVAILABLE"}
    return {"state": "OBSERVED", "rows_checked": n, "orphan_rows": orphan or 0,
            "identity_or_value_mismatches": mismatch or 0,
            "coverage": "RECENT_SAMPLE" if role == "history" else "ALL_PAPER_FILLS"}


def inspect(path, role, *, archived=False):
    required(not any(p.is_symlink() for p in (path, *path.parents)), "SQLITE_PATH_ALIAS")
    info = path.lstat()
    required(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "SQLITE_FILE_UNVERIFIED")
    if archived:
        required(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600,
                 "SQLITE_CUSTODY_FILE_UNVERIFIED")
    wal = Path(str(path) + "-wal")
    required(not wal.is_symlink(), "SQLITE_WAL_ALIAS")
    wal_bytes = wal.stat().st_size if wal.is_file() else 0
    if archived:
        required(not wal_bytes and not Path(str(path) + "-journal").exists(), "SQLITE_ARCHIVE_SIDECAR")
    uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if archived else "")
    out = {"file_bytes": info.st_size, "allocated_bytes": info.st_blocks * 512, "wal_bytes": wal_bytes,
           "mtime_utc": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}
    with closing(sqlite3.connect(uri, uri=True, timeout=0.8)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        for field in ("page_count", "page_size", "freelist_count", "auto_vacuum"):
            out[field] = db.execute("PRAGMA " + field).fetchone()[0]
        out["free_reusable_bytes"] = out["page_size"] * out["freelist_count"]
        objects = {name: (owner, kind) for name, owner, kind in db.execute(
            "SELECT name,tbl_name,type FROM sqlite_schema WHERE type IN ('table','index')"
        ) if NAME.fullmatch(name) and NAME.fullmatch(owner)}
        tables = {name for name, (_, kind) in objects.items() if kind == "table"}
        out["table_count"] = len(tables)
        try:
            stats = measure_btree(db, objects)
            out["btree_state"] = "OBSERVED"
            out["btree_accounted_bytes"] = sum(v["table_bytes"] + v["index_bytes"] for v in stats.values())
            out["btree_top"] = dict(sorted(stats.items(), key=lambda row: -(row[1]["table_bytes"] +
                                                                            row[1]["index_bytes"]))[:36])
        except sqlite3.OperationalError:
            out["btree_state"] = "BOUNDED_OR_UNAVAILABLE"
        out["row_counts"] = counts(db, tables, role)
        if not archived:
            out["equivalent_index_keys"] = duplicate_indexes(db, tables)
            targets = (("history_versions_v2", HISTORY_KEYS),) if role == "history" else (
                ("market_snapshots", SNAPSHOT_KEYS), ("paper_fills", FILL_KEYS),
                ("trade_gate_evaluations", ("decision_key",)), ("paper_decisions", ("decision_key",)))
            out["duplicate_samples"] = {name: sample_equal_rows(db, name, key, tables) for name, key in targets}
            out["integrity_joins"] = consistency(db, tables, role)
    after = path.lstat()
    required((info.st_dev, info.st_ino) == (after.st_dev, after.st_ino), "SQLITE_SOURCE_REPLACED")
    if archived:
        required((info.st_mtime_ns, info.st_size) == (after.st_mtime_ns, after.st_size),
                 "SQLITE_ARCHIVE_CHANGED")
    return out


def focus_metrics(path, role):
    history = {
        "legacy_versions": "SELECT count(*) FROM history_versions_v2_legacy",
        "legacy_canonical": "SELECT count(*) FROM history_canonical_v2_legacy",
        "quarantine": "SELECT reason, count(*) FROM history_migration_quarantine_v2 GROUP BY reason ORDER BY reason",
        "version_source_counts": "SELECT source, count(*) FROM history_versions_v2 GROUP BY source ORDER BY source",
        "indexes": """SELECT name, pgsize FROM dbstat('main', 1)
                      WHERE name IN ('idx_candle_asof','idx_local_daily_session','idx_symbol_date') ORDER BY name""",
    }
    paper = {
        "decision_payloads": """SELECT count(*), count(DISTINCT payload_sha256)
                                  FROM decision_evidence_snapshots""",
        "decision_capture_range": """SELECT min(captured_at), max(captured_at)
                                        FROM decision_evidence_snapshots""",
        "universe_metrics": "SELECT count(*), sum(length(CAST(detail AS BLOB))) FROM universe_cycle_metrics",
        "indexes": """SELECT name, pgsize FROM dbstat('main', 1)
                      WHERE name IN ('idx_candle_asof','idx_intraday_identity_time') ORDER BY name""",
    }
    required(not any(p.is_symlink() for p in (path, *path.parents)) and
             stat.S_ISREG(path.lstat().st_mode), "SQLITE_SOURCE_UNVERIFIED")
    result = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.8)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("BEGIN")
        for name, sql in (history if role == "history" else paper).items():
            try:
                output = bounded(db, sql, 17 if name == "decision_payloads" else 6)
                if name in {"indexes", "quarantine", "version_source_counts"}:
                    output = [(key if isinstance(key, str) and NAME.fullmatch(key) else "OTHER",
                               count) for key, count in output[:36]]
                result[name] = {"state": "OBSERVED", "rows": output}
            except sqlite3.OperationalError:
                result[name] = {"state": "BOUNDED_OR_UNAVAILABLE"}
    return result


def run(source, tree, image, product, attempt, operation="full"):
    uid = os.getuid()
    account = pwd.getpwuid(uid)
    required(uid == os.geteuid() == 1000 and account.pw_name == "porotaadmin"
             and all(re.fullmatch(r"[0-9a-f]{40}", v) for v in (source, tree, product)),
             "AUDIT_RUNTIME_IDENTITY_INVALID")
    home = Path(account.pw_dir)
    installed = home / ".local/state/porota-rc6/releases" / source / "source"
    required(not any(p.is_symlink() for p in (installed, *installed.parents))
             and installed.is_dir() and installed.stat().st_uid == uid and not installed.stat().st_mode & 0o022,
             "AUDIT_INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0, str(installed))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    pin = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    cust = home / ".local/share/rc6-observer-custody"
    result = {"schema": SCHEMA, "read_only": True, **pin, "databases": {}}
    os.nice(12)
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        required(all(current.get(k) == v for k, v in pin.items()) and host.boundary() == current["daemon_id"]
                 and database_snapshot(ROOT / DB_RELATIVE) == current["database"],
                 "AUDIT_RUNTIME_UNVERIFIED")
        for role, live, previous in (
            ("history", ROOT / "data/market_history.db", cust / "history_44917242971/restore-check.sqlite"),
            ("paper", ROOT / DB_RELATIVE, cust / "observer_44918906718/restore-check.sqlite"),
        ):
            if operation == "retention":
                result["databases"][role] = focus_metrics(live, role)
            else:
                result["databases"][role] = {"baseline": inspect(previous, role, archived=True),
                                              "current": inspect(live, role)}
        latest, _ = read_release_state(identity)
        required(latest == current and database_snapshot(ROOT / DB_RELATIVE) == latest["database"],
                 "AUDIT_RUNTIME_CHANGED")
    return {**result, "state": "OBSERVED", "observed_at_utc": datetime.now(timezone.utc).isoformat(),
            "real_orders_sent": latest["database"]["real_orders_sent"]}


if __name__ == "__main__":
    try:
        print(json.dumps(run(*sys.argv[1:]), sort_keys=True))
    except Exception as error:
        reason = str(error)
        print(json.dumps({"schema": SCHEMA, "state": "NO_VERIFICADO", "reason":
                          reason if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", reason) else type(error).__name__}))
        raise SystemExit(1)

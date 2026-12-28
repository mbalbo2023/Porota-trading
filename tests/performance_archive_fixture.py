"""Synthetic historical archive rows for read-only reader regressions.

No native PAPER database source, cursor polling, rollover or report publication.
The v1 DDL is retained only to manufacture static test fixtures in temporary dirs.
"""
import hashlib
import sqlite3
from contextlib import closing

from rc6_performance.common import canonical


AT = "2026-11-02T16:25:00-03:00"
ARCHIVE_DDL = '\nCREATE TABLE IF NOT EXISTS events(\n  id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,\n  source_table TEXT NOT NULL, source_rowid INTEGER NOT NULL,\n  recorded_at TEXT NOT NULL, payload_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS cursors(\n  source_key TEXT NOT NULL, source_table TEXT NOT NULL, last_rowid INTEGER NOT NULL,\n  PRIMARY KEY(source_key,source_table));\nCREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value_json TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS exit_probes(\n  paper_id TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL,\n  detail_json TEXT NOT NULL, PRIMARY KEY(paper_id,stage));\n'


def make_archive(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(ARCHIVE_DDL)
    return path


def insert_event(db, event_key, source_table, rowid, payload):
    raw = canonical(payload)
    db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?)",
               (event_key, source_table, rowid, AT, hashlib.sha256(raw.encode()).hexdigest(), raw))

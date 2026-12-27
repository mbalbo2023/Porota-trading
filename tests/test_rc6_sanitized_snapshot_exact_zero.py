"""An offline evidence package must not certify only a selected observer row."""
from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import pytest

from rc6_audit_evidence import EvidenceError, export_package, verify_package
from rc6_audit_evidence.package import FILL_COLUMNS, POSITION_COLUMNS, SCHEMA


SAFE_ROW = (1, "PRODUCTION_PAPER", 0)
SESSIONS = [(date(2026, 12, 1) + timedelta(days=i)).isoformat() for i in range(20)]
# Fixture-only pseudonym material, never a source-owner key.
SEED = bytes(range(32))


@pytest.fixture
def private_root():
    # The real exporter rejects destinations anywhere within a Git checkout.
    with TemporaryDirectory(prefix="rc6-snapshot-exact-zero-", dir="/tmp") as name:
        yield Path(name).resolve()


def _source(root, rows, *, canonical_schema=False):
    path = root / "fixture.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        # Imported sources need not have the canonical CHECK or affinities.
        # Keep invalid storage classes visible, rather than letting SQLite
        # affinity silently convert a REAL id/counter into an INTEGER.
        schema = ("id INTEGER PRIMARY KEY CHECK(id=1),mode TEXT NOT NULL,"
                  "real_orders_sent INTEGER NOT NULL" if canonical_schema else
                  "id,mode,real_orders_sent")
        db.execute("CREATE TABLE observer_state(" + schema + ")")
        db.executemany("INSERT INTO observer_state VALUES(?,?,?)", rows)
        db.execute("CREATE TABLE paper_positions(" + ",".join(POSITION_COLUMNS) + ")")
        db.execute("CREATE TABLE paper_fills(" + ",".join(FILL_COLUMNS) + ")")
        db.execute("INSERT INTO paper_positions VALUES(" + ",".join("?" for _ in POSITION_COLUMNS) + ")",
                   ("fixture", "v1", "SYNTH", "ACCIONES", "ARS", "BYMA", "CI", "OPEN", "1", "0",
                    None, None, None, "2026-12-01T15:00:00+00:00", None, None, "{}"))
        db.execute("INSERT INTO paper_fills VALUES(" + ",".join("?" for _ in FILL_COLUMNS) + ")",
                   (1, "fixture", "BUY_SIMULATED", "2026-12-01T15:00:00+00:00", "1", "100", "0", "0"))
    return path


def _source_fingerprint(path):
    # Hash without changing source atime ourselves (same platform requirement
    # as the source snapshot contract), and detect unexpected source sidecars.
    members = {}
    for name in (path, *(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        if not name.exists():
            continue
        info = name.stat()
        with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME), "rb") as stream:
            digest = hashlib.sha256(stream.read()).hexdigest()
        members[name.name] = (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
                              info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns, digest)
    return members


@pytest.mark.parametrize("rows", [
    [SAFE_ROW, (2, "PRODUCTION_PAPER", 7)],
    [SAFE_ROW, (2, "PRODUCTION_PAPER", 0)],
    [(2, "PRODUCTION_PAPER", 7), SAFE_ROW],
    [SAFE_ROW, SAFE_ROW],
    [(1.0, "PRODUCTION_PAPER", 0)],
    [("1", "PRODUCTION_PAPER", 0)],
    [(2, "PRODUCTION_PAPER", 0)],
    [(1, "PRODUCTION_PAPER", 0.0)],
    [(1, "PRODUCTION_PAPER", "0")],
    [(1, "PRODUCTION_PAPER", 1)],
    [(1, "SIMULATION", 0)],
    [],
], ids=["extra-nonzero", "extra-zero", "extra-nonzero-first", "duplicate-id", "real-id",
        "text-id", "wrong-id", "real-counter", "text-counter", "nonzero-counter", "wrong-mode", "no-row"])
def test_malformed_observer_state_never_publishes(private_root, rows):
    source = _source(private_root, rows)
    before = _source_fingerprint(source)
    destination = private_root / "evidence"
    with pytest.raises(EvidenceError, match="^PAPER_SOURCE_SAFETY_REQUIRED$"):
        export_package(source, destination, sessions=SESSIONS, pseudonym_key=SEED)
    assert set(private_root.iterdir()) == {source}
    assert _source_fingerprint(source) == before


@pytest.mark.parametrize("canonical_schema", [False, True], ids=["imported-exact-storage", "canonical-affinity"])
def test_exact_observer_state_preserves_existing_package_contract(private_root, canonical_schema):
    source = _source(private_root, [SAFE_ROW], canonical_schema=canonical_schema)
    before = _source_fingerprint(source)
    destination = private_root / "evidence"
    result = export_package(source, destination, sessions=SESSIONS, pseudonym_key=SEED)
    manifest = json.loads((destination / "manifest.json").read_text())
    assert result["status"] == "PACKAGE_RECOMPUTED"
    assert manifest["schema"] == SCHEMA
    # The historical v1/v2 wire label is deliberately not renamed.
    assert manifest["mode"] == "PAPER/SHADOW"
    assert manifest["source_safety"] == "SNAPSHOT_PRODUCTION_PAPER_ZERO_REAL_ORDERS"
    assert result["real_orders_sent"] == manifest["real_orders_sent"] == 0
    assert manifest["source_authentication"] == "EXTERNAL_EVIDENCE_PENDING_UNTIL_SOURCE_OWNER_RECONCILIATION"
    report = verify_package(destination, expected_manifest_sha256=result["manifest_sha256"])
    assert report["status"] == "RECOMPUTED"
    assert report["counts"] == {"positions": 1, "fills": 1, "closed_positions": 0, "open_survivors": 1}
    assert _source_fingerprint(source) == before

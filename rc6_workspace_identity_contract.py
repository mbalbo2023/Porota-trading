"""Explicit-path PAPER dataset identity and artifact-root read contract.

No creation/migration, runtime store, broker, environment path default or
provider authority. Caller supplies the connection for identity verification;
transaction and query-only policy remain with that caller.
"""
from datetime import datetime
from pathlib import Path
import sqlite3
import stat
import uuid

NAMESPACE = 'POROTA_PAPER_V17_FRESH'


def checked_path(value):
    """Rechaza rutas/alias del libro conocido antes de abrirlo con SQLite."""
    raw = Path(value).absolute()
    if any(member.is_symlink() for member in (raw, *raw.parents)):
        raise ValueError('PAPER_V17_DATABASE_ALIAS_FORBIDDEN')
    path = raw.resolve()
    if (raw.name == 'observer_production.db' or path.name == 'observer_production.db'
            or raw.parent.name == 'observer' or path.parent.name == 'observer'):
        raise ValueError('PAPER_V17_LEGACY_PATH_FORBIDDEN')
    # Un alias no es una base independiente: podría escribir el mismo inodo.
    if raw.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError('PAPER_V17_DATABASE_ALIAS_FORBIDDEN')
    for suffix in ('-wal', '-shm', '-journal'):
        member = Path(str(path) + suffix)
        try:
            info = member.lstat()
        except FileNotFoundError:
            continue
        if not path.exists():
            raise ValueError('PAPER_V17_ORPHAN_SIDECAR_FORBIDDEN')
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('PAPER_V17_DATABASE_ALIAS_FORBIDDEN')
    return path


def _artifact_root_for_checked_path(target):
    # Dos datasets en el mismo directorio no comparten nombres de reportes/backups.
    return target.parent / 'artifacts' / target.name


def artifact_root_for_path(path):
    """Require explicit path; never fall back to the operational environment."""
    return _artifact_root_for_checked_path(checked_path(path))


def exact_paper_ledger_zero(connection):
    """Verify the sole observer row in the caller's existing SQLite snapshot.

    The returned storage class is the proof, not a coercion of a missing or
    malformed value. LIMIT 2 is sufficient to reject ambiguous cardinality,
    including a second row with a different ID. No transaction or schema
    changes are made by this read predicate.
    """
    rows = connection.execute(
        "SELECT id,mode,real_orders_sent FROM observer_state LIMIT 2"
    ).fetchall()
    return (len(rows) == 1 and type(rows[0][0]) is int and rows[0][0] == 1
            and rows[0][1] == "PRODUCTION_PAPER"
            and type(rows[0][2]) is int and rows[0][2] == 0)


def identity_from_connection(connection):
    try:
        rows = connection.execute('SELECT * FROM paper_workspace').fetchall()
        names = [r[1] for r in connection.execute('PRAGMA table_info(paper_workspace)')]
        row = dict(zip(names, rows[0])) if len(rows) == 1 else {}
        if (row.get('id') != 1 or row.get('namespace') != NAMESPACE
                or row.get('origin') != 'FRESH_EMPTY' or row.get('imported_legacy') != 0
                or str(uuid.UUID(row['dataset_id'])) != row['dataset_id']
                or datetime.fromisoformat(row['created_at']).tzinfo is None):
            raise ValueError('PAPER_V17_UNVERIFIED_DATABASE')
        return row
    except (sqlite3.Error, KeyError, TypeError, ValueError, IndexError):
        raise ValueError('PAPER_V17_UNVERIFIED_DATABASE') from None

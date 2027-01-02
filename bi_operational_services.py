"""Servicios 24x7 del observador: SRE, backups, macro, noticias y reportes.

No importa el cliente PPI ni contiene capacidad de órdenes. Todas las lecturas
de red son GET públicas; los informes se construyen únicamente con la base
paper y quedan disponibles para el dashboard independiente.
"""

from __future__ import annotations

import calendar
import gzip
import hashlib
import html
import json
import os
import re
import resource
import shutil
import sqlite3
import statistics
import time
from datetime import date, datetime, time as wall_time, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import cd_spot_ledger as spot_ledger
from bs_instrument_contracts import aware_datetime
from bt_caucion_paper import CaucionBook
from cg_paper_workspace import artifact_root
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_CLOSE
from rc6_backup_policy import backups_suspended
from rc6_report_retention import report_json_path, write_report_json
from rc6_iol_market_gateway import iol_primary_enabled


TZ = ZoneInfo(os.getenv("SERVER_TIMEZONE", "America/Argentina/Buenos_Aires"))
ROOT_DATA = artifact_root()
REPORT_DIR = ROOT_DATA / "reports"
BACKUP_DIR = ROOT_DATA / "backups" / "paper"
OFFICIAL_BCRA = None  # RETIRED_OPERATOR_DECISION_2026_10_02
OFFICIAL_SERIES = "https://apis.datos.gob.ar/series/api/series"
NEWS_FEEDS = (
    ("Ámbito", "https://www.ambito.com/rss/home.xml"),
    ("El Cronista", "https://www.cronista.com/files/rss/news.xml"),
    ("WSJ Business", "https://feeds.a.dj.com/rss/WSJcomUSBusiness.xml"),
    ("Bloomberg Markets", "https://feeds.bloomberg.com/markets/news.rss"),
)
DATOS_AR_SERIES = {
    "IPC mensual INDEC": "145.3_INGNACUAL_DICI_M_38",
    "IPC nivel general": "101.1_I2NG_2016_M_22",
    "EMAE actividad": "143.3_NO_PR_2004_A_21",
    "Tipo de cambio mayorista": "168.1_T_CAMBIOR_D_0_0_26",
}
BCRA_VARIABLES = {}  # BCRA active ingestion retired by operator
REPORT_SQLITE_RETRY_SECONDS = 15 * 60
REPORT_REAL_ORDERS_UNVERIFIED = "NO_VERIFICADO"  # Report DB alone is not host/runtime attestation.
PPI_EOD_SOURCE_VERIFIED = "PPI_HISTORY_EXACT_SESSION_VERIFIED"  # Batch only, never entire report.
PPI_EOD_SOURCE_PROVISIONAL = "PPI_HISTORY_PROVISIONAL"
IOL_EOD_SOURCE_NOT_CERTIFIED = "IOL_HISTORY_NOT_CERTIFIED_BY_THIS_REPORT"


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def _connect(path):
    c = sqlite3.connect(str(path), timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def _remove_sqlite_bundle(path):
    """Elimina el archivo temporal SQLite y sus auxiliares WAL/SHM."""
    path = Path(path)
    for item in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        item.unlink(missing_ok=True)


def _backup_disk_admission(source_path, destination_dir):
    """Reserve worst-case raw, gzip and restore copies plus 2 GiB of headroom."""
    source_bytes = Path(source_path).stat().st_size
    required = 2 * source_bytes + 2 * 1024 ** 3
    available = shutil.disk_usage(destination_dir).free
    return available >= required, available, required


def init_schema(store):
    with store.connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS sre_snapshots(
          id INTEGER PRIMARY KEY AUTOINCREMENT, measured_at TEXT NOT NULL,
          state TEXT NOT NULL, db_bytes INTEGER NOT NULL, wal_bytes INTEGER NOT NULL,
          disk_total_bytes INTEGER NOT NULL, disk_free_bytes INTEGER NOT NULL,
          memory_rss_bytes INTEGER NOT NULL, db_query_ms REAL NOT NULL,
          db_integrity TEXT NOT NULL, payload_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS backup_runs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
          kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE, size_bytes INTEGER NOT NULL,
          sha256 TEXT NOT NULL, restore_test TEXT NOT NULL, state TEXT NOT NULL,
          detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS financial_series(
          source TEXT NOT NULL, indicator TEXT NOT NULL, observed_date TEXT NOT NULL,
          value REAL, unit TEXT NOT NULL, fetched_at TEXT NOT NULL,
          PRIMARY KEY(source,indicator,observed_date));
        CREATE TABLE IF NOT EXISTS financial_news(
          id INTEGER PRIMARY KEY AUTOINCREMENT, fetched_at TEXT NOT NULL,
          published_at TEXT, source TEXT NOT NULL, category TEXT NOT NULL,
          title TEXT NOT NULL, url TEXT NOT NULL, UNIQUE(source,title));
        CREATE TABLE IF NOT EXISTS report_registry(
          id INTEGER PRIMARY KEY AUTOINCREMENT, period_type TEXT NOT NULL,
          period_key TEXT NOT NULL, created_at TEXT NOT NULL, pdf_path TEXT,
          ai_path TEXT, state TEXT NOT NULL, detail TEXT NOT NULL,
          UNIQUE(period_type,period_key));
        CREATE TABLE IF NOT EXISTS operational_jobs(
          job_key TEXT PRIMARY KEY, last_run_at TEXT, last_success_at TEXT,
          state TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS universe_cycle_metrics(
          id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
          finished_at TEXT NOT NULL, eligible_total INTEGER NOT NULL,
          selected_count INTEGER NOT NULL, successful_count INTEGER NOT NULL,
          failed_count INTEGER NOT NULL, duration_seconds REAL NOT NULL,
          cursor_before INTEGER NOT NULL, cursor_after INTEGER NOT NULL,
          recommended_limit INTEGER NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS symbol_cycle_metrics(
          id INTEGER PRIMARY KEY AUTOINCREMENT, cycle_started_at TEXT NOT NULL,
          symbol TEXT NOT NULL, latency_ms REAL NOT NULL, state TEXT NOT NULL,
          detail TEXT NOT NULL);
        """)


def _job_due(store, key, seconds):
    with store.connect() as c:
        row = c.execute("SELECT last_run_at FROM operational_jobs WHERE job_key=?", (key,)).fetchone()
    if not row or not row[0]:
        return True
    try:
        return (datetime.now(TZ) - datetime.fromisoformat(row[0])).total_seconds() >= seconds
    except Exception:
        return True


def _job(store, key, state, detail, success=False):
    stamp = now_iso()
    with store.connect() as c:
        previous = c.execute("SELECT last_success_at FROM operational_jobs WHERE job_key=?", (key,)).fetchone()
        last_success = stamp if success else (previous[0] if previous else None)
        c.execute("""INSERT INTO operational_jobs VALUES(?,?,?,?,?)
          ON CONFLICT(job_key) DO UPDATE SET last_run_at=excluded.last_run_at,
          last_success_at=excluded.last_success_at,state=excluded.state,detail=excluded.detail""",
          (key, stamp, last_success, state, str(detail)[:1000]))


def _postclose_daily_due(store, key):
    with store.connect() as c:
        row = c.execute("SELECT state,detail,last_run_at FROM operational_jobs "
                        "WHERE job_key=?", (key,)).fetchone()
    if row and row[0] == "ROJO" and row[1] == "POSTCLOSE_SQLITE_FULL":
        # SQLite capacity is recoverable after cleanup: retain the bounded
        # retry contract, including after a transient outage during postclose.
        return _job_due(store, key, REPORT_SQLITE_RETRY_SECONDS)
    if row and row[2]:
        try:
            # A report or summary (including a quarantined invalid PAPER
            # ledger) needs at most one routine POSTCLOSE attempt per local
            # trading day. A morning/noon report is not today's closing
            # report and MUST be rebuilt once the wheel actually closes.
            # IOL runs in the PAPER spot window. Legacy PPI reports track
            # the extended market-data session since 02-Nov-2026.
            # Forced operator rechecks remain available.
            attempted = datetime.fromisoformat(row[2])
            if attempted.tzinfo is None:
                raise ValueError("POSTCLOSE_REPORT_CLOCK_NAIVE")
            current = datetime.now(TZ)
            previous = attempted.astimezone(TZ)
            cutoff = (BYMA_PAPER_SPOT_CLOSE if iol_primary_enabled()
                      else wall_time(18 if current.date() >= date(2026, 11, 2) else 17))
            if previous.date() == current.date() and previous.time() >= cutoff:
                return False
        except (TypeError, ValueError):
            pass
    return True


def _reports_due(store):
    return _postclose_daily_due(store, "REPORTS")


def _postclose_history_source_ready(store, at):
    """Read existing exact-session PPI history receipt; never request provider data.

    `session=DATE` alone is a requested range, not source certification.
    Only a positive verified/required RAW batch acknowledged after the BYMA
    source-publication floor can attest this *one* history source; it does not
    certify PnL, FCI NAV, the full instrument universe, or real-order safety.
    """
    from co_market_sessions_hf6 import byma_eod_publication_floor

    try:
        if at.tzinfo is None or at.utcoffset() is None:
            return False
        with store.connect() as conn:
            row = conn.execute("""SELECT status,last_attempt_at,last_success_at,detail
              FROM source_sync WHERE source='PPI_PRODUCTION_HISTORY'""").fetchone()
        if not row or row[0] != "VERDE" or not row[1] or not row[2] or not row[3]:
            return False
        attempted = datetime.fromisoformat(str(row[1]).replace("Z", "+00:00"))
        seen = datetime.fromisoformat(str(row[2]).replace("Z", "+00:00"))
        if (seen.tzinfo is None or seen.utcoffset() is None
                or attempted.tzinfo is None or attempted.utcoffset() is None):
            return False
        local = at.astimezone(TZ)
        if (seen.astimezone(TZ).date() != local.date()
                or seen < byma_eod_publication_floor(local)
                or seen > at or attempted < seen or attempted > at):
            return False
        from ak_byma_calendar import es_dia_habil_operativo
        if not es_dia_habil_operativo(local.date()):
            return False
        # One pure OFFHOST parser owns the exact-session RAW provenance,
        # cohort and consumer contract for BOTH BI and postclose snapshot.
        # Import only after cheap DB/clock checks; no second SQLite reader.
        from rc6_postclose_source_contract import verified_ppi_eod_detail
        proof = verified_ppi_eod_detail(row[3], local.date().isoformat())
        return proof is not None
    except (ImportError, KeyError, OSError, ValueError, TypeError, sqlite3.Error):
        return False


def _report_eod_source_status(store, period_type, period_key, start, end, at):
    """Only the legacy PPI exact current single-day report may cite its EOD batch."""
    if iol_primary_enabled():
        # The IOL postclose verifier owns its separate history contract. This
        # report neither reads the retired PPI receipt nor repeats that census.
        return IOL_EOD_SOURCE_NOT_CERTIFIED
    try:
        today = at.astimezone(TZ).date()
        first = datetime.fromisoformat(start.replace("Z", "+00:00"))
        last = datetime.fromisoformat(end.replace("Z", "+00:00"))
        if (period_type != "DIARIO" or period_key != today.isoformat()
                or first.tzinfo is None or last.tzinfo is None
                or first.astimezone(TZ) != datetime.combine(today, datetime.min.time(), TZ)
                or last.astimezone(TZ) != datetime.combine(
                    today + timedelta(days=1), datetime.min.time(), TZ)):
            return PPI_EOD_SOURCE_PROVISIONAL
        return (PPI_EOD_SOURCE_VERIFIED if _postclose_history_source_ready(store, at)
                else PPI_EOD_SOURCE_PROVISIONAL)
    except (AttributeError, TypeError, ValueError):
        return PPI_EOD_SOURCE_PROVISIONAL


def collect_sre(store, include_table_counts=True, schema_ready=False):
    """Fast native read and disk health; table census is auxiliary."""
    if not schema_ready:
        init_schema(store)
    started = time.perf_counter()
    db_path = Path(store.path)
    try:
        # Full-DB integrity verification is intentionally NOT owned by this frequent
        # observer-loop telemetry.  On the production-sized SQLite file it can
        # take minutes and stall the observer heartbeat.  The dedicated
        # rc6_full_db_integrity post-close service is the single recurring owner.
        integrity = "DELEGATED_TO_RC6_FULL_DB_INTEGRITY"
        with store.connect() as c:
            # Read an actual native row, not the constant SELECT 1. Keep the
            # urgent health evidence in every 5-minute tick.
            native = c.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if not native or type(native[0]) is not int or native[0] != 0:
                raise ValueError("SRE_NATIVE_STATE_OR_REAL_ORDER_GUARD_INVALID")
        query_ms = round((time.perf_counter() - started) * 1000, 3)
        counts = {}
        census_ms = None
        census_scope = "DEFERRED_POSTCLOSE"
        if include_table_counts:
            census_started = time.perf_counter()
            with store.connect() as c:
                for table in ("market_snapshots", "paper_decisions", "paper_positions",
                              "paper_learning_samples", "financial_news"):
                    try:
                        counts[table] = int(c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                    except sqlite3.Error:
                        counts[table] = None
            census_ms = round((time.perf_counter() - census_started) * 1000, 3)
            census_scope = "PARTIAL" if any(v is None for v in counts.values()) else "OBSERVED"
        usage = shutil.disk_usage(db_path.parent)
        db_bytes = db_path.stat().st_size if db_path.exists() else 0
        wal_path = Path(str(db_path) + "-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
        free_pct = usage.free / usage.total * 100 if usage.total else 0
        state = ("VERDE" if free_pct >= 20 and query_ms < 250
                 and census_scope != "PARTIAL" and (census_ms is None or census_ms < 250)
                 else "AMARILLO")
        payload = {"tables": counts, "table_count_scope": census_scope,
                   "table_count_ms": census_ms, "query_scope": "NATIVE_OBSERVER_STATE_READ",
                   "disk_free_pct": round(free_pct, 2),
                   "python": os.sys.version.split()[0], "pid": os.getpid(),
                   "full_integrity_check_performed": False,
                   "integrity_owner": "RC6_FULL_DB_INTEGRITY_POSTCLOSE"}
        with store.connect() as c:
            c.execute("""INSERT INTO sre_snapshots VALUES(NULL,?,?,?,?,?,?,?,?,?,?)""",
                      (now_iso(), state, db_bytes, wal_bytes, usage.total, usage.free,
                       rss, query_ms, integrity, json.dumps(payload, ensure_ascii=False)))
            if include_table_counts:
                c.execute("DELETE FROM sre_snapshots WHERE id NOT IN (SELECT id FROM sre_snapshots ORDER BY id DESC LIMIT 2016)")
        _job(store, "SRE_SNAPSHOT", state,
             f"integridad=DELEGATED_TO_RC6_FULL_DB_INTEGRITY; libre={free_pct:.1f}%; "
             f"lectura nativa={query_ms}ms; conteo={census_scope}",
             success=state == "VERDE")
        return payload | {"state": state, "db_bytes": db_bytes, "wal_bytes": wal_bytes,
                          "query_ms": query_ms, "integrity": integrity}
    except Exception as exc:
        _job(store, "SRE_SNAPSHOT", "ROJO", f"{type(exc).__name__}: {exc}")
        return {"state": "ROJO", "detail": str(exc)}


def create_backup(store, force=False):
    """Backup consistente, comprimido y con restore test real."""
    if backups_suspended():
        return None
    init_schema(store)
    key = datetime.now(TZ).strftime("%Y-%m-%d")
    if not force and not _job_due(store, "DAILY_BACKUP", 20 * 3600):
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    admitted, available, required = _backup_disk_admission(store.path, BACKUP_DIR)
    if not admitted:
        _job(store, "DAILY_BACKUP", "DEFERRED_DISK",
             f"DISK_RESERVE_BLOCKED|available={available}|required={required}")
        return None
    raw = BACKUP_DIR / f"observer_{key}.db"
    final = Path(str(raw) + ".gz")
    test = BACKUP_DIR / f".restore_test_{os.getpid()}.db"
    try:
        source = _connect(store.path)
        target = sqlite3.connect(str(raw))
        source.backup(target)
        target.close(); source.close()
        with open(raw, "rb") as src, gzip.open(final, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        _remove_sqlite_bundle(raw)
        digest = hashlib.sha256(final.read_bytes()).hexdigest()
        with gzip.open(final, "rb") as src, open(test, "wb") as dst:
            shutil.copyfileobj(src, dst)
        with sqlite3.connect(str(test)) as c:
            restore = str(c.execute("PRAGMA quick_check").fetchone()[0])
        _remove_sqlite_bundle(test)
        if restore != "ok":
            raise RuntimeError("restore quick_check=" + restore)
        size = final.stat().st_size
        with store.connect() as c:
            c.execute("""INSERT OR REPLACE INTO backup_runs
              (created_at,kind,path,size_bytes,sha256,restore_test,state,detail)
              VALUES(?,?,?,?,?,?,?,?)""",
              (now_iso(), "DAILY", str(final), size, digest, "OK", "VERDE",
               "SQLite online backup + descompresión + PRAGMA quick_check"))
        cutoff = datetime.now(TZ).date() - timedelta(days=30)
        for old in BACKUP_DIR.glob("observer_????-??-??.db.gz"):
            try:
                if date.fromisoformat(old.name[9:19]) < cutoff:
                    old.unlink()
            except Exception:
                pass
        _job(store, "DAILY_BACKUP", "VERDE", f"{final.name}; {size} bytes; restore OK", success=True)
        return str(final)
    except Exception as exc:
        _remove_sqlite_bundle(raw); _remove_sqlite_bundle(test)
        _job(store, "DAILY_BACKUP", "ROJO", f"{type(exc).__name__}: {exc}")
        return None


def create_history_backup(store, force=False):
    """Backup online SQLite del History Store v2 con restore test real."""
    if backups_suspended():
        return None
    init_schema(store)
    if not force and not _job_due(store, "HISTORY_BACKUP", 20 * 3600):
        return None
    source_path = Path(os.getenv("HIST_DB_PATH", "data/market_history.db")).resolve()
    if not source_path.exists():
        _job(store, "HISTORY_BACKUP", "NO_APLICA", "market_history.db todavía no existe")
        return None
    key = datetime.now(TZ).strftime("%Y-%m-%d")
    target_dir = ROOT_DATA / "backups" / "history"
    target_dir.mkdir(parents=True, exist_ok=True)
    admitted, available, required = _backup_disk_admission(source_path, target_dir)
    if not admitted:
        _job(store, "HISTORY_BACKUP", "DEFERRED_DISK",
             f"DISK_RESERVE_BLOCKED|available={available}|required={required}")
        return None
    raw = target_dir / f"market_history_{key}.db"
    final = Path(str(raw) + ".gz")
    test = target_dir / f".restore_test_{os.getpid()}.db"
    try:
        source = _connect(source_path)
        target = sqlite3.connect(str(raw))
        source.backup(target)
        target.close(); source.close()
        with open(raw, "rb") as src, gzip.open(final, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        _remove_sqlite_bundle(raw)
        digest = hashlib.sha256(final.read_bytes()).hexdigest()
        with gzip.open(final, "rb") as src, open(test, "wb") as dst:
            shutil.copyfileobj(src, dst)
        with sqlite3.connect(str(test)) as c:
            restore = str(c.execute("PRAGMA quick_check").fetchone()[0])
        _remove_sqlite_bundle(test)
        if restore != "ok":
            raise RuntimeError("restore quick_check=" + restore)
        size = final.stat().st_size
        with store.connect() as c:
            c.execute("""INSERT OR REPLACE INTO backup_runs
              (created_at,kind,path,size_bytes,sha256,restore_test,state,detail)
              VALUES(?,?,?,?,?,?,?,?)""",
              (now_iso(), "HISTORY_DAILY", str(final), size, digest, "OK", "VERDE",
               "History Store SQLite online backup + descompresión + PRAGMA quick_check"))
        cutoff = datetime.now(TZ).date() - timedelta(days=30)
        for old in target_dir.glob("market_history_????-??-??.db.gz"):
            try:
                if date.fromisoformat(old.name[15:25]) < cutoff:
                    old.unlink()
            except Exception:
                pass
        _job(store, "HISTORY_BACKUP", "VERDE", f"{final.name}; {size} bytes; restore OK", success=True)
        return str(final)
    except Exception as exc:
        _remove_sqlite_bundle(raw); _remove_sqlite_bundle(test)
        _job(store, "HISTORY_BACKUP", "ROJO", f"{type(exc).__name__}: {exc}")
        return None


def _save_financial(store, source, indicator, points, unit):
    with store.connect() as c:
        c.executemany("INSERT OR REPLACE INTO financial_series VALUES(?,?,?,?,?,?)",
                      [(source, indicator, str(day)[:10], float(value), unit, now_iso())
                       for day, value in points if day and value is not None])
    return len(points)


def _publish_monthly_benchmarks(store):
    """Publish received IPC independently of the other financial series."""
    from rc6_monthly_learning import materialize_benchmarks
    try:
        return materialize_benchmarks(at=now_iso(), db_path=store.path)
    except (OSError, ValueError, sqlite3.Error) as exc:
        from rc6_learning_storage import error_code
        return {"state": "BLOCKED", "reason": error_code(exc), "published": 0}


def refresh_financial(store, timeout=10):
    """Series oficiales INDEC/datos.gob.ar; BCRA activo fue retirado por decisión del operador."""
    init_schema(store)
    if not _job_due(store, "FINANCIAL_REFRESH", 12 * 3600):
        return {"state": "CACHED", "monthly_benchmarks": _publish_monthly_benchmarks(store)}
    successes, failures, rows = 0, [], 0
    since = (datetime.now(TZ).date() - timedelta(days=730)).isoformat()
    for name, series_id in DATOS_AR_SERIES.items():
        try:
            url = OFFICIAL_SERIES + "?" + urlencode({"ids": series_id, "start_date": since,
                                                       "format": "json", "limit": 1000})
            req = Request(url, headers={"Accept": "application/json", "User-Agent": "PorotaObserver/16.3.5"})
            with urlopen(req, timeout=timeout) as response:
                payload = json.load(response)
            points = [(row[0], row[1]) for row in payload.get("data", []) if len(row) >= 2]
            unit = "% mensual" if "mensual" in name.lower() else "índice"
            rows += _save_financial(store, "INDEC / datos.gob.ar", name, points, unit)
            successes += 1
        except Exception as exc:
            failures.append(f"INDEC {name}: {type(exc).__name__}")
    state = "VERDE" if successes and not failures else "AMARILLO" if successes else "ROJO"
    detail = f"{successes} series correctas; {rows} puntos; " + (", ".join(failures) if failures else "sin fallas")
    _job(store, "FINANCIAL_REFRESH", state, detail, success=bool(successes))
    return {"state": state, "rows": rows, "failures": failures,
            "monthly_benchmarks": _publish_monthly_benchmarks(store)}


def _clean(text):
    value = re.sub(r"<[^>]+>", "", str(text or ""))
    return " ".join(value.split())[:500]


def _news_category(title):
    text = title.lower()
    if any(word in text for word in ("guerra", "conflicto", "otan", "china", "eeuu", "elección", "sanción")):
        return "Geopolítica"
    if any(word in text for word in ("inflación", "tasa", "banco central", "fed", "dólar", "empleo", "pib")):
        return "Economía"
    return "Mercados"


def refresh_news(store, timeout=8):
    init_schema(store)
    if not _job_due(store, "NEWS_REFRESH", 45 * 60):
        return {"state": "CACHED"}
    try:
        import feedparser
    except Exception as exc:
        _job(store, "NEWS_REFRESH", "ROJO", f"feedparser: {exc}")
        return {"state": "ROJO", "rows": 0}
    good, failures, inserted = 0, [], 0
    for source, url in NEWS_FEEDS:
        try:
            req = Request(url, headers={"User-Agent": "PorotaObserver/16.3.5"})
            with urlopen(req, timeout=timeout) as response:
                parsed = feedparser.parse(response.read(2_000_000))
            if getattr(parsed, "bozo", False) and not parsed.entries:
                raise ValueError("RSS no parseable")
            good += 1
            with store.connect() as c:
                for entry in parsed.entries[:15]:
                    title = _clean(getattr(entry, "title", ""))
                    if not title:
                        continue
                    published = getattr(entry, "published_parsed", None)
                    published_at = datetime.fromtimestamp(calendar.timegm(published), TZ).isoformat() if published else None
                    before = c.total_changes
                    c.execute("""INSERT OR IGNORE INTO financial_news
                      (fetched_at,published_at,source,category,title,url) VALUES(?,?,?,?,?,?)""",
                      (now_iso(), published_at, source, _news_category(title), title,
                       str(getattr(entry, "link", ""))[:1000]))
                    inserted += c.total_changes - before
        except Exception as exc:
            failures.append(f"{source}: {type(exc).__name__}")
    with store.connect() as c:
        cutoff = (datetime.now(TZ) - timedelta(days=90)).isoformat()
        c.execute("DELETE FROM financial_news WHERE fetched_at < ?", (cutoff,))
    state = "VERDE" if good == len(NEWS_FEEDS) else "AMARILLO" if good else "ROJO"
    _job(store, "NEWS_REFRESH", state,
         f"{good}/{len(NEWS_FEEDS)} feeds; {inserted} titulares nuevos; " + (", ".join(failures) or "sin fallas"),
         success=bool(good))
    return {"state": state, "rows": inserted, "failures": failures}


DECISION_REPORT_WHERE = """FROM paper_decisions
  WHERE julianday(decided_at)>=julianday(?) AND julianday(decided_at)<julianday(?)"""
DECISION_REPORT_SQL = "SELECT * " + DECISION_REPORT_WHERE


def _period_decisions(connection, start, end):
    # The report already owns the complete result as Python dicts. SQLite's
    # ORDER BY spilled a second copy into the observer's 32 MiB /tmp, with no
    # decided_at index. Sort references to those existing rows instead, using
    # the same text order and a deterministic id tie break. Do not change the
    # julianday interval filter: legacy timestamps may contain mixed offsets.
    rows = [dict(row) for row in connection.execute(DECISION_REPORT_SQL, (start, end))]
    rows.sort(key=lambda row: (row["decided_at"], row["id"]))
    return rows


def _period_data(store, start, end, *, summary_only=False):
    with store.connect() as c:
        c.execute("BEGIN")
        positions = [dict(r) for r in c.execute("""SELECT * FROM paper_positions
          WHERE (julianday(opened_at)>=julianday(?) AND julianday(opened_at)<julianday(?))
          OR (status='CLOSED' AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?))
          ORDER BY opened_at""", (start, end, start, end))]
        closed = [dict(r) for r in c.execute("""SELECT * FROM paper_positions WHERE status='CLOSED'
          AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?)""", (start, end))]
        cutoff = aware_datetime(end)-timedelta(microseconds=1)
        remaining, all_realized = spot_ledger.positions_at(c,cutoff)
        realizations = [r for r in all_realized if aware_datetime(start)<=aware_datetime(r['closed_at'])<aware_datetime(end)]
        selected_ids = {p['paper_id'] for p in positions} | {r['paper_id'] for r in realizations}
        by_id = {p['paper_id']:p for p in remaining}
        for p in c.execute("SELECT * FROM paper_positions WHERE status='CLOSED' AND julianday(closed_at)<julianday(?)",(end,)):
            by_id[p['paper_id']] = dict(p)
        positions = [by_id[k] for k in selected_ids if k in by_id]
        positions.sort(key=lambda p:aware_datetime(p['opened_at']))
        cauciones = []
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_cauciones'").fetchone():
            cauciones = [p for p in CaucionBook(store).positions(status='MATURED',connection=c)
                         if aware_datetime(start)<=aware_datetime(p['settled_at'])<aware_datetime(end)]
        if summary_only:
            # Telegram needs the exact decision cardinality, not a second full
            # copy/sort of feature and gate JSON after the durable daily report.
            # Count the identical interval under the same financial snapshot.
            # No reuse of a previous report: new settlements remain visible.
            detail = {"decision_count": int(c.execute("SELECT COUNT(*) " + DECISION_REPORT_WHERE,
                                                      (start, end)).fetchone()[0])}
        else:
            decisions = _period_decisions(c, start, end)
            news = [dict(r) for r in c.execute("""SELECT * FROM financial_news
              WHERE julianday(fetched_at)>=julianday(?) AND julianday(fetched_at)<julianday(?) ORDER BY COALESCE(published_at,fetched_at) DESC LIMIT 25""",
              (start, end))]
            try:
                gates = [dict(r) for r in c.execute("""SELECT * FROM trade_gate_evaluations
                  WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) ORDER BY evaluated_at""", (start, end))]
            except sqlite3.Error:
                gates = []
            detail = {"decisions": decisions, "news": news, "gates": gates}
    pnl_by_currency = {}
    unverified_by_currency = {}
    for p in realizations:
        currency = p.get("currency", "ARS")
        if p.get("net_pnl") is None:
            # FI positive settlement is not enabled by this report. A null
            # value is never silently converted to zero economic result.
            if p.get("close_reason") != "FI_NATIVE_MATURITY_REVIEWED":
                raise ValueError("PERIOD_CLOSED_PNL_UNVERIFIED")
            unverified_by_currency[currency] = unverified_by_currency.get(currency, 0) + 1
        else:
            pnl_by_currency[currency] = (pnl_by_currency.get(currency, Decimal(0))
                                         + Decimal(p["net_pnl"]))
    for p in cauciones:
        currency = p["currency"]
        pnl_by_currency[currency] = pnl_by_currency.get(currency, Decimal(0)) + Decimal(p["gross_interest"]) - Decimal(p["total_fees"])
    # Un informe histórico no convierte en resultado del día un cierre futuro.
    for p in positions:
        if p.get("closed_at") and datetime.fromisoformat(p["closed_at"].replace("Z", "+00:00")) >= datetime.fromisoformat(end.replace("Z", "+00:00")):
            p["status"] = "OPEN"
            for key in ("closed_at", "exit_price", "exit_cost", "gross_pnl", "net_pnl", "close_reason"):
                p[key] = None
    pnl = None if unverified_by_currency.get("ARS") else float(pnl_by_currency.get("ARS", 0))
    wins = (None if any(p.get("net_pnl") is None for p in closed)
            else sum(1 for p in closed if float(p["net_pnl"]) > 0))
    currencies = set(pnl_by_currency) | set(unverified_by_currency)
    return {"positions": positions, "closed": closed, "realizations": realizations, **detail,
            "pnl": pnl, "wins": wins,
            "pnl_by_currency": {key: (None if unverified_by_currency.get(key)
                                      else str(pnl_by_currency.get(key, Decimal(0))))
                                for key in sorted(currencies)},
            "unverified_closed_by_currency": dict(sorted(unverified_by_currency.items())),
            "cauciones_matured": cauciones,
            "win_rate": wins / len(closed) * 100 if closed and wins is not None else None}


def _lesson(position):
    pnl = float(position.get("net_pnl") or 0)
    reason = str(position.get("close_reason") or "posición abierta")
    if pnl > 0:
        return "Ganó porque el movimiento favorable superó costos y slippage; conservar las variables que justificaron la entrada."
    if pnl < 0:
        return (f"Perdió y cerró por {reason}; revisar spread, momentum, profundidad, duración y contexto IA antes de ampliar exposición.")
    return "Sin resultado neto concluyente; no usar esta muestra para relajar umbrales."


def _report_story(title, period, data, *, eod_source_status=PPI_EOD_SOURCE_PROVISIONAL):
    operations = []
    for p in data["positions"]:
        operations.append({
            "instrumento": p.get("symbol"), "estado": p.get("status"),
            "moneda_plaza": p.get("currency", "ARS"), "mercado": p.get("market", "BYMA"),
            "apertura": p.get("opened_at"), "cierre": p.get("closed_at"),
            "entrada": p.get("entry_price"), "salida": p.get("exit_price"),
            "pnl_neto": p.get("net_pnl"), "motivo_cierre": p.get("close_reason"),
            "cantidad_remanente": p.get("quantity") if p.get("status")=="OPEN" else "0",
            "pnl_parcial_realizado": p.get("realized_net_pnl"),
            "leccion": _lesson(p), "variables": json.loads(p.get("features_json") or "{}"),
        })
    return {
        "titulo": title, "periodo": period, "generado_en": now_iso(),
        "modo": "SIMULACIÓN PRODUCTIVA", "ordenes_reales": REPORT_REAL_ORDERS_UNVERIFIED,
        "fuente_historial_eod": eod_source_status,
        "resumen": {"operaciones": len(data["positions"]), "cerradas": len(data["closed"]),
                    "ganadoras": data["wins"], "win_rate_pct": data["win_rate"],
                    "pnl_neto_ars": (round(data["pnl"], 2) if data["pnl"] is not None else None),
                    "decisiones": len(data["decisions"]),
                    "pnl_por_moneda": data.get("pnl_by_currency", {}),
                    "pnl_no_verificado_por_moneda": data.get("unverified_closed_by_currency", {}),
                    "cauciones_vencidas": len(data.get("cauciones_matured", [])),
                    "bloqueos_finales": sum(1 for g in data["gates"] if g.get("final_result") == "BLOCKED")},
        "operaciones": operations, "secuencia_de_portones": data["gates"],
        "realizaciones_spot_del_periodo": data.get("realizations", []),
        "cauciones_vencidas": [{"contrato": p["instrument_id"], "moneda_plaza": p["currency"],
                                "capital": p["principal"], "interes_bruto": p["gross_interest"],
                                "costos": p["total_fees"], "acreditacion": p["settled_at"],
                                "interes_neto": str(Decimal(p["gross_interest"]) - Decimal(p["total_fees"])),
                                "autoridad_costos": p.get("fee_evidence_scope", "NO_VERIFICADO"),
                                "conocido_desde_utc": p.get("fee_known_at_utc"),
                                "costos_originales": p.get("original_total_fees", p["total_fees"])}
                               for p in data.get("cauciones_matured", [])],
        "decisiones": data["decisions"], "noticias_relevantes": data["news"],
        "nota": "Archivo preparado para discusión de lecciones aprendidas con una IA; no contiene secretos ni datos de cuenta.",
    }


def _report_pnl_label(value):
    if value is None:
        return "NO_VERIFICADO"
    try:
        amount = Decimal(str(value))
        if amount.is_finite():
            return f"{amount:,.2f}"
    except (ValueError, TypeError, ArithmeticError):
        pass
    return "NO_VERIFICADO"


def _pdf(story, path):
    import reportlab
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    styles = getSampleStyleSheet()
    # Fuentes incluidas con ReportLab: el PDF conserva su tipografía al exportar.
    font_dir = Path(reportlab.__file__).parent / "fonts"
    for name, filename in (("Porota", "Vera.ttf"), ("Porota-Bold", "VeraBd.ttf"),
                           ("Porota-Italic", "VeraIt.ttf"), ("Porota-BoldItalic", "VeraBI.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(font_dir / filename)))
    pdfmetrics.registerFontFamily("Porota", normal="Porota", bold="Porota-Bold",
                                 italic="Porota-Italic", boldItalic="Porota-BoldItalic")
    for style in styles.byName.values():
        style.fontName = "Porota-Bold" if style.name.startswith("Heading") else "Porota"
    doc = SimpleDocTemplate(str(path), pagesize=A4, rightMargin=14*mm, leftMargin=14*mm,
                            topMargin=14*mm, bottomMargin=14*mm,
                            title=story["titulo"], author="Porota Trading")
    eod_source_status = story.get("fuente_historial_eod", PPI_EOD_SOURCE_PROVISIONAL)
    eod_provider = "IOL REST" if eod_source_status == IOL_EOD_SOURCE_NOT_CERTIFIED else "PPI"
    blocks = [Paragraph(html.escape(story["titulo"]), styles["Title"]),
              Paragraph(f"{html.escape(story['periodo'])} · Modo SIMULACIÓN PRODUCTIVA · "
                        f"órdenes reales: {html.escape(str(story['ordenes_reales']))}", styles["Normal"]),
              Paragraph(f"Fuente histórica EOD {eod_provider}: " + html.escape(eod_source_status) +
                  " (sólo lote histórico; no certifica PnL ni órdenes reales)", styles["Normal"]),
              Spacer(1, 8)]
    summary = story["resumen"]
    table = Table([["Operaciones", "Cerradas", "Ganadoras", "Win rate", "PnL neto ARS"],
                   [summary["operaciones"], summary["cerradas"],
                    "s/d" if summary["ganadoras"] is None else summary["ganadoras"],
                    "s/d" if summary["win_rate_pct"] is None else f"{summary['win_rate_pct']:.1f}%",
                    ("NO_VERIFICADO" if summary["pnl_neto_ars"] is None
                     else f"$ {summary['pnl_neto_ars']:,.2f}")]], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#14213d")),
                               ("TEXTCOLOR", (0,0), (-1,0), colors.white),
                               ("GRID", (0,0), (-1,-1), .3, colors.grey),
                               ("VALIGN", (0,0), (-1,-1), "TOP"),
                               ("FONTNAME", (0,0), (-1,-1), "Porota"),
                               ("FONTSIZE", (0,0), (-1,-1), 8)]))
    blocks += [table, Spacer(1, 8), Paragraph("Resultados realizados por moneda/plaza (sin conversión ni suma entre monedas)", styles["Heading3"])]
    for currency, pnl in summary.get("pnl_por_moneda", {}).items():
        blocks.append(Paragraph(html.escape(f"{currency}: {_report_pnl_label(pnl)}"), styles["Normal"]))
    if story.get("cauciones_vencidas"):
        blocks.append(Paragraph("Cauciones colocadoras acreditadas", styles["Heading2"]))
        for item in story["cauciones_vencidas"]:
            blocks.append(Paragraph(html.escape(
                f"{item['contrato']} · {item['moneda_plaza']} · capital {item['capital']} · "
                f"interés bruto {item['interes_bruto']} · costos {item['costos']} · "
                f"interés neto {item['interes_neto']} · acreditación {item['acreditacion']}"), styles["BodyText"]))
    blocks += [Spacer(1, 12), Paragraph("Operaciones y lecciones", styles["Heading2"])]
    if not story["operaciones"]:
        blocks.append(Paragraph("No hubo operaciones de compraventa simuladas en este período.", styles["Normal"]))
    for op in story["operaciones"]:
        color = "#16833b" if float(op.get("pnl_neto") or 0) > 0 else "#c62828" if float(op.get("pnl_neto") or 0) < 0 else "#667085"
        blocks += [Paragraph(f"<font color='{color}'><b>{html.escape(str(op['instrumento']))} · {html.escape(str(op['estado']))} · PnL {html.escape(op.get('moneda_plaza', 'ARS'))} {float(op.get('pnl_neto') or 0):,.2f}</b></font>", styles["Heading3"]),
                   Paragraph(html.escape(op["leccion"]), styles["BodyText"]), Spacer(1, 5)]
    blocks += [PageBreak()]
    if story["noticias_relevantes"]:
        blocks.append(Paragraph("Noticias financieras, económicas y geopolíticas", styles["Heading2"]))
        for item in story["noticias_relevantes"][:20]:
            blocks.append(Paragraph(f"<b>{html.escape(item['category'])} · {html.escape(item['source'])}</b>: {html.escape(item['title'])}", styles["BodyText"]))
            blocks.append(Spacer(1, 3))
    else:
        blocks.append(Paragraph("Noticias excluidas del aprendizaje por configuración HF5.", styles["BodyText"]))
    blocks += [Spacer(1, 10), Paragraph("Trazabilidad de portones", styles["Heading2"])]
    for gate in story["secuencia_de_portones"][-30:]:
        blocks.append(Paragraph(html.escape(
            f"{gate.get('symbol')}: técnico={gate.get('technical_gate')}; "
            f"patrimonial={gate.get('patrimonial_gate')}; final={gate.get('final_result')}. {gate.get('reason')}"), styles["BodyText"]))
    doc.build(blocks)


def generate_report(store, period_type, period_key, start, end, *, compress_ai_json=False):
    """Generate a report; the scheduled close can store its JSON compressed."""
    if str(period_type).strip().upper() == "IA_SEMANAL":
        raise ValueError("REPORT_TYPE_RETIRED")
    init_schema(store)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    safe_key = re.sub(r"[^0-9A-Za-z_-]", "-", period_key)
    pdf_path = REPORT_DIR / f"informe_{period_type.lower()}_{safe_key}.pdf"
    legacy_json = REPORT_DIR / f"lecciones_ia_{period_type.lower()}_{safe_key}.json"
    ai_path = legacy_json
    if compress_ai_json and not legacy_json.is_file():
        ai_path = legacy_json.with_suffix(".json.gz")
    data = _period_data(store, start, end)
    if os.getenv("PAPER_NEWS_INGEST_ENABLED", "false").lower() not in {"1", "true", "yes"}:
        # Conservar evidencia ya persistida, pero no mezclarla con nuevas
        # muestras de trading ni con el paquete de aprendizaje.
        data["news"] = []
    eod_source = _report_eod_source_status(store, period_type, period_key, start, end,
                                            datetime.now(TZ))
    story = _report_story(f"Informe {period_type.lower()} — Porota Trading", f"{start} a {end}",
                          data, eod_source_status=eod_source)
    try:
        _pdf(story, pdf_path)
        write_report_json(ai_path, story)
        os.chmod(pdf_path, 0o640)
        with store.connect() as c:
            c.execute("""INSERT OR REPLACE INTO report_registry
              (period_type,period_key,created_at,pdf_path,ai_path,state,detail)
              VALUES(?,?,?,?,?,?,?)""",
              (period_type, period_key, now_iso(), str(pdf_path), str(ai_path), "AMARILLO",
               f"{len(data['positions'])} operaciones; {len(data['news'])} noticias; "
               f"EOD_HISTORY_SOURCE={eod_source}; "
               "CONTENIDO_NO_VERIFICADO: ordenes_reales sin atestacion runtime"))
        return str(pdf_path), str(ai_path)
    except Exception as exc:
        with store.connect() as c:
            c.execute("""INSERT OR REPLACE INTO report_registry
              (period_type,period_key,created_at,pdf_path,ai_path,state,detail)
              VALUES(?,?,?,?,?,?,?)""",
              (period_type, period_key, now_iso(), None, None, "ROJO", f"{type(exc).__name__}: {exc}"))
        return None, None


REPORT_DAY_PROJECTIONS = (
    "SELECT date(opened_at,'-3 hours') FROM paper_positions",
    "SELECT date(closed_at,'-3 hours') FROM paper_positions WHERE status='CLOSED'",
    "SELECT date(filled_at,'-3 hours') FROM paper_fills WHERE side='SELL_SIMULATED'",
    "SELECT date(settled_at,'-3 hours') FROM paper_cauciones WHERE status='MATURED'",
    "SELECT date(decided_at,'-3 hours') FROM paper_decisions",
)


def _observed_report_days(connection):
    """Find exactly the historical report dates without an SQLite temp B-tree.

    SQLite's UNION DISTINCT + ORDER BY over every historical fill/decision
    can exhaust the scanner's 32 MiB /tmp even while the persistent DB is
    healthy. Project the same SQLite date expression one table at a time,
    stream rows, and deduplicate only the small set of ISO dates in Python.
    The caller owns a read transaction to preserve a consistent snapshot.
    """
    days = set()
    for query in REPORT_DAY_PROJECTIONS:
        for row in connection.execute(query):
            if row[0]:
                days.add(row[0])
    return sorted(days)


class ReportArtifactIncomplete(RuntimeError):
    """A required EOD report has no verified local output artifact."""


def _report_files_present(pdf_path, ai_path):
    """Check nonempty local files only; this is NOT a digest/content attestation."""
    try:
        return bool(pdf_path and ai_path) and all(path.is_file() and path.stat().st_size > 0
                                               for path in (Path(pdf_path), report_json_path(ai_path)))
    except OSError:
        return False  # Missing or unreadable evidence must fail closed, without crashing POSTCLOSE.


def ensure_reports(store, include_today=False):
    """Generate all EOD reports; never stamp success for missing artifacts.

    Existing observed-day reports remain immutable: check file presence, never
    rewrite, delete, or silently skip a missing historical artifact. A failure
    leaves the prior successful run timestamp intact and records REPORTS=ROJO.
    """
    init_schema(store)

    def checked_report(period_type, period_key, start, end):
        pdf, ai = generate_report(store, period_type, period_key, start, end,
                                  compress_ai_json=True)
        if not _report_files_present(pdf, ai):
            raise ReportArtifactIncomplete(f"{period_type}:{period_key}")
        return pdf, ai

    try:
        today = datetime.now(TZ).date()
        target = today if include_today else today - timedelta(days=1)
        start = datetime.combine(target, datetime.min.time(), TZ).isoformat()
        end = datetime.combine(target + timedelta(days=1), datetime.min.time(), TZ).isoformat()
        checked_report("DIARIO", target.isoformat(), start, end)
        # Backfill de fechas observadas sin UNION DISTINCT ni reescritura de
        # evidencia histórica. Cada archivo previamente registrado debe existir.
        with store.connect() as c:
            c.execute("BEGIN")
            observed = _observed_report_days(c)
            existing = {r[0]: (r[1], r[2]) for r in c.execute(
                "SELECT period_key,pdf_path,ai_path FROM report_registry WHERE period_type='DIARIO'")}
        for day_text in observed:
            if day_text in existing:
                if not _report_files_present(*existing[day_text]):
                    raise ReportArtifactIncomplete(f"DIARIO_HISTORICO:{day_text}")
                continue
            try:
                day = date.fromisoformat(day_text)
            except ValueError:
                continue
            day_start = datetime.combine(day, datetime.min.time(), TZ).isoformat()
            day_end = datetime.combine(day + timedelta(days=1), datetime.min.time(), TZ).isoformat()
            checked_report("DIARIO", day_text, day_start, day_end)
        if target.weekday() == 6:
            week_start = target - timedelta(days=6)
            checked_report("SEMANAL", f"{week_start}_{target}",
                           datetime.combine(week_start, datetime.min.time(), TZ).isoformat(), end)
        if today.day <= 3:
            last_day = today.replace(day=1) - timedelta(days=1)
            first_day = last_day.replace(day=1)
            month_key = first_day.strftime("%Y-%m")
            month_start = datetime.combine(first_day, datetime.min.time(), TZ).isoformat()
            month_end = datetime.combine(last_day + timedelta(days=1), datetime.min.time(), TZ).isoformat()
            checked_report("MENSUAL", month_key, month_start, month_end)
            # Existing monthly retention policy applies only after the monthly
            # artifacts exist; no retention work occurs on a failed run.
            with store.connect() as c:
                weekly = c.execute("""SELECT pdf_path,ai_path FROM report_registry
                  WHERE period_type='SEMANAL' AND period_key LIKE ?""", (month_key + "%",)).fetchall()
                for pdf, ai in weekly:
                    for value in (Path(pdf) if pdf else None, report_json_path(ai) if ai else None):
                        if value and value.resolve().is_relative_to(REPORT_DIR.resolve()):
                            value.unlink(missing_ok=True)
                c.execute("DELETE FROM report_registry WHERE period_type='SEMANAL' AND period_key LIKE ?",
                          (month_key + "%",))
    except ReportArtifactIncomplete as exc:
        _job(store, "REPORTS", "ROJO", f"REPORT_ARTIFACT_INCOMPLETE: {exc}", success=False)
        return
    except Exception as exc:
        _job(store, "REPORTS", "ROJO", f"REPORT_GENERATION_ERROR: {type(exc).__name__}",
             success=False)
        raise  # Preserve fail-closed error propagation for invalid PAPER ledgers.
    _job(store, "REPORTS", "AMARILLO",
         "Informes generados; CONTENIDO_NO_VERIFICADO: ordenes_reales sin atestacion runtime",
         success=True)


def send_closing_summary(store):
    """Un resumen por fecha en outbox; generar no equivale a entregar."""
    from bn_telegram_bus import enqueue
    init_schema(store)
    today = datetime.now(TZ).date()
    key = "TELEGRAM_CLOSE_" + today.isoformat()
    with store.connect() as c:
        existing = c.execute('SELECT state FROM paper_notification_outbox WHERE event_key=?',(key,)).fetchone()
        if existing:
            return 'ENTREGADO' if existing[0]=='SENT' else existing[0]
        legacy = c.execute('SELECT state,last_success_at FROM operational_jobs WHERE job_key=?',(key,)).fetchone()
        if legacy and legacy['state']=='VERDE' and legacy['last_success_at']:
            return 'YA_ENVIADO'
    start = datetime.combine(today, datetime.min.time(), TZ).isoformat()
    end = datetime.combine(today + timedelta(days=1), datetime.min.time(), TZ).isoformat()
    data = _period_data(store, start, end, summary_only=True)
    win = "s/d" if data["win_rate"] is None else f"{data['win_rate']:.1f}%"
    pnl_text = ("NO_VERIFICADO" if data["pnl"] is None
                else f"$ {data['pnl']:,.2f}")
    if iol_primary_enabled():
        eod_line = "Histórico EOD IOL REST: consolidación local de velas muestreadas después del cierre."
    else:
        eod_source = (PPI_EOD_SOURCE_VERIFIED if _postclose_history_source_ready(
            store, datetime.now(TZ)) else PPI_EOD_SOURCE_PROVISIONAL)
        eod_line = f"Fuente histórica EOD PPI: {eod_source}"
    text = ("📊 POROTA — CIERRE SIMULACIÓN PRODUCTIVA\n"
            f"Fecha: {today.isoformat()}\nOperaciones cerradas: {len(data['closed'])}\n"
            f"Win rate: {win}\nPnL paper neto ARS: {pnl_text}\n"
            f"Por moneda/plaza: {json.dumps(data.get('pnl_by_currency', {}), ensure_ascii=False)}\n"
            f"Cauciones vencidas: {len(data.get('cauciones_matured', []))}\n"
            f"Decisiones evaluadas: {data['decision_count']}\n"
            f"{eod_line}\n"
            f"Órdenes reales: {REPORT_REAL_ORDERS_UNVERIFIED}\n"
            "Dashboard: disponible 24x7. Informe diario: menú Reportes.")
    at = now_iso()
    with store.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if enqueue(c,key,'CLOSING_SUMMARY',text,at):
            c.execute('''INSERT INTO operational_jobs VALUES(?,?,NULL,'EN_COLA',?)
              ON CONFLICT(job_key) DO UPDATE SET last_run_at=excluded.last_run_at,
                state=excluded.state,detail=excluded.detail''',
                (key,at,'Resumen persistido; pendiente de ACK de Telegram'))
    return 'EN_COLA'


def postclose_maintenance_start(phase, at):
    """Dispatch only in the evening CLOSED window, never before the next wheel.

    The observed phase must be CLOSED and the audited daily source
    publication floor must pass (including the extended T+1 source
    collection window). This is unrelated to PAPER admission itself: only
    ancillary dispatch waits. It does not cancel an in-flight request or
    backup, and unknown calendar/source evidence does not authorize a start.
    """
    if phase != "CLOSED":
        return False
    try:
        from ak_byma_calendar import ANIOS_AUDITADOS
        from co_market_sessions_hf6 import byma_eod_publication_floor
        if at.tzinfo is None or at.utcoffset() is None:
            return False
        local = at.astimezone(TZ)
        if local.date().year not in ANIOS_AUDITADOS:
            return False
        return (local.time() >= BYMA_PAPER_SPOT_CLOSE
                and local >= byma_eod_publication_floor(local))
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        return False


def service_tick(store, phase, force=False, schema_ready=False):
    """Trabajos no críticos; cada familia conserva su propio TTL."""
    if not schema_ready:
        init_schema(store)
    postclose = postclose_maintenance_start(phase, datetime.now(TZ))
    if force or _job_due(store, "SRE_SNAPSHOT", 300):
        collect_sre(store, postclose, True)
    # These synchronous maintenance jobs have no PAPER admission/EXIT
    # consumer. An expired TTL is only eligibility, not authority to reserve
    # the scanner during PREOPEN/OPEN. Do not stamp an attempt until actually
    # run; CLOSED will pick up overdue work. A force request must also respect
    # that phase and the operator's backup suspension.
    if postclose:
        if not backups_suspended():
            if force or _job_due(store, "DAILY_BACKUP", 20 * 3600):
                create_backup(store, force=force)
            if force or _job_due(store, "HISTORY_BACKUP", 20 * 3600):
                create_history_backup(store, force=force)
        if force or _job_due(store, "FINANCIAL_REFRESH", 12 * 3600):
            refresh_financial(store)
    news_enabled = os.getenv("PAPER_NEWS_INGEST_ENABLED", "false").lower() in {"1", "true", "yes"}
    if news_enabled and (force or _job_due(store, "NEWS_REFRESH", 45 * 60)):
        refresh_news(store)
    elif not news_enabled and (force or _job_due(store, "NEWS_REFRESH", 12 * 3600)):
        _job(store, "NEWS_REFRESH", "NO_APLICA",
             "Ingesta deshabilitada por HF5; evidencia histórica preservada", success=False)
    now = datetime.now(TZ)
    hour = now.hour
    # Routine close summaries only belong to an actual BYMA business day.
    # Critical infrastructure alerts use their own paths and are never suppressed here.
    try:
        import ak_byma_calendar as byma_calendar
        business_day = bool(byma_calendar.es_dia_habil_operativo(now.date()))
    except Exception:
        business_day = False  # fail closed for routine weekend/holiday messaging
    if phase == "CLOSED" and business_day and hour >= int(os.getenv("MARKET_CLOSE_HOUR", "17")):
        # These jobs are ancillary to PAPER admission. SQLITE_FULL caused by a
        # report query must not restart the scanner on every tick. Persist a
        # separate RED receipt and throttle the retry across process restarts;
        # a truly full main DB cannot persist it and still fails closed.
        if force or _reports_due(store):
            try:
                ensure_reports(store, include_today=True)
            except ValueError as exc:
                if not str(exc).startswith("CAUCION_LEDGER_INVALID:"):
                    raise
                # Old or ambiguous caucion fee evidence cannot be normalized
                # into a plausible PnL. Mark the entire report unavailable;
                # do not modify the ledger, deliver a closing summary or
                # terminate/restart the scanner for an ancillary PDF job.
                _job(store, "REPORTS", "ROJO", "POSTCLOSE_CAUCION_LEDGER_INVALID",
                     success=False)
                return
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
                    raise
                _job(store, "REPORTS", "ROJO", "POSTCLOSE_SQLITE_FULL", success=False)
                return
        elif not force:
            with store.connect() as c:
                state = c.execute("SELECT state,detail FROM operational_jobs WHERE job_key='REPORTS'").fetchone()
            if state and state[0] == "ROJO" and state[1] in {
                    "POSTCLOSE_SQLITE_FULL", "POSTCLOSE_CAUCION_LEDGER_INVALID"}:
                return
        if not force and not _postclose_daily_due(store, "CLOSING_SUMMARY_RETRY"):
            return
        try:
            send_closing_summary(store)
        except ValueError as exc:
            if not str(exc).startswith("CAUCION_LEDGER_INVALID:"):
                raise
            _job(store, "REPORTS", "ROJO", "POSTCLOSE_CAUCION_LEDGER_INVALID",
                 success=False)
            return
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL:
                raise
            _job(store, "CLOSING_SUMMARY_RETRY", "ROJO", "POSTCLOSE_SQLITE_FULL", success=False)
            return
        # Delivery is owned by the outbox worker/ACK. This receipt only says
        # the summarizer returned without a SQLite error, not that it was sent.
        _job(store, "CLOSING_SUMMARY_RETRY", "VERDE", "SUMMARY_CHECK_COMPLETED", success=True)

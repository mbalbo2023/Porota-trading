"""Motor paper independiente para observar PPI Produccion sin operar cuentas.

Usa exclusivamente Decimal y una base SQLite separada. Cada operacion queda
marcada PRODUCTION_PAPER/SIMULATED y los identificadores comienzan con PAPER-.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_DOWN
from pathlib import Path
from time import monotonic_ns
from typing import Optional
from zoneinfo import ZoneInfo

from _version import VERSION
from bs_instrument_contracts import (CASH_CURRENCIES, InstrumentContract, SPOT_FAMILIES,
                                     aware_datetime, cash_currency, decimal_value, family_name,
                                     utc_microseconds)
from bt_caucion_paper import (CaucionBook, init_schema as init_financial_schema,
                              sale_balances, record_sale)
import cc_spot_liquidity as spot_liquidity
import cd_spot_ledger as spot_ledger
from rc6_operator_family_hold import paper_entry_hold_reason
from rc6_performance.lineage import trace_spot_signal, mark as mark_lineage, native_clock
from rc6_performance.writer_timing import WriterTiming

# PAPER/SHADOW scope covers every known family. Specialized families
# still fail closed in decide/_open unless their own contract and simulator
# requirements are satisfied. This flag never authorizes real money.
OPERATIONAL_FAMILIES = frozenset(
    part.strip().upper() for part in os.getenv(
        "POROTA_OPERATIONAL_FAMILIES",
        "ACCIONES,CEDEARS,ETFS,BONOS,LETRAS,OBLIGACIONES,OPCIONES,FUTUROS,CAUCIONES,FCI",
    ).split(",") if part.strip()
)
# Families whose long positions can use the durable price/quantity PAPER ledger.
# Options are admitted only with an explicit InstrumentContract and are sized
# against full premium loss. Futures/FCI/cauciones retain specialized lifecycles.
PAPER_POSITION_FAMILIES = frozenset(set(SPOT_FAMILIES) | {"OPCIONES"})
# FUTUROS may reuse only the normalized price signal. Execution remains on its
# dedicated margin/variation lifecycle and never enters paper_positions.
PAPER_SIGNAL_FAMILIES = frozenset(set(PAPER_POSITION_FAMILIES) | {"FUTUROS"})

def _family_operable(family: str) -> bool:
    return str(family or "").upper() in OPERATIONAL_FAMILIES


SOURCE = "PRODUCTION_PAPER"
VISOR_SPACING_POLICY = "A3_VISOR_MINIMUM_EVENT_SPACING_V1"
VISOR_HISTORY_POLICY = "A3_VISOR_BOUNDED_TRADE_WINDOW_V1"
VISOR_SNAPSHOT_LIMIT = 1024
# The same bounded native event count already used by the A3 fallback.
# This is a local read bound, not a change to the temporal/trading thresholds.
NATIVE_SIGNAL_FALLBACK_TRADE_LIMIT = 512
VISOR_TRADE_LIMIT = NATIVE_SIGNAL_FALLBACK_TRADE_LIMIT
IOL_SPOT_HISTORY_SPACING_POLICY = "IOL_BOUNDED_HISTORY_MINIMUM_EVENT_SPACING_V1"
# Optional diagnostic/eligibility recovery must never wait behind a writer.
# Reuse the 200ms bounded local-read scale; no strategy clock changes.
IOL_SPOT_HISTORY_READ_BUDGET_SECONDS = 0.2
FCI_PAPER_TICK_DETAIL_LIMIT = 32768
STRATEGY_VERSION = f"paper-momentum-v{VERSION}"
# Snapshot contemporáneo de evidencia por decisión. No es un replay, no consulta
# fuentes externas y no tiene autoridad para modificar la acción PAPER.
DECISION_EVIDENCE_SCHEMA = "rc6.decision-inputs.v1"
# Estas acciones se completan más tarde en record_gates. Cualquier otra decisión
# queda capturada al instante en record_decision, sin permitir doble evidencia.
EVIDENCE_GATE_ACTIONS = frozenset({"BUY", "OPEN", "OPEN_SIMULATED", "ENTER"})
EVIDENCE_SECRET_MARKERS = (
    "secret", "password", "token", "api_key", "apikey", "authorization", "cookie",
)
ZERO = Decimal("0")
TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _specialized_failure_detail(error, stage, checked_at):
    """Only enumerated diagnostics. No exception text or additional clock read."""
    codes = {
        "FI_MODEL_CHANGED_BEFORE_ADMISSION", "FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION",
        "FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION", "FI_MODEL_PROPOSAL_BROKER_UNVERIFIED",
        "FI_MODEL_PROPOSAL_POLICY_UNVERIFIED", "FI_MODEL_PAPER_COST_UNVERIFIED",
        "FI_IOL_ENTRY_BOOK_OR_TRADE_STALE", "FI_IOL_ENTRY_TRADE_GENERATION_UNVERIFIED",
        "FI_IOL_ENTRY_TRADE_PROOF_MISMATCH", "FI_IOL_ENTRY_WRONG_MARKET_SESSION",
        "FI_IOL_GATEWAY_BOOK_STALE", "FI_IOL_GATEWAY_BOOK_CROSSED",
        "FI_IOL_GATEWAY_BOOK_DEPTH_OR_CLOCK_UNVERIFIED", "FI_IOL_NATIVE_NOMINAL_UNITS_INVALID",
        "FI_IOL_QUOTE_BOOK_MISMATCH", "FI_IOL_HELD_NOMINAL_CONTRACT_MISMATCH",
        "FI_IOL_MARKET_POLICY_UNVERIFIED", "FI_IOL_MARKET_POLICY_EXACT_IDENTITY_UNVERIFIED",
    }
    reason = "UNCLASSIFIED"
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", None)
        reason = "SQLITE_ERROR"
        if type(code) is int:
            reason = {sqlite3.SQLITE_BUSY: "SQLITE_BUSY", sqlite3.SQLITE_LOCKED: "SQLITE_LOCKED",
                      sqlite3.SQLITE_FULL: "SQLITE_FULL", sqlite3.SQLITE_IOERR: "SQLITE_IOERR",
                      sqlite3.SQLITE_CORRUPT: "SQLITE_CORRUPT"}.get(code & 255, reason)
    elif isinstance(error, json.JSONDecodeError):
        reason = "INVALID_JSON"
    elif type(error) is ValueError and len(error.args) == 1 and type(error.args[0]) is str and error.args[0] in codes:
        reason = error.args[0]
    elif isinstance(error, (OSError, TypeError, KeyError)):
        reason = "IO_ERROR" if isinstance(error, OSError) else "TYPE_ERROR" if isinstance(error, TypeError) else "MISSING_FIELD"
    at = None
    if isinstance(checked_at, (str, datetime)):
        try:
            at = aware_datetime(checked_at).isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
    return {"stage": stage, "reason": reason, "checked_at": at, "entry_authority": False}


class NativeSignalPrices(list):
    """Unchanged factual price vector with its contemporaneous source evidence."""
    def __init__(self, values, observations, *, vector_selection=None):
        super().__init__(values)
        self.observations = observations
        self.vector_selection = vector_selection


def _iol_spot_signal(q):
    return q.asset_class != "FUTUROS" and (
        q.metadata_source == "IOL_REST"
        or os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST"
    )


def _inline_entry_shadow_enabled(q):
    """Legacy/offline evaluation only; the native IOL PAPER path never learns."""
    return not _iol_spot_signal(q)


def _withheld_exit_shadow(q, at):
    """Only a receipt of an unavailable learning result, never a signal.

    The factual quote and EXIT gate proof are frozen in the existing native
    decision snapshot. The counterfactual signal vector, specialized model
    inputs and sector census at the veto were never frozen. Re-reading mutable
    inputs after the veto cannot certify the same hypothetical decision.
    """
    missing = ["CAUSAL_SIGNAL_VECTOR_AT_VETO", "SPECIALIZED_MODEL_INPUTS_AT_VETO"]
    if q.asset_class != "FUTUROS":
        missing.extend(["SECTOR_CENSUS_AT_VETO", "RECOVERY_CORRELATION_INPUTS_AT_VETO"])
    reason = "EXIT_WITHHELD_EXACT_CAUSAL_INPUTS_NOT_CAPTURED"
    if q.metadata_source == "IOL_REST" and not q.iol_trade_evidence:
        reason = "IOL_LAST_TRADE_EVIDENCE_MISSING"
    return {"mode": "SHADOW", "entry_authority": False, "decision_effect": "NONE",
            "state": "NO_VERIFICADO",
            "evaluated_at": at.isoformat() if isinstance(at, datetime) else at, "reason": reason,
            "evaluation_policy": "CLOSED_LEARNING_ONLY", "replay_state": "EXACT_REPLAY_UNAVAILABLE",
            "factual_inputs": ["quote_used", "inputs_used.exit_admission"],
            "missing_inputs": missing}


def D(value, default="0") -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class Quote:
    symbol: str
    asset_class: str
    settlement: str
    last: Decimal
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    observed_at: str
    contract: Optional[InstrumentContract] = None
    currency: Optional[str] = None
    market: Optional[str] = None
    metadata_source: Optional[str] = None
    opening_block_reason: str = ""
    book_at: Optional[str] = None
    trade_at: Optional[str] = None
    last_kind: str = "UNKNOWN"
    # Optional diagnostic SHA from a freshly CAPTURED native PPI Book1 event.
    # Not a PPI signature or an admission authority.
    ppi_book1_event_sha256: Optional[str] = None
    ppi_native_rest_book: Optional[dict] = None
    iol_trade_evidence: Optional[dict] = None
    iol_native_rest_book: Optional[dict] = None
    a3_book_evidence: Optional[dict] = None

    def time_error(self, as_of, *, require_trade=False, max_age_seconds=120,
                   max_trade_age_seconds=None):
        """Validate native clocks or a separately qualified sequenced snapshot.

        Un libro fresco sirve para salir aunque el último negocio sea antiguo.
        Para una entrada por señal, también se exige último negocio fresco.
        """
        try:
            at = utc_microseconds(as_of)
            received = utc_microseconds(self.observed_at)
            if not 0 <= at - received <= D(max_age_seconds) * 1_000_000:
                return "RECEIPT_STALE_OR_FUTURE"
            if self.metadata_source == "A3_VISOR_SEQUENCED":
                from porota_mode_manager import PAPER_DEFAULTS
                from rc6_futures_visor import book_clock_error

                error = book_clock_error(
                    vars(self), as_of, book_seconds=max_age_seconds,
                    trade_seconds=(max_trade_age_seconds if max_trade_age_seconds is not None
                                   else int(PAPER_DEFAULTS["PAPER_TRADE_MAX_AGE_SECONDS"])),
                )
                if error:
                    return error
            fields = [(self.book_at, "BOOK", max_age_seconds)]
            if require_trade:
                if self.last_kind != "TRADE":
                    return "LAST_IS_NOT_A_TRADE"
                fields.append((self.trade_at, "TRADE",
                               max_age_seconds if max_trade_age_seconds is None
                               else max_trade_age_seconds))
            for value, label, allowed_age in fields:
                if not value:
                    return label + "_TIME_MISSING"
                source_at = utc_microseconds(value)
                if source_at > received or source_at > at:
                    return label + "_TIME_FUTURE"
                if at - source_at > D(allowed_age) * 1_000_000:
                    return label + "_STALE"
        except (ValueError, TypeError):
            return "INVALID_OR_NAIVE_TIMESTAMP"
        return ""

    def monetary_identity(self):
        currency = cash_currency(self.currency)
        market = str(self.market or "").strip().upper()
        if not market or market == "UNKNOWN":
            raise ValueError("Falta mercado confirmado de la cotización")
        if self.contract and (self.contract.currency != currency or self.contract.market != market):
            raise ValueError("Moneda/mercado de la cotización contradice el contrato")
        return currency, market


def _evidence_safe(value, *, field_name=""):
    """Normaliza evidencia para hash y persiste sin secretos ni objetos mutables."""
    name = str(field_name or "").lower()
    if any(marker in name for marker in EVIDENCE_SECRET_MARKERS):
        return "[REDACTED]"
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {
            str(key): _evidence_safe(item, field_name=str(key))
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_evidence_safe(item) for item in value]
    if isinstance(value, set):
        return sorted(_evidence_safe(item) for item in value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _decision_evidence_payload(q: Quote, decision_key: str, technical: str,
                               ai: str, patrimonial: str, final: str,
                               reason: str, paper_id, detail: dict, *, action=None,
                               score=None, include_iol=True) -> dict:
    """Capture only the data already in-memory at the gate write point.

    The collector remains the sole owner of market ingestion.  This payload is
    deliberately local and contemporaneous: missing fields remain missing.
    """
    contract = asdict(q.contract) if q.contract is not None else None
    # IOL is read only from its existing atomic cache.  This never invokes
    # the collector, changes gates or changes the factual PAPER action.
    # Native sequenced A3 futures have a distinct market and contract key;
    # a symbol-only IOL spot cache is not a comparable observation. Preserve
    # their exact A3 receipt below, without materializing that unrelated cache.
    native_a3 = (include_iol and q.asset_class == "FUTUROS" and q.market == "A3"
                 and q.metadata_source == "A3_VISOR_SEQUENCED")
    if include_iol and not native_a3:
        try:
            from iol_shadow_decision_input_rc6 import read_for_decision
            iol_input = read_for_decision(q.symbol)
            if not isinstance(iol_input, dict):
                raise TypeError("IOL_DECISION_INPUT_INVALID")
        except Exception as exc:
            iol_input = {
                "source": "IOL_MCP",
                "mode": "SHADOW_DUAL_EVALUATION",
                "decision_effect": "NO_FACTUAL_BINDING",
                "symbol": q.symbol,
                "state": "UNAVAILABLE",
                "quality": "UNKNOWN",
                "freshness": "UNKNOWN",
                "reason": "DECISION_INPUT_UNAVAILABLE:" + type(exc).__name__,
                "coverage": {},
            }
    else:
        iol_input = {
            "source": "IOL_MCP",
            "mode": "SHADOW_DUAL_EVALUATION",
            "decision_effect": "NO_FACTUAL_BINDING",
            "symbol": q.symbol,
            "state": "NOT_CAPTURED",
            "quality": "UNKNOWN",
            "freshness": "UNKNOWN",
            "reason": ("A3_NATIVE_FUTURES_IOL_CACHE_NOT_APPLICABLE" if native_a3 else
                       "NON_CANDIDATE_DECISION_NO_IOL_CACHE_READ"),
            "coverage": {},
        }
    inputs_used = dict(detail) if isinstance(detail, dict) else {"detail": detail}
    inputs_used["iol"] = iol_input
    lineage = inputs_used.get("performance_lineage") or {}
    return _evidence_safe({
        "schema": DECISION_EVIDENCE_SCHEMA,
        "capture_phase": "NATIVE_DECISION",
        "decision_key": decision_key,
        "captured_at": q.observed_at,
        "signal_at": lineage.get("signal_at"),
        "decision_at": lineage.get("decision_at"),
        "intent_at": lineage.get("intent_at"),
        "entry_fill_committed_at": lineage.get("entry_fill_committed_at"),
        "decision": {
            "symbol": q.symbol,
            "action": action,
            "score": str(score) if score is not None else None,
            "technical_gate": technical,
            "ai_gate": ai,
            "patrimonial_gate": patrimonial,
            "final_result": final,
            "reason": str(reason),
            "reason_code": inputs_used.get("reason_code"),
            "paper_id": paper_id,
        },
        "quote_used": {
            "symbol": q.symbol,
            "asset_class": q.asset_class,
            "settlement": q.settlement,
            "currency": q.currency,
            "market": q.market,
            "last": q.last,
            "bid": q.bid,
            "ask": q.ask,
            "bid_size": q.bid_size,
            "ask_size": q.ask_size,
            "observed_at": q.observed_at,
            "book_at": q.book_at,
            "trade_at": q.trade_at,
            "last_kind": q.last_kind,
            "metadata_source": q.metadata_source,
            "financial_contract": contract,
            **({"a3_book_evidence": q.a3_book_evidence} if q.a3_book_evidence is not None else {}),
            **({"iol_trade_evidence": q.iol_trade_evidence} if q.iol_trade_evidence is not None else {}),
        },
        "runtime": {
            "source": SOURCE,
            "strategy_version": STRATEGY_VERSION,
            "execution_mode": "PRODUCTION_PAPER_SIMULATED",
            "real_money_authorized": False,
            **lineage,
        },
        "inputs_used": inputs_used,
    })

def _insert_evidence_snapshot(connection, evidence: dict) -> str:
    """Insert once in the caller's existing transaction; never overwrite evidence."""
    from rc6_shadow_profiles import defer_at_decision
    defer_at_decision(evidence)
    evidence_json = json.dumps(
        evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    evidence_hash = hashlib.sha256(evidence_json.encode("utf-8")).hexdigest()
    written = connection.execute("""INSERT OR IGNORE INTO decision_evidence_snapshots
      (decision_key,captured_at,schema_version,payload_sha256,payload_json)
      VALUES(?,?,?,?,?)""",
      (evidence["decision_key"], evidence["captured_at"], DECISION_EVIDENCE_SCHEMA,
       evidence_hash, evidence_json))
    if written.rowcount == 1 and evidence.get("decision", {}).get("reason") == "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY":
        from rc6_debt_capacity_facts import locate
        locate(connection, evidence, evidence_hash)
    return evidence_hash


def _atomic_admission_snapshot(q, features, paper_id, at, recorded_at, score, *, financial_commit=None):
    native_key = features.get("native_decision_key")
    key = ("PAPER_ADMISSION:" + native_key if native_key else
           ("PAPER_FUTURE_FILL:" if financial_commit is not None else "PAPER_FILL:") + paper_id)
    evidence = _decision_evidence_payload(
        q, key, "APPROVE", "NOT_USED", "APPROVE", "OPENED_SIMULATED",
        "ATOMIC_PAPER_ADMISSION", paper_id, features, action="BUY", score=score, include_iol=False)
    evidence.update(capture_phase="ATOMIC_PAPER_ADMISSION", native_decision_key=native_key,
                    captured_at=recorded_at, admission_at=at, entry_fill_recorded_at=recorded_at,
                    entry_fill_committed_at=None)
    evidence["runtime"]["entry_fill_committed_at"] = None
    if not features.get("entry_signal_inputs"):
        evidence["inputs_used"]["signal_contract_status"] = "DIRECT_CANDIDATE_SIGNAL_VECTOR_UNAVAILABLE"
    if financial_commit is not None:
        evidence["inputs_used"]["financial_commit"] = dict(financial_commit)
    from rc6_performance.common import decision_snapshot_phase
    decision_snapshot_phase(evidence)
    return evidence


def _commit_future_quote_proof(connection, *, q, lifecycle_id, event_id, phase, at):
    """Record the exact executable PAPER quote inside the cash transaction."""
    from rc6_paper_family_lifecycle import FUTURE_QUOTE_PROOF_SCHEMA, FUTURE_VISOR_PROOF_SCHEMA
    schema = FUTURE_VISOR_PROOF_SCHEMA if q.a3_book_evidence is not None else FUTURE_QUOTE_PROOF_SCHEMA
    payload = _evidence_safe({
        "schema": schema,
        "phase": phase,
        "event_id": str(event_id), "lifecycle_id": str(lifecycle_id),
        "recorded_at": at,
        "execution": "PRODUCTION_PAPER_SIMULATED", "real_routes_used": [],
        "quote": {
            "symbol": q.symbol, "asset_class": q.asset_class,
            "market": q.market, "currency": q.currency,
            "settlement": q.settlement, "bid": q.bid, "ask": q.ask,
            "bid_size": q.bid_size, "ask_size": q.ask_size,
            "observed_at": q.observed_at, "book_at": q.book_at or q.observed_at,
            "metadata_source": q.metadata_source,
            "financial_contract": asdict(q.contract) if q.contract else None,
            **({"a3_book_evidence": q.a3_book_evidence} if q.a3_book_evidence is not None else {}),
        },
    })
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode()).hexdigest()
    connection.execute("""INSERT INTO decision_evidence_snapshots
        (decision_key,captured_at,schema_version,payload_sha256,payload_json)
        VALUES(?,?,?,?,?)""", (
            "PAPER_FUTURE_" + phase + ":" + str(event_id),
            at, schema, digest, raw))



class PaperStore:
    def __init__(self, path: str):
        self.path = path
        # Stable pathname for READY even if a worker changes cwd later.
        self._ready_main_path = str(Path(path).absolute())
        self._ready_main_inode = None
        self._ready_main_identity = None
        runtime_schema_ready = os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1"
        if runtime_schema_ready:
            # READY children validate before any mkdir, DDL or first SQLite write.
            from cg_paper_workspace import validate_child_ready
            self._ready_main_inode, self._ready_main_identity = validate_child_ready(
                self._ready_main_path
            )
            return
        new_file = not os.path.exists(path)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        # Only the parent initializes or migrates schema before spawning workers.
        # SQLite's context manager commits or rolls back without closing.
        # Finish every initializer-owned connection before a reader takes
        # its WAL inventory. A late GC checkpoint would invalidate the copy.
        with ExitStack() as handles:
            self._schema_owner = handles
            try:
                self.init_db()
                if new_file:
                    from cg_paper_workspace import mark_new_database
                    with self.connect() as c:
                        mark_new_database(c)
            finally:
                del self._schema_owner

    def connect(self):
        runtime_schema_ready = (
            self._ready_main_inode is not None
            or os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1"
        )
        if runtime_schema_ready:
            from cg_paper_workspace import (
                assert_ready_database_inode,
                identity_from_connection,
                validate_child_ready,
            )
            if self._ready_main_inode is None:
                # The parent creates while READY=0, then raises READY after schema.
                self._ready_main_inode, self._ready_main_identity = validate_child_ready(
                    self._ready_main_path
                )
            # Sequential swaps to another DB or a symlink are denied before open.
            assert_ready_database_inode(self._ready_main_path, self._ready_main_inode)
            uri = Path(self._ready_main_path).as_uri() + "?mode=rw"
            conn = sqlite3.connect(uri, timeout=20, uri=True)
            try:
                assert_ready_database_inode(self._ready_main_path, self._ready_main_inode)
                if identity_from_connection(conn) != self._ready_main_identity:
                    raise ValueError("PAPER_V17_CHILD_DATABASE_REPLACED")
            except Exception:
                conn.close()
                raise
        else:
            conn = sqlite3.connect(self.path, timeout=20)
            owner = getattr(self, "_schema_owner", None)
            if owner is not None:
                owner.callback(conn.close)
        conn.row_factory = sqlite3.Row
        from rc6_signal_contracts import register_exact_time
        register_exact_time(conn)
        # Runtime RC6 has several PAPER child processes sharing this DB. Keep
        # lock waiting bounded and explicit at SQLite level.
        conn.execute("PRAGMA busy_timeout=20000")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() != "wal":
            if runtime_schema_ready:
                # Child/runtime connections must never negotiate journal mode.
                conn.close()
                raise RuntimeError("PAPER_SQLITE_WAL_REQUIRED")
            # Initialization/migration owns the only permitted WAL transition.
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                conn.close()
                raise RuntimeError("PAPER_SQLITE_WAL_INIT_FAILED")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init_db(self):
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS observer_state(
              id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL,
              process_state TEXT NOT NULL, session_state TEXT NOT NULL,
              ppi_auth TEXT NOT NULL, heartbeat_at TEXT, last_market_data_at TEXT,
              real_orders_sent INTEGER NOT NULL DEFAULT 0,
              http_allowed INTEGER NOT NULL DEFAULT 0,
              http_blocked INTEGER NOT NULL DEFAULT 0,
              detail TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS market_snapshots(
              id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
              observed_at TEXT NOT NULL, symbol TEXT NOT NULL, asset_class TEXT NOT NULL,
              settlement TEXT NOT NULL, last TEXT NOT NULL, bid TEXT NOT NULL,
              ask TEXT NOT NULL, bid_size TEXT NOT NULL, ask_size TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_snap_symbol ON market_snapshots(symbol,id);
            CREATE INDEX IF NOT EXISTS idx_shadow_snapshot_observed_jd
              ON market_snapshots(julianday(observed_at),id);
            CREATE TABLE IF NOT EXISTS iol_catalog_receipts(
              ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, market TEXT NOT NULL,
              currency TEXT NOT NULL, settlement TEXT NOT NULL, asset_received_at TEXT NOT NULL,
              settlement_received_at TEXT NOT NULL, asset_sha256 TEXT NOT NULL, settlement_sha256 TEXT NOT NULL,
              rejected_at TEXT,
              PRIMARY KEY(ticker,instrument_type,market,currency,settlement)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS paper_decisions(
              id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
              strategy_version TEXT NOT NULL, decision_key TEXT NOT NULL UNIQUE,
              decided_at TEXT NOT NULL, symbol TEXT NOT NULL, action TEXT NOT NULL,
              score TEXT NOT NULL, reason TEXT NOT NULL, features_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_paper_retrospective_intents
              ON paper_decisions(id)
              WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
            CREATE INDEX IF NOT EXISTS idx_decision_hold_session
              ON paper_decisions(julianday(decided_at))
              WHERE source='PRODUCTION_PAPER' AND action='HOLD';
            CREATE TABLE IF NOT EXISTS paper_positions(
              paper_id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy_version TEXT NOT NULL,
              symbol TEXT NOT NULL, asset_class TEXT NOT NULL, settlement TEXT NOT NULL,
              status TEXT NOT NULL, quantity TEXT NOT NULL, entry_price TEXT NOT NULL,
              entry_cost TEXT NOT NULL, stop_price TEXT NOT NULL, target_price TEXT NOT NULL,
              opened_at TEXT NOT NULL, closed_at TEXT, exit_price TEXT, exit_cost TEXT,
              gross_pnl TEXT, net_pnl TEXT, close_reason TEXT, features_json TEXT NOT NULL,
              max_favorable TEXT NOT NULL DEFAULT '0', max_adverse TEXT NOT NULL DEFAULT '0');
            CREATE TABLE IF NOT EXISTS paper_fills(
              id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT NOT NULL,
              source TEXT NOT NULL, side TEXT NOT NULL, filled_at TEXT NOT NULL,
              quantity TEXT NOT NULL, price TEXT NOT NULL, costs TEXT NOT NULL,
              slippage TEXT NOT NULL, FOREIGN KEY(paper_id) REFERENCES paper_positions(paper_id));
            CREATE TABLE IF NOT EXISTS paper_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, event_at TEXT NOT NULL,
              source TEXT NOT NULL, event_type TEXT NOT NULL, paper_id TEXT,
              detail TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_shadow_event_type_at_jd
              ON paper_events(event_type,julianday(event_at));
            CREATE TABLE IF NOT EXISTS paper_learning_samples(
              paper_id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy_version TEXT NOT NULL,
              feature_timestamp TEXT NOT NULL, features_json TEXT NOT NULL,
              label_timestamp TEXT, net_return_pct TEXT, outcome TEXT, duration_minutes INTEGER,
              FOREIGN KEY(paper_id) REFERENCES paper_positions(paper_id));
            CREATE TABLE IF NOT EXISTS paper_equity(
              id INTEGER PRIMARY KEY AUTOINCREMENT, measured_at TEXT NOT NULL,
              source TEXT NOT NULL, cash TEXT NOT NULL, exposure TEXT NOT NULL,
              unrealized_pnl TEXT NOT NULL, realized_pnl TEXT NOT NULL, equity TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS paper_position_marks(
              paper_id TEXT PRIMARY KEY, mark_price TEXT NOT NULL,
              book_at TEXT NOT NULL, marked_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS paper_valuation_quality(
              currency TEXT PRIMARY KEY, measured_at TEXT NOT NULL,
              state TEXT NOT NULL, stale_positions INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS ai_shadow_evaluations(
              id INTEGER PRIMARY KEY AUTOINCREMENT, evaluated_at TEXT NOT NULL,
              symbol TEXT NOT NULL, decision TEXT NOT NULL, score TEXT NOT NULL,
              veto_risk INTEGER NOT NULL, reason TEXT NOT NULL, model TEXT NOT NULL,
              input_json TEXT NOT NULL, raw_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS http_audit(
              id INTEGER PRIMARY KEY AUTOINCREMENT, happened_at TEXT NOT NULL,
              method TEXT NOT NULL, path TEXT NOT NULL, result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trade_gate_evaluations(
              id INTEGER PRIMARY KEY AUTOINCREMENT, evaluated_at TEXT NOT NULL,
              decision_key TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
              technical_gate TEXT NOT NULL, ai_gate TEXT NOT NULL,
              patrimonial_gate TEXT NOT NULL, final_result TEXT NOT NULL,
              reason TEXT NOT NULL, paper_id TEXT, detail_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_gate_hold_session
              ON trade_gate_evaluations(julianday(evaluated_at))
              WHERE final_result IN ('HOLD','BLOCKED');
            CREATE INDEX IF NOT EXISTS idx_gate_economic_session
              ON trade_gate_evaluations(julianday(evaluated_at));
            CREATE TABLE IF NOT EXISTS decision_evidence_snapshots(
              decision_key TEXT PRIMARY KEY, captured_at TEXT NOT NULL,
              schema_version TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
              payload_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_decision_evidence_captured
              ON decision_evidence_snapshots(captured_at, decision_key);
            INSERT OR IGNORE INTO observer_state(id,mode,process_state,session_state,ppi_auth)
              VALUES(1,'PRODUCTION_PAPER','STOPPED','UNKNOWN','NOT_ATTEMPTED');
            """)
            # No reinterpretar históricos: los fills anteriores gastaron la
            # caja ARS del motor viejo. Se etiqueta esa suposición explícita.
            c.execute("BEGIN IMMEDIATE")
            for table, additions in {
                "paper_positions": {"currency": "TEXT NOT NULL DEFAULT 'ARS'",
                    "market": "TEXT NOT NULL DEFAULT 'BYMA'",
                    "currency_source": "TEXT NOT NULL DEFAULT 'LEGACY_ASSUMED_ARS'"},
                "market_snapshots": {"currency": "TEXT NOT NULL DEFAULT 'UNKNOWN'",
                    "market": "TEXT NOT NULL DEFAULT 'UNKNOWN'",
                    "book_at": "TEXT", "trade_at": "TEXT",
                    "last_kind": "TEXT NOT NULL DEFAULT 'UNKNOWN'",
                    "contract_json": "TEXT", "metadata_source": "TEXT",
                    "ppi_native_rest_book": "TEXT",
                    "iol_trade_evidence": "TEXT",
                    "iol_native_rest_book": "TEXT",
                    "opening_block_reason": "TEXT NOT NULL DEFAULT ''"},
                "iol_catalog_receipts": {"rejected_at": "TEXT"},
            }.items():
                columns = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
                for column, definition in additions.items():
                    if column not in columns:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            c.execute("CREATE INDEX IF NOT EXISTS idx_snapshot_identity ON market_snapshots(symbol,asset_class,settlement,currency,market,id)")
            c.execute("""CREATE INDEX IF NOT EXISTS idx_spot_closed_identity
                ON paper_positions(source,strategy_version,symbol,asset_class,settlement,
                    julianday(closed_at)) WHERE status='CLOSED'""")
            # The built-in UTC range stays usable for pre-existing rows and for
            # SQLite clients that do not register the exact-time Python function.
            c.execute("""CREATE INDEX IF NOT EXISTS idx_snapshot_trade_window
                ON market_snapshots(symbol,asset_class,settlement,currency,market,
                    julianday(trade_at),julianday(substr(trade_at,1,10)),id)
                WHERE trade_at IS NOT NULL""")
        spot_ledger.init_schema(self)
        # Fills PAPER consumen profundidad por snapshot. Esta tabla debe existir
        # también en una base nueva creada por los tests/runtime, antes del primer fill.
        spot_liquidity.init_schema(self)
        from rc6_spot_exit_facts import init_schema as init_spot_exit_fact_schema
        init_spot_exit_fact_schema(self)
        init_financial_schema(self)
        from rc6_monthly_learning import SOURCE_SCHEMA as monthly_learning_schema
        from rc6_debt_capacity_facts import LOCATOR_SCHEMA
        with self.connect() as c:
            c.executescript(monthly_learning_schema)
            c.executescript(LOCATOR_SCHEMA)
        from rc6_paper_family_lifecycle import init_schema as init_family_lifecycle_schema
        init_family_lifecycle_schema(self)
        # The parent owns this migration. Runtime children only read the FI
        # economic ledger; no hot-path DDL or issuer-data ingestion is allowed.
        from rc6_fixed_income_event_ledger import init_schema as init_fi_event_schema
        init_fi_event_schema(self)
        from rc6_fixed_income_native_redemption import init_schema as init_fi_review_schema
        from rc6_fixed_income_native_exit import init_schema as init_fi_terminal_schema
        init_fi_review_schema(self)
        init_fi_terminal_schema(self)
        from rc6_fixed_income_paper_market_sale import init_schema as init_fi_sale_schema
        init_fi_sale_schema(self)
        from bm_exit_supervisor import init_schema as init_exit_schema
        init_exit_schema(self)
        from bn_telegram_bus import init_schema as init_outbox_schema
        from bw_daily_risk import init_schema as init_risk_schema
        init_outbox_schema(self)
        init_risk_schema(self)
        from bl_candle_engine import init_schema as init_candle_schema
        init_candle_schema(self)
        # A620 parent-owned migration: immutable PAPER causal freeze only.
        from rc6_paper_causal_decision_receipt import init_schema as init_causal_schema
        init_causal_schema(self)

    def audit_http(self, method, path, result):
        with closing(self.connect()) as c, c:
            c.execute("INSERT INTO http_audit VALUES(NULL,?,?,?,?)",
                      (now_iso(), method, path, result))

    def fixed_income_strategy_inputs(self, quote, at, *, proposal_broker=None):
        """Read only exact release-reviewed FI evidence; never fetch or ingest."""
        from rc6_fixed_income_runtime import fixed_income_strategy_inputs
        return fixed_income_strategy_inputs(self, quote, at, proposal_broker=proposal_broker)

    def state(self, **updates):
        with self._state_transaction(**updates):
            pass

    @contextmanager
    def _state_transaction(self, **updates):
        """Yield the writer only after the guarded heartbeat has succeeded."""
        allowed = {"process_state", "session_state", "ppi_auth", "heartbeat_at",
                   "last_market_data_at", "real_orders_sent", "http_allowed",
                   "http_blocked", "detail"}
        updates = {k: v for k, v in updates.items() if k in allowed}
        if not updates:
            yield None
            return
        has_counter = "real_orders_sent" in updates
        if has_counter:
            counter = updates["real_orders_sent"]
            if type(counter) is not int or counter < 0:
                raise ValueError("PAPER_REAL_ORDERS_COUNTER_INVALID")
        sql = ",".join(f"{k}=?" for k in updates)
        params = tuple(updates.values())
        # The heartbeat is one atomic SQLite statement. In particular, a
        # recorded positive count cannot be overwritten by another process's
        # routine `real_orders_sent=0` progress report. This protects the local
        # warning, but is not physical DB/WAL provenance or external-order proof.
        if has_counter:
            predicate = ("id=1 AND typeof(real_orders_sent)='integer' "
                         "AND real_orders_sent>=0 AND real_orders_sent<=?")
            params += (counter,)
        else:
            predicate = "id=1"
        with closing(self.connect()) as c, c:
            updated = c.execute(
                f"UPDATE observer_state SET {sql} WHERE {predicate}", params)
            if has_counter and updated.rowcount != 1:
                # No silent success when the current row was positive, corrupt,
                # absent or changed concurrently; the heartbeat rolls back.
                raise RuntimeError("PAPER_REAL_ORDERS_COUNTER_REGRESSION")
            yield c

    @contextmanager
    def _owned_runtime_connection(self):
        """Fresh runtime-only handle: transact, then close independent of GC."""
        with closing(self.connect()) as c, c:
            yield c

    @contextmanager
    def _exit_quote_connection(self):
        c = self.connect()
        # An outer transaction belongs to its caller. Never count a book
        # before its own commit, or commit/close somebody else's work.
        if c.in_transaction:
            raise ValueError("IOL_EXIT_WRITER_TRANSACTION_ALREADY_OPEN")
        with closing(c), c:
            yield c

    @staticmethod
    def _acquire_exit_writer(c):
        """Acquire once before the snapshot. Report only observed SQLite BUSY."""
        budget = c.execute("PRAGMA busy_timeout").fetchone()[0]
        try:
            c.execute("PRAGMA busy_timeout=0")
            try:
                c.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if (not budget or c.in_transaction
                        or getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY):
                    raise
            else:
                return False
        finally:
            c.execute(f"PRAGMA busy_timeout={budget}")
        # Retry only acquisition with the original timeout, before any DML.
        c.execute("BEGIN IMMEDIATE")
        return True

    def add_quote(self, q: Quote, *, iol_candle_observation=None, iol_sample_as_of=None,
                  iol_exit_observation=None, iol_catalog_receipt=None):
        # Invalid latest evidence remains a tombstone for its requested identity.
        # A validation error must not move it to UNKNOWN and revive an old book.
        currency, market = str(q.currency or "UNKNOWN"), str(q.market or "UNKNOWN")
        trace_exit = iol_exit_observation is not None
        if trace_exit:
            connect_start = monotonic_ns()
        with (self._exit_quote_connection() if trace_exit else self._owned_runtime_connection()) as c:
            if trace_exit:
                connected = monotonic_ns()
            statement = """INSERT INTO market_snapshots
              (source,observed_at,symbol,asset_class,settlement,last,bid,ask,bid_size,ask_size,currency,market,
               book_at,trade_at,last_kind,contract_json,metadata_source,opening_block_reason,ppi_native_rest_book,
               iol_trade_evidence,iol_native_rest_book)"""
            values = (SOURCE, q.observed_at, q.symbol, q.asset_class, q.settlement,
                      str(q.last), str(q.bid), str(q.ask), str(q.bid_size), str(q.ask_size),
                      currency, market, q.book_at, q.trade_at, q.last_kind,
                      json.dumps(asdict(q.contract), default=str) if q.contract else None,
                      q.metadata_source, q.opening_block_reason,
                      json.dumps(q.ppi_native_rest_book, allow_nan=False) if q.ppi_native_rest_book else None,
                      json.dumps(q.iol_trade_evidence, allow_nan=False) if q.iol_trade_evidence else None,
                      json.dumps(q.iol_native_rest_book, allow_nan=False) if q.iol_native_rest_book else None)
            if trace_exit:
                paper_id, observation = iol_exit_observation
                if (not paper_id or observation.quote != q or q.metadata_source != "IOL_REST"
                        or q.opening_block_reason != "IOL_EXIT_OBSERVATION_ONLY"
                        or tuple(read["endpoint"] for read in observation.reads) != ("asset", "depth")
                        or observation.book.received_at != q.observed_at):
                    raise ValueError("IOL_EXIT_SNAPSHOT_RECEIPT_MISMATCH")
                # A sale can commit while the network request or SQLite writer
                # is waiting. Bind the insert to the original open lot, never
                # to a new position in the same symbol.
                statement += """ SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
                    FROM paper_positions WHERE paper_id=? AND source=? AND status='OPEN'
                    AND closed_at IS NULL AND symbol=? AND asset_class=? AND market=?
                    AND currency=? AND settlement=? AND rc6_instant_us(opened_at)<=rc6_instant_us(?)"""
                values += (paper_id, SOURCE, q.symbol, q.asset_class, market, currency, q.settlement, q.observed_at)
                insert_start = monotonic_ns()
                writer_busy = self._acquire_exit_writer(c)
                acquired = monotonic_ns()
            else:
                statement += " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            snapshot = c.execute(statement, values)
            if trace_exit:
                inserted = monotonic_ns()
                if snapshot.rowcount != 1:
                    c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                              (now_iso(), SOURCE, "IOL_EXIT_BOOK_SCOPE_CHANGED", paper_id,
                               "NO_MATCHING_OPEN_POSITION"))
                    return False
            if iol_catalog_receipt is not None:
                from rc6_iol_catalog_receipt import persist

                # A diagnostic receipt shares the writer transaction and cannot block a market snapshot.
                c.execute("SAVEPOINT iol_catalog_receipt")
                try:
                    if (q.metadata_source != "IOL_REST" or iol_catalog_receipt.identity !=
                            (q.symbol, q.asset_class, market, currency, q.settlement)):
                        raise ValueError("IOL_CATALOG_OBSERVATION_MISMATCH")
                    persist(c, iol_catalog_receipt, q.observed_at)
                except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
                    if not c.in_transaction:
                        raise
                    c.execute("ROLLBACK TO iol_catalog_receipt")
                    code = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
                    c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                              (q.observed_at, SOURCE, "IOL_CATALOG_RECEIPT_HOLD", None, f"{q.symbol}: {code}"))
                c.execute("RELEASE iol_catalog_receipt")
            if iol_candle_observation is not None:
                from bl_candle_engine import record_iol_trade_sample

                # The quote already owns SQLite's writer lock. A savepoint
                # isolates rejected candle evidence from this same quote.
                c.execute("SAVEPOINT iol_candle_sample")
                try:
                    sample_quote = iol_candle_observation.quote
                    if replace(q, opening_block_reason=sample_quote.opening_block_reason) != sample_quote:
                        raise ValueError("IOL_CANDLE_QUOTE_MISMATCH")
                    record_iol_trade_sample(self, iol_candle_observation,
                                            as_of=iol_sample_as_of, connection=c)
                except (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError) as exc:
                    if not c.in_transaction:
                        raise
                    c.execute("ROLLBACK TO iol_candle_sample")
                    code = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
                    c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                              (iol_sample_as_of or now_iso(), SOURCE, "IOL_CANDLE_TRADE_SAMPLE_HOLD",
                               None, f"{q.symbol}: {code}"))
                c.execute("RELEASE iol_candle_sample")
            if iol_exit_observation is not None:
                receipt = {"snapshot_id": snapshot.lastrowid, "reader": "exit_reader",
                           "book_at": observation.book.provider_at, "received_at": observation.book.received_at,
                           "book_sha256": observation.book.data_sha256, "reads": observation.reads}
                # Keep the inclusive first-write clock. Acquisition covers
                # the probe, timeout restoration and any wait, not just sleep.
                # Neither split includes the event INSERT or later COMMIT.
                receipt["writer_busy"] = writer_busy
                receipt["writer_us"] = {
                    "acquire": (acquired - insert_start) // 1000,
                    "execute": (inserted - acquired) // 1000,
                }
                receipt["store_us"] = {
                    "connect": (connected - connect_start) // 1000,
                    "serialize": (insert_start - connected) // 1000,
                    "insert": (inserted - insert_start) // 1000,
                }
                c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                          (now_iso(), SOURCE, "IOL_EXIT_BOOK_PERSISTED", paper_id,
                           json.dumps(receipt, separators=(",", ":"), allow_nan=False)))

    @staticmethod
    def latest_quote_row(connection, position):
        identity = tuple(position.get(k) for k in
                         ("symbol", "asset_class", "settlement", "currency", "market"))
        if any(not value or value == "UNKNOWN" for value in identity):
            return None
        # La última respuesta recibida gana: una respuesta vacía/no válida no
        # permite rescatar silenciosamente una punta anterior que ya desapareció.
        return connection.execute("""SELECT * FROM market_snapshots WHERE symbol=? AND asset_class=?
              AND settlement=? AND currency=? AND market=? ORDER BY id DESC LIMIT 1""",
              identity).fetchone()

    @staticmethod
    def quote_from_snapshot(row):
        if not row:
            return None
        values = dict(row)
        spec = json.loads(values["contract_json"]) if values["contract_json"] else None
        return Quote(**{k: values[k] for k in ("symbol", "asset_class", "settlement", "observed_at", "currency", "market",
                                             "book_at", "trade_at", "last_kind", "metadata_source", "opening_block_reason")},
                     **{k: D(values[k]) for k in ("last", "bid", "ask", "bid_size", "ask_size")},
                     contract=InstrumentContract(**spec) if spec is not None else None,
                     ppi_native_rest_book=json.loads(values["ppi_native_rest_book"])
                     if values.get("ppi_native_rest_book") else None,
                     iol_trade_evidence=json.loads(values["iol_trade_evidence"])
                     if values.get("iol_trade_evidence") else None,
                     iol_native_rest_book=json.loads(values["iol_native_rest_book"])
                     if values.get("iol_native_rest_book") else None)

    def latest_quote(self, position):
        with closing(self.connect()) as c, c:
            row = self.latest_quote_row(c, position)
        return self.quote_from_snapshot(row)

    def entry_book_binding(self, connection, q, *, expected_snapshot_id=None):
        """Bind a spot fill to the executable Book under its SQLite write lock."""
        from bl_candle_engine import fingerprint

        currency, market = q.monetary_identity()
        row = self.latest_quote_row(connection, {**vars(q), "currency": currency, "market": market})
        # The PPI event SHA is transient diagnostic data and has no snapshot column.
        persisted = replace(q, currency=currency, market=market, ppi_book1_event_sha256=None)
        if (row is None or (expected_snapshot_id is not None and row["id"] != expected_snapshot_id)
                or self.quote_from_snapshot(row) != persisted):
            return None
        identity, book_at, book = spot_liquidity.book(persisted)
        return {"snapshot_id": row["id"], "book_sha256": fingerprint((identity, book_at, book))}

    @staticmethod
    def _visor_trade_rows(db, q, identity, start, end, contract):
        """One bounded index walk, newest first, within this A3 subscription."""
        from rc6_a3_future_contract_policy import A3_TZ, PAPER_OPEN
        try:
            subscribed = aware_datetime(q.a3_book_evidence["subscribed_at"])
        except (ValueError, TypeError, KeyError):
            return ()
        opening = datetime.combine(end.astimezone(A3_TZ).date(), PAPER_OPEN, A3_TZ)
        start = max(start, opening, subscribed)
        if start > end:
            return ()
        # The Visor writer serializes aware ISO clocks. Match the expression
        # index's full ordering before limiting raw rows, including revisions.
        rows = db.execute("""SELECT id,source,observed_at,last,last_kind,trade_at,
                metadata_source,book_at,opening_block_reason,contract_json=? AS contract_match,
                julianday(trade_at) AS jd,rc6_instant_us(trade_at) AS source_us
            FROM market_snapshots INDEXED BY idx_snapshot_trade_window
            WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
                AND trade_at IS NOT NULL
                AND julianday(trade_at) BETWEEN julianday(?) AND julianday(?)
            ORDER BY julianday(trade_at) DESC,julianday(substr(trade_at,1,10)) DESC,id DESC
            LIMIT ?""", (contract, *identity, start.isoformat(), end.isoformat(), VISOR_SNAPSHOT_LIMIT + 1)).fetchall()
        # Exclude the entire oldest rounded bucket if the cap split it.
        # Exact microseconds and receipt clocks decide inclusion and ties.
        partial = rows[-1]["jd"] if len(rows) > VISOR_SNAPSHOT_LIMIT else None
        first, last = utc_microseconds(start), utc_microseconds(end)
        visible = (r for r in rows if r["jd"] != partial and first <= r["source_us"] <= last
                   and utc_microseconds(r["observed_at"]) <= last)
        return sorted(visible, key=lambda r: (r["source_us"], r["id"]), reverse=True)

    @staticmethod
    def _signal_read_time_guard(deadline_ns):
        if deadline_ns is not None and monotonic_ns() >= deadline_ns:
            raise sqlite3.OperationalError("SIGNAL_HISTORY_READ_DEADLINE")

    @contextmanager
    def _bounded_signal_read(self, deadline_ns):
        """Optional query-only local receipt: no lock wait, no WAL mutation.

        Use the same READY identity checks as normal connect, but never call
        its potentially 20s busy path for this additional read.
        """
        from cg_paper_workspace import assert_ready_database_inode, identity_from_connection
        from rc6_signal_contracts import register_exact_time
        path = Path(self._ready_main_path)
        runtime_ready = self._ready_main_inode is not None or os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1"
        if runtime_ready:
            if self._ready_main_inode is None:
                raise sqlite3.OperationalError("SIGNAL_HISTORY_READY_IDENTITY_UNVERIFIED")
            assert_ready_database_inode(self._ready_main_path, self._ready_main_inode)
        before = path.stat()
        self._signal_read_time_guard(deadline_ns)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", timeout=0, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA busy_timeout=0")
            db.set_progress_handler(lambda: int(monotonic_ns() >= deadline_ns), 200)
            register_exact_time(db)
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise sqlite3.OperationalError("SIGNAL_HISTORY_WAL_UNVERIFIED")
            if runtime_ready:
                assert_ready_database_inode(self._ready_main_path, self._ready_main_inode)
                if identity_from_connection(db) != self._ready_main_identity:
                    raise sqlite3.OperationalError("SIGNAL_HISTORY_DATABASE_REPLACED")
            self._signal_read_time_guard(deadline_ns)
            yield db
            self._signal_read_time_guard(deadline_ns)
            after = path.stat()
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                raise sqlite3.OperationalError("SIGNAL_HISTORY_DATABASE_REPLACED")
            if runtime_ready:
                assert_ready_database_inode(self._ready_main_path, self._ready_main_inode)
            self._signal_read_time_guard(deadline_ns)

    def signal_prices(self, q, as_of, limit=20, window_minutes=30, *, read_budget_seconds=None):
        """Distinct source events known at cutoff, from the exact five-part key."""
        from rc6_signal_contracts import instant_us
        from rc6_paper_admission_gate import iol_market_quote_reason

        deadline_ns = None
        if read_budget_seconds is not None:
            if (type(read_budget_seconds) not in (int, float)
                    or not 0 < read_budget_seconds <= IOL_SPOT_HISTORY_READ_BUDGET_SECONDS):
                raise ValueError("SIGNAL_HISTORY_READ_BUDGET")
            deadline_ns = monotonic_ns() + int(read_budget_seconds * 1_000_000_000)
        end = aware_datetime(as_of).astimezone(timezone.utc)
        currency, market = q.monetary_identity()
        start = end - timedelta(minutes=window_minutes)
        iol = _iol_spot_signal(q)
        visor = q.asset_class == "FUTUROS" and q.metadata_source == "A3_VISOR_SEQUENCED"
        visor_contract = json.dumps(asdict(q.contract), default=str) if visor and q.contract else None
        generation = None
        if iol:
            try:
                if iol_market_quote_reason(q, end):
                    return NativeSignalPrices([], [])
                generation = q.iol_trade_evidence["gateway_generation"]
            except (ValueError, TypeError, KeyError, ArithmeticError):
                return NativeSignalPrices([], [])
        identity = (q.symbol, q.asset_class, q.settlement, currency, market)
        # SQLite rounds fractional seconds in julianday. The padded index bounds
        # are only a prefilter. For legacy ISO offsets SQLite cannot parse, the
        # local date is within one day of UTC. Other ISO forms use the NULL range.
        # The integer UTC cutoff decides inclusion in all three ranges.
        conditions = """FROM market_snapshots INDEXED BY idx_snapshot_trade_window
            WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=?
              AND trade_at IS NOT NULL"""
        # For sequenced A3 books the latest revision at cutoff must win
        # even when that revision withdrew a previously valid last trade.
        if not (iol or visor):
            conditions += " AND last_kind='TRADE'"
        with (self._bounded_signal_read(deadline_ns) if deadline_ns is not None else self._owned_runtime_connection()) as c:
            if visor:
                rows = self._visor_trade_rows(c, q, identity, start, end, visor_contract)
            else:
                rows = c.execute(f"""SELECT *, rc6_instant_us(trade_at) AS source_us FROM (
                    SELECT * {conditions} AND julianday(trade_at) BETWEEN julianday(?) AND julianday(?)
                    UNION ALL
                    SELECT * {conditions} AND julianday(trade_at) IS NULL
                        AND julianday(substr(trade_at,1,10)) BETWEEN julianday(?) AND julianday(?)
                    UNION ALL
                    SELECT * {conditions} AND julianday(trade_at) IS NULL AND julianday(substr(trade_at,1,10)) IS NULL
                  ) WHERE source_us BETWEEN ? AND ? AND rc6_instant_us(observed_at)<=?
                  ORDER BY source_us DESC,id DESC""",
                  (*identity, (start - timedelta(seconds=1)).isoformat(),
                   (end + timedelta(seconds=1)).isoformat(),
                   *identity, (start.date() - timedelta(days=1)).isoformat(),
                   (end.date() + timedelta(days=1)).isoformat(),
                   *identity, instant_us(start), instant_us(end), instant_us(end)))
            seen, prices, observations = set(), [], []
            for row in rows:
                if deadline_ns is not None:
                    self._signal_read_time_guard(deadline_ns)
                if len(prices) >= limit:
                    break
                if (q.asset_class == "FUTUROS"
                        and (q.metadata_source == "A3_VISOR_SEQUENCED"
                             or row["metadata_source"] == "A3_VISOR_SEQUENCED")
                        and q.metadata_source != row["metadata_source"]):
                    continue
                if row["source_us"] in seen:
                    continue
                # Record the revision before validation so rejected or retracted
                # evidence cannot fall back to an older copy of the same event.
                seen.add(row["source_us"])
                value = D(row["last"])
                if (row["last_kind"] != "TRADE" or value <= 0
                        or row["source_us"] > instant_us(row["observed_at"])
                        or (q.asset_class != "FUTUROS" and row["opening_block_reason"])):
                    continue
                if iol:
                    if row["source"] != SOURCE or row["metadata_source"] != "IOL_REST":
                        continue
                    try:
                        trade = self.quote_from_snapshot(row)
                        if iol_market_quote_reason(trade, aware_datetime(trade.observed_at)):
                            continue
                        evidence = trade.iol_trade_evidence
                        if evidence["gateway_generation"] != generation:
                            continue
                    except (ValueError, TypeError, KeyError, ArithmeticError):
                        continue
                elif q.asset_class != "FUTUROS" and row["metadata_source"] == "IOL_REST":
                    continue
                observation = {
                    "price": str(value), "source_at": row["trade_at"],
                    "received_at": row["observed_at"], "known_at": row["observed_at"],
                    "source": "IOL_REST" if iol else row["source"], "source_row_id": row["id"],
                    "metadata_source": row["metadata_source"],
                    "symbol": q.symbol, "asset_class": q.asset_class,
                    "settlement": q.settlement, "currency": currency, "market": market,
                }
                if visor:
                    observation["visor_snapshot_matches"] = bool(
                        visor_contract and row["contract_match"]
                        and row["book_at"] == row["observed_at"] and not row["opening_block_reason"])
                if iol:
                    observation["iol_trade_evidence"] = {field: evidence[field] for field in (
                        "identity", "gateway_generation", "trade_at", "received_at", "quote_received_at", "price",
                    )}
                prices.append(value)
                observations.append(observation)
        return NativeSignalPrices(prices[::-1], observations[::-1])

    def prices(self, symbol: str, limit=30, *, asset_class=None, settlement=None, currency=None, market=None):
        filters, params = ["symbol=?"], [symbol]
        if asset_class is not None:
            filters.append("asset_class=?")
            params.append(asset_class)
        if settlement is not None:
            filters.append("settlement=?")
            params.append(settlement)
        for column, value in (("currency", currency), ("market", market)):
            if value is not None:
                filters.append(column + "=?")
                params.append(value)
        with closing(self.connect()) as c, c:
            rows = c.execute("SELECT last FROM market_snapshots WHERE " +
                             " AND ".join(filters) + " ORDER BY id DESC LIMIT ?",
                             (*params, limit)).fetchall()
        return [D(r[0]) for r in reversed(rows)]

    def open_position(self, symbol: str):
        with closing(self.connect()) as c, c:
            c.execute('BEGIN')
            row = c.execute("SELECT * FROM paper_positions WHERE symbol=? AND status='OPEN'",
                            (symbol,)).fetchone()
            return spot_ledger.partition(c,row)[0] if row else None

    def open_positions(self):
        with closing(self.connect()) as c, c:
            c.execute('BEGIN')
            return [spot_ledger.partition(c,r)[0] for r in c.execute(
                "SELECT * FROM paper_positions WHERE status='OPEN' ORDER BY opened_at")]

    def exit_positions(self):
        """Snapshot exclusivo de supervisión: abiertas válidas e inconsistentes.

        No sustituye open_positions/positions_at para caja, riesgo o informes.
        Un error de datos de una posición no ciega las salidas de las demás;
        errores de base/esquema se propagan, nunca producen una cartera vacía.
        """
        opened, invalid = [], []
        with closing(self.connect()) as c, c:
            c.execute('BEGIN')
            # Un estado desconocido tampoco puede desaparecer de la vigilancia.
            # CANCELLED_ADMIN exige recibo validado por positions_at, pero no
            # vuelve a entrar al reloj de salidas sin ejecución de mercado.
            for row in c.execute("SELECT * FROM paper_positions WHERE status='CANCELLED_ADMIN'"):
                try:
                    if spot_ledger.partition(c, row) != (None, []):
                        raise ValueError('Anulación PAPER conserva exposición')
                except (ValueError, TypeError, ArithmeticError) as exc:
                    invalid.append((dict(row), f'SPOT_ADMIN_CANCEL_INVALID: {type(exc).__name__}: {exc}'[:240]))
            for row in c.execute("SELECT * FROM paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN') ORDER BY opened_at,paper_id"):
                try:
                    remaining = spot_ledger.partition(c,row)[0]
                    if remaining is None:
                        raise ValueError('Abierta sin remanente conciliado')
                    opened.append(remaining)
                except (ValueError,TypeError,ArithmeticError) as exc:
                    invalid.append((dict(row),f'SPOT_LEDGER_INVALID: {type(exc).__name__}: {exc}'[:240]))
        return opened, invalid

    def active_future_positions(self):
        from rc6_paper_family_lifecycle import future_positions
        return future_positions(self, active_only=True)

    def recent_closed(self, limit=50, *, strategy_version=None, closed_before=None):
        with closing(self.connect()) as c, c:
            c.execute('BEGIN')
            if strategy_version is not None:
                rows = [dict(r) for r in c.execute("""SELECT * FROM paper_positions
                  WHERE status='CLOSED' AND strategy_version=?
                  AND (? IS NULL OR rc6_instant_us(closed_at)<=rc6_instant_us(?)) ORDER BY closed_at DESC LIMIT ?""",
                  (strategy_version, closed_before, closed_before, limit))]
            else:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM paper_positions WHERE status='CLOSED' ORDER BY closed_at DESC LIMIT ?",
                    (limit,))]
            for row in rows:
                spot_ledger.partition(c,row)
            return rows

    def record_decision(self, key: str, q: Quote, action: str, score: Decimal,
                        reason: str, features: dict) -> bool:
        # Bind Book1 witness before the atomic PAPER decision insert. A
        # conflicting strategy feature never overrides the observed Quote.
        native_book1_sha = q.ppi_book1_event_sha256
        if native_book1_sha is not None:
            previous_claim = features.get("ppi_book1_event_sha256")
            if (not isinstance(native_book1_sha, str) or len(native_book1_sha) != 64
                    or any(char not in "0123456789abcdef" for char in native_book1_sha)
                    or previous_claim not in (None, native_book1_sha)):
                features.pop("ppi_book1_event_sha256", None)
                features["ppi_book1_provenance_state"] = "CLAIM_CONFLICT_HOLD"
            else:
                features["ppi_book1_event_sha256"] = native_book1_sha
        elif "ppi_book1_event_sha256" in features:
            # Strategy-supplied SHA with no freshly bound native Book is
            # untrusted; preserve decision, strip the fabricated provenance.
            features.pop("ppi_book1_event_sha256", None)
            features["ppi_book1_provenance_state"] = "CLAIM_UNBOUND_HOLD"
        # Read the observational cache before taking SQLite's writer lock.
        # The decision and its immutable evidence still commit together.
        action_code = str(action or "").upper()
        # An explicit operator pause is a pre-signal rejection, not a native
        # signal/SHADOW experiment. Keep the factual quote and immutable HOLD
        # receipt, but do not load/materialize an unrelated observational cache
        # for a calculation which was never authorized or performed.
        operator_pre_signal_hold = (
            action_code == "HOLD" and reason == "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"
            and isinstance(features, dict)
            and features.get("pre_signal_rejection") is True
            and features.get("entry_authority") is False
        )
        evidence = None
        if action_code not in EVIDENCE_GATE_ACTIONS and not operator_pre_signal_hold:
            evidence = _decision_evidence_payload(
                q, key, "NOT_CANDIDATE", "NOT_USED", "NOT_EVALUATED",
                action_code, reason, None, features,
                action=action_code, score=score, include_iol=True)
        try:
            with closing(self.connect()) as c, c:
                if operator_pre_signal_hold:
                    # The existing unique key already defines minute-level
                    # idempotence. Avoid a losing INSERT and snapshot build;
                    # retain the database constraint as the concurrent guard.
                    if c.execute("SELECT 1 FROM paper_decisions WHERE decision_key=?",
                                 (key,)).fetchone():
                        return False
                    evidence = _decision_evidence_payload(
                        q, key, "NOT_CANDIDATE", "NOT_USED", "NOT_EVALUATED",
                        action_code, reason, None, features,
                        action=action_code, score=score, include_iol=False)
                features_json = json.dumps(features, ensure_ascii=False)
                c.execute("""INSERT INTO paper_decisions VALUES(NULL,?,?,?,?,?,?,?,?,?)""",
                          (SOURCE, STRATEGY_VERSION, key, q.observed_at, q.symbol,
                           action, str(score), reason, features_json))
                # The signer is independent and necessarily post-COMMIT. The
                # local immutable freeze does not authorize real money or PPI.
                if str(action or "").upper() in {"BUY", "SELL"}:
                    from rc6_paper_causal_decision_receipt import freeze_in_decision_transaction
                    freeze_in_decision_transaction(
                        c, decision_key=key, quote=q, action=str(action).upper(),
                        score=str(score), reason=reason, features=features,
                        features_json=features_json, source=SOURCE,
                        strategy_version=STRATEGY_VERSION)
                if evidence is not None:
                    _insert_evidence_snapshot(c, evidence)
            return True
        except sqlite3.IntegrityError:
            return False

    def event(self, kind: str, detail: str, paper_id=None):
        if kind == "FCI_PAPER_TICK":
            # The FCI detail is a bounded, release-bound JSON receipt.
            # A partial document cannot attest the tick or its outcomes.
            if len(detail.encode("utf-8")) > FCI_PAPER_TICK_DETAIL_LIMIT:
                raise ValueError("FCI_PAPER_TICK_DETAIL_LIMIT")
        else:
            detail = detail[:1000]
        with closing(self.connect()) as c, c:
            c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                      (now_iso(), SOURCE, kind, paper_id, detail))

    def record_ai(self, q: Quote, result: dict, features: dict):
        with closing(self.connect()) as c, c:
            c.execute("""INSERT INTO ai_shadow_evaluations
              (evaluated_at,symbol,decision,score,veto_risk,reason,model,input_json,raw_json)
              VALUES(?,?,?,?,?,?,?,?,?)""",
              (q.observed_at, q.symbol, str(result.get("decision", "VETO")),
               str(result.get("score", 0)), int(bool(result.get("veto", True))),
               str(result.get("reason", ""))[:800], str(result.get("model", ""))[:120],
               json.dumps(features, ensure_ascii=False, default=str),
               json.dumps(result.get("raw", result), ensure_ascii=False, default=str)[:8000]))

    @staticmethod
    def financial_admission_snapshot(connection, key, digest, *, paper_id):
        from rc6_performance.common import decision_snapshot_phase
        receipt = connection.execute("SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots "
                                     "WHERE decision_key=?", (key,)).fetchone()
        try:
            if (not receipt or hashlib.sha256(receipt[0].encode()).hexdigest() != receipt[1]
                    or receipt[1] != digest):
                raise ValueError("missing or changed receipt")
            frozen = json.loads(receipt[0])
            if (decision_snapshot_phase(frozen) != "ATOMIC_PAPER_ADMISSION"
                    or frozen["decision_key"] != key or frozen["decision"]["paper_id"] != paper_id):
                raise ValueError("receipt identity mismatch")
            return frozen
        except (ValueError, AttributeError, TypeError, KeyError) as exc:
            raise ValueError("FINANCIAL_ADMISSION_SNAPSHOT_LINK_INVALID") from exc

    def record_gates(self, q: Quote, decision_key: str, technical: str,
                     ai: str, patrimonial: str, final: str, reason: str,
                     paper_id=None, detail=None):
        """Conserva la secuencia completa; APPROVE de IA no equivale a fill."""
        detail = detail or {}
        economics = detail.get("economics") if isinstance(detail, dict) else None
        economics_mode = str(detail.get("economics_mode") or "BINDING").upper() if isinstance(detail, dict) else "BINDING"
        economic_violation = (economics_mode == "BINDING" and
                              (not isinstance(economics, dict) or economics.get("passed") is not True))
        contradiction = (final == "OPENED_SIMULATED" and
            (technical != "APPROVE" or patrimonial != "APPROVE" or economic_violation))
        if contradiction:
            # Nunca reescribir el fill: conservar la anomalía de forma
            # explícita para que introspección bloquee el GO.
            reason = "INVARIANTE_DE_PORTONES_INCUMPLIDA: " + str(reason)
        if isinstance(detail, dict) and "performance_lineage" in detail:
            if final == "OPENED_SIMULATED":
                detail["reason_code"] = "OPENED_SIMULATED"
            elif economic_violation:
                detail["reason_code"] = "ECONOMICS_MODEL_GATE"
            elif ai in {"VETO", "REJECT", "ERROR"}:
                detail["reason_code"] = "AI_GATE_VETO"
            elif patrimonial == "BLOCKED":
                detail["reason_code"] = "PATRIMONIAL_ADMISSION_REJECTED"
            else:
                detail["reason_code"] = "GATE_REJECTED_UNMAPPED"
        evidence = _decision_evidence_payload(
            q, decision_key, technical, ai, patrimonial, final, reason, paper_id, detail)
        with closing(self.connect()) as c, c:
            admission_key = detail.get("financial_admission_snapshot_key") if isinstance(detail, dict) else None
            if final == "OPENED_SIMULATED" and admission_key:
                frozen = self.financial_admission_snapshot(c, admission_key,
                    detail.get("financial_admission_snapshot_sha256"), paper_id=paper_id)
                if frozen.get("native_decision_key") != decision_key:
                    raise ValueError("FINANCIAL_ADMISSION_SNAPSHOT_LINK_INVALID")
                # Financial inputs and price vectors come from the receipt that
                # committed with the fill. Only the later native stage clocks
                # and final gate result are added after the physical COMMIT.
                evidence["quote_used"] = frozen["quote_used"]
                evidence["inputs_used"] = frozen["inputs_used"]
                for field in ("performance_lineage", "reason_code", "financial_admission_snapshot_key",
                              "financial_admission_snapshot_sha256"):
                    if field in detail:
                        evidence["inputs_used"][field] = _evidence_safe(detail[field])
            c.execute("""INSERT OR REPLACE INTO trade_gate_evaluations
              (evaluated_at,decision_key,symbol,technical_gate,ai_gate,
               patrimonial_gate,final_result,reason,paper_id,detail_json)
              VALUES(?,?,?,?,?,?,?,?,?,?)""",
              (q.observed_at, decision_key, q.symbol, technical, ai,
               patrimonial, final, str(reason)[:1000], paper_id,
               json.dumps(detail, ensure_ascii=False, default=str)))
            # First capture wins. A later retry may refresh the mutable gate
            # projection, but it must never rewrite evidence from the instant
            # the decision was made.
            _insert_evidence_snapshot(c, evidence)
            if contradiction:
                c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                          (q.observed_at, SOURCE, "GATE_INVARIANT_ERROR", paper_id,
                           str(reason)[:1000]))


class PaperBroker:
    def __init__(self, store: PaperStore, initial_cash="1000000",
                 risk_pct="0.005", max_positions=3, fee_rate="0.00605",
                 slippage_bps="2", participation="0.10",
                 max_position_pct="0.25", max_total_exposure_pct="0.60",
                 ai_gate=None, require_ai=False, context_fn=None,
                 initial_cash_usd="0", initial_cash_by_currency=None,
                 clock_fn=None, session_policy=None, require_supervisor=False,
                 quote_max_age_seconds=120, trade_max_age_seconds=900,
                 signal_min_samples=8, signal_window_minutes=90,
                 score_threshold="0.62", ai_mode="BINDING",
                 economics_mode="SHADOW", min_net_reward_risk="1.20",
                 stop_loss_pct="0.02", target_gain_pct="0.035",
                 daily_loss_pct="2.5", daily_soft_stop_pct=None,
                 intraday_fee_rebate=None, admission_guard=None, market_sale_witness=None,
                 emergency_reference_risk_pct=None):
        self.store = store
        self.a3_future_feed = None
        self.admission_guard = admission_guard
        self.market_sale_witness = market_sale_witness
        self.initial_cash = D(initial_cash)
        self.risk_pct = D(risk_pct)
        # Runtime callers supply the release-owned portfolio reference, not a
        # strategy sizing override. Direct isolated fixtures keep their own
        # risk fraction when a common portfolio policy is not specified.
        self.emergency_reference_risk_pct = emergency_reference_risk_pct
        self.max_positions = int(max_positions)
        self.fee_rate = D(fee_rate)
        self.slippage = D(slippage_bps) / D(10000)
        self.participation = D(participation)
        self.max_position_pct = D(max_position_pct)
        self.max_total_exposure_pct = D(max_total_exposure_pct)
        self.ai_gate = ai_gate
        self.require_ai = bool(require_ai)
        self.context_fn = context_fn
        self.initial_cash_usd = D(initial_cash_usd)
        self.initial_balances = {key: ZERO for key in CASH_CURRENCIES}
        self.initial_balances.update(ARS=decimal_value(initial_cash, "capital ARS", nonnegative=True),
                                     USD=decimal_value(initial_cash_usd, "capital USD", nonnegative=True))
        for key, value in (initial_cash_by_currency or {}).items():
            self.initial_balances[cash_currency(key)] = decimal_value(value, "capital por moneda", nonnegative=True)
        self.cauciones = CaucionBook(store)
        from rc6_paper_family_lifecycle import FamilyPaperExecutor
        self.family_paper = FamilyPaperExecutor(store)
        # El esquema de liquidez se migra al iniciar el runtime. No se crea un
        # índice desde cada PaperBroker: scanner y supervisor arrancan en paralelo.
        # Sin reloj inyectado, llamadas directas son simulación por tiempo de
        # evento. El runtime vivo SIEMPRE inyecta reloj real y política de sesión.
        self.clock_fn = clock_fn
        self.session_policy = session_policy
        self.require_supervisor = require_supervisor
        self.quote_max_age_seconds = quote_max_age_seconds
        self.trade_max_age_seconds = trade_max_age_seconds
        self.signal_min_samples = max(3, int(signal_min_samples))
        self.signal_window_minutes = max(15, int(signal_window_minutes))
        self.score_threshold = decimal_value(score_threshold, "umbral de score", nonnegative=True)
        if self.score_threshold > 1:
            raise ValueError("El umbral de score debe estar entre 0 y 1")
        self.ai_mode = str(ai_mode or "BINDING").upper()
        self.economics_mode = str(economics_mode or "SHADOW").upper()
        if self.ai_mode not in {"BINDING", "SHADOW", "OFF"}:
            raise ValueError("PAPER_AI_GATE_MODE debe ser BINDING, SHADOW u OFF")
        if self.economics_mode not in {"BINDING", "SHADOW"}:
            raise ValueError("PAPER_ECONOMIC_GATE_MODE debe ser BINDING o SHADOW")
        self.min_net_reward_risk = decimal_value(min_net_reward_risk, "reward/risk neto", nonnegative=True)
        self.stop_loss_pct = decimal_value(stop_loss_pct, "stop", positive=True)
        self.target_gain_pct = decimal_value(target_gain_pct, "objetivo", positive=True)
        if intraday_fee_rebate is None:
            intraday_fee_rebate = os.getenv("PAPER_INTRADAY_FEE_REBATE", "true")
        requested_rebate = (intraday_fee_rebate if isinstance(intraday_fee_rebate, bool)
                            else str(intraday_fee_rebate).strip().lower()
                            in {"1", "true", "yes", "si", "sí"})
        # El beneficio solo puede anticiparse cuando el contrato obliga a
        # cerrar dentro de la jornada. Sin esa garantia se vuelve al costo
        # completo y conservador.
        self.intraday_fee_rebate = bool(
            requested_rebate and self.session_policy is not None
            and getattr(self.session_policy, "close_at_eod", False)
        )
        from bw_daily_risk import DailyRisk
        if daily_loss_pct is None:
            self.daily_risk = None
        else:
            # RC4: el runtime productivo pasa el soft-stop explícitamente desde env.
            # Un caller aislado que NO lo suministra conserva la semántica histórica:
            # DailyRisk usa el hard-stop como fallback interno pero lo marca como
            # soft_limit_explicit=False, evitando inventar una barrera distinta.
            hard_pct = decimal_value(daily_loss_pct, "pérdida diaria %", positive=True)
            self.daily_risk = DailyRisk(self, hard_pct, soft_limit_pct=daily_soft_stop_pct)

    def execution_time(self, q):
        return self.clock_fn() if self.clock_fn else q.observed_at

    def admission_error(self, q, at, *, connection=None, exit_evidence=None):
        """Check a supplied event time, including in deterministic simulations."""
        exit_error = ""
        if self.require_supervisor:
            from bm_exit_supervisor import admission_error
            exit_error = admission_error(self.store, at, evidence=exit_evidence, connection=connection)
        return self._market_admission_error(q, at, exit_error, connection)

    def _timed_admission(self, q, *, connection=None, exit_evidence=None, features=None):
        """Price, session, risk and EXIT share the same instant on each check."""
        if not getattr(self, "require_supervisor", False):
            at = self.execution_time(q)
            error = (self.admission_error(q, at) if connection is None
                     else self.admission_error(q, at, connection=connection))
            return at, error
        from bm_exit_supervisor import admission_at_snapshot
        evidence = {} if exit_evidence is None else exit_evidence
        at, exit_error = admission_at_snapshot(
            self.store, lambda: self.execution_time(q), connection=connection, evidence=evidence)
        stale = {}
        error = self._market_admission_error(q, at, exit_error, connection, stale_evidence=stale)
        if stale and error == "DAILY_RISK_STALE_MARKS":
            target = features if features is not None else evidence
            target["daily_risk_block"] = dict(stale, stage="ADMISSION", locked=connection is not None)
        if features is not None and error == exit_error:
            features["exit_admission"] = {**evidence, "reason": exit_error or "READY",
                                          "locked": connection is not None}
        return at, error

    def _market_admission_error(self, q, at, exit_error, connection, *, stale_evidence=None):
        error = q.time_error(at, require_trade=True,
                             max_age_seconds=self.quote_max_age_seconds,
                             max_trade_age_seconds=self.trade_max_age_seconds)
        if error:
            return error
        try:
            family = family_name(q.asset_class)
        except ValueError:
            return "DAILY_RISK_UNKNOWN_FAMILY"
        if family == "FUTUROS":
            if q.contract is None or q.contract.family != "FUTUROS":
                return "FUTURES_CONTRACT_REQUIRED"
            from rc6_a3_future_contract_policy import admission_error as future_admission_error
            error = future_admission_error(at, q.contract)
            if error:
                return error
        elif self.session_policy:
            error = self.session_policy.admission_error(q, at)
            if error:
                return error
        if exit_error:
            return exit_error
        if self.daily_risk:
            try:
                currency, _ = q.monetary_identity()
            except ValueError:
                return 'DAILY_RISK_UNKNOWN_CURRENCY'
            return self.daily_risk.admission_error(currency, at, connection=connection,
                                                   quotes={q.symbol:q}, stale_evidence=stale_evidence)
        return ""

    def _cost(self, price, qty, asset_class="ACCIONES", *, currency=None):
        """Costo de una punta; el spread ya vive en bid/ask y no se duplica."""
        from rc6_performance.costs import ledger_leg_cost
        family = family_name(asset_class)
        if family not in PAPER_POSITION_FAMILIES:
            raise ValueError("La familia requiere un cálculo de costos específico")
        return ledger_leg_cost(price, qty, family, currency=currency)

    def _leg_rate(self, asset_class, *, currency=None, rebated=False):
        """Tasa de una punta; la reducida exige elegibilidad intradiaria."""
        from rc6_performance.costs import ledger_leg_rate
        family = family_name(asset_class)
        if family not in PAPER_POSITION_FAMILIES:
            raise ValueError("La familia requiere un cálculo de costos específico")
        return ledger_leg_rate(family, currency=currency,
                               rebated=rebated and self.intraday_fee_rebate)

    @staticmethod
    def _specialized_signal_strategy(family, features):
        candidate = str(features.get("strategy") or "")
        if (0 < len(candidate) <= 100 and
                all(letter.isupper() or letter.isdigit() or letter == "_" for letter in candidate)):
            return candidate
        return "OPTION_EVIDENCE_GATED_PAPER_V1" if family == "OPCIONES" else "FI_EVIDENCE_GATED_PAPER_V1"

    @staticmethod
    def _scanner_decision_receipt(receipt, key, persisted, action, features):
        """Link only this invocation to a newly committed PAPER decision."""
        if receipt is None:
            return
        if not persisted:
            receipt.update(decision_state="NO_NEW_DECISION", attempted_key=key)
            return
        lineage = features.get("performance_lineage") or {}
        observed = features.get("observed_signal") or {}
        signal = observed or features
        receipt.update(decision_state="RECORDED", decision_key=key, action=action,
                       strategy_id=lineage.get("strategy_id"), decision_at=lineage.get("decision_at"),
                       signal_at=lineage.get("signal_at"), observed_action=observed.get("action"),
                       signal_veto=(signal.get("entry_gate_trace") or {}).get("first_veto")
                       if not features.get("pre_signal_rejection") else None)
        if "exit_signal_shadow" in features:
            receipt["exit_signal_shadow"] = features["exit_signal_shadow"]

    def record_observation_rejection(self, q, reason_code, *, observed_signal=None,
                                     scanner_opening_block_reason="", scanner_receipt=None):
        """Record a withheld PAPER entry without reserving the native decision key."""
        if str(q.asset_class).upper() == "FUTUROS":
            return
        from rc6_performance.lineage import frozen_source, resolved_configuration
        decision_clock = native_clock(self)
        lineage = {**frozen_source(), **resolved_configuration(self, quote=q, decision_at=decision_clock),
                   "strategy_id": "SPOT_MOMENTUM_BASELINE",
                   "decision_at": decision_clock, "signal_at": None,
                   "clock_mode": "NATIVE" if self.clock_fn else "EVENT_TIME_SIMULATION_UNVERIFIED"}
        family = str(q.asset_class).upper()
        if family in {"BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"}:
            detail = observed_signal[3] if observed_signal is not None else {}
            lineage.update(strategy_id=self._specialized_signal_strategy(family, detail),
                           scope="FAMILY_SPECIALIZED_PAPER_STRATEGY")
        veto = scanner_opening_block_reason or reason_code
        features = {"performance_lineage": lineage, "pre_signal_rejection": observed_signal is None,
                    "reason_code": reason_code, "entry_authority": False,
                    "entry_gate_trace": {
                        "stage": "PRE_SIGNAL" if observed_signal is None else "OBSERVATION_ONLY",
                        "first_veto": veto,
                        "checks": [{"gate": "OPENING_AUTHORITY", "passed": False,
                                    "inputs": {"opening_block_reason": veto, "outcome": reason_code}}],
                    }}
        if scanner_opening_block_reason:
            features["scanner_opening_block_reason"] = scanner_opening_block_reason
        if observed_signal is not None:
            action, score, reason, detail = observed_signal
            lineage["signal_at"] = detail.get("performance_lineage", {}).get("signal_at")
            for field in ("candidate", "hard_safety", "entry_signal_inputs", "entry_horizon_shadow"):
                if field in detail:
                    features[field] = detail[field]
            features["observed_signal"] = _evidence_safe({
                "action": action, "score": str(score), "reason": reason,
                "reason_code": detail.get("reason_code"), "strategy_id": lineage["strategy_id"],
                "entry_gate_trace": detail.get("entry_gate_trace"),
            })
            if "exit_signal_shadow" in detail:
                features["exit_signal_shadow"] = detail["exit_signal_shadow"]
                if "exit_admission" in detail:
                    features["exit_admission"] = detail["exit_admission"]
        key = f"{STRATEGY_VERSION}:{q.symbol}:{q.asset_class}:{q.settlement}:{q.currency}:{q.market}:{q.observed_at[:16]}:OBSERVATION_REJECTED:{reason_code}"
        persisted = self.store.record_decision(key, q, "HOLD", ZERO, reason_code, features)
        self._scanner_decision_receipt(scanner_receipt, key, persisted, "HOLD", features)

    @staticmethod
    def _quantity_in_budget(unit_amount, budget, extra_cost):
        """Mayor cantidad entera que cabe incluyendo costos redondeados."""
        if unit_amount <= 0 or budget <= 0:
            return ZERO
        low, high = 0, int(budget / unit_amount)
        while low < high:
            middle = (low + high + 1) // 2
            if unit_amount * middle + extra_cost(D(middle)) <= budget:
                low = middle
            else:
                high = middle - 1
        return D(low)

    @staticmethod
    def _position_multiplier(position):
        # Las posiciones antiguas conservan sus unidades originales. Cambiar
        # retrospectivamente su factor alteraría fills y resultados históricos.
        features = json.loads(position.get("features_json") or "{}")
        factor = D(features.get("contract_cash_multiplier", "1"), "-1")
        if factor <= 0:
            raise ValueError("Posición con factor monetario inválido")
        return factor

    @staticmethod
    def _position_spot_grid(position):
        spec = json.loads(position.get("features_json") or "{}").get("financial_contract")
        family = family_name(position["asset_class"])
        if not spec or spec.get("price_tick") is None or family not in SPOT_FAMILIES:
            return None
        contract = InstrumentContract(**spec)
        if contract.key != (position["symbol"], family,
                            position["market"], position["currency"], position["settlement"]):
            raise ValueError("SPOT_POSITION_PRICE_GRID_IDENTITY_MISMATCH")
        return contract

    def _position_versioned_cost_terms(self, position, *, connection=None):
        from rc6_performance.common import identity
        from rc6_performance.costs import VersionedPaperCostContract, is_local_merv_listing
        family = family_name(position["asset_class"])
        etf = family == "ETFS" or is_local_merv_listing(family, position.get("currency"),
                symbol=position.get("symbol"), market=position.get("market"), settlement=position.get("settlement"))
        iol_spot = (position.get("currency_source") == "IOL_REST"
                    and family in {"ACCIONES", "CEDEARS", "OPCIONES"})
        if not (etf or iol_spot):
            return None
        if connection is None:
            with closing(self.store.connect()) as c, c:
                return self._position_versioned_cost_terms(position, connection=c)
        row = connection.execute("SELECT features_json FROM paper_learning_samples WHERE paper_id=?",
                                 (position["paper_id"],)).fetchone()
        try:
            position_economics = json.loads(position["features_json"] or "{}").get("economics") or {}
            sample = json.loads(row[0]) if row else {}
            sample_economics = sample.get("economics") or {}
            contracts = [(e.get("cost_contract") or {}) for e in (position_economics, sample_economics)]
            if not any(cost.get("family") == "ETFS" or cost.get("schema_version") == 2 for cost in contracts):
                return None  # Historical position priced with the original ledger schedule.
            frozen = self.store.financial_admission_snapshot(connection,
                sample.get("financial_admission_snapshot_key"),
                sample.get("financial_admission_snapshot_sha256"), paper_id=position["paper_id"])
            economics = frozen["inputs_used"]["economics"]
            policy = VersionedPaperCostContract.from_diagnostic(economics["cost_contract"])
            opened_at = position["opened_at"]
            remaining = decimal_value(position["quantity"], "cantidad remanente", positive=True)
            quantity = decimal_value(position.get("original_quantity", remaining), "cantidad original", positive=True)
            entry = decimal_value(position["entry_price"], "precio original", positive=True)
            entry_notional = entry * quantity * self._position_multiplier(position)
            entry_cost = policy.leg_cost(entry_notional, decision_at=opened_at)
            buys = connection.execute("SELECT quantity,price,costs,filled_at,source FROM paper_fills "
                "WHERE paper_id=? AND side='BUY_SIMULATED'", (position["paper_id"],)).fetchall()
            actual_buy = tuple(decimal_value(value, "fill de compra") for value in buys[0][:3]) if len(buys) == 1 else None
            instrument = position["symbol"], family, position["market"], position["currency"], position["settlement"]
            if (policy.family != ("ETFS" if etf else family) or policy.currency != position["currency"]
                    or (policy.market_data_identity is not None and (
                        policy.market_data_identity != instrument or position["currency_source"] != "IOL_REST"))
                    or (iol_spot and not etf and policy.market_data_identity is None)
                    or identity(frozen["quote_used"]) != identity(position)
                    or utc_microseconds(frozen["admission_at"]) != utc_microseconds(opened_at)
                    or economics != position_economics or economics != sample_economics
                    or type(economics["intraday_rebate_eligible"]) is not bool
                    or (etf and (D(economics["sized_quantity"]) != quantity
                        or D(economics["entry_notional"]) != entry_notional
                        or D(economics["entry_cost"]) != entry_cost))
                    or (remaining == quantity and decimal_value(position["entry_cost"], "costo original") != entry_cost)
                    or actual_buy != (quantity, entry, entry_cost)
                    or buys[0][4] != SOURCE or utc_microseconds(buys[0][3]) != utc_microseconds(opened_at)):
                raise ValueError("PAPER position fee evidence mismatch")
            return policy, economics["intraday_rebate_eligible"]
        except (ValueError, AttributeError, KeyError, TypeError, ArithmeticError) as exc:
            raise ValueError("PAPER_ETF_COST_RECEIPT_INVALID" if etf else "PAPER_IOL_COST_RECEIPT_INVALID") from exc

    def _position_exit_fee_reserve(self, position, price, quantity, *, at, connection=None):
        family = family_name(position["asset_class"])
        if family in {"BONOS", "LETRAS", "OBLIGACIONES"} and position.get("currency_source") == "IOL_REST":
            from rc6_iol_public_secondary_cost_model import forward_date
            if forward_date(at):
                from bs_instrument_contracts import contract_from_metadata
                from rc6_fixed_income_paper_market_sale import _frozen_sale_cost
                if connection is None:
                    with closing(self.store.connect()) as c, c:
                        return self._position_exit_fee_reserve(position, price, quantity, at=at, connection=c)
                # Reconciled FI partial lots carry residual quantity/entry cost.
                # The immutable BUY receipt belongs to the original lot.
                root = position
                if (position.get("original_quantity") is not None
                        and D(position["original_quantity"]) != D(position["quantity"])):
                    root = connection.execute("SELECT * FROM paper_positions WHERE paper_id=?",
                                              (position["paper_id"],)).fetchone()
                    if root is None:
                        raise ValueError("FI_NATIVE_SALE_FROZEN_COST_RECEIPT_INVALID")
                try:
                    contract = contract_from_metadata(root["symbol"], family,
                        json.loads(root["features_json"])["financial_contract"])
                except (ValueError, TypeError, AttributeError, KeyError) as exc:
                    raise ValueError("FI_NATIVE_SALE_FROZEN_COST_RECEIPT_INVALID") from exc
                policy = _frozen_sale_cost(self.store, connection, root, contract, None, at, native_iol=True)
                # The caller already converts the quoted price to cash units.
                return policy.leg_cost(price * quantity, decision_at=at)
        terms = self._position_versioned_cost_terms(position, connection=connection)
        if terms is not None:
            return terms[0].leg_cost(price * quantity, decision_at=at)
        return self._cost(price, quantity, position["asset_class"], currency=position.get("currency"))

    def _spot_fill_price(self, price, *, side, contract=None, at=None):
        raw = price * (1 + self.slippage if side == "BUY" else 1 - self.slippage)
        if contract is None or contract.price_tick is None or contract.family not in SPOT_FAMILIES:
            return raw.quantize(Decimal("0.0001"))
        terms = contract.execution_price_terms()
        decision = utc_microseconds(at)
        if any(terms[clock] and utc_microseconds(terms[clock]) > decision for clock in ("known_at", "effective_at")):
            raise ValueError("SPOT_EXECUTION_GRID_NOT_KNOWN_OR_EFFECTIVE")
        return contract.executable_fill(raw, side=side)

    def _positions_at(self, at, connection):
        """Estado económico en la fecha consultada, sin paginar el ledger."""
        return spot_ledger.positions_at(connection,at)

    @staticmethod
    def _fi_position_at(connection, position, at):
        """Reconciled FI events when a PAPER lot exists; never invent them."""
        if family_name(position['asset_class']) not in {'BONOS', 'LETRAS', 'OBLIGACIONES'}:
            return None
        from rc6_fixed_income_portfolio_bridge import position_at
        return position_at(connection, position['paper_id'], at)

    @staticmethod
    def _fi_valuation_at(connection, position, at, mark):
        """A full FI lot validation and valuation in one walk; None means no lot."""
        if family_name(position['asset_class']) not in {'BONOS', 'LETRAS', 'OBLIGACIONES'}:
            return None
        from rc6_fixed_income_portfolio_bridge import valuation_at
        return valuation_at(connection, position['paper_id'], at, mark)

    def _cash(self, as_of=None, currency="ARS", *, connection=None, for_execution=False):
        """Caja disponible por moneda; no incluye ventas aún sin liquidar."""
        at = aware_datetime(as_of or (self.clock_fn() if self.clock_fn else now_iso()))
        currency = cash_currency(currency)
        if connection is None:
            with closing(self.store.connect()) as c, c:
                c.execute('BEGIN')
                return self._cash(at, currency, connection=c, for_execution=for_execution)
        if for_execution:
            # Consultar el pasado es válido; gastar después de retroceder el
            # reloj sobre movimientos ya registrados no lo es.
            for table, fields in (('paper_positions',('opened_at','closed_at')),
                                  ('paper_cauciones',('opened_at','settled_at'))):
                for row in connection.execute('SELECT '+','.join(fields)+' FROM '+table+' WHERE currency=?',(currency,)):
                    if any(value and utc_microseconds(value)>utc_microseconds(at) for value in row):
                        raise ValueError('CASH_CLOCK_ROLLBACK')
            if connection.execute('''SELECT 1 FROM sqlite_master WHERE type='table'
                    AND name='paper_caucion_admin_cancellations' ''').fetchone():
                if connection.execute('''SELECT 1 FROM paper_caucion_admin_cancellations a
                    JOIN paper_cauciones p USING(paper_id)
                    WHERE p.currency=? AND rc6_instant_us(a.cancelled_at)>rc6_instant_us(?) LIMIT 1''',
                    (currency, at.isoformat())).fetchone():
                    raise ValueError('CASH_CLOCK_ROLLBACK')
            if connection.execute("""SELECT 1
                FROM paper_family_lifecycle_events e
                JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id
                WHERE e.family IN ('FUTUROS','FCI') AND l.currency=?
                  AND rc6_instant_us(e.occurred_at)>rc6_instant_us(?) LIMIT 1""",
                (currency,at.isoformat())).fetchone():
                raise ValueError('CASH_CLOCK_ROLLBACK')
            if connection.execute("""SELECT 1 FROM paper_spot_sales s JOIN paper_fills f ON f.id=s.fill_id
                JOIN paper_positions p ON p.paper_id=s.paper_id
                WHERE p.currency=? AND rc6_instant_us(f.filled_at)>rc6_instant_us(?) LIMIT 1""",
                (currency,at.isoformat())).fetchone():
                raise ValueError('CASH_CLOCK_ROLLBACK')
            # No spendable PAPER cash may be reconstructed by rewinding across
            # an economic coupon or amortization booking in this currency.
            if connection.execute("""SELECT 1 FROM paper_fi_cash_entries
                WHERE currency=? AND rc6_instant_us(booked_at)>rc6_instant_us(?)
                LIMIT 1""", (currency, at.isoformat())).fetchone():
                raise ValueError('CASH_CLOCK_ROLLBACK')
            if connection.execute("""SELECT 1 FROM paper_fi_native_sales s JOIN paper_positions p USING(paper_id)
                WHERE p.currency=? AND rc6_instant_us(s.applied_at)>rc6_instant_us(?) LIMIT 1""",
                (currency, at.isoformat())).fetchone():
                raise ValueError('CASH_CLOCK_ROLLBACK')
        opened, closed = self._positions_at(at, connection)
        cash, _ = self._cash_and_pending_from_positions(connection, at, (currency,), opened, closed)[currency]
        return cash

    def _cash_and_pending_from_positions(self, connection, at, currencies, opened, closed,
                                         *, caucion_cash=None):
        """Project immutable sales and FI payouts once within this ledger cut."""
        from rc6_fixed_income_portfolio_bridge import cash_effects_checked
        units = tuple(cash_currency(unit) for unit in currencies)
        payouts = cash_effects_checked(connection, units, at)
        sales = sale_balances(connection, at, units)
        return {unit: self._reconciled_balance(connection, at, unit, opened, closed,
                                               payouts[unit], *sales[unit],
                                               caucion_cash=None if caucion_cash is None else caucion_cash[unit])
                for unit in units}

    def _reconciled_balance(self, connection, at, currency, opened, closed,
                            fixed_income, native_proceeds, receivable, *, caucion_cash=None):
        from rc6_fixed_income_paper_market_sale import REASON as fi_sale_reason
        native_sale_roots = connection.execute("""SELECT * FROM paper_positions
            WHERE currency=? AND paper_id IN (SELECT paper_id FROM paper_fi_native_sales)""", (currency,)).fetchall()
        native_sale_ids = {row['paper_id'] for row in native_sale_roots}
        realized = sum((decimal_value(p['net_pnl'],'PnL cerrado') for p in closed
                        if p['currency']==currency and
                        p.get('close_reason') not in ('FI_NATIVE_MATURITY_REVIEWED', fi_sale_reason)), ZERO)
        committed = sum((decimal_value(p['entry_price'],'precio',positive=True) *
                         decimal_value(p['quantity'],'cantidad',positive=True) * self._position_multiplier(p) +
                         decimal_value(p['entry_cost'],'costo',nonnegative=True)
                         for p in opened + [p for p in closed if
                             p.get('close_reason') == 'FI_NATIVE_MATURITY_REVIEWED']
                         if p['currency']==currency and p['paper_id'] not in native_sale_ids), ZERO)
        committed += sum((decimal_value(row['entry_price'],'FI entry',positive=True) *
                          decimal_value(row['quantity'],'FI original VN',positive=True) *
                          self._position_multiplier(dict(row)) +
                          decimal_value(row['entry_cost'],'FI entry fee',nonnegative=True)
                          for row in native_sale_roots if aware_datetime(row['opened_at']) <= at), ZERO)
        from rc6_paper_family_lifecycle import future_cash_effect, fund_cash_effect
        futures = future_cash_effect(self.store, currency, at, connection=connection)
        funds = fund_cash_effect(self.store, currency, at, connection=connection)
        if caucion_cash is None:
            caucion_cash = self.cauciones.cash_effect(currency, at, connection=connection)
        # Preserve the original full spot BUY commitment above. FI principal
        # repayments and coupons are credited exactly once in payout currency,
        # after immutable receipt/lot reconciliation, never via implicit FX.
        gross = (self.initial_balances[currency] + realized - committed
                 + caucion_cash
                 + futures + funds + fixed_income + native_proceeds)
        return gross - receivable, receivable

    def place_caucion(self, offer, principal, request_id, as_of=None, *, reserve="0"):
        """Colocación PAPER explícita; no coloca órdenes reales ni elige plazo."""
        return self.cauciones.place(
            offer, principal, request_id, self.clock_fn() if self.clock_fn else as_of or now_iso(),
            lambda currency, at, c: self._cash(as_of=at, currency=currency, connection=c, for_execution=True),
            reserve=D(reserve, "-1"), participation=self.participation,
            admission=(lambda c, currency, at, fees: self.daily_risk.projected_admission_error(currency,at,fees,connection=c))
                      if self.daily_risk else None)

    def place_caucion_from_evidence(self, identity, principal, request_id, as_of=None, *, reserve="0"):
        """Explicit PAPER operation through the existing caucion lifecycle.

        Does not choose allocation, discover primary identities or send orders.
        The generic spot candidate gate cannot certify a caucion offer.
        """
        from rc6_contract_bridge import caucion_offer_from_evidence
        from bs_instrument_contracts import aware_datetime
        at = self.clock_fn() if self.clock_fn else as_of or now_iso()
        keys = ("ticker","instrument_type","market","currency","settlement")
        with self.store.connect() as c:
            rows = c.execute("SELECT * FROM financial_instrument_catalog WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?",
                tuple(identity.get(k) for k in keys)).fetchall()
        if len(rows) != 1:
            raise ValueError("PPI_PRIMARY_IDENTITY_NOT_UNIQUE")
        primary = dict(rows[0])
        primary["raw"] = json.loads(primary.pop("metadata_json"))
        from cp_contract_evidence_v2_hf6 import current_records
        records = [r for r in current_records(
            self.store, family="CAUCIONES", ticker=primary["ticker"],
            currency=primary["currency"], settlement=primary["settlement"])
                   if r["market"] == primary["market"]]
        with self.store.connect() as c:
            pending = c.execute("SELECT 1 FROM contract_evidence_v2_changes WHERE family=? AND ticker=? AND market=? AND currency=? AND settlement=? AND status='CHANGED_REVIEW_REQUIRED' LIMIT 1",
                ("CAUCIONES",primary["ticker"],primary["market"],primary["currency"],primary["settlement"])).fetchone()
        if pending:
            raise ValueError("CAUCION_CHANGE_REVIEW_REQUIRED")
        offer = caucion_offer_from_evidence(records,primary,now=aware_datetime(at))
        return self.place_caucion(offer,principal,request_id,as_of=at,reserve=reserve)

    def settle_cauciones(self, as_of=None):
        return self.cauciones.settle_due(as_of or now_iso())

    def allocate_caucion(self, offers, policy, request_id, as_of=None):
        """Selecciona y coloca sólo en PAPER con presupuesto/política explícitos."""
        from ca_caucion_allocator import allocate
        return allocate(self,offers,policy,request_id,as_of=as_of)

    def allocate_conservative_caucion(self, offers, window, request_id, as_of=None):
        """Perfil ARS delegado; ventana/ofertas reales todavía deben validarse."""
        from ce_caucion_treasury import allocate_conservative
        return allocate_conservative(self,offers,window,request_id,as_of=as_of)

    def threshold(self, as_of=None):
        # Congelado por versión. PAPER observa resultados; no auto-promueve
        # parámetros a partir de una muestra corta y procíclica. La lectura
        # conserva la validación de integridad del ledger antes de exponerlo
        # al aprendizaje, aunque su win rate ya no cambie el umbral.
        self.store.recent_closed(20, strategy_version=STRATEGY_VERSION,
                                 closed_before=as_of)
        return self.score_threshold

    def _entry_signal_inputs(self, values, q, at, *, momentum=None, spread=None):
        """Freeze the exact factual vector; SHADOW never rereads it later."""
        observations = getattr(values, "observations", [])
        exact = (len(observations) == len(values)
                 and [item["price"] for item in observations] == [str(v) for v in values])
        result = {"schema": "rc6.native-entry-signal-input.v1",
                  "price_samples": [dict(item) for item in observations] if exact else [],
                  "price_sample_status": "NATIVE_EXACT_VECTOR" if exact else "NO_VERIFICADO",
                  "samples": len(values), "signal_window_minutes": self.signal_window_minutes,
                  "available_at": aware_datetime(at).isoformat(),
                  "source": ("IOL_NATIVE_DISTINCT_TRADES; exact factual signal_prices query"
                             if _iol_spot_signal(q)
                             else "PPI_NATIVE_DISTINCT_TRADES; exact factual signal_prices query"),
                  "temporal_contract": {
                      "schema": "rc6.event-signal-contract.v1", "version": "main-events-safety-v2",
                      "sample_kind": "DISTINCT_SOURCE_EVENTS", "short_event_count": 3,
                      "long_event_count": min(8, len(values)), "minimum_samples": self.signal_min_samples,
                      "lookback_limit_minutes": self.signal_window_minutes,
                      "bar_duration_seconds": None,
                      "observed_span_seconds": ((aware_datetime(observations[-1]["source_at"]) -
                         aware_datetime(observations[0]["source_at"])).total_seconds() if exact and len(observations)>1 else None),
                      "strategy_validation": "PAPER_HYPOTHESIS; OOS_EDGE_NO_VERIFICADO"},
                  "eod_at": None, "eod_reason": "EOD_POLICY_UNAVAILABLE"}
        if q.asset_class == "FUTUROS" and q.metadata_source == "A3_VISOR_SEQUENCED":
            result["source"] = "A3_VISOR_SEQUENCED; exact factual signal_prices query"
        if momentum is not None:
            result["momentum"] = str(momentum)
        if spread is not None:
            result["spread"] = str(spread)
        result['temporal_contract'].update(self._signal_temporal_check(values, q, at))
        selection = getattr(values, "vector_selection", None)
        if selection:
            result["temporal_contract"]["vector_selection"] = selection
        local = aware_datetime(at).astimezone(TZ)
        if q.asset_class == "FUTUROS" and q.contract is not None:
            from rc6_a3_future_contract_policy import PAPER_CLOSE, PAPER_EXIT_MINUTES
            deadline = datetime.combine(local.date(), PAPER_CLOSE, TZ) - timedelta(minutes=PAPER_EXIT_MINUTES)
            result.update(eod_at=min(deadline, aware_datetime(q.contract.expires_at)).isoformat(),
                          eod_reason="EXACT_DLR_PAPER_EXIT_POLICY",
                          cash_multiplier=str(q.contract.cash_multiplier))
            from rc6_a3_public_fee_diagnostic import diagnostic, native_forward
            if native_forward(q, at):
                result.update(fee_rate=None,
                              fee_provenance="IOL_PUBLIC_COMMISSION_COMPONENT_ONLY_A3_RIGHTS_FX_UNVERIFIED",
                              cost_model_scope="SHADOW_PARTIAL_NO_ENTRY_AUTHORITY",
                              fee_components=diagnostic())
            else:
                import au_fee_schedule
                result.update(fee_rate=str(au_fee_schedule.costo_por_tramo("FUTUROS")),
                              fee_provenance="PAPER_ESTIMATE:au_fee_schedule.costo_por_tramo:FUTUROS",
                              cost_model_scope="PAPER_ESTIMATE_NOT_BROKER_TERMS")
        elif (self.session_policy is not None and getattr(self.session_policy, "close_at_eod", False)
              and callable(getattr(self.session_policy, "bounds", None))
              and isinstance(getattr(self.session_policy, "exit_minutes", None), int)):
            _, end = self.session_policy.bounds(at, q)
            result.update(eod_at=(end - timedelta(minutes=self.session_policy.exit_minutes)).isoformat(),
                          eod_reason="NATIVE_PAPER_SESSION_POLICY")
        return result

    def _signal_temporal_check(self, values, q, at):
        """Safety floor on the actual SMA vector, not a claim of minute bars.

        One minute per interval is a conservative PAPER observation floor.
        The90m window remains only a maximum lookback. No score, quote/exit
        freshness, provider contract or economic-edge claim changes here.
        """
        observations = getattr(values, 'observations', [])
        used = min(8, len(values))
        result = {'safety_policy': 'PAPER_EVENT_COVERAGE_60S_V1',
                  'safety_floor_seconds_per_interval': 60,
                  'minimum_span_seconds': max(0, used-1)*60,
                  'maximum_gap_seconds': self.trade_max_age_seconds,
                  'scored_event_count': used, 'temporal_ready': False}
        if (used < 3 or len(observations) != len(values) or
                [r.get('price') for r in observations] != [str(v) for v in values]):
            return result | {'reason_code': 'SIGNAL_TEMPORAL_EVIDENCE_UNVERIFIED'}
        try:
            cutoff = aware_datetime(at)
            key = (q.symbol, q.asset_class, q.settlement, *q.monetary_identity())
            times = []
            for row in observations[-used:]:
                identity = tuple(row[k] for k in ('symbol','asset_class','settlement','currency','market'))
                source = aware_datetime(row['source_at'])
                known = aware_datetime(row['known_at'])
                received = aware_datetime(row['received_at'])
                if identity != key or not source <= received <= known <= cutoff:
                    raise ValueError('identity/clock')
                times.append(source)
            # A retraction must not turn the preceding trade into the terminal
            # event, even when that shorter vector already passes spacing.
            if q.asset_class == "FUTUROS" and q.metadata_source == "A3_VISOR_SEQUENCED":
                terminal = observations[-1]
                if (terminal["metadata_source"] != q.metadata_source or terminal["source"] != SOURCE
                        or terminal["visor_snapshot_matches"] is not True or q.last_kind != "TRADE"
                        or times[-1] != aware_datetime(q.trade_at) or values[-1] != q.last
                        or aware_datetime(terminal["received_at"]) != aware_datetime(q.observed_at)):
                    raise ValueError("A3 terminal trade")
            gaps = [(b-a).total_seconds() for a,b in zip(times,times[1:])]
            if any(g<=0 for g in gaps):
                raise ValueError('unordered events')
        except (KeyError, ValueError, TypeError):
            return result | {'reason_code':'SIGNAL_TEMPORAL_EVIDENCE_UNVERIFIED'}
        result.update(scored_span_seconds=(times[-1]-times[0]).total_seconds(),
                      observed_maximum_gap_seconds=max(gaps))
        if result['scored_span_seconds'] < result['minimum_span_seconds']:
            return result | {'reason_code':'SIGNAL_EVENT_SPAN_INSUFFICIENT'}
        # A single old observation cannot pad an otherwise concentrated burst.
        if any(gap < 60 for gap in gaps):
            return result | {'reason_code':'SIGNAL_EVENT_INTERVAL_TOO_SHORT'}
        if max(gaps)>self.trade_max_age_seconds:
            return result | {'reason_code':'SIGNAL_EVENT_GAP_EXCESSIVE'}
        if not 0 <= (cutoff-times[-1]).total_seconds() <= self.trade_max_age_seconds:
            return result | {'reason_code':'SIGNAL_EVENT_SOURCE_STALE'}
        return result | {'temporal_ready':True,'reason_code':'SIGNAL_TEMPORAL_READY'}

    def _visor_selection_clocks(self, values, q, at):
        """Bind every candidate to the same reviewed DLR book and causal revision."""
        from rc6_futures_visor import CONTRACTS, SOURCE as visor_source

        if (q.metadata_source != visor_source or not q.contract or q.contract != CONTRACTS.get(q.symbol)
                or self._future_market_source_error(q, at)
                or q.time_error(at, require_trade=True, max_age_seconds=self.quote_max_age_seconds,
                                max_trade_age_seconds=self.trade_max_age_seconds)):
            return []
        cutoff = aware_datetime(at)
        earliest = max(cutoff - timedelta(minutes=self.signal_window_minutes),
                       aware_datetime(q.a3_book_evidence["subscribed_at"]))
        latest = aware_datetime(q.observed_at)
        previous_id, previous_received = 0, earliest
        clocks = []
        for row in values.observations:
            key = tuple(row[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
            source, received, known = (aware_datetime(row[k]) for k in ("source_at", "received_at", "known_at"))
            row_id = row["source_row_id"]
            if (key != q.contract.key or row["metadata_source"] != visor_source or row["source"] != SOURCE
                    or row["visor_snapshot_matches"] is not True
                    or type(row_id) is not int or row_id <= previous_id
                    or received < previous_received or not earliest <= source <= received == known <= latest):
                return []
            q.contract.price(row["price"], price_kind="TRADE")
            previous_id, previous_received = row_id, received
            clocks.append(source)
        if clocks[-1] != aware_datetime(q.trade_at) or previous_received != latest or values[-1] != q.last:
            return []
        return clocks

    def _signal_prices_for_scoring(self, values, q, at):
        from rc6_signal_contracts import spaced_event_indices

        temporal = self._signal_temporal_check(values, q, at)
        if temporal["reason_code"] not in {"SIGNAL_EVENT_SPAN_INSUFFICIENT", "SIGNAL_EVENT_INTERVAL_TOO_SHORT"}:
            return values, temporal

        # Keep the newest verified event, then choose older events by clock
        # alone from the same exact price vector. Use the original temporal
        # contract again before scoring the selected events.
        observations = values.observations
        try:
            if q.asset_class == "FUTUROS":
                clocks = self._visor_selection_clocks(values, q, at)
                policy = VISOR_SPACING_POLICY
            elif q.metadata_source == "IOL_REST":
                clocks = [aware_datetime(row["source_at"]) for row in observations]
                policy = "IOL_MINIMUM_EVENT_SPACING"
            else:
                return values, temporal
        except (KeyError, ValueError, TypeError, ArithmeticError, OverflowError):
            return values, temporal
        required = max(self.signal_min_samples, temporal["scored_event_count"])
        selection = spaced_event_indices(clocks, required,
            minimum_gap_seconds=temporal["safety_floor_seconds_per_interval"],
            maximum_gap_seconds=temporal["maximum_gap_seconds"])
        if not selection:
            return values, temporal

        spaced = NativeSignalPrices([values[index] for index in selection],
                                    [observations[index] for index in selection],
                                    vector_selection=policy)
        rechecked = self._signal_temporal_check(spaced, q, at)
        return (spaced, rechecked) if rechecked["temporal_ready"] else (values, temporal)

    def _equity_signal_prices_for_scoring(self, values, q, at, *, short_limit):
        """Retry only a truncated IOL vector that cannot satisfy the old clocks.

        Retain the exact original vector when any condition is unproven. The
        second read uses the same identity, source generation and as-of cutoff
        via signal_prices, no external provider traffic, and the existing
        bounded native event limit. It cannot replace any originally observed
        price or receipt: the complete original suffix must compare equal.
        """
        original, temporal = self._signal_prices_for_scoring(values, q, at)
        # A vector already accepted by the shared scorer never needs a retry.
        # Optional diagnostics may be absent on an accepted contract; only an
        # explicit not-ready result plus an eligible reason can enable the read.
        if (temporal.get("temporal_ready") is not False
                or q.metadata_source != "IOL_REST" or original is not values
                or temporal.get("reason_code") not in {
                    "SIGNAL_EVENT_SPAN_INSUFFICIENT", "SIGNAL_EVENT_INTERVAL_TOO_SHORT"}
                or len(values) != short_limit or short_limit >= NATIVE_SIGNAL_FALLBACK_TRADE_LIMIT):
            return original, temporal
        # SPAN/INTERVAL are checked before GAP/STALE by the temporal guard.
        # An older local prefix cannot make the same terminal fresher or fill
        # a gap between the already observed distinct authoritative events.
        gap = temporal.get("observed_maximum_gap_seconds")
        if type(gap) not in (int, float) or not 0 < gap <= self.trade_max_age_seconds:
            return original, temporal

        def receipted_vector(vector):
            observations = getattr(vector, "observations", None)
            required = {"symbol", "asset_class", "market", "currency", "settlement",
                        "price", "source_at", "received_at", "known_at"}
            return (isinstance(vector, NativeSignalPrices) and isinstance(observations, list)
                    and len(observations) == len(vector)
                    and all(isinstance(row, dict) and required <= row.keys()
                            and all(isinstance(row[field], str) and row[field] for field in required)
                            and row["price"] == str(price)
                            for row, price in zip(observations, vector)))

        if not receipted_vector(values):
            return original, temporal
        try:
            terminal_age = (aware_datetime(at) - aware_datetime(values.observations[-1]["source_at"])).total_seconds()
        except (KeyError, TypeError, ValueError, ArithmeticError, OverflowError):
            return original, temporal
        if not 0 <= terminal_age <= self.trade_max_age_seconds:
            return original, temporal
        try:
            history = self.store.signal_prices(q, at, limit=NATIVE_SIGNAL_FALLBACK_TRADE_LIMIT,
                                              window_minutes=self.signal_window_minutes,
                                              read_budget_seconds=IOL_SPOT_HISTORY_READ_BUDGET_SECONDS)
        except (sqlite3.Error, OSError, ValueError):
            # A failed optional local read never changes the prior HOLD.
            return original, {**temporal, "bounded_history_read": "NO_VERIFICADO"}
        if (not isinstance(history, NativeSignalPrices)
                or not short_limit < len(history) <= NATIVE_SIGNAL_FALLBACK_TRADE_LIMIT
                or not receipted_vector(history)
                or history[-short_limit:] != list(values)
                or history.observations[-short_limit:] != values.observations):
            return original, temporal
        candidate, checked = self._signal_prices_for_scoring(history, q, at)
        if (checked.get("temporal_ready") is not True or not isinstance(candidate, NativeSignalPrices)
                or candidate.vector_selection != "IOL_MINIMUM_EVENT_SPACING"):
            return original, temporal
        candidate.vector_selection = IOL_SPOT_HISTORY_SPACING_POLICY
        return candidate, checked

    def _option_underlying_evidence(self, q, at, *, diagnostics=None):
        """Read one exact underlying from the active provider's PAPER book.

        An option ticker/underlying name cannot choose a currency, market or
        settlement on its own. Only a *unique*, READY exact identity whose
        most recent native quote remains fresh may feed an option signal.
        This method does not call PPI/IOL, rewrite the catalog or grant entry.
        """
        audit = diagnostics if diagnostics is not None else {}
        audit.pop("opening_block_reason_code", None)
        audit.update(status="UNDERLYING_CONTRACT_MISSING", entry_authority=False)
        if q.contract is None or not q.contract.underlying:
            return None
        from rc6_option_paper_strategy import UnderlyingEvidence, UnderlyingTrade, iol_underlying_identity
        from rc6_paper_admission_gate import iol_market_quote_reason
        from rc6_paper_runtime_safety import runtime_admission_context
        from rc6_byma_option_reference import (
            OPTION_LOT_BY_UNDERLYING_FAMILY, BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT)
        runtime_book, safety_error = runtime_admission_context(self.store)
        if safety_error:
            audit["status"] = "UNDERLYING_RUNTIME_UNVERIFIED"
            return None
        iol = os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST"
        if iol and iol_market_quote_reason(q, aware_datetime(at)):
            audit["status"] = "OPTION_IOL_QUOTE_UNVERIFIED"
            return None
        iol_generation = q.iol_trade_evidence["gateway_generation"] if iol else None
        # Only the immediate parent can qualify for runtime admission.
        # IOL's distinct T+1 book may support a labelled SHADOW trend.
        settlement = BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT if runtime_book else None
        observe_t1 = runtime_book and iol
        observation_only = False
        audit.update(symbol=q.contract.underlying, market="BYMA", currency="ARS",
                     required_settlement=settlement, status="UNDERLYING_RECEIPT_UNVERIFIED")
        try:
            with self.store.connect() as c:
                matches = c.execute("""SELECT f.ticker, f.instrument_type, f.market,
                        f.currency, f.settlement
                    FROM financial_instrument_catalog f
                    JOIN candidate_identity_v2 ci USING
                        (ticker, instrument_type, market, currency, settlement)
                    WHERE f.ticker=? AND f.instrument_type IN ('ACCIONES','CEDEARS')
                      AND f.market='BYMA' AND f.currency='ARS'
                      AND (? IS NULL OR f.settlement=? OR (? AND f.settlement='A-24HS'))
                      AND f.status='AVAILABLE' AND f.capability='READY_PAPER_SPOT'
                      AND ci.status='AVAILABLE' AND (ci.can_simulate=1 OR ?)
                    LIMIT 8""", (q.contract.underlying, settlement, settlement, observe_t1, iol)).fetchall()
            audit["catalog_matches"] = len(matches)
            if observe_t1 and matches:
                parent = iol_underlying_identity(q.contract.underlying, matches)
                if not parent or len(matches) == 8:
                    audit["status"] = "UNDERLYING_IDENTITY_AMBIGUOUS"
                    return None
                observation_only = parent[4] != settlement
                audit.update(observation_only=observation_only, identity=list(parent))
                if observation_only:
                    from bu_instrument_catalog import iol_spot_catalog
                    # Never use an unavailable, paused, ambiguous or non-PPI
                    # variant as a reference via an incidental DB join.
                    if (q.contract.cash_multiplier != Decimal(OPTION_LOT_BY_UNDERLYING_FAMILY[parent[1]])
                            or parent not in iol_spot_catalog(self.store, now=aware_datetime(at), identity=parent)):
                        audit["status"] = "UNDERLYING_REFERENCE_UNVERIFIED"
                        return None
                matches = [parent]
            if not matches or iol and len(matches) != 1:
                audit["status"] = "UNDERLYING_IDENTITY_AMBIGUOUS" if matches else "UNDERLYING_IDENTITY_MISSING"
                return None
            fresh = []
            for row in matches:
                entry = dict(zip(("symbol", "asset_class", "market", "currency",
                                  "settlement"), row))
                if len(matches) == 1:
                    audit["identity"] = list(row)
                underlying = self.store.latest_quote(entry)
                if underlying is None:
                    audit["status"] = "UNDERLYING_BOOK_MISSING"
                    continue
                if underlying.opening_block_reason:
                    # The option remains HOLD. Preserve only a known internal
                    # cause code, never the free text of a provider/catalog.
                    from rc6_option_paper_strategy import underlying_opening_reason_code
                    audit["status"] = "UNDERLYING_OPENING_BLOCKED"
                    if len(matches) == 1:
                        audit["opening_block_reason_code"] = underlying_opening_reason_code(
                            underlying.opening_block_reason)
                    continue
                if underlying.time_error(at, require_trade=True,
                                         max_age_seconds=self.quote_max_age_seconds,
                                         max_trade_age_seconds=self.quote_max_age_seconds):
                    audit["status"] = "UNDERLYING_CLOCK_INVALID"
                    continue
                if iol:
                    if iol_market_quote_reason(underlying, aware_datetime(at)):
                        audit["status"] = "UNDERLYING_IOL_QUOTE_UNVERIFIED"
                        continue
                    if underlying.iol_trade_evidence.get("gateway_generation") != iol_generation:
                        audit["status"] = "UNDERLYING_GENERATION_MISMATCH"
                        continue
                elif not str(underlying.metadata_source or "").startswith("PPI_CATALOG:"):
                    audit["status"] = "UNDERLYING_ORIGIN_UNVERIFIED"
                    continue
                fresh.append(underlying)
            if len(fresh) != 1:
                if len(matches) > 1:
                    audit["status"] = "UNDERLYING_FRESH_IDENTITY_NOT_UNIQUE"
                return None
            underlying = fresh[0]
            audit["status"] = "UNDERLYING_SIGNALS_UNVERIFIED"
            # IOL can publish several distinct prints per minute. Truncating at
            # twenty prints before spacing can hide a complete 8-minute signal.
            # The indexed time window, not the feed's message rate, bounds it.
            source_prices = self.store.signal_prices(
                underlying, at, limit=float("inf") if iol else 20, window_minutes=20)
            records = getattr(source_prices, "observations", ())
            if len(records) != len(source_prices):
                return None
            audit["available_trades"] = len(records)
            if iol and len(records) >= 8:
                from rc6_signal_contracts import spaced_event_indices
                selected = spaced_event_indices(
                    [aware_datetime(event["source_at"]) for event in records], 8,
                    minimum_gap_seconds=60, maximum_gap_seconds=20 * 60)
                if not selected:
                    audit["status"] = "UNDERLYING_TRADE_SPACING_INCOMPLETE"
                    return None
                records = [records[index] for index in selected]
            audit["sample_count"] = len(records)
            if not records:
                audit["status"] = "UNDERLYING_TRADE_HISTORY_MISSING"
                return None
            # Recheck the persisted provenance and concurrent revisions of
            # every sample before issuing the specialized underlying receipt.
            ids = tuple(record.get("source_row_id") for record in records)
            if (not ids or len(ids) > 20 or len(set(ids)) != len(ids) or
                    any(type(value) is not int or value < 1 for value in ids)):
                return None
            slots = ",".join("?" for _ in ids)
            with self.store.connect() as c:
                from rc6_signal_contracts import register_exact_time
                register_exact_time(c)
                proofs = c.execute(f"""SELECT id,source,symbol,asset_class,
                    market,currency,settlement,last,trade_at,observed_at,
                    last_kind,metadata_source,opening_block_reason,iol_trade_evidence
                    FROM market_snapshots WHERE id IN ({slots})""", ids).fetchall()
                # Catch revisions written after signal_prices() released its
                # snapshot, including a provider tombstone for the same instant.
                revisions = c.execute(f"""SELECT MAX(id),rc6_instant_us(trade_at)
                    FROM market_snapshots
                    WHERE symbol=? AND asset_class=? AND market=? AND currency=?
                      AND settlement=? AND trade_at IS NOT NULL
                      AND rc6_instant_us(trade_at) IN ({slots})
                      AND rc6_instant_us(observed_at)<=rc6_instant_us(?)
                    GROUP BY rc6_instant_us(trade_at)""",
                    (underlying.symbol, underlying.asset_class,
                     underlying.market, underlying.currency,
                     underlying.settlement,
                     *(utc_microseconds(event["source_at"]) for event in records),
                     aware_datetime(at).isoformat())).fetchall()
            proofs_by_id = {row[0]: row for row in proofs}
            audit["status"] = "UNDERLYING_SAMPLE_PROVENANCE_INVALID"
            if len(proofs_by_id) != len(ids) or len(revisions) != len(ids):
                return None
            newest_for_instant = {instant: row_id for row_id, instant in revisions}
            identity = (underlying.symbol, underlying.asset_class,
                        underlying.market, underlying.currency, underlying.settlement)
            for event in records:
                row = proofs_by_id[event["source_row_id"]]
                origin = row[11]
                if (row[1] != SOURCE or tuple(row[2:7]) != identity or
                        newest_for_instant.get(utc_microseconds(event["source_at"])) != row[0] or
                        row[10] != "TRADE" or row[12] or
                        not isinstance(origin, str) or
                        row[8] != event["source_at"] or
                        row[9] != event["received_at"] or
                        D(row[7]) != D(event["price"])):
                    return None
                if iol:
                    sample = json.loads(row[13] or "{}")
                    if (origin != "IOL_REST" or sample.get("identity") != list(identity)
                            or sample.get("gateway_generation") != iol_generation
                            or aware_datetime(sample.get("trade_at")) != aware_datetime(row[8])
                            or not aware_datetime(row[8]) <= aware_datetime(sample.get("received_at")) <=
                                aware_datetime(sample.get("quote_received_at")) <= aware_datetime(row[9])
                            or D(sample.get("price")) != D(row[7])):
                        return None
                elif not origin.startswith("PPI_CATALOG:") or not origin[len("PPI_CATALOG:"):].strip():
                    return None
            trades = tuple(UnderlyingTrade(
                price=record["price"], traded_at=record["source_at"],
                received_at=record["received_at"])
                for record in records)
            audit.update(status="UNDERLYING_SAMPLE_RECEIPT", sample_ids=list(ids),
                         identity=list(identity))
            return UnderlyingEvidence(
                symbol=underlying.symbol, family=underlying.asset_class,
                market=underlying.market, currency=underlying.currency,
                settlement=underlying.settlement, bid=underlying.bid,
                ask=underlying.ask, bid_size=underlying.bid_size,
                ask_size=underlying.ask_size, book_at=underlying.book_at,
                received_at=underlying.observed_at,
                metadata_source=underlying.metadata_source, trades=trades,
                observation_only=observation_only)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
            return None

    def _decide_option(self, q, at):
        """Independent long-option candidate, followed by native PAPER gates."""
        try:
            from rc6_option_paper_strategy import evaluate_option_entry
            currency, _ = q.monetary_identity()
            capital, _ = self._risk_capital(currency)
            receipt = {}
            result = evaluate_option_entry(
                q, decision_at=at,
                underlying_evidence=self._option_underlying_evidence(q, at, diagnostics=receipt),
                available_cash=self._cash(as_of=at, currency=currency),
                risk_budget=capital * self.risk_pct,
                max_position_notional=capital * self.max_position_pct,
            )
            features = dict(result.features)
            features.update(family="OPCIONES", underlying_receipt=receipt, signal_ready=result.action == "BUY",
                            paper_candidate_only=True)
            if (result.reason == "OPTION_UNDERLYING_EVIDENCE_MISSING" and q.metadata_source == "IOL_REST"
                    and receipt.get("required_settlement") and receipt.get("status", "").startswith("UNDERLYING_")):
                # Preserve the actual first veto for both decisions and
                # scanner-only observations, including a missing parent book.
                reason = "OPTION_" + receipt["status"]
                features.update(reason_code=reason, evidence_reason=result.reason)
                return "HOLD", ZERO, reason, features
            return result.action, result.score, result.reason, features
        except (ImportError, sqlite3.Error, OSError, ValueError, TypeError,
                ArithmeticError, AttributeError) as exc:
            return ("HOLD", ZERO, "OPTION_PAPER_INPUTS_UNAVAILABLE",
                    {"samples": 0, "family": "OPCIONES", "signal_ready": False,
                     "reason_code": "OPTION_PAPER_INPUTS_UNAVAILABLE",
                     "error_type": type(exc).__name__})

    def _decide_fixed_income(self, q, at):
        """Fixed income must never inherit the equity momentum strategy."""
        from rc6_fixed_income_runtime import FixedIncomeEvidenceError
        try:
            from rc6_fixed_income_paper_strategy import decide_fixed_income
            # Load once: a rotating receipt cannot give the admission adapter
            # different bytes from those reported in this decision evidence.
            # Preserve the adapter's separate native-event-exit capability gate.
            from types import SimpleNamespace
            context, inputs = self, None
            producer = getattr(self.store, "fixed_income_strategy_inputs", None)
            if callable(producer):
                if os.getenv("PAPER_FI_PROPOSAL_POLICY", "LEGACY") != "LEGACY":
                    inputs = producer(q, at, proposal_broker=self)
                else:
                    inputs = producer(q, at)
                context = SimpleNamespace(
                    store=SimpleNamespace(fixed_income_strategy_inputs=lambda *_: inputs),
                    fixed_income_native_exit_authorized=getattr(
                        self, "fixed_income_native_exit_authorized", None))
            action, score, reason, features = decide_fixed_income(q, context, at)
            if (action not in {"HOLD", "BUY"} or not isinstance(score, Decimal)
                    or not isinstance(features, dict)):
                raise ValueError("FI_STRATEGY_RESULT_INVALID")
            if isinstance(inputs, dict) and "runtime_evidence" in inputs:
                features["fixed_income_runtime_evidence"] = inputs["runtime_evidence"]
            if action == "HOLD":
                # Preserve the historical no-equity-fallback contract while
                # surfacing the exact new source/OOS/exit-plan blocker.
                features.setdefault("reason_codes", [
                    "SPECIALIZED_LIFECYCLE", "STRATEGY_NOT_VALIDATED"])
                reason = "STRATEGY_NOT_VALIDATED: " + str(reason)
            return action, score, reason, dict(features)
        except FixedIncomeEvidenceError as exc:
            code = str(exc)
            return ("HOLD", ZERO, "STRATEGY_NOT_VALIDATED: " + code,
                    {"samples": 0, "family": q.asset_class, "signal_ready": False,
                     "reason_code": code, "entry_authority": False,
                     "paper_only": True, "real_routes_used": [],
                     "reason_codes": ["SPECIALIZED_LIFECYCLE", "STRATEGY_NOT_VALIDATED"]})
        except (ImportError, sqlite3.Error, OSError, ValueError, TypeError,
                ArithmeticError, AttributeError) as exc:
            return ("HOLD", ZERO, "STRATEGY_NOT_VALIDATED: FI_PAPER_INPUTS_UNAVAILABLE",
                    {"samples": 0, "family": q.asset_class, "signal_ready": False,
                     "reason_code": "FI_PAPER_INPUTS_UNAVAILABLE",
                     "reason_codes": ["SPECIALIZED_LIFECYCLE", "STRATEGY_NOT_VALIDATED"],
                     "error_type": type(exc).__name__})

    @staticmethod
    def _fixed_income_entry_plan(q, features):
        from rc6_fixed_income_event_ledger import NATIVE_MATURITY_MODE
        from rc6_fixed_income_paper_strategy import NATIVE_MARKET_EXIT_MODE, STRATEGY_IDS

        family = family_name(q.asset_class)
        if family not in STRATEGY_IDS:
            return None
        plan = features.get("fixed_income_exit_plan")
        from rc6_fixed_income_paper_model import SCHEMA as MODEL, STRATEGY_IDS as MODEL_STRATEGIES
        if features.get("paper_model") == MODEL and features.get("strategy") == MODEL_STRATEGIES[family]:
            return plan if isinstance(plan, dict) and plan.get("paper_model") == MODEL else {}
        mode = NATIVE_MATURITY_MODE if family == "LETRAS" else NATIVE_MARKET_EXIT_MODE
        if features.get("strategy") == STRATEGY_IDS[family]:
            return plan if isinstance(plan, dict) else {}
        if isinstance(plan, dict) and plan.get("mode") == mode:
            return plan
        return None

    @staticmethod
    def _fixed_income_maturity_ledger_available(connection):
        from rc6_fixed_income_native_exit import _table
        from rc6_fixed_income_portfolio_bridge import _required_schema
        _required_schema(connection)
        return _table(connection) and connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            ("paper_fi_native_redemption_reviews",)).fetchone() is not None

    def fixed_income_native_exit_authorized(self, q, plan, at, *, connection=None):
        """Bind the reviewed lot to the existing compatible PAPER exit owner."""
        from rc6_fixed_income_paper_strategy import native_market_exit_quantity, native_maturity_quantity

        try:
            if connection is None:
                with self.store.connect() as db:
                    return self.fixed_income_native_exit_authorized(q, plan, at, connection=db)
            state = connection.execute(
                "SELECT mode, real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if state is None or tuple(state) != (SOURCE, 0):
                return False
            from rc6_fixed_income_event_ledger import NATIVE_MATURITY_MODE
            if plan.get("mode") == NATIVE_MATURITY_MODE:
                native_maturity_quantity(q, plan, at)
                return self._fixed_income_maturity_ledger_available(connection)
            native_market_exit_quantity(q, plan, at)
            return self._fixed_income_market_exit_ready(connection, q, plan, at)
        except (OSError, sqlite3.Error, ValueError, TypeError, ArithmeticError, AttributeError, KeyError):
            return False

    def _fixed_income_market_exit_ready(self, connection, q, plan, at):
        from rc6_fixed_income_portfolio_bridge import _required_schema
        from rc6_fixed_income_sale_authority import market_sale_policy
        from rc6_fixed_income_sale_witness import refresh_scanner_exit_pin
        import rc6_paper_causal_decision_receipt as causal

        refresh_scanner_exit_pin()
        if not (causal._digest_or_none(causal.PINNED_RELEASE_SHA256)
                and causal._digest_or_none(causal.PINNED_DECISION_SIGNER_KEY_SHA256)):
            return False
        _required_schema(connection)
        tables = connection.execute("""SELECT count(*) FROM sqlite_master WHERE type='table'
            AND name IN ('paper_fi_native_sales', 'paper_fi_sale_witness_handoff',
                         'paper_causal_decision_freezes', 'paper_causal_decision_receipts')""").fetchone()[0]
        if tables != 4:
            return False
        provider = "IOL_REST" if q.metadata_source == "IOL_REST" else "PPI"
        policy, _, _ = market_sale_policy(self.store, q.contract.key, q.contract, at, provider=provider)
        return policy["fee_policy_sha256"] == plan["fee_policy_sha256"]

    @trace_spot_signal
    def decide(self, q: Quote):
        checks = []

        def check(gate, passed, **inputs):
            checks.append({"gate": gate, "passed": passed, "inputs": inputs})
            return passed

        def hold(stage, veto, reason, features=None, *, score=ZERO):
            evidence = {"samples": 0} if features is None else features
            evidence["entry_gate_trace"] = {
                "stage": stage, "first_veto": veto, "checks": _evidence_safe(checks),
            }
            return "HOLD", score, reason, evidence

        try:
            currency, market = q.monetary_identity()
            family = family_name(q.asset_class)
        except ValueError as exc:
            check("CONTRACT_IDENTITY", False)
            return hold("PRE_SIGNAL", "CONTRACT_IDENTITY_INVALID", str(exc))
        check("CONTRACT_IDENTITY", True, currency=currency, market=market, family=family)
        # Operator HOLD is independent of scope and READY. Keep observation/EXIT.
        operator_hold = paper_entry_hold_reason(family)
        if not check("OPERATOR_INTENT", not operator_hold, family=family):
            return hold("PRE_SIGNAL", operator_hold, operator_hold, {
                "samples": 0, "family": family, "entry_authority": False, "operator_hold": True})
        if family == "FUTUROS":
            check("STRATEGY_ROUTE", False, family=family)
            reason = "FUTURES_SPECIALIZED_SIGNAL_REQUIRED"
            return hold("PRE_SIGNAL", reason, reason, {"samples": 0, "family": family})
        if not check("SIGNAL_FAMILY", family in PAPER_SIGNAL_FAMILIES, family=family):
            return hold("PRE_SIGNAL", "SPECIALIZED_LIFECYCLE_REQUIRED",
                        f"{family}: requiere su ciclo financiero específico", {"samples": 0, "family": family})
        if not check("OPERATIONAL_SCOPE", _family_operable(family), family=family):
            return hold("PRE_SIGNAL", "DISABLED_BY_SCOPE",
                        f"{family}: fuera del alcance PAPER/SHADOW RC6",
                        {"samples": 0, "family": family, "operational_scope": "DISABLED_BY_SCOPE"})
        if family == "OPCIONES":
            if not check("OPTION_CONTRACT", q.contract is not None and q.contract.family == family):
                return hold("PRE_SIGNAL", "OPTION_CONTRACT_REQUIRED", "Opción sin contrato financiero explícito",
                            {"samples": 0, "family": family})
            if not check("OPTION_TERMS", q.contract.option_right in {"CALL","PUT"} and bool(q.contract.underlying),
                         option_right=q.contract.option_right, underlying=q.contract.underlying):
                return hold("PRE_SIGNAL", "OPTION_TERMS_REQUIRED", "Opción sin subyacente/derecho confirmado",
                            {"samples": 0, "family": family})
        if not check("QUOTE_OPENING", not q.opening_block_reason, reason=q.opening_block_reason):
            return hold("PRE_SIGNAL", q.opening_block_reason, q.opening_block_reason)
        exit_evidence = {}
        at, error = self._timed_admission(q, exit_evidence=exit_evidence)
        if not check("MARKET_ADMISSION", not error, at=at, reason=error,
                     quote_max_age_seconds=getattr(self, "quote_max_age_seconds", None),
                     trade_max_age_seconds=getattr(self, "trade_max_age_seconds", None), exit_evidence=exit_evidence):
            features = {"samples": 0}
            if exit_evidence and (error.startswith("EXIT_") or "NEEDS_SUPERVISION" in error):
                features["exit_admission"] = {**exit_evidence, "reason": error}
                if q.metadata_source == "IOL_REST":
                    features["exit_signal_shadow"] = _withheld_exit_shadow(q, at)
            return hold("PRE_SIGNAL", error, error, features)
        return self._signal_at(q, at, family, currency, exit_evidence, check, hold)

    def _signal_at(self, q, at, family, currency, exit_evidence, check, hold, *, shadow=False):
        """Pure signal path shared by admitted decisions and EXIT observations."""
        if family in {"OPCIONES", "BONOS", "LETRAS", "OBLIGACIONES"}:
            decide_specialized = self._decide_option if family == "OPCIONES" else self._decide_fixed_income
            action, score, reason, features = decide_specialized(q, at)
            if action == "HOLD":
                veto = features.get("reason_code") or reason
                check("SPECIALIZED_SIGNAL", False, family=family, score=score, reason=veto)
                return hold("SPECIALIZED_SIGNAL", veto, reason, features, score=score)
            if exit_evidence:
                features["signal_exit_admission"] = exit_evidence
            return action, score, reason, features
        # Contract readiness is not a validated directional strategy. Existing
        # specialized lifecycle and native contract/admission gaps take priority;
        # fixed income/options must never inherit equity momentum BUY authority.
        from rc6_dynamic_universe.routing import strategy_route
        route = strategy_route(family)
        if not check("STRATEGY_ROUTE", route["generic_equity"], engine=route["engine"]):
            return hold("PRE_SIGNAL", "STRATEGY_NOT_VALIDATED", "STRATEGY_NOT_VALIDATED: " + route["engine"],
                        {"samples": 0, "family": family, "strategy_route": route,
                         "reason_codes": route["reason_codes"], "signal_ready": False})
        allocated = self.initial_balances[currency]
        if not check("ALLOCATED_CAPITAL", allocated > 0, currency=currency, allocated=allocated):
            return hold("PRE_SIGNAL", "ALLOCATED_CAPITAL_MISSING",
                        f"Sin capital asignado en {currency}; no se usa otra moneda/plaza")
        if not check("BOOK_DEPTH", D(q.bid) > 0 and D(q.ask) >= D(q.bid) and D(q.ask_size) > 0,
                     bid=q.bid, ask=q.ask, ask_size=q.ask_size):
            return hold("PRE_SIGNAL", "BOOK_DEPTH_INVALID", "Puntas o profundidad invalidas")
        short_limit = max(20, self.signal_min_samples)
        values = self.store.signal_prices(
            q, at, limit=short_limit,
            window_minutes=self.signal_window_minutes)
        if not check("SIGNAL_WARMUP", len(values) >= self.signal_min_samples,
                     samples=len(values), minimum=self.signal_min_samples, window_minutes=self.signal_window_minutes):
            return hold("SIGNAL_INPUTS", "SIGNAL_WARMUP",
                        f"Aprendiendo serie: {len(values)}/{self.signal_min_samples} muestras", {
                "samples": len(values), "reason_code": "SIGNAL_WARMUP",
                "entry_signal_inputs": self._entry_signal_inputs(values, q, at)})
        values, temporal = self._equity_signal_prices_for_scoring(values, q, at, short_limit=short_limit)
        if not check("SIGNAL_TEMPORAL_CONTRACT", temporal["temporal_ready"], **temporal):
            reason = temporal["reason_code"]
            return hold("SIGNAL_INPUTS", reason, reason, {
                "samples": len(values), "reason_code": reason,
                "entry_signal_inputs": self._entry_signal_inputs(values, q, at)})
        short = sum(values[-3:], ZERO) / D(3)
        long_span = min(8, len(values))
        long = sum(values[-long_span:], ZERO) / D(long_span)
        momentum = (short / long - 1) if long else ZERO
        spread = (q.ask / q.bid - 1) if q.bid else D("99")
        score = max(ZERO, min(D(1), D("0.5") + momentum * D(40) - spread * D(10)))
        threshold = self.threshold(at)
        # Frozen, normalized evidence for the entry-criteria counterfactuals.
        # It is available for BUY and HOLD decisions alike and does not bypass
        # the later patrimonial/risk gates required for a simulated position.
        features = {"sma3": str(short), f"sma{long_span}": str(long), "momentum": str(momentum),
                    "spread": str(spread), "samples": len(values),
                    "entry_signal_inputs": self._entry_signal_inputs(
                        values, q, at, momentum=momentum, spread=spread),
                    "signal_window_minutes": self.signal_window_minutes,
                    "paper_threshold": str(threshold),
                    "candidate": {
                        "action": "BUY", "score": str(score),
                        "score_threshold": str(threshold),
                        "spread_bps": str(spread * D(10000)),
                        "max_spread_bps": "200",
                        "confirmation_count": len(values),
                        "required_confirmations": self.signal_min_samples,
                    },
                    "hard_safety": {
                        "operational_scope": True,
                        "quote_identity": True,
                        "market_admission": True,
                        "real_orders_blocked": True,
                    }}
        # The canonical IOL PAPER signal path owns only the frozen native
        # inputs above. Calling observational SQL/history here increases the
        # time before a fresh quote can reach its locked admission gates.
        # CLOSED learning already consumes the causal native decision inputs,
        # but these two exact historical enrichments have no proven CLOSED
        # replay contract. Do not claim their calculation was completed.
        # Historical fixture evaluation is explicitly non-operational. A
        # native clock, supervisor contract, or IOL source/provider can never
        # fall through to inline diagnostics, including provider fallback.
        inline_shadow = (not getattr(self, "clock_fn", None)
                         and not getattr(self, "require_supervisor", False)
                         and _inline_entry_shadow_enabled(q))
        deferred_shadow = {"mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
            "state": "NO_VERIFICADO", "reason": "SHADOW_NATIVE_ENTRY_DIAGNOSTIC_NOT_COMPUTED",
            "evaluation_policy": "CLOSED_LEARNING_ONLY"}
        if not shadow and family in {"ACCIONES", "CEDEARS"}:
            if not inline_shadow:
                features["entry_horizon_shadow"] = dict(deferred_shadow)
            else:
                try:
                    from rc6_spot_horizon import entry_horizon
                    features["entry_horizon_shadow"] = entry_horizon(
                        self, q, at, features["entry_signal_inputs"], STRATEGY_VERSION)
                except Exception as exc:
                    features["entry_horizon_shadow"] = {
                        "mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
                        "state": "NO_VERIFICADO", "error": type(exc).__name__}
        # Historical/candle features are intentionally SHADOW-only. They are
        # persisted beside the baseline decision and cannot alter BUY/HOLD.
        if not shadow and os.getenv("PAPER_HISTORICAL_CANDLE_SHADOW", "ON").upper() in {"ON", "SHADOW", "TRUE", "1"}:
            if not inline_shadow:
                features["historical_candle_shadow"] = dict(deferred_shadow)
            else:
                try:
                    import historical_candle_shadow_rc6
                    from cv_history_store_adapter_hf6 import default_history_store
                    candle_shadow = historical_candle_shadow_rc6.collect(self.store, q, at,
                        history_store=default_history_store())
                    features["historical_candle_shadow"] = candle_shadow
                    features["decision_shadow"] = (
                        "BUY" if D(score) + D(candle_shadow.get("shadow_score_delta", "0")) >= threshold
                        else "HOLD"
                    )
                except Exception as exc:
                    features["historical_candle_shadow"] = {
                        "mode": "SHADOW", "state": "ERROR",
                        "decision_effect": "OBSERVE_ONLY",
                        "error": f"{type(exc).__name__}:{str(exc)[:180]}",
                    }
        if not check("BOOK_DEPTH_BEFORE_ENTRY", D(q.bid) > 0 and D(q.ask) >= D(q.bid) and D(q.ask_size) > 0,
                     bid=q.bid, ask=q.ask, ask_size=q.ask_size):
            return hold("ENTRY_CRITERIA", "BOOK_DEPTH_INVALID", "Puntas o profundidad insuficientes", features, score=score)
        if not check("SPREAD_LIMIT", spread <= D("0.02"), spread=spread, maximum="0.02"):
            features["reason_code"] = "SPREAD_LIMIT"
            return hold("ENTRY_CRITERIA", "SPREAD_LIMIT", "Spread superior al 2%", features, score=score)
        if not check("BASELINE_SCORE_THRESHOLD", score >= threshold, score=score, minimum=threshold):
            features["reason_code"] = "BASELINE_SCORE_THRESHOLD"
            return hold("ENTRY_CRITERIA", "BASELINE_SCORE_THRESHOLD", "Score paper debajo del umbral versionado",
                        features, score=score)
        # BCRA macro context retired by operator decision 2026-10-02.
        # Preserve a provenance marker only; no cache/network read and no decision effect.
        features["macro_risk_shadow"] = {
            "mode": "RETIRED",
            "state": "RETIRED_OPERATOR_DECISION_2026-10-02",
            "decision_effect": "NONE",
            "source": "NONE",
        }
        # Noticias GDELT: retired; no collector, cache read or decision effect.
        features["gdelt_risk_shadow"] = {
            "mode": "RETIRED", "state": "DEPRECATED_EXCLUDED",
            "reason": "RETIRED_OPERATOR_DECISION_2026-10-02",
            "decision_effect": "EXCLUDED", "source": "NONE",
        }
        if exit_evidence:
            features["signal_exit_admission"] = exit_evidence
        return "BUY", score, "Momentum positivo y friccion admisible", features

    def _economic_admission(self, q, features, *, quantity=None):
        """One truthful economic contract, used by every PAPER admission caller."""
        fixed_income_entry = self._fixed_income_entry_plan(q, features) is not None
        # A SCALPING signal's retrospective event range is not executable
        # net reward/risk. Its short stop/target must pass the shared cost
        # contract even when the general PAPER diagnostics run in SHADOW.
        # Both the preview and the locked fill call this same authority.
        scalping_entry = features.get("execution_style") == "SCALPING_PAPER"
        mode = "BINDING" if fixed_income_entry or scalping_entry else self.economics_mode
        try:
            economics = (self._candidate_economics(q, features) if quantity is None else
                         self._candidate_economics(q, features, quantity=quantity))
        except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
            reason = str(exc) if fixed_income_entry else "ECONOMICS_CONTRACT_UNAVAILABLE"
            features["economics"] = {"passed": False, "reason_code": reason}
            features["economics_mode"] = mode
            return reason
        features["economics"] = economics
        features["economics_mode"] = mode
        if (mode == "BINDING" and not economics.get("quantity_pending")
                and economics.get("passed") is not True):
            return economics.get("reason_code") or "ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT"
        return ""

    def admit_paper_candidate(self, q, score, features):
        """Public shared admission; no caller may assert that economics passed."""
        if family_name(q.asset_class) == "FUTUROS":
            return self._open_future(q, score, features)
        return self._open(q, score, features)

    def _runtime_preopen_error(self, q=None, *, connection=None):
        """The effective PAPER book needs an injected guard and a live receipt.

        Synthetic books have independent admission contracts. Call this again
        under the write transaction before inserting a new spot/future row;
        with a quote, recheck the exact-contract callback under that lock.
        """
        try:
            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, safety_error = runtime_admission_context(
                self.store, connection=connection)
            if safety_error:
                return safety_error
            if not runtime_book:
                return ""
            if self.admission_guard is None:
                return "PAPER_ADMISSION_GUARD_MISSING"
            from rc6_paper_admission_gate import admission_status
            allowed, reason = admission_status()
            if not allowed:
                return reason or "NO_GO_PAPER_SCALPING"
            if q is not None:
                try:
                    allowed, reason = self.admission_guard(q, self.store)
                    return "" if allowed else (reason or "NO_GO_PAPER_SCALPING")
                except Exception:
                    return "PAPER_PREOPEN_GATE_UNAVAILABLE"
            return ""
        except (OSError, ValueError, TypeError):
            return "PAPER_PREOPEN_GATE_UNAVAILABLE"

    def _preopen_admission_error(self, q):
        error = self._runtime_preopen_error()
        if error:
            return error
        if self.admission_guard is None:
            return ""
        try:
            allowed, reason = self.admission_guard(q, self.store)
            return "" if allowed else (reason or "NO_GO_PAPER_SCALPING")
        except Exception:
            return "PAPER_PREOPEN_GATE_UNAVAILABLE"

    @staticmethod
    def _decision_key_error(connection, features):
        key=features.get("native_decision_key")
        if key is None:
            return ""
        if not isinstance(key,str) or not key or len(key.encode("utf-8"))>1024:
            return "PAPER_DECISION_KEY_INVALID"
        if connection.execute("SELECT 1 FROM decision_evidence_snapshots WHERE decision_key IN (?,?)",
                              (key, "PAPER_ADMISSION:" + key)).fetchone():
            return "PAPER_DECISION_KEY_ALREADY_COMMITTED"
        return ""

    def _specialized_decision_error(self, connection, q, score, features):
        """Bind a live OPTION/FI admission to its recorded native BUY decision.

        Synthetic offline PAPER books retain explicit direct `_open` fixtures;
        the canonical runtime book must not accept a privileged caller that
        bypasses the exact specialized family signal. This runs inside the
        same BEGIN IMMEDIATE transaction as the eventual PAPER ledger insert.
        """
        stage, checked_at = "CONTEXT", None
        try:
            family = family_name(q.asset_class)
            if family not in {"OPCIONES", "BONOS", "LETRAS", "OBLIGACIONES"}:
                return ""
            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, safety_error = runtime_admission_context(
                self.store, connection=connection)
            if safety_error:
                return safety_error
            income_plan = self._fixed_income_entry_plan(q, features)
            if not runtime_book and income_plan is None:
                return ""
            strategy = features.get("strategy")
            if not isinstance(strategy, str) or not strategy or len(strategy) > 100:
                return "PAPER_SPECIALIZED_STRATEGY_EVIDENCE_MISSING"
            if family == "OPCIONES":
                if strategy != "OPTION_LONG_UNDERLYING_TREND_PAPER_V1":
                    return "OPTION_NATIVE_STRATEGY_NOT_BOUND"
            else:
                from rc6_fixed_income_paper_strategy import STRATEGY_IDS
                from rc6_fixed_income_paper_model import SCHEMA as MODEL, STRATEGY_IDS as MODEL_STRATEGIES
                expected_strategy = (MODEL_STRATEGIES[family] if features.get("paper_model") == MODEL
                                     else STRATEGY_IDS[family])
                if strategy != expected_strategy:
                    return "FI_NATIVE_STRATEGY_NOT_BOUND"
                if not income_plan:
                    return ("FI_NATIVE_MATURITY_PLAN_INVALID" if family == "LETRAS"
                            else "FI_NATIVE_MARKET_EXIT_PLAN_INVALID")
            if (features.get("entry_authority") is not False or
                    features.get("real_routes_used") != []):
                return "PAPER_SPECIALIZED_ROUTE_OR_AUTHORITY_MISMATCH"
            key = features.get("native_decision_key")
            expected = (f"{strategy}:{q.symbol}:{q.asset_class}:{q.settlement}:"
                        f"{q.currency}:{q.market}:{q.observed_at[:16]}:BUY")
            if not isinstance(key, str) or key != expected:
                return "PAPER_SPECIALIZED_DECISION_KEY_MISMATCH"
            stage = "FROZEN_DECISION"
            row = connection.execute("""SELECT source,decided_at,symbol,action,score,
                    features_json FROM paper_decisions WHERE decision_key=?""",
                    (key,)).fetchone()
            if (row is None or row[0] != SOURCE or row[1] != q.observed_at or
                    row[2] != q.symbol or row[3] != "BUY" or D(row[4]) != score):
                return "PAPER_SPECIALIZED_BUY_DECISION_MISSING"
            frozen = json.loads(row[5])
            if (type(frozen) is not dict or frozen.get("strategy") != strategy or
                    frozen.get("native_decision_key") != key or
                    frozen.get("entry_authority") is not False or
                    frozen.get("real_routes_used") != []):
                return "PAPER_SPECIALIZED_FROZEN_DECISION_MISMATCH"
            if family == "OPCIONES":
                stage = "OPTION_IDENTITY"
                fields = ("quantity", "underlying_identity", "trade_window",
                          "cost_policy_sha256", "maximum_simulated_loss")
                if any(frozen.get(name) is None or
                       frozen.get(name) != features.get(name) for name in fields):
                    return "OPTION_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION"
                from rc6_byma_option_reference import (
                    OPTION_LOT_BY_UNDERLYING_FAMILY, BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT)
                underlying = frozen["underlying_identity"]
                if (not isinstance(underlying, list) or len(underlying) != 5
                        or q.contract is None or underlying[0] != q.contract.underlying
                        or underlying[1] not in OPTION_LOT_BY_UNDERLYING_FAMILY
                        or underlying[2:] != ["BYMA", "ARS", BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT]):
                    return "OPTION_NATIVE_UNDERLYING_IDENTITY_MISMATCH"
            if income_plan is not None:
                stage = "FI_SIGNAL"
                from rc6_fixed_income_runtime import _digest, quote_sha256
                evidence = features.get("fixed_income_runtime_evidence")
                if (frozen.get("fixed_income_exit_plan") != income_plan
                        or not isinstance(evidence, dict)
                        or frozen.get("fixed_income_runtime_evidence") != evidence
                        or evidence.get("quote_sha256") != quote_sha256(q)
                        or evidence.get("identity") != income_plan.get("identity")):
                    return "FI_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION"
                from rc6_fixed_income_paper_model import SCHEMA as MODEL, verify_admission
                if income_plan.get("paper_model") == MODEL:
                    if "quantity_proposal" in evidence and frozen.get("model_entry") != features.get("model_entry"):
                        return "FI_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION"
                    stage = "FI_MODEL"
                    checked_at = self.execution_time(q)
                    verify_admission(self.store, q, income_plan, evidence, checked_at,
                                     proposal_broker=self, model_entry=features.get("model_entry"))
                else:
                    if _digest(evidence.get("manifest_sha256")) != os.getenv("POROTA_FI_EVIDENCE_MANIFEST_SHA256"):
                        return "FI_NATIVE_SIGNAL_CHANGED_BEFORE_ADMISSION"
                    _digest(evidence.get("receipt_sha256"))
                if q.metadata_source == "IOL_REST" and income_plan.get("paper_model") != MODEL:
                    from rc6_fixed_income_iol_evidence import iol_entry_market_evidence, iol_reviewed_policy

                    stage = "FI_MARKET"
                    at = checked_at = self.execution_time(q)
                    iol_entry_market_evidence(q, q.contract.key, at)
                    _, _, policy_pin = iol_reviewed_policy(self.store, q.contract.key, q.contract, at)
                    if evidence.get("market_policy_sha256") != policy_pin:
                        return "FI_IOL_MARKET_POLICY_CHANGED_BEFORE_ADMISSION"
                stage, checked_at = "FI_EXIT", None
                checked_at = self.execution_time(q)
                if not self.fixed_income_native_exit_authorized(
                        q, income_plan, checked_at, connection=connection):
                    return ("FI_NATIVE_MATURITY_LIFECYCLE_MISSING" if family == "LETRAS"
                            else "FI_NATIVE_EVENT_EXIT_ENGINE_NOT_BOUND")
            return ""
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError,
                json.JSONDecodeError) as error:
            if type(features) is dict:
                features["specialized_verification"] = _specialized_failure_detail(error, stage, checked_at)
            return "PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED"

    def _candidate_economics(self, q, features, *, quantity=None):
        plan = self._fixed_income_entry_plan(q, features)
        if plan is None:
            if (features.get("execution_style") == "SCALPING_PAPER" and
                    os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION"):
                return self._economic_diagnostics(q, quantity=quantity, intraday_only=True)
            return (self._economic_diagnostics(q) if quantity is None else
                    self._economic_diagnostics(q, quantity=quantity))
        from rc6_fixed_income_paper_strategy import native_market_exit_quantity, native_maturity_quantity
        from rc6_performance.costs import paper_quote_cost_contract
        at = self.execution_time(q)
        from rc6_fixed_income_event_ledger import NATIVE_MATURITY_MODE
        maturity = plan.get("mode") == NATIVE_MATURITY_MODE
        quantity = (native_maturity_quantity(q, plan, at) if maturity
                    else native_market_exit_quantity(q, plan, at))
        entry = self._spot_fill_price(q.ask, side="BUY", contract=q.contract, at=at)
        entry_value = entry * q.contract.cash_multiplier * quantity
        policy = paper_quote_cost_contract(q, at)
        diagnostic = policy.diagnostic()
        error = policy.binding_error(at)
        reviewed_schedule_sha = diagnostic.get("schedule_sha256", diagnostic["policy_sha256"])
        if error or reviewed_schedule_sha != plan["fee_policy_sha256"]:
            raise ValueError(error or "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION")
        at_risk = entry_value + policy.leg_cost(entry_value, decision_at=at)
        if at_risk <= 0:
            raise ValueError("FI_NATIVE_MATURITY_ENTRY_BASIS_INVALID" if maturity
                             else "FI_NATIVE_MARKET_ENTRY_BASIS_INVALID")
        from rc6_fixed_income_paper_model import SCHEMA as MODEL
        if plan.get("paper_model") == MODEL:
            # The existing liquidity experiment has no asserted positive edge.
            # Publish its current liquidation loss and reserve full principal;
            # cash, fees, size, source and exit remain independently binding.
            exit_price = self._spot_fill_price(q.bid, side="SELL", contract=q.contract, at=at)
            exit_value = exit_price * q.contract.cash_multiplier * quantity
            exit_fee = policy.leg_cost(exit_value, decision_at=at)
            net = exit_value - exit_fee - at_risk
            return {"passed": True, "paper_model": MODEL, "scenario_is_forecast": False,
                    "modeled_tariff": "PAPER_COST_SCHEDULE_ACCOUNT_UNVERIFIED",
                    "entry_outlay": str(at_risk), "full_principal_risk": str(at_risk),
                    "observed_liquidation_cash": str(exit_value - exit_fee),
                    "observed_liquidation_net": str(net), "net_reward_risk": str(net / at_risk),
                    "cost_contract": diagnostic, "reason_code": ""}
        if maturity:
            proceeds = D(plan["redemption_cash"])
            tariff = "FULL_ENTRY_LEG_ONLY"
            projection = {"projected_redemption_cash": str(proceeds)}
        else:
            reviewed_entry = decimal_value(plan["reviewed_entry_cash"], "FI reviewed outlay", positive=True)
            if at_risk > reviewed_entry:
                raise ValueError("FI_NATIVE_MARKET_ENTRY_EXCEEDS_REVIEWED_OUTLAY")
            proceeds = reviewed_entry + decimal_value(
                plan["reviewed_net_cash"], "FI reviewed net", positive=True)
            tariff = "FULL_ENTRY_AND_REVIEWED_MARKET_EXIT"
            projection = {"reviewed_entry_cash": str(reviewed_entry)}
        net_gain = proceeds - at_risk
        gain_bps = net_gain / at_risk * 10000
        passed = gain_bps >= D(plan["minimum_scenario_net_bps"])
        return {
            "modeled_tariff": tariff,
            "net_reward_risk": str(net_gain / at_risk),
            "entry_outlay": str(at_risk), "full_principal_risk": str(at_risk),
            **projection, "scenario_net_bps": str(gain_bps),
            "cost_contract": diagnostic, "passed": passed,
            "reason_code": "" if passed else "FI_NET_EDGE_AFTER_FEES_TOO_LOW",
        }

    def _economic_diagnostics(self, q, *, quantity=None, intraday_only=False):
        """Economía ex ante coherente con el cierre intradiario obligatorio."""
        from rc6_performance.costs import paper_quote_cost_contract, price_sensitivity_fees
        at = self.execution_time(q)
        costs = paper_quote_cost_contract(q, at)
        cost_error = costs.binding_error(at)
        exact_etf = costs.family == "ETFS"
        if cost_error and (exact_etf or costs.market_data_identity is not None):
            return {"passed": False, "reason_code": cost_error, "cost_contract": costs.diagnostic()}
        if exact_etf:
            if quantity is None:
                return {"passed": None, "quantity_pending": True, "cost_contract": costs.diagnostic()}
        grid = q.contract and q.contract.price_tick is not None and q.contract.family in SPOT_FAMILIES
        entry = q.ask * (1 + self.slippage)
        if grid or exact_etf:
            entry = self._spot_fill_price(q.ask, side="BUY", contract=q.contract, at=at)
        stop = entry * (1 - self.stop_loss_pct)
        target = entry * (1 + self.target_gain_pct)
        stop_fill = stop * (1 - self.slippage)
        target_fill = target * (1 - self.slippage)
        if grid or exact_etf:
            stop_fill = self._spot_fill_price(stop, side="SELL", contract=q.contract, at=at)
            target_fill = self._spot_fill_price(target, side="SELL", contract=q.contract, at=at)
        if exact_etf:
            factor = q.contract.cash_multiplier if q.contract else D(1)
            entry_notional = entry * quantity * factor
            entry_cost = costs.leg_cost(entry_notional, decision_at=at)
            rebate_eligible = (self.intraday_fee_rebate and q.monetary_identity()[1] == "BYMA"
                               and costs.rebate_policy == "COMMISSION_ON_SMALLER_INTRADAY_LEG")
            # A local ETF may carry an ACCIONES listing. Preserve actual
            # sale eligibility but never pre-spend its intraday discount.
            anticipate_rebate = rebate_eligible and not (
                not intraday_only and q.asset_class in {"ACCIONES", "CEDEARS"}
                and os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION")
            stop_notional = stop_fill * quantity * factor
            target_notional = target_fill * quantity * factor
            sell = {"buy_notional": entry_notional, "buy_quantity": quantity, "sell_quantity": quantity,
                    "bought_at": at, "decision_at": at, "intraday_eligible": anticipate_rebate}
            stop_cost, _ = costs.sale_cost(sell_notional=stop_notional, **sell)
            target_cost, _ = costs.sale_cost(sell_notional=target_notional, **sell)
            net_reward = (target_notional - entry_notional - entry_cost - target_cost) / quantity
            net_loss = (entry_notional - stop_notional + entry_cost + stop_cost) / quantity
            fee_diagnostics = {"modeled_tariff": "VERSIONED_PAPER_AT_SIZED_NOTIONAL",
                               "sized_quantity": str(quantity), "entry_notional": str(entry_notional),
                               "entry_cost": str(entry_cost), "target_exit_cost": str(target_cost),
                               "stop_exit_cost": str(stop_cost), "intraday_rebate_eligible": rebate_eligible}
        else:
            if costs.market_data_identity is None:
                full = self._leg_rate(q.asset_class, currency=q.currency, rebated=False)
                low = self._leg_rate(q.asset_class, currency=q.currency, rebated=True)
                rebate_eligible = self.intraday_fee_rebate
                rebate_model = "PPI_INTRADAY_REBATE_ON_SMALLER_LEG"
            else:
                rebate_eligible = (self.intraday_fee_rebate and costs.market_data_identity[2] == "BYMA"
                                   and costs.rebate_policy == "COMMISSION_ON_SMALLER_INTRADAY_LEG")
                full = costs.linear_leg_rate(decision_at=at)
                low = costs.linear_leg_rate(decision_at=at, rebated=True) if rebate_eligible else full
                rebate_model = "PAPER_INTRADAY_REBATE_ON_SMALLER_LEG"
            # Preserve actual same-day eligibility for the sale ledger. Do
            # not assume that discount in admission if a carry can be reviewed.
            anticipate_rebate = rebate_eligible and not (
                not intraday_only and q.asset_class in {"ACCIONES", "CEDEARS"}
                and os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION")
            if not anticipate_rebate:
                low = full
            net_reward = target_fill - entry - price_sensitivity_fees(entry, target_fill, full, low)
            net_loss = entry - stop_fill + price_sensitivity_fees(entry, stop_fill, full, low)
            fee_diagnostics = {"modeled_tariff": (rebate_model if anticipate_rebate else
                               "FULL_PER_LEG_CONSERVATIVE_NO_INTRADAY_REBATE"),
                               "intraday_rebate_eligible": rebate_eligible,
                               "full_leg_rate": str(full), "rebated_leg_rate": str(low)}
        ratio = net_reward / net_loss if net_loss > 0 else ZERO
        breakeven = net_loss / (net_loss + max(ZERO, net_reward)) if net_loss > 0 else D(1)
        passed = not cost_error and net_reward > 0 and ratio >= self.min_net_reward_risk
        try:
            import rc6_cost_settlement_takeprofit_shadow as shadow_costs
            tax_shadow = shadow_costs.published_cost_diagnostic(net_reward)
        except Exception as exc:
            tax_shadow = {"state": "ERROR", "rate": None, "amount": None,
                          "effect": type(exc).__name__}
        return {
            **fee_diagnostics,
            "net_reward_per_unit": str(net_reward),
            "net_loss_per_unit": str(net_loss),
            "net_reward_risk": str(ratio),
            "breakeven_win_rate": str(breakeven),
            "minimum_net_reward_risk": str(self.min_net_reward_risk),
            "passed": passed,
            "cost_contract": costs.diagnostic(), "reason_code": cost_error or ("" if passed else "ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT"),
            "published_costs_note": tax_shadow,
            "personal_taxes": "OUT_OF_SCOPE",
        }

    def on_quote(self, q: Quote, *, allow_new_openings=True,
                 opening_block_reason="", evaluate_when_blocked=False, observation_only=False,
                 scanner_opening_block_reason="", scanner_receipt=None):
        try:
            family = family_name(q.asset_class)
        except ValueError:
            return
        allow_new_openings = allow_new_openings and not observation_only
        if family == "FUTUROS":
            return self._on_future_quote(
                q, allow_new_openings=allow_new_openings,
                opening_block_reason=opening_block_reason,
                evaluate_when_blocked=evaluate_when_blocked)
        if self._maybe_close(q):
            if scanner_receipt is not None:
                scanner_receipt["decision_state"] = "EXIT_HANDLED"
            return
        if self.store.open_position(q.symbol):
            if scanner_receipt is not None:
                scanner_receipt["decision_state"] = "POSITION_ALREADY_OPEN"
            return
        if observation_only or (not allow_new_openings and not evaluate_when_blocked):
            signal = self.decide(q) if observation_only else None
            self.record_observation_rejection(q, opening_block_reason or "OPENING_NOT_AUTHORIZED",
                                              observed_signal=signal,
                                              scanner_opening_block_reason=scanner_opening_block_reason,
                                              scanner_receipt=scanner_receipt)
            return
        action, score, reason, features = self.decide(q)
        signal_strategy = STRATEGY_VERSION
        if family in {"BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"}:
            signal_strategy = self._specialized_signal_strategy(family, features)
            # The legacy @trace_spot_signal decorator annotates every
            # non-future decision SPOT_MOMENTUM_BASELINE. Correct the exact
            # provenance before persisting any specialized family decision.
            lineage = features.get("performance_lineage")
            if isinstance(lineage, dict):
                lineage["strategy_id"] = signal_strategy
                lineage["scope"] = "FAMILY_SPECIALIZED_PAPER_STRATEGY"
        mark_lineage(features, "decision", self)
        bucket = q.observed_at[:16]
        key = f"{signal_strategy}:{q.symbol}:{q.asset_class}:{q.settlement}:{q.currency}:{q.market}:{bucket}:{action}"
        features["native_decision_key"] = key
        persisted = self.store.record_decision(key, q, action, score, reason, features)
        self._scanner_decision_receipt(scanner_receipt, key, persisted, action, features)
        if persisted:
            self._finish_paper_decision(q, key, action, score, reason, features,
                                        allow_new_openings, opening_block_reason)

    def _finish_paper_decision(self, q, key, action, score, reason, features,
                               allow_new_openings, opening_block_reason):
        self.store.event("DECISION_PAPER", f"{q.symbol} {action}: {reason}")
        if action == "BUY":
            if not allow_new_openings:
                self.store.record_gates(q, key, "APPROVE", "NOT_USED", "NOT_EVALUATED",
                                        "BLOCKED", opening_block_reason or "OPENING_NOT_AUTHORIZED",
                                        detail=features)
                return
            try:
                economics = self._candidate_economics(q, features)
            except ValueError as exc:
                features["economics"] = {"passed": False, "error": str(exc)}
                self.store.record_gates(
                    q, key, "APPROVE", "NOT_EVALUATED", "NOT_EVALUATED",
                    "BLOCKED", f"Economía no evaluable: {exc}", detail=features)
                self.store.event("ECONOMIC_GATE_UNSUPPORTED", f"{q.symbol}: {exc}")
                return
            features["economics"] = economics
            fixed_income_entry = self._fixed_income_entry_plan(q, features) is not None
            economics_mode = "BINDING" if fixed_income_entry else self.economics_mode
            features["economics_mode"] = economics_mode
            if not economics.get("quantity_pending") and not economics["passed"]:
                economic_reason = economics["reason_code"]
                self.store.event("ECONOMIC_GATE_" + economics_mode,
                                 f"{q.symbol}: {economic_reason}")
                if economics_mode == "BINDING":
                    self.store.record_gates(q, key, "APPROVE", "NOT_EVALUATED",
                                            "NOT_EVALUATED", "BLOCKED", economic_reason,
                                            detail=features)
                    return
            ai_result = "NOT_USED"
            if self.ai_gate is None and self.require_ai and self.ai_mode == "BINDING":
                self.store.event("AI_VETO_PAPER", f"{q.symbol}: Gemini no disponible; porton cerrado")
                self.store.record_gates(q, key, "APPROVE", "VETO", "NOT_EVALUATED",
                                        "BLOCKED", "Gemini no disponible; portón cerrado",
                                        detail=features)
                return
            if self.ai_gate is not None and self.ai_mode != "OFF":
                try:
                    context = self.context_fn(q.symbol) if self.context_fn else {}
                    ai = self.ai_gate.evaluate(q, score, features, context)
                except Exception as exc:
                    ai = {"decision": "VETO", "score": 0, "veto": True,
                          "reason": f"Gemini no disponible: {type(exc).__name__}: {str(exc)[:300]}",
                          "model": "NO_DISPONIBLE", "raw": {}}
                self.store.record_ai(q, ai, features)
                ai_result = str(ai.get("decision", "VETO"))
                features["gemini"] = {key: ai.get(key) for key in
                                       ("decision", "score", "veto", "reason", "model")}
                if ((ai.get("decision") != "APPROVE" or ai.get("veto", True))
                        and self.ai_mode == "BINDING"):
                    self.store.event("AI_VETO_PAPER", f"{q.symbol}: {ai.get('reason')}")
                    self.store.record_gates(q, key, "APPROVE", str(ai.get("decision", "VETO")),
                                            "NOT_EVALUATED", "BLOCKED",
                                            str(ai.get("reason") or "Gemini vetó la apertura"),
                                            detail=features)
                    return
            opened, gate_reason, paper_id = self.admit_paper_candidate(q, score, features)
            self.store.record_gates(
                q, key, "APPROVE", ai_result,
                "APPROVE" if opened else "BLOCKED",
                "OPENED_SIMULATED" if opened else "BLOCKED", gate_reason,
                paper_id=paper_id, detail=features)

    def _future_cost(self, price, quantity, contract):
        """Pre-cut replay/held-obligation estimate; no forward native entry authority."""
        import au_fee_schedule
        rate = D(au_fee_schedule.costo_por_tramo("FUTUROS"), "-1")
        if rate < 0:
            raise ValueError("FUTURES_FEE_MODEL_INVALID")
        return (contract.notional(price, quantity) * rate).quantize(Decimal("0.01"))

    def _future_exposure(self, currency, *, connection=None, as_of=None):
        from rc6_paper_family_lifecycle import future_positions
        rows = future_positions(
            self.store, currency, connection=connection, active_only=True, as_of=as_of)
        return sum((
            decimal_value(row["last_mark_price"], "mark futuro", positive=True)
            * decimal_value(row["quantity"], "cantidad futura", positive=True)
            * decimal_value(row["cash_multiplier"], "multiplicador futuro", positive=True)
            for row in rows), ZERO)

    def _admission_fund_count(self, at, *, connection):
        """Global FCI position count at the admission clock, until actual payout."""
        from rc6_paper_family_lifecycle import fund_admission_position_count
        return fund_admission_position_count(at, connection=connection)

    def _admission_funds(self, currency, at, *, connection):
        """Count globally, mark exposure only in the candidate's currency."""
        from rc6_paper_family_lifecycle import fund_risk_snapshot
        count = self._admission_fund_count(at, connection=connection)
        if not count:
            return 0, ZERO
        funds = fund_risk_snapshot(self.store, currency, at, connection=connection)
        return count, funds["committed"] + funds["exposure"] + funds["redeeming"]

    def _emergency_position_cap(self):
        """Global technical cap, independent of strategy-specific trade sizing."""
        from de_concurrent_risk_capacity_hf6 import derive_emergency_position_cap
        if self.daily_risk is None:
            raise ValueError("CONCURRENT_RISK_NOT_CONFIGURED")
        reference = self.emergency_reference_risk_pct
        return derive_emergency_position_cap(
            soft_stop_pct=self.daily_risk.soft_limit_pct,
            risk_per_trade_fraction=self.risk_pct if reference is None else reference,
            configured=os.getenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "AUTO"),
        )

    def _emergency_position_reference(self):
        reference = self.emergency_reference_risk_pct
        return str(self.risk_pct if reference is None else reference)

    def _emergency_position_preview(self, at, emergency_cap, features):
        """Advisory count from one read snapshot; the locked guard remains authoritative."""
        from de_concurrent_risk_capacity_hf6 import emergency_position_guard
        from rc6_paper_family_lifecycle import future_positions
        with closing(self.store.connect()) as connection, connection:
            connection.execute("BEGIN")
            spot_count = len(spot_ledger.positions_at(connection, aware_datetime(at))[0])
            future_count = len(future_positions(
                self.store, connection=connection, active_only=True, as_of=at))
            fund_count = self._admission_fund_count(at, connection=connection)
        open_count = spot_count + future_count + fund_count
        features["emergency_position_preview"] = {
            "spot": spot_count, "futures": future_count, "funds": fund_count,
            "total": open_count, "cap": emergency_cap,
            "as_of": aware_datetime(at).isoformat(),
        }
        return emergency_position_guard(open_count, emergency_cap=emergency_cap)

    def _future_locked_admission(self, q, at, candidate_notional, emergency_cap,
                                 candidate_risk,
                                 *, connection, features=None):
        error = self._future_market_source_error(q, at, diagnostic=features)
        if error:
            return error
        error = self._runtime_preopen_error(q, connection=connection)
        if error:
            return error
        error = q.time_error(
            at, require_trade=True, max_age_seconds=self.quote_max_age_seconds,
            max_trade_age_seconds=self.trade_max_age_seconds)
        if error:
            return error
        from rc6_a3_future_contract_policy import admission_error as future_admission_error
        error = future_admission_error(at, q.contract)
        if error:
            return error
        if self.daily_risk:
            stale = {}
            error = self.daily_risk.admission_error(
                q.currency, at, connection=connection, quotes={q.symbol: q}, stale_evidence=stale)
            if stale and features is not None and error == "DAILY_RISK_STALE_MARKS":
                features["daily_risk_block"] = dict(stale, stage="FUTURES_ADMISSION", locked=True)
            if error:
                return error
        from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity, ConcurrentRiskGateError
        try:
            capacity = portfolio_capacity(self, q.currency, at, candidate_risk=candidate_risk,
                                          connection=connection, quotes={q.symbol: q})
            if not capacity.admitted:
                return capacity.reason
        except ConcurrentRiskGateError as exc:
            exc.record_block(features, "FUTURES_LOCKED")
            return str(exc)
        from de_concurrent_risk_capacity_hf6 import emergency_position_guard
        from rc6_paper_family_lifecycle import future_positions
        all_future_open = future_positions(
            self.store, connection=connection, active_only=True, as_of=at)
        spot_open = spot_ledger.positions_at(connection, aware_datetime(at))[0]
        fund_count, fund_exposure = self._admission_funds(q.currency, at, connection=connection)
        open_count = len(spot_open) + len(all_future_open) + fund_count
        if features is not None:
            features["emergency_position_locked"] = {
                "spot": len(spot_open), "futures": len(all_future_open), "funds": fund_count,
                "total": open_count, "cap": emergency_cap,
                "as_of": aware_datetime(at).isoformat(),
            }
        if emergency_position_guard(open_count, emergency_cap=emergency_cap):
            return "EMERGENCY_POSITION_CAP"
        # The emergency cap is global; preserve the existing currency-scoped
        # concentration/exposure policy rather than equating slots with cash.
        future_open = [row for row in all_future_open if row["currency"] == q.currency]
        if any(row["symbol"] == q.symbol for row in future_open):
            return "FUTURES_POSITION_ALREADY_OPEN"
        import ck_policy_gate_hf6 as policy_gate
        if policy_gate.active_policies().get("sector_concentration") == "BINDING":
            from rc6_paper_family_lifecycle import future_position_contract
            same_underlying = sum(future_position_contract(row).underlying == q.contract.underlying
                                  for row in future_open)
            if same_underlying >= int(os.getenv("PAPER_MAX_POSITIONS_PER_SECTOR", "2")):
                return "FUTURES_UNDERLYING_CONCENTRATION_CAP"
        equity_row = connection.execute("""SELECT equity FROM paper_equity_by_currency
          WHERE currency=? ORDER BY id DESC LIMIT 1""", (q.currency,)).fetchone()
        capital = self.initial_balances[q.currency]
        if equity_row:
            capital = min(capital, max(ZERO, decimal_value(
                equity_row[0], "equity", nonnegative=True)))
        spot_exposure = sum((
            D(p["entry_price"]) * D(p["quantity"]) * self._position_multiplier(p)
            for p in spot_open if p["currency"] == q.currency), ZERO)
        future_exposure = self._future_exposure(q.currency, connection=connection, as_of=at)
        if spot_exposure + future_exposure + fund_exposure + candidate_notional > capital * self.max_total_exposure_pct:
            return "FUTURES_TOTAL_EXPOSURE_CAP"
        # Sizing can outlive a READY pulse. Preserve the earlier vetoes and
        # recheck EXIT at the same locked instant as price, contract and risk.
        if self.require_supervisor:
            from bm_exit_supervisor import admission_error
            if connection is None or not connection.in_transaction:
                return "EXIT_ADMISSION_TRANSACTION_REQUIRED"
            receipt = {}
            error = admission_error(self.store, at, connection=connection, evidence=receipt)
            if features is not None:
                features["exit_admission"] = {**receipt, "reason": error or "READY", "locked": True}
            return error
        return ""

    def _future_market_source_error(self, q, at=None, *, diagnostic=None):
        if os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST":
            return "A3_VISOR_PROFILE_REQUIRED" if q and q.a3_book_evidence is not None else ""
        if q is not None and self.a3_future_feed is not None:
            checked_at = at or self.execution_time(q)
            compare = getattr(self.a3_future_feed, "current_diagnostic", None)
            if diagnostic is not None and callable(compare):
                valid, evidence = compare(q, checked_at)
                if not valid:
                    diagnostic["future_source_diagnostic"] = evidence
            else:
                valid = self.a3_future_feed.current(q, checked_at)
            if valid:
                return ""
        elif diagnostic is not None:
            diagnostic["future_source_diagnostic"] = {"reason": "A3_VISOR_FEED_OR_QUOTE_ABSENT"}
        return "IOL_FUTURES_BOOK_UNVERIFIED"

    def _future_quote_callback(self, q, lifecycle_id, event_id, phase, clock):
        """Fence an executable quote again under the financial transaction."""
        from rc6_paper_runtime_safety import runtime_admission_context
        runtime_book, safety_error = runtime_admission_context(self.store)
        if safety_error:
            raise ValueError(safety_error)
        if not runtime_book:
            return None
        def commit(connection, _result):
            error = self._future_market_source_error(q)
            if error:
                raise ValueError(error)
            _commit_future_quote_proof(
                connection, q=q, lifecycle_id=lifecycle_id, event_id=event_id, phase=phase, at=clock.at)

        return commit

    def _open_future(self, q: Quote, score: Decimal, features: dict):
        source_error = self._future_market_source_error(q, diagnostic=features)
        if source_error:
            return False, source_error, None
        gate_error = self._preopen_admission_error(q)
        if gate_error:
            return False, gate_error, None
        contract = q.contract
        try:
            currency, market = q.monetary_identity()
        except ValueError as exc:
            return False, str(exc), None
        if (contract is None or contract.family != "FUTUROS"
                or q.asset_class != "FUTUROS"
                or market != "A3" or contract.market != "A3"
                or contract.currency != currency
                or contract.symbol != q.symbol
                or contract.settlement != q.settlement
                or contract.paper_margin_policy != "CONSERVATIVE_NOTIONAL_RATE"
                or contract.paper_margin_rate != D("1")):
            return False, "FUTURES_EXACT_PAPER_CONTRACT_REQUIRED", None
        if q.a3_book_evidence is None:
            if os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST":
                return False, "A3_NATIVE_FUTURES_IDENTITY_UNVERIFIED", None
            if not str(q.metadata_source or "").startswith("PPI_CATALOG:"):
                return False, "FUTURES_PPI_PRIMARY_IDENTITY_REQUIRED", None
        from rc6_paper_family_lifecycle import (_validate_future_contract, _FutureBrokerClock,
            _FUTURE_LOCKED_BROKER_COMMIT)
        try:
            _validate_future_contract(contract)
            contract.price(q.bid, price_kind="QUOTE")
            contract.price(q.ask, price_kind="QUOTE")
            if q.last_kind == "TRADE":
                contract.price(q.last, price_kind="TRADE")
        except ValueError as exc:
            return False, str(exc), None
        at, error = self._timed_admission(q, features=features)
        if error:
            return False, error, None
        if q.opening_block_reason:
            return False, q.opening_block_reason, None
        from rc6_a3_public_fee_diagnostic import diagnostic, native_forward
        if native_forward(q, at):
            fees = diagnostic()
            features["future_fee_observation"] = fees
            features["economics"] = {**(features.get("economics") or {}),
                "passed": False, "state": fees["binding_error"], "decision_effect": "BLOCK",
                "entry_authority": False}
            return False, fees["binding_error"], None
        if self.economics_mode == "BINDING":
            return False, "FUTURES_EXACT_COST_MODEL_REQUIRED_FOR_BINDING_ECONOMICS", None
        if self.ai_mode == "BINDING":
            return False, "FUTURES_AI_BINDING_PATH_NOT_VALIDATED", None
        try:
            import ck_policy_gate_hf6 as policy_gate
            # Equity sector groups cannot be an authority for DLR. Its binding
            # concentration guard uses the durable underlying under the same lock.
            if any(str(value or "").upper() == "BINDING"
                   for key, value in policy_gate.active_policies().items()
                   if key not in {"sector_concentration", "sector_limit"}):
                return False, "FUTURES_BINDING_LEARNING_POLICY_NOT_VALIDATED", None
        except Exception:
            return False, "FUTURES_POLICY_AUTHORITY_UNAVAILABLE", None
        if D(q.bid) <= 0 or D(q.ask) < D(q.bid) or D(q.ask_size) <= 0:
            return False, "FUTURES_BOOK_INVALID", None
        if self.family_paper.active_future(q.symbol):
            return False, "FUTURES_POSITION_ALREADY_OPEN", None
        if self.daily_risk is None:
            return False, "CONCURRENT_RISK_NOT_CONFIGURED", None

        try:
            emergency_cap, emergency_cap_source = self._emergency_position_cap()
        except ValueError:
            return False, "EMERGENCY_POSITION_CAP_CONFIG_INVALID", None

        features.update(emergency_position_cap=emergency_cap,
                        emergency_position_cap_source=emergency_cap_source,
                        emergency_position_reference_risk_fraction=self._emergency_position_reference())
        try:
            preview_error = self._emergency_position_preview(at, emergency_cap, features)
        except ValueError as exc:
            return False, str(exc), None
        if preview_error:
            return False, preview_error, None

        entry = contract.executable_fill(q.ask * (1 + self.slippage), side="BUY")
        stop = entry * (1 - self.stop_loss_pct)
        target = entry * (1 + self.target_gain_pct)
        modeled_stop = contract.executable_fill(stop * (1 - self.slippage), side="SELL")
        capital, capital_source = self._risk_capital(currency)
        step = contract.quantity_step
        if step < 1 or step != step.to_integral_value():
            return False, "FUTURES_INTEGER_CONTRACT_STEP_REQUIRED", None

        per_contract_notional = contract.notional(entry, step)
        entry_cost_one = self._future_cost(entry, step, contract)
        stop_cost_one = self._future_cost(modeled_stop, step, contract)
        stop_loss_one = abs(contract.pnl(entry, modeled_stop, step)) + entry_cost_one + stop_cost_one
        if stop_loss_one <= 0:
            return False, "FUTURES_RISK_MODEL_INVALID", None
        from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity, ConcurrentRiskGateError
        try:
            shared_capacity = portfolio_capacity(self, currency, at, quotes={q.symbol: q})
        except ConcurrentRiskGateError as exc:
            exc.record_block(features, "FUTURES_CAPACITY")
            return False, str(exc), None
        risk_budget = min(capital * self.risk_pct, shared_capacity.remaining_before_candidate)
        by_risk = (risk_budget / stop_loss_one).to_integral_value(ROUND_DOWN) * step
        cash = max(ZERO, self._cash(as_of=at, currency=currency))
        by_cash = (cash / (per_contract_notional + entry_cost_one)).to_integral_value(ROUND_DOWN) * step
        by_book = (D(q.ask_size) * self.participation / step).to_integral_value(ROUND_DOWN) * step
        by_position_cap = (
            capital * self.max_position_pct / per_contract_notional
        ).to_integral_value(ROUND_DOWN) * step
        with self.store.connect() as connection:
            current_exposure = sum((
                D(p["entry_price"]) * D(p["quantity"]) * self._position_multiplier(p)
                for p in spot_ledger.positions_at(connection, aware_datetime(at))[0]
                if p["currency"] == currency), ZERO)
            try:
                fund_count, fund_exposure = self._admission_funds(currency, at, connection=connection)
            except ValueError as exc:
                return False, str(exc), None
            current_exposure += fund_exposure + self._future_exposure(currency, connection=connection, as_of=at)
        exposure_remaining = max(
            ZERO, capital * self.max_total_exposure_pct - current_exposure)
        by_total_cap = (
            exposure_remaining / per_contract_notional
        ).to_integral_value(ROUND_DOWN) * step
        qty = min(by_risk, by_cash, by_book, by_position_cap, by_total_cap)
        if qty <= 0:
            return False, "FUTURES_CAPITAL_LIQUIDITY_OR_RISK_INSUFFICIENT", None
        try:
            qty = contract.quantity(qty)
        except ValueError as exc:
            return False, "FUTURES_CONTRACT_QUANTITY_INVALID:" + str(exc), None

        notional = contract.notional(entry, qty)
        entry_cost = self._future_cost(entry, qty, contract)
        lifecycle_id = "PAPER-FUT-" + uuid.uuid4().hex
        event_id = lifecycle_id + ":OPEN"
        features.update({
            "future_execution": "SPECIALIZED_PAPER_LIFECYCLE",
            "fund_count_at_sizing": fund_count,
            "fund_exposure_at_sizing": str(fund_exposure),
            "financial_contract": asdict(contract),
            "side": "LONG",
            "entry_price": str(entry),
            "stop_loss_price": str(stop),
            "take_profit_price": str(target),
            "cash_multiplier": str(contract.cash_multiplier),
            "paper_margin_policy": contract.paper_margin_policy,
            "paper_margin_rate": str(contract.paper_margin_rate),
            "margin_reserved": str(contract.cash_required(entry, qty)),
            "notional": str(notional),
            "entry_cost_model": str(entry_cost),
            "cost_model_scope": "PAPER_ESTIMATE_NOT_BROKER_MARGIN",
            "quantity": str(qty),
            "risk_budget": str(risk_budget),
            "qty_by_risk": str(by_risk),
            "qty_by_cash": str(by_cash),
            "qty_by_liquidity": str(by_book),
            "qty_by_position_cap": str(by_position_cap),
            "qty_by_total_cap": str(by_total_cap),
            "risk_capital": str(capital),
            "risk_capital_source": capital_source,
            "emergency_position_cap": emergency_cap,
            "emergency_position_cap_source": emergency_cap_source,
            "max_hold_minutes": int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360")),
            "real_routes_used": [],
        })
        if "entry_signal_inputs" in features:
            features["entry_signal_inputs"]["quantity"] = str(qty)

        clock = _FutureBrokerClock(at, lambda: self.execution_time(q))

        def locked_guard(connection):
            key_error=self._decision_key_error(connection,features)
            if key_error:
                return key_error
            error = self._future_locked_admission(
                q, clock.at, notional, emergency_cap,
                stop_loss_one * qty / step, connection=connection, features=features)
            if not error:
                mark_lineage(features, "intent", self)
            return error

        def commit_evidence(connection, result):
            error = self._future_market_source_error(q)
            if error:
                raise ValueError(error)
            evidence = _atomic_admission_snapshot(q, features, lifecycle_id, clock.at,
                self.execution_time(q), score, financial_commit=result)
            sha = _insert_evidence_snapshot(connection, evidence)
            features.update(financial_admission_snapshot_key=evidence["decision_key"],
                            financial_admission_snapshot_sha256=sha)

        try:
            result = self.family_paper.open_future(
                contract, lifecycle_id=lifecycle_id, event_id=event_id,
                entry_price=entry, quantity=qty, entry_cost=entry_cost,
                occurred_at=at, detail=features, _broker_clock=clock,
                book_at=q.book_at, max_mark_age_seconds=self.quote_max_age_seconds,
                cash_guard=lambda connection: self._cash(
                    as_of=clock.at, currency=currency, connection=connection,
                    for_execution=True),
                admission_guard=locked_guard, commit_evidence=commit_evidence,
                _runtime_broker_authority=_FUTURE_LOCKED_BROKER_COMMIT)
        except ValueError as exc:
            return False, str(exc), None
        mark_lineage(features, "entry_fill_committed", self)
        if self.daily_risk:
            self.daily_risk.evaluate(clock.at, quotes={q.symbol: q})
        self.store.event(
            "PAPER_FUTURE_OPEN",
            f"{q.symbol} LONG {qty} @ {entry}; reserve={result['margin_reserved']}; real_routes=[]",
            lifecycle_id)
        return True, "FUTURES_PAPER_OPENED_SIMULATED", lifecycle_id

    def _close_future(self, q, position, reason):
        if self._future_market_source_error(q):
            return False
        from rc6_paper_family_lifecycle import (future_position_contract, _FutureBrokerClock,
            _FUTURE_LOCKED_BROKER_COMMIT)
        try:
            contract = future_position_contract(position)
            if (q.symbol, q.asset_class, q.market, q.currency, q.settlement) != (
                    contract.symbol, "FUTUROS", contract.market, contract.currency, contract.settlement):
                return False
            q = replace(q, contract=contract)
            contract.price(q.bid, price_kind="QUOTE")
            contract.price(q.ask, price_kind="QUOTE")
            if D(q.bid) <= 0 or D(q.ask) < D(q.bid) or D(q.bid_size) <= 0:
                return False
        except (ValueError, TypeError, KeyError):
            return False
        at = self.execution_time(q)
        if q.time_error(at, max_age_seconds=self.quote_max_age_seconds):
            return False
        if D(q.bid) <= 0:
            return False
        exit_price = contract.executable_fill(q.bid * (1 - self.slippage), side="SELL")
        qty = decimal_value(position["quantity"], "cantidad futura", positive=True)
        if D(q.bid_size) * self.participation < qty:
            return False
        exit_cost = self._future_cost(exit_price, qty, contract)
        event_id = (
            f"{position['lifecycle_id']}:CLOSE:{q.book_at or q.observed_at}:{reason}")
        clock = _FutureBrokerClock(at, lambda: self.execution_time(q))
        try:
            if reason in {"EOD_PAPER", "EXPIRY", "OVERNIGHT_CARRY_EXIT"}:
                mark_id = f"{position['lifecycle_id']}:PAPER_CUT:{q.book_at}"
                settlement_mark_args = dict(
                    lifecycle_id=position["lifecycle_id"],
                    event_id=mark_id,
                    mark_price=q.bid, book_at=q.book_at,
                    settlement=True, max_mark_age_seconds=self.quote_max_age_seconds,
                    detail={"source": (q.metadata_source if q.a3_book_evidence is not None
                                       else "PPI_BOOK_PAPER_EOD_VARIATION"),
                            "broker_settlement": "NO_VERIFICADO", "reason": reason},
                    _runtime_broker_authority=_FUTURE_LOCKED_BROKER_COMMIT,
                    _broker_clock=clock,
                    cash_guard=lambda c: self._cash(clock.at, contract.currency, connection=c, for_execution=True),
                    commit_evidence=self._future_quote_callback(
                        q, position["lifecycle_id"], mark_id, "MARK", clock))
                try:
                    self.family_paper.mark_future(contract, occurred_at=at,
                                                  **settlement_mark_args)
                except ValueError as mark_error:
                    if str(mark_error) != "FUTURES_MARK_EVENT_COLLISION":
                        raise
                    # A previous variation may have committed before a CLOSE
                    # failure. Reuse only the ledger's identical economic
                    # request, after checking the Book is fresh *now* above.
                    self.family_paper.mark_future(contract, occurred_at=None,
                                                  **settlement_mark_args)
            result = self.family_paper.close_future(
                contract, lifecycle_id=position["lifecycle_id"], event_id=event_id,
                exit_price=exit_price, exit_cost=exit_cost,
                book_at=q.book_at or q.observed_at, occurred_at=clock.at, _broker_clock=clock,
                reason=reason, expiry=(reason == "EXPIRY"),
                max_mark_age_seconds=self.quote_max_age_seconds,
                _runtime_broker_authority=_FUTURE_LOCKED_BROKER_COMMIT,
                commit_evidence=self._future_quote_callback(
                    q, position["lifecycle_id"], event_id, "CLOSE", clock))
        except ValueError:
            return False
        if self.daily_risk:
            self.daily_risk.evaluate(clock.at, quotes={q.symbol: q})
        self.store.event(
            "PAPER_FUTURE_CLOSE",
            f"{q.symbol} @ {exit_price}; reason={reason}; pnl={result.get('realized_pnl')}; real_routes=[]",
            position["lifecycle_id"])
        return True

    def _future_exit_state(self, position, at, state, reason="", *, cause=None, attempted=False):
        """Durable futures intent; the lifecycle ledger remains fill authority."""
        key=position["lifecycle_id"]
        with self.store.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            actual=c.execute("SELECT status,closed_at FROM paper_future_positions WHERE lifecycle_id=?",(key,)).fetchone()
            previous=c.execute("SELECT state,cause,due_at,supervised_at,attempts FROM paper_future_exit_intents WHERE lifecycle_id=?",(key,)).fetchone()
            if not actual:
                return "WATCH_POSITION_MISSING"
            if previous and utc_microseconds(at)<utc_microseconds(previous["supervised_at"]):
                return "WATCH_INVALID_CLOCK"
            cause=(previous["cause"] if previous else None) or cause
            due=(previous["due_at"] if previous else None) or (at if cause else None)
            if actual[0]=="CLOSED":
                # Preserve the first due instant. Completion cannot predate the
                # financial release when the close waited for another writer.
                if actual[1] and utc_microseconds(actual[1]) > utc_microseconds(at):
                    at = actual[1]
                state="CLOSED"
                reason="Canonical futures close event committed"
            elif cause and state.startswith("WATCH_"):
                state="EXIT_PENDING_"+state[6:]
            c.execute("""INSERT INTO paper_future_exit_intents VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(lifecycle_id) DO UPDATE SET state=excluded.state,cause=excluded.cause,
              due_at=excluded.due_at,blocked_reason=excluded.blocked_reason,
              supervised_at=excluded.supervised_at,attempts=excluded.attempts""",
              (key,state,cause,due,reason,at,(previous["attempts"] if previous else 0)+int(attempted)))
            return state

    def _future_time_exit_cause(self, position, contract, at):
        opened=aware_datetime(position["opened_at"])
        now=aware_datetime(at)
        elapsed=(utc_microseconds(now)-utc_microseconds(opened))/60_000_000
        if elapsed<0:
            raise ValueError("FUTURE_SUPERVISION_CLOCK_ROLLBACK")
        metadata=json.loads(position.get("metadata_json") or "{}")
        max_hold=int(metadata.get("max_hold_minutes") or os.getenv("PAPER_MAX_HOLD_MINUTES","360"))
        if opened.astimezone(TZ).date()<now.astimezone(TZ).date():
            return "OVERNIGHT_CARRY_EXIT"
        if elapsed>=max_hold:
            return "MAX_HOLD_PAPER"
        from rc6_a3_future_contract_policy import exit_due
        if exit_due(now,contract):
            return "EXPIRY" if utc_microseconds(now)>=utc_microseconds(contract.expires_at) else "EOD_PAPER"
        return ""

    def _on_future_quote(self, q: Quote, *, allow_new_openings=True,
                         opening_block_reason="", evaluate_when_blocked=False):
        from rc6_paper_family_lifecycle import _FUTURE_LOCKED_BROKER_COMMIT, _FutureBrokerClock
        at = self.execution_time(q)
        position = self.family_paper.active_future(q.symbol)
        if position:
            try:
                from rc6_paper_family_lifecycle import future_position_contract
                restored = future_position_contract(position)
                if (q.symbol, q.asset_class, q.market, q.currency, q.settlement) != (
                        position["symbol"], "FUTUROS", position["market"], position["currency"], position["settlement"]):
                    self._future_exit_state(position,at,"WATCH_IDENTITY_MISMATCH","Exact futures identity required")
                    return
                q = replace(q, contract=restored)
            except (TypeError, ValueError, KeyError):
                self._future_exit_state(position,at,"WATCH_INVALID_CONTRACT","Durable futures contract unavailable")
                return
        if q.contract is None or q.contract.family != "FUTUROS":
            return
        if position:
            try:
                time_cause=self._future_time_exit_cause(position,q.contract,at)
            except (ValueError,TypeError,KeyError):
                self._future_exit_state(position,at,"WATCH_INVALID_CLOCK","Futures supervision clock invalid")
                return
            source_error = self._future_market_source_error(q, at)
            if source_error:
                self._future_exit_state(position, at, "WATCH_MARKET_SOURCE_UNVERIFIED",
                                        source_error, cause=time_cause or None)
                return
            error=q.time_error(at,max_age_seconds=self.quote_max_age_seconds)
            if error:
                self._future_exit_state(position,at,"WATCH_STALE_QUOTE",error,cause=time_cause or None)
                return
            try:
                q.contract.price(q.bid,price_kind="QUOTE")
                q.contract.price(q.ask,price_kind="QUOTE")
                if D(q.bid)<=0 or D(q.ask)<D(q.bid):
                    raise ValueError("FUTURES_BOOK_INVALID")
            except ValueError as exc:
                self._future_exit_state(position,at,"WATCH_INVALID_BOOK",str(exc),cause=time_cause or None)
                return
            mark_id = f"{position['lifecycle_id']}:MARK:{q.book_at or q.observed_at}"
            clock = _FutureBrokerClock(at, lambda: self.execution_time(q))
            try:
                mark_args = dict(
                    lifecycle_id=position["lifecycle_id"],
                    event_id=mark_id, mark_price=q.bid,
                    book_at=q.book_at or q.observed_at,
                    detail={"source": q.metadata_source if q.a3_book_evidence is not None else "PPI_BOOK"},
                    max_mark_age_seconds=self.quote_max_age_seconds,
                    _runtime_broker_authority=_FUTURE_LOCKED_BROKER_COMMIT,
                    _broker_clock=clock,
                    commit_evidence=self._future_quote_callback(
                        q, position["lifecycle_id"], mark_id, "MARK", clock))
                try:
                    self.family_paper.mark_future(q.contract, occurred_at=at, **mark_args)
                except ValueError as mark_error:
                    if str(mark_error) != "FUTURES_MARK_EVENT_COLLISION":
                        raise
                    # An identical, already-recorded economic Book is not a new
                    # mark.  The ledger compares the stored request and price;
                    # only its idempotent replay may resume exit supervision.
                    # Quote freshness at the *current* clock was checked above.
                    self.family_paper.mark_future(q.contract, occurred_at=None, **mark_args)
                position = self.family_paper.active_future(q.symbol) or position
                at = clock.at
                time_cause = time_cause or self._future_time_exit_cause(position, q.contract, at)
            except ValueError:
                self._future_exit_state(position,at,"WATCH_INVALID_MARK","Canonical mark rejected",cause=time_cause or None)
                return
            risk_row = None
            if self.daily_risk:
                risk_row = self.daily_risk.evaluate(
                    at, quotes={q.symbol: q}).get(q.currency)
            metadata = json.loads(position.get("metadata_json") or "{}")
            stop = D(metadata.get("stop_loss_price"), "-1")
            target = D(metadata.get("take_profit_price"), "-1")
            with self.store.connect() as c:
                previous=c.execute("SELECT cause FROM paper_future_exit_intents WHERE lifecycle_id=?",(position["lifecycle_id"],)).fetchone()
            reason=(previous[0] if previous else None) or ""
            if not reason and risk_row and risk_row.get("state") != "READY":
                reason = "DAILY_RISK_" + str(risk_row.get("state") or "UNKNOWN")
            elif not reason and stop > 0 and D(q.bid) <= stop:
                reason = "STOP_PAPER"
            elif not reason and target > 0 and D(q.bid) >= target:
                reason = "TAKE_PROFIT_PAPER"
            if not reason:
                reason=time_cause
            if reason:
                self._future_exit_state(position,at,"EXIT_DUE","Futures exit intent committed",cause=reason)
                closed=self._close_future(q,position,reason)
                self._future_exit_state(position,at,"CLOSED" if closed else "EXIT_PENDING_EXECUTION",
                    "Fill committed" if closed else "Fresh executable depth or canonical close required",
                    cause=reason,attempted=True)
            else:
                self._future_exit_state(position,at,"OPEN","Within supervised futures parameters")
            return

        if (not allow_new_openings or opening_block_reason) and not evaluate_when_blocked:
            return
        action, score, reason, features = self._decide_future(q)
        mark_lineage(features, "decision", self)
        bucket = q.observed_at[:16]
        key = (
            f"futures-dlr-paper-v1:{q.symbol}:{q.asset_class}:{q.settlement}:"
            f"{q.currency}:{q.market}:{bucket}:{action}")
        if not self.store.record_decision(key, q, action, score, reason, features):
            return
        if action != "BUY":
            return
        if not allow_new_openings or opening_block_reason:
            self.store.record_gates(q, key, "APPROVE", "NOT_USED", "NOT_EVALUATED",
                                    "BLOCKED", opening_block_reason or "OPENING_NOT_AUTHORIZED",
                                    detail=features)
            return
        features["economics"] = {
            "passed": False,
            "state": "FUTURES_FIXED_COMPONENTS_NOT_EXACT",
            "decision_effect": ("BLOCK" if self.economics_mode == "BINDING" else "SHADOW"),
        }
        features["economics_mode"] = self.economics_mode
        features["native_decision_key"]=key
        opened, gate_reason, lifecycle_id = self._open_future(q, score, features)
        self.store.record_gates(
            q, key, "APPROVE", "NOT_USED",
            "APPROVE" if opened else "BLOCKED",
            "OPENED_SIMULATED" if opened else "BLOCKED",
            gate_reason, paper_id=lifecycle_id, detail=features)

    def _decide_future(self, q):
        """Explicit DLR PAPER signal; equity decide() has no FUTUROS authority."""
        from rc6_performance.lineage import frozen_source, resolved_configuration
        from rc6_performance.common import digest
        from rc6_a3_public_fee_diagnostic import diagnostic, native_forward
        started = native_clock(self)
        forward_fees = native_forward(q, started or q.observed_at)
        fee_observation = diagnostic() if forward_fees else None
        if forward_fees:
            fee_config = {"future_fee_rate": None, "future_fee_observation": digest(fee_observation)}
        else:
            import au_fee_schedule
            fee_config = {"future_fee_rate": str(au_fee_schedule.costo_por_tramo("FUTUROS"))}
        configuration = resolved_configuration(self, quote=q, decision_at=started)
        configuration["configuration_fingerprint"] = digest({
            "engine_configuration": configuration["configuration_fingerprint"],
            "strategy_version": "futures-dlr-paper-v1",
            **({"event_selection": VISOR_SPACING_POLICY, "history": VISOR_HISTORY_POLICY,
                "max_snapshots": VISOR_SNAPSHOT_LIMIT, "max_events": VISOR_TRADE_LIMIT}
               if q.metadata_source == "A3_VISOR_SEQUENCED" else {}),
            **fee_config,
            "future_policy": "EXACT_DLR_2026_CONSERVATIVE_NOTIONAL_RATE_1"})
        configuration["configuration_scope"] = (
            "RESOLVED_FUTURES_DLR_PAPER_ENGINE+PARTIAL_NATIVE_FEE_STATUS+EXACT_POLICY"
            if forward_fees else "RESOLVED_FUTURES_DLR_PAPER_ENGINE+FEE+EXACT_POLICY")
        lineage = {**frozen_source(), **configuration,
                   "strategy_id": "futures-dlr-paper-v1",
                   "strategy_version": "futures-dlr-paper-v1",
                   "signal_started_at": started}
        action, score, reason, features = self._future_signal_components(q)
        if fee_observation is not None:
            features["future_fee_observation"] = fee_observation
        lineage.update(signal_at=native_clock(self),
                       clock_mode="NATIVE" if self.clock_fn else "EVENT_TIME_SIMULATION_UNVERIFIED")
        features.update(performance_lineage=lineage, reason_code=reason)
        return action, score, reason, features

    def _future_signal_components(self, q):
        """Frozen mathematical DLR baseline with causal input capture only."""
        from rc6_paper_family_lifecycle import _validate_future_contract
        features = {"family": "FUTUROS", "strategy": "futures-dlr-paper-v1",
                    "execution": "SPECIALIZED_PAPER_LIFECYCLE", "score_is_probability": False}
        source_error = self._future_market_source_error(q, diagnostic=features)
        if source_error:
            return "HOLD", ZERO, source_error, features
        try:
            _validate_future_contract(q.contract)
            if q.a3_book_evidence is None:
                if os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST":
                    raise ValueError("A3_NATIVE_FUTURES_IDENTITY_UNVERIFIED")
                if not str(q.metadata_source or "").startswith("PPI_CATALOG:"):
                    raise ValueError("FUTURES_PPI_PRIMARY_IDENTITY_REQUIRED")
            if q.contract.key != (q.symbol, q.asset_class, q.market, q.currency, q.settlement):
                raise ValueError("FUTURES_QUOTE_CONTRACT_IDENTITY_MISMATCH")
            exit_evidence = {}
            at, error = self._timed_admission(q, exit_evidence=exit_evidence)
            if error:
                if exit_evidence and (error.startswith("EXIT_") or "NEEDS_SUPERVISION" in error):
                    features["exit_admission"] = {**exit_evidence, "reason": error}
                    if (_family_operable("FUTUROS") and not q.opening_block_reason
                            and q.a3_book_evidence is not None and D(q.ask) >= D(q.bid) > 0
                            and D(q.ask_size) > 0):
                        features["exit_signal_shadow"] = _withheld_exit_shadow(q, at)
                raise ValueError(error)
            if not _family_operable("FUTUROS") or q.opening_block_reason:
                raise ValueError(q.opening_block_reason or "FUTURES_DISABLED_BY_SCOPE")
            if D(q.bid) <= 0 or D(q.ask) < D(q.bid) or D(q.ask_size) <= 0:
                raise ValueError("FUTURES_BOOK_INVALID")
        except (ValueError, TypeError) as exc:
            return "HOLD", ZERO, str(exc), features
        return self._future_score(q, at, exit_evidence, features)

    def _future_score(self, q, at, exit_evidence, features):
        # Preserve a usable native vector byte for byte. A dense market can
        # exhaust twenty observations before spanning the required 420 s.
        visor = q.metadata_source == "A3_VISOR_SEQUENCED"
        size = max(20, self.signal_min_samples)
        history = self.store.signal_prices(q, at, limit=VISOR_TRADE_LIMIT if visor else size,
                                           window_minutes=self.signal_window_minutes)
        deeper = visor and len(history) > size
        values = NativeSignalPrices(history[-size:], history.observations[-size:]) if deeper else history
        values, temporal = self._signal_prices_for_scoring(values, q, at)
        if deeper and temporal["reason_code"] in {"SIGNAL_EVENT_INTERVAL_TOO_SHORT", "SIGNAL_EVENT_SPAN_INSUFFICIENT"}:
            candidate, checked = self._signal_prices_for_scoring(history, q, at)
            extended = checked["temporal_ready"] and candidate.vector_selection == VISOR_SPACING_POLICY
            if extended:
                values, temporal = candidate, checked
            features["visor_history"] = {"policy": VISOR_HISTORY_POLICY, "events": len(history),
                                         "extended": extended}
        features["samples"] = len(values)
        features["entry_signal_inputs"] = self._entry_signal_inputs(values, q, at)
        if len(values) < self.signal_min_samples:
            return "HOLD", ZERO, "FUTURES_NATIVE_WARMUP_INCOMPLETE", features
        if not temporal['temporal_ready']:
            return 'HOLD', ZERO, temporal['reason_code'], features
        short = sum(values[-3:], ZERO) / D(3)
        long = sum(values[-min(8, len(values)):], ZERO) / D(min(8, len(values)))
        momentum = short / long - 1 if long else ZERO
        spread = q.ask / q.bid - 1
        score = max(ZERO, min(D(1), D("0.5") + momentum * D(40) - spread * D(10)))
        features.update(momentum=str(momentum), spread=str(spread), score=str(score),
                        signal_window_minutes=self.signal_window_minutes,
                        paper_threshold=str(self.threshold(at)),
                        entry_signal_inputs=self._entry_signal_inputs(
                            values, q, at, momentum=momentum, spread=spread))
        features["candidate"] = {"action": "BUY", "score": str(score),
                                 "score_threshold": features["paper_threshold"]}
        if spread > D("0.02"):
            return "HOLD", score, "FUTURES_SPREAD_TOO_WIDE", features
        if score < self.threshold(at):
            return "HOLD", score, "FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD", features
        if exit_evidence:
            features["signal_exit_admission"] = exit_evidence
        return "BUY", score, "FUTURES_SPECIALIZED_DLR_SIGNAL", features

    def supervise_futures(self, at):
        """Existing runtime clock services all active futures independent of scanner."""
        from rc6_paper_family_lifecycle import future_position_contract, future_positions

        switched = os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST"
        live = self.a3_future_feed.active_quotes(at) if switched and self.a3_future_feed is not None else {}
        for position in future_positions(self.store, active_only=True):
            q = (live.get(position["symbol"]) if switched else
                 self.store.latest_quote({**position, "asset_class": "FUTUROS"}))
            if q is not None:
                self._on_future_quote(q, allow_new_openings=False)
                continue
            source_error = self._future_market_source_error(None)
            state = "WATCH_MARKET_SOURCE_UNVERIFIED" if source_error else "WATCH_NO_QUOTE"
            try:
                cause = self._future_time_exit_cause(position, future_position_contract(position), at)
                self._future_exit_state(position, at, state, source_error or "No exact futures book",
                                        cause=cause or None)
            except (ValueError, TypeError, KeyError):
                self._future_exit_state(position, at, "WATCH_INVALID_CONTRACT",
                                        "Futures supervision requires durable contract")

    def _open(self, q: Quote, score: Decimal, features: dict):
        if type(features) is dict:
            features.pop("specialized_verification", None)
        gate_error = self._preopen_admission_error(q)
        if gate_error:
            return False, gate_error, None
        try:
            family = family_name(q.asset_class)
            currency, market = q.monetary_identity()
        except ValueError as exc:
            return False, str(exc), None
        income_plan = self._fixed_income_entry_plan(q, features)
        from rc6_fixed_income_event_ledger import NATIVE_MATURITY_MODE
        maturity_entry = income_plan is not None and income_plan.get("mode") == NATIVE_MATURITY_MODE
        full_principal_risk = family == "OPCIONES" or income_plan is not None
        income_capacity_error = ("FI_NATIVE_MATURITY_REVIEWED_LOT_EXCEEDS_CAPACITY" if maturity_entry
                                 else "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY")
        # Direct PAPER callers (including scalping) cannot bypass operator veto.
        operator_hold = paper_entry_hold_reason(family)
        if operator_hold:
            return False, operator_hold, None
        # Contract completeness is an identity prerequisite. Check it before
        # session admission so a missing option contract cannot masquerade as
        # an expiry/session problem.
        if family == "OPCIONES" and q.contract is None:
            return False, "Opción sin contrato financiero explícito", None
        at, error = self._timed_admission(q, features=features)
        if error:
            return False, error, None
        if q.opening_block_reason:
            return False, q.opening_block_reason, None
        error = self._economic_admission(q, features)
        if error:
            return False, error, None
        from rc6_performance.costs import paper_quote_cost_contract
        cost_policy = paper_quote_cost_contract(q, at)
        cost_receipt = cost_policy.diagnostic()
        cost_policy_sha = cost_receipt["policy_sha256"]
        if cost_policy.binding_error(at):
            return False, cost_policy.binding_error(at), None
        if cost_policy_sha != features["economics"]["cost_contract"]["policy_sha256"]:
            return False, "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION", None
        if (family == "OPCIONES" and features.get("strategy") == "OPTION_LONG_UNDERLYING_TREND_PAPER_V1"
                and features.get("cost_policy_sha256") != cost_policy_sha):
            return False, "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION", None
        exact_etf = cost_policy.family == "ETFS"
        if family not in PAPER_POSITION_FAMILIES:
            return False, f"{family} requiere su ciclo financiero específico", None
        if not _family_operable(family):
            return False, f"{family} fuera del alcance operativo RC6", None
        if market != "BYMA":
            return False, "Ejecutor PAPER pendiente para este mercado", None
        if family == "OPCIONES":
            if q.contract is None or q.contract.family != "OPCIONES":
                return False, "Opción sin contrato financiero explícito", None
            if q.contract.option_right not in {"CALL","PUT"} or not q.contract.underlying:
                return False, "Opción sin subyacente/derecho confirmado", None

        # PAPER owns only explicitly BINDING gates. Non-binding policy SQL
        # and verdicts belong to learning outside the native admission path.
        try:
            import ck_policy_gate_hf6 as policy_gate
            import es_policy_context_rc6 as policy_context_provider
            policy_modes = policy_context_provider.admission_modes()
            policy_context = policy_context_provider.admission_evaluation(
                self.store, at=at, modes=policy_modes, candidate={
                    "symbol": q.symbol, "family": family, "market": market,
                    "currency": currency, "settlement": q.settlement,
                    "underlying": q.contract.underlying if q.contract else None,
                })
            policy_evaluation = policy_context["policy_evaluation"]
            features["policy_context_source"] = policy_context.get("source")
            features["sector_mapping"] = policy_context.get("candidate_sector_mapping")
            features["policy_evaluation"] = policy_evaluation
            if policy_evaluation.get("execute_block"):
                self.store.event("POLICY_GATE_BLOCKED",
                                 f"{q.symbol}: {policy_evaluation.get('verdict')}")
                return False, str(policy_evaluation.get("verdict")), None
        except Exception as exc:
            # This path evaluates only BINDING inputs. Unknown authority or
            # unavailable binding evidence cannot grant native admission.
            features["policy_error"] = f"{type(exc).__name__}:{str(exc)[:240]}"
            return False, "POLICY_CONTEXT_UNAVAILABLE_BINDING", None

        capital, capital_source = self._risk_capital(currency)
        factor, step = D(1), D(1)
        if q.contract is not None:
            spec = q.contract
            if ((spec.symbol, spec.family, spec.settlement) != (q.symbol, family, q.settlement)
                    or spec.currency != currency or spec.market != market):
                return False, "Contrato incompatible con esta cotización y libro de caja", None
            factor, step = spec.cash_multiplier, spec.quantity_step
            if step < 1 or step != step.to_integral_value():
                return False, "Este ejecutor de contado requiere cantidades enteras", None
        elif family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
            return False, "Falta confirmar factor de precio/VN y lote del instrumento de renta fija", None
        if D(q.bid) <= 0 or D(q.ask) < D(q.bid) or D(q.ask_size) <= 0:
            return False, "Puntas o profundidad invalidas para una compra simulada", None
        if self.store.open_position(q.symbol):
            return False, "Ya existe una posicion abierta del simbolo", None
        from de_concurrent_risk_capacity_hf6 import (
            emergency_position_guard, full_trade_stop_risk)
        from dh_paper_dynamic_risk_gate_hf6 import (
            ConcurrentRiskGateError, candidate_stop_risk, portfolio_capacity, snapshot_dict)
        if self.daily_risk is None:
            return False, "CONCURRENT_RISK_NOT_CONFIGURED", None
        try:
            emergency_cap, emergency_cap_source = self._emergency_position_cap()
        except ValueError:
            return False, "EMERGENCY_POSITION_CAP_CONFIG_INVALID", None
        features.update(emergency_position_cap=emergency_cap,
                        emergency_position_cap_source=emergency_cap_source,
                        emergency_position_reference_risk_fraction=self._emergency_position_reference())
        try:
            preview_error = self._emergency_position_preview(at, emergency_cap, features)
        except ValueError as exc:
            return False, str(exc), None
        if preview_error:
            self.store.event("REJECTED_PAPER", f"{q.symbol}: cap técnico anti-runaway")
            return False, preview_error, None
        try:
            entry = self._spot_fill_price(q.ask, side="BUY", contract=q.contract, at=at)
            stop = entry * (1 - self.stop_loss_pct)
            modeled_stop_fill = (self._spot_fill_price(stop, side="SELL", contract=q.contract, at=at)
                                 if income_plan is None else None)
        except (ValueError, ArithmeticError) as exc:
            return False, str(exc), None
        if entry <= 0:
            return False, "Precio de entrada no representable", None
        if exact_etf and modeled_stop_fill <= 0:
            return False, "PAPER_ETF_STOP_PRICE_NOT_REPRESENTABLE", None
        target = entry * (1 + self.target_gain_pct)
        # Incluye ambos tramos y deslizamiento de salida, sin afirmar que un
        # stop garantice este precio ante gaps o falta de liquidez. La cantidad
        # se acota por el menor entre el riesgo por trade y la capacidad
        # concurrente que queda hasta el soft stop diario.
        try:
            concurrent_before = portfolio_capacity(
                self, currency, at, quotes={q.symbol:q})
        except ConcurrentRiskGateError as exc:
            exc.record_block(features, "BEFORE_SIZE")
            return False, str(exc), None
        per_trade_risk_budget = capital * self.risk_pct
        concurrent_risk_budget = min(
            per_trade_risk_budget, concurrent_before.remaining_before_candidate)
        if concurrent_risk_budget <= 0:
            self.store.event("REJECTED_PAPER", f"{q.symbol}: riesgo concurrente agotado")
            return False, "CONCURRENT_RISK_BUDGET_EXHAUSTED", None
        cash_available = max(ZERO, self._cash(as_of=at, currency=currency))

        def sizing_fee(price, qty):
            if cost_policy.market_data_identity is not None:
                return cost_policy.leg_cost(price * factor * qty, decision_at=at)
            return self._cost(price * factor, qty, q.asset_class, currency=currency)

        if not exact_etf and full_principal_risk:
            # A long option or a held-to-maturity lot can lose its entire outlay.
            by_risk = self._quantity_in_budget(
                entry * factor, concurrent_risk_budget,
                lambda qty: sizing_fee(entry, qty))
        elif not exact_etf:
            by_risk = self._quantity_in_budget(
                (entry - modeled_stop_fill) * factor, concurrent_risk_budget,
                lambda qty: sizing_fee(entry, qty) + sizing_fee(modeled_stop_fill, qty))
        if not exact_etf:
            by_cash = self._quantity_in_budget(
                entry * factor, cash_available,
                lambda qty: sizing_fee(entry, qty))
        try:
            with self.store.connect() as c:
                by_book = spot_liquidity.available(c,q,'BUY_SIMULATED',self.participation)
                fund_count, fund_exposure = self._admission_funds(currency, at, connection=c)
        except ValueError as exc:
            return False, str(exc), None
        by_position_cap = capital * self.max_position_pct / (entry * factor)
        current_exposure = sum((D(p["entry_price"]) * D(p["quantity"]) * self._position_multiplier(p)
                                for p in self.store.open_positions() if p["currency"] == currency), ZERO)
        current_exposure += fund_exposure + self._future_exposure(currency, as_of=at)
        exposure_remaining = max(
            ZERO, capital * self.max_total_exposure_pct - current_exposure
        )
        by_total_cap = exposure_remaining / (entry * factor)
        if exact_etf:
            qty = cost_policy.affordable_quantity(entry_unit=entry * factor,
                stop_unit=modeled_stop_fill * factor, lot=step, cash=cash_available,
                risk=concurrent_risk_budget, quantity_limit=min(by_book, by_position_cap, by_total_cap),
                decision_at=at)
            size_diagnostics = {"qty_by_cash_and_risk": str(qty)}
        else:
            by_book, by_position_cap, by_total_cap = (
                limit.to_integral_value(ROUND_DOWN) for limit in (by_book, by_position_cap, by_total_cap))
            qty = (min(by_risk, by_cash, by_book, by_position_cap, by_total_cap) / step).to_integral_value(ROUND_DOWN) * step
            size_diagnostics = {"qty_by_risk": str(by_risk), "qty_by_cash": str(by_cash)}
        if income_plan is not None:
            reviewed_quantity = D(income_plan["quantity_vn"])
            if qty < reviewed_quantity:
                # Preserve the actual limits before the early return. Never
                # resize the reviewed lot or repeat a cost/portfolio lookup.
                if not exact_etf:
                    limits = {"risk": by_risk, "cash": by_cash, "liquidity": by_book,
                              "position_cap": by_position_cap, "total_cap": by_total_cap}
                    tightest = min(limits.values())
                    features["size_diagnostics"] = {
                        "stage": "REVIEWED_LOT_SIZING",
                        "reviewed_quantity_vn": str(reviewed_quantity),
                        "max_quantity_vn": str(qty), "quantity_step": str(step),
                        **{"qty_by_" + key: str(value) for key, value in limits.items()},
                        "binding_limits": [key for key, value in limits.items() if value == tightest],
                        "insufficient_limits": [key for key, value in limits.items() if value < reviewed_quantity],
                        "per_trade_risk_budget": str(per_trade_risk_budget),
                        "concurrent_risk_remaining": str(concurrent_before.remaining_before_candidate),
                    }
                    # Only compare the native intraday model. The reviewed
                    # plan, decision and veto remain indivisible in PAPER.
                    from rc6_fixed_income_paper_model import SCHEMA as MODEL
                    if not maturity_entry and income_plan.get("paper_model") == MODEL:
                        from rc6_debt_capacity_facts import marker
                        features["size_diagnostics"]["preselection_shadow"] = marker(
                            at=at, entry_price=entry, fee_digest=cost_receipt["policy_sha256"])
                return False, income_capacity_error, None
            qty = reviewed_quantity
        if family == "OPCIONES" and features.get("strategy") == "OPTION_LONG_UNDERLYING_TREND_PAPER_V1":
            # A strict strategy that evaluated one premium-at-risk contract
            # cannot silently become a multi-contract purchase in the common
            # account-level sizer. Risk/ledger checks below still run.
            try:
                strategy_quantity = decimal_value(
                    features["quantity"], "OPTION_STRATEGY_QUANTITY", positive=True)
                if strategy_quantity != 1 or step != 1:
                    return False, "OPTION_STRATEGY_QUANTITY_INVALID", None
                qty = min(qty, strategy_quantity)
            except (KeyError, ValueError, TypeError):
                return False, "OPTION_STRATEGY_QUANTITY_INVALID", None
        if q.contract is not None and qty > 0:
            try:
                q.contract.quantity(qty)
            except ValueError as exc:
                return False, "CONTRACT_QUANTITY_INVALID:" + str(exc), None
        max_hold_minutes = int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360"))
        features["exit_policy"] = {
            "mode": "SIMULATED",
            "stop_loss_price": str(stop),
            "take_profit_price": str(target),
            "max_hold_minutes": max_hold_minutes,
            "book_max_age_seconds": self.quote_max_age_seconds,
            "end_of_day": bool(getattr(self.session_policy, "close_at_eod", False)),
            "execution": "SUPERVISED_EXIT_READER",
            "meaning": "Una salida requiere libro fresco y se registra; nunca envía una orden real.",
        }
        from bq_exit_policy import PaperSessionPolicy
        if (isinstance(self.session_policy, PaperSessionPolicy)
                and self.session_policy.close_at_eod and self.session_policy.supports(q)):
            _, session_close = self.session_policy.bounds(at, q)
            deadline = session_close - timedelta(minutes=self.session_policy.exit_minutes)
            features["exit_policy"]["eod_at"] = deadline.isoformat()
            if (family_name(q.asset_class) in {"ACCIONES", "CEDEARS"} and features.get("execution_style") != "SCALPING_PAPER"
                    and os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION"):
                features["exit_policy"]["eod_disposition"] = "REASSESS_AT_EOD"
        if maturity_entry:
            features["exit_policy"] = {
                "mode": income_plan["mode"], "maturity_at": income_plan["exit_at"],
                "max_hold_minutes": None, "end_of_day": False,
                "execution": "SUPERVISED_VERIFIED_REDEMPTION", "market_sale": False,
            }
        elif income_plan is not None:
            features["exit_policy"].update(
                mode=income_plan["mode"], exit_at=income_plan["exit_at"],
                max_hold_minutes=income_plan["max_hold_minutes"],
                execution="SUPERVISED_SIGNED_NATIVE_BOOK2", market_sale=True)
        features.update({
            "book_source_at": q.book_at, "trade_source_at": q.trade_at,
            "received_at": q.observed_at, "last_kind": q.last_kind,
            "contract_cash_multiplier": str(factor), "contract_quantity_step": str(step),
            "financial_contract": asdict(q.contract) if q.contract else None,
            "capital_currency": currency, "market": market,
            "risk_capital": str(capital), "risk_capital_source": capital_source,
            "initial_capital": str(self.initial_balances[currency]),
            "risk_budget": str(concurrent_risk_budget),
            "per_trade_risk_budget": str(per_trade_risk_budget),
            "concurrent_risk_before": snapshot_dict(concurrent_before),
            "fund_count_at_sizing": fund_count,
            "fund_exposure_at_sizing": str(fund_exposure),
            "emergency_position_cap": emergency_cap,
            "emergency_position_cap_source": emergency_cap_source,
            "max_position_pct": str(self.max_position_pct),
            "max_total_exposure_pct": str(self.max_total_exposure_pct),
            **size_diagnostics,
            "qty_by_liquidity": str(by_book),
            "qty_by_position_cap": str(by_position_cap),
            "qty_by_total_cap": str(by_total_cap),
        })
        if currency == "ARS":
            features.update(initial_capital_ars=str(capital), risk_budget_ars=str(concurrent_risk_budget))
        if qty < (step if exact_etf else 1):
            self.store.event("REJECTED_PAPER", f"{q.symbol}: capital/liquidez insuficiente")
            if exact_etf:
                features["economics"].update(quantity_pending=False, passed=False,
                                             reason_code="PAPER_ETF_NO_AFFORDABLE_LOT")
                return False, "PAPER_ETF_NO_AFFORDABLE_LOT", None
            limits = {
                "riesgo": by_risk, "caja": by_cash, "profundidad": by_book,
                "tope_posicion": by_position_cap, "exposicion_total": by_total_cap,
            }
            if family in {"ACCIONES", "CEDEARS"}:
                # Tie-breaking in the legacy reason hides simultaneous limits.
                # Price one actual lot at full cost (no prospective rebate).
                lot = (q.contract.minimum_quantity if q.contract else None) or step
                buy_fee = sizing_fee(entry, lot)
                stop_fee = sizing_fee(modeled_stop_fill, lot)
                lot_risk = full_trade_stop_risk(
                    entry_price=entry, modeled_stop_fill=modeled_stop_fill, quantity=lot,
                    cash_multiplier=factor, entry_cost=buy_fee, modeled_exit_cost=stop_fee)
                features["size_diagnostics"] = {
                    "stage": "EQUITY_MINIMUM_LOT", "minimum_quantity": str(lot),
                    "minimum_cash": str(entry * factor * lot + buy_fee),
                    "entry_fee": str(buy_fee), "stop_exit_fee": str(stop_fee),
                    "minimum_stop_risk": str(lot_risk),
                    "concurrent_shortfall": str(max(ZERO, lot_risk - concurrent_before.remaining_before_candidate)),
                    "trade_shortfall": str(max(ZERO, lot_risk - per_trade_risk_budget)),
                    "insufficient_limits": [key for key, value in limits.items() if value < lot],
                }
            binding = min(limits, key=lambda name: limits[name])
            return False, (f"Portón patrimonial/liquidez: {binding} dejó cantidad "
                           f"ejecutable en {limits[binding]}"), None
        from rc6_etf_minimum_investment import applicable, admission_amount, BELOW as ETF_MINIMUM_BELOW
        native_etf_minimum = (q.metadata_source == "IOL_REST"
                              and applicable((q.symbol, family, market, currency, q.settlement)))
        if native_etf_minimum:
            try:
                minimum_receipt = admission_amount(q, at, entry * factor * qty)
            except ValueError as exc:
                return False, str(exc), None
            features["native_etf_minimum_preview"] = minimum_receipt
            if not minimum_receipt["passed"]:
                return False, ETF_MINIMUM_BELOW, None
        if exact_etf or (cost_policy.market_data_identity is not None and not full_principal_risk):
            entry_cost = cost_policy.leg_cost(entry * factor * qty, decision_at=at)
            stop_cost = cost_policy.leg_cost(modeled_stop_fill * factor * qty, decision_at=at)
            candidate_risk_value = full_trade_stop_risk(entry_price=entry, modeled_stop_fill=modeled_stop_fill,
                quantity=qty, cash_multiplier=factor, entry_cost=entry_cost, modeled_exit_cost=stop_cost)
        elif income_plan is not None or cost_policy.market_data_identity is not None:
            notional = entry * factor * qty
            candidate_risk_value = notional + cost_policy.leg_cost(notional, decision_at=at)
            if income_plan is not None and candidate_risk_value > per_trade_risk_budget:
                return False, income_capacity_error, None
        else:
            candidate_risk_value = candidate_stop_risk(
                self, entry_price=entry, stop_price=stop, quantity=qty,
                cash_multiplier=factor, asset_class=q.asset_class, currency=currency,
                modeled_stop_fill=modeled_stop_fill)
        try:
            concurrent_preview = portfolio_capacity(
                self, currency, at, candidate_risk=candidate_risk_value,
                quotes={q.symbol:q})
        except ConcurrentRiskGateError as exc:
            exc.record_block(features, "PREVIEW")
            return False, str(exc), None
        if not concurrent_preview.admitted:
            self.store.event("REJECTED_PAPER", f"{q.symbol}: {concurrent_preview.reason}")
            return False, concurrent_preview.reason, None
        features.update(
            candidate_stop_risk=str(candidate_risk_value),
            concurrent_risk_preview=snapshot_dict(concurrent_preview))
        paper_id = "PAPER-" + uuid.uuid4().hex
        with WriterTiming("SPOT_BUY_LOCKED") as timing, self.store.connect() as c:
            # Serializa contra otras compras y colocaciones de caución.
            # No se hace red ni IA dentro de esta transacción.
            timing.before_begin()
            c.execute("BEGIN IMMEDIATE")
            timing.acquired()
            key_error=self._decision_key_error(c,features)
            if key_error:
                return False,key_error,None
            specialized_error = self._specialized_decision_error(c, q, score, features)
            if specialized_error:
                return False, specialized_error, None
            at, error = self._timed_admission(q, connection=c, features=features)
            if error:
                return False, error, None
            scalping = features.get("execution_style") == "SCALPING_PAPER"
            if scalping:
                from cf_intraday_scalping import scalping_book_spread, scalping_intraday_reason
                if (q.metadata_source == "IOL_REST"
                        and features.get("scalping_range_screen", {}).get("cost_contract") != cost_receipt):
                    return False, "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION", None
                try:
                    expected_id = features.get("scalping_book_snapshot_id")
                    binding = (self.store.entry_book_binding(c, q, expected_snapshot_id=expected_id)
                               if expected_id is not None else None)
                    if binding is None:
                        return False, "SCALPING_BOOK_CHANGED_BEFORE_FILL", None
                    features["entry_book_binding"] = binding
                    scalping_book_spread(q, at)
                    error = scalping_intraday_reason(c, (q.symbol, family, market, currency, q.settlement), at,
                        quote=q, iol_window_end=features.get("iol_scalping_window_end"),
                        iol_window_receipt=features.get("iol_scalping_window_receipt"))
                    if error:
                        return False, error, None
                except sqlite3.Error:
                    return False, "SCALPING_INTRADAY_SOURCE_UNAVAILABLE", None
                except (ValueError, TypeError, ArithmeticError) as exc:
                    return False, str(exc), None
            error = (self._economic_admission(q, features, quantity=qty) if exact_etf else
                     self._economic_admission(q, features))
            if error:
                return False, error, None
            if features["economics"]["cost_contract"]["policy_sha256"] != cost_policy_sha:
                return False, "PAPER_COST_POLICY_CHANGED_BEFORE_ADMISSION", None
            if cost_policy.binding_error(at):
                return False, cost_policy.binding_error(at), None
            if exact_etf and features.get("execution_style") == "SCALPING_PAPER":
                from cf_intraday_scalping import sized_etf_range
                try:
                    features["scalping_range_screen"] = sized_etf_range(
                        c, q, cost_policy, entry * factor * qty, features=features, at=at)
                except (ValueError, TypeError, KeyError, ArithmeticError):
                    return False, "SCALPING_ETF_RANGE_EVIDENCE_INVALID", None
                if not features["scalping_range_screen"]["passed"]:
                    return False, "ECONOMICS_BINDING_RANGE_BELOW_COST", None
            if native_etf_minimum:
                try:
                    locked_minimum = admission_amount(q, at, entry * factor * qty)
                except ValueError as exc:
                    return False, str(exc), None
                features["native_etf_minimum_locked"] = locked_minimum
                if locked_minimum != minimum_receipt or not locked_minimum["passed"]:
                    return False, ETF_MINIMUM_BELOW, None
            # The exact policy captured before sizing also owns the locked cash
            # and risk amounts; a mutable environment cannot mix two tariffs.
            cost = cost_policy.leg_cost(entry * factor * qty, decision_at=at)
            candidate_risk_value = (entry * factor * qty + cost if full_principal_risk
                else (entry - modeled_stop_fill) * factor * qty + cost
                + cost_policy.leg_cost(modeled_stop_fill * factor * qty, decision_at=at))
            if income_plan is not None and candidate_risk_value > per_trade_risk_budget:
                return False, income_capacity_error, None
            features["candidate_stop_risk"] = str(candidate_risk_value)
            try:
                if qty > spot_liquidity.available(c,q,'BUY_SIMULATED',self.participation):
                    return False, 'SPOT_BOOK_DEPTH_CHANGED', None
            except ValueError as exc:
                return False, str(exc), None
            opened = spot_ledger.positions_at(c, at)[0]
            # The preview ran before BEGIN IMMEDIATE. Another PAPER worker can
            # insert a same-sector position in between; recheck on this exact
            # transaction before the new row is committed.
            try:
                if policy_context_provider.admission_modes() != policy_modes:
                    return False, "POLICY_AUTHORITY_CHANGED_BEFORE_ADMISSION", None
            except Exception:
                return False, "POLICY_CONTEXT_UNAVAILABLE_BINDING", None
            if policy_modes["sector_concentration"] == "BINDING":
                try:
                    locked_context = policy_context_provider.locked_sector_context(c, {
                        "symbol": q.symbol, "family": family, "market": market,
                        "currency": currency, "settlement": q.settlement,
                        "underlying": q.contract.underlying if q.contract else None,
                    }, at=at)
                    locked_sector = policy_gate.sector_verdict(
                        locked_context["sectors"], locked_context["candidate_sector"],
                        limit=policy_modes["sector_limit"])
                    features["sector_mapping"] = locked_context["candidate_sector_mapping"]
                    features["sector_locked_reason"] = locked_context.get("sector_reason")
                    features["sector_locked"] = locked_sector
                    if locked_sector["state"] != "PASS":
                        return False, locked_sector["reason"] + "_BINDING", None
                except Exception as exc:
                    features["sector_locked_error"] = type(exc).__name__
                    return False, "SECTOR_CONTEXT_UNAVAILABLE_BINDING", None
            from rc6_paper_family_lifecycle import future_positions
            future_open = future_positions(self.store, connection=c, active_only=True, as_of=at)
            try:
                fund_count, fund_exposure = self._admission_funds(currency, at, connection=c)
            except ValueError as exc:
                return False, str(exc), None
            open_count = len(opened) + len(future_open) + fund_count
            features["emergency_position_locked"] = {
                "spot": len(opened), "futures": len(future_open), "funds": fund_count,
                "total": open_count, "cap": emergency_cap,
                "as_of": aware_datetime(at).isoformat(),
            }
            if emergency_position_guard(open_count, emergency_cap=emergency_cap):
                return False, "EMERGENCY_POSITION_CAP", None
            try:
                concurrent_locked = portfolio_capacity(
                    self, currency, at, candidate_risk=candidate_risk_value,
                    connection=c, quotes={q.symbol:q})
            except ConcurrentRiskGateError as exc:
                exc.record_block(features, "LOCKED")
                return False, str(exc), None
            if not concurrent_locked.admitted:
                return False, concurrent_locked.reason, None
            features["concurrent_risk_locked"] = snapshot_dict(concurrent_locked)
            exposure_now = ZERO
            for p in opened:
                if p['currency'] != currency:
                    continue
                fi_view = self._fi_position_at(c, p, at)
                nominal = fi_view.residual_nominal if fi_view is not None else D(p['quantity'])
                exposure_now += D(p['entry_price']) * nominal * self._position_multiplier(p)
            exposure_now += fund_exposure + self._future_exposure(currency, connection=c, as_of=at)
            if (any(p["symbol"] == q.symbol for p in opened)
                    or entry * qty * factor + cost > self._cash(as_of=at, currency=currency, connection=c, for_execution=True)
                    or exposure_now + entry * qty * factor > capital * self.max_total_exposure_pct):
                return False, "Caja, identidad o exposición cambiaron antes de registrar la compra", None
            receipt_error = self._runtime_preopen_error(q, connection=c)
            if receipt_error:
                return False, receipt_error, None
            # A229: technical tests/deploys are allowed 24x7, but a live
            # PAPER entry still requires an audited BYMA session.  The
            # operational book may be reached by a direct PaperBroker caller
            # with session_policy=None (valid for isolated offline fixtures).
            # Enforce the native conservative session *under this same write
            # lock*, independently of the caller-supplied optional policy.
            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, runtime_error = runtime_admission_context(
                self.store, connection=c)
            if runtime_error:
                return False, runtime_error, None
            if runtime_book:
                from bq_exit_policy import PaperSessionPolicy
                session_error = PaperSessionPolicy().admission_error(q, at)
                if session_error:
                    return False, session_error, None
            if not scalping and (runtime_book or q.metadata_source == "IOL_REST"):
                try:
                    binding = self.store.entry_book_binding(c, q)
                except (sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError):
                    return False, "SPOT_BOOK_SOURCE_UNAVAILABLE", None
                if binding is None:
                    return False, "SPOT_BOOK_CHANGED_BEFORE_FILL", None
                features["entry_book_binding"] = binding
            # Freeze only on a successful BUY using its final, locked clock.
            if (family in {"ACCIONES", "CEDEARS", "ETFS"} and features["exit_policy"].get("eod_at")
                    and os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION"):
                from rc6_spot_carry import intraday_plan
                review = intraday_plan(self, features, at)
                if review:
                    features["exit_policy"]["max_hold_review"] = review
            mark_lineage(features, "intent", self)
            c.execute("""INSERT INTO paper_positions
              (paper_id,source,strategy_version,symbol,asset_class,settlement,status,
               quantity,entry_price,entry_cost,stop_price,target_price,opened_at,features_json,currency,market,currency_source)
              VALUES(?,?,?,?,?,?,'OPEN',?,?,?,?,?,?,?,?,?,?)""",
              (paper_id, SOURCE, STRATEGY_VERSION, q.symbol, q.asset_class, q.settlement,
               str(qty), str(entry), str(cost), str(stop), str(target), at,
               json.dumps(features, ensure_ascii=False, default=str), currency, market,
               q.metadata_source or "EXPLICIT_QUOTE"))
            fill = c.execute("INSERT INTO paper_fills VALUES(NULL,?,?,?,?,?,?,?,?)",
                      (paper_id, SOURCE, "BUY_SIMULATED", at, str(qty),
                       str(entry), str(cost), str(entry-q.ask)))
            if income_plan is not None:
                from rc6_fixed_income_event_ledger import record_opening_lot
                try:
                    record_opening_lot(c, paper_id)
                except (sqlite3.Error, ValueError, TypeError, KeyError, ArithmeticError):
                    c.rollback()
                    reason = ("FI_NATIVE_MATURITY_OPENING_LEDGER_REJECTED" if maturity_entry
                              else "FI_NATIVE_MARKET_OPENING_LEDGER_REJECTED")
                    return False, reason, None
            spot_liquidity.record(c,fill.lastrowid,q)
            evidence = _atomic_admission_snapshot(q, features, paper_id, at, self.execution_time(q), score)
            sha = _insert_evidence_snapshot(c, evidence)
            features.update(financial_admission_snapshot_key=evidence["decision_key"],
                            financial_admission_snapshot_sha256=sha)
            c.execute("INSERT INTO paper_learning_samples VALUES(?,?,?,?,?,?,?,?,?)",
                      (paper_id, SOURCE, STRATEGY_VERSION, q.observed_at,
                       json.dumps(features, ensure_ascii=False, default=str), None, None, None, None))
            c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                      (at, SOURCE, "PAPER_FILLED_BUY", paper_id,
                       f"Compra simulada {qty} {q.symbol} @ {entry}"))
            if family in {"ACCIONES", "CEDEARS", "ETFS"}:
                from rc6_spot_exit_facts import capture_start
                capture_start(c,paper_id,at)
            if self.daily_risk:
                self.daily_risk.evaluate(at,connection=c,quotes={q.symbol:q})
        mark_lineage(features, "entry_fill_committed", self)
        return True, "Todos los portones aprobaron; compra simulada registrada", paper_id

    def _risk_capital(self, currency):
        """No aumenta riesgo por ganancias; sí reduce tamaño tras drawdown."""
        initial = self.initial_balances[currency]
        with closing(self.store.connect()) as c, c:
            row = c.execute("""SELECT equity FROM paper_equity_by_currency
              WHERE currency=? ORDER BY id DESC LIMIT 1""", (currency,)).fetchone()
        if not row:
            return initial, "INITIAL_NO_EQUITY_SNAPSHOT"
        equity = max(ZERO, decimal_value(row[0], "equity", nonnegative=True))
        return min(initial, equity), "LATEST_EQUITY_CAPPED_AT_INITIAL"

    def _maybe_close(self, q: Quote):
        p = self.store.open_position(q.symbol)
        if not p:
            return False
        from bm_exit_supervisor import PositionExitSupervisor
        at = self.execution_time(q)
        supervisor = PositionExitSupervisor(self, clock_fn=lambda: at,
            session_policy=self.session_policy,
            max_hold_minutes=int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360")))
        return supervisor.supervise(p, q, at).state == "CLOSED"

    def _close(self, p: dict, q: Quote, reason: str, *, as_of=None):
        """Fill total o parcial, limitado por lotes y profundidad compartida.

        True confirma un fill, no necesariamente el cierre de la posición.
        El supervisor comprueba remanente y estado en el ledger.
        """
        at = as_of or self.execution_time(q)
        if q.time_error(at, max_age_seconds=self.quote_max_age_seconds):
            return False
        if D(q.bid) <= 0 or D(q.ask) < D(q.bid) or D(q.bid_size) <= 0:
            return False
        if self.session_policy and self.session_policy.execution_error(p, at):
            return False
        if (p['symbol'],p['asset_class'],p['settlement']) != (q.symbol,q.asset_class,q.settlement):
            return False
        try:
            if q.monetary_identity() != (p['currency'],p['market']):
                self.store.event('EXIT_PENDING_IDENTITY_MISMATCH','Moneda/mercado distintos del fill original',p['paper_id'])
                return False
            factor = self._position_multiplier(p)
            if q.contract and (q.contract.cash_multiplier != factor or
                    q.contract.symbol != q.symbol or q.contract.settlement != q.settlement or
                    q.contract.family != family_name(q.asset_class) or q.contract.currency != p['currency']):
                return False
            step = decimal_value(json.loads(p['features_json'] or '{}').get('contract_quantity_step','1'),
                                 'lote de salida',positive=True)
            if q.contract and q.contract.quantity_step != step:
                return False
            execution_contract = q.contract
            if not execution_contract or execution_contract.price_tick is None:
                execution_contract = self._position_spot_grid(p)
        except (ValueError,TypeError):
            return False
        with self.store.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            at = self.execution_time(q) if self.clock_fn else at
            if q.time_error(at,max_age_seconds=self.quote_max_age_seconds):
                return False
            if self.session_policy and self.session_policy.execution_error(p,at):
                return False
            root = c.execute('SELECT * FROM paper_positions WHERE paper_id=?',(p['paper_id'],)).fetchone()
            if not root or root['status']!='OPEN':
                return False
            root = dict(root)
            if any(root[k]!=p[k] for k in ('symbol','asset_class','settlement','currency','market','features_json')):
                return False
            # BONOS/LETRAS/OBLIGACIONES require a separately certified atomic
            # native FI sale ledger. The generic spot writer is not an FI
            # executor even when a native maturity/exit flag exists: otherwise
            # it can credit principal or market cash twice.
            if family_name(root['asset_class']) in {'BONOS', 'LETRAS', 'OBLIGACIONES'}:
                return False
            current, prior = spot_ledger.partition(c,root)
            # Snapshot viejo: no consumir otra porción con un reintento ciego.
            if not current or any(current[k]!=p[k] for k in ('quantity','entry_cost','entry_price')):
                return False
            try:
                observed = aware_datetime(at)
                opened = aware_datetime(root['opened_at'])
                if utc_microseconds(observed) < utc_microseconds(opened) or utc_microseconds(q.book_at) < utc_microseconds(opened):
                    return False
                if any(utc_microseconds(r['closed_at'])>utc_microseconds(observed) for r in prior):
                    return False
                depth = spot_liquidity.available(c,q,'SELL_SIMULATED',self.participation)
            except (ValueError,TypeError):
                return False
            remaining = decimal_value(current['quantity'],'remanente',positive=True)
            if remaining % step:
                return False
            qty = (min(remaining,depth)/step).to_integral_value(rounding=ROUND_DOWN)*step
            if qty <= 0:
                c.execute('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
                    (at,SOURCE,'EXIT_PENDING_NO_LIQUIDITY',p['paper_id'],'Sin profundidad para un lote de salida'))
                return False
            final = qty==remaining
            # Reparto monetario en centavos, con residuo exacto en el último fill.
            from bt_caucion_paper import modeled_sale_settlement
            entry_cost = spot_ledger.allocated_entry_cost(
                D(root['quantity']), D(root['entry_cost']),
                D(root['quantity']) - remaining,
                D(root['entry_cost']) - D(current['entry_cost']), qty)
            try:
                exit_price = self._spot_fill_price(q.bid, side="SELL", contract=execution_contract, at=at)
            except (ValueError, ArithmeticError):
                return False
            if exit_price <= 0:
                return False
            try:
                versioned_terms = self._position_versioned_cost_terms(root, connection=c)
                if versioned_terms is not None:
                    policy, intraday_eligible = versioned_terms
                    buy_quantity = D(root['quantity'])
                    buy_notional = D(root['entry_price']) * buy_quantity * factor

                    def sale_cost(price, quantity, sold, sale_at):
                        same_day = opened.astimezone(TZ).date() == aware_datetime(sale_at).astimezone(TZ).date()
                        return policy.sale_cost(buy_notional=buy_notional,
                            sell_notional=price * quantity * factor, buy_quantity=buy_quantity,
                            sell_quantity=quantity, sold_quantity=sold, bought_at=opened,
                            decision_at=sale_at, intraday_eligible=intraday_eligible and same_day)

                    sold_quantity = ZERO
                    for sale in prior:
                        sold = D(sale['quantity'])
                        previous_cost, _ = sale_cost(D(sale['exit_price']), sold, sold_quantity, sale['closed_at'])
                        if previous_cost != D(sale['exit_cost']):
                            raise ValueError("PAPER_PREVIOUS_SALE_FEE_MISMATCH")
                        sold_quantity += sold
                    exit_cost, rebate = sale_cost(exit_price, qty, sold_quantity, at)
            except (ValueError, TypeError, ArithmeticError) as exc:
                c.execute('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
                    (at, SOURCE, 'EXIT_PENDING_COST_CONTRACT', p['paper_id'], str(exc)))
                return False
            if versioned_terms is None:
                exit_cost = self._cost(exit_price*factor,qty,p['asset_class'], currency=p['currency'])
                rebate = ZERO
            family = family_name(p['asset_class'])
            same_day = opened.astimezone(TZ).date() == observed.astimezone(TZ).date()
            if (versioned_terms is None and self.intraday_fee_rebate and same_day and p['market'] == 'BYMA'):
                import au_fee_schedule
                if family in au_fee_schedule.FAMILIAS_CON_BONIFICACION_INTRADIARIA:
                    full = self._leg_rate(family, currency=p['currency'], rebated=False)
                    low = self._leg_rate(family, currency=p['currency'], rebated=True)
                    matched_buy = D(root['entry_price']) * qty * factor
                    matched_sell = exit_price * qty * factor
                    # Por fills parciales se acredita por la porcion
                    # emparejada. Es conservador frente a netear fills mixtos
                    # y nunca concede mas que la bonificacion oficial.
                    from rc6_performance.costs import smaller_leg_rebate
                    rebate = smaller_leg_rebate(matched_buy, matched_sell, full, low, rounded=True)
                    exit_cost = max(ZERO, exit_cost-rebate)
            gross = (exit_price-D(root['entry_price']))*qty*factor
            net = gross-entry_cost-exit_cost
            proceeds = exit_price*qty*factor-exit_cost
            intent = c.execute('SELECT cause FROM paper_exit_intents WHERE paper_id=?',(p['paper_id'],)).fetchone()
            if intent and intent[0]:
                reason = intent[0]
            fill = c.execute('INSERT INTO paper_fills VALUES(NULL,?,?,?,?,?,?,?,?)',
                (p['paper_id'],SOURCE,'SELL_SIMULATED',at,str(qty),str(exit_price),str(exit_cost),str(q.bid-exit_price)))
            if not final or prior:
                available = modeled_sale_settlement(p['settlement'],at)
                c.execute('INSERT INTO paper_spot_sales VALUES(?,?,?,?,?,?,?,?,?)',
                    (fill.lastrowid,p['paper_id'],str(entry_cost),str(gross),str(net),str(proceeds),available,
                     'PAPER_CONSERVATIVE_CALENDAR' if available else 'PENDING_CONFIRMATION',reason))
            else:
                # Mantiene el formato histórico del cierre de un solo fill.
                record_sale(c,p['paper_id'],p['settlement'],at,proceeds,currency=p['currency'])
            spot_liquidity.record(c,fill.lastrowid,q)
            total_net = net + sum((D(r['net_pnl']) for r in prior),ZERO)
            if final:
                total_gross = gross + sum((D(r['gross_pnl']) for r in prior),ZERO)
                total_cost = exit_cost + sum((D(r['exit_cost']) for r in prior),ZERO)
                avg_exit = ((exit_price*qty + sum((D(r['exit_price'])*D(r['quantity']) for r in prior),ZERO)) /
                            D(root['quantity']))
                c.execute('''UPDATE paper_positions SET status='CLOSED',closed_at=?,exit_price=?,
                    exit_cost=?,gross_pnl=?,net_pnl=?,close_reason=? WHERE paper_id=?''',
                    (at,str(avg_exit),str(total_cost),str(total_gross),str(total_net),reason,p['paper_id']))
                invested = D(root['entry_price'])*D(root['quantity'])*factor
                ret = total_net/invested*100
                outcome = 'WIN' if total_net>0 else 'LOSS' if total_net<0 else 'FLAT'
                duration = int((observed-opened).total_seconds()/60)
                c.execute('''UPDATE paper_learning_samples SET label_timestamp=?,net_return_pct=?,
                    outcome=?,duration_minutes=? WHERE paper_id=?''',
                    (at,str(ret),outcome,duration,p['paper_id']))
            state = 'CLOSED' if final else 'EXIT_PARTIAL'
            detail = '' if final else f'Remanente {remaining-qty}; espera otra profundidad ejecutable'
            c.execute('''INSERT INTO paper_exit_intents VALUES(?,?,?,?,?,?,1)
                ON CONFLICT(paper_id) DO UPDATE SET state=excluded.state,
                blocked_reason=excluded.blocked_reason,cause=COALESCE(paper_exit_intents.cause,excluded.cause),
                due_at=COALESCE(paper_exit_intents.due_at,excluded.due_at),
                supervised_at=excluded.supervised_at,attempts=paper_exit_intents.attempts+1''',
                (p['paper_id'],state,reason,at,detail,at))
            c.execute('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
                (at,SOURCE,'PAPER_FILLED_SELL',p['paper_id'],
                 f'Venta simulada {qty} {q.symbol} @ {exit_price}; PnL de este fill {net}; '
                 f'remanente {remaining-qty}; posición {state}'))
            if final and family in {"ACCIONES", "CEDEARS", "ETFS"}:
                from rc6_spot_exit_facts import capture_end
                capture_end(c, root, reason, at, total_net)
            if rebate > 0:
                c.execute('INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)',
                    (at,SOURCE,'PPI_INTRADAY_FEE_REBATE',p['paper_id'],
                     f'Bonificación PAPER sobre punta menor emparejada: {rebate}; '
                     'derechos de mercado conservados'))
            if self.daily_risk:
                self.daily_risk.evaluate(at,connection=c,quotes={q.symbol:q})
        return True

    def mark_equity(self, quotes: dict, as_of=None, *, periodic=False):
        if periodic and as_of is not None and not quotes:
            # Controller mark: compute in a read-only WAL cut, upgrade the
            # same cut for all reconciliation writes. If another writer
            # changed the database, recompute once under the original lock.
            from rc6_performance.snapshot_writer import ProjectionWriter, SnapshotUnavailable
            try:
                with WriterTiming("EQUITY_MARK") as timing, closing(self.store.connect()) as c, c:
                    writer = ProjectionWriter(c, timing, "EQUITY_MARK")
                    return self._mark_equity_locked(quotes, as_of, c, before_write=writer.acquire)
            except SnapshotUnavailable:
                pass
        # Un snapshot financiero consistente mientras lector/escáner/reloj
        # escriben concurrentemente. No hay red ni IA dentro de este bloqueo.
        with WriterTiming("EQUITY_MARK") as timing, closing(self.store.connect()) as c, c:
            timing.before_begin()
            c.execute("BEGIN IMMEDIATE")
            timing.acquired()
            return self._mark_equity_locked(quotes, as_of, c)

    def _mark_equity_locked(self, quotes, as_of, c, *, before_write=None):
        measured_at = as_of or now_iso()
        at = aware_datetime(measured_at)
        # A pinned read or write cut is consistent; the optional read cut
        # must atomically upgrade before publishing. Reject any local write
        # during projection before using the same partition or marks.
        changes = c.total_changes

        def require_same_cut():
            if not c.in_transaction or c.total_changes != changes:
                raise ValueError("PAPER_EQUITY_LEDGER_CHANGED")

        opened, closed = self._positions_at(at, c)
        require_same_cut()
        currencies = sorted(CASH_CURRENCIES)
        caucion_cut = self.cauciones.cash_and_valuation_by_currency(currencies, measured_at, connection=c)
        require_same_cut()
        by_currency = self._cash_and_pending_from_positions(c, at, currencies, opened, closed,
            caucion_cash={currency: result[0] for currency, result in caucion_cut.items()})
        require_same_cut()
        results, quality, futures_pnl, new_marks = {}, {}, {}, []
        for currency in currencies:
            exposure = unrealized = ZERO
            fi_realized = ZERO
            stale = 0
            for p in (p for p in opened if p["currency"] == currency):
                q = (quotes.get((p["symbol"], p["asset_class"], p["settlement"], currency, p["market"]))
                     or quotes.get((p["symbol"], p["asset_class"], p["settlement"])) or quotes.get(p["symbol"]))
                try:
                    # Use the same pinned writer cut as every other input to
                    # this valuation, not a second independently opened handle.
                    stored = self.store.quote_from_snapshot(self.store.latest_quote_row(c, p))
                    if (stored is not None and aware_datetime(stored.observed_at) <= aware_datetime(measured_at)
                            and (q is None or aware_datetime(stored.observed_at) >= aware_datetime(q.observed_at))):
                        q = stored
                    usable = (q is not None and q.monetary_identity() == (currency, p["market"]) and
                              (q.symbol, q.asset_class, q.settlement) == (p["symbol"], p["asset_class"], p["settlement"]) and D(q.bid) > 0 and not q.time_error(measured_at, max_age_seconds=self.quote_max_age_seconds))
                    if (usable and q.metadata_source == "IOL_REST"
                            and p["asset_class"] in {"BONOS", "LETRAS", "OBLIGACIONES"}):
                        from rc6_fixed_income_iol_evidence import iol_reviewed_position_book

                        iol_reviewed_position_book(self.store, p, q, measured_at)
                except (KeyError, OSError, ValueError, TypeError):
                    usable = False
                if usable:
                    mark = q.bid
                    new_marks.append((p["paper_id"],str(mark),q.book_at,measured_at))
                else:
                    # Only this PIT-open position needs a fallback mark. Use
                    # its primary-key lookup within the same transaction,
                    # not a scan/materialization of every historical mark.
                    # IS also preserves legacy nullable keys; last row wins
                    # as in the previous dict materialization for those keys.
                    previous = c.execute("""SELECT * FROM paper_position_marks
                        WHERE paper_id IS ? ORDER BY rowid DESC LIMIT 1""",
                        (p["paper_id"],)).fetchone()
                    if previous and max(aware_datetime(previous['book_at']),aware_datetime(previous['marked_at'])) > aware_datetime(measured_at):
                        previous = None
                    mark = D(previous["mark_price"]) if previous else D(p["entry_price"])
                    stale += 1
                valuation = self._fi_valuation_at(c, p, measured_at, mark)
                if valuation is not None:
                    exposure += valuation.exposure
                    unrealized += valuation.unrealized_pnl
                    if valuation.realized_pnl is None:
                        # A coupon or principal payment in another currency
                        # requires an approved FX basis for aggregate PnL.
                        stale += 1
                    else:
                        fi_realized += valuation.realized_pnl
                else:
                    qty = D(p["quantity"]) * self._position_multiplier(p)
                    exposure += mark * qty
                    unrealized += (mark - D(p["entry_price"])) * qty - D(p["entry_cost"])
            terminal_fx_unknown = [p for p in closed if p["currency"] == currency
                and p.get("close_reason") == "FI_NATIVE_MATURITY_REVIEWED"
                and p.get("net_pnl") is None]
            stale += len(terminal_fx_unknown)
            from rc6_fixed_income_paper_market_sale import REASON as fi_sale_reason
            open_ids = {p["paper_id"] for p in opened}
            closed_fi = {p["paper_id"]: p for p in closed if p["currency"] == currency
                         and p.get("close_reason") == fi_sale_reason and p["paper_id"] not in open_ids}
            if closed_fi:
                from rc6_fixed_income_portfolio_bridge import valuation_at
                for paper_id, p in closed_fi.items():
                    accrued = valuation_at(c, paper_id, measured_at, p["entry_price"])
                    if accrued.realized_pnl is None:
                        stale += 1
                    else:
                        fi_realized += accrued.realized_pnl
            realized = (fi_realized + sum((D(p.get("net_pnl")) for p in closed
                if p["currency"] == currency and p not in terminal_fx_unknown), ZERO))
            caucion = caucion_cut[currency][1]
            unrealized += caucion["unrealized"]
            realized += caucion["realized"]
            from rc6_paper_family_lifecycle import fund_risk_snapshot, future_risk_snapshot
            futures = future_risk_snapshot(
                self.store, currency, measured_at, connection=c,
                max_mark_age_seconds=self.quote_max_age_seconds)
            funds = fund_risk_snapshot(self.store, currency, measured_at, connection=c)
            futures_pnl[currency] = futures["unrealized"]
            unrealized += futures["unrealized"]
            unrealized += funds["unrealized"]
            realized += futures["realized"] + funds["realized"]
            exposure += futures["collateral"] + funds["committed"] + funds["exposure"] + funds["redeeming"]
            if futures["stale"] or futures["carry"] or funds["stale"]:
                stale += 1
            require_same_cut()
            cash, receivable = by_currency[currency]
            equity = (cash + exposure + receivable + caucion["principal"]
                      + caucion["accrued"] + futures["unrealized"])
            results[currency] = {"cash": cash, "exposure": exposure, "pending_proceeds": receivable,
                                 "caucion_principal": caucion["principal"], "caucion_accrued": caucion["accrued"],
                                 "unrealized_pnl": unrealized, "realized_pnl": realized, "equity": equity}
            quality[currency] = ("STALE_MARKS" if stale else "CURRENT", stale)
        require_same_cut()
        if before_write is not None:
            before_write()
        c.executemany("INSERT OR REPLACE INTO paper_position_marks VALUES(?,?,?,?)",new_marks)
        for currency, values in results.items():
            c.execute("INSERT OR REPLACE INTO paper_valuation_quality VALUES(?,?,?,?)",
                      (currency,measured_at,*quality[currency]))
            mark = c.execute("INSERT INTO paper_equity_by_currency VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
                             (measured_at, currency, *(str(value) for value in values.values())))
            c.execute("""INSERT INTO paper_equity_reconciliation (currency,equity_id,futures_unrealized_pnl)
                      VALUES(?,?,?) ON CONFLICT(currency) DO UPDATE SET
                      equity_id=excluded.equity_id,futures_unrealized_pnl=excluded.futures_unrealized_pnl""",
                      (currency, mark.lastrowid, str(futures_pnl[currency])))
            if currency == "ARS":
                from rc6_monthly_learning import record_equity_close
                record_equity_close(c, equity_id=mark.lastrowid, measured_at=measured_at,
                                    quality=quality[currency][0], capital=self.initial_balances)
        ars = results["ARS"]
        # Compatibilidad: la serie histórica principal conserva sólo ARS.
        # No sumar dólares, MEP y CCL sin una conversión valuada explícita.
        c.execute("INSERT INTO paper_equity VALUES(NULL,?,?,?,?,?,?,?)",
                  (measured_at, SOURCE, str(ars["cash"]), str(ars["exposure"]), str(ars["unrealized_pnl"]),
                   str(ars["realized_pnl"]), str(ars["equity"])))
        return results

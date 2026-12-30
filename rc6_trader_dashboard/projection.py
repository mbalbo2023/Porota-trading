"""Request-scoped, bounded SQLite projection of canonical facts.

One read transaction, named columns, parameterized filters, ten rows and no
provider calls. Missing data never becomes a measured zero or new authority.
"""
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException, InvalidOperation
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from zoneinfo import ZoneInfo

from bs_instrument_contracts import CASH_CURRENCIES
from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
from rc6_futures_visor import SOURCE as VISOR_SOURCE
from rc6_iol_reference_inventory import IOL_CATALOG_UNAMBIGUOUS
from rc6_iol_catalog_receipt import KEY as CATALOG_KEY, CLOCKS as IOL_CATALOG_CLOCKS, DIGESTS as IOL_CATALOG_DIGESTS

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
UNKNOWN = "NO_VERIFICADO"
JSON_LIMIT = 32 * 1024
FILE_LIMIT = 1024 * 1024
ROW_LIMIT = 10
POSITION_FILTERS = {"q": "symbol", "family": "asset_class", "currency": "currency",
                    "market": "market", "strategy": "strategy_version", "settlement": "settlement"}
PERIOD_SCOPE_ERROR = "El ledger no publica los campos requeridos para los filtros de cierres de este período."
BALANCE_COMPONENTS = ("cash", "exposure", "pending_proceeds", "caucion_principal", "caucion_accrued")


def _catalog_freshness(value, now):
    """Compare the native clock without rounding before applying the 14-day contract."""
    stamp = utc_clock(value)
    if not stamp or stamp > utc_clock(now):
        return UNKNOWN
    return "FRESH" if stamp >= utc_clock(now - timedelta(seconds=PAPER_PPI_IDENTITY_LKG_SECONDS)) else "STALE"


def contract_labels(metadata):
    """Display aliases only; never infer a missing economic or order term."""
    result = dict(metadata)
    aliases = {"multiplier": ("cash_multiplier",), "step": ("quantity_step", "principal_step"),
               "minimum": ("minimum_quantity", "minimum_principal", "subscription_min"),
               "maturity": ("maturity_at", "maturity_date"), "expiry": ("expires_at", "expiry_at"),
               "right": ("option_right", "put_call"), "rate": ("annual_rate_fraction",), "tenor": ("term_days",)}
    for display, candidates in aliases.items():
        if display not in result:
            result[display] = next((result[key] for key in candidates if key in result), None)
    return result


def decimal_amount(value):
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and not isinstance(value, bool) else None
    except (ValueError, InvalidOperation):
        return None


class DecimalSum:
    def __init__(self):
        self.total = Decimal(0)
        self.valid = True

    def step(self, value):
        amount = decimal_amount(value)
        if amount is None:
            self.valid = False
        else:
            self.total += amount

    def finalize(self):
        return str(self.total) if self.valid else None


def decimal_add(a, b):
    left, right = decimal_amount(a), decimal_amount(b)
    return str(left + right) if left is not None and right is not None else None


def decimal_sign(value):
    amount = decimal_amount(value)
    return (1 if amount > 0 else -1 if amount < 0 else 0) if amount is not None else None


def reconcile_balance(row, receipt):
    same_mark = receipt.get("currency") == row["currency"] and receipt.get("equity_id") == row["id"]
    futures = decimal_amount(receipt.get("futures_unrealized_pnl")) if same_mark else None
    missing_futures = "Falta el PnL de futuros del mismo asiento de valuación."
    missing_amounts = "Faltan importes válidos para conciliar el patrimonio del corte."
    row.update(reconciliation_state=UNKNOWN, reconciliation_state_reason=missing_amounts,
               reconciliation_delta_reason=missing_amounts,
               futures_unrealized_pnl=str(futures) if futures is not None else None,
               futures_unrealized_pnl_reason=missing_futures)
    equity = decimal_amount(row.get("equity"))
    components = [decimal_amount(row.get(key)) for key in BALANCE_COMPONENTS]
    if equity is None or any(amount is None for amount in components):
        return
    try:
        subtotal = sum(components)
        if futures is None:
            row.update(component_gap=str(equity - subtotal), reconciliation_state_reason=missing_futures)
            return
        delta = equity - (subtotal + futures)
    except DecimalException:
        return
    row.update(reconciliation_delta=str(delta), reconciliation_state="Con diferencia" if delta else "Conciliado")


def utc_clock(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds") if stamp.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def json_object(value):
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or len(value.encode("utf-8")) > JSON_LIMIT:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def age(value, now):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        seconds = (now - stamp).total_seconds()
        return round(seconds, 1) if seconds >= 0 else None
    except (ValueError, TypeError):
        return None


def freshness(value, now, budget=180):
    seconds = age(value, now)
    return UNKNOWN if seconds is None else "FRESH" if seconds <= budget else "STALE"


def iol_reference_phase(now):
    """Reuse the collector calendar/scope, never infer a closed day from unknown authority."""
    import ak_byma_calendar as calendar
    from iol_market_collector_rc6 import (MARKET_TZ, MARKET_OPEN, MARKET_CLOSE,
        exact_t1_observation_phase, is_operational_market_window)
    from ak_byma_t1_source_clock import BYMA_T1_SOURCE_ONLY_LIMITED_DAYS
    from co_market_sessions_hf6 import byma_source_session_for

    try:
        if now.tzinfo is None or now.utcoffset() is None:
            return "CALENDAR_UNVERIFIED"
        local = now.astimezone(MARKET_TZ)
        day = local.date()
        if day.year not in calendar.ANIOS_AUDITADOS:
            return "CALENDAR_UNVERIFIED"
        business = calendar.es_dia_habil_operativo(day)
        exact = exact_t1_observation_phase(now)
        if exact:
            return exact
        if is_operational_market_window(now):
            return "REGULAR"
        if business and MARKET_OPEN <= local.time() < MARKET_CLOSE:
            return "CALENDAR_UNVERIFIED"
        if not business and day in BYMA_T1_SOURCE_ONLY_LIMITED_DAYS:
            session = byma_source_session_for(day, market="BYMA", family="ACCIONES", settlement="A-24HS")
            if session is None or session.regular_open <= local.time() < session.regular_close:
                return "CALENDAR_UNVERIFIED"
        return "NOT_DUE"
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError):
        return "CALENDAR_UNVERIFIED"


def validated_metrics(payload, now):
    """Keep derived metrics only when their own authority and clock validate."""
    result = dict(payload)
    by_metric = result.get("metric_provenance", {})
    for metric in ("yield", "duration", "parity", "accrued", "iv", "greeks", "open_interest"):
        provenance = by_metric.get(metric, {}) if isinstance(by_metric, dict) else {}
        grade = freshness(provenance.get("as_of"), now) if isinstance(provenance, dict) else UNKNOWN
        valid = (isinstance(provenance, dict) and provenance.get("validated") is True
                 and provenance.get("source") and grade == "FRESH")
        if not valid and metric in result:
            result.pop(metric, None)
            result[metric + "_reason"] = ("Venció la medición del productor de esta métrica."
                if grade == "STALE" else "Faltan fuente, validación o reloj vigente para la métrica de esta variante.")
    return result


@dataclass
class Page:
    source: str
    rows: list[dict] = field(default_factory=list)
    total: int | None = None
    state: str = UNKNOWN
    offset: int = 0
    as_of: str | None = None
    reason: str = ""
    empty_message: str = ""


# Column sets are explicit. Arbitrary table/column names never come from HTTP.
TABLE_FIELDS = {
    "observer_state": "id mode process_state session_state ppi_auth heartbeat_at last_market_data_at real_orders_sent detail",
    "paper_positions": "paper_id symbol asset_class market currency settlement source strategy_version status side quantity entry_price entry_cost stop_price target_price opened_at closed_at exit_price exit_cost gross_pnl net_pnl close_reason features_json max_favorable max_adverse",
    "paper_decisions": "id source strategy_version decision_key decided_at symbol action score reason features_json",
    "trade_gate_evaluations": "id evaluated_at decision_key symbol technical_gate ai_gate patrimonial_gate final_result reason paper_id detail_json",
    "decision_evidence_snapshots": "decision_key captured_at schema_version payload_sha256 payload_json",
    "paper_causal_decision_freezes": "decision_key freeze_payload_json freeze_sha256",
    "paper_position_marks": "paper_id mark_price book_at marked_at",
    "paper_exit_triggers": "paper_id cause evaluated_at book_at received_at threshold_price bid bid_size market_source",
    "paper_exit_assessments": "paper_id phase evaluated_at clock_us evidence_json",
    "paper_book_consumption": "fill_id book_at book_json",
    "paper_exit_intents": "paper_id state cause due_at blocked_reason supervised_at attempts",
    "paper_spot_sales": "fill_id paper_id entry_cost gross_pnl net_pnl net_proceeds available_at basis reason",
    "paper_sale_receivables": "paper_id currency net_proceeds available_at basis",
    "paper_fi_native_sales": "fill_id paper_id applied_at net_proceeds available_at settlement_basis",
    "paper_fills": "id paper_id source side filled_at quantity price costs slippage",
    "paper_equity_by_currency": "id measured_at currency cash exposure pending_proceeds caucion_principal caucion_accrued unrealized_pnl realized_pnl equity",
    "paper_equity_reconciliation": "currency equity_id futures_unrealized_pnl",
    "paper_valuation_quality": "currency measured_at state stale_positions",
    "paper_daily_risk": "day currency baseline_equity limit_pct loss_budget last_equity daily_pnl state latched_at evaluated_at detail",
    "paper_supervisor_state": "id heartbeat_at state detail",
    "paper_exit_reader_state": "id heartbeat_at state detail",
    "paper_runtime_state": "id heartbeat_at state detail",
    "intraday_scalping_iol_cycles": "attempted_at completed_at evaluated_count detail",
    "universe_cycle_metrics": "id started_at finished_at detail",
    "intraday_scalping_worker_state": "id heartbeat_at state selected successful failed confirmed_identities candidates real_orders_sent detail",
    "paper_caucion_cash_sweep_state": "id heartbeat_at state last_attempt_at code paper_id real_orders_sent detail",
    "api_health": "component state detail checked_at last_success_at source",
    "source_sync": "source status last_attempt_at last_success_at items detail",
    "financial_instrument_catalog": "ticker instrument_type market currency settlement settlement_source description last_seen_at status capability metadata_json",
    "candidate_identity_v2": "ticker instrument_type market currency settlement can_simulate status detail checked_at",
    "iol_catalog_receipts": " ".join(CATALOG_KEY + IOL_CATALOG_CLOCKS + IOL_CATALOG_DIGESTS + ("rejected_at",)),
    "contract_evidence_v2_current": "family ticker market currency settlement source_class snapshot_id evidence_hash observed_at",
    "contract_evidence_v2_snapshots": "snapshot_id family ticker market currency settlement source_class observed_at evidence_hash evidence_json",
    "market_snapshots": "id source observed_at symbol asset_class market currency settlement last bid ask bid_size ask_size book_at trade_at received_at metadata_source opening_block_reason",
    "ppi_intraday_contract_state": "symbol asset_class market currency settlement state observations stable_overlap changed_closed_points last_source_at checked_at detail",
    "scalping_candidates": "id evaluated_at symbol asset_class market currency settlement action score price volume points reason economics_json",
    "paper_future_positions": "lifecycle_id symbol market currency settlement status opened_at closed_at",
    "paper_spot_carry": "paper_id evaluated_at decision resume_at deadline_at reference_net receipt_json",
    "paper_family_lifecycle": "lifecycle_id family instrument currency state updated_at ledger_total metadata_json",
    "paper_family_lifecycle_events": "event_id lifecycle_id family from_state to_state amount occurred_at detail_json",
    "paper_cauciones": "paper_id request_id request_fingerprint source instrument_id currency principal annual_rate_fraction interest_days day_count_basis opened_at maturity_at settled_at status total_fees gross_interest fee_payment terms_json",
    "paper_caucion_allocations": "request_id evaluated_at decision_json paper_id",
    "paper_caucion_cash_sweep_attempts": "attempt_id request_id evaluated_at status code result_json",
    "production_history": "symbol instrument_type settlement date_from date_to downloaded_at row_count",
    "history_canonical_v2": "ticker symbol family instrument_type market currency settlement date price_basis adjustment_basis trading_date quality_state source_class source_ref source status row_count rows first_at last_at downloaded_at observed_at known_at",
    "paper_learning_samples": "paper_id source strategy_version feature_timestamp label_timestamp net_return_pct outcome duration_minutes features_json",
    "report_registry": "id created_at generated_at report_type period_type period_key period_start period_end state pdf_path ai_path detail",
    "operational_jobs": "job_key job_name state started_at finished_at last_run_at next_run_at last_success_at detail",
    "paper_notification_worker": "id heartbeat_at state cooldown_until detail last_success_at last_error",
    "history_local_daily_v1": "series_id session known_at identity_json body_json body_hash",
    "local_eod_cursor_v1": "source_id cursor as_of state",
}


class _SnapshotConnection(sqlite3.Connection):
    """Ordinary SQLite connection unless an audit pins a shared cut.

    Dashboard readers can install/clear their own shorter progress callback.
    While pinned, their callback is combined with the audit deadline instead
    of replacing it. No query timeout or authorizer changes outside the pin.
    """
    _snapshot_guard = None
    _progress_config = (None, 0)
    _authorizer = None

    def set_progress_handler(self, progress_handler, n):
        if self._snapshot_guard is None:
            super().set_progress_handler(progress_handler, n)
        else:
            if progress_handler is not None and not callable(progress_handler):
                raise TypeError("progress_handler must be callable")
            guard = self._snapshot_guard
            child = progress_handler if n > 0 else None
            interval = min(n, 1000) if child else 1000
            super().set_progress_handler(
                lambda: int(guard.expired() or bool(child and child())), interval)
        self._progress_config = (progress_handler, n)

    def set_authorizer(self, authorizer_callback):
        if self._snapshot_guard is not None:
            self._snapshot_guard.violated = True
            raise sqlite3.DatabaseError("SNAPSHOT_AUTHORIZER_PINNED")
        super().set_authorizer(authorizer_callback)
        self._authorizer = authorizer_callback

    def close(self):
        if self._snapshot_guard is not None:
            self._snapshot_guard.violated = True
            raise sqlite3.DatabaseError("SNAPSHOT_CONNECTION_PINNED")
        super().close()

    def _pin(self, guard):
        if self._snapshot_guard is not None or self._authorizer is not None:
            raise sqlite3.DatabaseError("SNAPSHOT_GUARD_UNAVAILABLE")
        previous = self._progress_config
        self._snapshot_guard = guard
        try:
            super().set_authorizer(guard.authorize)
            self.set_progress_handler(*previous)
        except BaseException:
            self._unpin(previous)
            raise
        return previous

    def _unpin(self, previous):
        self._snapshot_guard = None
        super().set_authorizer(None)
        self.set_progress_handler(*previous)


class SnapshotGuard(AbstractContextManager):
    """Sticky, bounded read-only snapshot shared by independent audit and UI."""
    _read_pragmas = frozenset(("table_info", "table_xinfo", "index_info", "index_xinfo",
                              "index_list", "foreign_key_list"))

    def __init__(self, store, deadline):
        self.store = store
        self.connection = store.connection
        self.deadline = deadline
        self.violated = False

    def __enter__(self):
        c = self.connection
        if (not isinstance(c, _SnapshotConnection) or self.store._snapshot_guard is not None
                or not c.in_transaction or c.execute("PRAGMA query_only").fetchone()[0] != 1):
            raise sqlite3.DatabaseError("SNAPSHOT_GUARD_UNAVAILABLE")
        self._previous_progress = c._pin(self)
        self.store._snapshot_guard = self
        return self

    def __exit__(self, *args):
        try:
            self.connection._unpin(self._previous_progress)
        finally:
            self.store._snapshot_guard = None

    def authorize(self, action, arg1, arg2, _database, _trigger):
        pragma = str(arg1).lower()
        if (action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT,
                       sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH)
                or (action == sqlite3.SQLITE_PRAGMA and not (
                    pragma in self._read_pragmas or (pragma == "query_only" and arg2 is None)))):
            self.violated = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def expired(self):
        return time.monotonic() >= self.deadline

    def intact(self):
        """A budget expiry doesn't erase independent facts already measured."""
        c = self.connection
        try:
            return (not self.violated and self.store.connection is c
                    and self.store._snapshot_guard is self and c._snapshot_guard is self
                    and c.in_transaction and c.execute("PRAGMA query_only").fetchone()[0] == 1)
        except sqlite3.Error:
            return False

    def valid(self):
        return not self.expired() and self.intact()


class Store(AbstractContextManager):
    def __init__(self, path, *, now=None, trace=None):
        self.path = Path(path)
        self.live_clock = now is None
        self.now = now or datetime.now(timezone.utc)
        self._snapshot_guard = None
        self.connection = None
        self.schema = {}
        self.errors = []
        self.query_count = 0
        self.query_seconds = 0.0
        self.trace = trace

    @property
    def connection(self):
        return self._connection

    @connection.setter
    def connection(self, value):
        if self._snapshot_guard is not None and value is not self._connection:
            self._snapshot_guard.violated = True
            raise sqlite3.DatabaseError("SNAPSHOT_CONNECTION_PINNED")
        self._connection = value

    def guard_snapshot(self, deadline):
        return SnapshotGuard(self, deadline)

    def __enter__(self):
        try:
            self.connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                                              uri=True, timeout=0.15, factory=_SnapshotConnection)
            self.connection.row_factory = sqlite3.Row
            self.connection.create_aggregate("decimal_sum", 1, DecimalSum)
            self.connection.create_function("decimal_add", 2, decimal_add, deterministic=True)
            self.connection.create_function("decimal_sign", 1, decimal_sign, deterministic=True)
            self.connection.create_function("utc_clock", 1, utc_clock, deterministic=True)
            self.connection.execute("PRAGMA query_only=ON")
            self.connection.execute("BEGIN")
            if self.trace:
                self.connection.set_trace_callback(self.trace)
        except sqlite3.Error:
            self.errors.append("DATABASE_READ_UNAVAILABLE")
        return self

    def __exit__(self, *args):
        if self.connection:
            self.connection.close()

    def query(self, sql, params=()):
        self.query_count += 1
        if self.connection is None:
            return []
        start = time.perf_counter()
        try:
            return [dict(row) for row in self.connection.execute(sql, params)]
        except sqlite3.Error:
            self.errors.append("QUERY_UNAVAILABLE")
            return []
        finally:
            self.query_seconds += time.perf_counter() - start

    def columns(self, table):
        if table not in TABLE_FIELDS:
            raise ValueError("UNCLASSIFIED_DATASET")
        if table not in self.schema:
            self.schema[table] = {row["name"] for row in self.query(f'PRAGMA table_info("{table}")')}
        return self.schema[table]

    def select(self, table, alias=""):
        cols = self.columns(table)
        prefix = alias + "." if alias else ""
        values = []
        for name in TABLE_FIELDS[table].split():
            if name not in cols:
                continue
            column = f'{prefix}"{name}"'
            if name.endswith("_json") or name == "detail":
                values.extend((f"CASE WHEN length(CAST({column} AS BLOB)) <= {JSON_LIMIT} THEN {column} END AS {name}",
                               f"length(CAST({column} AS BLOB)) > {JSON_LIMIT} AS {name}_oversize"))
            else:
                values.append(column)
        return ",".join(values)

    @cached_property
    def market_identity_index(self):
        return bool(self.query("SELECT 1 FROM sqlite_master WHERE type='index' "
                               "AND tbl_name='market_snapshots' AND name='idx_snapshot_identity'"))

    def trade_clock_details(self, key, quote):
        """An EXIT-only IOL book has a separate clock from a scanner trade."""
        if (quote.get("metadata_source") != "IOL_REST"
                or quote.get("opening_block_reason") != "IOL_EXIT_OBSERVATION_ONLY"
                or quote.get("trade_at")):
            return {"trade_at": quote.get("trade_at")}
        missing = "El lector EXIT publica el libro. Falta una hora de negocio del scanner para esta variante."
        result = {"trade_at": None, "trade_freshness_reason": missing, "trade_at_reason": missing}
        required = {"id", "observed_at", "trade_at", "metadata_source", "opening_block_reason", "source",
                    "symbol", "asset_class", "market", "currency", "settlement"}
        if not all(key) or not required <= self.columns("market_snapshots"):
            return result
        identity = "symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?"
        if self.market_identity_index:
            sample = f"market_snapshots WHERE {identity} ORDER BY id DESC LIMIT 128"
            scope = ""
        else:
            sample = "market_snapshots WHERE id>COALESCE((SELECT MAX(id) FROM market_snapshots),0)-500"
            scope = f"AND {identity}"
        rows = self.query(f"""SELECT observed_at,trade_at FROM (SELECT id,observed_at,trade_at,
            source,metadata_source,opening_block_reason,symbol,asset_class,market,currency,settlement FROM {sample})
            WHERE source='PRODUCTION_PAPER' AND metadata_source='IOL_REST'
                AND opening_block_reason IS NOT 'IOL_EXIT_OBSERVATION_ONLY' AND trade_at IS NOT NULL
                {scope} ORDER BY id DESC""", key)
        now = utc_clock(self.now)
        for row in rows:
            origin, receipt = utc_clock(row["trade_at"]), utc_clock(row["observed_at"])
            if origin and receipt and origin <= receipt <= now:
                return {"trade_at": row["trade_at"], "trade_receipt_at": row["observed_at"],
                        "trade_source": "Scanner IOL"}
        return result

    def page(self, table, *, where="", params=(), order="", offset=0, limit=10):
        columns = self.select(table)
        if not columns:
            return Page(table, offset=offset, reason="DATASET_NOT_PUBLISHED")
        condition = " WHERE " + where if where else ""
        errors = len(self.errors)
        count = self.query(f'SELECT COUNT(*) n FROM "{table}"{condition}', params)
        rows = self.query(f'SELECT {columns} FROM "{table}"{condition}' +
                          (" ORDER BY " + order if order else "") + " LIMIT ? OFFSET ?",
                          (*params, min(ROW_LIMIT, max(1, limit)), max(0, offset)))
        if len(self.errors) != errors:
            return Page(table, offset=offset, reason="DATASET_SCHEMA_OR_READ_ERROR")
        return Page(table, rows, count[0]["n"] if count else None, "AVAILABLE", offset)

    def one(self, table, where="id=1", params=()):
        columns = self.select(table)
        if not columns:
            return {}
        return next(iter(self.query(f'SELECT {columns} FROM "{table}" WHERE {where} LIMIT 1', params)), {})

    def by_keys(self, table, column, keys):
        if not keys or column not in self.columns(table):
            return []
        return self.query(f'SELECT {self.select(table)} FROM "{table}" WHERE "{column}" IN (' +
                          ",".join("?" for _ in keys) + ") LIMIT ?", (*keys, 10 * 20))


class Projection:
    def __init__(self, store, filters=None, *, generation_reader=None):
        self.store = store
        self.filters = dict(filters or {})
        self.now = store.now
        self.offset = max(0, min(100000, self.integer(self.filters.get("offset"), 0)))
        self.generation_reader = generation_reader

    @staticmethod
    def integer(value, default):
        try:
            return int(value)
        except (ValueError, TypeError):
            return default

    @cached_property
    def market_provider(self):
        from rc6_operational_market_profile import market_profile
        return market_profile(self.now)

    @cached_property
    def native_source_scope(self):
        from rc6_operational_market_profile import current_source_scope
        return self.market_provider == "IOL_REST" or current_source_scope(self.now)

    @cached_property
    def iol_authentication(self):
        if self.market_provider != "IOL_REST":
            return {}
        from er_dashboard_truth_projection_rc6 import iol_authentication_receipt
        row = self.store.one("api_health", "component=?", ("IOL_REST_AUTH",))
        return iol_authentication_receipt(row, self.now)

    @cached_property
    def iol_scanner_sample(self):
        """Bind the observer's receipt clock to the recorded IOL instrument and trade."""
        from bs_instrument_contracts import aware_datetime
        from rc6_iol_intraday import FRESH_SECONDS

        receipt = self.runtime.get("last_market_data_at")
        missing = "El último recibo del scanner carece de un negocio IOL con identidad y reloj conciliados."
        receipt_age = age(receipt, self.now)
        sample = {"receipt_clock": receipt if receipt_age is not None else None,
                  "receipt_clock_reason": "El scanner carece de una recepción con reloj válido para el corte.",
                  "provider_clock": None, "provider_clock_reason": missing, "data_freshness": UNKNOWN,
                  "data_freshness_reason": missing, "book_clock": None, "book_clock_reason": missing,
                  "data_quality": missing}
        required = {"id", "symbol", "asset_class", "market", "currency", "settlement", "trade_at", "book_at",
                    "observed_at", "source", "metadata_source", "last_kind", "iol_trade_evidence"}
        if receipt_age is None or not required <= self.store.columns("market_snapshots"):
            return sample
        # The writer stores the very same ISO string in both tables. A release
        # with the observed-at index can recover it even after a long run of EXIT
        # books. Bound the legacy lookup when older schemas lack that index.
        indexed = self.store.query("SELECT 1 FROM sqlite_master WHERE type='index' "
                                   "AND name='idx_rc6_market_snapshot_observed_jd' AND tbl_name='market_snapshots'")
        lookup = ("market_snapshots INDEXED BY idx_rc6_market_snapshot_observed_jd WHERE "
                  "julianday(observed_at)=julianday(:receipt)" if indexed else
                  "market_snapshots WHERE id>(SELECT COALESCE(MAX(id),0)-500 FROM market_snapshots)")
        rows = self.store.query(f"""SELECT symbol,asset_class,market,currency,settlement,trade_at,book_at,
            CASE WHEN length(iol_trade_evidence)<=4096 THEN iol_trade_evidence END AS trade_receipt
            FROM {lookup} AND observed_at=:receipt AND metadata_source='IOL_REST'
            AND source='PRODUCTION_PAPER' AND last_kind='TRADE' LIMIT 2""", {"receipt": receipt})
        if len(rows) != 1:
            return sample
        row = rows[0]
        identity = [row[name] for name in ("symbol", "asset_class", "market", "currency", "settlement")]
        event = json_object(row["trade_receipt"])
        try:
            trade, book, captured = map(aware_datetime, (row["trade_at"], row["book_at"], receipt))
            if (not all(isinstance(value, str) and value.strip() and value != "UNKNOWN" for value in identity)
                    or event.get("identity") != identity or aware_datetime(event.get("trade_at")) != trade
                    or not re.fullmatch(r"[0-9a-f]{64}", str(event.get("gateway_generation")))
                    or not trade <= aware_datetime(event.get("received_at")) <= captured or book > captured):
                return sample
        except (TypeError, ValueError, OverflowError):
            return sample
        sample.update(provider_clock=row["trade_at"], book_clock=row["book_at"],
                      data_freshness=freshness(min(trade, book).isoformat(), self.now, FRESH_SECONDS),
                      data_quality="Negocio y libro de " + " / ".join(identity))
        return sample

    @cached_property
    def runtime(self):
        state = self.store.one("observer_state")
        # The PAPER scanner deliberately sleeps for its configured interval
        # after each completed cycle. A fixed 30-second TTL marks the normal
        # 60-second idle period STALE. Bound the allowance; malformed or
        # unusually long intervals keep the conservative 30-second verdict.
        interval = self.integer(os.getenv("PAPER_OBSERVER_INTERVAL_SECONDS", "60"), 0)
        heartbeat_budget = interval + 15 if 15 <= interval <= 120 else 30
        return {**state, "heartbeat_age": age(state.get("heartbeat_at"), self.now),
                "heartbeat_budget_seconds": heartbeat_budget,
                "heartbeat_freshness": freshness(state.get("heartbeat_at"), self.now, heartbeat_budget),
                "market_age": age(state.get("last_market_data_at"), self.now),
                "market_freshness": freshness(state.get("last_market_data_at"), self.now)}

    @cached_property
    def release_evidence(self):
        """A Deploy V2 marker attests its installation cut only."""
        sha = os.getenv("POROTA_BUILD_SHA", "")
        tree = os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
        if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (sha, tree)):
            return {}, "El proceso del dashboard no tiene SHA y árbol de release configurados."
        row, status = self.bounded_file("CURRENT_STATE_V2.json", root=self.store.path.parent.parent / "deploy")
        if status != "AVAILABLE":
            return {}, status
        if (row.get("candidate_sha"), row.get("candidate_tree_sha")) != (sha, tree):
            return {}, "El marcador de Deploy V2 corresponde a otro SHA o árbol."
        if row.get("validation_status") != "VALIDATED_RUNTIME":
            return {}, "Deploy V2 todavía no publicó la validación física del release."
        if not all(isinstance(row.get(key), str) and re.fullmatch(pattern, row[key])
                   for key, pattern in (("image_id", r"sha256:[0-9a-f]{64}"),
                                        ("deployment_sha", r"[0-9a-f]{40}"),
                                        ("download_receipt_sha256", r"[0-9a-f]{64}"))):
            return {}, "El marcador de Deploy V2 no aporta digest, SHA de promoción y hash de descarga válidos."
        if age(row.get("recorded_at"), self.now) is None:
            return {}, "El marcador de Deploy V2 tiene reloj inválido o posterior al corte."
        if (row.get("mode") != "PRODUCTION_PAPER" or row.get("real_order_capability") != "BLOCKED"
                or row.get("real_order_routes") != "NOT_CALLED" or type(row.get("real_orders_sent")) is not int
                or row["real_orders_sent"] != 0):
            return {}, "El marcador de Deploy V2 no cumple la atestación PAPER/0."
        return row, ""



    @cached_property
    def paper_selection_root(self):
        from cg_paper_workspace import artifact_root
        return artifact_root(self.store.path) / "paper-operational-selection"

    @cached_property
    def paper_selection_source_identity(self):
        if self.market_provider != "IOL_REST":
            return None
        from rc6_paper_selection_reader import paper_selection_source_identity
        try:
            return paper_selection_source_identity(self.store.path, self.store.connection)
        except (OSError, ValueError, sqlite3.Error, AttributeError, KeyError, TypeError):
            return None

    @cached_property
    def paper_selection(self):
        """Sole operational selector evidence. Never read a SHADOW fallback."""
        if self.market_provider != "IOL_REST":
            return {"state": "NO_VERIFICADO", "reason": "PAPER_SELECTION_NOT_APPLICABLE", "report": {}}
        identity = self.paper_selection_source_identity
        if identity is None:
            return {"state": "NO_VERIFICADO", "reason": "PAPER_SELECTION_DATASET_UNVERIFIED", "report": {}}
        from rc6_paper_selection_reader import read_paper_operational_selection
        return read_paper_operational_selection(self.paper_selection_root, as_of=self.now,
                                                expected_source_identity=identity)

    @cached_property
    def selection_due(self):
        from co_market_sessions_hf6 import byma_paper_spot_phase
        return self.market_provider == "IOL_REST" and byma_paper_spot_phase(self.now) == "OPEN"

    @property
    def selection_measurements(self):
        cut = self.paper_selection
        if cut.get("state") != "PAPER_OPERATIONAL_SELECTION":
            return {}
        data = cut.get("report", {}).get("selection_measurements")
        return data if isinstance(data, dict) else {}

    @property
    def live_cohort(self):
        data = self.selection_measurements
        if data.get("missing_plans") != []:
            return {}
        groups = data.get("by_currency")
        cohort = groups.get(self.filters.get("currency") or "ARS") if isinstance(groups, dict) else None
        if not isinstance(cohort, dict):
            return {}
        from rc6_paper_selection_measurements import FIELDS
        return (cohort if all(type(cohort.get(k)) is int and cohort[k] >= 0 for k in FIELDS)
                and all(cohort[k] <= cohort["evaluated"] for k in FIELDS) else {})

    def paper_selection_worker(self):
        cut = self.paper_selection
        report = cut.get("report", {})
        verified = cut.get("state") == "PAPER_OPERATIONAL_SELECTION"
        clock = report.get("as_of") if verified else None
        return {"worker": "Selector operativo PAPER", "source": "operational-selection.json.gz · observación",
                "state": "PAPER_OPERATIONAL_SELECTION" if verified else cut.get("reason") or UNKNOWN,
                "code": cut.get("reason"), "as_of": clock, "last_attempt_at": cut.get("last_attempt_at"),
                "last_success_at": cut.get("last_success_at"),
                "age_seconds": age(clock, self.now), "heartbeat_budget_seconds": 120,
                "freshness": freshness(clock, self.now, 120) if verified else UNKNOWN,
                "real_orders_sent": report.get("real_orders_sent") if verified else None,
                "detail": {"autoridad": "OBSERVATION_PRIORITY_ONLY" if verified else UNKNOWN,
                           "autoridad_entrada": False,
                           "recibo_selección": cut.get("retained_receipt") if verified else None}}





    def daily_where(self, column, session=None):
        start = datetime.combine(session or self.now.astimezone(TZ).date(), datetime.min.time(), TZ)
        return f"julianday({column})>=julianday(?) AND julianday({column})<julianday(?)", (
            start.isoformat(), (start + timedelta(days=1)).isoformat())

    def period_where(self, column, period):
        start, end = period
        lower = datetime.combine(start, datetime.min.time(), TZ)
        upper = min(self.now, datetime.combine(end, datetime.max.time(), TZ))
        # SQLite julianday() rounds near midnight. Compare canonical UTC
        # microseconds so a close at 23:59:59.999999 ART stays in that date.
        return f"utc_clock({column}) BETWEEN ? AND ?", (utc_clock(lower), utc_clock(upper))

    def instrument_filter(self, alias="c"):
        prefix = alias + "." if alias else ""
        where, params = [], []
        for name, column in (("family", "instrument_type"), ("market", "market"),
                             ("currency", "currency"), ("settlement", "settlement")):
            value = self.filters.get(name)
            if value:
                where.append(f"{prefix}{column}=? COLLATE NOCASE")
                params.append(value)
        if self.filters.get("q"):
            where.append(f"({prefix}ticker LIKE ? ESCAPE '\\' OR {prefix}description LIKE ? ESCAPE '\\')")
            needle = str(self.filters["q"]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.extend(["%" + needle + "%"] * 2)
        return where, params

    def catalog(self, limit=10, families=()):
        s = self.store
        exact = set(CATALOG_KEY)
        if not exact <= s.columns("financial_instrument_catalog"):
            return Page("financial_instrument_catalog", reason="EXACT_CATALOG_IDENTITY_UNAVAILABLE")
        where, params = self.instrument_filter()
        if families:
            where.append("c.instrument_type IN (" + ",".join("?" for _ in families) + ")")
            params.extend(families)
        ready = exact | {"can_simulate", "status", "checked_at", "detail"}
        has_ready = ready <= s.columns("candidate_identity_v2")
        key = self.filters.get("identity")
        if key:
            try:
                values = json.loads(key)
                if not isinstance(values, list) or len(values) != 5 or not all(isinstance(v, str) and v.strip() for v in values):
                    raise ValueError
            except (ValueError, TypeError):
                return Page("financial_instrument_catalog", reason="EXACT_IDENTITY_REQUIRED")
            where.extend(f"c.{column}=?" for column in CATALOG_KEY)
            params.extend(values)
        readiness = {"RUNTIME_READY": "CATALOG_ELIGIBLE"}.get(
            self.filters.get("state"), self.filters.get("state"))
        exact_join = " AND ".join(f"r.{c}=c.{c}" for c in CATALOG_KEY)
        # Both the count/filter and the visible row must use the same
        # classification. One ready row among duplicate identities is not
        # eligible; missing candidates are pending, not a recorded impediment.
        ready_expression = ("typeof(r.can_simulate) IN ('integer','real') "
                            "AND r.can_simulate=1 AND upper(r.status)='AVAILABLE'")
        state_expression = (
            "CASE WHEN COUNT(*)=0 THEN 'CATALOG_PENDING' "
            "WHEN COUNT(*)>1 THEN 'CATALOG_AMBIGUOUS' "
            f"WHEN MAX(CASE WHEN {ready_expression} THEN 1 ELSE 0 END)=1 "
            "THEN 'CATALOG_ELIGIBLE' ELSE 'CATALOG_BLOCKED' END"
        )
        if readiness in {"CATALOG_ELIGIBLE", "CATALOG_BLOCKED", "CATALOG_PENDING",
                         "CATALOG_AMBIGUOUS", "NO_READY"}:
            state_sql = (f"(SELECT {state_expression} FROM candidate_identity_v2 r WHERE {exact_join})"
                         if has_ready else "'CATALOG_PENDING'")
            where.append(state_sql + ("<>?" if readiness == "NO_READY" else "=?"))
            params.append("CATALOG_ELIGIBLE" if readiness == "NO_READY" else readiness)
        clause = " WHERE " + " AND ".join(where) if where else ""
        errors = len(s.errors)
        count = s.query("SELECT COUNT(*) n FROM financial_instrument_catalog c" + clause, params)
        page_sql = f"SELECT {s.select('financial_instrument_catalog','c')} FROM financial_instrument_catalog c{clause} ORDER BY c.ticker,c.instrument_type,c.market,c.currency,c.settlement LIMIT ? OFFSET ?"
        rows = s.query(page_sql, (*params, min(10, limit), self.offset))
        # Aggregate the at-most-ten exact identities in SQLite. A row LIMIT
        # on raw candidates can hide duplicate identities or starve a valid
        # key later in the page. Grouping bounds returned rows without
        # truncating evidence. Do not expose an arbitrary duplicate's detail.
        predicate = " OR ".join("(" + " AND ".join(f"{c}=?" for c in CATALOG_KEY) + ")" for _ in rows)
        args = tuple(r[c] for r in rows for c in CATALOG_KEY)
        mapping = {}
        if rows and has_ready:
            keys = ",".join(CATALOG_KEY)
            candidates = s.query(
                f"SELECT {keys},{state_expression} catalog_state,"
                f"CASE WHEN COUNT(*)=1 THEN MAX(CASE WHEN length(CAST(detail AS BLOB))<={JSON_LIMIT} "
                "THEN detail END) END detail,"
                "CASE WHEN COUNT(*)=1 THEN MAX(status) END status,"
                "CASE WHEN COUNT(*)=1 THEN MAX(checked_at) END checked_at "
                f"FROM candidate_identity_v2 r WHERE {predicate} GROUP BY {keys}", args)
            mapping = {tuple(candidate[c] for c in CATALOG_KEY): candidate for candidate in candidates}
        if len(s.errors) != errors:
            return Page("financial_instrument_catalog + candidate_identity_v2", reason="CATALOG_READ_ERROR")
        catalog_receipts = (self.iol_catalog_receipts(predicate, args)
                            if rows and self.market_provider == "IOL_REST" else {})
        from .catalog_controls import annotate
        reviews = {}
        if rows and self.market_provider == "IOL_REST":
            from rc6_iol_catalog_review import catalog_review_status
            reviews = catalog_review_status(s.connection, s.path, self.now,
                                            [tuple(row[k] for k in CATALOG_KEY) for row in rows])
            catalog_receipts.update(self.iol_catalog_existing_fixed_income_receipts(rows, catalog_receipts))
        for row in rows:
            identity = tuple(row[c] for c in CATALOG_KEY)
            candidate = mapping.get(identity, {})
            catalog_state = candidate.get("catalog_state", "CATALOG_PENDING")
            if catalog_state == "CATALOG_AMBIGUOUS":
                readiness_reason = "La identidad tiene más de un candidato."
            elif catalog_state == "CATALOG_PENDING":
                readiness_reason = "Falta publicar la evaluación de catálogo de esta variante."
            elif catalog_state == "CATALOG_ELIGIBLE":
                readiness_reason = candidate.get("detail") or "Candidato disponible para simulación."
            else:
                readiness_reason = candidate.get("detail") or str(candidate.get("status") or "Evaluación pendiente.")
            metadata = contract_labels(validated_metrics(json_object(row.pop("metadata_json", None)), self.now))
            row.update(family=row["instrument_type"], symbol=row["ticker"],
                       identity=(json.dumps(identity, separators=(",", ":"))
                                 if all(isinstance(value, str) and value.strip() for value in identity) else None),
                       readiness=catalog_state, catalog_reason=readiness_reason,
                       readiness_as_of=candidate.get("checked_at"), reason=readiness_reason,
                       source="financial_instrument_catalog · candidate_identity_v2",
                       identity_source=metadata.get("_discovery_source") or metadata.get("source"),
                       identity_source_reason="La fila de catálogo carece de una fuente de identidad registrada.",
                       settlement_source_reason="El registro de catálogo carece del recibo que acredita el plazo.",
                       readiness_as_of_reason="El registro de candidatos carece de una evaluación fechada para esta identidad.",
                       last_seen_at_reason="El catálogo carece de un reloj verificable para esta ficha.",
                       status_reason="La ficha carece de un estado de publicación registrado.",
                       freshness_reason="La vigencia exige una fecha de catálogo válida para este corte.",
                       freshness=_catalog_freshness(row.get("last_seen_at"), self.now),
                       entry_authority=UNKNOWN, metadata=metadata, strategy_route=metadata.get("strategy_route"))
            annotate(self, row, catalog_receipts.get(identity, {}), reviews.get(identity, {}))
        return Page("financial_instrument_catalog + candidate_identity_v2", rows,
                    count[0]["n"] if count else None, "AVAILABLE", self.offset)

    def iol_catalog_receipts(self, predicate, args):
        """Read only visible variants and reject a now-ambiguous wire identity."""
        from rc6_iol_catalog_receipt import clocks

        store = self.store
        table = "iol_catalog_receipts"
        if not set(CATALOG_KEY + IOL_CATALOG_CLOCKS + IOL_CATALOG_DIGESTS) <= store.columns(table):
            return {}
        records = store.query(f"""SELECT {store.select(table, 'i')} FROM {table} i
            WHERE ({predicate}) AND {IOL_CATALOG_UNAMBIGUOUS}""", args)
        result = {}
        seen = set()
        for record in records:
            key = tuple(record[part] for part in CATALOG_KEY)
            if key in seen:
                result[key] = {"iol_catalog_freshness": UNKNOWN}
                continue
            seen.add(key)
            asset, settlement = (record[field] for field in IOL_CATALOG_CLOCKS)
            rejected = record.get("rejected_at")
            if rejected:
                if age(rejected, self.now) is None:
                    result[key] = {"iol_catalog_freshness": UNKNOWN}
                    continue
                asset_at = utc_clock(asset)
                if asset_at is None or asset_at <= utc_clock(rejected):
                    result[key] = {"iol_catalog_freshness": "BLOCKED", "iol_catalog_rejected_at": rejected}
                    continue
            if not clocks(record, self.now):
                result[key] = {"iol_catalog_freshness": UNKNOWN}
                continue
            result[key] = self.iol_catalog_fields(asset, settlement)
        return result

    def iol_catalog_fields(self, asset, settlement):
        # The original inventory freshness budget applies to this witness.
        # Current market prices, books and admission have separate guards.
        return {"iol_asset_received_at": asset, "iol_settlement_received_at": settlement,
                "iol_catalog_freshness": _catalog_freshness(asset, self.now)}

    def iol_catalog_existing_fixed_income_receipts(self, rows, current):
        """Use the previous release's native debt book only when all five fields reconcile."""
        from rc6_fixed_income_iol_evidence import FAMILIES, MAX_BOOK_BYTES, iol_native_book_fields

        exact = [tuple(row[part] for part in CATALOG_KEY) for row in rows if row["instrument_type"] in FAMILIES]
        keys = [key for key in exact if key not in current]
        store = self.store
        required = {"id", "symbol", "asset_class", "market", "currency", "settlement", "source", "metadata_source",
                    "iol_native_rest_book", "observed_at"}
        if not keys or not required <= store.columns("market_snapshots"):
            return {}
        values = ",".join("(?,?,?,?,?)" for _ in keys)
        records = store.query(f"""WITH visible({','.join(CATALOG_KEY)}) AS (VALUES {values})
            SELECT i.*, m.observed_at,
                CASE WHEN length(CAST(m.iol_native_rest_book AS BLOB)) <= ? THEN m.iol_native_rest_book END AS proof
            FROM visible i JOIN market_snapshots m ON m.id=(
                SELECT id FROM market_snapshots WHERE symbol=i.ticker AND asset_class=i.instrument_type
                    AND market=i.market AND currency=i.currency AND settlement=i.settlement ORDER BY id DESC LIMIT 1)
            WHERE m.source='PRODUCTION_PAPER' AND m.metadata_source='IOL_REST' AND {IOL_CATALOG_UNAMBIGUOUS}""",
            (*[value for key in keys for value in key], MAX_BOOK_BYTES + 100))
        result = {}
        for record in records:
            identity = tuple(record[part] for part in CATALOG_KEY)
            proof = json_object(record.get("proof"))
            try:
                fields = iol_native_book_fields(proof, identity)
                if utc_clock(fields["observed_at"]) != utc_clock(record["observed_at"]) or age(fields["observed_at"], self.now) is None:
                    continue
                result[identity] = {**self.iol_catalog_fields(proof["asset_received_at_utc"], proof["received_at_utc"]),
                                    "catalog_control_source": "Libro nativo IOL de renta fija"}
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
        return result

    def counts(self):
        s = self.store
        result = {}
        if {"can_simulate", "status"} <= s.columns("candidate_identity_v2"):
            row = s.query("SELECT COUNT(*) total,SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END) ready FROM candidate_identity_v2")
            if row:
                result.update(READY=row[0]["ready"] or 0, catalog_candidates=row[0]["total"])
        if {"status", "source"} <= s.columns("paper_positions"):
            row = s.query("SELECT COUNT(*) n FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN'")
            if row:
                result["open_positions"] = row[0]["n"]
            if "closed_at" in s.columns("paper_positions"):
                condition, params = self.daily_where("closed_at")
                row = s.query("SELECT COUNT(*) n FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED' AND " + condition, params)
                if row:
                    result["closed_today"] = row[0]["n"]
        # Observation counts must come from the exact PAPER cohort. Native
        # ledger counts above are independent. No archives or SHADOW counts
        # may manufacture an OPEN selection or a native BUY/fill stage.
        live = self.live_cohort
        if self.filters.get("channel") in {None, "PAPER_OPERATIONAL_SELECTION"}:
            for key, source in (("ELIGIBLE", "eligible"), ("TRADEABLE", "tradeable"), ("HOT", "hot"),
                                ("WARM", "warm"), ("EXIT_PRIORITY", "exit_priority"),
                                ("EVALUATED", "evaluated"), ("SIGNAL_EVALUATED", "signal_evaluated")):
                result[key] = live.get(source)
            result["SIGNAL"] = live.get("signals") if live.get("signal_evaluated", 0) > 0 else None
        return result

    def position_scope(self, columns, *, closed, period=None, today=False):
        where, params = ["source='PRODUCTION_PAPER'", "status=?"], ["CLOSED" if closed else "OPEN"]
        if period:
            condition, args = self.period_where("closed_at", period)
            where.append(condition)
            params.extend(args)
        elif today and "closed_at" in columns:
            condition, args = self.daily_where("closed_at")
            where.append(condition)
            params.extend(args)
        for key, column in POSITION_FILTERS.items():
            if self.filters.get(key) and column in columns:
                where.append(f"{column} LIKE ?" if key == "q" else f"{column}=? COLLATE NOCASE")
                params.append("%" + self.filters[key] + "%" if key == "q" else self.filters[key])
        return " AND ".join(where), tuple(params)

    def position_filters_supported(self, columns):
        return all(not self.filters.get(key) or column in columns for key, column in POSITION_FILTERS.items())

    def positions(self, closed=False, limit=10, today=False, *, detailed=True, period=None):
        s = self.store
        cols = s.columns("paper_positions")
        if "source" not in cols:
            return Page("paper_positions", reason="PAPER_POSITION_SOURCE_UNVERIFIED")
        if not {"status", "paper_id", "opened_at"} <= cols:
            return Page("paper_positions", reason="POSITION_SCHEMA_UNAVAILABLE")
        if period and "closed_at" not in cols:
            return Page("paper_positions", reason="PERFORMANCE_CLOSE_CLOCK_UNAVAILABLE")
        if period and not self.position_filters_supported(cols):
            return Page("paper_positions", reason=PERIOD_SCOPE_ERROR)
        where, params = self.position_scope(cols, closed=closed, period=period, today=today)
        order = "opened_at,paper_id"
        if closed and "closed_at" in cols:
            order = "utc_clock(closed_at) DESC,paper_id" if period else "closed_at DESC,paper_id"
        page = s.page("paper_positions", where=where, params=params, order=order, offset=self.offset, limit=limit)
        keys = [r["paper_id"] for r in page.rows]
        marks = {r["paper_id"]: r for r in s.by_keys("paper_position_marks", "paper_id", keys)}
        intents = {r["paper_id"]: r for r in s.by_keys("paper_exit_intents", "paper_id", keys)}
        carry = {r["paper_id"]: r for r in s.by_keys("paper_spot_carry", "paper_id", keys)} if detailed else {}
        prior_errors = len(s.errors)
        sales = []
        partial_schema = "paper_id" in s.columns("paper_spot_sales")
        if keys and partial_schema:
            slots = ",".join("?" for _ in keys)
            sales = s.query(f"SELECT {s.select('paper_spot_sales')} FROM paper_spot_sales WHERE paper_id IN ({slots})", keys)
        partial_source = partial_schema and len(s.errors) == prior_errors
        from .paper_evidence import financial_rows, position_terms
        fills, samples, receipts, triggers, assessments = financial_rows(s, page.rows)
        supervisor = self.workers().rows if keys and not closed else []
        for row in page.rows:
            mark_record = marks.get(row["paper_id"], {})
            # Reuse the PAPER ledger's exact residual lot and allocated entry
            # cost. A partial sale must not value the original quantity again.
            unrealized = remaining = None
            if not closed and s.connection is not None and not row.get("features_json_oversize"):
                try:
                    from cd_spot_ledger import partition, entry_terms
                    residual, _ = partition(s.connection, row, self.now)
                    if residual is not None:
                        quantity, cost, entry, factor = entry_terms(residual)
                        remaining = str(quantity)
                        if (freshness(mark_record.get("book_at"), self.now, 120) == "FRESH"
                                and freshness(mark_record.get("marked_at"), self.now, 120) == "FRESH"
                                and age(row.get("opened_at"), datetime.fromisoformat(
                                    str(mark_record.get("book_at")).replace("Z", "+00:00"))) is not None):
                            bid = Decimal(str(mark_record.get("mark_price")))
                            if bid.is_finite() and bid > 0:
                                unrealized = str((bid - entry) * quantity * factor - cost)
                except (ValueError, TypeError, KeyError, OverflowError, sqlite3.Error, InvalidOperation):
                    # Invalid ledger or mark evidence cannot become a measured PnL.
                    pass
            features = json_object(row.pop("features_json", None))
            row["features"] = features
            row.update(family=row.get("asset_class"), strategy=row.get("strategy_version"),
                       mark=mark_record.get("mark_price"),
                       mark_as_of=mark_record.get("book_at"),
                       exit_state=intents.get(row["paper_id"], {}).get("state"),
                       exit_reason=intents.get(row["paper_id"], {}).get("blocked_reason"),
                       exit_cause=intents.get(row["paper_id"], {}).get("cause"),
                       exit_due_at=intents.get(row["paper_id"], {}).get("due_at"),
                       supervised_at=intents.get(row["paper_id"], {}).get("supervised_at"),
                       source=row.get("source") or "paper_positions",
                       mark_recorded_at=mark_record.get("marked_at"),
                       lifecycle=features.get("lifecycle_owner"), risk_contribution=features.get("risk_contribution"),
                       eod_at=features.get("eod_deadline"), maxhold_at=features.get("max_hold_deadline"),
                       executable_mark=UNKNOWN, unrealized_pnl=unrealized, remaining_quantity=remaining,
                       mfe="NO_MEDIDO", mae="NO_MEDIDO", workers=supervisor)
            end = utc_clock(row.get("closed_at")) if closed else None
            row["time_in_position_seconds"] = age(row.get("opened_at"), datetime.fromisoformat(end) if end else self.now)
            row["partial_sales"] = [r for r in sales if r["paper_id"] == row["paper_id"]]
            pk = row["paper_id"]
            receipt = carry.get(pk, {})
            if receipt:
                from .paper_evidence import carry_terms
                carry_terms(row, receipt, self.now)
            position_terms(row, fills.get(pk, []), samples.get(pk, {}), receipts,
                           triggers.get(pk, {}), assessments.get(pk, {}), s, self.now, detailed=detailed, deadline=time.monotonic() + 0.5,
                           closed=closed, partial_source=partial_source)
        return page

    def decisions(self, *, paper_only=False):
        s = self.store
        columns = s.columns("paper_decisions")
        if "source" not in columns:
            return Page("paper_decisions", reason="La fuente de decisiones no acredita procedencia PAPER.")
        # Explicit historical import provenance is inspectable, never a current
        # signal or entry authority. All retired experimental sources are excluded.
        scope = ("source='PRODUCTION_PAPER'" if paper_only else
                 "source IN ('PRODUCTION_PAPER','PAPER','LEGACY_IMPORT')")
        page = s.page("paper_decisions", where=scope,
                      order="id DESC" if "id" in columns else "", offset=self.offset)
        if page.state != "AVAILABLE":
            return page
        errors = len(s.errors)
        keys = [r.get("decision_key") for r in page.rows if r.get("decision_key")]
        from . import paper_evidence
        gates = {r["decision_key"]: r for r in s.by_keys("trade_gate_evaluations", "decision_key", keys)}
        gate_schema_available = paper_evidence.GATE_REASON_FIELDS <= s.columns("trade_gate_evaluations")
        evidence = paper_evidence.receipts_by_key(s, keys)
        frozen_quotes = paper_evidence.frozen_decision_quotes(s, page.rows)
        if len(s.errors) != errors:
            return Page("paper_decisions + trade_gate_evaluations", reason="DECISION_EVIDENCE_READ_ERROR")
        for row in page.rows:
            features = json_object(row.pop("features_json", None))
            gate = gates.get(row.get("decision_key"), {})
            # A matching key is necessary, but a conflicting native ticker
            # must not replace this decision's original reason or gate stages.
            gate_identity_conflict = bool(gate and gate.get("symbol") != row.get("symbol"))
            if gate_identity_conflict:
                gate = {}
            receipt = evidence.get(row.get("decision_key"), {})
            payload = paper_evidence.payload(receipt, row.get("decision_key"))
            row.update(paper_evidence.decision_reason_provenance(
                row, gate, receipt, payload, gate_schema_available=gate_schema_available,
                gate_identity_conflict=gate_identity_conflict))
            # HOLD never enters the BUY-only economic/patrimonial gates in the
            # factual engine. An absent gate is therefore a known skipped stage
            # for HOLD, whereas a BUY without its gate remains unverified.
            skipped_buy_gates = (row.get("action") == "HOLD" and not gate
                                 and gate_schema_available and not gate_identity_conflict)
            result = gate.get("final_result")
            buy_without_result = row.get("action") == "BUY" and not result
            row.update(features=features, evidence=payload, gates=gate,
                       decision_source=row.get("source"),
                       strategy=row.get("strategy_version"), as_of=row.get("decided_at"),
                       family=features.get("asset_class") or features.get("family"),
                       market=features.get("market"), currency=features.get("currency"), settlement=features.get("settlement"),
                       signal=gate.get("technical_gate") or UNKNOWN,
                       signal_reason="La decisión se conserva sin un recibo contemporáneo del filtro técnico.",
                       economics="NOT_EVALUATED" if skipped_buy_gates else UNKNOWN,
                       risk=gate.get("patrimonial_gate") or ("NOT_EVALUATED" if skipped_buy_gates else UNKNOWN),
                       final=result or row.get("action") or UNKNOWN,
                       result_display="BUY_CANDIDATE" if buy_without_result else result or row.get("action") or UNKNOWN,
                       economics_reason=("El corte contiene la señal BUY. Falta el recibo de evaluación de entrada."
                                         if buy_without_result else None),
                       reason=gate.get("reason") or row.get("reason"), score_is_probability=False)
            detail = json_object(gate.get("detail_json"))
            paper_evidence.decision_terms(row, features, {**detail, "reason":row["reason"]}, payload,
                                          frozen_quote=frozen_quotes.get(row.get("decision_key")))
            row["previous_state"] = features.get("previous_state")
        return page

    def balances(self):
        s = self.store
        if not {"id", "currency", "measured_at"} <= s.columns("paper_equity_by_currency"):
            return Page("paper_equity_by_currency", reason="CURRENCY_LEDGER_UNAVAILABLE")
        errors = len(s.errors)
        currencies = sorted(CASH_CURRENCIES)
        placeholders = ",".join("(?)" for _ in currencies)
        rows = s.query(f"""WITH currencies(currency) AS (VALUES {placeholders})
            SELECT {s.select('paper_equity_by_currency', 'e')}
            FROM currencies JOIN paper_equity_by_currency e ON e.id=(
                SELECT x.id FROM paper_equity_by_currency x WHERE x.currency=currencies.currency
                ORDER BY x.id DESC LIMIT 1)
            ORDER BY e.currency""", currencies)
        quality = {r["currency"]: r for r in s.page("paper_valuation_quality").rows}
        if len(s.errors) != errors:
            return Page("paper_equity_by_currency + paper_valuation_quality", reason="CURRENCY_LEDGER_READ_ERROR")
        receipt_rows = s.by_keys("paper_equity_reconciliation", "currency", [row["currency"] for row in rows])
        receipts = {row["currency"]: row for row in receipt_rows}
        for row in rows:
            measured = utc_clock(row["measured_at"])
            mark_quality = quality.get(row["currency"], {})
            reason = ("La calidad publicada corresponde a otro corte de valuación." if mark_quality
                      else "El ledger no publicó calidad de valuación para esta moneda.")
            if not measured or utc_clock(mark_quality.get("measured_at")) != measured:
                mark_quality = {}
            row.update(freshness=freshness(row["measured_at"], self.now),
                       valuation_state=mark_quality.get("state", UNKNOWN),
                       valuation_state_reason=reason,
                       qualification_as_of=mark_quality.get("measured_at"),
                       stale_positions=mark_quality.get("stale_positions"),
                       reserved=row.get("caucion_principal"), source="paper_equity_by_currency")
            reconcile_balance(row, receipts.get(row["currency"], {}))
        source = "paper_equity_by_currency + paper_valuation_quality"
        if receipts:
            source += " + paper_equity_reconciliation"
        return Page(source, rows, len(rows), "AVAILABLE")

    def cauciones(self, decisions=False):
        """Read recorded PAPER placements or decisions, never calculate a live quote."""
        s = self.store
        if decisions:
            attempts = "paper_caucion_cash_sweep_attempts"
            if set(TABLE_FIELDS[attempts].split()) <= s.columns(attempts):
                errors = len(s.errors)
                rows = f"""SELECT attempt_id AS record_id,request_id,evaluated_at,status,code,
                    CASE WHEN length(CAST(result_json AS BLOB)) <= {JSON_LIMIT} THEN result_json END AS decision_json,
                    NULL AS paper_id,'{attempts}' AS source
                    FROM paper_caucion_cash_sweep_attempts"""
                legacy = "paper_caucion_allocations"
                if set(TABLE_FIELDS[legacy].split()) <= s.columns(legacy):
                    rows += f""" UNION ALL
                        SELECT a.request_id,a.request_id,a.evaluated_at,NULL,NULL,
                            CASE WHEN length(CAST(a.decision_json AS BLOB)) <= {JSON_LIMIT} THEN a.decision_json END,
                            a.paper_id,'{legacy}'
                        FROM paper_caucion_allocations a
                        WHERE NOT EXISTS (
                            SELECT 1 FROM paper_caucion_cash_sweep_attempts t
                            WHERE t.request_id=a.request_id AND (
                                (a.paper_id IS NOT NULL AND t.status='PLACED_SIMULATED')
                                OR (a.paper_id IS NULL AND t.evaluated_at=a.evaluated_at)))"""
                count = s.query(f"SELECT COUNT(*) n FROM ({rows})")
                items = s.query(f"""SELECT * FROM ({rows})
                    ORDER BY utc_clock(evaluated_at) DESC,request_id DESC,record_id DESC LIMIT ? OFFSET ?""",
                    (ROW_LIMIT, self.offset))
                if len(s.errors) != errors:
                    return Page(attempts, offset=self.offset, reason="DATASET_SCHEMA_OR_READ_ERROR")
                page = Page(attempts, items, count[0]["n"], "AVAILABLE", self.offset)
            else:
                page = s.page("paper_caucion_allocations", order="evaluated_at DESC,request_id DESC", offset=self.offset)
            for row in page.rows:
                result = json_object(row.pop("decision_json", None))
                decision = result["allocation"] if isinstance(result.get("allocation"), dict) else result
                selected = decision.get("selected") if isinstance(decision.get("selected"), dict) else {}
                status = row.get("status") or decision.get("status") or UNKNOWN
                paper_id = row.get("paper_id") or (decision.get("paper_id") if status == "PLACED_SIMULATED" else None)
                row.update(status=status, paper_id=paper_id,
                           currency=decision.get("currency") or selected.get("currency"),
                           reason=row.pop("code", None) or decision.get("code") or UNKNOWN,
                           principal=selected.get("principal"), selected=selected,
                           candidates=decision.get("candidates"), offer_rejections=result.get("offer_rejections"),
                           source=row.get("source") or "paper_caucion_allocations", as_of=row.get("evaluated_at"),
                           entry_authority="PAPER / SIMULATED" if paper_id else "HOLD / NO ORDER")
            return page
        page = s.page("paper_cauciones", order="opened_at DESC,paper_id DESC", offset=self.offset)
        # A page is not sufficient evidence for six legacy fee receipts.  The
        # reader audits the entire restatement set under Store's single RO
        # transaction before showing a PnL or net caucion result.
        if page.state == "AVAILABLE":
            try:
                from bt_caucion_paper import paper_caucion_economic_projection
                if getattr(s, "connection", None) is None:
                    raise ValueError("CAUCION_READ_SNAPSHOT_UNAVAILABLE")
                page.rows = paper_caucion_economic_projection(s.connection, page.rows, as_of=self.now)
                for item in page.rows:
                    item.setdefault("original_total_fees", item.get("total_fees"))
                    item["fee_description"] = ("Modelo público aplicado sólo en PAPER. La tarifa de cuenta no está acreditada."
                        if item.get("fee_evidence_scope") == "PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED"
                        else "Importe registrado en el contrato PAPER.")
            except (ValueError, KeyError, TypeError, sqlite3.Error):
                # Keep the factual placement identities navigable even when
                # the all-or-none economic proof rejects the ledger. Never
                # render unverified rate, principal, fees, interest or terms.
                page.rows = [{key: row.get(key) for key in (
                    "paper_id", "request_id", "instrument_id",
                    "currency", "opened_at", "maturity_at", "settled_at",
                    "status") if key in row} for row in page.rows]
                for row in page.rows:
                    row.update(as_of=row.get("opened_at"),
                               fee_evidence_scope="CAUCION_COST_PROVENANCE_NOT_VERIFIED",
                               broker_account_fees_verified=False,
                               entry_authority=UNKNOWN)
                page.state = UNKNOWN
                page.reason = "CAUCION_COST_PROVENANCE_NOT_VERIFIED"
                return page
        for row in page.rows:
            principal = decimal_amount(row.get("principal"))
            interest = decimal_amount(row.get("gross_interest"))
            fees = decimal_amount(row.get("total_fees"))
            rate = decimal_amount(row.get("annual_rate_fraction"))
            row.update(tna_percent=str(rate * 100) if rate is not None else None,
                       net_interest=str(interest - fees) if interest is not None and fees is not None else None,
                       terms=json_object(row.pop("terms_json", None)),
                       source=row.get("source") or "paper_cauciones", as_of=row.get("opened_at"),
                       freshness=UNKNOWN, entry_authority="PAPER / SIMULATED",
                       principal_verified=principal is not None,
                       broker_account_fees_verified=row.get("broker_account_fees_verified") is True)
        return page

    def exposure(self):
        if self.filters.get("currency"):
            columns = self.store.columns("paper_positions")
            if columns and "currency" not in columns:
                return Page("paper_positions", as_of=self.now.isoformat(),
                            reason="El ledger no publica la moneda de las posiciones para este alcance.")
        page = self.positions()
        page.as_of = self.now.isoformat()
        if page.state != "AVAILABLE":
            return page
        scope = ", ".join(f"{k}={self.filters[k]}" for k in
                          ("currency", "family", "market", "strategy", "settlement", "q")
                          if self.filters.get(k)) or "todas las monedas y variantes"
        if page.total == 0:
            page.empty_message = "0 posiciones PAPER abiertas en el corte de paper_positions · libro spot · " + scope
            return page
        balances = {r["currency"]: r for r in self.balances().rows}
        for row in page.rows:
            mark = decimal_amount(row.get("mark"))
            qty = decimal_amount(row.get("remaining_quantity"))
            factor = decimal_amount(row["features"].get("contract_cash_multiplier", "1"))
            if (row.get("unrealized_pnl") is None or mark is None or mark <= 0
                    or qty is None or qty <= 0 or factor is None or factor <= 0):
                row["exposure_reason"] = "Falta conciliar el remanente, el multiplicador o una marca vigente del lote."
                continue
            amount = mark * qty * factor
            if row.get("family") in {"BONOS", "LETRAS", "OBLIGACIONES", "ON"}:
                from rc6_fixed_income_portfolio_bridge import valuation_at
                try:
                    valuation = valuation_at(self.store.connection, row["paper_id"], self.now, mark)
                except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error):
                    row["exposure_reason"] = "El registro nominal de renta fija no acredita una valuación compatible."
                    continue
                if valuation is not None:
                    amount = valuation.exposure
            row["exposure"] = str(amount)
            row["cash_multiplier"] = str(factor)
            balance = balances.get(row.get("currency"), {})
            equity = decimal_amount(balance.get("equity"))
            same_clock = utc_clock(balance.get("measured_at"))
            if (equity is not None and equity > 0 and balance.get("freshness") == "FRESH"
                    and balance.get("valuation_state") == "CURRENT"
                    and same_clock and same_clock == utc_clock(row.get("mark_recorded_at"))
                    and same_clock == utc_clock(balance.get("qualification_as_of"))):
                row["equity_share"] = str(100 * amount / equity)
                row["equity_as_of"] = balance["measured_at"]
            else:
                row["equity_share_reason"] = "Falta un patrimonio positivo y vigente en la misma moneda y valuación."
        return page

    def risk(self, *, offset=None):
        s = self.store
        day = self.now.astimezone(TZ).date().isoformat()
        page = s.page("paper_daily_risk", where="day=?", params=(day,), order="currency",
                      offset=self.offset if offset is None else offset) if "day" in s.columns("paper_daily_risk") else Page("paper_daily_risk")
        for row in page.rows:
            row.update(as_of=row.get("evaluated_at"), freshness=freshness(row.get("evaluated_at"), self.now),
                       source="DailyRisk · paper_daily_risk")
            pnl = decimal_amount(row.get("daily_pnl"))
            if pnl is not None:
                row["daily_loss"] = str(max(Decimal(0), -pnl))
            else:
                row["daily_loss_reason"] = "La valuación diaria de esta moneda no publicó un PnL medido."
            # Keep the producer's state, but do not turn an incomplete row into
            # certified risk or treat missing data as an inactive stop.
            base = decimal_amount(row.get("baseline_equity"))
            last = decimal_amount(row.get("last_equity"))
            budget = decimal_amount(row.get("loss_budget"))
            limit = decimal_amount(row.get("limit_pct"))
            missing = []
            if base is None or base <= 0:
                missing.append("patrimonio base")
            if last is None:
                missing.append("patrimonio evaluado")
            if pnl is None:
                missing.append("PnL diario")
            if budget is None or budget < 0:
                missing.append("presupuesto de pérdida")
            if limit is None or not 0 < limit <= 100:
                missing.append("límite hard")
            if age(row.get("evaluated_at"), self.now) is None:
                missing.append("reloj de evaluación")
            row["risk_basis"] = ("NO_VERIFICADO · faltan o son inválidos: " + ", ".join(missing)
                                 if missing else "Campos base presentes · no certifica la fórmula ni el riesgo global")
            row["risk_basis_complete"] = not missing
            if row.get("latched_at") or row.get("state") == "LATCHED":
                row["latch_state"] = "Corte diario activado según el registro"
            elif row.get("state") == "READY" and not missing:
                row["latch_state"] = "Corte diario sin activar según el registro"
            else:
                row["latch_state"] = "Activación no acreditada por este registro"
        return page

    def worker_status(self, table, label, budget=30):
        row = self.store.one(table)
        stamp = row.get("heartbeat_at")
        grade = freshness(stamp, self.now, budget)
        clock_reason = ("Sin reloj de latido" if not stamp else "Reloj de latido inválido o posterior al corte")
        if table == "paper_exit_reader_state" and row.get("state") == "WAITING_MARKET" and age(stamp, self.now) is not None:
            from co_market_sessions_hf6 import byma_paper_spot_phase
            if byma_paper_spot_phase(self.now) != "OPEN":
                clock_reason = ("Último estado de espera por calendario; no se renueva el latido fuera de rueda. "
                                "Este registro no acredita que el proceso siga vivo.")
                return {**row, "worker": label, "source": table, "as_of": stamp,
                        "age_seconds": age(stamp, self.now), "heartbeat_budget_seconds": budget,
                        "observed_state": row["state"], "freshness": grade,
                        "state": "WAITING_MARKET", "reason": clock_reason,
                        "freshness_reason": clock_reason, "as_of_reason": clock_reason,
                        "age_seconds_reason": clock_reason, "state_reason": clock_reason}
        return {**row, "worker": label, "source": table, "as_of": stamp,
                "age_seconds": age(stamp, self.now), "heartbeat_budget_seconds": budget,
                "observed_state": row.get("state", UNKNOWN), "freshness": grade,
                "state": row.get("state", UNKNOWN) if grade == "FRESH" else grade,
                "freshness_reason": "Vigencia sin acreditar: " + clock_reason,
                "as_of_reason": clock_reason,
                "age_seconds_reason": "Edad no calculable: " + clock_reason,
                "state_reason": "Estado sin acreditar: " + clock_reason if grade == UNKNOWN else "Latido sin estado publicado"}

    def daily_risk_observation(self):
        risk = self.risk(offset=0)
        day = self.now.astimezone(TZ).date().isoformat()
        evaluations = []
        summaries = []
        for row in risk.rows:
            clock = row.get("evaluated_at")
            elapsed = age(clock, self.now)
            recorded_state = row.get("state") or UNKNOWN
            reason = "La evaluación de esta moneda tiene un reloj ausente, inválido o posterior a la consulta."
            evaluations.append({"currency": row.get("currency"), "state": recorded_state,
                                "as_of": utc_clock(clock) if elapsed is not None else None,
                                "age_seconds": elapsed, "freshness": row["freshness"], "reason": reason,
                                "state_reason": "La evaluación de esta moneda no acredita un estado de riesgo.",
                                "as_of_reason": reason, "age_seconds_reason": reason})
            status = {"STALE": " corte vencido", UNKNOWN: " reloj sin acreditar"}.get(
                row["freshness"], recorded_state if recorded_state != UNKNOWN else " estado sin acreditar")
            if not row.get("risk_basis_complete"):
                status += " · cálculo sin acreditar"
            summaries.append(f"{row.get('currency') or 'Moneda sin acreditar'}:{status}")
        clocks = [line["as_of"] for line in evaluations if line["as_of"]]
        latest = max(clocks, default=None)
        grades = {line["freshness"] for line in evaluations}
        grade = next(iter(grades)) if len(grades) == 1 else "PARTIAL" if clocks else UNKNOWN
        reason = ("Hay evaluaciones para la fecha ART, pero ninguna tiene un reloj verificable." if evaluations else
                  "Sin evaluaciones de riesgo diario para la fecha ART." if risk.state == "AVAILABLE" else
                  "No se pudo leer paper_daily_risk para la fecha ART.")
        return {"worker": "Riesgo diario", "source": risk.source, "risk_day": day,
                "state": " · ".join(summaries) or UNKNOWN, "as_of": latest,
                "age_seconds": age(latest, self.now), "freshness": grade, "reason": reason,
                "as_of_reason": reason, "age_seconds_reason": reason, "evaluations": evaluations}

    @cached_property
    def scalping_worker(self):
        # A heartbeat follows each bounded batch, including its evaluation time.
        interval = max(60, min(3600, self.integer(os.getenv("PAPER_INTRADAY_SCAN_SECONDS"), 180)))
        row = self.worker_status("intraday_scalping_worker_state", "Scalping", interval + 120)
        receipt = json_object(row.get("detail"))
        reason = receipt.get("reason")
        if reason:
            from .paper_reason_labels import SCALPING_REASONS
            row["code"] = SCALPING_REASONS.get(reason, reason)
        row.update(last_attempt_at=receipt.get("attempted_at"), reason_code=reason,
                   priority=receipt.get("priority_reason"))
        for key in ("prioritized_count", "with_window_count", "native_window_count", "fresh_count", "evaluated_count",
                    "variant_results"):
            row[key] = receipt.get(key)
        if row.get("fresh_count") is None and isinstance(receipt.get("observed"), list):
            row["fresh_count"] = len(receipt["observed"])
        if isinstance(receipt.get("evaluated"), list):
            row["evaluated_count"] = len(receipt["evaluated"])
        return row

    def workers(self, critical=True):
        s = self.store
        rows = []
        datasets = (("paper_supervisor_state", "Supervisor de salidas"), ("paper_exit_reader_state", "Lector de salidas"),
                    ("intraday_scalping_worker_state", "Scalping"),
                    ("paper_caucion_cash_sweep_state", "Cauciones · cash sweep"))
        for table, label in datasets:
            rows.append(self.scalping_worker if table == "intraday_scalping_worker_state"
                        else self.worker_status(table, label))
        runtime = self.runtime
        no_heartbeat = "observer_state sin un latido verificable para este corte."
        rows.append({"worker": "Runtime PAPER factual", "source": "observer_state", "as_of": runtime.get("heartbeat_at"),
                     "age_seconds": runtime.get("heartbeat_age"), "freshness": runtime["heartbeat_freshness"],
                     "heartbeat_budget_seconds": runtime.get("heartbeat_budget_seconds"),
                     "state": runtime.get("process_state", UNKNOWN) if runtime["heartbeat_freshness"] == "FRESH" else runtime["heartbeat_freshness"],
                     "observed_state": runtime.get("process_state"), "reason": no_heartbeat,
                     "as_of_reason": no_heartbeat, "age_seconds_reason": no_heartbeat,
                     "real_orders_sent": runtime.get("real_orders_sent"),
                     "real_orders_sent_reason": "observer_state no acredita el contador de órdenes reales.",
                     "detail": runtime.get("detail")})
        rows.append(self.daily_risk_observation())
        rows.append(self.paper_selection_worker())
        if not critical:
            scalp = next(r for r in rows if r.get("worker") == "Scalping")
            if {"attempted_at", "completed_at", "evaluated_count", "detail"} <= s.columns("intraday_scalping_iol_cycles"):
                last = s.query("SELECT attempted_at,completed_at,detail FROM intraday_scalping_iol_cycles "
                               "ORDER BY attempted_at DESC LIMIT 1")
                success = s.query("SELECT MAX(completed_at) AS at FROM intraday_scalping_iol_cycles WHERE evaluated_count>0")
                if last:
                    scalp["persisted_attempt"] = last[0]["attempted_at"]
                    scalp["last_attempt_at"] = last[0]["attempted_at"]
                    scalp["persisted_results"] = json_object(last[0]["detail"]).get("variant_results")
                scalp["last_success_at"] = success[0]["at"] if success else None
            scalp["last_success_at_reason"] = "Sin evaluación exitosa acreditada en los ciclos IOL conservados."
            scalp["last_attempt_at_reason"] = "El heartbeat anterior al recibo de ciclos no publica reloj de intento."
            rows.append(self.worker_status("paper_notification_worker", "Notificaciones"))
        return Page("canonical worker states", rows, len(rows), "AVAILABLE")

    def market_freshness_cohort(self):
        """Observe at most ten identities from a bounded local sample.

        Open positions have priority. Absence from the last500 records means
        unknown, never a fresh quote or an instruction to call a provider.
        """
        s = self.store
        identity = ('symbol', 'asset_class', 'market', 'currency', 'settlement')
        if not set(identity) | {'id'} <= s.columns('market_snapshots'):
            return Page('market_snapshots', reason='COHORT_IDENTITY_SCHEMA_UNVERIFIED')
        errors, deadline = len(s.errors), time.monotonic() + .25
        try:
            if s.connection is not None:
                s.connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 200)
            samples = s.query('SELECT '+s.select('market_snapshots')+''' FROM market_snapshots
                WHERE id>COALESCE((SELECT MAX(id) FROM market_snapshots),0)-500
                ORDER BY id DESC LIMIT 500''')
            positions = (s.query('SELECT '+s.select('paper_positions')+
                         " FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN' ORDER BY opened_at DESC LIMIT 10")
                         if set(identity) | {'status','opened_at','source'} <= s.columns('paper_positions') else [])
        finally:
            if s.connection is not None:
                s.connection.set_progress_handler(None, 0)
        if len(s.errors) != errors or time.monotonic() > deadline:
            return Page('market_snapshots', reason='COHORT_READ_BUDGET_OR_SCHEMA')
        latest = {}
        for row in samples:
            # Old snapshots remain available in exact identity/history views.
            # They must not supply a current IOL or A3 source observation.
            if self.native_source_scope and row.get("metadata_source") not in {"IOL_REST", VISOR_SOURCE}:
                continue
            latest.setdefault(tuple(row.get(k) for k in identity), row)
        keys = list(dict.fromkeys(tuple(row.get(k) for k in identity) for row in positions))
        focus = self.filters.get('q')
        if focus:
            keys += [key for key in latest if key[0] == focus and key not in keys]
        keys += [key for key in latest if key not in keys]
        rows = []
        for key in keys[:10]:
            quote = latest.get(key, {})
            received_at = quote.get('received_at') or quote.get('observed_at')
            trade = s.trade_clock_details(key, quote)
            row = dict(zip(identity, key))
            row.update(family=row.pop('asset_class'), source=quote.get('metadata_source') or quote.get('source'),
                       as_of=quote.get('observed_at'),
                       book_at=quote.get('book_at'),
                       received_at=received_at,
                       book_freshness=freshness(quote.get('book_at'), self.now, 120),
                       trade_freshness=freshness(trade['trade_at'], self.now, 120),
                       receipt_freshness=freshness(received_at, self.now, 120),
                       entry_authority='NONE · diagnostics only')
            row.update(trade)
            if quote.get('opening_block_reason') == 'IOL_EXIT_OBSERVATION_ONLY':
                row['book_clock_basis'] = 'Hora nativa de las puntas de IOL, lectura para EXIT'
            if quote.get('metadata_source') == VISOR_SOURCE:
                row.update(source=VISOR_SOURCE, book_clock_basis='Recepción local del libro completo sincronizado')
            rows.append(row)
        return Page('Latest500 local records /10 identities; OPEN priority', rows,
                    len(rows) if rows else None, 'OBSERVED_SAMPLE' if rows else UNKNOWN,
                    reason='' if rows else 'Falta una muestra local para estas identidades.')

    @property
    def source_archive(self):
        return self.native_source_scope and self.filters.get("source_archive") == "1"

    def sources(self):
        # api_health is an observed record, not a live ping on every render.
        # Match freshness to the writer's cadence; never re-label an old
        # successful check as a currently healthy connection.
        public_seconds = max(900, min(86400, self.integer(os.getenv("PUBLIC_SOURCE_CHECK_SECONDS"), 21600)))
        structured_seconds = max(900, min(86400, self.integer(os.getenv("PUBLIC_STRUCTURED_CAPTURE_SECONDS"), 900)))
        budgets = {
            "BYMA_OPEN_DATA": public_seconds + 3600,
            "BYMA_WEB": public_seconds + 3600,
            "BYMA_CALENDAR": public_seconds + 3600,
            "BYMA_INSTRUMENTS_API": public_seconds + 3600,
            "BYMA_STRUCTURED_CAPTURE": structured_seconds + 600,
            "PPI_PRODUCTION_CATALOG": 36 * 3600,
            "ROFEX_MARKETDATA": 36 * 3600,
            "PPI_PRODUCTION_HISTORY": 48 * 3600,
            "PPI_BACKGROUND_INGEST": 48 * 3600,
        }
        # The observer writes these service checks in the same readiness pass
        # every PAPER_READINESS_CHECK_SECONDS while MARKET_CLOSED. Keep this
        # bounded service-check clock distinct from quote/provider freshness.
        readiness_interval = self.integer(os.getenv("PAPER_READINESS_CHECK_SECONDS", "300"), 0)
        readiness_budget = readiness_interval + 15 if 60 <= readiness_interval <= 600 else 180
        paper_readiness_components = ("PAPER_ECONOMIC_GATE_REPORT", "PAPER_FOCUS_COVERAGE",
                                      "PAPER_SIGNAL_ROTATION", "PAPER_SIGNAL_SAMPLING",
                                      "PAPER_SPOT_PIT_READINESS")
        for component in paper_readiness_components:
            budgets[component] = readiness_budget
        cols = self.store.columns("api_health")
        iol_profile = self.market_provider == "IOL_REST"
        native_scope = self.native_source_scope
        components = ("IOL_REST_MARKETDATA", "IOL_REST_AUTH") if native_scope else ("PPI_PRODUCTION_MARKETDATA", "PPI_PRODUCTION_AUTH")
        order = (f"CASE component WHEN '{components[0]}' THEN 0 "
                 f"WHEN '{components[1]}' THEN 1 ELSE 2 END,component") if "component" in cols else ""
        # Exclude retired-provider receipt rows before counting/paging the live
        # integrations. A separate read-only archive preserves the raw source,
        # component, observed state, detail and timestamps without granting
        # them current health, quality or operational authority.
        where = ""
        if native_scope:
            attribution = " OR ".join(f"upper(COALESCE(\"{key}\",'')) LIKE 'PPI%'"
                                      for key in ("source", "component") if key in cols)
            retired = " OR ".join(f"""upper(COALESCE("{key}",'')) IN ('IOL_SHADOW','DYNAMIC_SHADOW','SHADOW','PAPER_ECONOMIC_GATE_SHADOW')"""
                                    for key in ("source", "component") if key in cols)
            if retired:
                attribution = f"({attribution}) OR ({retired})" if attribution else retired
            if attribution:
                where = f"({attribution})" if self.source_archive else f"NOT ({attribution})"
            elif self.source_archive:
                return Page("api_health", offset=self.offset, reason="SOURCE_ATTRIBUTION_UNAVAILABLE")
        if self.source_archive:
            page = self.store.page("api_health", where=where, order=order, offset=self.offset, limit=10)
        else:
            # Reserve the first row for the independent IOL reference cache.
            page = self.store.page("api_health", where=where, order=order, offset=max(0, self.offset - 1),
                                   limit=9 if self.offset == 0 else 10)
        page.offset = self.offset
        for row in page.rows:
            component = str(row.get("component") or "")
            observed = row.get("state") or UNKNOWN
            ppi_attribution = any(str(row.get(key, "")).upper().startswith("PPI") for key in ("source", "component"))
            primary = component in components if iol_profile else ppi_attribution and self.market_provider == "PPI"
            checked = row.get("checked_at")
            budget = budgets.get(component, 180)
            state_age = age(checked, self.now)
            no_check = "api_health carece de un reloj de chequeo verificable para esta fuente."
            row.update(role="PRIMARY" if primary else "COMPLEMENT / OBSERVE_ONLY",
                       as_of=checked, provider_clock=None, receipt_clock=checked,
                       scope=component, lkg=row.get("last_success_at"),
                       observed_state=observed, checked_age_seconds=state_age,
                       as_of_reason=no_check, check_freshness_reason=no_check,
                       receipt_clock_reason=no_check, checked_age_seconds_reason=no_check)
            if component in paper_readiness_components:
                row["grain"] = "SERVICE_CHECK"
            row.update(check_freshness=freshness(checked, self.now, budget),
                       data_freshness=UNKNOWN, data_quality="NO_VERIFICADO",
                       decision_effect="IDENTITY_OR_MARKET_INPUT" if primary else "OBSERVE_ONLY")
            if component == "PAPER_ECONOMIC_GATE_SHADOW":
                row.update(role="HISTORICAL_CONTEXT", state="HISTORICAL_CHECK_ONLY",
                           freshness=UNKNOWN, check_freshness=UNKNOWN,
                           decision_effect="HISTORICAL_PROVENANCE",
                           data_quality="HISTORICAL_CHECK_ONLY", cadence="NO_OPERATIONAL_ACCESS",
                           reason="Recibo de una comprobación histórica; no acredita salud económica actual.")
                continue
            if native_scope and ppi_attribution:
                row.update(role="HISTORICAL_CONTEXT", state="OPERATIONAL_ACCESS_DISABLED",
                           freshness=UNKNOWN, check_freshness=UNKNOWN, decision_effect="HISTORICAL_PROVENANCE",
                           data_quality="HISTORICAL_CHECK_ONLY", cadence="NO_OPERATIONAL_ACCESS",
                           check_freshness_reason="Recibo archivado; no acredita un chequeo operativo actual.",
                           reason="Se conserva la procedencia original del recibo, sin acceso operativo.")
                continue
            if native_scope and not iol_profile and component in components:
                row.update(state=UNKNOWN, freshness=UNKNOWN, decision_effect="OBSERVE_ONLY_CONFIGURATION_UNVERIFIED",
                           reason="No existe configuración verificada de la fuente operativa actual.")
                continue
            if iol_profile and component == "IOL_REST_MARKETDATA":
                row.update(self.iol_scanner_sample)
                row.update(grain="IOL_MARKETDATA", reason=row.get("detail"),
                           decision_effect="Entrada PAPER sujeta al negocio y al libro frescos de cada instrumento.")
            elif component == "PPI_PRODUCTION_MARKETDATA" and not iol_profile:
                row.update(provider_clock=self.runtime.get("last_market_data_at"),
                           data_freshness=self.runtime["market_freshness"],
                           data_quality="CURRENT_SAMPLES_ONLY")
            if component == "GEMINI_DECISION":
                row.update(decision_effect="OBSERVE_ONLY_CONFIGURATION_UNVERIFIED",data_quality="HISTORICAL_CHECK_ONLY")
            if component == "PPI_PRODUCTION_AUTH":
                # A successful login is event-driven. The current observer
                # heartbeat and session state, not an old login row, attest it.
                runtime = self.runtime
                current = runtime["heartbeat_freshness"] == "FRESH"
                row.update(cadence="OBSERVER_SESSION", freshness=runtime["heartbeat_freshness"],
                           state=("VERDE" if runtime.get("ppi_auth") == "OK" else
                                  "ROJO" if runtime.get("ppi_auth") == "ERROR" else UNKNOWN) if current else UNKNOWN)
            elif iol_profile and component == "IOL_REST_AUTH":
                auth = self.iol_authentication
                row.update(grain="SERVICE_CHECK", decision_effect="Vigencia de la sesión del Gateway.",
                           cadence="GATEWAY_SESSION_OBSERVATION", freshness=freshness(checked, self.now, budget),
                           state=auth["state"], reason=auth["reason"])
            elif component == "GEMINI_DECISION":
                # The AI check is event-driven; an old GREEN is historical.
                current = freshness(checked, self.now, 180) == "FRESH"
                why = ("La comprobación de Gemini ocurre por evento. El último recibo es histórico."
                       if checked else "No se registró una comprobación de Gemini por evento para este perfil.")
                row.update(cadence="EVENT_DRIVEN", freshness="FRESH" if current else UNKNOWN,
                           state=observed if current else UNKNOWN, state_reason=why, freshness_reason=why)
                if not current:
                    row.update(reason=why, decision_effect="Configuración actual sin recibo. La comprobación histórica no autoriza entradas.")
            else:
                quality = freshness(checked, self.now, budget)
                row.update(cadence=("SUBSCRIPTION_REQUIRED" if component == "BYMA_INSTRUMENTS_API"
                                    else f"CHECK_WITHIN_{budget}s"),
                           freshness=quality,
                           state_reason=("La última comprobación registrada venció para esta fuente."
                                         if quality == "STALE" else no_check if quality == UNKNOWN else
                                         "La comprobación vigente carece de un estado de integración."),
                           state=(observed if component == "BYMA_INSTRUMENTS_API" and observed == "GRIS"
                                  else observed if quality == "FRESH" else UNKNOWN))
        if self.source_archive:
            return page
        if self.offset == 0:
            from er_dashboard_truth_projection_rc6 import iol_truth
            iol = iol_truth()
            quotes, families = iol["quotes"], iol["families"]
            quote_states = quotes.get("states") or {}
            sections = families.get("sections") or {}
            quote_clock, family_clock = quotes.get("as_of"), families.get("publication_at")
            quote_grade = freshness(quote_clock, self.now, 180)
            family_grade = freshness(family_clock, self.now, 180)
            # The two caches have different due scopes during a verified late
            # T+1 tick. Never extend TTLs or turn an out-of-window LKG into LIVE.
            phase = iol_reference_phase(self.now) if iol_profile else "UNSCOPED_REFERENCE"
            late = phase in {"LATE_T1", "LIMITED_T1"}
            current = quote_grade == "FRESH" and family_grade == "FRESH"
            if phase == "NOT_DUE":
                check_grade = "PARKED_NOT_DUE"
            elif phase == "CALENDAR_UNVERIFIED":
                check_grade = UNKNOWN
            elif late:
                check_grade = quote_grade
            else:
                check_grade = (UNKNOWN if UNKNOWN in {quote_grade, family_grade} else
                               "FRESH" if current else "STALE")
            live = quote_states.get("LIVE", 0)
            missing_sections = [key for key, section in sections.items()
                                if section.get("state") == "SOURCE_UNAVAILABLE"]
            unavailable = len(missing_sections)
            if phase == "NOT_DUE":
                state = "PARKED_NOT_DUE"
            elif not quotes.get("total") and not sections:
                state = "SOURCE_UNAVAILABLE"
            elif check_grade != "FRESH":
                state = check_grade
            elif late:
                # Receipt current for the quote reader only. Aggregate section
                # or provider-wide live status is not established in this scope.
                state = "REFERENCE_ONLY" if quotes.get("total") else "SOURCE_UNAVAILABLE"
            else:
                section_live = sum(v["state"] == "LIVE" for v in sections.values())
                if live + section_live == 0:
                    state = ("REFERENCE_ONLY" if quote_states.get("REFERENCE_ONLY") or any(v["state"] == "REFERENCE_ONLY" for v in sections.values())
                             else "CACHE_ONLY" if any(v["state"] in {"CACHE_FRESH", "CACHE_STALE"} for v in sections.values())
                             or any(quote_states.get(k) for k in ("CACHE_FRESH", "CACHE_STALE")) else "SOURCE_UNAVAILABLE")
                elif live < quotes.get("total", 0) or section_live < len(sections):
                    state = "PARTIAL_LIVE"
                else:
                    state = "LIVE"
            sync = self.store.page("source_sync", where="source LIKE ?", params=("IOL%",),
                                   order="last_attempt_at DESC", limit=1)
            observed = sync.rows[0] if sync.rows else {}
            breakdown = ", ".join(f"{key}={value}" for key, value in sorted(quote_states.items()))
            # Preserve the short diagnostic (including source_sync) for existing
            # readers. Large lists already have a complete, structured rendering.
            diagnostic = (f"Fase del colector: {phase} · Cotizaciones: {quote_grade} · "
                          f"Familias: {family_grade}" + (" (no corresponde renovar en esta fase)" if late or phase == "NOT_DUE" else "") +
                          f" · Familias {families.get('state') or UNKNOWN} · "
                          f"reloj {family_clock or 'sin fecha publicada'} · "
                          f"source_sync IOL: {observed.get('status') or 'SIN_FILAS'}")
            if unavailable:
                # Keep the inline detail below the viewer's 4,096-character expansion threshold.
                prefix = diagnostic + " · Secciones no disponibles: "
                names_size = sum(map(len, missing_sections)) + 2 * (unavailable - 1)
                if len(prefix) + names_size <= 4096:
                    diagnostic = prefix + ", ".join(missing_sections)
                else:
                    diagnostic += " · Ver la lista completa en Referencia por sección."
            elif not sections:
                diagnostic += " · Sin secciones publicadas."
            page.rows.insert(0, {"component": "IOL · caché de referencia" if native_scope else "IOL · caché complementario",
                                 "role": "REFERENCE / OBSERVE_ONLY" if native_scope else "COMPLEMENT / OBSERVE_ONLY",
                                 "state": state, "observed_state": quotes.get("state") or UNKNOWN,
                                 "freshness": check_grade, "check_freshness": check_grade,
                                 "quote_publication_freshness": quote_grade,
                                 "family_publication_freshness": family_grade,
                                 "family_publication_at": family_clock, "reference_phase": phase,
                                 "data_freshness": freshness(quotes.get("provider_at"), self.now, 120),
                                 "data_freshness_reason": "El caché de cotizaciones carece de un reloj nativo IOL conciliado.",
                                 "data_quality": f"{quotes.get('total', 0)} cotizaciones al publicarse ({breakdown}). {unavailable}/{len(sections)} secciones no disponibles.",
                                 "as_of": quote_clock, "receipt_clock": quote_clock,
                                 "checked_age_seconds": age(quote_clock, self.now),
                                 "cadence": "Timer de referencias cada minuto en su ventana. La publicación se considera vigente durante 180 s.",
                                 "publication_interval": quotes.get("publication_interval_seconds"),
                                 "publication_interval_reason": "Se necesitan dos publicaciones fechadas del mismo transporte.",
                                 "reference_sections": sections, "grain": "REFERENCE_CACHE",
                                 "lkg": families.get("last_known_good_at"), "scope": "IOL quotes + families (por sección)",
                                 "source": iol["source"], "decision_effect": "OBSERVE_ONLY",
                                 "reason": ("El Gateway IOL acredita la fuente operativa por separado." if iol_profile else
                                            "Configuración de la fuente operativa sin acreditar; caché de referencia." if native_scope else None),
                                 "detail": diagnostic})
        if page.total == 0 or page.total is None:
            if self.offset == 0:
                page.rows += [{"component": label, "role": role, "state": UNKNOWN, "scope": label,
                               "source": "api_health", "freshness": UNKNOWN} for label, role in (
                    (("IOL REST" if native_scope else "PPI"), "PRIMARY" if iol_profile or not native_scope else "OBSERVE_ONLY"), ("BYMA public", "OBSERVE_ONLY"), ("A3 / ROFEX", "OBSERVE_ONLY"))]
            page.total = None
            page.state = UNKNOWN
        else:
            page.total += 1
            page.source += " + IOL cache (source_sync diagnostic only)"
        return page

    def history(self):
        from .history import HistoryReadError, TABLE, catalog, source

        try:
            with source(self) as store:
                if store is not None:
                    page = catalog(store, self.offset, self.filters.get("history_cursor"))
                else:
                    page = self.store.page("production_history", offset=self.offset)
                    if page.reason == "DATASET_NOT_PUBLISHED":
                        page.reason = "HISTORY_SOURCE_UNAVAILABLE · Faltan history_canonical_v2 y el registro de descargas."
        except HistoryReadError as exc:
            return Page(TABLE, offset=self.offset, reason=str(exc))
        for row in page.rows:
            last_ingest=row.get("downloaded_at") or row.get("observed_at")
            series_day=row.get('date_to')
            state=UNKNOWN; expected=None
            try:
                import ak_byma_calendar as cal
                from co_market_sessions_hf6 import session_for
                session=session_for(row.get('market'),row.get('instrument_type') or row.get('family'))
                local=self.now.astimezone(TZ)
                if row.get('market')=='BYMA' and session and local.year in cal.ANIOS_AUDITADOS:
                    day=local.date()
                    if local.time().replace(tzinfo=None)<session.regular_close: day-=timedelta(days=1)
                    for _ in range(14):
                        if day.year not in cal.ANIOS_AUDITADOS: break
                        if cal.es_dia_habil_operativo(day): expected=day.isoformat();break
                        day-=timedelta(days=1)
                    if expected and series_day:
                        datetime.strptime(str(series_day),'%Y-%m-%d')
                        state='LAST_SESSION_PRESENT' if series_day==expected else 'STALE' if series_day<expected else 'FUTURE_SESSION'
            except (ValueError,TypeError):
                state=UNKNOWN
            row.update(family=row.get("family") or row.get("instrument_type"),
                       as_of=last_ingest, last_ingest_at=last_ingest,
                       price_basis_reason="La fuente histórica carece de una base de precio publicada para la serie.",
                       adjustment_basis_reason="La fuente histórica carece de una base de ajuste publicada para la serie.",
                       ingest_freshness=freshness(last_ingest,self.now,86400),
                       series_last_session=series_day, expected_last_session=expected,
                       expected_last_session_reason="Falta un calendario acreditado para el mercado y la familia de esta serie.",
                       series_last_session_reason="La fuente conserva la serie sin fecha de última sesión.",
                       last_ingest_at_reason="El registro histórico carece de una fecha de ingesta verificable.",
                       ingest_freshness_reason="La vigencia de la ingesta exige un reloj de publicación válido.",
                       freshness_reason="La cobertura de la serie exige su última sesión y un calendario acreditado.",
                       freshness=state,
                       readiness_authority="NONE · histórico no gobierna readiness")
        return page

    def local_history_summary(self):
        history_path = Path(os.getenv("HIST_DB_PATH", "data/market_history.db"))
        if not history_path.is_file() or history_path.resolve() == self.store.path.resolve():
            return {"state": UNKNOWN, "reason": "LOCAL_EOD_NOT_PUBLISHED"}
        with Store(history_path, now=self.now) as h:
            if not h.columns("history_local_daily_v1"):
                return {"state": UNKNOWN, "reason": "LOCAL_EOD_NOT_PUBLISHED"}
            rows=h.query("SELECT session,known_at,identity_json,body_json FROM history_local_daily_v1 ORDER BY session DESC,known_at DESC LIMIT 10")
            cursors=h.query("SELECT state,as_of,cursor FROM local_eod_cursor_v1 LIMIT 2")
        self.store.query_count+=h.query_count
        return {"state": "SAMPLED" if rows else UNKNOWN,"rows":rows,"cursors":cursors,
                "scope":"Últimas 10 versiones locales; canasta observada, sin cobertura global"}

    def analytics_period(self, *, default_latest=False):
        today = self.now.astimezone(TZ).date()
        start_text = self.filters.get("desde")
        end_text = self.filters.get("hasta")
        if start_text or end_text:
            start_text, end_text = start_text or end_text, end_text or start_text
            try:
                start, end = date.fromisoformat(start_text), date.fromisoformat(end_text)
            except ValueError:
                return None, "Ingresá fechas válidas para el período ART."
            if start.isoformat() != start_text or end.isoformat() != end_text or not start <= end <= today:
                return None, "Elegí un período ART con fecha inicial anterior o igual a la final, hasta hoy."
            return (start, end), ""
        if not default_latest:
            return None, ""
        columns = self.store.columns("paper_positions")
        if {"source", "status", "closed_at"} <= columns and self.position_filters_supported(columns):
            condition, params = self.position_scope(columns, closed=True)
            rows = self.store.query(f"""SELECT MAX(utc_clock(closed_at)) AS latest FROM paper_positions
                WHERE {condition} AND utc_clock(closed_at)<=?""", (*params, utc_clock(self.now)))
            if rows and rows[0]["latest"]:
                today = datetime.fromisoformat(rows[0]["latest"]).astimezone(TZ).date()
        return (today, today), ""

    def performance(self, today=False, *, session=None, period=None, by_currency=False):
        s = self.store
        required = {"status", "currency", "asset_class", "strategy_version", "net_pnl", "gross_pnl", "entry_cost", "exit_cost"}
        columns = s.columns("paper_positions")
        if "source" not in columns:
            return Page("paper_positions", reason="PAPER_POSITION_SOURCE_UNVERIFIED")
        if not required <= columns:
            return Page("paper_positions", reason="PERFORMANCE_CURRENCY_ATTRIBUTION_UNAVAILABLE")
        condition, params = "source='PRODUCTION_PAPER' AND status='CLOSED'", ()
        if period:
            if "closed_at" not in columns:
                return Page("paper_positions", reason="PERFORMANCE_CLOSE_CLOCK_UNAVAILABLE")
            if not self.position_filters_supported(columns):
                return Page("paper_positions", reason=PERIOD_SCOPE_ERROR)
            condition, params = self.position_scope(columns, closed=True, period=period)
        elif today:
            if "closed_at" not in columns:
                return Page("paper_positions", reason="PERFORMANCE_CLOSE_CLOCK_UNAVAILABLE")
            day, params = self.daily_where("closed_at", session)
            condition += " AND " + day + " AND julianday(closed_at)<=julianday(?)"
            params = (*params, self.now.isoformat())
        first_open = ("CASE WHEN COUNT(utc_clock(opened_at)) = COUNT(*) THEN MIN(utc_clock(opened_at)) END"
                      if "opened_at" in columns else "NULL")
        last_close = ("CASE WHEN COUNT(utc_clock(closed_at)) = COUNT(*) THEN MAX(utc_clock(closed_at)) END"
                      if "closed_at" in columns else "NULL")
        errors = len(s.errors)
        scope = "currency" if by_currency else "currency,asset_class,strategy_version"
        labels = "currency" if by_currency else "currency,asset_class family,strategy_version strategy"
        order = f"as_of DESC,{scope}" if period else scope
        pagination = "" if by_currency else " LIMIT 10 OFFSET ?"
        rows = s.query(f"""SELECT {labels},COUNT(*) sample_size,
            decimal_sum(net_pnl) net_pnl,decimal_sum(gross_pnl) gross_pnl,
            decimal_sum(decimal_add(entry_cost,exit_cost)) costs,
            SUM(CASE WHEN decimal_sign(net_pnl)>0 THEN 1 ELSE 0 END) wins,
            SUM(CASE WHEN decimal_sign(net_pnl)<0 THEN 1 ELSE 0 END) losses,
            SUM(CASE WHEN decimal_sign(net_pnl) IS NULL THEN 1 ELSE 0 END) invalid_amounts,
            decimal_sum(CASE WHEN decimal_sign(net_pnl)>0 THEN net_pnl ELSE '0' END) positive_sum,
            decimal_sum(CASE WHEN decimal_sign(net_pnl)<0 THEN net_pnl ELSE '0' END) negative_sum,
            {first_open} first_opened_at,{last_close} as_of
            FROM paper_positions WHERE {condition}
            GROUP BY {scope} ORDER BY {order}{pagination}""", params if by_currency else (*params, self.offset))
        totals = (s.query(f"SELECT COUNT(*) n FROM (SELECT 1 FROM paper_positions WHERE {condition} GROUP BY {scope})", params)
                  if not by_currency else [{"n": len(rows)}])
        if len(s.errors) != errors:
            return Page("paper_positions · CLOSED ledger aggregates", reason="PERFORMANCE_READ_ERROR")
        for row in rows:
            n = row["sample_size"]
            currency_accredited = not period or row["currency"] in CASH_CURRENCIES
            net = decimal_amount(row["net_pnl"])
            positive, negative = decimal_amount(row["positive_sum"]), decimal_amount(row["negative_sum"])
            valid = row["invalid_amounts"] == 0
            row.update(win_rate=100 * row["wins"] / n if n and valid else None,
                       expectancy=str(net / n) if n and net is not None else None,
                       profit_factor=str(positive / -negative) if valid and positive is not None and negative else "NO_DEFINIDO",
                       avg_win=str(positive / row["wins"]) if row["wins"] and positive is not None and valid else None,
                       avg_loss=str(negative / row["losses"]) if row["losses"] and negative is not None and valid else None,
                       drawdown=UNKNOWN, drawdown_reason="La serie de valuaciones de la cartera se consulta en Rendimiento real.",
                       holding_time_reason="Este agregado de resultados carece de una duración calculada por cierre.",
                       edge="NO_VERIFICADO · requiere OOS y muestra suficiente",
                       source="paper_positions · agregados de ledger por moneda/estrategia/familia",
                       scope="Por moneda" if by_currency else "Por moneda, estrategia y familia",
                       reason=f"{n} cierres PAPER del período seleccionado. Sin posiciones abiertas.")
            if row["first_opened_at"] is None:
                row["first_opened_at_reason"] = "El grupo incluye operaciones sin un reloj de apertura válido."
            if row["as_of"] is None:
                row["as_of_reason"] = "El grupo incluye operaciones sin un reloj de cierre válido."
            if valid and not row["wins"]:
                row["avg_win_reason"] = f"No aplica. Esta cohorte tiene 0 ganadoras en {n} cierres."
            if valid and not row["losses"]:
                row["avg_loss_reason"] = f"No aplica. Esta cohorte tiene 0 perdedoras en {n} cierres."
            if row["profit_factor"] == "NO_DEFINIDO":
                if not valid:
                    row["profit_factor_reason"] = "No se calcula: hay cierres sin PnL neto válido."
                elif n and not row["losses"] and positive is not None and negative == 0:
                    row["profit_factor_reason"] = f"No definido: 0 cierres con pérdida en {n}; el denominador es cero."
                else:
                    row["profit_factor_reason"] = "Falta conciliar la suma de ganancias y pérdidas de los cierres."
            if not currency_accredited:
                for key in ("net_pnl", "gross_pnl", "costs", "expectancy", "profit_factor", "avg_win", "avg_loss"):
                    row[key] = None
                    row[key + "_reason"] = "El ledger no acredita una moneda contractual para estos importes."
        if today or (period and not by_currency):
            from .daily import journal_details
            journal_details(s, rows, condition, params)
            if period:
                for row in rows:
                    if row["currency"] not in CASH_CURRENCIES:
                        row.update(drawdown=None, drawdown_reason="Falta acreditar la moneda contractual de los cierres.")
        return Page("paper_positions · CLOSED ledger aggregates", rows, totals[0]["n"] if totals else None, "AVAILABLE", self.offset)

    def caucion_performance(self, period):
        """Settle separately from paper_positions using the native PAPER receipt."""
        from bt_caucion_paper import paper_caucion_economic_projection
        source = "paper_cauciones"
        family = self.filters.get("family")
        if family and family.upper() != "CAUCIONES":
            return None
        if any(self.filters.get(key) for key in ("strategy", "market", "settlement")):
            return Page(source, reason="El ledger de cauciones requiere un alcance sin filtros de estrategia, mercado o liquidación.")
        s = self.store
        required = set(TABLE_FIELDS[source].split())
        if not required <= s.columns(source):
            return Page(source, reason="Falta el contrato completo del ledger de cauciones PAPER.")
        condition, args = self.period_where("settled_at", period)
        where = ["source='PRODUCTION_PAPER'", "status='MATURED'", condition]
        params = list(args)
        if self.filters.get("currency"):
            where.append("currency=? COLLATE NOCASE")
            params.append(self.filters["currency"])
        if self.filters.get("q"):
            where.append("instrument_id LIKE ?")
            params.append("%" + self.filters["q"] + "%")
        errors = len(s.errors)
        records = s.query(f"""SELECT {s.select(source)} FROM paper_cauciones
            WHERE {" AND ".join(where)} ORDER BY utc_clock(settled_at) DESC,paper_id LIMIT 1001""", params)
        if len(s.errors) != errors or s.connection is None:
            return Page(source, reason="Falló la lectura de las cauciones liquidadas.")
        if len(records) > 1000:
            return Page(source, reason="Elegí un período con hasta 1.000 cauciones liquidadas para conciliar todos sus recibos.")
        groups = {}
        scopes = {
            "BOOKED_PAPER_CONTRACT": "Costo del contrato PAPER",
            "HISTORICAL_BOOKED_BEFORE_RESTATEMENT": "Costo PAPER anterior a la conciliación",
            "PUBLIC_MODEL_PAPER_ONLY_ACCOUNT_UNVERIFIED": "Modelo público PAPER, tarifa de cuenta pendiente",
        }
        try:
            for row in paper_caucion_economic_projection(s.connection, records, as_of=self.now):
                currency = row["currency"]
                gross, costs = map(decimal_amount, (row["gross_interest"], row["total_fees"]))
                fee_scope = scopes.get(row["fee_evidence_scope"])
                if currency not in CASH_CURRENCIES or gross is None or costs is None or fee_scope is None:
                    raise ValueError("CAUCION_ECONOMICS_UNVERIFIED")
                group = groups.setdefault(currency, {"currency": currency, "sample_size": 0, "net_pnl": Decimal(0),
                                                     "costs": Decimal(0), "as_of": row["settled_at"], "cost_scopes": set()})
                group["sample_size"] += 1
                group["net_pnl"] += gross - costs
                group["costs"] += costs
                group["cost_scopes"].add(fee_scope)
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            return Page(source, reason="Los recibos PAPER no acreditan conjuntamente los importes y costos de las cauciones.")
        rows = [{**row, "cost_scopes": " · ".join(sorted(row["cost_scopes"]))} for row in groups.values()]
        return Page(source, rows, len(groups), "AVAILABLE")

    def close_win_rate_today(self):
        """Factual, filter-matched win rate over every PAPER close in today's ART session."""
        s = self.store
        cols = s.columns("paper_positions")
        if not {"source", "status", "closed_at", "net_pnl"} <= cols:
            return {"state": "SCHEMA_UNAVAILABLE", "sample": None, "wins": None, "win_rate": None}
        day, params = self.daily_where("closed_at")
        where = ["source='PRODUCTION_PAPER'", "status='CLOSED'", day]
        values = list(params)
        for key, column in (("family", "asset_class"), ("currency", "currency"),
                            ("market", "market"), ("strategy", "strategy_version"),
                            ("settlement", "settlement")):
            if self.filters.get(key) and column in cols:
                where.append(f"{column}=? COLLATE NOCASE")
                values.append(self.filters[key])
        if self.filters.get("q") and "symbol" in cols:
            where.append("symbol LIKE ?")
            values.append("%" + self.filters["q"] + "%")
        errors = len(s.errors)
        rows = s.query("SELECT COUNT(*) sample, "
            "SUM(CASE WHEN decimal_sign(net_pnl)>0 THEN 1 ELSE 0 END) wins, "
            "SUM(CASE WHEN decimal_sign(net_pnl) IS NULL THEN 1 ELSE 0 END) invalid "
            "FROM paper_positions WHERE " + " AND ".join(where), values)
        if len(s.errors) != errors or not rows:
            return {"state": "READ_ERROR", "sample": None, "wins": None, "win_rate": None}
        sample = int(rows[0]["sample"])
        wins = int(rows[0]["wins"] or 0)
        if rows[0]["invalid"]:
            return {"state": "INVALID_NET_PNL", "sample": sample, "wins": wins, "win_rate": None}
        return {"state": "AVAILABLE" if sample else "EMPTY", "sample": sample,
                "wins": wins, "win_rate": 100 * wins / sample if sample else None}

    def bounded_file(self, name, *, root=None):
        path = (root or self.store.path.parent) / name
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return {}, "EVIDENCE_NOT_REGULAR"
                data = stream.read(FILE_LIMIT + 1)
            if len(data) > FILE_LIMIT:
                return {}, "EVIDENCE_SIZE_LIMIT"
        except FileNotFoundError:
            return {}, "EVIDENCE_NOT_PUBLISHED"
        except OSError:
            return {}, "EVIDENCE_READ_FAILED"
        try:
            payload = json.loads(data)
        except (ValueError, TypeError):
            return {}, "EVIDENCE_INVALID"
        return (payload, "AVAILABLE") if isinstance(payload, dict) else ({}, "EVIDENCE_INVALID")

"""Reloj de salidas PAPER sin red ni IA; intención persistente separada del fill."""
import json
import hashlib
import os
import re
import sqlite3
import stat
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from bs_instrument_contracts import aware_datetime, decimal_value, family_name, utc_microseconds
from rc6_performance.controller_timing import ControllerTiming

EXIT_SUPERVISOR_HEALTHY_RUNTIME_STATES = frozenset({"RUNNING"})
EXIT_SCOPE_FIELDS = ("paper_id", "symbol", "asset_class", "market", "currency", "settlement")
IOL_EXIT_PROOF = re.compile(r"\biol_exit_proof=([a-f0-9]{64}):([a-f0-9]{64}):([0-9]+)(?:;|$)")


def iol_exit_proof_required():
    return (os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST"
            and os.getenv("POROTA_RUNTIME_SCHEMA_READY") == "1")


def exit_scope_digest(rows):
    keys = sorted(tuple(row[field] for field in EXIT_SCOPE_FIELDS) for row in rows)
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def iol_exit_socket_digest(store):
    from rc6_iol_market_gateway import iol_gateway_socket_path

    try:
        entry = iol_gateway_socket_path(store.path).lstat()
    except OSError:
        return None
    if not stat.S_ISSOCK(entry.st_mode):
        return None
    return hashlib.sha256(str((entry.st_dev, entry.st_ino, entry.st_ctime_ns)).encode()).hexdigest()


def _iol_reader_proof_error(connection, store, detail, at):
    proof = IOL_EXIT_PROOF.search(detail)
    if not proof:
        return "EXIT_READER_COVERAGE_UNVERIFIED"
    portfolio, socket, expires = proof.groups()
    if utc_microseconds(at) > int(expires):
        return "EXIT_READER_COVERAGE_EXPIRED"
    if socket != iol_exit_socket_digest(store):
        return "EXIT_READER_GATEWAY_CHANGED"
    active = connection.execute("""SELECT paper_id,symbol,asset_class,market,currency,settlement
        FROM paper_positions WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN')""").fetchall()
    return "EXIT_READER_PORTFOLIO_CHANGED" if portfolio != exit_scope_digest(active) else ""


def init_schema(store):
    with store.connect() as c:
        c.executescript("""
        -- Match the exact exit predicates, including unknown states that
        -- must be supervised fail-closed. Avoid reading the closed ledger
        -- (including wide feature receipts) every five-second clock round.
        CREATE INDEX IF NOT EXISTS idx_exit_position_scope
          ON paper_positions(opened_at,paper_id)
          WHERE status NOT IN ('CLOSED','CANCELLED_ADMIN');
        CREATE INDEX IF NOT EXISTS idx_exit_admin_cancel_scope
          ON paper_positions(paper_id) WHERE status='CANCELLED_ADMIN';
        CREATE TABLE IF NOT EXISTS paper_exit_intents(
          paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
          state TEXT NOT NULL, cause TEXT, due_at TEXT, blocked_reason TEXT NOT NULL,
          supervised_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS paper_spot_carry(
          paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
          evaluated_at TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('CARRY','EXIT')),
          resume_at TEXT, deadline_at TEXT, reference_net TEXT, receipt_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_exit_triggers(
          paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
          cause TEXT NOT NULL, evaluated_at TEXT NOT NULL, book_at TEXT NOT NULL,
          received_at TEXT NOT NULL, threshold_price TEXT NOT NULL,
          bid TEXT NOT NULL, bid_size TEXT NOT NULL, market_source TEXT);
        CREATE TABLE IF NOT EXISTS paper_exit_assessments(
          paper_id TEXT NOT NULL REFERENCES paper_positions(paper_id),
          phase TEXT NOT NULL CHECK(phase IN ('ORIGINAL','LATEST')),
          evaluated_at TEXT NOT NULL, clock_us INTEGER NOT NULL,
          evidence_json TEXT NOT NULL, PRIMARY KEY(paper_id,phase));
        CREATE TABLE IF NOT EXISTS paper_future_exit_intents(
          lifecycle_id TEXT PRIMARY KEY REFERENCES paper_future_positions(lifecycle_id),
          state TEXT NOT NULL, cause TEXT, due_at TEXT, blocked_reason TEXT NOT NULL,
          supervised_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS paper_supervisor_state(
          id INTEGER PRIMARY KEY CHECK(id=1), heartbeat_at TEXT NOT NULL,
          state TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_exit_reader_state(
          id INTEGER PRIMARY KEY CHECK(id=1), heartbeat_at TEXT NOT NULL,
          state TEXT NOT NULL, detail TEXT NOT NULL);
        """)


def admission_error(store, at, max_silence_seconds=20, *, evidence=None, connection=None):
    """Explicit event instants must never advance to the current wall clock."""
    return admission_at_snapshot(store, lambda: at, max_silence_seconds,
                                 evidence=evidence, connection=connection)[1]


def admission_at_snapshot(store, clock_fn, max_silence_seconds=20, *, evidence=None, connection=None):
    """Pin both EXIT rows before sampling the broker's single admission clock.

    SQLite BEGIN is deferred until the first read. A live READY can commit while
    the broker opens its connection. A locked BUY reuses its own transaction.
    """
    with closing(store.connect()) if connection is None else nullcontext(connection) as c:
        if connection is None:
            c.execute("BEGIN")
        elif not c.in_transaction:
            raise ValueError("EXIT_ADMISSION_TRANSACTION_REQUIRED")
        health = c.execute("SELECT * FROM paper_supervisor_state WHERE id=1").fetchone()
        reader = c.execute("SELECT * FROM paper_exit_reader_state WHERE id=1").fetchone()
        at = clock_fn()
        if evidence is not None:
            evidence.update(evaluated_at=at.isoformat() if isinstance(at, datetime) else at,
                            max_silence_seconds=max_silence_seconds,
                            supervisor_state=health["state"] if health else None,
                            supervisor_heartbeat_at=health["heartbeat_at"] if health else None,
                            reader_state=reader["state"] if reader else None,
                            reader_heartbeat_at=reader["heartbeat_at"] if reader else None,
                            reader_detail=reader["detail"] if reader else "Sin fila del lector de salidas.")
        for role, row, ready in (("SUPERVISOR", health, "RUNNING"), ("READER", reader, "READY")):
            if not row or row["state"] != ready:
                return at, f"EXIT_{role}_UNAVAILABLE"
            try:
                age_us = utc_microseconds(at) - utc_microseconds(row["heartbeat_at"])
                if evidence is not None:
                    evidence[role.lower() + "_age_us"] = age_us
                if age_us < 0:
                    return at, f"EXIT_{role}_FUTURE"
                if not age_us <= max_silence_seconds * 1_000_000:
                    return at, f"EXIT_{role}_STALE"
            except (ValueError, TypeError):
                return at, f"EXIT_{role}_INVALID_CLOCK"
        if iol_exit_proof_required():
            if why := _iol_reader_proof_error(c, store, reader["detail"], at):
                return at, why
        if c.execute("""SELECT 1 FROM paper_positions p LEFT JOIN paper_exit_intents x USING(paper_id)
          WHERE p.status='OPEN' AND (x.state IS NULL OR x.state<>'OPEN') LIMIT 1""").fetchone():
            return at, "OPEN_POSITION_NEEDS_SUPERVISION_OR_EXIT"
        if c.execute("""SELECT 1 FROM paper_future_positions p
          LEFT JOIN paper_future_exit_intents x USING(lifecycle_id)
          WHERE p.status='ACTIVE' AND (x.state IS NULL OR x.state<>'OPEN') LIMIT 1""").fetchone():
            return at, "OPEN_FUTURE_NEEDS_SUPERVISION_OR_EXIT"
    return at, ""


@dataclass(frozen=True)
class Verdict:
    paper_id: str
    state: str
    cause: str | None
    reason: str


def _issuer_maturity_only(position):
    """Select the quote-free path only. The terminal writer still verifies payment under lock."""
    if position.get("asset_class") != "LETRAS" or position.get("source") != "PRODUCTION_PAPER":
        return False
    from rc6_fixed_income_event_ledger import NATIVE_MATURITY_MODE
    from rc6_fixed_income_paper_strategy import STRATEGY_IDS

    try:
        features = json.loads(position["features_json"])
        plan = features["fixed_income_exit_plan"]
        policy = features.get("exit_policy", {})
        return (isinstance(plan, dict) and isinstance(policy, dict)
                and "paper_model" not in features and "paper_model" not in plan
                and plan["mode"] == NATIVE_MATURITY_MODE
                and plan["strategy_id"] == STRATEGY_IDS["LETRAS"]
                and features.get("strategy", plan["strategy_id"]) == plan["strategy_id"]
                and policy.get("mode", plan["mode"]) == plan["mode"]
                and policy.get("market_sale", False) is False
                and plan["verified"] is True and plan.get("revoked", False) is False
                and plan["max_hold_minutes"] is None and plan["nominal_rebase_required"] is True)
    except (KeyError, TypeError, ValueError):
        return False


class PositionExitSupervisor:
    def __init__(self, broker, *, clock_fn, session_policy=None, max_hold_minutes=180,
                 close_fn=None, telemetry=None, market_sale_witness=None):
        self.broker, self.store = broker, broker.store
        self.clock_fn, self.session_policy = clock_fn, session_policy
        if max_hold_minutes <= 0:
            raise ValueError("Permanencia máxima debe ser positiva")
        self.max_hold_minutes = max_hold_minutes
        self.close_fn = close_fn or broker._close
        self.telemetry = telemetry
        self.market_sale_witness = market_sale_witness or getattr(broker, "market_sale_witness", None)

    def _probe(self, paper_id, stage, at, cause):
        if self.telemetry is not None:
            try:
                self.telemetry.record(paper_id, stage, at, cause)
            except Exception:
                # Diagnostics cannot veto an exit or become a simulated fill.
                import logging
                logging.getLogger(__name__).warning("EXIT_TELEMETRY_DROPPED:stage=%s", stage)

    def heartbeat(self, at, state="RUNNING", detail=""):
        with closing(self.store.connect()) as c, c:
            c.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,?,?)", (at,state,detail))

    def _persist(self, p, verdict, at, attempted=False, trigger=None, assessment=None, quote=None):
        with closing(self.store.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            actual = c.execute("SELECT status FROM paper_positions WHERE paper_id=?", (p["paper_id"],)).fetchone()
            if not actual:
                return Verdict(p["paper_id"], "WATCH_POSITION_MISSING", verdict.cause,
                               "La posición desapareció antes de conciliar el fill")
            if actual[0] == "CLOSED":
                closed_intent = c.execute("SELECT cause FROM paper_exit_intents WHERE paper_id=?",
                                          (p["paper_id"],)).fetchone()
                return Verdict(p["paper_id"], "CLOSED", closed_intent[0] if closed_intent else verdict.cause,
                               "Fill ya registrado")
            if actual[0] != "OPEN":
                verdict = Verdict(p["paper_id"],"WATCH_INVALID_LEDGER",verdict.cause,
                                  "Estado de posición no reconocido; requiere conciliación")
            previous = c.execute("SELECT * FROM paper_exit_intents WHERE paper_id=?", (p["paper_id"],)).fetchone()
            if previous:
                try:
                    evaluated_earlier = utc_microseconds(at) < utc_microseconds(previous["supervised_at"])
                except (ValueError, TypeError):
                    evaluated_earlier = False
                if evaluated_earlier:
                    return Verdict(p["paper_id"], "WATCH_OUT_OF_ORDER_EVALUATION", previous["cause"],
                                   "La ronda de salida es anterior a la ya asentada")
                if previous["cause"] and verdict.state == "OPEN":
                    return Verdict(p["paper_id"], previous["state"], previous["cause"], previous["blocked_reason"])
            due = previous["due_at"] if previous else None
            cause = (previous["cause"] if previous else None) or verdict.cause
            c.execute("""INSERT INTO paper_exit_intents VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(paper_id) DO UPDATE SET state=excluded.state,cause=excluded.cause,
              due_at=excluded.due_at,blocked_reason=excluded.blocked_reason,
              supervised_at=excluded.supervised_at,attempts=excluded.attempts""",
              (p["paper_id"],verdict.state,cause,due or (at if cause else None),verdict.reason,at,
               (previous["attempts"] if previous else 0) + int(attempted)))
            new_intent = cause and not (previous and previous["cause"])
            first_trigger = trigger and verdict.cause == cause and new_intent
            # A legacy FI decision could have committed before its generic
            # exit-state write. Its later retry is not the original trigger.
            earlier_fi = new_intent and p.get("asset_class") in {"BONOS", "OBLIGACIONES"} and c.execute(
                "SELECT 1 FROM paper_fi_sale_witness_handoff WHERE paper_id=?", (p["paper_id"],)).fetchone()
            if first_trigger and not earlier_fi:
                c.execute("""INSERT OR IGNORE INTO paper_exit_triggers
                  (paper_id,cause,evaluated_at,book_at,received_at,threshold_price,bid,bid_size,market_source)
                  VALUES(?,?,?,?,?,?,?,?,?)""", (p["paper_id"], cause, at, *trigger))
            observed = False
            if (assessment is not None and p.get("asset_class") in {"ACCIONES", "CEDEARS", "ETFS"}
                    and (cause or assessment.get("book_at"))):
                from rc6_spot_exit_facts import capture_observation, factual_clock
                # Mandatory PAPER exit-clock receipt does not depend on SHADOW.
                try:
                    factual_clock(c, self, p, at, assessment, previous, cause, attempted, verdict)
                except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
                    assessment["exit_clock_error"] = type(exc).__name__
                observed = capture_observation(c,self.broker,p,quote,at,assessment,previous,cause)
            if assessment is not None and (cause or observed or assessment.get("max_hold_review")):
                if new_intent and p.get("asset_class") in {"BONOS", "LETRAS", "OBLIGACIONES"}:
                    first = c.execute("""SELECT detail FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW'
                        AND paper_id=? ORDER BY id LIMIT 1""", (p["paper_id"],)).fetchone()
                    if first:
                        try:
                            assessment["first_max_hold_review"] = json.loads(first[0])
                        except (ValueError, TypeError):
                            assessment["first_max_hold_review"] = None
                evidence = json.dumps({**assessment, "state": verdict.state, "detail": verdict.reason},
                                      ensure_ascii=False, separators=(",", ":"))
                clock_us = utc_microseconds(at)
                c.execute("""INSERT INTO paper_exit_assessments VALUES(?,'LATEST',?,?,?)
                    ON CONFLICT(paper_id,phase) DO UPDATE SET evaluated_at=excluded.evaluated_at,
                    clock_us=excluded.clock_us,evidence_json=excluded.evidence_json
                    WHERE excluded.clock_us>=paper_exit_assessments.clock_us""",
                    (p["paper_id"], at, clock_us, evidence))
                if new_intent and not earlier_fi:
                    c.execute("INSERT OR IGNORE INTO paper_exit_assessments VALUES(?,'ORIGINAL',?,?,?)",
                              (p["paper_id"], at, clock_us, evidence))
            if not previous or (previous["state"],previous["cause"]) != (verdict.state,cause):
                c.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                          (at,"PRODUCTION_PAPER","PAPER_EXIT_STATE",p["paper_id"],
                           f"{verdict.state}; {cause or 'NONE'}; {verdict.reason}"))
        if new_intent:
            self._probe(p["paper_id"], "INTENT_COMMITTED", self.clock_fn(), cause)
        return Verdict(p['paper_id'],verdict.state,cause,verdict.reason)

    def _supervise_fixed_income(self, p, at):
        """Only an already paid/reviewed LETRA may close without a SELL."""
        try:
            with closing(self.store.connect()) as db, db:
                root = db.execute("SELECT * FROM paper_positions WHERE paper_id=?",
                                  (p["paper_id"],)).fetchone()
                if root is None:
                    raise ValueError("FI_EXIT_POSITION_MISSING")
                features = json.loads(root["features_json"] or "{}")
                plan = features.get("fixed_income_exit_plan")
                if (family_name(root["asset_class"]) != "LETRAS" or not isinstance(plan, dict)
                        or plan.get("mode") != "FI_NATIVE_MATURITY_EVENT_LEDGER_V1"
                        or plan.get("strategy_id") != "FI_LETRA_PAPER_V1"
                        or plan.get("max_hold_minutes") is not None
                        or plan.get("nominal_rebase_required") is not True):
                    return self._persist(p, Verdict(p["paper_id"], "WATCH_FI_NATIVE_EXIT_UNVERIFIED",
                        None, "No existe plan terminal LETRAS persistido"), at)
                maturity = aware_datetime(plan["exit_at"])
                if maturity <= aware_datetime(root["opened_at"]):
                    raise ValueError("FI_EXIT_MATURITY_BEFORE_BUY")
                from rc6_fixed_income_event_ledger import _seed
                from rc6_fixed_income_portfolio_bridge import position_at
                seed = _seed(db, p["paper_id"])
                if decimal_value(plan["quantity_vn"], "FI VN", positive=True) != decimal_value(
                        seed.initial_nominal, "FI seed VN", positive=True):
                    raise ValueError("FI_EXIT_NATIVE_LOT_INVALID")
                view = position_at(db, p["paper_id"], at)
                review_row = db.execute("SELECT * FROM paper_fi_native_redemption_reviews WHERE paper_id=?",
                                        (p["paper_id"],)).fetchone()
                if aware_datetime(at) < maturity:
                    return self._persist(p, Verdict(p["paper_id"], "OPEN", None,
                        "FI_WAIT_REVIEWED_ISSUER_MATURITY"), at)
                if review_row is None:
                    return self._persist(p, Verdict(p["paper_id"], "OPEN", None,
                        "FI_MATURITY_OFFICIAL_EVENT_RECEIPT_PENDING"), at)
                review = json.loads(review_row["review_json"])
                if (view is None or view.residual_nominal != 0
                        or review.get("family") != "LETRAS"
                        or aware_datetime(review["maturity_at"]) != maturity
                        or review.get("issuer_sha256") != plan.get("issuer_source_sha256")
                        or review.get("issuer_source_reference") != plan.get("issuer_source_reference")
                        or review.get("receipt_sha256") != review_row["receipt_sha256"]
                        or aware_datetime(review_row["reviewed_at"]) > aware_datetime(at)):
                    raise ValueError("FI_EXIT_REDEMPTION_PLAN_REVIEW_MISMATCH")
                approved = review_row["receipt_sha256"]
            from rc6_fixed_income_native_exit import apply_reviewed_maturity
            apply_reviewed_maturity(self.store, paper_id=p["paper_id"],
                request_id="fi-maturity:" + p["paper_id"],
                approved_review_receipt_sha256=approved, applied_at=at)
            return Verdict(p["paper_id"], "CLOSED", "FI_NATIVE_MATURITY_REVIEWED",
                           "FI_PAPER_NO_SELL_TERMINAL_RECEIPT_VERIFIED")
        except (KeyError, ValueError, TypeError, OSError, sqlite3.Error) as exc:
            return self._persist(p, Verdict(p["paper_id"], "WATCH_FI_NATIVE_LEDGER_BLOCKED",
                                            None, type(exc).__name__), at)

    def supervise(self, p, q, at):
        try:
            family = family_name(p.get("asset_class"))
        except ValueError:
            family = None
        if family == "LETRAS":
            from rc6_fixed_income_paper_model import SCHEMA as MODEL
            try:
                plan = json.loads(p.get("features_json") or "{}").get("fixed_income_exit_plan", {})
            except (TypeError, ValueError):
                plan = {}
            if plan.get("paper_model") != MODEL:
                return self._supervise_fixed_income(p, at)
        with closing(self.store.connect()) as c, c:
            previous = c.execute("SELECT * FROM paper_exit_intents WHERE paper_id=?", (p["paper_id"],)).fetchone()
        cause = previous["cause"] if previous else None
        trigger = None
        assessment = {"eod_due": None, "hold_cause": None, "price_state": "BOOK_UNAVAILABLE",
                      "remaining_before": str(p["quantity"]) if p.get("quantity") is not None else None}
        def verdict(state, reason):
            if cause and not (previous and previous["cause"]):
                self._probe(p["paper_id"], "CONDITION", self.clock_fn(), cause)
            return self._persist(p, Verdict(p["paper_id"],state,cause,reason), at,
                                 trigger=trigger, assessment=assessment, quote=q)
        try:
            age = (utc_microseconds(at) - utc_microseconds(p["opened_at"])) / 60_000_000
            if age < 0:
                return verdict("WATCH_INVALID_CLOCK", "Apertura posterior al reloj")
            assessment["eod_due"] = False
            if self.session_policy and self.session_policy.exit_due(p, at):
                assessment["eod_due"] = True
                cause = cause or "EOD_PAPER"
            hold_limit = self.max_hold_minutes
            debt_review = False
            is_scalping = False
            try:
                features = json.loads(p.get("features_json") or "{}")
                is_scalping = features.get("execution_style") == "SCALPING_PAPER"
                if is_scalping:
                    hold_limit = min(hold_limit, int(features.get("scalping_max_hold_minutes") or
                                      os.getenv("PAPER_SCALPING_MAX_HOLD_MINUTES", "30")))
            except (ValueError, TypeError, AttributeError):
                hold_limit = self.max_hold_minutes
                features = {}
            if family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
                from rc6_fixed_income_paper_strategy import NATIVE_MARKET_EXIT_MODE
                plan = features.get("fixed_income_exit_plan")
                if isinstance(plan, dict) and plan.get("mode") == NATIVE_MARKET_EXIT_MODE:
                    reviewed_hold = (utc_microseconds(plan.get("exit_at")) -
                                     utc_microseconds(p["opened_at"])) / 60_000_000
                    if reviewed_hold <= 0:
                        return verdict("WATCH_INVALID_CLOCK", "Horizonte auditado anterior a la apertura")
                    hold_limit = min(hold_limit, reviewed_hold)
                    from rc6_fixed_income_paper_model import SCHEMA as FI_MODEL
                    if plan.get("paper_model") == FI_MODEL:
                        # The old 30-minute limit remains binding unless the
                        # native BUY froze a review and it qualifies below.
                        from rc6_fixed_income_paper_contract import HORIZON
                        evidence = features.get("fixed_income_runtime_evidence")
                        opened = aware_datetime(p["opened_at"])
                        baseline = opened + HORIZON
                        debt_review = isinstance(plan.get("intraday_review"), dict)
                        try:
                            baseline = min(baseline, aware_datetime(evidence["decision_at"]) + HORIZON)
                        except (KeyError, ValueError, TypeError):
                            debt_review = False
                        hold_limit = min(hold_limit, (baseline - opened).total_seconds() / 60)
            if family in {"ACCIONES", "CEDEARS", "ETFS"}:
                # A restart may tighten an exit clock but cannot silently
                # lengthen the policy frozen with the BUY. Legacy positions
                # without a valid receipt retain the live safety limits.
                frozen = features.get("exit_policy") if isinstance(features, dict) else None
                if isinstance(frozen, dict):
                    cap = frozen.get("max_hold_minutes")
                    if type(cap) is int and cap > 0:
                        hold_limit = min(hold_limit, cap)
                    session = self.session_policy
                    if (getattr(session, "close_at_eod", False) and session.supports(p)
                            and frozen.get("end_of_day") and frozen.get("eod_at")):
                        start, end = session.bounds(p["opened_at"], p)
                        try:
                            original = aware_datetime(frozen["eod_at"])
                        except (TypeError, ValueError):
                            original = None
                        if original and start < original < end:
                            deadline = min(original, end - timedelta(minutes=session.exit_minutes))
                            assessment["effective_eod_at"] = deadline.isoformat()
                            if aware_datetime(at) >= deadline:
                                assessment["eod_due"] = True
                                cause = cause or "EOD_PAPER"
                assessment["effective_hold_minutes"] = hold_limit
            carry_active = False
            if (assessment["eod_due"] and family in {"ACCIONES", "CEDEARS"} and not is_scalping
                    and not (previous and previous["cause"])
                    and os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION"):
                try:
                    from rc6_spot_carry import supervise_carry
                    receipt = supervise_carry(self, p, q, at, hold_limit)
                    assessment["spot_carry"] = receipt
                    if receipt["decision"] == "CARRY":
                        carry_active = receipt["active"]
                        cause = None if carry_active else "OVERNIGHT_CARRY_EXIT"
                except Exception as exc:
                    assessment["carry_error"] = type(exc).__name__
            # Overnight wall time is not a second MAX_HOLD trigger.
            if (age >= hold_limit and not carry_active and cause != "OVERNIGHT_CARRY_EXIT"):
                assessment["hold_cause"] = "SCALPING_MAX_HOLD_PAPER" if is_scalping else "MAX_HOLD_PAPER"
                cause = cause or assessment["hold_cause"]
        except (ValueError, TypeError):
            return verdict("WATCH_INVALID_CLOCK", "Fecha de apertura inválida")
        prefix = "EXIT_PENDING_" if cause else "WATCH_"
        if self.session_policy:
            error = self.session_policy.execution_error(p, at)
            if error:
                return verdict(prefix + "MARKET_CLOSED", error)
        if q is None:
            return verdict(prefix + "NO_QUOTE", "Sin libro del instrumento")
        try:
            identity = q.monetary_identity()
        except (ValueError, TypeError):
            return verdict(prefix + "IDENTITY_MISMATCH", "Moneda o mercado sin confirmar")
        try:
            if ((q.symbol,q.asset_class,q.settlement,*identity) !=
                    tuple(p[k] for k in ("symbol","asset_class","settlement","currency","market"))):
                return verdict(prefix + "IDENTITY_MISMATCH", "Libro incompatible con el fill original")
            error = q.time_error(at, max_age_seconds=self.broker.quote_max_age_seconds)
            if error:
                return verdict(prefix + "STALE_QUOTE", error)
            if utc_microseconds(q.book_at) < utc_microseconds(p["opened_at"]):
                return verdict(prefix + "STALE_QUOTE", "Libro anterior a la apertura")
            bid = decimal_value(q.bid, "bid", positive=True)
            ask = decimal_value(q.ask, "ask", positive=True)
            size = decimal_value(q.bid_size, "bid_size", nonnegative=True)
            if ask < bid:
                return verdict(prefix + "INVALID_BOOK", "Libro cruzado")
        except (ValueError, TypeError):
            return verdict(prefix + "NO_LIQUIDITY", "Puntas inválidas o sin precio")
        if family in {"BONOS", "LETRAS", "OBLIGACIONES"} and q.metadata_source == "IOL_REST":
            from rc6_fixed_income_iol_evidence import iol_reviewed_position_book

            try:
                iol_reviewed_position_book(self.store, p, q, at)
            except (KeyError, OSError, ValueError, TypeError) as exc:
                reason = str(exc) if str(exc).startswith("FI_") else "FI_IOL_HELD_BOOK_UNVERIFIED"
                return verdict(prefix + "FI_NATIVE_EVIDENCE", reason)
        # El stop puede dispararse con profundidad cero: decide salir y
        # conserva la intención; la ejecución todavía exige profundidad.
        # Registrar el cruce observado aun si la causa vinculante es temporal
        # o si la posición conserva una intención de una ronda anterior.
        price_cause, threshold = None, None
        try:
            stop, target = Decimal(p["stop_price"]), Decimal(p["target_price"])
            if bid <= stop:
                price_cause, threshold = "STOP_PAPER", str(stop)
            elif bid >= target:
                price_cause, threshold = "TAKE_PROFIT_PAPER", str(target)
            assessment["price_state"] = price_cause or "WITHIN_THRESHOLDS"
        except (KeyError, ArithmeticError, TypeError, ValueError):
            assessment["price_state"] = "THRESHOLDS_UNVERIFIED"
            if not cause:
                return verdict("WATCH_INVALID_LEDGER", "Umbrales de salida inválidos")
        # Only fresh, matching books can review a soft clock frozen at BUY.
        # A prior exit intent, price trigger or session cutoff always wins.
        if (family in {"ACCIONES", "CEDEARS", "ETFS"} and cause and cause == assessment["hold_cause"]
                and not (previous and previous["cause"]) and not assessment["eod_due"]
                and isinstance(frozen, dict) and isinstance(frozen.get("max_hold_review"), dict)):
            if price_cause:
                cause = None  # latch the actual price trigger below
            elif assessment["price_state"] == "WITHIN_THRESHOLDS":
                review = assessment["max_hold_review"] = {}
                try:
                    from rc6_spot_carry import review_max_hold
                    review_max_hold(self, p, q, at, hold_limit, review)
                    if review["decision"] == "HOLD":
                        cause = None
                except Exception as exc:
                    review.update(decision="EXIT", reason=str(exc) if isinstance(exc, ValueError)
                                  else type(exc).__name__)
        if (debt_review and cause == "MAX_HOLD_PAPER" and not assessment["eod_due"]
                and not (previous and previous["cause"])):
            if price_cause:
                cause = None
            elif assessment["price_state"] == "WITHIN_THRESHOLDS":
                review = assessment["max_hold_review"] = {}
                try:
                    from rc6_fixed_income_horizon import review as review_debt
                    review_debt(self, p, q, at, review)
                    if review["decision"] == "HOLD":
                        cause = None
                except Exception as exc:
                    review.update(decision="EXIT", reason=str(exc) if isinstance(exc, ValueError)
                                  else type(exc).__name__)
        # Native IOL PAPER must latch the executable TP trigger without a
        # synchronous SHADOW calculation or event write. The existing ledger
        # and exit assessment keep the original lot/cost and trigger evidence;
        # do not claim an offline shadow result was already evaluated.
        if not cause and price_cause == "TAKE_PROFIT_PAPER":
            if q.metadata_source == "IOL_REST" or os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST":
                assessment["take_profit_shadow"] = {
                    "state": "NO_VERIFICADO", "reason": "TAKE_PROFIT_SHADOW_NOT_RUN_INLINE",
                    "entry_authority": False}
            else:
                try:
                    import rc6_cost_settlement_takeprofit_shadow as shadow_costs
                    features = json.loads(p.get("features_json") or "{}")
                    factor = Decimal(str(features.get("contract_cash_multiplier", "1")))
                    diagnostic = shadow_costs.net_take_profit(
                        p["entry_price"], bid, p["quantity"], factor,
                        p["entry_cost"], "0")
                    self.store.event("TAKE_PROFIT_SHADOW",
                                     json.dumps({"paper_id": p["paper_id"],
                                                 "bid": str(bid),
                                                 "diagnostic": diagnostic},
                                                ensure_ascii=False)[:1000])
                except Exception as exc:
                    # Legacy/offline diagnostics have no veto either. A
                    # second optional SQLite write here can fail again and
                    # prevent the actual TP intent; use its existing receipt.
                    assessment["take_profit_shadow"] = {
                        "state": "NO_VERIFICADO", "reason": "TAKE_PROFIT_SHADOW_OBSERVATION_FAILED",
                        "error": type(exc).__name__, "entry_authority": False}
        if cause or price_cause or assessment.get("max_hold_review") or family in {"ACCIONES", "CEDEARS", "ETFS"}:
            # IOL's depth normalizer marks its own Quote IOL_REST. A metadata
            # catalog or a TEST_FIXTURE tag does not identify a market feed.
            source = "IOL_REST" if q.metadata_source == "IOL_REST" else None
            if source is None and isinstance(q.ppi_native_rest_book, dict) and q.ppi_native_rest_book.get("source") == "PPI":
                from rc6_fixed_income_sale_authority import native_book_fields
                try:
                    observed = native_book_fields(q.ppi_native_rest_book,
                        (q.symbol, q.asset_class, q.market, q.currency, q.settlement))
                    if (all(getattr(q, k) == observed[k] for k in ("bid", "ask", "bid_size", "ask_size"))
                            and utc_microseconds(observed["book_at"]) == utc_microseconds(q.book_at)
                            and utc_microseconds(observed["observed_at"]) <= utc_microseconds(q.observed_at)):
                        source = "PPI"
                except (ValueError, TypeError, KeyError, ArithmeticError):
                    pass
            assessment.update(book_at=q.book_at, received_at=q.observed_at, threshold_price=threshold,
                              bid=str(bid), bid_size=str(size), market_source=source)
            if not cause and price_cause:
                cause = price_cause
                trigger = (q.book_at, q.observed_at, threshold, str(bid), str(size), source)
        if not cause:
            return verdict("OPEN", "Dentro de parámetros")
        if size * self.broker.participation <= 0:
            return verdict("EXIT_PENDING_NO_LIQUIDITY", "Sin profundidad de salida")
        # BONOS/ON settle through the signed native FI path.
        if family in {"BONOS", "LETRAS", "OBLIGACIONES"}:
            iol_book = getattr(q, "iol_native_rest_book", None)
            iol_exit_book = isinstance(iol_book, dict) and iol_book.get("consumer") == "exit_reader"
            if q.ppi_native_rest_book is not None or iol_exit_book:
                from rc6_fixed_income_sale_authority import prepare_market_sale
                from rc6_fixed_income_sale_witness import read_witness, replan

                key = None
                # The native SELL decision may commit in this call even after
                # a time exit. Persist the intent before invoking its writer.
                committed = verdict("EXIT_DUE", "Salida decidida; venta nativa PAPER pendiente")
                if committed.state != "EXIT_DUE":
                    return committed
                cause, trigger = committed.cause, None
                try:
                    key = prepare_market_sale(self.store, p, q, cause, at)
                    witness = (self.market_sale_witness(key) if self.market_sale_witness
                               else read_witness(self.store, key))
                    if witness:
                        from rc6_fixed_income_paper_market_sale import apply_paper_market_sale
                        result = apply_paper_market_sale(self.store, self.broker,
                            paper_id=p["paper_id"], request_id=key.removeprefix("FI_SELL:"),
                            applied_at=self.clock_fn(), witness=witness)
                        if result["closed_paper"]:
                            return Verdict(p["paper_id"], "CLOSED", cause, result["reason"])
                        return verdict("EXIT_PARTIAL", "FI_NATIVE_MARKET_SALE_PARTIAL")
                    return verdict("EXIT_PENDING_FI_NATIVE_EVIDENCE", "FI_NATIVE_SIGNED_BOOK2_PENDING")
                except (OSError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
                    reason = str(exc)
                    if key and reason in {"FI_NATIVE_SALE_EXACT_PPI_BOOK_PIT_REQUIRED",
                                          "FI_NATIVE_SALE_EXACT_IOL_BOOK_PIT_REQUIRED",
                                          "FI_NATIVE_SALE_STEP_OR_SHARED_BOOK_DEPTH_EXCEEDED",
                                          "FI_NATIVE_SALE_INSUFFICIENT_EXECUTABLE_DEPTH",
                                          "FI_MARKET_SALE_BOOK2_TRUST_UNBOUND"}:
                        replan(self.store, key, reason)
                    return verdict("EXIT_PENDING_FI_NATIVE_EVIDENCE", reason[:180])
            return verdict("EXIT_PENDING_FI_NATIVE_EVIDENCE", "FI_NATIVE_EVIDENCE_REQUIRED")
        committed = verdict("EXIT_DUE", "Salida decidida; pendiente de fill")
        if committed.state != "EXIT_DUE":
            return committed
        cause = committed.cause
        reason = "El ejecutor no confirmó un cierre"
        try:
            self.close_fn(p, q, cause, as_of=at)
            # La devolución del callback no sustituye la evidencia del ledger.
            with closing(self.store.connect()) as c, c:
                actual = c.execute("SELECT status,closed_at FROM paper_positions WHERE paper_id=?", (p["paper_id"],)).fetchone()
            if actual and actual[0] == "CLOSED":
                self._probe(p["paper_id"], "FINAL_FILL", actual[1], cause)
                return Verdict(p["paper_id"],"CLOSED",cause,"Venta simulada registrada")
            with closing(self.store.connect()) as c, c:
                from cd_spot_ledger import partition
                row = c.execute('SELECT * FROM paper_positions WHERE paper_id=?',(p['paper_id'],)).fetchone()
                remaining = partition(c,row)[0] if row else None
            if remaining and Decimal(remaining['quantity']) < Decimal(p['quantity']):
                return Verdict(p['paper_id'],'EXIT_PARTIAL',cause,
                               'Fill parcial registrado; remanente '+remaining['quantity'])
        except Exception as exc:
            reason = "Error del ejecutor: " + type(exc).__name__
        return self._persist(p, Verdict(p["paper_id"],"EXIT_PENDING_EXECUTION",cause,reason),at,
                             attempted=True, assessment=assessment)

    def tick(self, quotes=None):
        at = aware_datetime(self.clock_fn()).isoformat()
        timing = ControllerTiming()
        # Keep only this round's allowlisted numeric timings. The runtime
        # samples them at bounded cadence, separately from exit receipts.
        self.last_cycle_timing = timing.stages
        settlement_error = ''
        with timing.stage("caucion_settlement"):
            try:
                self.broker.settle_cauciones(at)
            except Exception:
                # Caución no conciliada: no acreditar ni admitir entradas,
                # pero conservar la supervisión/venta de tenencias válidas.
                settlement_error = 'CAUCION_SETTLEMENT_BLOCKED; requiere conciliación. '
                self.heartbeat(at, state='DEGRADED', detail=settlement_error)
        with timing.stage("daily_risk"):
            if self.broker.daily_risk:
                try:
                    self.broker.daily_risk.evaluate(at, periodic=True)
                except Exception as exc:
                    # A failed account-wide risk projection must not blind valid
                    # held-lot supervision. Publish a durable block on new entries
                    # *before* examining any exits, even with a prior READY risk
                    # receipt. If the health write itself fails, propagate it to
                    # the controller as before. Every actual fill retains its own
                    # ledger, clock, book and transaction-level risk validation.
                    settlement_error += 'DAILY_RISK_EVALUATION_BLOCKED:' + type(exc).__name__ + '; '
                    self.heartbeat(at, state='DEGRADED', detail=settlement_error)
        verdicts = []
        with timing.stage("exit_scope"):
            positions, invalid = self.store.exit_positions()
        with timing.stage("spot_exits"):
            if invalid:
                settlement_error += f'SPOT_LEDGER_BLOCKED; {len(invalid)} abiertas requieren conciliación. '
            for p, error in invalid:
                verdicts.append(self._persist(p,Verdict(p['paper_id'],'WATCH_INVALID_LEDGER',None,error),at))
            for p in positions:
                key = tuple(p[k] for k in ("symbol","asset_class","settlement","currency","market"))
                try:
                    q = None
                    if not _issuer_maturity_only(p):
                        q = quotes.get(key) if quotes is not None else self.store.latest_quote(p)
                    # El lector puede publicar un libro mientras corre el ciclo.
                    # La decisión usa un reloj tomado después de leer ese libro.
                    evaluated_at = aware_datetime(self.clock_fn()).isoformat()
                    verdicts.append(self.supervise(p, q, evaluated_at))
                except Exception as exc:
                    verdicts.append(self._persist(p,Verdict(p["paper_id"],"WATCH_ERROR",None,
                                                            type(exc).__name__),at))
        with timing.stage("exit_heartbeat"):
            self.heartbeat(at,state='DEGRADED' if settlement_error else 'RUNNING',
                           detail=settlement_error+f"{len(verdicts)} posiciones supervisadas; sin red ni IA")
        return verdicts

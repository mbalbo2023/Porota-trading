"""HF6-v2 end-of-day caucion cash-sweep orchestration.

This module connects the pure sweep planner to the existing PAPER caucion
allocator. It has no market-data client and no real-order method. Offers,
schedule and obligations must already be verified/persisted by other workers.

Key policy: reserve is not a fixed percentage. It is the sum of verified cash
obligations due before the requested liquidity deadline. If completeness of
that obligation snapshot cannot be established, the sweep is fail-closed.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import closing, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, cash_currency, decimal_value
from bt_caucion_paper import CaucionOffer
from ca_caucion_allocator import CaucionPolicy
from df_caucion_end_of_day_sweep_hf6 import plan_sweep

CASH_SWEEP_ORDER_ROUTING_ALLOWED = False
ZERO = Decimal("0")
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
PAPER_SCHEDULE_SOURCE = "POROTA_PAPER_CAUCION_EOD_POLICY:v1"
CAUCION_NO_OFFER = "CAUCION_NO_EXECUTABLE_OFFER"
CASH_SWEEP_HEALTHY_RUNTIME_STATES = frozenset({
    "WAITING_WINDOW", "WAITING_CALENDAR", "HOLD", "PLACED_SIMULATED",
})


@dataclass(frozen=True)
class CashObligation:
    currency: str
    amount: Decimal
    due_at: str
    kind: str
    source: str

    def __post_init__(self):
        object.__setattr__(self, "currency", cash_currency(self.currency))
        object.__setattr__(self, "amount", decimal_value(self.amount, "obligación", nonnegative=True))
        aware_datetime(self.due_at, "vencimiento obligación")
        if not str(self.kind or "").strip() or not str(self.source or "").strip():
            raise ValueError("OBLIGATION_PROVENANCE_MISSING")


@dataclass(frozen=True)
class ObligationSnapshot:
    observed_at: str
    source: str
    complete: bool
    obligations: tuple[CashObligation, ...]

    def __post_init__(self):
        aware_datetime(self.observed_at, "snapshot obligaciones")
        if not str(self.source or "").strip():
            raise ValueError("OBLIGATION_SNAPSHOT_SOURCE_MISSING")
        object.__setattr__(self, "obligations", tuple(self.obligations or ()))


def required_reserve(snapshot: ObligationSnapshot, *, currency: str,
                     liquidity_deadline) -> Decimal:
    """Reserve verified obligations due no later than the liquidity deadline."""
    if not isinstance(snapshot, ObligationSnapshot) or not snapshot.complete:
        raise ValueError("OBLIGATION_SNAPSHOT_INCOMPLETE")
    ccy = cash_currency(currency)
    deadline = aware_datetime(liquidity_deadline, "deadline liquidez")
    if aware_datetime(snapshot.observed_at) > deadline:
        raise ValueError("OBLIGATION_SNAPSHOT_AFTER_DEADLINE")
    total = ZERO
    for item in snapshot.obligations:
        if item.currency == ccy and aware_datetime(item.due_at) <= deadline:
            total += item.amount
    return total


def exact_fee_offers(offers) -> list[CaucionOffer]:
    """Automatic sweep never extrapolates an unknown commission curve."""
    result=[]
    for offer in offers or ():
        if not isinstance(offer, CaucionOffer):
            continue
        if offer.quoted_total_fees is None or offer.fee_quote_principal is None:
            continue
        result.append(offer)
    return result


def fee_authorized_offers(offers) -> list[CaucionOffer]:
    """Exact broker budgets or the versioned ARS PAPER tariff are admissible."""
    from au_fee_schedule import CAUCION_PAPER_FEE_AUTHORITY
    from rc6_caucion_fee_model import PAPER_FEE_AUTHORITY_V2
    from rc6_caucion_repo_book import NATIVE_FILL_POLICY, NATIVE_FEE_AUTHORITY
    result = []
    for offer in offers or ():
        if not isinstance(offer, CaucionOffer):
            continue
        exact = (offer.quoted_total_fees is not None
                 and offer.fee_quote_principal is not None)
        paper = (offer.currency == "ARS"
                 and ((offer.paper_fill_policy == "CONSERVATIVE_NOTIONAL_CAP"
                       and offer.fee_authority == CAUCION_PAPER_FEE_AUTHORITY)
                      or (offer.paper_fill_policy == "LIVE_PPI_BID_PARTICIPATION_CAP"
                          and offer.fee_authority == PAPER_FEE_AUTHORITY_V2)
                      or (offer.paper_fill_policy == NATIVE_FILL_POLICY
                          and offer.fee_authority == NATIVE_FEE_AUTHORITY)))
        if exact or paper:
            result.append(offer)
    return result


def run_paper_sweep(broker, offers, *, obligation_snapshot: ObligationSnapshot,
                    currency, as_of, sweep_start_at, order_cutoff_at,
                    liquidity_deadline, schedule_source, request_id,
                    participation=Decimal("0.10"), max_quote_age_seconds=30, review_native_terms=False):
    """Plan and, only when fully verified, invoke the existing PAPER allocator.

    The allocator rechecks cash, risk, depth, fees and idempotency under its own
    SQLite transaction. This wrapper cannot route a real order.
    """
    if CASH_SWEEP_ORDER_ROUTING_ALLOWED:
        raise RuntimeError("CASH_SWEEP_ORDER_ROUTING_INVARIANT_BROKEN")
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("CASH_SWEEP_REQUEST_ID_MISSING")
    ccy = cash_currency(currency)
    at = aware_datetime(as_of)
    try:
        reserve = required_reserve(
            obligation_snapshot, currency=ccy, liquidity_deadline=liquidity_deadline)
    except ValueError as exc:
        return {"status":"HOLD","code":str(exc),"allocation":None}
    offers = tuple(offers or ())
    if not offers:
        return {"status":"HOLD","code":CAUCION_NO_OFFER,"allocation":None}
    verified = fee_authorized_offers(offers)
    if not verified:
        return {"status":"HOLD","code":"EXACT_FEE_OR_VERSIONED_PAPER_TARIFF_MISSING","allocation":None}
    with broker.store.connect() as c:
        c.execute("BEGIN")
        cash = broker._cash(at, ccy, connection=c, for_execution=True)
    plan = plan_sweep(
        offers=verified, currency=ccy, as_of=at, available_cash=cash,
        required_reserve=reserve, sweep_start_at=sweep_start_at,
        order_cutoff_at=order_cutoff_at, liquidity_deadline=liquidity_deadline,
        schedule_source=schedule_source, participation=participation,
        max_quote_age_seconds=max_quote_age_seconds)
    comparisons = []
    if review_native_terms and ccy == "ARS":
        from rc6_caucion_horizon import native_review
        chosen, comparisons = native_review(
            verified, at=at, schedule=dict(sweep_start_at=sweep_start_at, order_cutoff_at=order_cutoff_at,
                                         liquidity_deadline=liquidity_deadline, schedule_source=schedule_source),
            snapshot=obligation_snapshot, cash=cash, participation=participation, max_age=max_quote_age_seconds)
        if chosen is not None and aware_datetime(chosen.maturity_at) > aware_datetime(liquidity_deadline):
            plan = chosen
            reserve = plan.required_reserve
            liquidity_deadline = plan.maturity_at
            schedule_source = plan.schedule_source
    result={"status":"HOLD","code":plan.reason,"plan":asdict(plan),"allocation":None}
    if comparisons:
        result["tenor_comparison"] = comparisons
    if plan.state != "PAPER_CANDIDATE":
        return result

    # Only the offer that generated the plan can enter the allocator.  Exact
    # budgets must match their principal; the ARS tariff policy is scalable
    # only inside its conservative notional cap.
    selected=[]
    for offer in verified:
        if (offer.instrument_id == plan.instrument_id and
                (offer.quoted_total_fees is None or
                 offer.fee_quote_principal == plan.principal) and
                str(offer.quoted_at) == str(plan.quote_at)):
            selected.append(offer)
    if len(selected) != 1:
        result["code"]="SELECTED_OFFER_NOT_UNIQUE_OR_FEE_BUDGET_MISMATCH"
        return result
    policy = CaucionPolicy(
        # The session policy must be frozen no later than its own opening.
        # Using the current in-window evaluation time here made every otherwise
        # valid EOD PAPER candidate fail CaucionPolicy chronology validation.
        frozen_at=aware_datetime(sweep_start_at).isoformat(),
        currency=ccy, reserve_cash=reserve,
        maximum_cash_fraction=Decimal("1"), maximum_principal=plan.principal,
        liquidity_deadline=aware_datetime(liquidity_deadline).isoformat(),
        maximum_quote_age_seconds=decimal_value(max_quote_age_seconds,"antigüedad",nonnegative=True),
        participation=decimal_value(participation,"participación",positive=True),
        minimum_net_profit=Decimal("0.01"), ranking="NET_PROFIT",
        session_open_at=aware_datetime(sweep_start_at).isoformat(),
        session_close_at=aware_datetime(order_cutoff_at).isoformat(),
        session_source=str(schedule_source),
    )
    allocation = broker.allocate_caucion(selected, policy, request_id, as_of=at)
    result.update(status=allocation.get("status","HOLD"),
                  code=allocation.get("code","UNKNOWN"), allocation=allocation)
    return result


def assert_cash_sweep_invariants() -> None:
    if CASH_SWEEP_ORDER_ROUTING_ALLOWED is not False:
        raise AssertionError("cash sweep must remain PAPER-only")


def init_runtime_schema(store) -> None:
    with store.connect() as connection:
        connection.executescript("""
        CREATE TABLE IF NOT EXISTS paper_caucion_cash_sweep_state(
          id INTEGER PRIMARY KEY CHECK(id=1), heartbeat_at TEXT NOT NULL,
          state TEXT NOT NULL, last_attempt_at TEXT, request_id TEXT,
          code TEXT NOT NULL, paper_id TEXT, real_orders_sent INTEGER NOT NULL,
          routes_json TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_caucion_cash_sweep_attempts(
          attempt_id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
          evaluated_at TEXT NOT NULL, evidence_hash TEXT NOT NULL,
          status TEXT NOT NULL, code TEXT NOT NULL, result_json TEXT NOT NULL);
        """)


def paper_schedule(at, *, start_minutes=30, cutoff_minutes=5):
    """Internal PAPER window; never represented as a broker order deadline."""
    from ak_byma_calendar import es_dia_habil_operativo
    from co_market_sessions_hf6 import (BYMA_HOURS_SOURCE,
                                        BYMA_PAPER_SPOT_CLOSE,
                                        BYMA_PAPER_SPOT_OPEN)
    local = aware_datetime(at).astimezone(TZ)
    start_minutes = int(start_minutes)
    cutoff_minutes = int(cutoff_minutes)
    if not 1 <= cutoff_minutes < start_minutes <= 180:
        raise ValueError("CASH_SWEEP_INTERNAL_WINDOW_INVALID")
    if not es_dia_habil_operativo(local.date()):
        return None
    close = datetime.combine(local.date(), BYMA_PAPER_SPOT_CLOSE, TZ)
    next_day = local.date() + timedelta(days=1)
    for _ in range(7):
        if es_dia_habil_operativo(next_day):
            break
        next_day += timedelta(days=1)
    else:
        return None
    # Free cash is swept only after reserving every modeled obligation through
    # the next regular close.  This is an internal liquidity horizon, not a
    # claim about a broker cutoff or a same-morning availability promise.
    deadline = datetime.combine(next_day, BYMA_PAPER_SPOT_CLOSE, TZ)
    return {
        "sweep_start_at": close - timedelta(minutes=start_minutes),
        "order_cutoff_at": close - timedelta(minutes=cutoff_minutes),
        "liquidity_deadline": deadline,
        "schedule_source": (PAPER_SCHEDULE_SOURCE +
                            ";LIQUIDITY_DEADLINE=NEXT_BYMA_REGULAR_CLOSE;MARKET_SESSION=" +
                            BYMA_HOURS_SOURCE),
    }


def obligation_snapshot_from_ledger(store, *, observed_at, liquidity_deadline, connection=None):
    """Reserve only lifecycle obligations not already debited from PAPER cash.

    Spot positions, unsettled sale proceeds and open cauciones are already
    reflected by ``PaperBroker._cash``. That cash projection also accounts for
    FCI subscription/redemption and *all* futures lifecycle cash events. Merely
    reserving a negative lifecycle aggregate again double-counts the same
    commitment. Preserve conservative reserves for legacy/unmatched rows;
    inconsistent event ledgers remain fail-closed.
    """
    from rc6_paper_family_lifecycle import TRANSITIONS

    cash_fci_states = frozenset({"SUBSCRIBE_REQUESTED", "SUBSCRIBE", "REDEEMED"})
    obligations = []
    point = aware_datetime(observed_at)
    with (nullcontext(connection) if connection is not None
          else closing(store.connect())) as connection:
        if not connection.in_transaction:
            connection.execute("BEGIN")  # One WAL snapshot for totals and events.
        table = connection.execute("""SELECT 1 FROM sqlite_master
          WHERE type='table' AND name='paper_family_lifecycle'""").fetchone()
        columns = {row[1] for row in connection.execute(
            "PRAGMA table_info(paper_family_lifecycle)")} if table else set()
        required = {"lifecycle_id", "family", "instrument", "currency", "state",
                    "updated_at", "ledger_total", "metadata_json"}
        if not table or not required <= columns:
            return ObligationSnapshot(
                aware_datetime(observed_at).isoformat(),
                "PAPER_FAMILY_LIFECYCLE_LEDGER:v1", False, ())
        events_available = connection.execute("""SELECT 1 FROM sqlite_master
          WHERE type='table' AND name='paper_family_lifecycle_events'""").fetchone()
        event_columns = ({row[1] for row in connection.execute(
            "PRAGMA table_info(paper_family_lifecycle_events)")}
            if events_available else set())
        if not events_available or not {"event_id", "lifecycle_id", "family",
                                        "from_state", "to_state", "amount",
                                        "occurred_at", "detail_json"} <= event_columns:
            return ObligationSnapshot(
                point.isoformat(), "PAPER_FAMILY_LIFECYCLE_LEDGER:v1", False, ())
        rows = connection.execute("SELECT * FROM paper_family_lifecycle").fetchall()
        for row in rows:
            try:
                total = decimal_value(row["ledger_total"], "saldo lifecycle")
                cash_family = row["family"] in {"FCI", "FUTUROS"}
                if total >= ZERO and not cash_family:
                    continue
                # Before skipping an already-posted debit, validate identity
                # fields that CashObligation used to validate implicitly.
                # Otherwise an invalid currency could evade both _cash and
                # the reserve projection when its amount nets to zero.
                cash_currency(row["currency"])
                if (not str(row["lifecycle_id"] or "").strip()
                        or not str(row["instrument"] or "").strip()
                        or not str(row["state"] or "").strip()
                        or aware_datetime(row["updated_at"]) > point):
                    raise ValueError("LIFECYCLE_IDENTITY_INVALID")
                # All recorded FUTUROS flows and these FCI transitions already
                # enter PaperBroker._cash via dedicated event-time projections.
                # Reconcile the aggregate with *all* events before netting;
                # an aggregate-only legacy row keeps its old full reserve.
                already_debited = ZERO
                if cash_family:
                    # An event from a different family with the same lifecycle
                    # ID is corrupt evidence, even when valid events also exist.
                    if connection.execute("""SELECT 1
                          FROM paper_family_lifecycle_events
                          WHERE lifecycle_id=? AND family<>? LIMIT 1""",
                          (row["lifecycle_id"], row["family"])).fetchone():
                        raise ValueError("LIFECYCLE_EVENT_FAMILY_MISMATCH")
                    events = connection.execute("""SELECT event_id,family,from_state,
                      to_state,amount,occurred_at,detail_json
                      FROM paper_family_lifecycle_events
                      WHERE family=? AND lifecycle_id=? ORDER BY rowid""",
                      (row["family"], row["lifecycle_id"])).fetchall()
                    if events:
                        total_events, posted_cash = ZERO, ZERO
                        previous_state = None
                        previous_instant = None
                        for event in events:
                            instant = aware_datetime(event["occurred_at"])
                            if (not isinstance(event["event_id"], str)
                                    or not event["event_id"].strip()
                                    or event["family"] != row["family"]
                                    or event["from_state"] != previous_state
                                    or event["to_state"] not in TRANSITIONS[row["family"]].get(
                                        previous_state, set())
                                    or instant > point
                                    or (previous_instant is not None
                                        and instant < previous_instant)):
                                raise ValueError("LIFECYCLE_EVENT_PROVENANCE_INVALID")
                            detail = json.loads(event["detail_json"])
                            if not isinstance(detail, dict):
                                raise ValueError("LIFECYCLE_EVENT_DETAIL_INVALID")
                            previous_state = event["to_state"]
                            previous_instant = instant
                            amount = decimal_value(event["amount"], "evento lifecycle")
                            total_events += amount
                            if (row["family"] == "FUTUROS"
                                    or event["to_state"] in cash_fci_states):
                                if row["family"] == "FCI" and (
                                    (event["to_state"] in {"SUBSCRIBE_REQUESTED", "SUBSCRIBE"}
                                     and amount > ZERO)
                                    or (event["to_state"] == "REDEEMED" and amount < ZERO)):
                                    raise ValueError("FCI_CASH_EVENT_DIRECTION_INVALID")
                                posted_cash += amount
                        if (total_events != total or previous_state != row["state"]
                                or aware_datetime(events[-1]["occurred_at"]) !=
                                   aware_datetime(row["updated_at"])
                                or events[-1]["detail_json"] != row["metadata_json"]):
                            raise ValueError("LIFECYCLE_AGGREGATE_EVENT_MISMATCH")
                        already_debited = min(max(ZERO, -total),
                                              max(ZERO, -posted_cash))
                    elif total > ZERO:
                        # An unbacked positive legacy aggregate could otherwise
                        # be mistaken for available buying power by a consumer.
                        raise ValueError("LIFECYCLE_CREDIT_WITHOUT_EVENT_PROOF")
                amount_to_reserve = max(ZERO, -total) - already_debited
                metadata = json.loads(row["metadata_json"] or "{}")
                if not isinstance(metadata, dict):
                    raise ValueError("LIFECYCLE_METADATA_INVALID")
                due = (metadata.get("due_at") or metadata.get("settlement_at")
                       or metadata.get("liquidity_deadline")
                       or aware_datetime(liquidity_deadline).isoformat())
                # Netting cannot bypass the previous metadata/date integrity
                # check even if an already-debited flow leaves zero reserve.
                aware_datetime(due, "vencimiento obligación lifecycle")
                if amount_to_reserve <= ZERO:
                    continue
                obligations.append(CashObligation(
                    row["currency"], amount_to_reserve, due,
                    f"{row['family']}:{row['state']}",
                    "paper_family_lifecycle:" + str(row["lifecycle_id"])))
            except (TypeError, ValueError, KeyError):
                return ObligationSnapshot(
                    point.isoformat(), "PAPER_FAMILY_LIFECYCLE_LEDGER:v1", False,
                    tuple(obligations))
    return ObligationSnapshot(
        point.isoformat(),
        "PAPER_FAMILY_LIFECYCLE_LEDGER:v1", True, tuple(obligations))



def _offer_rejection(ticker, reason):
    code = str(reason)
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,125}|READ_ERROR:[A-Za-z0-9_]{1,110}", code):
        code = "CAUCION_OFFER_FIELDS_INVALID"
    shown_ticker = ticker if re.fullmatch(r"PESOS[1-9][0-9]{0,2}", ticker or "") else "CAUCION"
    return f"{shown_ticker}:{code}"


def offers_from_store(store, *, now):
    """Bind exact PPI identity/static PAPER policy to fresh local PPI book.

    No network is reachable here. Missing/stale/no-bid dynamic evidence stays HOLD.
    """
    from datetime import datetime, time as dt_time
    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
    from au_fee_schedule import CAUCION_PAPER_FEE_AUTHORITY
    from bu_instrument_catalog import ppi_full_key_evidence_reason
    from rc6_caucion_fee_model import PAPER_FEE_AUTHORITY_V2
    from rc6_cauciones_contract import parse_ticker, theoretical_liquidity_date
    from cp_contract_evidence_v2_hf6 import pending_material_changes
    from dj_caucion_live_ppi_rc6 import SOURCE as PPI_BOOK_SOURCE

    at=aware_datetime(now)
    with store.connect() as connection:
        tables={r[0] for r in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "paper_caucion_live_book" not in tables:
            return [], ["CAUCION_LIVE_BOOK_MISSING"]
        # The catalog can lag evidence ingestion. Recheck material changes
        # from the append-only evidence log instead of trusting stale READY.
        pending = pending_material_changes(connection, family="CAUCIONES")
        rows=[dict(r) for r in connection.execute("""SELECT
          f.ticker,f.instrument_type,f.market,f.currency,f.settlement,f.status,
          f.capability,f.settlement_source,f.metadata_json,
          b.term_days,b.quoted_at,b.tna_fraction,b.available_principal,b.state,b.source,b.observed_at
          FROM financial_instrument_catalog f
          LEFT JOIN paper_caucion_live_book b
            ON b.ticker=f.ticker AND b.market=f.market
           AND b.currency=f.currency AND b.settlement=f.settlement
          WHERE f.instrument_type='CAUCIONES' AND f.status='AVAILABLE'
            AND f.market='BYMA' AND f.currency='ARS'
          ORDER BY f.ticker,f.settlement""")]
    offers=[]; errors=[]
    for row in rows:
        identity_key = ("CAUCIONES", row["ticker"], row["market"],
                        row["currency"], row["settlement"])
        if identity_key in pending:
            errors.append(_offer_rejection(row["ticker"], "CHANGED_REVIEW_REQUIRED"))
            continue
        if row["state"] is None:
            errors.append(_offer_rejection(row["ticker"], "CAUCION_NO_BOOK_FOR_EXACT_KEY"))
            continue
        if row["source"] != PPI_BOOK_SOURCE:
            errors.append(_offer_rejection(row["ticker"], "CAUCION_LIVE_SOURCE_UNVERIFIED"))
            continue
        if row["state"]!="BOOK_READY":
            errors.append(_offer_rejection(row["ticker"], row["state"]))
            continue
        try:
            raw=json.loads(row["metadata_json"] or "{}")
            policy=raw.get("paper_caucion_contract_v1") or {}
            reason = ppi_full_key_evidence_reason(
                {**row, "raw": raw}, database=getattr(store, "path", None), now=at)
            if reason or row["capability"]!="READY_PAPER_CAUCION_PLACING":
                raise ValueError(reason or "CAUCION_STATIC_POLICY_NOT_READY")
            if policy.get("paper_fill_policy")!="LIVE_PPI_BID_PARTICIPATION_CAP":
                raise ValueError("CAUCION_LIVE_FILL_POLICY_MISSING")
            if policy.get("fee_authority")!=CAUCION_PAPER_FEE_AUTHORITY:
                raise ValueError("CAUCION_PAPER_FEE_AUTHORITY_MISSING")
            quoted=aware_datetime(row["quoted_at"],"cotización caución")
            age=(at.astimezone(quoted.tzinfo)-quoted).total_seconds()
            if not 0 <= age <= 90:
                raise ValueError("CAUCION_LIVE_BOOK_STALE")
            identity=parse_ticker(row["ticker"])
            start=quoted.astimezone(TZ).date()
            maturity=theoretical_liquidity_date(start,row["ticker"])
            # The ticker-derived date is a theoretical settlement date, not a
            # provider receipt. Never shift a Saturday, holiday or an
            # unaudited-year date to the next business day: that would change
            # the tenor, interest and cash availability without authority.
            if maturity.year not in ANIOS_AUDITADOS:
                raise ValueError("CAUCION_MATURITY_CALENDAR_UNVERIFIED")
            if not es_dia_habil_operativo(maturity):
                raise ValueError("CAUCION_MATURITY_NON_SETTLEMENT_DAY")
            maturity_at=datetime.combine(maturity,dt_time(17,0),TZ).isoformat()
            offer=CaucionOffer(
                instrument_id=row["ticker"],currency="ARS",
                annual_rate_fraction=Decimal(str(row["tna_fraction"])),
                start_date=start.isoformat(),maturity_at=maturity_at,
                quoted_at=quoted.isoformat(),
                available_principal=Decimal(str(row["available_principal"])),
                minimum_principal=Decimal(str(policy["minimum_principal"])),
                principal_step=Decimal(str(policy["paper_principal_step"])),
                day_count_basis=int(Decimal(str(policy["day_count_basis"]))),
                fee_payment=str(policy["fee_payment"]),
                metadata_source=("PPI_PRIMARY_LIVE_BOOK+PAPER_POLICY:v1;"
                                 "THEORETICAL_MATURITY_BYMA_CALENDAR_CHECKED"),
                paper_fill_policy="LIVE_PPI_BID_PARTICIPATION_CAP",
                # Upgrade the *new offer*, not the durable PPI contract, to a
                # separately versioned conservative PAPER cost overlay.
                # Historical decisions/receipts remain byte-for-byte sealed.
                fee_authority=PAPER_FEE_AUTHORITY_V2)
            if identity.term_days != int(row["term_days"]):
                raise ValueError("CAUCION_TERM_IDENTITY_MISMATCH")
            offers.append(offer)
        except (ValueError,TypeError,KeyError,ArithmeticError) as exc:
            errors.append(_offer_rejection(row["ticker"], exc))
    return offers,errors

def _persist_runtime(store, *, at, state, code, request_id=None, paper_id=None,
                     detail="", result=None, source_diagnostic=None):
    init_runtime_schema(store)
    with store.connect() as connection:
        observer = connection.execute(
            "SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()
        real_orders = int(observer[0]) if observer else -1
        previous = connection.execute("""SELECT last_attempt_at,request_id,paper_id,state,code
          FROM paper_caucion_cash_sweep_state WHERE id=1""").fetchone()
        if (result is not None and result.get("idempotent") and previous is not None
                and tuple(previous[1:3]) == (request_id, paper_id)
                and (paper_id is not None or tuple(previous[3:]) == (state, code)
                     or connection.execute("""SELECT 1 FROM paper_caucion_cash_sweep_attempts
                         WHERE request_id=? AND status=? AND code=? LIMIT 1""",
                         (request_id, state, code)).fetchone())):
            result = None
        connection.execute("""INSERT OR REPLACE INTO paper_caucion_cash_sweep_state
          VALUES(1,?,?,?,?,?,?,?,?,?)""", (
            aware_datetime(at).isoformat(), state,
            aware_datetime(at).isoformat() if result is not None else
                (previous[0] if previous else None),
            request_id if result is not None else (previous[1] if previous else None),
            code, paper_id if result is not None else (previous[2] if previous else None),
            real_orders, "[]", detail))
        if result is not None:
            rendered = json.dumps(result, ensure_ascii=False, sort_keys=True,
                                  default=str, allow_nan=False)
            # Preserve the established identity of each distinct commercial
            # outcome. Annotate only the first inserted record; later identical
            # outcomes cannot generate new rows or overwrite historical evidence.
            commercial_digest = sha256(rendered.encode()).hexdigest()
            attempt_id = sha256((str(request_id) + "|" + commercial_digest).encode()).hexdigest()
            if source_diagnostic:
                rendered = json.dumps({**result, "repo_source_diagnostic": source_diagnostic},
                                      ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)
            digest = sha256(rendered.encode()).hexdigest()
            connection.execute("""INSERT OR IGNORE INTO paper_caucion_cash_sweep_attempts
              VALUES(?,?,?,?,?,?,?)""", (
                attempt_id, request_id, aware_datetime(at).isoformat(), digest,
                result.get("status", "HOLD"), result.get("code", code), rendered))


def _existing_daily_allocation(store, request_id):
    with store.connect() as connection:
        row = connection.execute("""SELECT decision_json FROM paper_caucion_allocations
          WHERE request_id=?""", (request_id,)).fetchone()
    if not row:
        return None
    allocation = json.loads(row[0])
    return {"status":allocation.get("status", "HOLD"),
            "code":allocation.get("code", "UNKNOWN"),
            "allocation":allocation,"idempotent":True}


def configured_paper_schedule(at):
    return paper_schedule(
        at, start_minutes=os.getenv("PAPER_CAUCION_SWEEP_START_MINUTES_BEFORE_CLOSE", "30"),
        cutoff_minutes=os.getenv("PAPER_CAUCION_SWEEP_CUTOFF_MINUTES_BEFORE_CLOSE", "5"))


def daily_sweep_request_id(at):
    day = aware_datetime(at).astimezone(TZ).date().isoformat()
    return f"paper-caucion-cash-sweep:{day}:ARS:v1"


def paper_sweep_enabled():
    return os.getenv("PAPER_CAUCION_SWEEP_MODE", "OFF").upper() == "ACTIVE_PAPER"


def run_worker(store, stop, *, clock_fn):
    """Canonical PAPER child: local DB/evidence only, with no order route."""
    from bv_paper_runtime import broker_from_environment
    from rc6_caucion_repo_book import iol_offers_from_store, COUNTERPARTY_FILL_UNVERIFIED
    from rc6_iol_market_gateway import iol_primary_enabled
    from rc6_paper_admission_gate import admission_status

    assert_cash_sweep_invariants()
    init_runtime_schema(store)
    interval = max(15, int(os.getenv("PAPER_CAUCION_SWEEP_INTERVAL_SECONDS", "30")))
    iol = iol_primary_enabled()
    broker = None if iol else broker_from_environment(store, clock_fn=clock_fn)
    next_fund_tick = None
    try:
        while not stop.is_set():
            at = aware_datetime(clock_fn())
            schedule = None
            try:
                schedule = configured_paper_schedule(at)
                if schedule is None:
                    _persist_runtime(store, at=at, state="WAITING_CALENDAR",
                                     code="CALENDAR_UNAVAILABLE_OR_CLOSED",
                                     detail="PAPER only; no real routes")
                elif at < schedule["sweep_start_at"]:
                    _persist_runtime(store, at=at, state="WAITING_WINDOW",
                                     code="SWEEP_WINDOW_NOT_OPEN",
                                     detail="PAPER internal EOD window")
                elif at >= schedule["order_cutoff_at"]:
                    # A prior daily allocation remains in the ledger. Do not
                    # replay its idempotent outcome as a fresh placement after
                    # the internal PAPER window has closed.
                    _persist_runtime(store, at=at, state="WAITING_WINDOW",
                                     code="SWEEP_WINDOW_CLOSED",
                                     detail="PAPER internal EOD cutoff passed; no new attempt")
                else:
                    request_id = daily_sweep_request_id(at)
                    result = _existing_daily_allocation(store, request_id)
                    offers, errors = (), ()
                    source_diagnostic = {}
                    if result is None:
                        offers, errors = (iol_offers_from_store(store, at=at, diagnostic=source_diagnostic) if iol
                                          else offers_from_store(store, now=at))
                        if iol and not offers:
                            code = (COUNTERPARTY_FILL_UNVERIFIED if COUNTERPARTY_FILL_UNVERIFIED in errors
                                    else errors[0] if len(errors) == 1 else "CAUCION_NO_QUALIFIED_REPO_BOOK")
                            result = {"status": "HOLD", "code": code, "source": "IOL_REST",
                                      "offer_rejections": errors}
                        elif iol and not paper_sweep_enabled():
                            result = {"status": "HOLD", "code": "CAUCION_REPO_BOOK_SWEEP_DISABLED"}
                        else:
                            admission_allowed, admission_reason = admission_status(now=at)
                            if not admission_allowed:
                                result = {"status": "HOLD", "code": admission_reason or "NO_GO_PAPER_SCALPING",
                                          "reason": "GLOBAL_PAPER_PREOPEN_INTERLOCK"}
                        if result is None:
                            if broker is None:
                                broker = broker_from_environment(store, clock_fn=clock_fn)
                            snapshot = obligation_snapshot_from_ledger(
                                store, observed_at=at,
                                liquidity_deadline=schedule["liquidity_deadline"])
                            try:
                                result = run_paper_sweep(
                                    broker, offers, obligation_snapshot=snapshot,
                                    currency="ARS", as_of=at, request_id=request_id,
                                    participation=broker.participation, review_native_terms=iol,
                                    max_quote_age_seconds=int(os.getenv("PAPER_CAUCION_QUOTE_MAX_AGE_SECONDS", "90")),
                                    **schedule)
                            except ValueError as exc:
                                code = str(exc)
                                if not iol or not re.fullmatch(
                                        r"(?:CAUCION_REPO_BOOK|PAPER_RUNTIME|PAPER_PREOPEN|OPERATOR_NO_GO)_[A-Z0-9_]+"
                                        r"|NO_GO_PAPER_SCALPING", code):
                                    raise
                                result = {"status": "HOLD", "code": code, "allocation": None}
                            if result["code"] == CAUCION_NO_OFFER:
                                # Include stable dispositions in the idempotent attempt.
                                # A changed discard set is new evidence even when HOLD repeats.
                                result["offer_rejections"] = sorted(set(errors))
                    allocation = result.get("allocation") or {}
                    paper_id = allocation.get("paper_id")
                    state = ("PLACED_SIMULATED" if result.get("status") == "PLACED_SIMULATED"
                             else "HOLD")
                    detail = (f"offers={len(offers)};errors={len(errors)};"
                              "paper_only=true;real_routes=[]")
                    _persist_runtime(
                        store, at=at, state=state,
                        code=result.get("code", "UNKNOWN"),
                        request_id=request_id, paper_id=paper_id,
                        detail=detail, result=result,
                        source_diagnostic=source_diagnostic if iol and not offers and state == "HOLD" else None)
            except Exception as exc:
                _persist_runtime(store, at=at, state="ERROR",
                                 code=type(exc).__name__,
                                 detail=str(exc)[:500] + "; paper_only=true")
            # Local PAPER receipts only, after the sweep and outside its
            # time-critical book window. No additional scheduler or provider.
            if iol and not stop.is_set() and (next_fund_tick is None or at >= next_fund_tick):
                from rc6_fund_paper_runtime import run_tick
                if not schedule or not schedule["sweep_start_at"] <= at < schedule["order_cutoff_at"]:
                    run_tick(store, at)
                    next_fund_tick = at + timedelta(minutes=5)
            stop.wait(interval)
    finally:
        _persist_runtime(store, at=clock_fn(), state="STOPPED", code="STOPPED",
                         detail="No se enviaron órdenes; real_routes=[]")

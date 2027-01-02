"""Isolated PAPER ledgers for fund and futures lifecycle design.

This module has no broker client and no real-order route.  It records explicit,
idempotent transitions in a caller-supplied SQLite store so missing executors
remain distinguishable from missing contract evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
from types import SimpleNamespace
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import groupby
from typing import Callable
from zoneinfo import ZoneInfo

from bs_instrument_contracts import (InstrumentContract, aware_datetime, cash_currency,
                                     decimal_value, register_exact_time_sql,
                                     utc_microseconds)


PAPER_ONLY = True
REAL_ROUTES_USED = ()
FCI_PARKING_PREFIX = "paper-fci-parking:v1:"
FCI_CALENDAR_AUTHORITY_ERROR = "FCI_RUNTIME_SOURCE_CALENDAR_NOT_AUTHENTICATED"
FCI_WRITER_AUTHORITY_ERROR = "FCI_RUNTIME_NAV_OR_REDEMPTION_WRITER_UNVERIFIED"


def _number_text(value):
    result = decimal_value(value, "intent amount")
    if not result:
        return "0"
    text = format(result, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _within_mark_age(stamp, source, maximum_seconds):
    elapsed = utc_microseconds(stamp) - utc_microseconds(source)
    maximum = decimal_value(maximum_seconds, "mark age", nonnegative=True) * Decimal("1000000")
    return 0 <= elapsed <= maximum


def _fund_market_error(at):
    """Necessary market floor, never a substitute for the channel cutoff."""
    from zoneinfo import ZoneInfo
    from ak_byma_calendar import es_dia_habil_operativo
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT_OPEN, BYMA_PAPER_SPOT_CLOSE

    local = aware_datetime(at).astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
    if not es_dia_habil_operativo(local.date()):
        return "FCI_RUNTIME_MARKET_CLOSED_OR_CALENDAR_UNKNOWN"
    clock = local.time().replace(tzinfo=None)
    if not BYMA_PAPER_SPOT_OPEN <= clock < BYMA_PAPER_SPOT_CLOSE:
        return "FCI_RUNTIME_OUTSIDE_CONSERVATIVE_MARKET_WINDOW"
    return ""


def _runtime_fund_session_error(at):
    """Generic callers cannot supply their own calendar authority."""
    if reason := _fund_market_error(at):
        return reason
    # The spot hours above are only a necessary guard. FCI subscription
    # cutoffs and class-specific operating dates are not spot session hours.
    from rc6_fund_paper_allocator import RUNTIME_ENTRY_AUTHORITY
    if RUNTIME_ENTRY_AUTHORITY is not False:
        # A future explicit adapter must add independently checked class
        # schedule, fee/NAV and cash authority before this executor can open.
        return "FCI_RUNTIME_AUTHENTICATED_ADAPTER_REVIEW_REQUIRED"
    return FCI_CALENDAR_AUTHORITY_ERROR


def _json_default(value):
    if isinstance(value, Decimal):
        return _number_text(value)
    if isinstance(value, datetime):
        return aware_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")
    raise TypeError("unsupported intent detail")


def _canonical_json(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False, default=_json_default)
    except (TypeError, ValueError) as exc:
        raise ValueError("PAPER_LIFECYCLE_DETAIL_INVALID") from exc


def intent_fingerprint(*, lifecycle_id, family, instrument, currency,
                       to_state, amount, occurred_at, detail):
    """Full request semantics, derived from immutable events without migration."""
    return hashlib.sha256(_canonical_json({
        "lifecycle_id": str(lifecycle_id), "family": str(family).upper(),
        "instrument": str(instrument), "currency": cash_currency(currency),
        "to_state": str(to_state).upper(), "amount": _number_text(amount),
        "occurred_at_us": utc_microseconds(occurred_at), "detail": detail or {},
    }).encode()).hexdigest()


def _future_request(contract, *, operation, occurred_at, book_at, detail, **values):
    return {"operation": operation, "contract": _contract_snapshot(contract),
            "occurred_at_us": utc_microseconds(occurred_at),
            "book_at_us": utc_microseconds(book_at), "detail": detail or {},
            **{key: _number_text(value) if isinstance(value, Decimal) else value
               for key, value in values.items()}}


def _assert_future_request(prior_detail, request, error):
    observed = prior_detail.get("paper_request_v1")
    if observed is not None and _canonical_json(observed) != _canonical_json(request):
        raise ValueError(error)


_OPEN_SYSTEM_FIELDS = frozenset({
    "mode", "execution", "side", "quantity", "entry_price", "entry_cost",
    "cash_multiplier", "margin_reserved", "expires_at", "paper_margin_policy",
    "paper_margin_rate", "real_routes_used", "financial_contract",
    "contract_snapshot_sha256", "opening_book_at", "price_kind",
    "execution_price_terms", "paper_request_v1",
})
_CLOSE_SYSTEM_FIELDS = frozenset({
    "mode", "execution", "metadata_source", "exit_price", "final_variation",
    "gross_realized_pnl", "net_realized_pnl", "margin_released", "exit_cost",
    "reason", "book_at", "real_routes_used", "price_kind", "price_source",
    "price_rule", "paper_request_v1",
})

TRANSITIONS = {
    "FCI": {
        None: {"SUBSCRIBE_REQUESTED", "SUBSCRIBE"},
        "SUBSCRIBE_REQUESTED": {"PENDING"},
        "SUBSCRIBE": {"PENDING"},  # legacy replay compatibility
        "PENDING": {"NAV_APPLIED"},
        "NAV_APPLIED": {"SETTLED"},
        "SETTLED": {"NAV_MARKED", "REDEEM_REQUESTED"},
        "NAV_MARKED": {"NAV_MARKED", "REDEEM_REQUESTED"},
        "REDEEM_REQUESTED": {"REDEEMED"},
    },
    "FUTUROS": {
        None: {"OPEN"},
        "OPEN": {"MARGIN_RESERVED"},
        "MARGIN_RESERVED": {"DAILY_VARIATION", "CLOSE", "EXPIRY", "ADMIN_CANCEL"},
        "DAILY_VARIATION": {"MARGIN_OK", "MARGIN_DEFICIT", "CLOSE", "EXPIRY", "ADMIN_CANCEL"},
        "MARGIN_OK": {"DAILY_VARIATION", "CLOSE", "EXPIRY", "ADMIN_CANCEL"},
        "MARGIN_DEFICIT": {"DAILY_VARIATION", "CLOSE", "EXPIRY", "ADMIN_CANCEL"},
    },
}

# An initial FCI commitment in the effective runtime book must pass the
# executor's locked catalog, cash and preopen checks. The generic lifecycle
# primitive remains available for offline fixtures. Runtime settlement is
# restricted to the executor's signed evidence transaction.
_FCI_LOCKED_SUBSCRIPTION = object()
_FCI_LOCKED_SETTLEMENT = object()
# Money-bearing futures transitions require an executor-owned transaction;
# the runtime opening/mark/exit writer additionally requires the broker's
# private validated-quote handoff. Neither is public generic event authority.
_FUTURE_LOCKED_FINANCIAL_EVENT = object()
_FUTURE_LOCKED_BROKER_COMMIT = object()
# A207's compensating cash event must never be writable through the public
# generic lifecycle primitive. Only the reconciled administrative writer may
# supply this module-private capability within its caller-owned transaction.
_FUTURE_LOCKED_ADMIN_CANCEL = object()


@dataclass
class _FutureBrokerClock:
    """Pass the writer's current instant to the broker's cash and evidence callbacks."""
    at: str
    read: Callable[[], str]


def _future_locked_stamp(stamp, clock, authority):
    # Explicit historical requests keep their own time. Only a broker can
    # resample after BEGIN IMMEDIATE, never moving back before its preview.
    if clock is None:
        return stamp
    if (authority is not _FUTURE_LOCKED_BROKER_COMMIT or not isinstance(clock, _FutureBrokerClock)
            or not callable(clock.read)):
        raise ValueError("FUTURES_RUNTIME_BROKER_EVIDENCE_REQUIRED")
    locked = aware_datetime(clock.read())
    if utc_microseconds(locked) < max(utc_microseconds(stamp), utc_microseconds(clock.at)):
        raise ValueError("FUTURES_CLOCK_ROLLBACK")
    clock.at = locked.isoformat()
    return locked


def _positive(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name}: número inválido") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{name}: valor fuera de rango")
    return result


def _require_runtime_future_broker(store, connection, authority):
    """Reject direct new runtime mark/settle/close without a validated book."""
    from rc6_paper_runtime_safety import runtime_admission_context
    runtime_book, safety_error = runtime_admission_context(store, connection=connection)
    if safety_error:
        raise ValueError(safety_error)
    if runtime_book and authority is not _FUTURE_LOCKED_BROKER_COMMIT:
        raise ValueError("FUTURES_RUNTIME_BROKER_EVIDENCE_REQUIRED")


def _verify_runtime_future_fill_snapshot(connection, *, detail, lifecycle_id,
                                         contract, result, book_at, at):
    """Verify the trusted broker actually recorded its atomic PPI quote proof.

    Merely supplying the broker handoff sentinel and a no-op callback cannot
    manufacture the receipt. The snapshot must bind the *same transaction*,
    exact future, quote identity, cash reserve and source clocks. This does not
    claim that a forged local SQLite row could authenticate an external feed.
    """
    if not isinstance(detail, dict):
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_REQUIRED")
    key = detail.get("financial_admission_snapshot_key")
    digest = detail.get("financial_admission_snapshot_sha256")
    if (not isinstance(key, str) or not key or not isinstance(digest, str)
            or len(digest) != 64):
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_REQUIRED")
    native_key = detail.get("native_decision_key")
    expected_key = ("PAPER_ADMISSION:" + native_key if native_key else
                    "PAPER_FUTURE_FILL:" + str(lifecycle_id))
    if key != expected_key:
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_KEY_MISMATCH")
    receipt = connection.execute("""SELECT schema_version,payload_sha256,payload_json
        FROM decision_evidence_snapshots WHERE decision_key=?""", (key,)).fetchone()
    if not receipt:
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_REQUIRED")
    raw = receipt["payload_json"]
    if (not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != digest
            or receipt["payload_sha256"] != digest):
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_DIGEST_MISMATCH")
    try:
        payload = json.loads(raw)
        quote = payload["quote_used"]
        decision = payload["decision"]
        filled = payload["inputs_used"]["financial_commit"]
        if (receipt["schema_version"] != payload["schema"]
                or payload["capture_phase"] != "ATOMIC_PAPER_ADMISSION"
                or utc_microseconds(payload["admission_at"]) != utc_microseconds(at)
                or payload["decision_key"] != key
                or payload.get("native_decision_key") != native_key
                or decision["paper_id"] != str(lifecycle_id)
                or decision["action"] != "BUY"
                or decision["final_result"] != "OPENED_SIMULATED"
                or payload["runtime"]["execution_mode"] != "PRODUCTION_PAPER_SIMULATED"
                or payload["runtime"]["real_money_authorized"] is not False
                or filled["lifecycle_id"] != str(lifecycle_id)
                or filled["state"] != "ACTIVE"
                or filled["margin_reserved"] != result["margin_reserved"]
                or quote["asset_class"] != "FUTUROS"
                or (quote["symbol"], quote["market"], quote["currency"], quote["settlement"])
                   != (contract.symbol, contract.market, contract.currency, contract.settlement)
                or quote["financial_contract"] != _contract_snapshot(contract)
                or not _runtime_future_quote_source_valid(quote, contract, at)
                or utc_microseconds(quote["book_at"]) != utc_microseconds(book_at)
                or not _within_mark_age(at, quote["observed_at"], 120)):
            raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_UNVERIFIED")
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise ValueError("FUTURES_RUNTIME_ADMISSION_SNAPSHOT_UNVERIFIED") from exc


FUTURE_QUOTE_PROOF_SCHEMA = "RC6_FUTURE_ATOMIC_PPI_QUOTE_V1"
FUTURE_VISOR_PROOF_SCHEMA = "RC6_FUTURE_ATOMIC_A3_VISOR_QUOTE_V1"


def _runtime_future_quote_source_valid(quote, contract, at):
    from porota_mode_manager import PAPER_DEFAULTS
    from rc6_futures_visor import CONTRACTS, SOURCE, book_clock_error

    if quote.get("metadata_source") == SOURCE:
        return CONTRACTS.get(contract.symbol) == contract and not book_clock_error(
            quote, at, book_seconds=120,
            trade_seconds=int(PAPER_DEFAULTS["PAPER_TRADE_MAX_AGE_SECONDS"]),
        )
    from rc6_ppi_future_contract_policy import VISOR_CONTRACT_SOURCE

    return (contract.metadata_source != VISOR_CONTRACT_SOURCE
            and str(quote.get("metadata_source", "")).startswith("PPI_CATALOG:"))


def _verify_runtime_future_quote_proof(connection, *, event_id, lifecycle_id,
                                       contract, phase, price, book_at, at):
    """Bind a mark or exit to the broker's same-transaction quote snapshot."""
    key = "PAPER_FUTURE_" + phase + ":" + str(event_id)
    receipt = connection.execute("""SELECT schema_version,payload_sha256,payload_json
        FROM decision_evidence_snapshots WHERE decision_key=?""", (key,)).fetchone()
    if receipt is None:
        raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_REQUIRED")
    raw = receipt["payload_json"]
    if (receipt["schema_version"] not in {FUTURE_QUOTE_PROOF_SCHEMA, FUTURE_VISOR_PROOF_SCHEMA}
            or not isinstance(raw, str) or receipt["payload_sha256"] !=
            hashlib.sha256(raw.encode()).hexdigest()):
        raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_DIGEST_INVALID")
    try:
        proof = json.loads(raw)
        quoted = proof["quote"]
        schema = FUTURE_VISOR_PROOF_SCHEMA if quoted.get("a3_book_evidence") is not None else FUTURE_QUOTE_PROOF_SCHEMA
        if (proof["schema"] != schema or receipt["schema_version"] != schema
                or proof["phase"] != phase or proof["event_id"] != str(event_id)
                or proof["lifecycle_id"] != str(lifecycle_id)
                or proof["real_routes_used"] != []
                or proof["execution"] != "PRODUCTION_PAPER_SIMULATED"
                or quoted["asset_class"] != "FUTUROS"
                or (quoted["symbol"], quoted["market"], quoted["currency"], quoted["settlement"])
                   != (contract.symbol, contract.market, contract.currency, contract.settlement)
                or quoted["financial_contract"] != _contract_snapshot(contract)
                or not _runtime_future_quote_source_valid(quoted, contract, at)
                or utc_microseconds(proof["recorded_at"]) != utc_microseconds(at)
                or utc_microseconds(quoted["book_at"]) != utc_microseconds(book_at)
                or not _within_mark_age(at, quoted["observed_at"], 120)
                or decimal_value(quoted["bid"], "bid fuente", positive=True)
                   > decimal_value(quoted["ask"], "ask fuente", positive=True)
                or decimal_value(quoted["bid_size"], "tamaño bid", positive=True) <= 0
                or decimal_value(quoted["ask_size"], "tamaño ask", positive=True) <= 0
                or (phase == "MARK" and
                    decimal_value(quoted["bid"], "bid fuente", positive=True) != price)
                or (phase == "CLOSE" and
                    decimal_value(quoted["bid"], "bid fuente", positive=True) < price)):
            raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_UNVERIFIED")
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_UNVERIFIED") from exc


@dataclass(frozen=True)
class PaperFundTerms:
    symbol: str
    family: str
    currency: str
    market: str
    settlement: str
    metadata_source: str
    paper_subscription_policy: str = ""
    paper_subscription_min: Decimal = Decimal("1000")
    paper_amount_unit: Decimal = Decimal("0.01")
    subscription_min: Decimal | None = None
    subscription_step: Decimal | None = None
    broker_subscription_min: str = "NO_VERIFICADO"
    broker_subscription_step: str = "NO_VERIFICADO"

    def __post_init__(self):
        if str(self.family).upper() not in {"FCI", "FCI_LOCAL"}:
            raise ValueError("PAPER_FUND_FAMILY_INVALID")
        object.__setattr__(self, "family", "FCI")
        object.__setattr__(self, "currency", cash_currency(self.currency))
        policy = str(self.paper_subscription_policy or "").upper()
        if policy and policy != "INTERNAL_RISK_BUDGET_BY_AMOUNT":
            raise ValueError("PAPER_FUND_POLICY_INVALID")
        object.__setattr__(self, "paper_subscription_policy", policy)
        object.__setattr__(self, "paper_subscription_min", _positive(
            self.paper_subscription_min, "paper_subscription_min"))
        object.__setattr__(self, "paper_amount_unit", _positive(
            self.paper_amount_unit, "paper_amount_unit"))
        if self.subscription_min is not None:
            object.__setattr__(self, "subscription_min", _positive(
                self.subscription_min, "subscription_min"))
        if self.subscription_step is not None:
            object.__setattr__(self, "subscription_step", _positive(
                self.subscription_step, "subscription_step"))
        if not policy and (self.subscription_min is None or self.subscription_step is None):
            raise ValueError("PAPER_FUND_POLICY_OR_BROKER_TERMS_REQUIRED")
        if not all(str(value or "").strip() for value in (
                self.symbol, self.market, self.settlement, self.metadata_source)):
            raise ValueError("PAPER_FUND_TERMS_INCOMPLETE")

    def subscription_amount(self, value):
        amount = _positive(value, "subscription_amount")
        if self.paper_subscription_policy == "INTERNAL_RISK_BUDGET_BY_AMOUNT":
            if amount < self.paper_subscription_min:
                raise ValueError("FCI_PAPER_SUBSCRIPTION_BELOW_MINIMUM")
            if amount % self.paper_amount_unit:
                raise ValueError("FCI_PAPER_AMOUNT_UNIT_INVALID")
            return amount
        if amount < self.subscription_min:
            raise ValueError("FCI_SUBSCRIPTION_BELOW_MINIMUM")
        if (amount - self.subscription_min) % self.subscription_step:
            raise ValueError("FCI_SUBSCRIPTION_STEP_INVALID")
        return amount


def fund_terms_from_metadata(symbol, metadata):
    fields = {name: metadata[name] for name in PaperFundTerms.__dataclass_fields__
              if name not in {"symbol", "family"} and name in metadata}
    try:
        return PaperFundTerms(symbol=symbol, family="FCI", **fields)
    except TypeError as exc:
        raise ValueError("PAPER_FUND_TERMS_INCOMPLETE") from exc


def fund_subscription_detail(terms: PaperFundTerms, amount: Decimal):
    """Canonical FCI subscription detail shared by the ledger and its replay."""
    return {"mode": "PRODUCTION_PAPER", "execution": "SIMULATION",
            "subscription_amount": _number_text(amount),
            "metadata_source": terms.metadata_source,
            "fund_terms": json.loads(_canonical_json(asdict(terms)))}


def _verified_prior_fund_receipt(event, *, identity, class_evidence_sha256):
    from rc6_fund_paper_reconciler import FundReceipt, fund_evidence_digest
    from rc6_fund_source_quarantine import verify_settlement_attestation

    detail = event["detail"]
    if "fci_receipt_v1" not in detail:
        raise ValueError("FCI_SETTLEMENT_PRIOR_RECEIPT_REQUIRED")
    try:
        receipt = FundReceipt(**detail["fci_receipt_v1"])
        proof = detail.get("fci_receipt_attestation", detail.get("fci_cash_attestation"))
        proof_digest = hashlib.sha256(_canonical_json(proof).encode("utf-8")).hexdigest()
        if proof_digest != detail["fci_attestation_sha256"]:
            raise ValueError("FCI_SETTLEMENT_PRIOR_ATTESTATION_MISMATCH")
        claims = verify_settlement_attestation(proof, at=event["occurred_at"])
        event_id = event["event_id"]
        receipt_hash = fund_evidence_digest(receipt)
        if (claims["lifecycle_id"] != event["lifecycle_id"] or claims["identity"] != identity
                or claims["class_evidence_sha256"] != class_evidence_sha256
                or [event_id, event["to_state"]] not in claims["transitions"]
                or receipt_hash != claims["receipt_hashes"][event_id]
                or receipt_hash != detail["fci_receipt_sha256"]):
            raise ValueError("FCI_SETTLEMENT_PRIOR_RECEIPT_MISMATCH")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("FCI_SETTLEMENT_PRIOR_RECEIPT_UNVERIFIED") from exc
    return receipt


class FamilyPaperExecutor:
    """Motor durable de FCI/futuros, exclusivamente simulado y sin broker."""

    paper_only = True
    real_routes_used = ()

    def __init__(self, store):
        self.store = store
        ensure_initialized(store)

    def subscribe_fund(self, terms, *, lifecycle_id, event_id, amount, occurred_at=None,
                       cash_guard=None, admission_guard=None):
        if not isinstance(terms, PaperFundTerms):
            raise ValueError("FCI_TERMS_REQUIRED")
        subscribed = terms.subscription_amount(amount)
        detail = fund_subscription_detail(terms, subscribed)
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # A retry is checked against the immutable original intent; it
            # creates no new commitment when the current gate is closed.
            prior = connection.execute(
                "SELECT 1 FROM paper_family_lifecycle_events WHERE event_id=?",
                (str(event_id),)).fetchone()
            if not prior:
                from rc6_paper_runtime_safety import runtime_admission_context
                runtime_book, safety_error = runtime_admission_context(
                    self.store, connection=connection)
                if safety_error:
                    raise ValueError(safety_error)
                if runtime_book and (cash_guard is None or admission_guard is None):
                    raise ValueError("FCI_PAPER_ADMISSION_GUARDS_REQUIRED")
                if runtime_book:
                    from bu_instrument_catalog import lookup, contract_for
                    record = lookup(self.store, terms.symbol, "FCI", terms.settlement,
                                    market=terms.market, currency=terms.currency)
                    if (not record or record.get("status") != "AVAILABLE"
                            or record.get("capability") != "READY_PAPER_FCI_SUBSCRIPTION"
                            or record.get("_admission_reason")):
                        raise ValueError("FCI_EXACT_CATALOG_NOT_READY")
                    try:
                        current_terms = contract_for(record)
                    except (ValueError, TypeError) as exc:
                        raise ValueError("FCI_EXACT_TERMS_UNAVAILABLE") from exc
                    if (not isinstance(current_terms, PaperFundTerms)
                            or asdict(current_terms) != asdict(terms)
                            or (record["market"], record["currency"], record["settlement"])
                               != (terms.market, terms.currency, terms.settlement)):
                        raise ValueError("FCI_EXACT_TERMS_MISMATCH")
                if cash_guard is not None:
                    available = decimal_value(cash_guard(connection),
                                              "caja FCI disponible", nonnegative=True)
                    if available < subscribed:
                        raise ValueError("FCI_PAPER_INSUFFICIENT_CASH")
                if admission_guard is not None:
                    blocked = str(admission_guard(connection) or "")
                    if blocked:
                        raise ValueError(blocked)
                if runtime_book:
                    try:
                        from rc6_paper_admission_gate import admission_status
                        allowed, reason = admission_status()
                    except Exception as exc:
                        raise ValueError("PAPER_PREOPEN_GATE_UNAVAILABLE") from exc
                    if not allowed:
                        raise ValueError(reason or "NO_GO_PAPER_SCALPING")
                    # GO is an operator/preopen decision, never a broker/fund
                    # manager class calendar or proof of a trading session.
                    session_error = _runtime_fund_session_error(occurred_at or _now())
                    if session_error:
                        raise ValueError(session_error)
            return apply_paper_event(
                self.store, lifecycle_id=lifecycle_id, event_id=event_id,
                family="FCI", instrument=terms.symbol, currency=terms.currency,
                to_state="SUBSCRIBE_REQUESTED", amount=-subscribed, occurred_at=occurred_at,
                detail=detail, connection=connection,
                _subscription_authority=_FCI_LOCKED_SUBSCRIPTION)

    def subscribe_current_fund(self, *, native_symbol=None):
        """Verify the source and locked PAPER book; caller supplies only a selector."""
        from bv_paper_runtime import broker_from_environment
        from rc6_fund_paper_runtime import prepare_entry, locked_decision, final_check
        from rc6_paper_runtime_safety import runtime_admission_context

        source, file_version = prepare_entry(self.store, aware_datetime(_now()), native_symbol=native_symbol)
        broker = broker_from_environment(self.store)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            runtime, error = runtime_admission_context(self.store, connection=db)
            if not runtime or error:
                raise ValueError(error or "FCI_RUNTIME_DATASET_REQUIRED")
            at = aware_datetime(_now())
            try:
                terms, amount, receipt = locked_decision(broker, db, source, at)
                final_at = aware_datetime(_now())
                if final_at < at:
                    raise ValueError("FCI_SUBSCRIPTION_CLOCK_REWIND")
                final_check(source, file_version, final_at)
            except ValueError:
                # Only DailyRisk can have written before admission. Retain its
                # latch and notification even when this subscription is denied.
                db.commit()
                raise
            key = FCI_PARKING_PREFIX + receipt["calendar_date"]
            if native_symbol is not None:
                key += ":" + terms.symbol
                existing = db.execute("SELECT state FROM paper_family_lifecycle WHERE lifecycle_id=?", (key,)).fetchone()
                if existing:
                    return {"state": existing["state"], "idempotent": True, "real_routes_used": []}
            return apply_paper_event(
                self.store, lifecycle_id=key, event_id=key + ":subscribe",
                family="FCI", instrument=terms.symbol, currency="ARS",
                to_state="SUBSCRIBE_REQUESTED", amount=-amount, occurred_at=at,
                detail={**fund_subscription_detail(terms, amount), "fci_entry_v1": receipt},
                connection=db, _subscription_authority=_FCI_LOCKED_SUBSCRIPTION)

    def advance_native_fund(self, lifecycle_id):
        """Advance only an existing native PAPER model in one locked transaction."""
        from rc6_fund_paper_runtime import native_advancement, validate_native_lifecycle, _reference
        from rc6_paper_runtime_safety import runtime_admission_context
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            runtime, error = runtime_admission_context(self.store, connection=db)
            if not runtime or error:
                raise ValueError(error or "FCI_RUNTIME_DATASET_REQUIRED")
            at = aware_datetime(_now())
            root = db.execute("SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?", (lifecycle_id,)).fetchone()
            if not root or root["family"] != "FCI":
                raise ValueError("FCI_NATIVE_OPENING_REQUIRED")
            ref, path, version = _reference(self.store)
            review = {}
            proposed = native_advancement(self.store, db, lifecycle_id, at, ref, assessment=review)
            latest = path.stat(follow_symlinks=False)
            if (version.st_ino, version.st_dev, version.st_mtime_ns, version.st_size) != (
                    latest.st_ino, latest.st_dev, latest.st_mtime_ns, latest.st_size):
                raise ValueError("FCI_NATIVE_REFERENCE_CHANGED")
            state = root["state"]
            for event in proposed:
                state = event["state"]
                suffix = event["detail"].get("mark", {}).get("valuation_date", "")
                apply_paper_event(
                    self.store, lifecycle_id=lifecycle_id, event_id=lifecycle_id + ":" + state + ":" + suffix,
                    family="FCI", instrument=root["instrument"], currency=root["currency"],
                    to_state=state, amount=event["amount"], occurred_at=at,
                    detail=event["detail"], connection=db, _financial_authority=_FCI_LOCKED_SETTLEMENT)
            validate_native_lifecycle(db, lifecycle_id, at)
            return {"state": state, "idempotent": not proposed, "real_routes_used": [],
                    **({"review": review} if review else {}),
                    "updated_at": at.isoformat() if proposed else root["updated_at"]}

    def record_fund_settlement(self, evidence, *, lifecycle_id, receipts, proof):
        """Advance an existing runtime PAPER commitment under signed source evidence.

        Later batches can omit receipts whose signed documents are already in
        the ledger. Older events with only hashes still need their receipts.
        """
        from rc6_fund_paper_reconciler import (
            FundReceipt, fund_evidence_digest, fund_evidence_json, read_locked_fund_events,
            reconcile_fund_events, validate_fund_event_ledger,
        )
        from rc6_fund_source_quarantine import verify_settlement_attestation
        from rc6_paper_runtime_safety import runtime_admission_context

        if (not isinstance(receipts, (list, tuple)) or len(receipts) > 3
                or any(not isinstance(receipt, FundReceipt) or not isinstance(receipt.event_id, str)
                       for receipt in receipts)):
            raise ValueError("FCI_SETTLEMENT_RECEIPTS_INVALID")
        receipt_by_event = {receipt.event_id: receipt for receipt in receipts}
        if len(receipt_by_event) != len(receipts):
            raise ValueError("FCI_RECEIPT_DUPLICATE_OR_INVALID")
        raw_proof = _canonical_json(proof).encode("utf-8")
        if len(raw_proof) > 10_000:
            raise ValueError("FCI_SETTLEMENT_ATTESTATION_CAPACITY")
        proof = json.loads(raw_proof)
        claims = proof.get("claims") if isinstance(proof, dict) else None
        transitions = claims.get("transitions") if isinstance(claims, dict) else None
        if (not isinstance(transitions, list) or not 1 <= len(transitions) <= 3
                or any(not isinstance(row, list) or len(row) != 2
                       or not all(isinstance(v, str) and 0 < len(v) <= 128 for v in row)
                       or row[1] in {"SUBSCRIBE", "SUBSCRIBE_REQUESTED"} for row in transitions)
                or len({row[0] for row in transitions}) != len(transitions)):
            raise ValueError("FCI_SETTLEMENT_TRANSITIONS_INVALID")
        digest = hashlib.sha256(raw_proof).hexdigest()
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            runtime, error = runtime_admission_context(self.store, connection=connection)
            if not runtime or error:
                raise ValueError(error or "FCI_SETTLEMENT_RUNTIME_DATASET_REQUIRED")
            root, prior_events = read_locked_fund_events(connection, lifecycle_id, evidence)
            validate_fund_event_ledger(root, prior_events)
            positions = {event["event_id"]: index for index, event in enumerate(prior_events)}
            already_recorded = [positions[event_id] for event_id, _ in transitions if event_id in positions]
            if already_recorded:
                if (len(already_recorded) != len(transitions)
                        or already_recorded != list(range(already_recorded[0], already_recorded[-1] + 1))
                        or any(prior_events[index]["detail"].get("fci_attestation_sha256") != digest
                               for index in already_recorded)):
                    raise ValueError("FCI_SETTLEMENT_EVENT_COLLISION")
                prior_events = prior_events[:already_recorded[-1] + 1]
            stamp = prior_events[-1]["occurred_at"] if already_recorded else _now()
            claims = verify_settlement_attestation(proof, at=stamp)
            known_at = aware_datetime(claims["known_at"])
            terms = evidence.terms
            identity = [terms.symbol, "FCI", terms.market, terms.currency, terms.settlement]
            class_digest = fund_evidence_digest(evidence)
            receipt_hashes = {event_id: fund_evidence_digest(receipt)
                              for event_id, receipt in receipt_by_event.items()}
            if (claims["identity"] != identity
                    or claims["lifecycle_id"] != lifecycle_id
                    or claims["class_evidence_sha256"] != class_digest
                    or claims["receipt_hashes"] != receipt_hashes):
                raise ValueError("FCI_SETTLEMENT_EVIDENCE_MISMATCH")
            for event in prior_events:
                event_id = event["event_id"]
                if event_id in receipt_hashes:
                    if event["detail"].get("fci_receipt_sha256") != receipt_hashes[event_id]:
                        raise ValueError("FCI_SETTLEMENT_PRIOR_RECEIPT_MISMATCH")
                elif event["to_state"] in {"NAV_APPLIED", "SETTLED", "REDEEMED"}:
                    receipt_by_event[event_id] = _verified_prior_fund_receipt(
                        event, identity=identity, class_evidence_sha256=class_digest)
            receipts = tuple(receipt_by_event.values())
            if any(aware_datetime(receipt.recorded_at) > known_at for receipt in receipts):
                raise ValueError("FCI_SETTLEMENT_ATTESTED_BEFORE_RECEIPT")
            if already_recorded:
                return reconcile_fund_events(lifecycle_id, prior_events, receipts, evidence, as_of=stamp)

            proposed = []
            prior_state = prior_events[-1]["to_state"]
            if transitions[-1][1] == "REDEEMED" and prior_state != "REDEEM_REQUESTED":
                raise ValueError("FCI_SETTLEMENT_REDEMPTION_REQUEST_REQUIRED")
            for event_id, state in transitions:
                amount = Decimal("0")
                detail = {"fci_attestation_sha256": digest}
                if event_id in receipt_hashes:
                    detail["fci_receipt_sha256"] = receipt_hashes[event_id]
                    detail["fci_receipt_v1"] = json.loads(fund_evidence_json(receipt_by_event[event_id]))
                    if state != "REDEEMED":
                        detail["fci_receipt_attestation"] = proof
                if state == "REDEEM_REQUESTED":
                    allocation = next((receipt for receipt in receipts if receipt.kind == "SETTLED"), None)
                    if allocation is None:
                        raise ValueError("FCI_SETTLEMENT_PRIOR_ALLOCATION_REQUIRED")
                    detail["units"] = allocation.units
                if state == "REDEEMED":
                    payment = receipt_by_event.get(event_id)
                    if payment is None:
                        raise ValueError("FCI_SETTLEMENT_PAYMENT_REQUIRED")
                    amount = decimal_value(payment.cash_amount, "FCI_SETTLEMENT_PAYOUT", positive=True)
                    detail["fci_cash_attestation"] = proof
                proposed.append(dict(
                    lifecycle_id=lifecycle_id, event_id=event_id, family="FCI", from_state=prior_state,
                    to_state=state, amount=amount, occurred_at=stamp, detail=detail))
                prior_state = state
            payout = decimal_value(claims["payout_ars"], "FCI_SETTLEMENT_PAYOUT", nonnegative=True)
            if payout != proposed[-1]["amount"]:
                raise ValueError("FCI_SETTLEMENT_PAYOUT_MISMATCH")
            result = reconcile_fund_events(
                lifecycle_id, prior_events + proposed, receipts, evidence, as_of=stamp)
            if lifecycle_id.startswith(FCI_PARKING_PREFIX):
                if "fci_entry_v1" not in prior_events[0]["detail"]:
                    raise ValueError("FCI_SETTLEMENT_OPENING_SCOPE_MISMATCH")
                from rc6_fund_paper_runtime import validate_settlement
                validate_settlement(prior_events[0]["detail"]["fci_entry_v1"], class_digest,
                                    prior_events + proposed, receipts, claims, stamp)
            for event in proposed:
                apply_paper_event(
                    self.store, connection=connection, instrument=terms.symbol, currency=terms.currency,
                    _financial_authority=_FCI_LOCKED_SETTLEMENT,
                    **{key: value for key, value in event.items() if key != "from_state"})
            return result

    def future_event(self, contract, *, lifecycle_id, event_id, to_state,
                     amount="0", occurred_at=None, detail=None, connection=None,
                     _financial_authority=None):
        if not isinstance(contract, InstrumentContract) or contract.family != "FUTUROS":
            raise ValueError("FUTURES_CONTRACT_REQUIRED")
        return apply_paper_event(
            self.store, lifecycle_id=lifecycle_id, event_id=event_id,
            family="FUTUROS", instrument=contract.symbol,
            currency=contract.currency, to_state=to_state, amount=amount,
            occurred_at=occurred_at,
            detail={**(detail or {}), "mode": "PRODUCTION_PAPER", "execution": "SIMULATION",
                    "metadata_source": contract.metadata_source,
                    "financial_contract": _contract_snapshot(contract)},
            connection=connection, _financial_authority=_financial_authority)

    def open_future(self, contract, *, lifecycle_id, event_id, entry_price,
                    quantity, entry_cost="0", occurred_at=None, side="LONG",
                    detail=None, cash_guard=None, admission_guard=None,
                    book_at=None, max_mark_age_seconds=120, commit_evidence=None,
                    _runtime_broker_authority=None, _broker_clock=None):
        """Reserve collateral, position and optional evidence in one transaction.

        ``commit_evidence(connection, result)`` runs once for a new fill, after
        all financial rows exist and before commit. Exceptions roll back the
        entire fill. A valid retry never recaptures its original evidence.
        """
        _validate_future_contract(contract)
        if commit_evidence is not None and not callable(commit_evidence):
            raise ValueError("FUTURES_COMMIT_EVIDENCE_CALLABLE_REQUIRED")
        if str(side).upper() != "LONG":
            raise ValueError("FUTURES_PAPER_LONG_ONLY")
        stamp = aware_datetime(occurred_at or _now())
        native_book = aware_datetime(book_at or stamp)
        price = contract.price(entry_price, price_kind="FILL")
        qty = contract.quantity(quantity)
        cost = decimal_value(entry_cost, "costo entrada", nonnegative=True)
        reserve = contract.cash_required(price, qty)
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone()
            if existing:
                row = dict(existing)
                _future_row_matches_contract(row, contract)
                if occurred_at is None:
                    stamp = aware_datetime(row["opened_at"])
                    native_book = aware_datetime(book_at or json.loads(
                        row["metadata_json"])["opening_book_at"])
                expected = (contract.symbol, contract.currency, contract.market,
                            contract.settlement, qty, price)
                observed = (row["symbol"], row["currency"], row["market"],
                            row["settlement"], Decimal(row["quantity"]), Decimal(row["entry_price"]))
                if expected != observed:
                    raise ValueError("FUTURES_LIFECYCLE_ID_COLLISION")
                if (Decimal(row["entry_cost"]) != cost
                        or aware_datetime(row["opened_at"]) != stamp):
                    raise ValueError("FUTURES_OPEN_IDEMPOTENCY_MISMATCH")
                prior = connection.execute(
                    "SELECT * FROM paper_family_lifecycle_events WHERE event_id=?",
                    (str(event_id),)).fetchone()
                if not prior or prior["lifecycle_id"] != str(lifecycle_id) or prior["to_state"] != "OPEN":
                    raise ValueError("FUTURES_OPEN_IDEMPOTENCY_MISMATCH")
                prior_detail = json.loads(prior["detail_json"])
                request = _future_request(
                    contract, operation="OPEN", occurred_at=stamp, book_at=native_book,
                    detail=detail, entry_price=price, quantity=qty, entry_cost=cost, side="LONG")
                _assert_future_request(prior_detail, request, "FUTURES_OPEN_IDEMPOTENCY_MISMATCH")
                if (utc_microseconds(prior_detail.get("opening_book_at")) != utc_microseconds(native_book)
                        or ("paper_request_v1" not in prior_detail
                            and _canonical_json(detail or {}) != _canonical_json({
                                key: value for key, value in prior_detail.items()
                                if key not in _OPEN_SYSTEM_FIELDS}))):
                    raise ValueError("FUTURES_OPEN_IDEMPOTENCY_MISMATCH")
                return _future_result(row, idempotent=True)

            def checked_open_time(previous):
                current = _future_locked_stamp(previous, _broker_clock, _runtime_broker_authority)
                if not _within_mark_age(current, native_book, max_mark_age_seconds):
                    raise ValueError("FUTURES_OPEN_BOOK_STALE_OR_FUTURE")
                if utc_microseconds(current) >= utc_microseconds(contract.expires_at):
                    raise ValueError("FUTURE_EXPIRED")
                return current

            stamp = checked_open_time(stamp)
            if connection.execute("""SELECT 1 FROM paper_future_positions
                WHERE symbol=? AND currency=? AND market=? AND settlement=? AND status='ACTIVE'""",
                (contract.symbol, contract.currency, contract.market, contract.settlement)).fetchone():
                raise ValueError("FUTURES_POSITION_ALREADY_OPEN")

            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, safety_error = runtime_admission_context(
                self.store, connection=connection)
            if safety_error:
                raise ValueError(safety_error)
            if runtime_book:
                if admission_guard is None:
                    raise ValueError("PAPER_ADMISSION_GUARD_MISSING")
                try:
                    from rc6_paper_admission_gate import admission_status
                    allowed, reason = admission_status()
                except Exception as exc:
                    raise ValueError("PAPER_PREOPEN_GATE_UNAVAILABLE") from exc
                if not allowed:
                    raise ValueError(reason or "NO_GO_PAPER_SCALPING")
                # Technical tests run 24x7, but a real PAPER book cannot be
                # opened on an unverified A3 session, with hindsight pricing
                # rules or by invoking the generic executor directly.
                from rc6_ppi_future_contract_policy import admission_error
                market_error = admission_error(stamp, contract)
                if market_error:
                    raise ValueError(market_error)
                price_terms = contract.execution_price_terms()
                known_at = price_terms.get("known_at")
                effective_at = price_terms.get("effective_at")
                if (not known_at or utc_microseconds(known_at) > utc_microseconds(stamp)
                        or (effective_at and
                            utc_microseconds(effective_at) > utc_microseconds(stamp))):
                    raise ValueError("FUTURES_EXECUTION_GRID_NOT_KNOWN_AT_PIT")
                from rc6_ppi_future_contract_policy import VISOR_CONTRACT_SOURCE

                if contract.metadata_source not in {"CONTRACT_EVIDENCE_V2_BOUND", VISOR_CONTRACT_SOURCE}:
                    raise ValueError("FUTURES_CONTRACT_PROVENANCE_UNVERIFIED")
                if cash_guard is None:
                    raise ValueError("FUTURES_RUNTIME_CASH_GUARD_REQUIRED")
                if (_runtime_broker_authority is not _FUTURE_LOCKED_BROKER_COMMIT
                        or commit_evidence is None):
                    raise ValueError("FUTURES_RUNTIME_BROKER_EVIDENCE_REQUIRED")
            if cash_guard is not None:
                available = decimal_value(
                    cash_guard(connection), "caja futura disponible", nonnegative=True)
                if available < reserve + cost:
                    raise ValueError("FUTURES_INSUFFICIENT_CASH")
            if admission_guard is not None:
                # A slow reconciliation may outlive EXIT coverage. Keep the
                # earlier spendable amount under the same writer, then timestamp
                # admission, margin and the lot together, after that work.
                if _broker_clock is not None:
                    stamp = checked_open_time(stamp)
                blocked = str(admission_guard(connection) or "")
                if blocked:
                    raise ValueError(blocked)
            base_detail = {
                **(detail or {}),
                "mode": "PRODUCTION_PAPER", "execution": "SIMULATION",
                "side": "LONG", "quantity": str(qty),
                "entry_price": str(price), "entry_cost": str(cost),
                "cash_multiplier": str(contract.cash_multiplier),
                "margin_reserved": str(reserve),
                "expires_at": contract.expires_at,
                "paper_margin_policy": contract.paper_margin_policy,
                "paper_margin_rate": (str(contract.paper_margin_rate)
                                      if contract.paper_margin_rate is not None else None),
                "real_routes_used": [],
                "financial_contract": _contract_snapshot(contract),
                "contract_snapshot_sha256": _contract_digest(contract),
                "opening_book_at": native_book.isoformat(),
                "price_kind": "FILL",
                "execution_price_terms": json.loads(_canonical_json(contract.execution_price_terms())),
                "paper_request_v1": _future_request(
                    contract, operation="OPEN", occurred_at=stamp, book_at=native_book,
                    detail=detail, entry_price=price, quantity=qty, entry_cost=cost, side="LONG"),
            }
            self.future_event(
                contract, lifecycle_id=lifecycle_id, event_id=event_id,
                to_state="OPEN", occurred_at=stamp.isoformat(),
                detail=base_detail, connection=connection,
                _financial_authority=_FUTURE_LOCKED_FINANCIAL_EVENT)
            self.future_event(
                contract, lifecycle_id=lifecycle_id,
                event_id=f"{event_id}:MARGIN", to_state="MARGIN_RESERVED",
                amount=str(-(reserve + cost)), occurred_at=stamp.isoformat(),
                detail={**base_detail, "cash_effect": str(-(reserve + cost))},
                connection=connection,
                _financial_authority=_FUTURE_LOCKED_FINANCIAL_EVENT)
            connection.execute("""INSERT INTO paper_future_positions
              (lifecycle_id,symbol,currency,market,settlement,side,quantity,
               cash_multiplier,entry_price,settlement_base_price,last_mark_price,
               margin_reserved,entry_cost,exit_cost,variation_realized,
               unrealized_pnl,opened_at,last_mark_at,last_book_at,expires_at,
               status,closed_at,close_reason,metadata_json)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'0','0','0',?,?,?,?,'ACTIVE',NULL,NULL,?)""",
              (str(lifecycle_id), contract.symbol, contract.currency, contract.market,
               contract.settlement, "LONG", str(qty), str(contract.cash_multiplier),
               str(price), str(price), str(price), str(reserve), str(cost),
               stamp.isoformat(), stamp.isoformat(), native_book.isoformat(),
               contract.expires_at, _canonical_json(base_detail)))
            row = dict(connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone())
            result = _future_result(row, idempotent=False)
            if commit_evidence is not None:
                commit_evidence(connection, result)
            if runtime_book:
                _verify_runtime_future_fill_snapshot(
                    connection, detail=detail, lifecycle_id=lifecycle_id,
                    contract=contract, result=result, book_at=native_book, at=stamp)
        return result

    def mark_future(self, contract, *, lifecycle_id, event_id, mark_price,
                    book_at, occurred_at=None, settlement=False, detail=None,
                    max_mark_age_seconds=120, price_kind=None, price_source=None,
                    price_rule=None, _runtime_broker_authority=None,
                    commit_evidence=None, cash_guard=None, _broker_clock=None):
        """Persist a fresh mark; settlement=True applies explicit daily variation."""
        _validate_future_contract(contract)
        stamp = aware_datetime(occurred_at or _now())
        source_at = aware_datetime(book_at, "book futuro")
        kind = str(price_kind or ("PAPER_SETTLEMENT" if settlement else "BOOK_MARK")).upper()
        if kind not in ({"PAPER_SETTLEMENT", "OFFICIAL_SETTLEMENT"} if settlement else
                        {"BOOK_MARK", "OFFICIAL_MARK"}):
            raise ValueError("FUTURES_MARK_PRICE_KIND_INVALID")
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            register_exact_time_sql(connection)
            prior_mark = connection.execute(
                "SELECT * FROM paper_future_marks WHERE event_id=? OR "
                "(lifecycle_id=? AND rc6_instant_us(book_at)=? AND is_settlement=?)",
                (str(event_id), str(lifecycle_id), utc_microseconds(source_at), int(settlement))).fetchone()
            if prior_mark and occurred_at is None:
                stamp = aware_datetime(prior_mark["observed_at"])
            else:
                stamp = _future_locked_stamp(stamp, _broker_clock, _runtime_broker_authority)
            if utc_microseconds(source_at) > utc_microseconds(stamp):
                raise ValueError("FUTURES_BOOK_TIME_FUTURE")
            if not _within_mark_age(stamp, source_at, max_mark_age_seconds):
                raise ValueError("FUTURES_BOOK_STALE")
            price = contract.price(mark_price, price_kind=kind, source=price_source,
                                   rule=price_rule, at=stamp)
            request = _future_request(
                contract, operation="MARK", occurred_at=stamp, book_at=source_at,
                detail=detail, mark_price=price, settlement=bool(settlement),
                price_kind=kind, price_source=price_source, price_rule=price_rule)
            if prior_mark:
                prior_position = connection.execute(
                    "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                    (str(lifecycle_id),)).fetchone()
                if not prior_position or prior_mark["lifecycle_id"] != str(lifecycle_id):
                    raise ValueError("FUTURES_MARK_EVENT_COLLISION")
                row = dict(prior_position)
                _future_row_matches_contract(row, contract)
                if (prior_mark["lifecycle_id"] != str(lifecycle_id)
                        or Decimal(prior_mark["mark_price"]) != price
                        or aware_datetime(prior_mark["book_at"]) != source_at
                        or aware_datetime(prior_mark["observed_at"]) != stamp
                        or bool(prior_mark["is_settlement"]) != bool(settlement)):
                    raise ValueError("FUTURES_MARK_EVENT_COLLISION")
                prior_detail = json.loads(prior_mark["detail_json"])
                _assert_future_request(prior_detail, request, "FUTURES_MARK_EVENT_COLLISION")
                if ("paper_request_v1" not in prior_detail
                        and _canonical_json(prior_detail) != _canonical_json(detail or {})):
                    raise ValueError("FUTURES_MARK_EVENT_COLLISION")
                return _future_result(row, idempotent=True)
            if connection.execute(
                    "SELECT 1 FROM paper_family_lifecycle_events WHERE event_id=?",
                    (str(event_id),)).fetchone():
                raise ValueError("FUTURES_MARK_EVENT_COLLISION")
            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, safety_error = runtime_admission_context(self.store, connection=connection)
            if safety_error:
                raise ValueError(safety_error)
            if runtime_book and (commit_evidence is None or
                    _runtime_broker_authority is not _FUTURE_LOCKED_BROKER_COMMIT):
                raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_REQUIRED")
            row = connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone()
            if not row or row["status"] != "ACTIVE":
                raise ValueError("FUTURES_ACTIVE_POSITION_REQUIRED")
            row = dict(row)
            _future_row_matches_contract(row, contract)
            if (utc_microseconds(stamp) < utc_microseconds(row["last_mark_at"])
                    or utc_microseconds(source_at) < utc_microseconds(row["last_book_at"])):
                raise ValueError("FUTURES_CLOCK_ROLLBACK")
            if (utc_microseconds(stamp) < utc_microseconds(row["opened_at"])
                    or utc_microseconds(source_at) < utc_microseconds(row["opened_at"])):
                raise ValueError("FUTURES_MARK_BEFORE_OPEN")
            qty = contract.quantity(row["quantity"])
            base = decimal_value(row["settlement_base_price"], "base futuro", positive=True)
            unrealized = contract.pnl(base, price, qty, side=row["side"])
            realized = decimal_value(row["variation_realized"], "variación realizada")
            if settlement:
                variation = unrealized
                realized += variation
                collateral_before = decimal_value(
                    _future_position_at(row, stamp, connection=connection)["collateral"],
                    "garantía reservada", positive=True)
                required = contract.cash_required(price, qty)
                delta = required - collateral_before
                available = None
                if delta > 0 and cash_guard is not None:
                    try:
                        available = decimal_value(cash_guard(connection), "caja PAPER libre") + variation
                    except ValueError:
                        # Missing buying-power evidence does not discard the
                        # variation or prevent a PAPER position from exiting.
                        available = None
                funded = available is not None and available >= delta
                collateral = required if delta <= 0 or funded else collateral_before
                deficit = required - collateral
                self.future_event(
                    contract, lifecycle_id=lifecycle_id, event_id=event_id,
                    to_state="DAILY_VARIATION", amount=str(variation),
                    occurred_at=stamp.isoformat(),
                    detail={"settlement_price": str(price),
                            "variation_pnl": str(variation),
                            "book_at": source_at.isoformat(),
                            "source": str(price_source or (detail or {}).get("source") or "EXPLICIT_PAPER_SETTLEMENT"),
                            "price_kind": kind, "price_rule": price_rule,
                            "paper_request_v1": request,
                            "real_routes_used": []},
                    connection=connection,
                    _financial_authority=_FUTURE_LOCKED_FINANCIAL_EVENT)
                margin_state = "MARGIN_DEFICIT" if deficit > 0 else "MARGIN_OK"
                self.future_event(
                    contract, lifecycle_id=lifecycle_id,
                    event_id=f"{event_id}:MARGIN", to_state=margin_state,
                    amount=str(collateral_before - collateral),
                    occurred_at=stamp.isoformat(),
                    detail={"margin_deficit": str(deficit),
                            "collateral_after_variation": str(collateral),
                            "margin_accounting_v1": {
                                "variation_event_id": str(event_id),
                                "collateral_before": str(collateral_before),
                                "required": str(required),
                                "cash_available_after_variation": (None if available is None else str(available)),
                            },
                            "real_routes_used": []},
                    connection=connection,
                    _financial_authority=_FUTURE_LOCKED_FINANCIAL_EVENT)
                base = price
                unrealized = Decimal("0")
            connection.execute("""INSERT INTO paper_future_marks
              (event_id,lifecycle_id,mark_price,book_at,observed_at,
               is_settlement,unrealized_pnl,detail_json)
              VALUES(?,?,?,?,?,?,?,?)""",
              (str(event_id), str(lifecycle_id), str(price), source_at.isoformat(),
               stamp.isoformat(), 1 if settlement else 0, str(unrealized),
               _canonical_json({**(detail or {}), "price_kind": kind,
                                "price_source": price_source, "price_rule": price_rule,
                                "paper_request_v1": request})))
            connection.execute("""UPDATE paper_future_positions
              SET settlement_base_price=?,last_mark_price=?,variation_realized=?,
                  unrealized_pnl=?,last_mark_at=?,last_book_at=?,metadata_json=?
              WHERE lifecycle_id=?""",
              (str(base), str(price), str(realized), str(unrealized),
               stamp.isoformat(), source_at.isoformat(),
               json.dumps({**json.loads(row["metadata_json"] or "{}"),
                           "last_mark_source": str((detail or {}).get("source") or "PPI_BOOK"),
                           "last_mark_settlement": bool(settlement)},
                          ensure_ascii=False, sort_keys=True),
               str(lifecycle_id)))
            row = dict(connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone())
            result = _future_result(row, idempotent=False)
            if commit_evidence is not None:
                commit_evidence(connection, result)
            if runtime_book:
                _verify_runtime_future_quote_proof(
                    connection, event_id=event_id, lifecycle_id=lifecycle_id,
                    contract=contract, phase="MARK", price=price,
                    book_at=source_at, at=stamp)
        return result

    def close_future(self, contract, *, lifecycle_id, event_id, exit_price,
                     book_at, occurred_at=None, reason="EXIT", expiry=False,
                     exit_cost="0", detail=None, max_mark_age_seconds=120,
                     price_kind="FILL", price_source=None, price_rule=None,
                     _runtime_broker_authority=None, commit_evidence=None, _broker_clock=None):
        """Release PAPER collateral and realize the final marked variation."""
        _validate_future_contract(contract)
        stamp = aware_datetime(occurred_at or _now())
        source_at = aware_datetime(book_at, "book futuro")
        kind = str(price_kind).upper()
        if kind != "FILL" and not (expiry and kind in {"OFFICIAL_SETTLEMENT", "PAPER_SETTLEMENT"}):
            raise ValueError("FUTURES_EXIT_PRICE_KIND_INVALID")
        cost = decimal_value(exit_cost, "costo salida", nonnegative=True)
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            register_exact_time_sql(connection)
            prior = connection.execute(
                "SELECT * FROM paper_family_lifecycle_events WHERE event_id=?",
                (str(event_id),)).fetchone()
            row = connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone()
            if not row:
                raise ValueError("FUTURES_ACTIVE_POSITION_REQUIRED")
            row = dict(row)
            if prior and occurred_at is None:
                stamp = aware_datetime(prior["occurred_at"])
            else:
                stamp = _future_locked_stamp(stamp, _broker_clock, _runtime_broker_authority)
            if utc_microseconds(source_at) > utc_microseconds(stamp):
                raise ValueError("FUTURES_BOOK_TIME_FUTURE")
            if not _within_mark_age(stamp, source_at, max_mark_age_seconds):
                raise ValueError("FUTURES_BOOK_STALE")
            price = contract.price(exit_price, price_kind=kind, source=price_source,
                                   rule=price_rule, at=stamp)
            request = _future_request(
                contract, operation="CLOSE", occurred_at=stamp, book_at=source_at,
                detail=detail, exit_price=price, exit_cost=cost, reason=str(reason),
                expiry=bool(expiry), price_kind=kind, price_source=price_source,
                price_rule=price_rule)
            if prior:
                _future_row_matches_contract(row, contract)
                prior_detail = json.loads(prior["detail_json"])
                if (prior["lifecycle_id"] != str(lifecycle_id)
                        or prior["to_state"] != ("EXPIRY" if expiry else "CLOSE")
                        or Decimal(prior_detail.get("exit_price", "-1")) != price
                        or Decimal(prior_detail.get("exit_cost", "-1")) != cost
                        or aware_datetime(prior_detail.get("book_at")) != source_at
                        or aware_datetime(prior["occurred_at"]) != stamp
                        or prior_detail.get("reason") != str(reason)):
                    raise ValueError("FUTURES_CLOSE_EVENT_COLLISION")
                _assert_future_request(prior_detail, request, "FUTURES_CLOSE_EVENT_COLLISION")
                if ("paper_request_v1" not in prior_detail and _canonical_json(detail or {}) !=
                        _canonical_json({key: value for key, value in prior_detail.items()
                                         if key not in _CLOSE_SYSTEM_FIELDS})):
                    raise ValueError("FUTURES_CLOSE_EVENT_COLLISION")
                return _future_result(row, idempotent=True)
            if connection.execute("SELECT 1 FROM paper_future_marks WHERE event_id=?",
                                  (str(event_id),)).fetchone():
                raise ValueError("FUTURES_CLOSE_EVENT_COLLISION")
            from rc6_paper_runtime_safety import runtime_admission_context
            runtime_book, safety_error = runtime_admission_context(self.store, connection=connection)
            if safety_error:
                raise ValueError(safety_error)
            if runtime_book and (commit_evidence is None or
                    _runtime_broker_authority is not _FUTURE_LOCKED_BROKER_COMMIT):
                raise ValueError("FUTURES_RUNTIME_QUOTE_PROOF_REQUIRED")
            if row["status"] != "ACTIVE":
                raise ValueError("FUTURES_ACTIVE_POSITION_REQUIRED")
            _future_row_matches_contract(row, contract)
            if (utc_microseconds(stamp) < utc_microseconds(row["last_mark_at"])
                    or utc_microseconds(source_at) < utc_microseconds(row["last_book_at"])):
                raise ValueError("FUTURES_CLOCK_ROLLBACK")
            if expiry and utc_microseconds(stamp) < utc_microseconds(contract.expires_at):
                raise ValueError("FUTURES_EXPIRY_NOT_DUE")
            if (utc_microseconds(stamp) < utc_microseconds(row["opened_at"])
                    or utc_microseconds(source_at) < utc_microseconds(row["opened_at"])):
                raise ValueError("FUTURES_EXIT_BEFORE_OPEN")
            qty = contract.quantity(row["quantity"])
            base = decimal_value(row["settlement_base_price"], "base futuro", positive=True)
            final_variation = contract.pnl(base, price, qty, side=row["side"])
            gross_realized = decimal_value(row["variation_realized"], "variación realizada") + final_variation
            net_realized = (gross_realized
                            - decimal_value(row["entry_cost"], "costo entrada", nonnegative=True)
                            - cost)
            reserve = decimal_value(
                _future_position_at(row, stamp, connection=connection)["collateral"],
                "garantía reservada", positive=True)
            terminal = "EXPIRY" if expiry else "CLOSE"
            self.future_event(
                contract, lifecycle_id=lifecycle_id, event_id=event_id,
                to_state=terminal, amount=str(reserve + final_variation - cost),
                occurred_at=stamp.isoformat(),
                detail={**(detail or {}), "exit_price": str(price), "final_variation": str(final_variation),
                        "gross_realized_pnl": str(gross_realized),
                        "net_realized_pnl": str(net_realized),
                        "margin_released": str(reserve), "exit_cost": str(cost),
                        "reason": str(reason), "book_at": source_at.isoformat(),
                        "price_kind": kind, "price_source": price_source,
                        "price_rule": price_rule, "paper_request_v1": request,
                        "real_routes_used": []},
                connection=connection,
                _financial_authority=_FUTURE_LOCKED_FINANCIAL_EVENT)
            connection.execute("""INSERT INTO paper_future_marks
              (event_id,lifecycle_id,mark_price,book_at,observed_at,
               is_settlement,unrealized_pnl,detail_json)
              VALUES(?,?,?,?,?,0,'0',?)
              ON CONFLICT(lifecycle_id,book_at,is_settlement) DO NOTHING""",
              (f"{event_id}:EXIT_MARK", str(lifecycle_id), str(price),
               source_at.isoformat(), stamp.isoformat(),
               json.dumps({"reason": str(reason)}, ensure_ascii=False, sort_keys=True)))
            connection.execute("""UPDATE paper_future_positions
              SET last_mark_price=?,unrealized_pnl='0',last_mark_at=?,last_book_at=?,
                  exit_cost=?,status='CLOSED',closed_at=?,close_reason=?,
                  variation_realized=?,metadata_json=?
              WHERE lifecycle_id=?""",
              (str(price), stamp.isoformat(), source_at.isoformat(), str(cost),
               stamp.isoformat(), str(reason), str(gross_realized),
               json.dumps({**json.loads(row["metadata_json"] or "{}"),
                           "realized_pnl": str(net_realized), "terminal_state": terminal},
                          ensure_ascii=False, sort_keys=True),
               str(lifecycle_id)))
            row = dict(connection.execute(
                "SELECT * FROM paper_future_positions WHERE lifecycle_id=?",
                (str(lifecycle_id),)).fetchone())
            row["realized_pnl"] = str(net_realized)
            result = _future_result(row, idempotent=False)
            if commit_evidence is not None:
                commit_evidence(connection, result)
            if runtime_book:
                _verify_runtime_future_quote_proof(
                    connection, event_id=event_id, lifecycle_id=lifecycle_id,
                    contract=contract, phase="CLOSE", price=price,
                    book_at=source_at, at=stamp)
        return result

    def active_future(self, symbol):
        with self.store.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM paper_future_positions WHERE symbol=? AND status='ACTIVE' ORDER BY opened_at",
                (str(symbol),)).fetchall()
        if len(rows) > 1:
            raise ValueError("FUTURES_MULTIPLE_ACTIVE_POSITIONS")
        return dict(rows[0]) if rows else None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def init_schema(store):
    with store.connect() as connection:
        connection.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS paper_family_lifecycle(
          lifecycle_id TEXT PRIMARY KEY,
          family TEXT NOT NULL,
          instrument TEXT NOT NULL,
          currency TEXT NOT NULL,
          state TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          ledger_total TEXT NOT NULL DEFAULT '0',
          metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS paper_family_lifecycle_events(
          event_id TEXT PRIMARY KEY,
          lifecycle_id TEXT NOT NULL,
          family TEXT NOT NULL,
          from_state TEXT,
          to_state TEXT NOT NULL,
          amount TEXT NOT NULL,
          occurred_at TEXT NOT NULL,
          detail_json TEXT NOT NULL,
          FOREIGN KEY(lifecycle_id) REFERENCES paper_family_lifecycle(lifecycle_id)
        );
        CREATE INDEX IF NOT EXISTS idx_paper_family_lifecycle_state
          ON paper_family_lifecycle(family,state,updated_at);
        CREATE INDEX IF NOT EXISTS idx_paper_family_events_family_lifecycle
          ON paper_family_lifecycle_events(family,lifecycle_id);
        -- Risk validates each native FCI history by lifecycle_id alone (also
        -- checking inconsistent family fields rather than hiding them). The
        -- family-leading index cannot efficiently serve that exact lookup.
        -- Keep all durable events and the original rowid ordering.
        CREATE INDEX IF NOT EXISTS idx_paper_family_events_lifecycle
          ON paper_family_lifecycle_events(lifecycle_id);
        CREATE INDEX IF NOT EXISTS idx_paper_family_lifecycle_currency
          ON paper_family_lifecycle(family,currency,lifecycle_id);
        CREATE TABLE IF NOT EXISTS paper_family_schema(
          schema_key TEXT PRIMARY KEY, version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS paper_future_positions(
          lifecycle_id TEXT PRIMARY KEY REFERENCES paper_family_lifecycle(lifecycle_id),
          symbol TEXT NOT NULL, currency TEXT NOT NULL, market TEXT NOT NULL,
          settlement TEXT NOT NULL, side TEXT NOT NULL CHECK(side='LONG'),
          quantity TEXT NOT NULL, cash_multiplier TEXT NOT NULL,
          entry_price TEXT NOT NULL, settlement_base_price TEXT NOT NULL,
          last_mark_price TEXT NOT NULL, margin_reserved TEXT NOT NULL,
          entry_cost TEXT NOT NULL, exit_cost TEXT NOT NULL,
          variation_realized TEXT NOT NULL, unrealized_pnl TEXT NOT NULL,
          opened_at TEXT NOT NULL, last_mark_at TEXT, last_book_at TEXT,
          expires_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('ACTIVE','CLOSED')),
          closed_at TEXT, close_reason TEXT, metadata_json TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_future_active_identity
          ON paper_future_positions(symbol,currency,market,settlement) WHERE status='ACTIVE';
        CREATE INDEX IF NOT EXISTS idx_future_positions_currency_clock
          ON paper_future_positions(currency,opened_at,lifecycle_id);
        CREATE TABLE IF NOT EXISTS paper_future_marks(
          event_id TEXT PRIMARY KEY,
          lifecycle_id TEXT NOT NULL REFERENCES paper_future_positions(lifecycle_id),
          mark_price TEXT NOT NULL, book_at TEXT NOT NULL, observed_at TEXT NOT NULL,
          is_settlement INTEGER NOT NULL CHECK(is_settlement IN (0,1)),
          unrealized_pnl TEXT NOT NULL, detail_json TEXT NOT NULL,
          UNIQUE(lifecycle_id,book_at,is_settlement));
        CREATE INDEX IF NOT EXISTS idx_future_marks_asof
          ON paper_future_marks(lifecycle_id,observed_at,book_at);
        INSERT OR REPLACE INTO paper_family_schema VALUES('FCI_FUTURES',1);
        COMMIT;
        """)
    store._paper_family_schema_ready = True


def ensure_initialized(store):
    """Bootstrap once; runtime children verify the parent's migration read-only."""
    if getattr(store, "_paper_family_schema_ready", False):
        return
    if os.getenv("POROTA_RUNTIME_SCHEMA_READY", "").strip() == "1":
        with store.connect() as connection:
            try:
                version = connection.execute(
                    "SELECT version FROM paper_family_schema WHERE schema_key='FCI_FUTURES'").fetchone()
                connection.execute("SELECT lifecycle_id FROM paper_future_positions LIMIT 0")
                connection.execute("SELECT event_id FROM paper_future_marks LIMIT 0")
            except __import__('sqlite3').OperationalError as exc:
                raise RuntimeError("FUTURES_PARENT_SCHEMA_REQUIRED") from exc
            if not version or version[0] != 1:
                raise RuntimeError("FUTURES_PARENT_SCHEMA_REQUIRED")
        store._paper_family_schema_ready = True
        return
    init_schema(store)


def apply_paper_event(store, *, lifecycle_id, event_id, family, instrument,
                      currency, to_state, amount="0", occurred_at=None,
                      detail=None, connection=None, _subscription_authority=None,
                      _admin_cancel_authority=None, _financial_authority=None):
    """Apply one idempotent PAPER transition or fail closed.

    A repeated event_id returns the original result without a second ledger
    mutation. No transition calls a broker or infers NAV/margin/settlement.
    """
    family = str(family or "").upper()
    to_state = str(to_state or "").upper()
    if family not in TRANSITIONS:
        raise ValueError("PAPER_LIFECYCLE_FAMILY_UNSUPPORTED")
    if (family == 'FUTUROS' and to_state == 'ADMIN_CANCEL'
            and _admin_cancel_authority is not _FUTURE_LOCKED_ADMIN_CANCEL):
        raise ValueError('FUTURES_ADMIN_DIRECT_TRANSITION_FORBIDDEN')
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            owned.execute("BEGIN IMMEDIATE")
            return apply_paper_event(
                store, lifecycle_id=lifecycle_id, event_id=event_id,
                family=family, instrument=instrument, currency=currency,
                to_state=to_state, amount=amount, occurred_at=occurred_at,
                detail=detail, connection=owned,
                _subscription_authority=_subscription_authority,
                _admin_cancel_authority=_admin_cancel_authority,
                _financial_authority=_financial_authority)
    existing_event = connection.execute(
        "SELECT * FROM paper_family_lifecycle_events WHERE event_id=?",
        (str(event_id),),
    ).fetchone()
    if (family in {"FCI", "FUTUROS"} and not existing_event and
            not (family == "FUTUROS" and to_state == "ADMIN_CANCEL" and
                 _admin_cancel_authority is _FUTURE_LOCKED_ADMIN_CANCEL)):
        from rc6_paper_runtime_safety import runtime_admission_context
        runtime_book, safety_error = runtime_admission_context(store, connection=connection)
        if safety_error:
            raise ValueError(safety_error)
        if runtime_book:
            if family == "FCI":
                if to_state in {"SUBSCRIBE", "SUBSCRIBE_REQUESTED"}:
                    if _subscription_authority is not _FCI_LOCKED_SUBSCRIPTION:
                        raise ValueError("FCI_DIRECT_RUNTIME_SUBSCRIPTION_BLOCKED")
                elif _financial_authority is not _FCI_LOCKED_SETTLEMENT:
                    raise ValueError(FCI_WRITER_AUTHORITY_ERROR)
            elif _financial_authority is not _FUTURE_LOCKED_FINANCIAL_EVENT:
                raise ValueError("FUTURES_DIRECT_RUNTIME_FINANCIAL_EVENT_FORBIDDEN")
    # Retrying an implicitly timestamped request reuses its original instant.
    # Supplying another explicit instant remains a conflicting intention.
    stamp = aware_datetime(occurred_at or (existing_event["occurred_at"]
                                         if existing_event else _now())).isoformat()
    currency = cash_currency(currency)
    delta = decimal_value(amount, "PAPER_LIFECYCLE_AMOUNT_INVALID")
    if detail is not None and not isinstance(detail, dict):
        raise ValueError("PAPER_LIFECYCLE_DETAIL_INVALID")
    if (family == "FUTUROS" and to_state in {"MARGIN_OK", "MARGIN_DEFICIT"}
            and (delta or "margin_accounting_v1" in (detail or {}))
            and _financial_authority is not _FUTURE_LOCKED_FINANCIAL_EVENT):
        raise ValueError("FUTURES_MARGIN_TRANSFER_REQUIRES_LOCKED_EXECUTOR")
    payload = _canonical_json(detail or {})
    current = connection.execute(
        "SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?",
        (str(lifecycle_id),),
    ).fetchone()
    if existing_event:
        row = dict(existing_event)
        original = connection.execute(
            "SELECT instrument,currency FROM paper_family_lifecycle WHERE lifecycle_id=?",
            (row["lifecycle_id"],)).fetchone()
        if not original:
            raise ValueError("PAPER_LIFECYCLE_EVENT_ID_COLLISION")
        requested = intent_fingerprint(
            lifecycle_id=lifecycle_id, family=family, instrument=instrument,
            currency=currency, to_state=to_state, amount=delta,
            occurred_at=stamp, detail=json.loads(payload))
        stored = intent_fingerprint(
            lifecycle_id=row["lifecycle_id"], family=row["family"],
            instrument=original["instrument"], currency=original["currency"],
            to_state=row["to_state"], amount=row["amount"],
            occurred_at=row["occurred_at"], detail=json.loads(row["detail_json"]))
        if requested != stored:
            raise ValueError("PAPER_LIFECYCLE_EVENT_ID_COLLISION")
        return {"idempotent": True, "state": row["to_state"],
                "real_routes_used": [], "paper_only": True}

    from_state = current["state"] if current else None
    if current and (current["family"] != family
                    or current["instrument"] != str(instrument)
                    or current["currency"] != str(currency).upper()):
        raise ValueError("PAPER_LIFECYCLE_IDENTITY_MISMATCH")
    if to_state not in TRANSITIONS[family].get(from_state, set()):
        raise ValueError(f"PAPER_LIFECYCLE_INVALID_TRANSITION:{from_state}->{to_state}")

    previous = decimal_value(current["ledger_total"], "PAPER_LIFECYCLE_AMOUNT_INVALID") if current else Decimal("0")
    if current and utc_microseconds(current["updated_at"]) > utc_microseconds(stamp):
        raise ValueError("PAPER_LIFECYCLE_CLOCK_ROLLBACK")
    total = previous + delta
    connection.execute("""INSERT INTO paper_family_lifecycle
      (lifecycle_id,family,instrument,currency,state,updated_at,ledger_total,metadata_json)
      VALUES(?,?,?,?,?,?,?,?)
      ON CONFLICT(lifecycle_id) DO UPDATE SET state=excluded.state,
        updated_at=excluded.updated_at,ledger_total=excluded.ledger_total,
        metadata_json=excluded.metadata_json""",
      (str(lifecycle_id), family, str(instrument), str(currency).upper(),
       to_state, stamp, str(total), payload))
    connection.execute("""INSERT INTO paper_family_lifecycle_events
      (event_id,lifecycle_id,family,from_state,to_state,amount,occurred_at,detail_json)
      VALUES(?,?,?,?,?,?,?,?)""",
      (str(event_id), str(lifecycle_id), family, from_state, to_state,
       str(delta), stamp, payload))
    return {"idempotent": False, "state": to_state, "ledger_total": str(total),
            "real_routes_used": [], "paper_only": True}


def lifecycle_state(store, lifecycle_id):
    ensure_initialized(store)
    with store.connect() as connection:
        row = connection.execute(
            "SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?",
            (str(lifecycle_id),),
        ).fetchone()
    return dict(row) if row else None


def _validate_future_contract(contract):
    if not isinstance(contract, InstrumentContract) or contract.family != "FUTUROS":
        raise ValueError("FUTURES_CONTRACT_REQUIRED")
    if contract.market != "A3":
        raise ValueError("FUTURES_A3_CONTRACT_REQUIRED")
    if contract.paper_margin_policy != "CONSERVATIVE_NOTIONAL_RATE":
        raise ValueError("FUTURES_PAPER_MARGIN_POLICY_REQUIRED")
    if contract.paper_margin_rate != Decimal("1"):
        raise ValueError("FUTURES_FULL_NOTIONAL_RESERVE_REQUIRED")
    from rc6_ppi_future_contract_policy import future_contract_terms
    terms = future_contract_terms(contract)
    if (not terms or contract.currency != "ARS" or contract.settlement != "INMEDIATA"
            or contract.cash_multiplier != Decimal("1000")
            or contract.quantity_step != Decimal("1")
            or contract.minimum_quantity != Decimal("1")
            or contract.initial_margin is not None
            or contract.underlying != terms["underlying"]
            or aware_datetime(contract.expires_at) != aware_datetime(terms["expires_at"])):
        raise ValueError("FUTURES_EXACT_STANDARD_DLR_REQUIRED")
    if (contract.price_tick is not None and (
            contract.price_tick != Decimal(terms["price_tick"])
            or contract.price_tick_source != terms["price_tick_source"]
            or (contract.price_tick_known_at is not None and
                aware_datetime(contract.price_tick_known_at) != aware_datetime(terms["price_tick_known_at"]))
            or contract.price_tick_effective_at is not None)):
        raise ValueError("FUTURES_STANDARD_DLR_PRICE_RULE_MISMATCH")


def _contract_snapshot(contract):
    """Preserve the exact decimal strings used by the quote receipt writer."""
    return {key: str(value) if isinstance(value, Decimal) else value
            for key, value in asdict(contract).items()}


def _contract_digest(contract):
    return hashlib.sha256(json.dumps(_contract_snapshot(contract), sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def future_position_contract(row):
    """Exit authority is the immutable, digest-checked contract captured at OPEN."""
    metadata = json.loads(row["metadata_json"])
    snapshot = metadata.get("financial_contract")
    if not isinstance(snapshot, dict):
        raise ValueError("FUTURES_DURABLE_CONTRACT_REQUIRED")
    # Validate exactly the bytes/fields captured at OPEN before adding defaults
    # introduced by a later dataclass version. No stored digest is rewritten.
    raw_digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True,
                                          separators=(",", ":")).encode()).hexdigest()
    if metadata.get("contract_snapshot_sha256") != raw_digest:
        raise ValueError("FUTURES_CONTRACT_SNAPSHOT_DIGEST_MISMATCH")
    from bs_instrument_contracts import contract_from_metadata
    contract = contract_from_metadata(row["symbol"], "FUTUROS", snapshot)
    _validate_future_contract(contract)
    if (contract.key != (row["symbol"], "FUTUROS", row["market"], row["currency"], row["settlement"])
            or contract.cash_multiplier != Decimal(row["cash_multiplier"])
            or aware_datetime(contract.expires_at) != aware_datetime(row["expires_at"])):
        raise ValueError("FUTURES_CONTRACT_POSITION_MISMATCH")
    return contract


def _future_row_matches_contract(row, contract):
    stored = future_position_contract(row)
    price_fields = {"price_tick", "price_tick_source", "price_tick_known_at", "price_tick_effective_at"}
    stored_terms = {key: value for key, value in _contract_snapshot(stored).items() if key not in price_fields}
    requested_terms = {key: value for key, value in _contract_snapshot(contract).items() if key not in price_fields}
    if stored_terms != requested_terms:
        raise ValueError("FUTURES_CONTRACT_POSITION_MISMATCH")
    _validate_future_contract(contract)
    observed = (row["symbol"], row["currency"], row["market"], row["settlement"],
                decimal_value(row["cash_multiplier"], "multiplicador", positive=True))
    expected = (contract.symbol, contract.currency, contract.market, contract.settlement,
                contract.cash_multiplier)
    if observed != expected:
        raise ValueError("FUTURES_CONTRACT_POSITION_MISMATCH")


def _future_result(row, *, idempotent):
    metadata = json.loads(row.get("metadata_json") or "{}") if row else {}
    return {
        "lifecycle_id": row.get("lifecycle_id") if row else None,
        "symbol": row.get("symbol") if row else None,
        "state": row.get("status") if row else None,
        "margin_reserved": row.get("margin_reserved") if row else None,
        "variation_realized": row.get("variation_realized") if row else None,
        "unrealized_pnl": row.get("unrealized_pnl") if row else None,
        "realized_pnl": metadata.get("realized_pnl"),
        "idempotent": bool(idempotent),
        "paper_only": True,
        "real_routes_used": [],
    }


def _projection_runtime_context(store, connection):
    """Recognize the on-disk book even for the A207 admin connection API.

    The administrative reconciler intentionally passes ``store=None`` while
    owning its externally verified SQLite transaction; the attached ``main``
    database path must still be checked rather than assumed to be synthetic.
    """
    from rc6_paper_runtime_safety import runtime_admission_context
    if store is None:
        attached = connection.execute("PRAGMA database_list").fetchall()
        file_path = next((row[2] for row in attached if row[1] == "main"), "")
        if not file_path:
            return False, ""
        store = SimpleNamespace(path=file_path)
    return runtime_admission_context(store)


def _future_margin_transfer(connection, event, amount, collateral, variation, contract, quantity):
    detail = _projection_json(event["detail_json"])
    accounting = detail.get("margin_accounting_v1")
    if accounting is None:
        # Legacy signals carried no cash and did not change the opening reserve.
        if amount:
            raise ValueError("FUTURES_RUNTIME_MARGIN_STATE_CASH_INVALID")
        return collateral
    if not isinstance(accounting, dict) or variation is None or contract is None or collateral is None:
        raise ValueError("FUTURES_MARGIN_TRANSFER_UNRECONCILED")
    variation_id = variation["event_id"]
    mark = connection.execute("""SELECT mark_price,observed_at FROM paper_future_marks
        WHERE event_id=? AND lifecycle_id=? AND is_settlement=1""",
        (variation_id, event["lifecycle_id"])).fetchone()
    if (not mark or event["event_id"] != f"{variation_id}:MARGIN"
            or accounting.get("variation_event_id") != variation_id
            or utc_microseconds(event["occurred_at"]) != utc_microseconds(variation["occurred_at"])
            or utc_microseconds(event["occurred_at"]) != utc_microseconds(mark[1])):
        raise ValueError("FUTURES_MARGIN_TRANSFER_UNRECONCILED")
    required = contract.cash_required(mark[0], quantity)
    delta = required - collateral
    available = accounting.get("cash_available_after_variation")
    available = decimal_value(available, "caja PAPER libre") if available is not None else None
    expected = required if delta <= 0 or (available is not None and available >= delta) else collateral
    deficit = required - expected
    if (decimal_value(accounting.get("collateral_before"), "garantía previa") != collateral
            or decimal_value(accounting.get("required"), "garantía requerida") != required
            or decimal_value(detail.get("collateral_after_variation"), "garantía posterior") != expected
            or decimal_value(detail.get("margin_deficit"), "déficit de garantía") != deficit
            or event["to_state"] != ("MARGIN_DEFICIT" if deficit else "MARGIN_OK")
            or amount != collateral - expected):
        raise ValueError("FUTURES_MARGIN_TRANSFER_UNRECONCILED")
    return expected


def _validate_runtime_future_cash_event(connection, row, amount, *, collateral=None):
    """Refuse historical runtime buying power without matching financial rows.

    Every monetary amount is derived from the immutable OPEN reserve, posted
    settlement mark or terminal position. This is a conservative consistency
    check, not a representation that SQLite evidence authenticates A3/PPI.
    """
    state = row["to_state"]
    if row.get("position_id") is None:
        raise ValueError("FUTURES_RUNTIME_ORPHAN_CASH_EVENT")
    if utc_microseconds(row["occurred_at"]) < utc_microseconds(row["opened_at"]):
        raise ValueError("FUTURES_RUNTIME_FINANCIAL_EVENT_BEFORE_OPEN")
    if ((row["symbol"], row["currency"]) !=
            (row["lifecycle_instrument"], row["lifecycle_currency"])):
        raise ValueError("FUTURES_RUNTIME_POSITION_IDENTITY_MISMATCH")
    reserve = decimal_value(row["margin_reserved"], "garantía", positive=True)
    entry_fee = decimal_value(row["entry_cost"], "costo entrada", nonnegative=True)
    if state == "OPEN":
        if amount or utc_microseconds(row["opened_at"]) != utc_microseconds(row["occurred_at"]):
            raise ValueError("FUTURES_RUNTIME_OPEN_CASH_EVENT_INVALID")
        return
    if state == "MARGIN_RESERVED":
        if (amount != -(reserve + entry_fee)
                or utc_microseconds(row["occurred_at"]) != utc_microseconds(row["opened_at"])):
            raise ValueError("FUTURES_RUNTIME_MARGIN_CASH_MISMATCH")
        return
    if state in {"MARGIN_OK", "MARGIN_DEFICIT"}:
        # The ordered cash projection reconciles the linked transfer.
        return
    try:
        detail = json.loads(row["detail_json"])
        if not isinstance(detail, dict):
            raise ValueError("detail must be a dictionary")
    except (TypeError, ValueError) as exc:
        raise ValueError("FUTURES_RUNTIME_FINANCIAL_DETAIL_UNVERIFIED") from exc
    if state == "ADMIN_CANCEL":
        metadata = json.loads(row["metadata_json"] or "{}")
        # Exactly three events are admissible; a fourth row proves overflow
        # without hydrating the rest of an already-invalid immutable history.
        history = connection.execute("""SELECT from_state,to_state,amount,event_id,occurred_at
            FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT 4""",
            (row["lifecycle_id"],)).fetchall()
        ledger = connection.execute("""SELECT state,ledger_total FROM paper_family_lifecycle
            WHERE lifecycle_id=?""", (row["lifecycle_id"],)).fetchone()
        if (row["status"] != "CLOSED"
                or row["close_reason"] != FUTURE_ADMIN_CANCEL_REASON
                or metadata.get("terminal_state") != "ADMIN_CANCEL"
                or metadata.get("admin_cancel_event_id") != row["event_id"]
                or metadata.get("admin_cancel_authority") != FUTURE_ADMIN_CANCEL_AUTHORITY_A207
                or detail.get("authority") != FUTURE_ADMIN_CANCEL_AUTHORITY_A207
                or detail.get("reason") != FUTURE_ADMIN_CANCEL_REASON
                or detail.get("no_exit_price_or_pnl") is not True
                or detail.get("real_routes_used") != []
                or decimal_value(detail.get("cash_reversal"), "reversal", positive=True)
                   != reserve + entry_fee
                or decimal_value(detail.get("margin_released"), "garantía recuperada", positive=True)
                   != reserve
                or decimal_value(detail.get("entry_fee_reversed"), "fee recuperado", nonnegative=True)
                   != entry_fee
                or amount != reserve + entry_fee
                or len(history) != 3
                or history[0][0] is not None or history[0][1] != "OPEN"
                or decimal_value(history[0][2], "apertura") != 0
                or history[1][0] != "OPEN" or history[1][1] != "MARGIN_RESERVED"
                or decimal_value(history[1][2], "reserva") != -(reserve + entry_fee)
                or history[2][0] != "MARGIN_RESERVED" or history[2][1] != "ADMIN_CANCEL"
                or history[2][3] != row["event_id"]
                or utc_microseconds(history[0][4]) != utc_microseconds(row["opened_at"])
                or utc_microseconds(history[1][4]) != utc_microseconds(row["opened_at"])
                or utc_microseconds(history[2][4]) < utc_microseconds(history[1][4])
                or ledger is None or ledger[0] != "ADMIN_CANCEL"
                or decimal_value(ledger[1], "balance reversado") != 0):
            raise ValueError("FUTURES_RUNTIME_ADMIN_REVERSAL_UNRECONCILED")
        return
    if state not in {"DAILY_VARIATION", "CLOSE", "EXPIRY"}:
        raise ValueError("FUTURES_RUNTIME_CASH_EVENT_STATE_UNVERIFIED")
    contract = future_position_contract(row)
    qty = contract.quantity(row["quantity"])
    if state == "DAILY_VARIATION":
        mark = connection.execute("""SELECT lifecycle_id,mark_price,book_at,observed_at,
            is_settlement,rowid FROM paper_future_marks WHERE event_id=?""",
            (row["event_id"],)).fetchone()
        if not mark or mark[0] != row["lifecycle_id"] or mark[4] != 1:
            raise ValueError("FUTURES_RUNTIME_VARIATION_MARK_MISSING")
        previous = connection.execute("""SELECT mark_price FROM paper_future_marks
            WHERE lifecycle_id=? AND is_settlement=1 AND
                (rc6_instant_us(observed_at)<rc6_instant_us(?) OR
                 (rc6_instant_us(observed_at)=rc6_instant_us(?) AND rowid<?))
            ORDER BY rc6_instant_us(observed_at) DESC,rowid DESC LIMIT 1""",
            (row["lifecycle_id"], mark[3], mark[3], mark[5])).fetchone()
        base = previous[0] if previous else row["entry_price"]
        expected = contract.pnl(base, mark[1], qty)
        if (amount != expected
                or utc_microseconds(row["occurred_at"]) != utc_microseconds(mark[3])
                or utc_microseconds(detail.get("book_at")) != utc_microseconds(mark[2])
                or decimal_value(detail.get("settlement_price"), "precio variación", positive=True)
                   != decimal_value(mark[1], "precio marca", positive=True)
                or decimal_value(detail.get("variation_pnl"), "variación") != expected):
            raise ValueError("FUTURES_RUNTIME_VARIATION_CASH_UNRECONCILED")
        _verify_runtime_future_quote_proof(
            connection, event_id=row["event_id"], lifecycle_id=row["lifecycle_id"],
            contract=contract, phase="MARK", price=decimal_value(mark[1], "marca", positive=True),
            book_at=mark[2], at=row["occurred_at"])
        return
    # CLOSE/EXPIRY: a real terminal row, explicit fill and same-book mark are
    # required. Exit cash is exactly reserved collateral + PnL - exit cost;
    # never use a caller-provided positive ledger amount as its own proof.
    if collateral is not None:
        reserve = collateral
    metadata = json.loads(row["metadata_json"] or "{}")
    try:
        exit_price = decimal_value(detail.get("exit_price"), "precio salida", positive=True)
        exit_fee = decimal_value(detail.get("exit_cost"), "costo salida", nonnegative=True)
        variation = contract.pnl(row["settlement_base_price"], exit_price, qty)
        book_at = detail.get("book_at")
        if utc_microseconds(book_at) is None:
            raise ValueError("no book instant")
    except (ValueError, TypeError) as exc:
        raise ValueError("FUTURES_RUNTIME_TERMINAL_DETAIL_UNVERIFIED") from exc
    source_mark = connection.execute("""SELECT mark_price FROM paper_future_marks
        WHERE lifecycle_id=? AND rc6_instant_us(book_at)=? AND
              rc6_instant_us(observed_at)<=? AND is_settlement=0 LIMIT 1""",
        (row["lifecycle_id"], utc_microseconds(book_at),
         utc_microseconds(row["occurred_at"]))).fetchone()
    terminals = connection.execute("""SELECT COUNT(*) FROM paper_family_lifecycle_events
        WHERE lifecycle_id=? AND to_state IN ('CLOSE','EXPIRY','ADMIN_CANCEL')""",
        (row["lifecycle_id"],)).fetchone()[0]
    if (row["status"] != "CLOSED" or metadata.get("terminal_state") != state
            or row["close_reason"] != detail.get("reason")
            or utc_microseconds(row["closed_at"]) != utc_microseconds(row["occurred_at"])
            or not source_mark or terminals != 1
            or decimal_value(source_mark[0], "book de cierre", positive=True) < exit_price
            or decimal_value(row["last_mark_price"], "última marca", positive=True) != exit_price
            or decimal_value(row["exit_cost"], "costo salida", nonnegative=True) != exit_fee
            or decimal_value(row["variation_realized"], "PnL bruto") !=
               decimal_value(detail.get("gross_realized_pnl"), "PnL bruto detalle")
            or decimal_value(detail.get("final_variation"), "PnL final") != variation
            or decimal_value(detail.get("margin_released"), "garantía devuelta") != reserve
            or amount != reserve + variation - exit_fee):
        raise ValueError("FUTURES_RUNTIME_TERMINAL_CASH_UNRECONCILED")
    _verify_runtime_future_quote_proof(
        connection, event_id=row["event_id"], lifecycle_id=row["lifecycle_id"],
        contract=contract, phase="CLOSE", price=exit_price,
        book_at=book_at, at=row["occurred_at"])


def future_cash_effect(store, currency, at, *, connection=None, exclusive=False):
    """Cash movement only: collateral reserve/release, variation and fees."""
    point = aware_datetime(at)
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            return future_cash_effect(store, currency, point, connection=owned, exclusive=exclusive)
    required = {"paper_family_lifecycle_events", "paper_family_lifecycle"}
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND "
        "name IN ('paper_family_lifecycle_events','paper_family_lifecycle')")}
    if not required.issubset(tables):
        raise RuntimeError("FUTURES_PARENT_SCHEMA_REQUIRED")
    register_exact_time_sql(connection)
    operator = "<" if exclusive else "<="
    runtime_book, safety_error = _projection_runtime_context(store, connection)
    if safety_error:
        raise ValueError(safety_error)
    rows = connection.execute("""SELECT e.event_id,e.lifecycle_id,e.to_state,e.amount,
        e.family AS event_family,
        e.occurred_at,e.detail_json,l.instrument AS lifecycle_instrument,
        l.currency AS lifecycle_currency,p.lifecycle_id AS position_id,p.*
      FROM paper_family_lifecycle_events e
      JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id
      LEFT JOIN paper_future_positions p ON p.lifecycle_id=e.lifecycle_id
      WHERE l.family='FUTUROS' AND l.currency=?
        AND rc6_instant_us(e.occurred_at)""" + operator + """?
      ORDER BY e.lifecycle_id,rc6_instant_us(e.occurred_at),e.rowid""",
      (cash_currency(currency), utc_microseconds(point)))
    names = [column[0] for column in rows.description]
    total = Decimal("0")
    records = (dict(zip(names, values)) for values in rows)
    for _, history in groupby(records, key=lambda values: values["lifecycle_id"]):
        collateral = variation = contract = None
        opened = False
        for record in history:
            # Select by the root family, then verify every visible event.
            # Filtering the event family in SQL hides corrupt cash movements.
            if record["event_family"] != "FUTUROS":
                raise ValueError("FUTURES_RUNTIME_EVENT_FAMILY_MISMATCH")
            cash = decimal_value(record["amount"], "flujo futuro")
            state = record["to_state"]
            if runtime_book:
                _validate_runtime_future_cash_event(connection, record, cash, collateral=collateral)
            if state == "OPEN":
                opened = True
            elif state == "MARGIN_RESERVED" and record["position_id"] is not None:
                collateral = decimal_value(record["margin_reserved"], "garantía inicial", positive=True)
            elif state == "DAILY_VARIATION":
                variation = record
            elif state in {"MARGIN_OK", "MARGIN_DEFICIT"}:
                if contract is None and record["position_id"] is not None:
                    contract = future_position_contract(record)
                collateral = _future_margin_transfer(
                    connection, record, cash, collateral, variation, contract, record["quantity"])
            total += cash
        if runtime_book and (not opened or collateral is None):
            raise ValueError("FUTURES_RUNTIME_RESERVE_EVENT_REQUIRED")
    return total


FUTURE_ADMIN_CANCEL_AUTHORITY_A207 = 'ISSUE773_A207_PAPER_ACCOUNTING_REVERSAL_20261030'
FUTURE_ADMIN_CANCEL_REASON = 'ADMIN_CANCEL_NO_MARKET_EXECUTION'


def plan_open_future_admin(connection, lifecycle_id, at):
    """Check the *individual* immutable OPEN and MARGIN funding events.

    Matching only the aggregate cash can accept a malicious positive OPEN
    event plus an offsetting margin event. Neither a non-PAPER transition nor
    a broker-routed detail may become administrative buying power.
    """
    at = aware_datetime(at)
    row = connection.execute('SELECT * FROM paper_future_positions WHERE lifecycle_id=?',
                             (str(lifecycle_id),)).fetchone()
    if row is None or row['status'] != 'ACTIVE':
        raise ValueError('FUTURES_ADMIN_ACTIVE_POSITION_REQUIRED')
    contract = future_position_contract(row)
    # Exactly two events are admissible; keep the third as an overflow witness.
    events = connection.execute('''SELECT * FROM paper_family_lifecycle_events
        WHERE lifecycle_id=? ORDER BY rowid LIMIT 3''', (str(lifecycle_id),)).fetchall()
    parent = connection.execute('''SELECT * FROM paper_family_lifecycle
        WHERE lifecycle_id=?''', (str(lifecycle_id),)).fetchone()
    if not parent or parent['family'] != 'FUTUROS' or (
            parent['instrument'], parent['currency']) != (row['symbol'], row['currency']):
        raise ValueError('FUTURES_ADMIN_LIFECYCLE_IDENTITY_INVALID')
    if (parent['state'] != 'MARGIN_RESERVED'
            or utc_microseconds(at) < max(utc_microseconds(row['opened_at']),
                                           utc_microseconds(parent['updated_at']),
                                           utc_microseconds(row['last_mark_at']))):
        raise ValueError('FUTURES_ADMIN_INVALID_STATE_OR_CLOCK')
    if connection.execute('''SELECT 1 FROM paper_future_marks
            WHERE lifecycle_id=? AND is_settlement=1 LIMIT 1''',
            (str(lifecycle_id),)).fetchone():
        raise ValueError('FUTURES_ADMIN_OFFICIAL_OR_SETTLEMENT_MARK_PRESENT')
    if (len(events) != 2 or events[0]['from_state'] is not None
            or events[0]['to_state'] != 'OPEN'
            or events[1]['from_state'] != 'OPEN'
            or events[1]['to_state'] != 'MARGIN_RESERVED'
            or any(e['family'] != 'FUTUROS' for e in events)):
        raise ValueError('FUTURES_ADMIN_OPEN_RESERVE_EVENTS_INVALID')
    booked = decimal_value(parent['ledger_total'], 'ledger futuro')
    reserve = decimal_value(row['margin_reserved'], 'garantía', positive=True)
    fee = decimal_value(row['entry_cost'], 'costo futuro', nonnegative=True)
    if (decimal_value(events[0]['amount'], 'OPEN_AMOUNT') != 0
            or decimal_value(events[1]['amount'], 'MARGIN_AMOUNT') != -(reserve + fee)
            or booked != -(reserve + fee)
            or decimal_value(row['variation_realized'], 'variación futuro') != 0):
        raise ValueError('FUTURES_ADMIN_MARGIN_RECONCILIATION_REQUIRED')
    try:
        opening = json.loads(events[0]['detail_json'])
        margin = json.loads(events[1]['detail_json'])
        metadata = json.loads(row['metadata_json'])
    except (ValueError, TypeError) as exc:
        raise ValueError('FUTURES_ADMIN_ORIGINAL_DETAIL_INVALID') from exc
    if not all(isinstance(obj, dict) for obj in (opening, margin, metadata)):
        raise ValueError('FUTURES_ADMIN_ORIGINAL_DETAIL_INVALID')
    original = {key: value for key, value in margin.items() if key != 'cash_effect'}
    if (opening != original or
            any(opening.get(key) != value for key, value in (
                ('mode','PRODUCTION_PAPER'), ('execution','SIMULATION'),
                ('side','LONG'), ('real_routes_used',[]), ('price_kind','FILL'))) or
            opening.get('cash_multiplier') != row['cash_multiplier'] or
            opening.get('quantity') != row['quantity'] or
            opening.get('margin_reserved') != row['margin_reserved'] or
            opening.get('entry_cost') != row['entry_cost'] or
            opening.get('entry_price') != row['entry_price'] or
            decimal_value(margin.get('cash_effect'), 'MARGIN_CASH_EFFECT') != -(reserve + fee) or
            any(metadata.get(key) != value for key, value in opening.items()
                if key not in {'metadata_source'}) or
            opening.get('financial_contract') is None or
            opening.get('contract_snapshot_sha256') != _contract_digest(contract)):
        raise ValueError('FUTURES_ADMIN_ORIGINAL_ROUTE_OR_TERMS_INVALID')
    return contract, booked, reserve, fee, metadata


def cancel_open_future_admin(connection, lifecycle_id, at, authority):
    """Void one *unsettled* PAPER future under the caller's exclusive TX.

    All previously booked PAPER cash events are exactly compensated by one
    append-only event. No synthetic exit price, exchange settlement or PnL is
    invented. The caller must have independently stopped the owned runtime,
    pinned the full book fingerprint and validated an owner authority receipt.
    """
    if authority != FUTURE_ADMIN_CANCEL_AUTHORITY_A207 or not connection.in_transaction:
        raise ValueError('FUTURES_ADMIN_AUTHORITY_OR_TRANSACTION_REQUIRED')
    at = aware_datetime(at)
    contract, booked, reserve, fee, metadata = plan_open_future_admin(
        connection, lifecycle_id, at)
    event_id = 'A207-FUTURE-' + hashlib.sha256(
        (str(lifecycle_id) + '|' + authority).encode()).hexdigest()
    detail = {'authority': authority, 'reason': FUTURE_ADMIN_CANCEL_REASON,
              'cash_reversal': str(-booked), 'margin_released': str(reserve),
              'entry_fee_reversed': str(fee), 'real_routes_used': [],
              'no_exit_price_or_pnl': True}
    apply_paper_event(None, lifecycle_id=lifecycle_id, event_id=event_id,
                      family='FUTUROS', instrument=contract.symbol, currency=contract.currency,
                      to_state='ADMIN_CANCEL', amount=str(-booked),
                      occurred_at=at.isoformat(), detail=detail, connection=connection,
                      _admin_cancel_authority=_FUTURE_LOCKED_ADMIN_CANCEL)
    connection.execute('''UPDATE paper_future_positions SET
        status='CLOSED',closed_at=?,close_reason=?,exit_cost='0',
        variation_realized='0',unrealized_pnl='0',metadata_json=?
        WHERE lifecycle_id=? AND status='ACTIVE' ''',
        (at.isoformat(), FUTURE_ADMIN_CANCEL_REASON,
         _canonical_json({**metadata, 'terminal_state': 'ADMIN_CANCEL',
                          'realized_pnl': '0', 'admin_cancel_event_id': event_id,
                          'admin_cancel_authority': authority}), str(lifecycle_id)))
    # Decimal preserves the original monetary scale: -105.00 + 105.00 is
    # numerically zero but serializes as '0.00', not the literal string '0'.
    # Compare the exact value without discarding significant ledger evidence.
    recorded_total = connection.execute(
        'SELECT ledger_total FROM paper_family_lifecycle WHERE lifecycle_id=?',
        (str(lifecycle_id),)).fetchone()
    if (recorded_total is None or
            decimal_value(recorded_total[0], 'saldo futuro') != Decimal('0')):
        raise ValueError('FUTURES_ADMIN_CASH_NOT_NEUTRAL')
    return {'status': 'CLOSED', 'cancel_event_id': event_id,
            'cash_reversal': str(-booked), 'real_routes_used': []}


def _verify_fund_redemption_cash(connection, row, amount):
    from rc6_fund_source_quarantine import verify_settlement_attestation

    try:
        detail = json.loads(row["detail_json"])
        if detail.get("schema") == "rc6.fci.native-paper-event.v2":
            from rc6_fund_paper_runtime import validate_native_lifecycle
            native = validate_native_lifecycle(connection, row["lifecycle_id"], row["occurred_at"])
            if native["state"] != "REDEEMED" or native["paid"] + native["realized"] != amount:
                raise ValueError("FCI_NATIVE_REDEMPTION_CASH_INVALID")
            return
        proof = detail.get("fci_cash_attestation")
        claims = verify_settlement_attestation(proof,
                                               at=row["occurred_at"])
        opening = connection.execute("""SELECT detail_json FROM paper_family_lifecycle_events
            WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'""",
            (row["lifecycle_id"],)).fetchone()
        terms = json.loads(opening["detail_json"])["fund_terms"]
        identity = [row["instrument"], "FCI", terms["market"], row["currency"], terms["settlement"]]
        receipt_hash = claims["receipt_hashes"][row["event_id"]]
        if (claims["lifecycle_id"] != row["lifecycle_id"] or claims["identity"] != identity
                or claims["transitions"][-1] != [row["event_id"], "REDEEMED"]
                or receipt_hash != detail.get("fci_receipt_sha256")
                or hashlib.sha256(_canonical_json(proof).encode("utf-8")).hexdigest()
                   != detail.get("fci_attestation_sha256")
                or decimal_value(claims["payout_ars"], "FCI_SETTLEMENT_PAYOUT", positive=True) != amount):
            raise ValueError("FCI_SETTLEMENT_PAYOUT_MISMATCH")
    except (IndexError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("FCI_RUNTIME_REDEMPTION_SOURCE_UNVERIFIED") from exc


def fund_cash_effect(store, currency, at, *, connection=None, exclusive=False):
    """FCI cash committed on request and released only on recorded redemption.

    NAV application changes fund units/value, not settled cash. The legacy
    lifecycle permits nonzero NAV events; counting its ledger_total as cash
    would manufacture buying power. This projection uses immutable events and
    preserves exact currency and event-time boundaries.
    """
    point = aware_datetime(at)
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            return fund_cash_effect(store, currency, point, connection=owned,
                                    exclusive=exclusive)
    register_exact_time_sql(connection)
    operator = "<" if exclusive else "<="
    runtime_book, safety_error = _projection_runtime_context(store, connection)
    if safety_error:
        raise ValueError(safety_error)
    rows = connection.execute("""SELECT e.*,l.instrument,l.currency FROM paper_family_lifecycle_events e
      JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id
      WHERE e.family='FCI' AND l.family='FCI' AND l.currency=?
        AND e.to_state IN ('SUBSCRIBE_REQUESTED','SUBSCRIBE','REDEEMED')
        AND rc6_instant_us(e.occurred_at)""" + operator + "?",
      (cash_currency(currency), utc_microseconds(point)))
    total = Decimal("0")
    for row in rows:
        state = row["to_state"]
        amount = decimal_value(row["amount"], "flujo FCI")
        if ((state in {"SUBSCRIBE_REQUESTED", "SUBSCRIBE"} and amount > 0)
                or (state == "REDEEMED" and amount < 0)):
            raise ValueError("FCI_CASH_EVENT_DIRECTION_INVALID")
        if runtime_book and state == "REDEEMED" and amount > 0:
            _verify_fund_redemption_cash(connection, row, amount)
        total += amount
    return total


def _fund_allocation_value(opening, nav_event, allocation_event, paid):
    """Read only the exact NAV and units certified in the allocation history."""
    nav_detail = json.loads(nav_event["detail_json"])
    allocation_detail = json.loads(allocation_event["detail_json"])
    if not all("fci_receipt_v1" in detail for detail in (nav_detail, allocation_detail)):
        return None
    terms = json.loads(opening["detail_json"])["fund_terms"]
    identity = [opening["instrument"], "FCI", terms["market"],
                opening["currency"], terms["settlement"]]
    class_digest = nav_detail["fci_receipt_attestation"]["claims"]["class_evidence_sha256"]
    nav, allocation = (
        _verified_prior_fund_receipt({**dict(event), "detail": detail},
                                     identity=identity, class_evidence_sha256=class_digest)
        for event, detail in ((nav_event, nav_detail), (allocation_event, allocation_detail))
    )
    nav_at = aware_datetime(nav.nav_effective_at)
    for event, receipt, source in (
        (nav_event, nav, "FUND_ADMINISTRATOR_NAV"),
        (allocation_event, allocation, "BROKER_FUND_ALLOCATION"),
    ):
        if (receipt.event_id != event["event_id"] or receipt.kind != event["to_state"]
                or receipt.currency != opening["currency"]
                or receipt.class_key != opening["instrument"] or receipt.source_kind != source
                or not aware_datetime(opening["occurred_at"]) <= nav_at <= aware_datetime(receipt.source_at)
                <= aware_datetime(receipt.recorded_at) <= aware_datetime(event["occurred_at"])):
            raise ValueError("FCI_ALLOCATION_RECEIPT_MISMATCH")
    units = decimal_value(allocation.units, "FCI cuotas", positive=True)
    price = decimal_value(nav.nav_per_unit, "FCI NAV", positive=True)
    value = units * price
    if (allocation.nav_reference != nav.source_reference
            or aware_datetime(allocation.nav_effective_at) != nav_at
            or decimal_value(allocation.nav_per_unit, "FCI NAV asignado", positive=True) != price
            or decimal_value(allocation.cash_amount, "FCI suscripción", positive=True) != paid
            or value + decimal_value(allocation.explicit_fee, "FCI comisión", nonnegative=True) != paid):
        raise ValueError("FCI_ALLOCATION_VALUE_MISMATCH")
    return value, nav_at


def fund_redemption_prior_net(connection, lifecycle_id, start):
    """Native fund P&L already in the opening equity of the payment day.

    An intraday mark may precede the payment. Use only the immutable prefix
    strictly before local midnight, just as the daily equity baseline does.
    A pending subscription and the legacy principal model contribute no mark.
    """
    from rc6_fund_paper_runtime import NATIVE_SCHEMA, validate_native_lifecycle

    opened = connection.execute("""SELECT occurred_at,detail_json FROM paper_family_lifecycle_events
        WHERE family='FCI' AND lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'""",
        (lifecycle_id,)).fetchone()
    if not opened:
        raise ValueError("FCI_RISK_OPENING_INVALID")
    if (aware_datetime(opened[0]) >= start
            or json.loads(opened[1]).get("fci_entry_v1", {}).get("schema") != NATIVE_SCHEMA):
        return Decimal(0)
    prior = validate_native_lifecycle(connection, lifecycle_id, start - timedelta(microseconds=1))
    if prior["state"] == "REDEEMED":
        raise ValueError("FCI_NATIVE_REDEMPTION_SEQUENCE_INVALID")
    return prior["value"] - prior["paid"]


def fund_admission_position_count(at, *, connection):
    """Global FCI position count at the exact cutoff, until actual payout.

    Pure SELECT; callers supply a connection with rc6_instant_us registered.
    """
    # A missing opening event is not a free slot: FCI's previously
    # current-parent count would have reserved it. Fail closed on an
    # orphan rather than changing its financial meaning during projection.
    if connection.execute("""
        SELECT 1 FROM paper_family_lifecycle l
        WHERE l.family='FCI' AND NOT EXISTS (
            SELECT 1 FROM paper_family_lifecycle_events e
            WHERE e.family='FCI' AND e.lifecycle_id=l.lifecycle_id
              AND e.from_state IS NULL
              AND e.to_state IN ('SUBSCRIBE_REQUESTED','SUBSCRIBE')
        ) LIMIT 1
    """).fetchone():
        raise ValueError("FCI_POSITION_LEDGER_UNVERIFIED")
    return connection.execute("""
        SELECT count(*) FROM (
            SELECT lifecycle_id FROM paper_family_lifecycle_events
            WHERE family='FCI' AND rc6_instant_us(occurred_at)<=?
            GROUP BY lifecycle_id HAVING max(to_state='REDEEMED')=0
        )""", (utc_microseconds(at),)).fetchone()[0]


def fund_risk_snapshot(store, currency, at, *, connection=None, exclusive=False, redemption_start=None):
    """FCI assets and PnL as known at the cutoff, without re-crediting cash."""
    point = aware_datetime(at)
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            return fund_risk_snapshot(store, currency, point, connection=owned, exclusive=exclusive,
                                      redemption_start=redemption_start)
    register_exact_time_sql(connection)
    runtime_book, safety_error = _projection_runtime_context(store, connection)
    if safety_error:
        raise ValueError(safety_error)
    comparison = "<" if exclusive else "<="
    rows = connection.execute("""SELECT e.*,l.instrument,l.currency
        FROM paper_family_lifecycle_events e
        JOIN paper_family_lifecycle l ON l.lifecycle_id=e.lifecycle_id
        WHERE e.family='FCI' AND l.family='FCI' AND l.currency=?
          AND rc6_instant_us(e.occurred_at)""" + comparison + """?
        ORDER BY e.lifecycle_id,rc6_instant_us(e.occurred_at),e.rowid""",
        (cash_currency(currency), utc_microseconds(point)))
    amounts = dict.fromkeys(("cash_effect", "committed", "exposure", "redeeming", "realized", "unrealized"),
                            Decimal("0"))
    if redemption_start is not None:
        amounts["redeemed_prior_net"] = Decimal(0)
    stale = unpriced = False
    for _, history in groupby(rows, key=lambda row: row["lifecycle_id"]):
        events = list(history)
        opening, latest = events[0], events[-1]
        paid = -decimal_value(opening["amount"], "FCI importe comprometido")
        state = latest["to_state"]
        if opening["to_state"] not in {"SUBSCRIBE_REQUESTED", "SUBSCRIBE"} or paid < 0:
            raise ValueError("FCI_RISK_OPENING_INVALID")
        if json.loads(opening["detail_json"]).get("fci_entry_v1", {}).get("schema") == "rc6.fci.native-paper-entry.v2":
            from rc6_fund_paper_runtime import validate_native_lifecycle
            from rc6_fund_nav_history import business_date
            native = validate_native_lifecycle(connection, opening["lifecycle_id"], latest["occurred_at"])
            amounts["cash_effect"] -= paid
            if native["state"] == "REDEEMED":
                payout = decimal_value(latest["amount"], "FCI rescate", positive=True)
                amounts["cash_effect"] += payout
                amounts["realized"] += native["realized"]
                if redemption_start is not None and aware_datetime(latest["occurred_at"]) >= redemption_start:
                    amounts["redeemed_prior_net"] += fund_redemption_prior_net(
                        connection, opening["lifecycle_id"], redemption_start)
            elif native["state"] in {"SETTLED", "NAV_MARKED", "REDEEM_REQUESTED"}:
                value = native["value"]
                amounts["redeeming" if native["state"] == "REDEEM_REQUESTED" else "exposure"] += value
                amounts["unrealized"] += value - paid
                day = point.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date()
                stale |= native["mark"]["valuation_date"] < business_date(day, -1).isoformat()
            else:
                amounts["committed"] += paid
            continue
        amounts["cash_effect"] -= paid
        if state == "REDEEMED":
            payout = decimal_value(latest["amount"], "FCI rescate", nonnegative=True)
            if runtime_book:
                _verify_fund_redemption_cash(connection, latest, payout)
            amounts["cash_effect"] += payout
            amounts["realized"] += payout - paid
        elif state in {"SETTLED", "REDEEM_REQUESTED"}:
            by_state = {event["to_state"]: event for event in events}
            try:
                allocation = _fund_allocation_value(opening, by_state["NAV_APPLIED"],
                                                    by_state["SETTLED"], paid)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                allocation = None
            if allocation is None:
                value, unpriced, stale = paid, True, True
            else:
                value, nav_at = allocation
                tz = ZoneInfo("America/Argentina/Buenos_Aires")
                nav_day = nav_at.astimezone(tz).date()
                today = point.astimezone(tz).date()
                if opening["lifecycle_id"].startswith(FCI_PARKING_PREFIX):
                    # This producer consumes completed daily NAVs, not spot
                    # quotes. Only a verified allocation receipt dates the
                    # mark. A later payment or poll cannot refresh it.
                    from rc6_fund_nav_history import business_date
                    stale |= not business_date(today, -1) <= nav_day <= today
                else:
                    stale |= nav_day != today
            amounts["redeeming" if state == "REDEEM_REQUESTED" else "exposure"] += value
            amounts["unrealized"] += value - paid
        else:
            amounts["committed"] += paid
    return {**amounts, "stale": stale, "unpriced": unpriced}


FUTURE_PROJECTION_FIELDS = (
    "lifecycle_id", "symbol", "currency", "market", "settlement", "side",
    "quantity", "cash_multiplier", "entry_price", "settlement_base_price",
    "last_mark_price", "margin_reserved", "entry_cost", "exit_cost",
    "variation_realized", "unrealized_pnl", "opened_at", "last_mark_at",
    "last_book_at", "expires_at", "status", "closed_at", "close_reason",
)
FUTURE_PROJECTION_JSON_BYTES = 32768


def _bounded_projection_json_column(column):
    # Only static column names from this module are passed here. Oversized JSON
    # is never transferred into Python, including on a paginated render path.
    return ("CASE WHEN length(CAST(" + column + " AS BLOB))<="
            + str(FUTURE_PROJECTION_JSON_BYTES) + " THEN " + column + " END AS " + column)


def _projection_json(value):
    if value is None or len(value.encode("utf-8")) > FUTURE_PROJECTION_JSON_BYTES:
        raise ValueError("FUTURES_PROJECTION_JSON_BUDGET_EXHAUSTED")
    try:
        result = json.loads(value)
    except (ValueError, TypeError) as exc:
        raise ValueError("FUTURES_PROJECTION_JSON_INVALID") from exc
    if not isinstance(result, dict):
        raise ValueError("FUTURES_PROJECTION_JSON_INVALID")
    return result


def future_positions(store, currency=None, *, connection=None, active_only=False,
                     as_of=None, exclusive=False, lifecycle_ids=None):
    """Canonical rows; an explicit cut reconstructs state from visible events.

    `lifecycle_ids` lets paginated readers project just their SQL-selected page.
    A current CLOSED row cannot remove an ACTIVE position from a historical cut.
    """
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            return future_positions(store, currency, connection=owned, active_only=active_only,
                                    as_of=as_of, exclusive=exclusive, lifecycle_ids=lifecycle_ids)
    if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_future_positions'"
            ).fetchone():
        raise RuntimeError("FUTURES_PARENT_SCHEMA_REQUIRED")
    where, params = [], []
    if currency is not None:
        where.append("currency=?"); params.append(cash_currency(currency))
    if lifecycle_ids is not None:
        identifiers = tuple(dict.fromkeys(str(value) for value in lifecycle_ids))
        if not identifiers:
            return []
        if len(identifiers) > 500:
            raise ValueError("FUTURES_PROJECTION_ID_BUDGET_EXHAUSTED")
        where.append("lifecycle_id IN (" + ",".join("?" for _ in identifiers) + ")")
        params.extend(identifiers)
    if active_only and as_of is None:
        where.append("status='ACTIVE'")
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    fields = ",".join(FUTURE_PROJECTION_FIELDS) + "," + _bounded_projection_json_column("metadata_json")
    rows = [dict(row) for row in connection.execute(
        "SELECT " + fields + " FROM paper_future_positions" + clause + " ORDER BY opened_at,lifecycle_id",
        tuple(params)).fetchall()]
    for row in rows:
        _projection_json(row["metadata_json"])
    if as_of is None:
        return rows
    point = aware_datetime(as_of)
    register_exact_time_sql(connection)
    projected = []
    for row in rows:
        opened = aware_datetime(row["opened_at"])
        if utc_microseconds(opened) > utc_microseconds(point) or (exclusive and utc_microseconds(opened) == utc_microseconds(point)):
            continue
        projected_row = _future_position_at(row, point, connection=connection, exclusive=exclusive)
        if not active_only or projected_row["status"] == "ACTIVE":
            projected.append(projected_row)
    return sorted(projected, key=lambda row: (utc_microseconds(row["opened_at"]), row["lifecycle_id"]))


def _future_position_at(row, point, *, connection, exclusive=False):
    contract = future_position_contract(row)
    operator = "<" if exclusive else "<="
    cutoff = utc_microseconds(point)
    events = connection.execute(
        "SELECT rowid AS event_sequence,event_id,lifecycle_id,family,from_state,to_state,"
        "amount,occurred_at," + _bounded_projection_json_column("detail_json")
        + " FROM paper_family_lifecycle_events WHERE lifecycle_id=? "
        "AND rc6_instant_us(occurred_at)" + operator + "? "
        "ORDER BY rc6_instant_us(occurred_at),event_sequence,event_id",
        (row["lifecycle_id"], cutoff))
    opening = terminal = reservation = None
    metadata = None
    variation = cash_effect = Decimal("0")
    collateral = decimal_value(row["margin_reserved"], "garantía inicial", positive=True)
    last_variation = None
    base_price = row["entry_price"]
    for event in events:
        detail = _projection_json(event["detail_json"])
        native = detail.get("book_at", detail.get("opening_book_at"))
        if native is not None and utc_microseconds(native) > utc_microseconds(event["occurred_at"]):
            raise ValueError("FUTURES_EVENT_SOURCE_CLOCK_INVALID")
        cash = decimal_value(event["amount"], "flujo futuro")
        cash_effect += cash
        if event["to_state"] == "OPEN" and opening is None:
            opening, metadata = event, detail
        elif event["to_state"] == "MARGIN_RESERVED":
            if reservation is not None:
                raise ValueError("FUTURES_MARGIN_DUPLICATE")
            reservation = event
        elif event["to_state"] == "DAILY_VARIATION":
            variation += cash
            base_price = detail["settlement_price"]
            last_variation = event
        elif event["to_state"] in {"MARGIN_OK", "MARGIN_DEFICIT"}:
            collateral = _future_margin_transfer(
                connection, event, cash, collateral, last_variation, contract, row["quantity"])
        elif event["to_state"] in {"CLOSE", "EXPIRY", "ADMIN_CANCEL"}:
            terminal = (event, detail)
    if not opening:
        raise ValueError("FUTURES_OPEN_EVENT_REQUIRED")
    original_metadata = _projection_json(row["metadata_json"])
    if (metadata.get("financial_contract") != original_metadata.get("financial_contract")
            or metadata.get("contract_snapshot_sha256") != original_metadata.get("contract_snapshot_sha256")):
        raise ValueError("FUTURES_OPEN_CONTRACT_EVENT_MISMATCH")
    for field in ("entry_price", "entry_cost", "quantity", "margin_reserved"):
        if decimal_value(metadata.get(field), field) != decimal_value(row[field], field):
            raise ValueError("FUTURES_OPEN_POSITION_EVENT_MISMATCH")
    marks = connection.execute(
        "SELECT rowid AS mark_sequence,event_id,lifecycle_id,mark_price,book_at,observed_at,"
        "is_settlement,unrealized_pnl," + _bounded_projection_json_column("detail_json")
        + " FROM paper_future_marks WHERE lifecycle_id=? "
        "AND rc6_instant_us(observed_at)" + operator + "? "
        "ORDER BY rc6_instant_us(observed_at) DESC,mark_sequence DESC,event_id DESC LIMIT 1",
        (row["lifecycle_id"], cutoff)).fetchone()
    entry = decimal_value(row["entry_price"], "entrada futura", positive=True)
    entry_cost = decimal_value(row["entry_cost"], "costo entrada", nonnegative=True)
    initial_margin = decimal_value(row["margin_reserved"], "garantía inicial", positive=True)
    if (reservation is None
            or utc_microseconds(reservation["occurred_at"]) != utc_microseconds(opening["occurred_at"])
            or decimal_value(reservation["amount"], "flujo de garantía") != -(initial_margin + entry_cost)):
        raise ValueError("FUTURES_MARGIN_RESERVATION_UNRECONCILED")
    qty = contract.quantity(row["quantity"])
    mark_price = decimal_value(marks["mark_price"], "mark futuro", positive=True) if marks else entry
    book_at = marks["book_at"] if marks else metadata.get("opening_book_at")
    observed_at = marks["observed_at"] if marks else row["opened_at"]
    if not marks and (not row["last_book_at"] or not original_metadata.get("opening_book_at")):
        book_at = None
    if book_at is not None and utc_microseconds(book_at) > utc_microseconds(observed_at):
        raise ValueError("FUTURES_MARK_SOURCE_CLOCK_INVALID")
    if marks and (utc_microseconds(book_at) < utc_microseconds(row["opened_at"])
                  or utc_microseconds(observed_at) < utc_microseconds(row["opened_at"])):
        raise ValueError("FUTURES_MARK_BEFORE_OPEN")
    if marks:
        mark_detail = _projection_json(marks["detail_json"])
        metadata["last_mark_source"] = (mark_detail.get("price_source") or mark_detail.get("source")
                                        or "PPI_BOOK")
        metadata["last_mark_settlement"] = bool(marks["is_settlement"])
        metadata["last_mark_price_kind"] = mark_detail.get("price_kind") or (
            "PAPER_SETTLEMENT" if marks["is_settlement"] else "BOOK_MARK")
    result = {**row, "status": "ACTIVE", "closed_at": None, "close_reason": None,
              "exit_cost": "0", "variation_realized": str(variation),
              "daily_variation_cash": str(variation), "close_variation_cash": "0",
              "settlement_base_price": str(base_price), "last_mark_price": str(mark_price),
              "last_book_at": book_at, "last_mark_at": observed_at,
              "unrealized_pnl": str(contract.pnl(entry, mark_price, qty) - variation),
              "realized_pnl": str(variation - entry_cost),
              "collateral": str(collateral),
              "margin_deficit": str(max(Decimal("0"), contract.cash_required(base_price, qty) - collateral)),
              "exposure": str(contract.notional(mark_price, qty)),
              "as_of": point.isoformat(), "exclusive": bool(exclusive),
              "reserve_kind": "CONSERVATIVE_PAPER_RESERVE_NOT_BROKER_MARGIN"}
    if terminal:
        terminal_event, detail = terminal
        if terminal_event['to_state'] == 'ADMIN_CANCEL':
            if (detail.get('authority') != FUTURE_ADMIN_CANCEL_AUTHORITY_A207
                    or detail.get('reason') != FUTURE_ADMIN_CANCEL_REASON
                    or detail.get('no_exit_price_or_pnl') is not True
                    or detail.get('real_routes_used') != []
                    or cash_effect != 0):
                raise ValueError('FUTURES_ADMIN_EVENT_NOT_RECONCILED')
            metadata.update(realized_pnl='0', terminal_state='ADMIN_CANCEL')
            result.update(status='CLOSED', closed_at=terminal_event['occurred_at'],
                          close_reason=FUTURE_ADMIN_CANCEL_REASON,
                          exit_cost='0', variation_realized='0',
                          gross_realized_pnl='0', close_variation_cash='0',
                          realized_pnl='0', unrealized_pnl='0', collateral='0', margin_deficit='0',
                          exposure='0', admin_reversal_cash=detail['cash_reversal'])
            result['cash_effect'] = str(cash_effect)
            result['metadata_json'] = _canonical_json(metadata)
            return result
        final_variation = decimal_value(detail["final_variation"], "variación cierre")
        exit_cost = decimal_value(detail["exit_cost"], "costo salida", nonnegative=True)
        if (decimal_value(detail["margin_released"], "garantía devuelta") != collateral
                or decimal_value(terminal_event["amount"], "flujo cierre") != collateral + final_variation - exit_cost):
            raise ValueError("FUTURES_TERMINAL_MARGIN_UNRECONCILED")
        gross = variation + final_variation
        net = gross - entry_cost - exit_cost
        metadata.update(realized_pnl=str(net), terminal_state=terminal_event["to_state"])
        result.update(status="CLOSED", closed_at=terminal_event["occurred_at"],
                      close_reason=detail["reason"], exit_cost=str(exit_cost),
                      variation_realized=str(gross), gross_realized_pnl=str(gross),
                      close_variation_cash=str(final_variation), realized_pnl=str(net),
                      unrealized_pnl="0", collateral="0", margin_deficit="0", exposure="0",
                      last_mark_price=detail["exit_price"], last_mark_at=terminal_event["occurred_at"],
                      last_book_at=detail["book_at"])
    result["cash_effect"] = str(cash_effect)
    result["metadata_json"] = _canonical_json(metadata)
    _projection_json(result["metadata_json"])
    return result


def future_risk_snapshot(store, currency, at, *, connection=None,
                         max_mark_age_seconds=120, exclusive=False):
    """Reconstruct PnL at the cut from durable events/marks, without future rows."""
    point = aware_datetime(at)
    if connection is None:
        ensure_initialized(store)
        with store.connect() as owned:
            return future_risk_snapshot(
                store, currency, point, connection=owned,
                max_mark_age_seconds=max_mark_age_seconds, exclusive=exclusive)
    local_day = point.astimezone(__import__("zoneinfo").ZoneInfo(
        "America/Argentina/Buenos_Aires")).date()
    realized = unrealized = collateral = exposure = margin_deficit = Decimal("0")
    stale = carry = False
    active_count, mark_timestamps = 0, []
    for row in future_positions(store, currency, connection=connection, as_of=point, exclusive=exclusive):
        opened = aware_datetime(row["opened_at"])
        if utc_microseconds(opened) > utc_microseconds(point) or (exclusive and utc_microseconds(opened) == utc_microseconds(point)):
            continue
        closed = aware_datetime(row["closed_at"]) if row["closed_at"] else None
        if opened.astimezone(__import__("zoneinfo").ZoneInfo(
                "America/Argentina/Buenos_Aires")).date() < local_day and (
                closed is None or closed.astimezone(__import__("zoneinfo").ZoneInfo(
                    "America/Argentina/Buenos_Aires")).date() >= local_day):
            carry = True
        realized += decimal_value(row["realized_pnl"], "PnL futuro realizado")
        if row["status"] == "CLOSED":
            continue
        active_count += 1
        collateral += decimal_value(row["collateral"], "garantía reservada", positive=True)
        margin_deficit += decimal_value(row["margin_deficit"], "déficit de garantía", nonnegative=True)
        mark_at = aware_datetime(row["last_book_at"], "book futuro") if row["last_book_at"] else None
        marked_at = aware_datetime(row["last_mark_at"])
        if (mark_at is None or utc_microseconds(mark_at) > utc_microseconds(marked_at)
                or not _within_mark_age(point, mark_at, max_mark_age_seconds)):
            stale = True
        mark_timestamps.append(mark_at.isoformat() if mark_at else None)
        unrealized += decimal_value(row["unrealized_pnl"], "PnL futuro no realizado")
        exposure += decimal_value(row["exposure"], "exposición futura", positive=True)
    return {
        "realized": realized,
        "unrealized": unrealized,
        "collateral": collateral,
        "margin_deficit": margin_deficit,
        "stale": stale,
        "carry": carry,
        "active_count": active_count,
        "exposure": exposure,
        "mark_timestamps": mark_timestamps,
        "cash_effect": future_cash_effect(store, currency, point, connection=connection, exclusive=exclusive),
    }

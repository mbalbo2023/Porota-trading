"""FCI PAPER on the liquidity worker, with no provider or order client.

Native IOL symbols use dated NAV/channel evidence and explicit release-owned
simulation assumptions. An explicitly supplied external class mandate retains
its signed settlement path. Local simulation never claims a broker payment.
"""
from __future__ import annotations
from rc6_iol_observation_paths import observation_root

from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext
import json
import logging
import os
from pathlib import Path
import re
import stat

from bs_instrument_contracts import aware_datetime, decimal_value
from cg_paper_workspace import artifact_root, identity_from_connection, read_identity
from co_market_sessions_hf6 import TZ
from rc6_fund_nav_history import (SAME_DAY_NAV_CONFLICT, business_date, digest, exact_nav_conflict_receipt,
                                 latest_eligible_nav, observed_history,
                                 required_valuation_date, same_day_nav_conflict, same_fund_description,
                                 valid_nav_clock, valid_nav_confirmation, valuation_complete)
from rc6_fund_paper_allocator import FundAllocationBudget, FundAllocationEvidence, FundNavMark
from rc6_fund_paper_reconciler import FundClassEvidence, FundReceipt, fund_evidence_digest, iter_fund_event_rows
from rc6_fund_paper_strategy import (
    FundCashStrategyRisk, FundSourceBinding, assess_paper_fund_strategy, evidence_binding_sha256,
    NATIVE_PAPER_POLICY, fund_liquidity_limit_reasons,
)
from rc6_fund_source_quarantine import (
    FundSourceFact, SETTLEMENT_RECEIPT_REQUIRED, _settlement_authority_pins, inspect_fund_source_bundle,
)
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX as PREFIX
import rc6_fund_treasury as treasury
from rc6_paper_runtime_safety import MAX_OPEN_PER_FAMILY
from rc6_ppi_native_request_receipt import release_coordinates
from scripts import rc6_operator_paper_rearm as operator

ENTRY = "paper-fci-entry-v1.json"
SETTLEMENT = "paper-fci-settlement-v1.json"
SCHEMA = "rc6.fci.paper-entry.v1"
MAX_REFERENCE = 8 * 1024 * 1024
LOG = logging.getLogger("paper.fci")
NATIVE_SCHEMA = "rc6.fci.native-paper-entry.v2"
NATIVE_EVENT = "rc6.fci.native-paper-event.v2"
NAV_MISSING = "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"
SUBSCRIPTION_WAITING_NAV = "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV"
REDEMPTION_WAITING_NAV = "FCI_NATIVE_PAPER_REDEMPTION_WAITING_NAV"


def _read(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise ValueError("FCI_SOURCE_FILE_UNSAFE")
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise ValueError("FCI_SOURCE_FILE_CHANGED")
    return operator._strict_object(raw), info


def _authority():
    try:
        return operator._root_owned_receipt(operator.OPERATOR_DIR_RUNTIME, receipt_name=ENTRY)
    except FileNotFoundError:
        raise ValueError("FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING") from None
    except (ValueError, OSError):
        raise ValueError("FCI_ENTRY_AUTHORITY_UNTRUSTED") from None


def _reference(store):
    root = observation_root(Path(store.path).parent.parent / "market")
    path = root / "iol_family_reference_latest.json"
    try:
        data, info = _read(path, MAX_REFERENCE)
    except FileNotFoundError:
        raise ValueError("FCI_NATIVE_REFERENCE_MISSING") from None
    if (data.get("schema") != "rc6-iol-family-reference-v1" or data.get("source") != "IOL_REST"
            or data.get("real_money_authorized") is not False or data.get("decision_effect") != "OBSERVE_ONLY"):
        raise ValueError("FCI_NATIVE_REFERENCE_UNVERIFIED")
    return data, path, info


def _match_iol(ref, channel, nav, at):
    symbol = nav.class_key
    asset = ref["fci_asset_references"].get(symbol)
    history = ref["fci_nav_histories"].get(symbol)
    read = ref["fci_nav_reads"].get(symbol)
    if not asset or not history or not read:
        raise ValueError("FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING")
    if (not channel["description"] or not same_fund_description(asset["description"], channel["description"])
            or not same_fund_description(asset["description"], history["broker_description"])
            or (asset["asset"], asset["market"], asset["currency"], asset["transport"]) !=
               (symbol, "BCBA", "ARS", "IOL_REST")
            or (read["symbol"], read["market"], read.get("currency")) != (symbol, "BCBA", "ARS")
            or (read["state"], read.get("response_sha256"), read["attempted_at"]) !=
               ("BARS_OBSERVED", history["last_response_sha256"], history["last_read_at"])
            or not aware_datetime(asset["observed_at"]) <= aware_datetime(read["attempted_at"]) <= at
            or aware_datetime(asset["observed_at"]).astimezone(TZ).date() != at.astimezone(TZ).date()
            or history.get("cafci_class_id") not in (None, channel["cafci_class_id"])):
        raise ValueError("FCI_NATIVE_CLASS_OR_READ_MISMATCH")
    day = business_date(at.astimezone(TZ).date(), -1).isoformat()
    mark = observed_history(history, symbol, "ARS", at).get(day)
    if not mark or aware_datetime(nav.effective_at).astimezone(TZ).date().isoformat() != day:
        raise ValueError("FCI_NAV_REQUIRED_VALUATION_DAY_MISSING")
    if (Decimal(mark["nav"]) != Decimal(nav.fields["nav_per_unit"])
            or digest(mark) != channel["iol_mark_sha256"]
            or not aware_datetime(nav.published_at) <= aware_datetime(mark["known_at"]) <= at):
        raise ValueError("FCI_NAV_VALUE_OR_RECEIPT_MISMATCH")
    return mark


def _source(ref, at):
    mandate = _authority()
    channel = mandate["channel"]
    release = release_coordinates()
    if (set(mandate) != {"schema", "release", "dataset_id", "account_scope_sha256", "known_at",
                         "valid_until", "channel", "facts", "budget"}
            or mandate["schema"] != SCHEMA or not release or mandate["release"] != release
            or not aware_datetime(mandate["known_at"]) <= at < aware_datetime(mandate["valid_until"])
            or set(channel) != {"source", "symbol", "description", "cafci_class_id", "source_sha256",
                                "cutoff_hhmm", "redemption_lead_days", "iol_mark_sha256"}
            or channel["source"] != "IOL_OFFICIAL_CHANNEL"
            or not re.fullmatch("[0-9a-f]{64}", channel["source_sha256"])
            or type(channel["cafci_class_id"]) is not int or channel["cafci_class_id"] <= 0
            or type(channel["redemption_lead_days"]) is not int or channel["redemption_lead_days"] not in (0, 1, 2)):
        raise ValueError("FCI_CHANNEL_OR_RELEASE_SCOPE_UNVERIFIED")
    if _settlement_authority_pins()[1] != mandate["account_scope_sha256"]:
        raise ValueError("FCI_SETTLEMENT_ACCOUNT_SCOPE_MISMATCH")
    facts = [FundSourceFact(**row) for row in mandate["facts"]]
    age_days = (at.astimezone(TZ).date() - business_date(at.astimezone(TZ).date(), -1)).days + 1
    review = inspect_fund_source_bundle(facts, as_of=at, max_nav_age_days=age_days)
    if review.reasons:
        raise ValueError(review.reasons[0])
    if (review.warnings or len(facts) != 4 or review.class_key != channel["symbol"]
            or any(aware_datetime(f.received_at) > aware_datetime(mandate["known_at"]) for f in facts)):
        raise ValueError("FCI_CLASS_OR_SOURCE_TIME_UNVERIFIED")
    by_kind = {f.kind: f for f in facts}
    legal, calendar, fee, nav = (by_kind[k] for k in ("CLASS_TERMS", "CALENDAR", "ACCOUNT_FEES", "NAV"))
    if (legal.source_kind != "FUND_MANAGER_DOCUMENT" or nav.source_kind != "FUND_MANAGER_DOCUMENT"
            or channel["cutoff_hhmm"] != calendar.fields["cutoff_hhmm"]
            or int(legal.fields["redemption_lead_days"]) != channel["redemption_lead_days"]):
        raise ValueError("FCI_OFFICIAL_CLASS_CHANNEL_CONFLICT")
    mark = _match_iol(ref, channel, nav, at)
    if aware_datetime(mark["known_at"]) > aware_datetime(mandate["known_at"]):
        raise ValueError("FCI_CHANNEL_ATTESTED_BEFORE_NAV")
    return mandate, legal, calendar, fee, nav, mark, age_days


def _position_limits(broker, db, *, at, spot_count, future_count):
    """Use the common emergency guard and keep the active FCI book transferable."""
    from de_concurrent_risk_capacity_hf6 import emergency_position_guard

    fund_count = broker._admission_fund_count(at, connection=db)
    if fund_count >= MAX_OPEN_PER_FAMILY:
        raise ValueError("FCI_CONTINUITY_POSITION_CAP")
    try:
        cap, source = broker._emergency_position_cap()
    except ValueError:
        raise ValueError("FCI_EMERGENCY_POSITION_CAP_CONFIG_INVALID") from None
    open_count = spot_count + future_count + fund_count
    if emergency_position_guard(open_count, emergency_cap=cap):
        raise ValueError("FCI_EMERGENCY_POSITION_CAP")
    return {"emergency_position_cap": cap, "emergency_position_cap_source": source,
            "emergency_position_reference_risk_fraction": broker._emergency_position_reference(),
            "open_positions_before_entry": open_count,
            "fund_continuity_position_cap": MAX_OPEN_PER_FAMILY}


def locked_decision(broker, db, source, at):
    """Use only the locked PAPER balances and the contract from the canonical catalog."""
    if isinstance(source, dict) and source.get("schema") == NATIVE_SCHEMA:
        return _native_locked_decision(broker, db, source, at)
    from bu_instrument_catalog import contract_for, lookup
    from di_caucion_cash_sweep_runtime_hf6 import obligation_snapshot_from_ledger, required_reserve
    from rc6_paper_family_lifecycle import PaperFundTerms, future_positions
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    from bm_exit_supervisor import admission_error

    mandate, legal, calendar, fee, nav, mark, age_days = source
    if (identity_from_connection(db)["dataset_id"] != mandate["dataset_id"]
            or not aware_datetime(mandate["known_at"]) <= at < aware_datetime(mandate["valid_until"])):
        raise ValueError("FCI_ENTRY_SCOPE_OR_RECEIPT_CHANGED")
    if db.execute("SELECT 1 FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED' LIMIT 1").fetchone():
        raise ValueError("FCI_OUTSTANDING_LIFECYCLE")
    from rc6_paper_admission_gate import _pending_identity_material_change
    if _pending_identity_material_change(db, ("FCI", legal.class_key, legal.market, "ARS", legal.settlement)):
        raise ValueError("FCI_CATALOG_MATERIAL_REVIEW_REQUIRED")
    record = lookup(broker.store, legal.class_key, "FCI", legal.settlement, market=legal.market, currency="ARS")
    if (not record or record["status"] != "AVAILABLE" or record["capability"] != "READY_PAPER_FCI_SUBSCRIPTION"
            or record.get("_admission_reason") or aware_datetime(record["last_seen_at"]) > at):
        raise ValueError("FCI_EXACT_CATALOG_NOT_READY")
    terms = contract_for(record)
    if (not isinstance(terms, PaperFundTerms)
            or (terms.symbol, terms.market, terms.currency, terms.settlement) !=
               (legal.class_key, legal.market, "ARS", legal.settlement)
            or (terms.subscription_min, terms.subscription_step) !=
               (Decimal(legal.fields["subscription_min"]), Decimal(legal.fields["subscription_step"]))
            or (terms.broker_subscription_min, terms.broker_subscription_step) !=
               (legal.fields["broker_minimum_reference"], legal.fields["broker_step_reference"])):
        raise ValueError("FCI_EXACT_TERMS_MISMATCH")
    ce = FundClassEvidence(terms, legal.class_key, legal.fields["regulation_reference"],
                           legal.fields["regulation_sha256"], legal.received_at)
    evidence = FundAllocationEvidence(
        ce, "FUND_MANAGER_AUTHENTICATED", calendar.fields["calendar_date"], calendar.source_reference,
        calendar.content_sha256, calendar.received_at, calendar.fields["cutoff_hhmm"], calendar.fields["cutoff_zone"],
        int(legal.fields["redemption_lead_days"]), Decimal(fee.fields["subscription_fee"]), fee.source_reference,
        fee.content_sha256, fee.received_at, FundNavMark(Decimal(nav.fields["nav_per_unit"]), nav.effective_at,
        nav.published_at, nav.received_at, nav.source_reference, nav.content_sha256))
    binding = FundSourceBinding(terms.symbol, evidence.provenance, evidence_binding_sha256(evidence),
                                mandate["known_at"], SCHEMA)
    policy = mandate["budget"]
    horizon = policy["holding_horizon_days"]
    if (set(policy) != {"holding_horizon_days", "requested_subscription_ars", "minimum_cash_buffer_ars",
                        "max_fund_exposure_fraction"} or type(horizon) is not int or not 0 < horizon <= 366):
        raise ValueError("FCI_HORIZON_UNVERIFIED")
    deadline = at + timedelta(days=horizon)
    if business_date(at.astimezone(TZ).date(), evidence.redemption_lead_days) > deadline.astimezone(TZ).date():
        raise ValueError("FCI_REDEMPTION_HORIZON_NOT_COVERED")
    obligations = obligation_snapshot_from_ledger(broker.store, observed_at=at, liquidity_deadline=deadline, connection=db)
    reserve = required_reserve(obligations, currency="ARS", liquidity_deadline=deadline)
    cash = broker._cash(at, "ARS", connection=db, for_execution=True)
    error = admission_error(broker.store, at) or broker.daily_risk.admission_error("ARS", at, connection=db)
    if error:
        raise ValueError(error)
    equity = db.execute("SELECT last_equity FROM paper_daily_risk WHERE currency='ARS' AND day=?",
                        (at.astimezone(TZ).date().isoformat(),)).fetchone()
    capital = min(broker.initial_balances["ARS"], decimal_value(equity[0], "equity", positive=True))
    amount = decimal_value(policy["requested_subscription_ars"], "FCI_AMOUNT", positive=True)
    buffer = decimal_value(policy["minimum_cash_buffer_ars"], "FCI_BUFFER", nonnegative=True)
    max_fraction = decimal_value(policy["max_fund_exposure_fraction"], "FCI_EXPOSURE", positive=True)
    budget = FundAllocationBudget(cash, buffer, capital * broker.max_position_pct, amount, horizon, age_days)
    risk = FundCashStrategyRisk(reserve, buffer, 86400, max_fraction)
    decision = assess_paper_fund_strategy(evidence, budget, binding, risk, as_of=at)
    if decision.status != "PAPER_STRATEGY_CANDIDATE":
        raise ValueError(decision.reasons[0])
    if amount > capital * broker.risk_pct:
        raise ValueError("FCI_FULL_PRINCIPAL_RISK_LIMIT")
    opened = broker._positions_at(at, db)[0]
    futures = future_positions(broker.store, connection=db, active_only=True, as_of=at)
    position_limits = _position_limits(broker, db, at=at, spot_count=len(opened), future_count=len(futures))
    exposure = sum(Decimal(p["entry_price"]) * Decimal(p["quantity"]) * broker._position_multiplier(p)
                   for p in opened if p["currency"] == "ARS") + broker._future_exposure("ARS", connection=db, as_of=at)
    if exposure + amount > capital * broker.max_total_exposure_pct:
        raise ValueError("FCI_TOTAL_EXPOSURE_CAP")
    # A fund has no executable stop. Reserve the full principal, including through redemption.
    capacity = portfolio_capacity(broker, "ARS", at, candidate_risk=amount, connection=db)
    if not capacity.admitted:
        raise ValueError(capacity.reason)
    # The signed channel has already excluded every other open FCI.
    position_limits.update(treasury.family_allocation(Decimal(0), capacity, amount))
    detail = {"account_scope_sha256": mandate["account_scope_sha256"],
              "class_evidence": asdict(ce), "class_evidence_sha256": fund_evidence_digest(ce),
              "source_sha256": digest(mandate), "binding_sha256": binding.binding_sha256,
              "calendar_date": evidence.calendar_date, "cutoff_hhmm": evidence.cutoff_local_hhmm,
              "redemption_lead_days": evidence.redemption_lead_days, "redemption_fee": fee.fields["redemption_fee"],
              "nav_valuation_date": mark["valuation_date"], "nav_known_at": mark["known_at"],
              "cafci_class_id": mandate["channel"]["cafci_class_id"], "strategy": decision.strategy,
              "risk_inputs": position_limits,
              "cash_ars": str(cash), "reserve_ars": str(reserve), "buffer_ars": str(buffer),
              "capital_ars": str(capital), "real_routes_used": []}
    return terms, amount, detail


def _gate(at):
    from rc6_iol_market_gateway import iol_primary_enabled
    from rc6_operator_family_hold import paper_entry_hold_reason
    from rc6_paper_family_lifecycle import _fund_market_error
    from rc6_paper_admission_gate import admission_status

    if not iol_primary_enabled():
        raise ValueError("FCI_IOL_PROFILE_REQUIRED")
    if reason := _fund_market_error(at) or paper_entry_hold_reason("FCI"):
        raise ValueError(reason)
    allowed, reason = admission_status(now=at)
    if not allowed:
        raise ValueError(reason or "FCI_GLOBAL_ADMISSION_DENIED")


def prepare_entry(store, at, *, native_symbol=None):
    ref, path, info = _reference(store)
    if native_symbol is not None:
        _native_gate(at)
        source = _native_source(ref, native_symbol, at)
        source["dataset_id"] = read_identity(store.path)["dataset_id"]
        return source, (path, info)
    _gate(at)
    return _source(ref, at), (path, info)


def final_check(source, file_version, at):
    if isinstance(source, dict) and source.get("schema") == NATIVE_SCHEMA:
        _native_gate(at)
        path, info = file_version
        latest, stamp = _read(path, MAX_REFERENCE)
        if ((info.st_ino, info.st_dev, info.st_mtime_ns, info.st_size) !=
                (stamp.st_ino, stamp.st_dev, stamp.st_mtime_ns, stamp.st_size)
                or _native_source(latest, source["symbol"], at) !=
                   {k: v for k, v in source.items() if k != "dataset_id"}):
            raise ValueError("FCI_NATIVE_REFERENCE_CHANGED")
        return
    _gate(at)
    mandate, _, calendar, *_ = source
    if (mandate != _authority() or _settlement_authority_pins()[1] != mandate["account_scope_sha256"]
            or release_coordinates() != mandate["release"]):
        raise ValueError("FCI_ENTRY_SCOPE_OR_RECEIPT_CHANGED")
    path, info = file_version
    latest = path.stat(follow_symlinks=False)
    if (info.st_ino, info.st_dev, info.st_mtime_ns, info.st_size) != (
            latest.st_ino, latest.st_dev, latest.st_mtime_ns, latest.st_size):
        raise ValueError("FCI_NATIVE_REFERENCE_CHANGED")
    local = at.astimezone(TZ)
    if (calendar.fields["calendar_date"] != local.date().isoformat()
            or local.strftime("%H:%M") >= calendar.fields["cutoff_hhmm"]
            or not aware_datetime(mandate["known_at"]) <= at < aware_datetime(mandate["valid_until"])):
        raise ValueError("FCI_CLASS_CUTOFF_PASSED")


def validate_settlement(entry, class_digest, events, receipts, claims, stamp):
    """A signed payment must also respect the subscribed class, tariff and lead."""
    if entry["class_evidence_sha256"] != class_digest or entry["account_scope_sha256"] != claims["account_scope_sha256"]:
        raise ValueError("FCI_SETTLEMENT_OPENING_SCOPE_MISMATCH")
    for receipt in receipts:
        if receipt.kind in {"SETTLED", "REDEEMED"}:
            expected = Decimal(0) if receipt.kind == "SETTLED" else Decimal(entry["redemption_fee"])
            if decimal_value(receipt.explicit_fee, "fee", nonnegative=True) != expected:
                raise ValueError("FCI_SETTLEMENT_TARIFF_MISMATCH")
    requested = next((e for e in events if e["to_state"] == "REDEEM_REQUESTED"), None)
    if requested:
        from rc6_paper_family_lifecycle import _fund_market_error
        point = aware_datetime(requested["occurred_at"]).astimezone(TZ)
        if events[-1]["to_state"] == "REDEEM_REQUESTED":
            channel = claims.get("redemption_channel")
            if (not isinstance(channel, dict)
                    or set(channel) != {"source", "source_sha256", "calendar_date", "cutoff_hhmm",
                                        "cafci_class_id", "redemption_lead_days"}
                    or channel["source"] != "IOL_OFFICIAL_CHANNEL"
                    or not re.fullmatch("[0-9a-f]{64}", channel["source_sha256"])
                    or type(channel["cafci_class_id"]) is not int or channel["cafci_class_id"] != entry["cafci_class_id"]
                    or type(channel["redemption_lead_days"]) is not int
                    or channel["redemption_lead_days"] != entry["redemption_lead_days"]
                    or channel["calendar_date"] != point.date().isoformat() or _fund_market_error(point)
                    or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", channel["cutoff_hhmm"])
                    or point.strftime("%H:%M") >= channel["cutoff_hhmm"]):
                raise ValueError("FCI_REDEMPTION_REQUEST_OUTSIDE_CHANNEL")
            requested["detail"]["redemption_channel"] = channel
        due = business_date(point.date(), entry["redemption_lead_days"])
        if events[-1]["to_state"] == "REDEEMED":
            payment = next(r for r in receipts if r.kind == "REDEEMED")
            if min(aware_datetime(v).astimezone(TZ).date() for v in (stamp, payment.source_at)) < due:
                raise ValueError("FCI_REDEMPTION_NOT_DUE")


def _advance(store, opening):
    from rc6_paper_family_lifecycle import FamilyPaperExecutor, PaperFundTerms
    try:
        batch, _ = _read(artifact_root(store.path) / SETTLEMENT, 16384)
    except FileNotFoundError:
        raise ValueError(SETTLEMENT_RECEIPT_REQUIRED) from None
    if set(batch) != {"proof", "receipts"} or not isinstance(batch["receipts"], list):
        raise ValueError("FCI_SETTLEMENT_BATCH_INVALID")
    raw = json.loads(opening["detail_json"])["fci_entry_v1"]["class_evidence"]
    terms = PaperFundTerms(**raw.pop("terms"))
    result = FamilyPaperExecutor(store).record_fund_settlement(
        FundClassEvidence(terms, **raw), lifecycle_id=opening["lifecycle_id"],
        receipts=[FundReceipt(**r) for r in batch["receipts"]], proof=batch["proof"])
    # The signed batch can be a retry of an older prefix. Never report
    # that historical result as a fresh transition after a restart.
    with store.connect() as db:
        latest = db.execute("SELECT state FROM paper_family_lifecycle WHERE lifecycle_id=?",
                            (opening["lifecycle_id"],)).fetchone()
    if latest["state"] != result.state:
        raise ValueError("FCI_SETTLEMENT_BATCH_SUPERSEDED")
    return result.state


def _native_session_error(at, policy, *, entry=True):
    from ak_byma_calendar import es_dia_habil_operativo, ANIOS_AUDITADOS
    local = aware_datetime(at).astimezone(TZ)
    if local.year not in ANIOS_AUDITADOS or not es_dia_habil_operativo(local.date()):
        return "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN"
    clock = local.strftime("%H:%M")
    if entry and clock < policy["open_hhmm"]:
        return "FCI_NATIVE_SUBSCRIPTION_NOT_OPEN"
    if entry and clock >= policy["cutoff_hhmm"]:
        return "FCI_NATIVE_SUBSCRIPTION_CLOSED"
    return ""


def _native_gate(at):
    from rc6_iol_market_gateway import iol_primary_enabled
    from rc6_operator_family_hold import paper_entry_hold_reason
    from rc6_paper_admission_gate import operator_pause_reason
    if not iol_primary_enabled():
        raise ValueError("FCI_IOL_PROFILE_REQUIRED")
    reason = (_native_session_error(at, NATIVE_PAPER_POLICY) or paper_entry_hold_reason("FCI")
              or operator_pause_reason(at))
    if reason:
        raise ValueError(reason)


def _latest_native_mark(marks, minimum_day, at):
    """Model age uses its settlement floor; a newer native close keeps its date."""
    return latest_eligible_nav(marks, at, minimum_date=minimum_day)


def _native_source(ref, symbol, at):
    """Verify a native symbol without inventing a PPI/CAFCI class crosswalk."""
    from rc6_fund_nav_history import observed_iol_redemption_terms
    asset = ref.get("fci_asset_references", {}).get(symbol)
    history = ref.get("fci_nav_histories", {}).get(symbol)
    read = ref.get("fci_nav_reads", {}).get(symbol)
    if (history is None and isinstance(asset, dict)
            and (asset.get("asset"), asset.get("market"), asset.get("currency"), asset.get("transport")) ==
                (symbol, "BCBA", "ARS", "IOL_REST")
            and same_day_nav_conflict(read, symbol, "ARS", at)):
        raise ValueError(SAME_DAY_NAV_CONFLICT)
    if (not re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol) or not isinstance(asset, dict)
            or not isinstance(history, dict) or not isinstance(read, dict)):
        raise ValueError("FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING")
    deferred = (read.get("state") == "DEFERRED" and read.get("scope") == "SHARED_SOURCE"
                and read.get("retry_policy") == "NEXT_NORMAL_COLLECTOR_TICK"
                and read.get("currency") in (None, "ARS") and read.get("requested_currency") in (None, "ARS")
                and aware_datetime(history["last_read_at"]) <= aware_datetime(read["attempted_at"]) <= at)
    observed = (read.get("state") in {"BARS_OBSERVED", "NO_BARS_RETURNED"}
                and read.get("currency") == "ARS"
                and (read.get("response_sha256"), read.get("attempted_at")) ==
                    (history.get("last_response_sha256"), history.get("last_read_at")))
    if ((asset.get("asset"), asset.get("market"), asset.get("currency"), asset.get("transport")) !=
            (symbol, "BCBA", "ARS", "IOL_REST")
            or not same_fund_description(asset.get("description"), history.get("broker_description"))
            or not asset.get("description")
            or aware_datetime(asset["observed_at"]) > at or aware_datetime(history["last_read_at"]) > at
            or (read.get("symbol"), read.get("market")) != (symbol, "BCBA")
            or not (observed or deferred)):
        raise ValueError("FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS")
    terms = observed_iol_redemption_terms(symbol, "ARS", at)
    if terms is None:
        raise ValueError("FCI_NATIVE_REDEMPTION_TERM_UNPUBLISHED")
    marks = observed_history(history, symbol, "ARS", at)
    day = required_valuation_date(at)
    mark = _latest_native_mark(marks, day, at)
    if mark is None:
        raise ValueError(NAV_MISSING)
    if exact_nav_conflict_receipt(read, symbol, "ARS", mark["valuation_date"], at):
        raise ValueError(SAME_DAY_NAV_CONFLICT)
    release = release_coordinates()
    if not release:
        raise ValueError("FCI_NATIVE_RELEASE_UNVERIFIED")
    return {"schema": NATIVE_SCHEMA, "symbol": symbol, "market": "BCBA", "currency": "ARS",
            **treasury.entry_filter(symbol, asset["description"], terms, marks, mark, at),
            "description": asset["description"], "identity_known_at": asset["observed_at"],
            "mark": mark, "source_min_required_date": day.isoformat(),
            "redemption_terms": terms, "release": release,
            "paper_policy": dict(NATIVE_PAPER_POLICY)}


def _native_locked_decision(broker, db, source, at):
    from rc6_paper_family_lifecycle import PaperFundTerms, future_positions
    from di_caucion_cash_sweep_runtime_hf6 import obligation_snapshot_from_ledger, required_reserve
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    policy = source["paper_policy"]
    symbol = source["symbol"]
    if (identity_from_connection(db)["dataset_id"] != source["dataset_id"]
            or source["release"] != release_coordinates() or policy != NATIVE_PAPER_POLICY):
        raise ValueError("FCI_ENTRY_SCOPE_OR_RECEIPT_CHANGED")
    if db.execute("SELECT 1 FROM paper_family_lifecycle WHERE family='FCI' AND instrument=? AND state<>'REDEEMED'",
                  (symbol,)).fetchone():
        raise ValueError("FCI_OUTSTANDING_LIFECYCLE")
    # Route exclusion is necessary under the same ledger lock as the debit:
    # a native SYMBOL check alone is not an attested-portfolio check. Missing
    # or ambiguous opening evidence cannot prove an active lot is native.
    if db.execute("""SELECT 1 FROM paper_family_lifecycle l WHERE l.family='FCI'
      AND l.state<>'REDEEMED' AND (
        (SELECT COUNT(*) FROM paper_family_lifecycle_events e
         WHERE e.lifecycle_id=l.lifecycle_id AND e.to_state='SUBSCRIBE_REQUESTED')<>1
        OR NOT EXISTS (SELECT 1 FROM paper_family_lifecycle_events e
         WHERE e.lifecycle_id=l.lifecycle_id AND e.to_state='SUBSCRIBE_REQUESTED'
           AND json_extract(e.detail_json,'$.fci_entry_v1.schema')=?))
      LIMIT 1""", (NATIVE_SCHEMA,)).fetchone():
        raise ValueError("FCI_ATTESTED_OUTSTANDING_LIFECYCLE")
    # The source and the PAPER policy have different authority. Do not write
    # fictional broker minima, official cutoffs or legal class evidence.
    terms = PaperFundTerms(symbol, "FCI", "ARS", "BCBA", "INMEDIATA", "IOL_NATIVE_SYMBOL_PAPER_V2",
                          paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
                          paper_subscription_min=policy["subscription_min_ars"],
                          paper_amount_unit=policy["subscription_amount_unit_ars"])
    cash = broker._cash(at, "ARS", connection=db, for_execution=True)
    buffer = Decimal(policy["minimum_cash_buffer_ars"])
    days = policy["holding_horizon_business_days"] + source["redemption_terms"]["business_days"]
    deadline = datetime.combine(business_date(at.astimezone(TZ).date(), days), at.astimezone(TZ).timetz())
    obligations = obligation_snapshot_from_ledger(broker.store, observed_at=at, liquidity_deadline=deadline, connection=db)
    reserve = required_reserve(obligations, currency="ARS", liquidity_deadline=deadline)
    error = broker.daily_risk.admission_error("ARS", at, connection=db)
    if error:
        raise ValueError(error)
    equity = db.execute("SELECT last_equity FROM paper_daily_risk WHERE currency='ARS' AND day=?",
                        (at.astimezone(TZ).date().isoformat(),)).fetchone()
    capital = min(broker.initial_balances["ARS"], decimal_value(equity[0], "FCI_EQUITY", positive=True))
    amount = min(capital * broker.risk_pct, capital * broker.max_position_pct)
    amount = (amount / Decimal(policy["subscription_amount_unit_ars"])).to_integral_value(rounding=ROUND_DOWN) * Decimal(policy["subscription_amount_unit_ars"])
    amount = terms.subscription_amount(amount)
    budget = FundAllocationBudget(cash, buffer, capital * broker.max_position_pct, amount, days, 0)
    risk = FundCashStrategyRisk(reserve, buffer, 86400, broker.max_position_pct)
    reasons = fund_liquidity_limit_reasons(budget, risk)
    if reasons:
        raise ValueError(reasons[0])
    if amount > capital * min(broker.risk_pct, broker.max_position_pct):
        raise ValueError("FCI_FULL_PRINCIPAL_RISK_LIMIT")
    opened = broker._positions_at(at, db)[0]
    futures = future_positions(broker.store, connection=db, active_only=True, as_of=at)
    position_limits = _position_limits(broker, db, at=at, spot_count=len(opened), future_count=len(futures))
    from rc6_paper_family_lifecycle import fund_risk_snapshot
    fund = fund_risk_snapshot(broker.store, "ARS", at, connection=db)
    exposure = (sum(Decimal(p["entry_price"]) * Decimal(p["quantity"]) * broker._position_multiplier(p)
                    for p in opened if p["currency"] == "ARS")
                + broker._future_exposure("ARS", connection=db, as_of=at)
                + fund["exposure"] + fund["committed"] + fund["redeeming"])
    if exposure + amount > capital * broker.max_total_exposure_pct:
        raise ValueError("FCI_TOTAL_EXPOSURE_CAP")
    capacity = portfolio_capacity(broker, "ARS", at, candidate_risk=amount, connection=db)
    if not capacity.admitted:
        raise ValueError(capacity.reason)
    position_limits.update(treasury.family_allocation(fund["realized"] - fund["cash_effect"], capacity, amount))
    receipt = {**source, "calendar_date": at.astimezone(TZ).date().isoformat(),
               "paper_policy_sha256": digest(policy),
               "risk_inputs": {"source": "EXISTING_PAPER_BROKER_ENVIRONMENT_POLICY",
                               "risk_pct": str(broker.risk_pct), "max_position_pct": str(broker.max_position_pct),
                               "max_total_exposure_pct": str(broker.max_total_exposure_pct),
                                **position_limits},
               "cash_ars": str(cash), "reserve_ars": str(reserve), "buffer_ars": str(buffer),
               "capital_ars": str(capital), "real_routes_used": []}
    return terms, amount, receipt


def _native_mark(ref, entry, day, at, *, latest=False):
    """Read only the required dated mark, preserving its first knowledge clock."""
    symbol = entry["symbol"]
    asset = ref.get("fci_asset_references", {}).get(symbol, {})
    history = ref.get("fci_nav_histories", {}).get(symbol, {})
    if ((asset.get("asset"), asset.get("market"), asset.get("currency"), asset.get("transport")) !=
            (symbol, "BCBA", "ARS", "IOL_REST")
            or not same_fund_description(asset.get("description"), entry["description"])
            or not same_fund_description(history.get("broker_description"), entry["description"])
            or aware_datetime(asset["observed_at"]) > at):
        raise ValueError("FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS")
    recent = ref.get("fci_nav_reads", {}).get(symbol)
    if not latest and exact_nav_conflict_receipt(recent, symbol, "ARS", day, at):
        raise ValueError(SAME_DAY_NAV_CONFLICT)
    marks = observed_history(history, symbol, "ARS", at)
    mark = _latest_native_mark(marks, day, at) if latest else marks.get(day.isoformat())
    if mark is None:
        if not latest and day.isoformat() in history["marks"]:
            raise ValueError(SAME_DAY_NAV_CONFLICT)
        raise ValueError(NAV_MISSING)
    if exact_nav_conflict_receipt(recent, symbol, "ARS", mark["valuation_date"], at):
        raise ValueError(SAME_DAY_NAV_CONFLICT)
    return mark


def _native_obligation_mark(ref, entry, day, at, waiting_code):
    try:
        return _native_mark(ref, entry, day, at)
    except ValueError as exc:
        if str(exc) != NAV_MISSING:
            raise
    symbol = entry["symbol"]
    read = ref.get("fci_nav_reads", {}).get(symbol)
    history = ref["fci_nav_histories"][symbol]
    # Even after the publication floor, a same-day empty response can be
    # provisional. Confirm absence only on a later exact-dated empty read.
    day_text = day.isoformat()
    if (isinstance(read, dict)
            and (read.get("symbol"), read.get("market"), read.get("currency")) == (symbol, "BCBA", "ARS")
            and (read.get("state"), read.get("stage"), read.get("requested_valuation_date")) ==
                ("NO_BARS_RETURNED", "DAILY_BARS", day_text)
            and (history.get("requested_from"), history.get("requested_to"), history.get("last_read_state")) ==
                (day_text, day_text, "NO_BARS_RETURNED")
            and (read.get("attempted_at"), read.get("response_sha256")) ==
                (history["last_read_at"], history["last_response_sha256"])
            and aware_datetime(history["last_read_at"]).astimezone(TZ).date() > day):
        raise ValueError(NAV_MISSING)
    raise ValueError(waiting_code)


def _native_event_detail(entry, *, mark=None, **values):
    return {"schema": NATIVE_EVENT, "paper_only": True, "execution": "SIMULATION",
            "source": "LOCAL_PAPER_MODEL_NOT_BROKER_RECEIPT", "real_routes_used": [],
            "policy_sha256": digest(entry["paper_policy"]), **({"mark": mark} if mark else {}), **values}


def _native_allocation(paid, mark, policy):
    with localcontext() as ctx:
        ctx.prec = 64
        price = decimal_value(mark["nav"], "FCI_NAV_INVALID", positive=True)
        fee = Decimal(policy["subscription_fee_ars"])
        units = ((paid - fee) / price).quantize(Decimal(policy["unit_increment"]), rounding=ROUND_DOWN)
        if units <= 0:
            raise ValueError("FCI_PAPER_AMOUNT_BELOW_UNIT")
        return {"units": str(units), "subscription_fee_ars": str(fee),
                "residual_cash_ars": str(paid - fee - units * price)}


def _native_value(allocation, mark):
    with localcontext() as ctx:
        ctx.prec = 64
        return Decimal(allocation["units"]) * Decimal(mark["nav"]) + Decimal(allocation["residual_cash_ars"])


def _native_redemption_schedule(opening_detail, requested_at):
    request_day = aware_datetime(requested_at).astimezone(TZ).date()
    days = json.loads(opening_detail)["fci_entry_v1"]["redemption_terms"]["business_days"]
    schedule = {"expected_valuation_date": request_day.isoformat(),
                "redemption_due_date": business_date(request_day, days).isoformat()}
    # For T+0 the first possible date is the valuation day. A same-day
    # publication still needs the close clock and a verified exact NAV.
    return {**schedule, "redemption_earliest_settlement_date": schedule["redemption_due_date"]}


def _redemption_window(at, request_day, due, policy):
    local = at.astimezone(TZ)
    return (local.date() >= due and valuation_complete(request_day, at)
            and not _native_session_error(at, policy, entry=False)
            and local.strftime("%H:%M") >= policy["settlement_hhmm"])


def native_advancement(store, db, lifecycle_id, at, ref, *, assessment=None):
    """Produce deterministic model transitions under the existing ledger lock."""
    rows = list(iter_fund_event_rows(db, lifecycle_id))
    opening = rows[0]
    entry = json.loads(opening["detail_json"])["fci_entry_v1"]
    policy = entry["paper_policy"]
    state = rows[-1]["to_state"]
    if entry.get("schema") != NATIVE_SCHEMA:
        raise ValueError("FCI_NATIVE_OPENING_REQUIRED")
    validated = _validate_native_lifecycle_rows(db, lifecycle_id, at, rows)
    if aware_datetime(rows[-1]["occurred_at"]) > at:
        raise ValueError("FCI_NATIVE_CLOCK_REWIND")
    proposed = []
    def add(state, *, mark=None, amount="0", **detail):
        proposed.append({"state": state, "amount": amount,
                         "detail": _native_event_detail(entry, mark=mark, **detail)})
    if state in {"SUBSCRIBE_REQUESTED", "PENDING"}:
        day = aware_datetime(opening["occurred_at"]).astimezone(TZ).date()
        if not valuation_complete(day, at):
            # Keep the original commitment until the valuation is complete.
            return proposed
        mark = _native_obligation_mark(ref, entry, day, at, SUBSCRIPTION_WAITING_NAV)
        if state == "SUBSCRIBE_REQUESTED":
            add("PENDING")
        add("NAV_APPLIED", mark=mark)
        allocation = _native_allocation(-Decimal(opening["amount"]), mark, policy)
        add("SETTLED", mark=mark, **allocation)
        return proposed
    settled = next((json.loads(row["detail_json"]) for row in rows if row["to_state"] == "SETTLED"), None)
    if state in {"SETTLED", "NAV_MARKED"}:
        today = at.astimezone(TZ).date()
        day = business_date(today, -1)
        request_day = business_date(aware_datetime(opening["occurred_at"]).astimezone(TZ).date(),
                                    policy["holding_horizon_business_days"])
        request_due = today >= request_day and not _native_session_error(at, policy)
        try:
            latest_mark = _native_mark(ref, entry, day, at, latest=True)
        except ValueError as exc:
            if not request_due or str(exc) != NAV_MISSING:
                raise
            # The established holding supplies the units. The next step
            # requires the exact redemption-date NAV before any cash is credited.
            latest_mark = None
        last_mark = validated["mark"]
        decision = {}
        if request_due and treasury.enabled():
            # A rebuilt cache may have lost the first observation. A review
            # cannot reprice a date already booked or regress over a newer NAV.
            if latest_mark is not None:
                if latest_mark["valuation_date"] < last_mark["valuation_date"]:
                    latest_mark = None
                elif latest_mark["valuation_date"] == last_mark["valuation_date"]:
                    if Decimal(latest_mark["nav"]) != Decimal(last_mark["nav"]):
                        raise ValueError(SAME_DAY_NAV_CONFLICT)
                    latest_mark = last_mark
            net = ((_native_value(settled, latest_mark) - Decimal(policy["redemption_fee_ars"]))
                   .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if latest_mark else None)
            review = treasury.review(store, db, entry, at, -Decimal(opening["amount"]), net, latest_mark)
            request_due = review["request"]
            decision["review"] = review
            if assessment is not None:
                assessment.update(review)
        if latest_mark is not None and latest_mark["valuation_date"] > last_mark["valuation_date"]:
            add("NAV_MARKED", mark=latest_mark, **decision)
        if request_due:
            due = business_date(today, entry["redemption_terms"]["business_days"])
            add("REDEEM_REQUESTED", units=settled["units"], due_date=due.isoformat(), **decision)
        return proposed
    if state == "REDEEM_REQUESTED":
        requested = rows[-1]
        request_day = aware_datetime(requested["occurred_at"]).astimezone(TZ).date()
        due = business_date(request_day, entry["redemption_terms"]["business_days"])
        if not _redemption_window(at, request_day, due, policy):
            return []
        mark = _native_obligation_mark(ref, entry, request_day, at, REDEMPTION_WAITING_NAV)
        value = _native_value(settled, mark)
        fee = Decimal(policy["redemption_fee_ars"])
        cash = (value - fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if cash <= 0:
            raise ValueError("FCI_NATIVE_REDEMPTION_CASH_INVALID")
        add("REDEEMED", mark=mark, amount=str(cash), units=settled["units"], redemption_fee_ars=str(fee),
            rounding_cash_ars=str(cash - (value - fee)), due_date=due.isoformat())
    return proposed


def validate_native_lifecycle(db, lifecycle_id, at):
    """Recompute native PAPER economics from immutable model/source snapshots.

    This verifies local accounting integrity, not external account authority.
    It never consumes the current source file when checking a past cash event.
    """
    return _validate_native_lifecycle_rows(db, lifecycle_id, at, iter_fund_event_rows(db, lifecycle_id))


def _validate_native_lifecycle_rows(db, lifecycle_id, at, event_rows):
    # Private reuse of the same locked rows by native_advancement. Public
    # replay always reads the durable ledger itself; no caller-supplied proof.
    from rc6_fund_nav_history import nav_text, observed_iol_redemption_terms
    from rc6_paper_family_lifecycle import TRANSITIONS, PaperFundTerms, fund_subscription_detail
    rows = [row for row in event_rows if aware_datetime(row["occurred_at"]) <= aware_datetime(at)]
    if not rows:
        raise ValueError("FCI_NATIVE_OPENING_REQUIRED")
    opening = rows[0]
    detail = json.loads(opening["detail_json"])
    entry = detail["fci_entry_v1"]
    policy = entry["paper_policy"]
    root = db.execute("SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?", (lifecycle_id,)).fetchone()
    if (entry["schema"] != NATIVE_SCHEMA or policy.get("schema") != NATIVE_PAPER_POLICY["schema"]
            or policy != NATIVE_PAPER_POLICY or entry["real_routes_used"] != []
            or entry.get("paper_policy_sha256") != digest(policy)
            or entry["dataset_id"] != identity_from_connection(db)["dataset_id"]
            or (entry["market"], entry["currency"]) != ("BCBA", "ARS")
            or entry["redemption_terms"] != observed_iol_redemption_terms(entry["symbol"], "ARS", opening["occurred_at"])
            or opening["to_state"] != "SUBSCRIBE_REQUESTED" or Decimal(opening["amount"]) >= 0
            or not root or (root["family"], root["instrument"], root["currency"]) != ("FCI", entry["symbol"], "ARS")):
        raise ValueError("FCI_NATIVE_OPENING_SCOPE_INVALID")
    if aware_datetime(root["updated_at"]) <= aware_datetime(at) and (
            root["state"] != rows[-1]["to_state"]
            or aware_datetime(root["updated_at"]) != aware_datetime(rows[-1]["occurred_at"])
            or Decimal(root["ledger_total"]) != sum((Decimal(row["amount"]) for row in rows), Decimal(0))):
        raise ValueError("FCI_NATIVE_EVENT_INVALID")
    paid = -Decimal(opening["amount"])
    expected_terms = PaperFundTerms(entry["symbol"], "FCI", "ARS", "BCBA", "INMEDIATA", "IOL_NATIVE_SYMBOL_PAPER_V2",
                                   paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
                                   paper_subscription_min=policy["subscription_min_ars"],
                                   paper_amount_unit=policy["subscription_amount_unit_ars"])
    expected_terms.subscription_amount(paid)
    if any(detail.get(key) != value for key, value in fund_subscription_detail(expected_terms, paid).items()):
        raise ValueError("FCI_NATIVE_OPENING_SCOPE_INVALID")
    allocation = None
    requested = None
    mark = None
    realized = None
    prior = opening
    for row in rows[1:]:
        event = json.loads(row["detail_json"])
        state = row["to_state"]
        if (row["family"] != "FCI" or row["from_state"] != prior["to_state"]
                or state not in TRANSITIONS["FCI"].get(row["from_state"], ())
                or aware_datetime(row["occurred_at"]) < aware_datetime(prior["occurred_at"])
                or event.get("schema") != NATIVE_EVENT or event.get("paper_only") is not True
                or event.get("execution") != "SIMULATION"
                or event.get("source") != "LOCAL_PAPER_MODEL_NOT_BROKER_RECEIPT"
                or event.get("policy_sha256") != digest(policy) or event.get("real_routes_used") != []
                or (state != "REDEEMED" and Decimal(row["amount"]) != 0)):
            raise ValueError("FCI_NATIVE_EVENT_INVALID")
        # A missing mark must never reuse the previous valuation. A
        # request alone has no authority to introduce a different NAV.
        requires_mark = state in {"NAV_APPLIED", "SETTLED", "NAV_MARKED", "REDEEMED"}
        if requires_mark != ("mark" in event) or requires_mark and not isinstance(event["mark"], dict):
            raise ValueError("FCI_NATIVE_MARK_INVALID")
        if requires_mark:
            prior_mark = mark
            mark = event["mark"]
            nav_text(mark["nav"])
            native = aware_datetime(mark["provider_bar_at"])
            known = aware_datetime(mark["known_at"])
            day = native.astimezone(TZ).date()
            if (mark["valuation_date"] != day.isoformat()
                    or not valid_nav_clock(day, native, known) or "conflict_known_at" in mark
                    or not valid_nav_confirmation(entry["symbol"], entry["currency"], mark)
                    or known > aware_datetime(row["occurred_at"])
                    or not re.fullmatch(r"[0-9a-f]{64}:" + re.escape(entry["symbol"]) + ":" + mark["valuation_date"], mark["reference"])):
                raise ValueError("FCI_NATIVE_MARK_INVALID")
            if state == "SETTLED" and mark != prior_mark:
                raise ValueError("FCI_NATIVE_MARK_INVALID")
            if state in {"NAV_APPLIED", "SETTLED"} and day != aware_datetime(opening["occurred_at"]).astimezone(TZ).date():
                raise ValueError("FCI_NATIVE_ALLOCATION_VALUATION_DAY_INVALID")
            marking_date = aware_datetime(row["occurred_at"]).astimezone(TZ).date()
            if state == "NAV_MARKED" and (not business_date(marking_date, -1) <= day < marking_date
                    or allocation is None or prior_mark is None
                    or mark["valuation_date"] <= prior_mark["valuation_date"]):
                raise ValueError("FCI_NATIVE_MARK_VALUATION_DAY_INVALID")
        if state == "SETTLED":
            expected = _native_allocation(paid, mark, policy)
            if any(event.get(key) != value for key, value in expected.items()):
                raise ValueError("FCI_NATIVE_ALLOCATION_INVALID")
            allocation = event
        if state == "REDEEM_REQUESTED":
            requested = row
            if allocation is None or event["units"] != allocation["units"]:
                raise ValueError("FCI_NATIVE_REDEMPTION_UNITS_INVALID")
        if state == "REDEEMED":
            if allocation is None or requested is None:
                raise ValueError("FCI_NATIVE_REDEMPTION_SEQUENCE_INVALID")
            request_day = aware_datetime(requested["occurred_at"]).astimezone(TZ).date()
            due = business_date(request_day, entry["redemption_terms"]["business_days"])
            stamp = aware_datetime(row["occurred_at"]).astimezone(TZ)
            value = _native_value(allocation, mark)
            fee = Decimal(policy["redemption_fee_ars"])
            expected = (value - fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if (not _redemption_window(stamp, request_day, due, policy)
                    or mark["valuation_date"] != request_day.isoformat()
                    or event["units"] != allocation["units"] or Decimal(row["amount"]) != expected
                    or Decimal(event["redemption_fee_ars"]) != fee
                    or Decimal(event["rounding_cash_ars"]) != expected - (value - fee)):
                raise ValueError("FCI_NATIVE_REDEMPTION_CASH_INVALID")
            realized = expected - paid
        prior = row
    value = _native_value(allocation, mark) if allocation is not None else paid
    return {"state": rows[-1]["to_state"], "paid": paid, "value": value,
            "mark": mark, "realized": realized, "entry": entry}


def pending_native_observation(lifecycle, at, ref):
    """Read the two independent clocks for the exact obligation, without advancing it."""
    state = lifecycle["state"]
    if state not in {"SUBSCRIBE_REQUESTED", "PENDING", "REDEEM_REQUESTED"}:
        return {}
    redemption = state == "REDEEM_REQUESTED"
    raw = lifecycle["detail_json"]
    entry = json.loads(raw)["fci_entry_v1"]
    requested = aware_datetime(lifecycle["redemption_at" if redemption else "opening_at"])
    if (entry["schema"] != NATIVE_SCHEMA or entry["symbol"] != lifecycle["instrument"]
            or entry["paper_policy"] != NATIVE_PAPER_POLICY or requested > at):
        raise ValueError("FCI_NATIVE_OPENING_SCOPE_INVALID")
    day = requested.astimezone(TZ).date()
    complete = valuation_complete(day, at)
    result = dict(expected_valuation_date=day.isoformat(), lifecycle_state=state,
                  obligation_clock="VALUATION_COMPLETE" if complete else "BEFORE_PUBLICATION",
                  obligation_nav="NOT_DUE" if not complete else "UNVERIFIED")
    if redemption:
        schedule = _native_redemption_schedule(raw, requested)
        result.update(schedule)
        policy = entry["paper_policy"]
        window = _redemption_window(at, day, datetime.fromisoformat(schedule["redemption_due_date"]).date(), policy)
        result.update(obligation_clock="SETTLEMENT_WINDOW" if window else "WAIT_SETTLEMENT_WINDOW",
                      settlement_hhmm=policy["settlement_hhmm"])
    if complete:
        try:
            mark = _native_mark(ref, entry, day, at)
            if mark["valuation_date"] == day.isoformat():
                result["obligation_nav"] = "DATED_MARK_OBSERVED"
        except (KeyError, ValueError, TypeError) as exc:
            if str(exc) == SAME_DAY_NAV_CONFLICT:
                result["obligation_nav"] = "CONFLICT"
            elif str(exc) == NAV_MISSING:
                result["obligation_nav"] = "MISSING"
    return result


def _native_tick(store, at, ref, report, *, allow_new_entries=True):
    from rc6_paper_family_lifecycle import FamilyPaperExecutor
    executor = FamilyPaperExecutor(store)
    assets = ref.get("fci_asset_references", {})
    with store.connect() as db:
        existing = db.execute("""SELECT l.lifecycle_id,l.instrument,l.state,e.detail_json,
            e.occurred_at AS opening_at,
            (SELECT r.occurred_at FROM paper_family_lifecycle_events r
             WHERE r.lifecycle_id=l.lifecycle_id AND r.to_state='REDEEM_REQUESTED'
             ORDER BY r.rowid DESC LIMIT 1) AS redemption_at
            FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
            WHERE l.family='FCI' AND e.to_state='SUBSCRIBE_REQUESTED'
              AND (l.state<>'REDEEMED' OR l.lifecycle_id GLOB ?)""",
              (PREFIX + at.astimezone(TZ).date().isoformat() + ":*",)).fetchall()
    native = [row for row in existing if json.loads(row["detail_json"]).get("fci_entry_v1", {}).get("schema") == NATIVE_SCHEMA]
    active_symbols = {row["instrument"] for row in native if row["state"] != "REDEEMED"}
    candidates = {key for key, asset in assets.items()
                      if isinstance(key, str) and re.fullmatch(r"[A-Z0-9._-]{1,40}", key)
                      and (not isinstance(asset, dict) or asset.get("currency") in (None, "ARS"))}
    symbols = sorted(active_symbols) + sorted(candidates - active_symbols)
    selected_symbols = symbols[:64] if allow_new_entries else sorted(active_symbols)[:64]
    results = []
    for symbol in selected_symbols:
        item = {"symbol": symbol, "state": "HOLD", "real_routes_used": []}
        # Display first-receipt and valuation clocks separately from poll time.
        # A bad symbol loses its own diagnostics, not the rest of the cohort.
        try:
            from rc6_fund_nav_history import nav_attempt, observed_iol_redemption_terms
            history = ref.get("fci_nav_histories", {}).get(symbol)
            if history:
                marks = observed_history(history, symbol, "ARS", at)
                if marks:
                    latest_mark = marks[max(marks)]
                    item.update(source="IOL_REST_NATIVE_DAILY_NAV", nav_valuation_date=latest_mark["valuation_date"],
                                nav_provider_at=latest_mark["provider_bar_at"], nav_value=latest_mark["nav"],
                                nav_known_at=latest_mark["known_at"], last_read_at=history["last_read_at"])
            reads = ref.get("fci_nav_reads")
            if isinstance(reads, dict):
                item.update(nav_attempt(reads.get(symbol), symbol, "ARS", at, history))
            redemption = observed_iol_redemption_terms(symbol, "ARS", at)
            if redemption:
                item.update(redemption_business_days=redemption["business_days"], redemption_known_at=redemption["known_at"])
        except (ValueError, TypeError, KeyError, OSError):
            pass
        try:
            active = [row for row in native if row["instrument"] == symbol and row["state"] != "REDEEMED"]
            key = PREFIX + at.astimezone(TZ).date().isoformat() + ":" + symbol
            if len(active) > 1:
                raise ValueError("FCI_AMBIGUOUS_ACTIVE_LIFECYCLE")
            if active:
                lifecycle = active[0]
                result = executor.advance_native_fund(lifecycle["lifecycle_id"])
                state = result["state"]
                item.update(state=state, lifecycle_id=lifecycle["lifecycle_id"], code="FCI_NATIVE_PAPER_" + state)
                if result.get("review"):
                    item.update(code=result["review"]["code"], review=result["review"])
                if state in {"SUBSCRIBE_REQUESTED", "PENDING"} and result["idempotent"]:
                    valuation_day = aware_datetime(lifecycle["opening_at"]).astimezone(TZ).date()
                    item.update(code=SUBSCRIPTION_WAITING_NAV, lifecycle_state=state,
                                expected_valuation_date=valuation_day.isoformat())
                elif state in {"REDEEM_REQUESTED", "REDEEMED"}:
                    requested_at = lifecycle["redemption_at"]
                    if state == "REDEEM_REQUESTED":
                        requested_at = requested_at or result["updated_at"]
                        if result["idempotent"]:
                            item["code"] = "FCI_NATIVE_PAPER_REDEMPTION_WAITING_WINDOW"
                    if requested_at:
                        item.update(_native_redemption_schedule(lifecycle["detail_json"], requested_at))
            elif any(row["lifecycle_id"] == key for row in native):
                item.update(state="REDEEMED", lifecycle_id=key, code="FCI_SESSION_ALREADY_COMPLETED")
            elif not allow_new_entries:
                # No new debit can result from a continuity-only tick even
                # if the active set changed or became inconsistent.
                raise ValueError("FCI_NATIVE_CONTINUITY_ONLY")
            else:
                result = executor.subscribe_current_fund(native_symbol=symbol)
                item.update(state=result["state"], lifecycle_id=key, code="FCI_PAPER_SUBSCRIPTION_RECORDED")
        except Exception as exc:
            code = str(exc).split(" ", 1)[0]
            item["code"] = code if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", code) else "FCI_RUNTIME_INPUT_OR_LEDGER_INVALID"
            wait_codes = {SUBSCRIPTION_WAITING_NAV, REDEMPTION_WAITING_NAV}
            if active and item["code"] in wait_codes | {NAV_MISSING, SAME_DAY_NAV_CONFLICT}:
                lifecycle = active[0]
                event_at = (lifecycle["redemption_at"] if lifecycle["state"] == "REDEEM_REQUESTED"
                            else lifecycle["opening_at"] if lifecycle["state"] in {"SUBSCRIBE_REQUESTED", "PENDING"} else None)
                if event_at:
                    item.update(lifecycle_id=lifecycle["lifecycle_id"], lifecycle_state=lifecycle["state"],
                                expected_valuation_date=aware_datetime(event_at).astimezone(TZ).date().isoformat())
                    if item["code"] in wait_codes:
                        item["state"] = lifecycle["state"]
                if lifecycle["state"] == "REDEEM_REQUESTED" and event_at:
                    item.update(_native_redemption_schedule(lifecycle["detail_json"], event_at))
        if (len(active) == 1 and item.get("state") in {"HOLD", active[0]["state"]}
                and item.get("expected_valuation_date")):
            try:
                item.update(pending_native_observation(active[0], at, ref))
            except (TypeError, ValueError, KeyError, OverflowError):
                item["obligation_nav"] = "UNVERIFIED"
        results.append(item)
    report.update(instrument_results=results, paper_policy=NATIVE_PAPER_POLICY["schema"], mandated_classes=0,
                  unevaluated_instruments=max(0, len(symbols) - len(results)))
    successes = [item for item in results if item["state"] != "HOLD"]
    if successes:
        report.update({k: v for k, v in successes[0].items() if k != "code"})
        return successes[0]["code"]
    return results[0]["code"] if results else "FCI_NATIVE_INVENTORY_EMPTY"


def _typed_tick_hold(exc):
    code = str(exc).split(" ", 1)[0]
    return (code if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", code)
            else "FCI_RUNTIME_INPUT_OR_LEDGER_INVALID")


def _reference_for_tick(store, report):
    ref, _, _ = _reference(store)
    assets = ref.get("fci_asset_references")
    if not isinstance(assets, dict):
        raise ValueError("FCI_NATIVE_INVENTORY_INVALID")
    report["native_symbols"] = len(assets)
    report["native_ars"] = sum(isinstance(row, dict) and row.get("currency") == "ARS" for row in assets.values())
    return ref


def _mixed_tick(store, at, report, attested_rows):
    """Existing mixed routes: isolate their mandatory settlement work, no debit.

    A bad/missing attested batch is never authority to abandon a native
    obligation. Nor can a native success mask an attested HOLD.
    """
    attested = {"state": "HOLD", "code": "FCI_AMBIGUOUS_ACTIVE_LIFECYCLE"}
    if len(attested_rows) == 1:
        opening = attested_rows[0]
        attested.update(symbol=opening["instrument"], lifecycle_id=opening["lifecycle_id"],
                        lifecycle_state=opening["state"])
        try:
            state = _advance(store, opening)
            if state == opening["state"]:
                raise ValueError(SETTLEMENT_RECEIPT_REQUIRED)
            attested.update(state=state, code="FCI_ATTESTED_SETTLEMENT")
        except Exception as exc:
            attested["code"] = _typed_tick_hold(exc)
    report["native_entry_hold"] = "FCI_MIXED_ACTIVE_LIFECYCLES"
    try:
        ref = _reference_for_tick(store, report)
        native_code = _native_tick(store, at, ref, report, allow_new_entries=False)
    except Exception as exc:
        native_code = _typed_tick_hold(exc)
    # Preserve the existing per-symbol native receipts. The aggregate is
    # always HOLD for this mixed-cut observation, including both successes.
    # The next independent tick can use normal entry gates on a clean book.
    # No active mandate was inspected; a native sub-report's default zero
    # would misrepresent its current availability during mixed continuity.
    report.pop("mandated_classes", None)
    report.update(state="HOLD", attested_result=attested, native_continuity_code=native_code)
    return "FCI_MIXED_LIFECYCLE_CONTINUITY_HOLD"


def _tick(store, at, report):
    from rc6_paper_family_lifecycle import FamilyPaperExecutor
    key = PREFIX + at.astimezone(TZ).date().isoformat()
    with store.connect() as db:
        active = db.execute("""SELECT l.lifecycle_id,l.instrument,l.state,e.detail_json
          FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
          WHERE l.family='FCI' AND l.lifecycle_id GLOB ? AND e.to_state='SUBSCRIBE_REQUESTED'
            AND json_extract(e.detail_json,'$.fci_entry_v1.schema') IS NOT ?
            AND (l.state<>'REDEEMED' OR l.lifecycle_id=?) LIMIT 2""", (PREFIX + "*", NATIVE_SCHEMA, key)).fetchall()
        native_active = bool(db.execute("""SELECT 1
            FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
            WHERE l.family='FCI' AND e.to_state='SUBSCRIBE_REQUESTED'
              AND json_extract(e.detail_json,'$.fci_entry_v1.schema')=?
              AND l.state<>'REDEEMED' LIMIT 1""", (NATIVE_SCHEMA,)).fetchone())
    if native_active and active and (len(active) > 1 or active[0]["state"] != "REDEEMED"):
        return _mixed_tick(store, at, report, active)
    if len(active) > 1:
        raise ValueError("FCI_AMBIGUOUS_ACTIVE_LIFECYCLE")
    completed_attested = bool(active and active[0]["state"] == "REDEEMED")
    if active and not (completed_attested and native_active):
        opening = active[0]
        report.update(symbol=opening["instrument"], lifecycle_id=opening["lifecycle_id"], state=opening["state"])
        if completed_attested:
            return "FCI_SESSION_ALREADY_COMPLETED"
        # Settlement never depends on a new preopen or a new class mandate.
        state = _advance(store, opening)
        if state == opening["state"]:
            raise ValueError(SETTLEMENT_RECEIPT_REQUIRED)
        report["state"] = state
        return "FCI_ATTESTED_SETTLEMENT"
    ref = _reference_for_tick(store, report)
    from rc6_paper_family_lifecycle import _fund_market_error

    def native_continuity(reason, *, mandate_present=False):
        # An entry-route change is not authority to abandon outstanding
        # native subscriptions/redemptions. Continue their independently
        # validated lifecycle; no replacement subscription is permitted.
        report["native_entry_hold"] = reason
        code = _native_tick(store, at, ref, report, allow_new_entries=False)
        if mandate_present:
            report["mandated_classes"] = 1
        return code

    if completed_attested and native_active:
        return native_continuity("FCI_ATTESTED_SESSION_ALREADY_COMPLETED")
    try:
        mandate = _authority()
    except ValueError as exc:
        if str(exc) == "FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING":
            return _native_tick(store, at, ref, report)
        if native_active:
            return native_continuity("FCI_ENTRY_AUTHORITY_UNTRUSTED")
        raise ValueError(_fund_market_error(at) or str(exc)) from None
    if native_active:
        return native_continuity("FCI_ATTESTED_MANDATE_PRESENT", mandate_present=True)
    report["mandated_classes"] = 1
    if reason := _fund_market_error(at):
        raise ValueError(reason)
    symbol = mandate["channel"]["symbol"]
    if re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol):
        report["symbol"] = symbol
    result = FamilyPaperExecutor(store).subscribe_current_fund()
    report.update(state=result["state"], lifecycle_id=key)
    return "FCI_PAPER_SUBSCRIPTION_RECORDED"


def run_tick(store, at):
    """Isolate any source, DB or reporting fault from the caucion worker."""
    from be_paper_engine import FCI_PAPER_TICK_DETAIL_LIMIT

    report = {"evaluated_at": at.isoformat(), "state": "HOLD", "real_routes_used": [],
              "worker": "caucion_cash_sweep", "release": release_coordinates()}
    try:
        report["code"] = _tick(store, at, report)
    except Exception as exc:
        report["code"] = _typed_tick_hold(exc)
    try:
        raw = json.dumps(report, separators=(",", ":"))
        # Prefer the compact legacy form for a duplicate success over losing
        # a whole symbol. Empty, deferred and failed attempts are distinct.
        if len(raw.encode("utf-8")) > FCI_PAPER_TICK_DETAIL_LIMIT:
            for item in report.get("instrument_results", ()):
                if (item.get("nav_attempt_state") == "BARS_OBSERVED"
                        and item.get("nav_attempt_at") == item.get("last_read_at")):
                    for field in ("nav_attempt_state", "nav_attempt_at", "nav_attempt_stage"):
                        item.pop(field, None)
            raw = json.dumps(report, separators=(",", ":"))
        while len(raw.encode("utf-8")) > FCI_PAPER_TICK_DETAIL_LIMIT and report.get("instrument_results"):
            report["instrument_results"].pop()
            report["truncated_instruments"] = report.get("truncated_instruments", 0) + 1
            raw = json.dumps(report, separators=(",", ":"))
        store.event("FCI_PAPER_TICK", raw)
    except Exception:
        LOG.warning("FCI_PAPER_TICK_RECEIPT_UNAVAILABLE")
    return report

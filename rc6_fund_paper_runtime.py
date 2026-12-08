"""FCI PAPER on the existing liquidity worker. No provider or order client.

One explicit, release/account/dataset-scoped class mandate per ART session.
The read-only operator receipt binds the exact official IOL mapping, channel
terms, four source documents and budget. The local collector can corroborate
the NAV, never authorize a class. Settlement has its own signer and clock.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import re
import stat

from bs_instrument_contracts import aware_datetime, decimal_value
from cg_paper_workspace import artifact_root, identity_from_connection
from co_market_sessions_hf6 import TZ
from rc6_fund_nav_history import business_date, digest, observed_history, same_fund_description
from rc6_fund_paper_allocator import FundAllocationBudget, FundAllocationEvidence, FundNavMark
from rc6_fund_paper_reconciler import FundClassEvidence, FundReceipt, fund_evidence_digest
from rc6_fund_paper_strategy import (
    FundCashStrategyRisk, FundSourceBinding, assess_paper_fund_strategy, evidence_binding_sha256,
)
from rc6_fund_source_quarantine import (
    FundSourceFact, SETTLEMENT_RECEIPT_REQUIRED, _settlement_authority_pins, inspect_fund_source_bundle,
)
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX as PREFIX
from rc6_ppi_native_request_receipt import release_coordinates
from scripts import rc6_operator_paper_rearm as operator

ENTRY = "paper-fci-entry-v1.json"
SETTLEMENT = "paper-fci-settlement-v1.json"
SCHEMA = "rc6.fci.paper-entry.v1"
MAX_REFERENCE = 8 * 1024 * 1024
LOG = logging.getLogger("paper.fci")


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
    root = Path(os.getenv("POROTA_IOL_SHADOW_ROOT", Path(store.path).parent.parent / "market"))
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


def locked_decision(broker, db, source, at):
    """Use only the locked PAPER balances and the contract from the canonical catalog."""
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
    if len(opened) + len(futures) >= broker.max_positions:
        raise ValueError("FCI_POSITION_CAP")
    exposure = sum(Decimal(p["entry_price"]) * Decimal(p["quantity"]) * broker._position_multiplier(p)
                   for p in opened if p["currency"] == "ARS") + broker._future_exposure("ARS", connection=db, as_of=at)
    if exposure + amount > capital * broker.max_total_exposure_pct:
        raise ValueError("FCI_TOTAL_EXPOSURE_CAP")
    # A fund has no executable stop. Reserve the full principal, including through redemption.
    capacity = portfolio_capacity(broker, "ARS", at, candidate_risk=amount, connection=db)
    if not capacity.admitted:
        raise ValueError(capacity.reason)
    detail = {"account_scope_sha256": mandate["account_scope_sha256"],
              "class_evidence": asdict(ce), "class_evidence_sha256": fund_evidence_digest(ce),
              "source_sha256": digest(mandate), "binding_sha256": binding.binding_sha256,
              "calendar_date": evidence.calendar_date, "cutoff_hhmm": evidence.cutoff_local_hhmm,
              "redemption_lead_days": evidence.redemption_lead_days, "redemption_fee": fee.fields["redemption_fee"],
              "nav_valuation_date": mark["valuation_date"], "nav_known_at": mark["known_at"],
              "cafci_class_id": mandate["channel"]["cafci_class_id"], "strategy": decision.strategy,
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


def prepare_entry(store, at):
    _gate(at)
    ref, path, info = _reference(store)
    return _source(ref, at), (path, info)


def final_check(source, file_version, at):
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


def _tick(store, at, report):
    from rc6_paper_family_lifecycle import FamilyPaperExecutor
    key = PREFIX + at.astimezone(TZ).date().isoformat()
    with store.connect() as db:
        active = db.execute("""SELECT l.lifecycle_id,l.instrument,l.state,e.detail_json
          FROM paper_family_lifecycle l JOIN paper_family_lifecycle_events e USING(lifecycle_id)
          WHERE l.family='FCI' AND l.lifecycle_id GLOB ? AND e.to_state='SUBSCRIBE_REQUESTED'
            AND (l.state<>'REDEEMED' OR l.lifecycle_id=?) LIMIT 2""", (PREFIX + "*", key)).fetchall()
    if len(active) > 1:
        raise ValueError("FCI_AMBIGUOUS_ACTIVE_LIFECYCLE")
    if active:
        opening = active[0]
        report.update(symbol=opening["instrument"], lifecycle_id=opening["lifecycle_id"], state=opening["state"])
        if opening["state"] == "REDEEMED":
            return "FCI_SESSION_ALREADY_COMPLETED"
        # Settlement never depends on a new preopen or a new class mandate.
        state = _advance(store, opening)
        if state == opening["state"]:
            raise ValueError(SETTLEMENT_RECEIPT_REQUIRED)
        report["state"] = state
        return "FCI_ATTESTED_SETTLEMENT"
    ref, _, _ = _reference(store)
    assets = ref.get("fci_asset_references")
    if not isinstance(assets, dict) or any(
            (row["asset"], row["market"], row["transport"]) != (key, "BCBA", "IOL_REST")
            or aware_datetime(row["observed_at"]) > at for key, row in assets.items()):
        raise ValueError("FCI_NATIVE_INVENTORY_INVALID")
    report["native_symbols"] = len(assets)
    report["native_ars"] = sum(row["currency"] == "ARS" for row in assets.values())
    from rc6_paper_family_lifecycle import _fund_market_error
    try:
        mandate = _authority()
    except ValueError as exc:
        if str(exc) == "FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING":
            report["mandated_classes"] = 0
        raise ValueError(_fund_market_error(at) or str(exc)) from None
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
    report = {"evaluated_at": at.isoformat(), "state": "HOLD", "real_routes_used": [],
              "worker": "caucion_cash_sweep", "release": release_coordinates()}
    try:
        report["code"] = _tick(store, at, report)
    except Exception as exc:
        code = str(exc).split(" ", 1)[0]
        report["code"] = (code if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", code)
                          else "FCI_RUNTIME_INPUT_OR_LEDGER_INVALID")
    try:
        store.event("FCI_PAPER_TICK", json.dumps(report, separators=(",", ":")))
    except Exception:
        LOG.warning("FCI_PAPER_TICK_RECEIPT_UNAVAILABLE")
    return report

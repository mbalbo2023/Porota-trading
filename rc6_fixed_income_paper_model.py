"""Native IOL intraday PAPER model on dated, exact nominal economics.

This uses the version-locked PAPER v1 debt model and dated assumptions,
without an operational dependency on the retired experiment.
It does not attest issuer terms, account tariffs, OOS edge or actual payments.
The PAPER broker still owns cash/risk and its independent signed Book2 sale.
"""
from __future__ import annotations
from rc6_iol_observation_paths import observation_root

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import os
import stat
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from bs_instrument_contracts import aware_datetime, decimal_value

SCHEMA = "rc6.fi-native-iol-intraday-paper-model.v1"
EVIDENCE_SCHEMA = "rc6.fi-native-iol-intraday-input.v2"
AUTHORITY = "VERSIONED_PAPER_INTRADAY_MODEL_IOL_DATED_NOMINAL_ECONOMICS"
FAMILIES = frozenset({"BONOS", "LETRAS", "OBLIGACIONES"})
STRATEGY_IDS = {family: "FI_NATIVE_INTRADAY_" + family + "_PAPER_V1" for family in FAMILIES}
PROPOSAL_POLICY = "PRE_REVIEW_FULL_PRINCIPAL_V1"
_MAX_REFERENCE_BYTES = 8 * 1024 * 1024


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)


def digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def policy_digest():
    import rc6_fixed_income_paper_contract as debt
    import rc6_fixed_income_terms_contract as terms
    proposal = os.getenv("PAPER_FI_PROPOSAL_POLICY", "LEGACY")
    return digest({"schema": SCHEMA, "schedule": terms.SCHEDULE_SHA256,
                   "schedule_supplement": terms.SUPPLEMENT_SHA256,
                   "normalized_nominals": terms.ADAPTIVE_SHA256,
                   "schedule_review": terms.REVIEW_SHA256,
                   "quote_recovery": terms.QUOTE_RECOVERY_SHA256,
                   "issuer_checks": debt.debt_issuer.ISSUER_SHA256,
                   "treasury_terms_dec15": debt.debt_issuer.DEC15_SHA256,
                   "treasury_schedule_dec15": terms.LECAP_SHA256,
                   "market": terms.MARKET_SHA256, "max_quantity_vn": debt.MAX_QUANTITY,
                   **({"proposal": proposal} if proposal != "LEGACY" else {}),
                   "max_cash_ars": debt.MAX_CASH_ARS, "horizon_seconds": debt.HORIZON.total_seconds(),
                   "entry_model": "EXISTING_DEBT_SHADOW_LIQUIDITY_MODEL",
                   "depth_unit": "PAPER_ASSUMED_VN", "payments": "NO_PROJECTED_CASH_BOOKING"})


def _reference_path(store):
    from rc6_iol_family_reference import DEFAULT_ROOT
    fallback = Path(store.path).parent.parent / "market" if store is not None else DEFAULT_ROOT
    root = observation_root(fallback)
    return root / "iol_family_reference_latest.json"


def reference_snapshot(store=None):
    """Read the existing bounded collector output; no query or new freshness."""
    path = _reference_path(store)
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_REFERENCE_BYTES + 1)
        if len(raw) > _MAX_REFERENCE_BYTES:
            raise ValueError("FI_MODEL_REFERENCE_OVERSIZE")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("FI_MODEL_REFERENCE_INVALID")
        return result
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE") from exc


def _reference_version(meta):
    if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= _MAX_REFERENCE_BYTES:
        raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE")
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


@lru_cache(maxsize=1)
def _reference_route_index(path, version):
    """One bounded index per collector publication, never a cached decision."""
    import rc6_fixed_income_paper_contract as debt
    with path.open("rb") as stream:
        if _reference_version(os.fstat(stream.fileno())) != version:
            raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE")
        # The verified stat size bounds this read as well as the 8 MiB cap.
        # Read one extra byte to detect growth without preallocating 8 MiB.
        raw = stream.read(version[2] + 1)
        if len(raw) != version[2] or _reference_version(os.fstat(stream.fileno())) != version:
            raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE")
    routes = {}
    # Match the exact prefilter in debt._receipt_groups. Preserve *all* valid
    # FI families/currencies sharing the route (including future and invalid
    # clocks); the existing PIT selector will decide them at each call.
    for row in payload.get("records", ()) or ():
        if not isinstance(row, dict):
            continue
        key = debt._key(row)
        if key[1] not in debt.FAMILIES or not isinstance(key[0], str) or not debt.SYMBOL.fullmatch(key[0]):
            continue
        routes.setdefault((key[0], key[2], key[4]), []).append(row)
    return payload.get("source"), routes


def _nominal_reference_snapshot(store, key):
    path = _reference_path(store)
    try:
        version = _reference_version(path.stat())
    except FileNotFoundError:
        return {}  # Preserve the dated-source fallback when no collector exists.
    except (OSError, ValueError) as exc:
        raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE") from exc
    try:
        source, routes = _reference_route_index(path, version)
        # Only copy this route, not the entire publication. No mutable cache
        # objects escape into the economics model or its returned terms.
        snapshot = {"source": deepcopy(source), "records": deepcopy(routes.get((key[0], key[2], key[4]), []))}
        if _reference_version(path.stat()) != version:
            raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE")
        return snapshot
    except (OSError, ValueError) as exc:
        raise ValueError("FI_MODEL_REFERENCE_UNAVAILABLE") from exc


def nominal_terms(identity, contract, at, *, snapshot=None, store=None):
    """Resolve the approved dated source contract, never ticker-only fallback."""
    import rc6_fixed_income_paper_contract as debt
    from rc6_multisource_discovery import (
        FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256, dated_family_source_record,
    )
    at = aware_datetime(at)
    key = tuple(identity)
    if (len(key) != 5 or key[1] not in FAMILIES or key[2:] != ("BYMA", "ARS", "A-24HS")
            or contract is None or contract.key != key):
        raise ValueError("FI_MODEL_EXACT_NOMINAL_VARIANT_REQUIRED")
    snapshot = _nominal_reference_snapshot(store, key) if snapshot is None else snapshot
    prior = dated_family_source_record(FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256)
    prior_at = aware_datetime(prior["source_collection_through_utc"])
    base = None
    if at >= prior_at:
        for row in prior["families"][key[1]]["variants"]:
            if (tuple(row["identity"]) == key and
                    row["provider_flow_check"]["status"] == "RECONCILED_PROVIDER_CALCULATION"):
                base = {"lot": decimal_value(row["quote"]["display_units_per_lot"], "lot", positive=True),
                        "maturity": row["issuer_maturity_date"], "known_at": prior_at.isoformat(),
                        "source_at": row["provider_flow_measure"]["source_calculated_at"],
                        "flows": row["provider_calculated_flows_per_nominal"],
                        "reference": FAMILY_SOURCE_RECORD_SHA256}
    market = debt._market()
    market_at = aware_datetime(market["known_at"])
    row = market["instruments"].get(key[0]) if at >= market_at else None
    if row and tuple(row["identity"]) == key:
        base = {"lot": decimal_value(row["lot_vn"], "lot", positive=True),
                "maturity": row["maturity"], "known_at": market_at.isoformat(),
                "source_at": row["analytics_at"], "flows": row["flows_per_nominal"],
                "reference": debt.MARKET_SHA256, "anchor": row["last_lot_ars"]}
    receipt = debt._coverage_at(at).get(key)
    archived = debt._archived_schedule(receipt, key, at)
    if archived and (not base or aware_datetime(archived["known_at"]) > aware_datetime(base["known_at"])):
        base = archived
    groups = debt._receipt_groups(snapshot, at)
    try:
        terms = debt._schedule(groups.get(key, ()), snapshot.get("source"), key, base, at, receipt=receipt)
    except ValueError as exc:
        # An archived rejection is itself dated evidence. The original
        # archive can be present in the index before its collection time.
        if (str(exc) == "FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED" and receipt and receipt.get("reason")
                and tuple(receipt["identity"]) == key and aware_datetime(receipt["known_at"]) <= at):
            from rc6_fixed_income_terms_contract import _archived_reason
            raise ValueError(_archived_reason(receipt)) from exc
        raise
    if (contract.cash_multiplier * terms["lot"] != 1 or
            contract.quantity_step != terms.get("quantity_step", Decimal(1)) or
            contract.minimum_quantity != terms.get("minimum_quantity", Decimal(1))):
        raise ValueError("FI_MODEL_NOMINAL_CONTRACT_CONFLICT")
    return terms


def market_policy(store, identity, contract, at):
    """A released PAPER assumption replaces a missing private policy file."""
    from rc6_fixed_income_sale_authority import sale_release_anchor
    from rc6_iol_public_secondary_cost_model import native_debt_review_cost
    terms = nominal_terms(identity, contract, at, store=store)
    release = sale_release_anchor(os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"))
    costs = native_debt_review_cost(identity, at)
    if costs.binding_error(at):
        raise ValueError("FI_MARKET_SALE_PAPER_COST_UNVERIFIED")
    diagnostic = costs.diagnostic()
    return {"minimum_post_ack_ms": 0, "fee_policy_sha256": diagnostic.get("schedule_sha256", diagnostic["policy_sha256"]),
            "economic_policy_authority": AUTHORITY, "release_sha256": release,
            "nominal_source_reference": terms["reference"],
            "nominal_source_known_at": terms["known_at"],
            "depth_size_unit": "PAPER_ASSUMED_VN", "account_tariff_verified": False}, costs, policy_digest()


def quantity_proposal(contract, cost, at, *, depth_limit, entry_price, initial_cash, risk_pct):
    """Bound a proposal before review. The live account can only veto it later."""
    from rc6_fixed_income_paper_contract import MAX_CASH_ARS, MAX_QUANTITY
    minimum = contract.quantity(contract.minimum_quantity)
    step, available = contract.quantity_step, contract.quantity(depth_limit)
    price = decimal_value(entry_price, "buy", positive=True)
    fraction = decimal_value(risk_pct, "risk", positive=True)
    initial = decimal_value(initial_cash, "capital", positive=True)
    if (contract.family not in FAMILIES or contract.key[2:] != ("BYMA", "ARS", "A-24HS")
            or contract.key != cost.market_data_identity or cost.binding_error(at)
            or step != step.to_integral_value() or available > MAX_QUANTITY or fraction > 1):
        raise ValueError("FI_MODEL_PROPOSAL_INPUT_INVALID")
    budget = min(MAX_CASH_ARS, initial * fraction)
    # At most ten verified nominal units. Reprice each whole lot including
    # currency rounding. No fee proration or anticipated intraday rebate.
    qty = available
    while qty >= minimum:
        gross = price * contract.cash_multiplier * qty
        fee = cost.leg_cost(gross, decision_at=at)
        if gross + fee <= budget:
            return {"policy": PROPOSAL_POLICY, "price_with_slippage": str(price),
                    "initial_cash_ars": str(initial), "risk_fraction": str(fraction),
                    "ceiling_ars": str(budget), "depth_capped_vn": str(available),
                    "minimum_quantity_vn": str(minimum), "quantity_step": str(step),
                    "quantity_vn": str(contract.quantity(qty)), "entry_fee": str(fee),
                    "principal_at_risk": str(gross + fee), "account_capacity_granted": False,
                    "cost_policy_sha256": cost.diagnostic()["policy_sha256"]}
        qty -= step
    raise ValueError("FI_MODEL_PROPOSAL_BELOW_MINIMUM")


def strategy_inputs(store, quote, at, *, proposal_broker=None):
    from rc6_fixed_income_iol_evidence import iol_entry_market_evidence
    from rc6_fixed_income_runtime import quote_sha256
    from rc6_performance.costs import paper_quote_cost_contract
    import rc6_fixed_income_paper_contract as debt
    at = aware_datetime(at)
    key = quote.contract.key if quote.contract else ()
    iol_entry_market_evidence(quote, key, at)
    if key[3] in ("USD_MEP", "USD_CCL", "USD"):
        # A native two-sided observation supports a dimensionless spread.
        # Never substitute the ARS line's flows, lot, fees or allocation.
        reason = "FI_MODEL_NATIVE_QUOTE_ONLY"
        review = {"status": "NATIVE_QUOTE_ONLY", "identity": list(key),
                  "quote_currency": key[3], "payment_currency": None, "known_at": quote.observed_at,
                  "next_payment_date": None, "next_payment_per_vn": None, "maturity": None,
                  "bid": str(quote.bid), "ask": str(quote.ask), "book_at": quote.book_at,
                  "spread_bps": str(((quote.ask - quote.bid) / quote.ask * 10000).quantize(Decimal(".01"))),
                  "hold_reason": reason, "entry_authority": False, "coupon_cash_booked": False,
                  "risk": "Se observa el diferencial del libro. Faltan flujos y costos de la especie en esta moneda.",
                  "sources": ["IOL_REST:" + quote.iol_native_rest_book["receipt_sha256"]]}
        return {"paper_model": SCHEMA, "source_kind": "IOL_REST",
                "case": {"schema": debt.CASE_SCHEMA, "state": "HOLD", "reason": reason, "detail": {"investment_review": review}},
                "runtime_evidence": {"entry_authority": False, "paper_only": True, "real_routes_used": []}}
    terms = nominal_terms(key, quote.contract, at, store=store)
    # The model does not pass historical books to the broker. Its top, trade
    # and both clocks below are the same authenticated current IOL observation.
    book = {"symbol": key[0], "asset_type": key[1], "market": "BCBA", "currency": key[3],
            "term": "T1", "source": "IOL_REST",
            "units_per_lot": quote.iol_native_rest_book["asset"].get("units_per_lot"),
            "captured_at": quote.observed_at,
            "quote": {"bid": quote.bid, "ask": quote.ask, "bid_size": quote.bid_size,
                      "ask_size": quote.ask_size, "last": quote.last,
                      "provider_book_at": quote.book_at, "provider_observed_at": quote.trade_at}}
    case = debt._row(key, at.astimezone(debt.TZ).date().isoformat(), debt.OBSERVED, terms)
    costs = paper_quote_cost_contract(quote, at)
    if costs.binding_error(at):
        raise ValueError("FI_MODEL_PAPER_COST_UNVERIFIED")
    proposal = os.getenv("PAPER_FI_PROPOSAL_POLICY", "LEGACY")
    propose = None
    if proposal == PROPOSAL_POLICY:
        if (quote.metadata_source != "IOL_REST" or proposal_broker is None
                or proposal_broker.store is not store or not 0 <= proposal_broker.slippage < 1):
            raise ValueError("FI_MODEL_PROPOSAL_BROKER_UNVERIFIED")

        def propose(limit):
            price = proposal_broker._spot_fill_price(quote.ask, side="BUY", contract=quote.contract, at=at)
            return quantity_proposal(quote.contract, costs, at, depth_limit=limit, entry_price=price,
                                     initial_cash=proposal_broker.initial_balances["ARS"],
                                     risk_pct=proposal_broker.risk_pct)
    elif proposal != "LEGACY":
        raise ValueError("FI_MODEL_PROPOSAL_POLICY_UNVERIFIED")
    # Candidate v2 records only observed inputs, modeled entry costs and lot.
    # It does not calculate unused alternative exit outcomes. Broker admission
    # and the independent signed EXIT remain separate authority.
    from rc6_iol_public_secondary_cost_model import BASIS as CURRENT_NATIVE_COST
    native_cost = costs if costs.fee_assumption_basis == CURRENT_NATIVE_COST else None
    opened = debt._step(case, key, terms, at, book, propose=propose, cost_policy=native_cost)
    receipt = {"schema": EVIDENCE_SCHEMA, "case_schema": debt.CASE_SCHEMA,
               "model": SCHEMA, "model_policy_sha256": policy_digest(),
               "decision_at": at.isoformat(), "exit_at": (at + debt.HORIZON).isoformat(),
               "identity": list(key), "quote_sha256": quote_sha256(quote),
               "book_receipt_sha256": quote.iol_native_rest_book["receipt_sha256"],
               "terms_sha256": digest(terms), "nominal_source_reference": terms["reference"],
               "nominal_source_known_at": terms["known_at"], "nominal_source_at": terms["source_at"],
               "depth_size_unit": "PAPER_ASSUMED_VN", "issuer_terms_verified": False,
               "issuer_check": terms.get("issuer_check"),
               "account_tariff_verified": False, "oos_edge_verified": False,
               "projected_payments_booked": False, "paper_only": True, "real_routes_used": []}
    cost_diagnostic = costs.diagnostic()
    if native_cost is not None:
        receipt["native_cost_policy_sha256"] = cost_diagnostic["policy_sha256"]
    if propose:
        receipt["quantity_proposal"] = dict(opened["detail"]["quantity_proposal"])
        from rc6_fixed_income_horizon import review_plan
        if review := review_plan(proposal_broker, quote, at):
            receipt.update(intraday_review=review, exit_at=review["deadline_at"])
    return {"paper_model": SCHEMA, "case": opened, "runtime_evidence": receipt,
            "cost_contract": cost_diagnostic, "source_kind": "IOL_REST"}


def decide(quote, engine, at, inputs):
    from rc6_fixed_income_paper_strategy import NATIVE_MARKET_EXIT_MODE, _hold
    family = quote.asset_class
    case, evidence = inputs["case"], inputs["runtime_evidence"]
    from rc6_fixed_income_paper_contract import CASE_SCHEMA, HORIZON
    if (inputs.get("paper_model") == SCHEMA and case.get("schema") == CASE_SCHEMA
            and case["state"] == "HOLD" and case.get("reason") == "FI_MODEL_NATIVE_QUOTE_ONLY"):
        return _hold(case["reason"], family, investment_review=case["detail"]["investment_review"])
    if (inputs.get("paper_model") != SCHEMA or case.get("schema") != CASE_SCHEMA
            or case["state"] != "ENTRY_CANDIDATE"):
        return _hold("FI_MODEL_INPUTS_INVALID", family)
    at = aware_datetime(at)
    diagnostic = inputs["cost_contract"]
    plan = {"mode": NATIVE_MARKET_EXIT_MODE, "verified": True,
            "strategy_id": STRATEGY_IDS[family], "identity": list(quote.contract.key),
            "quantity_vn": case["detail"]["quantity_vn"],
            "fee_policy_sha256": diagnostic.get("schedule_sha256", diagnostic["policy_sha256"]),
            "max_hold_minutes": int(HORIZON.total_seconds() // 60),
            "exit_at": (at + HORIZON).isoformat(), "coupon_ledger_required": True,
            "nominal_rebase_required": False, "economic_event_policy": "EXACT_NOMINAL_EVENT_REDUCER_V1",
            "paper_model": SCHEMA, "model_policy_sha256": policy_digest(),
            "model_terms_sha256": evidence["terms_sha256"],
            "projected_payments_booked": False}
    if review := evidence.get("intraday_review"):
        plan.update(intraday_review=review, exit_at=review["deadline_at"], max_hold_minutes=review["max_minutes"])
    authorized = getattr(engine, "fixed_income_native_exit_authorized", None)
    if not callable(authorized) or authorized(quote, plan, at) is not True:
        return _hold("FI_NATIVE_EVENT_EXIT_ENGINE_NOT_BOUND", family)
    features = {"family": family, "strategy": STRATEGY_IDS[family], "paper_only": True,
                "entry_authority": False, "real_routes_used": [], "signal_ready": True,
                "reason_code": "FI_NATIVE_INTRADAY_MODEL_CANDIDATE", "paper_model": SCHEMA,
                "fixed_income_exit_plan": plan, "fixed_income_runtime_evidence": evidence,
                "scenario_is_forecast": False, "model_entry": case,
                "score_is_probability": False,
                "warnings": ["ISSUER_TERMS_NO_VERIFICADO", "OOS_EDGE_NO_VERIFICADO",
                             "ACCOUNT_TARIFF_NO_VERIFICADO", "DEPTH_UNIT_PAPER_ASSUMED_VN"]}
    # The existing model selects a liquid nominal lot, not a directional edge.
    return "BUY", Decimal(1), "FI_NATIVE_INTRADAY_MODEL_CANDIDATE", features


def verify_admission(store, quote, plan, evidence, at, *, proposal_broker=None, model_entry=None):
    """Recompute exact model/market binding under the admission transaction."""
    from rc6_fixed_income_runtime import quote_sha256
    if (not isinstance(evidence, dict) or evidence.get("schema") != EVIDENCE_SCHEMA
            or evidence.get("model_policy_sha256") != policy_digest()
            or evidence.get("identity") != list(quote.contract.key)
            or evidence.get("quote_sha256") != quote_sha256(quote)
            or plan.get("paper_model") != SCHEMA or plan.get("model_policy_sha256") != policy_digest()
            or plan.get("model_terms_sha256") != evidence.get("terms_sha256")):
        raise ValueError("FI_MODEL_CHANGED_BEFORE_ADMISSION")
    from rc6_fixed_income_iol_evidence import iol_entry_market_evidence
    from rc6_fixed_income_paper_contract import HORIZON
    now, decision = aware_datetime(at), aware_datetime(evidence.get("decision_at"))
    review = evidence.get("intraday_review")
    horizon = aware_datetime(review["deadline_at"]) if review else decision + HORIZON
    minutes = review["max_minutes"] if review else int(HORIZON.total_seconds() // 60)
    if (not decision <= now < decision + HORIZON or aware_datetime(evidence["exit_at"]) != horizon
            or plan.get("exit_at") != evidence["exit_at"] or plan.get("intraday_review") != review
            or plan.get("max_hold_minutes") != minutes):
        raise ValueError("FI_MODEL_HORIZON_CHANGED_BEFORE_ADMISSION")
    iol_entry_market_evidence(quote, quote.contract.key, now)
    if digest(nominal_terms(quote.contract.key, quote.contract, now, store=store)) != evidence["terms_sha256"]:
        raise ValueError("FI_MODEL_TERMS_CHANGED_BEFORE_ADMISSION")
    actual = strategy_inputs(store, quote, decision, proposal_broker=proposal_broker)
    if (actual["runtime_evidence"] != evidence or actual["case"]["detail"]["quantity_vn"] != plan["quantity_vn"]
            or ("quantity_proposal" in evidence and actual["case"] != model_entry)):
        raise ValueError("FI_MODEL_CHANGED_BEFORE_ADMISSION")

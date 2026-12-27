"""Pure, evidence-preserving SHADOW profile evaluation for RC6.

This module deliberately has no database, network, timer, collector, order or
runtime dependencies. Callers pass a frozen decision snapshot and receive the
factual baseline plus hypothetical profiles. The returned values are for
learning only: they cannot authorize or alter an order.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from hashlib import sha256
from pathlib import Path
import json
from typing import Any, Mapping


MODE = "SHADOW_DUAL_EVALUATION"
BASELINE_CONSERVATIVE_V1 = "BASELINE_CONSERVATIVE_V1"
SHADOW_BALANCED_V1 = "SHADOW_BALANCED_V1"
SHADOW_AGGRESSIVE_V1 = "SHADOW_AGGRESSIVE_V1"
SHADOW_CONSERVATIVE_V1 = "SHADOW_CONSERVATIVE_V1"
PROFILE_ORDER = (
    BASELINE_CONSERVATIVE_V1,
    SHADOW_BALANCED_V1,
    SHADOW_AGGRESSIVE_V1,
)

_OPEN_ACTIONS = frozenset({"BUY", "OPEN", "OPEN_SIMULATED", "ENTER"})


@dataclass(frozen=True)
class _Policy:
    score_threshold_scale: Decimal
    max_spread_scale: Decimal
    confirmation_delta: int


# These are explicit hypothesis parameters, not factual strategy parameters.
# They may only change after a versioned policy decision and accumulated evidence.
_POLICIES = {
    SHADOW_BALANCED_V1: _Policy(Decimal("0.90"), Decimal("1.10"), -1),
    SHADOW_AGGRESSIVE_V1: _Policy(Decimal("0.80"), Decimal("1.25"), -1),
}
# Reflect the existing aggressive hypothesis around each frozen BASE input.
# Reciprocal scales reverse the threshold moves and the opposite confirmation
# delta reverses the additive move. No factual threshold changes.
_aggressive = _POLICIES[SHADOW_AGGRESSIVE_V1]
_POLICIES[SHADOW_CONSERVATIVE_V1] = _Policy(
    Decimal(1) / _aggressive.score_threshold_scale,
    Decimal(1) / _aggressive.max_spread_scale,
    -_aggressive.confirmation_delta,
)


def policy_parameters(profile: str) -> dict[str, Any]:
    policy = _POLICIES[profile]
    values = {"profile": profile, "score_threshold_scale": str(policy.score_threshold_scale),
              "max_spread_scale": str(policy.max_spread_scale), "confirmation_delta": policy.confirmation_delta,
              "scope": "FROZEN_ENTRY_CRITERIA_ONLY", "mode": MODE}
    if profile == SHADOW_CONSERVATIVE_V1:
        values.update(derived_from=SHADOW_AGGRESSIVE_V1,
                      derivation="RECIPROCAL_SCALES_AND_OPPOSITE_CONFIRMATION_DELTA")
    fingerprint = sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return values | {"policy_sha256": fingerprint}


def _decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and abs(result.adjusted()) <= 100 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _hard_safety(snapshot: Mapping[str, Any]) -> tuple[bool | None, list[str]]:
    """Return ``None`` when safety evidence is absent; never assume it passed."""
    safety = snapshot.get("hard_safety")
    if not isinstance(safety, Mapping) or not safety:
        return None, ["HARD_SAFETY_EVIDENCE_MISSING"]
    failed = [str(name) for name, passed in safety.items() if passed is not True]
    return not failed, failed


def _factual(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    factual = snapshot.get("factual")
    if not isinstance(factual, Mapping):
        return {}
    return {
        "action": _text(factual.get("action")),
        "score": factual.get("score"),
        "reason": _text(factual.get("reason")),
        "decision_key": _text(factual.get("decision_key") or snapshot.get("decision_key")),
    }


def _insufficient(profile: str, factual: Mapping[str, Any], missing: list[str]) -> dict[str, Any]:
    return {
        "profile": profile,
        "mode": MODE,
        "state": "INSUFFICIENT_EVIDENCE",
        "action": None,
        "reason_codes": missing,
        "factual_action": factual.get("action") or None,
        "can_affect_factual": False,
    }


def _baseline(factual: Mapping[str, Any]) -> dict[str, Any]:
    if not factual.get("action"):
        return _insufficient(BASELINE_CONSERVATIVE_V1, factual, ["FACTUAL_DECISION_MISSING"])
    return {
        "profile": BASELINE_CONSERVATIVE_V1,
        "mode": MODE,
        "state": "FACTUAL_REFERENCE",
        "action": factual["action"],
        "score": factual.get("score"),
        "reason_codes": ["FROZEN_FACTUAL_DECISION"],
        "factual_action": factual["action"],
        "can_affect_factual": False,
    }


def _evaluate(profile: str, snapshot: Mapping[str, Any], factual: Mapping[str, Any]) -> dict[str, Any]:
    hard_passed, failed_gates = _hard_safety(snapshot)
    if hard_passed is None:
        return _insufficient(profile, factual, failed_gates)
    if not hard_passed:
        return {
            "profile": profile, "mode": MODE, "state": "HARD_SAFETY_BLOCKED",
            "action": "HOLD", "reason_codes": ["HARD_SAFETY_GATE"] + failed_gates,
            "factual_action": factual.get("action") or None, "can_affect_factual": False,
        }
    candidate = snapshot.get("candidate")
    if not isinstance(candidate, Mapping):
        return _insufficient(profile, factual, ["CANDIDATE_EVIDENCE_MISSING"])
    score = _decimal(candidate.get("score"))
    score_threshold = _decimal(candidate.get("score_threshold"))
    spread_bps = _decimal(candidate.get("spread_bps"))
    max_spread_bps = _decimal(candidate.get("max_spread_bps"))
    confirmations = candidate.get("confirmation_count")
    required_confirmations = candidate.get("required_confirmations")
    missing = []
    if _text(candidate.get("action")).upper() not in _OPEN_ACTIONS:
        missing.append("OPEN_CANDIDATE_MISSING")
    if score is None or score_threshold is None:
        missing.append("SCORE_EVIDENCE_MISSING")
    if spread_bps is None or max_spread_bps is None:
        missing.append("SPREAD_EVIDENCE_MISSING")
    if not isinstance(confirmations, int) or not isinstance(required_confirmations, int):
        missing.append("CONFIRMATION_EVIDENCE_MISSING")
    if missing:
        return _insufficient(profile, factual, missing)
    # Legacy two-profile exports also accepted percentage scores. Native
    # receipts use unit scores. No scale permits booleans or negative counts.
    if (score < 0 or score_threshold <= 0 or spread_bps < 0 or max_spread_bps <= 0
            or type(confirmations) is not int or type(required_confirmations) is not int
            or confirmations < 0 or required_confirmations < 0
            or profile == SHADOW_CONSERVATIVE_V1 and (score > 1 or score_threshold > 1)):
        return _insufficient(profile, factual, ["CANDIDATE_EVIDENCE_OUT_OF_RANGE"])
    policy = _POLICIES[profile]
    thresholds = {
        "score": score_threshold * policy.score_threshold_scale,
        "spread_bps": max_spread_bps * policy.max_spread_scale,
        "confirmations": max(0, required_confirmations + policy.confirmation_delta),
    }
    failures = []
    if score < thresholds["score"]:
        failures.append("SCORE_BELOW_PROFILE_THRESHOLD")
    if spread_bps > thresholds["spread_bps"]:
        failures.append("SPREAD_ABOVE_PROFILE_LIMIT")
    if confirmations < thresholds["confirmations"]:
        failures.append("CONFIRMATIONS_BELOW_PROFILE_THRESHOLD")
    return {
        "profile": profile,
        "mode": MODE,
        "state": "EVALUATED",
        # This is an entry-criteria counterfactual, not a simulated fill:
        # downstream sizing/risk gates still require their own frozen evidence.
        "action": "HOLD" if failures else "CANDIDATE_OPEN",
        "reason_codes": failures or ["PROFILE_ENTRY_CRITERIA_MET"],
        "factual_action": factual.get("action") or None,
        "can_affect_factual": False,
        "effective_thresholds": {
            "score": str(thresholds["score"]),
            "max_spread_bps": str(thresholds["spread_bps"]),
            "required_confirmations": thresholds["confirmations"],
        },
    }


def evaluate_profiles(frozen_snapshot: Mapping[str, Any], *, include_conservative: bool = False) -> dict[str, Any]:
    """Evaluate versioned shadow profiles without mutating the snapshot.

    A missing input is reported as ``INSUFFICIENT_EVIDENCE``. Hard-safety gates
    are mandatory for every shadow profile and cannot be relaxed by this module.
    """
    if not isinstance(frozen_snapshot, Mapping):
        frozen_snapshot = {}
    snapshot = deepcopy(dict(frozen_snapshot))
    factual = _factual(snapshot)
    names = (*PROFILE_ORDER, SHADOW_CONSERVATIVE_V1) if include_conservative else PROFILE_ORDER
    profiles = {
        name: _baseline(factual) if name == BASELINE_CONSERVATIVE_V1
        else _evaluate(name, snapshot, factual)
        for name in names
    }
    return {
        "mode": MODE,
        "decision_key": factual.get("decision_key") or None,
        "factual": factual,
        "profiles": profiles,
        "writes": False,
        "orders": False,
    }


ART = ZoneInfo("America/Argentina/Buenos_Aires")
ENTRY_RECEIPT = "entry_profiles_v1"
DEFERRED_RECEIPT = "entry_profiles_deferred_v1"
DEFERRED_SCHEMA = "rc6.entry-profiles-deferred.v1"
# The same parameter hashes do not prove identical evaluator semantics.
# Freeze the exact module identity once, not by rereading the file per decision.
DEFERRED_EVALUATOR_SHA256 = sha256(Path(__file__).read_bytes()).hexdigest()
ENTRY_SCHEMA = "rc6.native-entry-profiles.v1"
ENTRY_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
ENTRY_STRATEGIES = frozenset({"SPOT_MOMENTUM_BASELINE", "SCALPING_BASELINE"})
# These producers record both native clocks, but never feed the spot profiles.
# A family-specific signal is computed after receiving its quote.
SPECIALIZED_CLOCKS = {
    **{family: ("FI_EVIDENCE_GATED_PAPER_V1", f"FI_NATIVE_INTRADAY_{family}_PAPER_V1")
       for family in ("BONOS", "LETRAS", "OBLIGACIONES")},
    "OPCIONES": ("OPTION_EVIDENCE_GATED_PAPER_V1", "OPTION_LONG_UNDERLYING_TREND_PAPER_V1"),
}
SIGNAL_BASIS = "NATIVE_ENTRY_SIGNAL_V1"


def profile_scope_error(payload):
    """An admission, specialized strategy or debt contract is not a Spot signal."""
    quote = payload.get("quote_used")
    runtime = payload.get("runtime")
    family = quote.get("asset_class") if isinstance(quote, dict) else None
    strategy = runtime.get("strategy_id") if isinstance(runtime, dict) else None
    inputs = payload.get("inputs_used")
    if (payload.get("capture_phase", "NATIVE_DECISION") != "NATIVE_DECISION"
            or isinstance(inputs, dict) and inputs.get("signal_snapshot_key")):
        return "ENTRY_PROFILE_ADMISSION_NOT_SIGNAL"
    if family and str(family) not in ENTRY_FAMILIES:
        return "ENTRY_PROFILE_FAMILY_NOT_APPLICABLE"
    if strategy and str(strategy) not in ENTRY_STRATEGIES:
        return "ENTRY_PROFILE_STRATEGY_NOT_APPLICABLE"
    return ""


def comparison_outcome(factual, profile, native=None):
    """Compare like stages. An admission veto does not change the earlier signal."""
    action = profile.get("action")
    state = profile.get("state")
    if state not in {"VERIFIED", "EVALUATED", "HARD_SAFETY_BLOCKED"}:
        return "INSUFFICIENT_EVIDENCE"
    if isinstance(native, dict) and native.get("comparison_basis") == SIGNAL_BASIS:
        signal = native.get("observed_action")
        if signal not in ("HOLD", "BUY", "BUY_CANDIDATE") or action not in ("HOLD", "CANDIDATE_OPEN"):
            return "INSUFFICIENT_EVIDENCE"
        if (signal == "HOLD") != (action == "HOLD"):
            return "WOULD_WARN"
        return "WOULD_REJECT" if action == "HOLD" else "WOULD_CONFIRM"
    # Keep already published legacy labels reproducible. They describe the
    # profile's entry criterion without a separate observed-signal field.
    if action == "HOLD":
        return "WOULD_WARN" if factual in {"OPENED_SIMULATED", "OPEN_SIMULATED", "OPEN", "ENTER", "BUY"} else "WOULD_REJECT"
    if action in {"CANDIDATE_OPEN", "BUY", "OPEN"} and state != "HARD_SAFETY_BLOCKED":
        return "WOULD_CONFIRM"
    return "INSUFFICIENT_EVIDENCE"


def _clock(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("DECISION_TIMEZONE_MISSING")
    return result.astimezone(timezone.utc)


def input_clock_error(payload, quote, captured_at, cutoff, *, same_session=True, freezing=False):
    """Use authenticated native signal/decision clocks only for their known schemas."""
    runtime = payload.get("runtime") or {}
    try:
        captured = _clock(captured_at)
        prices = [_clock(quote[k]) for k in ("observed_at", "book_at", "trade_at") if quote.get(k) is not None]
        signal = _clock(payload["signal_at"]) if payload.get("signal_at") is not None else None
        strategy = runtime.get("strategy_id") if isinstance(runtime, dict) else None
        specialized = (payload.get("capture_phase") == "NATIVE_DECISION"
                       and strategy in SPECIALIZED_CLOCKS.get(quote.get("asset_class"), ()))
        native = (payload.get("schema") == "rc6.decision-inputs.v1" and isinstance(runtime, dict)
                  and runtime.get("clock_mode") == "NATIVE"
                  and (strategy in ENTRY_STRATEGIES or specialized))
        if not native:
            # Older producers have no independently recorded decision clock.
            inputs = prices + ([signal] if signal is not None else [])
            return "DECISION_INPUT_AFTER_CAPTURE" if any(t > captured for t in inputs) else ""
        inputs = payload.get("inputs_used")
        inputs = inputs if isinstance(inputs, dict) else {}
        trace = inputs.get("entry_gate_trace")
        pre_signal = ((strategy == "SPOT_MOMENTUM_BASELINE" or specialized)
                      and inputs.get("pre_signal_rejection") is True
                      and isinstance(trace, dict) and trace.get("stage") == "PRE_SIGNAL"
                      and signal is None and runtime.get("signal_at") is None)
        if (not payload.get("decision_at") or not runtime.get("decision_at") or not quote.get("observed_at")
                or (not pre_signal and (signal is None or not runtime.get("signal_at")))):
            return "DECISION_NATIVE_CLOCK_MISMATCH"
        decision = _clock(payload["decision_at"])
        if (_clock(runtime["decision_at"]) != decision or _clock(quote["observed_at"]) != captured
                or decision > cutoff or (not pre_signal and (_clock(runtime["signal_at"]) != signal or signal > decision))):
            return "DECISION_NATIVE_CLOCK_MISMATCH"
        if same_session and decision.astimezone(ART).date() != captured.astimezone(ART).date():
            return "DECISION_NATIVE_SESSION_MISMATCH"
        prospective = specialized or freezing or ENTRY_RECEIPT in inputs or DEFERRED_RECEIPT in inputs
        if prospective and runtime.get("signal_started_at") is not None and (
                signal is None or _clock(runtime["signal_started_at"]) > signal):
            return "DECISION_SIGNAL_CLOCK_INVALID"
        if prospective and any(t > captured for t in prices):
            return "DECISION_QUOTE_AFTER_RECEIPT"
        native_inputs = inputs.get("entry_signal_inputs")
        if isinstance(native_inputs, dict):
            samples = native_inputs.get("price_samples", [])
            if not isinstance(samples, list) or any(not isinstance(sample, dict) for sample in samples):
                return "DECISION_INPUT_CLOCK_INVALID"
            if native_inputs.get("available_at") is not None:
                prices.append(_clock(native_inputs["available_at"]))
            for sample in samples:
                source_at = _clock(sample["source_at"])
                received_at = _clock(sample["received_at"])
                known_at = _clock(sample["known_at"]) if "known_at" in sample else received_at
                if prospective and "first_received_at" in sample:
                    first = _clock(sample["first_received_at"])
                    if not source_at <= first <= received_at:
                        return "DECISION_INPUT_CLOCK_INVALID"
                if not source_at <= received_at <= known_at:
                    return "DECISION_INPUT_CLOCK_INVALID"
                prices.append(known_at)
        if any(t > decision for t in prices):
            return "DECISION_INPUT_AFTER_DECISION"
        return "DECISION_INPUT_AFTER_SIGNAL" if signal is not None and any(t > signal for t in prices) else ""
    except (KeyError, TypeError, ValueError, OverflowError):
        return "DECISION_INPUT_CLOCK_INVALID"


def _scalping_inputs(payload, config):
    """Map native fractions to bps. Cost and availability are never profile knobs."""
    inputs = payload["inputs_used"]
    native, economics = inputs["entry_signal_inputs"], inputs["economics"]
    reason = payload["decision"]["reason"]
    eligible = {"SCALPING_SCORE_BELOW_THRESHOLD", "VALIDATED_SCALPING_CANDIDATE",
                "ECONOMICS_BINDING_RANGE_BELOW_COST", "SCALPING_ETF_RANGE_PENDING_SIZE"}
    if reason not in eligible:
        return {}, {}, str(reason)[:128] or "NO_NATIVE_SCALPING_SIGNAL"
    fingerprint = sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    runtime = payload["runtime"]
    if runtime["configuration_fingerprint"] != fingerprint or runtime["strategy_version"] != config["version"]:
        return {}, {}, "SCALPING_CONFIGURATION_MISMATCH"
    pending = economics.get("quantity_pending") is True
    required = economics["required_move_before_fees_fraction" if pending else "required_move_fraction"]
    observed = economics["observed_event_window_range_fraction"]
    candidate = {"action": "BUY", "score": payload["decision"]["score"],
                 "score_threshold": config["score_threshold"],
                 "spread_bps": str(_decimal(economics["spread_fraction"]) * 10000),
                 "max_spread_bps": str(_decimal(config["max_spread"]) * 10000),
                 "confirmation_count": native["samples"], "required_confirmations": config["samples"],
                 "observed_range_fraction": observed, "required_move_fraction": required,
                 "minimum_net_margin": config["min_net_margin"]}
    safety = {"real_orders_blocked": runtime.get("real_money_authorized") is False,
              "temporal_contract": economics["temporal_contract"].get("passed") is True,
              "price_vector": len(native["price_samples"]) == native["samples"] >= config["samples"],
              "binding_costs": economics.get("binding") is True}
    fixed = ("ECONOMICS_BINDING_RANGE_BELOW_COST"
             if reason == "ECONOMICS_BINDING_RANGE_BELOW_COST" or _decimal(observed) <= _decimal(required)
             else "SCALPING_ETF_RANGE_PENDING_SIZE" if pending else "")
    return candidate, safety, fixed


def _profile_policy_hashes():
    return {name: policy_parameters(name)["policy_sha256"] for name in _POLICIES}


def defer_at_decision(payload, *, scalping_config=None):
    """Record policy provenance and the native config, never evaluate a profile.

    The original immutable snapshot already contains the exact signal inputs.
    This receipt intentionally carries no hypothetical action or result. It is
    consumed only from the authorized closed-session materializer.
    """
    runtime, inputs = payload.get("runtime"), payload.get("inputs_used")
    if (not isinstance(runtime, dict) or not isinstance(inputs, dict)
            or ENTRY_RECEIPT in inputs or DEFERRED_RECEIPT in inputs
            or payload.get("schema") != "rc6.decision-inputs.v1"
            or payload.get("capture_phase", "NATIVE_DECISION") != "NATIVE_DECISION"
            or runtime.get("clock_mode") != "NATIVE"
            or runtime.get("real_money_authorized") is not False
            or runtime.get("execution_mode") != "PRODUCTION_PAPER_SIMULATED"
            or not isinstance(runtime.get("strategy_id"), str)
            or runtime["strategy_id"] not in ENTRY_STRATEGIES):
        return
    if profile_scope_error(payload):
        return
    if runtime["strategy_id"] == "SCALPING_BASELINE" and not isinstance(scalping_config, dict):
        return
    inputs[DEFERRED_RECEIPT] = {
        "schema": DEFERRED_SCHEMA, "state": "DEFERRED_UNTIL_POSTCLOSE",
        "entry_authority": False, "decision_key": payload.get("decision_key"),
        "decision_at": payload.get("decision_at"), "strategy_id": runtime["strategy_id"],
        "policy_hashes": _profile_policy_hashes(),
        "evaluator_sha256": DEFERRED_EVALUATOR_SHA256,
        "scalping_config": dict(scalping_config) if scalping_config is not None else None,
    }


def deferred_status(payload):
    """Validate the capture manifest without calculating any hypothetical result."""
    inputs = payload.get("inputs_used")
    if not isinstance(inputs, dict) or DEFERRED_RECEIPT not in inputs:
        return None
    receipt = inputs[DEFERRED_RECEIPT]
    runtime = payload.get("runtime")
    if (not isinstance(receipt, dict) or not isinstance(runtime, dict)
            or ENTRY_RECEIPT in inputs
            or receipt.get("schema") != DEFERRED_SCHEMA
            or receipt.get("state") != "DEFERRED_UNTIL_POSTCLOSE"
            or receipt.get("entry_authority") is not False
            or receipt.get("decision_key") != payload.get("decision_key")
            or receipt.get("decision_at") != payload.get("decision_at")
            or receipt.get("strategy_id") != runtime.get("strategy_id")
            or receipt.get("policy_hashes") != _profile_policy_hashes()
            or receipt.get("evaluator_sha256") != DEFERRED_EVALUATOR_SHA256
            or not isinstance(runtime.get("strategy_id"), str)
            or runtime["strategy_id"] not in ENTRY_STRATEGIES
            or runtime.get("clock_mode") != "NATIVE"
            or runtime.get("real_money_authorized") is not False
            or runtime.get("execution_mode") != "PRODUCTION_PAPER_SIMULATED"):
        return "DEFERRED_PROFILE_MANIFEST_INVALID"
    config = receipt.get("scalping_config")
    if runtime["strategy_id"] == "SCALPING_BASELINE":
        if not isinstance(config, dict) or config.get("version") != runtime.get("strategy_version"):
            return "DEFERRED_PROFILE_CONFIGURATION_INVALID"
        fingerprint = sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if fingerprint != runtime.get("configuration_fingerprint"):
            return "DEFERRED_PROFILE_CONFIGURATION_INVALID"
    elif config is not None:
        return "DEFERRED_PROFILE_CONFIGURATION_INVALID"
    return "DEFERRED_UNTIL_POSTCLOSE"


def materialize_deferred(payload, at):
    """Evaluate a copy only after the existing financial postclose boundary.

    The caller first authenticates the original snapshot hash/identity/clocks.
    Do not replace that snapshot: admission and ledger links use its hash.
    """
    state = deferred_status(payload)
    if state != "DEFERRED_UNTIL_POSTCLOSE":
        raise ValueError(state or "DEFERRED_PROFILE_NOT_CAPTURED")
    from scripts.rc6_source_cycle_dispatch import postclose_window
    cut = _clock(at)
    session = _clock(payload["decision_at"]).astimezone(ART).date()
    if cut < postclose_window(session)[0]:
        raise ValueError("DEFERRED_PROFILE_OUTSIDE_POSTCLOSE")
    receipt = payload["inputs_used"][DEFERRED_RECEIPT]
    copy = dict(payload, inputs_used=dict(payload["inputs_used"]))
    copy["inputs_used"].pop(DEFERRED_RECEIPT)
    freeze_at_decision(copy, scalping_config=receipt["scalping_config"])
    if not frozen_profiles(copy):
        raise ValueError("DEFERRED_PROFILE_INPUT_INVALID")
    return copy


def freeze_at_decision(payload, *, scalping_config=None):
    """Attach only telemetry, before hashing the native snapshot. No future labels."""
    runtime = payload.get("runtime")
    inputs = payload.get("inputs_used")
    if (not isinstance(runtime, dict) or not isinstance(inputs, dict) or ENTRY_RECEIPT in inputs
            or payload.get("schema") != "rc6.decision-inputs.v1"
            or payload.get("capture_phase", "NATIVE_DECISION") != "NATIVE_DECISION"
            or runtime.get("clock_mode") != "NATIVE" or runtime.get("real_money_authorized") is not False
            or runtime.get("execution_mode") != "PRODUCTION_PAPER_SIMULATED"):
        return
    strategy = runtime.get("strategy_id")
    if not isinstance(strategy, str) or strategy not in ENTRY_STRATEGIES or profile_scope_error(payload):
        return
    if strategy == "SCALPING_BASELINE" and not scalping_config:
        return  # A later admission is not a second signal.
    try:
        quote = payload["quote_used"]
        decision = payload["decision"]
        if (quote["asset_class"] not in ENTRY_FAMILIES
                or quote["symbol"] != decision.get("symbol")
                or not all(quote.get(k) for k in ("symbol", "market", "currency", "settlement"))):
            return
        issue = input_clock_error(payload, quote, payload["captured_at"], _clock(payload["decision_at"]), freezing=True)
        trace = inputs.get("entry_gate_trace") or {}
        observed = inputs.get("observed_signal") or {}
        observed_trace = (observed.get("entry_gate_trace") or {}) if observed else trace
        veto = observed_trace.get("first_veto")
        fixed = ""
        candidate = deepcopy(inputs.get("candidate") or {})
        safety = deepcopy(inputs.get("hard_safety") or {})
        if strategy == "SCALPING_BASELINE":
            candidate, safety, fixed = _scalping_inputs(payload, scalping_config)
            veto = decision["reason"] if decision.get("action") == "HOLD" else ""
        elif veto == "BOOK_DEPTH_INVALID":
            safety["book_depth"] = False
        signal = observed.get("action") or decision.get("action") or (
            "BUY" if decision.get("technical_gate") == "APPROVE" and candidate else None)
        if (observed_trace.get("stage") == "PRE_SIGNAL" or inputs.get("pre_signal_rejection") is True
                or strategy == "SCALPING_BASELINE" and not candidate):
            signal = None
            issue = issue or fixed or veto or "NO_NATIVE_ENTRY_SIGNAL"
        if not candidate:
            issue = issue or fixed or veto or "CANDIDATE_EVIDENCE_MISSING"
        elif signal not in ("BUY", "BUY_CANDIDATE", "HOLD"):
            issue = issue or "OBSERVED_SIGNAL_MISSING"
        elif safety.get("real_orders_blocked") is not True:
            issue = issue or "HARD_SAFETY_EVIDENCE_MISSING"
        factual = {"action": decision["final_result"]}
        evaluated = evaluate_profiles({"decision_key": payload["decision_key"], "factual": factual,
                                       "candidate": candidate, "hard_safety": safety},
                                      include_conservative=True)["profiles"] if not issue else {}
        if evaluated and evaluated[SHADOW_CONSERVATIVE_V1]["state"] == "INSUFFICIENT_EVIDENCE":
            # No profile may accept malformed numbers, booleans or negative counts.
            issue = evaluated[SHADOW_CONSERVATIVE_V1]["reason_codes"][0]
            evaluated = {}
        rows = {}
        for name in _POLICIES:
            outcome = evaluated.get(name) or _insufficient(name, factual, [str(issue)[:128]])
            valid = outcome["state"] in {"EVALUATED", "HARD_SAFETY_BLOCKED"}
            reasons = outcome["reason_codes"]
            action = outcome["action"]
            if fixed and valid:
                action, reasons = "HOLD", [fixed, *reasons]
            rows[name] = {"name": name, "state": "VERIFIED" if valid else "INSUFFICIENT_EVIDENCE",
                          "action": action, "reason": ", ".join(reasons),
                          "effective_thresholds": outcome.get("effective_thresholds"),
                          "policy_sha256": policy_parameters(name)["policy_sha256"]}
        inputs[ENTRY_RECEIPT] = {"schema": ENTRY_SCHEMA, "decision_key": payload["decision_key"],
            "decision_at": payload["decision_at"], "signal_at": payload.get("signal_at"),
            "strategy_id": strategy, "entry_authority": False, "mode": "SHADOW",
            "comparison_basis": SIGNAL_BASIS, "observed_action": signal,
            "scanner_veto": inputs.get("scanner_opening_block_reason"),
            "signal_veto": veto if signal else None, "factual_result": decision["final_result"],
            "first_veto": trace.get("first_veto") or veto or (
                decision.get("reason_code") if decision.get("final_result") == "BLOCKED" else None),
            "fixed_veto": fixed or None,
            "candidate": candidate, "hard_safety": safety, "profiles": rows}
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
        # A malformed diagnostic must never deny the baseline decision or trigger replay.
        inputs[ENTRY_RECEIPT] = {"schema": ENTRY_SCHEMA, "entry_authority": False,
                                 "error": "NATIVE_PROFILE_INPUT_INVALID"}


def frozen_profiles(payload):
    """Validate the receipt inside a verified source hash, without replaying decisions."""
    inputs, runtime = payload.get("inputs_used"), payload.get("runtime")
    if not isinstance(inputs, dict) or ENTRY_RECEIPT not in inputs:
        return None
    receipt = inputs[ENTRY_RECEIPT]
    if (not isinstance(receipt, dict) or not isinstance(runtime, dict)
            or payload.get("schema") != "rc6.decision-inputs.v1"
            or payload.get("capture_phase", "NATIVE_DECISION") != "NATIVE_DECISION"
            or not isinstance(payload.get("decision"), dict)
            or receipt.get("factual_result") != payload["decision"].get("final_result")
            or receipt.get("schema") != ENTRY_SCHEMA or receipt.get("mode") != "SHADOW"
            or receipt.get("entry_authority") is not False
            or runtime.get("clock_mode") != "NATIVE" or runtime.get("real_money_authorized") is not False
            or runtime.get("execution_mode") != "PRODUCTION_PAPER_SIMULATED"
            or receipt.get("strategy_id") != runtime.get("strategy_id")
            or not isinstance(receipt.get("strategy_id"), str) or receipt["strategy_id"] not in ENTRY_STRATEGIES
            or profile_scope_error(payload)
            or receipt.get("comparison_basis", SIGNAL_BASIS) != SIGNAL_BASIS
            or any(receipt.get(k) != payload.get(k) for k in ("decision_key", "decision_at", "signal_at"))
            or not all(isinstance(receipt.get(k), dict) for k in ("profiles", "candidate", "hard_safety"))
            or receipt["profiles"].keys() != _POLICIES.keys()):
        return {}
    for name, row in receipt["profiles"].items():
        if (not isinstance(row, dict) or row.get("name") != name
                or (receipt.get("comparison_basis") == SIGNAL_BASIS and row.get("state") == "VERIFIED"
                    and receipt.get("observed_action") not in ("HOLD", "BUY", "BUY_CANDIDATE"))
                or (row.get("action") == "CANDIDATE_OPEN" and (
                    receipt.get("fixed_veto") or not receipt["candidate"]
                    or receipt["hard_safety"].get("real_orders_blocked") is not True
                    or any(x is not True for x in receipt["hard_safety"].values())
                    or not isinstance(row.get("effective_thresholds"), dict)))
                or row.get("policy_sha256") != policy_parameters(name)["policy_sha256"]
                or not isinstance(row.get("reason"), str) or not row["reason"]
                or (row.get("state"), row.get("action")) not in
                   (("VERIFIED", "HOLD"), ("VERIFIED", "CANDIDATE_OPEN"), ("INSUFFICIENT_EVIDENCE", None))):
            return {}
    return receipt

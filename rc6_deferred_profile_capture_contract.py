"""Immutable v2 counterfactual capture, no imports or evaluation.

PAPER records only the native decision and provenance needed for the versioned
postclose evaluator. Older capture receipts remain immutable audit history;
they are not silently reinterpreted as v2. The digest and policy hashes are
checked against the exact evaluator source in regression.
"""

SIGNAL_BASIS = "NATIVE_ENTRY_SIGNAL_V1"
ENTRY_RECEIPT = "counterfactual_profiles_v2"
DEFERRED_RECEIPT = "counterfactual_capture_v2"
DEFERRED_SCHEMA = "rc6.counterfactual-capture.v2"
ENTRY_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
ENTRY_STRATEGIES = frozenset({"SPOT_MOMENTUM_BASELINE", "SCALPING_BASELINE"})
DEFERRED_EVALUATOR_SHA256 = '4d072b3765c09d072ba2e687ab6f9112977b965313e1ccb0b7c11e57b5266c92'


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


def _profile_policy_hashes():
    # Fresh mapping for every receipt, never expose shared mutable policy state.
    return {'CF_BALANCED_V1': '308f3b579bef30b3e16af109aae98325ee12ac84e9ef5969ec2ef3ce59b33191', 'CF_AGGRESSIVE_V1': 'd71e64ba34b0f0a960965945533b32e93eb1081c6f0e3aebb326c96d60ad8df7', 'CF_CONSERVATIVE_V1': '651cce1f76f94869b3161ed69c2edb79d84a176f06874f024a974640a3b3bb89'}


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

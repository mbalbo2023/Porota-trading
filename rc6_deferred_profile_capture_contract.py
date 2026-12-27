"""Immutable v1 deferred SHADOW profile capture wire contract.

PAPER records provenance only; it does not load or execute the evaluator.
The scope and capture bodies below are generated from the exact v1 evaluator
blob a2f7df510a5cf61deee7a569b23874681c2057fd; retain that evaluator byte-for-byte
for already authenticated receipts and closed-session consumption.
The evaluator hash and hypothesis-policy fingerprints are build-time frozen
wire data, not PAPER thresholds or policy parameters. Product regression
verifies the exact source hash, policy fingerprints, and both function ASTs
against the retained v1 artifact. Any drift requires explicit versioned
migration, not changing a hash in place. This module intentionally has no imports.
"""


ENTRY_RECEIPT = "entry_profiles_v1"
DEFERRED_RECEIPT = "entry_profiles_deferred_v1"
DEFERRED_SCHEMA = "rc6.entry-profiles-deferred.v1"
ENTRY_FAMILIES = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
ENTRY_STRATEGIES = frozenset({"SPOT_MOMENTUM_BASELINE", "SCALPING_BASELINE"})
DEFERRED_EVALUATOR_SHA256 = 'b1c6a0022e7c8742b50062bf1e24e60df09894848f027d64d7100befbe9009d9'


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
    return {
        'SHADOW_BALANCED_V1': '400a25b203c6ef7e8e689dfefcd1940f4176103d392f4de5f4a884bd11d723e1',
        'SHADOW_AGGRESSIVE_V1': '1efeb329fcdc1e9ed98e954ab68b5165b544061f492a447281eccbab994290ab',
        'SHADOW_CONSERVATIVE_V1': '782234150ae99d151f081f6078ba228f8e8f3b57a6b092e63c68bf5e7dc4cc09',
    }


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

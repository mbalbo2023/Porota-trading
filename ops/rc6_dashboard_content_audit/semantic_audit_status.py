"""Sanitized diagnostic classification; no DB, browser, provider or orders.

This module preserves missing-evidence causes without treating missing proof as
wrong dashboard data. It describes exact same-key reason checks after render,
not a historical proof of the mutable gate value at the browser GET.
"""

COLD_FAILURE_REASONS = frozenset({
    "CLOCK", "COHORT_LABEL", "COHORT_NONFINITE", "COLD_RAW_BOUND", "COLD_TIME_BOUND",
    "COLD_RAW_COUNT", "COLD_FIELD_AMBIGUOUS", "COLD_FIELD_BOUND", "COLD_FIELD_TYPE",
    "COLD_RAW_HASH", "COLD_FIELD_UNAVAILABLE", "EXPERIMENT_SCOPE_BOUND", "IDENTITY_GRAIN",
    "LAB_SAFETY", "LAB_HOT_COLD_MISMATCH", "LAB_DENOMINATOR", "LAB_TOP_PAGE_COUNT",
    "LAB_RECOMPUTE_DENOMINATOR", "COHORT_COUNT_CONTRADICTION",
    "COHORT_NET_CANDIDATE_DENOMINATOR", "COHORT_COST_BASIS_CONTRADICTION",
    "COHORT_CENSOR_CONTRADICTION", "COHORT_RATE_CONTRADICTION", "HOT_COHORT_VALUES_MISMATCH",
    "RELEASE_ENV", "PAPER_GUARD", "OUTSIDE_WHEEL_ONLY", "PUBLICATION_RELEASE",
    "PUBLICATION_CUT_NOT_BOUND", "COLD_NOT_COMPLETE", "COLD_REFERENCE", "COLD_SIZE",
    "COLD_IDENTITY", "COLD_CHANGED", "GENERATION_CHANGED", "READ_WALL_TIME_BOUND",
    "OUTPUT_SCOPE_BOUND", "SOURCE_TRANSPORT_FAILED", "SOURCE_RESPONSE_TOO_LARGE",
    "SOURCE_EXCEPTION", "SOURCE_REASON_UNAVAILABLE",
})


def source_reason(source):
    """Only known constant codes are safe to persist; never raw exception text."""
    if source.get("status") == "OBSERVED":
        return None
    code = source.get("reason")
    return code if isinstance(code, str) and code in COLD_FAILURE_REASONS else "SOURCE_REASON_UNAVAILABLE"


def signal_scope(source, comparison):
    """Do not weaken the existing fail-closed `matched` result or infer edge."""
    reason = source_reason(source)
    if reason is not None:
        state = "NO_VERIFICADO"
        scope = "SOURCE_WITNESS_UNAVAILABLE"
    elif comparison.get("matched") is True:
        state = "VALIDADO_RUNTIME"
        scope = "MEASURED_LABEL_AND_VISIBLE_COHORT_PARITY_ONLY"
    else:
        state = "NO_VERIFICADO"
        scope = "OBSERVED_SOURCE_PARITY_NOT_ESTABLISHED"
    return {"source_reason": reason, "comparison_state": state,
            "comparison_scope": scope, "economic_edge_validated": False}


def reason_row_scope(proof):
    """Classify each row, with ordinal only; no keys, raw reasons or gate IDs.

    A match after render is not proof of the version present during render. A
    disagreement is investigable, not a product mismatch by itself. Missing
    comparable reason on a given row cannot be promoted to a successful check.
    """
    n = proof.get("rows_compared")
    expected = proof.get("rows_expected")
    checks = proof.get("checks")
    if (type(n) is not int or type(expected) is not int or not 1 <= n <= 10
            or n != expected or not isinstance(checks, dict) or checks.get("row_count") is not True):
        return {"reason_row_scope": [], "reason_version_at_render": "NO_VERIFICADO",
                "reason_scope_state": "NO_VERIFICADO"}
    rows = []
    for i in range(1, n + 1):
        k = f"row_{i}_reason"
        if k not in checks:
            state = "NOT_COMPARABLE"  # no allowlisted native reason hash
        elif checks[k] is True:
            state = "MATCHED_POST_RENDER"
        elif checks[k] is False:
            state = "DIFFERENT_POST_RENDER"
        else:
            state = "NOT_COMPARABLE"
        rows.append(dict(row=i, observation=state, reason_version_at_render="NO_VERIFICADO"))
    return {"reason_row_scope": rows, "reason_version_at_render": "NO_VERIFICADO",
        "reason_scope_state": "NO_VERIFICADO",
        "reason_rows_postrender_matched": sum(r["observation"] == "MATCHED_POST_RENDER" for r in rows),
        "reason_rows_postrender_different": sum(r["observation"] == "DIFFERENT_POST_RENDER" for r in rows),
        "reason_rows_not_comparable": sum(r["observation"] == "NOT_COMPARABLE" for r in rows)}

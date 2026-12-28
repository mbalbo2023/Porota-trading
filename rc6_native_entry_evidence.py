"""Immutable native-decision wire builders shared by the writer and reader.

The caller provides factual values; this module neither reads nor writes a
ledger, evaluates a hypothesis, consults a clock or authorizes execution.
Use the existing canonical evidence codec to preserve persisted bytes.
"""
from __future__ import annotations

import json

from rc6_performance.common import canonical

NATIVE_INPUT_SCHEMA = "rc6.native-entry-signal-input.v1"


def _json(value):
    return json.loads(canonical(value))


def native_entry_snapshot(*, decision_key, quote, action, score, reason, strategy_id,
                          strategy_version, signal_at, decision_at, configuration_fingerprint,
                          entry_signal_inputs, economics=None, git_sha=None):
    """Pure telemetry builder for an existing native writer, never a writer.

    The caller supplies the exact in-memory price vector, quote and native
    clocks used by its unchanged evaluator. No DB read or clock is performed.
    """
    return _json({"schema": "rc6.decision-inputs.v1", "decision_key": decision_key,
        "captured_at": quote.get("observed_at"), "signal_at": signal_at, "decision_at": decision_at,
        "intent_at": None, "entry_fill_committed_at": None,
        "quote_used": quote,
        "decision": {"symbol": quote.get("symbol"), "action": action, "score": score, "reason": reason, "reason_code": reason,
            "technical_gate": "APPROVE" if action in {"BUY", "BUY_CANDIDATE"} else "NOT_CANDIDATE",
            "patrimonial_gate": "NOT_EVALUATED", "final_result": "OBSERVED_NATIVE_SIGNAL", "paper_id": None},
        "runtime": {"strategy_id": strategy_id, "strategy_version": strategy_version, "clock_mode": "NATIVE",
            "signal_at": signal_at, "decision_at": decision_at, "configuration_fingerprint": configuration_fingerprint,
            "git_sha": git_sha, "execution_mode": "PRODUCTION_PAPER_SIMULATED", "real_money_authorized": False},
        "inputs_used": {"entry_signal_inputs": entry_signal_inputs, "economics": economics,
            "candidate": {"action": action, "score": score}, "reason_code": reason}})

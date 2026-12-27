"""Bounded inventory and factual reconstruction of every retained PAPER operation.

Native fills and economic ledgers are the denominator. A retained mutable
gate, ORIGINAL exit assessment or local hash is evidence of a recorded fact;
none certifies a broker order, historical edge or the optimal exit.
"""
from __future__ import annotations

from rc6_runtime_default_contract import (ECONOMICS_REPORT_ONLY, HISTORICAL_ECONOMICS_MODE, recorded_economics_mode)

from collections import Counter, defaultdict
from decimal import Decimal, DecimalException
from hashlib import sha256
from itertools import pairwise
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
import time

from bs_instrument_contracts import utc_microseconds
from cg_paper_workspace import artifact_root, capital_profile, checked_path, database_path, identity_from_connection
from rc6_learning_storage import (MAX_DECISION_RECEIPT_BYTES as MAX_INPUT_BYTES,
                                  clock as _clock, error_code as _error, source_reader)
from rc6_fixed_income_paper_model import FAMILIES as FI_FAMILIES, SCHEMA as FI_MODEL
from rc6_postclose_source_contract import ART

SCHEMA = "rc6.paper-retrospective.v1"
NAME = "rc6_paper_retrospective_latest.json"
MAX_POSITIONS = 10000
MAX_FILLS = 50000
MAX_DECISIONS = 200000
MAX_VALUATIONS_PER_CURRENCY = 50000
MAX_SECONDS = 5
MAX_JSON_BYTES = 65536
MAX_BODY_BYTES = 24 * 1024 * 1024
MAX_REPORT_BYTES = 128 * 1024 * 1024
FI_SETTLEMENT = "FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT"
FI_IDENTITY = ("symbol", "asset_class", "market", "currency", "settlement")
DECISION_INDEX = "idx_paper_retrospective_intents"
DECISION_PREDICATE = "source='PRODUCTION_PAPER' AND action IN ('BUY','SELL')"
CURRENCIES = {"ARS", "USD", "USD_MEP", "USD_CCL"}
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,159}\Z")


class ReadBudget(ValueError):
    pass


class ValuationIssue(ValueError):
    """Safe diagnostic metadata for an unreconciled currency."""

    def __init__(self, reason, unit, last_movement, measured=None):
        super().__init__(reason)
        self.detail = {"currency": unit, "last_movement_at": last_movement.isoformat(),
                       "measured_at": measured.isoformat() if measured else None}


def _object(raw):
    try:
        value = json.loads(raw) if raw else {}
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _decimal(raw):
    value = Decimal(str(raw))
    if not value.is_finite() or abs(value.adjusted()) > 100:
        raise ValueError("RETROSPECTIVE_AMOUNT_UNVERIFIED")
    return value


def _code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


def _economic_value(value):
    if type(value) is bool or _code(value):
        return True
    try:
        _decimal(value)
        return len(str(value)) <= 128
    except (ValueError, TypeError, DecimalException):
        return False


def _safe_error_types(value, prefix="", *, level=0):
    """Export typed diagnostics, never exception messages or response bodies."""
    output = {}
    if not isinstance(value, dict) or level > 3:
        return output
    for key, item in list(value.items())[:64]:
        if not isinstance(key, str) or not _code(key):
            continue
        name = (prefix + "." + key).strip(".")
        if key in {"error_type", "exception_type", "failure_class", "stage", "reason_code"} or key.endswith("_error"):
            if _code(item):
                output[name] = item
        if isinstance(item, dict):
            output.update(_safe_error_types(item, name, level=level + 1))
        if len(output) >= 16:
            break
    return dict(list(output.items())[:16])


class Reader:
    def __init__(self, conn):
        self.conn = conn
        self.deadline = time.monotonic() + MAX_SECONDS
        self.body_bytes = 0
        self.coverage = {}
        self.phase = "SCHEMA_TABLES"
        self.tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        conn.set_progress_handler(lambda: int(time.monotonic() > self.deadline), 1000)

    def check(self):
        if time.monotonic() > self.deadline:
            raise ReadBudget("RETROSPECTIVE_QUERY_TIME_BUDGET")

    def rows(self, table, columns, limit, *, where="", parameters=()):
        self.phase = table.upper()
        self.check()
        if table not in self.tables:
            self.coverage[table] = {"state": "NOT_RETAINED", "count": None}
            return []
        actual = {row[1] for row in self.conn.execute("PRAGMA table_info(" + table + ")")}
        fields, missing = [], []
        for column in columns.split():
            if column not in actual:
                fields.append("NULL AS " + column)
                missing.append(column)
            else:
                size = MAX_JSON_BYTES if column.endswith("_json") else 1000 if column == "reason" else 256
                fields.append(f"CASE WHEN length(CAST({column} AS BLOB))<={size} THEN {column} END AS {column}")
        output = []
        index = ""
        if table == "paper_decisions" and where == DECISION_PREDICATE:
            # The native decision table also retains high-volume HOLD inputs.
            # Its normal startup owns this small partial index; this RO reader
            # neither builds it nor falls back to scanning large feature rows.
            definition = self.conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=? AND tbl_name=?",
                                           (DECISION_INDEX, table)).fetchone()
            names = [row[2] for row in self.conn.execute("PRAGMA index_info(" + DECISION_INDEX + ")")]
            predicate = (re.sub(r"\s+", "", definition[0]).upper().partition("WHERE")[2]
                         if definition and isinstance(definition[0], str) else "")
            if names != ["id"] or predicate != re.sub(r"\s+", "", DECISION_PREDICATE).upper():
                raise ReadBudget("RETROSPECTIVE_DECISION_INDEX_REQUIRED")
            index = " INDEXED BY " + DECISION_INDEX
        sql = "SELECT " + ",".join(fields) + " FROM " + table + index + (" WHERE " + where if where else "") + " LIMIT ?"
        for row in self.conn.execute(sql, (*parameters, limit + 1)):
            if len(output) >= limit:
                raise ReadBudget("RETROSPECTIVE_" + table.upper() + "_ROW_BUDGET")
            self.check()
            item = dict(row)
            self.body_bytes += sum(len(value.encode()) for key, value in item.items()
                                   if key.endswith("_json") and isinstance(value, str))
            if self.body_bytes > MAX_BODY_BYTES:
                raise ReadBudget("RETROSPECTIVE_JSON_READ_BUDGET")
            output.append(item)
        self.coverage[table] = {"state": "ALL_RETAINED_ROWS", "count": len(output), "missing_columns": missing}
        return output


def _fi_liquidity_terms(position, features, learning, body, single_gate, buys):
    """Reconcile the recorded bid mark for a fully reserved liquidity experiment."""
    try:
        buy, = buys
        gate, detail = single_gate
        inputs, quote = body["inputs_used"], body["quote_used"]
        economics = inputs["economics"]
        plan = inputs["fixed_income_exit_plan"]
        cost = economics["cost_contract"]
        identity = [position[k] for k in FI_IDENTITY]
        contract = quote["financial_contract"]
        if (not gate["decision_key"] or gate["symbol"] != position["symbol"]
                or gate["decision_key"] != body["native_decision_key"]
                or gate["technical_gate"] != "APPROVE" or gate["patrimonial_gate"] != "APPROVE"
                or gate["final_result"] != "OPENED_SIMULATED"
                or _clock(gate["evaluated_at"]) != _clock(quote["observed_at"])
                or _clock(quote["observed_at"]) > _clock(position["opened_at"])
                or detail["financial_admission_snapshot_key"] != body["decision_key"]
                or detail["financial_admission_snapshot_sha256"] != learning["financial_admission_snapshot_sha256"]):
            return None
        for row in (inputs, features, learning, detail):
            if (row["paper_model"] != FI_MODEL or row["scenario_is_forecast"] is not False
                    or row["economics_mode"] != "BINDING" or row["economics"]["passed"] is not True
                    or row["economics"]["scenario_is_forecast"] is not False
                    or row["economics"] != economics or row["fixed_income_exit_plan"] != plan
                    or row["financial_contract"] != contract
                    or row["contract_cash_multiplier"] != contract["cash_multiplier"]):
                return None
        if (not isinstance(cost, dict) or not re.fullmatch("[0-9a-f]{64}", plan["fee_policy_sha256"])
                or economics["paper_model"] != FI_MODEL or plan["paper_model"] != FI_MODEL
                or economics["modeled_tariff"] != "PAPER_COST_SCHEDULE_ACCOUNT_UNVERIFIED"
                or plan["fee_policy_sha256"] != cost.get("schedule_sha256", cost["policy_sha256"])
                or plan["identity"] != identity or cost["market_data"]["identity"] != identity
                or [contract[k] for k in ("symbol", "family", "market", "currency", "settlement")] != identity):
            return None
        fields = ("entry_outlay", "full_principal_risk", "observed_liquidation_cash",
                  "observed_liquidation_net", "net_reward_risk")
        if any(not isinstance(economics[k], str) or len(economics[k]) > 100 for k in fields):
            return None
        outlay, reserved, cash, net, ratio = amounts = tuple(_decimal(economics[k]) for k in fields)
        qty, price, fee, slip = (_decimal(buy[k]) for k in ("quantity", "price", "costs", "slippage"))
        factor = _decimal(contract["cash_multiplier"])
        bid, ask = _decimal(quote["bid"]), _decimal(quote["ask"])
        if (qty <= 0 or qty != _decimal(plan["quantity_vn"]) or factor <= 0 or fee < 0 or slip < 0
                or not 0 < bid <= ask or price - slip != ask or outlay != price * qty * factor + fee
                or reserved != outlay or not 0 <= cash <= bid * qty * factor
                or cash - outlay != net or ratio != net / outlay):
            return None
        return {"pass_scope": "FI_LIQUIDITY_EXPERIMENT_ONLY", "passed": True, "paper_model": FI_MODEL,
                "scenario_is_forecast": False, "modeled_tariff": economics["modeled_tariff"],
                "cash_multiplier": str(factor), **dict(zip(fields, map(str, amounts)))}
    except (KeyError, TypeError, ValueError, DecimalException, OverflowError):
        return None


def atomic_execution_motor(body, key, position):
    """Classify only a verified atomic receipt, never the shared engine version.

    The caller must already have authenticated the payload hash and the
    position/fill relationship. Identity, native key, time and PAPER
    authority are checked again here; missing or contradictory means unknown.
    """
    unknown = {"execution_motor": None, "execution_motor_reason": "NATIVE_MOTOR_UNVERIFIED"}
    try:
        native = body["native_decision_key"]
        if (not isinstance(native, str) or not native or len(native) > 1000
                or key != "PAPER_ADMISSION:" + native
                or body["decision_key"] != key
                or body["capture_phase"] != "ATOMIC_PAPER_ADMISSION"
                or body["decision"]["paper_id"] != position["paper_id"]
                or body["decision"]["final_result"] != "OPENED_SIMULATED"
                or body["runtime"]["real_money_authorized"] is not False
                or body["runtime"]["execution_mode"] != "PRODUCTION_PAPER_SIMULATED"
                or position.get("source") != "PRODUCTION_PAPER"
                or _clock(body["admission_at"]) != _clock(position["opened_at"])
                or not all(position.get(k) and body["quote_used"][k] == position[k]
                           for k in FI_IDENTITY)):
            return unknown
        style = body["inputs_used"].get("execution_style")
        if not native.startswith("SCALPING:"):
            if style == "SCALPING_PAPER":
                return unknown
            return {"execution_motor": "OTHER_NATIVE_PAPER",
                    "execution_motor_reason": "ATOMIC_NATIVE_DECISION_MATCHED"}
        prefix = "SCALPING:" + ":".join(position[k] for k in FI_IDENTITY) + ":"
        if not native.startswith(prefix) or style not in (None, "SCALPING_PAPER"):
            return unknown
        evaluated = native[len(prefix):]
        if _clock(evaluated) > _clock(position["opened_at"]):
            return unknown
        return {"execution_motor": "SCALPING_PAPER",
                "execution_motor_reason": "ATOMIC_SCALPING_DECISION_MATCHED",
                "execution_candidate_key": native,
                "execution_candidate_at": evaluated}
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return unknown


def _atomic_entry(reader, position, features, sample, at, single_gate=None, buys=()):
    """The financial receipt is linked after the position INSERT, in the same transaction."""
    from be_paper_engine import PaperStore

    key_field = "financial_admission_snapshot_key"
    digest_field = "financial_admission_snapshot_sha256"
    invalid = {"reason": "ENTRY_ATOMIC_RECEIPT_UNRECONCILED"}
    try:
        learning = json.loads(sample["features_json"]) if sample else {}
    except (TypeError, ValueError, RecursionError):
        return invalid
    if not isinstance(learning, dict):
        return invalid
    links = [(data.get(key_field), data.get(digest_field)) for data in (features, learning)
             if key_field in data or digest_field in data]
    if not links:
        return {}
    key, digest = links[0]
    if (not isinstance(key, str) or not 0 < len(key) <= 1024 or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest) or links[-1] != links[0]
            or sample and any(sample[k] != position[k] for k in ("source", "strategy_version"))):
        return invalid
    receipt = None
    if "decision_evidence_snapshots" in reader.tables:
        receipt = reader.conn.execute("""SELECT captured_at,length(CAST(payload_json AS BLOB))
            FROM decision_evidence_snapshots WHERE decision_key=?""", (key,)).fetchone()
    if not receipt:
        return {"reason": "ENTRY_ATOMIC_RECEIPT_NOT_RETAINED"}
    if receipt[1] is None or receipt[1] > MAX_INPUT_BYTES:
        return invalid
    reader.body_bytes += receipt[1]
    if reader.body_bytes > MAX_BODY_BYTES:
        raise ReadBudget("RETROSPECTIVE_JSON_READ_BUDGET")
    try:
        body = PaperStore.financial_admission_snapshot(reader.conn, key, digest, paper_id=position["paper_id"])
        capture = _clock(body["captured_at"])
        admission = _clock(body["admission_at"])
        if (admission != _clock(position["opened_at"]) or not admission <= capture <= at
                or capture != _clock(receipt[0]) or body["decision"]["final_result"] != "OPENED_SIMULATED"
                or body["runtime"]["real_money_authorized"] is not False
                or body["runtime"]["execution_mode"] != "PRODUCTION_PAPER_SIMULATED"
                or any(d.get("native_decision_key") and d["native_decision_key"] != body.get("native_decision_key")
                       for d in (features, learning))
                or any(not position[k] or body["quote_used"][k] != position[k]
                       for k in ("symbol", "asset_class", "market", "currency", "settlement"))):
            return invalid
    except (AttributeError, KeyError, ValueError, TypeError):
        return invalid
    result = {"state": "RECORDED_ATOMIC_ADMISSION", "reason": "LOCAL_RECEIPT_HASH_AND_IDENTITY_MATCHED",
              "atomic_admission_key": key, "atomic_admission_sha256": digest,
              "admission_at": body["admission_at"], "captured_at": body["captured_at"]}
    result.update(atomic_execution_motor(body, key, position))
    # Only the already hash- and identity-verified atomic receipt can
    # establish its original admission mode. Never use today's engine default.
    atomic_inputs = body.get("inputs_used")
    if isinstance(atomic_inputs, dict):
        mode = atomic_inputs.get("economics_mode")
        if recorded_economics_mode(mode) is not None:
            result["atomic_economics_mode"] = mode
        economics = atomic_inputs.get("economics")
        if isinstance(economics, dict) and type(economics.get("passed")) is bool:
            result["atomic_economics_passed"] = economics["passed"]
    if single_gate and position["asset_class"] in FI_FAMILIES and features.get("paper_model") == FI_MODEL:
        terms = _fi_liquidity_terms(position, features, learning, body, single_gate, buys)
        if terms:
            result["recorded_economics"] = terms
    return result


def _economics_context(linked, atomic, outcomes, admitted, *, parsed_details=None):
    """Assess policy context separately from the recorded economic boolean."""
    gate_modes = []
    for detail in (parsed_details if parsed_details is not None else
                   (_object(gate["detail_json"]) for gate in linked)):
        economics = detail.get("economics")
        if isinstance(economics, dict) and type(economics.get("passed")) is bool:
            mode = detail.get("economics_mode")
            gate_modes.append(recorded_economics_mode(mode))
    observed = {mode for mode in gate_modes if mode is not None}
    frozen = atomic.get("atomic_economics_mode")
    frozen_pass = atomic.get("atomic_economics_passed")
    result = {"recorded_economics_mode": "NO_VERIFICADO",
              "economics_mode_source": "NO_VERIFICADO",
              "economic_admission_effect": "NO_VERIFICADO"}
    if (len(observed) > 1 or recorded_economics_mode(frozen) is not None and observed - {frozen}
            or len(outcomes) > 1 or type(frozen_pass) is bool and outcomes and frozen_pass not in outcomes):
        result["economic_admission_effect"] = "ECONOMIC_RECEIPT_CONFLICT"
        return result
    if recorded_economics_mode(frozen) is not None and (len(linked) == 1 or gate_modes and None not in gate_modes):
        result.update(recorded_economics_mode=frozen,
                      economics_mode_source="ATOMIC_AND_GATE" if observed == {frozen} else "ATOMIC_ADMISSION")
    elif len(observed) == 1 and None not in gate_modes:
        result.update(recorded_economics_mode=next(iter(observed)), economics_mode_source="RETAINED_GATE")
    mode = result["recorded_economics_mode"]
    if outcomes == {False} and mode in (HISTORICAL_ECONOMICS_MODE, ECONOMICS_REPORT_ONLY):
        result["economic_admission_effect"] = "REPORT_ONLY_FAILURE_RECORDED"
    elif outcomes == {False} and mode == "BINDING":
        result["economic_admission_effect"] = ("BINDING_FAILURE_ADMISSION_REVIEW" if admitted
                                                else "BINDING_FAILURE_RECORDED")
    elif outcomes == {True} and recorded_economics_mode(mode) is not None:
        result["economic_admission_effect"] = "ECONOMIC_PASS_NOT_ADMISSION_AUTHORITY"
    return result


def _entry(reader, position, features, gates, sample, at, buys=()):
    result = {"state": "HISTORICAL_INPUTS_NOT_RETAINED", "correctness": "NO_VERIFICADO",
              "reason": "ENTRY_DECISION_OR_GATES_NOT_RETAINED", "safe_error_types": _safe_error_types(features)}
    linked = gates.get(position["paper_id"], [])
    result["gate_receipts"] = []
    single_gate = None
    # Parse each immutable gate once in this pinned reader cut. Preserve all
    # gates for the economics conflict check, not just the eight UI receipts.
    parsed_details = [_object(gate["detail_json"]) for gate in linked]
    for gate, detail in zip(linked[:8], parsed_details[:8]):
        if len(linked) == 1:
            single_gate = gate, detail
        result["gate_receipts"].append({key: gate[key] for key in
            ("id", "decision_key", "evaluated_at", "technical_gate", "ai_gate", "patrimonial_gate", "final_result")})
        result["safe_error_types"].update(_safe_error_types(detail))
        economics = detail.get("economics")
        if isinstance(economics, dict):
            mode = detail.get("economics_mode")
            result["gate_receipts"][-1]["economics_mode"] = recorded_economics_mode(mode)
            result["gate_receipts"][-1]["economics_passed"] = economics.get("passed") if type(economics.get("passed")) is bool else None
            result["recorded_economics"] = {key: economics[key] for key in
                ("passed", "net_return_pct", "gross_return_pct", "round_trip_cost_pct", "hurdle_prorated_pct", "reason")
                if key in economics and _economic_value(economics[key])}
    result["gate_receipts_truncated"] = len(linked) > 8
    atomic = _atomic_entry(reader, position, features, sample, at, single_gate, buys)
    result.update(atomic)
    approved = [gate for gate in linked if gate["final_result"] == "OPENED_SIMULATED"
                and gate["technical_gate"] == "APPROVE" and gate["patrimonial_gate"] == "APPROVE"]
    if approved and not atomic:
        result.update(state="RECORDED_GATE_ADMISSION", reason="MUTABLE_GATE_RECEIPT_ONLY")
    outcomes = set()
    for detail in parsed_details:
        economics = detail.get("economics")
        if isinstance(economics, dict) and type(economics.get("passed")) is bool:
            outcomes.add(economics["passed"])
    result["economic_correctness"] = (
        "RECORDED_GATE_CONFLICT" if len(outcomes) == 2 else
        "RECORDED_GATE_PASSED" if True in outcomes else
        "RECORDED_GATE_FAILED" if False in outcomes else
        "HISTORICAL_ECONOMIC_EXPECTATION_NOT_RETAINED")
    result.update(_economics_context(linked, atomic, outcomes,
                                     bool(approved or atomic.get("state") == "RECORDED_ATOMIC_ADMISSION"),
                                     parsed_details=parsed_details))
    # A correct local ledger/admission does not establish expected profitability.
    result["edge_state"] = "NO_VERIFICADO"
    result["edge_reason"] = "REALIZED_PNL_DOES_NOT_ESTABLISH_EX_ANTE_EDGE"
    if "recorded_economics" in atomic:
        result["edge_reason"] = "FI_LIQUIDITY_EXPERIMENT_NO_EDGE_ASSERTED"
    elif position["asset_class"] in FI_FAMILIES and features.get("paper_model") == FI_MODEL:
        result["edge_reason"] = "FI_LIQUIDITY_EVIDENCE_UNRECONCILED"
    return result


def fi_exit_cause(position, intent, original, at):
    """A native sale posts settlement. Only the first supervisor round explains why."""
    try:
        due = utc_microseconds(intent["due_at"])
        if (position["asset_class"] not in {"BONOS", "LETRAS", "OBLIGACIONES"}
                or position["source"] != "PRODUCTION_PAPER" or not position["paper_id"]
                or not position["paper_id"] == intent["paper_id"] == original["paper_id"]
                or original["phase"] != "ORIGINAL"
                or not utc_microseconds(position["opened_at"]) <= due <= utc_microseconds(
                    position["closed_at"]) <= utc_microseconds(at)
                or not due == utc_microseconds(original["evaluated_at"]) == original["clock_us"]):
            return None
        evidence = _object(original["evidence_json"])
        cause = intent["cause"]
        if ((cause == "MAX_HOLD_PAPER" and evidence.get("hold_cause") == cause)
                or (cause == "EOD_PAPER" and evidence.get("eod_due") is True)
                or (cause in ("TAKE_PROFIT_PAPER", "STOP_PAPER") and evidence.get("price_state") == cause)):
            return cause
    except (KeyError, ValueError, TypeError, RecursionError):
        pass
    return None


def fi_reviews(position, features, evidence, due_at):
    """Export dated decisions from ORIGINAL only, never a later executable quote."""
    result = {}
    try:
        plan = features["fixed_income_exit_plan"]["intraday_review"]
        start, end = (utc_microseconds(plan[k]) for k in ("review_at", "deadline_at"))
        due = utc_microseconds(due_at)
        identity = [position[k] for k in ("symbol", "asset_class", "market", "currency", "settlement")]
        if (plan["schema"] != "rc6.fi-intraday-review.v1" or plan["identity"] != identity
                or plan["deadline_at"] != features["fixed_income_exit_plan"]["exit_at"]
                or not utc_microseconds(position["opened_at"]) < start < end):
            return result
    except (KeyError, ValueError, TypeError):
        return result
    for key, decision in (("first_max_hold_review", "HOLD"), ("max_hold_review", "EXIT")):
        try:
            proof = evidence[key]
            evaluated = utc_microseconds(proof["evaluated_at"])
            if (not all(proof[k] == plan[k] for k in plan)
                    or proof["decision"] != decision or not re.fullmatch("[A-Z][A-Z_0-9]{2,79}", proof["reason"])
                    or not start <= evaluated <= due or (decision == "HOLD" and (
                        evaluated >= end or proof["qualified"] is not True or proof["reason"] != "FI_REVIEW_QUALIFIED"))
                    or (decision == "EXIT" and evaluated != due)):
                continue
            result[key] = {k: proof[k] for k in ("schema", "review_at", "deadline_at", "evaluated_at", "decision", "reason")}
            fields = ("immediate_exit_net", "continuation_net", "stressed_net", "net_advantage_after_stress")
            if decision == "HOLD" or any(field in proof for field in fields):
                if any(len(str(proof[field])) > 100 for field in fields):
                    raise ValueError("FI_REVIEW_AMOUNT_INVALID")
                now, later, adverse, advantage = values = tuple(_decimal(proof[field]) for field in fields)
                stress = max(Decimal(0), now - adverse)
                # A better exit can still realize a loss. Verify the relative
                # advantage independently of the hypothetical full recovery.
                recovered = later - stress > 0
                if (later - now - stress != advantage or
                        ("full_recovery" in proof and proof["full_recovery"] is not recovered) or
                        ("stress_debit" in proof and _decimal(proof["stress_debit"]) != stress) or
                        (decision == "HOLD" and (advantage <= 0 or
                         ("projected_move" in proof and _decimal(proof["projected_move"]) <= 0)))):
                    raise ValueError("FI_REVIEW_AMOUNT_UNRECONCILED")
                result[key].update(zip(fields, map(str, values)))
                result[key]["full_recovery"] = recovered
        except (KeyError, ValueError, TypeError, DecimalException):
            result.pop(key, None)
    return result


def _exit(position, originals, triggers, intent, features, at):
    original, trigger = originals.get(position["paper_id"]), triggers.get(position["paper_id"])
    result = {"original_exit_reason": position["close_reason"], "optimality": "NO_VERIFICADO",
              "state": "HISTORICAL_INPUTS_NOT_RETAINED", "missing_inputs": []}
    if position["close_reason"] == FI_SETTLEMENT:
        cause = fi_exit_cause(position, intent, original, at)
        result.update(ledger_close_reason=FI_SETTLEMENT, original_exit_reason=cause)
        if cause:
            result["intent_due_at"] = intent["due_at"]
            result.update(fi_reviews(position, features, _object(original["evidence_json"]), intent["due_at"]))
        else:
            result["missing_inputs"].append("FI_ORIGINAL_EXIT_INTENT_UNVERIFIED")
    if original:
        evidence = _object(original["evidence_json"])
        allowed = ("eod_due", "hold_cause", "price_state", "remaining_before", "book_at", "received_at",
                   "threshold_price", "bid", "bid_size", "market_source", "state")
        result["original_assessment"] = {"evaluated_at": original["evaluated_at"], "clock_us": original["clock_us"],
            "evidence_sha256": sha256((original["evidence_json"] or "").encode()).hexdigest(),
            "evidence": {key: evidence[key] for key in allowed if key in evidence},
            "safe_error_types": _safe_error_types(evidence)}
    else:
        result["missing_inputs"].append("ORIGINAL_EXIT_ASSESSMENT_NOT_RETAINED")
    if trigger:
        result["first_trigger"] = {key: trigger[key] for key in
            ("cause", "evaluated_at", "book_at", "received_at", "threshold_price", "bid", "bid_size", "market_source")}
        try:
            result["first_trigger"]["clock_state"] = ("ORDERED_RECORDED_CLOCKS" if
                _clock(trigger["book_at"]) <= _clock(trigger["received_at"]) <= _clock(trigger["evaluated_at"]) else
                "UNRECONCILED_CLOCKS")
        except (ValueError, TypeError):
            result["first_trigger"]["clock_state"] = "UNVERIFIED_CLOCKS"
    elif result["original_exit_reason"] in ("MAX_HOLD_PAPER", "SCALPING_MAX_HOLD_PAPER", "EOD_PAPER"):
        result["trigger_scope"] = "TEMPORAL_INTENT_NOT_A_PRICE_TRIGGER"
    elif position["status"] != "OPEN":
        result["missing_inputs"].append("FIRST_TRIGGER_NOT_RETAINED")
    result["missing_inputs"].append("COMPLETE_RECEIVED_EXECUTABLE_BOOK_TRAJECTORY_NOT_RECONSTRUCTED")
    if position["status"] == "OPEN":
        result["position_state"] = "OPEN_OPERATION_EXIT_NOT_YET_DUE_OR_COMPLETED"
    return result


def _operation(reader, position, fills, gates, samples, originals, triggers, intent, at):
    from cd_spot_ledger import partition

    reader.phase = "OPERATION_RECONCILIATION"
    reader.check()
    key = position["paper_id"]
    legs = fills.get(key, [])
    features = _object(position["features_json"])
    row = {field: position[field] for field in ("paper_id", "source", "strategy_version", "symbol", "asset_class",
        "market", "currency", "currency_source", "settlement", "status", "opened_at", "closed_at", "quantity",
        "entry_price", "entry_cost", "exit_price", "exit_cost", "gross_pnl", "net_pnl", "stop_price", "target_price")}
    row["features_sha256"] = sha256((position["features_json"] or "").encode()).hexdigest()
    row["fills"] = legs
    buys = [leg for leg in legs if leg["side"] == "BUY_SIMULATED"]
    row["exit_assessment"] = _exit(position, originals, triggers, intent, features, at)
    try:
        if (position["features_json"] is None or position["source"] != "PRODUCTION_PAPER"
                or position["currency"] not in CURRENCIES or position["currency_source"] in {None, "", "LEGACY_ASSUMED_ARS"}):
            raise ValueError("POSITION_SOURCE_CURRENCY_OR_TERMS_UNVERIFIED")
        if (len(buys) != 1 or buys[0]["source"] != position["source"]
                or _clock(buys[0]["filled_at"]) != _clock(position["opened_at"])
                or any(_decimal(buys[0][fill]) != _decimal(position[term]) for fill, term in
                       (("quantity", "quantity"), ("price", "entry_price"), ("costs", "entry_cost")))
                or any(leg["side"] not in {"BUY_SIMULATED", "SELL_SIMULATED"} for leg in legs)):
            raise ValueError("ENTRY_FILL_UNRECONCILED")
        remaining, slices = partition(reader.conn, position, at)
        net = sum((_decimal(part["net_pnl"]) for part in slices), Decimal(0))
        gross = sum((_decimal(part["gross_pnl"]) for part in slices), Decimal(0))
        allocated_fees = sum((_decimal(part["entry_cost"]) + _decimal(part["exit_cost"]) for part in slices), Decimal(0))
        if gross - allocated_fees != net:
            raise ValueError("REALIZED_FEES_AND_PNL_UNRECONCILED")
        if position["status"] == "CLOSED" and _clock(position["closed_at"]) <= at and net != _decimal(position["net_pnl"]):
            raise ValueError("CLOSED_POSITION_PNL_UNRECONCILED")
        row.update(ledger_state="RECONCILED", effective_state="OPEN" if remaining else position["status"],
                   remaining_quantity=remaining["quantity"] if remaining else "0", realized_slices=len(slices),
                   realized_gross_pnl=str(gross), realized_fees=str(allocated_fees), realized_net_pnl=str(net),
                   paid_fill_fees=str(sum((_decimal(leg["costs"]) for leg in legs if _clock(leg["filled_at"]) <= at), Decimal(0))))
    except (ValueError, TypeError, KeyError, IndexError, DecimalException) as exc:
        row.update(ledger_state="NO_VERIFICADO", ledger_reason=_error(exc), realized_net_pnl=None)
    valid = row["ledger_state"] == "RECONCILED"
    entry = _entry(reader, position, features, gates, samples.get(key), at, buys if valid else [])
    entry["fill_state"] = row["ledger_state"]
    if valid and entry["state"] == "RECORDED_ATOMIC_ADMISSION":
        entry["correctness"] = "LOCAL_LEDGER_AND_ADMISSION_SUPPORTED"
    # An admission key without a reconciled fill is not an execution.
    row["execution_motor"] = entry.get("execution_motor") if valid else None
    row["execution_motor_reason"] = (entry.get("execution_motor_reason", "NATIVE_MOTOR_UNVERIFIED")
                                     if valid else "ENTRY_FILL_UNRECONCILED")
    if row["execution_motor"] == "SCALPING_PAPER":
        row["execution_candidate_key"] = entry["execution_candidate_key"]
        row["execution_candidate_at"] = entry["execution_candidate_at"]
    row["entry_assessment"] = entry
    return row


def _scalping_execution_summary(operations, orphan_fills):
    """Return a verified minimum, not an inferred total for unlinked history."""
    selected = [row for row in operations if row.get("execution_motor") == "SCALPING_PAPER"]
    net = defaultdict(Decimal)
    for row in selected:
        net[row["currency"]] += _decimal(row["realized_net_pnl"])
    unknown = sum(row.get("execution_motor") is None for row in operations)
    return {"state": "VERIFIED_MINIMUM" if unknown or orphan_fills else "COMPLETE",
            "scope": "RECONCILED_ATOMIC_NATIVE_ADMISSIONS_ONLY",
            "verified_positions": len(selected),
            "verified_closed_positions": sum(row["effective_state"] == "CLOSED" for row in selected),
            "verified_fills": sum(len(row["fills"]) for row in selected),
            "unknown_motor_positions": unknown,
            "orphan_fills": len(orphan_fills),
            "realized_net_by_currency": {unit: str(value) for unit, value in net.items()}}


def _fi_round_trip(row, terms):
    """Only a single, reconciled native sale of the entire original lot.

    Both fill prices already include slippage. Recover the quote movement
    for attribution only. Net proceeds do not imply available settlement.
    """
    if (row["status"] != "CLOSED" or row["effective_state"] != "CLOSED"
            or row["exit_assessment"].get("ledger_close_reason") != FI_SETTLEMENT
            or row["realized_slices"] != 1 or len(row["fills"]) != 2):
        return None
    buy, sell = sorted(row["fills"], key=lambda leg: leg["side"] == "SELL_SIMULATED")
    qty = _decimal(row["quantity"])
    scale = qty * _decimal(terms["cash_multiplier"])
    entry, exit_price = _decimal(buy["price"]), _decimal(sell["price"])
    entry_fee, exit_fee = _decimal(buy["costs"]), _decimal(sell["costs"])
    entry_slip, exit_slip = _decimal(buy["slippage"]), _decimal(sell["slippage"])
    movement = (exit_price + exit_slip - (entry - entry_slip)) * scale
    slippage = (entry_slip + exit_slip) * scale
    proceeds = _decimal(exit_price * scale - exit_fee)
    gross, net = _decimal(row["realized_gross_pnl"]), _decimal(row["realized_net_pnl"])
    if (sell["side"] != "SELL_SIMULATED" or _decimal(sell["quantity"]) != qty
            or not _clock(row["opened_at"]) < _clock(sell["filled_at"]) == _clock(row["closed_at"])
            or exit_price != _decimal(row["exit_price"]) or exit_slip < 0 or exit_fee < 0 or proceeds < 0
            or movement - slippage != gross or gross - entry_fee - exit_fee != net
            or proceeds - _decimal(terms["entry_outlay"]) != net):
        return None
    return {"mode": "REPORT_ONLY", "entry_authority": False, "bid_minus_ask_cash": str(movement), "slippage_cash": str(slippage),
            "gross_pnl": str(gross), "entry_cost": str(entry_fee), "exit_cost": str(exit_fee),
            "net_sale_proceeds": str(proceeds), "net_pnl": str(net)}


def _fi_costs(reader, operations, at):
    """Match adjacent complete lots, never a convenient older sale or a partial.

    An unsettled sale is compared economically. This is neither a cash credit
    nor evidence that holding instead of selling would have been optimal.
    """
    sessions = defaultdict(list)
    complete = {}
    ambiguous = set()
    for row in operations:
        if row["asset_class"] not in FI_FAMILIES:
            continue
        reader.check()
        identity = tuple(row[k] for k in FI_IDENTITY)
        try:
            opened = _clock(row["opened_at"])
            if opened > at:
                continue
            session = opened.astimezone(ART).date()
            terms = row["entry_assessment"].get("recorded_economics", {})
            # Keep every same-identity operation in the ordering, even if it
            # cannot furnish a comparison. An intervening lot breaks the link.
            sessions[identity, session].append((opened, row))
            if row["ledger_state"] != "RECONCILED" or terms.get("paper_model") != FI_MODEL:
                continue
            sale = _fi_round_trip(row, terms)
            quantity = _decimal(row["quantity"])
            if sale:
                row["exit_assessment"]["fi_round_trip"] = sale
            elif (row["status"] != "OPEN" or row["closed_at"] or len(row["fills"]) != 1
                  or row["realized_slices"] or _decimal(row["remaining_quantity"]) != quantity):
                continue
            complete[row["paper_id"]] = (quantity, _decimal(terms["cash_multiplier"]))
        except (KeyError, TypeError, ValueError, DecimalException, OverflowError):
            ambiguous.add(identity)
    for (identity, session), lots in sessions.items():
        if len(lots) < 2 or identity in ambiguous:
            continue
        reader.check()
        lots.sort(key=lambda item: item[0])
        try:
            # Any overlap or tied clock leaves no unique sequence in this session.
            if any(not left < _clock(prior["closed_at"]) < right
                   for (left, prior), (right, _) in pairwise(lots)):
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        for (_, prior), (_, row) in pairwise(lots):
            reader.check()
            sale = prior["exit_assessment"].get("fi_round_trip")
            if (not sale or prior["paper_id"] not in complete
                    or complete.get(row["paper_id"]) != complete[prior["paper_id"]]):
                continue
            entry = row["entry_assessment"]
            terms = entry["recorded_economics"]
            gap = _decimal(terms["entry_outlay"]) - _decimal(sale["net_sale_proceeds"])
            entry["fi_reentry"] = {"mode": "REPORT_ONLY", "entry_authority": False, "prior_paper_id": prior["paper_id"],
                                   "session_date_art": session.isoformat(), "quantity_vn": row["quantity"],
                                   "prior_net_sale_proceeds": sale["net_sale_proceeds"],
                                   "entry_outlay": terms["entry_outlay"], "entry_minus_sale_cash": str(gap)}


def _specialized(reader, at):
    cauciones = reader.rows("paper_cauciones", "paper_id source instrument_id currency status principal gross_interest total_fees fee_payment opened_at maturity_at settled_at terms_json request_id request_fingerprint annual_rate_fraction interest_days day_count_basis", MAX_POSITIONS)
    families = reader.rows("paper_family_lifecycle", "lifecycle_id family instrument currency state updated_at ledger_total metadata_json", MAX_POSITIONS)
    events = reader.rows("paper_family_lifecycle_events", "event_id lifecycle_id family from_state to_state amount occurred_at detail_json", MAX_FILLS)
    futures = reader.rows("paper_future_positions", "lifecycle_id symbol currency market settlement side quantity cash_multiplier entry_price margin_reserved entry_cost exit_cost variation_realized unrealized_pnl opened_at closed_at status close_reason metadata_json", MAX_POSITIONS)
    fi_cash = reader.rows("paper_fi_cash_entries", "event_row_id paper_id currency amount kind economic_at known_at booked_at", MAX_FILLS)
    projected = []
    if cauciones:
        from bt_caucion_paper import CaucionBook, paper_caucion_economic_projection
        try:
            for item in paper_caucion_economic_projection(reader.conn, cauciones, as_of=at):
                reader.check()
                state = CaucionBook.state_at(item, at)
                projected.append({key: item[key] for key in ("paper_id", "source", "instrument_id", "currency", "principal",
                    "gross_interest", "total_fees", "opened_at", "maturity_at", "settled_at", "fee_evidence_scope")} |
                    {"state": state, "ledger_state": "RECONCILED", "net_interest":
                     str(_decimal(item["gross_interest"]) - _decimal(item["total_fees"])),
                     "realized_net_pnl": str(_decimal(item["gross_interest"]) - _decimal(item["total_fees"])) if state == "MATURED" else "0"})
        except (ValueError, KeyError, TypeError, DecimalException) as exc:
            projected = [{key: item[key] for key in ("paper_id", "source", "instrument_id", "currency", "status", "principal",
                "gross_interest", "total_fees", "opened_at", "maturity_at", "settled_at")} |
                {"ledger_state": "NO_VERIFICADO", "reason": _error(exc), "realized_net_pnl": None} for item in cauciones]
    family_rows = [{key: item[key] for key in ("lifecycle_id", "family", "instrument", "currency", "state", "updated_at", "ledger_total")} |
                   {"ledger_state": "RECORDED_NATIVE_EVENTS", "metadata_sha256": sha256((item["metadata_json"] or "").encode()).hexdigest()}
                   for item in families]
    event_rows = [{key: item[key] for key in ("event_id", "lifecycle_id", "family", "from_state", "to_state", "amount", "occurred_at")} |
                  {"detail_sha256": sha256(item["detail_json"].encode()).hexdigest()
                   if item["detail_json"] else None} for item in events]
    future_rows = [{key: value for key, value in item.items() if key != "metadata_json"} |
                   {"recorded_realized_pnl": _object(item["metadata_json"]).get("realized_pnl"),
                    "ledger_state": "RECORDED_NATIVE_FUTURE_POSITION"} for item in futures]
    return {"cauciones": projected, "family_lifecycles": family_rows, "family_events": event_rows,
            "futures": future_rows, "fixed_income_cash_entries": fi_cash}


def _realized_at_cutoff(reader, unit, last_movement, at, realized):
    """Keep native publication order and skip only demonstrably later marks.

    The postclose cutoff precedes the WAL snapshot. Use the existing
    (currency, id DESC) index and compare aware instants in Python: native
    stamps mix UTC and ART and SQLite date functions lose microseconds.
    Never search past a stale, malformed or contradictory eligible mark.
    """
    seen = 0
    rows = reader.conn.execute("""SELECT id,
        CASE WHEN length(CAST(measured_at AS BLOB))<=256 THEN measured_at END AS measured_at
        FROM paper_equity_by_currency WHERE currency=? ORDER BY id DESC LIMIT ?""",
        (unit, MAX_VALUATIONS_PER_CURRENCY + 1))
    for seen, row in enumerate(rows, 1):
        reader.check()
        if seen > MAX_VALUATIONS_PER_CURRENCY:
            raise ValuationIssue("PAPER_REALIZED_VALUATION_ROW_BUDGET", unit, last_movement)
        try:
            measured = _clock(row["measured_at"])
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValuationIssue("PAPER_REALIZED_VALUATION_CLOCK_UNVERIFIED", unit, last_movement) from exc
        if measured > at:
            continue
        if measured < last_movement:
            raise ValuationIssue("PAPER_REALIZED_VALUATION_PRECEDES_MOVEMENT", unit, last_movement, measured)
        # Read the amount only for the selected row in this same snapshot.
        value = reader.conn.execute("""SELECT CASE WHEN length(CAST(realized_pnl AS BLOB))<=256
            THEN realized_pnl END FROM paper_equity_by_currency WHERE currency=? AND id=?""",
            (unit, row["id"])).fetchone()
        try:
            pnl = _decimal(value[0])
        except (ValueError, TypeError, DecimalException) as exc:
            raise ValuationIssue("PAPER_REALIZED_VALUATION_AMOUNT_UNVERIFIED", unit, last_movement, measured) from exc
        if pnl != realized:
            raise ValuationIssue("PAPER_REALIZED_VALUATION_PNL_MISMATCH", unit, last_movement, measured)
        return {"equity_id": row["id"], "measured_at": row["measured_at"],
                "last_movement_at": last_movement.isoformat()}
    reason = "PAPER_REALIZED_VALUATION_FUTURE_ONLY" if seen else "PAPER_REALIZED_VALUATION_MISSING"
    raise ValuationIssue(reason, unit, last_movement)


def _specialized_realized(reader, at, spot, specialized, operations):
    """Reconcile realized PAPER net, never purchasing power, broker cash or unrealized marks."""
    from rc6_fund_paper_runtime import validate_native_lifecycle

    if specialized["futures"] or specialized["fixed_income_cash_entries"]:
        raise ValueError("SPECIALIZED_CROSS_LEDGER_PROOF_REQUIRED")
    cash, funds, repos = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    latest = {}

    def movement(unit, stamp):
        point = _clock(stamp)
        if unit not in CURRENCIES or point > at:
            raise ValueError("SPECIALIZED_CURRENCY_OR_CLOCK_UNVERIFIED")
        latest[unit] = max(latest.get(unit, point), point)

    for position in operations:
        for fill in position["fills"]:
            movement(position["currency"], fill["filled_at"])
        if position["closed_at"]:
            movement(position["currency"], position["closed_at"])
    for repo in specialized["cauciones"]:
        # Already verified by paper_caucion_economic_projection, including
        # any sealed fee restatement. Principal never enters realized PnL.
        if repo["ledger_state"] != "RECONCILED" or repo["source"] != "PRODUCTION_PAPER":
            raise ValueError("SPECIALIZED_CAUCION_UNRECONCILED")
        unit = repo["currency"]
        movement(unit, repo["settled_at"] or repo["opened_at"])
        repos[unit] += _decimal(repo["realized_net_pnl"])
    families = specialized["family_lifecycles"]
    events = specialized["family_events"]
    if ({item["lifecycle_id"] for item in families} != {event["lifecycle_id"] for event in events}
            or any(event["family"] != "FCI" or not event["detail_sha256"]
                   or _clock(event["occurred_at"]) > at for event in events)):
        raise ValueError("SPECIALIZED_EVENT_SCOPE_UNVERIFIED")
    for item in families:
        reader.check()
        unit = item["currency"]
        movement(unit, item["updated_at"])
        if item["family"] != "FCI" or unit != "ARS":
            raise ValueError("SPECIALIZED_CROSS_LEDGER_PROOF_REQUIRED")
        # Replay the frozen NAV, units, fees and the actual payment date.
        # An allocated subscription remains invested until REDEEMED.
        native = validate_native_lifecycle(reader.conn, item["lifecycle_id"], at)
        realized = native["realized"] if native["state"] == "REDEEMED" else Decimal(0)
        expected_cash = realized if native["state"] == "REDEEMED" else -native["paid"]
        if native["state"] != item["state"] or _decimal(item["ledger_total"]) != expected_cash:
            raise ValueError("SPECIALIZED_FCI_CASH_UNRECONCILED")
        cash[unit] += expected_cash
        funds[unit] += realized
    columns = {row[1]: row for row in reader.conn.execute("PRAGMA table_info(paper_equity_by_currency)")}
    if (not {"id", "currency", "measured_at", "realized_pnl"} <= columns.keys()
            or [name for name, col in columns.items() if col[5]] != ["id"]
            or columns["id"][2].upper() != "INTEGER"):
        raise ValueError("PAPER_REALIZED_VALUATION_SCHEMA_UNVERIFIED")
    proof = {}
    for unit in sorted(latest):
        reader.check()
        realized = spot.get(unit, Decimal(0)) + funds[unit] + repos[unit]
        mark = _realized_at_cutoff(reader, unit, latest[unit], at, realized)
        proof[unit] = {**mark, "fund_cash_effect": str(cash[unit]),
                       "fund_realized": str(funds[unit]), "caucion_realized": str(repos[unit]),
                       "paper_realized": str(realized)}
    return proof


def _roster(positions, fills, decisions, specialized):
    days = defaultdict(lambda: Counter(positions_opened=0, positions_closed=0, fills=0,
        simulated_order_intents=0, cauciones_opened=0, cauciones_settled=0, fci_events=0, futures_opened=0,
        futures_closed=0, future_events=0, fixed_income_cash_entries=0))
    bounds = {}
    invalid = Counter()
    def add(category, value, counter):
        try:
            stamp = _clock(value)
        except (ValueError, TypeError):
            invalid[category] += 1
            return
        text = stamp.isoformat()
        if category not in bounds:
            bounds[category] = {"min_at": text, "max_at": text, "count": 0}
        bounds[category]["min_at"] = min(bounds[category]["min_at"], text)
        bounds[category]["max_at"] = max(bounds[category]["max_at"], text)
        bounds[category]["count"] += 1
        days[stamp.astimezone(ART).date().isoformat()][counter] += 1
    for row in positions:
        add("positions_opened", row["opened_at"], "positions_opened")
        if row["closed_at"]:
            add("positions_closed", row["closed_at"], "positions_closed")
    for row in fills:
        add("fills", row["filled_at"], "fills")
    for row in decisions:
        add("simulated_order_intents", row["decided_at"], "simulated_order_intents")
    for row in specialized["cauciones"]:
        add("cauciones_opened", row["opened_at"], "cauciones_opened")
        if row["settled_at"]:
            add("cauciones_settled", row["settled_at"], "cauciones_settled")
    for row in specialized["futures"]:
        add("futures_opened", row["opened_at"], "futures_opened")
        if row["closed_at"]:
            add("futures_closed", row["closed_at"], "futures_closed")
    for row in specialized["family_events"]:
        add("family_events", row["occurred_at"], "fci_events" if row["family"] == "FCI" else "future_events")
    for row in specialized["fixed_income_cash_entries"]:
        add("fixed_income_cash_entries", row["booked_at"], "fixed_income_cash_entries")
    return [{"session_date_art": day, **dict(days[day]), "orders": None} for day in sorted(days)], bounds, dict(invalid)


def _legacy_gate_reasons(reader):
    """Four retained BUY identifiers from the earlier sanitized exporter.

    Hash and presence describe the original native reason. A safe derived
    class stays explicitly separate from an absent or human-written code.
    """
    reader.phase = "LEGACY_GATE_REASONS"
    output = []
    for identifier in (108796, 109326, 111113, 112960):
        reader.check()
        decision = reader.conn.execute("""SELECT id,source,decision_key,decided_at,action,
            CASE WHEN length(CAST(reason AS BLOB))<=4096 THEN reason END reason,
            reason IS NOT NULL AND length(reason)>0 reason_present,length(CAST(reason AS BLOB)) reason_bytes
            FROM paper_decisions WHERE id=?""", (identifier,)).fetchone()
        row = {"id": identifier, "id_namespace": "paper_decisions", "state": "NOT_RETAINED"}
        if decision is None:
            output.append(row)
            continue
        if decision["source"] != "PRODUCTION_PAPER" or decision["action"] != "BUY":
            output.append(row | {"state": "RETAINED_ID_IS_NOT_PAPER_BUY"})
            continue
        gate = reader.conn.execute("""SELECT id,patrimonial_gate,final_result,
            CASE WHEN length(CAST(reason AS BLOB))<=4096 THEN reason END reason,
            reason IS NOT NULL AND length(reason)>0 reason_present,length(CAST(reason AS BLOB)) reason_bytes,
            CASE WHEN length(CAST(detail_json AS BLOB))<=65536 THEN detail_json END detail_json
            FROM trade_gate_evaluations WHERE decision_key=?""", (decision["decision_key"],)).fetchone()
        raw = gate["reason"] if gate is not None else decision["reason"]
        detail = _object(gate["detail_json"]) if gate else {}
        prefix = raw.partition(":")[0] if isinstance(raw, str) and ":" in raw else None
        original_code = _code(raw)
        derived = _code(detail.get("reason_code"))
        if not derived and gate and gate["patrimonial_gate"] == "BLOCKED":
            derived = "PATRIMONIAL_ADMISSION_REJECTED"
        row.update(state="NATIVE_REASON_INSPECTED", decided_at=decision["decided_at"],
                   linked_gate_id=gate["id"] if gate else None,
                   original_reason_present=bool((gate if gate else decision)["reason_present"]),
                   original_reason_bytes=(gate if gate else decision)["reason_bytes"],
                   reason_projection="HASHED_OR_EMPTY" if raw is not None else "OMITTED_READ_BUDGET",
                   reason_source="trade_gate_evaluations.reason" if gate else "paper_decisions.reason",
                   original_reason_code=original_code, original_reason_prefix=_code(prefix),
                   reason_sha256=sha256(raw.encode()).hexdigest() if isinstance(raw, str) else None,
                   projected_reason_class=derived, projected_class_is_original_code=False,
                   detail_keys=sorted(key for key in detail if _code(key))[:32],
                   safe_error_types=_safe_error_types(detail))
        output.append(row)
    return output


def _build(reader, identity, at, source):
    if not {"paper_positions", "paper_fills", "paper_decisions"} <= reader.tables:
        raise ValueError("RETROSPECTIVE_NATIVE_LEDGER_TABLES_REQUIRED")
    positions = reader.rows("paper_positions", "paper_id source strategy_version symbol asset_class market currency currency_source settlement status quantity entry_price entry_cost stop_price target_price opened_at closed_at exit_price exit_cost gross_pnl net_pnl close_reason features_json", MAX_POSITIONS)
    fills = reader.rows("paper_fills", "id paper_id source side filled_at quantity price costs slippage", MAX_FILLS)
    decisions = reader.rows("paper_decisions", "id source strategy_version decision_key decided_at symbol action score reason", MAX_DECISIONS,
        where=DECISION_PREDICATE)
    gates = reader.rows("trade_gate_evaluations", "id evaluated_at decision_key symbol technical_gate ai_gate patrimonial_gate final_result reason paper_id detail_json", MAX_POSITIONS * 4, where="paper_id IS NOT NULL")
    originals = reader.rows("paper_exit_assessments", "paper_id phase evaluated_at clock_us evidence_json", MAX_POSITIONS, where="phase='ORIGINAL'")
    triggers = reader.rows("paper_exit_triggers", "paper_id cause evaluated_at book_at received_at threshold_price bid bid_size market_source", MAX_POSITIONS)
    samples = {row["paper_id"]: row for row in reader.rows("paper_learning_samples",
        "paper_id source strategy_version features_json", MAX_POSITIONS)}
    by_position, by_gate = defaultdict(list), defaultdict(list)
    for leg in fills:
        by_position[leg["paper_id"]].append(leg)
    for row in gates:
        by_gate[row["paper_id"]].append(row)
    original_map = {row["paper_id"]: row for row in originals}
    trigger_map = {row["paper_id"]: row for row in triggers}
    intents = {r["paper_id"]: r for r in reader.rows("paper_exit_intents", "paper_id cause due_at", MAX_POSITIONS)}
    operations = [_operation(reader, row, by_position, by_gate, samples, original_map, trigger_map,
                             intents.get(row["paper_id"]), at) for row in positions]
    _fi_costs(reader, operations, at)
    specialized = _specialized(reader, at)
    family_ids = {row["lifecycle_id"] for row in specialized["family_lifecycles"]}
    orphan_futures = sum(row["lifecycle_id"] not in family_ids for row in specialized["futures"])
    if len(positions) + len(specialized["cauciones"]) + len(specialized["family_lifecycles"]) + orphan_futures > MAX_POSITIONS:
        raise ReadBudget("RETROSPECTIVE_TOTAL_POSITION_BUDGET")
    if len(fills) + len(specialized["family_events"]) + len(specialized["fixed_income_cash_entries"]) > MAX_FILLS:
        raise ReadBudget("RETROSPECTIVE_TOTAL_EVENT_BUDGET")
    reader.phase = "ROSTER"
    roster, bounds, invalid = _roster(positions, fills, decisions, specialized)
    ids = {row["paper_id"] for row in positions}
    orphans = [row for row in fills if row["paper_id"] not in ids]
    net, fees = defaultdict(Decimal), defaultdict(Decimal)
    reconciled = [row for row in operations if row["ledger_state"] == "RECONCILED"]
    for row in reconciled:
        net[row["currency"]] += _decimal(row["realized_net_pnl"])
        fees[row["currency"]] += _decimal(row["realized_fees"])
    proof = {}
    account_net = None
    account_state = "NO_VERIFICADO"
    account_detail = None
    account_reason = "SPECIALIZED_CASH_OR_UNRECONCILED_POSITION_REQUIRES_SEPARATE_ACCOUNT_PROOF"
    books = ("paper_cauciones", "paper_family_lifecycle", "paper_family_lifecycle_events",
             "paper_future_positions", "paper_fi_cash_entries")
    if any(reader.coverage[name]["state"] != "ALL_RETAINED_ROWS" or reader.coverage[name]["missing_columns"]
           for name in books):
        account_reason = "SPECIALIZED_LEDGER_COVERAGE_UNVERIFIED"
    elif len(reconciled) == len(positions) and not orphans and not invalid:
        if not any(specialized.values()):
            account_net = {key: str(value) for key, value in net.items()}
            account_state, account_reason = "RECONCILED_SPOT_ACCOUNT", ""
        elif "paper_equity_by_currency" not in reader.tables:
            account_reason = "PAPER_REALIZED_VALUATION_SOURCE_MISSING"
        else:
            reader.phase = "PAPER_REALIZED_RECONCILIATION"
            try:
                proof = _specialized_realized(reader, at, net, specialized, operations)
                account_net = {key: item["paper_realized"] for key, item in proof.items()}
                account_state, account_reason = "RECONCILED_PAPER_REALIZED", ""
            except ReadBudget:
                raise
            except ValuationIssue as exc:
                account_reason, account_detail = _error(exc), exc.detail
            except (KeyError, TypeError, AttributeError, IndexError, ArithmeticError, ValueError) as exc:
                account_reason = _error(exc)
    reader.check()
    return {"schema": SCHEMA, "state": "COMPLETE", "source": "NATIVE_PAPER_WAL", "known_at": at.isoformat(),
        "release_sha": os.getenv("POROTA_BUILD_SHA"), "dataset_id": identity["dataset_id"],
        "safety": {"mode": "PRODUCTION_PAPER", "native_real_orders_sent": 0,
                   "real_order_source": "NOT_CONSULTED", "counter_scope": "NATIVE_OBSERVER_COUNTER_ONLY"},
        "coverage": {"denominator": "ALL_RETAINED_NATIVE_POSITIONS_AND_FILLS_NO_SESSION_FILTER",
            "positions": len(positions), "fills": len(fills), "simulated_order_intents": len(decisions),
            "orders": None, "orders_reason": "NO_DISTINCT_ORDER_LEDGER_BUY_SELL_DECISIONS_ARE_INTENTS",
            "all_retained_rows_read": True, "tables": reader.coverage, "source_time_bounds": bounds,
            "invalid_clock_counts": invalid, "historical_trajectory_state": "HISTORICAL_INPUTS_NOT_RETAINED",
            "external_audits": "ACTIONS_ARTIFACTS_NOT_MOUNTED_NOT_USED_TO_RESTRICT_NATIVE_DENOMINATOR"},
        "limits": {"positions": MAX_POSITIONS, "fills_and_family_events": MAX_FILLS,
                   "valuations_per_currency": MAX_VALUATIONS_PER_CURRENCY,
                   "actionable_decisions": MAX_DECISIONS, "query_seconds": MAX_SECONDS, "json_bytes": MAX_BODY_BYTES},
        "roster": roster, "operations": operations, "orphan_fills": orphans, "specialized": specialized,
         "scalping_execution": _scalping_execution_summary(operations, orphans),
        "legacy_gate_reason_cases": _legacy_gate_reasons(reader),
        "totals": {"reconciled_spot_positions": len(reconciled), "unreconciled_spot_positions": len(positions)-len(reconciled),
            "spot_realized_net_by_currency": {key: str(value) for key, value in net.items()},
            "spot_realized_fees_by_currency": {key: str(value) for key, value in fees.items()},
            "account_realized_net_by_currency": account_net, "specialized_proof": proof,
            "account_net_state": account_state, "account_net_reason": account_reason,
            "account_net_detail": account_detail,
            "open_positions": sum(row.get("effective_state") == "OPEN" for row in operations),
            "original_exit_assessments": len(originals), "first_triggers": len(triggers),
            "no_optimality_claim": True}}


def _atomic(path, payload):
    path = checked_path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > MAX_REPORT_BYTES:
        raise ReadBudget("RETROSPECTIVE_REPORT_BYTE_BUDGET")
    with NamedTemporaryFile("wb", prefix=".retrospective-", suffix=".tmp", dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    try:
        os.replace(staged, checked_path(path))
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        staged.unlink(missing_ok=True)
    return sha256(encoded).hexdigest(), len(encoded)


def materialize(*, at, db_path=None, root=None):
    at = _clock(at)
    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise ValueError("RETROSPECTIVE_NATIVE_SOURCE_UNVERIFIED")
    if (os.getenv("ALLOW_REAL_ORDERS", "false").lower() not in {"false", "0", ""}
            or os.getenv("REAL_ORDER_CAPABILITY", "BLOCKED") != "BLOCKED"
            or os.getenv("EXECUTION_MODE", "SIMULATION") not in {"SIMULATION", "SIMULATED"}):
        raise ValueError("RETROSPECTIVE_PAPER_SAFETY_CONTRADICTION")
    info = source.stat()
    with source_reader(source) as read:
        read.execute("BEGIN")
        identity = identity_from_connection(read)
        guard = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if (guard is None or guard[0] != "PRODUCTION_PAPER" or type(guard[1]) is not int or guard[1] != 0
                or identity.get("initial_capital_json") != capital_profile()
                or read.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal"):
            raise ValueError("RETROSPECTIVE_PAPER_STATE_UNVERIFIED")
        reader = Reader(read)
        try:
            payload = _build(reader, identity, at, source)
        except (ReadBudget, sqlite3.Error) as exc:
            if not isinstance(exc, ReadBudget) and getattr(exc, "sqlite_errorname", None) != "SQLITE_INTERRUPT":
                raise
            reason = _error(exc) if isinstance(exc, ReadBudget) else "RETROSPECTIVE_QUERY_TIME_BUDGET"
            payload = {"schema": SCHEMA, "state": "NO_VERIFICADO", "reason": reason,
                "failure_phase": reader.phase,
                "source": "NATIVE_PAPER_WAL", "known_at": at.isoformat(), "dataset_id": identity["dataset_id"],
                "coverage": {"all_retained_rows_read": False, "tables": reader.coverage}, "totals": None}
    after = source.stat()
    if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):
        raise ValueError("RETROSPECTIVE_NATIVE_SOURCE_REPLACED")
    target = (Path(root) if root is not None else artifact_root(source) / "reports") / NAME
    digest, size = _atomic(target, payload)
    return {"state": payload["state"], "path": str(target), "sha256": digest, "bytes": size,
            "reason": payload.get("reason"), "counts": {key: payload.get("coverage", {}).get(key)
                for key in ("positions", "fills", "simulated_order_intents")},
            "coverage": {"all_retained_rows_read": payload["coverage"]["all_retained_rows_read"],
                         "account_net_state": payload["totals"]["account_net_state"] if payload["totals"] else "NO_VERIFICADO",
                         "account_net_reason": payload["totals"]["account_net_reason"] if payload["totals"] else payload["reason"],
                         "sessions": len(payload.get("roster", [])),
                         "first_session": payload["roster"][0]["session_date_art"] if payload.get("roster") else None,
                         "last_session": payload["roster"][-1]["session_date_art"] if payload.get("roster") else None,
                         "unreconciled_positions": payload["totals"]["unreconciled_spot_positions"] if payload.get("totals") else None},
            **({"failure_phase": payload["failure_phase"]} if "failure_phase" in payload else {})}

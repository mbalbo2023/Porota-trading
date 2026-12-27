"""Read PAPER evidence at its decision, fill and order-book clocks."""
import hashlib
import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from bs_instrument_contracts import aware_datetime
from fc_mfe_mae_provenance_rc6 import Identity, PriceObservation, TradeWindow, measure
from rc6_fixed_income_paper_model import FAMILIES as FI_FAMILIES, SCHEMA as FI_MODEL

FIELDS = ("symbol", "asset_class", "market", "currency", "settlement")
ABSENT = {"", "UNKNOWN", "NO_VERIFICADO", "UNAVAILABLE"}
EXIT_REASONS = {
    "STOP_PAPER": "El bid alcanzó o atravesó el stop de la posición",
    "TAKE_PROFIT_PAPER": "El bid alcanzó el objetivo de ganancia",
    "EOD_PAPER": "Llegó el horario de salida de la sesión",
    "MAX_HOLD_PAPER": "Se cumplió el plazo máximo de permanencia",
    "SCALPING_MAX_HOLD_PAPER": "Se cumplió el plazo máximo de scalping",
}
EXIT_PRICE_STATE = {**EXIT_REASONS, "WITHIN_THRESHOLDS": "Bid dentro de los umbrales",
                    "BOOK_UNAVAILABLE": "La ronda no acreditó un libro válido",
                    "THRESHOLDS_UNVERIFIED": "Umbrales sin verificar"}
NO_SIGNAL_BUDGET = dict.fromkeys(
    ("COLD_DISCOVERY_NO_SIGNAL_BUDGET", "OBSERVATION_NO_SIGNAL_BUDGET"),
    "Observación sin presupuesto de señal. La variante quedó fuera del turno de entrada PAPER del escáner.",
)
HOLD_REASONS = {
    **NO_SIGNAL_BUDGET,
    "EMERGENCY_POSITION_CAP": "La cartera PAPER alcanzó el límite técnico global de posiciones (Spot, Futuros y FCI).",
    "EMERGENCY_POSITION_CAP_CONFIG_INVALID": "La configuración del límite técnico global de posiciones no es válida.",
    "FCI_POSITION_LEDGER_UNVERIFIED": "El ledger FCI no acredita un evento de apertura para cada compromiso; no se puede considerar libre ese cupo.",
    "EXIT_READER_UNAVAILABLE": "El lector de salidas no estaba disponible para admitir nuevas posiciones",
    "EXIT_READER_STALE": "Venció el latido del lector de salidas",
    "EXIT_READER_FUTURE": "El latido del lector de salidas es posterior al control de admisión",
    "EXIT_SUPERVISOR_FUTURE": "El latido del supervisor de salidas es posterior al control de admisión",
    "EXIT_READER_INVALID_CLOCK": "El reloj del lector de salidas no permitió acreditar el latido",
    "EXIT_READER_COVERAGE_UNVERIFIED": "Falta el recibo de cobertura del lector de salidas",
    "EXIT_READER_COVERAGE_EXPIRED": "Venció la cobertura acreditada de los libros de salida",
    "EXIT_READER_GATEWAY_CHANGED": "El Gateway cambió desde la última ronda de salidas",
    "EXIT_READER_PORTFOLIO_CHANGED": "La cartera cambió desde la última ronda de salidas",
    "SIGNAL_EVENT_SPAN_INSUFFICIENT": "Los negocios observados cubrieron menos tiempo del requerido",
    "BASELINE_SCORE_THRESHOLD": "El puntaje quedó debajo del umbral de la estrategia",
    "SCANNER_INFEASIBLE": "El plan del scanner quedó sin capacidad acreditada para entradas PAPER.",
    "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED": "El lote asignó cupo de observación. Faltó confirmar un par fresco de negocio y libro para evaluar la señal.",
    "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY": "El par fresco se evaluó en un turno de observación IOL.",
}
OBSERVATION_REASONS = {"IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY", "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED"}
SCANNER_OPENING_REASONS = {*NO_SIGNAL_BUDGET, "SCANNER_INFEASIBLE"}


def object_terms(value):
    return value if isinstance(value, dict) else {}


def number(value):
    try:
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (ValueError, InvalidOperation):
        return None


def clock(value):
    try:
        return aware_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return None


def identity(row):
    return tuple(str(row.get(k) or "").strip().upper() for k in FIELDS)


def payload(receipt, key):
    raw = receipt.get("payload_json")
    if not isinstance(raw, str) or hashlib.sha256(raw.encode()).hexdigest() != receipt.get("payload_sha256"):
        return {}
    try:
        item = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return item if isinstance(item, dict) and item.get("decision_key") == key else {}


def receipts_by_key(store, keys):
    required = {"decision_key", "payload_json", "payload_sha256"}
    if not keys or not required <= store.columns("decision_evidence_snapshots"):
        return {}
    slots = ",".join("?" for _ in keys)
    rows = store.query(f"""SELECT decision_key, payload_sha256,
        CASE WHEN length(CAST(payload_json AS BLOB)) <= 131072 THEN payload_json END AS payload_json
        FROM decision_evidence_snapshots WHERE decision_key IN ({slots})""", keys)
    return {r["decision_key"]: r for r in rows}


# This version identifies the exact reason read from a native row, not the
# full (possibly size-bounded) detail_json and not a reconstructed PIT gate.
# The id changes on the producer's INSERT OR REPLACE; the digest also detects
# a change to the reason even when evaluated_at repeats.
REASON_VERSION_SCHEMA = "rc6.dashboard.decision-reason.v1"
GATE_REASON_FIELDS = {"id", "decision_key", "symbol", "evaluated_at", "reason"}


def reason_version(table, row, *, clock_field):
    values = (row.get("decision_key"), row.get("id"), row.get(clock_field), row.get("reason"))
    key, row_id, recorded_at, reason = values
    if (not isinstance(key, str) or not key or type(row_id) is not int or row_id <= 0
            or not clock(recorded_at) or not isinstance(reason, str) or not reason):
        return None
    raw = json.dumps([REASON_VERSION_SCHEMA, table, *values], ensure_ascii=False,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def decision_reason_provenance(row, gate, receipt, pit, *, gate_schema_available,
                               gate_identity_conflict=False):
    """Keep the native signal, live factual evaluation and first PIT capture distinct.

    Called before overwriting row["reason"]. All values come from the same
    request-scoped read transaction; no second lookup or new write is needed.
    """
    source = "trade_gate_evaluations" if gate.get("reason") else "paper_decisions"
    reason_row = gate if source == "trade_gate_evaluations" else row
    clock_field = "evaluated_at" if source == "trade_gate_evaluations" else "decided_at"
    digest = reason_version(source, reason_row, clock_field=clock_field)
    gate_digest = reason_version("trade_gate_evaluations", gate, clock_field="evaluated_at")
    if not gate_schema_available:
        state = "ESQUEMA_DE_EVALUACION_SIN_ACREDITAR"
    elif gate_identity_conflict:
        state = "IDENTIDAD_DE_EVALUACION_EN_CONFLICTO"
    elif gate:
        state = "VERSION_AL_CORTE" if gate_digest else "VERSION_SIN_ACREDITAR"
    elif row.get("action") == "HOLD":
        state = "SIN_EVALUACION_DE_ENTRADA_AL_CORTE"
    else:
        state = "SIN_RECIBO_DE_EVALUACION_AL_CORTE"
    # The caller decoded pit using payload(), which checks the raw SHA and key.
    first_capture = object_terms(pit.get("decision"))
    # The immutable native receipt may be a later final BUY gate capture,
    # not a receipt of the earlier BUY signal. Preserve its own clock and
    # never call a newer mutable gate the historical captured version.
    pit_valid = (pit.get("schema") == "rc6.decision-inputs.v1"
                 and pit.get("capture_phase") == "NATIVE_DECISION"
                 and pit.get("decision_key") == row.get("decision_key")
                 and first_capture.get("symbol") == row.get("symbol")
                 and clock(pit.get("captured_at")) is not None
                 and isinstance(first_capture.get("reason"), str)
                 and bool(first_capture["reason"])
                 and isinstance(receipt.get("payload_sha256"), str))
    return {
        "native_reason": row.get("reason"),
        "reason_source": source,
        "reason_version": digest,
        "reason_version_reason": "No hay clave, id, reloj y motivo acreditados en la fila fuente.",
        "gate_version_state": state,
        "gate_version_id": gate.get("id") if gate_digest else None,
        "gate_version_at": gate.get("evaluated_at") if gate_digest else None,
        "gate_reason_version": gate_digest,
        "gate_reason_version_reason": "No se acreditó una evaluación factual exacta en este corte.",
        "first_capture_reason": first_capture.get("reason") if pit_valid else None,
        "first_capture_at": pit.get("captured_at") if pit_valid else None,
        "first_capture_sha256": receipt.get("payload_sha256") if pit_valid else None,
        "first_capture_reason_reason": "Falta la primera captura nativa con identidad, reloj y huella verificados.",
    }


def frozen_decision_quotes(store, rows):
    """Read decision-time quotes for native BUY/SELL rows in the displayed page."""
    from rc6_paper_causal_decision_receipt import read_verified_freeze

    keys = [row["decision_key"] for row in rows if row.get("decision_key") and row.get("action") in {"BUY", "SELL"}]
    if not keys or not {"decision_key", "freeze_payload_json", "freeze_sha256"} <= store.columns("paper_causal_decision_freezes"):
        return {}
    quotes = {}
    for key in keys:
        try:
            frozen, _, _ = read_verified_freeze(store.connection, key)
        except sqlite3.Error:
            store.errors.append("QUERY_UNAVAILABLE")
            return {}
        if not frozen or not isinstance(frozen.get("identity"), list) or len(frozen["identity"]) != len(FIELDS):
            continue
        quotes[key] = {**object_terms(frozen.get("quote_used")), **dict(zip(FIELDS, frozen["identity"])),
                       "observed_at": frozen.get("quote_observed_at"), "book_at": frozen.get("quote_native_book_at")}
    return quotes


# Local reader status codes only. Do not echo arbitrary receipt content.
_EXIT_ROUND_FAILURES = {
    "STOP_REQUESTED": "se solicitó detener el lector",
    "READ_FAILURE": "falló una lectura de salida",
    "LEDGER_BEFORE_INVALID": "la cartera inicial no pudo conciliarse",
    "LEDGER_AFTER_INVALID": "la cartera final no pudo conciliarse",
    "SCOPE_CHANGED": "cambió la cartera durante la ronda",
    "BOOKS_UNVERIFIED": "faltó acreditar libros para todas las abiertas",
    "DEADLINE": "se superó el plazo de la ronda",
    "GENERATION_INVALID": "la generación del Gateway no estaba acreditada",
    "GENERATION_CHANGED": "cambió la generación del Gateway",
    "PROVIDER_UNVERIFIED": "el proveedor no coincidía",
    "ROLE_UNVERIFIED": "el registro del lector en el Gateway no coincidía",
    "AUTH_NOT_CURRENT": "la autenticación IOL del Gateway no estaba vigente",
    "WIRE_BUDGET_UNATTACHED": "faltó acreditar el presupuesto compartido",
    "SOCKET_UNVERIFIED": "el socket del Gateway no estaba acreditado o cambió",
}


def _reader_veto(receipt):
    """Describe the original EXIT round. A later heartbeat cannot explain this decision."""
    state = receipt.get("reader_state")
    if state == "WAITING_MARKET":
        return "El lector de salidas esperaba la apertura del mercado de contado."
    if state == "DEGRADED":
        detail = receipt.get("reader_detail")
        base, separator, raw_codes = (detail if isinstance(detail, str) else "").partition("; failed_checks=")
        codes = raw_codes.split(",") if separator else []
        valid_codes = not separator or (len(codes) == len(set(codes))
                                       and all(code in _EXIT_ROUND_FAILURES for code in codes))
        match = re.fullmatch(
            r"\d{1,6} errores de lectura de abiertas; round_seconds=([0-9]{1,6}\.[0-9]{6}); "
            r"critical_cadence_seconds=([1-9][0-9]{0,4}(?:\.[0-9]{1,6})?); provider=IOL_REST; "
            r"open_positions=\d{1,6}; verified_books=\d{1,6}; budget_round=NO_VERIFICADO", base)
        if match and valid_codes:
            if Decimal(match[1]) > Decimal(match[2]):
                elapsed, limit = (value.replace(".", ",") for value in match.groups())
                message = f"La ronda de salidas duró {elapsed} s y superó el límite de {limit} s."
                others = [_EXIT_ROUND_FAILURES[code] for code in codes if code != "DEADLINE"]
                return message + (" Además, " + "; ".join(others) + "." if others else "")
            if codes:
                return "La ronda de salidas quedó degradada: " + "; ".join(
                    _EXIT_ROUND_FAILURES[code] for code in codes) + "."
        return "La ronda de salidas quedó degradada. Faltó acreditar la cobertura para una nueva entrada."
    return None


def decision_terms(row, facts, gate, pit, *, frozen_quote=None):
    quote = object_terms(pit.get("quote_used"))
    source = "paper_decisions + decision_evidence_snapshots"
    expected = {"symbol": row["symbol"], "asset_class": facts.get("asset_class") or facts.get("family"),
                "market": facts.get("market"), "currency": facts.get("currency"), "settlement": facts.get("settlement")}
    actual, fallback = identity(quote), identity(expected)
    exact = not ABSENT.intersection(actual)
    conflict = any(a not in ABSENT and b not in ABSENT and a != b for a, b in zip(actual, fallback))
    decision_at, source_at, book_at = clock(row.get("decided_at")), clock(quote.get("observed_at")), clock(quote.get("book_at"))
    # Native decision snapshots use q.observed_at for decided_at. A final BUY
    # receipt may bind the actual admission quote at a later clock.
    causal = bool(decision_at and source_at and source_at <= decision_at)
    if frozen_quote and not conflict and (not exact or not causal):
        frozen_identity = identity(frozen_quote)
        frozen_at = clock(frozen_quote.get("observed_at"))
        matched = all(b in ABSENT or a == b for a, b in zip(frozen_identity, fallback))
        if exact:
            matched = matched and frozen_identity == actual
        if matched and not ABSENT.intersection(frozen_identity) and decision_at and frozen_at == decision_at:
            quote, actual, source_at = frozen_quote, frozen_identity, frozen_at
            book_at, exact, causal = clock(quote.get("book_at")), True, True
            source = "paper_decisions + paper_causal_decision_freezes"
    trusted = exact and causal and not conflict
    identity_reason = ("Identidad acreditada por la cotización del recibo de esta decisión." if trusted else
                       "La identidad de la cotización contradice las variables de la decisión." if conflict else
                       "El reloj de la cotización es posterior a la decisión o no está acreditado." if exact else
                       "El recibo de esta decisión carece de una identidad contractual completa.")
    if trusted:
        values = actual
    elif conflict:
        # A contradictory receipt must not merge two contracts, even if one
        # field happens to match. The decision retains its native ticker.
        values = (fallback[0], "", "", "", "")
        source = "paper_decisions (recibo en conflicto)"
    else:
        values = tuple(value if value not in ABSENT else "" for value in fallback)
        source = "paper_decisions"
        if any(values[1:]):
            identity_reason += " Los campos visibles provienen de las variables originales de la decisión."

    row.update(family=values[1] or None, market=values[2] or None, currency=values[3] or None,
               settlement=values[4] or None, identity_reason=identity_reason,
               currency_reason=identity_reason, market_reason=identity_reason,
               family_reason=identity_reason, settlement_reason=identity_reason,
               provider_clock=quote.get("book_at") if trusted and book_at and book_at <= source_at else None,
               receipt_clock=quote.get("observed_at") if trusted else None,
               source=source)
    if trusted:
        row["identity"] = json.dumps(actual, separators=(",", ":"))
    if trusted and row["provider_clock"]:
        row["liquidity"] = {k: quote[k] for k in ("bid", "ask", "bid_size", "ask_size") if quote.get(k) is not None}
    gate_reason = (gate.get("reason") or row.get("reason") or "")
    code = facts.get("reason_code") or gate_reason
    row["first_filter"] = HOLD_REASONS.get(code, HOLD_REASONS.get(gate_reason, gate_reason))
    inputs = object_terms(pit.get("inputs_used"))
    if row.get("action") == "HOLD" and gate_reason in OBSERVATION_REASONS:
        _observation_terms(row, gate_reason, inputs if trusted else {})
    elif row.get("action") == "HOLD" and gate_reason in NO_SIGNAL_BUDGET:
        row.update(result_display="OBSERVATION_ONLY", first_filter=NO_SIGNAL_BUDGET[gate_reason],
                   signal="NOT_EVALUATED", score=None, score_reason="Sin turno para evaluar la señal de entrada.")
    elif row.get("action") == "HOLD" and values[1] in {"BONOS", "LETRAS", "OBLIGACIONES"}:
        _fixed_income_hold_terms(row, facts, gate_reason)
    retained = facts.get("exit_admission") or inputs.get("exit_admission")
    row["exit_admission_reason"] = "El primer filtro de esta decisión fue otro."
    if isinstance(retained, dict) and retained.get("reason") == gate_reason:
        row["exit_admission"] = retained
        if retained.get("reader_state") == "VERIFYING" and code == "EXIT_READER_UNAVAILABLE":
            row["first_filter"] = "El lector recorría posiciones abiertas. Esa ronda aún no acreditaba nuevas entradas."
        if (trusted and row.get("action") == "HOLD" and code == gate_reason == "EXIT_READER_UNAVAILABLE"
                and inputs.get("exit_admission") == retained):
            row["first_filter"] = _reader_veto(retained) or row["first_filter"]
        if row.get("action") == "HOLD" and row.get("signal") == "NO_VERIFICADO" and str(code).startswith("EXIT_"):
            row["signal"] = "NOT_EVALUATED"
    elif str(gate_reason).startswith("EXIT_"):
        row["exit_admission_reason"] = "La decisión histórica conserva el motivo, sin el latido ni el detalle de esa ronda."
    _economics_terms(row, gate)


def _observation_terms(row, reason, inputs):
    confirmed = reason == "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY"
    row.update(result_display="OBSERVATION_ONLY" if confirmed else "OBSERVATION_PAIR_UNVERIFIED",
               first_filter=HOLD_REASONS[reason],
               score=None, score_reason="La observación no acredita un puntaje de señal.")
    blocked_by = inputs.get("scanner_opening_block_reason")
    if isinstance(blocked_by, str) and blocked_by in SCANNER_OPENING_REASONS:
        row["first_filter"] += " " + HOLD_REASONS[blocked_by]
    else:
        row["scanner_opening_reason"] = ("El recibo de la observación no acredita el motivo original del scanner. "
                                         "La señal observada y el bloqueo posterior son etapas distintas.")
    if not confirmed:
        row["signal"] = "NOT_EVALUATED"
        return
    observed = object_terms(inputs.get("observed_signal"))
    if observed.get("action") in ("BUY", "HOLD", "SELL"):
        trace = object_terms(observed.get("entry_gate_trace"))
        veto = trace.get("first_veto")
        row.update(signal=observed["action"], score=observed.get("score"),
                   observed_signal_reason=HOLD_REASONS.get(veto, observed.get("reason"))
                   if isinstance(veto, str) else observed.get("reason"))
    else:
        row["signal_reason"] = "Falta el resultado de la señal en el recibo de esta observación."


def _fixed_income_hold_terms(row, facts, reason):
    prefix = "STRATEGY_NOT_VALIDATED:"
    if not reason.startswith(prefix):
        return
    from .family_execution import REASONS

    strategy = facts.get("strategy")
    code = reason.removeprefix(prefix).strip()
    row.update(strategy=(strategy if isinstance(strategy, str) and strategy else "Validación de renta fija PAPER"),
               first_filter=REASONS.get(code, f"Se detuvo la validación de renta fija. {code}"))
    if code == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED" or (code.startswith("FI_SHADOW_PROVIDER_") and code in REASONS):
        row["signal"] = "NOT_EVALUATED"


def _fi_liquidity_amounts(row, detail):
    """A permitted liquidity experiment has no forecast of a profitable exit."""
    if (row.get("family") not in FI_FAMILIES or row.get("currency") != "ARS"
            or row.get("market") != "BYMA" or row.get("settlement") != "A-24HS"
            or detail.get("scenario_is_forecast") is not False or detail.get("passed") is not True):
        return None
    amounts = {}
    for key in ("entry_outlay", "full_principal_risk", "observed_liquidation_cash", "observed_liquidation_net"):
        raw = detail.get(key)
        if not isinstance(raw, str) or not re.fullmatch(r"-?[0-9]{1,16}(?:\.[0-9]{1,10})?", raw):
            return None
        amounts[key] = raw
    debit, reserve, cash, net = map(Decimal, amounts.values())
    if debit <= 0 or debit != reserve or cash < 0 or cash - debit != net:
        return None
    return dict(amounts, paper_model=FI_MODEL, scenario_is_forecast=False)


def _economics_terms(row, gate):
    detail = gate.get("economics")
    if not isinstance(detail, dict) or not detail:
        gates = object_terms(row.get("gates"))
        # The native broker writes this exact gate tuple when the BUY signal
        # loses opening authority before calling the economic evaluator.
        blocked_before_economics = (row.get("action") == "BUY" and len(gate) > 1 and "economics" not in gate
            and (gates.get("technical_gate"), gates.get("ai_gate"), gates.get("patrimonial_gate"),
                 gates.get("final_result")) == ("APPROVE", "NOT_USED", "NOT_EVALUATED", "BLOCKED"))
        if blocked_before_economics:
            row["economics"] = "NOT_EVALUATED"
        if row.get("economics") == "NOT_EVALUATED":
            row["economics_reason"] = "Este registro se detuvo antes de la evaluación económica de entrada PAPER."
        elif not row.get("economics_reason"):
            row["economics_reason"] = "El registro no acredita el resultado de la evaluación económica de entrada PAPER."
        row["economics_display"] = row.get("economics")
        return
    observed = None
    if detail.get("error"):
        state = "ECONOMICS_UNAVAILABLE"
        row["economics_reason"] = "El evaluador económico rechazó los insumos y no produjo un cálculo."
    elif detail.get("quantity_pending") is True:
        state = "PENDING_QUANTITY"
    elif detail.get("paper_model") == FI_MODEL and detail.get("passed") is not False:
        observed = _fi_liquidity_amounts(row, detail)
        if observed:
            state = "FI_LIQUIDITY_EXPERIMENT_ONLY"
            row["economics_reason"] = (
                "Permiso para probar liquidez en PAPER, sin pronóstico de ganancia. "
                f"Liquidar al precio comprador observado daría {observed['observed_liquidation_net']} ARS netos."
            )
        else:
            state = "ECONOMICS_UNAVAILABLE"
            row["economics_reason"] = "El recibo de la prueba de liquidez no permite conciliar los importes."
    elif type(detail.get("passed")) is bool:
        state = "PASS" if detail["passed"] else "FAIL"
    else:
        state = detail.get("state") or "NO_VERIFICADO"
    row.update(economics=state, economics_detail={k: detail[k] for k in (
        "reason_code", "state", "passed", "quantity_pending", "expected_cost", "entry_cost", "stop_exit_cost",
        "target_exit_cost", "full_leg_rate", "rebated_leg_rate", "net_reward_risk", "minimum_net_reward_risk",
        "modeled_tariff", "error") if detail.get(k) is not None})
    if observed:
        row["economics_detail"].update(observed)
    mode = gate.get("economics_mode")
    row["economics_display"] = state
    if mode in ("SHADOW", "BINDING"):
        row["economics_detail"]["modo"] = mode
        row["economics_mode"] = mode
        if state in ("PASS", "FAIL"):
            row["economics_display"] = f"{state} · {mode}"
    elif state in ("PASS", "FAIL"):
        row["economics_display"] = f"{state} · modo sin acreditar"
    if state == "FAIL":
        if mode == "SHADOW":
            row["economics_reason"] = "Resultado económico negativo en SHADOW: evaluación observacional, no veto de admisión."
        elif mode == "BINDING":
            row["economics_reason"] = "Resultado negativo del filtro económico vinculante; no habilita una nueva apertura."
        else:
            row["economics_reason"] = "El resultado es negativo, pero el recibo no acredita si el filtro era vinculante."
    row["expected_cost"] = detail.get("expected_cost")


def entry_side(row, fills):
    buys = [f for f in fills if f.get("side") == "BUY_SIMULATED"]
    if len(buys) != 1:
        return None
    fill = buys[0]
    if (fill.get("source") != row.get("source") or not clock(row["opened_at"])
            or clock(fill.get("filled_at")) != clock(row["opened_at"])):
        return None
    for key, position_key in (("price", "entry_price"), ("quantity", "quantity")):
        value = number(fill.get(key))
        if value is None or value <= 0 or value != number(row.get(position_key)):
            return None
    return "LONG"


def financial_terms(row, features, learning, receipt, *, fills=()):
    key = learning.get("financial_admission_snapshot_key") or features.get("financial_admission_snapshot_key")
    expected_digest = learning.get("financial_admission_snapshot_sha256") or features.get("financial_admission_snapshot_sha256")
    pit = payload(receipt, key) if key and expected_digest and expected_digest == receipt.get("payload_sha256") else {}
    good = (bool(pit) and pit.get("capture_phase") == "ATOMIC_PAPER_ADMISSION"
            and object_terms(pit.get("decision")).get("paper_id") == row.get("paper_id")
            and identity(object_terms(pit.get("quote_used"))) == identity(row)
            and clock(pit.get("admission_at")) == clock(row.get("opened_at")) and bool(clock(row.get("opened_at"))))
    # No read amplification: reuse the already batched exact receipt and fill
    # evidence. Neither the shared strategy_version nor an unverified feature
    # tag can identify a motor.
    row.update(execution_motor=None,
               execution_motor_reason="El recibo atómico y el fill no acreditan el motor de esta apertura.")
    link_fields = ("financial_admission_snapshot_key", "financial_admission_snapshot_sha256")
    consistent = all((data.get(link_fields[0]), data.get(link_fields[1]))
                     in ((None, None), (key, expected_digest))
                     for data in (features, learning))
    buys = [fill for fill in fills if fill.get("side") == "BUY_SIMULATED"]
    if (good and consistent and entry_side(row, fills) and len(buys) == 1
            and number(buys[0].get("costs")) is not None
            and number(buys[0].get("costs")) == number(row.get("entry_cost"))):
        from rc6_paper_retrospective import atomic_execution_motor
        motor = atomic_execution_motor(pit, key, row)
        if motor["execution_motor"]:
            row.update(execution_motor=("Scalping PAPER" if motor["execution_motor"] == "SCALPING_PAPER"
                                        else "Otro motor PAPER (clave nativa)"),
                       execution_motor_reason=motor["execution_motor_reason"])
            if motor.get("execution_candidate_key"):
                row.update(execution_candidate_key=motor["execution_candidate_key"],
                           execution_candidate_at=motor["execution_candidate_at"])
    row["entry_authority"] = "Admisión PAPER registrada junto al fill" if good else None
    row["entry_authority_reason"] = "No se encontró el recibo atómico de admisión de esta posición con hash, identidad y hora coincidentes."
    row["admission_at"] = pit.get("admission_at") if good else None
    row["expected_economics_reason"] = "No existe un pronóstico económico vinculado a este fill."
    if good:
        economics = object_terms(object_terms(pit.get("inputs_used")).get("economics"))
        if economics.get("paper_model") == FI_MODEL:
            # The atomic receipt's passed flag authorizes the liquidity
            # experiment only. Do not make a negative observed liquidation
            # ratio look like the expected directional reward/risk.
            observed = _fi_liquidity_amounts(row, economics)
            row["expected_economics"] = None
            if observed:
                row.update(entry_economic_scope="FI_LIQUIDITY_EXPERIMENT_ONLY",
                    entry_economic_scope_reason="Permiso para probar liquidez en PAPER, sin pronóstico de ganancia.",
                    observed_liquidation_net=observed["observed_liquidation_net"])
                row["expected_economics_reason"] = row["entry_economic_scope_reason"]
            else:
                row.update(entry_economic_scope="ECONOMICS_UNAVAILABLE",
                    entry_economic_scope_reason="El recibo atómico no acredita los importes de la prueba de liquidez.")
        else:
            row["expected_economics"] = {k: economics[k] for k in (
                "passed","reason_code","net_reward_risk","net_reward_per_unit","net_loss_per_unit",
                "entry_cost","stop_exit_cost","target_exit_cost") if economics.get(k) is not None} or None
    elif object_terms(features.get("economics")).get("paper_model") == FI_MODEL:
        row.update(entry_economic_scope="NO_VERIFICADO",
            entry_economic_scope_reason="Sin recibo atómico conciliado, no se acredita el permiso económico de liquidez.")
    unit = features.get("quantity_unit")
    contract = object_terms(features.get("financial_contract"))
    spec = {**contract, "asset_class": contract.get("family")}
    if not unit and good and (not contract or identity(spec) == identity(row)):
        family = row.get("asset_class")
        # Quantity is expressed in countable securities for these native spot
        # contracts. Fixed-income nominal units require their own contract.
        unit = {"ACCIONES": "acciones", "CEDEARS": "certificados", "ETFS": "participaciones",
                "OPCIONES": "contratos"}.get(family)
        if not unit and object_terms(features.get("fixed_income_exit_plan")).get("quantity_unit") == "VN":
            unit = "valor nominal"
    row["unit"] = unit
    row["unit_reason"] = "El contrato de esta apertura no acredita la unidad de cantidad."


def deadlines(row, features, now):
    policy = object_terms(features.get("exit_policy"))
    opened = clock(row.get("opened_at"))
    minutes = number(policy.get("max_hold_minutes"))
    if features.get("execution_style") == "SCALPING_PAPER":
        scalping = number(features.get("scalping_max_hold_minutes"))
        minutes = min(minutes, scalping) if minutes and scalping and scalping > 0 else None
    if opened and minutes and minutes > 0:
        try:
            row["maxhold_at"] = (opened + timedelta(minutes=float(minutes))).isoformat()
        except (OverflowError, ValueError):
            pass
    plan = object_terms(features.get("fixed_income_exit_plan"))
    if opened and plan.get("market_sale", policy.get("market_sale")) is True:
        deadline = clock(plan.get("exit_at"))
        if deadline and deadline > opened:
            row["maxhold_at"] = deadline.isoformat()
    row["eod_at"] = policy.get("eod_at") or features.get("eod_deadline")
    row["maxhold_reason"] = "El recibo de apertura no conserva un plazo de permanencia aplicable."
    row["maxhold_at_reason"] = row["maxhold_reason"]
    row["eod_at_reason"] = ("La política capturada permite mantener esta posición al fin de rueda."
                            if policy.get("eod_disposition") == "CARRY_ELIGIBLE" else
                            "La política capturada no exige salida de fin de rueda." if policy.get("end_of_day") is False else
                            "La política histórica no conservó la hora límite de esa sesión.")
    at = clock(row.get("closed_at")) or now
    for prefix in ("maxhold", "eod"):
        end = clock(row.get(prefix + "_at"))
        row[prefix + "_remaining"] = max(0, (end - at).total_seconds()) if end else None
        row[prefix + "_remaining_reason"] = row[prefix + "_at_reason"]


def _book_origin(record, contract_identity):
    """Return an accredited source or one disjoint cause for rejection."""
    if record["source"] != "PRODUCTION_PAPER":
        return None, "registro ajeno al ledger PAPER"
    if record["metadata_source"] == "IOL_REST":
        return "IOL_REST", None
    raw = record["native_book"]
    if not raw:
        if str(record["metadata_source"] or "").startswith("PPI_CATALOG"):
            return None, "solo identidad de catálogo, sin recibo del libro"
        return None, "sin fuente de mercado o recibo nativo verificable"
    from rc6_fixed_income_sale_authority import native_book_fields
    try:
        receipt = json.loads(raw)
        if receipt.get("source") != "PPI":
            return None, "fuente del recibo histórico sin acreditar"
        verified = native_book_fields(receipt, contract_identity)
        if not all(number(record[k]) == verified[k] for k in ("bid", "ask", "bid_size", "ask_size")):
            return None, "precio o profundidad distintos del recibo"
        if (not clock(record["book_at"]) or clock(record["book_at"]) != clock(verified["book_at"])
                or not clock(verified["observed_at"]) or clock(verified["observed_at"]) > clock(record["observed_at"])):
            return None, "reloj del libro incompatible con el recibo"
        return "PPI", None
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, RecursionError):
        return None, "recibo histórico inválido o contrato distinto"


def book_source(record, contract_identity):
    return _book_origin(record, contract_identity)[0]


def _net_path_point(row, path, value, quantity, entry, factor, fee):
    """Only frozen full-lot marks before or at the first binding intention."""
    point = object_terms(value)
    if (path.get("schema") != "rc6.spot-bid-path.v1" or path.get("mode") != "SHADOW"
            or path.get("scope") != "OBSERVED_BIDS_FULL_LOT_BEFORE_PARTIAL_SALES"
            or path.get("decision_effect") != "OBSERVE_ONLY" or not point.get("market_source")
            or number(point.get("quantity")) != quantity):
        return None
    times = [clock(v) for v in (row.get("opened_at"), point.get("book_at"), point.get("received_at"),
             point.get("evaluated_at"), row.get("exit_due_at"), row.get("closed_at"))]
    if not all(times) or times != sorted(times):
        return None
    bid, depth, sell, cost, net = (number(point.get(k)) for k in
                                   ("bid", "available_depth", "sell_mark", "exit_cost", "net_mark"))
    if (None in (bid, depth, sell, cost, net) or depth < quantity or not 0 < sell <= bid or cost < 0
            or (sell * quantity * factor - entry * quantity * factor - fee - cost) != net):
        return None
    return net, times[1].isoformat()


def _exit_mandate(row, report):
    features = object_terms(row.get("features"))
    terms = object_terms(features.get("exit_policy"))
    cause = row.get("close_reason")
    carry = object_terms(row.get("carry"))
    if features.get("execution_style") == "SCALPING_PAPER":
        report["mandato"] = "Scalping intradiario, sin continuidad nocturna."
    elif terms.get("eod_disposition") == "REASSESS_AT_EOD":
        report["mandato"] = "Trading con una posible continuidad acotada a la rueda siguiente."
    elif terms.get("end_of_day") is True and terms.get("eod_at"):
        report["mandato"] = "Salida de fin de rueda prevista al abrir, sin revisión nocturna registrada en la apertura."
    else:
        report["mandato"] = "El registro no permite reconstruir el mandato completo de apertura."
    if cause in {"MAX_HOLD_PAPER", "SCALPING_MAX_HOLD_PAPER"}:
        report["regla temporal"] = "Se agotó el plazo de la estrategia. El reloj no calcula una pérdida."
        plan = object_terms(terms.get("max_hold_review"))
        review = object_terms(object_terms(row.get("exit_original_assessment")).get("max_hold_review"))
        if plan.get("schema") == "rc6.paper-intraday-review.v1":
            report["regla temporal"] = "La apertura preveía revisar señal, costos, profundidad y riesgo al vencer el plazo."
            if (review.get("decision") == "EXIT" and review.get("schema") == plan["schema"]
                    and clock(review.get("deadline_at")) and review.get("deadline_at") == plan.get("deadline_at")
                    and clock(review.get("evaluated_at")) and clock(review["evaluated_at"]) == clock(row.get("exit_due_at"))):
                report["límite intradiario"] = plan["deadline_at"]
                report["revisión de permanencia"] = {
                    "INTRADAY_BID_REVERSAL": "El precio comprador o el neto retrocedió durante la continuación.",
                    "INTRADAY_SIGNAL_NOT_POSITIVE": "La señal o el diferencial entre puntas dejó de justificar la espera.",
                    "INTRADAY_RECOVERY_INSUFFICIENT": "La recuperación modelada no compensaba los costos y el riesgo.",
                    "INTRADAY_DEADLINE_REACHED": "Terminó la ventana de revisión de la estrategia.",
                    "CARRY_BID_SIGNAL_UNVERIFIED": "Faltaron precios compradores válidos y espaciados.",
                    "INSUFFICIENT_FULL_LOT_DEPTH": "Faltó profundidad para liquidar el lote completo.",
                }.get(str(review.get("reason")), "La revisión no acreditó las condiciones de continuidad.")
            else:
                report["revisión de permanencia"] = "Sin comprobante de revisión conciliado con la primera intención."
    elif cause == "EOD_PAPER":
        report["regla temporal"] = "Se alcanzó el corte de la sesión. La venta exige un libro disponible."
        if not carry:
            report["continuidad"] = "Sin recibo conciliado de revisión nocturna. No se puede atribuir un veto específico."
    if carry:
        report["continuidad"] = carry.get("explanation") or "Ver el recibo de continuidad."
        if carry.get("comparison"):
            report.update(carry["comparison"])


def _debt_close_analysis(row):
    from rc6_paper_retrospective import fi_reviews

    report = row["close_analysis"] = {"asiento": "Liquidación simulada de la venta en el mercado secundario."}
    cause = row.get("exit_original_cause")
    if not cause:
        report["motivo"] = "Falta conciliar la primera intención con su evaluación y los relojes del cierre."
        return
    features = object_terms(row.get("features"))
    plan = object_terms(features.get("fixed_income_exit_plan"))
    original = object_terms(row.get("exit_original_assessment"))
    minutes = plan.get("max_hold_minutes")
    review_at = clock(object_terms(plan.get("intraday_review")).get("review_at"))
    if review_at:
        from .components import clock_text
        report["mandato"] = f"Revisión prevista el {clock_text(review_at.isoformat())}. El título tiene su propio vencimiento."
    elif type(minutes) is int and minutes > 0:
        report["mandato"] = f"Plazo de la estrategia de {minutes} min. El título tiene su propio vencimiento."
    report["motivo"] = row["reason"]
    if original.get("price_state"):
        report["precio al decidir"] = original["price_state"]
    reviews = fi_reviews(row, features, original, row.get("exit_due_at"))
    first = reviews.get("first_max_hold_review")
    final = reviews.get("max_hold_review")
    if first:
        report["primera revisión"] = "El escenario de continuidad superó el costo y el riesgo estimados. Se mantuvo la posición."
    if final:
        why = {
            "FI_REVIEW_BID_REVERSAL": "El precio comprador retrocedió o se perdió la secuencia de revisiones.",
            "FI_REVIEW_BIDS_UNVERIFIED": "Faltaron tres precios compradores espaciados con profundidad suficiente.",
            "FI_REVIEW_NET_INSUFFICIENT": "El impulso o la ventaja neta ante un retroceso fueron insuficientes.",
            "FI_REVIEW_RISK_EXCEEDED": "La continuidad excedía la reserva de riesgo.",
            "FI_REVIEW_HARD_LIMIT": "Se alcanzó el límite intradiario de la estrategia.",
            "FI_REVIEW_LOT_OR_BOOK_CHANGED": "El lote o el libro dejaron de estar acreditados.",
            "FI_REVIEW_PRIOR_THRESHOLD": "Un precio anterior ya había alcanzado el stop o el objetivo.",
        }.get(final["reason"], "La revisión no acreditó las condiciones de continuidad.")
        report["revisión de permanencia"] = why + " (" + final["reason"] + ")"
    elif cause == "MAX_HOLD_PAPER":
        report["revisión de permanencia"] = "Sin comprobante de revisión económica al decidir la salida."
    tested = first or final
    if tested and "net_advantage_after_stress" in tested:
        report["escenario"] = ("Estimaciones de la revisión que permitió continuar." if first else
                                "Estimaciones al decidir la salida.") + " El neto realizado figura aparte."
        for key, label in (("immediate_exit_net", "neto de salida inmediata"),
                           ("continuation_net", "neto modelado al continuar"),
                           ("stressed_net", "neto bajo estrés"),
                           ("net_advantage_after_stress", "ventaja de continuar tras estrés")):
            if key in tested:
                report[label] = tested[key]


def _close_analysis(row, fills):
    """Explain the ledger separately from optimistic bounds and frozen experiments."""
    from cd_spot_ledger import entry_terms
    from rc6_paper_retrospective import FI_SETTLEMENT
    if row.get("close_reason") == FI_SETTLEMENT:
        _debt_close_analysis(row)
        return
    if row.get("asset_class") not in {"ACCIONES", "CEDEARS", "ETFS"}:
        return
    report = {"alcance": "PAPER realizado y observaciones SHADOW. Ninguna alternativa es una venta."}
    row["close_analysis"] = report
    _exit_mandate(row, report)
    gross, fee, exit_cost, actual = (number(row.get(k)) for k in ("gross_pnl", "entry_cost", "exit_cost", "net_pnl"))
    if (None in (gross, fee, exit_cost, actual) or min(fee, exit_cost) < 0
            or gross - fee - exit_cost != actual):
        report["resultado"] = "El bruto, los costos y el neto no se pudieron conciliar."
        return
    report["costos totales"] = str(fee + exit_cost)
    report["resultado"] = ("El movimiento de precio ya era negativo antes de los costos." if gross < 0
                           else "Los costos superaron el resultado bruto." if actual < 0
                           else "Equilibrio después de costos." if actual == 0 else "Ganancia después de costos.")
    if (row.get("side") != "LONG" or row.get("source") != "PRODUCTION_PAPER"
            or row.get("features_json_oversize") or row.get("remaining_quantity") != "0"
            or not any(f.get("side") == "BUY_SIMULATED" and number(f.get("costs")) == fee for f in fills)):
        report["trayectoria"] = "Sin lote de entrada y cierre conciliado."
        return
    try:
        quantity, fee, entry, factor = entry_terms({**row, "features_json": json.dumps(row["features"])})
        best = number(row.get("observed_best_bid"))
        if best is not None and best > 0:
            gap = (best - entry) * quantity * factor - fee
            report["mejor bid observado"] = str(best)
            report["margen al mejor bid antes del costo de venta"] = str(gap)
            report["cota teórica"] = ("Ni el mejor bid observado cubrió el desembolso de compra." if gap < 0 else
                                     "El mejor bid observado cubrió la compra antes de gastos de venta.")
            report["límite"] = "Supone vender el lote original sin costos ni deslizamiento. No acredita tamaño ni continuidad."
        else:
            report["trayectoria"] = "Sin mejor bid verificable. Ver cobertura y motivos de descarte."
        replay = object_terms(row.get("shadow_exit_replay"))
        if replay.get("state") == "REPLAYED_FACTS":
            path = object_terms(replay.get("path"))
            report["origen SHADOW"] = "Reproducción de observaciones factualizadas, exclusivamente fuera de rueda."
        else:
            # Historical inline observations remain historical, never
            # represented as a completed deferred replay.
            path = object_terms(object_terms(row.get("exit_latest_assessment")).get("shadow_path"))
            report["origen SHADOW"] = ("Observación histórica previa a la separación."
                if path else "Reproducción fuera de rueda no verificada: " + str(replay.get("reason") or "SIN_RECIBO"))
        best_net = _net_path_point(row, path, path.get("best_net_before_intent"), quantity, entry, factor, fee)
        if not best_net:
            report["lote completo"] = "Sin marca neta acreditada hasta la primera intención de salida."
            return
        report["mejor neto SHADOW del lote hasta la intención"] = str(best_net[0])
        report["libro del mejor neto"] = best_net[1]
        protection = _net_path_point(row, path, path.get("protect_on_first_net_decline"), quantity, entry, factor, fee)
        if protection and 0 < protection[0] <= best_net[0]:
            report["libro del primer retroceso con ganancia"] = protection[1]
            report["neto SHADOW al retroceso"] = str(protection[0])
            report["diferencia del retroceso frente al neto realizado"] = str(protection[0] - actual)
            later = object_terms(path.get("after_protection"))
            signal = clock(path["protect_on_first_net_decline"].get("evaluated_at"))
            subsequent = _net_path_point(row, path, later.get("point"), quantity, entry, factor, fee)
            if (later.get("status") == "FULL_LOT_MARK" and subsequent
                    and clock(later.get("signal_at")) == signal
                    and clock(later.get("book_at")) == clock(subsequent[1]) > signal):
                report["libro del primer precio posterior a la señal"] = subsequent[1]
                report["neto SHADOW al primer libro posterior"] = str(subsequent[0])
                report["diferencia del primer libro posterior frente al neto realizado"] = str(subsequent[0] - actual)
            else:
                report["precio posterior"] = "Sin primer libro posterior acreditado para el lote completo."
    except (ArithmeticError, TypeError, ValueError, KeyError, RecursionError):
        report["trayectoria"] = "Datos insuficientes para conciliar unidad, costo y trayectoria del lote."


def book_window(store, row, side, as_of, budget, deadline):
    """Measure valid, unique source books across the position's own holding window."""
    from rc6_trader_dashboard.projection import UNKNOWN
    identity_fields = identity(row)
    opening = clock(row.get("opened_at"))
    result = {"mfe": "NO_MEDIDO", "mae": "NO_MEDIDO", "executable_mark": UNKNOWN}
    def absent(reason):
        result.update(trajectory_reason=reason, executable_mark_reason=reason)
        return result
    if side not in {"LONG", "SHORT"} or not opening or not as_of or as_of < opening or ABSENT.intersection(identity_fields):
        return absent("Faltan el fill de entrada conciliado, la identidad exacta o la ventana de la posición.")
    need = set(FIELDS) | {"id", "book_at", "observed_at", "bid", "ask", "bid_size", "ask_size", "source", "metadata_source"}
    if not need <= store.columns("market_snapshots") or store.connection is None:
        return absent("El historial local no publica identidad, relojes, origen y profundidad de los libros.")
    raw_column = ("CASE WHEN length(ppi_native_rest_book)<=65536 THEN ppi_native_rest_book END"
                  if "ppi_native_rest_book" in store.columns("market_snapshots") else "NULL")
    # Bound the identity index by the full receipt-time range. MIN/MAX does
    # not assume insertion order: every matching receipt must lie inside it.
    # This reuses both installed indexes without creating an index on a live ledger.
    sql = f"""WITH bounds AS MATERIALIZED (
      SELECT min(id) lo,max(id) hi FROM market_snapshots
      WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?))
      SELECT book_at,observed_at,bid,ask,bid_size,ask_size,source,metadata_source,{raw_column} AS native_book
      FROM market_snapshots WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
      AND id BETWEEN (SELECT lo FROM bounds) AND (SELECT hi FROM bounds)
      AND julianday(observed_at) BETWEEN julianday(?) AND julianday(?)"""
    start = opening
    identities = defaultdict(dict)
    scanned = rejected = repeated = conflicted = 0
    discarded = defaultdict(int)
    db = store.connection
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 500)
    try:
        interval = ((start-timedelta(milliseconds=2)).isoformat(), (as_of+timedelta(milliseconds=2)).isoformat())
        store.query_count += 1
        with closing(db.execute(sql, (*interval, *identity_fields, *interval))) as cursor:
            for record in cursor:
                if time.monotonic() >= deadline:
                    return absent("La lectura de la ventana excedió el presupuesto de la petición; la trayectoria quedó incompleta.")
                read_at, event = clock(record["observed_at"]), clock(record["book_at"])
                if not read_at or not start <= read_at <= as_of:
                    continue
                scanned += 1
                source, problem = _book_origin(record, identity_fields)
                if not problem:
                    problem = ("hora fuera de la posición o posterior a recepción" if not event or not opening <= event <= read_at
                               else "libro vencido al recibir" if (read_at-event).total_seconds() > budget else None)
                if problem:
                    discarded[problem] += 1
                    rejected += 1
                    continue
                values = tuple(number(record[name]) for name in ("bid", "ask", "bid_size", "ask_size"))
                versions = identities[event]
                if values in versions:
                    previous, sources = versions[values]
                    if source in sources:
                        repeated += 1
                    sources.add(source)
                    versions[values] = (min(previous, read_at), sources)
                else:
                    versions[values] = (read_at, {source})
    except sqlite3.Error:
        reason = ("Se agotó el tiempo de consulta antes de completar la trayectoria."
                  if time.monotonic() >= deadline else "SQLite no pudo completar la lectura de libros del período.")
        return absent(reason)
    finally:
        db.set_progress_handler(None, 0)
    evidence = []
    contract = Identity(identity_fields[0], identity_fields[1], identity_fields[2], identity_fields[4], identity_fields[3])
    current = None
    max_event = max(identities, default=None)
    for event, versions in sorted(identities.items()):
        if len(versions) != 1:
            conflicted += 1
            continue
        values, (arrival, sources) = next(iter(versions.items()))
        source = " + ".join(sorted(sources))
        if None in values:
            discarded["campo numérico ausente"] += 1
            rejected += 1
            continue
        bid, ask, demand, offer = values
        if bid <= 0 or ask < bid or demand < 0 or offer < 0:
            discarded["precio o cantidad incoherente"] += 1
            rejected += 1
            continue
        price, depth, kind = (bid,demand,"BID") if side == "LONG" else (ask,offer,"ASK")
        if depth <= 0:
            discarded["sin cantidad disponible para salir"] += 1
            rejected += 1
            continue
        evidence.append(PriceObservation(contract,arrival.isoformat(),price,kind,source,event.isoformat()))
        if event == max_event and (as_of-event).total_seconds() <= budget:
            current = (event, arrival, price, depth)
    if current:
        event, arrival, price, depth = current
        result.update(bid_depth=str(depth), executable_mark="Libro fresco con profundidad observada",
                      exit_quote_at=event.isoformat(), exit_quote_received_at=arrival.isoformat(), exit_quote_price=str(price))
    else:
        result["executable_mark_reason"] = "El último libro exacto no acredita precio, profundidad y frescura al reloj mostrado."
    trade = TradeWindow(row["paper_id"],contract,side,row["entry_price"],opening.isoformat(),as_of.isoformat())
    calculation = measure(trade,evidence)
    times = sorted({clock(point.source_event_at) for point in evidence})
    result["trajectory_coverage"] = {"registros":scanned, "libros válidos":len(evidence),
                                      "lado observado":"BID" if side == "LONG" else "ASK",
                                      "fuentes de mercado":sorted({observation.source for observation in evidence}),
                                      "frescura máxima al recibir (s)":budget,
                                      "recapturas idénticas":repeated, "relojes contradictorios":conflicted,
                                      "descartados":rejected, "motivos de descarte": dict(discarded), "alcance":"Precios observados con profundidad positiva; sin garantía de continuidad o tamaño total."}
    if times:
        result["trajectory_coverage"].update({"primer libro":times[0].isoformat(),"último libro":times[-1].isoformat(),
                                              "desde apertura hasta primer libro (s)":(times[0] - opening).total_seconds(),
                                              "último libro hasta corte (s)":(as_of - times[-1]).total_seconds(),
                                              "máximo hueco interior (s)":max(((b-a).total_seconds() for a,b in zip(times,times[1:])),default=None)})
    if calculation["status"] == "MEDIDO":
        if side == "LONG":
            result["observed_best_bid"] = str(calculation["mfe_price"])
        result.update(mfe=str(calculation["mfe_exec_return"]*100), mae=str(calculation["mae_exec_return"]*100),
                      trajectory_reason="Extremos porcentuales de los libros observados de esta posición.")
    else:
        result["trajectory_reason"] = "Sin observaciones ejecutables del lado e identidad requeridos dentro de la posición."
    return result


def financial_rows(store, rows):
    """Batch related ledger reads for the visible positions, including all their fills."""
    from rc6_trader_dashboard.projection import json_object
    keys = [r["paper_id"] for r in rows]
    if not keys:
        return {}, {}, {}, {}, {}
    fills = {}
    if {"id", "side", "quantity", "price", "costs", "paper_id", "source", "filled_at"} <= store.columns("paper_fills"):
        book = {"fill_id", "book_at", "book_json"} <= store.columns("paper_book_consumption")
        extra = ",b.book_at,CASE WHEN length(b.book_json)<=4096 THEN b.book_json END AS book_json" if book else ""
        join = " LEFT JOIN paper_book_consumption b ON b.fill_id=f.id" if book else ""
        sql = ("SELECT f.id,f.paper_id,f.side,f.quantity,f.price,f.costs,f.source,f.filled_at" + extra +
               " FROM paper_fills f" + join + " WHERE f.paper_id IN (" + ",".join("?" for _ in keys) + ") ORDER BY f.id")
        for fill in store.query(sql, keys):
            fills.setdefault(fill["paper_id"], []).append(fill)
    samples = {}
    slots = ",".join("?" for _ in keys)
    columns = store.columns("paper_learning_samples")
    if {"paper_id", "features_json"} <= columns:
        measured = ("source, label_timestamp, net_return_pct," if {"source", "label_timestamp", "net_return_pct"} <= columns else "")
        entries = store.query(f"""SELECT paper_id, {measured}
            CASE WHEN json_valid(features_json) THEN json_extract(features_json, '$.financial_admission_snapshot_key') END AS financial_admission_snapshot_key,
            CASE WHEN json_valid(features_json) THEN json_extract(features_json, '$.financial_admission_snapshot_sha256') END AS financial_admission_snapshot_sha256
            FROM paper_learning_samples WHERE paper_id IN ({slots})""", keys)
        samples = {r["paper_id"]:r for r in entries}
    lookup = []
    for row in rows:
        sample = samples.get(row["paper_id"], {})
        key = sample.get("financial_admission_snapshot_key") or json_object(row.get("features_json")).get("financial_admission_snapshot_key")
        if key:
            lookup.append(key)
    receipts = receipts_by_key(store, lookup)
    triggers = {r["paper_id"]:r for r in store.by_keys("paper_exit_triggers","paper_id",keys)}
    assessments = defaultdict(dict)
    for assessment in store.by_keys("paper_exit_assessments", "paper_id", keys):
        assessments[assessment["paper_id"]][assessment.get("phase")] = assessment
    return fills, samples, receipts, triggers, assessments


def carry_terms(row, receipt, now):
    """Show the recorded EOD decision only when it belongs to this exact position."""
    from rc6_spot_carry import KEY, POLICY
    from .projection import json_object

    data = json_object(receipt.get("receipt_json"))
    evaluated = clock(receipt.get("evaluated_at"))
    opened = clock(row.get("opened_at"))
    closed = clock(row.get("closed_at")) if row.get("status") == "CLOSED" else now
    if (data.get("schema") != "rc6.paper-spot-carry.v1" or data.get("policy") != POLICY
            or row.get("asset_class") not in {"ACCIONES", "CEDEARS"} or row.get("market") != "BYMA"
            or not all(row.get(k) is not None for k in KEY) or data.get("identity") != {k: row[k] for k in KEY}
            or receipt.get("decision") not in {"CARRY", "EXIT"}
            or any(receipt.get(k) != data.get(k) for k in ("decision", "evaluated_at", "resume_at", "deadline_at", "reference_net"))
            or not (opened and evaluated and closed and opened <= evaluated <= min(now, closed))):
        return
    reason = data.get("reason")
    explanations = {
        "QUALIFIED": "Continuidad autorizada dentro del tiempo remanente, con nueva validación de riesgo.",
        "MAX_HOLD_BEFORE_NEXT_SESSION": "Sin tiempo operativo remanente al final de la rueda.",
        "CARRY_BID_SIGNAL_UNVERIFIED": "No se acreditó una serie de precios compradores espaciados hasta el libro final.",
        "CARRY_CAPITAL_CLOCK_UNVERIFIED": "La valuación de capital era posterior a la revisión.",
        "CARRY_SIGNAL_NOT_POSITIVE": "La señal o el spread no cumplieron las condiciones para continuar.",
        "CARRY_GAP_HISTORY_UNVERIFIED": "Faltaron pares históricos de cierre y apertura para medir el salto nocturno.",
        "CARRY_GAP_OUTSIDE_REMAINING_WINDOW": "Las aperturas observadas quedaron fuera del tiempo remanente.",
        "CARRY_NET_AFTER_GAP_INSUFFICIENT": "El neto esperado o la ventaja después del estrés no fueron positivos.",
        "CARRY_RISK_EXCEEDS_RESERVE": "La pérdida bajo estrés o el riesgo reservado superó el límite.",
        "CARRY_SHARED_RISK_EXCEEDS_RESERVE": "La exposición conjunta excedía la reserva de riesgo.",
        "CARRY_CASH_OR_EXPOSURE": "La caja o la exposición impidieron continuar.",
        "CARRY_WINDOW_MISSED": "La revisión llegó fuera de la ventana de operación.",
        "CARRY_BOOK_UNAVAILABLE_OR_EXIT_TRIGGER": "Faltó libro válido o el precio ya exigía salir.",
        "CARRY_POLICY_NOT_FROZEN": "No se acreditó el mandato original o el control de riesgo."
    }
    row["carry"] = {**receipt, "reason": reason,
                    "explanation": explanations.get(str(reason), "Ver el motivo de la decisión registrada al cierre.")}
    mean, immediate, stress, advantage = (number(data.get(k)) for k in
        ("modeled_gap_net_mean", "immediate_exit_net", "gap_downside", "net_advantage_after_stress"))
    if (None not in (mean, immediate, stress, advantage) and stress >= 0 and mean - immediate - stress == advantage):
        comparison = {"neto de salida inmediata": str(immediate), "neto medio modelado al continuar": str(mean),
                      "riesgo de salto descontado": str(stress), "ventaja de continuar tras estrés": str(advantage)}
        if reason == "CARRY_NET_AFTER_GAP_INSUFFICIENT" and advantage > 0 and mean <= 0:
            comparison["lectura SHADOW"] = ("Esperar mejoraba el resultado estimado tras estrés, pero el neto esperado "
                                           "seguía sin ser positivo. El mandato exigía ambas condiciones.")
        row["carry"]["comparison"] = comparison


def exit_details(row, assessments, sellers, final, side, now):
    from rc6_trader_dashboard.projection import json_object

    cause = row.get("exit_cause")
    row["exit_original_cause"] = cause
    due = clock(row.get("exit_due_at")) if cause else None
    if due and due > now:
        due = None
    observations = {}
    for phase in ("ORIGINAL", "LATEST"):
        receipt = assessments.get(phase, {})
        evaluated = clock(receipt.get("evaluated_at"))
        evidence = json_object(receipt.get("evidence_json"))
        if due and evaluated and due <= evaluated <= now and (phase == "LATEST" or evaluated == due) and evidence:
            book_at, received_at = clock(evidence.get("book_at")), clock(evidence.get("received_at"))
            if not (book_at and received_at and book_at <= received_at <= evaluated):
                for key in ("book_at", "received_at", "bid", "bid_size", "threshold_price", "market_source"):
                    evidence.pop(key, None)
            observations[phase] = {**evidence, "evaluated_at": receipt["evaluated_at"]}
    for phase in ("ORIGINAL", "LATEST"):
        key = f"exit_{phase.lower()}_assessment"
        row[key + "_reason"] = "El ledger de esta posición carece de un recibo para esta ronda de EXIT."
        evidence = observations.get(phase)
        if not evidence:
            continue
        temporal = [key for key in ("EOD_PAPER" if evidence.get("eod_due") is True else None,
                                   evidence.get("hold_cause")) if key in EXIT_REASONS]
        time_rules = " · ".join(temporal) if temporal else "Ninguna vencida" if evidence.get("eod_due") is False else None
        row[key] = {**evidence, "price_state": EXIT_PRICE_STATE.get(evidence.get("price_state")),
                    "time_rules": time_rules, "currency": row.get("currency")}
        if evidence.get("book_at"):
            received_at = clock(evidence["received_at"])
            row[key]["book_to_receipt_ms"] = (received_at - clock(evidence["book_at"])).total_seconds() * 1000
            row[key]["receipt_to_exit_ms"] = (clock(evidence["evaluated_at"]) - received_at).total_seconds() * 1000
    latest = observations.get("LATEST", {})
    row["exit_remaining_before"] = latest.get("remaining_before")
    row["exit_remaining_before_reason"] = (
        "La última evaluación EXIT acreditada carece de la cantidad remanente." if latest else
        "El registro de la operación carece de una última evaluación EXIT acreditada."
    )
    originated_by_supervisor = bool(observations.get("ORIGINAL") or row.get("trigger"))
    for key, fill in (("first", sellers[0] if sellers else None), ("final", final)):
        filled = clock(fill.get("filled_at")) if fill else None
        if filled and due and due <= filled <= now and (due < filled or originated_by_supervisor):
            row[f"exit_{key}_fill_latency_ms"] = (filled - due).total_seconds() * 1000
    original, sold = number(row.get("quantity")), [number(fill.get("quantity")) for fill in sellers]
    if final and side and original is not None and all(value is not None and value > 0 for value in sold):
        if original == sum(sold):
            row["remaining_quantity"] = "0"


def position_terms(row, fills, sample, receipts, trigger, assessments, store, now, *, detailed, deadline, closed, partial_source):
    from rc6_trader_dashboard.projection import json_object, freshness, UNKNOWN
    features = row["features"]
    side = entry_side(row, fills)
    policy = object_terms(features.get("exit_policy"))
    budget = number(policy.get("book_max_age_seconds", 120))
    budget = float(budget) if budget and budget > 0 else 120
    key = sample.get("financial_admission_snapshot_key") or features.get("financial_admission_snapshot_key")
    financial_terms(row,features,sample,receipts.get(key, {}), fills=fills)
    deadlines(row,features,now)
    row["side"] = side
    row["side_reason"] = "Falta un fill de apertura PAPER que coincida en origen, precio, cantidad y reloj."
    cause = row.get("close_reason")
    from rc6_paper_retrospective import FI_SETTLEMENT, fi_exit_cause
    if cause == FI_SETTLEMENT:
        intent = dict(paper_id=row["paper_id"], cause=row.get("exit_cause"), due_at=row.get("exit_due_at"))
        cause = fi_exit_cause(row, intent, assessments.get("ORIGINAL"), now)
        if not cause:
            row.update(exit_cause=None, exit_due_at=None)
        row["reason"] = EXIT_REASONS.get(cause) or "Falta conciliar la causa de la venta PAPER."
        if cause == "MAX_HOLD_PAPER" and object_terms(features.get("fixed_income_exit_plan")).get("intraday_review"):
            row["reason"] = "Al revisar el plazo, la continuidad quedó sin acreditar."
    else:
        cause = cause or row.get("exit_cause")
        row["reason"] = EXIT_REASONS.get(cause) or cause or row.get("exit_reason") or row.get("exit_state")
    row["as_of"] = row.get("closed_at") if closed else row.get("mark_as_of") or row.get("supervised_at") or row.get("opened_at")
    if closed:
        row["freshness"] = "Cierre histórico a la hora del asiento" if clock(row["as_of"]) else UNKNOWN
    elif row.get("mark_as_of"):
        mark_states = {freshness(row.get(field), now, budget) for field in ("mark_as_of", "mark_recorded_at")}
        row["freshness"] = UNKNOWN if UNKNOWN in mark_states else "STALE" if "STALE" in mark_states else "FRESH"
    sellers = [fill for fill in fills if fill["side"] == "SELL_SIMULATED" and fill["source"] == row.get("source")]
    final_at = clock(row.get("closed_at"))
    final = sellers[-1] if closed and sellers and final_at and clock(sellers[-1].get("filled_at")) == final_at else None
    partial_count = len(sellers) - int(final is not None)
    if partial_count:
        row["sale_summary"] = (f"{partial_count} ventas parciales acreditadas" if partial_count > 1
                               else "Una venta parcial acreditada")
    elif side and partial_source:
        row["sale_summary"] = "Sin ventas parciales"
    else:
        row["sale_summary"] = "El ledger no pudo conciliar las ventas de esta posición."
    row["exit_fills"] = [{"tipo": "Cierre final" if f is final else "Venta parcial" if not closed or final else "Venta sin cierre conciliado",
                          "asiento":f["id"],"hora":f["filled_at"],"cantidad":f["quantity"],"precio":f["price"],
                          "costo":f["costs"],"reloj del libro":f.get("book_at"),
                          "bid de ejecución":json_object(f.get("book_json")).get("bid")} for f in sellers]
    row["exit_fills_reason"] = "El ledger no acredita ventas simuladas para esta posición."
    if not closed:
        fees = [number(f.get("costs")) for f in sellers]
        if side and all(v is not None for v in fees):
            row["paid_exit_cost"] = str(sum(fees))
        row["paid_exit_cost_reason"] = ("No hubo ventas que generasen costos de salida." if not sellers and side else
                                       "No se pudo conciliar el costo de los fills de salida.")
    else:
        row["paid_exit_cost"] = row.get("exit_cost")
        if (final and sample.get("source") == row.get("source")
                and final_at == clock(sample.get("label_timestamp"))):
            realized = number(sample.get("net_return_pct"))
            row["realized_net_return"] = str(realized) if realized is not None else None
        row["realized_net_return_reason"] = "El cierre carece de una etiqueta de retorno neto al reloj del último fill."
    row["trigger"] = ({k:trigger[k] for k in ("cause","evaluated_at","book_at","received_at","threshold_price","bid","bid_size","market_source")
                       if trigger.get(k) is not None} if trigger and trigger.get("cause") == cause else None)
    if cause in {"STOP_PAPER", "TAKE_PROFIT_PAPER"}:
        row["trigger_reason"] = "La intención histórica conserva la causa; falta el libro del primer cruce."
    elif cause in {"EOD_PAPER", "MAX_HOLD_PAPER", "SCALPING_MAX_HOLD_PAPER"}:
        row["trigger_reason"] = "La regla de salida registrada no depende de un cruce de precio."
    else:
        row["trigger_reason"] = "El ledger no acredita un libro disparador para esta posición."
    exit_details(row, assessments, sellers, final, side, now)
    if not detailed:
        return
    end = final_at if closed else now
    if closed and (not end or final is None):
        row["trajectory_reason"] = "Falta conciliar el asiento final de la posición con su hora de cierre."
    else:
        row.update(book_window(store,row,side,end,budget,deadline))
    if closed:
        if row.get("asset_class") in {"ACCIONES","CEDEARS","ETFS"}:
            from rc6_shadow_runtime.spot_exit_replay import read_position
            row["shadow_exit_replay"] = read_position(store.path,row["paper_id"],source_connection=store.connection,now=now)
        _close_analysis(row, fills)
    row["mfe_reason"] = row["mae_reason"] = row.get("trajectory_reason")
    row["trajectory_coverage_reason"] = row.get("trajectory_reason")
    for key in ("bid_depth", "exit_quote_price", "exit_quote_at", "exit_quote_received_at"):
        row[key + "_reason"] = row.get("executable_mark_reason") or row.get("trajectory_reason")
    row["estimated_exit_cost_reason"] = "Sin libro fresco y contrato de costos validado para estimar la salida."
    book_price = number(row.get("exit_quote_price"))
    qty = number(row.get("remaining_quantity"))
    if not closed and book_price and qty and qty > 0:
        costs = object_terms(features.get("economics")).get("cost_contract")
        if isinstance(costs,dict):
            from rc6_performance.costs import VersionedPaperCostContract
            try:
                pact = VersionedPaperCostContract.from_diagnostic(costs)
                factor = number(features.get("contract_cash_multiplier"))
                if (row["entry_authority"] and factor and factor > 0 and pact.currency == row["currency"]
                        and (pact.market_data_identity == identity(row) if pact.market_data_identity
                             else pact.family == row["asset_class"]) and not pact.binding_error(now)):
                    row["estimated_exit_cost"] = str(pact.leg_cost(book_price*qty*factor, decision_at=now))
            except (KeyError, ValueError, TypeError, ArithmeticError):
                pass

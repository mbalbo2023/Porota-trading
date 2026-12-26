"""View adapters to existing facts and a coherent future SHADOW cut."""
import json
import os
import re
import stat
from pathlib import Path
import hashlib
from bs_instrument_contracts import FAMILIES
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_scheduler_snapshot import freshness_budget, instant, scheduled_export_published, systemd_clock

from .components import PAGE_REASONS, clock_text
from .paper_evidence import NO_SIGNAL_BUDGET
from .projection import Page, UNKNOWN, age, freshness, json_object, contract_labels, utc_clock, validated_metrics, decimal_amount


SELECTION_REASONS = {
    **NO_SIGNAL_BUDGET,
    "DISCOVERY_ONLY": "La variante continúa en observación inicial.",
    "WARMUP_INCOMPLETE": "Faltan muestras para completar la ventana.",
    "DEPTH_NO_VERIFICADO": "El libro no acredita profundidad utilizable.",
    "SPREAD_NO_VERIFICADO": "El libro no acredita la diferencia entre compra y venta.",
    "NO_RECENT_TRADES": "No se publicaron negocios recientes para este corte.",
    "CATALOG_NOT_READY": "La variante no acredita aptitud de catálogo.",
    "SOURCE_UNAVAILABLE": "La fuente de la variante no está disponible.",
    "FAMILY_IDENTITY_MISMATCH": "La familia del contrato difiere de la identidad evaluada.",
    "SPECIALIZED_LIFECYCLE": "Esta familia se observa con su motor especializado.",
    "ETF_OPERATOR_HOLD": "La política del operador mantiene la entrada en espera.",
    "INSUFFICIENT_ACTIVITY_EVIDENCE": "Faltan ruedas observadas para medir actividad.",
    "LOW_ACTIVITY": "La actividad observada queda por debajo del umbral.",
    "LIQUIDITY_UNITS_NO_VERIFICADO": "Falta acreditar la unidad del volumen o del monto negociado.",
    "LOW_LIQUIDITY": "La liquidez observada queda por debajo del mínimo.",
    "SPREAD_TOO_WIDE": "La diferencia de compra y venta supera el máximo.",
    "INSUFFICIENT_DEPTH": "La profundidad del libro no alcanza para el tamaño PAPER.",
    "STALE_QUOTES": "Venció la última cotización utilizable.",
    "INSUFFICIENT_USEFUL_OBSERVATIONS": "Faltan observaciones útiles para acreditar el mercado.",
    "STRATEGY_NOT_VALIDATED": "La estrategia especializada requiere validación.",
    "PPI_REQUEST_IDENTITY_AMBIGUOUS": "La clave de consulta identifica más de una variante.",
}


def family_catalog_counts(p, *, reference_only=False):
    """Return zero only for successfully read tables, preserving both inventory clocks."""
    from bs_instrument_contracts import FAMILIES, family_name
    from rc6_family_readiness import EXPLORATORY_FAMILIES, family_role
    from .catalog_controls import family_controls, reference_family

    counts = {f: {} for f in sorted(EXPLORATORY_FAMILIES if reference_only else FAMILIES)}
    for table, required, sql, fields in (
        ("financial_instrument_catalog", {"instrument_type", "last_seen_at"},
         """SELECT instrument_type family, COUNT(*) catalog_variants,
                   strftime('%Y-%m-%dT%H:%M:%fZ', MAX(CASE WHEN
                    (substr(last_seen_at,-1)='Z' OR substr(last_seen_at,-6,1) IN ('+','-'))
                    AND julianday(last_seen_at)<=julianday(?) THEN julianday(last_seen_at) END)) catalog_as_of
            FROM financial_instrument_catalog GROUP BY instrument_type""", ("catalog_variants",)),
        ("candidate_identity_v2", {"instrument_type", "can_simulate", "status", "checked_at"},
         """SELECT instrument_type family, COUNT(*) ledger_rows,
                   SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END) ready,
                   SUM(CASE WHEN upper(status)='PAUSED_EXPLICIT' THEN 1 ELSE 0 END) paused,
                   strftime('%Y-%m-%dT%H:%M:%fZ', MAX(CASE WHEN
                    (substr(checked_at,-1)='Z' OR substr(checked_at,-6,1) IN ('+','-'))
                    AND julianday(checked_at)<=julianday(?) THEN julianday(checked_at) END)) readiness_as_of
            FROM candidate_identity_v2 GROUP BY instrument_type""", ("ledger_rows", "ready", "paused")),
    ):
        if not required <= p.store.columns(table):
            continue
        before = len(p.store.errors)
        rows = p.store.query(sql, (utc_clock(p.now),))
        if len(p.store.errors) != before:
            continue
        for group in counts.values():
            group.update(dict.fromkeys(fields, 0))
        for row in rows:
            reference = reference_family(row["family"])
            if reference_only:
                family = reference
            elif reference:
                continue
            else:
                _, parent = family_role(row["family"])
                try:
                    family = parent or family_name(row["family"])
                except ValueError:
                    continue
            if family not in counts:
                continue
            group = counts[family]
            if table == "financial_instrument_catalog":
                labels = group.setdefault("inventory_labels", {})
                labels[row["family"]] = row["catalog_variants"]
            for key in fields:
                group[key] += row[key]
            for key in ("catalog_as_of", "readiness_as_of"):
                stamp = row.get(key)
                if stamp and (not group.get(key) or stamp > group[key]):
                    group[key] = stamp
    if any(counts.values()):
        if not reference_only:
            family_controls(p, counts)
        for group in counts.values():
            group.setdefault("identity_controls", "El registro de origen conserva la última evaluación de sus variantes.")
            labels = group.get("inventory_labels", {})
            if reference_only:
                group["reference_inventory_labels"] = sorted(labels)
            group["inventory_labels"] = (" · ".join(f"{name} {n}" for name, n in sorted(labels.items()))
                                         or "Sin filas de esta familia en el inventario de origen.")
            group.setdefault("catalog_check", "Registro original · " + clock_text(
                group.get("readiness_as_of"), missing="sin evaluación fechada"))
    return counts


FAMILY_MOTORS = {
    "CAUCIONES": "Colocación de caja en su ventana",
    "FCI": "Suscripción, NAV y rescate por clase",
    "FUTUROS": "Mercado A3 y margen por contrato",
}
PAPER_FAMILY_REASONS = {
    **NO_SIGNAL_BUDGET,
    "BASELINE_SCORE_THRESHOLD": "La señal quedó por debajo del umbral",
    "CEDEAR_UNDERLYING_US_PREOPEN": "El subyacente todavía está en preapertura",
    "FI_EVIDENCE_RELEASE_PIN_MISSING": "Falta el manifiesto aprobado de renta fija",
    "FI_IOL_PRICE_AND_DEPTH_POLICY_PIN_MISSING": "Falta la política aprobada de precio y profundidad IOL",
    "IOL_ETF_EXECUTION_TARIFF_UNVERIFIED": "Falta acreditar el arancel de ejecución del ETF",
    "OPTION_CURRENT_IDENTITY_UNVERIFIED": "Falta acreditar el contrato vigente de la opción",
    "SIGNAL_WARMUP": "La señal sigue reuniendo muestras",
    "IOL_REPO_NO_VERIFIED_TERMS": "La consulta no acreditó plazos de caución con vencimiento hábil para esta rueda.",
    "CAUCION_REPO_BOOK_COUNTERPARTY_FILL_UNVERIFIED": "Hay una referencia de tasa del colocador; falta verificar liquidez de la contraparte y el modelo de ejecución PAPER.",
    "IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS": "IOL confirmó los plazos, pero la consulta no devolvió una punta de libro utilizable.",
    "IOL_REPO_REFERENCE_SOURCE_UNVERIFIED": "La publicación disponible no acredita el estado de la sección de cauciones de IOL.",
    "IOL_REPO_REFERENCE_STALE_OR_FUTURE": "El reloj de la última consulta del libro está vencido o queda después del corte de evaluación.",
    "SWEEP_WINDOW_CLOSED": "Ya pasó el corte de colocaciones PAPER de esta rueda.",
    "SWEEP_WINDOW_NOT_OPEN": "La ventana de colocación está cerrada",
}


def paper_family_scan(p):
    """Use the latest finished IOL cycle for the running release, including partial cuts."""
    phase = byma_paper_spot_phase(p.now)
    cycle = {}
    scan = {}
    note = "El escáner publica el próximo corte durante la rueda."
    columns = {"id", "started_at", "finished_at", "detail"}
    if phase == "OPEN" and columns <= p.store.columns("universe_cycle_metrics"):
        cycle = next(iter(p.store.query("""SELECT started_at, finished_at,
            CASE WHEN length(CAST(detail AS BLOB)) <= 262144 THEN detail END AS detail
            FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1""")), {})
        detail = cycle.get("detail") if isinstance(cycle.get("detail"), str) else ""
        try:
            payload = json.loads(detail[detail.index("{"):])
            scan = payload.get("paper_family_scan", {}) if isinstance(payload, dict) else {}
        except ValueError:
            scan = {}
        sha, tree = (os.getenv(name, "") for name in ("POROTA_BUILD_SHA", "POROTA_CANDIDATE_TREE_SHA"))
        started, finished = (instant(cycle.get(key)) for key in ("started_at", "finished_at"))
        if (not isinstance(scan, dict) or not all(re.fullmatch(r"[0-9a-f]{40}", x) for x in (sha, tree))
                or (scan.get("source_sha"), scan.get("source_tree")) != (sha, tree)
                or freshness(cycle.get("finished_at"), p.now) != "FRESH"
                or not (started and finished and started <= finished and byma_paper_spot_phase(finished) == "OPEN")):
            scan = {}
        if scan:
            note = ("Último ciclo completo del escáner IOL. Los pares acreditan negocio y libro de la misma variante."
                    if scan.get("complete") is True else "Corte parcial del escáner IOL. Los conteos corresponden al tramo observado.")
        else:
            note = "El release no publicó un corte vigente del escáner IOL."
    return scan, cycle, note


def paper_family_activity(p):
    inventory = family_catalog_counts(p)
    phase = byma_paper_spot_phase(p.now)
    scan, cycle, note = paper_family_scan(p)
    decisions = (_paper_family_decision_reasons(p, instant(cycle["started_at"]), instant(cycle["finished_at"]))
                 if scan else {})
    sweep = p.store.one("paper_caucion_cash_sweep_state")
    caucion_reason = (PAPER_FAMILY_REASONS.get(sweep.get("code"), sweep.get("code"))
                      if type(sweep.get("real_orders_sent")) is int and sweep["real_orders_sent"] == 0
                      and freshness(sweep.get("heartbeat_at"), p.now, 30) == "FRESH"
                      else None)
    rows = []
    for family, group in inventory.items():
        row = {**group, "family": family, "as_of": cycle.get("finished_at") if scan else None}
        measurement_reason = ("La medición pertenece al circuito especializado." if family in FAMILY_MOTORS
                              else "Falta un corte del escáner IOL con una medición vigente para este campo.")
        for key in ("eligible", "selected", "fresh_pairs"):
            counts = scan.get(key)
            value = counts.get(family, 0) if isinstance(counts, dict) and family not in FAMILY_MOTORS else None
            row[key] = value if type(value) is int and value >= 0 else None
            row[f"{key}_reason"] = measurement_reason
        row["as_of_reason"] = measurement_reason
        if family in FAMILY_MOTORS:
            row.update(state="Circuito especializado", reason=(caucion_reason if family == "CAUCIONES" else None)
                       or FAMILY_MOTORS[family])
        elif not scan:
            row.update(state={"OPEN": "Sin corte vigente", "PREOPEN": "Preapertura"}.get(phase, "Fuera de rueda"),
                       reason=note)
        else:
            count = row["eligible"]
            row.update(state=("En el universo IOL" if count else "Sin variantes en el escáner" if count == 0
                              else "Catálogo sin verificar"), reason=decisions.get(family) or scan.get("hold_reason")
                       or "Sin decisión publicada para la familia en este corte")
        rows.append(row)
    return Page("Escáner PAPER IOL y catálogo", rows, len(rows), "AVAILABLE", reason=note)


def _paper_family_decision_reasons(p, started, finished):
    required = {"id", "source", "decision_key", "action", "decided_at", "features_json", "reason"}
    if not required <= p.store.columns("paper_decisions"):
        return {}
    rows = p.store.query("""SELECT decision_key, action, decided_at,
        substr(reason,1,96) AS reason,
        CASE WHEN length(CAST(features_json AS BLOB)) <= 65536 THEN features_json END AS features_json
        FROM (SELECT id, decision_key, action, decided_at, reason, features_json, source
              FROM paper_decisions ORDER BY id DESC LIMIT 256)
        WHERE source='PRODUCTION_PAPER' ORDER BY id DESC""")
    observed = {}
    for row in rows:
        at = instant(row.get("decided_at"))
        if at is None or not started <= at <= finished:
            continue
        parts = str(row.get("decision_key") or "").split(":")
        if len(parts) < 7 or parts[0] == "SCALPING" or parts[2] not in FAMILIES or parts[2] in observed:
            continue
        features = json_object(row.get("features_json"))
        trace = json_object(features.get("entry_gate_trace"))
        code = trace.get("first_veto") or features.get("reason_code") or row.get("reason")
        if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code):
            observed[parts[2]] = PAPER_FAMILY_REASONS.get(code, code)
        elif row.get("action") == "BUY":
            observed[parts[2]] = "Señal candidata de compra"
        elif row.get("action") == "HOLD":
            observed[parts[2]] = "HOLD sin motivo codificado en este corte"
    return observed


def capacity_baseline(policy, engine):
    """Keep the recorded policy mode separate from the per-engine instrument limit."""
    policy = policy if isinstance(policy, dict) else {}
    limits = policy.get("baseline_limits")
    limit = limits.get(engine) if isinstance(limits, dict) else None
    limit = limit if type(limit) is int and limit >= 0 else None
    legacy = policy.get("baseline")
    legacy = legacy if isinstance(legacy, str) and legacy.strip() else None
    mode = legacy or policy.get("mode")
    mode = mode if isinstance(mode, str) and mode.strip() else None
    return {"baseline_mode": mode, "baseline_limit": limit,
            # Preserve the original projection for callers reading either generation.
            "baseline": limit if limit is not None else legacy}


def current_open_capacity(p, plan, capacity):
    """Display only an unexpired PAPER observation capacity from the live OPEN cut."""
    return not open_capacity_gap(p, plan, capacity)


def capacity_observation(capacity, report_at, now):
    """Project scanner receipts independently of their OPEN recommendation."""
    from rc6_dynamic_universe.iol_capacity import CADENCE_SECONDS

    raw = capacity.get("observation")
    if not isinstance(raw, dict) or not raw:
        return {"reason": "El recibo IOL del plan no contiene una medición de ciclos del scanner."}
    end, cut = instant(raw.get("observed_at")), instant(report_at)
    if end is None or cut is None or not end <= cut <= now:
        return {"reason": "La medición del scanner carece de una hora válida para este corte."}
    observed = {"observed_at": raw["observed_at"], "age_seconds": age(raw["observed_at"], now),
                "freshness": "FRESH" if (now - end).total_seconds() <= CADENCE_SECONDS else "STALE"}
    for key in ("completed_cycles", "latest_pair_count", "funded_batch_limit", "sustained_pair_count", "fresh_measured_identities",
                "serviced_cycles", "deferred_before_rest", "exit_scope_changes", "protected_uncached_exit_calls",
                "scanner_batch_limit", "planned_exit_calls", "cohort_turns", "cohort_reserved",
                "planned_collector_calls", "calls_per_minute", "capacity_per_minute", "rate_changes_total"):
        value = raw.get(key)
        if type(value) is int and value >= 0:
            observed[key] = value
    counts = raw.get("distinct_pairs_per_cycle")
    if isinstance(counts, list) and len(counts) == 3 and all(type(n) is int and n >= 0 for n in counts):
        observed["distinct_pairs_per_cycle"] = " / ".join(map(str, counts))
    if raw.get("rate_mode") in ("AUTO", "FIXED"):
        observed["rate_mode"] = "Adaptativo" if raw["rate_mode"] == "AUTO" else "Fijo configurado"
        reasons = {"INITIAL_PROFILE": "Ritmo inicial del ensayo de la cuenta",
                   "FIXED_CONFIGURATION": "Configuración explícita del operador",
                   "MEASURED_SERVICE_LATENCY": "Tiempo medido de respuesta",
                   "PENDING_WS_CONFIRMATIONS": "Negocios WebSocket pendientes de confirmación",
                   "PACED_DEMAND_AND_SUCCESSFUL_SERVICE": "Lecturas en espera y respuestas válidas",
                   "TRANSPORT_OR_SERVER_ERROR": "Error de transporte o del servidor", "HTTP_429": "Espera indicada por IOL"}
        observed["rate_reason"] = reasons.get(raw.get("rate_reason"))
    events = raw.get("sampled_ws_events")
    if isinstance(events, dict):
        observed["events"] = {key: events[key] for key in ("new_events", "confirmed", "expired_without_pair",
            "mature_expired_without_pair", "pending", "overflow_samples", "untracked_on_reset")
            if type(events.get(key)) is int and events[key] >= 0}
        observed["events"]["status"] = events.get("status")
        started = instant(events.get("scope_started_at"))
        totals = events.get("scope_totals")
        if (observed["freshness"] == "FRESH" and started is not None and started <= end
                and events.get("status") in ("OBSERVED", "PARTIAL") and isinstance(totals, dict)):
            counters = {key: totals[key] for key in ("new_events", "new_when_no_slot", "confirmed",
                        "expired_without_pair", "mature_expired_without_pair", "overflow_samples")
                        if type(totals.get(key)) is int and totals[key] >= 0}
            if counters:
                observed["events"].update(scope_started_at=events["scope_started_at"], scope_totals=counters)
    return observed


def open_capacity_gap(p, plan, capacity):
    phase = byma_paper_spot_phase(p.now)
    if phase != "OPEN":
        return f"La fase spot PAPER es {phase}. La capacidad ejecutable se mide durante OPEN."
    if getattr(p, "market_provider", None) == "IOL_REST" and capacity.get("source") != "IOL_REST":
        return "La capacidad del plan carece de una medición de la fuente IOL activa."
    if plan.get("phase") != "OPEN":
        return "El plan PAPER pertenece a otro tramo de la rueda."
    if capacity.get("status") != "PAPER_OPERATIONAL_CAPACITY":
        causes = capacity.get("reason_codes") or []
        if capacity.get("source") == "IOL_REST" and isinstance(causes, list):
            for code in causes:
                if isinstance(code, str) and code in CAPACITY_BLOCKER_TEXT:
                    return CAPACITY_BLOCKER_TEXT[code]
        return "Falta una capacidad PAPER de observación vigente para este plan."
    if (capacity.get("mode") != "PRODUCTION_PAPER" or type(capacity.get("real_orders_sent")) is not int
            or capacity["real_orders_sent"] != 0
            or capacity.get("real_routes") != "NOT_CALLED"
            or capacity.get("production_limit_modified") is not False):
        return "La medición no acredita PAPER, cero órdenes reales y límite productivo intacto."
    limit = capacity.get("safe_limit")
    if type(limit) is not int or limit <= 0:
        return "La recomendación OPEN no acredita un límite positivo."
    if any(not isinstance(capacity.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", capacity[key])
           for key in ("evidence_digest", "configuration_fingerprint")):
        return "La recomendación OPEN no aporta hash de evidencia o de configuración válido."
    evidence_clock = capacity.get("generated_at") if capacity.get("source") == "IOL_REST" else capacity.get("validated_as_of")
    measured_at = instant(evidence_clock)
    planned_at = instant(plan.get("as_of"))
    if measured_at is None or measured_at > p.now or (planned_at is not None and measured_at > planned_at):
        return "La medición OPEN carece de un reloj de validación utilizable."
    if (p.now - measured_at).total_seconds() > 120:
        return "La medición OPEN venció (120 s)."
    expires = instant(capacity.get("expires_at"))
    if expires is None:
        return "La recomendación OPEN carece de un reloj de expiración válido."
    return "Venció el plazo de la recomendación OPEN." if p.now >= expires else ""


CAPACITY_BLOCKER_TEXT = {
    "IOL_CAPACITY_RATE_CONTROL_UNVERIFIED": "El ajuste de ritmo REST no quedó acreditado.",
    "IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS": "Faltan pares con negocio nuevo y libro fresco para acreditar la capacidad de los tres ciclos.",
    "IOL_CAPACITY_CYCLE_UNVERIFIED": "Un ciclo de la ventana no acreditó sus lecturas.",
    "IOL_CAPACITY_NO_SCANNER_SLOT": "El cálculo del escáner dejó cero turnos después de aplicar el presupuesto y las reservas.",
    "IOL_CAPACITY_BUDGET_UNVERIFIED": "Falta conciliar el presupuesto REST del escáner con las reservas y las lecturas del ciclo.",
    "IOL_CAPACITY_RATE_LIMITED": "IOL registró una espera HTTP 429 dentro de la ventana.",
    "IOL_CAPACITY_WARMING": "La recomendación requiere tres ciclos completos de medición del escáner IOL. "
                            "Un lote parcial sólo aporta los pares que se pudieron conciliar.",
    "IOL_CAPACITY_CADENCE_UNVERIFIED": "El intervalo entre ciclos quedó fuera de la cadencia exigida.",
    "IOL_CAPACITY_OWNER_OR_BUDGET_CHANGED": "Cambió la generación del Gateway o el presupuesto acreditado.",
    "IOL_CAPACITY_STALE_OR_FUTURE": "El reloj de la medición quedó fuera de la ventana.",
    "IOL_PAPER_NO_VERIFIED_DYNAMIC_SLOT": "El escáner conservó el lote financiado. Faltaron prioridades PAPER aplicables.",
    "IOL_SCALPING_PAPER_NO_HOT_KEYS": "El cupo medido se aplicó a las ventanas locales disponibles.",
    "IOL_SCALPING_PAPER_PRIORITY": "El cupo medido se aplicó al lote con prioridad HOT.",
}


def iol_capacity_gaps(p, report):
    plans = json_object(report.get("engines"))
    engines = (json_object(plans.get(name)) for name in ("EQUITY_SPOT", "SCALPING"))
    return tuple(open_capacity_gap(p, plan, json_object(plan.get("capacity"))) for plan in engines)


def _published_empty_signal_lab(entry):
    if not isinstance(entry, dict):
        return False
    count = entry.get("cohort_total", 0)
    return "cohorts" not in entry and entry.get("rows") == [] and type(count) is int and count == 0


def _lab_cut(p):
    now = getattr(p, "now", None)
    phase = byma_paper_spot_phase(now) if now is not None else None
    if phase == "OPEN":
        sample = getattr(p, "live_learning", {})
        if sample.get("state") == "LIVE_LEARNING":
            return sample, phase, True, False
    cut = p.shadow
    explicit_empty = _published_empty_signal_lab((cut.get("report") or {}).get("entry_signal_lab"))
    previous_empty_format = explicit_empty and p.shadow_fresh
    live = (phase not in {None, "CLOSED"} and p.shadow_fresh and cut.get("report", {}).get("phase") == phase
            and isinstance(cut["report"].get("entry_signal_lab"), dict))
    if now is not None and not live and not previous_empty_format:
        cut = p.shadow_history
    return cut, phase, live, previous_empty_format


def _signal_cohort_measurements(row):
    """Publish observed gross/modelled net fractions with their actual denominators.

    These are not realized PAPER returns or an independent OOS sample. In an
    old or malformed receipt a missing denominator never becomes zero, and a
    fractional rate is converted to percentage points exactly once.
    """
    def count(key, limit=None):
        value = row.get(key)
        return value if type(value) is int and value >= 0 and (limit is None or value <= limit) else None

    observations = count("observations")
    def bounded_count(key):
        return count(key, observations) if observations is not None else None

    candidates = bounded_count("candidate_labels")
    net = bounded_count("net_economic_observations")
    net_candidates = (count("net_candidate_labels", min(candidates, net))
                      if candidates is not None and net is not None else None)
    distinct = bounded_count("distinct_native_market_inputs")
    censored = bounded_count("path_censored_observations")
    result = {"sample_size": observations, "observations": observations, "candidate_labels": candidates,
              "net_economic_observations": net, "net_candidate_labels": net_candidates,
              "distinct_native_market_inputs": distinct, "path_censored_observations": censored}
    # Do not silently present mixed cost models as one versioned contract.
    # Labels are fixed and counts must reconcile to the published net sample.
    bases = {"FROZEN_VERSIONED_PAPER_COST_CONTRACT": "Contrato PAPER congelado",
        "LEGACY_GENERIC_FAMILY_SENSITIVITY": "Sensibilidad genérica",
        "NATIVE_FROZEN_MULTIPLIER_FEE_SENSITIVITY": "Multiplicador/tarifa nativa congelada",
        "LEGACY_BASIS_NO_VERIFICADO": "Base de costos histórica sin método acreditado"}
    def cost_basis(key, denominator):
        value = row.get(key)
        if (denominator is None or not isinstance(value, dict) or not set(value) <= set(bases)
                or any(type(n) is not int or n <= 0 for n in value.values())
                or sum(value.values()) != denominator):
            return None
        return value
    net_bases = cost_basis("net_cost_basis_counts", net)
    candidate_bases = cost_basis("net_candidate_cost_basis_counts", net_candidates)
    if (net_bases is None or candidate_bases is None
            or any(n > net_bases.get(k, 0) for k, n in candidate_bases.items())):
        result["net_cost_basis"] = "NO_VERIFICADO"
    elif not net_bases:
        result["net_cost_basis"] = "Sin neto medido"
    else:
        result["net_cost_basis"] = "; ".join(f"{bases[k]}: {n} (candidatas: {candidate_bases.get(k, 0)})"
            for k, n in sorted(net_bases.items()))
    identity = row.get("identity")
    if (isinstance(identity, (list, tuple)) and len(identity) == 5
            and all(isinstance(part, str) and part.strip() and part not in ("UNKNOWN", "NO_VERIFICADO") for part in identity)
            and identity[1] == row.get("family") and identity[3] == row.get("currency")):
        result["cohort_identity"] = " · ".join(identity)

    for rate, denominator in (("hit_rate_gross", observations),
                              ("candidate_hit_rate_gross", candidates),
                              ("hit_rate_modeled_net", net),
                              ("candidate_hit_rate_modeled_net", net_candidates)):
        key = rate + "_pct"
        value = decimal_amount(row.get(rate))
        result[key] = str(value * 100) if denominator and value is not None and 0 <= value <= 1 else None
        if result[key] is None:
            result[key + "_reason"] = ("Sin observaciones medidas en este denominador." if denominator == 0 else
                                        "Falta una tasa fraccional válida o su denominador en la publicación SHADOW.")
    return result


def _signal_lab_rows(p):
    """Read a measured SHADOW sample without treating an archive as live selection."""
    now = getattr(p, "now", None)
    cut, phase, live, previous_empty_format = _lab_cut(p)
    source = "CURRENT.json · laboratorio de entrada SHADOW"
    report = cut.get("report") or {}
    if live and cut.get("state") == "LIVE_LEARNING":
        expected = "LIVE_LEARNING"
        accepted = True
        source = "live-learning.json.gz · laboratorio SHADOW de la rueda"
    elif now is None:
        # Other readers can supply an already observed cut without projection clocks.
        expected = "OBSERVE_ONLY"
        accepted = p.shadow_fresh and utc_clock(report.get("as_of")) is not None
        source += " · muestra observada"
    else:
        expected = "COMMITTED_COHERENT_SHADOW" if live or previous_empty_format else "HISTORICAL_COHERENT_SHADOW"
        accepted = cut.get("state") == expected and age(report.get("as_of"), now) is not None
        source += (" · Mercado cerrado · corte histórico" if phase == "CLOSED" else
                   " · corte vigente" if live else " · muestra observada" if previous_empty_format else
                   " · corte histórico")
    if not accepted:
        reason = ("La lectura rechazó la generación SHADOW."
                  if cut.get("reason") == "COMMITTED_GENERATION_REJECTED"
                  else "Falta una generación SHADOW íntegra con reloj verificable.")
        return Page(source, offset=p.offset, reason="Sin publicación verificable. " + reason)
    entry = report.get("entry_signal_lab")
    if _published_empty_signal_lab(entry):
        return Page(source, total=0, state="AVAILABLE", offset=p.offset, as_of=report["as_of"],
                    empty_message="El corte verificable no contiene cohortes en este alcance.")
    if not isinstance(entry, dict):
        return Page(source, offset=p.offset, as_of=report["as_of"],
                    reason="Sin publicación verificable del laboratorio en este corte SHADOW.")
    stamp = utc_clock(entry.get("as_of"))
    if not stamp or stamp > utc_clock(report["as_of"]):
        return Page(source, offset=p.offset, as_of=report["as_of"],
                    reason="El laboratorio requiere un reloj propio válido anterior o igual al de la generación.")
    cohorts = entry.get("cohorts")
    count = entry.get("cohort_total")
    if not isinstance(cohorts, list) or any(not isinstance(row, dict) or not row for row in cohorts):
        return Page(source, offset=p.offset, as_of=entry["as_of"],
                    reason="El laboratorio no publicó una lista válida de cohortes para este corte.")
    if type(count) is int and count < len(cohorts):
        return Page(source, offset=p.offset, as_of=entry["as_of"],
                    reason="El total declarado de cohortes es menor que la cantidad de filas publicadas.")
    if not cohorts:
        if type(count) is not int or count != 0:
            reason = (f"El corte declara {count} cohortes y faltan sus filas." if type(count) is int else
                      "Falta un total entero de cohortes que acredite la publicación vacía.")
            return Page(source, offset=p.offset, as_of=entry["as_of"],
                        reason=reason)
        message = ["El corte publicó cero cohortes con medición."]
        observed = entry.get("native_decisions_observed")
        registered = entry.get("registered")
        if type(observed) is int and observed >= 0:
            message.append(f"Se observaron {observed} decisiones nativas.")
        if type(registered) is int and registered >= 0:
            message.append(f"El laboratorio registró {registered} decisiones para evaluación prospectiva.")
        message.append("Cada cohorte requiere una variante evaluada y una etiqueta de resultado con un libro posterior válido.")
        return Page(source, total=0, state="AVAILABLE", offset=p.offset, as_of=entry["as_of"],
                    empty_message=" ".join(message))
    rows = []
    filters = getattr(p, "filters", {})
    for row in cohorts:
        measures = {
            "family": row.get("family"), "currency": row.get("currency"),
            "strategy": row.get("strategy_id"), "cohort": row.get("variant"), "regime": row.get("regime"),
            "horizon_seconds": row.get("horizon_seconds"), "entry_hour_art": row.get("entry_hour_art"),
            "registry_version": row.get("registry_sha256"), "native_strategy_version": row.get("native_strategy_version"),
            "state": UNKNOWN, "as_of": entry["as_of"], "score": None,
            "cohort_total": count, **_signal_cohort_measurements(row),
            "cohorts_truncated": entry.get("cohorts_truncated"),
            "entry_authority": False, "promotion": "Deshabilitada",
            "generation_id": cut.get("pointer", {}).get("generation_id"), "cut_state": expected, "source": source,
            "reason": "Cohorte SHADOW observada. Falta una muestra independiente para acreditar OOS.",
            "state_reason": "Falta validación fuera de muestra.",
            "depth_reason": "La cohorte no publica una medición acreditada de profundidad por instrumento.",
        }
        if all(not filters.get(key) or str(measures[key]).upper() == filters[key].upper()
               for key in ("family", "currency", "strategy")):
            rows.append(measures)
    denominator = str(count) if type(count) is int and count >= len(cohorts) else "sin total acreditado"
    reason = (f"Cohortes del corte: {len(cohorts)}/{denominator}. "
              "Los filtros de esta tabla son familia, moneda y estrategia.")
    if not rows:
        reason = "" if not cohorts or any(filters.get(k) for k in ("family", "currency", "strategy")) else reason
    return Page(source, rows[p.offset:p.offset + 10], len(rows), "AVAILABLE", p.offset, entry["as_of"],
                reason, empty_message="El corte verificable no contiene cohortes en este alcance.")


def family_routing_page(p, payload, report_at):
    """Distinguish the durable compact V2 receipt from live strategy metrics."""
    source = "CURRENT.json · committed SHADOW generation · family_routing"
    header = payload if isinstance(payload, dict) else {}
    version = header.get("schema")
    rejected = Page(source, offset=p.offset, as_of=report_at,
                    reason="El esquema o las filas de enrutamiento SHADOW no son verificables.")
    if version not in (None, "RC6_SHADOW_FAMILY_RUNTIME_V2"):
        return rejected
    if version:
        payload = header.get("families")
    elif header:
        payload = next((header[k] for k in ("rows", "families", "evaluations", "registry")
                        if isinstance(header.get(k), list)), None)
    if not isinstance(payload, list):
        return rejected
    for row in payload:
        if (not isinstance(row, dict) or not isinstance(row.get("family"), str) or not row["family"].strip()
                or not isinstance(row.get("status"), str) or not row["status"].strip()
                or row.get("entry_authority", False) is not False):
            return rejected
        if version and (type(row.get("catalog_count")) is not int or row["catalog_count"] < 0
                        or row.get("entry_authority") is not False):
            return rejected
    partial = (not version or header.get("instruments_scope") == "FULL_COMPUTED_AUDIT"
               or any(not row.get("strategy") for row in payload))
    stamp = header.get("as_of") or report_at
    rows = []
    for item in payload:
        rows.append({**item, "source": source, "schema": version,
                     "as_of": item.get("as_of") or stamp, "mode": "SHADOW", "entry_authority": False,
                     "source_authority": item.get("source_authority") or header.get("source_authority")})
    reason = ("Recibo parcial por familia. Sólo se muestran campos publicados. La ausencia de estrategia, "
              "aptitud o resultados económicos no equivale a cero." if partial else
              "Enrutamiento por familia sin autoridad de entrada PAPER.")
    return Page(source, rows[p.offset:p.offset+10], len(rows), "PARTIAL" if partial else "AVAILABLE",
                p.offset, stamp, reason)


def selection_count(plan):
    """An actual list of complete, distinct selected identities is not a recommendation."""
    selected = plan.get("selected")
    if not isinstance(selected, list) or any(
            not isinstance(key, (tuple, list)) or len(key) != 5
            or any(not isinstance(part, str) or not part.strip() for part in key)
            for key in selected):
        return None
    if len(set(map(tuple, selected))) != len(selected):
        return None
    return len(selected)


OPERATIONAL_KINDS = {"opportunities", "discovery", "tradeability", "exclusions", "events", "capacity"}


def shadow_rows(p, kind):
    """Analytical views use SHADOW only. Compatibility callers of old operational
    kinds receive PAPER evidence, never a SHADOW plan or archive.
    """
    if kind in OPERATIONAL_KINDS:
        return selection_rows(p, kind)
    if kind in {"signals", "experiments"}:
        return _signal_lab_rows(p)
    cut = p.shadow
    if not p.shadow_fresh:
        # An independently verified parked worker is not an unknown worker;
        # its historical data remains non-current, without a fabricated total.
        state = "PARKED_NOT_DUE" if cut.get("state") == "SHADOW_PARKED_NOT_DUE" else UNKNOWN
        return Page("CURRENT.json · laboratorio SHADOW", state=state, offset=p.offset,
                    reason=cut.get("reason") or "SHADOW_CUT_NOT_FRESH")
    report = cut.get("report", {})
    name = {"families": "family_routing", "strategies": "family_routing",
            "exits": "economic_exit_lab", "event-risk": "event_risk"}.get(kind)
    payload = report.get(name)
    if name == "family_routing":
        return family_routing_page(p, payload, report.get("as_of"))
    if isinstance(payload, dict):
        groups = [payload[k] for k in ("rows", "families", "evaluations", "registry")
                  if isinstance(payload.get(k), list)]
        payload = next((group for group in groups if group), groups[0] if groups else None)
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        return Page("CURRENT.json · laboratorio SHADOW", offset=p.offset,
                    as_of=report.get("as_of"), reason="DATASET_NOT_PUBLISHED")
    # Validate the complete payload above, but only decorate the visible page.
    # The original order and total are unchanged; do not duplicate all rows for
    # each read-only dashboard request.
    rows = [{**row, "entry_authority": False, "as_of": row.get("as_of") or report.get("as_of"),
             "source": f"laboratorio SHADOW · {name}", "mode": "SHADOW"}
            for row in payload[p.offset:p.offset+10]]
    return Page("CURRENT.json · laboratorio SHADOW", rows, len(payload),
                "AVAILABLE", p.offset, report.get("as_of"), "SHADOW; entry_authority=false")


def selection_rows(p, kind):
    """Read current PAPER observation priority. Missing/stale/closed => unknown.
    No coherent SHADOW generation, historical plan or lab can fill a gap.
    """
    if kind not in OPERATIONAL_KINDS:
        raise ValueError("PAPER_OPERATIONAL_KIND")
    cut = p.paper_selection
    source_scope = "operational-selection.json.gz · selección operativa PAPER"
    if cut.get("state") != "PAPER_OPERATIONAL_SELECTION":
        return Page(source_scope, state=UNKNOWN, offset=p.offset,
                    reason=cut.get("reason") or "PAPER_SELECTION_NOT_PUBLISHED")
    report = cut.get("report")
    if not isinstance(report, dict) or not report:
        return Page(source_scope, state=UNKNOWN, offset=p.offset, reason="PAPER_SELECTION_PLAN_UNAVAILABLE")
    rows = []
    candidates = []
    measures = report.get("selection_measurements") or {}
    measured_plans = measures.get("plans") or {}
    if kind in {"opportunities", "discovery", "tradeability", "exclusions", "events", "capacity"}:
        engines = report.get("engines", {})
        if not isinstance(engines, dict):
            return Page(source_scope, reason="PAPER_SELECTION_PLAN_UNAVAILABLE")
        for engine, plan in engines.items():
            if not isinstance(plan, dict):
                continue
            metrics = measured_plans.get(engine, {})
            if kind == "capacity":
                discovery = json_object(plan.get("discovery", {}))
                capacity = json_object(plan.get("capacity", {}))
                gap = open_capacity_gap(p, plan, capacity)
                open_verified = not gap
                # The detail must not expose a historical limit as if it were
                # usable now merely because the committed report retains it.
                capacity_detail = (capacity if open_verified else {
                    key: capacity.get(key) for key in ("status", "reason_codes", "evidence_digest",
                                                   "validated_as_of", "generated_at", "expires_at") if key in capacity})
                evidence = {}
                if capacity.get("source") == "IOL_REST":
                    evidence["scanner"] = capacity_observation(capacity, report.get("as_of"), p.now)
                    if engine == "EQUITY_SPOT" and evidence["scanner"].get("freshness") == "FRESH":
                        native = json_object(json_object(capacity.get("observation")).get("equity_dispatch"))
                        if native.get("status") in ("APPLIED", "BASELINE"):
                            dispatch = {key: native[key] for key in
                                        ("funded_dispatch_limit", "reserved_slots", "measured_limit",
                                         "applied_limit", "promoted_slots", "funded_hot_turns",
                                         "pinned_slots", "pinned_equity_slots", "priority_room", "eligible_candidates",
                                         "promoted_started", "promoted_fresh")
                                        if type(native.get(key)) is int and native[key] >= 0}
                            # These counters belong to the same finished batch. The
                            # new PAPER observation measurement can already have changed.
                            for name, total, used in (("unassigned_slots", "priority_room", "promoted_slots"),
                                                       ("promoted_not_started", "promoted_slots", "promoted_started")):
                                if total in dispatch and used in dispatch and dispatch[used] <= dispatch[total]:
                                    dispatch[name] = dispatch[total] - dispatch[used]
                                else:
                                    dispatch[name + "_reason"] = "El lote carece de contadores conciliados."
                            if "measured_limit" not in dispatch:
                                dispatch["measured_limit_reason"] = "El lote no acredita su cupo PAPER original."
                            dispatch["status"] = native["status"]
                            for key in ("promoted_by_reason", "excluded_by_reason"):
                                counts = native.get(key)
                                if isinstance(counts, dict) and all(
                                        isinstance(k, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,95}", k)
                                        and type(n) is int and n >= 0 for k, n in counts.items()):
                                    dispatch[key] = counts
                            reasons = native.get("reason_codes")
                            if (isinstance(reasons, list) and reasons and isinstance(reasons[0], str)
                                    and re.fullmatch("[A-Z][A-Z0-9_]{1,95}", reasons[0])):
                                code = reasons[0]
                                dispatch["reason"] = CAPACITY_BLOCKER_TEXT.get(code, PAGE_REASONS.get(code, code))
                            evidence["equity_dispatch"] = dispatch
                    if engine == "EQUITY_SPOT" and "equity_dispatch" not in evidence:
                        evidence["equity_dispatch"] = {
                            "status": UNKNOWN, "status_reason": "Falta un registro vigente de la asignación de Equity."}
                if getattr(p, "market_provider", None) != "IOL_REST":
                    evidence.update(capacity_baseline(report.get("capacity_policy"), engine))
                if engine == "SCALPING":
                    worker = getattr(p, "scalping_worker", {})
                    evidence["paper_worker"] = {"state": worker.get("state", UNKNOWN),
                        "state_reason": "El worker PAPER de scalping no publicó un latido válido."}
                    if age(worker.get("as_of"), p.now) is not None:
                        evidence["paper_worker"].update({key: worker[key] for key in
                            ("as_of", "selected", "successful", "evaluated_count", "code") if worker.get(key) is not None})
                        detail = json_object(worker.get("detail"))
                        if worker.get("freshness") == "FRESH":
                            evidence["paper_worker"].update({key: detail[key] for key in
                                ("batch_limit", "base_batch_limit", "paper_prioritized_count")
                                if type(detail.get(key)) is int and detail[key] >= 0})
                            code = detail.get("capacity_reason")
                            if isinstance(code, str) and re.fullmatch("[A-Z][A-Z0-9_]{1,95}", code):
                                evidence["paper_worker"]["capacity_reason"] = CAPACITY_BLOCKER_TEXT.get(code, PAGE_REASONS.get(code, code))
                timing = getattr(p, "paper_selector_timing", {"state": "NO_VERIFICADO"})
                # Total selector tick timing, not per-engine REST or coverage latency.
                # The current capacity rows never display historical timing.
                evidence["selector_timing"] = (timing if timing.get("current_open_cut") is True
                    else {"state": "NO_VERIFICADO", "reason": timing.get("reason") or "PAPER_TIMING_CURRENT_CUT_UNVERIFIED"})
                rows.append({**discovery, "engine": engine, "source": source_scope + " · engines.capacity",
                             "state": "PAPER_OPERATIONAL_CAPACITY" if open_verified else UNKNOWN, "as_of": report.get("as_of"),
                             "entry_authority": False, "mode": "PRODUCTION_PAPER",
                             "state_reason": gap,
                             "selection_count": selection_count(plan),
                             "selection_count_reason": "El plan no acredita una lista de identidades seleccionadas sin duplicados.",
                             "safe_capacity": capacity.get("safe_limit") if open_verified else None,
                             "safe_capacity_reason": "" if open_verified else "Sin cupo OPEN acreditado en este corte.",
                             **evidence,
                             "capacity_clock": capacity.get("generated_at") if capacity.get("source") == "IOL_REST" else capacity.get("validated_as_of"),
                             "capacity_pairs": len(capacity["measured_identities"]) if open_verified
                                 and isinstance(capacity.get("measured_identities"), list) else None,
                             "capacity_cycles": evidence.get("scanner", {}).get(
                                 "serviced_cycles", capacity.get("completed_cycles")) if open_verified else None,
                             "scanner_capacity_rejects": (metrics["reason_counts"].get("SCANNER_CAPACITY", 0)
                                                         if isinstance(metrics.get("reason_counts"), dict) else None),
                             "evaluated": metrics.get("evaluated", plan.get("telemetry_total")),
                             "retained": metrics.get("retained", len(plan["telemetry"]) if isinstance(plan.get("telemetry"), list) else None),
                             "exit_priority_count": len(plan["opened_priority"]) if isinstance(plan.get("opened_priority"), list) else None,
                             "endpoint_budgets": capacity.get("slots_by_endpoint") if open_verified else None,
                             "endpoint_budgets_reason": gap,
                             "opened_priority": plan.get("opened_priority"), "capacity": capacity_detail,
                             "planned_revisit": metrics.get("revisit_planned_range"), "achieved_revisit": metrics.get("revisit_measured_range"),
                             "hot": plan.get("hot_count"), "warm": plan.get("warm_count"), "discovery": plan.get("discovery_count"),
                             "reason": ("Capacidad de observación PAPER medida. La política de admisión es independiente de esta prioridad." if open_verified
                                        else gap)})
                continue
            capacity = json_object(plan.get("capacity", {}))
            capacity_gap = open_capacity_gap(p, plan, capacity)
            sample = plan.get("telemetry", [])
            if kind == "exclusions" and isinstance(metrics.get("exclusion_examples"), list):
                sample = metrics["exclusion_examples"]
            if kind == "events" and isinstance(metrics.get("event_examples"), list):
                sample = metrics["event_examples"]
            opened_keys = {tuple(k) for k in plan.get("opened_priority", [])}
            for raw in sample:
                if not isinstance(raw, dict):
                    continue
                identity = raw.get("identity")
                if not isinstance(identity, (tuple, list)) or len(identity) != 5:
                    continue
                # Planner identity order is ticker/family/market/currency/settlement.
                # Type-check every structurally eligible row before filtering,
                # including off-page evidence. Previously full decoration
                # would raise on malformed renderer fields. An invalid hidden
                # row must not turn into a trustworthy count or empty page.
                reasons = raw.get("rejection_reason", [])
                components = raw.get("rank_components") or {}
                depth = components.get("depth_paper_multiple") or {} if isinstance(components, dict) else None
                rank = raw.get("rank")
                if (any(not isinstance(part, str) or not part for part in identity)
                        or not isinstance(reasons, (list, tuple)) or any(not isinstance(code, str) for code in reasons)
                        or not isinstance(components, dict) or not isinstance(depth, dict)
                        or raw.get("state") is not None and not isinstance(raw.get("state"), str)
                        or rank is not None and type(rank) not in (int, float)
                        or raw.get("capacity_rejection") is not None and not isinstance(raw.get("capacity_rejection"), str)):
                    return Page(source_scope, state=UNKNOWN, offset=p.offset, as_of=report.get("as_of"),
                                reason="Telemetría de selección PAPER inválida · campos de detalle no verificables; no se acredita el total.")
                symbol, family, market, currency, settlement = identity
                if kind == "exclusions" and not raw.get("rejection_reason"):
                    continue
                if kind == "events" and not raw.get("promoted_at") and not raw.get("demoted_at"):
                    continue
                if p.filters.get("state") and raw.get("state") != p.filters["state"]:
                    continue
                if any(p.filters.get(k) and str(value).upper() != str(p.filters[k]).upper()
                       for k, value in (("family", family), ("currency", currency), ("market", market),
                                        ("strategy", raw.get("strategy", "")), ("settlement", settlement))):
                    continue
                if p.filters.get("q") and p.filters["q"].upper() not in symbol.upper():
                    continue
                candidates.append((raw, identity, engine, plan, capacity, capacity_gap, opened_keys))
        if kind == "events":
            candidates.sort(key=lambda item: max(str(item[0].get("promoted_at") or ""),
                                                str(item[0].get("demoted_at") or "")), reverse=True)
        elif kind != "capacity":
            candidates.sort(key=lambda item: ({"HOT": 0, "WARM": 1, "DISCOVERY": 2}.get(item[0].get("state"), 3),
                                               item[0].get("rank") or 10**9, item[1][0]))
    if kind == "capacity":
        total_rows = len(rows)
        rows = rows[p.offset:p.offset+10]
    else:
        # Sort the lightweight references and count matches, not enriched
        # row copies. Only materialize the ten visible detail rows. The
        # source plan was already validated and remains unmodified.
        total_rows = len(candidates)
        for raw, identity, engine, plan, capacity, capacity_gap, opened_keys in candidates[p.offset:p.offset+10]:
            symbol, family, market, currency, settlement = identity
            row = {**raw, "symbol": symbol, "family": family, "market": market, "currency": currency,
                   "settlement": settlement, "identity": json.dumps(identity, separators=(",", ":")),
                   "engine": engine, "entry_authority": False, "mode": "PRODUCTION_PAPER",
                   "as_of": raw.get("strategy_source_at") or raw.get("last_useful_observation_at"),
                   "signal": raw.get("signal_result", "NO_EVAL"), "economics": raw.get("economics_result", "NO_EVAL"),
                   "risk": raw.get("risk_result", "NOT_CALLED"), "warmup": raw.get("warmup_progress"),
                   "tradeability": raw.get("tradeability_score"), "reason": " · ".join(raw.get("rejection_reason", [])),
                   "freshness": freshness(raw.get("strategy_source_at") or raw.get("last_useful_observation_at"), p.now),
                   "generation_id": cut["pointer"]["generation_id"], "configuration_fingerprint": cut["manifest"]["configuration_fingerprint"]}
            reasons = [str(value) for value in raw.get("rejection_reason", []) if value] if isinstance(raw.get("rejection_reason"), list) else []
            row["reason_summary"] = " · ".join(reasons[:2]) + (f" · +{len(reasons) - 2} motivos (ver detalle)" if len(reasons) > 2 else "")
            priority = raw.get("exit_priority", tuple(identity) in opened_keys)
            row["priority_kind"] = ("Supervisión de salida de una posición abierta" if priority else
                                    "Cupo prospectivo HOT" if raw.get("prospective_hot") else "Observación de estrategia")
            row["capacity_effect"] = {"NO_OPEN_RECOMMENDATION": "El plan PAPER carece de una medición OPEN para asignar nuevos cupos.",
                "SHARED_BUDGET_EXHAUSTED": "El presupuesto compartido se agotó antes de asignar este turno."}.get(
                raw.get("capacity_rejection"), "No se registró rechazo de capacidad." if "SCANNER_CAPACITY" not in reasons
                else "El plan registró un descarte por capacidad sin detallar el submotivo.")
            explained = [row["capacity_effect"] if code == "SCANNER_CAPACITY" else
                         SELECTION_REASONS.get(code, "La fuente registró el motivo " + code + ".") for code in reasons]
            row["reason_detail"] = " ".join(explained) or row["priority_kind"]
            row["reason_display"] = " · ".join(explained[:2]) + (
                f" · +{len(reasons)-2} motivos en detalle" if len(reasons) > 2 else "")
            if not reasons:
                row["reason_display"] = row["priority_kind"]
            elif priority:
                row["reason_display"] = row["priority_kind"] + " · " + row["reason_display"]
            row["preopen_digest"] = plan.get("preopen_digest")
            row["capacity_open_limit"] = None if capacity_gap else capacity.get("safe_limit")
            row["capacity_open_limit_reason"] = capacity_gap
            components = raw.get("rank_components") or {}
            depth = components.get("depth_paper_multiple") or {}
            if depth.get("status") == "VERIFIED_INPUT":
                row["rank_depth"] = {k: depth[k] for k in ("p50", "p95", "unit", "samples") if k in depth}
            row["rank_depth_reason"] = "El ranking previo a la apertura no publicó profundidad verificada."
            row["capacity_clock"] = capacity.get("generated_at") if capacity.get("source") == "IOL_REST" else capacity.get("validated_as_of")
            row["tradeability_reason"] = "La evaluación previa de esta variante no publicó un puntaje de aptitud de mercado."
            row["as_of"] = row["as_of"] or report.get("as_of")
            if kind == "events":
                row["as_of"] = max(str(raw.get("promoted_at") or ""), str(raw.get("demoted_at") or ""))
            rows.append(row)
    if kind == "exclusions":
        complete = bool(measured_plans) and not measures.get("missing_plans") and all(type(m.get("with_reasons")) is int for m in measured_plans.values())
        if complete:
            total = sum(m["with_reasons"] for m in measured_plans.values())
            assessed = sum(m["evaluated"] for m in measured_plans.values())
            reason = (f"{total} evaluaciones con motivos sobre {assessed} filas de plan; "
                      f"{total_rows} detalles accesibles en la muestra. Una variante puede figurar en dos planes.")
        else:
            missing = measures.get("missing_plans")
            reason = ("Falta la telemetría de " + ", ".join(missing) + ". Los detalles pertenecen a los planes publicados."
                      if missing else "El corte anterior sólo guardó la muestra seleccionada. Se desconoce el total de exclusiones.")
        return Page(source_scope, rows, total_rows if complete or total_rows else None,
                    "AVAILABLE" if complete or total_rows else UNKNOWN, p.offset, report.get("as_of"), reason)
    if kind in {"opportunities", "discovery", "tradeability"} and measured_plans:
        counts = ", ".join(f"{engine} {m['retained']}/{m['evaluated']}" for engine, m in measured_plans.items())
        note = f"Detalle retenido / variantes evaluadas por plan · {counts}."
        if measures.get("missing_plans"):
            note += " Falta la telemetría de " + ", ".join(measures["missing_plans"]) + "."
        return Page(source_scope, rows, total_rows, "AVAILABLE", p.offset, report.get("as_of"), note)
    if kind == "events" and not total_rows:
        measured = bool(measured_plans) and not measures.get("missing_plans") and all(
            isinstance(m.get("event_examples"), list) for m in measured_plans.values())
        return Page(source_scope, total=0 if measured else None, state="AVAILABLE" if measured else UNKNOWN,
                    as_of=report.get("as_of"), reason="" if measured else "La selección sólo conserva una muestra de eventos.")
    return Page(source_scope,
                rows, total_rows if total_rows else None,
                "AVAILABLE" if total_rows else UNKNOWN,
                p.offset, report.get("as_of"), "PAPER_OPERATIONAL_SELECTION; prioridad de observación; entry_authority=false")


def contracts(p):
    instruments = p.catalog()
    if not p.filters.get("identity") or len(instruments.rows) != 1:
        instruments.reason = "SELECT_EXACT_IDENTITY_FOR_CONTRACT"
        return instruments
    row = instruments.rows[0]
    s = p.store
    required = {"family", "ticker", "market", "currency", "settlement", "snapshot_id",
                "evidence_hash", "source_class", "observed_at"}
    snapshots = s.columns("contract_evidence_v2_snapshots")
    if not required <= s.columns("contract_evidence_v2_current") or not required | {"evidence_json"} <= snapshots:
        return Page("contract_evidence_v2_current", reason="CONTRACT_EVIDENCE_UNAVAILABLE")
    keys = json.loads(row["identity"])
    columns = s.select("contract_evidence_v2_current", "c")
    effective = "v.effective_at" if "effective_at" in snapshots else "NULL"
    errors = len(s.errors)
    page_rows = s.query(f"""SELECT {columns}, v.observed_at snapshot_at, {effective} effective_at,
        CASE WHEN length(CAST(v.evidence_json AS BLOB))<=32768 THEN v.evidence_json END evidence_json
        FROM contract_evidence_v2_current c JOIN contract_evidence_v2_snapshots v
          ON v.snapshot_id=c.snapshot_id AND v.evidence_hash=c.evidence_hash AND v.ticker=c.ticker
         AND v.family=c.family AND v.market=c.market AND v.currency=c.currency
         AND v.settlement=c.settlement AND v.source_class=c.source_class
        WHERE c.ticker=? AND c.family=? AND c.market=? AND c.currency=? AND c.settlement=?
        ORDER BY c.source_class LIMIT 10""", keys)
    if len(s.errors) != errors:
        return Page("contract_evidence_v2_current", reason="CONTRACT_EVIDENCE_READ_ERROR")
    if not page_rows:
        return Page("contract_evidence_v2_current", total=0, state="AVAILABLE", reason="EXACT_CONTRACT_NOT_PUBLISHED")
    for evidence_row in page_rows:
        raw = evidence_row.pop("evidence_json", None)
        try:
            payload = json.loads(raw)
            encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                 allow_nan=False).encode("utf-8")
            digest = isinstance(payload, dict) and hashlib.sha256(encoded).hexdigest() == evidence_row.get("evidence_hash")
        except (ValueError, TypeError, RecursionError):
            digest = False
        timing = (all(age(evidence_row.get(k), p.now) is not None for k in ("observed_at", "snapshot_at"))
                  and utc_clock(evidence_row["snapshot_at"]) <= utc_clock(evidence_row["observed_at"]))
        active = (not evidence_row.get("effective_at") or age(evidence_row["effective_at"], p.now) is not None)
        verified = digest and timing and active
        issue = ("El contenido del recibo difiere del hash publicado." if not digest
                 else "Fecha de observación inválida o posterior al corte." if not timing
                 else "Fecha de efecto inválida o posterior al corte." if not active
                 else "El hash concilia y las fechas corresponden al corte. La evaluación en rueda se realiza por separado.")
        code = ("DIGEST_VERIFIED_SOURCE_EVIDENCE" if verified else
                "CONTRACT_EVIDENCE_DIGEST_MISMATCH" if not digest else "CONTRACT_EVIDENCE_CLOCK_INVALID")
        display_payload = validated_metrics(payload, p.now) if verified else {}
        evidence_row.update(symbol=row["symbol"], contract=display_payload if verified else None,
                            metadata=contract_labels(display_payload) if verified else {}, state=payload.get("state", UNKNOWN) if verified else UNKNOWN,
                            contract_reason=issue, receipt_validation=issue,
                            state_reason=("El documento con hash válido carece de estado contractual." if verified
                                          else issue),
                            reason=code, as_of=evidence_row.get("observed_at"), source=evidence_row.get("source_class"),
                            entry_authority=UNKNOWN)
    return Page("contract_evidence_v2_current → exact immutable snapshot", page_rows, len(page_rows), "AVAILABLE")


def instrument_market(p):
    from rc6_futures_visor import SOURCE as VISOR_SOURCE

    instruments = p.catalog()
    if not p.filters.get("identity") or len(instruments.rows) != 1:
        return Page("market_snapshots", reason="SELECT_EXACT_IDENTITY_FOR_MARKET")
    r = instruments.rows[0]
    cols = p.store.columns("market_snapshots")
    if not {"symbol", "asset_class", "market", "currency", "settlement", "id"} <= cols:
        return Page("market_snapshots", reason="EXACT_QUOTE_IDENTITY_UNAVAILABLE")
    page = p.store.page("market_snapshots", where="symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?",
                        params=(r["symbol"], r["family"], r["market"], r["currency"], r["settlement"]), order="id DESC", limit=1)
    if page.state == "AVAILABLE" and not page.rows:
        page.reason = "EXACT_QUOTE_NOT_PUBLISHED"
    for row in page.rows:
        received_at = row.get("received_at") or row.get("observed_at")
        key = (r["symbol"], r["family"], r["market"], r["currency"], r["settlement"])
        trade = p.store.trade_clock_details(key, row)
        row.update(family=row.get("asset_class"), as_of=row.get("book_at") or row.get("observed_at"),
                   provider_clock=row.get("book_at"), receipt_clock=received_at,
                   observation_purpose=("Libro para EXIT" if row.get("opening_block_reason") == "IOL_EXIT_OBSERVATION_ONLY"
                                        else "Observación de mercado"),
                   freshness=freshness(row.get("book_at"), p.now, 120),
                   book_freshness=freshness(row.get("book_at"), p.now, 120),
                   trade_freshness=freshness(trade["trade_at"], p.now, 120),
                   receipt_freshness=freshness(received_at, p.now, 120), entry_authority=UNKNOWN,
                   book_freshness_reason="El snapshot de esta variante no acredita la hora nativa del libro.",
                   trade_freshness_reason="No hay una hora de negocio válida de esta variante en el snapshot.",
                   receipt_freshness_reason="El snapshot de esta variante carece de hora de recepción.")
        row.update(trade)
        if row.get("metadata_source") == VISOR_SOURCE:
            row.update(source=VISOR_SOURCE, book_clock_basis="Recepción local del libro completo sincronizado",
                       book_freshness_reason="Falta la hora de recepción del libro A3 sincronizado.")
        elif row.get("metadata_source") == "IOL_REST":
            row["source"] = "IOL_REST"
            if key[2] == "BYMA" and byma_paper_spot_phase(p.now) != "OPEN":
                row["quote_context"] = "Referencia fuera de rueda PAPER"
        elif getattr(p, "market_provider", None) == "IOL_REST":
            # Keep the exact historical sample and its provenance, but do not
            # present a recent legacy snapshot as active IOL market data.
            row.update(source=row.get("metadata_source") or row.get("source"),
                       quote_context="Recibo no operativo · procedencia original")
    return page


def config(p):
    # Only allowlisted non-secret settings; no process-environment dumping.
    names = ("DASHBOARD_REFRESH_SECONDS", "SERVER_TIMEZONE", "PAPER_SCALPING_MODE", "PAPER_ECONOMIC_GATE_MODE",
             "PAPER_ACTIVE_SYMBOL_LIMIT", "MAX_DAILY_LOSS_PCT", "PAPER_DAILY_SOFT_STOP_PCT", "PAPER_MAX_HOLD_MINUTES")
    rows = [{"setting": name, "value": os.getenv(name, UNKNOWN), "origin": "configured environment" if name in os.environ else UNKNOWN,
             "state": "CONFIGURED" if name in os.environ else UNKNOWN,
             "state_reason": f"{name} no está configurada en el entorno del dashboard.",
             "value_reason": f"El entorno del dashboard no publica {name}.",
             "origin_reason": "No hay un valor de entorno configurado para esta variable."} for name in names]
    return Page("Entorno del dashboard. Ver el límite aplicado por moneda en Riesgo diario (paper_daily_risk).", rows, len(rows), "AVAILABLE")


def artifact(p, kind):
    files = {"scheduler": "scheduler/systemd_timers.json", "backups": "backup_status.json",
             "system": "ops/CURRENT_STATE_V2.json", "reports": "reports/postclose_review_latest.json"}
    name, root = files[kind], None
    if kind == "scheduler":
        target = Path(os.getenv("POROTA_SCHEDULER_STATE_PATH", "data/scheduler/systemd_timers.json"))
        name, root = target.name, target.parent
    payload, state = p.bounded_file(name, root=root)
    keys = {"scheduler": "timers", "backups": "stores", "system": "checks", "reports": "operations"}
    rows = payload.get(keys[kind], [])
    if isinstance(rows, dict):
        rows = [{"component": k, **v} if isinstance(v, dict) else {"component": k, "state": v} for k, v in rows.items()]
    if not isinstance(rows, list):
        rows = []
    result = []
    captured = (payload.get("recorded_at") if kind == "scheduler" else
                payload.get("captured_at") or payload.get("recorded_at") or payload.get("as_of"))
    capture_time = instant(captured)
    budget = freshness_budget(capture_time, p.now, len(rows)) if kind == "scheduler" else 3600
    snapshot_freshness = freshness(captured, p.now, budget)
    snapshot_fresh = snapshot_freshness == "FRESH"

    for row in rows:
        if not isinstance(row, dict):
            continue
        if kind == "scheduler":
            # A stale snapshot is historical, and an active timer cannot hide
            # a failed service. It proves scheduling, not work completion.
            enabled, active = row.get("enabled_state"), row.get("active_state")
            outcome = row.get("last_result")
            execution = row.get("execution_state")
            current = state == "AVAILABLE" and payload.get("state") == "OK" and snapshot_fresh
            skipped = execution == "SKIPPED_BY_CONDITION" and outcome == "exec-condition"
            if outcome not in {None, "", "success", "unknown"} and not skipped:
                row_state, reason = "SERVICE_FAILED", "Service result: " + str(outcome)[:64]
            elif enabled in {"masked", "disabled"} and active == "inactive":
                row_state, reason = "SUSPENDED", None
            elif skipped:
                row_state, reason = "Omitida por condición", "El timer disparó y la condición omitió el servicio"
            elif enabled == "enabled" and active == "active" and scheduled_export_published(row, capture_time):
                row_state, reason = "Instantánea publicada", "La captura se publicó durante la ejecución del exportador"
            elif execution == "RUNNING":
                row_state, reason = "En ejecución al capturar", None
            elif enabled == "enabled" and active == "active" and outcome == "success":
                row_state, reason = "TIMER_ACTIVE", None
            else:
                row_state, reason = UNKNOWN, "Service result: unknown" if outcome == "unknown" else None
            execution_label = {
                "RUNNING": "En ejecución al capturar",
                "COMPLETED": "Ejecución terminada",
                "NO_EXECUTION_OBSERVED": "Sin ejecución observada",
                "UNIT_UNAVAILABLE": "Unidad de servicio no disponible",
                "SKIPPED_BY_CONDITION": "Ejecución omitida por condición",
            }.get(execution if isinstance(execution, str) else None, "Sin evidencia de ejecución")
            wall_next = systemd_clock(row.get("next_elapse"))
            mono_next = instant(row.get("next_elapse_monotonic_at"))
            deadlines = [stamp for stamp in (wall_next, mono_next) if stamp is not None]
            last_trigger = systemd_clock(row.get("last_trigger"))
            service_started = systemd_clock(row.get("service_started_at"))
            service_finished = systemd_clock(row.get("service_finished_at"))
            if not current:
                snapshot_reason = ("Venció el snapshot del exportador systemd." if snapshot_freshness == "STALE"
                                   else "El exportador systemd no publicó un snapshot OK con reloj válido.")
                reason = f"{snapshot_reason} Último resultado: {outcome}." if outcome else snapshot_reason
            row = {**row, "state": row_state if current else UNKNOWN,
                   "enabled": enabled, "active": active, "snapshot_budget_seconds": budget,
                   "service_started_clock": service_started.isoformat() if service_started else None,
                   "service_finished_clock": service_finished.isoformat() if service_finished else None,
                   "next_run": min(deadlines).isoformat() if deadlines else None,
                   "next_run_reason": ("La unidad está suspendida en la captura." if row_state == "SUSPENDED"
                                       else "La captura de systemd carece de un próximo disparo acreditado."),
                   "next_calendar": wall_next.isoformat() if wall_next else None,
                   "next_calendar_reason": ("El timer sólo informa un próximo disparo monotónico."
                                            if mono_next and not wall_next else ""),
                   "next_monotonic": mono_next.isoformat() if mono_next else None,
                   "next_monotonic_reason": ("El timer sólo informa un próximo disparo por calendario."
                                             if wall_next and not mono_next else ""),
                   "last_run": last_trigger.isoformat() if last_trigger else None,
                   "last_run_reason": "La captura de systemd carece del reloj de un disparo previo.",
                   "description": row.get("description"),
                   "execution_label": execution_label, "reason": reason}
        # No arbitrary recursive payload dump: detail columns are allowlisted.
        row_clock = captured if kind == "scheduler" else row.get("as_of") or captured
        result.append({**row, "as_of": row_clock, "source": files[kind],
                       "freshness": freshness(row_clock, p.now, budget)})
    page_state = state
    if kind == "scheduler":
        page_state = (snapshot_freshness if state == "AVAILABLE" and payload.get("state") == "OK"
                      else UNKNOWN)
    page_reason = state if state != "AVAILABLE" else ""
    if kind == "scheduler" and not page_reason and page_state != "FRESH":
        page_reason = ("Venció el snapshot del exportador systemd." if page_state == "STALE" else
                       "El exportador systemd no publicó un snapshot OK con reloj válido.")
    return Page(files[kind], result[p.offset:p.offset + 10], len(result) if state == "AVAILABLE" else None,
                page_state, p.offset, captured, page_reason)


def logs(p):
    # Read only the tail of one fixed snapshot, never invoke journalctl/systemd.
    configured = os.getenv("POROTA_SHARED_LOG_DIR") or os.getenv("LOG_DIR")
    root = Path(configured) if configured else Path("data/logs") if Path("data/logs").is_dir() else p.store.path.parent / "logs"
    target = next((root / name for name in ("observer_runtime.log", "bot_runtime.log", "dashboard_runtime.log", "trading_bot.log", "observer.log") if (root / name).is_file() and not (root / name).is_symlink()), root / "observer_runtime.log")
    try:
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return Page("sanitized log snapshot", reason="LOG_NOT_REGULAR")
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - 64 * 1024))
            raw = stream.read(64 * 1024).decode("utf-8", "replace")
        lines = raw.splitlines()[-10:]
        rows = []
        for line in lines:
            clean = "[REDACTED] sensitive log line" if re.search(r"(?i)\b(authorization|bearer|token|api[_-]?key|secret|password|cookie|account[_-]?id|cbu|cuit)\b", line) else line
            stamp = re.search(r"(?<![0-9])\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", clean)
            release = re.search(r"\b(?:source_sha|build_sha|deployment_sha|release_sha)[=: ]+([a-f0-9]{40})\b", clean)
            wait = re.search(r"\b(?:sqlite_write_wait_ms|write_wait_ms)[=: ]+([0-9]+(?:\.[0-9]+)?)\b", clean)
            rows.append({"line": clean[:1500], "source": "sanitized " + target.name + " tail",
                         "state": "HISTORICAL_LOG", "as_of": utc_clock(stamp[0]) if stamp else None,
                         "as_of_reason": "La línea carece de hora con zona verificable.",
                         "release": release[0] if release else "Sin SHA explícito en la línea.",
                         "wait_ms": wait[1] if wait else None})
        return Page("bounded sanitized log snapshot (10 lines / 64 KiB tail)", rows, len(rows), "AVAILABLE")
    except OSError:
        return Page("sanitized log snapshot", reason="LOG_NOT_PUBLISHED")


def family_summary(p):
    before = len(p.store.errors)
    inventory = family_catalog_counts(p)
    if len(p.store.errors) != before:
        return Page("catálogo y registro de aptitud", reason="FAMILY_SUMMARY_READ_ERROR")
    if not any(group for group in inventory.values()):
        return Page("catálogo y registro de aptitud", reason="CANONICAL_READINESS_NOT_PUBLISHED")
    rows = [
        {**group, "family": family, "candidates": group.get("catalog_variants"),
         "readiness_as_of_reason": ("Sin evaluaciones de esta familia en el registro."
                                    if group.get("ledger_rows") == 0 else "Sin fecha verificable de aptitud."),
         "as_of": group.get("readiness_as_of"), "source": "financial_instrument_catalog · candidate_identity_v2",
         "scope": "Variantes de catálogo agrupadas por familia",
         "reason": "Inventario físico y evaluación de aptitud por familia."}
        for family, group in inventory.items()]
    return Page("financial_instrument_catalog · candidate_identity_v2", rows[p.offset:p.offset+10],
                len(rows), "AVAILABLE", p.offset)

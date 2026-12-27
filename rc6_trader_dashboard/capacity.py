"""Read-only PAPER coverage. The two SHADOW selection plans keep their own table."""
from collections import Counter
from datetime import datetime
import os
import re
import sqlite3

from rc6_dynamic_universe.iol_coverage import SPECIALIZED_SCANNER_FAMILIES
from rc6_dynamic_universe.iol_dispatch import ETF_QUANTITY_ERROR, verified_etf_quantity
from rc6_dynamic_universe.routing import EQUITY_FAMILIES, strategy_route
from rc6_futures_visor import CONTRACTS
from rc6_iol_intraday import SOURCE as SCALPING_SOURCE
from rc6_operator_family_hold import paper_entry_hold_reason

from .components import clock_text, definition_list, e, fields, operator_text
from .datasets import FAMILY_MOTORS, PAPER_FAMILY_REASONS, SELECTION_REASONS, paper_family_scan
from .family_sources import FAMILIES
from .paper_evidence import HOLD_REASONS
from .projection import Page, TZ, age, freshness, json_object, utc_clock
from .views_home import admission_card
from .views_trading import SCALPING_REASONS, fund_paper_receipt, scalping_evaluations


ENGINES = {"EQUITY_SPOT": "Equity Spot", "FIXED_INCOME_ANALYTICS": "Renta fija",
           "OPTION_STRUCTURE": "Opciones", "FUTURES_LIFECYCLE": "Futuros A3",
           "TREASURY": "Tesorería · cauciones", "FUND_NAV": "Fondos · NAV"}
TURNS = {"ENTRY_EVALUATION": "evaluación de entrada", "OBSERVATION_ONLY": "solo observación",
         "PAIR_UNVERIFIED": "sin par confirmado", "POSITION_MANAGEMENT": "gestión de posición",
         "DEFERRED": "postergadas", "NOT_DISPATCHED": "sin despacho",
         "BLOCKED": "bloqueadas", "REJECTED": "rechazadas"}
REASONS = {**SELECTION_REASONS, **HOLD_REASONS, **PAPER_FAMILY_REASONS,
           "IOL_LOCAL_ETF_UNIT_UNVERIFIED": "Falta confirmar la unidad por lote de MERV con IOL",
           ETF_QUANTITY_ERROR: "El modelo PAPER de MERV no pudo validar las condiciones de cantidad de IOL",
           "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED": "Falta acreditar la variante MEP o cable en la ficha de IOL",
           "IOL_TRADE_QUOTE_MISMATCH": "El último negocio no coincide con la cotización de esa variante",
           "IOL_RECURRING_TURN_DEFERRED": "Turno recurrente postergado",
           "IOL_SPECIALIZED_TURN_UNAVAILABLE": "Sin turno de entrada para el motor especializado",
           "IOL_EQUITY_HOT_TURN_UNVERIFIED": "Falta acreditar el turno HOT de Equity Spot"}
REASONS.update({f"MERV_{term}_{code}": f"MERV {term} · {label}"
                for term in ("INMEDIATA", "A-24HS") for code, label in {
                    "LOT_STEP_CONFLICT": "El lote publicado no permite operar una unidad",
                    "QUANTITY_ABOVE_ONE": "La cantidad mínima publicada supera una unidad",
                    "AMOUNT_MINIMUM_PRESENT": "El modelo PAPER no contempla el importe mínimo publicado",
                    "INVALID_TYPE": "La ficha de IOL tiene un formato de cantidad inválido",
                    "NON_FINITE": "La ficha de IOL informa una cantidad no finita",
                    "NEGATIVE": "La ficha de IOL informa una condición de cantidad negativa",
                    "INVALID_VALUE": "La ficha de IOL tiene una condición de cantidad inválida",
                }.items()})


def _code(value):
    return value if isinstance(value, str) and re.fullmatch("[A-Z][A-Z0-9_]{1,100}", value) else None


def _count(values, key):
    value = values.get(key, 0) if isinstance(values, dict) else None
    return value if type(value) is int and value >= 0 else None


def _reading_counts(scan, family):
    """Validate comparable counters; pinned exits need not be in the eligible universe."""
    values = {key: _count(scan.get(key), family) for key in ("eligible", "selected", "reads_started", "fresh_pairs")}
    selected, started, fresh = (values[key] for key in ("selected", "reads_started", "fresh_pairs"))
    ordered = [value for value in (selected, started, fresh) if value is not None]
    if ordered != sorted(ordered, reverse=True):
        return None
    return values


def _turns(scan, family, measures):
    counts = scan.get("scanner_turns")
    turns = counts.get(family, {}) if isinstance(counts, dict) else None
    values = {label: _count(turns, code) for code, label in TURNS.items()}
    selected = measures["selected"]
    entries = values[TURNS["ENTRY_EVALUATION"]]
    if (selected is None or None in values.values() or sum(values.values()) != selected
            or (entries and (measures["fresh_pairs"] is None or entries > measures["fresh_pairs"]))):
        return "Sin desglose de turnos conciliado con la selección.", "Falta evidencia de evaluación de entrada."
    if not selected:
        return "Sin turnos en este corte.", ("Fuera de la selección del ciclo." if measures["eligible"]
                                             else "Sin variantes seleccionadas en este corte.")
    status = ("El escáner permitió evaluar entradas. Los permisos se verifican por instrumento." if entries
              else "El escáner no registró evaluaciones de entrada en este corte.")
    buys, holds, unknown, sector = (_count(turns, name) for name in (
        "EXIT_SHADOW_BUY", "EXIT_SHADOW_HOLD", "EXIT_SHADOW_UNVERIFIED", "EXIT_SHADOW_SECTOR_FAIL"))
    if None not in (buys, holds, unknown, sector) and sector <= buys and 0 < buys + holds + unknown <= selected:
        status += (f" Contrafactual SHADOW bajo veto de salida · favorables verificados {buys}, "
                   f"en espera verificados {holds}, sin verificar {unknown}. "
                   f"De los favorables verificados, {sector} con límite sectorial. "
                   "Los casos sin verificar no prueban una señal ni su ausencia. "
                   "Sin permiso de compra ni turnos adicionales.")
    decisions, observed_buys, native, fills = (_count(turns, name) for name in
        ("DECISIONS", "OBSERVED_BUY", "NATIVE_BUY", "BUY_SIMULATED"))
    if (None not in (decisions, observed_buys, native, fills)
            and 0 <= fills <= native <= decisions <= selected and observed_buys <= selected):
        status += (f" Decisiones registradas {decisions} · señales BUY observadas {observed_buys}"
                   f" · decisiones nativas BUY {native} · compras PAPER simuladas {fills}."
                   " Son etapas distintas del mismo corte, no nuevas posiciones garantizadas.")
    else:
        status += " Los contadores de decisión y compra no concilian con la selección."
    repeated = _count(turns, "EXIT_SHADOW_REOBSERVED")
    if repeated and native and repeated <= native <= entries:
        status += (f" Señales observadas otra vez tras el veto de salida en un nuevo turno con par fresco"
                   f" · {repeated}. El vínculo SHADOW no confirma una compra.")
    return " · ".join(f"{k} {v}" for k, v in values.items() if v), status


def _vetoes(scan):
    """Keep family-level causes separate from global interruptions and per-contract permission."""
    found = {}
    rows = scan.get("outcomes")
    for row in rows if isinstance(rows, list) else ():
        request = row.get("request") if isinstance(row, dict) else None
        if not (isinstance(request, list) and len(request) == 3 and all(isinstance(x, str) for x in request)):
            continue
        veto = _code(row.get("first_veto")) or _code(row.get("scanner_reason"))
        if (veto == ETF_QUANTITY_ERROR and row.get("stage") == "QUOTE_READ"
                and row.get("read_started") is True and row.get("reason") == veto):
            key, evidence = row.get("identity"), row.get("source_evidence")
            if isinstance(evidence, dict):
                fact = verified_etf_quantity(key, evidence, row.get("at"), evidence.get("generation"),
                                             started_at=row.get("started_at"))
                if fact and request == [key[0], key[1], key[4]]:
                    veto = f"MERV_{key[4]}_{fact['quantity_condition']}"
        budget = _code(row.get("budget_cause"))
        if veto or budget:
            found.setdefault(request[1], Counter())[(veto, budget)] += 1
    return found


def _worker_valid(row):
    return (row.get("freshness") == "FRESH" and type(row.get("real_orders_sent")) is int
            and row["real_orders_sent"] == 0)


def _scalping(p):
    worker = p.scalping_worker
    source = "intraday_scalping_worker_state"
    if not _worker_valid(worker):
        return {}, source + " · Falta un latido vigente con cero órdenes reales."
    detail = json_object(worker.get("detail"))
    evaluated = scalping_evaluations(detail)
    label = SCALPING_REASONS.get(_code(worker.get("reason_code"))) or _code(worker.get("state"))
    status = f"{source} · {clock_text(worker['as_of'])} · {label or 'Sin estado publicado'}"
    evaluated_age = age(detail.get("evaluated_at"), p.now)
    if (evaluated is None or detail.get("incomplete") is not False or detail.get("source") != SCALPING_SOURCE
            or evaluated_age is None or not worker["age_seconds"] <= evaluated_age <= worker["heartbeat_budget_seconds"]
            or type(detail.get("evaluated_count")) is not int or detail["evaluated_count"] != len(evaluated)
            or any(key[1] not in EQUITY_FAMILIES for key in evaluated)):
        return {}, status + " · Sin desglose por familia para este ciclo."
    counts = Counter(key[1] for key in evaluated)
    return {f: counts[f] for f in EQUITY_FAMILIES}, status


def _independent(p):
    sweep = p.worker_status("paper_caucion_cash_sweep_state", "Cauciones")
    reason = _code(sweep.get("code")) if _worker_valid(sweep) else None
    rows = {
        "CAUCIONES": (PAPER_FAMILY_REASONS.get(reason, reason) or "Sin latido vigente y verificable del motor",
                      "paper_caucion_cash_sweep_state", sweep.get("as_of") if reason else None),
        "FCI": ("Sin evaluación vigente del release", "FCI_PAPER_TICK", None),
        "FUTUROS": ("Sin cambio de estado documentado", "A3_FUTURES_PAPER_SOURCE", None),
    }
    # The A3 source publishes transitions, not recurring confirmation of an actionable book.
    if not p.store.query("""SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='paper_events'
                            AND name='idx_shadow_event_type_at_jd'"""):
        return rows
    tick = fund_paper_receipt(p)
    if tick and freshness(tick["evaluated_at"], p.now, 360) == "FRESH":
        rows["FCI"] = (f"{tick['state']} · {tick['code']}", "FCI_PAPER_TICK", tick["evaluated_at"])
    last = next(iter(p.store.query("""SELECT event_at,source,substr(detail,1,1000) AS detail
        FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE event_type='A3_FUTURES_PAPER_SOURCE'
        ORDER BY julianday(event_at) DESC,id DESC LIMIT 1""")), {})
    data = json_object(last.get("detail"))
    state, keys = _code(data.get("state")), data.get("observed_contracts")
    if (last.get("source") == "PRODUCTION_PAPER" and age(last.get("event_at"), p.now) is not None
            and state and isinstance(keys, list) and all(isinstance(k, str) and k in CONTRACTS for k in keys)
            and len(set(keys)) == len(keys)):
        rows["FUTUROS"] = (f"Último cambio · {state} · Contratos observados {len(keys)}. Libro actual sin acreditar.",
                           "A3_FUTURES_PAPER_SOURCE", last["event_at"])
    return rows


def capacity_by_family(p):
    scan, cycle, note = paper_family_scan(p)
    independent = _independent(p)
    scalp_counts, scalp_source = _scalping(p)
    causes = _vetoes(scan)
    rows = []
    for family in FAMILIES:
        engine = strategy_route(family)["engine"]
        row = {"family": family, "engine": ENGINES.get(engine, engine),
               "admission": "Requiere controles de entrada por instrumento."}
        if family in independent:
            status, source, at = independent[family]
            row.update(resource="Circuito propio", measurement=status, turns=FAMILY_MOTORS[family],
                       origin=source + (" · " + clock_text(at) if at else " · Sin recibo verificable"))
        elif family in EQUITY_FAMILIES | SPECIALIZED_SCANNER_FAMILIES:
            values = _reading_counts(scan, family)
            labels = {"eligible": "Universo", "selected": "Selección", "reads_started": "Lecturas iniciadas",
                      "fresh_pairs": "Pares frescos"}
            measured = [f"{labels[key]} {n}" for key, n in values.items() if n is not None] if values is not None else []
            origin = "universe_cycle_metrics · paper_family_scan"
            measurement = ("Los contadores de selección, lecturas y pares del corte no concilian."
                           if values is None else " · ".join(measured) or "Sin medición vigente")
            row.update(resource="Escáner IOL compartido", measurement=measurement,
                       origin=origin + (" · " + clock_text(cycle["finished_at"]) if scan else " · " + note))
            if values is None:
                row["turns"] = "Sin desglose de turnos conciliado con la selección."
                row["admission"] = "Falta evidencia de evaluación de entrada."
            else:
                row["turns"], row["admission"] = _turns(scan, family, values)
                if family in causes:
                    reasons = []
                    for codes, count in causes[family].most_common():
                        reasons.append(f"{count} × " + " · ".join(REASONS.get(c, c) for c in codes if c))
                    row["causes"] = " / ".join(reasons)
            if family in EQUITY_FAMILIES:
                row["scalping"] = scalp_source
                row["scalping_count"] = (f"evaluadas {scalp_counts[family]}" if family in scalp_counts
                                          else "sin desglose vigente")
        else:
            row.update(resource="Sin ruta verificada", measurement="Sin medición", turns="Falta acreditar el motor.",
                       origin="Política de rutas de familia")
        if paper_entry_hold_reason(family):
            row["admission"] = "Pausa del operador."
        rows.append(row)
    if _code(scan.get("hold_reason")):
        reason = scan["hold_reason"]
        note += " " + REASONS.get(reason, reason)
    return Page("Rutas de familia, escáner IOL y recibos de motores PAPER", rows, len(rows), "AVAILABLE", reason=note)


def _details(row):
    extra = fields("turns|Turnos o circuito;origin|Fuente y hora;admission|Admisión PAPER")
    if "causes" in row:
        extra += fields("causes|Motivos publicados del corte (sin truncar, no imputan motivos a claves sin turno)")
    if "scalping" in row:
        extra += fields("scalping|Scalping PAPER · lote propio del worker")
    family = e(row["family"])
    scalp = (" · Scalping · " + e(row["scalping_count"]) if "scalping" in row else "")
    return (f"<details class='row-detail' id='capacity-{family}'>"
            f"<summary><strong>{family} · {e(row['engine'])}</strong> · {e(row['resource'])} · "
            f"{e(operator_text(row['measurement']))}{scalp}</summary>"
            + definition_list(row, extra)
            + f"<a class='button' href='/universo/coverage?channel=claves&amp;family={family}'>"
            f"Consultar claves de {family}</a></details>")


def _three_cycles(p):
    from co_market_sessions_hf6 import byma_paper_spot_open
    from rc6_dynamic_universe.iol_capacity import measured_dispatch
    if not byma_paper_spot_open(p.now):
        return "<p>Los tres ciclos de consumo por motor se verifican en rueda.</p>"
    parts = []
    for engine, label, table, query in (
        ("SCANNER", "Escáner IOL", "universe_cycle_metrics",
         """SELECT started_at AS a, finished_at AS b, CASE WHEN length(CAST(detail AS BLOB))<=262144
              THEN detail END AS payload FROM universe_cycle_metrics ORDER BY id DESC LIMIT 3"""),
        ("SCALPING", "Scalping", "intraday_scalping_iol_cycles",
         """SELECT attempted_at AS a, completed_at AS b, CASE WHEN length(CAST(detail AS BLOB))<=32768
              THEN detail END AS payload FROM intraday_scalping_iol_cycles
              WHERE CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN
                 CASE WHEN json_valid(detail) THEN json_extract(detail,'$.cycle_trigger') END
              END IS NOT 'REST_CONFIRMATION'
              ORDER BY attempted_at DESC LIMIT 3""")):
        samples = []
        for row in p.store.query(query) if p.store.columns(table) else ():
            samples.append((row["a"], row["b"], row["payload"]))
        summary = measured_dispatch(samples[::-1], engine=engine, now=p.now, source_sha=os.getenv("POROTA_BUILD_SHA"),
                                    source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"))
        parts.append(f"<strong>{label}</strong>")
        if summary["state"] != "OBSERVED":
            parts.append("<p>Faltan tres ciclos conciliados de esta versión y sesión.</p>")
            continue
        for sample in summary["cycles"]:
            detail = []
            for family, counts in sorted(sample["families"].items()):
                detail.append(f"{family} · iniciadas {counts['started']}, evaluadas {counts['evaluated']}, "
                              f"postergadas {counts['deferred']}" +
                              (f", pares frescos {counts['fresh']}, priorizadas {counts['promoted']}"
                               if engine == "SCANNER" else ""))
            limit = sample.get("dispatch_limit", sample["limit"])
            funding = ""
            if "dispatch_limit" in sample:
                funding = (f"techo por lote {sample['limit']} · reservas por minuto en llamadas REST "
                           f"· EXIT {sample['planned_exit_calls']} · autenticación {sample['planned_auth_calls']} "
                           f"· colector {sample['planned_collector_calls']} · ")
            deferred = sample.get("deferred_before_rest", 0)
            partial = f"lote parcial · {deferred} postergadas antes de REST · " if deferred else ""
            parts.append("<p>" + e(f"{clock_text(sample['finished_at'])} · {partial}consumo {sample['started']}/{limit} · "
                                     f"sin consumir en ese lote {limit - sample['started']} · "
                                    + funding + " / ".join(detail)) + "</p>")
    return ("<section><h3>Últimos tres ciclos · consumo por motor y familia</h3>"
            "<p>El denominador es el límite del lote de lectura. Cada motor tiene su propio reloj. "
            "El saldo de ese lote no es cupo REST disponible ahora. Una evaluación puede terminar en espera.</p>" + "".join(parts) + "</section>")


def _paper_release_verified(p):
    return (getattr(p.store, "connection", None) is not None
            and bool(getattr(p, "release_evidence", ({}, ""))[0])
            and p.runtime.get("mode") == "PRODUCTION_PAPER"
            and type(p.runtime.get("real_orders_sent")) is int
            and p.runtime["real_orders_sent"] == 0
            and os.getenv("EXECUTION_MODE") == "SIMULATION"
            and os.getenv("REAL_ORDER_CAPABILITY") == "BLOCKED")


def current_position_capacity(p):
    """Advisory global occupancy from one RO snapshot and the release's common PAPER configuration.

    This is deliberately independent of scanner and SHADOW slots.  It is not
    the broker's locked admission check. Only the active ledger inventory is
    counted; historic admission receipts retain their own clocks.
    """
    from bs_instrument_contracts import register_exact_time_sql
    from de_concurrent_risk_capacity_hf6 import D, derive_emergency_position_cap
    from rc6_paper_family_lifecycle import fund_admission_position_count

    unavailable = {"reason": "El corte no acredita la ocupación global y el techo técnico del release."}
    if not _paper_release_verified(p):
        return unavailable
    try:
        # The rootless runtime_environments contract supplies the same frozen
        # settings to observer and dashboard. Never substitute a dashboard
        # default or a strategy-specific risk fraction for the portfolio input.
        soft = D(os.environ["PAPER_DAILY_SOFT_STOP_PCT"], "freno blando", positive=True)
        hard = D(os.environ["MAX_DAILY_LOSS_PCT"], "freno duro", positive=True)
        risk = D(os.environ["PAPER_RISK_PER_TRADE"], "riesgo de referencia", positive=True)
        if not soft <= hard <= 100:
            return unavailable
        cap, basis = derive_emergency_position_cap(
            soft_stop_pct=soft, risk_per_trade_fraction=risk,
            configured=os.environ["PAPER_EMERGENCY_MAX_OPEN_POSITIONS"])
        c = p.store.connection
        cut = utc_clock(p.now)
        # Count the recorded active parents in this transaction, reject
        # future or contradictory clocks rather than present freed slots.
        def inventory(table, active, where):
            n, invalid = c.execute(f"""SELECT COUNT(CASE WHEN status=? THEN 1 END),
                COUNT(CASE WHEN utc_clock(opened_at) IS NULL OR utc_clock(opened_at)>?
                    OR (closed_at IS NOT NULL AND (utc_clock(closed_at) IS NULL OR utc_clock(closed_at)>?))
                    OR (status=? AND closed_at IS NOT NULL) OR (status='CLOSED' AND closed_at IS NULL)
                    THEN 1 END) FROM {table} {where}""",
                (active, cut, cut, active)).fetchone()
            if invalid:
                raise ValueError("POSITION_CAPACITY_CLOCK_UNVERIFIED")
            return n

        # The technical admission guard counts every contract in the ledger,
        # not a paginated or currency-filtered subset.
        if c.execute("SELECT 1 FROM paper_positions WHERE source IS NOT 'PRODUCTION_PAPER' AND status='OPEN' LIMIT 1").fetchone():
            return unavailable
        spot = inventory("paper_positions", "OPEN", "WHERE source='PRODUCTION_PAPER'")
        futures = inventory("paper_future_positions", "ACTIVE", "")
        register_exact_time_sql(c)
        # Use the shared event-based FCI count including unpaid subscriptions,
        # and cross-check it against the current parent state. This is a pure
        # SELECT helper shared with the broker, with no broker import/admission.
        funds = fund_admission_position_count(p.now, connection=c)
        parent_funds, invalid_funds = c.execute("""SELECT COUNT(CASE WHEN state<>'REDEEMED' THEN 1 END),
            COUNT(CASE WHEN utc_clock(updated_at) IS NULL OR utc_clock(updated_at)>? THEN 1 END)
            FROM paper_family_lifecycle WHERE family='FCI'""", (cut,)).fetchone()
        if invalid_funds or funds != parent_funds:
            return unavailable
        total = spot + futures + funds
        return {"as_of": cut, "spot": spot, "futures": futures, "funds": funds, "total": total,
                "cap": cap, "basis": basis, "remaining": max(0, cap-total),
                "soft_stop_pct": str(soft), "reference_risk_pct": str(risk * 100)}
    except (KeyError, ValueError, TypeError, ArithmeticError, sqlite3.Error):
        return unavailable


def _position_capacity_panel(p):
    row = current_position_capacity(p)
    if "reason" in row:
        return "<p class='source-line' id='current-position-capacity'>" + e(row["reason"]) + " No se deduce un saldo.</p>"
    basis = ("Derivado del freno diario blando y el riesgo por operación de referencia"
             if row["basis"] == "DERIVED" else "Tope explícito de la configuración")
    return ("<section id='current-position-capacity'><h4>Ocupación global PAPER · inventario actual del ledger</h4>"
            + definition_list(row, fields("as_of|Corte de consulta|datetime;spot|Spot abiertas|count;"
                "futures|Futuros activos|count;funds|FCI comprometidos o en tenencia/rescate|count;"
                "total|Posiciones registradas que ocupan cupo|count;cap|Tope técnico de emergencia configurado|count;"
                "remaining|Margen técnico respecto del inventario registrado|count"))
            + "<p class='source-line'>" + e(f"{basis}. Freno blando {row['soft_stop_pct']} %; "
                f"riesgo de referencia {row['reference_risk_pct']} %. ")
            + "Fuente: paper_positions, paper_future_positions, paper_family_lifecycle y sus eventos FCI, "
            "configuración PAPER común del release. Todas las monedas y familias. "
            "No acredita capacidad financiera ni autorización de otra posición; la admisión transaccional revalida sus guardas.</p></section>")


def sector_capacity_context(p):
    """Current configured sector rule and date-bounded observed BUY rejection counts.

    These are two different clocks: the current configuration is not claimed
    to have governed all earlier records. The gate projection uses the same
    existing session index as decision history; no new provider calls/scan of
    the full gate ledger. Count only matching native PAPER BUY decisions.
    """
    from ck_policy_gate_hf6 import active_policies, SECTOR_ENV, SECTOR_LIMIT_ENV

    row = {"reason": "Sin configuración sectorial acreditada del release.",
           "history_reason": "Sin inspección acreditada de los bloqueos sectoriales de hoy."}
    if not _paper_release_verified(p):
        return row
    try:
        if SECTOR_ENV in os.environ and SECTOR_LIMIT_ENV in os.environ:
            policy = active_policies()
            authority, limit = policy["sector_concentration"], policy["sector_limit"]
            if authority in {"BINDING", "OBSERVATION_ONLY", "ALERT_ONLY", "SHADOW"} and limit > 0:
                row.update(authority=authority, limit=limit, reason="")
        c = p.store.connection
        if not c.execute("""SELECT 1 FROM sqlite_master WHERE type='index' AND
                    tbl_name='trade_gate_evaluations' AND name='idx_gate_hold_session'""").fetchone():
            return row
        local = p.now.astimezone(TZ)
        start = utc_clock(datetime.combine(local.date(), datetime.min.time(), TZ))
        cut = utc_clock(p.now)
        # Julian bounds select today's index range; exact timestamps guard
        # SQLite's millisecond-rounded boundary. The unique join cannot multiply rows.
        codes = c.execute("""SELECT g.reason, COUNT(*) FROM trade_gate_evaluations g
              INDEXED BY idx_gate_hold_session JOIN paper_decisions d ON d.decision_key=g.decision_key
              WHERE g.final_result IN ('HOLD','BLOCKED') AND g.final_result='BLOCKED'
              AND julianday(g.evaluated_at) BETWEEN julianday(?) AND julianday(?)
              AND utc_clock(g.evaluated_at) BETWEEN ? AND ?
              AND d.source='PRODUCTION_PAPER' AND d.action='BUY'
              AND substr(g.reason,1,length('SECTOR_CONCENTRATION_LIMIT_'))='SECTOR_CONCENTRATION_LIMIT_'
              GROUP BY g.reason""", (start, cut, start, cut)).fetchall()
        groups = Counter()
        for code, n in codes:
            if _code(code) is None or type(n) is not int or n <= 0:
                return row
            sector = code.removeprefix("SECTOR_CONCENTRATION_LIMIT_").removesuffix("_BINDING")
            if not sector:
                return row
            groups[sector] += n
        row.update(session_date=local.date().isoformat(), as_of=cut,
                   blocks=dict(sorted(groups.items())), total_blocks=sum(groups.values()), history_reason="")
    except (KeyError, ValueError, TypeError, ArithmeticError, sqlite3.Error):
        pass
    return row


def _sector_capacity_panel(p):
    row = sector_capacity_context(p)
    parts = ["<section id='sector-position-capacity'><h4>Concentración sectorial PAPER · independiente del tope global</h4>"]
    if row["reason"]:
        parts.append("<p>" + e(row["reason"]) + "</p>")
    else:
        parts.append("<p>" + e(f"Límite configurado SPOT: {row['limit']} posiciones por sector · "
                    f"Autoridad de la política: {row['authority']}.") + " " +
                    ("Un sector puede bloquear una entrada aunque exista margen global. "
                     if row["authority"] == "BINDING" else "La política no tiene autoridad vinculante. ") +
                    "Futuros verifica subyacentes por moneda con la misma configuración. "
                    "Fuente: configuración común PAPER y guardas vigentes. No acredita ocupación actual por sector.</p>")
    if row["history_reason"]:
        parts.append("<p>" + e(row["history_reason"]) + "</p>")
    else:
        counts = " · ".join(f"{name.replace('_',' ')}: {n}" for name,n in row["blocks"].items())
        parts.append("<p class='source-line'>" + e(f"Fecha ART {row['session_date']} · hasta {clock_text(row['as_of'])} · "
                    f"Decisiones BUY PAPER con último resultado registrado BLOCKED por límite de concentración: {row['total_blocks']}. "
                    + (counts + ". " if counts else "")) +
                    "Fuente: trade_gate_evaluations vinculada a paper_decisions. No son posiciones simultáneas ni una prueba de aplicación histórica de la configuración actual.</p>")
    return "".join(parts) + "</section>"


def _last_position_capacity(p):
    """Show a bounded, release-bound admission receipt, never a live capacity proxy."""
    fields_required = {"id", "detail_json"}
    if not fields_required <= p.store.columns("trade_gate_evaluations"):
        return "Sin recibos de cupo de posiciones en el registro de admisión."
    # A gate's evaluated_at is the quote clock, not the broker's capacity clock.
    # Read only the newest 24 recorded gates and their bounded detail.
    rows = p.store.query("""SELECT CASE WHEN length(CAST(detail_json AS BLOB)) <= 32768
                            THEN detail_json END AS detail_json FROM trade_gate_evaluations
                            ORDER BY id DESC LIMIT 24""")
    sha, tree = (os.getenv(name, "") for name in ("POROTA_BUILD_SHA", "POROTA_CANDIDATE_TREE_SHA"))
    for row in rows:
        detail = json_object(row.get("detail_json"))
        kind = next((name for name in ("emergency_position_locked", "emergency_position_preview")
                     if name in detail), None)
        if kind is None:
            continue
        receipt = detail[kind]
        lineage = json_object(detail.get("performance_lineage"))
        if (not all(re.fullmatch(r"[0-9a-f]{40}", x) for x in (sha, tree))
                or lineage.get("source_status") != "FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"
                or (lineage.get("git_sha"), lineage.get("candidate_tree_sha")) != (sha, tree)):
            return "El recibo de cupo de posiciones no acredita la versión instalada."
        if not isinstance(receipt, dict):
            return "El recibo de cupo de posiciones tiene un formato inválido."
        spot, futures, funds, total, cap = (receipt.get(k) for k in ("spot", "futures", "funds", "total", "cap"))
        if (any(type(n) is not int or n < 0 for n in (spot, futures, funds, total, cap))
                or cap < 1 or spot + futures + funds != total or age(receipt.get("as_of"), p.now) is None):
            return "El recibo de cupo de posiciones no concilia cantidades o reloj."
        scope = ("control transaccional" if kind == "emergency_position_locked" else "control preliminar")
        return (f"Último recibo SPOT/FUTUROS en el registro de admisión · {scope} · "
                f"{clock_text(receipt['as_of'])} · {total}/{cap} posiciones antes del intento "
                f"(Spot {spot}, Futuros {futures}, FCI {funds}) · margen técnico de ese control "
                f"{max(0, cap-total)}. No acredita el cupo disponible ahora ni una compra autorizada.")
    return "Sin recibo de cupo de posiciones de esta versión en los últimos 24 controles de admisión."


def capacity_panel(p):
    if getattr(p, "market_provider", None) != "IOL_REST":
        return ""
    page = capacity_by_family(p)
    return ("<section class='panel' id='paper-capacity'><h2>Cobertura PAPER por motor y familia</h2>"
            "<div class='metric-grid'>" + admission_card(p.now) + "</div>"
            "<p class='source-line'>" + e(operator_text(page.reason)) + " El corte reúne todas las monedas. "
            "Equity Spot, renta fija y opciones comparten las lecturas del escáner IOL. "
            "Scalping publica su lote por separado. Futuros, cauciones y fondos tienen circuitos propios. "
            "La tabla operativa PAPER muestra la prioridad de lectura que comparten Equity Spot y Scalping. "
            "Un cupo prioritario de cero permite que PAPER continúe su selección habitual. "
            "En los lotes parciales sólo cuentan los pares verificados. "
            "Los pares frescos acreditan negocio y libro. La selección incluye la gestión de posiciones abiertas, "
            "que pueden quedar fuera del universo elegible del catálogo. Cada entrada exige admisión de rueda y controles por instrumento.</p>"
            "<section><h3>Tres límites distintos</h3>"
            "<p><strong>Lecturas:</strong> cantidad de variantes que puede atender el lote financiado; "
            "la prioridad de observación PAPER no limita por sí sola las compras PAPER.</p>"
            "<p><strong>Posiciones:</strong> límite técnico de emergencia de la cartera PAPER; "
            "no se deduce de los pares frescos ni de las posiciones visibles en una sola familia. "
            "<a href='/en-vivo/posiciones'>Consultar posiciones PAPER</a>.</p>"
            + _position_capacity_panel(p) + _sector_capacity_panel(p)
            + "<p class='source-line'>Fuente: trade_gate_evaluations · " + e(_last_position_capacity(p)) + "</p>"
            "<p><strong>Riesgo y capital:</strong> exposición, caja comprometida y presupuesto de pérdida por moneda. "
            "Tener lecturas o posiciones disponibles no acredita capacidad financiera. "
            "<a href='/riesgo/limites'>Consultar límites financieros</a> · "
            "<a href='/riesgo/exposicion'>Consultar exposición</a>.</p></section>"
            + _three_cycles(p) + "".join(_details(row) for row in page.rows)
            + "<nav class='pager' aria-label='Evidencia por motor'>"
            "<a class='button' href='/universo/coverage?channel=claves'>Admisión por instrumento</a>"
            "<a class='button' href='/trading/scalping'>Lote de Scalping</a>"
            "<a class='button' href='/universo/familias?family_view=motores'>Resultados SHADOW por familia</a></nav></section>")

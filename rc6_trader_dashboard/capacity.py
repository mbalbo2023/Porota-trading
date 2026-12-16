"""Read-only PAPER coverage. The two SHADOW selection plans keep their own table."""
from collections import Counter
import os
import re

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
from .projection import Page, age, freshness, json_object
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
        status += (f" Señal SHADOW bajo veto de salida · favorables {buys}, en espera {holds}, "
                   f"sin verificar {unknown}. De las favorables, {sector} con límite sectorial. "
                   "Sin permiso de compra ni turnos adicionales.")
    repeated = _count(turns, "EXIT_SHADOW_REOBSERVED")
    native = _count(turns, "NATIVE_BUY")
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
            values = {key: _count(scan.get(key), family) for key in ("eligible", "selected", "reads_started", "fresh_pairs")}
            labels = {"eligible": "Universo", "selected": "Selección", "reads_started": "Lecturas iniciadas",
                      "fresh_pairs": "Pares frescos"}
            measured = [f"{labels[key]} {n}" for key, n in values.items() if n is not None]
            origin = "universe_cycle_metrics · paper_family_scan"
            row.update(resource="Escáner IOL compartido", measurement=" · ".join(measured) or "Sin medición vigente",
                       origin=origin + (" · " + clock_text(cycle["finished_at"]) if scan else " · " + note))
            row["turns"], row["admission"] = _turns(scan, family, values)
            if family in causes:
                reasons = []
                for codes, count in causes[family].most_common(3):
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
        extra += fields("causes|Principales motivos del corte (hasta tres)")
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
                                    + funding + " / ".join(detail)) + "</p>")
    return ("<section><h3>Últimos tres ciclos · consumo por motor y familia</h3>"
            "<p>El denominador es el límite del lote de lectura. Cada motor tiene su propio reloj. "
            "Una evaluación puede terminar en espera.</p>" + "".join(parts) + "</section>")


def capacity_panel(p):
    if getattr(p, "market_provider", None) != "IOL_REST":
        return ""
    page = capacity_by_family(p)
    return ("<section class='panel' id='paper-capacity'><h2>Cobertura PAPER por motor y familia</h2>"
            "<div class='metric-grid'>" + admission_card(p.now) + "</div>"
            "<p class='source-line'>" + e(operator_text(page.reason)) + " El corte reúne todas las monedas. "
            "Equity Spot, renta fija y opciones comparten las lecturas del escáner IOL. "
            "Scalping publica su lote por separado. Futuros, cauciones y fondos tienen circuitos propios. "
            "La tabla SHADOW muestra la prioridad de lectura que comparten Equity Spot y Scalping. "
            "Un cupo prioritario de cero permite que PAPER continúe su selección habitual. "
            "En los lotes parciales sólo cuentan los pares verificados. "
            "Los pares frescos acreditan negocio y libro. Cada entrada exige admisión de rueda y controles por instrumento.</p>"
            + _three_cycles(p) + "".join(_details(row) for row in page.rows)
            + "<nav class='pager' aria-label='Evidencia por motor'>"
            "<a class='button' href='/universo/coverage?channel=claves'>Admisión por instrumento</a>"
            "<a class='button' href='/trading/scalping'>Lote de Scalping</a>"
            "<a class='button' href='/universo/familias?family_view=motores'>Resultados SHADOW por familia</a></nav></section>")

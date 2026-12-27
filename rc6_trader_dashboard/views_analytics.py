"""Economics, samples, factual exits and explicitly limited experiments."""
from datetime import date
import re
from urllib.parse import urlencode
from bs_instrument_contracts import CASH_CURRENCIES, FAMILIES
from cg_paper_workspace import artifact_root
from dg_dashboard_daily_result_ux_hf6 import public_report_row
from rc6_action4_audit import published_audit_is_safe
from .components import (PAGE_REASONS, Field, definition_list, fields, metric, notice, e, clock,
                         clock_text, sanitized, table, unverified, value_html)
from .datasets import shadow_rows
from .view_common import render_table, PERFORMANCE, CLOSE_DETAIL, committed_funnel
from .projection import POSITION_FILTERS, TZ


ANALYTICS_FIELDS = {"q": "Ticker", "family": "Familia", "currency": "Moneda",
                    "market": "Mercado", "strategy": "Versión del motor", "settlement": "Liquidación"}
PERIOD_PERFORMANCE = fields("as_of|Último cierre ART|datetime;currency|Moneda;family|Familia;strategy|Versión del motor;"
                            "sample_size|Cierres|count;net_pnl|PnL neto|money;costs|Costos|money;win_rate|Win rate|percent")
PERIOD_DETAIL = fields("gross_pnl|PnL bruto|money;wins|Ganadoras|count;losses|Perdedoras|count;expectancy|Promedio neto por cierre PAPER (histórico)|money;"
                       "profit_factor|Profit factor|number;avg_win|Ganancia media|money;avg_loss|Pérdida media|money;"
                       "drawdown|Drawdown realizado|money;holding_time|Duración media (s)|number;"
                       "exit_reasons|Motivos de salida;first_opened_at|Primera apertura|datetime")
PERIOD_CLOSES = fields("symbol|Instrumento;reason|Motivo de salida;closed_at|Cierre ART|datetime;"
                       "sale_summary|Ventas parciales;net_pnl|PnL neto|money")
SIGNAL_DETAIL = fields("currency|Moneda;cohort_identity|Identidad exacta;cohort|Variante de cohorte;regime|Régimen;horizon_seconds|Horizonte (s)|number;"
                       "candidate_labels|Candidatas medidas bruto|count;candidate_hit_rate_gross_pct|Positivas bruto de candidatas|percent;"
                       "net_candidate_labels|Candidatas con neto modelado|count;candidate_hit_rate_modeled_net_pct|Positivas neto modelado de candidatas|percent;"
                       "distinct_native_market_inputs|Entradas de mercado distintas|count;path_censored_observations|Trayectorias censuradas|count;"
                       "entry_hour_art|Hora de entrada ART;native_strategy_version|Versión nativa;"
                       "registry_version|Huella del registro;generation_id|Generación;cut_state|Estado de la evidencia;"
                       "depth|Profundidad;entry_authority|Autoridad de entrada")
LEARNING_URL = "/analitica/contrafactuales"
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio",
          "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def _period_controls(p, path):
    today = p.now.astimezone(TZ).date().isoformat()
    dates = "".join(f"<label>{label}<input type='date' name='{key}' max='{today}' value='{e(p.filters.get(key, ''))}'>"
                    "</label>" for key, label in (("desde", "Desde ART"), ("hasta", "Hasta ART")))
    fields_html = []
    for key in POSITION_FILTERS:
        value = p.filters.get(key) or ""
        choices = {"family": sorted(FAMILIES), "currency": sorted(CASH_CURRENCIES)}.get(key)
        if choices is not None:
            if value and value not in choices:
                choices.append(value)
            options = "".join(f"<option value='{e(option)}'{' selected' if value == option else ''}>"
                              f"{e(option or 'Todas')}</option>" for option in ("", *choices))
            control = f"<select name='{key}'>{options}</select>"
        else:
            control = f"<input type='text' name='{key}' maxlength='80' value='{e(value)}'>"
        fields_html.append(f"<label>{ANALYTICS_FIELDS[key]}{control}</label>")
    return (f"<form method='get' action='{path}' class='panel filters' aria-label='Período y filtros de cierres'>"
            + dates + "".join(fields_html) + "<div class='header-actions'>"
            "<button class='button primary' type='submit'>Aplicar período y filtros</button>"
            f"<a class='button' href='{path}'>Restablecer filtros</a></div></form>")


def _period_close_view(p, *, performance=False):
    path = "/analitica" if performance else "/analitica/salidas"
    period, reason = p.analytics_period(default_latest=performance)
    if period:
        start, end = period
        p.filters.update(desde=start.isoformat(), hasta=end.isoformat())
    controls = _period_controls(p, path)
    if reason:
        return controls + notice(reason)
    filters = {key: p.filters[key] for key in ("desde", "hasta", *POSITION_FILTERS) if p.filters.get(key)}
    scope = (notice(f"Período ART · {start:%d/%m/%Y} al {end:%d/%m/%Y}")
             if period else notice("Historial de cierres PAPER · Todas las fechas publicadas"))
    scope += notice("Cada fila se redondea al mostrarla. Performance suma el neto con la precisión del registro "
                    "y redondea el total por moneda. La suma de filas visibles puede diferir por centavos.")
    if not performance:
        back = (f"<p><a class='button' href='/analitica?{e(urlencode(filters))}'>Ver Performance de este período</a></p>"
                if period else "")
        page = p.positions(closed=True, period=period)
        return controls + scope + back + table(
            page, "Salidas factuales PAPER", PERIOD_CLOSES, CLOSE_DETAIL, path=path,
            filters=filters, keep_columns=True)
    summary = p.performance(period=period, by_currency=True)
    cards = []
    for row in summary.rows:
        currency = row["currency"]
        subtitle = f"{row['wins']} ganadoras de {row['sample_size']} cierres PAPER"
        cards.append(f"<section class='panel'><h2>Totales del período · {e(currency or 'Moneda sin acreditar')}</h2>"
                     "<div class='metric-grid'>"
                     + metric("Resultado neto", row["net_pnl"], kind="money", currency=currency, result=True)
                     + metric("Win rate", row["win_rate"], subtitle, kind="percent",
                              reason="Hay posiciones sin un PnL neto válido para calcular el win rate.")
                     + metric("Costos", row["costs"], kind="money", currency=currency)
                     + metric("Último cierre", clock(row["as_of"], include_year=True), "Hora argentina")
                     + "</div></section>")
    exits = (f"<p><a class='button primary' href='/analitica/salidas?{e(urlencode(filters))}'>"
             "Ver salidas de este período</a></p>")
    note = notice("Fuente PAPER: paper_positions. Una posición cerrada incluye sus ventas parciales. "
                  "Los montos se agrupan por moneda. El win rate cuenta cierres netos positivos sobre todos los cierres, incluidos los empates. "
                  "El agregado por familia y versión del motor incluye todos los resultados, también los de pruebas de liquidez. "
                  "No es una medición de ventaja económica por objetivo de estrategia. El promedio neto por cierre es histórico, no un pronóstico.")
    page = p.performance(period=period)
    cauciones = p.caucion_performance(period)
    specialized = ""
    if cauciones is not None:
        if cauciones.rows:
            money_fields = fields("sample_size|Cauciones liquidadas|count;net_pnl|Interés neto|money;"
                                  "costs|Costos|money;as_of|Última liquidación ART|datetime;"
                                  "cost_scopes|Alcance de los costos")
            specialized = "".join(f"<h3>Cauciones PAPER liquidadas · {e(row['currency'])}</h3>" + definition_list(row, money_fields)
                                  for row in cauciones.rows)
        else:
            message = ("Sin cauciones PAPER liquidadas en este período." if cauciones.state == "AVAILABLE" else
                       cauciones.reason)
            specialized = notice(message) if cauciones.state == "AVAILABLE" else unverified(message, inline=True)
        specialized += "<p class='source-line'>Fuente: paper_cauciones · liquidación registrada y recibos de costos PAPER.</p>"
    links = ("<section class='panel'><h2>Fuentes especializadas</h2>" + specialized
             + "<div class='header-actions'><a class='button' href='/trading/cauciones'>Consultar ledger PAPER de cauciones</a>"
             "<a class='button' href='/trading?family_view=motores'>Consultar resultados SHADOW por familia</a></div></section>")
    return controls + scope + exits + "".join(cards) + note + table(
        page, "Performance por fecha ART", PERIOD_PERFORMANCE, PERIOD_DETAIL, path=path,
        filters=filters, aggregate=True, keep_columns=True) + links


def _public_text(value):
    text = str(value or "")[:500]
    return "[REDACTED] sensitive detail" if re.search(
        r"(?i)(token|secret|password|authorization|bearer|cookie|api[_-]?key|cbu|cuit)", text
    ) else str(sanitized(text))


def _session_selector(label, selected, latest=None, *, action="", filters=None):
    maximum = f" max='{e(latest)}'" if latest else ""
    target = f" action='{e(action)}'" if action else ""
    hidden = "".join(f"<input type='hidden' name='{e(key)}' value='{e(value)}'>" for key, value in (filters or {}).items())
    return (f"<form method='get'{target} class='header-actions'>{hidden}"
            f"<label>{e(label)} <input type='date' name='rueda' value='{e(selected)}'{maximum}></label>"
            " <button class='button' type='submit'>Consultar rueda</button></form>")


def _action4_card(p, *, publication=None, download=True):
    """Show the already published PAPER audit; page views never run the job."""
    payload, state = publication if publication is not None else p.bounded_file(
        "reports/rc6_action4_auditoria_latest.json", root=artifact_root(p.store.path))
    if state != "AVAILABLE":
        return notice("Action 4 · " + PAGE_REASONS.get(state, state))
    if not published_audit_is_safe(payload):
        return notice("Action 4 · El recibo publicado no cumple el contrato de seguridad PAPER de la auditoría.")
    window = payload.get("window") if isinstance(payload.get("window"), dict) else {}
    origin = payload.get("origin") if isinstance(payload.get("origin"), dict) else {}
    separation = payload.get("separation") if isinstance(payload.get("separation"), dict) else {}
    rows = "".join(f"<dt>{e(label)}</dt><dd>{value_html({'v': value}, Field('v', label))}</dd>"
                   for label, value in (("Desde", window.get("from_local")),
                                        ("Hasta", window.get("to_local")),
                                        ("Generado UTC", payload.get("generated_at_utc")),
                                        ("Run", origin.get("run_id")),
                                        ("Commit", origin.get("commit")),
                                        ("Cierres PAPER", separation.get("executed_closed")),
                                        ("Aperturas simuladas", separation.get("opened_simulated")),
                                        ("Decisiones finales HOLD o BLOCKED", separation.get("hold"))))
    daily = payload.get("dashboard_daily_report")
    daily = daily if isinstance(daily, dict) else {}
    verified_day = (payload.get("status") == "PAPER_READ_ONLY" and
                    daily.get("scope") == "ALL_CONTRACT_FAMILIES_PAPER" and
                    daily.get("closure_state") == "POSTCLOSE_VERIFIED" and
                    (payload.get("safety") or {}).get("observer_session_state") == "MARKET_CLOSED" and
                    daily.get("periodo") == str(window.get("from_local") or "")[:10])
    lessons = daily.get("lessons") if verified_day else None
    lessons = lessons if isinstance(lessons, list) else []
    lesson_rows = "".join("<li>" + e(_public_text(item)) + "</li>" for item in lessons[:8]
                          if isinstance(item, str) and item.strip())
    lesson_panel = ("<h3>Lecciones del cierre · " + e(daily["periodo"]) + "</h3>"
                    "<p class='muted'>Resumen descriptivo del recibo diario; no acredita ventaja ni la rueda actual.</p>"
                    "<ul>" + lesson_rows + "</ul>") if lesson_rows else (
                    "<p class='muted'>El recibo de cierre no incluye lecciones para esta rueda.</p>" if verified_day else
                    "<p class='muted'>Falta un recibo PAPER con cierre MARKET_CLOSED y fecha de la rueda.</p>")
    return ("<section class='panel'><h2>Action 4 · auditoría publicada</h2>"
            "<p class='muted'>Recibo histórico PAPER; su fecha no certifica la rueda actual.</p>"
            f"<dl class='facts'>{rows}</dl>" + lesson_panel +
            ("<a class='text-link' href='/api/reports/action4'>Descargar auditoría JSON autenticada</a>" if download else "") + "</section>")


def _profile_decisions_panel(page, filters=None):
    from rc6_shadow_profiles import SIGNAL_BASIS

    for row in page.rows:
        native = row.get("native_profile") or {}
        factual = row.get("factual_decision")
        row["variant"] = " · ".join(_public_text(row[key]) for key in
                                    ("symbol", "family", "market", "currency", "settlement") if row.get(key))
        for key in ("conservative", "aggressive", "balanced"):
            state = row.get(key + "_state")
            action = row.get(key) if state == "VERIFIED" else None
            row[key + "_display"] = ("Consideraría abrir" if action == "CANDIDATE_OPEN" else action or
                                     ("Sin evaluación independiente" if key == "conservative" else "Sin evaluación acreditada"))
            reason = row.get(key + "_reason")
            row[key + "_reason"] = (_public_text(reason) if reason and reason != "LEGACY_FACTUAL_REFERENCE_NOT_EVALUATED"
                                    else "El perfil legado copiaba la decisión factual." if key == "conservative" and not action
                                    else "El recibo no publicó un motivo para este perfil.")
            if native.get("comparison_basis") == SIGNAL_BASIS:
                row[key + "_comparison"] = {
                    "WOULD_WARN": "Difiere de la señal observada",
                    "WOULD_REJECT": "Coincide en esperar",
                    "WOULD_CONFIRM": "Coincide en considerar la entrada",
                }.get(row.get(key + "_outcome"), "Sin señal comparable")
            else:
                row[key + "_comparison"] = "Sin comparación independiente con la señal original"
        row["profile_origin"] = ("Al momento de decidir · " + _public_text(native.get("strategy_id"))
                                 if native else "Publicación histórica sin recibo al momento de decidir")
        row["observed_signal"] = _public_text(native.get("observed_action")) or "Sin señal registrada"
        row["entry_veto"] = " · ".join(dict.fromkeys(
            _public_text(native[k]) for k in ("scanner_veto", "first_veto", "signal_veto", "fixed_veto")
            if native.get(k))) or "Sin veto registrado"
        row["signal_at"] = native.get("signal_at")
        row["motor_result"] = factual
        if native.get("strategy_id") == "SCALPING_BASELINE":
            row["motor_result"] = "Scalping · " + row["observed_signal"]
        elif native.get("observed_action") == "BUY" and factual == "HOLD":
            row["motor_result"] = "HOLD · señal BUY observada"
        followup = row.get("paper_followup") or {}
        row["paper_status"] = {
            "PAPER_CLOSED": "Cierre PAPER conciliado con los fills",
            "PAPER_OPEN_AT_CUT": "Posición PAPER abierta al corte",
            "PAPER_BLOCKED": "Admisión PAPER rechazada · " + _public_text(followup.get("reason")),
            "SCALPING_PROMOTION_RECORDED": (
                "Cupo de posiciones de Scalping completo" if followup.get("reason") == "SCALPING_POSITION_LIMIT"
                else "Resultado de admisión informado por el ciclo de Scalping") + " · " + _public_text(followup.get("reason")),
            "PAPER_ADMISSION_UNVERIFIED": "Falta acreditar la admisión PAPER",
            "PAPER_LEDGER_UNVERIFIED": "Posición o fills sin conciliar",
        }.get(followup.get("state")) or (
            "Se registró la apertura PAPER. Falta la conciliación del cierre." if factual == "OPENED_SIMULATED" else
            "Señal candidata. La admisión PAPER se registra por separado." if native.get("observed_action") == "BUY_CANDIDATE" else
            "Sin entrada PAPER en esta decisión" if factual in ("BLOCKED", "HOLD") or native.get("observed_action") == "HOLD"
            else "Sin información de ejecución")
        row["paper_reference"] = _public_text(followup.get("paper_id")) or "Sin posición conciliada"
        row["followup_hash"] = _public_text(followup.get("cycle_sha256") or followup.get("admission_sha256")) or "Sin recibo vinculado"
        row["followup_at"] = followup.get("as_of")
        row["net_result"] = (
            _public_text(str(followup.get("net_pnl"))) + " " + _public_text(followup.get("currency"))
            + " · " + _public_text(followup.get("close_reason")) if followup.get("state") == "PAPER_CLOSED"
            else "Sin cierre PAPER conciliado al corte")
        row["factual_reason"] = _public_text(row.get("factual_reason"))
        row["balanced_display_reason"] = "El recibo de esta decisión carece de una evaluación del perfil balanceado."
    columns = fields("variant|Variante;as_of|Decisión ART|datetime;motor_result|Motor actual;"
                     "aggressive_display|Agresivo;conservative_display|Conservador")
    details = fields("profile_origin|Origen de la comparación;evidence_at|Captura ART|datetime;signal_at|Señal ART|datetime;"
                     "observed_signal|Señal observada;entry_veto|Veto de entrada;factual_decision|Resultado del motor;"
                     "paper_status|Admisión y cierre PAPER;paper_reference|Posición PAPER;net_result|Neto de la posición PAPER;"
                     "followup_at|Corte del seguimiento ART|datetime;followup_hash|Huella de la admisión o del ciclo;"
                     "decision_key|Clave de decisión;source_hash|Huella de la evidencia congelada;"
                     "factual_state|Estado del motor;factual_reason|Motivo del motor;"
                     "aggressive_comparison|Agresivo frente a la señal;aggressive_policy|Política agresiva;aggressive_reason|Motivo del perfil agresivo;"
                     "aggressive_evidence|Evidencia agresiva;"
                     "conservative_comparison|Conservador frente a la señal;conservative_policy|Política conservadora;conservative_reason|Motivo del perfil conservador;"
                     "conservative_evidence|Evidencia conservadora;"
                     "balanced_display|Balanceado;balanced_comparison|Balanceado frente a la señal;balanced_reason|Motivo del perfil balanceado;"
                     "entry_authority|Autoridad de entrada")
    note = notice("Motor actual muestra la decisión PAPER registrada. Agresivo y Conservador comparan criterios SHADOW sobre esa decisión. "
                  "«Consideraría abrir» describe un criterio y no acredita un fill. "
                  "El neto corresponde sólo a la posición PAPER. Los perfiles carecen de ejecución y rendimiento propios. "
                  "Los perfiles comparan puntaje, spread en puntos básicos y cantidad de confirmaciones. "
                  "Los vetos del scanner y de admisión PAPER siguen vigentes.")
    for strategy, label in (("SPOT_MOMENTUM_BASELINE", "Spot"), ("SCALPING_BASELINE", "Scalping")):
        rows = [r for r in page.rows if (r.get("native_profile") or {}).get("strategy_id") == strategy]
        if rows:
            observed = [r["native_profile"].get("observed_action") for r in rows]
            signals = sum(x in ("BUY", "BUY_CANDIDATE") for x in observed)
            counts = []
            for key, name in (("aggressive", "agresivo"), ("balanced", "balanceado"), ("conservative", "conservador")):
                verified = [r for r in rows if r.get(key + "_state") == "VERIFIED"]
                candidates = sum(r.get(key) == "CANDIDATE_OPEN" for r in verified)
                counts.append(f"{name} {candidates}/{len(verified)}" if verified else f"{name} sin evaluación")
            note += notice(f"{label} en esta página · {signals} señales de compra · {observed.count('HOLD')} HOLD · "
                           f"{observed.count(None)} sin señal. Candidatas por perfil sobre evaluaciones válidas · "
                           + " · ".join(counts))
    return note + table(page, "Comparación por decisión", columns, details, path=LEARNING_URL, filters=filters,
                        identity=False, evidence=False, keep_columns=True,
                        detail_label=lambda row, i: f"Ver evidencia {row.get('symbol') or 'de decisión'} · {i}")


def _return_card_values(row, *, cumulative=False):
    results = (
        ("return_pct", "Retorno neto de cartera PAPER ARS", "percent", "return_reason"),
        ("ipc_pct", "IPC nacional INDEC", "percent", "ipc_reason"),
        ("rem_pct", "Estimación REM BCRA", "percent", "rem_reason"),
        ("real_return_pct", "Retorno real con IPC", "percent", "real_return_reason"),
        ("rem_real_pct", "Retorno real estimado con REM", "percent", "rem_real_reason"),
        ("win_rate", "Win rate", "percent", "close_reason"),
        ("net_pnl", "PnL neto de cierres", "money", "close_reason"),
        ("costs", "Costos de cierres", "money", "close_reason"),
        ("expectancy", "Promedio neto por cierre PAPER (histórico)", "money", "close_reason"),
        ("drawdown_pct", "Drawdown de cartera", "percent", "drawdown_reason"),
    )
    values = {**row, "currency": "ARS"}
    if cumulative:
        results = tuple(result for result in results if result[0] in {"return_pct", "ipc_pct", "real_return_pct", "win_rate"})
    parts = []
    for key, label, kind, reason_key in results:
        value = values.get(key)
        if value is None:
            reason = values.get(reason_key)
            if key == "ipc_pct" and values.get("ipc_release_at"):
                reason = "Publicación prevista para " + clock(values["ipc_release_at"], include_year=True) + "."
            shown = unverified("No disponible. " + (str(reason) if reason else "Falta evidencia comparable para el período."))
            if key == "win_rate" and values.get("sample_size") == 0:
                shown = "Sin muestra"
        else:
            shown = value_html(values, Field(key, label, kind))
        if key == "win_rate" and values.get("wins") is not None and values.get("sample_size"):
            shown += " · " + e(f"{values['wins']} de {values['sample_size']} cierres")
        parts.append(f"<div><dt>{e(label)}</dt><dd>{shown}</dd></div>")
    return "<dl class='facts'>" + "".join(parts) + "</dl>"


def _monthly_returns(p):
    from .monthly_performance import monthly_rows

    rows, evidence = monthly_rows(p)
    cards = []
    for row in rows:
        month = date.fromisoformat(row["month"] + "-01")
        label = f"{MONTHS[month.month - 1].capitalize()} {month.year}"
        if row["period_state"] == "AWAITING_FINAL_CUT":
            coverage = "Pendiente del corte final del mes"
        elif row["period_state"] == "PARTIAL":
            coverage = "Mes en curso"
        else:
            coverage = "Mes completo"
        if row.get("as_of"):
            coverage += " · corte del " + clock(row["as_of"], include_year=True)
        detail = fields("baseline_at|Valuación inicial|datetime;closing_at|Valuación final|datetime;"
                        "return_method|Método de retorno;return_state|Evidencia de patrimonio;"
                        "rem_version|Edición REM;rem_released_on|Fecha oficial de publicación REM;"
                        "rem_known_at|REM utilizable desde|datetime;rem_source|Fuente REM;"
                        "rem_open_pct|Estimación REM disponible al inicio|percent;rem_open_version|Edición REM al inicio;"
                        "ipc_version|Versión IPC;ipc_known_at|Publicación IPC|datetime;ipc_source|Fuente IPC;"
                        "close_state|Evidencia de cierres")
        cards.append(f"<article class='panel'><h3>{e(label)}</h3><p class='muted'>{e(coverage)}</p>"
                     + _return_card_values(row)
                     + f"<details><summary>Ver evidencia de {e(label)}</summary>"
                     + definition_list(row, detail) + "</details></article>")
    cumulative = evidence.get("cumulative")
    aggregate = ("<section class='panel'><h3>Acumulado desde noviembre de 2026</h3>"
                 "<p>Retornos enlazados para meses completos. Win rate sobre los cierres de la cohorte acumulada.</p>"
                 + _return_card_values(cumulative, cumulative=True) + "</section>") if cumulative else ""
    selector = (f"<form class='header-actions' method='get' action='{LEARNING_URL}'>"
                "<input type='hidden' name='channel' value='rendimiento'>"
                "<label>Mes de rendimiento "
                f"<input type='month' name='mes' min='2026-11' max='{p.now.astimezone(TZ):%Y-%m}' value='{e(p.filters.get('mes', ''))}'>"
                "</label><button class='button' type='submit'>Consultar mes</button>"
                f"<a class='button' href='{LEARNING_URL}?channel=rendimiento'>Ver todos los meses</a></form>")
    source = f"<p class='source-line'>{e(evidence.get('source') or 'Publicación mensual de cierre PAPER ARS')}</p>"
    empty = notice(evidence.get("reason") or "Sin publicación verificable para el mes consultado.") if not cards else ""
    return ("<section><h2>Rendimiento real</h2>"
            "<p>Retorno neto de la cartera PAPER en pesos frente a la inflación del mismo período. "
            "Aquí real significa ajustado por inflación, no operaciones con dinero real. El REM del BCRA publica estimaciones y el IPC del INDEC publica la medición observada.</p>"
            + selector + empty + "".join(cards) + aggregate + source + "</section>")


def render(p, destination, tab):
    if tab=='anual':
        from .annual import render
        return render(p,destination,tab)
    if tab=='contrafactuales':
        from . import counterfactuals as cf
        selected = p.filters.get("channel", "resultados")
        current_decisions = cf.current_profiles(p) if selected == "momento" else None
        show_receipts = selected in {"receipts", "receipt-history"}
        show_returns = selected == "rendimiento"
        receipts_url = LEARNING_URL + "?channel=receipts"
        labels = {
            "resultados": ("Ver resultados de los perfiles" if current_decisions is not None and
                           not current_decisions.rows else "Contrafácticos"),
            "profiles": "Decisiones del cierre",
            "momento": "Al momento de decidir", "gates": "Controles de entrada",
            "exits": "Alternativas de salida", "rendimiento": "Rendimiento real",
            "receipts": "Recibos M0 a M11",
        }
        if selected not in {*labels, "receipt-history", "comparaciones"}:
            selected = "resultados"
        active = "receipts" if show_receipts else "profiles" if selected == "comparaciones" else selected
        if active == "resultados" and (p.filters.get("revision") or p.filters.get("rules")):
            active = selected = "profiles"
        tabs = []
        for key, label in labels.items():
            query = {} if key == "resultados" else {"channel": key}
            if key in ("profiles", "resultados"):
                query.update({k:p.filters[k] for k in ("rueda","q","family","market","currency","settlement","strategy")
                              if p.filters.get(k)})
            url = LEARNING_URL + ("?" + urlencode(query) if query else "")
            current = " aria-current='page'" if active == key else ""
            tabs.append(f"<a class='button' href='{e(url)}'{current}>{e(label)}</a>")
        learning_nav = ("<nav class='header-actions' aria-label='Aprendizaje'>" + "".join(tabs) + "</nav>")
        if show_receipts:
            from .views_validation import render_receipts
            return learning_nav + render_receipts(
                p, activity_url=receipts_url, campaign_url=LEARNING_URL + "?channel=receipt-history",
                campaign=selected == "receipt-history")
        if show_returns:
            return learning_nav + _monthly_returns(p)

        links = learning_nav
        note = notice("Evidencia histórica SHADOW. La muestra conserva la fecha de observación y la procedencia de la comparación.")
        if selected == "resultados" and not (p.filters.get("revision") or p.filters.get("rules")):
            from .outcomes import comparison
            published = comparison(p)
            if published:
                return links + published
            if p.filters.get("engine"):
                return links + notice("Sin cierre publicado para el motor y la rueda elegidos.")
            links += notice("No hay una reconstrucción publicada para este corte. Se muestran los recibos originales de aprendizaje.")
        if selected == "momento":
            page = current_decisions
            return (links + notice("Hoy en ART · Los perfiles usan los datos disponibles al decidir. "
                                   "La señal observada, el veto de apertura y los umbrales de cada perfil figuran en el detalle. "
                                   "El total cuenta capturas, incluidas las auxiliares.")
                    + (notice(page.reason) if page.rows and page.reason else "")
                    + _profile_decisions_panel(page, {"channel": "momento"}))
        if selected=='gates':
            page=cf.gates(p)
            return links+note+render_table(p,destination,tab,page,labels['gates'],
                fields('policy|Gate;currency|Moneda;family|Familia;evaluated|Evaluaciones|number;would_block|Would block|number;outcome_closed|Cierres comparables|number'),
                fields('market|Mercado;settlement|Liquidación;would_allow|Would allow|number;outcome_pending|Sin resultado comparable|number;unlinked|Sin ID PAPER|number;open_cases|Posiciones abiertas|number;unmeasured|Sin conciliación suficiente|number;losses_avoided|Pérdidas evitables observadas|number;gains_removed|Ganancias eliminadas observadas|number;actual_paper_pnl|Subtotal PAPER de cierres|money;counterfactual_if_bound|Modelo si gate BINDING|money;automatic_promotion|Promoción automática;as_of|Evaluación más reciente|time'),
                aggregate=True, note="Cada gate cuenta una vez por posición. Los subtotales por moneda incluyen sólo cierres comparables. "
                "No modelan reinversión, fills alternativos ni una cartera ejecutable.")
        if selected=='exits':
            page=cf.exits(p)
            return links+note+render_table(p,destination,tab,page,labels['exits'],
                fields('symbol|Ticker;currency|Moneda;policy|Política SHADOW;state|Comparabilidad|status;modeled_net|Neto modelado comparable|money'),
                fields('family|Familia;market|Mercado;settlement|Liquidación;paper_id|Entrada factual;opened_at|Entrada|time;registered_at|Registro|time;as_of|Cut histórico|time;coverage|Cobertura de trayectoria;path_observations|Muestras|number;reason|Límite de comparabilidad;entry_evidence_sha256|Hash entrada;path_sha256|Hash trayectoria;comparison_basis|Base de comparación;economic_edge_validated|Edge validado'),
                note='Replay de la misma entrada factual; no se ejecuta ningún replay en la petición web. Caminos censurados/no comparables no publican neto como resultado completo.')
        if selected == "comparaciones":
            page, _ = cf.profiles(p)
            return links + render_table(
                p, destination, tab, page, "Comparaciones históricas publicadas",
                fields("symbol|Ticker;profile|Perfil SHADOW;original_decision|Decisión factual;evidence_at|Fecha de evidencia|datetime;outcome|Comparación|status;currency|Moneda"),
                fields("family|Familia;market|Mercado;settlement|Liquidación;candidate_id|Evidence ID;compared_at|Comparación|time;reason|Límite / fundamento;entry_authority|Autoridad de entrada"),
                note="La publicación histórica por perfil aporta resultados de comparación. Falta la clave necesaria para agruparlos por decisión.")
        decisions = cf.profile_decisions(p)
        if selected == "profiles":
            links += notice("Decisiones registradas al cierre, incluidas las que carecen de resultado comparable. "
                            "El saldo por perfil se consulta en Contrafácticos.")
        session = p.filters.get("rueda") or getattr(decisions, "learning_session", None)
        lookups = {k: v for k, v in p.filters.items() if k in POSITION_FILTERS and v}
        if selected == "profiles":
            lookups["channel"] = "profiles"
        selector = _session_selector("Rueda de aprendizaje (ART)", session or "", p.now.astimezone(TZ).date(),
                                     action=LEARNING_URL, filters=lookups)
        paging = {**lookups, "rueda": session, "rules": getattr(decisions, "learning_rules", None),
                  "revision": getattr(decisions, "learning_revision", None)}
        legacy = ""
        if not decisions.rows and decisions.total is None and not session:
            page, _ = cf.profiles(p)
            if page.rows or page.total is not None:
                legacy = (f"<p><a class='button' href='{LEARNING_URL}?channel=comparaciones'>"
                          "Ver comparaciones históricas por perfil</a></p>")
        return links + selector + _profile_decisions_panel(decisions, paging) + legacy
    if tab == "performance":
        return _period_close_view(p, performance=True)
    if tab == "senales":
        return render_table(p, destination, tab, shadow_rows(p, "signals"), "Señales y cohortes SHADOW",
                            fields("family|Familia;strategy|Estrategia;cohort|Variante;sample_size|Observaciones medidas|count;"
                                   "hit_rate_gross_pct|Positivas bruto|percent;net_economic_observations|Con neto modelado|count;"
                                   "hit_rate_modeled_net_pct|Positivas neto modelado|percent;net_cost_basis|Bases de costo y denominadores;state|Fuera de muestra|status"),
                            (*SIGNAL_DETAIL, *fields("net_cost_basis|Bases de costo y denominadores;auc|AUC fuera de muestra;calibration|Calibración OOS")),
                            aggregate=True,
                            note="SHADOW mide variaciones del bid posterior al horizonte, no cierres de cartera. "
                                 "El neto es una sensibilidad de costos PAPER y no garantiza un fill. Las tasas cuentan "
                                 "evaluaciones con dato válido sobre su propio denominador. Si hay bases de costo mixtas, se "
                                 "informan sus tamaños por separado; no son una única tarifa. Los insumos repetidos no son "
                                 "independientes. No comparar con el win rate de cierres PAPER. AUC y calibración OOS "
                                 "requieren una muestra independiente.")
    if tab == "salidas":
        return _period_close_view(p)
    if tab == "historico":
        from .annual import series_labels, series_reference

        local=p.local_history_summary()
        local_panel = ("<div class='notice' role='note'>Histórico local · " + unverified(
            "No hay una publicación EOD local en el almacén histórico." if local.get("reason") == "LOCAL_EOD_NOT_PUBLISHED"
            else "La publicación local no aporta filas EOD en el alcance leído.") + "</div>"
            if local["state"] == "NO_VERIFICADO" else
            notice("Histórico local · " + local["state"] + " · " + local.get("scope", "")))
        for row in local.get("rows", []):
            from .projection import json_object
            identity=json_object(row["identity_json"]); body=json_object(row["body_json"])
            variant = " / ".join(str(v or "Sin acreditar") for v in (
                identity.get("symbol"), identity.get("asset_class") or identity.get("family"),
                identity.get("market"), identity.get("currency"), identity.get("settlement"),
                identity.get("source") or body.get("source") or identity.get("provider") or body.get("provider"),
                identity.get("resolution"), identity.get("adjustment_basis"), identity.get("price_kind")))
            local_panel += "<p class='muted'>" + e(
                f"{variant} · {row['session']} · {body.get('quality')} · minutos "
                f"{body.get('captured_minutes')}/{body.get('expected_minutes')} · "
                f"faltantes {body.get('missing_minutes')} · publicación {clock_text(row['known_at'])}") + "</p>"
        trade_filters = {key: p.filters[key] for key in POSITION_FILTERS if p.filters.get(key)}
        trade_path = "/analitica/salidas" + ("?" + urlencode(trade_filters) if trade_filters else "")
        navigation = ("<div class='header-actions'><a class='button' href='/analitica/anual'>Abrir análisis anual por instrumento</a>"
                      f"<a class='button' href='{e(trade_path)}'>Consultar historial de cierres PAPER</a></div>")
        page = p.history()
        series_links = []
        for row in page.rows:
            if type(row.get("full_ohlc")) is int:
                row["quality"] = f"{row['full_ohlc']} de {row['row_count']} filas con OHLC completo"
            row["quality_reason"] = "La fuente histórica carece de un conteo de filas con OHLC completo."
            row["series_limit_reason"] = "El registro carece de una clave de serie completa con sus bases."
            row["source_reason"] = "El registro histórico carece de procedencia por serie."
            reference = series_reference(row)
            if reference:
                href, key, limits = reference
                row["series_limit"] = "Pendiente acreditar " + ", ".join(limits) if limits else "Clave exacta y bases publicadas."
                label = "Abrir serie anual de " + " · ".join(series_labels(key))
                series_links.append(f"<li><a href='{e(href)}'>{e(label)}</a></li>")
        if series_links:
            navigation += ("<details class='panel'><summary>Series anuales de esta página</summary><ul>"
                           + "".join(series_links) + "</ul></details>")
        return navigation + local_panel + render_table(p, destination, tab, page, "Cobertura de series históricas",
                            fields("symbol|Ticker;family|Familia;currency|Moneda;market|Mercado;settlement|Plazo de liquidación;"
                                   "row_count|Filas históricas|number;series_last_session|Última sesión ART;freshness|Sesiones históricas|status"),
                            fields("date_from|Desde;date_to|Hasta;expected_last_session|Última sesión esperada ART;"
                                   "last_ingest_at|Última ingesta|datetime;ingest_freshness|Frescura de ingesta|status;"
                                   "price_basis|Base de precio;adjustment_basis|Ajuste;series_limit|Alcance de la evidencia;"
                                   "quality|Calidad de la serie;readiness_authority|Autoridad sobre readiness;source|Fuente"),
                            identity=False, evidence=False,
                            note="Las series de mercado se consultan por instrumento y variante. La última sesión de la serie y la hora de ingesta tienen alcances distintos. La autorización de estrategias se consulta en Trading.")
    if tab == "experimentos":
        from .experiments import render_experiments
        from .deferred import render_deferred_status
        return render_deferred_status(p) + render_experiments(p)
    if tab == "cierre-diario":
        from .daily import comparison_receipts, current_close, hold_reasons, report_session
        today = p.now.astimezone(TZ).date()
        raw = p.filters.get("rueda") or today.isoformat()
        try:
            session = date.fromisoformat(raw)
        except ValueError:
            session = None
        if session is None or session.isoformat() != raw or session > today:
            return _session_selector("Rueda del journal (ART)", "", today) + notice("Elegí una fecha válida hasta " + today.isoformat() + " (ART).")
        day = session.isoformat()
        selector = _session_selector("Rueda del journal (ART)", day, today)
        publication = p.bounded_file("reports/rc6_action4_auditoria_latest.json", root=artifact_root(p.store.path))
        certified = current_close(p, publication, session)
        same_report = report_session(p, publication) == session
        heading = "Cierre certificado por Action 4" if certified else "Corte parcial · pendiente del recibo de cierre de esta rueda"
        report_card = (_action4_card(p, publication=publication, download=session == today) if same_report else
                       notice("El recibo Action 4 disponible no acredita la fecha y el origen PRODUCTION_PAPER de este cierre."))
        from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
        if not same_report and session.year in ANIOS_AUDITADOS and not es_dia_habil_operativo(session):
            heading = "Fecha sin rueda PAPER normal"
            previous = report_session(p, publication)
            report_card = ("<p>El calendario operativo de Porota no exige un cierre PAPER normal para esta fecha. "
                           "Puede haber negociación especial sin liquidación.</p>")
            if previous and previous < session:
                report_card += (f"<a href='/analitica/cierre-diario?rueda={previous.isoformat()}'>"
                                f"Ver recibo disponible del {previous.isoformat()}</a>")
        if same_report and not certified:
            heading = "Recibo de la rueda · correspondencia con el release actual pendiente"
        learning = f"<a href='/analitica/contrafactuales?rueda={day}'>Aprendizaje de la rueda seleccionada</a>"
        note = ("Por moneda, familia y estrategia. Cada posición cerrada cuenta una vez e incluye sus parciales. "
                "El promedio neto por cierre PAPER es histórico, no un pronóstico. El drawdown realizado sigue el PnL neto en orden de cierre. La valuación de cartera usa su serie patrimonial.")
        detail = fields("family|Familia;gross_pnl|PnL bruto|money;wins|Cierres ganadores|count;losses|Cierres perdedores|count;"
                        "win_rate|Win rate de la muestra|percent;expectancy|Promedio neto por cierre PAPER (histórico)|money;avg_win|Ganancia media de ganadoras|money;"
                        "avg_loss|Pérdida media de perdedoras|money;drawdown|Drawdown realizado entre cierres|money;"
                        "holding_time|Duración media de posición (s)|number;clock_coverage|Muestra de duración;"
                        "exit_reasons|Motivos de salida;reason_coverage|Muestra de motivos;as_of|Último cierre|datetime")
        causal = ("<section class='panel'><h2>Evidencia adicional de la rueda</h2>"
                  "<p>" + e(hold_reasons(p, session)) + "</p>" +
                  ("<p>" + e(comparison_receipts(p)) + "</p>" if session == today else "<p>" + learning + "</p>") +
                  "<p><a href='/en-vivo/decisiones'>Motivos de HOLD por decisión</a> · "
                  "<a href='/universo/discovery'>Descubrimientos y hora de selección</a> · "
                  "<a href='/analitica/experimentos'>Laboratorio y muestra OOS</a> · "
                  "<a href='/sistema/salud'>Alertas y salud</a></p>"
                  "<p>Para medir oportunidades tardías se necesitan la señal original, la hora de selección y la ventana. "
                  "El baseline de caja o caución exige capital, tasa y plazo comparables. El edge requiere "
                  "una muestra fuera del entrenamiento. El ledger de cierres no certifica estas comparaciones.</p></section>")
        return (selector + notice(heading + " · " + day + " · Consultado " + clock_text(p.now.isoformat()))
                + report_card + (committed_funnel(p) if session == today else "")
                + render_table(p, destination, tab, p.performance(today=True, session=session), "Journal de la rueda · ART", PERFORMANCE,
                               detail, aggregate=True, note=note) + causal)
    columns = p.store.columns("report_registry")
    visible = " AND ".join(f"COALESCE(UPPER(TRIM({name})), '') <> 'IA_SEMANAL'"
                           for name in ("period_type", "report_type") if name in columns)
    page = p.store.page("report_registry", where=visible, order="id DESC" if "id" in columns else "", offset=p.offset)
    for row in page.rows:
        row.update(public_report_row(row))
        row["download"] = f"/api/reports/{row['id']}/pdf" if row.get("pdf_path") and row.get("id") else None
        row["report_type"] = row.get("report_type") or row.get("period_type")
        row["period_start_reason"] = "El registro de este reporte carece de una fecha de inicio de período."
        row["period_end_reason"] = "El registro de este reporte carece de una fecha de fin de período."
        row["download_reason"] = "El registro de este reporte carece de un PDF publicado."
    result = render_table(p, destination, tab, page, "Reportes versionados",
                          fields("id|Reporte;report_type|Tipo;created_at|Publicado|time;state|Estado|status"),
                          fields("period_start|Desde;period_end|Hasta;download|Descarga autenticada|report_download"),
                          identity=False, evidence=False)
    return _action4_card(p) + result + "<a class='text-link' href='/api/reports/weekly/download'>Descargar reporte semanal disponible</a>"

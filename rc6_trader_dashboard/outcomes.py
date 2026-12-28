"""Read the compact comparison published at close. No strategy runs in a request."""
from urllib.parse import urlencode
from datetime import date
import sqlite3

from bs_instrument_contracts import CASH_CURRENCIES
from .components import clock_text, e, fields, notice, table
from .projection import Page, TZ, decimal_amount

PATH = "/analitica/contrafactuales"
PROFILES = {"aggressive": "Agresivo", "balanced": "Balanceado", "conservative": "Conservador"}
ENGINES = {"SPOT": "Spot", "SCALPING": "Scalping"}


def _cash(value, currency):
    amount = decimal_amount(value)
    if amount is None or currency not in CASH_CURRENCIES:
        return "sin cierre comparable"
    return f"{amount:,.4f}".translate(str.maketrans(".,", ",.")) + " " + currency


def _action(v):
    return {"CANDIDATE_OPEN": "Consideraría abrir", "HOLD": "Esperaría"}.get(v, "Sin señal comparable")


def _row(r):
    currency = r["currency"]
    net = decimal_amount(r.get("net_pnl"))
    closed = r.get("followup") == "PAPER_CLOSED" and net is not None
    opening = r["factual_result"] == "OPENED_SIMULATED"
    actual = ("Cierre PAPER · " + _cash(net, currency) if closed else "Apertura sin cierre conciliado" if opening
              else "Sin operación conciliada")
    row = {**r,
           "variant": " · ".join(str(r[key]) for key in ("symbol", "family", "market", "currency", "settlement")),
           "reference": " · ".join((ENGINES.get(r["engine"], r["engine"]), str(r["observed_action"]), actual)),
           "basis": ("Captura nativa al decidir" if r["origin"] == "NATIVE" else
                     "Reconstrucción posterior con reglas declaradas y datos conocidos al decidir"),
           "factual_net": _cash(net, currency) if closed else actual,
           "veto_text": r.get("veto") or "Sin veto publicado",
           "reference_id": r.get("paper_id") or "Sin posición conciliada",
           "exit_text": r.get("close_reason") or "Sin cierre conciliado"}
    for role in PROFILES:
        action = r.get(role)
        line = _action(action)
        if closed and action == "HOLD":
            line += " · omitiría este cierre"
        elif closed and action == "CANDIDATE_OPEN":
            line += " · misma posición"
        elif action == "CANDIDATE_OPEN":
            line += " · sin resultado atribuible"
        row[role + "_label"] = line
        if not r.get(role + "_reason"):
            row[role + "_reason"] = "El criterio no publicó una causa adicional."
    return row


def _summary(group):
    currency = group["currency"]
    profile = PROFILES[group["profile"]]
    scenario = ""
    if group["closed"]:
        scenario = (f"<p>Sobre {e(group['closed'])} cierres conciliados, omitiría {e(group['abstained'])}. "
                    f"Neto PAPER · {e(_cash(group.get('factual_net'),currency))}. "
                    f"Con las mismas entradas retenidas · {e(_cash(group.get('scenario_net'),currency))}. "
                    f"Diferencia · {e(_cash(group.get('delta_net'),currency))}.</p>")
    else:
        scenario = "<p>Sin cierres conciliados para medir el efecto económico.</p>"
    return (f"<article class='metric-card' data-comparison-profile='{e(group['profile'])}'>"
            f"<h3>{e(ENGINES.get(group['engine'], group['engine']))} · {e(profile)} · {e(currency)}</h3>"
            f"<strong>Consideraría entrar en {e(group['candidates'])} de {e(group['n'])}</strong>"
            f"<p>Esperas · {e(group['holds'])}. Diferencias con la señal · {e(group['different'])}. "
            f"Propuestas sin ejecución · {e(group['no_fill'])}. Vínculos por acreditar · {e(group['unverified'])}.</p>"
            f"<p>Motor original · {e(group['factual_candidates'])} señales de entrada y "
            f"{e(group['factual_opened'])} aperturas PAPER.</p>{scenario}</article>")


def _form(p, session):
    form = ("<form class='header-actions' method='get' action='/analitica/contrafactuales'>"
            "<input type='hidden' name='channel' value='resultados'>"
            f"<label>Rueda de aprendizaje (ART) <input type='date' name='rueda' value='{e(session or '')}' "
            f"max='{e(p.now.astimezone(TZ).date())}'></label>")
    for name, label, values in (("engine", "Motor", ENGINES), ("currency", "Moneda",
                                                             {c:c for c in sorted(CASH_CURRENCIES)})):
        form += f"<label>{label}<select name='{name}'><option value=''>Todos</option>"
        form += "".join(f"<option value='{e(key)}'{' selected' if p.filters.get(name)==key else ''}>"
                        f"{e(value)}</option>" for key, value in values.items()) + "</select></label>"
    return (form + f"<label>Símbolo exacto<input type='text' name='q' value='{e(p.filters.get('q',''))}'></label>"
            "<button class='button' type='submit'>Consultar rueda</button>"
            "<a class='button' href='/analitica/contrafactuales?channel=resultados'>Último cierre</a></form>")


def comparison(p, *, preview=False):
    from rc6_counterfactual_results import read_page

    session = p.filters.get("rueda") or None
    lookups = {k:v for k,v in p.filters.items() if k in ("q","currency","family","engine","market","settlement") and v}
    try:
        if session and date.fromisoformat(session).isoformat() != session:
            raise ValueError("invalid day")
        report = read_page(as_of=p.now, offset=0 if preview else p.offset, db_path=p.store.path,
                           session=session, filters=lookups, source_connection=p.store.connection)
    except (OSError, ValueError, sqlite3.Error):
        report = {}
    if report.get("state") != "HISTORICAL_OBSERVABLE":
        return ""
    day = report["session"]
    rows = [_row(row) for row in report["rows"]]
    nav = {"channel":"resultados", "rueda":day, **lookups}
    total = report["total"]
    if preview:
        return (f"<section class='panel'><h2>Último cierre de aprendizaje · {e(day)}</h2>"
                f"<p>{e(total)} decisiones comparables del corte publicado. La vista en vivo se limita al día actual.</p>"
                f"<a class='button' href='{e(PATH+'?'+urlencode(nav))}'>Ver resultados de los perfiles</a></section>")
    reasons = "".join(f"<li>{e(reason)} · {e(n)}</li>" for reason,n in sorted(report["excluded"].items()))
    rules = report.get("parameters", {}).get("profiles", {})
    terms = "".join(f"<li>{e(name)} · umbral de puntaje × {e(rules[key]['score_threshold_scale'])}, "
                    f"spread máximo × {e(rules[key]['max_spread_scale'])}, "
                    f"cambio de confirmaciones {e(rules[key]['confirmation_delta'])}</li>"
                    for key, name in PROFILES.items() if key in rules)
    details = (f"<details id='comparison-scope'><summary>Origen y cobertura del cierre</summary>"
               f"<p>Rueda completa · {e(report['inspected'])} capturas. {e(report['comparable'])} decisiones comparables. "
               f"Nativas · {e(report['native'])}. Reconstruidas · {e(report['reconstructed'])}.</p>"
               f"<p>Reglas · {e(report['rules'])}. Revisión · {e(report['revision'])}. "
               f"Corte · {e(clock_text(report['as_of']))}.</p>"
               f"<ul>{terms}</ul>"
               f"<p>Huella · <code>{e(report['manifest'])}</code></p>"
               + (f"<p>Exclusiones del corte por causa</p><ul>{reasons}</ul>" if reasons else "") + "</details>")
    intro = (f"<section class='panel' id='profile-outcomes' data-comparable='{e(total)}' data-session='{e(day)}'>"
             f"<h2>Resultados contrafácticos · {e(day)}</h2>" + _form(p, day) +
             f"<p>Selección actual · {e(total)} decisiones con los tres perfiles. "
             "Se muestran primero los cierres conciliados. Un perfil puede esperar o considerar la entrada. "
             "El escenario conserva el neto PAPER de las entradas coincidentes y excluye las omitidas. "
             "Las entradas nuevas sin ejecución quedan sin precio ni ganancia. No se simula reinversión.</p>"
             "<p>Las reconstrucciones aplican las reglas del cálculo posterior. Se identifican en el detalle. "
             "Los perfiles contrafactuales de cierre carecen de autoridad para enviar órdenes.</p>"
             "<div class='metric-grid'>" + "".join(_summary(g) for g in report["summary"]) +
             "</div>" + details + "</section>")
    page = Page("Cierre de aprendizaje PAPER · perfiles contrafactuales", rows, total, "AVAILABLE", p.offset,
                report["as_of"], empty_message="Sin decisiones comparables en esta selección. Revisá la cobertura del cierre.")
    columns = fields("variant|Variante;decision_at|Decisión ART|datetime;reference|Motor actual;"
                     "aggressive_label|Agresivo;balanced_label|Balanceado;conservative_label|Conservador")
    extra = fields("basis|Origen de los perfiles;factual_result|Decisión registrada;veto_text|Veto de entrada;"
                   "reference_id|Referencia PAPER;factual_net|Resultado PAPER;exit_text|Salida;"
                   "aggressive_reason|Criterio agresivo;balanced_reason|Criterio balanceado;"
                   "conservative_reason|Criterio conservador;decision_key|Clave de decisión;source_hash|Huella de la captura")
    return intro + table(page, "Comparación por decisión", columns, extra, path=PATH, filters=nav,
                         identity=False, evidence=False, keep_columns=True,
                         detail_label=lambda row, i:f"Ver evidencia {row['symbol']} · {i}")

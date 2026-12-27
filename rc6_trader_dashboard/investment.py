"""Investment review inside the authenticated read-only Trading desk."""
from urllib.parse import urlencode

from bs_instrument_contracts import CASH_CURRENCIES
from rc6_investment_series import investment_page, HistoryReadError
from rc6_portfolio import REVIEW, attribution, review_horizon
from rc6_portfolio_sessions import session_diagnostics
from .components import e, clock_text, notice
from .datasets import paper_family_activity
from .family_sources import FAMILIES
from .annual import series_label
from .projection import decimal_amount, UNKNOWN


def _amount(v, *, percent=False):
    value = decimal_amount(v)
    if value is None:
        return "sin cálculo"
    shown = f"{value:,.2f}".translate(str.maketrans(".,", ",."))
    if value and not round(value, 2):
        shown = ("−" if value < 0 else "") + "menos de 0,01"
    return shown + (" %" if percent else "")


def _choices(values, current):
    return "".join(f"<option value='{e(k)}'{' selected' if current == k else ''}>{e(v)}</option>"
                   for k, v in values.items())


def _url(**query):
    return e("/trading?" + urlencode({"inversion": "cartera", **{k: v for k, v in query.items() if v}}))


def _cash(p):
    cards = []
    for row in p.balances().rows:
        state = row.get("reconciliation_state")
        if state == UNKNOWN:
            state = row.get("reconciliation_state_reason")
        cards.append(
            f"<article class='metric-card'><h3>{e(row['currency'])} · caja disponible PAPER</h3>"
            f"<strong>{_amount(row['cash'])}</strong><p>Cobros pendientes · {_amount(row['pending_proceeds'])}<br>"
            f"Exposición · {_amount(row['exposure'])}<br>Principal en cauciones · {_amount(row['caucion_principal'])}<br>"
            f"Devengado de cauciones · {_amount(row.get('caucion_accrued'))}<br>"
            f"PnL no realizado de futuros · {_amount(row.get('futures_unrealized_pnl'))}<br>"
            f"Patrimonio · {_amount(row['equity'])}</p><p>{e(state)} · {e(clock_text(row['measured_at']))}</p>"
            + ("<p>Hay posiciones con marcas vencidas.</p>" if row.get("stale_positions") else "") + "</article>")
    return ("<section class='panel'><h2>Caja y patrimonio al último corte</h2>"
            "<p>El patrimonio ya incluye sus componentes. Los cobros pendientes no se pueden asignar. "
            "Cada moneda se mantiene separada. <a href='/riesgo'>Revisar conciliación</a></p>"
            "<div class='metric-grid'>" + ("".join(cards) or "Sin cortes de caja por moneda.") + "</div></section>")


# A local calculation without a form or input names. No balance mutation, persistence or network call.
# Delegated events are retained across the shell's in-place content refresh.
_GOAL = r"""
<section class='panel' id='investment-goal'>
<h2>Simular una meta</h2>
<p>Ejercicio independiente de la caja PAPER. Usá importes sin separador de miles. La reserva queda fuera de la meta.
Los datos se borran al actualizar. Este simulador no recibe dinero ni emite órdenes.</p>
<div class='filters'>
<label>Moneda del plan<select id='goal-unit'>__UNITS__</select></label>
<label>Capital inicial<input type='text' inputmode='decimal' id='goal-cash' autocomplete='off'></label>
<label>Reserva líquida<input type='text' inputmode='decimal' id='goal-reserve' value='0' autocomplete='off'></label>
<label>Aporte al fin de cada mes<input type='text' inputmode='decimal' id='goal-add' value='0' autocomplete='off'></label>
<label>Meses<input type='text' inputmode='numeric' id='goal-months' value='12' autocomplete='off'></label>
<label>Meta nominal<input type='text' inputmode='decimal' id='goal-target' autocomplete='off'></label>
<button class='button' type='button' id='goal-calculate'>Calcular meta</button></div>
<p id='goal-result' role='status' aria-live='polite'>Elegí la moneda, el capital y la meta.</p>
<details id='goal-method'><summary>Cómo se calcula la tasa requerida</summary>
<p>La tasa mensual constante iguala el capital más los aportes capitalizados al monto final. Se expresa como
tasa anual efectiva neta de gastos, en moneda nominal. No estima inflación, impuestos ni rendimientos futuros.</p></details>
</section>
<script>
(() => {
  const get = id => document.getElementById('goal-' + id);
  const cents = id => {
    const parts = /^([0-9]{1,13})(?:[.,]([0-9]{1,2}))?$/.exec(get(id).value.trim());
    if (!parts) throw Error('Ingresá importes positivos o cero, sin separador de miles y con hasta dos decimales.');
    return BigInt(parts[1]) * 100n + BigInt((parts[2] || '').padEnd(2,'0'));
  };
  const money = x => (x / 100n).toLocaleString('es-AR') + ',' + (x % 100n).toString().padStart(2,'0');
  document.addEventListener('input', event => {
    if (event.target.closest('#investment-goal')) get('result').textContent = 'Volvé a calcular con los valores actuales.';
  });
  document.addEventListener('click', event => {
    if (event.target.id !== 'goal-calculate') return;
    const out = get('result');
    try {
      const start = cents('cash') - cents('reserve'), add = cents('add'), target = cents('target');
      if (start < 0n || target <= 0n) throw Error('La reserva supera el capital o la meta no es positiva.');
      const count = get('months').value.trim();
      if (!/^[1-9][0-9]{0,4}$/.test(count)) throw Error('Usá meses enteros positivos de hasta cinco cifras.');
      const n = Number(count), total = start + BigInt(n) * add;
      const label = get('unit').value + ' · capital inicial asignable ' + money(start) +
        ' · total con aportes sin interés ' + money(total) + '. ';
      if (total >= target) { out.textContent = label + 'Los aportes y el capital alcanzan la meta sin rendimiento positivo.'; return; }
      if (!total || (!start && n === 1)) { out.textContent = label + 'No hay capital con tiempo para capitalizar.'; return; }
      // Solve in log growth units. expm1 preserves precision near zero.
      const future = t => (start ? Number(start)*Math.exp(t*n) : 0) + (add ? Number(add)*Math.expm1(t*n)/Math.expm1(t) : 0);
      let lo = 0, hi = 1;
      while (future(hi) < Number(target)) hi *= 2;
      for (let i=0; i<90; i++) {
        const mid = (lo + hi) / 2;
        if (future(mid) < Number(target)) lo = mid; else hi = mid;
      }
      const rate = Math.expm1(12 * hi) * 100;
      out.textContent = label + 'Faltante sin interés ' + money(target - total) +
        ' · tasa efectiva anual neta requerida ' + (rate < 0.005 ? 'menor a 0,01' :
          rate.toLocaleString('es-AR',{minimumFractionDigits:2,maximumFractionDigits:2})) + ' %. No es una proyección.';
    } catch (error) { out.textContent = error.message; }
  });
})();
</script>
""".replace("__UNITS__", _choices({k: k for k in sorted(CASH_CURRENCIES)}, "ARS"))


def _series(p):
    f = p.filters
    months = int(f["horizonte"])
    inputs = "".join(f"<label>{title}<input type='text' name='{key}' maxlength='80' "
                     f"value='{e(f.get(key, ''))}'></label>"
                     for key, title in (("q", "Símbolo exacto"), ("market", "Mercado"), ("settlement", "Plazo")))
    menus = "".join(f"<label>{name}<select name='{key}'>{_choices(mapping, f.get(key,''))}</select></label>"
                    for name, key, mapping in (
                        ("Familia", "family", {"": "Histórico de mercado", **FAMILIES}),
                        ("Moneda", "currency", {"": "Todas", **{k: k for k in sorted(CASH_CURRENCIES)}}),
                        ("Horizonte de análisis", "horizonte", {"1": "1 mes", "3": "3 meses", "12": "12 meses"})))
    head = ("<section class='panel' id='investment-screen'><h2>Explorar por horizonte · SHADOW</h2>"
            "<p>El filtro se aplica a las series. Para cuotapartes seleccioná FCI. Los flujos y contratos "
            "están en el análisis por familia. Orden por identidad, sin mezclar monedas ni bases.</p>"
            "<form class='filters' action='/trading' method='get'><input type='hidden' name='inversion' value='cartera'>"
            + menus + inputs + "<button type='submit' class='button'>Comparar series</button>"
            "<a class='button' href='/trading?inversion=cartera'>Limpiar filtros</a></form>"
            "<p>El escenario aplica al valor final otra caída igual a la máxima del mismo plazo. "
            "Es una prueba de sensibilidad histórica. No incluye los gastos del inversor. Sólo una base de retorno total "
            "acredita reinversión de distribuciones. Una serie vieja queda como referencia.</p>")
    try:
        records, after, before = investment_page(p, f.get("history_cursor", ""))
    except HistoryReadError as exc:
        return head + notice(str(exc)) + "</section>"
    cards = []
    for row in records:
        result = review_horizon(row, months)
        values = "".join(f"<li>{m} {'mes' if m == 1 else 'meses'} · "
                         f"{_amount(row.get(f'return_{m}m_pct'), percent=True)}"
                         + (f" desde {e(row[f'from_{m}m'])}" if row.get(f"from_{m}m") else "") + "</li>"
                         for m in (1, 3, 12) if row.get(f"return_{m}m_pct") is not None)
        state = {"HISTORICO_DESACTUALIZADO": "Último cierre anterior al exigible",
                 "SOLO_REFERENCIA": "Solo referencia, sin comparación de retornos",
                 "HISTORICO_OBSERVADO": "Serie observada", "COBERTURA_PARCIAL": "Cobertura parcial"}.get(
                     row["state"], "Revisar evidencia")
        basis = " · ".join(e(series_label(k, row[k])) for k in ("instrument_type", "market", "settlement", "price_basis", "adjustment_basis"))
        observed = ""
        if row.get("return_observed_pct") is not None:
            observed = (f"<p>Tramo disponible desde {e(row['from_date'])} · "
                        f"variación {_amount(row['return_observed_pct'], percent=True)} · "
                        f"caída máxima {_amount(row['drawdown_pct'], percent=True)}. Sin anualizar.</p>")
        window = ("<p>Faltan cierres comparables para el horizonte seleccionado.</p>"
                  if row.get(f"return_{months}m_pct") is None else
                  f"<p>Caída máxima del plazo · {_amount(row.get(f'drawdown_{months}m_pct'), percent=True)}</p>")
        if result["stress_pct"] is not None:
            window += f"<p>Variación tras el escenario · {_amount(result['stress_pct'], percent=True)}</p>"
        denomination = row["currency"] if row["currency"] in CASH_CURRENCIES else "moneda sin acreditar"
        cards.append(
            f"<article class='metric-card' data-investment-series='true'><h3>{e(row['symbol'])} · {e(denomination)}</h3>"
            f"<p>{basis}</p><strong>{e(result['status'])}</strong><p>{state} · {e(row.get('as_of') or 'sin fecha')}</p>"
            f"{observed}<ul>{values}</ul>{window}"
            f"<details><summary>Datos de {e(row['symbol'])} · {e(denomination)}</summary>"
            f"<p>{e(row['reason'])}</p><p>{e(row.get('source') or 'Sin fuente')} · {e(row['observations'])} observaciones. "
            f"Cobertura anual · {_amount(row['coverage_pct'], percent=True)}. Recepción · {e(clock_text(row['observed_at']))}."
            "</p></details></article>")
    links = "".join(f"<a class='button' href='{_url(**dict(f, history_cursor=cursor))}'>{name}</a>"
                    for name, cursor in (("Series anteriores", before), ("Series siguientes", after)) if cursor)
    message = ("".join(cards) or "No se encontraron cierres para esta combinación. Revisá el símbolo, la familia y la base.")
    return head + f"<div class='metric-grid'>{message}</div><nav class='pager'>{links}</nav></section>"


def _families(p):
    rows = {r["family"]: r for r in paper_family_activity(p).rows}
    items = []
    for family, note in REVIEW.items():
        row = rows.get(family, {})
        scan = ""
        if row.get("as_of") and row.get("eligible") is not None:
            scan = (f"<p>Elegibles · {e(row['eligible'])}. Seleccionadas · {e(row['selected'])}. "
                    f"Pares frescos · {e(row['fresh_pairs'])}. {e(clock_text(row['as_of']))}.</p>")
        if family in {"ACCIONES", "CEDEARS", "ETFS"}:
            route, motor_label = "/trading/equity-spot", "Mesa Equity Spot · acciones, CEDEARs y ETF"
        elif family in {"FUTUROS", "OPCIONES"}:
            route, motor_label = "/trading/derivados", "Mesa de derivados · futuros y opciones"
        else:
            route = "/trading?" + urlencode({"family_view": "motores", "family": family})
            motor_label = "Motor de " + FAMILIES[family]
        series = (f"<a class='button' href='{_url(family=family)}'>Histórico de {e(FAMILIES[family])}</a>"
                  if family in {"ACCIONES", "CEDEARS", "ETFS", "FCI"} else "")
        items.append(f"<details class='metric-card' id='invest-{family}'><summary>{e(FAMILIES[family])} · "
                     f"{e(row.get('state') or 'Sin corte')}</summary><p>{e(note)}</p>"
                     f"<p>{e(row.get('reason') or 'Sin control de mercado para la familia.')}</p>{scan}"
                     f"<nav class='pager'><a class='button' href='{e(route)}'>{e(motor_label)}</a>"
                     f"{series}</nav></details>")
    return ("<section class='panel' id='investment-families'><h2>Qué evaluar en cada familia</h2>"
            "<p>El escáner mide actividad. La aptitud contractual, la liquidez, el plazo y el riesgo se comprueban "
            "por separado. Las mesas Equity Spot y Derivados agrupan varias familias, sin un filtro oculto. "
            "Los demás enlaces abren el motor de su familia y su evidencia.</p>"
            "<div class='metric-grid'>" + "".join(items) + "</div></section>")


def _sensitivity(r):
    if not r or r.get("problem"):
        return "<p>Sin serie diaria conciliada para este grupo.</p>"

    def pct(k):
        return _amount(r.get(k), percent=True)

    blocks = (f"<p>Error estándar HAC · {_amount(r.get('hac_se_pct'))} puntos porcentuales. "
              f"Rezagos · {e(r.get('hac_lags'))}. Remuestreo por bloques de {e(r.get('block_days'))} ruedas · "
              f"percentiles 2,5 a 97,5 entre {pct('block_low_pct')} y {pct('block_high_pct')}.</p>"
              if r.get("hac_se_pct") is not None else "")
    day = (f"<p>Quitando una rueda por vez · {pct('without_day_min_pct')} a {pct('without_day_max_pct')}. "
           f"Última mitad desde {e(r.get('later_from'))} · {pct('later_mean_pct')}.</p>"
           if r.get("without_day_min_pct") is not None else "")
    stock = (f"Al omitir cada símbolo · {pct('without_symbol_min_pct')} a {pct('without_symbol_max_pct')}."
             if r.get("without_symbol_min_pct") is not None else "Sólo hay un símbolo.")
    return (f"<h3>Resultado por rueda de entrada</h3><p>Media · {pct('mean_daily_net_return_pct')} "
            f"en {e(r['days'])} {'rueda' if r['days']==1 else 'ruedas'} del {e(r['first_day'])} al {e(r['last_day'])}.</p>"
            f"<p>Mayor proporción del importe operado · {e(r['top_symbol'])} con {pct('top_symbol_share_pct')}. "
            f"{stock} Día de mayor importe · {e(r['top_day'])} con {pct('top_day_share_pct')}.</p>"
            f"{blocks}{day}<p>{e(r['warning'])}</p>")


def _trading(p):
    data, error = attribution(p.store)
    sessions, issue = session_diagnostics(p.store) if data else ([], "")
    def key(r):
        return r["strategy_version"], r["asset_class"], r["currency"]
    measures = {key(r): r for r in sessions}
    items = []
    for row in data:
        heading = (f"{e(row['asset_class'])} · {e(row['currency'])} · {e(row['strategy_version'])}"
                   f" · {row['n']} {'cierre' if row['n'] == 1 else 'cierres'}")
        if row.get("problem"):
            body = e(row["problem"])
        else:
            body = (f"<p>Bruto {_amount(row['gross'])} · costos {_amount(row['fees'])} · "
                    f"neto {_amount(row['net'])} · promedio neto por operación {_amount(row['expectancy'])}.</p>"
                    f"<p>{row['gross_wins']} ganancias brutas y {row['wins']} netas. "
                    f"Los gastos consumieron la ganancia de {row['cost_flips']} operaciones.</p>"
                    f"<p>Fin de rueda · {row['eod']}. Permanencia máxima · {row['timed']}. "
                    f"Neto de ambos motivos · {_amount(row['temporal_net'])}.</p>"
                    f"<p>Neto por fin de rueda · {_amount(row['eod_net'])}. Neto por plazo · {_amount(row['timed_net'])}. "
                    f"Bruto conjunto · {_amount(row['temporal_gross'])}. Costos · {_amount(row['temporal_cost'])}.</p>"
                    f"<p>Stop · {row['stops']} cierres. Bruto · {_amount(row['stop_gross'])}. "
                    f"Costos · {_amount(row['stop_cost'])}. Neto · {_amount(row['stop_net'])}.</p>"
                    f"<p>Ganancias divididas por pérdidas absolutas · {_amount(row['profit_factor'])}. "
                    f"Acierto entre resultados distintos de cero · "
                    + (_amount(100*row['wins']/(row['wins']+row['losses']), percent=True)
                       if row['wins']+row['losses'] else "sin cálculo")
                    + f". Acierto de equilibrio con los tamaños medios observados · "
                    f"{_amount(row.get('break_even_pct'), percent=True)}.</p>"
                    f"<p>Último cierre · {e(clock_text(row['as_of']))}</p>" + _sensitivity(measures.get(key(row))))
        items.append(f"<details class='metric-card'><summary>{heading}</summary>{body}</details>")
    return ("<section class='panel' id='investment-costs'><h2>Resultados del trading PAPER</h2>"
            "<p>Acciones, CEDEARs y ETFs. Todos los cierres del registro por moneda, familia y versión, "
            "incluidos los parciales al completar cada posición. El equilibrio divide la pérdida media absoluta "
            "por su suma con la ganancia media. Requiere ganancias y pérdidas. No mide una probabilidad futura.</p>"
            "<p>Por rueda se divide el neto de sus entradas cerradas por el importe bruto de esas compras. "
            "Cada rueda con operaciones pesa igual. El remuestreo conserva bloques de jornadas. Son contrastes "
            "históricos, sin atribuirlos al rendimiento de la cartera completa ni a una prueba independiente.</p>"
            + (notice(issue) if issue else "") + ("".join(items) or e(error or "Sin posiciones de contado cerradas en este registro."))
            + "<p><a href='/analitica/contrafactuales?channel=momento'>Ver decisiones al momento</a> · "
            "<a href='/analitica/salidas'>Revisar salidas</a></p></section>")


def _tenure(p):
    from rc6_shadow_runtime.tenure import read
    from ak_byma_calendar import ANIOS_AUDITADOS
    calendar = ", ".join(str(y) for y in sorted(ANIOS_AUDITADOS))
    start = ("<section class='panel' id='investment-tenure'><h2>Tenencias a plazo · SHADOW</h2>"
             "<p>Contado BYMA a 1, 3 y 12 meses. Cada prueba sigue un lote mínimo por identidad y plazo, "
             "con un tope por caso según el capital de referencia de su moneda. Son escenarios alternativos, "
             "sin caja compartida. No se suman como cartera. El motor intradiario conserva sus salidas.</p>"
             "<p>La prueba requiere un negocio y un libro vigentes de IOL para el mismo contrato. "
             "Es independiente de la señal y de la cantidad de muestras de Scalping. "
             "Compra al ask y valuación al bid con dos puntos básicos por lado y "
             "costos PAPER sin bonificación. Salida en el primer libro comparable de rueda desde el aniversario. "
             "Resultado de precio, sin dividendos, ajustes societarios ni reinversión. Cada marca conserva su hora.</p>"
             f"<p>Años de calendario operativo acreditados · {e(calendar)}. Una revisión posterior espera "
             "un calendario válido y datos comparables. La fecha prevista no garantiza la liquidación.</p>"
             "<a href='/trading?family_view=motores&amp;family=FCI'>Tenencias FCI por cuotaparte y rescate</a>")
    report = read(p.shadow_root, p.now)
    if not report:
        return start + notice("Sin corte SHADOW de tenencias conciliado con este release.") + "</section>"
    if report.get("prospective_intraday_replay")=="NO_VERIFICADO_NO_DURABLE_OPEN_INPUT":
        start += notice("Cierre SHADOW: se conserva el historial de casos; no se observaron ni reconstruyeron "
                        "libros de rueda omitidos. Nuevas oportunidades intradía: no verificadas.")
    elif report.get("prospective_intraday_replay")=="AVAILABLE_DURABLE_OPEN_INPUT":
        start += notice("Los casos existentes vencidos se evalúan al cierre con libros originales de rueda. "
                        "No acredita nuevas oportunidades intradía ni operaciones PAPER.")
    elif report.get("prospective_intraday_replay")=="NO_VERIFICADO_DEFERRED_INPUT_GAPS":
        start += notice("La reproducción de observaciones originales de los casos vencidos tiene brechas; "
                        "la cobertura no está verificada. Los resultados faltantes no se reconstruyen.")
    f = p.filters
    duration = int(f["horizonte"])
    labels = {"MARKET_CLOSED": "fuera de rueda", "AMBIGUOUS": "identidad repetida",
              "NO_ELIGIBLE_BOOK": "sin libro conciliado en la lectura", "TENURE_DEPTH": "sin profundidad",
              "TENURE_CONTRACT": "contrato ausente o distinto", "TENURE_COST": "costo sin acreditar",
              "TENURE_BOOK": "libro o mercado no apto", "TENURE_GRID": "grilla sin vigencia",
              "SIZE_OR_CAPACITY": "caso fuera del presupuesto anterior", "CHANGED_CONTRACT": "cambio contractual",
              "TENURE_CAPITAL": "identidades cuyo lote supera el capital por caso",
              "TENURE_CAPACITY": "identidades sin espacio en el registro de seguimiento",
              "INVALID_INPUT": "dato inválido"}
    issues = " · ".join(f"{e(labels.get(k, k))} ({e(n)})" for k, n in sorted(report["issues"].items()))
    selected = []
    for r in report["cases"].values():
        if r["months"] != duration:
            continue
        if any(f.get(k) and str(f[k]).upper() != val for k, val in
               zip(("q", "family", "market", "currency", "settlement"), r["identity"])):
            continue
        selected.append(r)
    cards = []
    for r in sorted(selected, key=lambda x: x["identity"])[:20]:
        symbol, family, market, currency, settlement = r["identity"]
        buy, mark = r["entry"], r["mark"]
        state = "Salida simulada" if r["state"] == "CLOSED" else "Última marca · sin realizar"
        cards.append(f"<details><summary>{e(symbol)} · {e(currency)} · {e(settlement)} · {state} "
                     f"· {_amount(r['net'])} {e(currency)}</summary><p>{e(family)} · {e(market)} · "
                     f"{e(r['qty'])} unidades. Tope {_amount(r['cap'])} {e(currency)}. "
                     f"Primera salida posible desde {e(r['due'])}.</p>"
                     f"<p>Entrada {e(clock_text(buy['at']))} · precio {e(buy['price'])} · "
                     f"costo {e(buy['fee'])} · desembolso {e(buy['cash'])} {e(currency)}.</p>"
                     f"<p>{state} · libro {e(clock_text(mark['book_at']))} · precio {e(mark['price'])} "
                     f"· costo {e(mark['fee'])} · importe {e(mark['cash'])} {e(currency)}. "
                     f"Variación neta {_amount(r['net_pct'], percent=True)}. Libros {e(r['observations'])}.</p></details>")
    months_text = "1 mes" if duration == 1 else f"{duration} meses"
    count_text = "1 caso" if len(selected) == 1 else f"{len(selected)} casos"
    capacity = (f"<p>Identidades registradas {e(report['reserved_identities'])}/{e(report['identity_capacity'])}. "
                "Cada identidad reserva sus tres plazos, incluso después del cierre. "
                "El límite corresponde al historial SHADOW.</p>"
                if "reserved_identities" in report and "identity_capacity" in report else "")
    return (start + capacity + f"<p>Corte {e(clock_text(report['as_of']))} · identidades de contado en catálogo apto "
            f"{e(report['eligible_identities'])} · casos actualizados en todos los plazos {e(report['updates'])}.</p>"
            + (f"<p>Exclusiones por identidad antes de abrir y por caso al revisar · {issues}.</p>" if issues else "")
            + f"<p>Selección de {months_text} · {count_text}. Usá los filtros de series por símbolo, "
            "familia, mercado, moneda y plazo para acotar la consulta.</p>"
            + ("<p>Se muestran los primeros 20 por identidad.</p>" if len(selected) > 20 else "")
            + "".join(cards) + "</section>")


def investment_desk(p):
    return ("<section class='panel' id='investment-desk'><h2>Cartera e inversión · PAPER / SHADOW</h2>"
            "<p>Separá el efectivo que vas a necesitar del capital que admite pérdidas. "
            "El estudio de una inversión requiere una decisión propia antes de entrar. "
            "Una operación intradiaria en pérdida conserva sus límites de riesgo.</p>"
            "<nav class='pager'><a class='button' href='/trading'>Volver a Trading</a>"
            "<a class='button' href='#investment-screen'>Series</a>"
            "<a class='button' href='#investment-tenure'>Tenencias</a>"
            "<a class='button' href='#investment-goal'>Meta</a>"
            "<a class='button' href='#investment-costs'>Costos y cierres</a>"
            "<a class='button' href='#investment-families'>Familias</a></nav></section>"
            + _cash(p) + _series(p) + _tenure(p) + _GOAL + _trading(p) + _families(p))

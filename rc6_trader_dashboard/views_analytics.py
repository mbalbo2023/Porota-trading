"""Economics, samples, factual exits and explicitly limited experiments."""
from datetime import date
import re
from cg_paper_workspace import artifact_root
from dg_dashboard_daily_result_ux_hf6 import public_report_row
from rc6_action4_audit import published_audit_is_safe
from .components import PAGE_REASONS, Field, fields, funnel, metric, notice, e, clock_text, badge, sanitized, unverified, value_html
from .datasets import shadow_rows, artifact
from .view_common import render_table, PERFORMANCE, PERFORMANCE_DETAIL, CLOSES, CLOSE_DETAIL, committed_funnel
from .projection import TZ


def _public_text(value):
    text = str(value or "")[:500]
    return "[REDACTED] sensitive detail" if re.search(
        r"(?i)(token|secret|password|authorization|bearer|cookie|api[_-]?key|cbu|cuit)", text
    ) else str(sanitized(text))


def _session_selector(label, selected, latest=None):
    maximum = f" max='{e(latest)}'" if latest else ""
    return (f"<form method='get'><label>{e(label)} <input type='date' name='rueda' value='{e(selected)}'{maximum}>"
            "</label> <button type='submit'>Consultar rueda</button></form>")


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
                                        ("HOLD", separation.get("hold"))))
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


def _profile_decisions_panel(page):
    names = (("conservative", "Conservador"), ("balanced", "Balanceado"),
             ("aggressive", "Agresivo"))
    entries = []
    for row in page.rows:
        profiles = "".join(
            "<li><b>" + label + "</b> " + value_html(row, Field(key, "Acción del perfil " + label)) + " · " +
            badge(row[key + "_state"], reason=_public_text(row.get(key + "_reason")) or
                  "El recibo no acredita una decisión para este perfil.") + " · " +
            e(_public_text(row.get(key + "_reason") or "Sin motivo publicado")) +
            "</li>" for key, label in names)
        entries.append("<li><details><summary>" + value_html(row, Field("symbol", "Ticker")) +
                       " · Decisión factual PAPER · " + value_html(row, Field("factual_decision", "Decisión factual PAPER")) +
                       " · " + value_html(row, Field("as_of", "Hora de la decisión", "time")) + "</summary><ul>" + profiles +
                       "</ul><p class='muted'>Evidence ID: " + e(str(row["decision_key"])[:100]) +
                       " · autoridad de entrada: No</p></details></li>")
    message = ("<ul>" + "".join(entries) + "</ul><p class='muted'>Primeras " + str(len(entries)) +
               " decisiones de hasta " + str(page.total) + " publicadas en este corte.</p>"
               if entries else "<p>" + unverified(page.reason or "La fuente no publicó perfiles para este alcance.") + "</p>")
    return ("<section class='panel'><h2>Perfiles por decisión · conservador / balanceado / agresivo</h2>"
            "<p class='muted'>SHADOW histórico. Una acción se muestra sólo con evidencia VERIFIED; "
            "ningún perfil envía órdenes ni modifica la decisión factual.</p>" + message +
            "<p class='muted'>Fuente: " + e(page.source) + " · " +
            value_html({"as_of": page.as_of}, Field("as_of", "Hora de publicación de perfiles", "time")) + "</p></section>")


def render(p, destination, tab):
    if tab=='anual':
        from .annual import render
        return render(p,destination,tab)
    if tab=='contrafactuales':
        selected=p.filters.get('channel','profiles')
        show_receipts = selected in {"receipts", "receipt-history"}
        learning_url = "/analitica/contrafactuales"
        receipts_url = learning_url + "?channel=receipts"
        current = " aria-current='page'"
        learning_nav = ("<nav class='header-actions' aria-label='Aprendizaje'>"
                        f"<a class='button' href='{learning_url}'{'' if show_receipts else current}>Contrafácticos</a>"
                        f"<a class='button' href='{receipts_url}'{current if show_receipts else ''}>Recibos M0 a M11</a>"
                        "</nav>")
        if show_receipts:
            from .views_validation import render_receipts
            return learning_nav + render_receipts(
                p, activity_url=receipts_url, campaign_url=learning_url + "?channel=receipt-history",
                campaign=selected == "receipt-history")

        from . import counterfactuals as cf
        labels={'profiles':'Decisión factual vs perfiles','gates':'Gates SHADOW → BINDING','exits':'Salidas same-entry / replay'}
        links=learning_nav+"<nav class='section-nav' aria-label='Clases contrafácticas'>"+''.join(
            "<a href='/analitica/contrafactuales?channel="+key+"'>"+e(label)+"</a>" for key,label in labels.items())+"</nav>"
        note=notice('Evidencia histórica observable, independiente del estado LIVE. Comparaciones SHADOW, sin fills reales, sin cambiar decisiones ni promover parámetros. Fechas y alcance de muestra explícitos.')
        if selected=='gates':
            page=cf.gates(p)
            return links+note+render_table(p,destination,tab,page,labels['gates'],
                fields('policy|Gate;currency|Moneda;family|Familia;evaluated|Evaluaciones|number;would_block|Would block|number;outcome_closed|Cierres comparables|number'),
                fields('market|Mercado;settlement|Liquidación;would_allow|Would allow|number;outcome_pending|Outcome pendiente|number;losses_avoided|Pérdidas evitables observadas|number;gains_removed|Ganancias eliminadas observadas|number;actual_paper_pnl|Subtotal PAPER de cierres|money;counterfactual_if_bound|Modelo si gate BINDING|money;automatic_promotion|Promoción automática;as_of|Evaluación más reciente|time'),
                note='Muestra bounded, deduplicada por gate/posición. Subtotales por moneda; no modelan realimentación de capital, fills alternativos ni una cartera ejecutable.')
        if selected=='exits':
            page=cf.exits(p)
            return links+note+render_table(p,destination,tab,page,labels['exits'],
                fields('symbol|Ticker;currency|Moneda;policy|Política SHADOW;state|Comparabilidad|status;modeled_net|Neto modelado comparable|money'),
                fields('family|Familia;market|Mercado;settlement|Liquidación;paper_id|Entrada factual;opened_at|Entrada|time;registered_at|Registro|time;as_of|Cut histórico|time;coverage|Cobertura de trayectoria;path_observations|Muestras|number;reason|Límite de comparabilidad;entry_evidence_sha256|Hash entrada;path_sha256|Hash trayectoria;comparison_basis|Base de comparación;economic_edge_validated|Edge validado'),
                note='Replay de la misma entrada factual; no se ejecuta ningún replay en la petición web. Caminos censurados/no comparables no publican neto como resultado completo.')
        page,counts=cf.profiles(p)
        decisions=cf.profile_decisions(p) if p.offset == 0 else None
        decision_panel = _profile_decisions_panel(decisions) if decisions is not None else ''
        cards="<div class='metric-grid'>"+''.join(metric(key,counts[key] if key in counts else "Sin medición",
            (page.reason if page.source.startswith("Cierre de aprendizaje") else 'Comparaciones en la muestra publicada')
            if counts else page.reason.split(" · ")[0],
            kind='number' if counts else 'text')
            for key in ('WOULD_CONFIRM','WOULD_WARN','WOULD_REJECT','INSUFFICIENT_EVIDENCE'))+"</div>"
        selector = (_session_selector("Rueda de aprendizaje", p.filters.get("rueda") or page.learning_session or "")
                    if page.source.startswith("Cierre de aprendizaje") else "")
        return links+note+selector+decision_panel+cards+render_table(p,destination,tab,page,'Aprendizaje contrafáctico histórico',
            fields('symbol|Ticker;profile|Perfil SHADOW;original_decision|Decisión factual;evidence_at|Fecha de evidencia|datetime;outcome|Comparación|status;currency|Moneda'),
            fields('family|Familia;market|Mercado;settlement|Liquidación;candidate_id|Evidence ID;compared_at|Comparación|time;reason|Límite / fundamento;entry_authority|Autoridad de entrada'),
            note='WOULD_CONFIRM/WARN/REJECT exige publicación comparable y clocks válidos. Un reporte antiguo sigue visible como histórico; no acredita salud LIVE.')
    if tab == "performance":
        return render_table(p, destination, tab, p.performance(), "Performance por moneda / estrategia / familia", PERFORMANCE, PERFORMANCE_DETAIL,
                            aggregate=True,
                            note="El win rate se presenta junto a la muestra, los costos, el neto, la expectativa y el profit factor cuando están definidos. La ventaja y la calibración fuera de muestra requieren evidencia propia.")
    if tab == "senales":
        return render_table(p, destination, tab, shadow_rows(p, "signals"), "Señales y cohortes SHADOW",
                            fields("family|Familia;strategy|Estrategia;state|Fuera de muestra|status;sample_size|Muestra|count;score_bucket|Tramo de puntaje"),
                            fields("hit_rate|Hit rate|percent;forward_returns|Forward returns;mfe|MFE validada;mae|MAE validada;auc|AUC dataset validado;calibration|Calibración OOS;registry_version|Registry / versión"),
                            aggregate=True,
                            note="La cohorte SHADOW agrega instrumentos. AUC y calibración requieren la publicación del conjunto de datos correspondiente.")
    if tab == "salidas":
        return render_table(p, destination, tab, p.positions(closed=True), "Salidas factuales PAPER", CLOSES,
                            (*CLOSE_DETAIL, *fields("shadow_alternative|Alternativa SHADOW;counterfactual|Same-entry counterfactual;trailing|Experimento trailing;break_even|Experimento break-even")),
                            note="TP / SL / EOD / MaxHold factuales se conservan. Alternativas SHADOW no modifican la política de salida.")
    if tab == "historico":
        local=p.local_history_summary()
        local_panel = ("<div class='notice' role='note'>Histórico local · " + unverified(
            "No hay una publicación EOD local en el almacén histórico." if local.get("reason") == "LOCAL_EOD_NOT_PUBLISHED"
            else "La publicación local no aporta filas EOD en el alcance leído.") + "</div>"
            if local["state"] == "NO_VERIFICADO" else
            notice("Histórico local · " + local["state"] + " · " + local.get("scope", "")))
        for row in local.get("rows", []):
            from .projection import json_object
            identity=json_object(row["identity_json"]); body=json_object(row["body_json"])
            local_panel += "<p class='muted'>" + e(str(identity.get("symbol"))+" / "+str(identity.get("currency"))+" / "+str(identity.get("settlement"))+" · "+str(row["session"])+" · "+str(body.get("quality"))+" · minutos "+str(body.get("captured_minutes"))+"/"+str(body.get("expected_minutes"))+" · faltantes "+str(body.get("missing_minutes"))+" · publicación "+clock_text(row["known_at"])) + "</p>"
        return local_panel + render_table(p, destination, tab, p.history(), "Calidad & coverage histórica",
                            fields("symbol|Ticker;family|Familia;row_count|Filas históricas|number;series_last_session|Última sesión;freshness|Sesiones históricas|status"),
                            fields("date_from|Desde;date_to|Hasta;expected_last_session|Última sesión esperada;last_ingest_at|Última ingesta|time;ingest_freshness|Frescura de ingesta|status;coverage|Coverage;gaps|Gaps;depth|Profundidad;candles|Velas;readiness_authority|Autoridad sobre readiness;source|Fuente"),
                            note="Histórico es calidad de datos; nunca gobierna RUNTIME_READY ni autoriza estrategias.")
    if tab == "experimentos":
        return render_table(p, destination, tab, shadow_rows(p, "experiments"), "Registro de experimentos SHADOW / validación",
                            fields("registry_version|Registry / versión;strategy|Evaluator;state|OOS|status;sample_size|Observaciones|number;entry_authority|Autoridad de entrada"),
                            fields("preregistered|Preregistro;economic_exit_lab|Economic/exit lab;observations|Observaciones;reason|Limitación;promotion|Promoción automática"),
                            note="Experimentos preregistrados. NO automatic promotion. OBSERVE_ONLY/SHADOW conservan entry_authority=false.")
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
        if same_report and not certified:
            heading = "Recibo de la rueda · correspondencia con el release actual pendiente"
        learning = f"<a href='/analitica/contrafactuales?rueda={day}'>Aprendizaje de la rueda seleccionada</a>"
        note = ("Por moneda, familia y estrategia. Cada posición cerrada cuenta una vez e incluye sus parciales. "
                "El drawdown realizado sigue el PnL neto en orden de cierre. La valuación de cartera usa su serie patrimonial.")
        detail = fields("family|Familia;gross_pnl|PnL bruto|money;wins|Cierres ganadores|count;losses|Cierres perdedores|count;"
                        "win_rate|Win rate de la muestra|percent;expectancy|Expectancy|money;avg_win|Ganancia media de ganadoras|money;"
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
    result = render_table(p, destination, tab, page, "Reportes versionados",
                          fields("id|Reporte;report_type|Tipo;created_at|Publicado|time;state|Estado|status"),
                          fields("period_start|Desde;period_end|Hasta;download|Descarga autenticada|report_download"),
                          identity=False, evidence=False)
    return _action4_card(p) + result + "<a class='text-link' href='/api/reports/weekly/download'>Descargar reporte semanal disponible</a>"

"""Separate experiment participation from measured signal cohorts."""
from datetime import date

from .components import clock_text, e, notice
from .datasets import _lab_cut, _signal_lab_rows


def _count(v):
    if type(v) is not int or v < 0:
        raise ValueError("EXPERIMENT_COUNT_UNVERIFIED")
    return v


def _history(entry):
    if "session_history" not in entry:
        return ""
    from rc6_shadow_runtime.entry_signals import MAX_HISTORY_SESSIONS, checked_session_history

    data = checked_session_history(entry["session_history"], entry["registered"], entry["as_of"])
    if data is None:
        return notice("El recuento por rueda no concilia con el total publicado.")
    html = "<h3>Resultados por rueda</h3>"
    html += (f"<p>{data['active']} casos en seguimiento. El laboratorio conserva el recuento de casos "
             f"finalizados de las últimas {MAX_HISTORY_SESSIONS} ruedas con actividad.</p>")
    if data["prior_retired"]:
        html += f"<p>{data['prior_retired']} casos anteriores sin desglose histórico.</p>"
    if data["expired"]:
        html += f"<p>{data['expired']} casos fuera del período conservado.</p>"
    for key, row in sorted(data["sessions"].items(), reverse=True):
        title = date.fromisoformat(key).strftime("%d/%m/%Y")
        html += (f"<h4>{title} · {row['cases']} casos finalizados</h4>"
                 f"<p>{row['scored']} de {row['evaluations']} evaluaciones con puntaje.</p><ul>")
        for horizon, counts in sorted(row["horizons"].items(), key=lambda x: int(x[0])):
            seconds = int(horizon)
            span = f"{seconds // 60} min" if not seconds % 60 else f"{seconds} s"
            html += (f"<li>{span} · {counts['measured']} con medición · {counts['outside']} fuera de horario"
                     f" · {counts['missing']} sin cotización posterior válida</li>")
        html += "</ul>"
    return html + "<p>Para el detalle, el laboratorio selecciona ejemplos de cada hora de la rueda (ART).</p>"


def _groups(data):
    retained = _count(data["retained"])
    rows = data["groups"]
    if not isinstance(rows, list) or sum(_count(row["cases"]) for row in rows) != retained:
        raise ValueError("EXPERIMENT_SCOPE_MISMATCH")
    cards = []
    for row in rows:
        cases, scored, total = (_count(row[key]) for key in ("cases", "scored", "evaluations"))
        if scored > total or not cases:
            raise ValueError("EXPERIMENT_SCOPE_MISMATCH")
        labels = []
        for horizon, counts in sorted(row["horizons"].items(), key=lambda x:int(x[0])):
            seconds = int(horizon)
            n, missing, other = (_count(counts[k]) for k in ("measured", "unavailable", "other"))
            if seconds <= 0 or n + missing + other != cases:
                raise ValueError("EXPERIMENT_HORIZON_MISMATCH")
            title = f"{seconds // 60} min" if not seconds % 60 else f"{seconds} s"
            line = f"{title} · {n} con medición · {missing} sin horizonte cumplido o libro válido"
            if other:
                line += f" · {other} sin otra evidencia necesaria"
            labels.append(f"<li>{line}</li>")
        cards.append(f"<li data-experiment-cases='{cases}'><h3>{e(row['family'])} · {e(row['strategy'])}</h3>"
                     f"<p>{cases} casos · {scored} de {total} evaluaciones con puntaje</p>"
                     + ("<ul>"+"".join(labels)+"</ul>" if labels else "<p>Pendiente de seguimiento.</p>") + "</li>")
    return (f"<h3 data-experiment-retained='{retained}'>Última muestra conservada · {retained} casos</h3>"
            + ("<ul>" + "".join(cards) + "</ul>" if cards else "<p>Aún sin casos en la muestra.</p>"))


def render_experiments(p):
    panel = "<section class='panel' data-experiment-lab><h2>Experimentos SHADOW</h2>"
    page = _signal_lab_rows(p)
    if not page.as_of or page.total is None:
        return panel + notice(page.reason or "Falta una publicación íntegra del laboratorio.") + "</section>"
    cut, _, _, _ = _lab_cut(p)
    lab = cut["report"]["entry_signal_lab"]
    panel += f"<p>{e(page.source)} · {e(clock_text(page.as_of))}</p>"
    if lab.get("source_read_truncated") is True:
        panel += notice("Muestra parcial. Quedan registros por leer en los próximos ciclos.")
    if lab.get("experiment_coverage") is None and page.empty_message:
        return panel + notice(page.empty_message) + "</section>"
    try:
        seen, registered, groups = (_count(lab[key]) for key in
                                    ("native_decisions_observed","registered","cohort_total"))
        if registered > seen:
            raise ValueError("EXPERIMENT_COUNTER_MISMATCH")
        panel += (f"<p>Acumulado del laboratorio · {seen} decisiones observadas · {registered} casos registrados.</p>"
                  f"<p>Grupos con resultados medidos en el corte · {groups}.</p>")
        if not groups:
            panel += "<p>Para medir un resultado se necesita una variante evaluada y una cotización posterior válida en su horizonte.</p>"
        data = lab.get("experiment_coverage")
        panel += _history(lab)
        panel += _groups(data) if data is not None else notice("La publicación anterior no incluye el desglose de casos por evaluador.")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        panel += notice("El desglose de experimentos no concilia con el total publicado.")
    return (panel + "<p>Cada caso admite varias evaluaciones y horizontes. La muestra no acredita rentabilidad "
            "ni autoriza operaciones. La promoción automática está deshabilitada.</p>"
            "<a class='button' href='/analitica/senales'>Ver señales con medición</a></section>")

"""Technical detail belongs here; no host commands or mutations."""
import json
from pathlib import Path
from shutil import disk_usage

from .components import clock, clock_text, fields, definition_list, detail, e, notice, metric
from .datasets import artifact, config, logs
from .projection import Page, age, UNKNOWN
from .shell import _real_order_receipt
from .view_common import render_table, WORKERS, worker_detail, SOURCES, source_detail


SCHEDULER_DETAIL = fields(
    "as_of|Captura del exportador|datetime;snapshot_budget_seconds|Vigencia aplicable a la captura (s)|count;"
    "enabled|Habilitado;active|Activo;service|Servicio asociado en la captura;execution_label|Ejecución observada;"
    "last_result|Resultado informado por systemd;exec_main_status|Código de salida del servicio;"
    "service_started_clock|Inicio del servicio según systemd|datetime;service_finished_clock|Fin del servicio según systemd|datetime;"
    "next_calendar|Próximo por calendario|datetime;next_monotonic|Próximo por reloj monotónico|datetime;"
    "next_elapse_monotonic|Lectura monotónica original;description|Descripción;reason|Detalle"
)


def _runtime_receipt_clock(state):
    stamped = clock(state.get("heartbeat_at"), include_year=True)
    cut = stamped if stamped != UNKNOWN else "sin reloj verificable"
    grade = state.get("heartbeat_freshness")
    grade_label = {"FRESH": "latido vigente", "STALE": "latido vencido"}.get(grade, "vigencia sin acreditar")
    return f"{cut} · {grade_label}"


def _runtime_status_card(state):
    published = state.get("process_state")
    observed = published if isinstance(published, str) and published not in ("", UNKNOWN) else "sin estado publicado"
    grade = state.get("heartbeat_freshness")
    # A stale RUNNING is a historical receipt, never a current green verdict.
    value = published if grade == "FRESH" else "STALE" if grade == "STALE" else None
    return metric("Último estado publicado del runtime", value,
                  f"observer_state · {observed} · {_runtime_receipt_clock(state)}. No acredita PID físico del host.",
                  kind="status", reason="El latido no acredita el estado vigente del runtime.")


def _orders_counter_card(state):
    count = state.get("real_orders_sent")
    # SQLite's actual integer, not a string coerced or a missing value rounded
    # to zero. A timestamp absent or in the future cannot qualify a count.
    known = type(count) is int and count >= 0 and state.get("heartbeat_age") is not None
    notice = "El último contador no es cero; requiere revisión. " if known and count else ""
    return metric("Último contador de órdenes reales · SQLite", count if known else None,
                  f"{_runtime_receipt_clock(state)}. {notice}Contador factual; desconocido no equivale a cero. No sustituye el recibo independiente de Evidencia.",
                  kind="count", reason="No hay un contador entero de órdenes reales con un corte verificable.")


def render(p, destination, tab):
    if tab == "resumen":
        state = p.runtime
        release, release_gap = p.release_evidence
        try:
            storage = disk_usage(p.store.path.parent).free / 1024**3 if p.store.connection else None
        except OSError:
            storage = None
        cards = "".join((_runtime_status_card(state),
                         metric("Lectura SQLite", "Disponible" if p.store.connection else None, "AVAILABLE · sólo lectura (mode=ro / query_only)",
                                reason="DATABASE_READ_UNAVAILABLE"),
                         metric("Dashboard", "Vista servida", "REQUEST_RENDERED · esta solicitud, sin certificar runtime del host"),
                         metric("Disco del volumen SQLite (GiB libres)", storage, "Medido al renderizar",
                                kind="number", reason="El dashboard no pudo medir el volumen de observer_v17.db."),
                         metric("Imagen acreditada por Deploy V2", release.get("image_id"),
                                f"SHA {release['deployment_sha']} · {clock_text(release['recorded_at'])}" if release else
                                "data/deploy/CURRENT_STATE_V2.json", reason=release_gap)))
        return "<div class='metric-grid'>" + cards + "</div>" + render_table(
            p, destination, tab, p.workers(), "Salud crítica", WORKERS, worker_detail, identity=False, evidence=False)
    if tab == "salud":
        state = p.runtime
        worker_page = p.workers()
        worker_states = {row.get("worker"): row.get("state") for row in worker_page.rows}
        shadow = next((row for row in worker_page.rows if row.get("worker") == "Aprendizaje SHADOW"), {})
        prior_safety = (shadow.get("prior_safety") or {}).get("state")
        safety_notice = (notice(shadow["code"], critical=prior_safety == "PRIOR_UNSAFE_OBSERVATION")
                         if prior_safety in ("PRIOR_UNSAFE_OBSERVATION", "PRIOR_SAFETY_UNKNOWN") else "")
        cards = "".join((metric("Heartbeat del observer", state.get("heartbeat_freshness"),
                                "observer_state · reloj de proceso", kind="status"),
                         _orders_counter_card(state),
                         metric("Selector operativo PAPER", worker_states.get("Selector operativo PAPER"),
                                "Prioridad de observación; sin autoridad BUY", kind="status"),
                         metric("Aprendizaje SHADOW", worker_states.get("Aprendizaje SHADOW"),
                                "Laboratorio; sin efecto sobre admisión PAPER", kind="status")))
        return safety_notice + "<div class='metric-grid'>" + cards + "</div>" + render_table(
            p, destination, tab, worker_page, "Salud de runtime y workers", WORKERS, worker_detail,
            identity=False, evidence=False,
            note="Integraciones tiene su propia vista. Un heartbeat o un HTTP 200 no acreditan actividad PAPER ni fills.")
    if tab == "integraciones":
        if getattr(p, "source_archive", False):
            return ("<p><a class='button' href='/sistema/integraciones'>Volver a integraciones activas</a></p>"
                    + render_table(p, destination, tab, p.sources(), "Recibos de integración · archivo histórico",
                                    SOURCES, lambda row: (*fields("source|Fuente original registrada"), *source_detail(row)),
                                    identity=False, evidence=False,
                                    note="Recibos conservados con procedencia, reloj y estado observado originales. "
                                         "No constituyen salud actual ni acreditan acceso, cotización o admisión PAPER."))
        archive = ("<p><a class='text-link' href='/sistema/integraciones?source_archive=1'>Consultar archivo histórico de integraciones</a></p>"
                   if getattr(p, "native_source_scope", getattr(p, "market_provider", None) == "IOL_REST") else "")
        return render_table(p, destination, tab, p.sources(), "Salud de integración · sin autoridad BUY", SOURCES,
                            source_detail, identity=False, evidence=False,
                            note="El estado vigente depende de la frescura y del alcance del chequeo. El último estado registrado se conserva como texto del recibo, no como veredicto actual. Un chequeo de integración no acredita cotización ni admisión PAPER.") + archive
    if tab == "workers":
        return render_table(p, destination, tab, p.workers(critical=False), "Workers & lag", WORKERS,
                            worker_detail, identity=False, evidence=False,
                            note="Fuentes de observación de los workers del dashboard, no un censo de procesos o hilos del host. El estado vigente se separa del último estado publicado; consultá Scheduler para los timers y sus servicios.")
    if tab == "scheduler":
        page = artifact(p, "scheduler")
        for row in page.rows:
            if row.get("next_elapse_monotonic") == "infinity":
                row["next_elapse_monotonic"] = "Sin plazo monotónico programado (systemd informa infinity)"
        return render_table(p, destination, tab, page, "Scheduler · snapshot read-only",
                            fields("unit|Unidad / job;state|Estado|status;freshness|Vigencia de la captura|status;next_run|Próximo disparo en la captura|datetime;last_run|Último disparo en la captura|datetime"),
                            lambda row: tuple(field for field in SCHEDULER_DETAIL
                                              if row.get(field.key) not in (None, "") or row.get(field.key + "_reason")),
                            identity=False, evidence=False,
                            note="Timers porota-* del exportador y servicio asociado, no un censo de procesos. El próximo disparo informado en la captura usa el primero de los relojes disponibles. Los tiempos de un snapshot vencido se conservan como evidencia histórica; activo no equivale a ejecución exitosa.")
    if tab == "evidencia":
        receipt, _ = _real_order_receipt(p.runtime, p.release_evidence)
        from rc6_shadow_runtime.persistence import DASHBOARD_GENERATIONS_RETAINED
        live = p.shadow
        cut = live if p.shadow_fresh else p.shadow_history
        pointer, manifest = cut.get("pointer", {}), cut.get("manifest", {})
        report, status = cut.get("report", {}), cut.get("status", {})
        selector = p.paper_selection_worker()
        selector_evidence = definition_list(selector, fields(
            "state|Estado del selector|status;source|Fuente del selector;as_of|Reloj del selector|datetime;"
            "age_seconds|Edad del recibo del selector (s)|number;freshness|Vigencia del selector|status"))
        if selector.get("detail", {}).get("recibo_selección"):
            selector_evidence += detail(selector, fields(
                "last_success_at|Última publicación de selección|datetime;"
                "detail.recibo_selección.sha256|Huella del recibo de selección;"
                "detail.recibo_selección.file|Archivo del recibo de selección"),
                "sistema-selector-paper", 1, label="Recibo del selector PAPER")
        timing = p.paper_selector_timing
        scope = ("Recibo histórico PAPER · no constituye timing vigente de rueda."
                 if timing.get("state") == "HISTORICAL_RECEIPT" else
                 "Tiempo de cálculo del selector PAPER · recibo vinculado al corte; PID físico no acreditado desde el dashboard.")
        selector_evidence += "<h3>Timing del selector PAPER</h3><p>" + e(scope) + "</p>"
        selector_evidence += definition_list(timing, fields(
            "state|Estado del timing|status;reason|Motivo;phase|Fase observada;"
            "source_as_of|Reloj del corte|datetime;completed_at|Fin del cálculo|datetime;"
            "selector_wall_seconds|Tiempo total (s)|number;selector_cpu_seconds|CPU total (s)|number;"
            "poll_seconds|Cadencia configurada (s)|number"))
        if pointer and manifest and age(report.get("as_of"), p.now) is not None:
            quality = report.get("input_quality")
            truncated = quality.get("observation_read_truncated") if isinstance(quality, dict) else None
            row = {"state": cut["state"], "generation_id": pointer["generation_id"],
                   "sequence": pointer["sequence"], "manifest_digest": pointer["manifest_sha256"],
                   "source_watermark": manifest.get("source_watermark"), "configuration_fingerprint": manifest.get("configuration_fingerprint"),
                   "members": manifest.get("files"), "as_of": report.get("as_of"),
                   "age_seconds": age(report.get("as_of"), p.now),
                   "observation_coverage": ("Parcial" if truncated is True else "Completa en el universo leído" if truncated is False else
                                            "El informe no acredita si se truncó la muestra."),
                   "retention": f"Política de publicación de CURRENT.json: hasta {DASHBOARD_GENERATIONS_RETAINED} generaciones.",
                   "ack": "El manifiesto de selección no publica pins ni acuses de lectura.",
                   "preopen_file": report.get("preopen_file") or "Este corte no referencia un archivo de preapertura.",
                   "preopen_digests": status.get("preopen_digests") or "El estado del corte no publica huellas por carril."}
            integrity = definition_list(row, fields("state|Alcance del manifiesto integral|status;"
                "as_of|Reloj de la generación integral|datetime;age_seconds|Edad de la generación integral (s)|number"))
            integrity += detail(row, fields("observation_coverage|Cobertura de observaciones;generation_id|Generation ID;sequence|Sequence|count;manifest_digest|Manifest digest;source_watermark|Source watermark;configuration_fingerprint|Configuration fingerprint;members|Hashes del informe y del estado;retention|Retención del escritor;ack|Pins y acuses;preopen_file|Archivo de preapertura;preopen_digests|Huellas de preapertura por carril"),
                                "sistema-evidencia", 1, label="Detalle de la generación integral")
        else:
            integrity = notice("No hay un manifiesto íntegro que acredite los metadatos de esta generación. "
                               + str(cut.get("reason") or "Sin recibo del lector."))
        return (f"<section class='panel' id='evidencia-ordenes-reales'><h2>Evidencia de órdenes reales</h2>"
                f"<p>{e(receipt)}</p></section>"
                "<section class='panel'><h2>Validación PAPER</h2>"
                "<p>Los hitos separan implementación, revisión actual y campaña de poscierre. "
                "M10 y M11 mantienen el bloqueo de órdenes reales.</p>"
                "<a class='text-link' href='/sistema/validacion'>Ver hitos M0–M11</a></section>"
                "<section class='panel' id='evidencia-selector-paper'><h2>Selector operativo PAPER</h2>"
                + selector_evidence + "</section>"
                "<section class='panel' id='evidencia-archivo-shadow'><h2>Archivo integral SHADOW</h2>"
                + integrity + "</section>")
    if tab == "validacion":
        from .views_validation import render as render_validation
        return render_validation(p)
    if tab == "backups":
        try:
            policy = json.loads((Path(__file__).resolve().parents[1] /
                                 "ops/policy/rc6-disk-housekeeping-v1.json").read_text(encoding="utf-8"))
            suspended = policy["backups"]["suspended"] is True
        except (OSError, ValueError, KeyError, TypeError):
            suspended = False
        if suspended:
            page = Page("ops/policy/rc6-disk-housekeeping-v1.json",
                        [{"store": store, "state": "SUSPENDED_BY_OPERATOR",
                          "reason": "La política suspendió la generación de backups de este almacén."}
                         for store in ("general", "paper", "history")], 3, "AVAILABLE")
            return notice("Generación de backups suspendida por decisión del operador. "
                          "Esta vista no acredita el borrado de archivos previos; consultar el recibo de host.") + render_table(
                p, destination, tab, page, "Backups · política vigente",
                fields("store|Almacén;state|Estado|status"), fields("reason|Motivo"),
                identity=False, evidence=False)
        return render_table(p, destination, tab, artifact(p, "backups"), "Backups & protected stores",
                            fields("store|Store;state|Estado|status;last_backup_at|Último backup|time;coverage|Coverage;protected|Protegido"),
                            fields("last_checkpoint_at|Checkpoint|time;retention|Retención;reason|Excepción"))
    if tab == "logs":
        return render_table(p, destination, tab, logs(p), "Logs sanitizados · últimas 10 líneas",
                            fields("state|Alcance|status;line|Mensaje"),
                            lambda row: fields("source|Fuente del extracto;as_of|Hora registrada|datetime;release|SHA registrado")
                            + (fields("wait_ms|Espera de escritura SQLite (ms)|number") if row.get("wait_ms") else ()),
                            note="Cada línea conserva su propia evidencia. Sin hora y SHA no se atribuye al proceso actual.",
                            identity=False, evidence=False) + "<a class='text-link' href='/api/trader/logs/download'>Descargar últimas líneas sanitizadas</a>"
    return render_table(p, destination, tab, config(p), "Configuración efectiva no secreta", fields("setting|Setting;value|Valor;origin|Origen;state|Estado|status"),
                        identity=False, evidence=False,
                        note="Configuración no secreta; los modos operativos continúan usando observer_state como autoridad.")

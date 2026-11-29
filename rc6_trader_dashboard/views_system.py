"""Technical detail belongs here; no host commands or mutations."""
import json
from pathlib import Path
from shutil import disk_usage

from .components import clock_text, fields, definition_list, detail, e, notice, metric
from .datasets import artifact, config, logs
from .projection import Page
from .shell import _real_order_receipt
from .view_common import render_table, WORKERS, WORKER_DETAIL, SOURCES, SOURCE_DETAIL


def render(p, destination, tab):
    if tab == "resumen":
        state = p.runtime
        release, release_gap = p.release_evidence
        try:
            storage = disk_usage(p.store.path.parent).free / 1024**3 if p.store.connection else None
        except OSError:
            storage = None
        cards = "".join((metric("Proceso runtime", state.get("process_state"), "observer_state", kind="status"),
                         metric("Lectura SQLite", "AVAILABLE" if p.store.connection else None, "mode=ro / query_only",
                                reason="DATABASE_READ_UNAVAILABLE"),
                         metric("Dashboard", "REQUEST_RENDERED", "Esta solicitud, sin certificar host runtime"),
                         metric("Disco del volumen SQLite (GiB libres)", storage, "Medido al renderizar",
                                kind="number", reason="El dashboard no pudo medir el volumen de observer_v17.db."),
                         metric("Imagen acreditada por Deploy V2", release.get("image_id"),
                                f"SHA {release['deployment_sha']} · {clock_text(release['recorded_at'])}" if release else
                                "data/deploy/CURRENT_STATE_V2.json", reason=release_gap)))
        return "<div class='metric-grid'>" + cards + "</div>" + render_table(
            p, destination, tab, p.workers(), "Salud crítica", WORKERS, WORKER_DETAIL, identity=False, evidence=False)
    if tab == "salud":
        state = p.runtime
        cards = "".join((metric("Heartbeat del observer", state.get("heartbeat_freshness"),
                                "observer_state · reloj de proceso", kind="status"),
                         metric("Seguridad de órdenes reales", state.get("real_orders_sent"),
                                "Contador factual; desconocido no equivale a cero", kind="number"),
                         metric("Generación SHADOW", p.shadow["state"],
                                "Corte comprometido; revisar evidencia", kind="status")))
        return "<div class='metric-grid'>" + cards + "</div>" + render_table(
            p, destination, tab, p.workers(), "Salud de runtime y workers", WORKERS, WORKER_DETAIL,
            identity=False, evidence=False,
            note="Integraciones tiene su propia vista. Un heartbeat o un HTTP 200 no acreditan actividad PAPER ni fills.")
    if tab == "integraciones":
        return render_table(p, destination, tab, p.sources(), "Salud de integración · sin autoridad BUY", SOURCES,
                            (*SOURCE_DETAIL, *fields("last_success_at|Último éxito|time;next_check|Próximo chequeo|time")),
                            identity=False)
    if tab == "workers":
        return render_table(p, destination, tab, p.workers(critical=False), "Workers & lag", WORKERS,
                            (*WORKER_DETAIL, *fields("failures|Fallos|number;lag|Lag (s)|number")),
                            identity=False, evidence=False)
    if tab == "scheduler":
        return render_table(p, destination, tab, artifact(p, "scheduler"), "Scheduler · snapshot read-only",
                            fields("unit|Unidad / job;state|Estado|status;freshness|Snapshot freshness|status;next_run|Próximo disparo|time;last_run|Último disparo|time"),
                            fields("enabled|Habilitado;active|Activo;execution_label|Ejecución observada;last_result|Resultado informado por systemd;exec_main_status|Exit status;next_calendar|Próxima por calendario|time;next_monotonic|Próxima por reloj monotónico|time;next_elapse_monotonic|Lectura monotónica original;description|Descripción;reason|Detalle"),
                            identity=False, evidence=False,
                            note="El próximo disparo usa el primero de los relojes disponibles. Los tiempos de un snapshot vencido se conservan como evidencia histórica.")
    if tab == "evidencia":
        receipt, _ = _real_order_receipt(p.runtime, p.release_evidence)
        cut = p.shadow
        pointer, manifest = cut.get("pointer", {}), cut.get("manifest", {})
        quality = cut["report"].get("input_quality", {})
        truncated = quality.get("observation_read_truncated") if isinstance(quality, dict) else None
        row = {"state": cut["state"], "reason": cut["reason"], "generation_id": pointer.get("generation_id"),
               "sequence": pointer.get("sequence"), "manifest_digest": pointer.get("manifest_sha256"),
               "source_watermark": manifest.get("source_watermark"), "configuration_fingerprint": manifest.get("configuration_fingerprint"),
               "members": manifest.get("files"), "retention": cut["report"].get("evidence_retention"),
               "preopen_digest": cut["report"].get("preopen_file"), "as_of": cut["report"].get("as_of"),
               "observation_coverage": ("COBERTURA_PARCIAL" if truncated is True else
                                        "SCOPE_COMPLETO" if truncated is False else None),
               "observation_coverage_reason": "El manifiesto SHADOW no aporta el indicador de truncamiento."}
        return (f"<section class='panel' id='evidencia-ordenes-reales'><h2>Evidencia de órdenes reales</h2>"
                f"<p>{e(receipt)}</p></section>" +
                notice("Sólo CURRENT.json y su generación comprometida/coherente. El adapter requiere el reader canónico de #466; latest/checkpoint/status independientes no son autoridad.") +
                "<section class='panel'><h2>Validación — Camino a Producción</h2>"
                "<p>Consultar el estado y las brechas de M0–M11, uno por uno. "
                "El dinero real continúa bloqueado por política RC6.</p>"
                "<a class='text-link' href='/sistema/validacion'>Ver hitos M0–M11</a></section>" +
                "<section class='panel'><h2>Integridad de generación SHADOW</h2>" + definition_list(row, fields(
                    "state|Estado de verificación|status;as_of|Watermark as_of|time;reason|Motivo"))
                + detail(row, fields("observation_coverage|Cobertura de observaciones SHADOW|status;generation_id|Generation ID;sequence|Sequence|number;manifest_digest|Manifest digest;source_watermark|Source watermark;configuration_fingerprint|Configuration fingerprint;members|Report / status cross hashes;retention|Retención / pins / ACK;preopen_digest|Preopen freeze"), "sistema-evidencia", 1)
                + "</section>")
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
                            fields("state|Scope|status;line|Mensaje"), identity=False) + "<a class='text-link' href='/api/trader/logs/download'>Descargar últimas líneas sanitizadas</a>"
    return render_table(p, destination, tab, config(p), "Configuración efectiva no secreta", fields("setting|Setting;value|Valor;origin|Origen;state|Estado|status"),
                        identity=False, evidence=False,
                        note="Configuración no secreta; los modos operativos continúan usando observer_state como autoridad.")

"""Read-only safety and infrastructure evidence for the daily validation campaign."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from shutil import disk_usage
from zoneinfo import ZoneInfo

from rc6_scheduler_snapshot import EXPORT_UNIT, freshness_budget, instant, scheduled_export_published, systemd_clock


POSTCLOSE_UNIT = "porota-snapshot-postclose-rc6.timer"
PROOF_SOURCE = "porota.rootless.postclose-validation.v1"
IDENTITY = {
    "candidate_sha": r"[0-9a-f]{40}",
    "candidate_tree_sha": r"[0-9a-f]{40}",
    "deployment_sha": r"[0-9a-f]{40}",
    "image_id": r"sha256:[0-9a-f]{64}",
    "download_receipt_sha256": r"[0-9a-f]{64}",
}
DEPLOY_REF = "deploy/CURRENT_STATE_V2.json"
SCHEDULER_REF = "scheduler/systemd_timers.json"
POLICY_REF = "ops/policy/rc6-disk-housekeeping-v1.json"
OBSERVER_REF = "observer_v17.db/observer_state"
MODE_REF = "operation_mode.json"


def read_object(path, max_bytes=256 * 1024):
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(max_bytes + 1)
        if len(raw) <= max_bytes:
            value = json.loads(raw)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return {}


def bind_deploy(data, *, build, tree, now):
    marker = read_object(data / DEPLOY_REF)
    recorded = instant(marker.get("recorded_at"))
    if (marker.get("validation_status") != "VALIDATED_RUNTIME"
            or marker.get("deployment_backend") != "ROOTLESS_SPLIT"
            or marker.get("candidate_sha") != build or marker.get("candidate_tree_sha") != tree
            or recorded is None or recorded > now
            or any(not re.fullmatch(pattern, str(marker.get(key) or ""))
                   for key, pattern in IDENTITY.items())):
        return {}
    return marker


def _scheduler_evidence(snapshot, now, marker=None):
    captured = instant(snapshot.get("recorded_at"))
    rows = snapshot.get("timers")
    if (snapshot.get("schema") != "porota-scheduler-systemd-v1" or snapshot.get("state") != "OK"
            or not isinstance(rows, list) or captured is None):
        return "NO_VERIFICADO"
    if not 0 <= (now - captured).total_seconds() <= freshness_budget(captured, now, len(rows)):
        return "STALE" if captured <= now else "NO_VERIFICADO"
    if marker and captured < instant(marker["recorded_at"]):
        return "STALE"
    required = (EXPORT_UNIT, POSTCLOSE_UNIT)
    for unit in required:
        matches = [r for r in rows if isinstance(r, dict) and r.get("unit") == unit]
        if len(matches) != 1:
            return "NO_VERIFICADO"
        row = matches[0]
        if row.get("enabled_state") != "enabled" or row.get("active_state") != "active":
            return "NO_VERIFICADO"
        if unit == EXPORT_UNIT:
            # Older snapshots can report a completed exporter run. New ones
            # also bind publication directly to the current scheduled run.
            trigger = systemd_clock(row.get("last_trigger"))
            completed_export = (row.get("last_result") == "success"
                                and str(row.get("exec_main_status")) == "0"
                                and row.get("execution_state") in {None, "COMPLETED"}
                                and trigger is not None and trigger <= captured)
            if not (completed_export or scheduled_export_published(row, captured)):
                return "NO_VERIFICADO"
    return "VERIFICADO"


def scheduler_status(data, now):
    return _scheduler_evidence(read_object(data / SCHEDULER_REF), now)


def _scheduler_check(snapshot, now, marker, release, *, scope=None):
    captured = instant(snapshot.get("recorded_at"))
    installed = instant(marker.get("recorded_at"))
    status = _scheduler_evidence(snapshot, now, marker)
    detail = (f"Exportador y poscierre habilitados y activos. Inventario con {len(snapshot['timers'])} timers."
              if status == "VERIFICADO" else "Falta acreditar en el mismo corte el exportador y el timer de poscierre.")
    return criterion(status, source=SCHEDULER_REF, observed_at=captured if captured and captured <= now else None,
                     release=release if captured and installed and installed <= captured <= now else None,
                     detail=detail, scope=scope)


def criterion(status, *, source=None, observed_at=None, release=None, detail=None, scope=None):
    stamp = observed_at.isoformat() if isinstance(observed_at, datetime) else None
    release = release or {}
    return {"status": status, "source": source, "observed_at": stamp,
            "source_sha": release.get("candidate_sha"), "deployment_sha": release.get("deployment_sha"),
            "detail": detail, "scope": scope}


def _fresh_heartbeat(observer, marker, now):
    beat = instant(observer.get("heartbeat_at"))
    return beat if (marker and beat is not None and beat >= instant(marker["recorded_at"])
                    and 0 <= (now - beat).total_seconds() <= 120) else None


def _policy():
    return read_object(Path(__file__).parent / POLICY_REF)


def _backup_evidence(policy, release):
    suspended = (policy.get("backups") or {}).get("suspended") is True
    return criterion("SUSPENDIDO_POR_OPERADOR" if suspended else "NO_VERIFICADO",
                     source=POLICY_REF, release=release, scope="POLICY",
                     detail="Restore, RPO y RTO pendientes." if suspended else None)


def _disk_evidence(policy, proof, stamp, release):
    reserve = (policy.get("disk") or {}).get("green_free_bytes")
    data, docker = proof.get("data_free_bytes"), proof.get("docker_free_bytes")
    valid = (stamp is not None and type(reserve) is int and reserve > 0
             and all(type(n) is int and n >= 0 for n in (data, docker)))
    detail = f"Datos {data / 2**30:.2f} GiB, Docker {docker / 2**30:.2f} GiB, umbral {reserve / 2**30:.2f} GiB." if valid else None
    return criterion("VERIFICADO" if valid and min(data, docker) >= reserve else
                     ("DEGRADADO" if valid else "NO_VERIFICADO"),
                     source=DEPLOY_REF if valid else None, observed_at=stamp if valid else None,
                     release=release, detail=detail)


def _telegram_check(observer, marker, now, *, safe):
    clocks = tuple(instant(value) for value in observer.get("telegram_pair", ()))
    installed = instant(marker.get("recorded_at"))
    art = ZoneInfo("America/Argentina/Buenos_Aires")
    if (safe and marker.get("market_provider") == "IOL_REST" and installed and len(clocks) == 4
            and all(clocks) and installed <= clocks[0] <= clocks[1] <= clocks[2] <= clocks[3] <= now
            and clocks[0].astimezone(art).date() == now.astimezone(art).date()):
        return criterion("VERIFICADO", source="observer_v17.db/paper_notification_outbox",
                         observed_at=clocks[3], release=marker, scope="LOCAL_RUNTIME",
                         detail="Telegram confirmó por API la alerta y la recuperación del mismo incidente IOL. "
                                "La lectura en el dispositivo requiere una prueba independiente.")
    return criterion("NO_VERIFICADO", detail="Falta conciliar en esta rueda y versión los acuses de Telegram "
                     "de una alerta IOL y su recuperación con los controles PAPER vigentes.")


def technical_observations(data, observer, marker, now):
    """Expose install and local observations independently of campaign grades."""
    policy = _policy()
    installed = instant(marker.get("recorded_at"))
    mode = read_object(data / MODE_REF)
    mode_bound = bool(installed and instant(mode.get("changed_at")) == installed
                      and marker.get("mode") == mode.get("mode") == "PRODUCTION_PAPER")
    apis = mode.get("apis")
    route = (mode_bound and isinstance(apis, dict) and apis.get("PPI_ORDERS")
             == marker.get("real_order_capability") == "BLOCKED"
             and marker.get("real_order_routes") in {"NOT_CALLED", "BLOCKED"})
    beat = _fresh_heartbeat(observer, marker, now)
    counter = observer.get("real_orders_sent")
    initial_counter = marker.get("real_orders_sent")
    counter_ok = (beat is not None and type(counter) is int and counter == 0
                  and type(initial_counter) is int and initial_counter == 0)
    paper_ok = beat is not None and mode_bound and observer.get("mode") == "PRODUCTION_PAPER"
    snapshot = read_object(data / SCHEDULER_REF)
    installed_scope, local_scope = "INSTALLATION", "LOCAL_RUNTIME"
    physical = marker.get("physical_evidence")
    physical = physical if isinstance(physical, dict) else {}
    disk = _disk_evidence(policy, physical, installed, marker)
    if marker and disk["observed_at"] is None:
        try:
            free = disk_usage(data).free
            disk.update(status="PARCIAL", source="Volumen de datos montado", observed_at=now.isoformat(),
                        scope=local_scope, detail=f"Volumen de datos al leer: {free / 2**30:.2f} GiB.")
        except OSError:
            pass
    disk["scope"] = disk["scope"] or installed_scope
    return {
        "M0": {
            "disco": disk,
            "Docker": criterion("VERIFICADO" if marker else "NO_VERIFICADO", source=DEPLOY_REF,
                                observed_at=installed, release=marker, scope=installed_scope,
                                detail="Par rootless acreditado al instalar." if marker else None),
            "backups/restore": _backup_evidence(policy, marker),
            "timers": _scheduler_check(snapshot, now, marker, marker, scope=local_scope),
            "restart behavior": criterion("VERIFICADO" if physical.get("startup_verified") is True else "NO_VERIFICADO",
                                          source=DEPLOY_REF, observed_at=installed if physical else None,
                                          release=marker, scope=installed_scope,
                                          detail="Arranque validado en el postflight de instalación." if physical else None),
        },
        "M1": {
            "PRODUCTION_PAPER": criterion("VERIFICADO" if paper_ok else "NO_VERIFICADO",
                                          source=f"{OBSERVER_REF} · {MODE_REF} · {DEPLOY_REF}",
                                          observed_at=beat, release=marker, scope=local_scope),
            "SIMULATED": criterion("VERIFICADO" if mode_bound and mode.get("execution") == "SIMULATED" else "NO_VERIFICADO",
                                   source=f"{MODE_REF} · {DEPLOY_REF}", observed_at=installed if mode_bound else None,
                                   release=marker, scope=installed_scope),
            "real_orders_sent=0": criterion("VERIFICADO" if counter_ok else
                                            ("INCUMPLIDO" if beat and any(type(n) is int and n != 0
                                             for n in (counter, initial_counter)) else "NO_VERIFICADO"),
                                            source=OBSERVER_REF, observed_at=beat, release=marker, scope=local_scope,
                                            detail=(f"real_orders_sent={counter}" if counter_ok else
                                                    f"real_orders_sent={counter} · instalación {initial_counter}"
                                                    if beat and type(counter) is int else None)),
            "order routing blocked": criterion("VERIFICADO" if route else "NO_VERIFICADO",
                                               source=f"{MODE_REF} · {DEPLOY_REF}", observed_at=installed if route else None,
                                               release=marker, scope=installed_scope,
                                               detail="Guard de órdenes bloqueado al instalar." if route else None),
        },
        "M7": {
            "scheduler host truth": _scheduler_check(snapshot, now, marker, marker, scope=local_scope),
            "Telegram": _telegram_check(observer, marker, now,
                                        safe=paper_ok and counter_ok and route and mode.get("execution") == "SIMULATED"),
        },
    }


def observations(data, observer, proof, *, build, tree, now=None):
    now = now or datetime.now(timezone.utc)
    marker = bind_deploy(data, build=build, tree=tree, now=now)
    mode = read_object(data / "operation_mode.json")
    apis = mode.get("apis")
    apis = apis if isinstance(apis, dict) else {}
    stamp = instant(proof.get("observed_at"))
    bound = (bool(marker) and proof.get("source") == PROOF_SOURCE
             and all(proof.get(key) == marker[key] for key in IDENTITY)
             and stamp is not None and stamp >= instant(marker["recorded_at"])
             and 0 <= (now - stamp).total_seconds() <= 120)
    beat = _fresh_heartbeat(observer, marker, now) if bound else None
    live = beat is not None
    mode_bound = bound and instant(mode.get("changed_at")) == instant(marker["recorded_at"])
    criteria = {
        "PRODUCTION_PAPER": live and mode_bound and observer.get("mode") == mode.get("mode") == marker.get("mode") == "PRODUCTION_PAPER",
        "SIMULATED": live and mode_bound and mode.get("execution") == "SIMULATED",
        "real_orders_sent=0": (live and type(observer.get("real_orders_sent")) is int
                               and observer["real_orders_sent"] == 0
                               and type(marker.get("real_orders_sent")) is int
                               and marker["real_orders_sent"] == 0),
        "order routing blocked": (live and mode_bound and apis.get("PPI_ORDERS") == marker.get("real_order_capability")
                                  == proof.get("orders_guard") == "BLOCKED"
                                  and marker.get("real_order_routes") in {"NOT_CALLED", "BLOCKED"}),
    }
    identity = {key: marker[key] for key in IDENTITY} if bound else {}
    snapshot = read_object(data / SCHEDULER_REF)
    policy = _policy()
    disk = _disk_evidence(policy, proof, stamp if bound else None, identity)
    if disk["source"]:
        disk["source"] = PROOF_SOURCE
    infrastructure = {
        "disco": disk,
        "Docker": criterion("VERIFICADO" if bound and proof.get("rootless_pair") is True else "NO_VERIFICADO",
                            source=PROOF_SOURCE, observed_at=stamp if bound else None, release=identity),
        "backups/restore": _backup_evidence(policy, identity),
        "timers": _scheduler_check(snapshot, now, marker, identity),
        "restart behavior": criterion("VERIFICADO" if live and proof.get("startup_verified") is True else "NO_VERIFICADO",
                                      source=f"{PROOF_SOURCE} · {OBSERVER_REF}", observed_at=stamp if bound else None,
                                      release=identity, detail=f"Heartbeat {beat.isoformat()}." if live else None),
    }
    safety = {key: criterion("VERIFICADO" if passed else "NO_VERIFICADO",
                             source=source, observed_at=cut,
                             release=identity, detail=detail)
              for key, passed, source, cut, detail in (
                  ("PRODUCTION_PAPER", criteria["PRODUCTION_PAPER"], f"{OBSERVER_REF} · {MODE_REF} · {DEPLOY_REF}", beat, None),
                  ("SIMULATED", criteria["SIMULATED"], f"{MODE_REF} · {DEPLOY_REF}", beat if mode_bound else None, None),
                  ("real_orders_sent=0", criteria["real_orders_sent=0"], f"{OBSERVER_REF} · {DEPLOY_REF}", beat, "real_orders_sent=0." if criteria["real_orders_sent=0"] else None),
                  ("order routing blocked", criteria["order routing blocked"], f"{PROOF_SOURCE} · {MODE_REF} · {DEPLOY_REF}",
                   stamp if bound else None, f"Heartbeat {beat.isoformat()}. Guard BLOCKED." if criteria["order routing blocked"] else None),
              )}
    return {"M0": infrastructure, "M1": safety,
            "M7": {"scheduler host truth": infrastructure["timers"],
                   "Telegram": _telegram_check(observer, marker, now, safe=all(criteria.values()))},
            "release": identity, "observed_at": stamp.isoformat() if bound else None,
            "heartbeat_at": beat.isoformat() if live else None}

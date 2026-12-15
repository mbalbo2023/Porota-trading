"""Read-only RC6 evaluator with explicit evidence truth labels."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import math
import os
import sqlite3
import stat
from pathlib import Path
from zoneinfo import ZoneInfo

from em_validation_campaign_rc6 import MILESTONES, MILESTONE_BY_CODE, latest_by_milestone
from rc6_scheduler_snapshot import instant
from rc6_dynamic_universe.sources import _canonical_identity
from rc6_validation_runtime import IDENTITY, criterion, read_object
from rc6_validation_truth import historical_claim, implementation_status
from iol_rest_readonly_rc6 import SOURCE as IOL_REST
from cg_paper_workspace import database_path


def _db_path():
    return os.getenv("POROTA_PAPER_DB") or str(database_path())


def _db_ok(*, deep=False):
    path = Path(_db_path())
    if not path.exists():
        return False, "Base PAPER no encontrada"
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3) as conn:
            if deep:
                value = conn.execute("PRAGMA quick_check").fetchone()
                return bool(value and value[0] == "ok"), str(value[0] if value else "sin resultado")
            value = conn.execute("SELECT 1 FROM observer_state WHERE id=1").fetchone()
        return bool(value and value[0] == 1), "OBSERVER_ROW_READ_ONLY"
    except Exception as exc:
        return False, type(exc).__name__


def _observer_evidence(db_path=None, *, timeout=3):
    path = Path(db_path or _db_path())
    if not path.exists():
        return {}
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT mode,process_state,session_state,ppi_auth,heartbeat_at,"
                "last_market_data_at,real_orders_sent FROM observer_state WHERE id=1"
            ).fetchone()
        return dict(row) if row else {}
    except Exception:
        return {}


FUTURE_MILESTONES = frozenset({"M10", "M11"})
IOL_CACHE = "market/iol_shadow_latest.json"
IOL_REVIEW = "iol_shadow_validation_latest.json"
IOL_REVIEW_SCHEMA = "rc6.iol-shadow-validation.v1"
IOL_EXCLUSIONS = frozenset({"PREVIOUS", "ABSENT", "DUPLICATE", "SOURCE", "CAPTURE_CLOCK",
                            "UNAVAILABLE", "SOURCE_CLOCK", "PRICE", "IDENTITY"})
_SIZE_LIMIT = 48 * 1024**2
_ART = ZoneInfo("America/Argentina/Buenos_Aires")

# Each missing exit has its own cause. Activity, a working UI or a successful
# deployment cannot supply the independent evidence required by another exit.
PENDING_CRITERIA = {
    "M0": {"disco": "Falta medir capacidad de datos y Docker en el mismo corte.",
           "Docker": "Falta el recibo del par rootless instalado.",
           "backups/restore": "Falta una restauración probada con RPO y RTO.",
           "timers": "Falta el inventario vigente del scheduler del host.",
           "restart behavior": "Falta el recibo de arranque y continuidad del runtime."},
    "M1": {"PRODUCTION_PAPER": "Falta vincular modo y heartbeat al release instalado.",
           "SIMULATED": "Falta el recibo de ejecución simulada del release.",
           "real_orders_sent=0": "Falta un contador cero con heartbeat vigente.",
           "order routing blocked": "Falta el recibo del guard de órdenes reales bloqueado."},
    "M2": {"IOL REST read-only": "Falta una lectura de mercado IOL ligada a esta instalación PAPER con guard bloqueado y contador cero.",
           "Contract Evidence": "Falta el recibo contractual por variante exacta.",
           "calendario": "Falta la autoridad de horario por mercado, familia y plazo.",
           "instrument identity": "Falta la procedencia de identidad por variante exacta.",
           "settlement": "Falta la autoridad contractual de liquidación por variante."},
    "M3": {"freshness": "Falta el pulso de preapertura con su sesión esperada.",
           "depth/density": "Falta el denominador de barras por clave exacta.",
           "sampled semantics": "Falta el recibo que separa muestras locales de barras certificadas por la fuente.",
           "no lookahead": "Falta conciliar fecha de valuación, primera recepción y decisión.",
           "market publication provenance": "Falta la publicación diaria certificada de la fuente operativa."},
    "M4": {"multiple sessions": "El número de ruedas observadas requiere una revisión de estabilidad.",
           "no anomalous restarts": "Falta conciliar arranques y continuidad de estado entre ruedas.",
           "daily reconciliation": "Faltan los dos límites de posiciones y la conciliación por rueda.",
           "useful alerts": "Falta el recibo de alertas y su resolución."},
    "M5": {"bid/ask": "Falta conciliar cada fill con su libro contemporáneo y profundidad.",
           "fees/slippage": "Falta conciliar costos y deslizamiento por fill y moneda.",
           "settlement": "Falta conciliar cada cobro con su fecha de disponibilidad.",
           "exits": "Falta conciliar intención, intentos, parciales y causa de salida por posición.",
           "MFE/MAE measured": "Falta el recorrido observado con libro, reloj y cobertura por posición."},
    "M6": {"HAC/panel": "Falta una estimación versionada con universo y N efectivo.",
           "block bootstrap by trading day": "Falta el remuestreo independiente por rueda.",
           "cohorts": "Falta una cohorte fuera de muestra con fechas y política congeladas.",
           "leave-outs": "Faltan pruebas de exclusión por instrumento, familia y rueda.",
           "multiple testing/DSR": "Falta el control de pruebas múltiples y selección de estrategias."},
    "M7": {"tablet": "Falta el recibo de uso en la tablet del operador.",
           "Voice Access": "Falta la prueba de navegación con Voice Access del operador.",
           "Telegram": "Falta conciliar entrega y ACK de una alerta operativa.",
           "dashboard": "Falta vincular la aceptación funcional de las vistas al release.",
           "scheduler host truth": "Falta el inventario vigente y ejecución efectiva del scheduler del host."},
    "M8": {"daily objectives": "Falta un recibo de objetivos de la rueda.",
           "results": "Falta el informe de resultados de esa rueda y release.",
           "lessons": "Falta revisar las lecciones con evidencia de la rueda.",
           "daily sign-off": "Falta la firma de revisión humana de la rueda."},
    "M9": {"audit findings closed": "Falta el recibo autorizado de cierre de hallazgos.",
           "consensus": "Falta la revisión independiente sobre el mismo candidato y evidencia.",
           "evidence links": "Falta el índice de evidencia ligado a la revisión.",
           "no unresolved P0": "Falta acreditar el estado de hallazgos P0 en ese corte."},
}


def pending_criteria(milestone):
    reasons = PENDING_CRITERIA.get(milestone.code, {})
    return {label: criterion("NO_VERIFICADO", detail=reasons.get(label, "Fuera del alcance PAPER/SHADOW."))
            for label in milestone.exit_criteria}


def iol_cache_path(data):
    return Path(os.getenv("POROTA_IOL_SHADOW_CACHE_PATH") or data / IOL_CACHE)


def iol_cache_identity(path):
    """Match the atomic publication across host and container bind mounts."""
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not 0 < meta.st_size <= _SIZE_LIMIT:
        raise ValueError("IOL_VALIDATION_CACHE_UNVERIFIED")
    return [meta.st_ino, meta.st_size, meta.st_mtime_ns]


def _iol_coverage(data, *, now, release):
    payload = read_object(iol_cache_path(data), max_bytes=_SIZE_LIMIT)
    return iol_coverage_from_payload(payload, now=now, release=release)


def iol_coverage_from_payload(payload, *, now, release):
    """Evaluate the same exact scope at collection, daily audit and close."""
    progress = payload.get("progress")
    rows = payload.get("symbols")
    progress = progress if isinstance(progress, dict) else {}
    scheduled = progress.get("scheduled_symbols")
    published = instant(payload.get("refreshed_at"))
    started = instant(progress.get("generation_started_at"))
    market, term = payload.get("market"), payload.get("term")
    count = progress.get("scheduled")
    if (payload.get("source") != IOL_REST or payload.get("mode") != "SHADOW"
            or payload.get("decision_effect") != "OBSERVE_ONLY" or (market, term) != ("BCBA", "t1")
            or not isinstance(rows, list) or not isinstance(scheduled, list)
            or type(count) is not int or not 0 < count == len(scheduled)
            or any(not isinstance(s, str) or not s or s != s.strip().upper() or "," in s for s in scheduled)
            or len(set(scheduled)) != count
            or sha256(",".join(scheduled).encode()).hexdigest()[:16] != progress.get("universe_fingerprint")
            or type(progress.get("cycle_id")) is not int or progress["cycle_id"] < 1
            or not (started and published and started <= published <= now)):
        return criterion("NO_VERIFICADO", source=f"{IOL_REST} · {IOL_CACHE}",
                         detail="El caché no acredita el universo programado y su generación.")

    recorded_release = progress.get("release")
    recorded_release = recorded_release if isinstance(recorded_release, dict) else {}
    installed = instant(release.get("recorded_at"))
    publication_day = published.astimezone(_ART).date()
    unbound = [key for key in IDENTITY if not recorded_release.get(key) or recorded_release[key] != release.get(key)]
    active = bool(installed and started >= installed and publication_day == now.astimezone(_ART).date() and not unbound)
    scope = {(symbol, market, term) for symbol in scheduled}
    keys = Counter((row.get("symbol"), row.get("market"), row.get("term"))
                   for row in rows if isinstance(row, dict)
                   and all(isinstance(row.get(k), str) and row[k] for k in ("symbol", "market", "term")))
    # Each scheduled key has one outcome. Extra symbols never compensate for
    # gaps. Count a duplicate once, before examining the content of either row.
    gaps = Counter(ABSENT=len(scope - keys.keys()), DUPLICATE=sum(keys[k] > 1 for k in scope))
    valid = 0
    last_capture = None
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("symbol", "market", "term")):
            continue
        key = (row["symbol"], row["market"], row["term"])
        if key not in scope or keys[key] != 1:
            continue
        if row.get("source") != IOL_REST:
            gaps["SOURCE"] += 1
            continue
        captured = instant(row.get("captured_at"))
        # The same rotation may continue across trading days. Republishing
        # its cache does not turn a prior-day response into today's IOL read.
        if captured and (captured < started or captured.astimezone(_ART).date() < publication_day):
            gaps["PREVIOUS"] += 1
            continue
        quote = row.get("quote")
        native = instant(quote.get("provider_observed_at")) if isinstance(quote, dict) else None
        last = quote.get("last") if isinstance(quote, dict) else None
        if not captured or captured > published:
            gaps["CAPTURE_CLOCK"] += 1
        elif row.get("state") != "READY":
            gaps["UNAVAILABLE"] += 1
        elif not native or native > captured:
            gaps["SOURCE_CLOCK"] += 1
        elif type(last) not in (int, float) or not math.isfinite(last) or last <= 0:
            gaps["PRICE"] += 1
        else:
            try:
                _canonical_identity(row)
            except ValueError:
                gaps["IDENTITY"] += 1
                continue
            valid += 1
            if last_capture is None or captured > last_capture:
                last_capture = captured
    evidence = criterion("OBSERVADO" if active else "STALE", source=f"{IOL_REST} · {IOL_CACHE}",
                         observed_at=published, release=recorded_release,
                         detail="Solicitudes IOL por símbolo, mercado y plazo con familia y moneda observadas. La autoridad de identidad, calendario y settlement se acreditan por variante.",
                         scope="IOL_SHADOW")
    evidence.update(observed=valid, target=count,
                    last_capture_at=last_capture.isoformat() if last_capture else None,
                    missing_keys=count - valid, missing_by_reason=dict(+gaps), unbound_release_fields=unbound,
                    extra_keys=len(set(keys) - scope), previous_keys=gaps["PREVIOUS"],
                    ambiguous_keys=gaps["DUPLICATE"], unresolved_keys=gaps["IDENTITY"],
                    generation_started_at=started.isoformat(), generation=progress["cycle_id"],
                    universe_source=progress.get("universe_source"))
    return evidence


def iol_exclusions_reconcile(coverage):
    """A versioned breakdown must account for every scheduled key exactly once."""
    if "missing_by_reason" not in coverage:
        return True  # Older compacts did not publish the full breakdown.
    groups = coverage["missing_by_reason"]
    return (isinstance(groups, dict) and groups.keys() <= IOL_EXCLUSIONS
            and all(type(n) is int and n > 0 for n in groups.values())
            and all(type(coverage.get(k)) is int and coverage[k] >= 0
                    for k in ("missing_keys", "observed", "target", "previous_keys", "ambiguous_keys", "unresolved_keys"))
            and sum(groups.values()) == coverage["missing_keys"] == coverage["target"] - coverage["observed"]
            and groups.get("PREVIOUS", 0) == coverage["previous_keys"]
            and groups.get("DUPLICATE", 0) == coverage["ambiguous_keys"]
            and groups.get("IDENTITY", 0) == coverage["unresolved_keys"])


def iol_read_check(coverage, safety, release, now):
    """A valid read proves access only. Other M2 exits keep their own denominator."""
    if not isinstance(coverage, dict) or not isinstance(safety, dict):
        return criterion("NO_VERIFICADO", detail="Faltan comprobantes válidos de seguridad o lectura IOL.")
    if release.get("market_provider") != "IOL_REST":
        return criterion("NO_VERIFICADO", detail="El recibo instalado no acredita el perfil IOL REST.")
    required = ("PRODUCTION_PAPER", "SIMULATED", "real_orders_sent=0", "order routing blocked")
    installed = instant(release.get("recorded_at"))
    def bound(item):
        t = instant(item.get("observed_at"))
        return (installed and t and installed <= t <= now and item.get("source")
                and item.get("source_sha") == release.get("candidate_sha")
                and item.get("deployment_sha") == release.get("deployment_sha"))
    if (not all(release.get(k) for k in IDENTITY) or release.get("mode") != "PRODUCTION_PAPER"
            or release.get("real_order_capability") != "BLOCKED"
            or release.get("real_order_routes") not in ("NOT_CALLED", "BLOCKED")
            or type(release.get("real_orders_sent")) is not int or release["real_orders_sent"] != 0 or
            not all(isinstance(safety.get(k), dict) and safety[k].get("status") == "VERIFICADO"
                    and bound(safety[k]) for k in required)):
        return criterion("NO_VERIFICADO", detail="IOL configurado. Falta conciliar los cuatro controles de seguridad del corte.")
    observed, target = coverage.get("observed"), coverage.get("target")
    published = instant(coverage.get("observed_at"))
    start = instant(coverage.get("generation_started_at"))
    read_at = instant(coverage.get("last_capture_at"))
    if not iol_exclusions_reconcile(coverage):
        return criterion("NO_VERIFICADO", detail="El desglose de exclusiones IOL no concilia con el universo programado.")
    unbound = coverage.get("unbound_release_fields", [])
    if coverage.get("status") == "STALE" or unbound != []:
        causes = []
        if published and published.astimezone(_ART).date() != now.astimezone(_ART).date():
            causes.append("publicación de otra fecha ART")
        if any(coverage.get(field) and coverage[field] != release.get(key)
               for field, key in (("deployment_sha", "deployment_sha"), ("source_sha", "candidate_sha"))):
            causes.append("recibo de otra versión")
        if start and installed and start < installed:
            causes.append("generación iniciada antes de instalar esta versión")
        labels = {"candidate_sha": "fuente", "candidate_tree_sha": "árbol", "deployment_sha": "despliegue",
                  "image_id": "imagen", "download_receipt_sha256": "recibo de descarga"}
        if isinstance(unbound, list) and (fields := [title for key, title in labels.items() if key in unbound]):
            causes.append("sin coincidencia de " + ", ".join(fields))
        reason = ", ".join(causes) or "sin vínculo vigente entre la generación y esta instalación"
        return criterion("NO_VERIFICADO", detail=f"Lectura IOL vencida. Motivo registrado · {reason}. "
                         "Falta una captura válida de la generación actual con los controles PAPER del mismo corte.")
    if (coverage.get("status") == "OBSERVADO" and bound(coverage)
            and type(observed) is int and observed == 0 and type(target) is int and target > 0):
        return criterion("NO_VERIFICADO", detail=f"La rotación IOL acredita 0 de {target} solicitudes. "
                         "El detalle de cobertura separa las causas de exclusión.")
    if (coverage.get("status") != "OBSERVADO" or coverage.get("scope") != "IOL_SHADOW"
            or coverage.get("source") != f"{IOL_REST} · {IOL_CACHE}" or not bound(coverage)
            or not start or not read_at or not installed <= start <= read_at <= published
            or read_at.astimezone(_ART).date() != now.astimezone(_ART).date()
            or type(observed) is not int or type(target) is not int or not 0 < observed <= target):
        return criterion("NO_VERIFICADO", detail="IOL REST instalado. Falta una lectura válida de la generación de hoy "
                         "vinculada a esta versión. La autenticación y el catálogo solos no prueban la lectura.")
    return criterion("VERIFICADO", source=coverage["source"], observed_at=read_at, release=release,
                     scope="IOL_SHADOW", detail=f"Lectura IOL SHADOW acreditada para {observed} de {target} solicitudes. "
                     "Prueba acceso de solo lectura. La cobertura y el contrato de cada variante se evalúan aparte.")


def last_check(row):
    score = row.get("compliance_pct")
    if "criteria_evidence" not in row and row.get("milestone") in {"M2", "M3", "M4"}:
        # These legacy percentages used unrelated cache or activity counts.
        # They cannot represent compliance with the milestone exits.
        return None
    if type(score) is int and 0 <= score <= 100 and (score or row.get("evidence_status") == "CURRENT"):
        return {"compliance_pct": score, "evidence_at": row.get("evidence_at") or None,
                "evaluated_at": row.get("evaluated_at") or None,
                "source": row.get("evidence_ref") or None,
                "session_date": row.get("date_ar") or None,
                "source_sha": row.get("commit_release") or None,
                "deployment_sha": row.get("deployment_sha") or None,
                "criteria": row.get("criteria_evidence") or {},
                "observation": row.get("observed_evidence") or row.get("observed") or None}
    return row.get("last_check") or None


def grade(row, criteria, *, evidence_ref=None):
    """Score only the exits actually credited by this cut."""
    definition = MILESTONE_BY_CODE.get(row.get("milestone"))
    if definition:
        # The denominator is the published definition, not the subset a
        # reporter happened to send. Extras cannot replace a missing exit.
        expected = pending_criteria(definition)
        for name in expected:
            check = criteria.get(name)
            if isinstance(check, dict) and isinstance(check.get("status"), str):
                expected[name] = check
        criteria = expected
    verified = sum(check["status"] == "VERIFICADO" for check in criteria.values())
    examined = [check for check in criteria.values()
                if check["status"] in {"VERIFICADO", "DEGRADADO", "INCUMPLIDO"}]
    complete = verified == len(criteria) and bool(criteria)
    failed = any(check["status"] == "INCUMPLIDO" for check in examined)
    stamps = {check["observed_at"] for check in examined if check.get("observed_at")}
    row.update(
        criteria_evidence=criteria,
        criteria_status={label: check["status"] for label, check in criteria.items()},
        state="RED" if failed else ("GREEN" if complete else "YELLOW" if examined else "GRAY"),
        claim_status="VERIFIED_CURRENT" if complete else "PENDING",
        compliance_pct=round(100 * verified / len(criteria)) if examined else 0,
        verified_count=verified, required_count=len(criteria),
        deviation=("Todos los criterios acreditados en este corte." if complete else
                   f"{verified} de {len(criteria)} criterios acreditados en este corte."),
        evidence_status="CURRENT" if examined else "UNAVAILABLE",
        evidence_at=next(iter(stamps)) if len(stamps) == 1 else None,
        evidence_ref=evidence_ref,
        work_status="COMPLETED" if complete else "IN_PROGRESS",
        blocker="Ninguno" if complete else ", ".join(
            label for label, check in criteria.items() if check["status"] != "VERIFICADO"),
        next_action=("Revalidar en la próxima rueda." if complete else
                     "Acreditar los criterios faltantes con su recibo."),
    )
    return row


def policy_block(row):
    governance = row.get("milestone") == "M10"
    return {**row, "state": "GRAY", "compliance_pct": None, "claim_status": "BLOCKED_BY_POLICY",
            "evidence_status": "POLICY_BLOCKED", "work_status": "BLOCKED", "evidence_at": None,
            "evidence_ref": None, "criteria_status": {}, "criteria_evidence": {}, "last_check": None,
            "context_evidence": {}, "observed_evidence": (
                "La gobernanza de dinero real requiere un proyecto futuro autorizado." if governance else
                "Dinero real bloqueado por política RC6."),
            "blocker": "Alcance PAPER/SHADOW.", "next_action": "Conservar el bloqueo.",
            "deviation": "Fuera de los hitos de avance PAPER."}


def _row(milestone, prior, *, db_probe, observer, runtime, now):
    code, prior = milestone.code, prior or {}
    impl = implementation_status(prior)
    if code in {"M0", "M1", "M2", "M3", "M7"} and impl == "UNKNOWN":
        impl = "IMPLEMENTED"
    row = {
        "milestone": code,
        "state": "GRAY", "compliance_pct": 0, "claim_status": "PENDING",
        "implementation_status": impl, "work_status": "PENDING", "evidence_status": "UNAVAILABLE",
        "owner": str(prior.get("owner") or "POROTA"), "evidence_at": None, "evidence_ref": None,
        "objective": milestone.goal, "expected_evidence": ", ".join(milestone.exit_criteria),
        "observed_evidence": "Sin evidencia verificable actual",
        "deviation": "Faltan recibos para los criterios de este hito.",
        "blocker": "Requiere evidencia verificable", "next_action": "Publicar evidencia verificable",
        "evaluated_at": now.isoformat(), "dynamic": True,
        "criteria_evidence": pending_criteria(milestone), "context_evidence": {},
        "last_check": last_check(prior),
    }
    row["criteria_status"] = {label: check["status"] for label, check in row["criteria_evidence"].items()}
    if code in FUTURE_MILESTONES:
        # The persisted ledger field remains numeric. read() always applies the
        # policy before returning a view, irrespective of the stored data.
        return {**policy_block(row), "compliance_pct": 0}
    supplied = runtime.get(code)
    if supplied:
        observed = {label: supplied.get(label) or criterion("NO_VERIFICADO") for label in milestone.exit_criteria}
        row["observed_evidence"] = {
            "M0": "Control de infraestructura, instalación y calendario del host.",
            "M1": "Control del modo PAPER, contador y bloqueo de órdenes.",
            "M7": "Control del programador del host.",
        }.get(code, "Lectura por criterio del hito.")
        return grade(row, observed)
    if code == "M0" and db_probe[0]:
        row["observed_evidence"] = f"Lectura SQLite disponible ({db_probe[1]})."
    elif code == "M1" and observer.get("mode") == "PRODUCTION_PAPER":
        row["blocker"] = "Requiere un recibo con modo, guard, contador y heartbeat acreditados."
    elif prior and row["last_check"]:
        row.update(claim_status=historical_claim(prior), evidence_status="HISTORICAL",
                   state="YELLOW" if historical_claim(prior) == "VERIFIED_HISTORICAL" else "GRAY",
                   observed_evidence=prior.get("observed_evidence") or prior.get("observed") or row["observed_evidence"])
    return row


def evaluate(records=(), *, deep_db_check=False, runtime=None, observer=None, now=None):
    prior = latest_by_milestone(records or [])
    db_probe = _db_ok(deep=deep_db_check)
    observer = _observer_evidence() if observer is None else observer
    now = now or datetime.now(timezone.utc)
    return {m.code: _row(m, prior.get(m.code), db_probe=db_probe, observer=observer,
                         runtime=runtime or {}, now=now) for m in MILESTONES}


def summary(rows):
    paper = [m for m in MILESTONES if m.code not in FUTURE_MILESTONES]
    green = []
    critical_red = []
    for milestone in paper:
        row = rows.get(milestone.code, {})
        if row.get("claim_status") == "VERIFIED_CURRENT" and row.get("state") == "GREEN":
            green.append(milestone.code)
        if milestone.critical and row.get("state") == "RED":
            critical_red.append(milestone.code)
    return {"milestones_green": len(green), "milestones_total": len(MILESTONES),
            "paper_milestones_total": len(paper), "excluded_from_paper": sorted(FUTURE_MILESTONES),
            "critical_red": critical_red, "dynamic": True}

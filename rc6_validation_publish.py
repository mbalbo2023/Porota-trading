"""Publish Action 4 and validation progress from the existing rootless postclose job."""
from argparse import ArgumentParser
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path

from cg_paper_workspace import artifact_root, database_path
from em_validation_campaign_rc6 import MILESTONES, append_records, load_records
import rc6_action4_audit as action4
import rc6_validation_dynamic as dynamic
import rc6_validation_projection as projection
import rc6_validation_runtime as runtime
from rc6_validation_operational_daily import OperationalDailyEvidenceError, collect
from rc6_scheduler_snapshot import instant
from scripts.rc6_source_cycle_dispatch import phase_status


_LEDGER_SOURCE = "ROOTLESS_POSTCLOSE_VALIDATION"


def _campaign_days(ledger):
    days = {}
    for row in reversed(ledger):
        if row.get("source") != _LEDGER_SOURCE:
            continue
        key = (row["date_ar"], row["deployment_sha"])
        day = days.get(key)
        if day is None:
            if len(days) == 10:
                continue
            day = days[key] = {
                "session_date": row["date_ar"], "deployment_sha": row["deployment_sha"],
                "candidate_sha": row["commit_release"], "recorded_at": row["recorded_at"],
                "records": 0, "milestones_current": 0,
                "evidence_ref": row.get("session_evidence_ref") or "",
            }
        day["records"] += 1
        day["milestones_current"] += int(row["milestone"] not in dynamic.FUTURE_MILESTONES
                                          and row.get("claim_status") == "VERIFIED_CURRENT"
                                          and row.get("state") == "GREEN")
    return list(days.values())


def _action4_report(path, db, now, release, day, *, recovery=None):
    previous = runtime.read_object(path)
    origin = previous.get("origin")
    daily = previous.get("dashboard_daily_report")
    observed = instant(previous.get("generated_at_utc"))
    if (action4.published_audit_is_safe(previous) and isinstance(origin, dict)
            and origin.get("recovery") == recovery
            and origin.get("deployment_sha") == release["deployment_sha"]
            and origin.get("commit") == release["candidate_sha"]
            and isinstance(daily, dict) and daily.get("periodo") == day
            and observed and observed <= now and observed.astimezone(projection.TZ_AR).date().isoformat() == day
            and daily.get("closure_state") == "POSTCLOSE_VERIFIED"):
        return previous
    if path.exists():
        raise ValueError("CAMPAIGN_ACTION4_ARCHIVE_UNVERIFIED")
    report = action4.build(db_path=db, now=now)
    if report["dashboard_daily_report"]["closure_state"] != "POSTCLOSE_VERIFIED":
        raise ValueError("CAMPAIGN_PAPER_POSTCLOSE_UNVERIFIED")
    report["origin"] = {"job": "porota-snapshot-postclose-rc6.service",
                        "run_id": "SYSTEMD_POSTCLOSE", "commit": release["candidate_sha"],
                        "deployment_sha": release["deployment_sha"]}
    if recovery:
        report["origin"].update(job="rc6_postclose_recovery", run_id="POSTCLOSE_RECOVERY", recovery=recovery)
    projection._write_atomic(path, report)
    return report


def _report_evidence(row, report, report_ref, release):
    observed = instant(report["generated_at_utc"])
    observed_report = runtime.criterion("PUBLISHED", source=report_ref, observed_at=observed,
                                        release=release, detail="Informe Action 4 de la rueda emitido.")
    row["context_evidence"]["action4_report"] = observed_report
    row["context_evidence"]["daily_review"] = runtime.criterion(
        "PENDIENTE", detail="Revisión y firma pendientes.")
    report_criteria = {
        "daily objectives": runtime.criterion("NO_VERIFICADO", detail="Falta un recibo de objetivos de la rueda."),
        "results": {**observed_report, "status": "VERIFICADO", "detail": "Resultados publicados en Action 4."},
        "lessons": {**observed_report, "status": "OBSERVADO",
                    "detail": "El informe publicó un resumen para la revisión de la rueda."},
        "daily sign-off": runtime.criterion("PENDIENTE", detail="Falta la firma de revisión humana."),
    }
    dynamic.grade(row, report_criteria, evidence_ref=report_ref)
    row.update(implementation_status="IMPLEMENTED", observed_evidence="Informe Action 4 emitido.",
               next_action="Revisar resultados y lecciones sobre el recibo de cierre.")


def _session_evidence(row, ledger, report_root, report, day, marker):
    """Prove two distinct closing sessions on this installation, never from activity counts."""
    current = instant(report.get("generated_at_utc"))
    installed = instant(marker.get("recorded_at"))
    if not current or not installed or current < installed or not action4.published_audit_is_safe(report):
        return
    # The chain is verified by load_records before this function. Require a
    # complete prior batch, the exact deployment and the actual archived report.
    batches = {}
    for record in ledger:
        prior = record.get("date_ar")
        if (record.get("source") == _LEDGER_SOURCE and isinstance(prior, str) and prior < day
                and record.get("commit_release") == marker["candidate_sha"]
                and record.get("deployment_sha") == marker["deployment_sha"]):
            batches.setdefault(prior, []).append(record)
    for prior in sorted(batches, reverse=True):
        records = batches[prior]
        if (len(records) != len(MILESTONES)
                or {r.get("milestone") for r in records} != {m.code for m in MILESTONES}):
            continue
        recorded = instant(records[0].get("recorded_at"))
        if (not recorded or not installed <= recorded < current
                or recorded.astimezone(projection.TZ_AR).date().isoformat() != prior):
            continue
        path = report_root / "validation-action4" / prior / (marker["deployment_sha"] + ".json")
        ref = str(path.relative_to(report_root.parent))
        if any(r.get("session_evidence_ref") != ref for r in records):
            continue
        previous = runtime.read_object(path)
        origin = previous.get("origin")
        daily = previous.get("dashboard_daily_report")
        observed = instant(previous.get("generated_at_utc"))
        if (not action4.published_audit_is_safe(previous) or not isinstance(origin, dict)
                or origin.get("commit") != marker["candidate_sha"]
                or origin.get("deployment_sha") != marker["deployment_sha"]
                or not isinstance(daily, dict) or daily.get("periodo") != prior
                or daily.get("closure_state") != "POSTCLOSE_VERIFIED"
                or not observed or not installed <= observed < current
                or observed.astimezone(projection.TZ_AR).date().isoformat() != prior
                or not phase_status(observed, "postclose_snapshot")[0]):
            continue
        detail = f"Cierres PAPER de {prior} y {day} con informes y versión coincidentes."
        checks = dict(row["criteria_evidence"])
        checks["multiple sessions"] = {**runtime.criterion(
            "VERIFICADO", source="validation_campaign_rc6.jsonl · Action 4",
            observed_at=current, release=marker, detail=detail),
            "previous_observed_at": observed.isoformat(), "previous_report": ref}
        dynamic.grade(row, checks)
        row.update(implementation_status="IN_PROGRESS", observed_evidence=detail)
        return


def publish(proof, *, now=None, db_path=None, root=None, failed_sha256=None):
    due, reason = phase_status(now or datetime.now(timezone.utc), "postclose_snapshot")
    if not due and failed_sha256 is None:
        return {"state": "NOT_DUE", "reason": reason}
    db = Path(db_path or database_path()).absolute()
    observer = dynamic._observer_evidence(db)
    if now is None:
        # Align the live cut with the heartbeat just read, without extending the window.
        now = datetime.now(timezone.utc)
        due, reason = phase_status(now, "postclose_snapshot")
        if not due and failed_sha256 is None:
            return {"state": "NOT_DUE", "reason": reason}
    if (observer.get("mode") != "PRODUCTION_PAPER"
            or type(observer.get("real_orders_sent")) is not int or observer["real_orders_sent"] != 0
            or observer.get("session_state") != "MARKET_CLOSED"):
        raise ValueError("CAMPAIGN_PAPER_POSTCLOSE_UNVERIFIED")
    evidence = runtime.observations(db.parent.parent, observer, proof,
                                    build=os.getenv("POROTA_BUILD_SHA"),
                                    tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
    release = evidence["release"]
    marker = runtime.bind_deploy(db.parent.parent, build=os.getenv("POROTA_BUILD_SHA"),
                                 tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"), now=now)
    if not release or any(marker.get(key) != value for key, value in release.items()):
        raise ValueError("CAMPAIGN_DEPLOY_RECEIPT_UNVERIFIED")

    recovery = None
    if failed_sha256 is not None:
        from rc6_postclose_recovery import attest, require
        require(not due and proof.get("orders_guard") == "BLOCKED"
                and proof.get("rootless_pair") is True and proof.get("startup_verified") is True
                and len(evidence["M1"]) == 4
                and all(row["status"] == "VERIFICADO" for row in evidence["M1"].values()))
        recovery = attest(db, now, failed_sha256, release=marker)
    root = projection.snapshot_path(root).parent
    root.mkdir(parents=True, exist_ok=True)
    day = now.astimezone(projection.TZ_AR).date().isoformat()
    report_root = artifact_root(db) / "reports"
    archive = report_root / "validation-action4" / day / f"{release['deployment_sha']}.json"
    report_ref = str(archive.relative_to(report_root.parent))
    with (root / ".daily-publication.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        report = _action4_report(archive, db, now, release, day, recovery=recovery)
        ledger = load_records(root, verify=True)
        completed = [row for row in ledger if row.get("source") == _LEDGER_SOURCE
                     and row.get("date_ar") == day and row.get("deployment_sha") == release["deployment_sha"]
                     and row.get("commit_release") == release["candidate_sha"]]
        previous = projection._read_raw(root) or {}
        if (len(completed) == len(MILESTONES) and previous.get("release") == release
                and previous.get("session_date") == day
                and previous.get("ledger_head_sha256") == ledger[-1]["record_hash"]
                and runtime.read_object(report_root / action4.FILENAME) == report):
            return {"state": "UNCHANGED", "session_date": day, "records": len(completed)}

        operational = collect(db_path=db, limit_days=10)
        activity = [row for row in operational["days"] if row["date_ar"] <= day]
        if not completed:
            rows = dynamic.evaluate(ledger, runtime=evidence, observer=observer, now=now)
            projection._apply_daily_operational_audit(rows, now=now, root=root, db=db, release=marker,
                                                      operational={"days": activity}, postclose=True)
            if not recovery:
                _session_evidence(rows["M4"], ledger, report_root, report, day, marker)
            _report_evidence(rows["M8"], report, report_ref, release)
            payloads = [{**rows[m.code], "milestone": m.code, "date_ar": day,
                         "commit_release": release["candidate_sha"], "deployment_sha": release["deployment_sha"],
                         "source": _LEDGER_SOURCE, "decision": rows[m.code]["work_status"],
                         "lesson": " · ".join(report["dashboard_daily_report"]["lessons"]) if m.code == "M8" else "",
                         "session_evidence_ref": report_ref}
                        for m in MILESTONES]
            completed, ledger = append_records(payloads, root, idempotent=True, now=now)
        if {row["milestone"] for row in completed} != {m.code for m in MILESTONES}:
            raise ValueError("CAMPAIGN_DAILY_RECORDS_INCOMPLETE")
        rows = {row["milestone"]: row for row in completed}
        attributed = all("criteria_evidence" in row for row in rows.values())
        latest = {
            "schema_version": projection.SCHEMA_VERSION if attributed else 3, "generated_at": now.isoformat(),
            "source": "rc6-validation-projection-worker", "audit_kind": "POSTCLOSE_READ_ONLY",
            "ledger_status": "FULLY_VERIFIED", "ledger_head_sha256": ledger[-1]["record_hash"],
            "session_date": day, "release": release, "action4_ref": report_ref,
            "milestones": rows, "summary": dynamic.summary(rows),
            "activity": activity, "campaign_days": _campaign_days(ledger), "real_money_state": "BLOCKED",
        }
        if recovery:
            latest["recovery"] = recovery
        projection._write_atomic(report_root / action4.FILENAME, report)
        projection._write_atomic(projection.snapshot_path(root), latest)
    return {"state": "PUBLISHED", "session_date": day, "records": len(completed)}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-proof", required=True)
    parser.add_argument("--recover-failed-close")
    args = parser.parse_args()
    try:
        result = publish(json.loads(args.runtime_proof), failed_sha256=args.recover_failed_close)
    except (OSError, ValueError, TypeError, OperationalDailyEvidenceError) as exc:
        # Campaign errors contain no raw rows or provider values.
        reason = str(exc) if isinstance(exc, ValueError) and str(exc).startswith("CAMPAIGN_") else type(exc).__name__
        print(json.dumps({"state": "BLOCKED", "reason": reason}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

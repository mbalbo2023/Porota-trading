"""Rootless, locally bound PAPER evidence. No file, provider or database mutations."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time


def hold_pages(db):
    import causal_probe as old
    result = []
    # Same PIT/decision join used in the initial audit. Only counts and ordinal pages leave the host.
    for symbol, times in old.HOLD_TIMES.items():
        for clock in times:
            target = old.cut(clock)
            ids = set()
            for zone in (old.ART, old.UTC):
                low = (target - timedelta(seconds=1)).astimezone(zone).replace(tzinfo=None).isoformat()
                high = (target + timedelta(seconds=2)).astimezone(zone).replace(tzinfo=None).isoformat()
                sql = """SELECT d.id,d.decided_at FROM decision_evidence_snapshots p INDEXED BY idx_decision_evidence_captured
                         CROSS JOIN paper_decisions d ON d.decision_key=p.decision_key
                         WHERE p.captured_at>=? AND p.captured_at<? AND d.symbol=? AND d.action='HOLD' LIMIT 32"""
                for row in old.query(db, sql, (low,high,symbol)):
                    when = old.stamp(row["decided_at"])
                    if when and datetime.fromisoformat(when).replace(microsecond=0) == target:
                        ids.add(row["id"])
            item = {"symbol":symbol, "clock_art":clock, "matched":len(ids)}
            if len(ids) == 1:
                n = old.query(db, "SELECT count(*) n FROM paper_decisions WHERE id>?", (ids.pop(),))[0]["n"]
                item["offset"] = 10 * (n // 10)
            result.append(item)
    return result


def reports(db, since, budget_seconds=.24):
    import causal_probe as old
    deadline = time.monotonic() + budget_seconds
    cutoff = old.stamp(since)
    evidence = {"source": "report_registry", "receipt_at": cutoff, "entire_registry": False}
    if cutoff is None:
        return {**evidence, "reason": "PROMOTION_CLOCK_INVALID"}
    cutoff_instant = datetime.fromisoformat(cutoff)
    cols = {r["name"] for r in old.query(db, "PRAGMA table_info(report_registry)",
                                         seconds=max(0, deadline - time.monotonic()))}
    if not cols:
        return {**evidence, "reason": "REPORT_REGISTRY_UNAVAILABLE"}
    types = [name for name in ("report_type", "period_type") if name in cols]
    clocks = [name for name in ("created_at", "generated_at") if name in cols]
    total = old.query(db, "SELECT count(*) AS total FROM report_registry",
                      seconds=max(0, deadline - time.monotonic()))[0]["total"]
    evidence.update(type_columns=types, clock_columns=clocks, registry_rows=total)
    if not types:
        return {**evidence, "reason": "REPORT_TYPE_COLUMNS_UNAVAILABLE"}

    def counters():
        return dict.fromkeys(("total", "before_receipt", "at_or_after_receipt", "missing_clock",
                              "unclassified_clock", "rows_with_invalid_clock"), 0)

    registry, weekly = counters(), counters()
    evidence.update(registry=registry, ia_semanal=weekly)
    is_weekly = " OR ".join(f"UPPER(TRIM({name})) = ?" for name in types)
    fields = ", ".join([f"({is_weekly}) AS weekly", *clocks])
    # The host examines only the type predicate and its clocks. No IDs, paths or report contents.
    # Stream the transaction snapshot and apply the same deadline to SQLite and clock parsing.
    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 200)
    try:
        with closing(db.execute(f"SELECT {fields} FROM report_registry", ["IA_SEMANAL"] * len(types))) as rows:
            for row in rows:
                if time.monotonic() >= deadline:
                    return {**evidence, "reason": "REPORT_CENSUS_TIMEOUT"}
                supplied = [row[col] for col in clocks if row[col] is not None
                            and not (isinstance(row[col], str) and not row[col].strip())]
                stamps = [old.stamp(value.strip()) if isinstance(value, str) and len(value) <= 96 else None
                          for value in supplied]
                invalid = None in stamps
                # Both source clocks can be present. Either proves a new report. A malformed
                # second clock cannot silently turn an otherwise historical row into proof.
                if any(stamp is not None and datetime.fromisoformat(stamp) >= cutoff_instant for stamp in stamps):
                    category = "at_or_after_receipt"
                elif invalid:
                    category = "unclassified_clock"
                elif stamps:
                    category = "before_receipt"
                else:
                    category = "missing_clock"
                for counts in (registry, weekly) if row["weekly"] else (registry,):
                    counts["total"] += 1
                    counts[category] += 1
                    counts["rows_with_invalid_clock"] += int(invalid)
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT and str(exc) != "interrupted":
            raise
        return {**evidence, "reason": "REPORT_CENSUS_TIMEOUT"}
    finally:
        db.set_progress_handler(None, 0)
    if registry["total"] != total:
        return {**evidence, "reason": "REPORT_DENOMINATOR_CHANGED"}
    if not clocks:
        return {**evidence, "reason": "REPORT_CLOCK_COLUMNS_UNAVAILABLE"}
    return {**evidence, "entire_registry": True}



def campaign_criteria(data):
    import causal_probe as audit
    document = audit.file_json(data / "validation/validation_milestones_rc6.json", 256 * 1024)
    groups = {
        "M0": ("disco", "Docker", "backups/restore", "timers", "restart behavior"),
        "M1": ("PRODUCTION_PAPER", "SIMULATED", "real_orders_sent=0", "order routing blocked"),
    }
    states = {"VERIFICADO", "NO_VERIFICADO", "SUSPENDIDO_POR_OPERADOR", "STALE"}
    result = {}
    for milestone, keys in groups.items():
        row = document["milestones"][milestone]
        criteria = row["criteria_status"]
        result[milestone] = {
            "complete_key_set": set(criteria) == set(keys),
            "criteria": {key: criteria[key] if criteria.get(key) in states else "UNKNOWN" for key in keys},
            "evaluated_at": audit.stamp(row.get("evaluated_at")),
        }
    return result


def selection_provenance(data):
    import causal_probe as audit
    from rc6_shadow_runtime.persistence import EvidenceFiles, LIVE_SELECTION_FILE, digest, read_live_selection
    from rc6_trader_dashboard.generation import read_shadow

    directory = data / "paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    if any(path.is_symlink() for path in (directory, *directory.parents)):
        raise ValueError("DATA_FILE_ALIAS")
    checked = read_live_selection(directory, as_of=datetime.now(timezone.utc))
    files = EvidenceFiles(directory, payload_limit=4 * 1024**2)
    envelope = files.read(LIVE_SELECTION_FILE) or {}
    report = envelope.get("report") or {}
    idle = read_shadow(directory).get("idle") or {}
    reasons = {"LIVE_SELECTION_RELEASE_MISMATCH", "LIVE_SELECTION_PHASE_NOT_OPEN", "LIVE_SELECTION_STALE",
               "LIVE_SELECTION_NOT_PUBLISHED", "LIVE_SELECTION_ATTEMPT_FAILED", "IOL_LIVE_SELECTION_UNAVAILABLE"}
    result = {
        "reason": checked.get("reason") if checked.get("reason") in reasons else "OTHER",
        "latest_envelope_at": audit.stamp(report.get("as_of") or envelope.get("as_of")),
        "phase": report.get("phase") if report.get("phase") in {"OPEN", "CLOSED"} else None,
        "report_digest_matches": bool(report) and envelope.get("sha256") == digest(report),
        "idle_heartbeat_at": audit.stamp(idle.get("heartbeat_at")),
        "idle_generation_at": audit.stamp(idle.get("last_source_as_of")),
    }
    for field in ("source_sha", "source_tree"):
        value = envelope.get(field)
        result[field] = value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else None
    return result


def comparison_sample(data):
    import causal_probe as audit
    from rc6_counterfactual_learning import read_bounded

    reports = data / "paper_v17/artifacts/observer_v17.db/reports"
    os.environ["RC6_DECISION_EVIDENCE_ROOT"] = str(reports)
    sample = read_bounded(data / "validation", as_of=datetime.now(timezone.utc))
    reasons = {"SIN_PUBLICACION", "PUBLICATION_SHAPE", "PUBLICATION_REJECTED", "PUBLICATION_CLOCK_UNVERIFIED",
               "PUBLISHED_EMPTY_SAMPLE", "PUBLISHED_SAMPLE_SCOPE_UNVERIFIED", "PUBLICATION_SAMPLE_TRUNCATED",
               "NO_COMPARABLE_PROFILES_IN_SAMPLE", "PAPER_PRIVATE_SOURCE_UNAVAILABLE", "HISTORICAL_PUBLICATION_NOT_LIVE"}
    from inspect import signature
    from rc6_audit_evidence.sqlite_snapshot import readonly_copy
    from scripts.porota_rootless_host import DB_RELATIVE
    db = data.parent / DB_RELATIVE
    if any(path.is_symlink() for path in (db, *db.parents)):
        raise ValueError("DATA_FILE_ALIAS")
    sizes = {}
    for role, suffix in (("database", ""), ("wal", "-wal"), ("shm", "-shm")):
        member = db.with_name(db.name + suffix)
        if member.is_symlink():
            raise ValueError("DATA_FILE_ALIAS")
        try:
            sizes[role] = member.stat().st_size
        except FileNotFoundError:
            sizes[role] = None
    source_error = sample.get("source_error_code")
    if not isinstance(source_error, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", source_error):
        source_error = None
    compact = audit.file_json(reports / "decision_evidence_counterfactual_latest.json")
    same_publication = (audit.stamp(compact.get("generated_at")) == audit.stamp(sample.get("as_of"))
                        and compact.get("source_error_code") == source_error)
    outcomes = ("WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT", "INSUFFICIENT_EVIDENCE")
    counts = sample.get("counts") or {}
    return {
        "as_of": audit.stamp(sample.get("as_of")),
        "source_error_code": source_error,
        "compact_clock_and_code_match": same_publication,
        "source_size_bytes_at_read": sizes,
        "reader_default_source_budget_bytes": signature(readonly_copy).parameters["max_source_bytes"].default,
        "reason": sample["reason"] if sample.get("reason") in reasons else "OTHER",
        "total": sample.get("total") if type(sample.get("total")) is int else None,
        "inspected_decisions": sample.get("inspected_decisions") if type(sample.get("inspected_decisions")) is int else None,
        "counts": {key: counts[key] for key in outcomes if type(counts.get(key)) is int},
    }


def host(pin, expected, since, phase):
    import causal_probe as old
    from deep_data import excursions
    root = Path("/opt/porota-trading")
    source = Path.home()/".local/state/porota-rc6/releases"/pin["source_sha"]/"source"
    if os.getuid() == 0 or os.getuid() != os.geteuid() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("HOST_IDENTITY_UNVERIFIED")
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates
    for name, field in (("SOURCE","source_sha"),("TREE","source_tree"),("PRODUCT","deployment_sha"),
                        ("IMAGE","image_id"),("ATTEMPT","attempt")):
        setattr(old,name,pin[field])
    os.environ.update(POROTA_BUILD_SHA=pin["source_sha"],POROTA_CANDIDATE_TREE_SHA=pin["source_tree"])
    data = root/"data"
    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, release = verified_host(root, identity)
        if coordinates(current) != expected or current.get("market_provider") != "IOL_REST" or (
                current.get("shadow_isolated") is not True or release.get("real_order_capability") != "BLOCKED"):
            raise ValueError("RELEASE_CHANGED")
        for role in ("dashboard","observer","shadow"):
            item = manager.check_role(current,role)
            if not item["State"].get("Running"):
                raise ValueError("RELEASE_CHANGED")
            if role in ("dashboard","observer"):
                env = dict(s.split("=",1) for s in item["Config"]["Env"] if "=" in s)
                if env.get("EXECUTION_MODE")!="SIMULATION" or env.get("REAL_ORDER_CAPABILITY")!="BLOCKED":
                    raise ValueError("PAPER_GUARD_UNVERIFIED")
            if role=="dashboard" and not any(m.get("Source")==str(data) and m.get("Destination")=="/app/data" for m in item["Mounts"]):
                raise ValueError("UNBOUND_DATA_MOUNT")
        before=database_snapshot(root/DB_RELATIVE)
        if before.get("paper_mode")!="PRODUCTION_PAPER" or type(before.get("real_orders_sent")) is not int or before["real_orders_sent"]!=0:
            raise ValueError("PAPER_GUARD_UNVERIFIED")
        observed=datetime.now(timezone.utc).isoformat()
        facts={}
        with closing(old.bounded_db(root/DB_RELATIVE)) as db:
            db.execute("BEGIN")
            if phase=="initial":
                facts={name:old.measure(fn,db) for name,fn in (("hold_pages",hold_pages),("historical_holds",old.decisions),
                                                               ("historical_excursions",excursions))}
            facts["report_registry"]=old.measure(reports,db,since)
        facts["shadow"]=old.measure(old.shadow,data)
        facts["validation"]=old.measure(old.validation,data)
        if phase == "tail":
            from deep_data import cache_details
            facts["criteria"] = old.measure(campaign_criteria, data)
            facts["selection_provenance"] = old.measure(selection_provenance, data)
            facts["iol_cache_census"] = old.measure(cache_details, data)
            facts["counterfactual_sample"] = old.measure(comparison_sample, data)
        if before!=database_snapshot(root/DB_RELATIVE) or any(not manager.check_role(current,r)["State"].get("Running")
                                                              for r in ("dashboard","observer","shadow")):
            raise ValueError("RELEASE_CHANGED")
    return {"schema":"porota.postdeploy.readback.v1","observed_at":observed,
            "completed_at":datetime.now(timezone.utc).isoformat(),"pin":pin,"historical_session":"2026-12-02",
            "installed_at":since,"phase":phase,"guard":"BLOCKED","real_orders_sent":0,"evidence":facts}


def run(reference, output, phase):
    if phase not in ("initial","tail"): raise ValueError("POSTDEPLOY_PHASE_INVALID")
    import postdeploy_guard as guard
    from scripts.porota_actions_host import connection,decode_receipt,ssh_run
    receipt=decode_receipt(reference.read_bytes())
    pin=guard.read_pin(guard.FOLDER/"postdeploy_pin.json")
    expected=guard.validate(receipt,pin)
    pins={k:pin[k] for k in guard.PINS}
    since=receipt["deployment_phases"]["physical_installation"]["observed_at"]
    source=["import sys,types"]
    for name in ("causal_probe","deep_data"):
        code=(guard.FOLDER/(name+".py")).read_text()
        source.extend([f"m=types.ModuleType({name!r});sys.modules[{name!r}]=m",f"exec(compile({code!r},{name!r},'exec'),m.__dict__)"])
    source.append(Path(__file__).read_text())
    payload=json.dumps([pins,expected,since,phase])
    with connection(os.environ) as (ssh,_,_target):
        process=ssh_run(ssh,["/usr/bin/python3","-I","-B","-","remote",payload],data="\n".join(source).encode(),timeout=100)
    if process.returncode or len(process.stdout)>170*1024:
        raise ValueError("POSTDEPLOY_SOURCE_UNVERIFIED")
    result=decode_receipt(process.stdout)
    if result.get("pin")!=pins or result.get("phase")!=phase or result.get("guard")!="BLOCKED" or type(result.get("real_orders_sent")) is not int or result["real_orders_sent"]!=0:
        raise ValueError("POSTDEPLOY_SOURCE_IDENTITY_MISMATCH")
    output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")


if __name__=="__main__":
    if sys.argv[1]=="remote":
        try: print(json.dumps(host(*json.loads(sys.argv[2])),allow_nan=False))
        except Exception: raise SystemExit(1)
    else:
        run(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3] if len(sys.argv)>3 else "initial")


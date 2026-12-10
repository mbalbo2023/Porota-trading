"""Read reviewed authority metadata, catalogue, and PAPER FCI events once."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import sys
from time import monotonic

ROOT = Path("/opt/porota-trading")
PRODUCT = "e709d8be4b77623f858ab1c208587046bd20dba4"
SOURCE = "50b5e81746cc941c23f38b06410874cbb98e4748"
TREE = "ede84fddbb656c10885c6062df9cf4f1f2baecae"


def safe(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_./:+ -]{1,112}", value) else None


def read_json(path, limit=1_048_576):
    from scripts.porota_rootless_host import read_regular
    try:
        value = json.loads(read_regular(path, limit))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, RuntimeError):
        return {}


def document_keys(record, names):
    return {key: value for key in names if (value := safe(record.get(key))) is not None}


def byma_authority(root):
    folder = root / "data/market"
    row = read_json(folder / "byma_morning_watch_latest.json")
    pending = {}
    for name, value in row.get("pending_review", {}).items():
        if safe(name) and isinstance(value, dict):
            pending[name] = document_keys(value, ("detected_at", "sha256"))
    pages = {}
    for name, value in row.get("pages", {}).items():
        if safe(name) and isinstance(value, dict):
            pages[name] = document_keys(value, ("status", "sha256", "scope")) | {
                "communications": [x for x in value.get("communication_numbers", []) if safe(x)][:30]}
    history = []
    from scripts.porota_rootless_host import no_alias
    history_path = no_alias(folder / "byma_morning_watch_history.jsonl")
    with history_path.open("rb") as source:
        source.seek(-min(history_path.stat().st_size, 32768), os.SEEK_END)
        tail = source.read(32768)
    for line in tail.splitlines()[-35:]:
        try:
            old = json.loads(line)
        except ValueError:
            continue
        history.append(document_keys(old, ("state", "observed_at")) | {
            "changed_components": [x for x in old.get("changed_components", []) if safe(x)],
            "pending_names": sorted(x for x in old.get("pending_review", {}) if safe(x)),
        })
    return document_keys(row, ("state", "observed_at")) | {"pending": pending, "pages": pages, "history_tail": history}


def paper_gate(operator):
    names = ("paper-preopen-v2.json", "paper-preopen-release-v2.json")
    fields = ("status", "reason", "issued_at", "generated_at", "calendar_date", "session_date_ar",
              "phase", "t10_state", "candidate_sha", "source_sha", "market_provider")
    return {
        name: {"present": path.is_file(), **document_keys(read_json(path, 65536), fields)}
        for name in names for path in (operator / name,)
    }


def select(db, query, args=()):
    until = monotonic() + 1
    db.set_progress_handler(lambda: int(monotonic() > until), 1000)
    try:
        return db.execute(query, args).fetchall()
    finally:
        db.set_progress_handler(None, 0)


def funds(db):
    rows = select(db, """SELECT lifecycle_id,instrument,state,updated_at
        FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'
        ORDER BY instrument,lifecycle_id LIMIT 26""")
    result = []
    for key, symbol, state, updated in rows[:25]:
        events = select(db, """SELECT from_state,to_state,occurred_at,
               CASE WHEN length(detail_json)<=32768 THEN detail_json END
          FROM paper_family_lifecycle_events WHERE family='FCI' AND lifecycle_id=?
          ORDER BY julianday(occurred_at),rowid LIMIT 32""", (key,))
        transitions = []
        for old, new, at, data in events:
            body = json.loads(data or "{}")
            proof = body.get("fci_entry_v1") or {}
            mark = body.get("mark") or {}
            dates = document_keys(body, ("due_date","valuation_date","settlement_date","payment_date",
                                         "source","native_source","known_at","as_of"))
            if isinstance(mark, dict):
                dates.update({"mark_" + k: v for k,v in document_keys(mark, ("valuation_date","known_at","provider_bar_at")).items()})
            if isinstance(proof, dict):
                dates.update({"entry_" + k: v for k,v in document_keys(proof, ("calendar_date","channel","market","currency")).items()})
                contract_days = proof.get("redemption_business_days")
                if type(contract_days) is int and 0<=contract_days<=30:
                    dates["entry_redemption_business_days"] = contract_days
            transitions.append({"from":safe(old), "to":safe(new), "at":safe(at), **dates})
        result.append({"symbol":safe(symbol), "state":safe(state), "updated_at":safe(updated), "transitions":transitions})
    return {"positions":result,"truncated":len(rows)>25}


def catalog(db):
    verdicts = select(db, """SELECT instrument_type, status, capability, COUNT(*)
                 FROM financial_instrument_catalog GROUP BY 1,2,3 LIMIT 300""")
    scope = select(db, """SELECT market,instrument_type,status,COUNT(*) FROM financial_instrument_catalog
                   WHERE market IN ('NYSE','NASDAQ','AMEX','USA','US','NYSE_ARCA','A3','ROFEX')
                      OR instrument_type IN ('INDICES','USA','US_EQUITY')
                   GROUP BY 1,2,3 LIMIT 120""")
    return {
        "by_family": [[safe(f),safe(state),safe(capability),total] for f,state,capability,total in verdicts],
        "non_local_and_derivatives": [[safe(m),safe(f),safe(s),total] for m,f,s,total in scope],
    }



def patrimonial_gates(db):
    start = "2026-12-10T13:30:00+00:00"
    rows = select(db, """SELECT symbol,evaluated_at,reason,
        CASE WHEN json_valid(detail_json) THEN json_extract(detail_json,'$.reason_code') END
        FROM trade_gate_evaluations WHERE evaluated_at>=? AND final_result='BLOCKED'
          AND patrimonial_gate='BLOCKED' ORDER BY evaluated_at DESC LIMIT 160""", (start,))
    result = []
    def reason_code(reason):
        if isinstance(reason,str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,100}", reason):
            return reason
        if isinstance(reason,str) and reason.startswith("Sin capital asignado en "):
            return "NO_ALLOCATED_CAPITAL"
        return "REASON_TEXT_NOT_EXPORTED"
    for symbol, at, reason, classification in rows:
        result.append({"symbol":safe(symbol),"at":safe(at),"reason":reason_code(reason),
                       "classification":safe(classification)})
    return {"window_from":start,"events":result,"truncated":len(rows)==160}


def exit_authority(database):
    from cg_paper_workspace import artifact_root
    receipt = read_json(artifact_root(database) / "runtime-health.json", 65536)
    if (receipt.get("source_sha"),receipt.get("candidate_tree_sha"),receipt.get("real_orders_sent")) != (SOURCE,TREE,0):
        return {"state":"NO_VERIFICADO"}
    model = receipt.get("fixed_income_sale") or {}
    children = receipt.get("children") or {}
    return {"state":"OBSERVED","at":safe(receipt.get("recorded_at")),
            "sale":document_keys(model,("state","model")),
            "signer_pin_present":bool(re.fullmatch(r"[a-f0-9]{64}",str(model.get("signer_key_sha256","")))),
            "scanner":document_keys(children.get("scanner") or {},("state",)),
            "exit_reader":document_keys(children.get("exit_reader") or {},("state",))}


def run_remote():
    account = pwd.getpwuid(os.getuid())
    if account.pw_name != "porotaadmin" or account.pw_uid != os.geteuid() or os.geteuid() == 0:
        raise ValueError("ROOTLESS_OPERATOR_UNVERIFIED")
    release_sources = Path(account.pw_dir) / ".local/state/porota-rc6/releases" / SOURCE / "source"
    if any(x.is_symlink() for x in (release_sources,*release_sources.parents)) or not release_sources.is_dir():
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(release_sources))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    identity = Identity.current()
    current, _ = read_release_state(identity)
    if (current.get("deployment_sha"),current.get("source_sha"),current.get("source_tree")) != (PRODUCT,SOURCE,TREE):
        raise ValueError("INSTALLED_RELEASE_CHANGED")
    database = ROOT / DB_RELATIVE
    before = database_snapshot(database)
    if (before!=current["database"] or current["health"]["orders_guard"]!="BLOCKED"
            or type(before.get("real_orders_sent")) is not int or before["real_orders_sent"]!=0):
        raise ValueError("PAPER_PROFILE_UNVERIFIED")
    report = {"schema":"porota.rc6.rueda-bloqueos.readonly.v1","product_sha":PRODUCT,"source_sha":SOURCE,
              "observed_at":datetime.now(timezone.utc).isoformat(),"real_orders_sent":0,
              "read_only":True,"provider_reads_generated":0,"state":"OBSERVED"}
    try:
        report["byma"] = byma_authority(ROOT)
    except (OSError,ValueError,TypeError,AttributeError) as error:
        report["byma"] = {"state":"NO_VERIFICADO","error_type":type(error).__name__}
    report["paper_gate"] = paper_gate(identity.operator)
    report["exit_authority"] = exit_authority(database)
    with sqlite3.connect(database.as_uri()+"?mode=ro",uri=True,timeout=.2) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for name, reader in (("fci",funds),("catalog",catalog),("patrimonial_gates",patrimonial_gates)):
            try:
                report[name]=reader(db)
            except (sqlite3.Error,ValueError,KeyError,TypeError) as error:
                report[name]={"state":"NO_VERIFICADO","error_type":type(error).__name__}
    if database_snapshot(database)!=before:
        raise ValueError("PAPER_SAFETY_CHANGED")
    print(json.dumps(report,sort_keys=True,allow_nan=False))


def main():
    from scripts.porota_actions_host import connection, ssh_run
    src=Path(__file__).read_text().split("def main():",1)[0]+"\nrun_remote()\n"
    try:
        with connection(os.environ) as (ssh, _, _):
            remote=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],
                           data=src.encode(), timeout=35)
        if remote.returncode or len(remote.stdout)>96000:
            raise ValueError("REMOTE_REVIEW_UNAVAILABLE")
        result=json.loads(remote.stdout)
        if result.get("read_only") is not True or result.get("real_orders_sent")!=0:
            raise ValueError("READ_ONLY_RECEIPT_UNVERIFIED")
    except (OSError,ValueError):
        result={"state":"NO_VERIFICADO","reason":"REMOTE_REVIEW_UNAVAILABLE"}
    payload=json.dumps(result,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(payload)
    print(payload,end="")
    return 0 if result["state"]=="OBSERVED" else 1


if __name__=="__main__":
    raise SystemExit(main())

"""Check the promoted RC6 observer and its persisted A3 receipt without provider calls."""
import json
import os
from pathlib import Path
import sys

from scripts.porota_actions_host import connection, ssh_run


SOURCE = "aee6e949aeff30151e02043f06147495fa910711"
DEPLOYMENT = "df974cbc8640eb1574acde0cfa4269c434d8687d"
TREE = "eff4d7c78203ae17e968b92c016dc587441192cd"

HOST_SOURCE = r'''
import json, os, re, sys
from pathlib import Path

sha, deploy, tree = sys.argv[1:4]
assert os.getuid() == os.geteuid() > 0
assert all(re.fullmatch("[0-9a-f]{40}", item) for item in (sha, deploy, tree))
release = Path.home() / ".local/state/porota-rc6/releases" / sha / "source"
assert release.is_dir() and all(not path.is_symlink() for path in (release, *release.parents))
sys.path.insert(0, str(release))

from scripts.porota_rootless_host import Identity, read_release_state
from scripts.porota_rootless_jobs import scheduler_lock, verified_host

identity = Identity.current()
with scheduler_lock(identity):
    manager, current, _ = verified_host(Path("/opt/porota-trading"), identity)
    assert (current["source_sha"], current["deployment_sha"], current["source_tree"],
            current["health"]["orders_guard"]) == (sha, deploy, tree, "BLOCKED")
    assert current["attempt"] == "48863042074-1"
    image = current["image_id"]
    assert re.fullmatch("sha256:[0-9a-f]{64}", image)
    observer = manager.check_role(current, "observer")
    started = observer["State"]["StartedAt"]
    assert observer["State"]["Running"] is True and observer["Image"] == image
    probe = sys.stdin.read(16385)
    assert len(probe) <= 16384
    text = manager.docker.call("container", "exec", current["roles"]["observer"],
                               "python", "-B", "-c", probe, sha, tree, started, timeout=15)
    assert len(text) <= 20000 and read_release_state(identity)[0] == current
    still = manager.check_role(current, "observer")
    assert still["State"]["Running"] is True and still["State"]["StartedAt"] == started
    value = json.loads(text)
    value.update(source_sha=sha, deployment_sha=deploy, source_tree=tree, image_id=image,
                 promote_attempt=current["attempt"], container_role="observer", read_only=True)
    print(json.dumps(value, separators=(",", ":"), allow_nan=False))
'''

PROBE = r'''
from datetime import datetime, timezone
from hashlib import sha256
import json, os, re, sys, time

from cg_paper_workspace import database_path
from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ, byma_paper_spot_phase
from rc6_futures_visor import CONTRACTS, SECURITY_BY_SYMBOL
from rc6_paper_admission_gate import paper_admission_check
from rc6_ppi_future_contract_policy import paper_session_state
from rc6_trader_dashboard.datasets import shadow_rows
from rc6_trader_dashboard.projection import Projection, Store, utc_clock
from scripts.porota_rootless_host import Hold, pending_native_fund_handoff
from scripts.rc6_paper_deploy_preflight import EXPOSURES

EVENT = "A3_FUTURES_PAPER_SOURCE"
EXPIRIES = {
    "DLR/DIC26": "2026-12-30T15:00:00-03:00",
    "DLR/ENE27": "2027-01-29T15:00:00-03:00",
    "DLR/FEB27": "2027-02-26T15:00:00-03:00",
}
WORKER_STATES = {
    "WAITING_FOR_MARKET", "WAITING_FOR_LIVE_TRADE", "OBSERVED",
    "A3_VISOR_BOOK_OR_STREAM_STALE", "OUTSIDE_FUTURES_PAPER_WINDOW",
    "A3_VISOR_DISCONNECTED", "A3_VISOR_CONNECTION_UNAVAILABLE",
}

def code(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", value) else None

def stat(value):
    return value if type(value) is int and value >= 0 else None

def registry():
    records = {}
    valid = set(CONTRACTS) == set(EXPIRIES)
    for symbol, expected in EXPIRIES.items():
        contract = CONTRACTS.get(symbol)
        item = {"expiry_art": None, "expiry_utc": None, "security_id": None}
        if contract is not None:
            clock = utc_clock(contract.expires_at)
            exact = clock == utc_clock(expected) and (
                contract.symbol, contract.family, contract.market,
                contract.currency, contract.settlement,
            ) == (symbol, "FUTUROS", "A3", "ARS", "INMEDIATA")
            expected_id = "rx_DDF_DLR_" + symbol.split("/", 1)[1]
            actual_id = SECURITY_BY_SYMBOL.get(symbol)
            item.update(expiry_art=datetime.fromisoformat(clock).astimezone(TZ).isoformat() if clock else None,
                        expiry_utc=clock, security_id=actual_id if actual_id == expected_id else None)
            valid = valid and exact and actual_id == expected_id
        else:
            valid = False
        records[symbol] = item
    return {"exact_match": valid, "contracts": records}

def latest_a3_event(store, started, now):
    rows = store.query("""SELECT id, event_at, source,
        CASE WHEN length(CAST(detail AS BLOB)) <= 4096 THEN detail END AS detail
        FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
        WHERE event_type=? ORDER BY julianday(event_at) DESC, id DESC LIMIT 1""", (EVENT,))
    if not rows:
        return {"event_type": EVENT, "state": "NO_VERIFICADO", "reason": "RECEIPT_NOT_FOUND"}
    row = rows[0]
    stamp = utc_clock(row["event_at"])
    raw = row["detail"]
    evidence = {"event_type": EVENT, "event_id": stat(row["id"]), "source": code(row["source"]),
                "event_at_utc": stamp,
                "event_at_art": datetime.fromisoformat(stamp).astimezone(TZ).isoformat() if stamp else None,
                "detail_sha256": sha256(raw.encode()).hexdigest() if isinstance(raw, str) else None,
                "after_observer_start": bool(stamp and started <= stamp <= utc_clock(now))}
    try:
        item = json.loads(raw) if isinstance(raw, str) else {}
        names = item.get("observed_contracts") if isinstance(item, dict) else None
        state = item.get("state") if isinstance(item, dict) else None
        valid = (
            evidence["source"] == "PRODUCTION_PAPER" and evidence["event_id"] is not None
            and evidence["after_observer_start"] and evidence["detail_sha256"]
            and isinstance(state, str) and state in WORKER_STATES and isinstance(names, list)
            and all(isinstance(name, str) and name in EXPIRIES for name in names)
            and names == sorted(set(names)) and (state == "OBSERVED") == bool(names)
        )
    except (TypeError, ValueError):
        valid, names, state = False, None, None
    evidence.update(state="VALIDADO_RUNTIME" if valid else "NO_VERIFICADO",
                    worker_state=state if isinstance(state, str) and state in WORKER_STATES else None,
                    observed_contracts=names if isinstance(names, list)
                        and all(isinstance(name, str) and name in EXPIRIES for name in names) else None)
    if not valid:
        evidence["reason"] = "RECEIPT_PREDATES_OBSERVER" if stamp and stamp < started else "RECEIPT_CONTRACT_INVALID"
    return evidence

def fresh_quota(projection, started, phase):
    # A different release, an archive or a CLOSED market cannot attest a current quota.
    if phase != "OPEN" or projection.live_selection.get("state") != "LIVE_SELECTION":
        return None
    selected = projection.live_selection["report"]
    cut = utc_clock(selected.get("as_of"))
    if cut is None or cut < started:
        return None
    engines = []
    for row in shadow_rows(projection, "capacity").rows:
        scanner = row.get("scanner") or {}
        stamp = utc_clock(scanner.get("observed_at"))
        engine = row.get("engine")
        if (engine not in {"EQUITY_SPOT", "SCALPING"} or utc_clock(row.get("as_of")) != cut
                or not stamp or not started <= stamp <= cut or scanner.get("freshness") != "FRESH"):
            continue
        plan = (selected.get("engines") or {}).get(engine) or {}
        capacity = plan.get("capacity") or {}
        if capacity.get("source") != "IOL_REST":
            continue
        reasons = capacity.get("reason_codes")
        engines.append({"engine": engine, "recommendation": code(row.get("state")),
                        "reason_codes": [r for r in reasons[:8] if code(r) and r.startswith("IOL_CAPACITY_")]
                        if isinstance(reasons, list) else [],
                        "open_quota": stat(row.get("safe_capacity")), "base_quota": stat(row.get("baseline_limit")),
                        "scanner_at": stamp, "scanner_pairs": stat(scanner.get("latest_pair_count")),
                        "scanner_cycles": stat(scanner.get("completed_cycles"))})
    return {"scope": "LIVE_SELECTION", "plan_at": cut, "engines": engines} if engines else None

assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA")) == tuple(sys.argv[1:3])
now = datetime.now(timezone.utc)
started = utc_clock(sys.argv[3])
assert started and started <= utc_clock(now)
local = now.astimezone(TZ)
phase = byma_paper_spot_phase(now)
with Store(database_path(), now=now) as store:
    db = store.connection
    assert db is not None and db.execute("PRAGMA query_only").fetchone()[0] == 1
    stop = time.monotonic() + 5
    db.set_progress_handler(lambda: int(time.monotonic() > stop), 10000)
    projection = Projection(store)
    runtime = projection.runtime
    assert runtime["mode"] == "PRODUCTION_PAPER" and type(runtime["real_orders_sent"]) is int and runtime["real_orders_sent"] == 0
    exposures = {}
    for family, table, active in EXPOSURES:
        rows = store.query(f"SELECT COUNT(*) n FROM {table} WHERE status=?", (active,))
        exposures[family] = rows[0]["n"] if len(rows) == 1 else None
    funds = store.query("""SELECT state, COUNT(*) n, MIN(updated_at) since, MAX(updated_at) latest
        FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED' GROUP BY state""")
    fci = {code(row["state"]): {"n": row["n"], "earliest_update": utc_clock(row["since"]),
           "latest_update": utc_clock(row["latest"])} for row in funds if code(row["state"])}
    assert len(fci) == len(funds)
    fci_total = sum(row["n"] for row in funds)
    fci_guard = {"status": "NO_LIABILITIES"}
    if fci_total:
        try:
            count = pending_native_fund_handoff(db, now)
            fci_guard = {"status": "ELIGIBLE_BY_NATIVE_GUARD", "verified_count": count}
        except Hold as error:
            fci_guard = {"status": "BLOQUEADO", "cause": code(str(error)) or "NATIVE_FUND_HANDOFF_UNVERIFIED"}
    admission = paper_admission_check(now=now)
    a3_event = latest_a3_event(store, started, now)
    contracts = registry()
    quota = fresh_quota(projection, started, phase)
    a3_session = paper_session_state(now) or "OPEN"
    observed = not store.errors and contracts["exact_match"] and a3_event["state"] == "VALIDADO_RUNTIME"
    receipt = {
        "state": "VALIDADO_RUNTIME" if observed else "NO_VERIFICADO",
        "at_utc": now.isoformat(), "at_art": local.isoformat(), "observer_started_at_utc": started,
        "mode": runtime["mode"], "real_orders_sent": runtime["real_orders_sent"], "orders_guard": "BLOCKED",
        "runtime_session": code(runtime.get("session_state")), "process_state": code(runtime.get("process_state")),
        "heartbeat": utc_clock(runtime.get("heartbeat_at")), "market_phase": phase,
        "calendar_regular_close_art": BYMA_PAPER_SPOT.regular_close.isoformat(),
        "open": exposures, "fci_count": fci_total, "fci_by_state": fci, "fci_native_guard": fci_guard,
        "admission": {"allowed": admission.allowed, "cause": code(admission.reason), "kind": code(admission.source),
                      "receipt_at_utc": utc_clock(admission.receipt_at), "t10_state": code(admission.t10_state)},
        "a3_paper_session": a3_session, "a3_worker_event": a3_event, "a3_contract_registry": contracts,
        "query_errors": len(store.errors),
    }
    if quota is not None:
        receipt["shadow_quota"] = quota
    else:
        receipt["shadow_quota_scope"] = "OUTSIDE_SPOT_OPEN" if phase != "OPEN" else "CURRENT_CAUSAL_CUT_UNAVAILABLE"
print(json.dumps(receipt, allow_nan=False))
'''


def main():
    payload = {"state": "NO_VERIFICADO", "reason": "AUTHENTICATED_SOURCE_READ_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh, _, _):
            result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-c", HOST_SOURCE, SOURCE, DEPLOYMENT, TREE],
                             data=PROBE.encode(), timeout=32)
        if result.returncode == 0 and len(result.stdout) <= 20000:
            payload = json.loads(result.stdout)
        elif result.stderr:
            kind = result.stderr.strip().splitlines()[-1].split(b":", 1)[0].decode(errors="ignore")
            payload["reason"] = {
                "AssertionError": "SOURCE_ATTESTATION_MISMATCH", "AttributeError": "SOURCE_ATTRIBUTE_UNAVAILABLE",
                "TypeError": "SOURCE_TYPE_UNVERIFIED", "KeyError": "SOURCE_FIELD_UNAVAILABLE",
                "ValueError": "SOURCE_DATA_UNAVAILABLE", "ModuleNotFoundError": "SOURCE_IMPORT_FAILED",
            }.get(kind, payload["reason"])
    except (OSError, ValueError):
        pass
    Path(sys.argv[1]).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0 if payload.get("state") == "VALIDADO_RUNTIME" else 1


if __name__ == "__main__":
    raise SystemExit(main())

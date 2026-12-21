"""Exact options census from one read-only native snapshot; aggregate only."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import time

CANDIDATE_GUARD_BLOB = "3ec1cb5313a7a2406df1f488c450e57878a8fee8"
FAMILY = "OPCIONES"
EXPIRED, ACTIVE, UNKNOWN = "EXPIRED_WITH_PROOF", "ACTIVE_WITH_PROOF", "UNVERIFIED"
MAX_SCANNER = 16000
MAX_OPTIONS = 3000
MAX_PHYSICAL = 100000
MAX_NONTERMINAL = 512
MAX_CYCLE_BYTES = 1048576
SQL_SECONDS = 12
WALL_SECONDS = 24


def tag(v):
    return v if isinstance(v, str) and re.fullmatch(r"[A-Z0-9_]{1,96}",v) else "UNCLASSIFIED"


def aware(v):
    from bs_instrument_contracts import aware_datetime
    return aware_datetime(v)


def expiry_class(key, record, contract, now):
    """V3 proof predicate with real as-of time for *both* past and future terms."""
    from bu_instrument_catalog import ppi_option_full_key_evidence_reason
    from rc6_ppi_option_contract_policy import OPTION_DERIVED_SOURCE_REF, parse_ppi_option_description
    try:
        expiry = aware(contract.expires_at)
        raw = record["raw"]
        proof = raw["financial_contract_v17"]["field_provenance"]["expires_at"]
        terms = parse_ppi_option_description(record["description"])
        if (contract.key != key or contract.metadata_source != "CONTRACT_EVIDENCE_V2_BOUND"
                or ppi_option_full_key_evidence_reason(record) or not terms
                or "description" in raw and raw["description"] != record["description"]
                or proof["source_class"] != "DERIVED_OFFICIAL_RULE"
                or proof["source_ref"] != OPTION_DERIVED_SOURCE_REF
                or not re.fullmatch("[0-9a-f]{64}", proof["evidence_hash"])
                or not aware(proof["observed_at"]) <= now
                or proof.get("effective_at") and aware(proof["effective_at"]) > now
                or contract.underlying != terms["underlying"] or contract.option_right != terms["option_right"]
                or contract.strike != Decimal(terms["strike"])
                or expiry != aware(terms["expires_at"])):
            return UNKNOWN
        return EXPIRED if expiry <= now else ACTIVE
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        return UNKNOWN


def exact_partition(inventory, scanner, mapping, now):
    from bu_instrument_catalog import contract_for
    from rc6_sector_coverage import _scan_row, _stream_holds

    parents = defaultdict(list)
    for key in scanner:
        if key[1] in {"ACCIONES", "CEDEARS"}:
            parents[key[0]].append(key)
    stream_holds = _stream_holds(scanner)
    counts, installed_holds, replay_holds = Counter(), Counter(), Counter()
    mapped, unambiguous, installed_hints, replay_hints = 0, 0, 0, 0
    by_key = {}
    for key in scanner:
        if key[1] != FAMILY:
            continue
        record = inventory[key]
        try:
            contract = contract_for(record)
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
            contract = None
        expiry = expiry_class(key, record, contract, now)
        gate = _scan_row(key, record, mapping, now, parents, None)
        sector_ok = bool(gate["sector"])
        transport_ok = key not in stream_holds
        hint = gate["entry"] == "REQUIRES_LIVE_GATES" and transport_ok
        replay_hint = hint and expiry != EXPIRED
        reason = tag(stream_holds[key][0] if not transport_ok else gate["reason"])
        replay_reason = ("OPTION_CONTRACT_EXPIRED" if hint and expiry == EXPIRED else reason)
        counts[(expiry, "MAPPED" if sector_ok else "UNMAPPED", "UNAMBIGUOUS" if transport_ok else "TRANSPORT_HOLD",
                "HINT" if hint else "HOLD", "HINT" if replay_hint else "HOLD")] += 1
        if not hint:
            installed_holds[reason] += 1
        if not replay_hint:
            replay_holds[replay_reason] += 1
        mapped += int(sector_ok); unambiguous += int(transport_ok)
        installed_hints += int(hint); replay_hints += int(replay_hint)
        by_key[key] = expiry
    total = sum(counts.values())
    assert total == len(by_key)
    assert total == installed_hints + sum(installed_holds.values()) == replay_hints + sum(replay_holds.values())
    return ({
        "status": "OBSERVED", "scope": "EXACT_SCANNER_CATALOG_AND_INSTALLED_STRUCTURAL_GATE_NOT_LIVE_READY",
        "scanner_option_exact_keys": total, "sector_mapped": mapped, "transport_unambiguous": unambiguous,
        "expiry": {state: sum(n for k,n in counts.items() if k[0]==state) for state in (EXPIRED,ACTIVE,UNKNOWN)},
        "installed_structural_hints": installed_hints, "v3_replay_structural_hints": replay_hints,
        "v3_only_hint_removed": installed_hints-replay_hints,
        "installed_holds_by_reason": dict(sorted(installed_holds.items())),
        "v3_replay_holds_by_reason": dict(sorted(replay_holds.items())),
        "partition_keys": ["expiry", "sector", "transport", "installed_gate", "v3_gate"],
        "partition": [{"key": list(k), "count": n} for k,n in sorted(counts.items())],
        "entry_authority": False, "expiry_replay_guard_blob": CANDIDATE_GUARD_BLOB,
    }, by_key)


def count(v):
    return v if type(v) is int and 0 <= v <= 1000000 else None


def family_count(v):
    if not isinstance(v,dict) or any(count(n) is None for n in v.values()):
        return None
    return v.get(FAMILY,0)


def key_list_count(v):
    if not isinstance(v,list) or len(v)>MAX_SCANNER or any(not isinstance(k,list) or len(k)!=5 or not all(isinstance(x,str) for x in k) for k in v):
        return None
    return sum(k[1]==FAMILY for k in v)


def clock(v):
    try:
        return aware(v).astimezone(timezone.utc).isoformat()
    except (ValueError,TypeError,AttributeError):
        return None


def latest_cycle(db, now, source, tree, installed):
    result = {"status": "NO_VERIFICADO", "scope":"LATEST_PERSISTED_CURRENT_RELEASE_ONLY_NOT_LIVE_POLL"}
    try:
        row = db.execute("""SELECT id,started_at,finished_at,
              CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END
              FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1""", (MAX_CYCLE_BYTES,)).fetchone()
        if not row or not row[3]:
            return {**result,"reason":"LATEST_CYCLE_ABSENT_OR_BOUNDED"}
        result.update(cycle_id=row[0],started_at=clock(row[1]),finished_at=clock(row[2]))
        if not installed <= aware(row[1]) <= aware(row[2]) <= now:
            return {**result,"reason":"LATEST_CYCLE_CLOCK_OR_RELEASE_WINDOW"}
        raw = row[3]
        data = json.loads(raw[raw.index("{"):])
        scan,plan = data["paper_family_scan"],data["active_plan"]
        if (scan["source_sha"],scan["source_tree"])!=(source,tree):
            return {**result,"reason":"LATEST_CYCLE_OTHER_RELEASE"}
        adaptive = plan.get("iol_adaptive_batch") or {}
        stream = plan.get("iol_stream_coverage") or {}
        activity = stream.get("recent_stream_activity")
        recent = {"status":"NO_VERIFICADO","reason":"RECENT_STREAM_ACTIVITY_NOT_PERSISTED"}
        if isinstance(activity,dict):
            by_family = activity.get("by_family")
            at = clock(activity.get("observed_at"))
            if isinstance(by_family,dict) and at and aware(at)<=now:
                states = by_family.get(FAMILY,{})
                if isinstance(states,dict) and all(tag(s)!="UNCLASSIFIED" and count(n) is not None for s,n in states.items()):
                    recent = {"status":"OBSERVED","observed_at":at,"counts":dict(sorted(states.items()))}
        result.update(status="OBSERVED",age_s=round((now-aware(row[2])).total_seconds(),3),
                      option_eligible=family_count(scan.get("eligible")),
                      option_selected=family_count(scan.get("selected")),
                      option_reads=family_count(scan.get("reads_started")),
                      option_fresh=family_count(scan.get("fresh_pairs")),
                      option_demand_protected_or_fresh=family_count(adaptive.get("demand_by_family")),
                      fresh_candidates_all=count(adaptive.get("fresh_candidates")),
                      protected_positions_all=count(adaptive.get("protected_positions")),
                      window_slots=count(adaptive.get("window_slots")),dispatch_limit=count(adaptive.get("dispatch_limit")),
                      option_stream_priority=key_list_count(stream.get("priority")),
                      option_stream_discovery=key_list_count(stream.get("discovery")),
                      stream_prepared=stream.get("prepared") if type(stream.get("prepared")) is bool else None,
                      option_recent_stream=recent)
        needed=("option_eligible","option_selected","option_reads","option_fresh","option_demand_protected_or_fresh")
        if any(result[k] is None for k in needed):
            result["demand_projection_status"]="NO_VERIFICADO"
        else:
            result["demand_projection_status"]="OBSERVED"
        return result
    except (AttributeError,KeyError,TypeError,ValueError,sqlite3.Error):
        return {**result,"reason":"LATEST_CYCLE_READ_UNVERIFIED"}


def bounded_catalog_and_positions(db):
    # Covering index in the physical schema; do not materialize raw metadata.
    physical = db.execute("""SELECT status,COUNT(*) FROM financial_instrument_catalog
                          WHERE instrument_type=? GROUP BY status""",(FAMILY,)).fetchall()
    total = sum(row[1] for row in physical)
    assert total <= MAX_PHYSICAL
    # Nonterminal positions are counted independently of scanner/hints. This
    # is a ledger row witness, NOT a validated executable EXIT/position.
    rows = db.execute("""SELECT symbol,asset_class,market,currency,settlement
        FROM paper_positions WHERE asset_class=? AND status NOT IN ('CLOSED','CANCELLED_ADMIN')
        LIMIT ?""",(FAMILY,MAX_NONTERMINAL+1)).fetchall()
    assert len(rows)<=MAX_NONTERMINAL
    statuses=Counter()
    for status, n in physical:
        statuses[tag(status)] += n
    return ({"physical_option_rows":total,"physical_option_status":dict(sorted(statuses.items()))},[tuple(r) for r in rows])


def observation(db, path, now, source, tree, installed):
    from bu_instrument_catalog import iol_spot_catalog
    from rc6_iol_market_gateway import iol_gateway_identities
    from rc6_sector_coverage import _Snapshot
    from es_policy_context_rc6 import _explicit_sector_map

    physical, nonterminal = bounded_catalog_and_positions(db)
    # The same current exact scanner selector. Static row witnesses are
    # materialized lazily; parse only option metadata for our structural census.
    assert db.execute("SELECT count(*) FROM financial_instrument_catalog").fetchone()[0]<=MAX_PHYSICAL
    store = _Snapshot(path, db)
    inventory = iol_spot_catalog(store,now=now,include_contracts=True,scanner_plan=True)
    assert len(inventory)<=MAX_SCANNER
    scanner = iol_gateway_identities(inventory)
    assert sum(k[1]==FAMILY for k in scanner)<=MAX_OPTIONS
    mapping = _explicit_sector_map(db,at=now)
    report,keys = exact_partition(inventory,scanner,mapping,now)
    # Preserve all nonterminal ledger rows even outside scanner scope.
    position_counts=Counter(keys.get(k,"OUTSIDE_SCANNER_SCOPE") for k in nonterminal)
    return {"catalog": {**physical,**report,
                         "catalog_selector_options":sum(k[1]==FAMILY for k in inventory),
                         "gateway_scope_options":sum(k[1]==FAMILY for k in scanner)},
            "option_ledger": {"scope":"NONTERMINAL_POSITION_ROWS_NOT_VALIDATED_EXIT",
                              "rows":len(nonterminal),"expiry_or_scope":dict(sorted(position_counts.items())),
                              "exit_excluded":False},
            "latest_cycle":latest_cycle(db,now,source,tree,installed)}


def _deadline(*_):
    raise TimeoutError("OPTIONS_CENSUS_WALL_BUDGET")


def main():
    from cg_paper_workspace import database_path
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    source,tree,install,mode=sys.argv[1:5]
    assert mode in ("postdeploy","baseline_diagnostic")
    assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
    assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(source,tree,"IOL_REST")
    now=datetime.now(timezone.utc); installed=aware(install)
    assert installed<=now
    os.nice(8)
    out={"scope":"OPTIONS_CURRENT_NATIVE_AGGREGATES_READ_ONLY","phase":mode,"source_sha":source,"source_tree":tree,
         "cut_at_utc":now.isoformat(),"query_only":True,"real_orders_sent":0,"entry_authority":False}
    signal.signal(signal.SIGALRM,_deadline);signal.alarm(WALL_SECONDS)
    try:
        path=database_path()
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            assert db.execute("PRAGMA query_only").fetchone()[0]==1
            db.execute("BEGIN")
            assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
            deadline=time.monotonic()+SQL_SECONDS
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),4000)
            out.update(observation(db,path,now,source,tree,installed))
            db.set_progress_handler(None,0)
            assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
        out["status"]="OBSERVED"
    except (TimeoutError,sqlite3.Error,AssertionError,ValueError,TypeError,KeyError,AttributeError) as exc:
        # No partial sums can masquerade as the complete options census.
        out={k:v for k,v in out.items() if k not in ("catalog","option_ledger","latest_cycle")}
        out.update(status="NO_VERIFICADO",reason=type(exc).__name__)
    finally:
        signal.alarm(0)
    print(json.dumps(out,sort_keys=True,separators=(",",":"),allow_nan=False))


if __name__=="__main__":
    main()

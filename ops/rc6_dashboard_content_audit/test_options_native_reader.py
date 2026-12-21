from datetime import timedelta, timezone
import json
import sqlite3
from contextlib import closing

from tests.test_rc6_option_expiry_hints import ACTIVE, EXPIRED, NOW, PARENT, option, mapped
from tests.test_rc6_iol_daily_eod import database, position
from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from options_native_payload import (ACTIVE as ACTIVE_PROOF, EXPIRED as EXPIRED_PROOF, UNKNOWN,
                                    observation, latest_cycle)


SOURCE,TREE="a"*40,"b"*40
UNKNOWN_KEY=("TESTC1800Z", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
OUTSIDE_KEY=("TESTC1800X", "OPCIONES", "BYMA", "ARS", "INMEDIATA")


def insert_cycle(conn, detail):
    fields=("started_at","finished_at","eligible_total","selected_count","successful_count",
            "failed_count","duration_seconds","cursor_before","cursor_after","recommended_limit","detail")
    conn.execute("INSERT INTO universe_cycle_metrics("+",".join(fields)+") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 ((NOW-timedelta(seconds=5)).isoformat(),(NOW-timedelta(seconds=1)).isoformat(),
                  4,1,1,0,4,0,1,1,"fixture "+json.dumps(detail)))


def cycle():
    return {"paper_family_scan":{"source_sha":SOURCE,"source_tree":TREE,"eligible":{"OPCIONES":3},
                               "selected":{"ACCIONES":1},"reads_started":{},"fresh_pairs":{}},
            "active_plan":{"iol_adaptive_batch":{"demand_by_family":{"ACCIONES":1},
                       "protected_positions":0,"fresh_candidates":1,"window_slots":1,"dispatch_limit":1},
                           "iol_stream_coverage":{"priority":[list(ACTIVE)],"discovery":[list(EXPIRED)],
                             "prepared":True,"recent_stream_activity":{
                             "observed_at":(NOW-timedelta(seconds=2)).isoformat(),"by_family":{"OPCIONES":{"TRADE_FRESH":1}}}}}}


def test_exact_native_census_no_keys_in_output_and_no_exit_exclusion(tmp_path, monkeypatch, mapped):
    path=database(tmp_path,monkeypatch,(PARENT,))
    _support_schema(PaperStore(str(path)))
    with sqlite3.connect(path) as conn:
        raw_parent=dict(ticker=PARENT[0],type=PARENT[1],market=PARENT[2],currency=PARENT[3],
                        settlement=PARENT[4],_discovery_source="PPI_PRIMARY")
        conn.execute("""INSERT INTO financial_instrument_catalog VALUES
                    (?,?,?,?,?,'PPI_FIELD','',?,'fixture','AVAILABLE','READY_PAPER_SPOT',?)""",
                     (*PARENT,(NOW-timedelta(days=1)).isoformat(),json.dumps(raw_parent)))
        rows=[option(EXPIRED,"18/12/2026"),option(ACTIVE,"19/02/2027"),option(UNKNOWN_KEY,"18/12/2026")]
        rows[2]["raw"]["financial_contract_v17"]["field_provenance"]["expires_at"]["source_ref"]="UNKNOWN"
        for row in rows:
            key=tuple(row[name] for name in ("ticker","instrument_type","market","currency","settlement"))
            conn.execute("""INSERT INTO financial_instrument_catalog VALUES
                        (?,?,?,?,?,'PPI_FIELD',?,?,'fixture','AVAILABLE','READY_PAPER_OPTION_LONG',?)""",
                         (*key,row["description"],row["last_seen_at"],json.dumps(row["raw"])))
            conn.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",(*key,row["last_seen_at"]))
        # Two nonterminal obligations: one exactly expired, one outside catalog.
        position(conn,EXPIRED,number=888)
        position(conn,OUTSIDE_KEY,number=889)
        conn.execute("UPDATE paper_positions SET status='OPEN' WHERE paper_id IN ('PAPER-fixture-888','PAPER-fixture-889')")
        insert_cycle(conn,cycle())
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as reader:
        reader.row_factory=sqlite3.Row
        reader.execute("PRAGMA query_only=ON");reader.execute("BEGIN")
        report=observation(reader,path,NOW,SOURCE,TREE,NOW-timedelta(days=1))
        assert reader.total_changes==0 and reader.in_transaction
    c=report["catalog"]
    assert c["scanner_option_exact_keys"]==3 and c["expiry"]=={EXPIRED_PROOF:1,ACTIVE_PROOF:1,UNKNOWN:1}
    assert c["sector_mapped"]==3 and c["transport_unambiguous"]==3
    # Replay must remove the expired candidate, whether installed is old or V3.
    assert c["v3_replay_structural_hints"]==2, c
    assert report["option_ledger"]["rows"]==2 and report["option_ledger"]["exit_excluded"] is False
    assert report["option_ledger"]["expiry_or_scope"]=={EXPIRED_PROOF:1,"OUTSIDE_SCANNER_SCOPE":1}
    assert report["latest_cycle"]["option_demand_protected_or_fresh"]==0
    assert report["latest_cycle"]["option_recent_stream"]=={"status":"OBSERVED",
            "observed_at":(NOW-timedelta(seconds=2)).astimezone(timezone.utc).isoformat(),
            "counts":{"TRADE_FRESH":1}}
    out=json.dumps(report)
    assert all(json.dumps(k[0]) not in out for k in (EXPIRED,ACTIVE,UNKNOWN_KEY,PARENT,OUTSIDE_KEY))


def test_missing_demand_is_not_zero_and_other_release_not_latest(tmp_path, monkeypatch):
    path=database(tmp_path,monkeypatch,(PARENT,))
    _support_schema(PaperStore(str(path)))
    with sqlite3.connect(path) as conn:
        d=cycle();del d["active_plan"]["iol_adaptive_batch"]["demand_by_family"]
        insert_cycle(conn,d)
        status=latest_cycle(conn,NOW,SOURCE,TREE,NOW-timedelta(days=1))
        assert status["option_demand_protected_or_fresh"] is None and status["demand_projection_status"]=="NO_VERIFICADO"
        assert latest_cycle(conn,NOW,"c"*40,TREE,NOW-timedelta(days=1))["reason"]=="LATEST_CYCLE_OTHER_RELEASE"

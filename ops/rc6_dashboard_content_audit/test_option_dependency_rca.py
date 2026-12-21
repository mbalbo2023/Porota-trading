from datetime import timedelta
from contextlib import closing
import json, sqlite3

from tests.test_rc6_option_expiry_hints import ACTIVE, EXPIRED, NOW, PARENT, mapped, option
from tests.test_rc6_iol_daily_eod import database
from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from options_dependency_payload import observation, dependency_census

SOURCE,TREE="a"*40,"b"*40
T1=(*PARENT[:4],"A-24HS")


def insert_parent(conn,key,*,status="AVAILABLE",cap="READY_PAPER_SPOT",ledger_status="AVAILABLE",ledger_reason="",allowed=1):
    raw=dict(ticker=key[0],type=key[1],market=key[2],currency=key[3],settlement=key[4],_discovery_source="PPI_PRIMARY")
    seen=(NOW-timedelta(days=1)).isoformat()
    conn.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'PPI_FIELD','',?,'fixture',?,?,?)",
                 (*key,seen,status,cap,json.dumps(raw)))
    if ledger_status is not None:
        conn.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",(*key,allowed,ledger_status,ledger_reason,seen))


def insert_option(conn,key,*,unknown=False):
    row=option(key,"18/12/2026" if key==EXPIRED else "19/02/2027")
    if unknown:
        row["raw"]["financial_contract_v17"]["field_provenance"]["expires_at"]["source_ref"]="UNKNOWN"
    conn.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'PPI_FIELD',?,?,'fixture','AVAILABLE','READY_PAPER_OPTION_LONG',?)",
                 (*key,row["description"],row["last_seen_at"],json.dumps(row["raw"])))
    conn.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",(*key,row["last_seen_at"]))


def observe(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as reader:
        reader.row_factory=sqlite3.Row;reader.execute("PRAGMA query_only=ON");reader.execute("BEGIN")
        out=observation(reader,path,NOW,SOURCE,TREE,NOW-timedelta(days=1))
        assert reader.total_changes==0 and reader.in_transaction
        return out["option_dependencies"]


import pytest


@pytest.mark.parametrize("case,physical_t0,cause,parent_status",[
    ("NO_T0",0,"PHYSICAL_T0_ABSENT","T1_ONLY_SHADOW"),
    ("STALE",1,"CATALOG_STATUS_STALE","T1_ONLY_SHADOW"),
    ("LEDGER_PAUSE",1,"LEDGER_STATUS_PAUSED_EXPLICIT","T1_ONLY_SHADOW"),
    ("LEDGER_NONREPLACEABLE",1,"LEDGER_VETO_NOT_IOL_REPLACEABLE","T1_ONLY_SHADOW"),
    ("GOOD",1,"EXACT_IN_SCANNER","T0_EXACT"),
    ("CURRENCY_COLLISION",1,"WIRE_CURRENCY_AMBIGUITY","NO_SCANNER_PARENT"),
])
def test_exact_parent_cause_real_selector(tmp_path,monkeypatch,mapped,case,physical_t0,cause,parent_status):
    path=database(tmp_path,monkeypatch,())
    _support_schema(PaperStore(str(path)))
    with sqlite3.connect(path) as conn:
        insert_parent(conn,T1)
        if case=="STALE":insert_parent(conn,PARENT,status="STALE")
        elif case=="LEDGER_PAUSE":insert_parent(conn,PARENT,ledger_status="PAUSED_EXPLICIT",allowed=0)
        elif case=="LEDGER_NONREPLACEABLE":insert_parent(conn,PARENT,allowed=0,ledger_reason="OPERATOR_HOLD")
        elif case in ("GOOD","CURRENCY_COLLISION"):insert_parent(conn,PARENT)
        if case=="CURRENCY_COLLISION":
            insert_parent(conn,(PARENT[0],PARENT[1],PARENT[2],"USD",PARENT[4]))
        insert_option(conn,EXPIRED)
        insert_option(conn,ACTIVE,unknown=True)
    out=observe(path)
    assert out["physical_t0_rows"]==physical_t0
    assert out["unique_underlying_symbols"]==1 and out["options"]==2
    g=out["parent_groups"][0]
    assert g["key"][0]==parent_status and g["key"][3]==[cause]
    assert g["option_series"]==2
    assert out["expiry_unverified_classified"]==1
    assert out["expiry_provenance_failure_counts_nonexclusive"]=={"EXPIRY_PROVENANCE_SOURCE_UNVERIFIED":1}
    assert out["expiry_field_provenance_profile"]=={"EXACT_DERIVED_SOURCE":1,"OTHER_SOURCE":1}
    assert all(json.dumps(key[0]) not in json.dumps(out) for key in (PARENT,EXPIRED,ACTIVE))

"""Synthetic decision ledger source/render guard. No external clients."""
from datetime import timedelta
import hashlib
import json
import sqlite3

from bs4 import BeautifulSoup
import pytest
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection
from scripts import rc6_trader_same_cut_decision_render as audit
from tests import test_ws_dash_trader_terminal_08 as fixture

FEATURES={"asset_class":"ACCIONES","market":"BYMA","currency":"ARS","settlement":"INMEDIATA"}


def add(c,rowid,action="HOLD",source="PRODUCTION_PAPER",reason="NATIVE SIGNAL",features=None):
    c.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
              (rowid,source,"TEST1",f"private-key-{rowid}",fixture.STAMP,f"PRIVATE{rowid}",action,
               "0.4",reason,json.dumps(FEATURES if features is None else features)))


def gate(c,rowid,*,symbol=None,result="BLOCKED",reason="BLOCK_REASON",clock=None,detail=None,risk="BLOCKED"):
    c.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (rowid,clock or fixture.STAMP,f"private-key-{rowid}",symbol or f"PRIVATE{rowid}",
               "APPROVE","NOT_USED",risk,result,reason,None,json.dumps(detail or {})))


def receipt(c,rowid,*,capture=None,quote_clock=None,currency="ARS",valid=True,phase="NATIVE_DECISION",symbol=None):
    data={"schema":"rc6.decision-inputs.v1","capture_phase":phase,"decision_key":f"private-key-{rowid}",
          "captured_at":capture or fixture.STAMP,"decision":{"symbol":symbol or f"PRIVATE{rowid}","reason":"FIRST CAPTURE"},
          "quote_used":{"symbol":f"PRIVATE{rowid}",**FEATURES,"currency":currency,
                        "observed_at":quote_clock or fixture.STAMP,"book_at":quote_clock or fixture.STAMP}}
    raw=json.dumps(data,sort_keys=True,separators=(",",":"))
    sha=hashlib.sha256(raw.encode()).hexdigest() if valid else "0"*64
    c.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",
              (data["decision_key"],data["captured_at"],data["schema"],sha,raw))


@pytest.fixture
def db(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT",str(tmp_path/"no-live-source"))
    path=fixture.database.__wrapped__(tmp_path)
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM paper_decisions")
        c.executescript("""
         CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY, evaluated_at TEXT,decision_key TEXT UNIQUE,
            symbol TEXT,technical_gate TEXT,ai_gate TEXT,patrimonial_gate TEXT,final_result TEXT,reason TEXT,
            paper_id TEXT,detail_json TEXT);
         CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,
            schema_version TEXT,payload_sha256 TEXT,payload_json TEXT);
        """)
        for i in range(1,14):
            add(c,i,"BUY" if i in {10,11,12} else "HOLD",
                "LEGACY_IMPORT" if i==13 else "PAPER" if i==9 else "PRODUCTION_PAPER")
        add(c,100,"BUY",source="SHADOW")
        gate(c,12,detail={"economics":{"passed":False},"economics_mode":"BINDING"})
        gate(c,13,result="EXECUTED")
        receipt(c,12)
    return path


def capture(db,**kw):
    return audit.capture_decision_render(db,now=fixture.NOW,**kw)


def test_exact_denominator_page_and_historical_source_separation(db):
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["total_rows"]==13 and proof["sampled_rows"]==10
    assert proof["row_identity_matches"]==proof["dialog_identity_matches"]==10
    assert proof["page_source_counts"]=={"PRODUCTION_PAPER":8,"PAPER":1,"LEGACY_IMPORT":1}
    assert proof["population_source_counts"]=={"PRODUCTION_PAPER":11,"PAPER":1,"LEGACY_IMPORT":1}
    assert proof["native_gate_counts"]=={"gate_recorded":1,"buy_candidate_without_gate":2,
                                       "hold_without_gate":5,"other_no_gate":0,"schema_unverified":0}
    assert proof["native_exact_quote_receipts"]==1
    assert proof["admission_authority"] is False and proof["current_admission_state"]=="NO_VERIFICADO"
    assert proof["document_sha256"]==hashlib.sha256(raw).hexdigest()
    assert all(x not in json.dumps(proof) for x in ("PRIVATE","private-key","FIRST CAPTURE","BLOCK_REASON"))
    soup=BeautifulSoup(raw,"html.parser")
    assert len(soup.select("#main-table tr[data-row=true]"))==10
    assert len(soup.select("#main-table dialog"))==10


def test_second_page_and_empty(db):
    proof,raw=capture(db,offset=10)
    assert proof["state"]=="OBSERVED" and proof["total_rows"]==13 and proof["sampled_rows"]==3
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM paper_decisions")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["total_rows"]==proof["sampled_rows"]==0


@pytest.mark.parametrize("field,value,index",[
    ("result_display","EXECUTED",11),("risk","APPROVED",11),("economics_display","PASS",11),
    ("economics","PASS",8),("risk","PASS",8),("reason","WRONG",12),("reason_source","WRONG",12),
    ("gate_version_at","2030-01-01T00:00:00Z",12),("first_capture_sha256","f"*64,12),
    ("currency","USD",12),("provider_clock","2030-01-01T00:00:00Z",12),
    ("entry_authority","READY",11),("decision_source","PRODUCTION_PAPER",13),
    ("economics_display","PASS",12),("strategy","WRONG",12),
])
def test_projection_and_renderer_agree_but_source_blocks(db,monkeypatch,field,value,index):
    real=Projection.decisions
    def faulty(self,*a,**kw):
        page=real(self,*a,**kw)
        row=next(r for r in page.rows if r["id"]==index)
        row[field]=value
        return page
    monkeypatch.setattr(Projection,"decisions",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect",["row","detail","missing","extra","pager","wrong-id"])
def test_real_dom_drift(db,monkeypatch,defect):
    real=routes.build_page
    def faulty(*a,**kw):
        html,headers=real(*a,**kw)
        soup=BeautifulSoup(html,"html.parser")
        row=soup.select_one("#main-table tr[data-row=true]")
        if defect=="row": row.select_one("td[data-label='Instrumento']").string="WRONG"
        elif defect=="detail": row.select_one("dialog dl.facts dd").string="WRONG"
        elif defect=="missing": row.select_one("dialog dl.facts > div").decompose()
        elif defect=="extra": row.select_one("dialog dl.facts").append(BeautifulSoup("<div><dt>x</dt><dd>y</dd></div>","html.parser"))
        elif defect=="pager": soup.select_one("#main-table-panel nav.pager span").string="WRONG"
        else: row["id"]="wrong"
        return str(soup),headers
    monkeypatch.setattr(routes,"build_page",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_duplicate_gate_and_symbol_conflict(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE trade_gate_evaluations SET symbol='WRONG' WHERE id=12")
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("table",["paper_decisions","trade_gate_evaluations","decision_evidence_snapshots"])
def test_duplicate_exact_key(db,table):
    with sqlite3.connect(db) as c:
        c.execute(f"CREATE TABLE replacement AS SELECT * FROM {table}")
        c.execute(f"DROP TABLE {table}")
        c.execute(f"ALTER TABLE replacement RENAME TO {table}")
        c.execute(f"INSERT INTO {table} SELECT * FROM {table} WHERE decision_key='private-key-12'")
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_missing_gate_table_not_known_skipped(db):
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE trade_gate_evaluations")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["native_gate_counts"]["schema_unverified"]==8
    assert proof["native_gate_counts"]["hold_without_gate"]==0


def test_invalid_pit_hash_does_not_certify_identity_or_first_capture(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE decision_evidence_snapshots SET payload_sha256=?",( "f"*64,))
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["native_exact_quote_receipts"]==0
    assert proof["native_first_capture_receipts"]==0


@pytest.mark.parametrize("defect",["future_capture","future_quote","conflict"])
def test_broken_pit_clock_or_identity_cannot_produce_observed_receipt(db,defect):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM decision_evidence_snapshots")
        future=(fixture.NOW+timedelta(seconds=1)).isoformat()
        options={"future_capture":{"capture":future},"future_quote":{"quote_clock":future},
                 "conflict":{"currency":"USD"}}[defect]
        receipt(c,12,**options)
    proof,raw=capture(db)
    assert proof["state"] in {"BLOQUEADO","NO_VERIFICADO"} and raw is None


def test_snapshot_rollback_no_proof(db,monkeypatch):
    real=routes.build_page
    def attempted(*a,**kw):
        result=real(*a,**kw)
        try: kw["_store"].connection.rollback()
        except sqlite3.Error: pass
        return result
    monkeypatch.setattr(routes,"build_page",attempted)
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None and not proof["snapshot_transaction"]


def test_future_gate_is_not_a_valid_cut(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE trade_gate_evaluations SET evaluated_at=? WHERE id=12",
                  ((fixture.NOW+timedelta(seconds=1)).isoformat(),))
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None


def test_later_recorded_gate_does_not_replace_immutable_first_capture(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM decision_evidence_snapshots")
        earlier=(fixture.NOW-timedelta(seconds=20)).isoformat()
        receipt(c,12,capture=earlier,quote_clock=earlier)
        c.execute("UPDATE trade_gate_evaluations SET reason='NEW GATE VERSION',evaluated_at=? WHERE id=12",
                  (fixture.NOW.isoformat(),))
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["native_first_capture_receipts"]==1
    soup=BeautifulSoup(raw,"html.parser")
    row=next(tr for tr in soup.select("#main-table tr[data-row=true]") if "PRIVATE12" in tr.get_text())
    facts={v.dt.get_text(strip=True):v.dd.get_text(strip=True) for v in row.select("dialog dl.facts > div")}
    assert "NEW GATE VERSION" in facts["Motivo registrado"]
    assert "FIRST CAPTURE" in facts["Motivo de primera captura nativa"]
    assert facts["Reloj de evaluación factual al corte (UTC en recibo)"]!=facts["Reloj de primera captura nativa"]


def test_fallback_fields_are_not_exact_quote_proof(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM decision_evidence_snapshots")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["native_exact_quote_receipts"]==0
    assert proof["native_first_capture_receipts"]==0 and proof["admission_authority"] is False


def test_gate_without_economics_never_assumes_pass(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE trade_gate_evaluations SET detail_json='{}' WHERE id=12")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["native_gate_counts"]["gate_recorded"]==1
    soup=BeautifulSoup(raw,"html.parser")
    row=next(tr for tr in soup.select("#main-table tr[data-row=true]") if "PRIVATE12" in tr.get_text())
    assert "PASS" not in row.select_one("td[data-label='Economía']").get_text()


def test_projection_reordering_detected(db,monkeypatch):
    real=Projection.decisions
    def faulty(self,*a,**kw):
        page=real(self,*a,**kw)
        page.rows.reverse()
        return page
    monkeypatch.setattr(Projection,"decisions",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("offset",[-1,True,1,100010])
def test_invalid_offset_never_observed(db,offset):
    proof,raw=capture(db,offset=offset)
    assert proof["state"]=="NO_VERIFICADO" and raw is None

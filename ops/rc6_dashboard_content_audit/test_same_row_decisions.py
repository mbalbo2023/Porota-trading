"""Offline fixture: selected same-row evidence remains valid when top N moves."""
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
import sqlite3
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"fixtures"))
from semantic_compare import ledger_row_witness
from same_row_decisions import QUERY,ANCHOR_QUERY,same_rows,visible_keys

DDL="""CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_key TEXT NOT NULL UNIQUE,symbol TEXT NOT NULL,strategy_version TEXT NOT NULL,
    decided_at TEXT NOT NULL,action TEXT NOT NULL,source TEXT NOT NULL,reason TEXT NOT NULL);
CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_key TEXT NOT NULL UNIQUE,reason TEXT NOT NULL);"""
STAMP="2026-12-18T12:00:00+00:00"
NOW=datetime.fromisoformat("2026-12-18T13:00:00+00:00")

def add(db,key):
    db.execute("INSERT INTO paper_decisions(decision_key,symbol,strategy_version,decided_at,action,source,reason) VALUES(?,?,?,?,?,?,?)",
               (key,"TEST","S1",STAMP,"HOLD","PRODUCTION_PAPER","TIME_GATE"))

def item(ids):
    controls={f"row{i}":[] for i in range(len(ids))}
    dialogs=[{"target":target,"content":{"fields":list(
      {"ID de evidencia":key,"Instrumento":"TEST","Estrategia":"S1",
      "Decisión":"18/12/2026 09:00:00 ART","Acción PAPER":"· HOLD",
      "Origen del registro de decisión":"PRODUCTION_PAPER",
      "Fuente de identidad y cotización":"paper_decisions","Motivo registrado":"TIME_GATE"}.items())}}
      for target,key in zip(controls,ids)]
    return {"dialogs":dialogs,"surface":{"text":"El origen del registro identifica el productor declarado al conservar la decisión; la fuente de identidad y cotización identifica los recibos que acreditan esos datos o sólo el registro si faltan."}}, controls

def check_raises(fn):
    try:fn()
    except ValueError:return
    raise AssertionError("EXPECTED_FAIL_CLOSED")

with sqlite3.connect(":memory:") as db:
    db.executescript(DDL)
    for i in range(1,25):add(db,f"d{i}")
    db.commit()
    # Browser shows first ten as of a GET. Ten new decisions arrive before the
    # final source cut. Relative order and durable visible IDs still exist.
    old_ids=[f"d{i}" for i in range(24,14,-1)]
    observed,controls=item(old_ids)
    for i in range(25,35):add(db,f"d{i}")
    db.commit()
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    plans=[r[3].upper() for r in db.execute("EXPLAIN QUERY PLAN "+QUERY,("d24",))]
    assert len(plans)==2 and all("SEARCH" in p and "INDEX" in p and "SCAN" not in p for p in plans),plans
    anchor_plan=[r[3].upper() for r in db.execute("EXPLAIN QUERY PLAN "+ANCHOR_QUERY,(24,))]
    assert len(anchor_plan)==1 and "SEARCH" in anchor_plan[0] and "INTEGER PRIMARY KEY" in anchor_plan[0] and "SCAN" not in anchor_plan[0],anchor_plan
    expected=visible_keys(observed,controls)
    result=same_rows(db,expected,NOW)
    assert ledger_row_witness(observed,controls,{"decision_rows":result},"/en-vivo/decisiones")["matched"]
    newer=same_rows(db,[f"d{i}" for i in range(34,24,-1)],NOW)
    assert not ledger_row_witness(observed,controls,{"decision_rows":newer},"/en-vivo/decisiones")["matched"]
    check_raises(lambda:same_rows(db,[*old_ids[:-1],"missing"],NOW))
    check_raises(lambda:same_rows(db,[old_ids[0],old_ids[0]],NOW))
    check_raises(lambda:same_rows(db,list(reversed(old_ids)),NOW))
    check_raises(lambda:same_rows(db,old_ids[:9],NOW))
    check_raises(lambda:same_rows(db,[*old_ids[:-1],"d14"],NOW))
    assert len(same_rows(db,["d2","d1"],NOW))==2
    check_raises(lambda:same_rows(db,["x"]*11,NOW))
    check_raises(lambda:same_rows(db,[" d24"],NOW))
    check_raises(lambda:same_rows(db,[],NOW))
    duplicate=deepcopy(observed);duplicate["dialogs"].append(duplicate["dialogs"][0])
    check_raises(lambda:visible_keys(duplicate,controls))
    missing=deepcopy(observed);missing["dialogs"].pop()
    check_raises(lambda:visible_keys(missing,controls))
    corrupted=deepcopy(observed)
    corrupted["dialogs"][0]["content"]["fields"].append(("ID de evidencia","another"))
    check_raises(lambda:visible_keys(corrupted,controls))
    # Parameterized adversarial key lookup cannot alter the query or data.
    check_raises(lambda:same_rows(db,["d24' OR 1=1 --"],NOW))
    assert db.execute("SELECT COUNT(*) FROM paper_decisions").fetchone()==(34,)
    db.rollback()
    db.execute("PRAGMA query_only=OFF")
    db.execute("INSERT INTO trade_gate_evaluations(decision_key,reason) VALUES(?,?)",("d24","NEW_GATE_REASON"))
    db.commit()
    db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
    refreshed=same_rows(db,expected,NOW)
    # Gate update must not become a synthetic PASS by ignoring the changed reason.
    assert not ledger_row_witness(observed,controls,{"decision_rows":refreshed},"/en-vivo/decisiones")["matched"]
    db.rollback()
print("SAME_ROW_DECISION_WITNESS_OFFHOST_PASS indexed_lookups=10 anchor_seek=1 rejects_duplicates_missing_order_omission_gate_change=1")

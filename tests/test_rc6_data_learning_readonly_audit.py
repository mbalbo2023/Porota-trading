"""Standalone factual audit must never import its retired learning engine."""
import builtins
import json
import sqlite3

import pytest

from scripts import rc6_data_learning_readonly_audit as audit


def seed(tmp_path, monkeypatch):
    observer, history = tmp_path / "observer.db", tmp_path / "history.db"
    with sqlite3.connect(observer) as con:
        con.executescript("""
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
            CREATE TABLE paper_learning_samples(feature_timestamp TEXT,label_timestamp TEXT,outcome TEXT);
            INSERT INTO paper_learning_samples VALUES('2026-12-01','2026-12-02','WIN');
            INSERT INTO paper_learning_samples VALUES('2026-12-03',NULL,NULL);
        """)
    with sqlite3.connect(history) as con:
        con.executescript("""
            CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,settlement TEXT,
                date TEXT,observed_at TEXT,source TEXT);
            INSERT INTO history_canonical_v2 VALUES('EXAMPLE','ACCIONES','BYMA','A-24HS',
                '2026-12-01','2026-12-02','IOL_REST');
        """)
    monkeypatch.setattr(audit,"OBSERVER_DB",observer)
    monkeypatch.setattr(audit,"HISTORY_DB",history)
    return observer,history


def test_factual_audit_reads_both_stores_and_keeps_labels_unchanged(tmp_path, monkeypatch, capsys):
    paths=seed(tmp_path,monkeypatch)
    before={p:p.read_bytes() for p in paths}
    original=builtins.__import__
    def guard(name,*args,**kwargs):
        if name.startswith("rc6_shadow_runtime") or name in ("et_shadow_learning_rc6",):
            pytest.fail("audit attempted retired analytics")
        return original(name,*args,**kwargs)
    monkeypatch.setattr(builtins,"__import__",guard)
    assert audit.main()==0
    result=json.loads(capsys.readouterr().out)
    assert result["schema"]=="POROTA_RC6_DATA_LEARNING_READONLY_AUDIT_V2"
    assert result["status"]=="GREEN" and result["read_only"] is True
    assert result["network_calls_performed"] is result["orders_performed"] is False
    assert "shadow_learning" not in result
    assert result["observer"]["paper_learning"]["rows"]==2
    assert result["observer"]["paper_learning"]["labeled"]==1
    assert result["history"]["canonical_v2"]["identities"]==1
    assert {p:p.read_bytes() for p in paths}==before


@pytest.mark.parametrize("change", [
    "DELETE FROM observer_state",
    "UPDATE observer_state SET mode='REAL'",
    "UPDATE observer_state SET real_orders_sent=NULL",
    "UPDATE observer_state SET real_orders_sent=1",
])
def test_absence_or_unsafe_observer_cannot_publish_green(tmp_path,monkeypatch,capsys,change):
    observer,_=seed(tmp_path,monkeypatch)
    with sqlite3.connect(observer) as con:
        con.execute(change)
    assert audit.main()==2
    result=json.loads(capsys.readouterr().out)
    assert result["observer"]["state"]==result["status"]=="RED"

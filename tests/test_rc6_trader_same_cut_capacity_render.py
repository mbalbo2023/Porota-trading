"""Synthetic same-cut capacity aggregates; no actual env/config/receipt authority."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup

from rc6_trader_dashboard import capacity, routes
from rc6_trader_dashboard.components import metric
from rc6_trader_dashboard.projection import Page, Projection
from scripts import rc6_trader_same_cut_capacity_render as audit
from tests import test_ws_dash_trader_terminal_08 as fixture

AT=fixture.NOW
OLD=(AT-timedelta(hours=1)).isoformat()
START=datetime(AT.year,AT.month,AT.day,3,tzinfo=timezone.utc)
CODE="SECTOR_CONCENTRATION_LIMIT_FIXTURE_PRIVATE"


@pytest.fixture
def db(tmp_path,monkeypatch):
    settings={"POROTA_RC6_MARKET_PROVIDER":"IOL_REST","EXECUTION_MODE":"SIMULATION",
        "REAL_ORDER_CAPABILITY":"BLOCKED","PAPER_DAILY_SOFT_STOP_PCT":"2.0","MAX_DAILY_LOSS_PCT":"2.5",
        "PAPER_RISK_PER_TRADE":"0.002","PAPER_EMERGENCY_MAX_OPEN_POSITIONS":"AUTO",
        "PAPER_SECTOR_CONCENTRATION_POLICY":"BINDING","PAPER_MAX_POSITIONS_PER_SECTOR":"2"}
    for k,v in settings.items():monkeypatch.setenv(k,v)
    path=fixture.database.__wrapped__(tmp_path)
    # Keep the actual route→capacity_panel→two named aggregate panels. Only
    # unrelated family/three-cycle/admission source paths are isolated here.
    monkeypatch.setattr(Projection,"release_evidence",property(lambda self:({"candidate_sha":"a"*40},"")))
    monkeypatch.setattr(Projection,"paper_selection",property(lambda self:{"state":"NO_VERIFICADO","report":{}}))
    monkeypatch.setattr(capacity,"capacity_by_family",lambda p:Page("fixture",[],0,"AVAILABLE",reason="fixture"))
    monkeypatch.setattr(capacity,"_three_cycles",lambda p:"")
    monkeypatch.setattr(capacity,"admission_card",lambda now:metric("Admisión PAPER de rueda","HOLD","fixture",kind="status"))
    with sqlite3.connect(path) as c:
        c.executescript("""
          CREATE TABLE paper_future_positions(lifecycle_id TEXT PRIMARY KEY,status TEXT,opened_at TEXT,closed_at TEXT);
          CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,family TEXT,state TEXT,updated_at TEXT);
          CREATE TABLE paper_family_lifecycle_events(event_id TEXT PRIMARY KEY,lifecycle_id TEXT,family TEXT,
            from_state TEXT,to_state TEXT,occurred_at TEXT);
          CREATE INDEX fixture_fund_event ON paper_family_lifecycle_events(family,lifecycle_id);
          CREATE UNIQUE INDEX fixture_decision_key ON paper_decisions(decision_key);
          CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY,decision_key TEXT UNIQUE,evaluated_at TEXT,
            final_result TEXT,reason TEXT,detail_json TEXT);
          CREATE INDEX idx_gate_hold_session ON trade_gate_evaluations(julianday(evaluated_at))
            WHERE final_result IN ('HOLD','BLOCKED');
        """)
        c.executemany("INSERT INTO paper_future_positions VALUES(?,?,?,?)",[("future-a","ACTIVE",OLD,None),
                                                                             ("future-b","CLOSED",OLD,OLD)])
        c.executemany("INSERT INTO paper_family_lifecycle VALUES(?,?,?,?)",[("fci-a","FCI","SUBSCRIBE_REQUESTED",OLD),
            ("fci-b","FCI","REDEEM_REQUESTED",OLD),("fci-c","FCI","REDEEMED",OLD)])
        c.executemany("INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,?,?,?)",[
            ("a1","fci-a","FCI",None,"SUBSCRIBE_REQUESTED",OLD),("b1","fci-b","FCI",None,"SUBSCRIBE",OLD),
            ("b2","fci-b","FCI","SUBSCRIBE","REDEEM_REQUESTED",OLD),("c1","fci-c","FCI",None,"SUBSCRIBE",OLD),
            ("c2","fci-c","FCI","SUBSCRIBE","REDEEMED",OLD)])
        def gate(i,at=AT,code=CODE,result="BLOCKED",action="BUY",source="PRODUCTION_PAPER",join=True):
            key="gate-private-"+str(i)
            if join:c.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
                (100+i,source,"S",key,at.isoformat(),"PRIVATE_SYMBOL",action,"0",code,"{}"))
            c.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?,?,?,?)",(i,key,at.isoformat(),result,code,"{}"))
        gate(1,START);gate(2,AT,code=CODE+"_BINDING");gate(3,AT-timedelta(seconds=1),code="SECTOR_CONCENTRATION_LIMIT_OTHER")
        gate(4,START-timedelta(microseconds=1));gate(5,AT+timedelta(microseconds=1));gate(6,action="SELL")
        gate(7,source="PAPER");gate(8,result="HOLD");gate(9,code="EMERGENCY_POSITION_CAP");gate(10,join=False)
    return path


def capture(db):return audit.capture_capacity_render(db,now=AT)


def test_real_named_panels_sql_counts_exact_art_microsecond_boundaries(db):
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["global_inventory"]=={"spot":1,"futures":1,"funds":2,"total":4}
    assert receipt["sector_blocks"]==3 and receipt["sector_group_count"]==2
    assert receipt["global_sql_render_matches"]==5 and receipt["sector_sql_render_group_matches"]==2
    assert receipt["global_source_state"]==receipt["global_render_state"]=="OBSERVED"
    assert receipt["sector_source_state"]==receipt["sector_render_state"]=="OBSERVED"
    assert receipt["snapshot_transaction"] and receipt["query_only"] and receipt["real_orders_sent"]==0
    assert receipt["document_sha256"]==hashlib.sha256(raw).hexdigest()
    assert receipt["detail_rows_applicable"] is False and receipt["sampled_detail_rows"] is None
    for key in ("cap_configuration_state","sector_configuration_state","admission_card_source_state",
                "selection_table_source_state","recent_admission_receipt_state","universal_sql_state",
                "browser_same_document_state","runtime_binding_state"):
        assert receipt[key]=="NO_VERIFICADO"
    assert receipt["admission_authority"] is False and receipt["source_scope_complete"] is False
    assert "PRIVATE" not in json.dumps(receipt) and "gate-private" not in json.dumps(receipt)


@pytest.mark.parametrize("defect",["global-count","sector-count","sector-clock","duplicate-panel","wrong-label","missing-scope"])
def test_render_mismatch_cannot_be_observed(db,monkeypatch,defect):
    original=routes.build_page
    def faulty(*a,**kw):
        html,headers=original(*a,**kw);soup=BeautifulSoup(html,"html.parser")
        global_panel=soup.select_one("#current-position-capacity")
        sector=soup.select_one("#sector-position-capacity p.source-line")
        if defect=="global-count":global_panel.select("dd")[1].string="999"
        elif defect=="sector-count":sector.string=sector.get_text().replace("FIXTURE PRIVATE: 2","FIXTURE PRIVATE: 3")
        elif defect=="sector-clock":sector.string=sector.get_text().replace("Fecha ART 2026-10-05","Fecha ART 2026-10-06")
        elif defect=="duplicate-panel":global_panel.insert_after(BeautifulSoup(str(global_panel),"html.parser"))
        elif defect=="wrong-label":global_panel.select("dt")[1].string="Otra medición"
        else:global_panel.select_one("p.source-line").string="Autorización de entradas concedida"
        return str(soup),headers
    monkeypatch.setattr(routes,"build_page",faulty)
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


def test_independent_sql_rejects_projection_and_html_agreeing_on_wrong_count(db,monkeypatch):
    real=capacity.current_position_capacity
    def faulty(p):
        report=real(p);return {**report,"spot":report["spot"]+1,"total":report["total"]+1}
    monkeypatch.setattr(capacity,"current_position_capacity",faulty)
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("sql",[
    "INSERT INTO paper_future_positions VALUES('bad','ACTIVE','2099-01-01T00:00:00Z',NULL)",
    "UPDATE paper_positions SET source='PAPER' WHERE status='OPEN'",
    "DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id='fci-a'",
    "UPDATE paper_family_lifecycle SET state='REDEEMED' WHERE lifecycle_id='fci-a'",
    "INSERT INTO paper_family_lifecycle_events VALUES('bad','fci-a','FUTUROS','SUBSCRIBE_REQUESTED','REDEEMED','2026-10-05T10:00:00Z')",
    "INSERT INTO paper_family_lifecycle_events VALUES('bad','unjoined','FCI',NULL,'SUBSCRIBE','2026-10-05T10:00:00Z')",
    "DROP INDEX fixture_decision_key; INSERT INTO paper_decisions SELECT 9999,source,strategy_version,decision_key,decided_at,symbol,action,score,reason,features_json FROM paper_decisions WHERE decision_key='gate-private-1'",
])
def test_contradictory_ledger_or_exact_join_is_not_verified(db,sql):
    with sqlite3.connect(db) as c:c.executescript(sql)
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


def test_missing_config_is_not_inferred_from_independent_sql(db,monkeypatch):
    monkeypatch.delenv("PAPER_RISK_PER_TRADE")
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None
    assert receipt["global_source_state"]=="OBSERVED" and receipt["global_inventory"]["total"]==4
    assert receipt["global_render_state"]=="NO_VERIFICADO" and receipt["cap_configuration_state"]=="NO_VERIFICADO"
    assert receipt["sector_render_state"]=="OBSERVED"


def test_missing_history_index_preserves_global_but_not_sector_parity(db):
    with sqlite3.connect(db) as c:c.execute("DROP INDEX idx_gate_hold_session")
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None
    assert receipt["global_render_state"]=="OBSERVED"
    assert receipt["sector_source_state"]==receipt["sector_render_state"]=="NO_VERIFICADO"
    assert receipt["sector_blocks"] is None


def test_measured_zero_not_missing(db):
    with sqlite3.connect(db) as c:c.executescript("DELETE FROM paper_positions;DELETE FROM paper_future_positions;"
        "DELETE FROM paper_family_lifecycle_events;DELETE FROM paper_family_lifecycle;DELETE FROM trade_gate_evaluations;")
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["global_inventory"]==dict.fromkeys(("spot","futures","funds","total"),0)
    assert receipt["sector_blocks"]==0 and receipt["sector_group_count"]==0


def test_paper_ledger_guard_blocks_real_order_and_snapshot_rollback(db,monkeypatch):
    with sqlite3.connect(db) as c:c.execute("UPDATE observer_state SET real_orders_sent=1")
    receipt,raw=capture(db);assert receipt["state"]=="BLOQUEADO" and raw is None
    with sqlite3.connect(db) as c:c.execute("UPDATE observer_state SET real_orders_sent=0")
    original=routes.build_page
    def faulty(*a,**kw):
        value=original(*a,**kw)
        try:kw["_store"].connection.rollback()
        except sqlite3.Error:pass
        return value
    monkeypatch.setattr(routes,"build_page",faulty)
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None and not receipt["snapshot_transaction"]


def test_missing_global_source_retains_sector_observation(db):
    with sqlite3.connect(db) as c:c.execute("DROP TABLE paper_future_positions")
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None
    assert receipt["global_source_state"]==receipt["global_render_state"]=="NO_VERIFICADO"
    assert receipt["global_inventory"] is None
    assert receipt["sector_source_state"]==receipt["sector_render_state"]=="OBSERVED"
    assert receipt["sector_blocks"]==3


def test_no_iol_panel_is_not_an_observed_render(db,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","PPI_WATCH")
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None
    assert receipt["global_source_state"]==receipt["sector_source_state"]=="OBSERVED"
    assert receipt["global_render_state"]==receipt["sector_render_state"]=="NO_VERIFICADO"
    assert receipt["document_sha256"] is None


def test_unknown_non_sql_limits_and_admission_never_become_authority(db,monkeypatch):
    real=capacity.current_position_capacity
    def non_sql(p):
        report=real(p)
        return {**report,"cap":9999,"remaining":9995}
    monkeypatch.setattr(capacity,"current_position_capacity",non_sql)
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["cap_configuration_state"]=="NO_VERIFICADO"
    assert receipt["admission_card_source_state"]=="NO_VERIFICADO" and not receipt["admission_authority"]
    assert "9999" not in json.dumps(receipt)


def test_admin_cancelled_spot_is_terminal_and_does_not_consume_occupancy(db):
    # Native cd_spot_ledger.cancel_open_paper_position writes terminal
    # CANCELLED_ADMIN plus closed_at, explicitly without market execution.
    # Synthetic row only: this test neither performs nor approves cancellation.
    with sqlite3.connect(db) as c:
        c.execute("""UPDATE paper_positions SET status='CANCELLED_ADMIN',closed_at=?,
            close_reason='ADMIN_CANCEL_NO_MARKET_EXECUTION',
            exit_price=NULL,exit_cost=NULL,gross_pnl=NULL,net_pnl=NULL
            WHERE paper_id='open-1'""", (AT.isoformat(),))
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["global_inventory"]=={"spot":0,"futures":1,"funds":2,"total":3}
    assert receipt["global_source_state"]==receipt["global_render_state"]=="OBSERVED"
    assert receipt["sector_render_state"]=="OBSERVED" and receipt["sector_blocks"]==3
    assert receipt["global_sql_render_matches"]==5
    assert receipt["real_orders_sent"]==0 and not receipt["admission_authority"]


@pytest.mark.parametrize("closed", [None, AT+timedelta(microseconds=1), AT-timedelta(microseconds=1)])
def test_admin_cancelled_spot_requires_terminal_clock_at_or_before_cut(db,closed):
    with sqlite3.connect(db) as c:
        c.execute("""UPDATE paper_positions SET status='CANCELLED_ADMIN',closed_at=?
            WHERE paper_id='open-1'""", (closed.isoformat() if closed is not None else None,))
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None
    assert receipt["global_source_state"]=="NO_VERIFICADO" and receipt["global_inventory"] is None


@pytest.mark.parametrize("table,ident,value,status", [
    ("paper_positions","paper_id","open-1","CANCELLED_OTHER"),
    ("paper_future_positions","lifecycle_id","future-a","CANCELLED_ADMIN"),
])
def test_unknown_terminal_status_or_spot_cancel_in_future_domain_blocks(db,table,ident,value,status):
    with sqlite3.connect(db) as c:
        c.execute(f"UPDATE {table} SET status=?,closed_at=? WHERE {ident}=?", (status,AT.isoformat(),value))
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None
    assert receipt["global_source_state"]=="NO_VERIFICADO"

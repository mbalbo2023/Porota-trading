"""Synthetic Scalping catalogue vs independently persisted cycle evidence."""
from datetime import timedelta
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection
from scripts import rc6_trader_same_cut_scalping_render as audit
from tests import test_rc6_trader_same_cut_family_render as family
from tests import test_ws_dash_trader_terminal_08 as fixture


@pytest.fixture
def db(tmp_path,monkeypatch):
    path=family.db.__wrapped__(tmp_path,monkeypatch)
    monkeypatch.setenv("PAPER_INTRADAY_SCAN_SECONDS","180")
    with sqlite3.connect(path) as c:
        family.add(c,("PRIVATE0","CEDEAR","BYMA","USD_MEP","INMEDIATA"))
        family.add(c,("PRIVATE0","ETF","BYMA","ARS","A-24HS"))
        c.executescript("""
          CREATE TABLE intraday_scalping_worker_state(id INTEGER PRIMARY KEY,heartbeat_at TEXT,state TEXT,
            selected INTEGER,successful INTEGER,failed INTEGER,confirmed_identities INTEGER,candidates INTEGER,
            real_orders_sent INTEGER,detail TEXT);
          CREATE TABLE intraday_scalping_iol_cycles(attempted_at TEXT PRIMARY KEY,completed_at TEXT,
            evaluated_count INTEGER,detail TEXT);
        """)
        keys=[["PRIVATE0","ACCIONES","BYMA","ARS","INMEDIATA"],
              ["PRIVATE0","ACCIONES","BYMA","ARS","A-24HS"]]+[
              [f"PRIVATE{i:02d}","ACCIONES","BYMA","ARS","INMEDIATA"] for i in range(1,11)]
        at=fixture.NOW.isoformat(timespec="microseconds")
        attempt=(fixture.NOW-timedelta(seconds=5)).isoformat(timespec="microseconds")
        evaluated=(fixture.NOW-timedelta(seconds=1)).isoformat(timespec="microseconds")
        detail={"source":"IOL_WS_TRADE_TS","reason":"IOL_SCALPING_EVALUATING","priority_source":"IOL_WEBSOCKET",
                "attempted_at":attempt,"evaluated_at":evaluated,"incomplete":False,"cycle_trigger":"FULL_SELECTION",
                "prioritized_count":12,"dispatched_count":12,"deferred_count":0,"with_window_count":10,
                "native_window_count":10,"fresh_count":10,"observed":keys[:10],"evaluated_count":2,
                "evaluated":keys[:2],"variant_results":[{"identity":k,"result":"EVALUATED" if i<2 else
                    "IOL_INTERVAL_VOLUME_UNVERIFIED","local_trade_at":evaluated,"raw_intervals":i+1}
                    for i,k in enumerate(keys)],"batch_limit":12}
        raw=json.dumps(detail,sort_keys=True,separators=(",",":"))
        c.execute("INSERT INTO intraday_scalping_worker_state VALUES(1,?,'RUNNING',10,10,0,2,1,0,?)",(at,raw))
        c.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,2,?)",(attempt,at,raw))
    return path


def capture(db,**kwargs):
    return audit.capture_scalping_render(db,now=fixture.NOW,**kwargs)


def test_reference_catalogue_and_worker_have_distinct_denominators(db):
    before=hashlib.sha256(db.read_bytes()).hexdigest()
    result,raw=capture(db)
    assert result["state"]=="OBSERVED" and raw is not None
    assert result["total_rows"]==17 and result["sampled_rows"]==10
    assert result["row_identity_matches"]==result["dialog_identity_matches"]==10
    assert result["worker_diagnostic_state"]=="OBSERVED"
    assert result["worker_variant_total"]==12 and result["worker_variant_sampled"]==10
    assert result["worker_evaluated_count"]==2 and result["worker_cycle_count"]==1
    assert result["catalogue_scope"]=="REFERENCE_CATALOGUE_NOT_SCALPING_EVALUATED"
    assert result["current_admission_state"]==result["universal_sql_state"]=="NO_VERIFICADO"
    assert result["source_scope_complete"] is False and result["table_source_fields_complete"] is False
    assert result["real_orders_sent"]==0 and result["snapshot_transaction"]
    assert hashlib.sha256(raw).hexdigest()==result["document_sha256"]
    assert hashlib.sha256(db.read_bytes()).hexdigest()==before
    assert "PRIVATE0" not in json.dumps(result)
    soup=BeautifulSoup(raw,"html.parser")
    assert len(soup.select("#main-table tr[data-row]"))==10
    assert len(soup.select("section[aria-label='Corte del worker SCALPING'] details li"))==12


def test_next_page_and_worker_count_not_inferred_from_catalogue(db):
    result,raw=capture(db,offset=10)
    assert result["state"]=="OBSERVED" and result["sampled_rows"]==7 and result["total_rows"]==17
    assert result["worker_variant_total"]==12 and result["worker_evaluated_count"]==2


@pytest.mark.parametrize("change",["row_identity","dialog","pager","worker_card","worker_detail","worker_omission","extra_catalogue_detail","missing_catalogue_detail"])
def test_dom_drift_blocks_even_same_cut(db,monkeypatch,change):
    original=routes.build_page
    def altered(*a,**kw):
        doc,headers=original(*a,**kw)
        s=BeautifulSoup(doc,"html.parser")
        table=s.select_one("#main-table")
        panel=s.select_one("section[aria-label='Corte del worker SCALPING']")
        if change=="row_identity":
            table.select_one("td[data-label='Moneda']").string="FAKE"
        elif change=="dialog":
            target=next(f for f in table.select("dialog dl.facts div") if f.dt and f.dt.text=="Mercado")
            target.dd.string="FAKE"
        elif change=="pager":
            s.select_one("#main-table-panel nav.pager span").string="1–10 de 10"
        elif change=="worker_card":
            next(p for p in panel.select(".metric-card") if p.h2.text=="Variantes evaluadas").select_one(".metric-value").string="12"
        elif change=="worker_detail":
            panel.select_one("details li").string="FAKE"
        elif change=="extra_catalogue_detail":
            table.select_one("dialog dl.facts").append(BeautifulSoup("<div><dt>EXTRA</dt><dd>FAKE</dd></div>","html.parser"))
        elif change=="missing_catalogue_detail":
            table.select_one("dialog dl.facts > div").decompose()
        else:
            panel.select_one("details li").decompose()
        return str(s),headers
    monkeypatch.setattr(routes,"build_page",altered)
    captured=[]
    result,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert result["state"]=="BLOQUEADO" and raw is None and captured==[]


@pytest.mark.parametrize("change",["missing_worker","stale","cycle_mismatch","duplicate_identity","incomplete","real_orders"])
def test_worker_absence_or_contradiction_does_not_get_go(db,change):
    with sqlite3.connect(db) as c:
        if change=="missing_worker":
            c.execute("DROP TABLE intraday_scalping_worker_state")
        elif change=="stale":
            c.execute("UPDATE intraday_scalping_worker_state SET heartbeat_at='2020-01-01T00:00:00Z'")
        elif change=="cycle_mismatch":
            c.execute("UPDATE intraday_scalping_iol_cycles SET evaluated_count=99")
        elif change=="real_orders":
            c.execute("UPDATE intraday_scalping_worker_state SET real_orders_sent=1")
        else:
            raw=json.loads(c.execute("SELECT detail FROM intraday_scalping_worker_state").fetchone()[0])
            if change=="duplicate_identity":
                raw["variant_results"][1]["identity"]=raw["variant_results"][0]["identity"]
            else:
                raw["incomplete"]=True
            encoded=json.dumps(raw,sort_keys=True,separators=(",",":"))
            c.execute("UPDATE intraday_scalping_worker_state SET detail=?",(encoded,))
            c.execute("UPDATE intraday_scalping_iol_cycles SET detail=?",(encoded,))
    result,raw=capture(db)
    assert result["worker_diagnostic_state"]!="OBSERVED"
    assert result["state"] in ("OBSERVED","BLOQUEADO","NO_VERIFICADO")
    assert result["source_scope_complete"] is False and result["universal_sql_state"]=="NO_VERIFICADO"


def test_catalogue_projection_same_wrong_identity_cannot_pass(db,monkeypatch):
    real=Projection.catalog
    def altered(self,*a,**kw):
        page=real(self,*a,**kw)
        if page.rows:
            page.rows[0]["currency"]="FAKE"
        return page
    monkeypatch.setattr(Projection,"catalog",altered)
    captured=[]
    result,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert result["state"]=="BLOQUEADO" and raw is None and captured==[]


def test_guard_caught_rollback_invalidates(db,monkeypatch):
    real=routes.build_page
    def altered(*a,**kw):
        value=real(*a,**kw)
        try:
            kw["_store"].connection.rollback()
        except sqlite3.Error:
            pass
        return value
    monkeypatch.setattr(routes,"build_page",altered)
    captured=[]
    result,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert result["state"]=="NO_VERIFICADO" and raw is None and not result["snapshot_transaction"]
    assert captured==[]


def test_duplicate_unsampled_catalogue_identity_blocks_full_denominator(db):
    with sqlite3.connect(db) as c:
        c.executescript("""
          ALTER TABLE financial_instrument_catalog RENAME TO native_catalogue;
          CREATE TABLE financial_instrument_catalog AS SELECT * FROM native_catalogue;
          INSERT INTO financial_instrument_catalog SELECT * FROM native_catalogue WHERE ticker='PRIVATE11';
        """)
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


@pytest.mark.parametrize("defect",["truncated","duplicate_json_key","unknown_cycle","count_mismatch"])
def test_worker_truncation_or_malformed_receipt_never_claims_complete(db,defect):
    with sqlite3.connect(db) as c:
        raw=c.execute("SELECT detail FROM intraday_scalping_worker_state").fetchone()[0]
        detail=json.loads(raw)
        if defect=="truncated":
            detail["variant_results"].extend(
                {"identity":[f"PRIVATE{i}","ACCIONES","BYMA","ARS","INMEDIATA"],
                 "result":"IOL_INTERVAL_VOLUME_UNVERIFIED"} for i in range(100,139))
        elif defect=="unknown_cycle":
            c.execute("DELETE FROM intraday_scalping_iol_cycles")
        elif defect=="count_mismatch":
            c.execute("UPDATE intraday_scalping_worker_state SET confirmed_identities=99")
        encoded=json.dumps(detail,sort_keys=True,separators=(",",":"))
        if defect=="duplicate_json_key":
            encoded=encoded.replace('{"attempted_at":','{"incomplete":true,"attempted_at":',1)
        c.execute("UPDATE intraday_scalping_worker_state SET detail=?",(encoded,))
        c.execute("UPDATE intraday_scalping_iol_cycles SET detail=?",(encoded,))
    result,raw=capture(db)
    assert result["worker_diagnostic_state"]=="NO_VERIFICADO"
    assert result["worker_variant_total"] is None and result["worker_source_scope_complete"] is False
    if defect=="count_mismatch":
        assert result["state"]=="BLOQUEADO" and raw is None
    else:
        assert result["state"]=="OBSERVED" and raw is not None


def test_wal_writer_cannot_mix_worker_and_catalogue_cuts(db,monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
    real=routes.build_page
    def write_after_oracle(*a,**kw):
        with sqlite3.connect(db) as writer:
            writer.execute("UPDATE intraday_scalping_iol_cycles SET evaluated_count=99")
            writer.execute("DELETE FROM financial_instrument_catalog WHERE ticker='PRIVATE11'")
        return real(*a,**kw)
    monkeypatch.setattr(routes,"build_page",write_after_oracle)
    result,doc=capture(db)
    assert result["state"]=="OBSERVED" and result["worker_diagnostic_state"]=="OBSERVED"
    assert result["total_rows"]==17 and doc is not None
    monkeypatch.setattr(routes,"build_page",real)
    result,doc=capture(db)
    assert result["state"]=="BLOQUEADO" and doc is None


def test_private_scalping_catalogue_exact_source_fields_not_worker_or_receipt_claim(db):
    captured=[]
    proof,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="OBSERVED" and raw is not None and len(captured)==1
    private=captured[0]
    rows=private["main-table"]
    assert set(private)=={"main-table"} and json.loads(json.dumps(private))==private
    assert len(rows)==10 and proof["total_rows"]==17 and proof["worker_variant_total"]==12
    assert sum(len(row["row_fields"]) for row in rows)==proof["row_source_field_matches"]
    assert sum(len(row["detail_fields"]) for row in rows)==proof["dialog_source_field_matches"]
    first=("PRIVATE0","ACCIONES","BYMA","ARS","A-24HS")
    assert rows[0]["row_id"]=="main-table-"+hashlib.sha256((json.dumps(first,separators=(",",":"))+":0").encode()).hexdigest()[:12]
    assert dict(rows[0]["row_fields"])["Ticker"]==["PRIVATE0",[]]
    forbidden={"Estrategia y alcance de selección","Evidencia de mercado de la variante","Recibo PAPER de la variante"}
    assert all(not(forbidden & set(dict(row["detail_fields"]))) for row in rows)
    assert all(len(row["detail_fields"])<=count for row,count in zip(rows,proof["detail_field_counts"]))
    assert "PRIVATE0" not in json.dumps(proof) and proof["source_scope_complete"] is False

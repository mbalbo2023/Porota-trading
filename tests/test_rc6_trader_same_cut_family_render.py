"""Synthetic exact-key family catalogue source-to-render audit."""
from datetime import timedelta
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup
from bs_instrument_contracts import FAMILIES
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection
from scripts import rc6_trader_same_cut_family_render as audit
from tests import test_ws_dash_trader_terminal_08 as fixture

KEY=("PRIVATE0","ACCIONES","BYMA","ARS","INMEDIATA")


@pytest.fixture
def db(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT",str(tmp_path/"no-live-source"))
    path=fixture.database.__wrapped__(tmp_path)
    with sqlite3.connect(path) as c:
        c.executescript("""
          DELETE FROM financial_instrument_catalog;
          DELETE FROM candidate_identity_v2;
          ALTER TABLE financial_instrument_catalog ADD COLUMN settlement_source TEXT;
          ALTER TABLE market_snapshots ADD COLUMN metadata_source TEXT;
          ALTER TABLE market_snapshots ADD COLUMN last_kind TEXT;
          ALTER TABLE market_snapshots ADD COLUMN iol_trade_evidence TEXT;
          CREATE INDEX idx_snapshot_identity ON market_snapshots(symbol,asset_class,settlement,currency,market,id);
          CREATE TABLE iol_catalog_receipts(ticker,instrument_type,market,currency,settlement,
            asset_received_at,settlement_received_at,asset_sha256,settlement_sha256,rejected_at);
        """)
        for family in sorted(FAMILIES):
            add(c,("PRIVATE0",family,"BYMA","ARS","INMEDIATA"))
        add(c,("PRIVATE0","ACCIONES","BYMA","ARS","A-24HS"),eligible=0)
        for i in range(1,12):
            add(c,(f"PRIVATE{i:02d}","ACCIONES","BYMA","ARS","INMEDIATA"))
        # Only one exact persisted witness; same ticker in another settlement
        # deliberately remains uncorroborated.
        c.execute("INSERT INTO iol_catalog_receipts VALUES(?,?,?,?,?,?,?,?,?,NULL)",(*KEY,fixture.STAMP,
                   fixture.STAMP,"a"*64,"b"*64))
        witness={"identity":list(KEY),"trade_at":fixture.STAMP,"received_at":fixture.STAMP,"gateway_generation":"a"*64}
        c.execute("""INSERT INTO market_snapshots(id,symbol,asset_class,market,currency,settlement,source,
          metadata_source,observed_at,trade_at,book_at,last_kind,iol_trade_evidence)
          VALUES(9999,?,?,?,?,?,'PRODUCTION_PAPER','IOL_REST',?,?,?,'TRADE',?)""",
          (*KEY,fixture.STAMP,fixture.STAMP,fixture.STAMP,json.dumps(witness)))
    return path


def add(c,key,eligible=1,stamp=None):
    stamp=stamp or fixture.STAMP
    c.execute("""INSERT INTO financial_instrument_catalog(ticker,instrument_type,market,currency,
       settlement,description,last_seen_at,status,capability,metadata_json,settlement_source)
       VALUES(?,?,?,?,?,'Private fixture',?,'AVAILABLE','READY_PAPER_TEST',?,'PPI_FIELD')""",
       (*key,stamp,json.dumps({"_discovery_source":"PPI","description":"private fixture"})))
    c.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
              (*key,eligible,"AVAILABLE" if eligible else "PAUSED_EXPLICIT","fixture historical",stamp))


def capture(db,family="ACCIONES",**kw):
    return audit.capture_family_render(db,family=family,now=fixture.NOW,**kw)


@pytest.mark.parametrize("family",sorted(FAMILIES))
def test_exact_five_key_and_real_dom_for_every_canonical_family(db,family):
    captured=[]
    proof,raw=capture(db,family,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    count=13 if family=="ACCIONES" else 1
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["total_rows"]==count and proof["sampled_rows"]==min(10,count)
    assert proof["row_identity_matches"]==proof["dialog_identity_matches"]==min(10,count)
    assert len(captured)==1 and len(captured[0]["main-table"])==min(10,count)
    assert sum(len(r["detail_fields"]) for r in captured[0]["main-table"])==proof["dialog_source_field_matches"]
    assert proof["snapshot_transaction"] and proof["real_orders_sent"]==0 and proof["query_only"]
    assert proof["document_sha256"]==hashlib.sha256(raw).hexdigest()
    assert proof["source_scope_complete"] is False and proof["admission_authority"] is False
    assert proof["current_admission_state"]==proof["sector_cap_state"]==proof["universal_sql_state"]=="NO_VERIFICADO"
    assert "PRIVATE0" not in json.dumps(proof) and "private fixture" not in json.dumps(proof)


def test_same_ticker_other_settlement_cannot_share_scanner_receipt_or_candidate(db):
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED"
    assert proof["candidate_evaluation_counts"]["eligible"]==9
    assert proof["candidate_evaluation_counts"]["blocked"]==1
    assert proof["source_iol_identity_counts"]["FRESH"]==1
    assert proof["source_iol_market_clock_counts"]["FRESH"]==1
    assert proof["source_iol_identity_counts"]["NO_VERIFICADO"]==9
    assert proof["strict_generation_state"]=="NO_VERIFICADO"


def test_second_page_exact_total_and_denominator(db):
    proof,raw=capture(db,offset=10)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["total_rows"]==13 and proof["sampled_rows"]==3 and proof["page_offset"]==10
    assert proof["row_identity_matches"]==3


@pytest.mark.parametrize("family,offset",[("INDICES",0),("acciones",0),("ACCIONES",-1),("ACCIONES",True)])
def test_reject_noncanonical_variant(db,family,offset):
    proof,raw=capture(db,family,offset=offset)
    assert proof["state"]=="NO_VERIFICADO" and raw is None


@pytest.mark.parametrize("field,value",[("currency","WRONG"),("settlement","WRONG"),
    ("candidate_evaluation","fake approved"),("readiness_as_of","2028-01-01T00:00:00Z"),
    ("origin_age","fake age"),("status","WRONG"),("identity_source","WRONG"),
    ("iol_catalog_freshness","STALE")])
def test_projection_and_render_agree_but_independent_source_must_block(db,monkeypatch,field,value):
    real=Projection.catalog
    def faulty(self,*a,**kw):
        page=real(self,*a,**kw)
        row=next(r for r in page.rows if r["ticker"]=="PRIVATE0" and r["settlement"]=="INMEDIATA")
        if field=="candidate_evaluation":
            row["readiness"]="CATALOG_BLOCKED"
        else:
            row[field]=value
        return page
    monkeypatch.setattr(Projection,"catalog",faulty)
    captured=[]
    proof,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="BLOQUEADO" and raw is None and captured==[]


@pytest.mark.parametrize("defect",["row","detail","missing","extra","pager","wrong_id"])
def test_actual_dom_drift_never_observed(db,monkeypatch,defect):
    real=routes.build_page
    def faulty(*a,**kw):
        html,headers=real(*a,**kw)
        soup=BeautifulSoup(html,"html.parser")
        row=soup.select_one("#main-table tr[data-row=true]")
        if defect=="row": row.select_one("td[data-label='Ticker']").string="WRONG"
        elif defect=="detail": row.select_one("dialog dl.facts dd").string="WRONG"
        elif defect=="missing": row.select_one("dialog dl.facts > div").decompose()
        elif defect=="extra": row.select_one("dialog dl.facts").append(BeautifulSoup("<div><dt>x</dt><dd>y</dd></div>","html.parser"))
        elif defect=="pager": soup.select_one("#main-table-panel nav.pager span").string="WRONG"
        else: row["id"]="wrong"
        return str(soup),headers
    monkeypatch.setattr(routes,"build_page",faulty)
    captured=[]
    proof,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="BLOQUEADO" and raw is None and captured==[]


def test_missing_candidate_is_not_admission_or_measured_ready(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM candidate_identity_v2 WHERE ticker='PRIVATE01' AND instrument_type='ACCIONES'")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["candidate_evaluation_counts"]["pending"]==1
    assert proof["current_admission_state"]=="NO_VERIFICADO"


def test_snapshot_rollback_attempt_no_same_cut_proof(db,monkeypatch):
    real=routes.build_page
    def attempted(*a,**kw):
        output=real(*a,**kw)
        try: kw["_store"].connection.rollback()
        except sqlite3.Error: pass
        return output
    monkeypatch.setattr(routes,"build_page",attempted)
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None
    assert not proof["snapshot_transaction"]


@pytest.mark.parametrize("table,ticker",[
    ("financial_instrument_catalog","PRIVATE0"),
    ("financial_instrument_catalog","PRIVATE11"),
    ("candidate_identity_v2","PRIVATE0"),
])
def test_duplicate_exact_identity_is_not_a_verified_denominator(db,table,ticker):
    # Simulate a malformed schema that lost its unique-key constraint.
    with sqlite3.connect(db) as c:
        c.execute(f"CREATE TABLE replacement AS SELECT * FROM {table}")
        c.execute(f"DROP TABLE {table}")
        c.execute(f"ALTER TABLE replacement RENAME TO {table}")
        c.execute(f"INSERT INTO {table} SELECT * FROM {table} WHERE ticker=? AND instrument_type='ACCIONES' AND settlement='INMEDIATA'",(ticker,))
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None and proof["total_rows"] is None


@pytest.mark.parametrize("variant",[("OTHER_MARKET","ARS"),("BYMA","USD")])
def test_ticker_collision_in_market_or_currency_disables_ambiguous_iol_witness(db,variant):
    with sqlite3.connect(db) as c:
        add(c,("PRIVATE0","ACCIONES",*variant,"INMEDIATA"))
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["total_rows"]==14
    assert proof["row_identity_matches"]==10 and proof["source_iol_identity_counts"]["FRESH"]==0
    assert proof["source_iol_market_clock_counts"]["FRESH"]==1  # only exact persisted key
    assert proof["current_admission_state"]=="NO_VERIFICADO"


def test_empty_family_has_zero_not_universal_proof(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM financial_instrument_catalog WHERE instrument_type='FCI'")
    captured=[]
    proof,raw=capture(db,"FCI",expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="OBSERVED" and proof["total_rows"]==proof["sampled_rows"]==0
    assert captured==[{"main-table":[]}]
    assert proof["row_identity_matches"]==proof["dialog_identity_matches"]==0
    assert proof["source_scope_complete"] is False and proof["current_admission_state"]=="NO_VERIFICADO"


def test_missing_optional_native_witness_is_unknown_not_negative_or_ready(db):
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE iol_catalog_receipts")
        c.execute("DROP INDEX idx_snapshot_identity")
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and proof["source_iol_identity_counts"]["NO_VERIFICADO"]==10
    assert proof["source_iol_market_clock_counts"]["NO_VERIFICADO"]==10
    assert proof["strict_generation_state"]==proof["current_admission_state"]=="NO_VERIFICADO"


def test_projection_reordering_both_source_render_fails(db,monkeypatch):
    real=Projection.catalog
    def faulty(self,*a,**kw):
        page=real(self,*a,**kw)
        page.rows.reverse()
        return page
    monkeypatch.setattr(Projection,"catalog",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_projection_cannot_grant_entry_authority(db,monkeypatch):
    real=Projection.catalog
    def faulty(self,*a,**kw):
        page=real(self,*a,**kw)
        page.rows[0]["entry_authority"]="READY"
        return page
    monkeypatch.setattr(Projection,"catalog",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_private_family_source_first_ten_exact_identity_and_checked_subset(db):
    captured=[]
    proof,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="OBSERVED" and raw is not None and len(captured)==1
    private=captured[0]
    assert set(private)=={"main-table"} and json.loads(json.dumps(private))==private
    rows=private["main-table"]
    assert len(rows)==proof["sampled_rows"]==10 and proof["total_rows"]==13
    assert sum(len(row["row_fields"]) for row in rows)==proof["row_source_field_matches"]
    assert sum(len(row["detail_fields"]) for row in rows)==proof["dialog_source_field_matches"]
    assert all(len(row["detail_fields"])<=den for row,den in zip(rows,proof["detail_field_counts"]))
    first_key=("PRIVATE0","ACCIONES","BYMA","ARS","A-24HS")
    expected_id="main-table-"+hashlib.sha256((json.dumps(first_key,separators=(",",":"))+":0").encode()).hexdigest()[:12]
    assert rows[0]["row_id"]==expected_id
    source=dict(rows[0]["row_fields"])
    assert source["Ticker"]==["PRIVATE0",[]]
    assert source["Plazo de liquidación"]==["A-24HS",[]]
    assert source["Moneda"]==["ARS",[]]
    assert proof["source_scope_complete"] is False
    assert all(value not in json.dumps(proof) for value in ("PRIVATE0",expected_id,"private fixture"))


@pytest.mark.parametrize("scope",[{},{"expected_release_sha":"a"*40}, {"expected_release_sha":"a"*40,"expected_release_tree":"b"*40,"offset":10}])
def test_private_family_scope_requires_exact_release_and_first_page(db,scope):
    captured=[]
    proof,raw=capture(db,private_fields_sink=captured.append,**scope)
    assert proof["state"]=="NO_VERIFICADO" and raw is None and captured==[]

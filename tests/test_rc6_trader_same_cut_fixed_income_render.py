"""Synthetic same-cut /trading/renta-fija catalogue; no price/position authority."""
from datetime import timedelta
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection
from scripts import rc6_trader_same_cut_fixed_income_render as audit
from tests import test_rc6_trader_same_cut_family_render as family_fixture
from tests import test_ws_dash_trader_terminal_08 as fixture


@pytest.fixture
def db(tmp_path,monkeypatch):
    path=family_fixture.db.__wrapped__(tmp_path,monkeypatch)
    monkeypatch.setattr(Projection,"paper_selection",property(lambda self:{"state":"NO_VERIFICADO","report":{}}))
    with sqlite3.connect(path) as c:
        c.executescript("DELETE FROM financial_instrument_catalog; DELETE FROM candidate_identity_v2;")
        exact=[("PRIVATE0","BONOS","BYMA","ARS","A-24HS"),
               ("PRIVATE0","BONOS","BYMA","USD","INMEDIATA"),
               ("PRIVATE0","LETRAS","BYMA","ARS","INMEDIATA"),
               ("PRIVATE0","OBLIGACIONES","BYMA","ARS","INMEDIATA"),
               ("PRIVATE0","ON","BYMA","ARS","INMEDIATA"),
               ("PRIVATE0","OBLIGACIONES_NEGOCIABLES","BYMA","ARS","INMEDIATA")]
        exact += [(f"PRIVATE{i:02d}","BONOS","BYMA","ARS","INMEDIATA") for i in range(1,8)]
        for key in exact:
            family_fixture.add(c,key)
        # Only persisted display convention labels. These are synthetic,
        # not source-authorized nominal amounts, price or execution terms.
        for key in exact[:3]:
            c.execute("""UPDATE financial_instrument_catalog SET metadata_json=?
                WHERE ticker=? AND instrument_type=? AND market=? AND currency=? AND settlement=?""",
                (json.dumps({"_discovery_source":"PPI","nominal_unit":"VN_FIXTURE",
                            "price_convention":"BASIS_FIXTURE"}),*key))
        family_fixture.add(c,("AAA_EQUITY","ACCIONES","BYMA","ARS","INMEDIATA"))
    return path


def capture(db,**kwargs):
    return audit.capture_fixed_income_render(db,now=fixture.NOW,**kwargs)


def test_real_first_ten_combined_fixed_income_catalogue_and_persisted_details(db):
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["total_rows"]==13 and receipt["sampled_rows"]==receipt["visible_rows"]==10
    assert receipt["row_identity_matches"]==receipt["dialog_identity_matches"]==10
    assert receipt["row_identity_field_matches"]==receipt["dialog_identity_field_matches"]==50
    assert receipt["settlement_source_matches"]==10
    assert receipt["nominal_convention_matches"]==receipt["price_convention_matches"]==3
    assert receipt["nominal_convention_unmeasured"]==receipt["price_convention_unmeasured"]==7
    assert receipt["query_only"] and receipt["snapshot_transaction"] and receipt["real_orders_sent"]==0
    assert receipt["document_sha256"]==hashlib.sha256(raw).hexdigest()
    for state in ("quantity_state","economic_terms_state","economic_authority_state","exit_authority_state",
                  "admission_state","browser_same_document_state","runtime_binding_state","universal_sql_state"):
        assert receipt[state]=="NO_VERIFICADO"
    assert not receipt["admission_authority"] and not receipt["source_scope_complete"]
    assert "PRIVATE0" not in json.dumps(receipt) and "BASIS_FIXTURE" not in json.dumps(receipt)
    assert b"AAA_EQUITY" not in raw


@pytest.mark.parametrize("defect",["row","dialog","button","pager","symbol_link","nominal","price","missing_nominal","unknown_plus_value"])
def test_actual_html_mutations_cannot_hide_source_discrepancy(db,monkeypatch,defect):
    real=routes.build_page
    def faulty(*a,**kw):
        html,headers=real(*a,**kw)
        soup=BeautifulSoup(html,"html.parser")
        items=soup.select("#main-table tr[data-row=true]")
        row=items[0]
        def fact(r,label):
            return next(x for x in r.select("dialog dl.facts > div") if x.dt.get_text(strip=True)==label)
        if defect=="row":row.select_one("td[data-label='Moneda']").string="USD_CCL"
        elif defect=="dialog":fact(row,"Settlement").dd.string="WRONG"
        elif defect=="button":row.select_one("button[data-detail-dialog]")["data-detail-dialog"]="wrong"
        elif defect=="pager":soup.select_one("#main-table-panel nav.pager span").string="1–10 de 10"
        elif defect=="symbol_link":row.select_one("dialog a.text-link")["href"]="/instrumentos/ficha?identity=other"
        elif defect=="nominal":fact(row,"Convención nominal").dd.string="INVENTED"
        elif defect=="price":fact(row,"Convención de precio").dd.string="INVENTED"
        elif defect=="missing_nominal":fact(items[-1],"Convención nominal").dd.string="INVENTED"
        else:fact(items[-1],"Convención nominal").dd.append(" INVENTED")
        return str(soup),headers
    monkeypatch.setattr(routes,"build_page",faulty)
    captured=[]
    receipt,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                        private_fields_sink=captured.append)
    assert receipt["state"]=="BLOQUEADO" and raw is None and captured==[]


def test_projection_and_real_render_agree_on_wrong_nominal_label_but_sql_blocks(db,monkeypatch):
    original=Projection.catalog
    def faulty(self,*a,**kw):
        page=original(self,*a,**kw)
        if page.rows:
            page.rows[0]["metadata"]["nominal_unit"]="INVENTED"
        return page
    monkeypatch.setattr(Projection,"catalog",faulty)
    captured=[]
    receipt,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                        private_fields_sink=captured.append)
    assert receipt["state"]=="BLOQUEADO" and raw is None and captured==[]


def test_measured_empty_and_missing_schema_are_distinct(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM financial_instrument_catalog")
    captured=[]
    kwargs=dict(expected_release_sha='a'*40,expected_release_tree='b'*40,private_fields_sink=captured.append)
    receipt,raw=capture(db,**kwargs)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["sampled_rows"]==receipt["total_rows"]==0 and receipt["detail_field_counts"]==[]
    assert captured==[{"main-table":[]}]
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE financial_instrument_catalog")
    receipt,raw=capture(db,**kwargs)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None and receipt["total_rows"] is None
    assert captured==[{"main-table":[]}]


def test_duplicate_exact_identity_outside_first_ten_blocks_global_denominator(db):
    with sqlite3.connect(db) as c:
        # Reconstruct only this synthetic fixture without its expected PK
        # to model malformed/imported schema; production SQL is never changed.
        c.executescript("""
            CREATE TABLE bad_catalog AS SELECT * FROM financial_instrument_catalog;
            DROP TABLE financial_instrument_catalog;
            ALTER TABLE bad_catalog RENAME TO financial_instrument_catalog;
            INSERT INTO financial_instrument_catalog
            SELECT * FROM financial_instrument_catalog WHERE ticker='PRIVATE07';
        """)
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


def test_concurrent_wal_row_change_stays_with_original_guarded_cut(db,monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
    original=routes.build_page
    def concurrent(*a,**kw):
        with sqlite3.connect(db) as writer:
            writer.execute("UPDATE financial_instrument_catalog SET metadata_json='{}' WHERE ticker='PRIVATE0'")
        return original(*a,**kw)
    monkeypatch.setattr(routes,"build_page",concurrent)
    captured=[]
    receipt,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                        private_fields_sink=captured.append)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["nominal_convention_matches"]==3
    assert dict(captured[0]["main-table"][0]["detail_fields"])["Convención nominal"]==["VN_FIXTURE",[]]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM financial_instrument_catalog WHERE metadata_json LIKE '%VN_FIXTURE%'").fetchone()[0]==0


def test_no_authority_for_ambiguous_metadata_or_real_orders(db):
    with sqlite3.connect(db) as c:
        c.execute("""UPDATE financial_instrument_catalog SET metadata_json='{"nominal_unit":"A","nominal_unit":"B"}'
            WHERE ticker='PRIVATE0'""")
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1")
    receipt,raw=capture(db)
    assert receipt["state"]=="BLOQUEADO" and raw is None


def test_settlement_provenance_missing_or_requested_does_not_imply_authority(db):
    with sqlite3.connect(db) as c:
        c.execute("""UPDATE financial_instrument_catalog SET settlement_source=NULL
            WHERE ticker='PRIVATE0' AND instrument_type='BONOS' AND currency='ARS'""")
        c.execute("""UPDATE financial_instrument_catalog SET settlement_source='REQUEST_CANDIDATE'
            WHERE ticker='PRIVATE0' AND instrument_type='BONOS' AND currency='USD'""")
    receipt,raw=capture(db)
    assert receipt["state"]=="OBSERVED" and raw is not None
    assert receipt["settlement_source_matches"]==9 and receipt["settlement_source_unmeasured"]==1
    assert b"Plazo solicitado" in raw and not receipt["admission_authority"]
    assert receipt["economic_authority_state"]=="NO_VERIFICADO"


def test_guard_snapshot_rollback_attempt_cannot_produce_same_cut_proof(db,monkeypatch):
    original=routes.build_page
    def fault(*a,**kw):
        rendered=original(*a,**kw)
        try:
            kw["_store"].connection.rollback()
        except sqlite3.Error:
            pass
        return rendered
    monkeypatch.setattr(routes,"build_page",fault)
    receipt,raw=capture(db)
    assert receipt["state"]=="NO_VERIFICADO" and raw is None and not receipt["snapshot_transaction"]


def test_private_fixed_income_actual_full_denominator_partial_source_labels(db):
    captured=[]
    proof,raw=audit.capture_fixed_income_render(db,now=fixture.NOW,
        expected_release_sha='a'*40,expected_release_tree='b'*40,private_fields_sink=captured.append)
    assert proof["state"]=="OBSERVED" and len(captured)==1 and raw is not None
    private=captured[0]
    rows=private["main-table"]
    assert set(private)=={"main-table"} and json.loads(json.dumps(private))==private
    assert len(rows)==10 and proof["total_rows"]==13
    assert sum(len(row["row_fields"]) for row in rows)==proof["row_identity_field_matches"]
    assert sum(len(row["detail_fields"]) for row in rows)==proof["dialog_identity_field_matches"]+sum(
        proof[k] for k in ("settlement_source_matches","nominal_convention_matches","price_convention_matches"))
    fixture_document=BeautifulSoup(raw,"html.parser")
    full_counts=[len(tr.select("dialog dl.facts > div")) for tr in fixture_document.select("#main-table tr[data-row=true]")]
    assert proof["detail_field_counts"]==full_counts
    assert all(len(row["detail_fields"])<count for row,count in zip(rows,full_counts))
    first=("PRIVATE0","BONOS","BYMA","ARS","A-24HS")
    assert rows[0]["row_id"]=="main-table-"+hashlib.sha256((json.dumps(first,separators=(",",":"))+":0").encode()).hexdigest()[:12]
    assert dict(rows[0]["row_fields"])["Símbolo del catálogo"]==["PRIVATE0",[]]
    assert dict(rows[0]["detail_fields"])["Convención nominal"]==["VN_FIXTURE",[]]
    assert dict(rows[0]["detail_fields"])["Convención de precio"]==["BASIS_FIXTURE",[]]
    assert "Convención nominal" not in dict(rows[-1]["detail_fields"])
    assert "Convención de precio" not in dict(rows[-1]["detail_fields"])
    assert proof["source_scope_complete"] is False and proof["economic_authority_state"]=="NO_VERIFICADO"
    assert all(value not in json.dumps(proof) for value in ("PRIVATE0","VN_FIXTURE","BASIS_FIXTURE"))


@pytest.mark.parametrize("defect",["duplicate_checked_label","missing_checked_label","malformed_unchecked_field"])
def test_private_fixed_income_missing_extra_or_malformed_denominator_blocks(db,monkeypatch,defect):
    real=routes.build_page
    def altered(*args,**kwargs):
        document,headers=real(*args,**kwargs)
        soup=BeautifulSoup(document,"html.parser")
        facts=soup.select_one("#main-table dialog dl.facts")
        if defect=="duplicate_checked_label":
            facts.append(BeautifulSoup("<div><dt>Moneda</dt><dd>ARS</dd></div>","html.parser"))
        elif defect=="missing_checked_label":
            next(f for f in facts.select(":scope > div") if f.dt.text=="Moneda").decompose()
        else:
            facts.append(BeautifulSoup("<div><dt>EXTRA</dt></div>","html.parser"))
        return str(soup),headers
    monkeypatch.setattr(routes,"build_page",altered)
    captured=[]
    proof,raw=capture(db,expected_release_sha='a'*40,expected_release_tree='b'*40,
                      private_fields_sink=captured.append)
    assert proof["state"]=="BLOQUEADO" and raw is None and captured==[]
    assert proof["detail_field_counts"] is None

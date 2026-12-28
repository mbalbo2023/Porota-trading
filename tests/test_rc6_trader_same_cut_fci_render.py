"""Native FCI source to actual treasury HTML, synthetic ledger, no provider."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup
from be_paper_engine import PaperStore
from rc6_paper_family_lifecycle import init_schema
from rc6_trader_dashboard import routes
from scripts import rc6_trader_same_cut_fci_render as audit
from tests.test_rc6_paper_retrospective import _fund_history

CUT = datetime(2026,12,12,0,tzinfo=timezone.utc)
ACTIVE = ("CONIOLA","CNXPOPA","PRTAVAB","PRPLPEB","PRFAHOB","PRMCAPB",
          "PCOMAGB","PRREMIB","CONRETO","ADBAICA","IOLCAMA")
REDEEMED = ("ADRDOLA","ADBARFA")
PENDING = "IOLPORA"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA","a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA","b"*40)
    path=tmp_path/"funds.db"
    store=PaperStore(str(path))
    init_schema(store)
    with closing(store.connect()) as c,c:
        for symbol in ACTIVE:
            _fund_history(c,symbol,redeemed=False)
        for symbol in REDEEMED:
            _fund_history(c,symbol,redeemed=True)
    return path


def capture(db,**kw):
    return audit.capture_fci_render(db,now=CUT,**kw)


def test_native_first_ten_each_group_real_document_and_counts(db):
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["query_only"] and proof["snapshot_transaction"] and proof["real_orders_sent"]==0
    assert proof["active"]["total"]==11 and proof["active"]["sampled"]==10
    assert proof["redeemed"]["total"]==proof["redeemed"]["sampled"]==2
    assert proof["active"]["matched_details"]==[9]*10
    assert proof["redeemed"]["matched_details"]==[20]*2
    assert proof["active"]["visible_rows"]==10 and proof["redeemed"]["visible_rows"]==2
    assert proof["active"]["page_offset"]==proof["redeemed"]["page_offset"]==0
    assert proof["active"]["page_limit"]==proof["redeemed"]["page_limit"]==10
    assert proof["table_source_fields_complete"] is True
    assert not proof["source_scope_complete"]
    assert proof["browser_same_document_state"]==proof["universal_sql_state"]=="NO_VERIFICADO"
    assert proof["document_sha256"]==hashlib.sha256(raw).hexdigest()
    text=json.dumps(proof)
    assert all(symbol not in text for symbol in ACTIVE+REDEEMED)
    assert '"1100"' not in text and '"1000"' not in text


def test_two_independent_offsets_with_real_next_previous(db):
    proof,raw=capture(db,active_offset=10,redeemed_offset=0)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["active"]["total"]==11 and proof["active"]["sampled"]==1
    assert proof["active"]["page_offset"]==10
    assert proof["redeemed"]["total"]==proof["redeemed"]["sampled"]==2
    assert proof["active"]["matched_details"]==[9]
    assert b"Anteriores" in raw


@pytest.mark.parametrize("bad", [-10,1,True,10000000,"10"])
def test_invalid_offsets_are_unknown_not_silently_defaulted(db,bad):
    proof,raw=capture(db,active_offset=bad)
    assert proof["state"]=="NO_VERIFICADO" and raw is None


@pytest.mark.parametrize("mutation", ["count","missing_row","swapped","state","summary","cash","units",
                                      "request_date","due","nav_clock","sequence","missing_detail",
                                      "duplicate_group","pager","extra_detail"])
def test_wrong_actual_native_render_is_not_accepted(db,monkeypatch,mutation):
    real=routes.build_page
    def faulty(*args,**kwargs):
        doc,headers=real(*args,**kwargs)
        tree=BeautifulSoup(doc,"html.parser")
        ledger=tree.select_one("[data-fund-ledger]")
        headings=ledger.select("h3[data-fund-count]")
        active=ledger.select("ul")[0]
        redeemed=ledger.select("ul")[1]
        first=active.select_one("details")
        if mutation=="count": headings[0]["data-fund-count"]="10"
        elif mutation=="missing_row": active.select_one("li").decompose()
        elif mutation=="swapped":
            rows=active.select("li")
            rows[0].insert_before(rows[1].extract())
        elif mutation=="state": first["data-fund-movement"]="REDEEMED"
        elif mutation=="summary": first.summary.string="wrong summary"
        elif mutation in ("cash","units","request_date","due","nav_clock","sequence"):
            titles={"cash":"Efectivo acreditado","units":"Cuotapartes",
                    "request_date":"Fecha de valuación","due":"Fecha prevista por plazo",
                    "nav_clock":"Hora de origen en IOL","sequence":"Secuencia"}
            where=redeemed if mutation in ("cash","request_date","due") else active
            dt=next(t for t in where.select("dt") if t.get_text()==titles[mutation])
            dt.find_next_sibling("dd").string="WRONG"
        elif mutation=="missing_detail": first.select_one("dd").decompose()
        elif mutation=="duplicate_group": ledger.append(BeautifulSoup("<h3 data-fund-count='1'>extra</h3>","html.parser"))
        elif mutation=="pager": ledger.select_one("a")["href"]="/trading/tesoreria?fci_activos=20#fondos"
        else:
            first.dl.append(BeautifulSoup("<dt>Extra</dt><dd>fake</dd>","html.parser"))
        return str(tree),headers
    monkeypatch.setattr(routes,"build_page",faulty)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_known_red_dominates_unknown_legacy_root(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_family_lifecycle SET ledger_total='0' WHERE instrument='ADBARFA'")
        c.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' "
                  "WHERE lifecycle_id=(SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument='CONIOLA') "
                  "AND to_state='SUBSCRIBE_REQUESTED'")
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None
    assert proof["redeemed"]["blocked"]>=1


def test_unknown_legacy_is_in_denominator_not_rendered_as_verified(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' "
                  "WHERE lifecycle_id=(SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument='CONIOLA') "
                  "AND to_state='SUBSCRIBE_REQUESTED'")
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None
    assert proof["active"]["total"]==11 and proof["active"]["sampled"]==10
    assert proof["active"]["unknown"]==1
    assert not proof["observable_identity_unique"]


def test_native_reader_refuses_oversized_source_prior_to_actual_render(db,monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_family_lifecycle_events SET detail_json=? "
                  "WHERE lifecycle_id=(SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument='CONIOLA') "
                  "AND to_state='SETTLED'",("x"*32769,))
    monkeypatch.setattr(routes,"build_page",lambda *a,**k:pytest.fail("unknown unbounded row must not render"))
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None


def test_shared_guard_rejects_caught_transient_cut_violation(db,monkeypatch):
    real=routes.build_page
    def attempted(*a,**kw):
        result=real(*a,**kw)
        try:
            kw["_store"].connection.rollback()
        except sqlite3.Error:
            pass
        return result
    monkeypatch.setattr(routes,"build_page",attempted)
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None
    assert proof["snapshot_transaction"] is False
    assert proof["active"]["source_matched"]==proof["redeemed"]["source_matched"]==0
    assert proof["active"]["total"] is None and proof["redeemed"]["total"] is None


def test_paper_zero_required_before_render(db,monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    monkeypatch.setattr(routes,"build_page",lambda *a,**k:pytest.fail("unsafe ledger must not render"))
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def _reset(c):
    c.execute("DELETE FROM paper_family_lifecycle_events")
    c.execute("DELETE FROM paper_family_lifecycle")


def _rewind(c,symbol,state):
    key=c.execute("SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument=?",(symbol,)).fetchone()[0]
    row=c.execute("SELECT rowid,occurred_at FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state=?",
                  (key,state)).fetchone()
    c.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND rowid>?",(key,row[0]))
    c.execute("UPDATE paper_family_lifecycle SET state=?,updated_at=?,ledger_total='-1000' WHERE lifecycle_id=?",
              (state,row[1],key))


@pytest.mark.parametrize("worker_tick",[False,True])
def test_obligations_same_cut_deadline_and_unverified_worker_hint_are_distinct(db,worker_tick):
    with sqlite3.connect(db) as c:
        c.row_factory=sqlite3.Row
        _reset(c)
        _fund_history(c, PENDING, redeemed=False)
        _rewind(c,PENDING,"SUBSCRIBE_REQUESTED")
        _fund_history(c,"ADBAICA",redeemed=True)
        _rewind(c,"ADBAICA","REDEEM_REQUESTED")
        if worker_tick:
            stamp="2026-12-10T12:30:00-03:00"
            tick={"evaluated_at":stamp,"release":["a"*40,"b"*40],"worker":"caucion_cash_sweep",
                  "real_routes_used":[],"code":"FCI_NATIVE_WAITING_NAV","state":"HOLD",
                  "instrument_results":[{"symbol":PENDING,"state":"HOLD","code":"FCI_NATIVE_WAITING_NAV",
                                         "nav_attempt_state":"READ_FAILED","real_routes_used":[]}]}
            c.execute("INSERT INTO paper_events(event_at,source,event_type,detail) VALUES(?,?,?,?)",
                      (stamp,"PRODUCTION_PAPER","FCI_PAPER_TICK",json.dumps(tick)))
    proof,raw=audit.capture_fci_render(db,now=datetime.fromisoformat("2026-12-10T15:00:00-03:00"))
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["active"]["total"]==proof["active"]["sampled"]==2
    assert proof["active"]["obligation_narrative_fields"]==2
    assert proof["active"]["unverified_narrative_fields"]==int(worker_tick)
    assert proof["table_source_fields_complete"] is (not worker_tick)
    assert proof["obligation_narrative_state"]==("NO_VERIFICADO" if worker_tick else "OBSERVED")
    assert "Espera la fecha prevista del 2026-12-11" in raw.decode()


@pytest.mark.parametrize("tamper",[False,True])
def test_independent_first_nav_receipt_clock_exactly_matches_dom(db,monkeypatch,tamper):
    from rc6_fund_nav_history import nav_bar_digest
    with sqlite3.connect(db) as c:
        key=c.execute("SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument='CONIOLA'").fetchone()[0]
        for event_id,raw in c.execute("SELECT event_id,detail_json FROM paper_family_lifecycle_events "
                                      "WHERE lifecycle_id=? AND to_state IN ('NAV_APPLIED','SETTLED')",(key,)):
            detail=json.loads(raw)
            mark=detail["mark"]
            mark.update(provider_bar_at="2026-12-09T17:48:52-03:00",known_at="2026-12-10T01:38:28-03:00",
                        equivalent_source_rows=1,provider_bar_clocks=["2026-12-09T17:48:52-03:00"])
            mark["nav_confirmation"]={"first_received_at":"2026-12-10T00:38:28-03:00",
                "first_response_sha256":"b"*64,"bar_sha256":nav_bar_digest("CONIOLA","ARS",mark),"match":"DAILY_BAR"}
            c.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id=?",(json.dumps(detail),event_id))
    if tamper:
        real=routes.build_page
        def faulty(*args,**kwargs):
            document,headers=real(*args,**kwargs)
            return document.replace("00:38:28 ART","00:38:29 ART",1),headers
        monkeypatch.setattr(routes,"build_page",faulty)
    proof,raw=capture(db)
    if tamper:
        assert proof["state"]=="BLOQUEADO" and raw is None
    else:
        assert proof["state"]=="OBSERVED" and 10 in proof["active"]["matched_details"]
        assert "Primera lectura del valor" in raw.decode()


def test_malformed_root_cannot_silently_disappear_from_cohort(db):
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_family_lifecycle SET updated_at='invalid' WHERE instrument='CONIOLA'")
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None
    assert proof["malformed_root_count"]==1
    assert not proof["table_source_fields_complete"]


def test_duplicate_observable_root_rows_are_unverified_not_fake_identity(db):
    with sqlite3.connect(db) as c:
        key=c.execute("SELECT lifecycle_id FROM paper_family_lifecycle WHERE instrument='CONIOLA'").fetchone()[0]
        c.execute("""INSERT INTO paper_family_lifecycle SELECT 'duplicate',family,instrument,currency,
                     state,updated_at,ledger_total,metadata_json FROM paper_family_lifecycle WHERE lifecycle_id=?""",(key,))
        c.execute("""INSERT INTO paper_family_lifecycle_events SELECT 'dupe:'||event_id,'duplicate',family,
                      from_state,to_state,amount,occurred_at,detail_json FROM paper_family_lifecycle_events
                      WHERE lifecycle_id=?""",(key,))
    proof,raw=capture(db)
    assert proof["state"]=="NO_VERIFICADO" and raw is None
    assert not proof["observable_identity_unique"]


def test_external_wal_write_during_render_still_uses_fci_source_cut(db,monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA journal_mode=WAL")
    real=routes.build_page
    def after_write(*args,**kwargs):
        with sqlite3.connect(db) as writer:
            writer.execute("UPDATE paper_family_lifecycle SET ledger_total='0' WHERE instrument='ADBARFA'")
        return real(*args,**kwargs)
    monkeypatch.setattr(routes,"build_page",after_write)
    proof,raw=capture(db)
    assert proof["state"]=="OBSERVED" and raw is not None
    monkeypatch.setattr(routes,"build_page",real)
    proof,raw=capture(db)
    assert proof["state"]=="BLOQUEADO" and raw is None


def test_redeemed_group_second_page_independent_of_empty_active(db):
    with sqlite3.connect(db) as c:
        c.row_factory=sqlite3.Row
        _reset(c)
        for symbol in ACTIVE:
            _fund_history(c,symbol,redeemed=True)
    proof,raw=capture(db,redeemed_offset=10)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["active"]["total"]==proof["active"]["visible_rows"]==0
    assert proof["redeemed"]["total"]==11 and proof["redeemed"]["visible_rows"]==1
    assert proof["redeemed"]["page_offset"]==10
    assert proof["redeemed"]["matched_details"]==[20]

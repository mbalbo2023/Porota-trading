"""Offhost FCI capital-reserve audit, no broker/provider or guest."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import importlib
import json
import sqlite3

import pytest

from rc6_trader_dashboard import views_risk
from rc6_trader_dashboard.projection import Store, Projection
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
from tests.test_rc6_trader_fci_source_audit import cycle


NOW = datetime(2026,12,27,20,tzinfo=timezone.utc)
DAY = NOW.astimezone(views_risk.TZ).date().isoformat()


@pytest.fixture
def book(tmp_path, monkeypatch):
    for name,value in {"POROTA_RC6_MARKET_PROVIDER":"IOL_REST",
            "PAPER_DAILY_SOFT_STOP_PCT":"2.0", "MAX_DAILY_LOSS_PCT":"2.5",
            "PAPER_FCI_MAX_BUDGET_SHARE":"0.50", "PAPER_FCI_TREASURY_POLICY":"ARS_CLASSIC_T0_REVIEW_V1"}.items():
        monkeypatch.setenv(name,value)
    path=tmp_path/"budget.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,family TEXT,instrument TEXT,currency TEXT,state TEXT,updated_at TEXT,ledger_total TEXT);
        CREATE TABLE paper_family_lifecycle_events(event_id TEXT PRIMARY KEY,lifecycle_id TEXT,family TEXT,from_state TEXT,to_state TEXT,amount TEXT,occurred_at TEXT,detail_json TEXT);
        CREATE TABLE paper_daily_risk(day,currency,baseline_equity,limit_pct,loss_budget,evaluated_at,state);
        """)
        db.execute("INSERT INTO paper_daily_risk VALUES(?,?,?,?,?,?,?)",
            (DAY,"ARS","200000","2.5","5000",(NOW-timedelta(seconds=10)).isoformat(),"READY"))
        for i in range(3):
            key=FCI_PARKING_PREFIX+"synthetic"+str(i)
            cycle(db,key,i==2)
            # Principal budget does not rely on NAV economics. Use existing
            # lifecycle rows but legacy detail for this targeted producer check.
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
        # One payment occurs after cut, so its redemption remains reserved.
        future=NOW+timedelta(seconds=1)
        db.execute("UPDATE paper_family_lifecycle_events SET occurred_at=? WHERE lifecycle_id=? AND to_state='REDEEMED'",
                   (future.isoformat(),FCI_PARKING_PREFIX+"synthetic2"))
        db.execute("UPDATE paper_family_lifecycle SET updated_at=? WHERE lifecycle_id=?",
                   (future.isoformat(),FCI_PARKING_PREFIX+"synthetic2"))
        # First root is pending; second is held; third redeem requested.
        k=FCI_PARKING_PREFIX+"synthetic0"
        db.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state IN ('NAV_APPLIED','SETTLED')",(k,))
        db.execute("UPDATE paper_family_lifecycle SET state='PENDING' WHERE lifecycle_id=?",(k,))
        cycle(db,FCI_PARKING_PREFIX+"paid",True)
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(FCI_PARKING_PREFIX+"paid",))
        cycle(db,"manual-not-auto",False)
    return path


def observe(book, now=NOW):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with Store(book,now=now) as store:
        return helper.audit_fci_budget(Projection(store))


def test_pending_held_and_unpaid_redemption_over_ceiling(book):
    proof=observe(book)
    assert proof["state"]=="BLOQUEADO"
    assert proof["ceiling_state"]=="OVER_CEILING"
    assert proof["reserve_source_state"]=="OBSERVED"
    assert proof["reserve_projection_state"]=="MATCHED"
    assert proof["budget_projection_state"]=="MATCHED"
    assert proof["active_counts"]=={"pending":1,"held":1,"redeeming":1}
    serialized=json.dumps(proof)
    for secret in ("synthetic","manual-not-auto","200000","3000","1000","1250"):
        assert secret not in serialized


def test_current_date_required_not_historical_projection(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET day='2026-12-26', evaluated_at='2026-12-26T20:00:00+00:00'")
    proof=observe(book)
    assert proof["state"]=="NO_VERIFICADO"
    assert proof["ceiling_state"]=="NO_VERIFICADO"
    assert proof["reserve_projection_state"]=="MATCHED"


def test_paid_release_not_requested_release(book):
    proof=observe(book,NOW+timedelta(seconds=2))
    assert proof["state"]=="OBSERVED"
    assert proof["ceiling_state"]=="AT_CEILING"
    assert proof["active_counts"]=={"pending":1,"held":1,"redeeming":0}


def test_known_over_limit_not_hidden_by_producer_unavailable(book,monkeypatch):
    def unavailable(*args):
        raise ValueError("private synthetic")
    monkeypatch.setattr(views_risk,"_reserved_funds",unavailable)
    proof=observe(book)
    assert proof["state"]=="BLOQUEADO"
    assert proof["ceiling_state"]=="OVER_CEILING"
    assert proof["reserve_projection_state"]=="NO_VERIFICADO"
    assert "private synthetic" not in json.dumps(proof)


@pytest.mark.parametrize("fault", ["missing", "stale", "marks", "future", "bad-loss", "config-drift"])
def test_baseline_and_release_policy_fail_closed(book, monkeypatch, fault):
    with sqlite3.connect(book) as db:
        if fault=="missing": db.execute("DELETE FROM paper_daily_risk")
        elif fault=="stale": db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((NOW-timedelta(seconds=181)).isoformat(),))
        elif fault=="marks": db.execute("UPDATE paper_daily_risk SET state='STALE_MARKS'")
        elif fault=="future": db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((NOW+timedelta(seconds=1)).isoformat(),))
        elif fault=="bad-loss": db.execute("UPDATE paper_daily_risk SET loss_budget='4999'")
        else: monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT","1.5")
    observed=observe(book)
    assert observed["state"]==("BLOQUEADO" if fault in {"bad-loss","config-drift"} else "NO_VERIFICADO")
    assert observed["ceiling_state"]=="NO_VERIFICADO"


def test_projection_mismatch_distinguished_from_breach(book,monkeypatch):
    actual=views_risk._reserved_funds
    monkeypatch.setattr(views_risk,"_reserved_funds",lambda p:{**actual(p),"redeeming":Decimal(0)})
    found=observe(book)
    assert found["reserve_projection_state"]=="MISMATCH"
    assert found["ceiling_state"]=="OVER_CEILING"
    assert found["state"]=="BLOQUEADO"


def test_source_contradiction_zero_payout_not_actual_release(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount='0' WHERE lifecycle_id=? AND to_state='REDEEMED'",
                   (FCI_PARKING_PREFIX+"synthetic2",))
    found=observe(book,NOW+timedelta(seconds=2))
    assert found["reserve_source_state"]=="BLOQUEADO"
    assert found["state"]=="BLOQUEADO"
    assert found["active_counts"] is None


def test_known_over_from_partial_lower_bound(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='100000',loss_budget='2500'")
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'",
                   (FCI_PARKING_PREFIX+"synthetic0",))
    found=observe(book)
    assert found["reserve_source_state"]=="NO_VERIFICADO"
    assert found["ceiling_state"]=="OVER_CEILING_LOWER_BOUND"
    assert found["state"]=="BLOQUEADO"


def test_all_active_not_first_page(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='2000000',loss_budget='50000'")
        for i in range(11):
            key=FCI_PARKING_PREFIX+"extra"+str(i)
            cycle(db,key,False)
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
    found=observe(book)
    assert found["state"]=="OBSERVED"
    assert found["active_counts"]=={"pending":1,"held":12,"redeeming":1}
    assert found["ceiling_state"]=="BELOW_CEILING"


def test_measured_empty_and_strict_public_receipt(book):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_family_lifecycle")
        db.execute("DELETE FROM paper_family_lifecycle_events")
    found=observe(book)
    assert found["active_counts"]=={"pending":0,"held":0,"redeeming":0}
    assert found["state"]=="OBSERVED" and helper.acceptable_fci_budget(found)
    for tampered in ({**found,"principal":"private"},{**found,"provider_requests":False},
            {**found,"active_counts":{"pending":False,"held":0,"redeeming":0}},
            {**found,"ceiling_state":[]},{**found,"reserve_source_state":[]},
            {**found,"state":"NO_VERIFICADO"},{**found,"ceiling_state":"AT_CEILING","admission_authority":True},
            {**found,"query_only":False},{**found,"ceiling_state":"OVER_CEILING"}):
        assert not helper.acceptable_fci_budget(tampered)


def test_recurring_display_ratio_is_not_false_mismatch(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='900001',loss_budget='22500.025'")
    found=observe(book)
    assert found["budget_projection_state"]=="MATCHED"
    assert found["state"]=="OBSERVED"


def test_unknown_receipt_is_not_promoted(book):
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_daily_risk")
    found=observe(book)
    assert found["state"]=="NO_VERIFICADO" and helper.acceptable_fci_budget(found)
    assert not helper.acceptable_fci_budget({**found,"state":"OBSERVED"})
    assert not helper.acceptable_fci_budget({**found,"budget_projection_state":"MATCHED"})


def test_expired_deadline_and_snapshot_not_invented(book):
    import time
    helper=importlib.import_module("scripts.rc6_trader_fci_budget_audit")
    with Store(book,now=NOW) as store:
        p=Projection(store)
        held=helper.audit_fci_budget(p,deadline=time.monotonic()-1)
        assert held["state"]=="NO_VERIFICADO" and helper.acceptable_fci_budget(held)
        store.connection.rollback()
        held=helper.audit_fci_budget(p)
        assert held["state"]=="NO_VERIFICADO" and not held["snapshot_transaction"]


def test_orphan_auto_event_not_silently_omitted(book):
    with sqlite3.connect(book) as db:
        db.execute("DELETE FROM paper_family_lifecycle WHERE lifecycle_id=?",(FCI_PARKING_PREFIX+"synthetic0",))
    found=observe(book)
    assert found["reserve_source_state"]=="BLOQUEADO"
    assert found["state"]=="BLOQUEADO"


def test_missing_amount_cannot_create_false_ledger_contradiction(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='PENDING'",
                   (FCI_PARKING_PREFIX+"synthetic2",))
    found=observe(book,NOW+timedelta(seconds=2))
    # Paid historical roots are excluded based on positive payment + request.
    # Missing intermediate amount is relevant in an unpaid candidate only.
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount=NULL WHERE lifecycle_id=? AND to_state='PENDING'",
                   (FCI_PARKING_PREFIX+"synthetic1",))
    found=observe(book)
    assert found["reserve_source_state"]=="NO_VERIFICADO"


def test_active_bound_not_zero_invented(book):
    with sqlite3.connect(book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='20000000',loss_budget='500000'")
        for i in range(33):
            key=FCI_PARKING_PREFIX+"cap"+str(i)
            cycle(db,key,False)
            db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE lifecycle_id=?",(key,))
    found=observe(book)
    assert found["state"]=="NO_VERIFICADO"
    assert found["reserve_source_state"]=="NO_VERIFICADO"
    assert found["active_counts"] is None


def test_wrong_published_principal_cannot_pass_displayed_budget(book,monkeypatch):
    real=views_risk._reserved_funds
    monkeypatch.setattr(views_risk,"_reserved_funds",lambda p:{**real(p),"principal":Decimal(0)})
    found=observe(book)
    assert found["reserve_projection_state"]=="MISMATCH"
    assert found["budget_projection_state"]=="MISMATCH"
    assert found["ceiling_state"]=="OVER_CEILING"


@pytest.fixture
def render_book(book,tmp_path):
    # Existing full synthetic dashboard fixture plus the already audited budget
    # ledger. No real database or provider, and no second source calculation.
    from tests import test_ws_dash_trader_terminal_08 as fixture
    path=fixture.database.__wrapped__(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute('ATTACH DATABASE ? AS budget',(str(book),))
        for table in ('paper_family_lifecycle','paper_family_lifecycle_events','paper_daily_risk'):
            db.execute(f'CREATE TABLE {table} AS SELECT * FROM budget.{table}')
    return path


def capture_budget(book,now=NOW+timedelta(seconds=2)):
    helper=importlib.import_module('scripts.rc6_trader_same_cut_fci_budget_render')
    return helper.capture_fci_budget_render(book,now=now)


def test_budget_panel_same_cut_thirteen_fields_and_threshold_notice(render_book):
    import hashlib
    before=hashlib.sha256(render_book.read_bytes()).hexdigest()
    proof,raw=capture_budget(render_book)
    assert proof['state']==proof['render_state']=='OBSERVED' and raw is not None
    assert proof['query_only'] and proof['snapshot_transaction'] and proof['real_orders_sent']==0
    assert proof['budget_source']['ceiling_state']=='AT_CEILING'
    assert proof['reserve_fields_matched']==6 and proof['budget_fields_matched']==7
    assert proof['threshold_notice_state']=='MATCHED'
    assert proof['nav_valuation_state']=='NO_VERIFICADO' and proof['source_scope_complete'] is False
    assert proof['browser_same_document_state']==proof['runtime_binding_state']=='NO_VERIFICADO'
    assert not proof['admission_authority'] and proof['provider_requests']==0
    assert 'Riesgo de FCI automáticos' in raw.decode()
    assert hashlib.sha256(raw).hexdigest()==proof['document_sha256']
    assert len(proof['capture_sha256'])==len(proof['cut_sha256'])==len(proof['source_revision_sha256'])==64
    assert hashlib.sha256(render_book.read_bytes()).hexdigest()==before
    # Random nonce-blinded digests may coincidentally contain digit strings.
    # Check the actual receipt fields after excluding declared fingerprints.
    exported=json.dumps({key:value for key,value in proof.items() if not key.endswith('_sha256')})
    assert not any(value in exported for value in ('synthetic','200000','3000','1000','1250','manual-not-auto'))


@pytest.mark.parametrize('mutation',['principal','count','clock','fraction','ceiling','missing','reordered','duplicate_panel','threshold'])
def test_fci_panel_render_drift_blocks(render_book,monkeypatch,mutation):
    from bs4 import BeautifulSoup
    from rc6_trader_dashboard import routes
    original=routes.build_page
    def faulty(*args,**kw):
        document,headers=original(*args,**kw)
        soup=BeautifulSoup(document,'html.parser')
        panel=soup.select_one('section[data-fci-risk]')
        fields=panel.select('dl.facts > div')
        labels={'principal':'Principal reservado hasta el pago','count':'Suscripciones sin pago de rescate',
                'clock':'Evaluación de referencia','fraction':'Porción ocupada por FCI','ceiling':'Tope proyectado de principal FCI'}
        if mutation in labels:
            target=next(row for row in fields if row.dt.get_text(strip=True)==labels[mutation])
            if mutation=='principal':
                target.dd.data['value']='999'  # unchanged visible text, wrong machine-readable amount
            elif mutation=='clock':
                target.dd.time['datetime']='2020-01-01T00:00:00Z'
            else:
                target.dd.string='999'
        elif mutation=='missing':
            fields[-1].decompose()
        elif mutation=='reordered':
            fields[0].insert_after(fields[2].extract())
        elif mutation=='duplicate_panel':
            panel.insert_after(BeautifulSoup(str(panel),'html.parser'))
        else:
            note=panel.find_all('p')[-1]
            note.string=note.get_text().replace(' El principal ya alcanza o supera el tope para nuevas suscripciones.','')
        return str(soup),headers
    monkeypatch.setattr(routes,'build_page',faulty)
    proof,raw=capture_budget(render_book)
    assert proof['state']=='BLOQUEADO' and proof['render_state']=='BLOQUEADO' and raw is None
    assert proof['reserve_fields_matched'] is None and proof['budget_fields_matched'] is None
    assert proof['document_sha256'] is None


def test_budget_visual_no_promotion_of_historical_or_stale_baseline(render_book):
    with sqlite3.connect(render_book) as db:
        db.execute("UPDATE paper_daily_risk SET evaluated_at=?",((NOW-timedelta(seconds=181)).isoformat(),))
    proof,raw=capture_budget(render_book)
    assert proof['state']==proof['render_state']=='NO_VERIFICADO' and raw is None
    assert proof['budget_source']['baseline_state']=='NO_VERIFICADO'
    assert proof['budget_fields_matched'] is None


def test_financial_red_stays_red_even_if_render_matches(render_book):
    proof,raw=capture_budget(render_book,NOW)
    assert proof['state']=='BLOQUEADO' and proof['render_state']=='OBSERVED' and raw is None
    assert proof['budget_source']['ceiling_state']=='OVER_CEILING'
    assert proof['budget_fields_matched']==7 and proof['threshold_notice_state']=='MATCHED'
    assert not proof['admission_authority']


def test_wrong_producer_render_agreement_is_not_a_source_match(render_book,monkeypatch):
    original=views_risk._fund_budget
    monkeypatch.setattr(views_risk,'_fund_budget',lambda *args:{**original(*args),'ceiling':Decimal(999)})
    proof,raw=capture_budget(render_book)
    assert proof['state']=='BLOQUEADO' and proof['render_state']=='NO_VERIFICADO' and raw is None
    assert proof['budget_source']['budget_projection_state']=='MISMATCH'


def test_fci_budget_panel_sticky_snapshot_prevents_false_pass(render_book,monkeypatch):
    from rc6_trader_dashboard import routes
    original=routes.build_page
    def faulty(*args,**kw):
        document,headers=original(*args,**kw)
        try:
            kw['_store'].connection.rollback()
        except sqlite3.DatabaseError:
            pass
        return document,headers
    monkeypatch.setattr(routes,'build_page',faulty)
    proof,raw=capture_budget(render_book)
    assert proof['state']==proof['render_state']=='NO_VERIFICADO' and raw is None
    assert not proof['snapshot_transaction'] and proof['real_orders_sent'] is None
    assert proof['budget_source'] is None and proof['capture_sha256'] is None


def test_fci_budget_panel_real_orders_zero_is_pinned(render_book):
    with sqlite3.connect(render_book) as db:
        db.execute('UPDATE observer_state SET real_orders_sent=1')
    proof,raw=capture_budget(render_book)
    assert proof['state']=='BLOQUEADO' and proof['reason']=='PAPER_LEDGER_ZERO_UNVERIFIED'
    assert proof['real_orders_sent'] is None and raw is None


def test_fci_budget_panel_measured_empty_below_ceiling(render_book):
    with sqlite3.connect(render_book) as db:
        db.execute('DELETE FROM paper_family_lifecycle_events')
        db.execute('DELETE FROM paper_family_lifecycle')
    proof,raw=capture_budget(render_book)
    assert proof['state']==proof['render_state']=='OBSERVED' and raw is not None
    assert proof['budget_source']['active_counts']=={'pending':0,'held':0,'redeeming':0}
    assert proof['budget_source']['ceiling_state']=='BELOW_CEILING'
    assert proof['threshold_notice_state']=='MATCHED' and proof['budget_fields_matched']==7
    assert 'El principal ya alcanza o supera el tope para nuevas suscripciones.' not in raw.decode()


def test_fci_budget_false_ceiling_warning_below_ceiling_blocks(render_book,monkeypatch):
    from bs4 import BeautifulSoup
    from rc6_trader_dashboard import routes
    with sqlite3.connect(render_book) as db:
        db.execute("UPDATE paper_daily_risk SET baseline_equity='900000',loss_budget='22500'")
    original=routes.build_page
    def faulty(*args,**kw):
        document,headers=original(*args,**kw)
        soup=BeautifulSoup(document,'html.parser')
        note=soup.select_one('section[data-fci-risk]').find_all('p')[-1]
        note.string=note.get_text()+' El principal ya alcanza o supera el tope para nuevas suscripciones.'
        return str(soup),headers
    monkeypatch.setattr(routes,'build_page',faulty)
    proof,raw=capture_budget(render_book)
    assert proof['budget_source']['ceiling_state']=='BELOW_CEILING'
    assert proof['state']==proof['render_state']=='BLOQUEADO' and raw is None


def test_optional_nav_render_explicitly_not_source_certified(render_book,monkeypatch):
    original=views_risk._reserved_funds
    monkeypatch.setattr(views_risk,'_reserved_funds',lambda *args:{**original(*args),
        'marked':Decimal('12345'),'dates':'2026-12-26'})
    proof,raw=capture_budget(render_book)
    assert proof['state']=='OBSERVED' and raw is not None
    assert proof['unverified_nav_fields_rendered']==2 and proof['nav_valuation_state']=='NO_VERIFICADO'
    assert not proof['source_scope_complete'] and proof['reserve_fields_matched']==6 and proof['budget_fields_matched']==7
    assert '12345' not in json.dumps({key:value for key,value in proof.items() if not key.endswith('_sha256')})


def test_private_render_handoff_does_not_extend_public_sql_receipt(book):
    helper=importlib.import_module('scripts.rc6_trader_fci_budget_audit')
    display={'old_private':123}
    with Store(book,now=NOW+timedelta(seconds=2)) as store:
        proof=helper.audit_fci_budget(Projection(store),_display=display)
        assert helper.acceptable_fci_budget(proof) and set(proof)==set(helper.proof())
        assert 'old_private' not in display and display['principal']==Decimal(2000)
        assert display['ceiling']==Decimal(2000)
        assert set(display)=={'currency','cut','count','principal','pending','held','redeeming',
                              'evaluated','baseline','soft','budget','fraction','maximum','ceiling'}
        store.connection.rollback()
        proof=helper.audit_fci_budget(Projection(store),_display=display)
        assert not display and helper.acceptable_fci_budget(proof) and not proof['snapshot_transaction']


@pytest.mark.parametrize('cut',[datetime(2026,12,27,20),0,'private-invalid-clock'])
def test_budget_render_rejects_non_zoned_cut_without_fabricating_now(render_book,cut):
    proof,raw=capture_budget(render_book,cut)
    assert proof['state']==proof['render_state']=='NO_VERIFICADO' and raw is None
    assert proof['observed_at'] is None and not proof['snapshot_transaction']

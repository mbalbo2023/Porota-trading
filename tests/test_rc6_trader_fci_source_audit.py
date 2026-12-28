"""OFFHOST bounded native FCI arithmetic independently of dashboard renderer."""
from datetime import datetime,timezone
from decimal import Decimal
import json
import sqlite3

import pytest

from scripts import rc6_trader_fci_source_audit as fci
from rc6_trader_dashboard.projection import utc_clock

CUT=datetime(2026,12,27,20,tzinfo=timezone.utc)
DATE='2026-12-23T18:00:00+00:00'
NEXT='2026-12-24T18:00:00+00:00'
MARK={'nav':'12.5','provider_bar_at':DATE,'known_at':DATE,'valuation_date':'2026-12-23'}
REDEEM={**MARK,'nav':'14','provider_bar_at':NEXT,'known_at':NEXT,'valuation_date':'2026-12-24'}
POLICY={'schema':'rc6.fci.native-paper-policy.v2','paper_only':True,'unit_increment':'0.0000001',
        'subscription_fee_ars':'0','redemption_fee_ars':'0'}
ENTRY={'schema':'rc6.fci.native-paper-entry.v2','symbol':'SYNTHETIC','market':'BCBA','currency':'ARS',
       'paper_policy':POLICY,'real_routes_used':[]}
EV={'schema':'rc6.fci.native-paper-event.v2','paper_only':True,'execution':'SIMULATION',
    'source':'LOCAL_PAPER_MODEL_NOT_BROKER_RECEIPT','real_routes_used':[]}
ALLOC={'units':'80.0000000','subscription_fee_ars':'0','residual_cash_ars':'0','mark':MARK}

def cycle(conn,key,closed):
    events=[(None,'SUBSCRIBE_REQUESTED','-1000',DATE,{'fci_entry_v1':ENTRY}),
            ('SUBSCRIBE_REQUESTED','PENDING','0',DATE,EV),
            ('PENDING','NAV_APPLIED','0',DATE,{**EV,'mark':MARK}),
            ('NAV_APPLIED','SETTLED','0',DATE,{**EV,**ALLOC})]
    if closed:
        events += [('SETTLED','REDEEM_REQUESTED','0',NEXT,{**EV,'units':'80.0000000'}),
                   ('REDEEM_REQUESTED','REDEEMED','1120.00',NEXT,{**EV,'mark':REDEEM,'units':'80.0000000',
                    'redemption_fee_ars':'0','rounding_cash_ars':'0.00'})]
    conn.execute('INSERT INTO paper_family_lifecycle VALUES(?,?,?,?,?,?,?)',
                 (key,'FCI','SYNTHETIC','ARS',events[-1][1],events[-1][3],
                  '120.00' if closed else '-1000'))
    for i,(before,after,amount,stamp,data) in enumerate(events):
        conn.execute('INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,?,?,?,?,?)',
                     (key+str(i),key,'FCI',before,after,amount,stamp,json.dumps(data)))

@pytest.fixture
def db():
    conn=sqlite3.connect(':memory:');conn.row_factory=sqlite3.Row
    conn.create_function('utc_clock',1,utc_clock,deterministic=True)
    conn.executescript('''
      CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,family TEXT,instrument TEXT,currency TEXT,state TEXT,updated_at TEXT,ledger_total TEXT);
      CREATE TABLE paper_family_lifecycle_events(event_id TEXT PRIMARY KEY,lifecycle_id TEXT,family TEXT,from_state TEXT,to_state TEXT,amount TEXT,occurred_at TEXT,detail_json TEXT);
    ''')
    for i in range(11):cycle(conn,'active'+str(i),False)
    cycle(conn,'closed',True)
    yield conn
    conn.close()

def projection(_db,key,_cut):
    closed=key=='closed'
    return {'state':'REDEEMED' if closed else 'SETTLED','paid':Decimal(1000),
            'value':Decimal(1120 if closed else 1000),'realized':Decimal(120) if closed else None}

def observe(db,validator=projection):
    db.commit();db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
    return fci.audit_fci_source(db,CUT,validator=validator)

def test_exact_two_bounded_pages_arithmetic_no_raw(db):
    result=observe(db)
    assert result['state']=='OBSERVED'
    assert result['active']['total']==11 and result['active']['sampled']==10
    assert result['redeemed']['total']==1 and result['redeemed']['sampled']==1
    assert result['active']['matched']==10 and result['redeemed']['matched']==1
    assert result['full_fci_ledger_state']=='NO_VERIFICADO'
    raw=json.dumps(result)
    assert 'SYNTHETIC' not in raw and 'active0' not in raw and '1120.00' not in raw

@pytest.mark.parametrize('mutant', ['root-total','event-flow','allocation','cash','projection','missing-and-bad'])
def test_known_contradiction_dominates_unknown(db,mutant):
    def bad_projection(*args):
        r=projection(*args);r['paid']=Decimal(999);return r
    if mutant=='root-total':db.execute("UPDATE paper_family_lifecycle SET ledger_total='119' WHERE lifecycle_id='closed'")
    elif mutant=='event-flow':db.execute("UPDATE paper_family_lifecycle_events SET from_state='PENDING' WHERE event_id='closed5'")
    elif mutant=='allocation':db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='closed3'",(json.dumps({**EV,**ALLOC,'units':'79'}),))
    elif mutant=='cash':
        db.execute("UPDATE paper_family_lifecycle_events SET amount='1119' WHERE event_id='closed5'")
        db.execute("UPDATE paper_family_lifecycle SET ledger_total='119' WHERE lifecycle_id='closed'")
    elif mutant=='missing-and-bad':
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=NULL WHERE event_id='active03'")
        db.execute("UPDATE paper_family_lifecycle SET ledger_total='119' WHERE lifecycle_id='closed'")
    result=observe(db,bad_projection if mutant=='projection' else projection)
    assert result['state']=='BLOQUEADO' and not fci.acceptable_fci_source(result)

def test_missing_transactions_or_details_not_invented(db):
    db.commit()
    assert fci.audit_fci_source(db,CUT,validator=projection)['state']=='NO_VERIFICADO'
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json=NULL WHERE event_id='closed3'")
    result=observe(db)
    assert result['state']=='NO_VERIFICADO' and result['redeemed']['unknown']==1
    assert fci.acceptable_fci_source(result)
    result['redeemed']['blocked']=1
    assert not fci.acceptable_fci_source(result)

def test_different_subscription_marks_are_known_contradiction(db):
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='closed2'",
               (json.dumps({**EV,"mark":{**MARK,"nav":"10"}}),))
    result=observe(db)
    assert result['state']=='BLOQUEADO'

def test_oversize_detail_never_calls_unbounded_producer_for_that_cycle(db):
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='closed3'",
               ('x'*(fci.MAX_JSON+1),))
    called=[]
    def guard(*args):
        called.append(args[1]);return projection(*args)
    result=observe(db,guard)
    assert result['state']=='NO_VERIFICADO' and 'closed' not in called

def test_known_native_wrong_currency_with_missing_events_still_detects_scope(db):
    db.execute("UPDATE paper_family_lifecycle SET currency='USD' WHERE lifecycle_id='closed'")
    db.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id='closed' AND event_id<>'closed0'")
    result=observe(db)
    assert result['state']=='BLOQUEADO'

def test_legitimate_native_decimal_residual_23_places(db):
    from decimal import localcontext,ROUND_DOWN
    nav=Decimal("123.1234567890123456")
    with localcontext() as ctx:
        ctx.prec=80
        units=(Decimal(1000)/nav).quantize(Decimal("0.0000001"),rounding=ROUND_DOWN)
        residual=Decimal(1000)-units*nav
    mark={**MARK,"nav":str(nav)}
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='active02'",
               (json.dumps({**EV,"mark":mark}),))
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json=? WHERE event_id='active03'",
               (json.dumps({**EV,**ALLOC,"mark":mark,"units":str(units),"residual_cash_ars":str(residual)}),))
    result=observe(db)
    assert result['state']=='OBSERVED'


@pytest.mark.parametrize("legacy", [False,True])
def test_missing_or_legacy_native_scope_is_explicit_unknown(db,legacy):
    db.execute("UPDATE paper_family_lifecycle SET currency='USD' WHERE lifecycle_id='closed'")
    if legacy:
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}',to_state='SUBSCRIBE' WHERE event_id='closed0'")
    else:
        db.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id='closed'")
    result=observe(db)
    assert result["state"]=="NO_VERIFICADO" and result["redeemed"]["unknown"]==1
    assert result["redeemed"]["sampled"]==result["redeemed"]["total"]==1


def test_final_snapshot_probe_failure_cannot_hide_known_red(db):
    db.execute("UPDATE paper_family_lifecycle SET ledger_total='119' WHERE lifecycle_id='closed'")
    db.commit();db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
    class FinalProbeFailure:
        def __init__(self,connection):
            self.connection=connection
            self.probes=0
        @property
        def in_transaction(self):return self.connection.in_transaction
        def execute(self,sql,args=()):
            if sql=="PRAGMA query_only":
                self.probes+=1
                if self.probes==2:raise sqlite3.OperationalError("synthetic budget abort")
            return self.connection.execute(sql,args)
    result=fci.audit_fci_source(FinalProbeFailure(db),CUT,validator=projection)
    assert result["state"]=="BLOQUEADO" and result["redeemed"]["blocked"]==1
    assert result["snapshot_transaction"] is False


def test_empty_intermediate_detail_skipping_producer_is_unknown(db):
    db.execute("UPDATE paper_family_lifecycle_events SET detail_json='{}' WHERE event_id='active01'")
    called=[]
    def spy(*args):
        called.append(args[1]);return projection(*args)
    result=observe(db,spy)
    assert result["state"]=="NO_VERIFICADO" and result["active"]["unknown"]==1
    assert "active0" not in called


def test_shared_python_budget_never_fabricates_complete_page(db):
    import time
    db.commit();db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
    calls=[]
    result=fci.audit_fci_source(db,CUT,validator=lambda *_:calls.append(1),deadline=time.monotonic()-1)
    assert not calls and result["state"]=="NO_VERIFICADO"
    assert result["active"]["total"] is None and result["active"]["sampled"]==0

"""Independent SQL and visible-text fixture, no provider or product renderer."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import re
import sqlite3
from zoneinfo import ZoneInfo
from semantic_compare import current_capacity_checks
from semantic_sql import CAPACITY_WITNESS

AT=datetime(2026,12,21,15,0,tzinfo=timezone.utc)
OLD=(AT-timedelta(hours=1)).isoformat()
ENV={"PAPER_DAILY_SOFT_STOP_PCT":"2.0","MAX_DAILY_LOSS_PCT":"2.5","PAPER_RISK_PER_TRADE":"0.002",
     "PAPER_EMERGENCY_MAX_OPEN_POSITIONS":"AUTO","PAPER_SECTOR_CONCENTRATION_POLICY":"BINDING",
     "PAPER_MAX_POSITIONS_PER_SECTOR":"2"}
CODE="SECTOR_CONCENTRATION_LIMIT_SOBERANO_ARGENTINA"


def utc_clock(value):
    try:
        t=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return t.astimezone(timezone.utc).isoformat(timespec='microseconds') if t.utcoffset() is not None else None
    except (ValueError,TypeError,OverflowError):
        return None


def value(x):
    d=Decimal(str(x)); assert d.is_finite(); return d


def main():
    namespace=globals().copy()
    exec(CAPACITY_WITNESS,namespace)
    witness=namespace['current_capacity_facts']
    db=sqlite3.connect(':memory:')
    db.create_function('utc_clock',1,utc_clock,deterministic=True)
    db.executescript('''
        CREATE TABLE paper_positions(source TEXT,status TEXT,opened_at TEXT,closed_at TEXT);
        CREATE TABLE paper_future_positions(status TEXT,opened_at TEXT,closed_at TEXT);
        CREATE TABLE paper_family_lifecycle(family TEXT,lifecycle_id TEXT,state TEXT,updated_at TEXT);
        CREATE TABLE paper_family_lifecycle_events(family TEXT,lifecycle_id TEXT,from_state TEXT,to_state TEXT,occurred_at TEXT);
        CREATE TABLE trade_gate_evaluations(decision_key TEXT UNIQUE,evaluated_at TEXT,final_result TEXT,reason TEXT);
        CREATE TABLE paper_decisions(decision_key TEXT UNIQUE,source TEXT,action TEXT);
        CREATE INDEX idx_gate_hold_session ON trade_gate_evaluations(julianday(evaluated_at)) WHERE final_result IN ('HOLD','BLOCKED');
    ''')
    db.executemany('INSERT INTO paper_positions VALUES(?,?,?,?)', [('PRODUCTION_PAPER','OPEN',OLD,None)]*2+
                   [('PRODUCTION_PAPER','CLOSED',OLD,OLD)])
    db.execute('INSERT INTO paper_future_positions VALUES(?,?,?)',('ACTIVE',OLD,None))
    for id_,state in [('a','SUBSCRIBE_REQUESTED'),('b','REDEEM_REQUESTED'),('c','REDEEMED')]:
        db.execute('INSERT INTO paper_family_lifecycle VALUES(?,?,?,?)',('FCI',id_,state,OLD))
        db.execute('INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,?,?)',('FCI',id_,None,'SUBSCRIBE_REQUESTED',OLD))
        if id_!='a':db.execute('INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,?,?)',('FCI',id_,'SUBSCRIBE_REQUESTED',state,OLD))
    def gate(id_,reason=CODE,action='BUY',source='PRODUCTION_PAPER',result='BLOCKED',at=OLD):
        db.execute('INSERT INTO paper_decisions VALUES(?,?,?)',(str(id_),source,action))
        db.execute('INSERT INTO trade_gate_evaluations VALUES(?,?,?,?)',(str(id_),at,result,reason))
    for i in range(56):gate(i,CODE+('_BINDING' if i%2 else ''))
    gate(57,action='HOLD');gate(58,source='SHADOW');gate(59,result='OPENED_SIMULATED');gate(60,reason='EMERGENCY_POSITION_CAP')
    gate(61,at=(AT-timedelta(days=1)).isoformat());gate(62,at=(AT+timedelta(minutes=10)).isoformat())
    db.commit();db.execute('PRAGMA query_only=ON');writes=db.total_changes
    active=[object(),object()] # independently reconciled active FCI rows
    ref=witness(db,AT,2,active,ENV)
    assert ref==dict(state='OBSERVED',spot=2,futures=1,funds=2,total=5,cap=10,remaining=5,basis='DERIVED',
      soft_stop_pct='2.0',reference_risk_pct='0.200',authority='BINDING',sector_limit=2,day='2026-12-21',
      blocks={'SOBERANO_ARGENTINA':56},total_blocks=56),ref
    # Time advances without a business mutation: the bracket compares facts,
    # not timestamps. At the future gate's actual clock the facts DO change.
    assert witness(db,AT+timedelta(seconds=40),2,active,ENV)==ref
    assert witness(db,AT+timedelta(minutes=11),2,active,ENV)['total_blocks']==57
    assert db.total_changes==writes and db.execute('PRAGMA query_only').fetchone()==(1,)
    assert witness(db,AT,2,active,{**ENV,'PAPER_RISK_PER_TRADE':'invalid'})['state']=='NO_VERIFICADO'
    assert witness(db,AT,2,[],ENV)['state']=='NO_VERIFICADO'
    fields=[('Corte de consulta','21/12/2026 12:00:00 ART'),('Spot abiertas','2'),('Futuros activos','1'),
            ('FCI comprometidos o en tenencia/rescate','2'),('Posiciones registradas que ocupan cupo','5'),
            ('Tope técnico de emergencia configurado','10'),('Margen técnico respecto del inventario registrado','5')]
    text=('Derivado del freno diario blando y el riesgo por operación de referencia. Freno blando 2.0 %; riesgo de referencia 0.200 %. '
          'Todas las monedas y familias. No acredita capacidad financiera ni autorización de otra posición; la admisión transaccional revalida sus guardas.')
    sector=('Límite configurado SPOT: 2 posiciones por sector · Autoridad de la política: BINDING. '
            'Un sector puede bloquear una entrada aunque exista margen global. No acredita ocupación actual por sector. '
            'Fecha ART 2026-12-21 · hasta 21/12 12:00:00 ART · Decisiones BUY PAPER con último resultado registrado BLOCKED por límite de concentración: 56. '
            'SOBERANO ARGENTINA: 56. Fuente: trade_gate_evaluations vinculada a paper_decisions. '
            'No son posiciones simultáneas ni una prueba de aplicación histórica de la configuración actual.')
    before=(AT-timedelta(seconds=10)).isoformat(); after=(AT+timedelta(seconds=10)).isoformat()
    def compare(fs=fields,body=text,sec=sector,cut=AT.isoformat(),r=ref,lower=before,upper=after):
        return current_capacity_checks(fs,body,cut,sec,r,lower,upper)
    assert all(compare().values()),compare()
    for broken in (compare(fs=fields[:-1]+[(fields[-1][0],'6')]),compare(sec=sector.replace('SOBERANO ARGENTINA: 56','SOBERANO ARGENTINA: 55')),
                   compare(sec=sector.replace('Autoridad de la política: BINDING','Autoridad de la política: SHADOW')),
                   compare(cut=(AT-timedelta(minutes=1)).isoformat()),compare(cut=(AT+timedelta(minutes=1)).isoformat()),
                   compare(r={'state':'NO_VERIFICADO'}), compare(body=text.replace('No acredita','Acredita'))):
        assert not all(broken.values()),broken
    print('CURRENT_CAPACITY_WITNESS_FIXTURE PASS: current inventory, sector, clocks, contradictions, unchanged facts, query-only')

if __name__=='__main__':main()

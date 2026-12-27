"""Closing summary must preserve the financial snapshot without reloading report evidence."""
import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

import tempfile
import unittest
from pathlib import Path
from be_paper_engine import PaperStore
from bt_caucion_paper import record_sale
import bi_operational_services as svc

START = '2026-12-21T00:00:00-03:00'
END = '2026-12-22T00:00:00-03:00'
DAY = '2026-12-21'

class ClosingClock(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls.fromisoformat('2026-12-21T18:00:00-03:00')
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)

def add_decision(c, key, at):
    c.execute("""INSERT INTO paper_decisions
      (source,strategy_version,decision_key,decided_at,symbol,action,score,reason,features_json)
      VALUES('PRODUCTION_PAPER','test',?,?,'GGAL','HOLD','0','FIXTURE',?)""",
      (key,at,json.dumps({'evidence': 'a'*4096})))

def seed_store(tmp_path):
    db = PaperStore(str(tmp_path/'paper.db'))
    svc.init_schema(db)
    with db.connect() as c:
        for i, at in enumerate((
            '2026-12-21T02:59:59Z', '2026-12-21T03:00:00Z',
            '2026-12-21T00:00:00-03:00', '2026-12-21T15:00:00-03:00',
            '2026-12-22T02:59:59Z', '2026-12-22T03:00:00Z',
        )):
            add_decision(c, str(i), at)
        c.execute("""INSERT INTO trade_gate_evaluations
          (evaluated_at,decision_key,symbol,technical_gate,ai_gate,patrimonial_gate,final_result,reason,detail_json)
          VALUES(?,'gate-1','GGAL','PASS','PASS','PASS','HOLD','fixture','{"gate":true}')""",(START,))
        c.execute("""INSERT INTO financial_news(fetched_at,source,category,title,url)
          VALUES(?,'Fixture','Macro','Title','https://example.invalid/')""",(START,))
        for key,currency,net in [('win','ARS','90'),('loss','ARS','-30'),('usd','USD','5')]:
            opened='2026-12-21T10:00:00-03:00'
            closed='2026-12-21T11:00:00-03:00'
            price=Decimal('1000')+Decimal(net)
            c.execute("""INSERT INTO paper_positions
              (paper_id,source,strategy_version,symbol,asset_class,settlement,status,
               quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
               exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,currency,market)
              VALUES(?,'PRODUCTION_PAPER','fixture',?,'ACCIONES','CI','CLOSED',
               '1','1000','0','980','1040',?, ?,?,'0',?,?,'TEST','{}',?,'BYMA')""",
               (key,key,opened,closed,str(price),net,net,currency))
            for side,at,p in (('BUY_SIMULATED',opened,'1000'),('SELL_SIMULATED',closed,str(price))):
                c.execute('INSERT INTO paper_fills VALUES(NULL,?,?,?,?,?,?,?,?)',
                    (key,'PRODUCTION_PAPER',side,at,'1',p,'0','0'))
            record_sale(c,key,'CI',closed,price,currency)
    return db

def traced(store):
    queries=[]
    original=store.connect
    def connect():
        c=original()
        c.set_trace_callback(queries.append)
        return c
    return queries,connect

class ClosingSummaryProjection(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=seed_store(Path(directory.name))

    def test_summary_only_skips_bulk_payload_on_actual_send(self):
        store=self.store
        queries,connect=traced(store)
        with patch.object(store,'connect',side_effect=connect), patch.object(svc,'datetime',ClosingClock), patch.object(svc,'iol_primary_enabled',return_value=True):
            assert svc.send_closing_summary(store)=='EN_COLA'
            assert svc.send_closing_summary(store)=='PENDING'
        assert not any('SELECT * FROM paper_decisions' in q for q in queries), queries
        assert not any('SELECT * FROM trade_gate_evaluations' in q or 'SELECT * FROM financial_news' in q for q in queries)
        assert any('SELECT COUNT(*) FROM paper_decisions' in q for q in queries)
        with store.connect() as c:
            rows=c.execute("SELECT body,kind FROM paper_notification_outbox WHERE event_key=?",('TELEGRAM_CLOSE_'+DAY,)).fetchall()
        assert len(rows)==1
        assert rows[0]['kind']=='CLOSING_SUMMARY'
        body=rows[0]['body']
        assert body==("📊 POROTA — CIERRE SIMULACIÓN PRODUCTIVA\n"
                      "Fecha: 2026-12-21\nOperaciones cerradas: 3\n"
                      "Win rate: 66.7%\nPnL paper neto ARS: $ 60.00\n"
                      "Por moneda/plaza: {\"ARS\": \"60\", \"USD\": \"5\"}\n"
                      "Cauciones vencidas: 0\nDecisiones evaluadas: 4\n"
                      "Histórico EOD IOL REST: consolidación local de velas muestreadas después del cierre.\n"
                      "Órdenes reales: NO_VERIFICADO\nDashboard: disponible 24x7. Informe diario: menú Reportes.")

    def test_period_projection_preserves_all_financial_fields_and_full_evidence(self):
        store=self.store
        full=svc._period_data(store,START,END)
        summary=svc._period_data(store,START,END,summary_only=True)
        assert summary['decision_count']==len(full['decisions'])==4
        assert {k:v for k,v in full.items() if k not in ('decisions','news','gates')}=={k:v for k,v in summary.items() if k!='decision_count'}
        assert len(full['decisions'][0]['features_json'])>4096
        assert len(full['gates'])==len(full['news'])==1
        story=svc._report_story('Fixture',DAY,full)
        assert len(story['secuencia_de_portones'])==1
        assert len(story['noticias_relevantes'])==1
        assert len(story['decisiones'])==4
        with store.connect() as c:
            add_decision(c,'new','2026-12-21T12:00:00-03:00')
        assert svc._period_data(store,START,END,summary_only=True)['decision_count']==5

    def test_financial_invariant_failure_still_prevents_summary(self):
        store=self.store
        with store.connect() as c:
            c.execute("DELETE FROM paper_fills WHERE paper_id='loss' AND side='SELL_SIMULATED'")
        with self.assertRaises(ValueError):
            svc._period_data(store,START,END)
        with patch.object(svc,'datetime',ClosingClock):
            with self.assertRaises(ValueError):
                svc.send_closing_summary(store)
        with store.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM paper_notification_outbox').fetchone()[0]==0


if __name__=="__main__":unittest.main()

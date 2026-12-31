"""Fail closed on invalid spot cardinalities before hydrating the entire history."""
import sqlite3
import unittest
import cd_spot_ledger as ledger

START = '2026-12-28T11:00:00-03:00'
END = '2026-12-28T12:00:00-03:00'
AFTER = '2026-12-28T13:00:00-03:00'
ID = 'PAPER-FIXTURE'
SOURCE = 'PRODUCTION_PAPER'

class SpotCardinalityBounds(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(':memory:')
        self.addCleanup(self.c.close)
        self.p = dict(paper_id=ID, source=SOURCE, symbol='FIXTURE',
                      asset_class='ACCIONES', currency='ARS', quantity='2',
                      entry_price='10', entry_cost='1', features_json='{}',
                      opened_at=START, status='OPEN', closed_at=None, close_reason=None,
                      exit_price=None, exit_cost=None, gross_pnl=None, net_pnl=None,
                      settlement='INMEDIATA')
        self.c.executescript("""
          CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,source TEXT,side TEXT,quantity TEXT,price TEXT,costs TEXT,filled_at TEXT);
          CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,entry_cost TEXT,gross_pnl TEXT,net_pnl TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT,reason TEXT);
          CREATE TABLE paper_admin_cancellations(paper_id TEXT PRIMARY KEY,cancelled_at TEXT,authority TEXT,original_quantity TEXT,original_entry_price TEXT,original_entry_cost TEXT,reason TEXT);
          CREATE TABLE paper_sale_receivables(paper_id TEXT);
          CREATE TABLE paper_learning_samples(paper_id TEXT,label_timestamp TEXT);
          CREATE TABLE paper_exit_intents(paper_id TEXT,state TEXT,cause TEXT);
          CREATE TABLE paper_events(paper_id TEXT,event_type TEXT,detail TEXT);
        """)
        columns = ','.join(self.p)
        self.c.execute(f"CREATE TABLE paper_positions ({','.join(k+' TEXT' for k in self.p)})")
        self.c.execute(f"INSERT INTO paper_positions ({columns}) VALUES ({','.join('?' for _ in self.p)})",tuple(self.p.values()))
        self.c.execute("INSERT INTO paper_exit_intents VALUES (?,?,?)",(ID,'EXIT_PENDING_MARKET_CLOSED','EOD_PAPER'))
        self.count = {'fills':0,'detail':0}
        self.c.row_factory = self.row
    def row(self, cursor, row):
        names = tuple(x[0] for x in cursor.description)
        if names == ('id','paper_id','source','side','quantity','price','costs','filled_at'):
            self.count['fills'] += 1
        if names == ('detail',):
            self.count['detail'] += 1
        return sqlite3.Row(cursor,row)
    def buys(self, n):
        self.c.executemany('INSERT INTO paper_fills(paper_id,source,side,quantity,price,costs,filled_at) VALUES (?,?,?,?,?,?,?)',
                           [(ID,SOURCE,'BUY_SIMULATED','2','10','1',START)]*n)
    def sells(self,n, qty='2', price='20',fee='1'):
        self.c.executemany('INSERT INTO paper_fills(paper_id,source,side,quantity,price,costs,filled_at) VALUES (?,?,?,?,?,?,?)',
                           [(ID,SOURCE,'SELL_SIMULATED',qty,price,fee,END)]*n)
    def cancelled(self, events):
        p=dict(self.p,status='CANCELLED_ADMIN',closed_at=END,close_reason=ledger.ADMIN_CANCEL_REASON)
        self.c.execute('INSERT INTO paper_admin_cancellations VALUES (?,?,?,?,?,?,?)',
                       (ID,END,ledger.ADMIN_CANCEL_AUTHORITY,'2','10','1',ledger.ADMIN_CANCEL_REASON))
        self.c.execute("UPDATE paper_exit_intents SET state='CANCELLED_ADMIN'")
        self.c.executemany('INSERT INTO paper_events VALUES (?,?,?)',
                           [(ID,'PAPER_ADMIN_CANCELLED_NO_MARKET',ledger.ADMIN_CANCEL_AUTHORITY)]*events)
        return p
    def closed(self):
        return dict(self.p,status='CLOSED',closed_at=END,exit_price='20',exit_cost='1',
                    gross_pnl='20',net_pnl='18')
    def allocated(self, n=1):
        self.sells(n,qty='1')
        ids=[r[0] for r in self.c.execute("SELECT id FROM paper_fills WHERE side='SELL_SIMULATED' ORDER BY id")]
        self.c.execute('INSERT INTO paper_spot_sales VALUES (?,?,?,?,?,?,?,?,?)',
                       (ids[0],ID,'0.50','10','8.50','19',END,'FIXTURE','TEST'))
    def test_plan_rejects_many_buys_with_two_rows(self):
        self.buys(128)
        with self.assertRaisesRegex(ValueError,'compra original íntegra'):
            ledger.plan_open_paper_admin_cancel(self.c,ID,END)
        self.assertEqual(self.count['fills'],2)
    def test_cancelled_read_rejects_many_buys_with_two_rows(self):
        self.buys(128)
        p=self.cancelled(1)
        with self.assertRaisesRegex(ValueError,'venta o compra no conciliada'):
            ledger.partition(self.c,p,AFTER)
        self.assertEqual(self.count['fills'],2)
    def test_cancelled_read_rejects_many_events_with_two_rows(self):
        self.buys(1)
        p=self.cancelled(128)
        with self.assertRaisesRegex(ValueError,'sin evento auditable'):
            ledger.partition(self.c,p,AFTER)
        self.assertEqual(self.count['detail'],2)
    def test_simple_close_rejects_many_sells_with_two_rows(self):
        self.sells(128)
        with self.assertRaisesRegex(ValueError,'Ventas sin asignación'):
            ledger.partition(self.c,self.closed(),AFTER)
        self.assertEqual(self.count['fills'],2)
    def test_allocated_sale_rejects_late_extra_fills(self):
        self.allocated(128)
        with self.assertRaisesRegex(ValueError,'Ventas sin asignación'):
            ledger.partition(self.c,self.p,AFTER)
        self.assertEqual(self.count['fills'],2)
    def test_positive_plan_and_cancelled_read_preserve_economics(self):
        self.buys(1)
        self.assertEqual(ledger.plan_open_paper_admin_cancel(self.c,ID,END)['paper_id'],ID)
        p=self.cancelled(1)
        opened, realized=ledger.partition(self.c,p,START)
        self.assertEqual(opened['status'],'OPEN')
        self.assertEqual(realized,[])
        self.assertEqual(ledger.partition(self.c,p,AFTER),(None,[]))
    def test_positive_simple_close_economics(self):
        self.sells(1)
        p=self.closed()
        self.assertEqual(ledger.partition(self.c,p,AFTER),(None,[p]))
        rem,real=ledger.partition(self.c,p,START)
        self.assertEqual(rem['quantity'],'2')
        self.assertEqual(rem['status'],'OPEN')
        self.assertEqual(real,[])
    def test_positive_three_allocated_sales_are_not_truncated(self):
        p=dict(self.p,quantity='4',entry_cost='2')
        self.sells(3,qty='1')
        ids=[r[0] for r in self.c.execute("SELECT id FROM paper_fills ORDER BY id")]
        self.c.executemany('INSERT INTO paper_spot_sales VALUES (?,?,?,?,?,?,?,?,?)',
                           [(i,ID,'0.50','10','8.50','19',END,'FIXTURE','TEST') for i in ids])
        rem,real=ledger.partition(self.c,p,AFTER)
        self.assertEqual(rem['quantity'],'1')
        self.assertEqual(rem['entry_cost'],'0.50')
        self.assertEqual([r['sale_fill_id'] for r in real],ids)
        self.assertEqual(self.count['fills'],3)

    def test_positive_one_allocated_sale(self):
        self.allocated()
        rem,real=ledger.partition(self.c,self.p,AFTER)
        self.assertEqual(rem['quantity'],'1')
        self.assertEqual(rem['entry_cost'],'0.50')
        self.assertEqual(real[0]['net_pnl'],'8.50')

if __name__ == '__main__':
    unittest.main()

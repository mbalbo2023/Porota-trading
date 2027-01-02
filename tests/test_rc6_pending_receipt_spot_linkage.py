"""A spot row is a replacement receipt only if linked to its exact SELL."""
import os
import unittest
from contextlib import closing
from unittest.mock import patch

import ak_byma_calendar as calendar
from cr_pending_settlement_diagnostics_hf6 import classify_receivable, receipt_page
from rc6_trader_dashboard.primitives import utc_clock
from test_rc6_a703_byma_special_t1_settlement import _sale_db, TRADED

class FixtureStore:
    """Actual SQLite query, synthetic fixture, same exact dashboard UTC clock."""
    def __init__(self, db):
        self.db=db
        self.errors=[]
        self.db.create_function("utc_clock",1,utc_clock,deterministic=True)
    def columns(self, table):
        return {row[1] for row in self.db.execute(f'PRAGMA table_info("{table}")')}
    def query(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql,params)]

def page(db, offset=0):
    return receipt_page(FixtureStore(db),currency='USD_CCL',
        start='2026-11-05T00:00:00-03:00',end='2026-11-06T00:00:00-03:00',
        cut='2026-11-05T20:00:00-03:00',offset=offset,limit=1)

def spot_row(db, fill_id):
    db.execute("INSERT INTO paper_spot_sales VALUES(?,?,?,?,?,?,?,?,?)",
        (fill_id,'PAPER-SYNTHETIC','0','10','10','110',None,'PENDING_CONFIRMATION','TEST'))

class PendingReceiptSpotLinkage(unittest.TestCase):
    def test_orphan_buy_cross_position_and_partial_schema_do_not_hide_legacy(self):
        for issue in ('orphan','buy','cross_position','partial_schema'):
            with self.subTest(issue=issue):
                with closing(_sale_db(partial=False,family='BONOS',currency='USD_CCL')) as db:
                    db.execute('PRAGMA query_only=OFF')
                    if issue=='partial_schema':
                        db.executescript("DROP TABLE paper_spot_sales; CREATE TABLE paper_spot_sales(paper_id TEXT);"
                                         "INSERT INTO paper_spot_sales VALUES('PAPER-SYNTHETIC')")
                    elif issue=='cross_position':
                        db.execute("INSERT INTO paper_fills VALUES (3,'OTHER','PRODUCTION_PAPER','SELL_SIMULATED','1','110','0',?)",(TRADED,))
                        spot_row(db,3)
                    else:
                        spot_row(db,3 if issue=='orphan' else 1)
                    db.commit()
                    db.execute('PRAGMA query_only=ON')
                    rows,total=page(db)
                    self.assertEqual(total,1)
                    self.assertEqual(len(rows),1)
                    self.assertEqual(rows[0]['origin'],'PAPER_SALE_RECEIVABLE')
                    self.assertEqual(rows[0]['reference'],'FILL:2')
                    self.assertEqual(rows[0]['net_proceeds'],'110')
                    self.assertNotIn(rows[0]['state'],('AVAILABLE_NOW','AVAILABLE_AFTER_FULL_SETTLEMENT_DATE'))

    def test_linked_spot_sell_replaces_legacy_without_duplicate(self):
        with closing(_sale_db(partial=False,family='BONOS',currency='USD_CCL')) as db:
            db.execute('PRAGMA query_only=OFF')
            spot_row(db,2)
            db.commit()
            db.execute('PRAGMA query_only=ON')
            rows,total=page(db)
            self.assertEqual(total,1)
            self.assertEqual(rows[0]['origin'],'PAPER_SPOT_SALES')
            self.assertEqual(page(db,offset=1),([],1))

    def test_absent_spot_and_linked_native_behavior_unchanged(self):
        for partial in (False,True):
            with self.subTest(partial=partial):
                with closing(_sale_db(partial=partial,family='BONOS',currency='USD_CCL')) as db:
                    db.execute('PRAGMA query_only=OFF')
                    db.executescript("""CREATE TABLE paper_fi_native_sales (
                      fill_id INTEGER,paper_id TEXT,net_proceeds TEXT,available_at TEXT,
                      applied_at TEXT,settlement_basis TEXT);
                      INSERT INTO paper_fi_native_sales VALUES
                        (1,'PAPER-SYNTHETIC','999',NULL,NULL,NULL),
                        (3,'PAPER-SYNTHETIC','999',NULL,NULL,NULL),
                        (2,'OTHER','999',NULL,NULL,NULL);""")
                    db.commit()
                    db.execute('PRAGMA query_only=ON')
                    rows,total=page(db)
                    self.assertEqual(total,1)
                    self.assertEqual(rows[0]['origin'],'PAPER_SPOT_SALES' if partial else 'PAPER_SALE_RECEIVABLE')
                    self.assertEqual(rows[0]['net_proceeds'],'110')

    def test_calendar_unverified_2027_cannot_release_t1_receivable(self):
        # Keep the unaudited-year scenario synthetic even after a legitimate
        # authoritative 2027 calendar is shipped.
        with patch.dict(os.environ,{'PAPER_T1_FULL_DATE_RELEASE':'true'}), \
                patch.object(calendar,'ANIOS_AUDITADOS',frozenset({2026})):
            for traded_at in ('2026-12-30T16:00:00-03:00','2027-01-04T16:00:00-03:00'):
                with self.subTest(traded_at=traded_at):
                    row=classify_receivable(dict(asset_class='BONOS',market='BYMA',currency='ARS',
                        settlement='A-24HS',closed_at=traded_at,net_proceeds='110',available_at=None,
                        basis='PENDING_CONFIRMATION'),'2027-01-05T20:00:00-03:00')
                    self.assertEqual(row['state'],'PENDING_CONFIRMATION')
                    self.assertIsNone(row['paper_available_at'])
                    self.assertIsNone(row['expected_business_date'])
                    self.assertIsNone(row['modeled_available_at'])
            # A source-known 2026 date still releases at its conservative boundary.
            old=classify_receivable(dict(asset_class='BONOS',market='BYMA',currency='ARS',
                  settlement='A-24HS',closed_at='2026-12-29T16:00:00-03:00',net_proceeds='110',
                  available_at=None,basis='PENDING_CONFIRMATION'),'2027-01-05T20:00:00-03:00')
            self.assertEqual(old['expected_business_date'],'2026-12-30')
            self.assertEqual(old['state'],'AVAILABLE_AFTER_FULL_SETTLEMENT_DATE')

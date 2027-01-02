from decimal import Decimal as D
import sqlite3
import unittest
from rc6_risk_capital_at import capital_at, locked_limits
from bs_instrument_contracts import register_exact_time_sql

AT = '2026-12-30T12:00:00-03:00'
DAY = '2026-12-30'

class CausalCapital(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        register_exact_time_sql(self.db)
        self.db.executescript('''
        CREATE TABLE paper_daily_risk(day TEXT,currency TEXT,evaluated_at TEXT,state TEXT,last_equity TEXT, PRIMARY KEY(day,currency));
        CREATE TABLE paper_equity_by_currency(id INTEGER PRIMARY KEY,currency TEXT,measured_at TEXT,equity TEXT);
        CREATE TABLE paper_equity_reconciliation(currency TEXT PRIMARY KEY,equity_id INTEGER,futures_unrealized_pnl TEXT);
        CREATE TABLE paper_valuation_quality(currency TEXT PRIMARY KEY,measured_at TEXT,state TEXT,stale_positions INTEGER);
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,currency TEXT);
        CREATE TABLE paper_fills(paper_id TEXT);
        CREATE TABLE paper_position_marks(paper_id TEXT PRIMARY KEY);
        CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,family TEXT,currency TEXT);
        CREATE TABLE paper_family_lifecycle_events(lifecycle_id TEXT,family TEXT);
        CREATE TABLE paper_future_positions(lifecycle_id TEXT PRIMARY KEY,currency TEXT);
        CREATE TABLE paper_future_marks(lifecycle_id TEXT);
        CREATE TABLE paper_cauciones(currency TEXT);
        ''')

    def valuation(self,id,stamp,amount,*,state='CURRENT',stale=0,currency='ARS'):
        self.db.execute('INSERT INTO paper_equity_by_currency VALUES(?,?,?,?)',(id,currency,stamp,amount))
        self.db.execute('INSERT OR REPLACE INTO paper_equity_reconciliation VALUES(?,?,?)',(currency,id,'0'))
        self.db.execute('INSERT OR REPLACE INTO paper_valuation_quality VALUES(?,?,?,?)',(currency,stamp,state,stale))

    def daily(self,stamp,amount,state='READY',currency='ARS'):
        self.db.execute('INSERT OR REPLACE INTO paper_daily_risk VALUES(?,?,?,?,?)',(DAY,currency,stamp,state,amount))

    def cap(self,*,locked=False,configured=True,currency='ARS'):
        return capital_at(self.db,currency,'1000000',AT,daily_configured=configured,locked=locked)

    def test_future_valuation_never_grants_preview_risk(self):
        self.valuation(1,'2026-12-30T11:59:59-03:00','500000')
        self.assertEqual(self.cap()[0],D('500000'))
        self.valuation(2,'2026-12-30T12:00:01-03:00','999999')
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_VALUATION_CUT_MISMATCH'))
        self.daily('2026-12-30T15:00:00+00:00','500000')
        self.assertEqual(self.cap(locked=True),(D('500000'),'EXACT_DAILY_EQUITY_CAPPED_AT_INITIAL'))

    def test_noncurrent_quality_cannot_authorize_size(self):
        for n,(state,stale) in enumerate([('STALE_MARKS',0),('CURRENT',1),('UNKNOWN',0)],1):
            with self.subTest(state=state,stale=stale):
                self.valuation(n,AT,'500000',state=state,stale=stale)
                self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_VALUATION_UNQUALIFIED'))

    def test_unreconciled_and_wrong_currency_are_not_used(self):
        self.valuation(1,AT,'500000',currency='USD')
        self.assertEqual(self.cap(),(D('1000000'),'INITIAL_NO_EQUITY_SNAPSHOT'))
        self.db.execute('INSERT INTO paper_equity_by_currency VALUES(2,?,?,?)',('ARS',AT,'999999'))
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_VALUATION_UNQUALIFIED'))

    def test_locked_caps_never_accept_other_cut(self):
        for stamp,expected in [('2026-12-30T15:00:00.000001+00:00','RISK_CAPITAL_DAILY_FUTURE'),('2026-12-30T14:59:59.999999+00:00','RISK_CAPITAL_DAILY_CUT_MISMATCH')]:
            with self.subTest(stamp=stamp):
                self.daily(stamp,'900000')
                self.assertEqual(self.cap(locked=True),(D(0),expected))

    def test_bad_daily_state_denies_even_with_other_valid_valuation(self):
        self.valuation(1,AT,'999999')
        for state,amount in [('STALE_MARKS','500000'),('LATCHED','500000'),('READY',None)]:
            with self.subTest(state=state,amount=amount):
                self.daily(AT,amount,state)
                self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_DAILY_NOT_READY'))
                self.assertEqual(self.cap(locked=True),(D(0),'RISK_CAPITAL_DAILY_NOT_READY'))

    def test_locked_requires_transaction_valuation_and_does_not_raise_cap(self):
        self.assertEqual(self.cap(locked=True),(D(0),'RISK_CAPITAL_LOCKED_DAILY_REQUIRED'))
        self.daily(AT,'2000000')
        self.assertEqual(self.cap(locked=True)[0],D('1000000'))
        self.db.commit()
        self.assertEqual(self.cap(locked=True),(D(0),'RISK_CAPITAL_LOCKED_DAILY_REQUIRED'))
        self.db.execute('BEGIN')
        self.assertEqual(self.cap(locked=True,configured=False),(D(0),'RISK_CAPITAL_LOCKED_DAILY_REQUIRED'))
        self.assertEqual(self.cap(locked=True,currency='USD'),(D(0),'RISK_CAPITAL_DAILY_CUT_MISMATCH'))

    def test_older_ready_without_valuation_cannot_fallback_to_initial(self):
        self.daily('2026-12-30T14:59:59+00:00','500000')
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_DAILY_CUT_MISMATCH'))

    def test_cold_preview_initial_only_for_empty_currency_ledger(self):
        self.db.execute("INSERT INTO paper_positions VALUES('PAPER-USD','USD')")
        self.assertEqual(self.cap(),(D('1000000'),'INITIAL_NO_EQUITY_SNAPSHOT'))
        self.db.execute("INSERT INTO paper_family_lifecycle VALUES('F1','FCI','ARS')")
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_orphan_spot_mark_cannot_authorize_cold_preview(self):
        self.db.execute("INSERT INTO paper_position_marks VALUES('missing')")
        for currency in ('ARS', 'USD'):
            with self.subTest(currency=currency):
                self.assertEqual(self.cap(currency=currency),
                                 (D(0), 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_spot_mark_with_known_other_currency_parent_allows_empty_preview(self):
        self.db.execute("INSERT INTO paper_positions VALUES('usd','USD')")
        self.db.execute("INSERT INTO paper_position_marks VALUES('usd')")
        self.assertEqual(self.cap(), (D('1000000'), 'INITIAL_NO_EQUITY_SNAPSHOT'))
        self.assertEqual(self.cap(currency='USD'),
                         (D(0), 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_orphan_valuation_quality_is_not_empty_ledger(self):
        self.db.execute("INSERT INTO paper_valuation_quality VALUES('USD',?,'CURRENT',0)", (AT,))
        self.assertEqual(self.cap(), (D('1000000'), 'INITIAL_NO_EQUITY_SNAPSHOT'))
        self.assertEqual(self.cap(currency='USD'),
                         (D(0), 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_orphan_reconciliation_is_not_empty_ledger(self):
        self.db.execute("INSERT INTO paper_equity_reconciliation VALUES('ARS',99,'0')")
        self.assertEqual(self.cap(),
                         (D(0), 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))
        self.assertEqual(self.cap(currency='USD'),
                         (D('1000000'), 'INITIAL_NO_EQUITY_SNAPSHOT'))

    def test_out_of_order_and_contradictory_equal_clock_rejected(self):
        self.valuation(1,'2026-12-30T11:59:59-03:00','500000')
        self.valuation(2,'2026-12-30T11:59:58-03:00','999999')
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_VALUATION_ORDER_AMBIGUOUS'))
        self.valuation(3,'2026-12-30T14:59:59+00:00','999999')
        self.assertEqual(self.cap(),(D(0),'RISK_CAPITAL_VALUATION_ORDER_AMBIGUOUS'))

    def test_drawdown_rechecks_trade_and_position_without_resizing(self):
        def outcome(balance,risk,notional):
            return locked_limits(D(balance),candidate_risk=D(risk),candidate_notional=D(notional),risk_pct=D('.002'),max_position_pct=D('.10'))
        self.assertEqual(outcome('1000000','1500','80000'),'')
        self.assertEqual(outcome('500000','1500','80000'),'RISK_CAPITAL_LOCKED_TRADE_CAP')
        self.assertEqual(outcome('500000','900','80000'),'RISK_CAPITAL_LOCKED_POSITION_CAP')
        self.assertEqual(outcome('500000','1000','50000'),'')
        self.assertEqual(outcome('0','1','1'),'RISK_CAPITAL_LOCKED_UNAVAILABLE')

class BrokerLockedCut(unittest.TestCase):
    def test_stable_ledger_allows_only_simulated_option_fill(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tests.test_rc6_option_paper_execution import broker, option_quote
        with TemporaryDirectory() as td:
            b=broker(Path(td)); features={}
            opened,reason,pid=b._open(option_quote(),D('0.9'),features)
            self.assertTrue(opened,reason)
            self.assertEqual(features['risk_capital_locked_source'],'EXACT_DAILY_EQUITY_CAPPED_AT_INITIAL')
            with b.store.connect() as c:
                self.assertEqual([r[0] for r in c.execute('SELECT side FROM paper_fills WHERE paper_id=?',(pid,))],['BUY_SIMULATED'])

    def test_final_lock_drawdown_blocks_original_size_without_fill(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tests.test_rc6_option_paper_execution import broker, option_quote
        import dh_paper_dynamic_risk_gate_hf6 as risk
        with TemporaryDirectory() as td:
            b=broker(Path(td)); features={}; original=risk.portfolio_capacity; locks=[]
            def lower_verified_capital(*args,**kwargs):
                result=original(*args,**kwargs)
                c=kwargs.get('connection')
                if c is not None and kwargs.get('candidate_risk',D(0))>0:
                    # Synthetic interleaving: replace the locked valuation
                    # with a lower, same-cut amount. No real market action.
                    self.assertTrue(c.in_transaction)
                    c.execute("UPDATE paper_daily_risk SET last_equity='500000' WHERE currency='ARS'")
                    locks.append(True)
                return result
            with patch.object(risk,'portfolio_capacity',lower_verified_capital):
                opened,reason,pid=b._open(option_quote(),D('0.9'),features)
            self.assertEqual(locks,[True]);self.assertFalse(opened);self.assertIsNone(pid)
            self.assertEqual(reason,'RISK_CAPITAL_LOCKED_TRADE_CAP')
            self.assertEqual(features['risk_capital_locked'],'500000')
            with b.store.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM paper_fills').fetchone()[0],0)


class BrokerColdLedger(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from be_paper_engine import PaperBroker, PaperStore
        tmp = TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.b = PaperBroker(PaperStore(str(Path(tmp.name) / 'cold.db')), daily_loss_pct=None)
        self.db = self.b.store.connect(); self.addCleanup(self.db.close)
        # Deliberately model a corrupt/restored ledger in this disposable
        # fixture only. Production FK/transaction policy is untouched.
        self.db.execute('PRAGMA foreign_keys=OFF')
        self.assertEqual(self.db.execute('PRAGMA foreign_keys').fetchone()[0], 0)
        self.assertEqual(self.cap(), (D('1000000'), 'INITIAL_NO_EQUITY_SNAPSHOT'))

    def cap(self, currency='ARS'):
        return capital_at(self.db, currency, '1000000', AT, daily_configured=False)

    def check_held(self):
        self.assertEqual(self.cap(), (D(0), 'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))
        self.assertEqual(self.db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM paper_fills').fetchone()[0], 0)

    def test_native_orphan_future_is_not_an_empty_currency_ledger(self):
        self.db.execute("""INSERT INTO paper_future_positions
            (lifecycle_id,symbol,currency,market,settlement,side,quantity,cash_multiplier,
             entry_price,settlement_base_price,last_mark_price,margin_reserved,entry_cost,
             exit_cost,variation_realized,unrealized_pnl,opened_at,expires_at,status,metadata_json)
            VALUES('orphan','DLR/DEC26','ARS','A3','FUTURE','LONG','1','1000',
             '1500','1500','1500','1500000','0','0','0','0',?,?,'ACTIVE','{}')""", (AT,AT))
        self.check_held()
        # The orphan position still carries an explicit known currency.
        self.assertEqual(self.cap('USD'), (D('1000000'), 'INITIAL_NO_EQUITY_SNAPSHOT'))

    def test_native_orphan_family_event_denies_unknown_currency(self):
        self.db.execute("""INSERT INTO paper_family_lifecycle_events
            VALUES('event','missing','FCI',NULL,'SUBSCRIBE_REQUESTED','-1000',?,'{}')""", (AT,))
        self.check_held()
        self.assertEqual(self.cap('USD'),(D(0),'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_native_family_event_identity_conflict_denies_unknown_currency(self):
        self.db.execute("""INSERT INTO paper_family_lifecycle
            VALUES('parent','FUTUROS','DLR/DEC26','USD','OPEN',?,'0','{}')""", (AT,))
        self.assertEqual(self.cap(),(D('1000000'),'INITIAL_NO_EQUITY_SNAPSHOT'))
        self.db.execute("""INSERT INTO paper_family_lifecycle_events
            VALUES('event','parent','FCI',NULL,'SUBSCRIBE_REQUESTED','-1000',?,'{}')""", (AT,))
        self.check_held()

    def test_native_orphan_future_mark_denies_unknown_currency(self):
        self.db.execute("""INSERT INTO paper_future_marks
            VALUES('mark','missing','1500',?,?,0,'0','{}')""", (AT,AT))
        self.check_held()


    def test_native_orphan_spot_mark_denies_unknown_currency(self):
        self.db.execute("INSERT INTO paper_position_marks VALUES('missing','100',?,?)", (AT, AT))
        self.check_held()
        self.assertEqual(self.cap('USD'),(D(0),'RISK_CAPITAL_HISTORY_WITHOUT_VALUATION'))

    def test_native_orphan_quality_cannot_authorize_initial_capital(self):
        self.db.execute("INSERT INTO paper_valuation_quality VALUES('ARS',?,'CURRENT',0)", (AT,))
        self.check_held()
        self.assertEqual(self.cap('USD'),(D('1000000'),'INITIAL_NO_EQUITY_SNAPSHOT'))

    def test_native_orphan_reconciliation_cannot_authorize_initial_capital(self):
        self.db.execute("INSERT INTO paper_equity_reconciliation VALUES('ARS',999,'0')")
        self.check_held()
        self.assertEqual(self.cap('USD'),(D('1000000'),'INITIAL_NO_EQUITY_SNAPSHOT'))

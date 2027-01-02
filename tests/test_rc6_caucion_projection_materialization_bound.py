"""Do not materialize caucion rows before the existing canonical ledger guard."""
import hashlib
import json
import sqlite3
import unittest
from dataclasses import asdict
from decimal import Decimal

from bt_caucion_paper import CaucionBook, CaucionOffer
from scripts.rc6_caucion_fee_restatement_apply import MAX_POSITION_ROWS, MAX_TERMS_BYTES


class CaucionProjectionMaterialization(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        # Exact relevant table DDL from bt_caucion_paper.init_schema. No other
        # tables needed for nonlegacy or early-rejected fixtures.
        self.db.execute('''CREATE TABLE IF NOT EXISTS paper_cauciones(
          paper_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
          request_fingerprint TEXT NOT NULL, source TEXT NOT NULL,
          instrument_id TEXT NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL,
          principal TEXT NOT NULL, annual_rate_fraction TEXT NOT NULL,
          interest_days INTEGER NOT NULL, day_count_basis INTEGER NOT NULL,
          gross_interest TEXT NOT NULL, total_fees TEXT NOT NULL,
          fee_payment TEXT NOT NULL, opened_at TEXT NOT NULL, maturity_at TEXT NOT NULL,
          settled_at TEXT, terms_json TEXT NOT NULL)''')
        self.book = CaucionBook(None)
        self.delivered = {'positions': 0, 'terms': 0}

        def count(cursor, values):
            columns = tuple(x[0] for x in cursor.description)
            if 'request_fingerprint' in columns:
                self.delivered['positions'] += 1
            elif columns == ('terms_json',):
                self.delivered['terms'] += 1
            return sqlite3.Row(cursor, values)
        self.db.row_factory = count

    def insert(self, i, terms='{}', source='PRODUCTION_PAPER', fingerprint='unsupported'):
        self.db.execute('INSERT INTO paper_cauciones VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (f'PAPER-CAUCION-{i}', f'request-{i}', fingerprint, source,
                         'CAUCION-1', 'ARS', 'OPEN', '1000', '0.365', 7, 365,
                         '7.00', '0.10', 'MATURITY', '2026-12-30T13:00:00-03:00',
                         '2027-01-06T13:00:00-03:00', None, terms))

    def test_overbound_is_rejected_before_full_rows_reach_python(self):
        n = MAX_POSITION_ROWS + 257
        with self.db:
            for i in range(n): self.insert(i, source='x'*1024)
        with self.assertRaisesRegex(ValueError, 'CAUCION_RESTATEMENT_INVALID: UNBOUNDED_LEDGER'):
            self.book.positions(connection=self.db)
        self.assertEqual(self.delivered, {'positions': 0, 'terms': MAX_POSITION_ROWS+1})
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM paper_cauciones').fetchone()[0], n)

    def test_terms_rejected_before_full_rows_and_caller_transaction_preserved(self):
        with self.db: self.insert(1, terms='x'*(MAX_TERMS_BYTES+1))
        self.db.execute('BEGIN')
        with self.assertRaisesRegex(ValueError, 'CAUCION_RESTATEMENT_INVALID: TERMS_INVALID'):
            self.book.positions(connection=self.db)
        self.assertEqual(self.delivered, {'positions': 0, 'terms': 1})
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()

    def test_valid_current_fee_row_and_same_cut_valuation(self):
        offer = CaucionOffer('CAUCION-1', 'ARS', Decimal('0.365'), '2026-12-30',
                              '2027-01-06T13:00:00-03:00', '2026-12-30T13:00:00-03:00',
                              Decimal('1000'), Decimal('1'), Decimal('1'), 365,
                              'MATURITY', 'SYNTHETIC_TEST', quoted_total_fees=Decimal('0.10'),
                              fee_quote_principal=Decimal('1000'))
        raw = asdict(offer)
        raw.pop('paper_model_evidence')
        terms = json.dumps(raw, sort_keys=True, default=str)
        digest = hashlib.sha256((terms+'|1000').encode()).hexdigest()
        with self.db: self.insert(1, terms=terms, fingerprint=digest)
        rows = self.book.positions(connection=self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['paper_id'], 'PAPER-CAUCION-1')
        self.assertEqual(rows[0]['fee_evidence_scope'], 'BOOKED_PAPER_CONTRACT')
        self.assertFalse(self.db.in_transaction)
        self.db.execute('BEGIN')
        combined = self.book.cash_and_valuation_by_currency(('ARS',), '2026-12-30T13:00:00-03:00', connection=self.db)
        self.assertEqual(combined['ARS'][0], Decimal('-1000'))
        self.assertEqual(combined['ARS'][1]['principal'], Decimal('1000'))
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()


if __name__ == '__main__':
    unittest.main()

"""The planned ledger may persist only a validated terminal transition."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rc6_paper_selector_schedule import Ledger, planned_attempt_status, planned_session_seal


class PlannedTerminalAtomicValidation(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'paper-operational-selection'
        self.root.mkdir(mode=0o700)
        self.session = '2026-12-30'
        self.source = 'a' * 64
        self.env = patch.dict(os.environ, {'POROTA_BUILD_SHA': 'b' * 40,
                                          'POROTA_CANDIDATE_TREE_SHA': 'c' * 40})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _failed_transition(self, make_attempt, reason, error):
        with Ledger(self.root, self.session, self.source) as ledger:
            attempt = ledger.begin('2026-12-30T13:00:00-03:00')
            with self.assertRaisesRegex(ValueError, error):
                ledger.fail(make_attempt(attempt), reason)
        # Public reader on a separately opened SQLite connection must still see
        # the durable original STARTED marker, not a committed invalid row.
        observed = planned_attempt_status(self.root, self.session, 1,
                                          expected_source_identity=self.source)
        self.assertEqual(observed, attempt)
        with Ledger(self.root, self.session, self.source) as ledger:
            self.assertEqual(ledger.db.execute('SELECT terminal,terminal_sha FROM attempts').fetchone(), (None, None))
            terminal = ledger.fail(attempt)
            self.assertEqual(terminal['state'], 'FAILED')
            next_attempt = ledger.begin('2026-12-30T13:01:00-03:00')
            self.assertEqual(next_attempt['prev_terminal_sha'], terminal['terminal_sha'])
            ledger.fail(next_attempt, 'PAPER_PLANNED_UNAVAILABLE')
            ledger.seal('2026-12-30T18:00:00-03:00', continuity_verified=True)
        seal = planned_session_seal(self.root, self.session,
                                    expected_source_identity=self.source)
        self.assertEqual(seal['state'], 'SEALED')
        self.assertEqual(seal['final_sequence'], 2)
        self.assertFalse(seal['complete'])

    def test_invalid_failure_reason_cannot_poison_durable_chain(self):
        self._failed_transition(lambda attempt: attempt, 'INVALID_REASON',
                                'PAPER_PLANNED_FAILURE_INVALID')

    def test_modified_start_cannot_poison_durable_chain(self):
        self._failed_transition(lambda attempt: {**attempt, 'planned_as_of': '2026-12-30T13:02:00-03:00'},
                                'PAPER_PLANNED_ATTEMPT_FAILED', 'PAPER_PLANNED_TERMINAL_INVALID')

    def test_valid_failure_remains_durable(self):
        with Ledger(self.root, self.session, self.source) as ledger:
            attempt = ledger.begin('2026-12-30T13:00:00-03:00')
            terminal = ledger.fail(attempt, 'PAPER_PLANNED_UNAVAILABLE')
        self.assertEqual(planned_attempt_status(self.root, self.session, 1,
                         expected_source_identity=self.source), terminal)


if __name__ == '__main__':
    unittest.main()

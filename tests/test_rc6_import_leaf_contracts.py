"""Fresh-process import custody for exact shared contracts, not trading behavior."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ImportLeafContractsTests(unittest.TestCase):
    def check_process(self, body):
        # Fail before incidental import-time DB, provider network or command
        # activity. The test transmits no secrets and never opens a runtime DB.
        preamble = """
import sys
def deny_side_effects(event, args):
    if event in ('socket.connect', 'sqlite3.connect', 'subprocess.Popen'):
        raise AssertionError('IMPORT_SIDE_EFFECT:' + event)
sys.addaudithook(deny_side_effects)
"""
        result = subprocess.run([sys.executable, "-B", "-c", preamble+body],
                                cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_option_contract_import_does_not_initialize_broker_and_same_quote_class(self):
        self.check_process("""
import rc6_option_paper_strategy as option
assert 'be_paper_engine' not in sys.modules, 'option import initialized the broker'
from rc6_market_quote_contract import Quote
assert option.Quote is Quote
from be_paper_engine import Quote as legacy_quote
assert option.Quote is legacy_quote
assert option.PAPER_ONLY is True and option.ENTRY_AUTHORITY is False
assert option.REAL_ROUTES_USED == ()
""")

    def test_observer_import_does_not_initialize_one_shot_repair_and_same_cutoff_object(self):
        self.check_process("""
from datetime import date
import bf_production_paper_observer as observer
assert 'scripts.rc6_history_cutoff_repair_once' not in sys.modules, 'observer initialized repair runner'
from rc6_history_cutoff_contract import HISTORY_REPAIR_CUTOFF
assert observer.HISTORY_CUTOFF is HISTORY_REPAIR_CUTOFF
assert type(HISTORY_REPAIR_CUTOFF) is date and HISTORY_REPAIR_CUTOFF == date(2026,9,21)
from scripts import rc6_history_cutoff_repair_once as repair
assert repair.CUTOFF is HISTORY_REPAIR_CUTOFF
assert repair.BOOTSTRAP_START == date(2025,9,21)
""")


if __name__ == "__main__":
    unittest.main()

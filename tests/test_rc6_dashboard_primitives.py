"""Pure presentation leaf, custody of source clocks and malformed-JSON defense."""
import ast
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import unittest

from rc6_trader_dashboard import primitives as p

ROOT = Path(__file__).resolve().parents[1]


class DashboardPrimitivesTests(unittest.TestCase):
    def test_json_object_valid_contract_and_utf8_limit(self):
        payload = {"state": "FRESH"}
        self.assertIs(p.json_object(payload), payload)
        self.assertEqual(p.json_object('{"state":"FRESH"}'), payload)
        for data in (None, [], 7, True, "", "{", "[]", "null", '"text"'):
            with self.subTest(data=data):
                self.assertEqual(p.json_object(data), {})
        # The bound is UTF-8 bytes, not Python string length; no truncation.
        exact = '{"n":"' + 'á' * ((p.JSON_LIMIT - 8) // 2) + '"}'
        self.assertEqual(len(exact.encode()), p.JSON_LIMIT)
        self.assertEqual(p.json_object(exact), json.loads(exact))
        over = exact[:-2] + "a" + exact[-2:]
        self.assertEqual(len(over.encode()), p.JSON_LIMIT + 1)
        self.assertEqual(p.json_object(over), {})

    def test_malformed_unicode_and_nested_json_do_not_crash_page(self):
        malformed = '{"state":"\ud800"}'
        self.assertEqual(p.json_object(malformed), {})
        nested = '{"x":' + '[' * 10000 + '0' + ']' * 10000 + '}'
        self.assertLess(len(nested.encode()), p.JSON_LIMIT)
        # Python 3.12.16 parser actually raises on this input; it is not
        # rejected merely because a new byte-size threshold was introduced.
        with self.assertRaises(RecursionError):
            json.loads(nested)
        self.assertEqual(p.json_object(nested), {})

    def test_clock_currency_precision_and_series_labels_preserved(self):
        now = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
        stamp = "2026-12-30T11:59:59.25-03:00"
        self.assertEqual(p.utc_clock(stamp), "2026-12-30T14:59:59.250000+00:00")
        self.assertEqual(p.age(stamp, now), .8)
        self.assertEqual(p.freshness(stamp, now, budget=.7), "STALE")
        self.assertEqual(p.freshness(stamp, now), "FRESH")
        for invalid in ("bad", "2026-12-31T01:00:00Z", "2026-12-30T12:00:00"):
            self.assertIsNone(p.age(invalid, now))
            self.assertEqual(p.freshness(invalid, now), p.UNKNOWN)
        self.assertEqual(p.decimal_amount("0.00000000000000000001"), Decimal("0.00000000000000000001"))
        for invalid in (True, False, None, "Infinity", "NaN", "bad"):
            self.assertIsNone(p.decimal_amount(invalid))
        self.assertEqual(p.series_label("currency", "NO_VERIFICADO"), "moneda sin acreditar")
        self.assertEqual(p.series_label("settlement", "A-24HS"), "A-24HS")

    def test_render_components_in_fresh_process_without_projection_or_annual(self):
        # Pure fields must not initialize any projection, history, catalog
        # or provider module as a side effect, even with real source installed.
        script = """
import sys
from rc6_trader_dashboard import components as c
assert c.value_html({'currency':'UNKNOWN','series_limit':'yes'}, c.Field('currency','Moneda')) == 'moneda sin acreditar'
assert c.value_html({'x':'123.45'},c.Field('x','X','exact_number')) == "<data value='123.45'>123,45</data>"
assert c.e('<secret>') == '&lt;secret&gt;'
for name in ('rc6_trader_dashboard.projection','rc6_trader_dashboard.history',
             'rc6_trader_dashboard.annual','bu_instrument_catalog',
             'rc6_iol_reference_inventory','rc6_futures_visor'):
    assert name not in sys.modules, name
"""
        run = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_existing_projection_imports_are_same_leaf_aliases(self):
        # Validate the actual source alias declaration without importing its
        # expensive product catalog or opening a DB just to test a leaf.
        module = ROOT/"rc6_trader_dashboard/projection.py"
        tree = ast.parse(module.read_bytes())
        # The causal mark helper is also an exact leaf alias, not a second implementation.
        names = {"UNKNOWN","TZ","JSON_LIMIT","decimal_amount","utc_clock","json_object","age","freshness",
                 "mark_freshness"}
        nodes = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                 and node.level == 1 and node.module == "primitives"]
        self.assertEqual(len(nodes), 1)
        self.assertEqual({alias.name for alias in nodes[0].names}, names)
        self.assertTrue(all(alias.asname is None for alias in nodes[0].names))
        self.assertFalse(names & {node.name for node in tree.body if isinstance(node, ast.FunctionDef)})
        ns = {"__package__": "rc6_trader_dashboard"}
        exec(compile(ast.Module(nodes, type_ignores=[]), str(module), "exec"), ns, ns)
        for key in names:
            self.assertIs(ns[key], getattr(p, key))


if __name__ == "__main__":
    unittest.main()

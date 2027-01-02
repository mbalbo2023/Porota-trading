"""Display-only error isolation and exact causal PAPER receipt regression tests."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from rc6_trader_dashboard.components import number
from rc6_trader_dashboard.paper_evidence import payload
from rc6_trader_dashboard.primitives import UNKNOWN
from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.views_trading import fund_paper_receipt


class DashboardEdgeGuardsTests(unittest.TestCase):
    def test_number_large_exponent_does_not_expand(self):
        self.assertTrue(number("1e10000") == UNKNOWN, "unsafe exponent expanded")
        self.assertEqual(number("-1e81"), UNKNOWN)
        self.assertNotEqual(number("1e80"), UNKNOWN)

    def test_number_preserves_normal_and_small_exponents(self):
        self.assertEqual(number("1234.56"), "1.234,56")
        self.assertEqual(number("-1234.56"), "-1.234,56")
        self.assertEqual(number("1e-1000"), "0,00")
        self.assertEqual(number("0e10000"), "0,00")
        self.assertEqual(number("Infinity"), UNKNOWN)
        self.assertEqual(number(True), UNKNOWN)

    @staticmethod
    def receipt(raw):
        return {"payload_json": raw, "payload_sha256": hashlib.sha256(raw.encode()).hexdigest()}

    def test_digest_valid_excessively_nested_json_is_unavailable(self):
        raw = '{"decision_key":"K","nested":' + '[' * 10000 + '0' + ']' * 10000 + '}'
        self.assertLess(len(raw.encode()), 131072)
        self.assertTrue(payload(self.receipt(raw), "K") == {}, "nested JSON admitted")

    def test_payload_preserves_exact_digest_and_key_checks(self):
        raw = '{"decision_key":"K","nested":{"value":2}}'
        receipt = self.receipt(raw)
        self.assertEqual(payload(receipt, "K"), json.loads(raw))
        self.assertEqual(payload(receipt, "other"), {})
        self.assertEqual(payload({**receipt, "payload_sha256": "0" * 64}, "K"), {})
        self.assertEqual(payload(self.receipt('["K"]'), "K"), {})
        self.assertEqual(payload({"payload_json": "\ud800", "payload_sha256": "0"*64}, "K"), {})

    def fci_receipt(self, evaluated, event, *, overrides=None):
        now = datetime(2026, 12, 31, 12, 0, 2, tzinfo=timezone.utc)
        release = ["a" * 40, "b" * 40]
        tick = {"evaluated_at": evaluated, "release": release,
                "worker": "caucion_cash_sweep", "real_routes_used": [],
                "state": "HOLD", "code": "FCI_NATIVE_REFERENCE_MISSING"}
        if overrides:
            tick.update(overrides)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "paper.sqlite"
            with closing(sqlite3.connect(db)) as con:
                con.executescript("""CREATE TABLE paper_events (
                    id INTEGER PRIMARY KEY, event_at TEXT, source TEXT,
                    event_type TEXT, detail TEXT);
                    CREATE INDEX idx_rc6_paper_event_type_at_jd
                    ON paper_events(event_type,julianday(event_at));""")
                con.execute("INSERT INTO paper_events VALUES (1,?,?,?,?)",
                            (event, "PRODUCTION_PAPER", "FCI_PAPER_TICK", json.dumps(tick)))
                con.commit()
            with patch.dict(os.environ, {"POROTA_BUILD_SHA": release[0],
                                        "POROTA_CANDIDATE_TREE_SHA": release[1]}):
                with Store(db, now=now) as store:
                    result = fund_paper_receipt(SimpleNamespace(store=store, now=now))
                    self.assertEqual(store.errors, [])
                    return result

    def test_fci_later_evaluation_cannot_be_attested_by_earlier_event(self):
        event = "2026-12-31T12:00:01.010000Z"
        for later in ("2026-12-31T12:00:01.010001Z", "2026-12-31T12:00:01.040000Z",
                      "2026-12-31T09:00:01.010001-03:00"):
            with self.subTest(later=later):
                self.assertIsNone(self.fci_receipt(later, event))

    def test_fci_valid_and_other_invalid_evidence(self):
        event = "2026-12-31T12:00:01.010000Z"
        for valid in (event, "2026-12-31T09:00:01.010000-03:00",
                      "2026-12-31T12:00:01.009999Z"):
            with self.subTest(valid=valid):
                self.assertEqual(self.fci_receipt(valid, event)["evaluated_at"], valid)
        self.assertIsNone(self.fci_receipt("invalid", event))
        self.assertIsNone(self.fci_receipt(event, "2026-12-31T12:00:02.000001Z"))
        self.assertIsNone(self.fci_receipt(event, event, overrides={"release": ["0"*40, "b"*40]}))
        self.assertIsNone(self.fci_receipt(event, event, overrides={"real_routes_used": ["unsafe"]}))


if __name__ == "__main__":
    unittest.main()

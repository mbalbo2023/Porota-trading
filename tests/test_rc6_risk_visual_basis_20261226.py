from datetime import datetime, timezone
import unittest
from rc6_trader_dashboard.projection import Page, Projection


class Store:
    now = datetime(2026, 12, 26, 16, 0, tzinfo=timezone.utc)

    def __init__(self, row):
        self.row = row

    def columns(self, table):
        assert table == "paper_daily_risk"
        return {"day"}

    def page(self, table, **kwargs):
        return Page(table, [dict(self.row)], 1, "AVAILABLE")


class TestRiskVisualBasis(unittest.TestCase):
    def test_raw_ready_missing_base_is_not_certified(self):
        projection = Projection(Store({"currency": "ARS", "state": "READY",
                                      "daily_pnl": "0", "loss_budget": "25",
                                      "limit_pct": "2.5", "evaluated_at": Store.now.isoformat()}))
        row = projection.risk().rows[0]
        self.assertEqual(row["state"], "READY")
        self.assertFalse(row["risk_basis_complete"])
        self.assertIn("NO_VERIFICADO", row["risk_basis"])
        self.assertIn("patrimonio base", row["risk_basis"])
        self.assertIn("patrimonio evaluado", row["risk_basis"])
        self.assertIn("no acreditada", row["latch_state"])
        self.assertIn("cálculo sin acreditar", projection.daily_risk_observation()["state"])

    def test_complete_fields_are_not_a_wealth_certification(self):
        row = Projection(Store({"currency": "ARS", "state": "READY", "baseline_equity": "1000",
                                "last_equity": "990", "daily_pnl": "-10", "loss_budget": "25",
                                "limit_pct": "2.5", "evaluated_at": Store.now.isoformat()})).risk().rows[0]
        self.assertTrue(row["risk_basis_complete"])
        self.assertIn("no certifica", row["risk_basis"])
        self.assertEqual(row["daily_loss"], "10")
        self.assertIn("según el registro", row["latch_state"])

    def test_latched_fact_preserved_and_future_clock_not_certified(self):
        row = Projection(Store({"state": "LATCHED", "baseline_equity": "0", "last_equity": "-3",
                                "daily_pnl": "-3", "loss_budget": "NaN", "limit_pct": "101",
                                "evaluated_at": "2026-12-27T00:00:00+00:00"})).risk().rows[0]
        self.assertEqual(row["state"], "LATCHED")
        self.assertIn("activado según el registro", row["latch_state"])
        self.assertFalse(row["risk_basis_complete"])
        self.assertIn("reloj", row["risk_basis"])
        self.assertIn("límite hard", row["risk_basis"])

"""Current native signal fingerprints never claim retired tariff authority."""
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from rc6_iol_public_equity_cost_model import KNOWN_AT
from rc6_performance import lineage

AT = datetime.fromisoformat(KNOWN_AT)
BEFORE = AT - timedelta(microseconds=1)


def broker():
    names = ("initial_balances", "risk_pct", "emergency_reference_risk_pct", "max_positions", "fee_rate",
             "slippage", "participation", "max_position_pct", "max_total_exposure_pct", "require_ai",
             "require_supervisor", "quote_max_age_seconds", "trade_max_age_seconds",
             "signal_min_samples", "signal_window_minutes", "score_threshold", "ai_mode",
             "economics_mode", "min_net_reward_risk", "stop_loss_pct", "target_gain_pct",
             "intraday_fee_rebate")
    return SimpleNamespace(**{name:0 for name in names}, session_policy=None, daily_risk=None,
                           ai_gate=None, context_fn=None, clock_fn=None)


class TestNativeTariffLineage(unittest.TestCase):
    def test_forward_native_fingerprints_versioned_models_no_legacy_rate(self):
        b = broker()
        q = SimpleNamespace(metadata_source="IOL_REST", observed_at=AT)
        with patch("au_fee_schedule.arancel_de", side_effect=AssertionError("retired tariff read")):
            current = lineage.resolved_configuration(b, quote=q)
            self.assertIn("NATIVE_TARIFF_SCENARIOS", current["configuration_scope"])
            self.assertEqual(current, lineage.resolved_configuration(b, quote=q))
            with patch.object(lineage, "_native_tariff_fingerprints", return_value=(("changed","different"),)):
                self.assertNotEqual(current["configuration_fingerprint"],
                                    lineage.resolved_configuration(b, quote=q)["configuration_fingerprint"])

    def test_historical_native_quote_keeps_original_fingerprint_and_current_source_cut(self):
        b = broker()
        q = SimpleNamespace(metadata_source="IOL_REST", observed_at=BEFORE)
        self.assertEqual(lineage.resolved_configuration(b),
                         lineage.resolved_configuration(b, quote=q))
        with patch("au_fee_schedule.arancel_de", side_effect=AssertionError("retired tariff read")):
            self.assertIn("NATIVE_TARIFF_SCENARIOS",
                          lineage.resolved_configuration(b, quote=q, decision_at=AT)["configuration_scope"])
            q.observed_at = "INVALID"
            self.assertIn("NATIVE_TARIFF_SCENARIOS",
                          lineage.resolved_configuration(b, quote=q)["configuration_scope"])

    def test_active_opaque_quote_diagnostic_uses_native_policy_not_legacy_fallback(self):
        b = broker()
        q = SimpleNamespace(metadata_source=None, observed_at=AT)
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}), \
                patch("au_fee_schedule.arancel_de", side_effect=AssertionError("retired tariff read")):
            self.assertIn("NATIVE_TARIFF_SCENARIOS",lineage.resolved_configuration(b, quote=q)["configuration_scope"])

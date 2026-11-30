from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from be_paper_engine import NativeSignalPrices, PaperBroker, Quote


NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
PRICE = Decimal("100")


class IolEquityEventVectorTest(unittest.TestCase):
    def decision(self, intervals, *, source="IOL_REST", age=0):
        quote = Quote("PAMP", "ACCIONES", "A-24HS", PRICE, PRICE, Decimal("100.01"),
                      Decimal("1000"), Decimal("1000"), NOW.isoformat(), currency="ARS",
                      market="BYMA", metadata_source=source)
        vector = []
        for offset in intervals:
            clock = (NOW - timedelta(seconds=offset + age)).isoformat()
            vector.append({"price": str(PRICE), "source_at": clock, "known_at": clock, "received_at": clock,
                           "symbol": "PAMP", "asset_class": "ACCIONES", "settlement": "A-24HS",
                           "currency": "ARS", "market": "BYMA", "source": source})
        values = NativeSignalPrices([PRICE] * len(vector), vector)
        broker = PaperBroker.__new__(PaperBroker)
        broker.store = SimpleNamespace(signal_prices=lambda *args, **kwargs: values)
        broker.admission_error = lambda q, at: ""
        broker.execution_time = lambda q: NOW
        broker.initial_balances = {"ARS": Decimal("100000")}
        broker.threshold = lambda at: Decimal("1")
        broker.clock_fn = lambda: NOW
        broker.session_policy = None
        broker.signal_min_samples = 8
        broker.signal_window_minutes = 90
        broker.trade_max_age_seconds = 900
        with (patch.dict(os.environ, {"PAPER_HISTORICAL_CANDLE_SHADOW": "OFF"}),
              patch("rc6_performance.lineage.resolved_configuration", return_value={})):
            return broker.decide(quote)

    def test_iol_vector_recovers_with_the_existing_spacing_and_threshold(self):
        action, _, _, features = self.decision(range(570, -1, -30))
        self.assertEqual(action, "HOLD")
        self.assertEqual(features["reason_code"], "BASELINE_SCORE_THRESHOLD")
        inputs = features["entry_signal_inputs"]
        temporal = inputs["temporal_contract"]
        self.assertEqual(temporal["vector_selection"], "IOL_MINIMUM_EVENT_SPACING")
        self.assertEqual(temporal["scored_span_seconds"], 420)
        clocks = [point["source_at"] for point in inputs["price_samples"]]
        self.assertEqual(clocks, [(NOW - timedelta(seconds=n)).isoformat() for n in range(420, -1, -60)])

    def test_fewer_than_eight_spaced_events_still_holds(self):
        _, _, reason, features = self.decision(range(210, -1, -30))
        self.assertEqual(reason, "SIGNAL_EVENT_SPAN_INSUFFICIENT")
        self.assertNotIn("vector_selection", features["entry_signal_inputs"]["temporal_contract"])

    def test_stale_latest_event_still_holds_with_no_resampling_receipt(self):
        action, _, _, features = self.decision(range(570, -1, -30), age=901)
        self.assertEqual(action, "HOLD")
        self.assertNotIn("vector_selection", features["entry_signal_inputs"]["temporal_contract"])

    def test_already_valid_iol_vector_keeps_the_original_events(self):
        _, _, _, features = self.decision(range(540, -1, -60))
        inputs = features["entry_signal_inputs"]
        self.assertEqual(inputs["samples"], 10)
        self.assertNotIn("vector_selection", inputs["temporal_contract"])

    def test_non_iol_vector_keeps_existing_behavior(self):
        _, _, reason, features = self.decision(range(570, -1, -30), source="PPI_CATALOG:PRIMARY")
        self.assertEqual(reason, "SIGNAL_EVENT_SPAN_INSUFFICIENT")
        self.assertNotIn("vector_selection", features["entry_signal_inputs"]["temporal_contract"])

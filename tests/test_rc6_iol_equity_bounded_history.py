"""Exercise the actual equity decision path, not just the spacing helper."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import sqlite3
from unittest.mock import patch
from types import SimpleNamespace
import unittest

from be_paper_engine import NativeSignalPrices, PaperBroker, Quote

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
PRICE = Decimal("100")

class IolDenseHistoryTest(unittest.TestCase):
    def decision(self, intervals, *, source="IOL_REST", age=0, fault=None):
        quote = Quote("PAMP", "ACCIONES", "A-24HS", PRICE, PRICE, Decimal("100.01"),
                      Decimal("1000"), Decimal("1000"), NOW.isoformat(), currency="ARS",
                      market="BYMA", metadata_source=source)
        vector = []
        for offset in intervals:
            clock = (NOW - timedelta(seconds=offset + age)).isoformat()
            vector.append({"price": str(PRICE), "source_at": clock, "known_at": clock,
                           "received_at": clock, "symbol": "PAMP", "asset_class": "ACCIONES",
                           "settlement": "A-24HS", "currency": "ARS", "market": "BYMA", "source": source,
                           "source_row_id":len(vector)+1})
        calls = []
        def local_read(q,at,*,limit,window_minutes,read_budget_seconds=None):
            self.assertEqual(read_budget_seconds,0.2 if calls else None)
            self.assertIs(q,quote)
            self.assertEqual(at,NOW)
            self.assertEqual(window_minutes,90)
            calls.append(limit)
            rows = [dict(v) for v in vector[-limit:]]
            if len(calls)>1 and fault=='revision':
                rows[-1]['source_row_id'] += 1000
            elif len(calls)>1 and fault=='wrong_identity':
                for row in rows[:-20]: row['symbol']='OTHER'
            elif len(calls)>1 and fault=='wrong_receipt_clock':
                for row in rows[:-20]: row['known_at']=(NOW+timedelta(seconds=1)).isoformat()
            elif len(calls)>1 and fault=='sqlite':
                raise sqlite3.OperationalError('private text')
            elif len(calls)>1 and fault=='overflow':
                rows=rows*20
            return NativeSignalPrices([PRICE]*len(rows),rows)
        broker = PaperBroker.__new__(PaperBroker)
        broker.store = SimpleNamespace(signal_prices=local_read)
        broker.admission_error = lambda q, at: ""
        broker.execution_time = lambda q: NOW
        broker.initial_balances = {"ARS": Decimal("100000")}
        broker.threshold = lambda at: Decimal("1")
        broker.clock_fn = lambda: NOW
        broker.session_policy = None
        broker.signal_min_samples = 8
        broker.signal_window_minutes = 90
        broker.trade_max_age_seconds = 120
        with (patch.dict(os.environ, {"PAPER_HISTORICAL_CANDLE_SHADOW": "OFF"}),
              patch("rc6_performance.lineage.resolved_configuration", return_value={})):
            decision=broker.decide(quote)
        return decision,calls

    def test_ready_contract_without_optional_reason_never_retries(self):
        broker = PaperBroker.__new__(PaperBroker)
        values = [PRICE] * 20
        quote = SimpleNamespace(metadata_source="IOL_REST")
        for temporal in ({"temporal_ready": True},
                         {"temporal_ready": True, "reason_code": "SIGNAL_EVENT_SPAN_INSUFFICIENT"},
                         {"temporal_ready": False}):
            with self.subTest(temporal=temporal):
                broker._signal_prices_for_scoring = lambda *_: (values, temporal)
                with patch.object(broker, "store", create=True) as store:
                    result, contract = broker._equity_signal_prices_for_scoring(
                        values, quote, NOW.isoformat(), short_limit=20)
                    self.assertIs(result, values)
                    self.assertIs(contract, temporal)
                    store.signal_prices.assert_not_called()

    def test_incomplete_retry_evidence_keeps_original_hold_without_read(self):
        broker = PaperBroker.__new__(PaperBroker)
        broker.trade_max_age_seconds = 120
        quote = SimpleNamespace(metadata_source="IOL_REST")
        row = dict(symbol="PAMP", asset_class="ACCIONES", market="BYMA", currency="ARS",
                   settlement="A-24HS", price=str(PRICE), source_at=NOW.isoformat(),
                   known_at=NOW.isoformat(), received_at=NOW.isoformat())
        valid = NativeSignalPrices([PRICE] * 20, [row.copy() for _ in range(20)])
        reasons = ("SIGNAL_EVENT_SPAN_INSUFFICIENT", "SIGNAL_EVENT_INTERVAL_TOO_SHORT")
        malformed = [list(valid), NativeSignalPrices(valid, None),
                     NativeSignalPrices(valid, []), NativeSignalPrices(valid, [None]*20),
                     NativeSignalPrices(valid, [{k:v for k,v in row.items() if k!="source_at"}]*20),
                     NativeSignalPrices(valid, [{**row,"known_at":None}]*20),
                     NativeSignalPrices(valid, [{**row,"price":"999"}]*20)]
        for reason in reasons:
            base = {"temporal_ready": False, "reason_code": reason}
            cases = [(valid, base)]
            cases += [(valid, {**base, "observed_maximum_gap_seconds": gap})
                      for gap in (None, "60", True, float("nan"), float("inf"), -1, 0, 121)]
            cases += [(vector, {**base,"observed_maximum_gap_seconds": 60}) for vector in malformed]
            for i, (vector, temporal) in enumerate(cases):
                with self.subTest(reason=reason, case=i):
                    broker._signal_prices_for_scoring = lambda *_: (vector, temporal)
                    with patch.object(broker, "store", create=True) as store:
                        result, contract = broker._equity_signal_prices_for_scoring(
                            vector, quote, NOW.isoformat(), short_limit=20)
                        self.assertIs(result, vector)
                        self.assertIs(contract, temporal)
                        self.assertFalse(contract["temporal_ready"])
                        store.signal_prices.assert_not_called()

    def test_optional_read_with_invalid_observation_shape_preserves_hold(self):
        broker = PaperBroker.__new__(PaperBroker)
        broker.trade_max_age_seconds = 120
        broker.signal_window_minutes = 90
        quote = SimpleNamespace(metadata_source="IOL_REST")
        row = dict(symbol="PAMP", asset_class="ACCIONES", market="BYMA", currency="ARS",
                   settlement="A-24HS", price=str(PRICE), source_at=NOW.isoformat(),
                   known_at=NOW.isoformat(), received_at=NOW.isoformat())
        vector = NativeSignalPrices([PRICE]*20, [row.copy() for _ in range(20)])
        temporal = dict(temporal_ready=False, reason_code="SIGNAL_EVENT_SPAN_INSUFFICIENT",
                        observed_maximum_gap_seconds=60)
        broker._signal_prices_for_scoring = lambda *_: (vector, temporal)
        for observations in (None, {}, [None]*30, [{}]*30):
            with self.subTest(type=type(observations).__name__):
                with patch.object(broker, "store", create=True) as store:
                    store.signal_prices.return_value = NativeSignalPrices([PRICE]*30, observations)
                    result, contract = broker._equity_signal_prices_for_scoring(
                        vector, quote, NOW.isoformat(), short_limit=20)
                    self.assertIs(result, vector)
                    self.assertIs(contract, temporal)
                    store.signal_prices.assert_called_once()

    def test_dense_valid_history_recovers_existing_score_gate(self):
        (action,_,_,features),calls=self.decision(range(600,-1,-15))
        self.assertEqual(action,'HOLD')  # fixed threshold independent of temporal repair
        self.assertEqual(features['reason_code'],'BASELINE_SCORE_THRESHOLD')
        self.assertEqual(calls,[20,512])
        inputs=features['entry_signal_inputs']
        self.assertEqual(inputs['samples'],8)
        temporal=inputs['temporal_contract']
        self.assertEqual(temporal['vector_selection'],'IOL_BOUNDED_HISTORY_MINIMUM_EVENT_SPACING_V1')
        self.assertEqual(temporal['scored_span_seconds'],420)
        self.assertEqual(temporal['safety_floor_seconds_per_interval'],60)
        self.assertEqual(temporal['observed_maximum_gap_seconds'],60)
        self.assertEqual(temporal['maximum_gap_seconds'],120)
        self.assertEqual([r['source_at'] for r in inputs['price_samples']],
                         [(NOW-timedelta(seconds=t)).isoformat() for t in range(420,-1,-60)])

    def test_ordinary_valid_vector_keeps_receipts_and_only_one_query(self):
        (_,_,_,f),calls=self.decision(range(540,-1,-60))
        self.assertEqual(calls,[20]);self.assertEqual(f['entry_signal_inputs']['samples'],10)
        self.assertNotIn('vector_selection',f['entry_signal_inputs']['temporal_contract'])

    def test_non_iol_does_not_get_extra_read(self):
        (_,_,r,_),calls=self.decision(range(600,-1,-15),source='PPI_CATALOG:PRIMARY')
        self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT');self.assertEqual(calls,[20])

    def test_untruncated_insufficient_source_does_not_read_twice(self):
        (_,_,r,_),calls=self.decision(range(210,-1,-15))
        self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT');self.assertEqual(calls,[20])

    def test_truncated_insufficient_source_keeps_hold(self):
        (_,_,r,f),calls=self.decision(range(300,-1,-15))
        self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT');self.assertEqual(calls,[20,512])
        self.assertNotIn('vector_selection',f['entry_signal_inputs']['temporal_contract'])

    def test_stale_terminal_never_gets_authority(self):
        (action,_,r,f),calls=self.decision(range(600,-1,-15),age=121)
        self.assertEqual(action,'HOLD');self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT')
        self.assertEqual(calls,[20]);self.assertNotIn('vector_selection',f['entry_signal_inputs']['temporal_contract'])

    def test_existing_gap_never_retried(self):
        offsets=[n for n in range(600,-1,-15) if n>=300 or n<=90]
        (action,_,r,f),calls=self.decision(offsets)
        self.assertEqual(action,'HOLD');self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT')
        self.assertEqual(calls,[20]);self.assertNotIn('vector_selection',f['entry_signal_inputs']['temporal_contract'])

    def test_failed_second_read_keeps_original_hold_and_vector(self):
        for fault in ('revision','wrong_identity','wrong_receipt_clock','sqlite','overflow'):
            with self.subTest(fault=fault):
                (action,_,r,f),calls=self.decision(range(600,-1,-15),fault=fault)
                self.assertEqual(action,'HOLD');self.assertEqual(r,'SIGNAL_EVENT_SPAN_INSUFFICIENT')
                self.assertEqual(calls,[20,512])
                self.assertEqual(f['entry_signal_inputs']['samples'],20)
                self.assertNotIn('vector_selection',f['entry_signal_inputs']['temporal_contract'])

if __name__=='__main__': unittest.main()

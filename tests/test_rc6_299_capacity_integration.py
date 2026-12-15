"""A scarce Scalping turn must not be spent on a known duplicate print."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import cf_intraday_scalping as scalping
from be_paper_engine import PaperStore, Quote
from rc6_iol_market_data import iol_trade_stream_key


AT = datetime(2026, 12, 15, 15, 20, tzinfo=timezone.utc)
FIRST = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
SECOND = ("YPFD", *FIRST[1:])
GENERATION = "a" * 64


class TestScalpingCapacityIntegration(unittest.TestCase):
    def test_exact_identity_and_shadow_rank_survive_repeat_rotation(self):
        other_term = (*FIRST[:4], "INMEDIATA")
        other_currency = (*FIRST[:3], "USD_MEP", FIRST[-1])
        priority = (FIRST, other_term, SECOND, other_currency)
        clocks = dict.fromkeys(priority, AT.astimezone(timezone(timedelta(hours=-3))).isoformat())
        evaluated = {FIRST: AT, SECOND: AT}
        rotate = scalping._iol_unseen_first
        self.assertEqual(rotate(priority, clocks, evaluated, ()), (other_term, other_currency, FIRST, SECOND))
        self.assertEqual(rotate(priority, clocks, evaluated, (FIRST,)), (FIRST, other_term, other_currency, SECOND))
        clocks[FIRST] = (AT + timedelta(microseconds=1)).isoformat()
        self.assertEqual(rotate(priority, clocks, evaluated, ()), (FIRST, other_term, other_currency, SECOND))
        self.assertEqual(rotate(priority, {}, evaluated, ()), priority)
        self.assertEqual(rotate(priority, dict.fromkeys(priority, "invalid"), evaluated, ()), priority)

    def test_repeat_yields_one_verified_turn_then_new_print_recovers_priority(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = PaperStore(Path(directory.name) / "paper.db")
        scalping.init_schema(store)
        stop = Event()
        tick = 0
        reads, evaluated = [], []

        def clock():
            return AT + timedelta(minutes=tick)

        def print_row(key, minute):
            instant = (AT + timedelta(minutes=minute)).isoformat()
            return dict(trade_at=instant, received_at=instant, price="100", day_nominals=str(50 + minute),
                        stream_session="b" * 64, transport_key=list(iol_trade_stream_key(key)))

        series = {key: [print_row(key, i) for i in range(-15, 1)] for key in (FIRST, SECOND)}

        def confirm(key):
            row = series[key][-1]
            store.add_quote(Quote(symbol=key[0], asset_class=key[1], settlement=key[4], currency=key[3],
                market=key[2], last=Decimal(100), bid=Decimal(99), ask=Decimal(101), bid_size=Decimal(10),
                ask_size=Decimal(10), observed_at=clock().isoformat(), book_at=clock().isoformat(),
                trade_at=row["trade_at"], last_kind="TRADE", metadata_source="IOL_REST",
                iol_trade_evidence={**row, "identity": list(key), "gateway_generation": GENERATION}))

        class Reader:
            scalping_ranking_limit = 2
            metrics = dict(authenticated=True, provider="IOL_REST", session_generation=GENERATION)

            def recent_trades(self, *, limit):
                return [dict(identity=list(key), state="TRADE_OBSERVED", trade_at=series[key][-1]["trade_at"],
                             received_at=clock().isoformat(), scalping_span=True)
                        for key in (FIRST, SECOND)[:limit]]

            def scalping_trades(self, key):
                reads.append((tick, key))
                return series[key], GENERATION

            def close(self):
                pass

        def evaluate(_store, key, *, at, iol_windows):
            self.assertTrue(scalping.event_window_contract(scalping.iol_intraday.inputs(iol_windows[key])[0], at)["passed"])
            evaluated.append((tick, key))
            return "HOLD"

        def advance(*args):
            nonlocal tick
            tick += 1
            if tick == 3:
                stop.set()
                return ()
            if tick == 2:
                series[FIRST].append(print_row(FIRST, tick))
            series[SECOND].append(print_row(SECOND, tick))
            confirm(FIRST)
            confirm(SECOND)
            return ()

        confirm(FIRST)
        confirm(SECOND)
        capacity = dict(safe_limit=1, evidence_digest="c"*64, live_evidence_digest="d"*64)
        with patch("rc6_iol_market_gateway.connect_iol_gateway_reader", return_value=Reader()), \
                patch("rc6_dynamic_universe.iol_capacity.read_paper_selection", return_value=(capacity, {})), \
                patch("rc6_dynamic_universe.iol_capacity.paper_scalping_priority",
                      return_value=((), "IOL_SCALPING_SHADOW_NO_HOT_KEYS")), \
                patch("bu_instrument_catalog.iol_spot_catalog", return_value={FIRST: FIRST, SECOND: SECOND}), \
                patch.object(scalping, "evaluate_candidate", side_effect=evaluate), \
                patch.object(scalping, "_wait_iol_confirmations", side_effect=advance):
            scalping._run_iol_scalping(store, stop, clock_fn=clock, interval=60, batch_limit=40)
        self.assertEqual(reads, [(0, FIRST), (1, SECOND), (2, FIRST)])
        self.assertEqual(evaluated, reads)
        with closing(store.connect()) as db:
            rows = [json.loads(r[0]) for r in db.execute(
                "SELECT detail FROM intraday_scalping_iol_cycles ORDER BY attempted_at")]
            self.assertEqual(db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0], 0)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual((row["batch_limit"], row["dispatched_count"], row["deferred_count"]), (1, 1, 1))
            self.assertEqual({tuple(v["identity"]) for v in row["variant_results"]}, {FIRST, SECOND})
        self.assertEqual(rows[1]["variant_results"][1]["result"], "IOL_SCALPING_CAPACITY_DEFERRED")


class TestPITReadinessCadence(unittest.TestCase):
    def test_closed_market_pit_uses_the_bounded_readiness_clock_only_for_the_check(self):
        from unittest.mock import Mock
        from rc6_trader_dashboard.projection import Page, Projection

        store = Mock(now=AT.replace(hour=23))
        store.columns.return_value = {"component"}
        for interval, age, fresh in ((300, 185, True), (300, 315, True), (300, 316, False),
                                     (3600, 185, False)):
            with self.subTest(interval=interval, age=age), patch.dict("os.environ", {
                    "POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "PAPER_READINESS_CHECK_SECONDS": str(interval)}):
                checked = (store.now - timedelta(seconds=age)).isoformat()
                store.page.return_value = Page("api_health", [
                    dict(component="PAPER_SPOT_PIT_READINESS", state="AMARILLO", checked_at=checked)
                ], 1, "AVAILABLE")
                row = Projection(store, {"offset": "10"}).sources().rows[0]
                self.assertEqual(row["state"], "AMARILLO" if fresh else "NO_VERIFICADO")
                self.assertEqual(row["check_freshness"], "FRESH" if fresh else "STALE")
                self.assertEqual(row["grain"], "SERVICE_CHECK")
                self.assertEqual(row["data_freshness"], "NO_VERIFICADO")
                self.assertEqual(row["decision_effect"], "OBSERVE_ONLY")
                self.assertIsNone(row["provider_clock"])

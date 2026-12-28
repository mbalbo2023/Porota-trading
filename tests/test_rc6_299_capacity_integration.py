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


class TestEquityDispatchDrawer(unittest.TestCase):
    def drawer(self, dispatch, *, age=0, blocked=False):
        from tests.test_rc6_live_selection_dashboard import OPEN, SOURCE, TREE, iol_capacity, make_live, publish_paper
        from rc6_trader_dashboard.datasets import selection_rows
        from rc6_trader_dashboard.navigation import BY_KEY
        from rc6_trader_dashboard.projection import Projection, Store
        from rc6_trader_dashboard.views_live import render

        with TemporaryDirectory() as work:
            root = Path(work) / "shadow"
            database = Path(work) / "paper.db"
            PaperStore(database)
            with patch.dict("os.environ", {"POROTA_BUILD_SHA": SOURCE, "POROTA_CANDIDATE_TREE_SHA": TREE,
                    "POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_SHADOW_RUNTIME_ROOT": str(root)}):
                # A later failed native funded cycle must not erase the
                # earlier Equity dispatch receipt. Use the actual capacity
                # calculator's fail-closed PAPER shape, not a partial dict.
                capacity = iol_capacity(rate_limits=(0, 0, 1) if blocked else (0, 0, 0))
                if blocked:
                    self.assertEqual((capacity["status"], capacity["mode"], capacity["safe_limit"]),
                                     ("NO_VERIFICADO", "PRODUCTION_PAPER", 0))
                    self.assertIn("IOL_CAPACITY_RATE_LIMITED", capacity["reason_codes"])
                capacity["observation"].update(observed_at=(OPEN - timedelta(seconds=age)).isoformat(),
                                               equity_dispatch=dispatch)
                publish_paper(database, make_live(capacity))
                with Store(database, now=OPEN) as store:
                    projection = Projection(store)
                    rows = {row["engine"]: row for row in selection_rows(projection, "capacity").rows}
                    self.assertNotIn("equity_dispatch", rows["SCALPING"])
                    return rows["EQUITY_SPOT"], render(projection, BY_KEY["en-vivo"], "capacidad")

    def test_one_measured_turn_held_by_open_equity_survives_a_later_blocked_cut(self):
        row, html = self.drawer(dict(status="BASELINE", measured_limit=1, applied_limit=0,
                funded_dispatch_limit=22, reserved_slots=4, pinned_slots=1, pinned_equity_slots=1,
                priority_room=0, eligible_candidates=0, promoted_slots=0, promoted_started=0,
                promoted_fresh=0, excluded_by_reason={"IOL_PAPER_RESERVED_TURN": 1},
                reason_codes=["IOL_PAPER_NO_VERIFIED_DYNAMIC_SLOT"]), blocked=True)
        self.assertIsNone(row["safe_capacity"])
        self.assertIn("Cupo PAPER medido para ese lote</dt><dd>1</dd>", html)
        self.assertIn("Turnos financiados del lote compartido</dt><dd>22</dd>", html)
        self.assertIn("Turnos reservados, incluidas las posiciones</dt><dd>4</dd>", html)
        self.assertIn("Posiciones que descuentan cupo de Equity</dt><dd>1</dd>", html)
        self.assertIn("Límite de prioridades PAPER en ese lote</dt><dd>0</dd>", html)
        self.assertIn("Saldo de turnos de prioridad sin asignar</dt><dd>0</dd>", html)

    def test_promoted_turn_is_distinct_from_a_spare_slot_and_a_started_read(self):
        row, html = self.drawer(dict(status="APPLIED", measured_limit=3, applied_limit=2,
                funded_dispatch_limit=8, reserved_slots=2, pinned_slots=1, pinned_equity_slots=1,
                priority_room=2, eligible_candidates=1, promoted_slots=1, promoted_started=0,
                promoted_fresh=0, funded_hot_turns=1))
        self.assertEqual(row["safe_capacity"], 3)
        self.assertIn("Prioridades PAPER aplicadas por Equity</dt><dd>1</dd>", html)
        self.assertIn("Prioridades HOT con turno de señal financiado</dt><dd>1</dd>", html)
        self.assertIn("Prioridades asignadas sin iniciar en ese lote</dt><dd>1</dd>", html)
        self.assertIn("Saldo de turnos de prioridad sin asignar</dt><dd>1</dd>", html)
        self.assertIn("Prioridades iniciadas</dt><dd>0</dd>", html)

    def test_unbound_or_inconsistent_counts_never_borrow_the_new_recommendation(self):
        for native in (dict(status="BASELINE"), dict(status="APPLIED", measured_limit=True,
                        priority_room=1, promoted_slots=2, promoted_started=3)):
            row, html = self.drawer(native)
            self.assertEqual(row["safe_capacity"], 3)
            for label in ("Cupo PAPER medido para ese lote", "Saldo de turnos de prioridad sin asignar",
                          "Prioridades asignadas sin iniciar en ese lote"):
                self.assertIn("data-status='NO_VERIFICADO'", html.split(label + "</dt><dd>")[1].split("</dd>")[0])
        for native, age in ((None, 0), (dict(status="APPLIED", measured_limit=23), 121)):
            row, html = self.drawer(native, age=age)
            self.assertEqual(row["equity_dispatch"]["status"], "NO_VERIFICADO")
            self.assertNotIn("Cupo PAPER medido para ese lote</dt><dd>23</dd>", html)
            self.assertIn("Falta un registro vigente de la asignación de Equity.", html)


class TestMixedServiceWindow(unittest.TestCase):
    @staticmethod
    def mixed_window(changes=None, *, both=False, expired=False, reorder=False, database=":memory:"):
        from collections import Counter
        from types import SimpleNamespace
        from bf_production_paper_observer import _refresh_iol_trade_before_dispatch
        from rc6_dynamic_universe.iol_capacity import paired_sample
        from rc6_dynamic_universe.iol_coverage import scanner_turns
        from rc6_dynamic_universe.iol_dispatch import DEFERRED, Dispatch
        from tests.test_rc6_299_capacity import window

        def mixed(before, _after, scan, pairs):
            # Interleave the two non-Equity variants seen in cycle 20643
            # with synthetic served pairs. Preserve the actual request order.
            at = pairs[0][1]
            clock = datetime.fromisoformat(at)
            generation = before["session_generation"]
            keys = [pair[0] for pair in pairs]
            keys.insert(1, ("DNC5O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"))
            keys.append(("TMVE8", "BONOS", "BYMA", "ARS", "A-24HS"))
            scopes = {(k[0], k[1], k[4]): dict(identity=k, priority="HOT") for k in keys}
            dispatch = Dispatch(scopes, scopes, {}, generation)
            coverage = (dict(state="TRADE_OBSERVED", trade_at=(clock - timedelta(seconds=121)).isoformat())
                        if expired else dict(state="SUBSCRIPTION_PENDING"))
            reader = SimpleNamespace(trade_coverage=lambda ids: [dict(identity=k, **coverage) for k in ids])
            pairs.clear()
            for request, scope in scopes.items():
                key = scope["identity"]
                if key[1] == "BONOS" and not both:
                    dispatch.record(request, at, "BEFORE_REST", DEFERRED)
                elif key[1] != "ACCIONES":
                    reason = _refresh_iol_trade_before_dispatch(reader, key, "IOL_TRADE_SAMPLE_ABSENT", None, clock)
                    dispatch.record(request, at, "TRADE_REFRESH", reason)
                else:
                    quote = Quote(key[0], key[1], key[4], 100, 99, 101, 10, 10, at, currency=key[3], market=key[2],
                                  last_kind="TRADE", trade_at=at, book_at=at, metadata_source="IOL_REST",
                                  iol_trade_evidence=dict(identity=list(key), gateway_generation=generation))
                    pairs.append(paired_sample(quote, key))
                    dispatch.record(request, at, "PAPER_ENTRY", "PAPER_BROKER_CALLED", read_started=True,
                                    trade_at=at, book_at=at, quote_at=at, fresh_pair=True, allow_new_openings=True)
            outcomes = dispatch.finish(at)
            scan.update(selected=dict(Counter(k[1] for k in keys)), outcomes=outcomes,
                        fresh_pair_identities=[p[0] for p in pairs], scanner_turns=scanner_turns(outcomes, {}))
            outcomes[1].update(changes or {})
            if reorder:
                pairs.reverse()

        return window(fault=mixed, counts=(1, 1, 1), database=database)

    def test_pending_subscription_and_deferred_tail_preserve_only_served_pairs(self):
        import sqlite3
        from rc6_dynamic_universe.iol_capacity import measured_dispatch, paper_capacity
        from tests.test_rc6_299_capacity import AT as clock

        with TemporaryDirectory() as work:
            database = Path(work) / "receipts.db"
            cycles, owner = self.mixed_window(database=database)
            result = paper_capacity(cycles, owner, cycles[-1]["budget"], as_of=clock)
            self.assertEqual(result["safe_limit"], 3)
            self.assertEqual(result["observation"]["distinct_pairs_per_cycle"], [4, 4, 4])
            self.assertEqual(result["observation"]["deferred_before_rest"], 1)
            self.assertEqual(len(result["measured_identities"]), 4)
            self.assertIs(cycles[1]["complete"], False)
            self.assertEqual(cycles[1]["funded_dispatch"]["started"], 4)
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id").fetchall()
            measured = measured_dispatch(rows, engine="SCANNER", source_sha="e"*40, source_tree="f"*40, now=clock)
            families = measured["cycles"][1]["families"]
            for family, expected in (("ACCIONES", [4, 4, 4, 0]), ("OBLIGACIONES", [1, 0, 0, 0]),
                                     ("BONOS", [1, 0, 0, 1])):
                self.assertEqual([families[family][k] for k in ("selected", "started", "fresh", "deferred")], expected)
            start, end, raw = rows[1]
            rows[1] = (start, end, raw.replace("DNC5O", "OTHER"))
            tampered = measured_dispatch(rows, engine="SCANNER", source_sha="e"*40, source_tree="f"*40, now=clock)
            self.assertEqual(tampered["state"], "NO_VERIFICADO")
        expired, owner = self.mixed_window(expired=True)
        other = paper_capacity(expired, owner, expired[-1]["budget"], as_of=clock)
        self.assertEqual(other["safe_limit"], 3)
        self.assertEqual(other["observation"]["deferred_before_rest"], 1)

    def test_no_credit_for_unverified_waits_exit_or_conflicting_evidence(self):
        from rc6_dynamic_universe.iol_capacity import safe_iol_capacity
        from tests.test_rc6_299_capacity import AT as clock

        for mutation in ({"priority": "OPENED_CRITICAL"}, {"planned_turn": "EXIT"},
                         {"scanner_turn": "DEFERRED"}, {"read_started": True}, {"fresh_pair": True},
                         {"trade_at": clock.isoformat()}, {"book_at": clock.isoformat()},
                         {"quote_at": clock.isoformat()}, {"started_at": clock.isoformat()},
                         {"identity": FIRST}, {"first_veto": "NOT_READY"}, {"stage": "QUOTE_READ"},
                         {"allow_new_openings": True}, {"source_evidence": {}}, {"stage": "NOT_DISPATCHED"},
                         *({"reason": code, "first_veto": code} for code in
                           ("NOT_READY", "SCOPE_DENIED", "TRADE_CLOCK_UNVERIFIED", "IOL_HTTP_401", "IOL_HTTP_429"))):
            with self.subTest(mutation=mutation):
                cycles, _ = self.mixed_window(mutation)
                self.assertNotIn("funded_dispatch", cycles[1])
                self.assertEqual(safe_iol_capacity(cycles, as_of=clock)["safe_limit"], 0)
        for conflict in (dict(both=True), dict(reorder=True)):
            cycles, _ = self.mixed_window(**conflict)
            self.assertNotIn("funded_dispatch", cycles[1])

    def test_reconcile_funded_turns_with_the_registered_batch_limit(self):
        import sqlite3
        from rc6_dynamic_universe.iol_capacity import measured_dispatch, read_cycles, safe_iol_capacity
        from tests.test_rc6_299_capacity import AT as clock, window

        with TemporaryDirectory() as work:
            database = Path(work) / "receipts.db"
            window(database=database)
            with closing(sqlite3.connect(database)) as db:
                raw, = db.execute("SELECT detail FROM universe_cycle_metrics WHERE id=2").fetchone()
                detail = json.loads(raw[raw.index("{"):])
                plan = detail["active_plan"]
                self.assertEqual(len(detail["paper_family_scan"]["outcomes"]), 6)
                self.assertEqual(detail["iol_capacity_cycle"]["funded_dispatch"]["started"], 4)
                ceiling = plan["iol_rest_budget"]["scanner_batch_limit"]
                for limit in (6, ceiling, 1, 4, True, "6", ceiling + 1, None):
                    with self.subTest(limit=limit):
                        if limit is None:
                            del plan["iol_dispatch_limit"]
                        else:
                            plan["iol_dispatch_limit"] = limit
                        db.execute("UPDATE universe_cycle_metrics SET detail=? WHERE id=2", (json.dumps(detail),))
                        rows = db.execute("SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id").fetchall()
                        view = measured_dispatch(rows, engine="SCANNER", source_sha="e"*40, source_tree="f"*40, now=clock)
                        result = safe_iol_capacity(read_cycles(db), as_of=clock)
                        valid = limit in (6, ceiling)
                        self.assertEqual(view["state"], "OBSERVED" if valid else "NO_VERIFICADO")
                        self.assertEqual(result["safe_limit"], 3 if valid else 0)
                        if not valid:
                            self.assertEqual(result["status"], view["state"])

    def test_legacy_complete_receipts_do_not_require_a_funded_batch_limit(self):
        import sqlite3
        from rc6_dynamic_universe.iol_capacity import read_cycles, safe_iol_capacity
        from tests.test_rc6_299_capacity import AT as clock, window

        with TemporaryDirectory() as work:
            database = Path(work) / "legacy.db"
            window(database=database, partial=False, counts=(1, 1, 1))
            with closing(sqlite3.connect(database)) as db:
                for row_id, raw in db.execute("SELECT id,detail FROM universe_cycle_metrics").fetchall():
                    detail = json.loads(raw[raw.index("{"):])
                    del detail["iol_capacity_cycle"]["funded_dispatch"], detail["active_plan"]
                    db.execute("UPDATE universe_cycle_metrics SET detail=? WHERE id=?", (json.dumps(detail), row_id))
                self.assertEqual(safe_iol_capacity(read_cycles(db), as_of=clock)["safe_limit"], 3)

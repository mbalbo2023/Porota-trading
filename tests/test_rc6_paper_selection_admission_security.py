"""PAPER selector advisories must not bypass factual entry or EXIT.

Synthetic SQLite/quotes only. No provider, broker transport or live workspace.
The report-reader/digest tests are covered by the producer/consumer suites;
these tests target the independently clocked downstream scanner/broker gate.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

import bf_production_paper_observer as observer
from be_paper_engine import D, PaperBroker, PaperStore, Quote
from rc6_dynamic_universe import iol_capacity

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
OWNER = "1" * 64
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
REQ = (KEY[0], KEY[1], KEY[4])


def clock(offset):
    return (NOW + timedelta(seconds=offset)).isoformat()


def selected_plan():
    # A promoted observation in a spare HOT turn; it is *not* in the
    # independent opening basket and therefore cannot authorize by membership.
    plan = {
        "feasible": True, "opening_identities": [],
        "read_scopes": [{"request": REQ, "identity": KEY, "priority": "STRATEGY_HOT"}],
        "iol_signal_observation": [REQ],
        "iol_equity_owner": OWNER, "iol_ranking_at": clock(-20),
        "iol_paper_selection": {"status": "APPLIED", "expires_at": clock(30)},
        "iol_equity_turns": [{
            "identity": KEY, "strategy_source_at": clock(-25), "book_at": clock(-24),
            "sampled_clocks": [clock(-25), clock(-24), clock(-23)],
        }],
    }
    return plan


@pytest.mark.parametrize("case", [
    "valid_new_pair", "missing_pair", "unconfirmed_pair", "wrong_owner", "wrong_currency",
    "wrong_market", "wrong_settlement", "wrong_symbol", "wrong_family",
    "same_trade", "same_book", "same_receipt", "receipt_before_ranking",
    "future_receipt", "future_book", "stale_pair", "stale_plan_source",
    "expiry_boundary", "future_sample", "unfunded_plan", "hold", "session_veto",
    "legacy_shadow_key",
])
def test_paper_own_selection_requires_independent_funded_book_and_trade(monkeypatch, case):
    monkeypatch.setattr(observer, "now_iso", lambda: clock(0))
    plan = selected_plan()
    pair = [list(KEY), clock(-2), clock(-1), clock(0), OWNER]
    confirmed, session = True, (True, "")
    if case == "missing_pair":
        pair = None
    if case == "unconfirmed_pair":
        confirmed = False
    if case == "wrong_owner":
        pair[4] = "2" * 64
    if case == "wrong_currency":
        pair[0][3] = "USD_MEP"
    if case == "wrong_market":
        pair[0][2] = "A3"
    if case == "wrong_settlement":
        pair[0][4] = "INMEDIATA"
    if case == "wrong_symbol":
        pair[0][0] = "YPFD"
    if case == "wrong_family":
        pair[0][1] = "BONOS"
    if case == "same_trade":
        pair[1] = clock(-25)
    if case == "same_book":
        pair[2] = clock(-24)
    if case == "same_receipt":
        pair[1:4] = [clock(-25), clock(-24), clock(-23)]
    if case == "receipt_before_ranking":
        pair[1:4] = [clock(-23), clock(-22), clock(-21)]
    if case == "future_receipt":
        pair[3] = clock(1)
    if case == "future_book":
        pair[2] = clock(1)
    if case == "stale_pair":
        pair[1:4] = [clock(-123), clock(-122), clock(-121)]
    if case == "stale_plan_source":
        plan["iol_equity_turns"][0]["strategy_source_at"] = clock(-121)
    if case == "expiry_boundary":
        plan["iol_paper_selection"]["expires_at"] = clock(0)
    if case == "future_sample":
        plan["iol_equity_turns"][0]["sampled_clocks"][-1] = clock(1)
    if case == "unfunded_plan":
        plan["feasible"] = False
    if case == "hold":
        monkeypatch.setattr(iol_capacity, "paper_entry_hold_reason", lambda _: "TEST_OPERATOR_HOLD")
    if case == "session_veto":
        session = (False, "TEST_SESSION_VETO")
    if case == "legacy_shadow_key":
        plan["iol_shadow_selection"] = plan.pop("iol_paper_selection")
    before = deepcopy(plan)
    options = observer._scanner_quote_entry_options(
        REQ, focus={"matched": []}, feasibility={"active_plan": plan, "feasible": plan["feasible"]},
        confirmed_pair=confirmed, cedear_window=session, pair=pair)
    assert options["allow_new_openings"] is (case == "valid_new_pair")
    assert plan == before  # no grandfathering, no refreshed authority or clock


def quote(at, price="100"):
    p = D(price)
    return Quote(KEY[0], KEY[1], KEY[4], p, p-D(".1"), p+D(".1"),
                 D("1000"), D("1000"), at,
                 market=KEY[2], currency=KEY[3], metadata_source="TEST_FIXTURE",
                 trade_at=at, book_at=at, last_kind="TRADE")


def assert_ledger(store, *, buys, sells, open_count):
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_fills WHERE side='BUY_SIMULATED'").fetchone()[0] == buys
        assert db.execute("SELECT COUNT(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == sells
        assert db.execute("SELECT COUNT(*) FROM paper_positions WHERE status='OPEN'").fetchone()[0] == open_count
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def test_selection_observation_with_buy_score_never_becomes_fill(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setattr(observer, "now_iso", lambda: clock(0))
    store = PaperStore(str(tmp_path/"observation.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    broker = PaperBroker(store, initial_cash="10000")
    plan = selected_plan()
    options = observer._scanner_quote_entry_options(
        REQ, focus={"matched": []}, feasibility={"active_plan": plan, "feasible": True},
        confirmed_pair=True, cedear_window=(True, ""), pair=None)
    assert options["observation_only"] and not options["allow_new_openings"]
    monkeypatch.setattr(broker, "decide", lambda _: ("BUY", D(".99"), "TEST_BUY_SIGNAL", {}))
    broker.on_quote(quote(clock(0)), **options)
    assert_ledger(store, buys=0, sells=0, open_count=0)


def test_paper_selection_not_an_admission_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setattr(observer, "now_iso", lambda: clock(0))
    store = PaperStore(str(tmp_path/"canonical-fixture.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    broker = PaperBroker(store, initial_cash="10000", clock_fn=lambda: clock(0))
    plan = selected_plan()
    options = observer._scanner_quote_entry_options(
        REQ, focus={"matched": []}, feasibility={"active_plan": plan, "feasible": True},
        confirmed_pair=True, cedear_window=(True, ""),
        pair=[list(KEY), clock(-2), clock(-1), clock(0), OWNER])
    assert options["allow_new_openings"]  # scanner signal-budget permission only.
    result = broker._open(quote(clock(0)), D(".99"), {})
    assert result == (False, "PAPER_ADMISSION_GUARD_MISSING", None)
    assert_ledger(store, buys=0, sells=0, open_count=0)


def test_exit_remains_first_when_selection_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setattr(observer, "now_iso", lambda: clock(60))
    store = PaperStore(str(tmp_path/"exit.db"))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    broker = PaperBroker(store, initial_cash="10000")
    # Fixture entry, independent of selector. Then exercise the real on_quote
    # dispatch/spot EXIT path with a denied selection and a fresh take-profit book.
    opened, reason, paper_id = broker._open(quote(clock(0)), D(".8"), {})
    assert opened, reason
    position, = store.open_positions()
    assert position["paper_id"] == paper_id
    plan = selected_plan()
    plan.pop("iol_paper_selection")  # unavailable producer / no fallback
    options = observer._scanner_quote_entry_options(
        REQ, focus={"matched": []}, feasibility={"active_plan": plan, "feasible": True},
        confirmed_pair=True, cedear_window=(True, ""), pair=None)
    assert not options["allow_new_openings"]
    monkeypatch.setattr(broker, "decide", lambda _: pytest.fail("EXIT must run before signal"))
    fresh = quote(clock(60), str(D(position["target_price"]) + D("1")))
    broker.on_quote(fresh, **options)
    assert_ledger(store, buys=1, sells=1, open_count=0)

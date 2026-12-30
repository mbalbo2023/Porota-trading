"""FCI open before a Spot/Futures order must consume the same shared limits."""
from decimal import Decimal

import pytest

from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
from tests.test_rc6_final_shared_risk import (
    admit, default_native_policy, future_quote, make_broker, spot_quote,
)
from tests.test_rc6_fund_paper_allocator import STAMP, fixture


AT = "2026-10-27T12:00:00-03:00"
PRINCIPAL = Decimal("1000")


@pytest.fixture(params=["ACCIONES", "FUTUROS"])
def entry(tmp_path, default_native_policy, request):
    broker = make_broker(tmp_path, [AT])
    if request.param == "ACCIONES":
        return broker, spot_quote(AT), Decimal("1000.2")
    return broker, future_quote(AT, symbol="DLR/NOV26"), Decimal("1500500")


def subscribe(broker):
    # Use the real event ledger and the same prefix as the cash-parking adapter.
    evidence, _ = fixture()
    key = FCI_PARKING_PREFIX + AT[:10]
    receipt = broker.family_paper.subscribe_fund(
        evidence.class_evidence.terms, lifecycle_id=key, event_id=key + ":subscribe",
        amount=PRINCIPAL, occurred_at=STAMP,
        cash_guard=lambda db: broker._cash(STAMP, "ARS", connection=db, for_execution=True))
    assert receipt["state"] == "SUBSCRIBE_REQUESTED" and receipt["real_routes_used"] == []


def assert_only_fund(broker):
    assert broker._cash(AT, "ARS") == broker.initial_cash - PRINCIPAL
    assert portfolio_capacity(broker, "ARS", AT).open_stop_risk == PRINCIPAL
    with broker.store.connect() as db:
        for table in ("paper_positions", "paper_fills", "paper_future_positions"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_fund_exposure_counts_once_at_the_boundary(entry):
    broker, quote, notional = entry
    subscribe(broker)
    broker.max_total_exposure_pct = (notional + PRINCIPAL - Decimal("0.01")) / broker.initial_cash
    result, detail = admit(broker, quote)
    assert not result[0], result
    if quote.asset_class == "ACCIONES":
        assert "exposición" in result[1] or "exposicion_total" in result[1]
        assert Decimal(detail["qty_by_total_cap"]) == 0
    else:
        assert result[1] == "FUTURES_CAPITAL_LIQUIDITY_OR_RISK_INSUFFICIENT"
    assert_only_fund(broker)
    broker.max_total_exposure_pct = (notional + PRINCIPAL) / broker.initial_cash
    result, detail = admit(broker, quote)
    assert result[0], result
    assert Decimal(detail["qty_by_total_cap"]) == 1


def test_fund_counts_towards_existing_emergency_guard(entry, monkeypatch):
    broker, quote, _ = entry
    subscribe(broker)
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "1")
    result, _ = admit(broker, quote)
    assert result == (False, "EMERGENCY_POSITION_CAP", None)
    assert_only_fund(broker)


@pytest.mark.parametrize("guard", ["exposure", "count"])
def test_fund_committed_between_sizing_and_lock_is_rechecked(entry, monkeypatch, guard):
    broker, quote, notional = entry
    if guard == "count":
        monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "1")
    else:
        broker.max_total_exposure_pct = (notional + PRINCIPAL - Decimal("0.01")) / broker.initial_cash
    triggered = False

    # Simulate a competing worker after the preview, before BEGIN IMMEDIATE.
    from be_paper_engine import PaperBroker
    exposure = PaperBroker._future_exposure

    def inject_after_preview(self, *args, **kwargs):
        nonlocal triggered
        result = exposure(self, *args, **kwargs)
        if not triggered:
            triggered = True
            subscribe(broker)
        return result

    monkeypatch.setattr(PaperBroker, "_future_exposure", inject_after_preview)
    result, _ = admit(broker, quote)
    assert triggered and not result[0], result
    if guard == "count":
        assert result[1] == "EMERGENCY_POSITION_CAP"
    elif quote.asset_class == "FUTUROS":
        assert result[1] == "FUTURES_TOTAL_EXPOSURE_CAP"
    else:
        assert "exposición cambiaron" in result[1]
    assert_only_fund(broker)


def test_fund_payment_does_not_rewrite_prior_risk_or_other_currency(tmp_path):
    from tests.test_rc6_fund_paper_reconciler import complete_cycle
    store, broker, _, _ = complete_cycle(tmp_path)
    with store.connect() as db:
        def funds(at, currency="ARS"):
            return broker._admission_funds(currency, "2026-10-27T" + at + "+00:00", connection=db)

        assert funds("11:59:59") == (0, 0)
        assert funds("12:00:00") == (1, 1000)
        assert funds("12:00:00", "USD") == (1, 0)
        assert funds("12:06:01") == (1, 1000)
        assert funds("12:09:59") == (1, 1000)
        assert funds("12:10:00") == (0, 0)


def test_zero_lot_receipt_separates_shared_risk_trade_cap_and_depth(tmp_path, default_native_policy):
    import json
    broker = make_broker(tmp_path, [AT])
    broker.risk_pct = Decimal("0.0000001")
    quote = spot_quote(AT, depth="1")
    key = "synthetic:zero-lot"
    broker.store.add_quote(quote)
    assert broker.store.record_decision(key, quote, "BUY", Decimal("0.8"), "TEST", {})
    broker._finish_paper_decision(quote, key, "BUY", Decimal("0.8"), "TEST", {}, True, "")
    with broker.store.connect() as db:
        row, = db.execute("""SELECT g.final_result,g.reason,g.detail_json,s.payload_json
             FROM trade_gate_evaluations g JOIN decision_evidence_snapshots s USING(decision_key)""")
        assert row[0] == "BLOCKED" and "riesgo" in row[1]
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    detail = json.loads(row[2])
    limits = detail["size_diagnostics"]
    assert limits == json.loads(row[3])["inputs_used"]["size_diagnostics"]
    assert limits["insufficient_limits"] == ["riesgo", "profundidad"]
    assert Decimal(limits["concurrent_shortfall"]) == 0
    lot = Decimal(limits["minimum_stop_risk"])
    assert lot == Decimal("35.7800")
    assert Decimal(limits["trade_shortfall"]) == lot - Decimal(detail["per_trade_risk_budget"])
    assert Decimal(limits["minimum_cash"]) == Decimal("1000.2") + Decimal(limits["entry_fee"])
    assert Decimal(limits["stop_exit_fee"]) > 0


@pytest.mark.parametrize("failure_at", ["preview", "lock"])
def test_unverifiable_fund_book_rejects_without_opening_or_crashing(entry, monkeypatch, failure_at):
    broker, quote, _ = entry
    subscribe(broker)
    native = broker._admission_funds

    def failed_snapshot(currency, at, *, connection):
        target = "lock" if connection.in_transaction else "preview"
        if target == failure_at:
            raise ValueError("FCI_RISK_OPENING_INVALID")
        return native(currency, at, connection=connection)

    monkeypatch.setattr(broker, "_admission_funds", failed_snapshot)
    result, _ = admit(broker, quote)
    assert result == (False, "FCI_RISK_OPENING_INVALID", None)
    assert_only_fund(broker)


def test_global_preview_guard_rejects_fci_before_sizing(entry, monkeypatch):
    broker, quote, _ = entry
    subscribe(broker)
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "1")

    def forbidden_sizing(*args, **kwargs):
        pytest.fail("An already-full global position cap must reject before sizing")

    method = "_future_cost" if quote.asset_class == "FUTUROS" else "_quantity_in_budget"
    monkeypatch.setattr(broker, method, forbidden_sizing)
    result, detail = admit(broker, quote)
    assert result == (False, "EMERGENCY_POSITION_CAP", None)
    assert detail["emergency_position_preview"] == {
        "spot": 0, "futures": 0, "funds": 1, "total": 1, "cap": 1,
        "as_of": AT,
    }
    assert_only_fund(broker)


def test_future_locked_emergency_cap_counts_other_currency(tmp_path, default_native_policy, monkeypatch):
    # The current live DLR authority is ARS. This isolated projection fixture
    # exercises the generic global count contract without inventing a live USD
    # instrument, trading data, or permission to open one.
    import rc6_paper_family_lifecycle as lifecycle

    broker = make_broker(tmp_path, [AT])
    quote = future_quote(AT, symbol="DLR/NOV26")
    broker.store.add_quote(quote)
    native = lifecycle.future_positions

    def project(store, currency=None, **kwargs):
        rows = native(store, currency, **kwargs)
        if currency is None:
            return rows + [{"currency": "USD", "symbol": "OTHER_CURRENCY_SYNTHETIC"}]
        return rows

    monkeypatch.setattr(lifecycle, "future_positions", project)
    # Only the global cross-currency count is synthetic. Preserve the real
    # currency-scoped DailyRisk and capacity evaluation under the same lock.
    with broker.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        detail = {}
        result = broker._future_locked_admission(
            quote, AT, Decimal("1500500"), 1, Decimal("100"),
            connection=db, features=detail)
        assert result == "EMERGENCY_POSITION_CAP"
        assert detail["emergency_position_locked"] == {
            "spot": 0, "futures": 1, "funds": 0, "total": 1, "cap": 1,
            "as_of": AT,
        }
        detail = {}
        result = broker._future_locked_admission(
            quote, AT, Decimal("1500500"), 2, Decimal("100"),
            connection=db, features=detail)
        assert result == ""
        assert detail["risk_capital_locked_source"] == "EXACT_DAILY_EQUITY_CAPPED_AT_INITIAL"
        assert Decimal(detail["risk_capital_locked"]) == broker.initial_balances["ARS"]
        assert db.execute("SELECT COUNT(*) FROM paper_future_positions").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_fci_position_limits_use_visible_payment_clock(tmp_path, monkeypatch):
    from rc6_fund_paper_runtime import _position_limits
    from tests.test_rc6_fund_paper_reconciler import complete_cycle

    store, broker, _, _ = complete_cycle(tmp_path)
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "1")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="FCI_EMERGENCY_POSITION_CAP"):
            _position_limits(broker, db, at="2026-10-27T12:09:59+00:00", spot_count=0, future_count=0)
        result = _position_limits(broker, db, at="2026-10-27T12:10:00+00:00", spot_count=0, future_count=0)
        assert result["open_positions_before_entry"] == 0


def test_orphan_fund_parent_cannot_become_free_global_slot(entry):
    broker, quote, _ = entry
    subscribe(broker)
    with broker.store.connect() as db:
        db.execute("DELETE FROM paper_family_lifecycle_events WHERE family='FCI'")
        with pytest.raises(ValueError, match="FCI_POSITION_LEDGER_UNVERIFIED"):
            broker._admission_fund_count(AT, connection=db)
    result, _ = admit(broker, quote)
    assert result[0] is False
    with broker.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM paper_future_positions").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("configured, expected", [("AUTO", (10, "DERIVED")), ("7", (7, "OVERRIDE"))])
def test_global_cap_is_identical_for_runtime_broker_strategy_risk_overrides(tmp_path, monkeypatch, configured, expected):
    from bv_paper_runtime import broker_from_environment
    from be_paper_engine import PaperStore
    from rc6_fund_paper_runtime import _position_limits

    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    monkeypatch.setenv("PAPER_SCALPING_RISK_PER_TRADE", "0.001")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "2.0")
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", configured)
    store = PaperStore(str(tmp_path / "cap.db"))
    regular = broker_from_environment(store)
    scalping = broker_from_environment(store, risk_pct="0.001")
    assert regular.risk_pct == Decimal("0.002")
    assert scalping.risk_pct == Decimal("0.001")
    assert regular._emergency_position_cap() == scalping._emergency_position_cap() == expected
    for broker in (regular, scalping):
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cap, source = expected
            receipt = _position_limits(broker, db, at=AT, spot_count=cap - 1, future_count=0)
            assert receipt["emergency_position_cap"] == cap
            assert receipt["emergency_position_cap_source"] == source
            with pytest.raises(ValueError, match="FCI_EMERGENCY_POSITION_CAP"):
                _position_limits(broker, db, at=AT, spot_count=cap, future_count=0)


def test_spot_and_future_preview_use_common_cap_not_local_trade_risk(entry, monkeypatch):
    broker, quote, _ = entry
    broker.risk_pct = Decimal("0.001")
    broker.emergency_reference_risk_pct = "0.002"
    broker.daily_risk.soft_limit_pct = Decimal("2.0")

    def preview(at, cap, features):
        assert cap == 10
        return "EMERGENCY_POSITION_CAP"

    monkeypatch.setattr(broker, "_emergency_position_preview", preview)
    result, detail = admit(broker, quote)
    assert result == (False, "EMERGENCY_POSITION_CAP", None)
    assert detail["emergency_position_reference_risk_fraction"] == "0.002"


@pytest.mark.parametrize("reference, configured", [("0", "AUTO"), ("invalid", "AUTO"), ("0.002", "0"), ("0.002", "invalid")])
def test_invalid_global_cap_configuration_blocks_native_admission(entry, monkeypatch, reference, configured):
    broker, quote, _ = entry
    broker.emergency_reference_risk_pct = reference
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", configured)
    result, _ = admit(broker, quote)
    assert result == (False, "EMERGENCY_POSITION_CAP_CONFIG_INVALID", None)

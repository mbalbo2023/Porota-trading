"""MERV's normal IOL scanner and ledger with a released PAPER cost model."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from threading import Event
from types import SimpleNamespace

import pytest

from be_paper_engine import PaperBroker, PaperStore
import bf_production_paper_observer as observer
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
import bu_instrument_catalog as catalog
import rc6_paper_admission_gate as admission
from rc6_iol_market_gateway import IOLGatewayMarketReader
from rc6_performance import costs
import rc6_etf_native_paper_model as model
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register

AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)


class Clock(datetime):
    value = AT

    @classmethod
    def now(cls, tz=None):
        return cls.value.astimezone(tz) if tz else cls.value.replace(tzinfo=None)


def preopen_fixture(tmp_path, monkeypatch):
    """Normal publication/interlock with modeled operator consent, no fee stub."""
    receipt = tmp_path / "preopen.json"
    release = tmp_path / "release.json"
    candidate = "a" * 40
    release.write_text(json.dumps({"candidate_sha": candidate, "validation_status": "VALIDATED_RUNTIME",
                                   "mode": "PRODUCTION_PAPER", "real_orders_sent": 0}))
    monkeypatch.setattr(admission, "evaluate_rearm", lambda **_: (True, "", {}))
    check = admission.admission_status
    monkeypatch.setattr(admission, "admission_status", lambda: check(
        now=Clock.value, candidate_sha=candidate, receipt_path=receipt))
    assert admission.admission_status()[0] is False
    start = AT.astimezone(admission.TZ).replace(hour=10, minute=21)
    observed = admission.publish_preopen(
        {"status": "GREEN", "phase": "T_MINUS_10", "checks": {"observer_db": {"market_provider": "IOL_REST"}}},
        now=start, state_path=release, receipt_path=receipt)
    assert observed["status"] == "GO_PAPER_SCALPING"
    assert admission.admission_status() == (True, "")


@pytest.mark.parametrize("term", ["INMEDIATA", "A-24HS"])
def test_model_is_exact_dated_and_frozen_not_an_account_tariff(term):
    key = ("MERV", "ETFS", "BYMA", "ARS", term)
    before = datetime.fromisoformat(model.KNOWN_AT) - timedelta(microseconds=1)
    old = costs.paper_cost_contract(key[1], key[3], before, symbol=key[0], market=key[2],
                                    settlement=key[4], market_data_channel="IOL_REST")
    assert old.binding_error(before) == "COST_COMPONENT_UNKNOWN:commission"
    live = costs.paper_cost_contract(key[1], key[3], AT, symbol=key[0], market=key[2],
                                     settlement=key[4], market_data_channel="IOL_REST")
    assert live.binding_error(AT) == ""
    receipt = live.diagnostic()
    assert receipt["paper_model"]["schema"] == model.SCHEMA
    assert receipt["paper_model"]["assumptions"]["cost_upper_bound_proved"] is False
    assert receipt["account_terms"] == "NO_VERIFICADO"
    assert receipt["market_data"]["identity"] == list(key)
    assert receipt["tariff_provenance"]["tariff_channel"] == "PAPER_MODEL_NOT_ACCOUNT_TARIFF"
    assert costs.VersionedPaperCostContract.from_diagnostic(receipt) == live
    assert live.binding_error(before) == "COST_POLICY_NOT_KNOWN_OR_EFFECTIVE"
    for changes in ({"commission": Decimal(".001")}, {"minimum_commission": Decimal(10)},
                    {"fx_rate": Decimal(2)}, {"known_at": before.isoformat()},
                    {"market_data_identity": ("SPY", "ETFS", "BYMA", "ARS", term)}):
        with pytest.raises(ValueError, match="ETF_NATIVE_MODEL_POLICY_OR_SCOPE_CHANGED"):
            replace(live, **changes)


@pytest.mark.parametrize("key", [
    ("SPY", "ETFS", "BYMA", "ARS", "A-24HS"),
    ("MERV", "ETFS", "NASDAQ", "USD", "A-24HS"),
    ("MERVD", "ETFS", "BYMA", "USD", "A-24HS"),
    ("MERV", "ETFS", "BYMA", "USD_MEP", "A-24HS"),
    ("MERV", "ETFS", "BYMA", "ARS", "UNKNOWN"),
])
def test_model_never_fills_unknown_etf_identity_or_fx(key):
    assert not model.available(key, AT)
    with pytest.raises(ValueError, match="ETF_NATIVE_MODEL_EXACT_LOCAL_VARIANT_REQUIRED"):
        model.cost_contract(key, AT)
    result = costs.paper_cost_contract(key[1], key[3], AT, symbol=key[0], market=key[2],
                                       settlement=key[4], market_data_channel="IOL_REST")
    assert result.binding_error(AT)
    assert "paper_model" not in result.diagnostic()


@pytest.mark.parametrize(("term", "overnight"), [
    pytest.param("INMEDIATA", False, id="T0_SAME_DAY"),
    pytest.param("A-24HS", False, id="T1_SAME_DAY"),
    pytest.param("INMEDIATA", True, id="T0_NEXT_DAY"),
    pytest.param("A-24HS", True, id="T1_NEXT_DAY"),
])
def test_native_merv_scanner_entry_partial_restart_exit_without_test_fee_override(
        tmp_path, tmp_path_factory, monkeypatch, term, overnight):
    from bv_paper_runtime import _collect_iol_exit_round
    from cd_spot_ledger import partition

    key = ("MERV", "ETFS", "BYMA", "ARS", term)
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setattr(Clock, "value", AT)
    monkeypatch.setattr(admission, "datetime", Clock)
    preopen_fixture(tmp_path, monkeypatch)
    assert key in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, advance):
        http.now = AT
        http.responses["MERV"] = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                                  "asset_type": "FONDOS COTIZ.", "units_per_lot": 1,
                                  "trading_info": {"minimum_investment": 1},
                                  "description": "ETF gForce MSCI MERVAL FCIA"}
        register(client, "scanner")
        register(client, "exit_reader")
        monkeypatch.setattr(observer, "now_iso", lambda: http.now.isoformat())

        def stream(key):
            return ({"trade_at": (http.now - timedelta(seconds=3)).isoformat(),
                     "received_at": (http.now - timedelta(seconds=2)).isoformat(),
                     "price": str(http.price), "shares": "100"}, "")

        server.trade_stream = SimpleNamespace(want=lambda key: None, observation=stream, state="SUBSCRIBED")
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        exits = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        broker = PaperBroker(store, clock_fn=lambda: http.now.isoformat(), ai_mode="OFF",
                             economics_mode="BINDING", target_gain_pct=".05",
                             session_policy=PaperSessionPolicy(), admission_guard=admission.paper_admission_guard)
        for minute in range(9):
            advance(60)
            http.now = AT + timedelta(minutes=minute)
            Clock.value = http.now
            http.price = 95 + minute
            q = observer._read_scanner_quote(scanner, store, *key[:2], key[-1], identity=key,
                                             priority="HOT", persist_iol=True)
            assert q.metadata_source == "IOL_REST" and not q.opening_block_reason
            assert q.contract.key == key
        assert admission.paper_admission_guard(q, store) == (True, "")
        assert admission.paper_admission_guard(replace(q, iol_trade_evidence=None), store)[0] is False
        stale = replace(q, book_at=(http.now - timedelta(seconds=121)).isoformat())
        assert admission.paper_admission_guard(stale, store)[0] is False
        with monkeypatch.context() as paused:
            paused.setattr(admission, "evaluate_rearm", lambda **_: (False, "OPERATOR_NO_GO", {}))
            assert admission.paper_admission_guard(q, store)[0] is False
        assert broker.decide(q)[0] == "BUY"
        broker.on_quote(q)
        position, = store.open_positions()
        features = json.loads(position["features_json"])
        frozen = features["economics"]["cost_contract"]
        assert frozen["paper_model"] == model.manifest()
        assert features["economics"]["passed"] is True
        constraint = features["native_etf_minimum_locked"]
        assert constraint == features["native_etf_minimum_preview"]
        assert constraint["minimum_investment"] == "1" and constraint["passed"] is True
        assert constraint["identity"] == list(key) and constraint["currency"] == "ARS"
        policy = costs.VersionedPaperCostContract.from_diagnostic(frozen)
        quantity = Decimal(position["quantity"])
        buy_notional = Decimal(position["entry_price"]) * quantity
        assert Decimal(position["entry_cost"]) == policy.leg_cost(buy_notional, decision_at=http.now)
        assert catalog.lookup(store, "MERV", "ETFS", term, market="BYMA", currency="ARS")["raw"][
            "_discovery_source"] == "BYMA_PUBLIC_COMPLEMENTARY"

        def collect():
            return _collect_iol_exit_round(exits, store, PaperSessionPolicy(), http.now, Event(),
                                           beat=lambda: None, deadline_seconds=5)[0]

        http.now += timedelta(minutes=1)
        Clock.value = http.now
        advance(60)
        http.price = float(Decimal(position["target_price"]) + 1)
        http.overrides["depth"] = {"bids": [{"price": http.price - .1, "size": 10}],
                                    "asks": [{"price": http.price + .1, "size": 10000}]}
        assert collect() == "READY"
        supervisor = PositionExitSupervisor(broker, clock_fn=lambda: http.now.isoformat())
        result = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert result.state == "EXIT_PARTIAL", result
        remaining, = PaperStore(store.path).open_positions()
        assert Decimal(remaining["quantity"]) == quantity - 1

        # A new fee producer/environment must not reprice an existing lot.
        monkeypatch.setattr(costs, "paper_cost_contract", lambda *a, **k: pytest.fail("current fee at historical exit"))
        restarted = PaperBroker(PaperStore(store.path), clock_fn=lambda: http.now.isoformat(), ai_mode="OFF",
                                economics_mode="BINDING", session_policy=PaperSessionPolicy(),
                                admission_guard=admission.paper_admission_guard)
        http.now += timedelta(days=1) if overnight else timedelta(minutes=1)
        advance(60)
        http.overrides["depth"] = {"bids": [{"price": http.price - .1, "size": 10000}],
                                    "asks": [{"price": http.price + .1, "size": 10000}]}
        assert collect() == "READY"
        done = PositionExitSupervisor(restarted, clock_fn=lambda: http.now.isoformat()).supervise(
            remaining, store.latest_quote(remaining), http.now.isoformat())
        assert done.state == "CLOSED", done
        with store.connect() as db:
            root = db.execute("SELECT * FROM paper_positions").fetchone()
            rem, slices = partition(db, root)
            assert rem is None and len(slices) == 2
            assert sum((Decimal(s["quantity"]) for s in slices), Decimal(0)) == quantity
            assert sum((Decimal(s["entry_cost"]) for s in slices), Decimal(0)) == Decimal(position["entry_cost"])
            assert sum((Decimal(s["net_pnl"]) for s in slices), Decimal(0)) == Decimal(root["net_pnl"])
            sold = Decimal(0)
            for part in slices:
                same_day = datetime.fromisoformat(part["closed_at"]).date() == datetime.fromisoformat(position["opened_at"]).date()
                fee, _ = policy.sale_cost(buy_notional=buy_notional, buy_quantity=quantity,
                    sell_notional=Decimal(part["exit_price"]) * Decimal(part["quantity"]),
                    sell_quantity=Decimal(part["quantity"]), sold_quantity=sold,
                    bought_at=position["opened_at"], decision_at=part["closed_at"], intraday_eligible=same_day)
                assert Decimal(part["exit_cost"]) == fee
                sold += Decimal(part["quantity"])
            if overnight:
                last, = slices[-1:]
                assert Decimal(last["exit_cost"]) == policy.leg_cost(
                    Decimal(last["exit_price"]) * Decimal(last["quantity"]), decision_at=last["closed_at"])
            assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 3
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("currency", "USD", "IOL_ASSET_CURRENCY_UNVERIFIED"),
    ("asset_type", "ACCIONES", "IOL_ASSET_FAMILY_UNVERIFIED"),
    ("symbol", "MERVD", "IOL_REST_ASSET_IDENTITY_UNVERIFIED"),
])
def test_native_model_never_replaces_conflicting_provider_identity(
        tmp_path, tmp_path_factory, field, value, reason):
    from iol_rest_readonly_rc6 import IOLRestError
    key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, _):
        http.now = AT
        http.responses["MERV"] = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                                  "asset_type": "FONDOS COTIZ.", field: value}
        register(client, "scanner")
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        with pytest.raises(IOLRestError, match=reason):
            reader.observe(key, priority="HOT")
        assert http.calls == ["token", "MERV"]


def test_complementary_model_does_not_override_primary_currency_conflict(tmp_path):
    store = PaperStore(str(tmp_path / "identity.sqlite"))
    observer._support_schema(store)
    foreign = catalog.normalize_record({"ticker": "MERV", "type": "ETFS", "market": "NASDAQ",
                                        "currency": "USD", "_discovery_source": "PPI_PRIMARY"},
                                       "A-24HS", AT.isoformat(), "PRIMARY_CONFLICT_FIXTURE")
    with store.connect() as db:
        catalog.persist(db, foreign)
        before = tuple(db.execute("SELECT * FROM financial_instrument_catalog").fetchone())
    assert not catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    with store.connect() as db:
        assert tuple(db.execute("SELECT * FROM financial_instrument_catalog").fetchone()) == before


def _store_merv_stock_reference(store, at, *, attested):
    observer._support_schema(store)
    raw = {"ticker": "MERV", "type": "ACCIONES", "market": "BYMA", "currency": "ARS"}
    if attested:
        raw["settlement"] = "A-24HS"
    record = catalog.normalize_record(raw, "A-24HS", at.isoformat(), "MERV_STOCK_FIXTURE")
    with store.connect() as db:
        catalog.persist(db, record)
        catalog.sync_candidate_universe(db, at.isoformat())


def test_unattested_merv_stock_alias_does_not_block_the_etf_transport(tmp_path, tmp_path_factory):
    from bv_paper_runtime import _iol_gateway_scopes

    store = PaperStore(tmp_path / "paper.sqlite")
    _store_merv_stock_reference(store, AT, attested=False)
    legacy = ("MERV", "ACCIONES", "BYMA", "ARS", "A-24HS")
    etf = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    with store.connect() as db:
        before = tuple(db.execute("SELECT * FROM financial_instrument_catalog").fetchone())
    allowed, opened, references, verified_t1 = _iol_gateway_scopes(store, now=AT)
    assert legacy not in allowed["scanner"] and etf in allowed["scanner"]
    assert legacy in references  # Preserve the original PPI catalog for reference reads.
    assert not catalog.iol_spot_catalog(store, now=AT, identity=legacy, include_contracts=True)
    assert legacy not in catalog.iol_spot_catalog(store, now=AT)

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, etf) as (server, client, http, _):
        http.now = AT
        transport = ("MERV", "BCBA", "T1")
        received = []
        source_at = (AT - timedelta(seconds=3)).isoformat()
        tick = {"transport_key": list(transport), "trade_at": source_at,
                "received_at": (AT - timedelta(seconds=2)).isoformat(), "price": "100", "shares": "100"}
        server.trade_stream = SimpleNamespace(want_many=received.extend, want=lambda _: None,
                                              observation=lambda _: (tick, ""), state="SUBSCRIBED")
        server.refresh_scope(allowed, opened=opened, reference_allowed=references, verified_t1=verified_t1)
        register(client, "scanner")
        assert client.prepare_trades((etf,)) == 1
        assert received == [transport]
        assert client.trade_coverage((etf, legacy)) == [
            {"identity": list(etf), "state": "TRADE_OBSERVED", "trade_at": source_at},
            {"identity": list(legacy), "state": "SCOPE_DENIED"},
        ]
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        assert reader.observe(etf, priority="HOT").quote.asset_class == "ETFS"
    with store.connect() as db:
        assert tuple(db.execute("SELECT * FROM financial_instrument_catalog").fetchone()) == before
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0


@pytest.mark.parametrize(("at", "attested"), [
    (datetime(2026, 11, 3, 15, tzinfo=timezone.utc), False),
    (AT, True),
])
def test_etf_alias_filter_preserves_proven_stock_and_requires_a_known_fund_reference(tmp_path, at, attested):
    store = PaperStore(tmp_path / "paper.sqlite")
    _store_merv_stock_reference(store, at, attested=attested)
    legacy = ("MERV", "ACCIONES", "BYMA", "ARS", "A-24HS")
    etf = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    available = catalog.iol_spot_catalog(store, now=at, include_contracts=True)
    assert legacy in available
    assert (etf in available) == attested


def test_model_does_not_clear_another_catalog_block_or_bind_non_iol_fees():
    from copy import deepcopy
    key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    ref = catalog._iol_local_etf_reference(key)
    changed = deepcopy(ref)
    changed["capability"] = "CHANGED_REVIEW_REQUIRED"
    assert catalog.quote_terms(changed, now=AT, iol_live_settlement=True)["opening_block_reason"] == "CHANGED_REVIEW_REQUIRED"
    old = costs.paper_cost_contract("ETFS", "ARS", AT, symbol="MERV", market="BYMA", settlement="A-24HS")
    assert old.binding_error(AT) == "COST_COMPONENT_UNKNOWN:commission"


@pytest.mark.parametrize("family", ["ETFS", "ACCIONES"])
@pytest.mark.parametrize("units", [None, 0, 2, True, "NaN", "Infinity", "unverified"])
def test_native_unit_is_required_before_model_scanner_or_sizing(tmp_path, tmp_path_factory, units, family):
    from iol_rest_readonly_rc6 import IOLRestError
    key = ("MERV", family, "BYMA", "ARS", "A-24HS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, _):
        http.now = AT
        http.responses["MERV"] = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                                  "asset_type": "FONDOS COTIZ." if family == "ETFS" else "ACCIONES",
                                  "units_per_lot": units}
        register(client, "scanner")
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        with pytest.raises(IOLRestError, match="IOL_LOCAL_ETF_UNIT_UNVERIFIED") as error:
            reader.observe(key, priority="HOT")
        fact = error.value.scanner_evidence
        assert fact["unit_state"] == ("MISSING" if units is None else "CONFLICT_OR_INVALID")
        assert fact["term"] == key[4] and len(fact["asset_sha256"]) == 64
        from rc6_iol_market_gateway import _venue_rejection_digest
        digest = lambda k, f: _venue_rejection_digest("d"*64, "scanner", "asset", k, str(error.value), f)
        assert digest(key, fact) and not digest((*key[:4], "INMEDIATA"), fact)
        assert not digest(key, dict(fact, comment="private"))
        assert http.calls == ["token", "MERV"]


def test_canonical_replay_requires_every_normal_native_merv_cycle_and_no_skip(tmp_path):
    from xml.etree import ElementTree as ET
    from scripts import rc6_iol_offhost
    root = ET.Element("testsuite")
    cases = []
    for selector in rc6_iol_offhost.ETF_NATIVE_REQUIRED:
        path, _, name = selector.partition("::")
        cases.append(ET.SubElement(root, "testcase", classname=path.removesuffix(".py").replace("/", "."), name=name))
    path = tmp_path / "native-etf.xml"
    def proof():
        ET.ElementTree(root).write(path)
        return rc6_iol_offhost.summarize_focus(path, 0, gateway_ipc=True)["native_local_etf_paper"]
    result = proof()
    assert result["status"] == "PASS" and result["collected"] == result["executed"] == 4
    assert result["source"] == "NORMAL_IOL_SCANNER_FROZEN_MODEL_LEDGER"
    ET.SubElement(cases[0], "skipped")
    assert proof()["status"] == "FAIL" and proof()["skipped"] == 1
    root.remove(cases[0])
    assert proof()["status"] == "FAIL"
    assert rc6_iol_offhost.DOMAINS["native_local_etf_paper"] == (rc6_iol_offhost.ETF_NATIVE,)
    assert all(item in rc6_iol_offhost.PAPER_CYCLES["ETFS"][1] for item in rc6_iol_offhost.ETF_NATIVE_REQUIRED)


@pytest.mark.parametrize("family", ["ETFS", "ACCIONES"])
@pytest.mark.parametrize("trading", [
    {"lot_size": 10}, {"minimum_quantity": 10}, {"minimum_investment": 1000},
    {"lot_size": ".4"}, {"minimum_quantity": True}, {"lot_size": "NaN"},
])
def test_model_cannot_discard_known_native_quantity_constraints(family, trading):
    from rc6_iol_market_data import validate_asset_identity
    from iol_rest_readonly_rc6 import IOLRestError
    key = ("MERV", family, "BYMA", "ARS", "A-24HS")
    asset = {"symbol": "MERV", "market": "BCBA", "currency": "ARS", "type": family,
             "units_per_lot": 1, "provider_trading_info": trading}
    if family == "ETFS" and "minimum_investment" in trading:
        validate_asset_identity(asset, key)
        assert asset["provider_trading_info"]["minimum_investment"] == 1000
    else:
        with pytest.raises(IOLRestError, match="IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED"):
            validate_asset_identity(asset, key)
    validate_asset_identity({**asset, "provider_trading_info": {"lot_size": 1, "minimum_quantity": 1}}, key)
    # Integer units are also compatible with a native sub-unit lot/minimum.
    validate_asset_identity({**asset, "provider_trading_info": {"lot_size": ".1", "minimum_quantity": ".1"}}, key)


@pytest.mark.parametrize("term", ["INMEDIATA", "A-24HS"])
def test_native_merv_amount_is_a_monetary_floor_not_lot_or_forced_size(
        tmp_path, tmp_path_factory, monkeypatch, term):
    from rc6_etf_minimum_investment import admission_amount, minimum_for_quote, BELOW
    from rc6_readonly_unix_transport import _sha
    key = ("MERV", "ETFS", "BYMA", "ARS", term)
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setattr(Clock, "value", AT)
    monkeypatch.setattr(admission, "datetime", Clock)
    preopen_fixture(tmp_path, monkeypatch)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, advance):
        http.now = AT
        http.responses["MERV"] = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                                  "asset_type": "FONDOS COTIZ.", "units_per_lot": 1,
                                  "trading_info": {"minimum_investment": 1000000}}
        register(client, "scanner")
        monkeypatch.setattr(observer, "now_iso", lambda: http.now.isoformat())
        server.trade_stream = SimpleNamespace(want=lambda key: None,
            observation=lambda key: ({"trade_at": (http.now-timedelta(seconds=3)).isoformat(),
                "received_at": (http.now-timedelta(seconds=2)).isoformat(),
                "price": str(http.price), "shares": "100"}, ""), state="SUBSCRIBED")
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        broker = PaperBroker(store, clock_fn=lambda: http.now.isoformat(), ai_mode="OFF",
                             economics_mode="BINDING", target_gain_pct=".05",
                             session_policy=PaperSessionPolicy(), admission_guard=admission.paper_admission_guard)
        quote = observer._read_scanner_quote(scanner, store, *key[:2], key[-1], identity=key,
                                             priority="HOT", persist_iol=True)
        # The data remain readable at both terms; only the amount of this BUY
        # is blocked, and existing cash, risk, lot and depth do not resize up.
        amount, fact = minimum_for_quote(quote, AT)
        assert amount == Decimal("1000000") and fact["currency"] == "ARS"
        assert admission_amount(quote, AT, amount)["passed"]
        assert not admission_amount(quote, AT, amount - Decimal(".01"))["passed"]
        result = broker._open(quote, Decimal(".8"), {})
        assert result == (False, BELOW, None)
        assert not store.open_positions()

        evidence = dict(quote.iol_trade_evidence)
        changed = dict(fact, amount="1")
        corrupted = replace(quote, iol_trade_evidence=dict(evidence, local_etf_amount_minimum=changed))
        with pytest.raises(ValueError, match="EVIDENCE_INVALID"):
            minimum_for_quote(corrupted, AT)
        for field, value in (("identity", list((*key[:4], "OTHER"))), ("currency", "USD"),
                             ("depth_sha256", "a" * 64), ("asset_at", (AT+timedelta(seconds=1)).isoformat())):
            altered = {**fact, field: value}
            altered["projection_sha256"] = _sha({k:v for k,v in altered.items() if k != "projection_sha256"})
            corrupted = replace(quote, iol_trade_evidence=dict(evidence, local_etf_amount_minimum=altered))
            with pytest.raises(ValueError, match="EVIDENCE_INVALID"):
                minimum_for_quote(corrupted, AT)
        with pytest.raises(ValueError, match="EVIDENCE_STALE"):
            minimum_for_quote(quote, AT + timedelta(seconds=121))
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_etf_receipt_uses_neutral_digest_without_historical_provider_import():
    import subprocess
    import sys
    from pathlib import Path
    script = '''
import importlib.abc, hashlib, json, sys
class DenyWithdrawnProvider(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "rc6_ppi_shared_feed":
            raise AssertionError("retired provider import in ETF receipt")
sys.meta_path.insert(0, DenyWithdrawnProvider())
from rc6_etf_minimum_investment import native_asset_terms
key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
asset = {"currency":"ARS", "provider_trading_info":{"minimum_investment":1500}, "label":"término"}
expected = hashlib.sha256(json.dumps(asset, ensure_ascii=True, sort_keys=True,
                 separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
assert native_asset_terms(asset,key) == {"amount":"1500", "asset_sha256":expected}
assert "rc6_ppi_shared_feed" not in sys.modules
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr

"""MEP and CCL identity to the ledger through the actual off-host transport."""
import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import validate_asset_identity
from rc6_iol_market_gateway import iol_gateway_identities
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, replay_iol_spot_paper, reader

MEP = ("AAPLD", "CEDEARS", "BYMA", "USD_MEP", "A-24HS")
CCL = ("AAPLC", "CEDEARS", "BYMA", "USD_CCL", "A-24HS")
RELATED = {"ars": "AAPL", "dollar": "AAPLD", "cable": "AAPLC"}


@pytest.mark.parametrize("key", (MEP, CCL))
def test_exit_receipts_reuse_verified_dollar_asset_without_another_read(tmp_path, tmp_path_factory, key):
    from datetime import timedelta
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import register
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (_, client, transport, advance):
        register(client, "exit_reader")
        transport.currency = "USD"
        transport.overrides[key[0]] = {"related_symbols": RELATED}
        transport.overrides["depth"] = {"currency": "USD"}
        exit_reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
        first = exit_reader.observe(key, priority="EXIT_CRITICAL", exit_only=True)
        asset, depth = first.reads
        assert (asset["endpoint"], depth["endpoint"]) == ("asset", "depth")
        assert not asset["asset_reused"] and depth["wire_calls"] == 1
        assert transport.calls.count(key[0]) == transport.calls.count("depth") == 1
        assert (first.quote.symbol, first.quote.asset_class, first.quote.market,
                first.quote.currency, first.quote.settlement) == key
        assert first.quote.opening_block_reason == "IOL_EXIT_OBSERVATION_ONLY"
        assert first.current is None
        advance(5)
        transport.now += timedelta(seconds=5)
        second = exit_reader.observe(key, priority="EXIT_CRITICAL", exit_only=True)
        reused, next_depth = second.reads
        assert reused["asset_reused"] and reused["wire_calls"] == 0
        assert reused["received_at"] == asset["received_at"]
        assert reused["generation"] == asset["generation"]
        assert next_depth["wire_calls"] == 1
        assert second.book.provider_at != first.book.provider_at
        assert second.quote.monetary_identity() == first.quote.monetary_identity()
        assert transport.calls.count(key[0]) == 1 and transport.calls.count("depth") == 2


@pytest.mark.parametrize("key", (MEP, CCL))
def test_spot_entry_and_exit_use_the_qualified_dollar_key(tmp_path, tmp_path_factory, monkeypatch, key):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as gateway:
        transport = gateway[2]
        transport.currency = "USD"
        transport.overrides[key[0]] = {"related_symbols": RELATED}
        transport.overrides["depth"] = {"currency": "USD"}
        replay_iol_spot_paper(tmp_path, monkeypatch, gateway, key, price_scale=.18, reference_age_days=15)


@pytest.mark.parametrize("key", (MEP, CCL))
def test_dollar_asset_requires_unique_native_link_and_binds_exit_book(tmp_path, key):
    market, transport = reader(tmp_path, key)
    transport.currency = "USD"
    for related in (None, {}, {"ars": key[0]}, {"dollar": "AAPLC", "cable": "AAPLD"},
                    {"dollar": key[0], "cable": key[0]}):
        transport.overrides[key[0]] = {"related_symbols": related}
        with pytest.raises(IOLRestError, match="DOLLAR_VENUE_UNVERIFIED"):
            market.observe(key, exit_only=True)
    transport.overrides[key[0]] = {"related_symbols": RELATED}
    transport.overrides["depth"] = {"currency": "ARS"}
    with pytest.raises(IOLRestError, match="MARKET_CURRENCY_MISMATCH"):
        market.observe(key, exit_only=True)
    transport.overrides["quote"] = {"currency": "ARS"}
    with pytest.raises(IOLRestError, match="QUOTE_CURRENCY_UNVERIFIED"):
        market.observe(key)
    transport.overrides.clear()
    transport.currency = key[3]
    assert market.observe(key).quote.currency == key[3]


def test_dollar_gateway_preserves_parallel_keys_without_reinterpreting_options_or_foreign_venues():
    assert iol_gateway_identities([CCL, MEP, ("AAPLD", "CEDEARS", "NASDAQ", "USD_MEP", "A-24HS"),
                                   ("AAPL", "OPCIONES", "BYMA", "USD_CCL", "INMEDIATA")]) == {CCL, MEP}
    with pytest.raises(IOLRestError, match="DOLLAR_VENUE_UNVERIFIED"):
        validate_asset_identity({"symbol": "AL30D", "type": "BONOS", "market": "BCBA",
                                 "currency": "USD", "related_symbols": RELATED},
                                ("AL30D", "BONOS", "BYMA", "USD_MEP", "A-24HS"))


@pytest.mark.parametrize("key,origin", [(CCL, "IOL_COMPLEMENTARY"), (MEP, "BYMA_PUBLIC_COMPLEMENTARY")])
def test_only_generic_complementary_alias_yields_to_primary(tmp_path, key, origin):
    import bu_instrument_catalog as catalog
    from be_paper_engine import PaperStore
    from bf_production_paper_observer import _support_schema
    from bv_paper_runtime import _iol_gateway_scopes
    from tests.test_rc6_iol_migration_offhost import AT

    store = PaperStore(str(tmp_path / "aliases.db"))
    _support_schema(store)
    generic = (*key[:3], "USD", key[-1])
    now = AT.isoformat()
    with store.connect() as db:
        catalog.persist(db, catalog.normalize_record({
            "ticker": key[0], "type": key[1], "market": key[2], "currency": key[3],
            "_discovery_source": "PPI_PRIMARY"}, key[-1], now, "FIXTURE"))
        db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*generic, origin, "", now, "TEST", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
        catalog.sync_candidate_universe(db, now)
    scope, _, refs, _ = _iol_gateway_scopes(store, now=AT)
    assert key in scope["scanner"] and key in refs and generic not in refs
    assert set(catalog.iol_spot_catalog(store, now=AT, identity=key)) == {key}
    with store.connect() as db:
        db.execute("UPDATE financial_instrument_catalog SET settlement_source='PPI_FIELD' WHERE currency='USD'")
    assert key not in catalog.iol_spot_catalog(store, now=AT)
    with store.connect() as db:
        db.execute("UPDATE financial_instrument_catalog SET currency=?, settlement_source=? WHERE currency='USD'",
                   ("USD_MEP" if key == CCL else "USD_CCL", origin))
    assert key not in catalog.iol_spot_catalog(store, now=AT)


@pytest.mark.parametrize("key", (MEP, CCL))
def test_postclose_reference_retains_transport_and_verified_venue(tmp_path, key):
    from rc6_iol_daily_eod import _valid_capture, latest_complete_session, market_capture, digest
    from tests.test_rc6_iol_daily_eod import AT

    session = latest_complete_session(AT)
    target = {"keys": [key], "symbol": key[0], "market": "BCBA"}
    asset = {"market": "BCBA", "currency": "USD", "symbol": key[0], "type": key[1],
             "observed_at": AT.isoformat(), "related_symbols": RELATED}
    raw = {"symbol": key[0], "market": "BCBA", "currency": "USD", "total_bars": 0, "bars": []}
    receipt = market_capture(asset, raw, session, received_at=AT, identity=key)
    assert receipt["response_sha256"] == digest(raw)
    assert receipt["currency"] == key[3] and receipt["provider_currency"] == "USD"
    assert receipt["settlement"] == "UNREPORTED" and _valid_capture(receipt, target, session.isoformat(), AT)
    assert not _valid_capture(dict(receipt, related_symbols={}), target, session.isoformat(), AT)
    with pytest.raises(ValueError, match="IDENTITY_MISMATCH"):
        market_capture(asset, dict(raw, currency="ARS"), session, received_at=AT, identity=key)


@pytest.mark.parametrize("key", (MEP, CCL))
def test_dollar_daily_reference_binds_the_gateway_key(tmp_path, tmp_path_factory, key):
    from tests.test_rc6_iol_migration_offhost import _scheduled_reference_clients
    from tests.test_rc6_iol_daily_eod_gateway import AT, native_daily_bar
    from rc6_iol_daily_eod import _valid_capture

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as gateway:
        server, client, transport, _ = gateway
        collector, _ = _scheduled_reference_clients(server, client)
        transport.now = AT
        transport.currency = "USD"
        transport.overrides[key[0]] = {"related_symbols": RELATED}
        transport.responses["bars"] = {"symbol": key[0], "market": "BCBA", "currency": "USD",
                                       "total_bars": 1, "bars": [native_daily_bar()]}
        args = {"symbol": key[0], "market": "BCBA", "session": "2026-12-04"}
        receipt = collector.call("get_daily_eod_reference", args)
        assert receipt["currency"] == key[3] and receipt["provider_currency"] == "USD"
        assert receipt["settlement"] == "UNREPORTED"
        assert _valid_capture(receipt, dict(args, keys=[key]), args["session"], AT)
        assert transport.calls == ["token", key[0], "bars"]

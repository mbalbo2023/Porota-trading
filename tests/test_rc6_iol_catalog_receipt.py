"""Keep the historical catalogue clock separate from each verified IOL variant."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from be_paper_engine import PaperStore, Quote
import bf_production_paper_observer as observer
import bu_instrument_catalog as catalogue
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_catalog_receipt import from_gateway
from rc6_iol_market_gateway import IOLGatewayMarketReader, SCANNER_ASSET_TTL_SECONDS
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_trading import contract_readiness
from tests.test_rc6_iol_migration_offhost import AT, FAMILIES, open_fixture_iol_gateway, register


@pytest.mark.parametrize("key", FAMILIES[:3])
def test_catalog_witness_uses_native_asset_time_and_exact_settlement(tmp_path, tmp_path_factory, monkeypatch, key):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    symbol, family, market, currency, term = key
    checked = (AT - timedelta(days=16)).isoformat()
    other_term = "INMEDIATA"

    def record(term, currency=currency):
        return catalogue.normalize_record({"ticker": symbol, "type": family, "market": market,
            "currency": currency, "_discovery_source": "PPI_PRIMARY"}, term, checked, "HISTORICAL_PPI_FIXTURE")

    with store.connect() as connection:
        catalogue.persist(connection, record(term))
        catalogue.persist(connection, record(other_term))
        catalogue.sync_candidate_universe(connection, AT.isoformat())
        baseline = [tuple(row) for row in connection.execute("SELECT * FROM candidate_identity_v2")]

    def read(at):
        with Store(store.path, now=at) as connection:
            return {row["settlement"]: row for row in Projection(connection).catalog().rows if row["currency"] == currency}

    assert read(AT)[term]["freshness"] == "STALE"
    assert contract_readiness(read(AT)[term]) == "Inventario histórico · sin confirmación IOL exacta"
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, rate=120) as (server, client, transport, advance):
        register(client, "scanner")
        server.trade_stream = SimpleNamespace(
            want=lambda stream_key: None, state="SUBSCRIBED",
            observation=lambda stream_key: ({"trade_at": (transport.now - timedelta(seconds=3)).isoformat(),
                "received_at": (transport.now - timedelta(seconds=2)).isoformat(),
                "price": str(transport.price), "shares": "100"}, ""))
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        monkeypatch.setattr(observer, "now_iso", lambda: transport.now.isoformat())
        observations = []
        observe = scanner.observe

        def capture(*args, **kwargs):
            observation = observe(*args, **kwargs)
            observations.append(observation)
            return observation

        monkeypatch.setattr(scanner, "observe", capture)

        def scan():
            observer._read_scanner_quote(scanner, store, symbol, family, term, identity=key,
                                         priority="HOT", persist_iol=True)

        scan()
        assert transport.calls == ["token", symbol, "quote", "depth"]
        row = read(AT)[term]
        assert row["last_seen_at"] == checked
        assert row["freshness"] == "STALE"
        assert row["readiness"] == "CATALOG_BLOCKED" and row["entry_authority"] == "NO_VERIFICADO"
        assert contract_readiness(row) == "Ficha corroborada por IOL"
        assert row["iol_asset_received_at"] == AT.isoformat(timespec="microseconds")
        assert read(AT)[other_term]["freshness"] == "STALE"
        assert contract_readiness(read(AT)[other_term]) == "Inventario histórico · sin confirmación IOL exacta"
        assert "iol_asset_received_at" not in read(AT - timedelta(seconds=1))[term]

        advance(10)
        transport.now += timedelta(seconds=10)
        scan()
        assert observations[-1].reads[0]["asset_reused"] is True
        assert read(transport.now)[term]["iol_asset_received_at"] == row["iol_asset_received_at"]
        assert read(transport.now)[term]["iol_settlement_received_at"] == row["iol_settlement_received_at"]
        assert transport.calls == ["token", symbol, "quote", "depth", "quote", "depth"]

        advance(SCANNER_ASSET_TTL_SECONDS)
        transport.now += timedelta(seconds=SCANNER_ASSET_TTL_SECONDS)
        scan()
        receipt_at = transport.now
        assert transport.calls.count(symbol) == 2
        first = observations[0]
        store.add_quote(first.quote, iol_catalog_receipt=from_gateway(key, *first.reads[:2]))
        assert read(receipt_at)[term]["iol_asset_received_at"] == receipt_at.isoformat(timespec="microseconds")

    with store.connect() as connection:
        assert [tuple(row) for row in connection.execute("SELECT * FROM candidate_identity_v2")] == baseline
        assert connection.execute("SELECT COUNT(*) FROM iol_catalog_receipts").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    old = read(receipt_at + timedelta(days=15))[term]
    assert old["iol_catalog_freshness"] == "STALE"
    assert contract_readiness(old) == "Confirmación IOL anterior al plazo de vigencia"
    with store.connect() as connection:
        catalogue.persist(connection, record(term, "USD"))
    assert "iol_asset_received_at" not in read(receipt_at)[term]


@pytest.mark.parametrize("mode", ("explicit_asset_term", "exact_current_without_trade", "mismatched_current"))
def test_catalog_receipt_can_exist_while_market_stays_on_hold(tmp_path, tmp_path_factory, monkeypatch, mode):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    key = FAMILIES[0]
    symbol, family, market, currency, term = key
    with store.connect() as connection:
        row = catalogue.normalize_record({"ticker": symbol, "type": family, "market": market,
            "currency": currency, "_discovery_source": "PPI_PRIMARY"}, term,
            (AT - timedelta(days=16)).isoformat(), "HISTORICAL_PPI_FIXTURE")
        catalogue.persist(connection, row)
        catalogue.sync_candidate_universe(connection, AT.isoformat())

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, transport, advance):
        register(client, "scanner")
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
        monkeypatch.setattr(observer, "now_iso", lambda: transport.now.isoformat())

        def scan():
            return observer._read_scanner_quote(scanner, store, symbol, family, term, identity=key,
                                                priority="HOT", persist_iol=True)

        if mode == "explicit_asset_term":
            transport.overrides[symbol] = {"default_settlement_term": "T1"}
            transport.reject = "quote"
            expected = "IOL_REST_HTTP_ERROR"
        else:
            expected = "IOL_LAST_TRADE_CLOCK_UNVERIFIED"
            if mode == "mismatched_current":
                with pytest.raises(IOLRestError, match=expected):
                    scan()
                advance(5)
                transport.now += timedelta(seconds=5)
                transport.overrides["quote"] = {"settlement_term": "T0"}
                expected = "IOL_MARKET_IDENTITY_MISMATCH"
        with pytest.raises(IOLRestError, match=expected):
            scan()
        assert transport.calls[:3] == ["token", symbol, "quote"]
        assert "depth" not in transport.calls

    with Store(store.path, now=transport.now) as connection:
        row, = Projection(connection).catalog().rows
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    assert row["entry_authority"] == "NO_VERIFICADO"
    if mode == "mismatched_current":
        assert row["iol_catalog_freshness"] == "BLOCKED"
        assert "iol_asset_received_at" not in row
    else:
        assert row["iol_catalog_freshness"] == "FRESH"
        assert row["iol_asset_received_at"] == AT.isoformat(timespec="microseconds")


@pytest.mark.parametrize("key", FAMILIES[3:6])
def test_existing_native_debt_book_proves_only_its_exact_catalog_variant(tmp_path, monkeypatch, key):
    from rc6_fixed_income_iol_evidence import create_iol_book
    from rc6_ppi_shared_feed import _sha

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    symbol, family, market, currency, term = key
    with store.connect() as connection:
        for settlement in (term, "INMEDIATA"):
            row = catalogue.normalize_record({"ticker": symbol, "type": family, "market": market,
                "currency": currency, "_discovery_source": "PPI_PRIMARY"}, settlement,
                (AT - timedelta(days=16)).isoformat(), "HISTORICAL_PPI_FIXTURE")
            catalogue.persist(connection, row)
        catalogue.sync_candidate_universe(connection, AT.isoformat())

    asset = {"symbol": symbol, "type": family, "market": "BCBA", "currency": currency}
    depth = {"symbol": symbol, "market": "BCBA", "currency": currency, "settlement_term": "T1",
             "last_updated": (AT - timedelta(seconds=1)).isoformat(),
             "bids": [{"price": "99", "size": "2"}], "asks": [{"price": "101", "size": "2"}]}
    asset_at, depth_at = (AT - timedelta(seconds=2)).isoformat(), AT.isoformat()
    proof = create_iol_book(key, asset=asset, asset_at=asset_at, depth=depth, depth_at=depth_at,
                            depth_monotonic_ns=1, generation="a" * 64, consumer="scanner", depth_sha256=_sha(depth))
    quote = Quote(symbol, family, term, Decimal(100), Decimal(99), Decimal(101), Decimal(2), Decimal(2), depth_at,
                  market=market, currency=currency, metadata_source="IOL_REST", iol_native_rest_book=proof)
    store.add_quote(quote)

    def read(at):
        with Store(store.path, now=at) as connection:
            return {row["settlement"]: row for row in Projection(connection).catalog().rows}

    assert read(AT)[term]["iol_asset_received_at"] == asset_at
    assert read(AT)[term]["iol_settlement_received_at"] == depth_at
    assert "iol_asset_received_at" not in read(AT)["INMEDIATA"]
    assert read(AT + timedelta(days=15))[term]["iol_catalog_freshness"] == "STALE"
    with store.connect() as connection:
        connection.execute("UPDATE market_snapshots SET iol_native_rest_book = json_set(iol_native_rest_book, '$.asset.currency', 'USD')")
    assert "iol_asset_received_at" not in read(AT)[term]

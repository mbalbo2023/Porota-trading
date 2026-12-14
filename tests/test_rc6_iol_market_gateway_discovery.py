"""Proofs for ranking only, with no order or admission authority."""
from types import SimpleNamespace

import pytest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_trade_stream import IOLTradeStreamPool
from tests.test_rc6_iol_dollar_venues import MEP
from tests.test_rc6_iol_migration_offhost import AT, FAMILIES, GGAL, open_fixture_iol_gateway, register


def test_gateway_does_not_promote_ambiguous_or_out_of_scope_candidates(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        pool = owner.trade_stream = IOLTradeStreamPool(lambda: "test")
        duplicate = (GGAL[0], "CEDEARS", *GGAL[2:])
        aapl, outside = FAMILIES[1:3]
        allowed = {"scanner": (GGAL, duplicate, aapl), "exit_reader": ()}
        owner.refresh_scope(allowed, opened=(aapl, GGAL), live_candidates=(aapl, GGAL, outside))
        assert pool._catalog == pool._opened == pool._live == {iol_trade_stream_key(aapl)}
        assert client.owner_status()["trade_coverage"]["catalog_transport_keys"] == 1
        previous = owner._scope
        owner.refresh_scope(allowed, opened=(aapl, GGAL), live_candidates=())
        assert not pool._live and pool._opened == {iol_trade_stream_key(aapl)}
        assert owner._scope is previous
        assert not transport.calls


def test_rejected_asset_counts_as_a_turn_while_open_and_distinct_families_keep_priority(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, MEP) as (owner, client, transport, _):
        register(client, "scanner")
        transport.currency = "USD"
        other = FAMILIES[1]
        bond = FAMILIES[3]
        held = ("MSFT", *other[1:])
        keys = (GGAL, MEP, other, bond, held)
        samples = [(iol_trade_stream_key(key), dict(transport_key=list(iol_trade_stream_key(key)),
                    trade_at=AT.isoformat(), received_at=AT.isoformat(),
                    quote_at=AT.isoformat(), quote_received_at=AT.isoformat(),
                    spread_bps=spread)) for key, spread in zip(keys, (20, 2, 4, 8, 1))]
        owner.trade_stream = SimpleNamespace(state="SUBSCRIBED", recent_trades=lambda: samples)
        owner.refresh_scope({"scanner": keys, "exit_reader": ()}, opened=(GGAL,), live_candidates=(other, MEP))

        def ranked():
            return [tuple(row["identity"]) for row in client.recent_trades()]

        assert ranked() == [GGAL, MEP, bond, other, held]
        with pytest.raises(IOLRestError, match="IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"):
            client.market_read("asset", MEP, consumer="scanner", priority="HOT")
        assert ranked() == [GGAL, other, bond, held, MEP]
        assert not owner._last_scanner_books and set(owner._last_scanner_attempts) == {MEP}
        assert transport.calls == ["token", MEP[0]]


def test_hint_change_and_cached_asset_do_not_claim_another_wire_attempt(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        register(client, "scanner")
        client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
        first = owner._last_scanner_attempts[GGAL]
        owner.refresh_scope(owner.allowed, live_candidates=(GGAL,))
        client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
        assert owner._last_scanner_attempts[GGAL] == first
        assert transport.calls == ["token", GGAL[0]]


def test_denials_release_scope_lock_before_measuring_open_exit_budget(tmp_path, tmp_path_factory, monkeypatch):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, transport, _):
        register(client, "scanner")
        register(client, "scalping")
        owner.refresh_scope(owner.allowed, opened=(GGAL,))
        client.market_read("asset", GGAL, consumer="scanner", priority="HOT")
        assert owner._rest.stream_bearer()
        response = owner._response

        def unlocked(*args, **kwargs):
            # Detect a recursive acquisition without hanging the test runner.
            assert not owner._scope_lock.locked()
            return response(*args, **kwargs)

        monkeypatch.setattr(owner, "_response", unlocked)
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
            client.prepare_trades([FAMILIES[1]])
        with pytest.raises(IOLRestError, match="IOL_TRADE_STREAM_NOT_READY"):
            client.prepare_trades([GGAL])
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_IDENTITY_SCOPE_DENIED"):
            client.scalping_trades(FAMILIES[1])
        owner.note_scope_refresh_failed()
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_CATALOG_SCOPE_UNVERIFIED"):
            client.recent_trades()
        assert transport.calls == ["token", GGAL[0]]

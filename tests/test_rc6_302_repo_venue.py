"""Read-only EOD diagnostics and provider limits on synthetic repo books."""
from datetime import timedelta
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker
from bt_caucion_paper import automatic_liquidity_cap, validate_position
from iol_rest_readonly_rc6 import IOLRestError
import rc6_caucion_repo_book as reference_model
from rc6_caucion_repo_book import iol_offers_from_store
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from tests.test_rc6_iol_caucion_book_runtime import _read_tick
from tests.test_rc6_iol_daily_eod_gateway import AT as EOD_AT
from tests.test_rc6_iol_dollar_venues import CCL, MEP
from tests.test_rc6_iol_migration_offhost import _scheduled_reference_clients, open_fixture_iol_gateway
from tests.test_rc6_native_caucion_paper_model import AT, DUE, publish, runtime
from tests.test_rc6_shadow_repo_execution import prospective, snapshot


@pytest.mark.parametrize("key,links,cause", [
    (MEP, None, "LINKS_ABSENT"),
    (CCL, ["not", "an", "object"], "LINKS_INVALID"),
    (MEP, {"ars": "AAPL"}, "LINK_MISSING"),
    (CCL, {"cable": "UNKNOWN_SYMBOL"}, "LINK_MISMATCH"),
    (MEP, {"dollar": MEP[0], "cable": MEP[0]}, "LINK_DUPLICATE"),
])
def test_daily_asset_failure_survives_gateway_without_exposing_links_or_querying_bars(
        tmp_path, tmp_path_factory, key, links, cause):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (owner, client, http, _):
        collector, _ = _scheduled_reference_clients(owner, client)
        http.now = EOD_AT
        http.currency = "USD"
        http.overrides[key[0]] = {"related_symbols": links}
        args = {"symbol": key[0], "market": "BCBA", "session": "2026-12-04"}
        with pytest.raises(IOLRestError) as hold:
            collector.call("get_daily_eod_reference", args)
        assert str(hold.value) == f"IOL_EOD_{key[3][4:]}_{cause}"
        assert http.calls == ["token", key[0]]


def test_wrong_currency_with_bad_links_remains_a_currency_error(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, MEP) as (owner, client, http, _):
        collector, _ = _scheduled_reference_clients(owner, client)
        http.now = EOD_AT
        http.currency = "ARS"
        http.overrides[MEP[0]] = {"related_symbols": {"dollar": "OTHER"}}
        args = {"symbol": MEP[0], "market": "BCBA", "session": "2026-12-04"}
        with pytest.raises(IOLRestError, match="IOL_ASSET_CURRENCY_UNVERIFIED"):
            collector.call("get_daily_eod_reference", args)
        assert http.calls == ["token", MEP[0]]


@pytest.mark.parametrize("failure", ["IOL_GATEWAY_RATE_HOLD", "IOL_REST_RESPONSE_UNVERIFIED",
                                     "IOL_GATEWAY_REPO_TERM_UNVERIFIED", "PRIVATE_DATA"])
def test_repo_attempt_keeps_a_bounded_cause_without_ignoring_shared_failure(monkeypatch, failure):
    collector = IOLGatewayReferenceClient("unused.db", consumer="collector")

    def read(method, arguments):
        if method == "get_caucion_terms":
            return {"term_days": [1, 2]}
        raise IOLRestError(failure)

    monkeypatch.setattr(collector, "_read_reference", read)
    with pytest.raises(IOLRestError):
        collector.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})
    assert collector.repo_observation["failure"] == "BOOK_UNVERIFIED"
    attempt, = collector.repo_observation["terms"]
    assert attempt["status"] == "READ_FAILED"
    assert attempt.get("read_reason") == (None if failure == "PRIVATE_DATA" else failure)


def capture(tmp_path, tmp_path_factory, maximum, depth=1000000):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, collector_slots=20, rate=150) as (
            server, client, http, _):
        http.now = AT
        http.responses["terms"] = [{"term_id": 10, "term_days": 1, "due_date": "2026-12-10",
                                    "min_amount": 1000, "max_amount": maximum}]
        http.responses["quotes"] = [{"position": 1, "bid": {"rate": 30, "amount": depth},
                                     "ask": {"rate": 32, "amount": depth}}]
        collector, _ = _scheduled_reference_clients(server, client)
        rates = collector.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})["rates"]
        return rates


@pytest.mark.parametrize("maximum,depth,principal", [
    (12500, 1000000, 12500), (300000, 200000, 20000), (1000, 1000000, 1000),
])
def test_repo_term_ceiling_applies_after_depth_participation_and_survives_settlement(
        runtime, tmp_path, tmp_path_factory, maximum, depth, principal, monkeypatch):
    store, source = runtime
    rows = capture(tmp_path, tmp_path_factory, maximum, depth)
    publish(source, rows)
    # This is a legacy-v1 sizing/settlement regression, not current market
    # authority. Prove the live path first rejects the same-side reference,
    # then construct a historical lot with a test-only admission override.
    held = _read_tick(store, AT + timedelta(seconds=1))
    assert (held["state"], held["code"]) == ("HOLD", reference_model.COUNTERPARTY_FILL_UNVERIFIED)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_caucion_allocations").fetchone()[0] == 0
    with monkeypatch.context() as historical:
        historical.setattr(reference_model, "_native_counterparty_fill_error", lambda: "")
        placed = _read_tick(store, AT + timedelta(seconds=2))
    assert placed["state"] == "PLACED_SIMULATED"
    # The production guard is restored before checking persisted economics
    # and maturity; this cannot grant authority to a second placement.
    assert iol_offers_from_store(store, at=AT + timedelta(seconds=2)) == (
        [], [reference_model.COUNTERPARTY_FILL_UNVERIFIED])
    with store.connect() as db:
        position = dict(db.execute("SELECT * FROM paper_cauciones").fetchone())
        assert Decimal(position["principal"]) == principal
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    offer = validate_position(position)
    assert offer.available_principal == depth
    assert automatic_liquidity_cap(offer, ".10") == principal
    assert offer.paper_model_evidence["provider_maximum_principal"] == str(maximum)
    if maximum < depth:
        with pytest.raises(ValueError):
            offer.economics(maximum + 1)
    shadow, = prospective(snapshot(rows, section=AT), AT)
    assert shadow["state"] == "OPEN" and Decimal(shadow["principal"]) == principal
    assert shadow["provenance"]["observed_bid_amount"] == str(depth)
    assert shadow["provenance"]["provider_maximum_principal"] == str(maximum)
    broker = PaperBroker(store, initial_cash="2000000")
    assert broker.settle_cauciones(DUE) == [placed["paper_id"]]
    assert broker.settle_cauciones(DUE) == []


@pytest.mark.parametrize("maximum", [0, -1, 999, True, None, "1000000"])
def test_invalid_explicit_maximum_cannot_become_an_unlimited_book(
        runtime, tmp_path, tmp_path_factory, maximum):
    store, source = runtime
    rows = capture(tmp_path, tmp_path_factory, maximum)
    if type(maximum) not in (int, float):
        assert rows[0]["maximum_amount"] is None
    publish(source, rows)
    assert iol_offers_from_store(store, at=AT) == ([], ["IOL_REPO_REFERENCE_MAXIMUM_INVALID"])
    shadow, = prospective(snapshot(rows, section=AT), AT)
    assert shadow["state"] == "HOLD" and shadow["reason"] == "IOL_REPO_REFERENCE_MAXIMUM_INVALID"
    assert _read_tick(store, AT)["state"] == "HOLD"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0] == 0

"""Factual native LETRAS acquisition, without alternate executions or extra books."""
from copy import deepcopy

from rc6_iol_debt_asset_capture import collect_native_debt_asset
from tests.fixtures.rc6_paper_market_fixtures import AT, KEY, letter_record
from tests.test_rc6_iol_migration_offhost import (
    _scheduled_reference_clients, open_fixture_iol_gateway,
)


def test_collector_now_recognizes_letter_with_dated_exact_terms(tmp_path, tmp_path_factory):
    record = letter_record()
    catalog = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))]
    prior = {"source": "IOL_REST", "records": [deepcopy(record)]}
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, KEY, rate=150, collector_slots=20) as (
            server, client, http, _):
        http.now, http.price = AT, 99
        http.overrides[KEY[0]] = {"units_per_lot": 100}
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[KEY])
        collector, _ = _scheduled_reference_clients(server, client)
        assert collect_native_debt_asset(collector, catalog, prior, {}, AT.replace(year=2025)) == "NOT_DUE_OR_NO_ELIGIBLE_ASSET"
        assert http.calls == []
        assert collect_native_debt_asset(collector, catalog, prior, {}, AT) == "NATIVE_ASSET_IDENTITY_OBSERVED"
        assert http.calls == ["token", KEY[0]]

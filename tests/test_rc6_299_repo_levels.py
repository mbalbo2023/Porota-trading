"""Regression of the IOL repo position-1 comparison and its PAPER receipt."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json

import pytest

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
import rc6_caucion_repo_book as repo
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients
from tests.test_rc6_native_caucion_paper_model import AT, publish, runtime


TERM = {"term_days": 1, "term_id": 10, "due_date": "2026-12-10", "min_amount": 1000}
TOP = {"position": 1, "bid": {"rate": 30, "amount": 50000}, "ask": {"rate": 32, "amount": 60000}}


def capture(tmp_path, tmp_path_factory, levels):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, collector_slots=20, rate=150) as (
            server, client, http, _):
        http.now = AT
        http.responses["terms"] = [TERM]
        http.responses["quotes"] = [{"position": 2, "bid": {"rate": 100, "amount": 900000}}, *levels]
        collector, _ = _scheduled_reference_clients(server, client)
        rates = collector.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})["rates"]
        assert http.calls[-2:] == ["terms", "quotes"]
        assert collector.repo_observation["entry_authority"] is False
        attempt, = collector.repo_observation["terms"]
        return rates, attempt


@pytest.mark.parametrize("reverse", [False, True])
def test_equivalent_numbers_preserve_provenance_and_one_bid(runtime, tmp_path, tmp_path_factory, reverse):
    store, source = runtime
    repeated = {"position": 1, "bid": {"rate": 30.0, "amount": 50000.0},
                "ask": {"rate": 32.0, "amount": 60000}}
    levels = [TOP, repeated] if not reverse else [repeated, TOP]
    rates, attempt = capture(tmp_path, tmp_path_factory, levels)
    digest = sha256(json.dumps(levels, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    rate, = rates
    assert attempt["first_level_resolution"] == "REPEATED_NUMERIC_LEVEL"
    assert attempt["first_level_comparison"] == {
        "rows": 2, "bid_count": 2, "ask_count": 2, "bid_diff": ["NUMERIC_TYPE"],
        "ask_diff": ["NUMERIC_TYPE"], "parsed_rows_sha256": digest}
    assert rate["first_level_comparison"] == attempt["first_level_comparison"]
    assert rate["reference_only"] and rate["available_amount"] == 50000
    assert type(rate["available_amount"]) is type(levels[0]["bid"]["amount"])
    publish(source, rates)
    offers, errors = repo.iol_offers_from_store(store, at=AT)
    assert not errors and len(offers) == 1 and offers[0].available_principal == 50000


def test_all_conflicts_are_diagnosed_per_side_with_no_raw_provider_details(tmp_path, tmp_path_factory):
    second = {"position": 1, "bid": {"rate": 31, "amount": 50000.0},
              "ask": {"rate": 32, "amount": 70000}}
    third = {"position": 1, "bid": {"rate": 30, "amount": 100, "unknown": "PRIVATE_INPUT"}}
    rates, attempt = capture(tmp_path, tmp_path_factory, [TOP, second, third])
    assert not rates and attempt["book_reason"] == "REPO_FIRST_LEVEL_BID_CONFLICT"
    comparison = attempt["first_level_comparison"]
    assert (comparison["rows"], comparison["bid_count"], comparison["ask_count"]) == (3, 3, 2)
    assert comparison["bid_diff"] == ["AMOUNT", "NUMERIC_TYPE", "OTHER", "RATE"]
    assert comparison["ask_diff"] == ["AMOUNT"]
    assert "PRIVATE_INPUT" not in json.dumps(attempt)


@pytest.mark.parametrize("amount", [True, False, None, "50000", 0, -1])
def test_malformed_amount_never_reconciles(tmp_path, monkeypatch, amount):
    client = IOLRestReadOnly(tmp_path)
    first = {**TOP, "bid": {"rate": 30, "amount": 1}}
    second = {**TOP, "bid": {"rate": 30.0, "amount": amount}}
    monkeypatch.setattr(client, "_get", lambda *args: [first, second])
    details = {}
    assert client._repo_quote("ARS", 1, TERM, diagnostic=details) is None
    assert details["book_reason"] == "REPO_FIRST_LEVEL_INCOMPLETE"


@pytest.mark.parametrize("token", ["30.0000000000000001", "NaN", "1e400"])
def test_rounding_or_nonfinite_wire_values_cannot_imitate_an_identical_bid(tmp_path, token):
    body = ('{"data":[{"position":1,"bid":{"rate":30,"amount":50000}},'
            '{"position":1,"bid":{"rate":' + token + ',"amount":50000}}]}').encode()

    class FixtureTransport:
        def open(self, request, *, timeout):
            return BytesIO(body)

    client = IOLRestReadOnly(tmp_path, opener=FixtureTransport())
    with pytest.raises(IOLRestError, match="IOL_REST_RESPONSE_UNVERIFIED"):
        client._request("/broker/market-data/repos/quotes", token="OFFHOST_FIXTURE_ONLY")


def test_crossed_rates_remain_unusable_on_capture_and_reread(runtime, tmp_path, tmp_path_factory):
    store, source = runtime
    crossed = deepcopy(TOP)
    crossed["ask"]["rate"] = 29
    rates, attempt = capture(tmp_path, tmp_path_factory, [crossed])
    assert not rates and attempt["book_reason"] == "REPO_CROSSED_BID_ASK"
    normal, _ = capture(tmp_path, tmp_path_factory, [TOP])
    normal[0]["provider_book_sides"]["ask"]["rate"] = 29
    publish(source, normal)
    assert repo.iol_offers_from_store(store, at=AT) == ([], ["IOL_REPO_REFERENCE_CROSSED"])


def test_foreign_diagnostic_fields_never_enter_the_public_attempt(monkeypatch):
    reader = IOLGatewayReferenceClient("unused.db", consumer="collector")
    forged = {"rows": 2, "bid_count": True, "ask_count": 0, "parsed_rows_sha256": "a" * 64,
              "bid_diff": ["PRIVATE"], "ask_diff": []}
    monkeypatch.setattr(reader, "_read_reference", lambda method, args: (
        {"term_days": [1]} if method == "get_caucion_terms" else {
            "rate": None, "book_reason": "REPO_FIRST_LEVEL_BID_CONFLICT", "first_level_comparison": forged}))
    assert not reader.call("get_caucion_rates", {"currency": "ARS"})["rates"]
    assert "first_level_comparison" not in reader.repo_observation["terms"][0]

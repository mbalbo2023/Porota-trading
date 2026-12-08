"""Regression for omitted LETRAS in the existing native-book SHADOW worker.

All terms and market responses are synthetic. A dated same-provider projected
flow is a SHADOW assumption; it never certifies issuer terms or a PAPER fill.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3

import pytest

import rc6_iol_family_reference as reference
from rc6_shadow_runtime import debt_execution as debt
from rc6_shadow_runtime import family_execution as execution
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_iol_migration_offhost import (
    _scheduled_reference_clients, open_fixture_iol_gateway,
)


AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
KEY = ("S29E7", "LETRAS", "BYMA", "ARS", "A-24HS")


def letter_record():
    known = (AT - timedelta(minutes=15)).isoformat()
    maturity = "2027-01-29"
    identity = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))
    asset = {"symbol": KEY[0], "type": KEY[1], "market": "BCBA", "currency": "ARS",
             "term": "T1", "units_per_lot": 100}

    def flow(nominal):
        return {"period_number": 1, "date": maturity, "opening_balance": nominal,
                "amortization": nominal, "interest": 0, "cash_flow": nominal,
                "residual_balance": 0}

    analytics = {"ticker": KEY[0], "calculation_date": known,
                 "calculation_inputs": {"maturity_date": maturity}, "cashflow": [flow(100)]}
    simulation = {"ticker": KEY[0], "calculation_date": known,
                  "maturity_date": maturity, "settlement_date": "2026-12-10",
                  "nominals": 1, "dirty_price_per100": 99,
                  "amount_invested_ars": .99, "amount_invested": .99,
                  "payment_currency": "ARS", "total_to_collect": 1, "cash_flows": [flow(1)]}
    result = reference.fixed_reference_row(
        identity, asset, analytics, simulation,
        {"unit_price": .99, "trade": {"lot_price": {"currency": "ARS", "value": 99}}},
        observed_at=known, received_at=known)
    assert result["fixed_income_analytics"]["provider_flow_status"] == "RECONCILED_PROVIDER_CALCULATION"
    return result


def book(at=AT, *, price="99"):
    return {"symbol": KEY[0], "asset_type": KEY[1], "market": "BCBA", "currency": "ARS",
            "term": "T1", "source": "IOL_REST", "units_per_lot": 100,
            "captured_at": at.isoformat(), "capture_started_at": at.isoformat(),
            "capture_kind": "DIRECT_IOL_GATEWAY_QUOTE_AND_DEPTH",
            "quote": {"bid": str(Decimal(price) - Decimal(".01")), "ask": price,
                      "last": price, "bid_size": 200, "ask_size": 200,
                      "provider_book_at": at.isoformat(), "provider_observed_at": at.isoformat()}}


def sources(record, observation):
    return {"IOL_FAMILY_REFERENCE": {"source": "IOL_REST", "records": [record],
            "fixed_income_shadow_books": {KEY[0]: observation}}}


def letter(report):
    return next(row for row in report["rows"] if row["family"] == "LETRAS" and row["instrument"] == KEY[0])


def test_missing_letter_flow_and_missing_identity_have_distinct_reasons():
    current = [row for row in debt.evaluate({}, AT) if row["family"] == "LETRAS"]
    assert {row["instrument"] for row in current} == {"D15E7", "D29E7"}
    assert all(row["reason"] == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED" for row in current)
    before_identity = AT.replace(year=2025)
    earlier = [row for row in debt.evaluate({}, before_identity) if row["family"] == "LETRAS"]
    assert len(earlier) == 1 and earlier[0]["reason"] == "FI_SHADOW_EXACT_IDENTITY_REQUIRED"


def test_existing_worker_dispatches_native_letter_open_restart_and_market_exit(tmp_path):
    record = letter_record()
    with EvidenceFiles(tmp_path) as files:
        opened = letter(execution.run(files, sources(record, book()), AT, dataset="letter-replay"))
    assert opened["state"] == "OPEN", opened
    assert opened["basis"] == debt.OBSERVED
    assert opened["detail"]["quantity_vn"] == "10"
    assert Decimal(opened["detail"]["lot_vn"]) == 100
    assert opened["evidence"]["entry_authority"] is False
    assert opened["detail"]["coupon_cash_booked"] is False
    later = AT + timedelta(minutes=35)
    with EvidenceFiles(tmp_path) as restarted:
        closed = letter(execution.run(
            restarted, sources(record, book(later, price="99")), later, dataset="letter-replay"))
        repeated = letter(execution.run(
            restarted, sources(record, book(later, price="99")), later, dataset="letter-replay"))
    assert closed["state"] == "CLOSED" and closed["reason"] == "FI_SHADOW_HORIZON_EXIT"
    assert closed == repeated
    assert closed["entry_cash"] == opened["entry_cash"]
    assert Decimal(closed["exit_cash"]) - Decimal(closed["entry_cash"]) == Decimal(closed["net_pnl"])
    assert [event["kind"] for event in closed["events"]] == ["SHADOW_BUY", "SHADOW_SELL"]
    assert closed["detail"]["coupon_cash_booked"] is False
    with sqlite3.connect(tmp_path / execution.JOURNAL) as connection:
        assert connection.execute("SELECT state,COUNT(*) FROM family_cases WHERE family='LETRAS' "
                                  "GROUP BY state ORDER BY state").fetchall() == [("CLOSED", 1), ("OPEN", 1)]


@pytest.mark.parametrize("mutation,reason", [
    ("stale", "FI_SHADOW_BOOK_STALE"),
    ("flow_currency", "FI_SHADOW_FLOW_CURRENCY_UNVERIFIED"),
    ("missing_flow", "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED"),
    ("quote_basis", "FI_SHADOW_LOT_MISMATCH"),
])
def test_letter_dispatch_keeps_exact_input_gaps_fail_closed(tmp_path, mutation, reason):
    record, observation = letter_record(), book()
    if mutation == "stale":
        observation = book(AT - timedelta(seconds=121))
    elif mutation == "flow_currency":
        record["fixed_income_analytics"]["simulation_payment_currency"] = "USD"
    elif mutation == "missing_flow":
        record["fixed_income_analytics"].pop("flows")
    else:
        record["financial_contract_v17"]["cash_multiplier"] = "1"
    with EvidenceFiles(tmp_path) as files:
        row = letter(execution.run(files, sources(record, observation), AT, dataset="letter-replay"))
    assert row["state"] == "HOLD" and row["reason"] == reason
    assert "entry_cash" not in row and not row["events"]


def test_collector_now_recognizes_letter_with_dated_exact_terms(tmp_path, tmp_path_factory):
    record = letter_record()
    catalog = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))]
    prior = {"source": "IOL_REST", "records": [deepcopy(record)]}
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, KEY, rate=150, collector_slots=20) as (
            server, client, http, _):
        http.now, http.price = AT, 99
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[KEY])
        collector, _ = _scheduled_reference_clients(server, client)
        captured = debt.collect_debt_book(collector, catalog, prior, {}, AT)
    assert set(captured) == {KEY[0]}
    with EvidenceFiles(tmp_path / "journal") as files:
        row = letter(execution.run(files, sources(record, captured[KEY[0]]), AT, dataset="letter-replay"))
    assert row["state"] == "OPEN", row

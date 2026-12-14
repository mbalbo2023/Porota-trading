from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import json
import sqlite3

import pytest

from iol_rest_readonly_rc6 import IOLRestReadOnly
from rc6_iol_family_reference import collect
from rc6_shadow_runtime import family_execution, repo_execution as repo
from rc6_shadow_runtime.persistence import EvidenceFiles


SESSION = datetime.fromisoformat("2026-12-23T16:40:00-03:00")
DUE = datetime.fromisoformat("2026-12-28T17:00:00-03:00")


def native(when, position=1):
    return {"term_days": 5, "term_id": 671, "side": "COLOCADORA", "currency": "ARS",
            "due_date": "2026-12-28T00:00:00Z", "minimum_amount": 100000, "tna": 25,
            "available_amount": 2000000, "book_position": position,
            "provider_book_sides": {"bid": {"rate": 25, "amount": 2000000},
                                    "ask": {"rate": 81, "amount": 9000000}},
            "received_at": when.isoformat(), "reference_only": True, "transport": "IOL_REST"}


def snapshot(rows, *, section=SESSION):
    return {"IOL_FAMILY_REFERENCE": {"source": "IOL_REST", "cauciones": {"ARS": rows},
            "section_states": {"caucion:ARS": "REST_BOOK_REFERENCE_ONLY"},
            "section_observed_at": {"caucion:ARS": section.isoformat()}}}


def prospective(inputs, at):
    return [r for r in repo.evaluate(inputs, at) if r["currency"] == "ARS" and r.get("basis") != "HISTORICAL_REPLAY"]


def test_collector_native_terms_to_funded_placement_then_journal_maturity(tmp_path, monkeypatch):
    client = IOLRestReadOnly(tmp_path, clock=lambda: SESSION.timestamp())
    calls = []
    def read(path, args):
        calls.append((path, args))
        if path.endswith("/terms"):
            return ([{"term_days": 5, "term_id": 671, "due_date": "2026-12-28T00:00:00Z", "min_amount": 100000}]
                    if args == {"currency": "ARS"} else [])
        if path.endswith("/quotes"):
            assert args == {"currency": "ARS", "term_id": 671}
            return [{"position": 2, "bid": {"rate": 99, "amount": 10000000}},
                    {"position": 1, **native(SESSION)["provider_book_sides"]}]
        return []
    monkeypatch.setattr(client, "_get", read)
    saved = collect(client, root=tmp_path, db_path=str(tmp_path / "absent.db"), now=SESSION)
    assert json.loads((tmp_path / "iol_family_reference_latest.json").read_text()) == saved
    source = saved["cauciones"]["ARS"][0]
    assert source["reference_only"] and source["term_id"] == 671
    assert source["provider_book_sides"]["bid"]["rate"] == 25 and "provider_book_at" not in source
    assert sum(path.endswith("/quotes") for path, _ in calls) == 1
    inputs = {"IOL_FAMILY_REFERENCE": saved}
    with EvidenceFiles(tmp_path) as files:
        def tick(inputs, at):
            rows = family_execution.run(files, inputs, at, dataset="caucion",
                       evaluators=[(("CAUCIONES",), repo.evaluate)])["rows"]
            return [r for r in rows if r.get("basis") == "OBSERVED_INPUT_MODEL"]
        opened, = tick(inputs, SESSION)
        assert opened["state"] == "OPEN" and "exit_cash" not in opened and "net_pnl" not in opened
        assert opened["principal"] == "100000.00" and opened["funding"]["cash_after_entry"] == "100000.00"
        assert opened["provenance"]["provider_book_at"] is None and opened["provenance"]["term_id"] == 671
        assert opened["gross_interest"] == "342.47" and Decimal(opened["fees"]) > 0
        # A subsequent quote in the same sleeve cannot debit the reserve or change the contracted rate.
        updates = snapshot([native(SESSION + timedelta(seconds=15))])
        updates["IOL_FAMILY_REFERENCE"]["cauciones"]["ARS"][0]["tna"] = 100
        assert tick(updates, SESSION + timedelta(seconds=15)) == [opened]
        assert tick({}, DUE - timedelta(microseconds=1)) == [opened]
        closed, = tick({}, DUE)
        assert (closed["state"], closed["reference"], closed["entry_at"]) == (
            "CLOSED", opened["reference"], opened["entry_at"])
        assert Decimal(closed["exit_cash"]) - Decimal(closed["entry_cash"]) == Decimal(closed["net_pnl"])
        assert Decimal(closed["net_pnl"]) == Decimal(closed["gross_interest"]) - Decimal(closed["fees"])
        assert [r["event"] for r in closed["events"]] == ["PLACEMENT", "MATURITY"]
        tick({}, DUE + timedelta(days=1))
    with sqlite3.connect(tmp_path / family_execution.JOURNAL) as db:
        counts = db.execute("SELECT state,count(*) FROM family_cases WHERE reference=? GROUP BY state",
                            (opened["reference"],)).fetchall()
    assert counts == [("CLOSED", 1), ("OPEN", 1)]


@pytest.mark.parametrize(("change", "delta", "expected"), [
    ({"term_id": None}, 0, "REPO_TERM_IDENTITY_UNVERIFIED"),
    ({"currency": "USD"}, 0, "REPO_TERM_IDENTITY_UNVERIFIED"),
    ({"ticker": "DOLAR5"}, 0, "REPO_TERM_IDENTITY_UNVERIFIED"),
    ({"side": "TOMADORA"}, 0, "REPO_TERM_IDENTITY_UNVERIFIED"),
    ({"book_position": None}, 0, "REPO_BEST_BID_UNVERIFIED"),
    ({"provider_book_sides": {"ask": {"rate": 25, "amount": 1000000}}}, 0, "REPO_COLOCADORA_BID_MISSING"),
    ({"provider_book_sides": {"bid": {"rate": 25}}}, 0, "REPO_BID_AMOUNT_MISSING"),
    ({"tna": 81}, 0, "REPO_BID_FIELDS_DISAGREE"),
    ({"available_amount": 999}, 0, "REPO_BID_FIELDS_DISAGREE"),
    ({"due_date": "2026-12-27"}, 0, "REPO_TENOR_OR_CALENDAR_MISMATCH"),
    ({"term_days": 4, "due_date": "2026-12-27"}, 0, "REPO_TENOR_OR_CALENDAR_MISMATCH"),
    ({"received_at": "2026-12-23T16:40:00"}, 0, "REPO_RECEIPT_CLOCK_UNVERIFIED"),
    ({}, -1, "REPO_OBSERVATION_STALE_OR_FUTURE"),
    ({}, 121, "REPO_OBSERVATION_STALE_OR_FUTURE"),
    ({"minimum_amount": 100001}, 0, "REPO_MINIMUM_EXCEEDS_FREE_CASH"),
    ({"available_amount": 999999, "provider_book_sides": {"bid": {"amount": 999999, "rate": 25}}},
        0, "REPO_BID_PARTICIPATION_BELOW_MINIMUM"),
    ({"tna": 1, "provider_book_sides": {"bid": {"amount": 2000000, "rate": 1}}},
        0, "REPO_SHADOW_NO_VERIFIED_POSITIVE_NET_CAUCION_FITS_LIQUIDITY"),
])
def test_unqualified_native_input_never_opens(change, delta, expected):
    row = {**native(SESSION), **change}
    decision, = prospective(snapshot([row]), SESSION + timedelta(seconds=delta))
    assert (decision["state"], decision["reason"]) == ("HOLD", expected)
    assert "entry_cash" not in decision


def test_ambiguity_in_tenor_or_native_id():
    quote = native(SESSION)
    for changes in ({"term_id": 672}, {"term_days": 6, "due_date": "2026-12-29"}):
        decisions = prospective(snapshot([quote, {**quote, **changes}]), SESSION)
        assert len(decisions) == 2 and all(d["reason"] == "REPO_AMBIGUOUS_TENOR_OR_ID" for d in decisions)
def test_one_allocation_per_currency_and_interest_in_native_currency():
    quote = native(SESSION)
    later = {**quote, "term_id": 672, "term_days": 6, "due_date": "2026-12-29"}
    inputs = snapshot([quote, later])
    src = inputs["IOL_FAMILY_REFERENCE"]
    # Keep the two books separate. A USD sleeve lends USD at its own observed rate.
    src["cauciones"]["USD"] = [{**quote, "currency": "USD", "minimum_amount": 100, "tna": 2,
                                "available_amount": 50000, "provider_book_sides": {"bid": {"rate": 2, "amount": 50000}}}]
    src["section_states"]["caucion:USD"] = "REST_BOOK_REFERENCE_ONLY"
    src["section_observed_at"]["caucion:USD"] = SESSION.isoformat()
    current = [r for r in repo.evaluate(inputs, SESSION) if r.get("basis") == "OBSERVED_INPUT_MODEL"]
    selected = {r["currency"]: r for r in current if r["state"] == "OPEN"}
    assert (selected["ARS"]["instrument"], selected["USD"]["instrument"]) == ("PESOS6", "DOLAR5")
    usd = selected["USD"]
    assert (usd["entry_cash"], usd["gross_interest"], usd["fees"]) == ("1000.00", "0.27", "0.10")
    assert usd["provenance"]["commission_annual_percent"] == "0.4"
    assert selected["ARS"]["provenance"]["commission_annual_percent"] == "1.8"
    assert usd["funding"]["currency"] == "USD" and usd["funding"]["cash_after_entry"] == "1000.00"
    unpicked, = [r for r in current if r["state"] == "EVALUATED"]
    assert unpicked["instrument"] == "PESOS5" and unpicked["selected_instrument"] == "PESOS6"
    assert "events" not in unpicked and "entry_cash" not in unpicked
    closed, = [r for r in repo.evaluate({"OPEN_FAMILY_CASES": [usd]}, DUE)
               if r.get("basis") == "OBSERVED_INPUT_MODEL"]
    assert closed["net_pnl"] == "0.17" and closed["exit_cash"] == "1000.17" and closed["currency"] == "USD"


@pytest.mark.parametrize(("hour", "minute", "state"), [(10, 29, "HOLD"), (10, 30, "OPEN"), (17, 0, "HOLD")])
def test_colocadora_clock_does_not_wait_for_eod_sweep(hour, minute, state):
    at = SESSION.replace(hour=hour, minute=minute)
    case, = prospective(snapshot([native(at)], section=at), at)
    assert case["state"] == state


def test_tariff_not_exposed_early_even_for_a_known_book():
    at = datetime.fromisoformat("2026-12-04T16:40:00-03:00")
    case, = prospective(snapshot([native(at)], section=at), at)
    assert case["reason"] == "REPO_COST_MODEL_NOT_YET_OBSERVED"


def test_archived_iol_minimum_replay_discloses_unobserved_depth_and_preserves_native_file():
    result = next(d for d in repo.evaluate({}, SESSION) if d.get("basis") == "HISTORICAL_REPLAY")
    assert result["source_at"] == "2026-09-29T16:26:54+00:00" and result["tna_percent"] == "21.6"
    assert (result["entry_cash"], result["gross_interest"], result["fees"], result["exit_cash"], result["net_pnl"]) == (
        "100000.00", "59.18", "6.57", "100052.61", "52.61")
    assert result["provenance"]["observed_bid_amount"] is None and result["provenance"]["provider_due_date"] is None
    assert not result["provenance"]["account_costs_verified"] and not result["provenance"]["paper_entry_authority"]
    assert not any(d.get("basis") == "HISTORICAL_REPLAY" for d in repo.evaluate(
        {}, datetime.fromisoformat("2026-09-29T18:00:00+00:00")))
    assert json.loads(json.dumps(repo.evaluate({}, SESSION), allow_nan=False)) == repo.evaluate({}, SESSION)


def test_december_panel_is_available_only_after_capture_and_remains_open_until_due():
    captured = datetime.fromisoformat("2026-12-05T16:13:10.829275+00:00")
    due = datetime.fromisoformat("2026-12-10T17:00:00-03:00")
    def panel(at, prior=()):
        return [r for r in repo.evaluate({"OPEN_FAMILY_CASES": prior}, at)
                if r["reference"] == "IOL_PUBLIC:2026-12-04:ARS:6:CONTADO_FUTURO"]
    assert panel(captured - timedelta(microseconds=1)) == []
    opened, = panel(captured)
    assert opened["state"] == "OPEN" and opened["entry_at"] == "2026-12-04T16:59:59-03:00"
    assert opened["source_at"] == captured.isoformat() and "net_pnl" not in opened
    assert opened["tna_percent"] == "25.047630"
    assert opened["provenance"]["panel_borrower_rate_pct_unused"] == "13.30"
    assert opened["provenance"]["observed_bid_amount"] is None
    assert panel(due - timedelta(microseconds=1), [opened]) == [opened]
    closed, = panel(due, [opened])
    assert (closed["entry_cash"], closed["gross_interest"], closed["fees"], closed["net_pnl"]) == (
        "100000.00", "411.74", "39.45", "372.29")


@pytest.mark.parametrize("changed", [
    {"maturity_at": "2026-12-24T17:00:00-03:00"}, {"instrument": "DOLAR5"},
    {"fees": "-1.00"}, {"gross_interest": "999"}, {"entry_cash": "1.00"},
])
def test_invalid_restored_contract_cannot_free_the_sleeve_or_issue_credit(changed):
    opened, = prospective(snapshot([native(SESSION)]), SESSION)
    inputs = snapshot([native(SESSION)])
    inputs["OPEN_FAMILY_CASES"] = [{**opened, **changed}]
    result, = prospective(inputs, DUE)
    assert result["reason"] == "REPO_OPENING_RECEIPT_INVALID" and "exit_cash" not in result


@pytest.mark.parametrize("response,code", [
    ({}, "REPO_FORMAT_UNVERIFIED"), ([], "REPO_EMPTY_RESPONSE"),
    ([{"position": 2}], "REPO_FIRST_LEVEL_MISSING"),
    ([{"position": 1}] * 2, "REPO_FIRST_LEVEL_AMBIGUOUS"),
    ([{"position": 1, "currency": "USD"}], "REPO_IDENTITY_MISMATCH"),
    ([{"position": 1, "due_date": "?"}], "REPO_MATURITY_INVALID"),
    ([{"position": 1, "due_date": "2026-12-29"}], "REPO_MATURITY_MISMATCH"),
    ([{"position": 1, "bid": {"amount": 0, "rate": 30}}], "REPO_NO_POSITIVE_RATE_AND_AMOUNT"),
])
def test_repo_rejection_is_explained_without_granting_entry(tmp_path, monkeypatch, response, code):
    client = IOLRestReadOnly(tmp_path, clock=lambda: SESSION.timestamp())
    monkeypatch.setattr(client, "_get", lambda *args: response)
    reason = {}
    assert client._repo_quote("ARS", 5, {"term_id": 671, "due_date": "2026-12-28"}, diagnostic=reason) is None
    assert reason == {"book_reason": code}


def test_conflicting_native_echo_and_unranked_single_level_remain_reference_only(tmp_path, monkeypatch):
    client = IOLRestReadOnly(tmp_path, clock=lambda: SESSION.timestamp())
    term = {"term_id": 671, "term_days": 5, "due_date": "2026-12-28", "min_amount": 100000}
    sides = deepcopy(native(SESSION)["provider_book_sides"])
    monkeypatch.setattr(client, "_get", lambda *args: [{"position": 1, "term_id": 999, **sides}])
    assert client._repo_quote("ARS", 5, term) is None
    monkeypatch.setattr(client, "_get", lambda *args: [{"position": 1, "due_date": "2026-12-29", **sides}])
    assert client._repo_quote("ARS", 5, term) is None
    monkeypatch.setattr(client, "_get", lambda *args: [sides])
    row = client._repo_quote("ARS", 5, term)
    assert row["reference_only"] and row["book_position"] is None
    assert prospective(snapshot([row]), SESSION)[0]["reason"] == "REPO_BEST_BID_UNVERIFIED"


def test_explicit_provider_currency_conflict_does_not_relabel_a_repo_or_hide_other_terms(tmp_path, monkeypatch):
    client = IOLRestReadOnly(tmp_path, clock=lambda: SESSION.timestamp())
    requested = []

    def read(path, args):
        if path.endswith("/terms"):
            return [{"term_days": 5, "term_id": 671, "due_date": "2026-12-28", "currency": "USD"},
                    {"term_days": 6, "term_id": 672, "due_date": "2026-12-29", "currency": "ARS"}]
        requested.append(args["term_id"])
        return [{"position": 1, **native(SESSION)["provider_book_sides"]}]

    monkeypatch.setattr(client, "_get", read)
    result = client.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})
    assert requested == [672]
    row, = result["rates"]
    assert row["currency"] == "ARS" and row["term_days"] == 6 and row["reference_only"] is True

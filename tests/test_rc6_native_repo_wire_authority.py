"""Native IOL repo transport receipts alone do not authorize PAPER entry."""
from copy import deepcopy
from datetime import datetime
import json
import pytest
from iol_rest_readonly_rc6 import IOLRestReadOnly
from rc6_iol_family_reference import collect
SESSION = datetime.fromisoformat("2026-12-23T16:40:00-03:00")

def native(when, position=1):
    return {"term_days": 5, "term_id": 671, "side": "COLOCADORA", "currency": "ARS",
            "due_date": "2026-12-28T00:00:00Z", "minimum_amount": 100000, "tna": 25,
            "available_amount": 2000000, "book_position": position,
            "provider_book_sides": {"bid": {"rate": 25, "amount": 2000000},
                                    "ask": {"rate": 81, "amount": 9000000}},
            "received_at": when.isoformat(), "reference_only": True, "transport": "IOL_REST"}


def test_collector_native_terms_preserve_reference_only_book(tmp_path, monkeypatch):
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
    assert saved["decision_effect"] == "OBSERVE_ONLY" and saved["real_money_authorized"] is False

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

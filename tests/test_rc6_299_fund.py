"""Reproduce pre-floor IOL bar clocks through the collector and gateway without broker access."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from be_paper_engine import PaperStore
from iol_shadow_collector_rc6 import CollectionPolicy
from rc6_fund_nav_history import observed_history, valid_nav_confirmation
from rc6_fund_paper_runtime import NATIVE_SCHEMA
from rc6_iol_family_reference import fund_daily_read_due
from rc6_paper_family_lifecycle import init_schema
from tests.test_rc6_iol_migration_offhost import iol_gateway
from tests.test_rc6_iol_native_fund_history import bar, setup_collector


SYMBOL = "ADBARFA"
DAY = "2026-12-14"
OPEN = datetime.fromisoformat(DAY + "T10:01:31-03:00")
NATIVE = datetime.fromisoformat(DAY + "T17:48:52-03:00")
FIRST = datetime.fromisoformat("2026-12-15T09:50:20-03:00")
ROW = {"date": DAY, "time": int(NATIVE.timestamp()), "close": "12.3450"}


@pytest.fixture
def pending(iol_gateway, tmp_path):
    path = tmp_path / "paper.db"
    store = PaperStore(path)
    init_schema(store)
    transport, args, tick = setup_collector(iol_gateway, tmp_path, SYMBOL, path)
    identity = dict(schema=NATIVE_SCHEMA, symbol=SYMBOL, currency="ARS", market="BCBA")
    with store.connect() as db:
        db.execute("""INSERT INTO paper_family_lifecycle(lifecycle_id,family,instrument,currency,state,updated_at)
            VALUES('fund','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""", (SYMBOL, OPEN.isoformat()))
        db.execute("""INSERT INTO paper_family_lifecycle_events(event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
            VALUES('entry','fund','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
            (OPEN.isoformat(), json.dumps({"fci_entry_v1": identity})))

    def collect(at, *rows):
        transport.responses["bars"] = {**args, "total_bars": len(rows), "bars": list(rows)}
        result = tick(at, funds_only=True, pending_only=True)
        return result["fci_nav_reads"][SYMBOL], result["fci_nav_histories"].get(SYMBOL)

    def due(at):
        return fund_daily_read_due(root=tmp_path, db_path=str(path), now=at, pending_only=True)["due"]

    return collect, due, tmp_path / "iol_family_reference_latest.json"


def test_prior_release_rejection_gets_a_single_exact_recheck_and_no_forward_dating(pending):
    collect, due, path = pending
    assert not due(NATIVE)
    same_day, history = collect(OPEN.replace(hour=22), ROW)
    assert history is None and "nav_close_rejection" not in same_day
    first, history = collect(FIRST, ROW)
    assert history is None and first["state"] == "READ_FAILED"
    # Build the #298 receipt as emitted before a per-bar digest was available.
    saved = json.loads(path.read_text())
    del saved["fci_nav_reads"][SYMBOL]["nav_close_rejection"]["bar_sha256"]
    path.write_text(json.dumps(saved))
    second = FIRST + timedelta(minutes=1)
    assert due(second)
    accepted, history = collect(second, ROW)
    mark = observed_history(history, SYMBOL, "ARS", second)[DAY]
    assert accepted["state"] == "BARS_OBSERVED" and mark["nav"] == ROW["close"]
    assert datetime.fromisoformat(mark["provider_bar_at"]) == NATIVE
    assert mark["known_at"] == second.isoformat()
    proof = mark["nav_confirmation"]
    assert proof["first_received_at"] == FIRST.isoformat() and proof["match"] == "EXACT_RESPONSE"
    assert not due(second + timedelta(hours=2))
    with pytest.raises(ValueError, match="CAPTURE_INVALID"):
        observed_history(history, SYMBOL, "ARS", second - timedelta(microseconds=1))
    for mutation in ({"first_received_at": second.isoformat()}, {"first_received_at": NATIVE.isoformat()},
                     {"first_response_sha256": "a"*64}, {"bar_sha256": "f"*64}, {"match": "unknown"}):
        damaged = deepcopy(history)
        damaged["marks"][DAY]["nav_confirmation"].update(mutation)
        with pytest.raises(ValueError, match="PROVENANCE_INVALID"):
            observed_history(damaged, SYMBOL, "ARS", second)


def test_only_the_required_daily_bar_must_repeat(pending):
    collect, due, _ = pending
    old = bar(OPEN - timedelta(days=3))
    first, history = collect(FIRST, old, ROW)
    assert history is None and "bar_sha256" in first["nav_close_rejection"]
    assert not due(FIRST + timedelta(seconds=3599))
    second = FIRST + timedelta(hours=1)
    accepted, history = collect(second, {**ROW, "close": "12.345"}, bar(OPEN - timedelta(days=4)))
    mark = observed_history(history, SYMBOL, "ARS", second)[DAY]
    assert accepted["state"] == "BARS_OBSERVED" and mark["nav_confirmation"]["match"] == "DAILY_BAR"
    assert mark["nav_confirmation"]["first_response_sha256"] != accepted["response_sha256"]
    assert not valid_nav_confirmation(SYMBOL, "USD", mark)
    assert not valid_nav_confirmation("OTHER", "ARS", mark)
    assert not valid_nav_confirmation(SYMBOL, "ARS", {**mark, "nav": "12.3451"})


def test_shared_quota_deferral_does_not_erase_the_first_read_or_supply_confirmation(pending, iol_gateway):
    collect, due, _ = pending
    server, _, _, advance = iol_gateway
    governor = server._rest.governor
    default = governor.policy
    first, _ = collect(FIRST, ROW)
    governor.policy = CollectionPolicy(max_calls_per_minute=1)
    retry = FIRST + timedelta(hours=1)
    deferred, history = collect(retry, ROW)
    assert deferred["state"] == "DEFERRED" and history is None
    assert deferred["pending_confirmation"] == first
    governor.policy = default
    advance(60)
    later = retry + timedelta(minutes=1)
    assert due(later)
    current, history = collect(later, ROW)
    assert current["state"] == "BARS_OBSERVED" and "pending_confirmation" not in current
    assert history["marks"][DAY]["nav_confirmation"]["first_received_at"] == FIRST.isoformat()


@pytest.mark.parametrize("rows", [
    [{**ROW, "close": "12.3451"}], [{**ROW, "time": ROW["time"] + 1}], [ROW, ROW],
    [ROW, {**ROW, "close": "12.5"}], [{**ROW, "is_final": False}], [{**ROW, "provisional": True}],
    [{**ROW, "interval": "5m"}], [{**ROW, "currency": "USD"}], [{**ROW, "symbol": "OTHER"}],
])
def test_changed_ambiguous_or_incomplete_data_never_confirm_the_prior_read(pending, rows):
    collect, _, _ = pending
    collect(FIRST, ROW)
    rejected, history = collect(FIRST + timedelta(hours=1), *rows)
    assert rejected["state"] == "READ_FAILED" and history is None

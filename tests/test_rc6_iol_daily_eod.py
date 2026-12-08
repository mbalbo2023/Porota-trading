"""Native daily bars coexist with sampled history and never claim a settlement."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3

import pytest

from be_paper_engine import PaperStore
from iol_rest_readonly_rc6 import IOLRestError
import rc6_iol_daily_eod as eod
from rc6_postclose_source_contract import postclose_eod_receipt, verified_current_source, observed_current_source


AT = datetime.fromisoformat("2026-12-04T18:30:00-03:00")
GGAL = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
AAPL = ("AAPL", "CEDEARS", "BYMA", "ARS", "A-24HS")


@pytest.mark.parametrize("clock,session", [
    ("2026-12-08T12:00:00-03:00", "2026-12-04"),
    ("2026-12-09T10:20:00-03:00", "2026-12-04"),
    ("2026-12-09T18:14:59-03:00", "2026-12-04"),
    ("2026-12-09T18:15:00-03:00", "2026-12-09"),
])
def test_completed_session_uses_real_calendar_and_postclose_floor(clock, session):
    assert eod.latest_complete_session(datetime.fromisoformat(clock)).isoformat() == session


def capture(symbol="GGAL", *, at=AT, bars=True, family="ACCIONES", currency="ARS"):
    session = eod.latest_complete_session(at)
    provider = datetime.combine(session, datetime.min.time(), at.tzinfo).replace(hour=17)
    asset = {"symbol": symbol, "market": "BCBA", "type": family, "currency": currency,
             "observed_at": (at-timedelta(seconds=1)).isoformat(), "description": "PRIVATE_UNUSED_TEXT"}
    raw = {"symbol": symbol, "market": "BCBA", "total_bars": int(bars), "bars": [{
        "timestamp": provider.timestamp(), "datetime": provider.isoformat(),
        "open": 100, "high": 110, "low": 90, "close": 105, "volume": 1000}] if bars else []}
    return eod.market_capture(asset, raw, session, received_at=at)


def position(connection, key, *, number, opened=None, closed=None):
    connection.execute("""INSERT INTO paper_positions(
        paper_id,source,strategy_version,symbol,asset_class,settlement,status,quantity,
        entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,features_json,
        currency,market,currency_source) VALUES(?,'PRODUCTION_PAPER','FIXTURE',?,?,?,'CLOSED',
        '1','100','0','98','104',?,?,'{}',?,?,'IOL_REST')""", (
        "PAPER-fixture-" + str(number), key[0], key[1], key[4],
        (opened or AT.replace(hour=10)).isoformat(), (closed or AT.replace(hour=17)).isoformat(), key[3], key[2]))


def database(tmp_path, monkeypatch, keys=(GGAL, AAPL), *, operated=None):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    store = PaperStore(str(path))
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    with store.connect() as connection:
        connection.execute("""CREATE TABLE candidate_identity_v2(
            ticker,instrument_type,market,currency,settlement,can_simulate,status,detail,checked_at,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        connection.executemany("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                               [(*key, AT.isoformat()) for key in keys])
        for number, key in enumerate(keys if operated is None else operated):
            position(connection, key, number=number)
    return path


class Client:
    def __init__(self, at=AT, *, bars=True, error=None):
        self.at, self.bars, self.error, self.calls = at, bars, error, []

    def call(self, method, arguments):
        self.calls.append((method, arguments))
        if self.error:
            raise self.error
        return capture(arguments["symbol"], at=self.at, bars=self.bars,
                       family="CEDEARS" if arguments["symbol"] == "AAPL" else "ACCIONES")


def test_bounded_checkpoint_resumes_and_preserves_native_receipt_clocks(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch)
    client = Client()
    first = eod.collect(db_path=path, now=AT, client=client, max_steps=1)
    assert (first["verified_native_series"], first["required_native_series"], first["coverage_state"]) == (1, 2, "PARTIAL")
    partial = postclose_eod_receipt(AT, db_path=path)
    assert partial["state"] == "PARTIAL_SOURCE_SESSION"
    assert partial["verified_native_series"] == 1
    assert observed_current_source(partial, AT)
    assert not verified_current_source(partial, AT)
    second = eod.collect(db_path=path, now=AT+timedelta(minutes=1), client=client)
    assert second["verified_native_series"] == 2 and second["coverage_state"] == "COMPLETE"
    assert len(client.calls) == 2
    assert all(method == "get_daily_eod_reference" for method, _ in client.calls)
    assert all(args["session"] == "2026-12-04" for _, args in client.calls)
    again = eod.collect(db_path=path, now=AT+timedelta(minutes=2), client=client)
    assert again["attempted_this_run"] == 0 and len(client.calls) == 2
    saved = eod._read(eod.receipt_path(path))
    assert all(row["first_known_at"] == AT.isoformat() for row in saved["entries"].values())
    assert "PRIVATE_UNUSED_TEXT" not in json.dumps(saved)
    assert len(list((eod.receipt_path(path).parent / "iol_daily_eod_records").glob("*.json"))) == 2
    receipt = postclose_eod_receipt(AT+timedelta(minutes=2), db_path=path)
    assert verified_current_source(receipt, AT+timedelta(minutes=2))
    assert receipt["verified_exact_keys"] == receipt["required_exact_keys"] == 0
    assert receipt["scope"] == eod.SCOPE and receipt["settlement"] == "UNREPORTED"
    assert receipt["all_families_approved"] is receipt["paper_entry_authority"] is receipt["density_authority"] is False


def test_same_symbol_settlements_share_one_native_series_and_ambiguous_currency_holds(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL, (*GGAL[:4], "INMEDIATA")))
    client = Client()
    result = eod.collect(db_path=path, now=AT, client=client)
    assert (result["target_exact_keys"], result["required_native_series"], len(client.calls)) == (2, 1, 1)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                           (*GGAL[:3], "USD", GGAL[4], AT.isoformat()))
        position(connection, (*GGAL[:3], "USD", GGAL[4]), number=99)
    held = eod.collect(db_path=path, now=AT, client=client)
    assert held["verified_native_series"] == 0 and len(client.calls) == 1
    assert held["reason_counts"] == {"IOL_EOD_AMBIGUOUS_NATIVE_IDENTITY": 1}


def test_empty_native_response_retries_without_promoting_a_sampled_bar(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    empty = Client(bars=False)
    first = eod.collect(db_path=path, now=AT, client=empty)
    assert first["verified_native_series"] == 0
    eod.collect(db_path=path, now=AT+timedelta(minutes=1), client=empty)
    assert len(empty.calls) == 1
    later = AT+timedelta(minutes=31)
    observed = eod.collect(db_path=path, now=later, client=Client(later))
    assert observed["verified_native_series"] == 1
    assert len(list((eod.receipt_path(path).parent / "iol_daily_eod_records").glob("*.json"))) == 2
    assert not (tmp_path / "market_history.db").exists()


def test_real_response_clock_after_start_is_accepted_without_refreshing_first_known(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    received = AT + timedelta(seconds=1)
    result = eod.collect(db_path=path, now=AT, clock=lambda: AT+timedelta(seconds=2), client=Client(received))
    assert result["verified_native_series"] == 1
    saved = eod._read(eod.receipt_path(path))
    assert saved["entries"]["GGAL|BCBA"]["first_known_at"] == received.isoformat()


@pytest.mark.parametrize("status", [401, 429])
def test_owner_backpressure_stops_the_batch_without_fabricating_coverage(tmp_path, monkeypatch, status):
    path = database(tmp_path, monkeypatch)
    client = Client(error=IOLRestError("IOL_REST_HTTP_ERROR", status_code=status))
    result = eod.collect(db_path=path, now=AT, client=client)
    assert len(client.calls) == 1 and result["verified_native_series"] == 0
    assert result["required_native_series"] == 2 and result["pending_series"] == 2


@pytest.mark.parametrize("mutation", ["range", "clock", "settlement", "secret"])
def test_mutated_capture_is_not_promoted_even_after_rehashing(tmp_path, monkeypatch, mutation):
    path = database(tmp_path, monkeypatch, (GGAL,))
    eod.collect(db_path=path, now=AT, client=Client())
    payload = eod._read(eod.receipt_path(path))
    entry = payload["entries"]["GGAL|BCBA"]
    if mutation == "range":
        entry["capture"]["bar"]["low"] = "1000"
    elif mutation == "clock":
        entry["capture"]["known_at"] = (AT+timedelta(days=1)).isoformat()
    elif mutation == "settlement":
        entry["capture"]["settlement"] = "A-24HS"
    else:
        entry["capture"]["secret"] = "UNTRUSTED_PRIVATE_TEXT"
    entry["capture_sha256"] = eod.digest(entry["capture"])
    payload["receipt_sha256"] = eod.digest({k: v for k, v in payload.items() if k != "receipt_sha256"})
    eod._write(eod.receipt_path(path), payload)
    assert postclose_eod_receipt(AT, db_path=path)["state"] == "PROVISIONAL_POSTCLOSE_SOURCE_PENDING"


def test_old_native_session_cannot_certify_next_postclose(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    eod.collect(db_path=path, now=AT, client=Client())
    next_day = datetime.fromisoformat("2026-12-09T18:30:00-03:00")
    receipt = postclose_eod_receipt(next_day, db_path=path)
    assert receipt["reason"] == "IOL_EOD_SOURCE_SESSION_PENDING"
    assert receipt["previous_native_session"] == "2026-12-04"
    assert not verified_current_source(receipt, next_day)


def test_large_catalog_extension_never_blocks_required_business_or_resets_progress(tmp_path, monkeypatch):
    keys = (GGAL,) + tuple((f"CAT{i:04d}", *GGAL[1:]) for i in range(2060))
    path = database(tmp_path, monkeypatch, keys, operated=(GGAL,))
    client = Client()
    first = eod.collect(db_path=path, now=AT, client=client, max_steps=1)
    assert first["required_native_series"] == first["verified_native_series"] == 1
    assert first["coverage_state"] == "COMPLETE" and first["reference_catalog_truncated"]
    assert first["reference_required_native_series"] > 0
    assert client.calls[0][1]["symbol"] == "GGAL"
    saved = eod._read(eod.receipt_path(path))["entries"]["GGAL|BCBA"]
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                           ("AAA", *GGAL[1:], AT.isoformat()))
    second = eod.collect(db_path=path, now=AT+timedelta(minutes=1), client=client, max_steps=1)
    assert second["verified_native_series"] == second["required_native_series"] == 1
    assert eod._read(eod.receipt_path(path))["entries"]["GGAL|BCBA"] == saved
    assert [args["symbol"] for _, args in client.calls] == ["GGAL", "AAA"]
    assert verified_current_source(postclose_eod_receipt(AT+timedelta(minutes=1), db_path=path), AT+timedelta(minutes=1))


def test_managed_carry_is_required_but_an_unrelated_old_close_is_not(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL, AAPL), operated=())
    with sqlite3.connect(path) as connection:
        position(connection, GGAL, number=1, opened=AT-timedelta(days=2), closed=AT+timedelta(days=1))
        position(connection, AAPL, number=2, opened=AT-timedelta(days=2), closed=AT-timedelta(days=1))
    result = eod.collect(db_path=path, now=AT, client=Client(), max_steps=1)
    assert result["verified_native_series"] == result["required_native_series"] == 1
    assert result["reference_required_native_series"] == 1
    assert result["obligatory_scope"] == "OPERATED_OR_MANAGED_COMPLETED_SESSION"


def test_late_required_fill_invalidates_receipt_but_catalog_extension_does_not(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    client = Client()
    eod.collect(db_path=path, now=AT, client=client)
    assert verified_current_source(postclose_eod_receipt(AT, db_path=path), AT)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                           (*AAPL, AT.isoformat()))
    assert verified_current_source(postclose_eod_receipt(AT, db_path=path), AT)
    with sqlite3.connect(path) as connection:
        position(connection, AAPL, number=99)
        connection.execute("INSERT INTO paper_fills VALUES(NULL,?,'PRODUCTION_PAPER','BUY_SIMULATED',?,'1','100','0','0')",
                           ('PAPER-fixture-99', AT.replace(hour=10).isoformat()))
    stale = postclose_eod_receipt(AT, db_path=path)
    assert stale['reason'] == 'IOL_EOD_REQUIRED_COHORT_CHANGED'
    assert not observed_current_source(stale, AT) and not verified_current_source(stale, AT)
    rebuilt = eod.collect(db_path=path, now=AT, client=client)
    assert rebuilt['verified_native_series'] == rebuilt['required_native_series'] == 2
    assert [args['symbol'] for _,args in client.calls] == ['GGAL','AAPL']
    assert verified_current_source(postclose_eod_receipt(AT, db_path=path), AT)


def test_shared_gateway_capacity_defers_one_key_and_retries_without_poisoning_batch(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch)
    client = Client(error=IOLRestError('IOL_GATEWAY_RATE_HOLD'))
    first = eod.collect(db_path=path, now=AT, client=client)
    assert len(client.calls) == 1 and first['verified_native_series'] == 0
    checkpoint = eod._read(eod.receipt_path(path))
    assert len(checkpoint['entries']) == 1
    assert 'retry_after' not in next(iter(checkpoint['entries'].values()))
    client.error = None
    second = eod.collect(db_path=path, now=AT, client=client)
    assert second['verified_native_series'] == second['required_native_series'] == 2


def test_unsafe_paper_counter_blocks_before_any_gateway_call(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE observer_state SET real_orders_sent=1")
    client = Client()
    with pytest.raises(ValueError, match="IOL_EOD_PAPER_SAFETY_REQUIRED"):
        eod.collect(db_path=path, now=AT, client=client)
    assert client.calls == []


@pytest.mark.parametrize("elapsed,expected", [(0, "NATIVE_BARS_OBSERVED"), (34, "DEFERRED")])
def test_existing_local_archive_cli_runs_native_step_within_its_process_budget(
        tmp_path, monkeypatch, capsys, elapsed, expected):
    import rc6_local_eod_history as local
    path = database(tmp_path, monkeypatch, (GGAL,))
    monkeypatch.setattr(local, "consolidate", lambda *_, **__: {"state": "LOCAL_EOD_READY", "provider_requests": 0})

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AT.astimezone(tz) if tz is not None else AT

    ticks = iter((0, elapsed))
    monkeypatch.setattr(local, "datetime", Clock)
    monkeypatch.setattr(local.time, "monotonic", lambda: next(ticks))
    calls = []

    def native(**kwargs):
        calls.append(kwargs)
        return {"state": "NATIVE_BARS_OBSERVED", "scope": eod.SCOPE}

    monkeypatch.setattr(eod, "collect", native)
    assert local.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "LOCAL_EOD_READY" and result["provider_requests"] == 0
    assert result["iol_native_eod"]["state"] == expected
    assert len(calls) == int(elapsed == 0)
    if calls:
        assert calls[0]["db_path"] == path and calls[0]["budget_seconds"] <= 8

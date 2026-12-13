"""11 Dec: session summary mixed with updates. Synthetic rows, physical counts."""
from datetime import date, datetime, timedelta
from copy import deepcopy

import pytest

import rc6_iol_daily_eod as eod
from iol_rest_readonly_rc6 import IOLRestReadOnly, IOLRestError
from rc6_iol_daily_bar import MAX_DAILY_SOURCE_ROWS
from tests.test_rc6_iol_daily_eod import database
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients

SESSION = date(2026, 12, 11)
NOW = datetime.fromisoformat("2026-12-13T09:30:00-03:00")
START = datetime.fromisoformat("2026-12-11T10:30:20-03:00")
EQUITY = ("BMA", "ACCIONES", "BYMA", "ARS", "A-24HS")
COUNTS = [("BMA", 681, 1492), ("AL30", 1544, 3088), ("AL35", 510, 1133), ("AO29", 644, 1251)]


def point(stamp, **args):
    return dict({"timestamp": int(stamp.timestamp()), "datetime": stamp.isoformat(),
                 "open": 99, "high": 101, "low": 98, "close": 100, "volume": 5}, **args)


def summary(equity=True, **args):
    return point(START.replace(hour=18 if equity else 17, minute=0),
                 **dict({"low": 95, "high": 105, "close": 103, "volume": 50210}, **args))


def raw(rows, symbol="BMA"):
    return {"symbol": symbol, "market": "BCBA", "bars": rows, "total_bars": len(rows)}


def capture(rows):
    asset = dict(symbol="BMA", market="BCBA", type="ACCIONES", currency="ARS", observed_at=NOW.isoformat())
    return eod.market_capture(asset, raw(rows), SESSION, received_at=NOW)


@pytest.mark.parametrize("symbol,same,both", COUNTS)
@pytest.mark.parametrize("padded", [False, True])
def test_owner_ipc_writer_and_reader_select_daily_record_from_complete_body(
        tmp_path, tmp_path_factory, monkeypatch, symbol, same, both, padded):
    key = (symbol, "ACCIONES" if symbol == "BMA" else "BONOS", *EQUITY[2:])
    path = database(tmp_path, monkeypatch, keys=(key,), operated=())
    updates = [point(START + timedelta(seconds=i), volume=10+i, close=99+i%2)
               for i in range(same-1)]
    prior = [point(START - timedelta(days=1, seconds=-i)) for i in range(both-same)] if padded else []
    # A full day and the tail of the next can fall outside the former sample.
    # Put the true summary in the middle; no dependence on wire order.
    final = summary(symbol == "BMA")
    rows = prior + updates[:-1] + [final, updates[-1]]
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as gateway:
        server, client, wire, _ = gateway
        collector, _ = _scheduled_reference_clients(server, client)
        wire.now = NOW
        wire.responses["bars"] = raw(rows, symbol)
        receipt = eod.collect(db_path=path, now=NOW, client=collector)
        assert receipt["reference_verified_native_series"] == 1, receipt["reference_reason_counts"]
        assert eod.read_receipt(path, NOW)["reference_verified_native_series"] == 1
        saved = eod._read(eod.receipt_path(path))
        entry = saved["entries"][symbol+"|BCBA"]
        cap = entry["capture"]
        assert cap["session"] == str(SESSION) and cap["response_sha256"] == eod.digest(raw(rows, symbol))
        assert cap["bar"]["volume"] == "50210" and cap["bar"]["close"] == "103"
        assert cap["bar"]["provider_bar_at"] == datetime.fromisoformat(final["datetime"]).astimezone(eod.timezone.utc).isoformat()
        assert cap["readiness"] == "NONE" and cap["settlement"] == "UNREPORTED"
        assert not receipt["paper_entry_authority"] and not cap["density_authority"]
        proof = cap["session_selection"]
        assert (proof["wire_rows"], proof["outside_session_rows"], proof["excluded_session_rows"]) == (
            len(rows), len(prior), same-1)
        assert len(list((eod.receipt_path(path).parent / "iol_daily_eod_records").glob("*.json"))) == 1
        assert eod.collect(db_path=path, now=NOW, client=collector)["attempted_this_run"] == 0
        assert wire.calls == ["token", symbol, "bars"]
        assert wire.queries[-1][1] == {"market": ["BCBA"], "from": ["2026-12-11 00:00:00"],
                                         "to": ["2026-12-11 23:59:59"]}
        corrupt = deepcopy(cap)
        corrupt["session_selection"]["wire_rows"] += 1
        assert not eod._valid_capture(corrupt, saved["targets"][symbol+"|BCBA"], str(SESSION), NOW)


def test_explicit_daily_among_intervals_keeps_only_equal_daily_duplicates():
    daily = summary(interval="1d")
    rows = [point(START, interval="1m"), daily, point(START, interval="5m"), dict(daily, volume="50210.00")]
    for body in (rows, list(reversed(rows))):
        c = capture(body)
        assert c["bar"]["volume"] == "50210" and c["session_selection"]["excluded_session_rows"] == 2
        assert c["response_selection"]["equivalent_rows_coalesced"] == 1
    with pytest.raises(ValueError, match="CONFLICTING"):
        capture(rows+[dict(daily, volume=1)])


def test_daily_after_prior_sample_only_and_identical_prior_date_not_used():
    other_day = [point(START - timedelta(days=1,seconds=-i)) for i in range(500)]
    c = capture(other_day + [summary()])
    assert c["bar"]["close"] == "103" and c["session_selection"]["outside_session_rows"] == 500


@pytest.mark.parametrize("problem", ["preclose", "range", "volume", "contradiction", "late",
                                     "foreign", "bad_time", "future", "tagged", "high", "ambiguous_volume"])
def test_no_inferred_close_from_invalid_or_ambiguous_mix(problem):
    session = summary()
    rows = [point(START), point(START+timedelta(hours=1)), session]
    if problem == "preclose":
        rows[-1] = point(START.replace(hour=17), high=105, close=103, low=95, volume=50210)
    elif problem == "range":
        rows[0]["close"] = 106
    elif problem == "volume":
        session["volume"] = 0
    elif problem == "contradiction":
        rows.append(dict(session, close=102))
    elif problem == "late":
        rows.append(point(START.replace(hour=18,minute=1)))
    elif problem == "foreign":
        rows = [point(START-timedelta(days=1), symbol="OTHER")] + rows
    elif problem == "bad_time":
        rows[0]["timestamp"] += 1
    elif problem == "future":
        rows.append(point(START+timedelta(days=3)))
    elif problem == "tagged":
        session["interval"] = "1m"
    elif problem == "high":
        session["high"] = 0
    else:
        rows.append(dict(session, volume=50211))
    with pytest.raises(ValueError):
        capture(rows)


def test_rest_fund_and_history_limit_unchanged_and_wrong_declared_count_never_filtered():
    client = object.__new__(IOLRestReadOnly)
    body = raw([point(START+timedelta(seconds=i)) for i in range(MAX_DAILY_SOURCE_ROWS)]+[summary()])
    client._get = lambda *_: body
    with pytest.raises(IOLRestError, match="HISTORICAL_RESPONSE_UNVERIFIED"):
        client.read_daily_bars("BMA", "BCBA", SESSION, SESSION)
    body["total_bars"] -= 1
    with pytest.raises(IOLRestError, match="HISTORICAL_RESPONSE_UNVERIFIED"):
        eod.read_session_envelope(client, "BMA", "BCBA", SESSION)


@pytest.mark.parametrize("reason", [eod.INTRADAY, eod.PREVIOUS_INTRADAY,
                                    "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED",
                                    "IOL_EOD_DAILY_BARS_UNVERIFIED"])
def test_previously_held_required_series_recovers_once_and_keeps_first_known(
        tmp_path, tmp_path_factory, monkeypatch, reason):
    from tests import test_rc6_iol_daily_eod as fixture
    monkeypatch.setattr(fixture, "AT", START)
    path = database(tmp_path, monkeypatch, (EQUITY,))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, EQUITY) as gateway:
        server, client, wire, _ = gateway
        collector, _ = _scheduled_reference_clients(server, client)
        wire.now = NOW
        wire.responses["bars"] = raw([point(START + timedelta(seconds=i)) for i in range(500)])
        held = eod.collect(db_path=path, now=NOW, client=collector)
        assert held["pending_series"] == 1
        loc = eod.receipt_path(path)
        previous = eod._read(loc)
        previous["entries"]["BMA|BCBA"].update(reason=reason, query_policy="completed-session-envelope.v1")
        previous["receipt_sha256"] = eod.digest({k:v for k,v in previous.items() if k!="receipt_sha256"})
        eod._write(loc, previous)
        wire.now = NOW + timedelta(seconds=5)
        wire.responses["bars"] = raw([summary(), point(START)])
        acquired = eod.collect(db_path=path, now=wire.now, client=collector)
        assert acquired["coverage_state"] == "COMPLETE" and acquired["pending_series"] == 0
        assert acquired["granularity_holds"] == {} and acquired["reason_counts"] == {}
        assert eod.read_receipt(path, wire.now)["verified_native_series"] == 1
        entry = eod._read(loc)["entries"]["BMA|BCBA"]
        assert entry["first_known_at"] == wire.now.isoformat()
        wire.now += timedelta(minutes=2)
        assert not eod.collect(db_path=path, now=wire.now, client=collector)["attempted_this_run"]
        assert eod._read(loc)["entries"]["BMA|BCBA"] == entry


def test_comparison_is_time_bound_and_never_creates_a_missing_or_revised_bar(monkeypatch):
    # Synthetic reference for a collision at the same timestamp and price.
    correct = summary()
    other = dict(correct, volume=50211)
    stamp = datetime.fromisoformat(correct["datetime"])
    asset = dict(market="BCBA", symbol="BMA", type="ACCIONES", currency="ARS")
    target = dict(symbol="BMA", market="BCBA", keys=[EQUITY])
    fingerprint = eod._bar_hash(asset, str(SESSION), stamp, correct)
    memory = {"BMA|BCBA|ACCIONES|ARS|2026-12-11": fingerprint}
    monkeypatch.setattr(eod, "_comparison_file", lambda: (NOW+timedelta(seconds=1), memory))
    with pytest.raises(ValueError, match="CONFLICTING"):
        capture([correct, other])
    monkeypatch.setattr(eod, "_comparison_file", lambda: (NOW, memory))
    for rows in ([correct, other], [other, correct]):
        c = capture(rows)
        assert c["session_selection"]["method"] == "IOL_DAILY_EXACT_MATCH"
        assert c["bar"]["volume"] == "50210" and eod._valid_capture(c, target, str(SESSION), NOW)
        c["bar"]["volume"] = "50211"
        assert not eod._valid_capture(c, target, str(SESSION), NOW)
    for row in (other, dict(correct, open=100), dict(correct, interval="1m"),
                point(stamp+timedelta(seconds=1)), dict(correct, volume="50210.0000000000000000000000000001")):
        with pytest.raises(ValueError, match="COMPARISON_MISMATCH"):
            capture([row])
    assert capture([])["state"] == "NO_BARS_RETURNED"
    assert capture([point(START-timedelta(days=1))])["bar"] is None


def test_trailing_invalid_identity_or_clock_prevents_promotion_even_beyond_old_limit():
    rows = [point(START + timedelta(seconds=i)) for i in range(600)]
    for row in (point(START, symbol="OTHER"), point(NOW+timedelta(days=1)),
                dict(summary(), timestamp=False), point(START, currency="USD")):
        with pytest.raises(ValueError):
            capture([summary()]+rows+[row])


def test_size_cap_still_applies_before_untrusted_json_is_decoded(tmp_path):
    from io import BytesIO
    from types import SimpleNamespace
    from iol_rest_readonly_rc6 import RESPONSE_LIMIT
    stream = BytesIO(b" " * (RESPONSE_LIMIT + 1))
    client = IOLRestReadOnly(tmp_path, opener=SimpleNamespace(open=lambda *a, **kw: stream),
                             clock=lambda: NOW.timestamp())
    client.active = {"access_token": "OFFHOST_ONLY_FIXTURE", "renew_at": NOW.timestamp()+90}
    with pytest.raises(IOLRestError, match="IOL_REST_RESPONSE_UNVERIFIED"):
        eod.read_session_envelope(client, "BMA", "BCBA", SESSION)
    assert client.wire_attempts == 1 and client.oauth_attempts == 0

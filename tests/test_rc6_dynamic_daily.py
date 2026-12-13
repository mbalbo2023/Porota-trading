"""Regressions use novel instruments and dates. Never use a price allowlist."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from itertools import permutations
import sqlite3

import pytest

import rc6_iol_daily_eod as eod
from tests.test_rc6_iol_daily_eod import database, Client, GGAL, AT

NOW = datetime.fromisoformat("2026-12-10T21:05:33-03:00")
DAY = NOW.date()


def bar(hour, second=0, **overrides):
    stamp = NOW.replace(hour=hour, minute=0, second=second)
    return dict(dict(date=str(DAY), time=int(stamp.timestamp()), open=100, high=109, low=89,
                     close=96, volume=874113), **overrides)


def read(rows, family="BONOS", symbol="ZN98", market="BCBA", **extra):
    asset = dict(symbol=symbol, type=family, market=market, currency="ARS", observed_at=NOW.isoformat())
    raw = dict(symbol=symbol, market=market, bars=rows, total_bars=len(rows), **extra)
    return eod.market_capture(asset, raw, DAY, received_at=NOW)


@pytest.mark.parametrize("family", sorted(eod.FAMILIES))
@pytest.mark.parametrize("lag", [0, 1])
def test_valid_summary_among_late_updates_for_each_family(family, lag):
    hour = 18 if family in {"ACCIONES", "CEDEARS", "OPCIONES"} else 17
    end = bar(hour, 21)
    early = bar(12, open=0, high=0, low=0, close=98, volume=110)
    # Same price, even the same second, possibly almost the entire volume.
    late = bar(hour, 21-lag, open=96, high=96, low=96, volume=872113)
    for rows in permutations([end, early, late]):
        result = read(list(rows), family, "NEWTK")
        assert result["bar"]["volume"] == "874113"
        assert result["bar"]["provider_bar_at"] == datetime.fromtimestamp(end["time"], timezone.utc).isoformat()
        proof = result["session_selection"]
        assert proof["excluded_session_rows"] == 2 and proof["wire_rows"] == 3
        assert result["readiness"] == "NONE" and not result["density_authority"]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("family", sorted(eod.FAMILIES))
def test_preclose_is_never_a_daily_by_cardinality(family, count):
    with pytest.raises(ValueError):
        read([bar(13)]*count, family)


@pytest.mark.parametrize("bad", [dict(volume=900000), dict(close=98), dict(open=108)])
def test_two_complete_conflicting_summaries_do_not_compete_on_size_or_order(bad):
    for rows in permutations([bar(12, volume=50), bar(17), bar(17, **bad)]):
        with pytest.raises(ValueError):
            read(list(rows))


def test_tagged_intraday_and_old_day_do_not_replace_an_explicit_current_bar():
    rows = [bar(10, interval="daily"), bar(17, interval="1m", volume=999000)]
    for order in (rows, rows[::-1]):
        result = read(order)
        assert result["bar"]["volume"] == "874113"
        assert result["session_selection"]["method"] == "EXPLICIT_DAILY"
    with pytest.raises(ValueError):
        read(rows, interval="1m")
    with pytest.raises(ValueError):
        read([bar(17, type="ACCIONES")])
    with pytest.raises(ValueError):
        read([bar(17)], asset_type="ACCIONES")
    assert read([])["state"] == "NO_BARS_RETURNED"


def test_reject_late_full_summary_covered_by_a_larger_unrelated_record():
    rows = [bar(12, volume=20), bar(17, volume=900000),
            bar(17, open=94, low=92, high=98, close=94, volume=5)]
    with pytest.raises(ValueError):
        read(rows)


def test_dynamic_proof_cannot_be_reused_for_a_different_ohlcv():
    cap = read([bar(17)])
    target = {"symbol":"ZN98", "market":"BCBA", "keys":[["ZN98","BONOS","BYMA","ARS","A-24HS"]]}
    assert eod._valid_capture(cap, target, str(DAY), NOW)
    for field in ("open", "volume", "close"):
        corrupt = deepcopy(cap)
        corrupt["bar"][field] = "97"
        assert not eod._valid_capture(corrupt, target, str(DAY), NOW)


@pytest.mark.parametrize("change", [False, True, "unavailable"])
def test_reacquisition_is_mandatory_and_retains_first_knowledge_only_if_equal(
        tmp_path, monkeypatch, change):
    path = database(tmp_path, monkeypatch, (GGAL,))
    eod.collect(db_path=path, now=AT, client=Client())
    loc = eod.receipt_path(path)
    old = eod._read(loc)
    item = old["entries"]["GGAL|BCBA"]
    original = item["capture"]
    original.pop("session_selection")
    old["query_policy"] = "old"
    item["capture_sha256"] = eod.digest(original)
    eod._write(loc.parent / "iol_daily_eod_records" / (item["capture_sha256"]+".json"), original)
    old.pop("receipt_sha256")
    old["receipt_sha256"] = eod.digest(old)
    eod._write(loc, old)
    with pytest.raises(ValueError):
        eod.read_receipt(path, AT)

    later = AT + timedelta(minutes=20)
    class New(Client):
        def call(self, *args):
            cap = super().call(*args)
            if change is True:
                cap["bar"]["volume"] = "1122"
                cap["session_selection"]["result_sha256"] = eod._selection_digest(cap)
            return cap

    client = New(later, bars=change != "unavailable")
    result = eod.collect(db_path=path, now=later, client=client)
    assert len(client.calls) == 1
    assert result["verified_native_series"] == int(change != "unavailable")
    assert eod.read_receipt(path, later)["receipt_sha256"] == result["receipt_sha256"]
    entry = eod._read(loc)["entries"]["GGAL|BCBA"]
    assert entry["capture"]["known_at"] == later.isoformat()
    assert entry["first_known_at"] == (later if change else AT).isoformat()
    if not change:
        assert entry["first_capture_sha256"] == item["capture_sha256"]
        assert eod.collect(db_path=path, now=later, client=client)["attempted_this_run"] == 0


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
def test_foreign_session_uses_its_own_clock_and_early_close(market):
    received = datetime.fromisoformat("2026-11-27T18:30:00-03:00")
    day = eod.latest_complete_session(received, market)
    assert day.isoformat() == "2026-11-27"
    assert str(eod.latest_complete_session(received.replace(hour=14), market)) == "2026-11-25"
    asset = dict(symbol="EXAMPLE", type="ETFS", market=market, currency="USD", observed_at=received.isoformat())
    closing = dict(bar(17), date=str(day), time=int(received.replace(hour=15,minute=0).timestamp()))
    raw = dict(symbol="EXAMPLE", market=market, total_bars=1, bars=[closing])
    assert eod.market_capture(asset, raw, day, received_at=received)["bar"]["close"] == "96"
    closing["time"] -= 1
    with pytest.raises(ValueError):
        eod.market_capture(asset, raw, day, received_at=received)


def financial(path, keys):
    from be_paper_engine import PaperStore
    import bu_instrument_catalog as catalog
    catalog.init_schema(PaperStore(str(path)))
    with sqlite3.connect(path) as db:
        db.executemany("""INSERT INTO financial_instrument_catalog
            VALUES(?,?,?,?,?,'PPI_FIELD','test',?,'test','AVAILABLE','NONE','{}')""",
            [(*key, AT.isoformat()) for key in keys])


def test_catalog_uses_gateway_scope_prioritizes_positions_and_rotates_beyond_one_batch(tmp_path, monkeypatch):
    from tests.test_rc6_iol_daily_eod import capture
    keys = [(f"EX{i:04d}", "ACCIONES", *GGAL[2:]) for i in range(2100)]
    keys += [(f"X{f}", f, *GGAL[2:]) for f in sorted(eod.FAMILIES - {"ACCIONES"})]
    keys += [("CONFLICT", "BONOS", *GGAL[2:]), ("CONFLICT", "BONOS", "BYMA","USD","A-24HS"),
             ("NOTOHLC", "CAUCIONES", *GGAL[2:])]
    path = database(tmp_path, monkeypatch, (GGAL,))
    financial(path, keys)
    families = dict((k[0], k[1]) for k in keys + [GGAL])
    families["MERV"] = "ETFS"

    class Source(Client):
        def call(self, method, args):
            self.calls.append(args["symbol"])
            return capture(args["symbol"], at=AT, family=families[args["symbol"]])

    client = Source()
    for tick in range(5):
        at = AT + timedelta(minutes=tick)
        result = eod.collect(db_path=path, now=at, client=client, max_steps=2)
        assert result["coverage_state"] == "COMPLETE"
        assert eod.read_receipt(path, at)["receipt_sha256"] == result["receipt_sha256"]
        ext = result["catalog_extension"]
        assert ext["state"] == "OBSERVED" and ext["series"] >= len(keys)-3
        assert ext["ambiguous_series"] == 1 and ext["observed"] == 2*tick+1
        assert ext["unqueried"] + ext["observed"] == ext["series"]
        assert len(client.calls) == len(set(client.calls)) == (tick+1)*2
    assert client.calls[0] == "GGAL" and not {"CONFLICT","NOTOHLC"}.intersection(client.calls)
    assert {families[s] for s in client.calls[1:8]} == eod.FAMILIES
    assert len(list((eod.receipt_path(path).parent / "iol_daily_eod_records").glob("*.json"))) == 10


def test_nav_is_not_an_equity_bar_and_even_a_late_minute_cannot_replace_it():
    import rc6_fund_nav_history as nav
    asset = dict(symbol="EXFUND", type="FCI", market="BCBA", currency="ARS")
    observed = dict(bar(19), close="8.012345")
    minute = dict(bar(20), interval="1m", close="7.22")
    raw = dict(symbol="EXFUND", market="BCBA", bars=[minute, observed], total_bars=2)
    result = nav.market_capture(asset, raw, DAY, DAY, received_at=NOW)
    assert nav.observed_history(result,"EXFUND","ARS",NOW)[str(DAY)]["nav"] == "8.012345"
    assert len(result["intraday_provider_clocks"]) == 1
    with pytest.raises(ValueError, match="INTERVAL_INVALID"):
        nav.market_capture(asset, dict(raw,bars=[minute],total_bars=1),DAY,DAY,received_at=NOW)

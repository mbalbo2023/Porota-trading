"""Regressions use novel instruments and dates. Never use a price allowlist."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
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
    hour = 18 if family in {"ACCIONES", "CEDEARS", "ETFS", "OPCIONES"} else 17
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


def test_etf_without_a_term_waits_for_the_last_byma_source_close():
    close = bar(18)
    for stamp in (bar(17), dict(close, time=close["time"] - 1)):
        with pytest.raises(ValueError):
            read([stamp], family="ETFS")
    selected = read([close], family="ETFS")
    assert selected["session_selection"]["method"] == "NATIVE_SESSION_CLOSE"
    assert selected["settlement"] == "UNREPORTED" and selected["readiness"] == "NONE"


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


@pytest.mark.parametrize("change", ["symbol", "venue", "calendar"])
def test_reference_proof_must_bind_each_target_and_its_completed_session(change):
    cap = read([bar(17)])
    target = {"symbol":"ZN98", "market":"BCBA", "keys":[["ZN98","BONOS","BYMA","ARS","A-24HS"]]}
    if change == "calendar":
        cap["known_at"] = (NOW + timedelta(days=1)).isoformat()
    else:
        key = list(target["keys"][0])
        key[0 if change == "symbol" else 2] = "OTHER" if change == "symbol" else "NYSE"
        target["keys"].append(key)
    assert not eod._valid_capture(cap, target, str(DAY), NOW + timedelta(days=1))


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


def test_gateway_qualifies_native_letras_and_preserves_the_contract_family(tmp_path, tmp_path_factory):
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients
    key = ("NEWBILL", "LETRAS", "BYMA", "ARS", "A-24HS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, wire, _):
        collector, _ = _scheduled_reference_clients(server, client)
        wire.now = NOW
        wire.overrides[key[0]] = {"asset_type": "Letras"}
        wire.responses["bars"] = dict(symbol=key[0], market="BCBA", bars=[bar(17)], total_bars=1)
        result = collector.call("get_daily_eod_reference", dict(symbol=key[0], market="BCBA", session=str(DAY)))
        assert result["type"] == key[1] and result["readiness"] == "NONE"
        assert wire.calls == ["token", key[0], "bars"]


def test_mixed_ohlc_snapshot_with_missing_range_does_not_override_native_close():
    row = bar(17, open=98, high=0, low=0, volume=874111)
    for rows in ([bar(17), row], [row, bar(17)]):
        assert read(rows)["bar"]["volume"] == "874113"
    with pytest.raises(ValueError):
        read([row])
    with pytest.raises(ValueError):
        read([bar(17), dict(row, open=500)])


def test_nyse_reports_session_in_new_york_even_when_art_has_changed_day():
    from zoneinfo import ZoneInfo
    at = datetime.fromisoformat("2026-12-11T00:35:00-03:00")
    t = at - timedelta(minutes=5)
    assert t.astimezone(ZoneInfo("America/New_York")).date() == DAY
    asset = dict(type="ACCIONES", currency="USD", market="NYSE", symbol="EXT", observed_at=at.isoformat())
    row = bar(18, time=int(t.timestamp()))
    raw = dict(symbol="EXT", market="NYSE", bars=[row], total_bars=1)
    c = eod.market_capture(asset, raw, DAY, received_at=at)
    assert c["session"] == str(DAY)
    target = dict(symbol="EXT",market="NYSE",keys=[["EXT","ACCIONES","NYSE","USD","A-24HS"]])
    assert eod._valid_capture(c, target, str(DAY), at)
    with pytest.raises(ValueError):
        eod.market_capture(asset, dict(raw, bars=[dict(row, date=str(at.date()))]), DAY, received_at=at)
    # 2027 US regular equities now have an independently reviewed calendar.
    # The previous US business day can be in the already audited 2026 year.
    assert eod.latest_complete_session(at.replace(year=2027, month=1, day=2), "NYSE") == date(2026, 12, 31)
    with pytest.raises(ValueError, match="IOL_EOD_CALENDAR_UNVERIFIED"):
        eod.latest_complete_session(at.replace(year=2028, month=1, day=2), "NYSE")


@pytest.mark.parametrize("where", ["row", "response"])
@pytest.mark.parametrize("family", ["ACCIONES", "FCI_EXTERIOR"])
def test_nav_cannot_be_obtained_from_a_different_family(where, family):
    from rc6_fund_nav_history import market_capture
    asset = dict(symbol="EXFUND", type="FCI", market="BCBA", currency="ARS")
    rows = [bar(19)]
    raw = dict(symbol="EXFUND",market="BCBA",bars=rows,total_bars=1)
    (raw if where == "response" else rows[0])["asset_type"] = family
    with pytest.raises(ValueError, match="IDENTITY_MISMATCH"):
        market_capture(asset, raw, DAY, DAY, received_at=NOW)


def test_budget_overflow_from_eligible_catalog_still_rotates_across_families(tmp_path, monkeypatch):
    from tests.test_rc6_iol_daily_eod import capture
    keys = [(f"AAA{i:04d}", "ACCIONES", *GGAL[2:]) for i in range(eod.MAX_KEYS + 7)]
    # The release also supplies a local ETF reference independently of
    # the SQL rows. Its two settlements represent a single daily series.
    keys += [("ZZZZ", "BONOS", *GGAL[2:]), ("MERV", "ETFS", *GGAL[2:])]
    path = database(tmp_path, monkeypatch, keys, operated=(GGAL,))
    financial(path, keys)
    class Collector(Client):
        def call(self, method, args):
            self.calls.append(args["symbol"])
            return capture(args["symbol"], at=AT, family="BONOS" if args["symbol"] == "ZZZZ" else "ACCIONES")
    client = Collector()
    for i in range(3):
        result = eod.collect(db_path=path, now=AT+timedelta(minutes=i), client=client, max_steps=1)
        assert result["coverage_state"] == "COMPLETE"
        assert result["reference_catalog_truncated"]
    assert client.calls[0] == "GGAL" and "ZZZZ" in client.calls
    assert result["catalog_extension"]["series"] == len(keys)
    assert len(set(client.calls)) == 3


def test_every_catalog_row_has_an_explicit_route_and_indices_never_enter_scanner(tmp_path, monkeypatch):
    from bv_paper_runtime import _iol_gateway_scopes
    from be_paper_engine import PaperStore
    from rc6_iol_market_gateway import iol_gateway_identities
    path = database(tmp_path, monkeypatch, (GGAL,))
    index = ("EXIDX", "INDICES", "BYMA", "ARS", "INMEDIATA")
    examples = [index, GGAL, ("SAVING","FCI",*GGAL[2:]), ("REPO","CAUCIONES",*GGAL[2:]),
                ("ABC","FUTUROS","A3","ARS","INMEDIATA"), ("UNCERTAIN","BONOS","UNKNOWN","ARS","INMEDIATA")]
    financial(path, examples)
    roles, _, refs, t1 = _iol_gateway_scopes(PaperStore(str(path)), now=AT)
    assert index in refs and index not in t1
    assert not iol_gateway_identities([index])
    assert not any(index in allowed for allowed in roles.values())
    result = eod.collect(db_path=path, now=AT, client=Client(), max_steps=1)
    routes = result["catalog_extension"]["routes"]
    assert routes == {"NATIVE_OHLCV": 2, "FUND_NAV": 1, "CAUCION_RATE_AND_TERM": 1,
                      "A3_CONTRACT_CLOSE": 1, "UNVERIFIED_IDENTITY": 1}
    assert not result["all_families_approved"]


def test_reference_only_index_has_no_order_or_settlement_authority(tmp_path, tmp_path_factory):
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients
    from iol_rest_readonly_rc6 import IOLRestError
    key = ("EXIDX", "INDICES", "BYMA", "ARS", "INMEDIATA")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, GGAL) as (server, client, wire, _):
        collector, _ = _scheduled_reference_clients(server, client)
        wire.now = NOW
        server.refresh_scope({"scanner": [GGAL], "exit_reader": []}, reference_allowed=[key])
        wire.responses["EXIDX"] = dict(symbol=key[0], market="BCBA", currency="ARS", asset_type="INDICE")
        wire.responses["bars"] = dict(symbol=key[0], market="BCBA", bars=[bar(18)], total_bars=1)
        result = collector.call("get_daily_eod_reference", dict(symbol=key[0], market="BCBA", session=str(DAY)))
        assert result["type"] == key[1] and result["readiness"] == "NONE"
        assert result["settlement"] == "UNREPORTED" and not result["density_authority"]
        with pytest.raises(IOLRestError):
            collector.call("get_asset_depth", dict(symbol=key[0],market="BCBA",term="T0"))
        assert wire.calls == ["token", key[0], "bars"]


def test_shadow_on_alias_and_missing_currency_are_visible_but_never_widen_live_scope(tmp_path,monkeypatch):
    from bv_paper_runtime import _iol_gateway_scopes
    from be_paper_engine import PaperStore
    from rc6_iol_eod_catalog import Catalog
    path=database(tmp_path,monkeypatch,(GGAL,))
    bond=("SHADOWBOND","BONOS",*GGAL[2:])
    note=("NOTE","ON",*GGAL[2:])
    foreign=("TESTUS","ACCIONES","NASDAQ","USD","A-24HS")
    bad=("UNKNOWNID","CEDEARS","BYMA","UNKNOWN","A-24HS")
    financial(path,[GGAL,bond,note,foreign,bad])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE financial_instrument_catalog SET status='OBSERVED_SHADOW' WHERE ticker<>'GGAL'")
        db.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE ticker='NOTE'")
    daily=set()
    allowed,_,refs,t1=_iol_gateway_scopes(PaperStore(str(path)),now=AT,daily_only=daily)
    alias=("NOTE","OBLIGACIONES",*GGAL[2:])
    assert {alias,foreign,bond} <= daily and bad not in daily
    assert not daily.intersection(refs|t1|allowed["scanner"]|allowed["exit_reader"])
    catalog=Catalog(path,AT,{}, {},16)
    assert {"NOTE|BCBA","SHADOWBOND|BCBA","TESTUS|NASDAQ"} <= set(catalog.batch)
    assert catalog.routes=={"NATIVE_OHLCV":4,"UNVERIFIED_IDENTITY":1}


def test_shadow_daily_gateway_refuses_depth_and_scanner(tmp_path,tmp_path_factory):
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients
    from iol_rest_readonly_rc6 import IOLRestError
    key=("SHADOWBOND","BONOS",*GGAL[2:])
    with open_fixture_iol_gateway(tmp_path,tmp_path_factory,key) as (server,client,wire,_):
        collector,_=_scheduled_reference_clients(server,client)
        wire.now=NOW
        server.refresh_scope({"scanner":[],"exit_reader":[]},reference_allowed=[],daily_only={key})
        wire.responses["bars"]=dict(symbol=key[0],market="BCBA",bars=[bar(17)],total_bars=1)
        cap=collector.call("get_daily_eod_reference",dict(symbol=key[0],market="BCBA",session=str(DAY)))
        assert cap["type"]=="BONOS" and cap["readiness"]=="NONE"
        with pytest.raises(IOLRestError):
            collector.call("get_asset_depth",dict(symbol=key[0],market="BCBA",term="T1"))
        assert wire.calls==["token",key[0],"bars"]
        server.refresh_scope({"scanner":[],"exit_reader":[]})
        with pytest.raises(IOLRestError):
            collector.call("get_daily_eod_reference",dict(symbol=key[0],market="BCBA",session=str(DAY)))
        assert len(wire.calls)==3


def test_idle_worker_continues_only_current_postclose_batch_and_visits_every_eligible_series(tmp_path,monkeypatch):
    from tests.test_rc6_iol_daily_eod import capture
    path=database(tmp_path,monkeypatch,(GGAL,))
    keys=[(f"ROW{i:03d}",f,*GGAL[2:]) for i,f in enumerate(sorted(eod.REFERENCE_FAMILIES)*9)]
    financial(path,keys)
    family={k[0]:k[1] for k in keys+[GGAL]}
    family["MERV"]="ETFS"

    class Source(Client):
        def call(self,method,args):
            self.calls.append(args["symbol"])
            return capture(args["symbol"],at=AT,family=family[args["symbol"]])

    c=Source()
    assert not eod.resume_references(path,lambda:AT,client=c)
    release=eod.collect(db_path=path,now=AT,client=c)
    assert not eod.resume_references(path,lambda:AT,client=c)
    assert len(c.calls)==release["attempted_this_run"]
    first=eod.collect(db_path=path,now=AT,client=c,periodic=True)
    assert not eod.resume_references(path,lambda:AT.replace(hour=13),client=c)
    assert not eod.resume_references(path,lambda:AT.replace(hour=23),client=c)
    assert not eod.resume_references(path,lambda:AT+timedelta(days=1),client=c)
    assert len(c.calls)==2*eod.MAX_STEPS
    for _ in range(9):
        if not eod.resume_references(path,lambda:AT,client=c):
            break
    latest=eod.read_receipt(path,AT)
    assert latest["catalog_extension"]["unqueried"]==latest["catalog_extension"]["held"]==0
    assert latest["catalog_extension"]["observed"]==first["catalog_extension"]["series"]
    assert len(c.calls)==len(set(c.calls))==len(keys)+2
    assert latest["verified_native_series"]==1 and c.calls[0]=="GGAL"

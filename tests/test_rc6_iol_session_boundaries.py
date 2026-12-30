"""Market starts at the real adapter boundary, using synthetic clocks and transport."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO, StringIO
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from threading import Event
from urllib.request import BaseHandler, build_opener
from urllib.response import addinfourl
from zoneinfo import ZoneInfo

import pytest

from ak_byma_calendar import es_dia_habil_operativo
from co_market_sessions_hf6 import byma_paper_spot_open
from iol_rest_readonly_rc6 import IOLRestError
import iol_market_collector_rc6 as windows
import rc6_source_consolidation as public
from scripts import rc6_iol_observation_collect as collector, rc6_public_source_capture as capture
from scripts import rc6_source_cycle_dispatch as dispatch
from tests.test_rc6_iol_migration_offhost import (
    GGAL, _scheduled_reference_clients, open_fixture_iol_gateway, register,
)
from tests.test_rc6_iol_trade_stream_pool import Market, Socket, catalogue, running, wait_for
import rc6_iol_trade_stream as stream

ART = ZoneInfo("America/Argentina/Buenos_Aires")
T1 = {"symbol": "GGAL", "market": "BCBA", "term": "T1"}


def at(day, hour, minute=0, second=0, microsecond=0):
    return datetime(2026, 12, day, hour, minute, second, microsecond, tzinfo=ART)


def test_december_limited_and_closed_sessions_by_exact_key():
    for day, at_time, equities, bonds, options in (
        (4, (10, 29, 59), False, False, False),
        (4, (17, 11), True, False, True),
        (7, (10, 29, 59), False, False, False), (7, (10, 30), True, True, False),
        (7, (16, 59, 59), True, True, False), (7, (17, 0), True, False, False),
        (7, (17, 59, 59), True, False, False), (7, (18, 0), False, False, False),
        (8, (12, 30), False, False, False),
    ):
        instant = at(day, *at_time).astimezone(timezone.utc)
        for family, expected in (("ACCIONES", equities), ("CEDEARS", equities), ("BONOS", bonds),
                                 ("LETRAS", bonds), ("OBLIGACIONES", bonds), ("OPCIONES", options)):
            assert windows.is_verified_t1_reference_window(instant, family=family, market="BYMA",
                settlement="A-24HS", native_receipt=True) is expected
        for term, source, proven in (("INMEDIATA", "", True), ("A-24HS", "PPI_FIELD", False),
                                      ("A-24HS", "REQUEST_CANDIDATE", False)):
            assert not windows.is_verified_t1_reference_window(instant, family="ACCIONES", market="BYMA",
                settlement=term, settlement_source=source, native_receipt=proven)
    for day in (7, 8):
        assert not es_dia_habil_operativo(at(day, 12).date())
        assert not byma_paper_spot_open(at(day, 12))
        assert not dispatch.phase_status(at(day, 12), "open")[0]
    assert byma_paper_spot_open(at(9, 10, 30))


def test_rest_open_reopen_holiday_and_late_restart(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, wire, _):
        register(client, "scanner")
        register(client, "exit_reader")
        reference, health = _scheduled_reference_clients(owner, client)
        for when in (at(4, 10, 29, 59), at(4, 17), at(4, 17, 11), at(7, 12), at(8, 12)):
            wire.now = when
            for role, priority in (("scanner", "HOT"), ("exit_reader", "EXIT_CRITICAL")):
                with pytest.raises(IOLRestError, match="MARKET_WINDOW_CLOSED"):
                    client.market_read("depth", GGAL, consumer=role, priority=priority)
            assert not wire.calls
        for when in (at(4, 18), at(8, 12)):
            wire.now = when
            with pytest.raises(IOLRestError, match="MARKET_WINDOW_CLOSED"):
                reference.call("get_asset_quote", T1)
            assert reference.calls_total == 0 and not wire.calls
        # The recurring health RPC is authentication only. The next regular
        # opening admits scanner and EXIT independently through the same owner.
        assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
        assert wire.calls == ["token"]
        wire.now = at(9, 10, 30)
        for role, priority in (("scanner", "HOT"), ("exit_reader", "EXIT_CRITICAL")):
            client.market_read("depth", GGAL, consumer=role, priority=priority)
        assert wire.calls == ["token", "token", "depth", "depth"]


def test_fixed_income_depth_returns_book_and_physical_read_receipts_at_open(tmp_path, tmp_path_factory):
    identity = ("AL30", "BONOS", "BYMA", "ARS", "INMEDIATA")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, identity) as (_, client, wire, _):
        wire.now = at(9, 10, 30)
        register(client, "scanner")
        books, reads = [], []
        for endpoint in ("asset", "depth"):
            client.market_read(endpoint, identity, consumer="scanner", priority="HOT",
                               native_books=books, read_receipts=reads)
        assert wire.calls == ["token", "AL30", "depth"]
        assert [(read["endpoint"], read["wire_calls"]) for read in reads] == [("asset", 2), ("depth", 1)]
        assert len(books) == 1 and books[0]["session_fingerprint"] == reads[-1]["generation"]
        assert books[0]["receipt_sha256"]


def test_pacing_past_close_creates_no_physical_start_or_false_quota_receipt(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, wire, advance):
        reference, health = _scheduled_reference_clients(owner, client)
        for day, hour, minute in ((4, 16, 59), (7, 17, 59)):
            wire.now = at(day, hour, minute, 59, 900000)
            # The preexisting health grant permits a market read right up to
            # its boundary. No catalog cash-immediate proof exists after 17.
            advance(65)
            health.call("authenticate", {})
            owner.refresh_scope(owner.allowed, verified_t1={GGAL})
            before = list(wire.calls)
            count = owner._rest.governor.calls_total

            def cross(seconds):
                advance(seconds)
                wire.now += timedelta(seconds=seconds)

            owner._rest.governor.sleep = cross
            args = T1 if day == 7 else {**T1, "term": "T0"}
            if day == 4:
                immediate = (*GGAL[:4], "INMEDIATA")
                owner.refresh_scope(owner.allowed, reference_allowed=[immediate, GGAL], verified_t1={GGAL})
            with pytest.raises(IOLRestError, match="MARKET_WINDOW_CLOSED|LATE_REFERENCE_SCOPE_DENIED"):
                reference.call("get_asset_quote", args)
            assert wire.calls == before and owner._rest.governor.calls_total == count
            assert reference.calls_total == 0 and reference.calls_oauth == 0


def test_restricted_read_requires_unique_current_ppi_catalog_and_respects_renewal(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, wire, _):
        reference, health = _scheduled_reference_clients(owner, client)
        wire.now = at(7, 16, 59)
        health.call("authenticate", {})
        wire.now = at(7, 17, 0)
        ambiguous = (*GGAL[:3], "USD", GGAL[-1])
        for refs, verified in (([GGAL], []), ([GGAL, ambiguous], [GGAL])):
            owner.refresh_scope(owner.allowed, reference_allowed=refs, verified_t1=verified)
            with pytest.raises(IOLRestError, match="LATE_REFERENCE_SCOPE_DENIED"):
                reference.call("get_asset_quote", T1)
        owner.refresh_scope(owner.allowed, verified_t1=[GGAL])
        assert reference.call("get_asset_quote", T1)["last"] == 100
        owner.note_scope_refresh_failed()
        with pytest.raises(IOLRestError, match="LATE_REFERENCE_SCOPE_DENIED"):
            reference.call("get_asset_quote", T1)
        owner.refresh_scope(owner.allowed, verified_t1=[GGAL])
        wire.now = at(7, 17, 50)  # grant expired during the restricted phase
        with pytest.raises(IOLRestError, match="AUTH_ON_HOLD"):
            reference.call("get_asset_quote", T1)
        assert wire.calls == ["token", "quote", "depth"]


@pytest.mark.parametrize("day,hour,minute", [(4, 17, 11), (7, 10, 30), (7, 17, 59)])
def test_timer_through_collector_publication_and_attributed_http(tmp_path, tmp_path_factory, monkeypatch,
                                                               day, hour, minute):
    market, db = tmp_path / "market", tmp_path / "catalog.db"
    market.mkdir()
    from rc6_iol_catalog_receipt import CatalogReceipt, persist
    when = at(day, hour, minute)
    received = when - timedelta(hours=20)
    lineage = (received - timedelta(seconds=1)).isoformat()
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE financial_instrument_catalog(ticker, instrument_type, market, currency, "
                    "settlement, settlement_source, status, last_seen_at)")
        con.executemany("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?)", [
            (*GGAL, "PPI_FIELD", "AVAILABLE", lineage),
            ("CI", *GGAL[1:4], "INMEDIATA", "PPI_FIELD", "AVAILABLE", lineage),
            ("UNVERIFIED", *GGAL[1:], "PPI_FIELD", "AVAILABLE", lineage)])
        con.execute("""CREATE TABLE iol_catalog_receipts(
            ticker, instrument_type, market, currency, settlement, asset_received_at,
            settlement_received_at, asset_sha256, settlement_sha256, rejected_at,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        persist(con, CatalogReceipt(GGAL, received.isoformat(), received.isoformat(),
                                    "a"*64, "b"*64), when)
    monkeypatch.setattr(collector, "DEFAULT_ROOT", market)
    monkeypatch.setattr(collector, "DEFAULT_DB", str(db))
    monkeypatch.setattr(dispatch, "_paper_zero", lambda *a, **k: None)
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_SCOPE", "AUDIT_ALL")
    # Preserve production provenance loading from SQLite. The scanner's
    # separate candidate ledger is outside this source-only fixture.
    from bv_paper_runtime import _iol_gateway_scopes
    import bu_instrument_catalog as catalog
    monkeypatch.setattr(catalog, "iol_spot_catalog", lambda *a, **k: [])
    store = SimpleNamespace(connect=lambda: sqlite3.connect(db), exit_positions=lambda: ([], []))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (owner, client, wire, _):
        reference, health = _scheduled_reference_clients(owner, client)
        when = at(day, hour, minute)
        allowed, opened, references, verified = _iol_gateway_scopes(store, now=when)
        assert verified == {GGAL}
        owner.refresh_scope(allowed, opened=opened, reference_allowed=references, verified_t1=verified)
        wire.now = at(4, 16, 59) if day == 4 else when - timedelta(seconds=3)
        health.call("authenticate", {})
        wire.now = when
        monkeypatch.setattr(collector, "IOLGatewayReferenceClient", lambda *a, **k: reference)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return wire.now.astimezone(tz)

        monkeypatch.setattr(collector, "datetime", Clock)
        monkeypatch.setattr(windows, "datetime", Clock)

        def child(**kwargs):
            out = StringIO()
            with redirect_stdout(out):
                code = collector.main(wire.now)
            return SimpleNamespace(stdout=out.getvalue(), returncode=code)

        result = dispatch.run_cycle(now=when, db=db, market_root=market, lock=tmp_path / "lock",
            iol_runner=child, runner=lambda *a, **k: pytest.fail("broad capture on a restricted tick"))
        assert result["status"] == "COMPLETE" and result["stages"] == {"iol": "OK"}
        assert result["iol_effects"] == {"wire_calls": 3, "oauth_calls": 0, "market_calls": 3,
            "batch_symbols": 1, "batch_ready": 1, "batch_provider_fresh": 1}
        assert wire.calls == ["token", "quote", "depth", "GGAL"]
        assert [row["symbol"] for row in json.loads((market / "iol_observation_latest.json").read_text())["symbols"]] == ["GGAL"]
        # A later tick with no exact catalog row leaves the published inode intact.
        with sqlite3.connect(db) as con:
            con.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE ticker='GGAL'")
        previous = (market / "iol_observation_latest.json").stat().st_ino
        again = dispatch.run_cycle(now=when, db=db, market_root=market, lock=tmp_path / "lock",
                                   iol_runner=child)
        assert again["status"] == "NOT_DUE" and again["iol_effects"]["wire_calls"] == 0
        assert (market / "iol_observation_latest.json").stat().st_ino == previous and len(wire.calls) == 4


@pytest.mark.parametrize("sources,redirect", [({"BYMA": "https://open.bymadata.com.ar/"}, False),
    ({"CNV": "https://fixture.invalid/a", "A3": "https://fixture.invalid/b"}, False),
    ({"CNV": "https://fixture.invalid/a"}, True)])
def test_public_capture_rechecks_between_http_starts_and_preserves_last_publication(tmp_path, monkeypatch, sources, redirect):
    before = at(4, 16, 59, 59)
    now = [before]
    starts = []

    class MarketTransport(BaseHandler):
        handler_order = 100

        def https_open(self, request):
            starts.append(request.get_method())
            now[0] = at(4, 17)
            payload = {"content": {"page_number": 1, "page_count": 2},
                       "data": [{"symbol": "GGAL", "last": 100}]}
            headers = Message()
            if redirect:
                headers["Location"] = "https://fixture.invalid/next"
            response = addinfourl(BytesIO(json.dumps(payload).encode()), headers, request.full_url, 302 if redirect else 200)
            response.msg = "Found" if redirect else "OK"
            return response

    monkeypatch.setattr(public, "SOURCE_URLS", sources)
    monkeypatch.setattr(public, "build_opener", lambda guard: build_opener(guard, MarketTransport()))
    path = tmp_path / "previous.json"
    path.write_text('{"previous":true}')
    with pytest.raises(public.PublicCaptureWindowClosed):
        capture.capture(path, session_open=lambda: byma_paper_spot_open(now[0]))
    assert starts == (["POST"] if "BYMA" in sources else ["GET"])
    assert path.read_text() == '{"previous":true}'


def test_ws_session_closing_after_claim_prevents_the_transport_open():
    active, crossed = Event(), Event()
    active.set()
    market = Market()
    pool = stream.IOLTradeStreamPool(lambda: "fixture", active=active.is_set, connect=market.connect,
                                     max_connections=2, open_spacing_seconds=.02)
    claim = pool._start_connection

    def close_after_claim(slot, token):
        accepted = claim(slot, token)
        if accepted:
            active.clear()
            crossed.set()
        return accepted

    pool._start_connection = close_after_claim
    pool.sync_catalog(catalogue(1))
    with running(pool):
        wait_for(crossed.is_set)
    assert not market.connected and not market.calls


def test_ws_session_closing_while_computing_subscriptions_prevents_new_send():
    active = Event()
    active.set()
    market = Market()
    socket = Socket(market, 0)
    reader = stream.IOLTradeStream(lambda: "fixture")
    reader.want(catalogue(1)[0])

    def close_at_sync():
        active.clear()
        return True

    pool = SimpleNamespace(_session_allowed=lambda *a, **k: active.is_set(),
                           _socket_authenticated=lambda *a: None, _subscriptions_allowed=close_at_sync)
    reader._session(socket, "fixture", Event(), pool=pool, slot=0)
    assert [call["action"] for _, call in market.calls] == ["auth_token"]


@pytest.mark.parametrize("day", (4, 9))
def test_slow_iol_completion_does_not_start_a_new_public_sweep(tmp_path, monkeypatch, day):
    now = [at(day, 16, 59, 59)]
    monkeypatch.setattr(dispatch, "_paper_zero", lambda *a, **k: None)
    started = []

    def run(args, **kwargs):
        name = Path(args[1]).name
        started.append(name)
        if name == "rc6_iol_observation_collect.py":
            (tmp_path / "iol_observation_latest.json").write_text("{}")
            (tmp_path / "iol_family_reference_latest.json").write_text("{}")
            now[0] = at(day, 17)
            return SimpleNamespace(returncode=0, stdout="IOL_OBSERVATION_COLLECTION=COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED CALLS=NO_VERIFICADO")
        assert name == "rc6_full_universe_evidence.py"  # local projection from available files
        (tmp_path / "rc6_instrument_evidence_latest.json").write_text("{}")
        return SimpleNamespace(returncode=0, stdout="")

    result = dispatch.run_cycle(clock=lambda: now[0], db=tmp_path / "paper.db", market_root=tmp_path,
                                lock=tmp_path / "lock", runner=run)
    assert result["stages"] == {"iol": "OK", "public": "NOT_DUE_PHASE", "evidence": "OK"}
    assert result["iol_effects"]["wire_calls"] == "NO_VERIFICADO" and len(started) == 2


def test_late_tick_admitted_before_18_and_container_start_after_18_is_a_proven_skip(tmp_path, monkeypatch):
    when = [at(4, 17, 59, 59)]
    monkeypatch.setattr(dispatch, "_paper_zero", lambda *a, **k: None)

    def start(**kwargs):
        when[0] = at(4, 18)
        out = StringIO()
        with redirect_stdout(out):
            code = collector.main(when[0])
        return SimpleNamespace(returncode=code, stdout=out.getvalue())

    result = dispatch.run_cycle(clock=lambda: when[0], db=tmp_path / "paper.db", market_root=tmp_path,
                                lock=tmp_path / "lock", iol_runner=start)
    assert result["status"] == "NOT_DUE" and result["stages"] == {"iol": "NOT_DUE_PHASE"}
    assert result["iol_effects"]["wire_calls"] == 0

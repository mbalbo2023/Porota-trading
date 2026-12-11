from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import stat

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response
from websockets.sync import client as websocket_client

from cx_a3_primary_readonly_hf6 import A3Config, DEFAULT_PRODUCTION_BASE_URL
from rc6_a3_futures_snapshot import replay, save
from rc6_performance.common import digest
from rc6_performance.shadow import forward_labels, usable_book
from scripts.rc6_a3_intraday_probe import main, probe
from test_a3_primary_readonly_hf6 import FakeResponse, FakeSession


SYMBOL = "DLR/DIC26"
NOW = datetime(2026, 12, 10, 14, 15, tzinfo=timezone.utc)
CONFIG = A3Config("example-user", "example-password", environment="PRODUCTION",
                  base_url=DEFAULT_PRODUCTION_BASE_URL)


def epoch_ms(at):
    return int(at.timestamp() * 1000)


def quote(symbol=SYMBOL, at=NOW):
    return {
        "type": "Md", "timestamp": epoch_ms(at - timedelta(seconds=1)),
        "instrumentId": {"marketId": "ROFX", "symbol": symbol},
        "marketData": {
            "BI": [{"price": 1500, "size": 4}],
            "OF": [{"price": 1500.5, "size": 5}],
            "LA": {"price": 1500, "size": 1, "date": epoch_ms(at - timedelta(seconds=30))},
        },
    }


class DetailSession(FakeSession):
    def __init__(self, symbol=SYMBOL, maturity="20261230"):
        super().__init__()
        self.instrument = {
            "instrumentId": {"symbol": symbol, "marketId": "ROFX"},
            "cficode": "FFICSX", "maturityDate": maturity, "currency": "ARS",
            "contractMultiplier": 1000, "minPriceIncrement": 0.5,
        }

    def get(self, url, headers=None, params=None, timeout=None, *, allow_redirects):
        super().get(url, headers, params, timeout, allow_redirects=allow_redirects)
        assert url.endswith("/rest/instruments/detail")
        return FakeResponse(payload={"status": "OK", "instrument": self.instrument})


class Socket:
    def __init__(self, frames):
        self.frames = iter(frames)
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def send(self, payload):
        self.sent.append(json.loads(payload))

    def recv(self, timeout):
        assert 0 < timeout <= 12
        try:
            return json.dumps(next(self.frames))
        except StopIteration:
            raise TimeoutError from None


def transport(monkeypatch, *frames):
    socket = Socket(frames)

    def connect(url, *, additional_headers, open_timeout, close_timeout, compression):
        assert url == "wss://api.primary.com.ar/"
        assert additional_headers == {"X-Auth-Token": "ephemeral-test-token"}
        assert 0 < open_timeout <= 12
        return socket

    monkeypatch.setattr(websocket_client, "connect", connect)
    return socket


@pytest.mark.parametrize("target", [SYMBOL, "DLR122026"])
def test_exact_production_contract_and_native_clocks(monkeypatch, target):
    socket = transport(monkeypatch, quote("DLR/NOV26"), quote(target))
    session = DetailSession(target)
    result = probe(CONFIG, SYMBOL, target, clock=lambda: NOW, session=session)

    assert result["state"] == "OBSERVED"
    assert result["authority"] == "OBSERVATION_ONLY"
    assert result["real_routes_used"] == []
    assert result["book_at"] == (NOW - timedelta(seconds=1)).isoformat()
    assert result["trade_at"] == (NOW - timedelta(seconds=30)).isoformat()
    assert result["received_at"] == NOW.isoformat()
    assert len(result["frame_sha256"]) == 64
    assert socket.closed
    assert socket.sent == [{
        "type": "smd", "level": 1, "depth": 1, "entries": ["BI", "OF", "LA"],
        "products": [{"marketId": "ROFX", "symbol": target}],
    }]
    assert [row[0] for row in session.calls] == ["POST", "GET"]
    assert session.calls[-1][3] == {"marketId": "ROFX", "symbol": target}
    assert "ephemeral-test-token" not in json.dumps(result)
    assert "example-password" not in json.dumps(result)


@pytest.mark.parametrize("frame,error", [
    ({"timestamp": None}, "A3_BOOK_PROVIDER_CLOCK_MISSING"),
    ({"timestamp": epoch_ms(NOW + timedelta(seconds=1))}, "A3_BOOK_STALE_OR_FUTURE"),
    ({"timestamp": epoch_ms(NOW - timedelta(minutes=3))}, "A3_BOOK_STALE_OR_FUTURE"),
    ({"instrumentId": {"marketId": "ROFX", "symbol": "DLR/JAN27"}}, "A3_FRAME_IDENTITY_MISMATCH"),
    ({"marketData": {"BI": [{"price": 1500, "size": 4}]}}, "A3_TWO_SIDED_BOOK_UNVERIFIED"),
    ({"marketData": {
        "BI": [{"price": 1501, "size": 4}], "OF": [{"price": 1500.5, "size": 5}],
    }}, "A3_TWO_SIDED_BOOK_UNVERIFIED"),
    ({"marketData": {"BI": [{"price": 1500, "size": 4.5}],
                     "OF": [{"price": 1500.5, "size": 5}]}}, "A3_TWO_SIDED_BOOK_UNVERIFIED"),
    ({"marketData": {**quote()["marketData"], "LA": {"price": 1500, "size": 1}}},
     "A3_TRADE_PROVIDER_CLOCK_MISSING"),
])
def test_partial_stale_or_wrong_frames_never_count(monkeypatch, frame, error):
    socket = transport(monkeypatch, {**quote(), **frame})
    result = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=DetailSession())
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == error
    assert "book_at" not in result
    assert socket.closed


@pytest.mark.parametrize("config, stamp, target, expected", [
    (replace(CONFIG, password=""), NOW, None, "A3_CREDENTIALS_MISSING"),
    (replace(CONFIG, environment="REMARKETS"), NOW, None, "A3_PRODUCTION_ENDPOINT_UNVERIFIED"),
    (replace(CONFIG, base_url="https://other.example"), NOW, None, "A3_PRODUCTION_ENDPOINT_UNVERIFIED"),
    (CONFIG, NOW.replace(hour=12), None, "OUTSIDE_FUTURES_PAPER_WINDOW"),
    (CONFIG, NOW, "DLR112026", "A3_EXPIRY_MISMATCH"),
])
def test_invalid_preconditions_never_authenticate(config, stamp, target, expected):
    session = DetailSession()
    result = probe(config, SYMBOL, target, clock=lambda: stamp, session=session)
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == expected
    assert session.calls == []


def test_contract_expiry_conflict_ends_before_opening_socket(monkeypatch):
    def unexpected_socket(*args, **kwargs):
        pytest.fail("A conflicting A3 series must not open a socket")

    monkeypatch.setattr(websocket_client, "connect", unexpected_socket)
    result = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=DetailSession(maturity="20261231"))
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == "A3_CONTRACT_TERMS_MISMATCH"
    assert result["authenticated"] is True
    assert result["contract_verified"] is False


@pytest.mark.parametrize("status", [302, 401, 403])
def test_denied_socket_reports_status_without_provider_body(monkeypatch, status):
    def denied(*args, **kwargs):
        response = Response(status, "Denied", Headers(), body=b"private response")
        raise InvalidStatus(response)

    monkeypatch.setattr(websocket_client, "connect", denied)
    result = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=DetailSession())
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == f"A3_WEBSOCKET_HTTP_{status}"
    assert "private response" not in json.dumps(result)


def collect_snapshot(monkeypatch, path):
    frame = {**quote(), "diagnostic": "never write raw frames"}
    transport(monkeypatch, frame)
    receipt = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=DetailSession(), snapshot_out=path)
    assert receipt["state"] == "OBSERVED"
    return receipt


def test_shadow_snapshot_round_trip_uses_exact_native_clocks_and_depth(monkeypatch, tmp_path, capsys):
    path = tmp_path / "snapshot.json"
    receipt = collect_snapshot(monkeypatch, path)

    def unexpected_auth_environment():
        pytest.fail("Offline replay must not load provider access")

    monkeypatch.setattr(A3Config, "from_env", unexpected_auth_environment)
    assert main(["--replay-snapshot", str(path), "--as-of", NOW.isoformat()]) == 0
    result = json.loads(capsys.readouterr().out)
    book = result["quote"]
    assert result["authority"] == "SHADOW_ONLY"
    assert result["real_routes_used"] == []
    assert result["sha256"] == receipt["snapshot_sha256"]
    assert result["frame_sha256"] == receipt["frame_sha256"]
    assert (book["symbol"], book["asset_class"], book["market"], book["currency"], book["settlement"]) == (
        SYMBOL, "FUTUROS", "A3", "ARS", "INMEDIATA")
    assert (book["bid"], book["ask"], book["bid_size"], book["ask_size"], book["last_kind"]) == (
        "1500", "1500.5", "4", "5", "TRADE")
    assert book["book_at"] == receipt["book_at"]
    assert book["trade_at"] == receipt["trade_at"]
    assert book["observed_at"] == NOW.isoformat()
    assert usable_book(book, NOW) == ""
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "never write raw frames" not in path.read_text()


def test_shadow_label_uses_only_an_available_future_bid_for_the_same_contract(monkeypatch, tmp_path):
    entry_path, exit_path = tmp_path / "entry.json", tmp_path / "exit.json"
    collect_snapshot(monkeypatch, entry_path)
    entry = replay(entry_path, as_of=NOW)["quote"]
    exit_at = NOW + timedelta(minutes=1)
    future_frame = quote(at=exit_at)
    future_frame["marketData"].update(BI=[{"price": 1501, "size": 4}], OF=[{"price": 1501.5, "size": 5}])
    transport(monkeypatch, future_frame)
    receipt = probe(CONFIG, SYMBOL, clock=lambda: exit_at, session=DetailSession(), snapshot_out=exit_path)
    assert receipt["state"] == "OBSERVED"
    future = replay(exit_path, as_of=exit_at)["quote"]
    decision = dict(entry, decision_at=entry["observed_at"], entry_price=entry["ask"])

    early, = forward_labels(decision, [future], [60], as_of=NOW)
    complete, = forward_labels(decision, [future], [60], as_of=exit_at)
    assert early["status"] == "NO_VERIFICADO"
    assert complete["gross_forward_return"] == Decimal("1501") / Decimal("1500.5") - 1
    assert complete["execution_guaranteed"] is False


@pytest.mark.parametrize("field, value, expected", [
    ("timestamp", None, "A3_BOOK_PROVIDER_CLOCK_MISSING"),
    ("timestamp", epoch_ms(NOW + timedelta(seconds=1)), "A3_BOOK_STALE_OR_FUTURE"),
    ("marketData", {**quote()["marketData"], "BI": [{"price": 1499.9, "size": 4}]},
     "A3_SNAPSHOT_PRICE_GRID_OR_DEPTH_INVALID"),
])
def test_invalid_frame_does_not_create_snapshot(monkeypatch, tmp_path, field, value, expected):
    transport(monkeypatch, {**quote(), field: value})
    path = tmp_path / "snapshot.json"
    receipt = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=DetailSession(), snapshot_out=path)
    assert receipt["reason"] == expected
    assert receipt["state"] == "BLOQUEADO"
    assert not path.exists()


def test_snapshot_requires_native_contract_tick_before_subscribing(monkeypatch, tmp_path):
    session = DetailSession()
    del session.instrument["minPriceIncrement"]
    socket = transport(monkeypatch, quote())
    path = tmp_path / "snapshot.json"
    receipt = probe(CONFIG, SYMBOL, clock=lambda: NOW, session=session, snapshot_out=path)
    assert receipt["reason"] == "A3_CONTRACT_TICK_UNVERIFIED"
    assert socket.sent == []
    assert not path.exists()


def test_snapshot_replay_rejects_delayed_receipts_and_conflicting_file_retry(monkeypatch, tmp_path):
    path = tmp_path / "snapshot.json"
    receipt = collect_snapshot(monkeypatch, path)
    raw = path.read_bytes()
    payload = json.loads(raw)["snapshot"]
    assert save(path, payload) == receipt["snapshot_sha256"]
    with pytest.raises(ValueError, match="A3_SNAPSHOT_ALREADY_EXISTS"):
        save(path, {**payload, "frame_sha256": "e" * 64})
    assert path.read_bytes() == raw
    for cutoff in (NOW - timedelta(seconds=1), NOW + timedelta(minutes=6)):
        with pytest.raises(ValueError, match="A3_RECEIPT_STALE_OR_FUTURE"):
            replay(path, as_of=cutoff)
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("key, value, reason", [
    ("symbol", "DLR/JAN27", "A3_DLR_SERIES_UNREVIEWED"),
    ("provider_symbol", "DLR112026", "A3_EXPIRY_MISMATCH"),
    ("source", "A3_CEM_CLOSING", "A3_SNAPSHOT_PROVENANCE_UNVERIFIED"),
    ("source", "PPI", "A3_SNAPSHOT_PROVENANCE_UNVERIFIED"),
    ("authority", "PAPER_ADMISSION", "A3_SNAPSHOT_PROVENANCE_UNVERIFIED"),
    ("expires_at", "2026-12-31T15:00:00-03:00", "A3_CONTRACT_TERMS_MISMATCH"),
    ("real_routes_used", ["order"], "A3_SNAPSHOT_PROVENANCE_UNVERIFIED"),
])
def test_snapshot_replay_checks_policy_even_when_digest_is_recomputed(monkeypatch, tmp_path, key, value, reason):
    path = tmp_path / "snapshot.json"
    collect_snapshot(monkeypatch, path)
    envelope = json.loads(path.read_bytes())
    envelope["snapshot"][key] = value
    path.write_text(json.dumps(envelope))
    with pytest.raises(ValueError, match="A3_SNAPSHOT_DIGEST_MISMATCH"):
        replay(path, as_of=NOW)
    envelope["sha256"] = digest(envelope["snapshot"])
    path.write_text(json.dumps(envelope))
    with pytest.raises(ValueError, match=reason):
        replay(path, as_of=NOW)

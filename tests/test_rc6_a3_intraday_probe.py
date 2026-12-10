from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response
from websockets.sync import client as websocket_client

from cx_a3_primary_readonly_hf6 import A3Config, DEFAULT_PRODUCTION_BASE_URL
from scripts.rc6_a3_intraday_probe import probe
from test_a3_primary_readonly_hf6 import FakeResponse, FakeSession


SYMBOL = "DLR/DIC26"
NOW = datetime(2026, 12, 10, 14, 15, tzinfo=timezone.utc)
CONFIG = A3Config("example-user", "example-password", environment="PRODUCTION",
                  base_url=DEFAULT_PRODUCTION_BASE_URL)


def epoch_ms(at):
    return int(at.timestamp() * 1000)


def quote(symbol=SYMBOL):
    return {
        "type": "Md", "timestamp": epoch_ms(NOW - timedelta(seconds=1)),
        "instrumentId": {"marketId": "ROFX", "symbol": symbol},
        "marketData": {
            "BI": [{"price": 1500, "size": 4}],
            "OF": [{"price": 1500.5, "size": 5}],
            "LA": {"price": 1500, "size": 1, "date": epoch_ms(NOW - timedelta(seconds=30))},
        },
    }


class DetailSession(FakeSession):
    def __init__(self, symbol=SYMBOL, maturity="20261230"):
        super().__init__()
        self.instrument = {
            "instrumentId": {"symbol": symbol, "marketId": "ROFX"},
            "cficode": "FFICSX", "maturityDate": maturity, "currency": "ARS",
            "contractMultiplier": 1000,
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

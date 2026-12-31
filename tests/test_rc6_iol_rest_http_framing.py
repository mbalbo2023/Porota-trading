"""Native IOL REST must not accredit truncated HTTP response framing."""
from datetime import datetime, timezone
from http.client import HTTPResponse
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly, RESPONSE_LIMIT


DATA = {
    "symbol": "GGAL", "market": "BCBA", "settlement_term": "T1",
    "last_updated": "2026-12-23T14:00:00+00:00",
    "bids": [{"price": 99, "size": 2}], "asks": [{"price": 101, "size": 3}],
}
PAYLOAD = json.dumps({"data": DATA, "error": None}).encode()
NOW = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc).timestamp()


class _BytesSocket:
    """Actual stdlib HTTPResponse parser on finite synthetic wire bytes."""
    def __init__(self, wire):
        self.file = BytesIO(wire)

    def makefile(self, *args, **kwargs):
        return self.file


def _response(header, body):
    sock = _BytesSocket(b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + header + b"\r\n" + body)
    result = HTTPResponse(sock)
    result.begin()
    return result


def _fixed(payload, length_delta=0):
    return _response(f"Content-Length: {len(payload)+length_delta}\r\n".encode(), payload)


def _chunked(payload, terminal=True):
    chunk = f"{len(payload):X}\r\n".encode() + payload + b"\r\n"
    return _response(b"Transfer-Encoding: chunked\r\n", chunk + (b"0\r\n\r\n" if terminal else b""))


class IOLHTTPFramingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _client(self, response):
        calls, governor_calls, feedback, observed = [], [], [], []

        def open_request(request, timeout):
            calls.append((request.get_method(), request.full_url, timeout))
            return response

        governor = SimpleNamespace(
            acquire=lambda: governor_calls.append("acquire"),
            record_response=lambda **kw: feedback.append(kw),
        )
        rest = IOLRestReadOnly(Path(self.tmp.name) / "private", owner_managed_auth=True,
                               clock=lambda: NOW, governor=governor,
                               opener=SimpleNamespace(open=open_request))
        rest.active = {"access_token": "fixture-access-token",
                       "grant_started_at": NOW - 1, "renew_at": NOW + 500}
        rest._local_grant_window = (NOW - 1, NOW + 500)
        rest.wire_observer = lambda *args: observed.append(args)
        return rest, calls, governor_calls, feedback, observed

    def _read(self, rest):
        return rest.read_market_data("depth", "GGAL", "BCBA", "T1")

    def _check_wire(self, fixture, status, valid):
        rest, calls, governor_calls, feedback, observed = fixture
        self.assertEqual(len(calls), 1)
        method, url, timeout = calls[0]
        self.assertEqual((method, timeout), ("GET", 8))
        self.assertTrue(url.startswith("https://api.iolinversiones.com/broker/market-data/GGAL/depth?"))
        self.assertEqual(governor_calls, ["acquire"])
        self.assertEqual((rest.wire_attempts, rest.oauth_attempts), (1, 0))
        self.assertEqual(len(feedback), 1)
        self.assertEqual((feedback[0]["market_read"], feedback[0]["status"], feedback[0]["valid"]),
                         (True, status, valid))
        self.assertEqual(len(observed), 1)
        self.assertEqual((observed[0][0], observed[0][3]), ("depth", status))
        self.assertEqual(rest.active["access_token"], "fixture-access-token")
        self.assertFalse(rest.auth_blocked)
        self.assertFalse(Path(self.tmp.name, "private").exists())

    def _assert_incomplete(self, response):
        fixture = self._client(response)
        with self.assertRaisesRegex(IOLRestError, "^IOL_REST_TRANSPORT_UNAVAILABLE$") as raised:
            self._read(fixture[0])
        self.assertEqual(raised.exception.failure_class, "TRANSPORT")
        self.assertIsNone(raised.exception.status_code)
        self._check_wire(fixture, "TRANSPORT_ERROR", False)
        self.assertIsNone(fixture[0]._local_grant_window)
        self.assertTrue(response.closed)

    def test_complete_json_but_short_content_length_is_never_accepted(self):
        # Actual stdlib bounded read returns valid JSON and a positive
        # remaining Content-Length. Header promised additional octets.
        self._assert_incomplete(_fixed(PAYLOAD, 8))

    def test_chunked_without_terminal_zero_is_transport_hold(self):
        self._assert_incomplete(_chunked(PAYLOAD, terminal=False))

    def test_complete_fixed_chunked_and_eof_delimited_keep_same_payload(self):
        for response in (_fixed(PAYLOAD), _chunked(PAYLOAD), _response(b"", PAYLOAD)):
            with self.subTest(response=response):
                fixture = self._client(response)
                self.assertEqual(self._read(fixture[0]), DATA)
                self._check_wire(fixture, "200", True)
                self.assertEqual(fixture[3][0]["valid"], True)
                self.assertEqual(fixture[4][0][4], len(PAYLOAD))
                self.assertTrue(response.closed)

    def test_oversize_is_existing_envelope_hold_not_framing_success(self):
        payload = PAYLOAD + b" " * (RESPONSE_LIMIT + 32 - len(PAYLOAD))
        fixture = self._client(_fixed(payload))
        with self.assertRaisesRegex(IOLRestError, "^IOL_REST_RESPONSE_UNVERIFIED$"):
            self._read(fixture[0])
        self._check_wire(fixture, "200", False)
        self.assertEqual(fixture[4][0][4], RESPONSE_LIMIT + 1)
        self.assertIsNone(fixture[0]._local_grant_window)


if __name__ == "__main__":
    unittest.main()

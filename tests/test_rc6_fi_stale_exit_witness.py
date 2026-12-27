"""Exact rejected FI depth clocks via the real Gateway; synthetic/offhost only."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from urllib.parse import urlsplit
import unittest

from bs_instrument_contracts import InstrumentContract
from bv_paper_runtime import collect_exit_books
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from iol_shadow_collector_rc6 import CollectionPolicy, RateGovernor
from rc6_iol_market_gateway import (
    FI_STALE_SCHEMA, IOLGatewayClient, IOLGatewayMarketReader, IOLMarketGateway,
    _fi_stale_digest, fi_stale_event_suffix,
)
from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer

AT = datetime(2026, 11, 24, 14, 30, tzinfo=timezone.utc)
IDENTITY = ("SYNTHB", "BONOS", "BYMA", "ARS", "A-24HS")
CONTRACT = InstrumentContract(IDENTITY[0], IDENTITY[1], IDENTITY[3], IDENTITY[2], IDENTITY[4],
                              Decimal("0.01"), Decimal("1"), "SYNTHETIC_FIXTURE",
                              minimum_quantity=Decimal("100"))


class SyntheticTransport:
    def __init__(self):
        self.now = AT
        self.provider_at = AT - timedelta(seconds=121)
        self.advance_during_depth = 0
        self.calls = []

    def open(self, request, timeout):
        path = urlsplit(request.full_url).path
        self.calls.append(path.split("/")[-1])
        if path == "/auth/token":
            assert request.get_method() == "POST"
            row = {"access_token": "SYNTHETIC_ACCESS", "refresh_token": "SYNTHETIC_REFRESH", "expires_in": 900}
        else:
            assert request.get_method() == "GET"
            row = {"symbol": IDENTITY[0], "market": "BCBA", "settlement_term": "T1"}
            if path.endswith("/depth"):
                self.now += timedelta(seconds=self.advance_during_depth)
                row.update(last_updated=self.provider_at.isoformat(),
                           bids=[{"price": 99, "size": 5000}], asks=[{"price": 101, "size": 5000}])
            else:
                assert path.startswith("/broker/assets/")
                row.update(currency="ARS", asset_type="BONOS")
        reply = BytesIO(json.dumps({"data": row, "error": None}).encode())
        reply.status = 200
        return reply


@contextmanager
def gateway_fixture():
    with tempfile.TemporaryDirectory(prefix="fi-witness-") as directory:
        path = Path(directory)
        transport = SyntheticTransport()
        rest = IOLRestReadOnly(path / "fixture", clock=lambda: transport.now.timestamp(), opener=transport)
        rest._credentials = lambda: {"grant_type": "password", "username": "fixture", "password": "fixture"}
        tick = [0.0]
        def sleep(seconds):
            tick[0] += seconds
        rest.governor = RateGovernor(CollectionPolicy(), clock=lambda: tick[0], sleep=sleep, max_wait_seconds=1)
        server = IOLMarketGateway(rest, allowed={"scanner": (IDENTITY,), "exit_reader": (IDENTITY,)},
                                  socket_path=path / "gateway.sock", supervisor_pid=os.getpid(),
                                  clock=lambda: transport.now)
        class Client(IOLGatewayClient):
            tamper = None
            def _request(self, packet, **kwargs):
                result = server.dispatch(packet, peer_pid=os.getpid())
                if self.tamper and result.get("state") == "IOL_FI_BOOK_STALE":
                    self.tamper(result)
                return result
        server.start_native_priority_router()
        client = Client(socket_path=server.socket_path)
        client.owner_status()
        pid = os.getpid()
        client.register_client("exit_reader", pid=pid, proc_starttime=ReadOnlyUnixFeedServer.process_starttime(pid))
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: transport.now)
        try:
            yield server, client, reader, transport
        finally:
            server.close()


class StaleExitWitnessTests(unittest.TestCase):
    def observe_failure(self, reader):
        with self.assertRaisesRegex(IOLRestError, "^IOL_FI_BOOK_STALE$") as failure:
            reader.observe(IDENTITY, contract=CONTRACT, priority="EXIT_CRITICAL", exit_only=True)
        return failure.exception

    def test_real_gateway_rejection_keeps_exact_clocks_and_no_book(self):
        with gateway_fixture() as (server, client, reader, transport):
            failure = self.observe_failure(reader)
            receipt = failure.fi_stale_receipt
            self.assertEqual(receipt["evidence"]["provider_at"], transport.provider_at.isoformat())
            self.assertEqual(receipt["evidence"]["request_at"], AT.isoformat())
            self.assertEqual(receipt["evidence"]["received_at"], AT.isoformat())
            self.assertEqual(receipt["evidence"]["asset_at"], AT.isoformat())
            self.assertEqual(len(receipt["evidence"]["raw_depth_sha256"]), 64)
            proof = _fi_stale_digest(receipt["generation"], "exit_reader", "depth", IDENTITY,
                                     "IOL_FI_BOOK_STALE", receipt["evidence"])
            self.assertEqual(proof, receipt["proof_sha256"])
            detail = fi_stale_event_suffix(failure, IDENTITY)
            self.assertIn(";fi_stale_schema=" + FI_STALE_SCHEMA, detail)
            self.assertIn(";fi_age_us=121000000;fi_age_at_request_us=121000000", detail)
            self.assertLess(len(detail), 750)
            self.assertNotIn("price", detail)
            self.assertNotIn("SYNTHETIC_ACCESS", detail)
            self.assertEqual(transport.calls, ["token", IDENTITY[0], "depth"])
            self.assertFalse(server._fi_exit_books)
            self.assertFalse(reader._fi_confirmed)

    def test_request_crosses_ttl_without_inventing_source_age_before_request(self):
        with gateway_fixture() as (_, _, reader, transport):
            transport.provider_at = AT - timedelta(seconds=119)
            transport.advance_during_depth = 2
            failure = self.observe_failure(reader)
            self.assertIn(";fi_age_us=121000000;fi_age_at_request_us=119000000",
                          fi_stale_event_suffix(failure, IDENTITY))
            self.assertEqual(transport.calls, ["token", IDENTITY[0], "depth"])

    def test_tampered_or_legacy_witness_does_not_open_or_leak(self):
        for tamper in (
            lambda row: row["fi_stale_evidence"].update(provider_at="SECRET"),
            lambda row: row["fi_stale_evidence"].update(raw_depth_sha256="f"*64),
            lambda row: row["fi_stale_evidence"].update(payload="SECRET"),
            lambda row: row.pop("fi_stale_evidence_sha256"),
        ):
            with self.subTest(tamper=tamper), gateway_fixture() as (server, client, reader, transport):
                client.tamper = tamper
                failure = self.observe_failure(reader)
                self.assertEqual(fi_stale_event_suffix(failure, IDENTITY), "")
                self.assertFalse(hasattr(failure, "fi_stale_receipt"))
                self.assertFalse(server._fi_exit_books)
                self.assertEqual(transport.calls, ["token", IDENTITY[0], "depth"])

    def test_exact_boundary_still_passes_and_wrong_identity_cannot_reuse_witness(self):
        with gateway_fixture() as (_, _, reader, transport):
            transport.provider_at = AT - timedelta(seconds=120)
            observation = reader.observe(IDENTITY, contract=CONTRACT, priority="EXIT_CRITICAL", exit_only=True)
            self.assertEqual(observation.quote.book_at, transport.provider_at.isoformat())
            self.assertEqual(transport.calls, ["token", IDENTITY[0], "depth"])
        with gateway_fixture() as (_, _, reader, _):
            failure = self.observe_failure(reader)
            self.assertEqual(fi_stale_event_suffix(failure, ("OTHER", *IDENTITY[1:])), "")

    def test_existing_runtime_event_retains_proof_no_add_quote_or_credit(self):
        with gateway_fixture() as (_, _, reader, transport):
            position = dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), IDENTITY))
            position.update(paper_id="synthetic", features_json=json.dumps({"financial_contract": {
                "currency": "ARS", "market": "BYMA", "settlement": "A-24HS", "cash_multiplier": "0.01",
                "quantity_step": "1", "metadata_source": "SYNTHETIC_FIXTURE", "minimum_quantity": "100",
            }}))
            events = []
            store = SimpleNamespace(event=lambda *args: events.append(args),
                                    add_quote=lambda *a, **kw: self.fail("rejected depth cannot persist quote"))
            policy = SimpleNamespace(execution_error=lambda *a: None)
            verified = set()
            failures = collect_exit_books(reader, store, policy, AT, portfolio=([position], []), verified=verified)
            self.assertEqual(failures, 1)
            self.assertFalse(verified)
            self.assertEqual(len(events), 1)
            kind, detail, paper_id = events[0]
            self.assertEqual((kind, paper_id), ("EXIT_BOOK_ERROR", "synthetic"))
            self.assertIn(";iol_reason=IOL_FI_BOOK_STALE", detail)
            self.assertIn(";fi_stale_schema=" + FI_STALE_SCHEMA, detail)
            self.assertLess(len(detail), 1000)
            self.assertEqual(transport.calls, ["token", IDENTITY[0], "depth"])


if __name__ == "__main__":
    unittest.main()

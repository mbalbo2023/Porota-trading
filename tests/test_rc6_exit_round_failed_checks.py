"""Explain a failed empty EXIT traversal without changing its admission proof."""
import os
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bv_paper_runtime as runtime
import bm_exit_supervisor as supervisor
from rc6_trader_dashboard.paper_evidence import _reader_veto, _EXIT_ROUND_FAILURES

AT = "2026-12-21T17:54:29+00:00"
SECRET = "DO-NOT-PUBLISH-RAW-GATEWAY-FIELD"


class ReaderDiagnostics(unittest.TestCase):
    def round(self, *, after=None, before=None, initial=((), ()), final=((), ()),
              stopped=False, sockets=("b"*64, "b"*64), elapsed=0.039485, proof=True, socket_calls=None):
        valid = {"session_generation": "a"*64, "provider": "IOL_REST",
                 "registered_clients": {"exit_reader": {"pid": os.getpid()}},
                 "authenticated": True, "wire_budget_attached": True}
        from rc6_iol_market_gateway import IOLGatewayMarketReader
        # Use the production native consumer adapter; fake only its local
        # status IPC. A generic reader cannot enter the EXIT traversal.
        client = Mock(exit_status=Mock(side_effect=[{**valid, **(before or {})},
                                                   {**valid, **(after or {})}]))
        reader = IOLGatewayMarketReader(client, consumer="exit_reader")
        stop = Event()
        if stopped:
            stop.set()
        with patch.object(runtime, "_exit_portfolio", side_effect=[initial, final]), \
             patch.object(supervisor, "iol_exit_proof_required", return_value=proof), \
             patch.object(supervisor, "iol_exit_socket_digest", side_effect=sockets) as socket_digest, \
             patch.object(runtime, "now_iso", return_value=AT), \
             patch.object(runtime.time, "monotonic", side_effect=(10, 10 + elapsed)):
            state, detail, time_taken = runtime._collect_iol_exit_round(
                reader, SimpleNamespace(), SimpleNamespace(), AT, stop,
                beat=lambda: self.fail("Empty traversal must not read a provider book"), deadline_seconds=5)
        # No market read, login, order, or other IPC: precisely the two
        # status bookends on the existing local owner client.
        self.assertEqual(client.method_calls, [unittest.mock.call.exit_status(), unittest.mock.call.exit_status()])
        self.assertLessEqual(socket_digest.call_count, 2)
        if socket_calls is not None:
            self.assertEqual(socket_digest.call_count, socket_calls)
        self.assertNotIn(SECRET, detail)
        self.assertLessEqual(len(detail), 500)
        self.assertAlmostEqual(time_taken, elapsed)
        return state, detail

    def test_flat_ready_is_still_ready_with_proof_and_no_diagnostic(self):
        state, detail = self.round()
        self.assertEqual(state, "READY")
        self.assertIn("budget_round=IDLE_NO_OPEN_POSITIONS", detail)
        self.assertIn("iol_exit_proof=", detail)
        self.assertNotIn("failed_checks=", detail)

    def test_flat_auth_not_current_is_degraded_not_budget_failure(self):
        state, detail = self.round(after={"authenticated": False, "private": SECRET},
                                   sockets=("b"*64,), socket_calls=1)
        self.assertEqual(state, "DEGRADED")
        self.assertIn("open_positions=0; verified_books=0; budget_round=NO_VERIFICADO; failed_checks=AUTH_NOT_CURRENT", detail)
        self.assertNotIn("iol_exit_proof=", detail)
        self.assertIn("autenticación IOL", _reader_veto({"reader_state": state, "reader_detail": detail}))

    def test_missing_or_changed_socket_never_certifies_or_leaks(self):
        for sockets in ((None,), ("b"*64, SECRET)):
            with self.subTest(sockets=sockets):
                state, detail = self.round(sockets=sockets)
                self.assertEqual(state, "DEGRADED")
                self.assertTrue(detail.endswith("failed_checks=SOCKET_UNVERIFIED"))
                self.assertNotIn("iol_exit_proof=", detail)
        state, detail = self.round(proof=False, sockets=())
        self.assertEqual(state, "READY")
        self.assertNotIn("iol_exit_proof=", detail)

    def test_stop_and_changed_scope_both_observable(self):
        state, detail = self.round(stopped=True, final=([{"paper_id": SECRET}], ()),
                                   sockets=("b"*64,), socket_calls=1)
        self.assertEqual(state, "DEGRADED")
        self.assertTrue(detail.endswith("failed_checks=STOP_REQUESTED,SCOPE_CHANGED"))

    def test_second_invalid_ledger_cannot_be_hidden_as_idle(self):
        state, detail = self.round(final=([], [SECRET]))
        self.assertEqual(state, "DEGRADED")
        self.assertTrue(detail.endswith("failed_checks=LEDGER_AFTER_INVALID"))

    def test_all_failure_labels_are_bounded_and_no_provider_values(self):
        final = ([{"paper_id": SECRET}], [SECRET])
        state, detail = self.round(initial=([], [SECRET]), final=final, stopped=True,
            after={"session_generation": SECRET, "provider": SECRET,
                   "registered_clients": {"exit_reader": {"pid": -1}},
                   "authenticated": SECRET, "wire_budget_attached": SECRET},
            sockets=("b"*64,), elapsed=6, socket_calls=1)
        self.assertEqual(state, "DEGRADED")
        codes = detail.split("; failed_checks=")[1].split(",")
        self.assertEqual(set(codes), set(_EXIT_ROUND_FAILURES) - {"BOOKS_UNVERIFIED", "SOCKET_UNVERIFIED"})
        self.assertNotIn("iol_exit_proof=", detail)

    def test_deadline_explanation_preserved_for_legacy_and_new_receipt(self):
        state, detail = self.round(elapsed=6, after={"authenticated": False})
        new = _reader_veto({"reader_state": state, "reader_detail": detail})
        old = _reader_veto({"reader_state": state, "reader_detail": detail.split("; failed_checks=")[0]})
        self.assertIn("6,000000 s y superó el límite de 5 s", old)
        self.assertTrue(new.startswith(old))
        self.assertIn("autenticación IOL", new)

    def test_unknown_or_duplicate_reason_does_not_become_published_text(self):
        state, detail = self.round(after={"authenticated": False})
        base = detail.split("; failed_checks=")[0]
        for forged in (SECRET, "AUTH_NOT_CURRENT,AUTH_NOT_CURRENT"):
            message = _reader_veto({"reader_state": state, "reader_detail": base + "; failed_checks=" + forged})
            self.assertNotIn(SECRET, message)
            self.assertIn("Faltó acreditar la cobertura", message)


if __name__ == "__main__":
    unittest.main()

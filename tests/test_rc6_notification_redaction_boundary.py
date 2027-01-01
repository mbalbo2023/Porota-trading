"""Provider-independent redaction and fail-closed legacy Telegram input.

No network, broker, runtime or provider calls; SQLite writes are isolated.
"""
import logging
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import b_notifiers as notifier
import bb_runtime_status as status
import bc_dashboard_v163 as dashboard

TOKEN = "987654321:" + "FocalSyntheticTokenOnly" + "X" * 22
MARKER = "notification detail"

class TestNotificationRedactionBoundary(unittest.TestCase):
    def setUp(self):
        self.n = notifier.MultiChannelNotifier()
        self.n.telegram_token = TOKEN
        self.n.telegram_chat_id = "12345"
        self.env = patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": TOKEN})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_unconfigured_chat_rejects_before_network(self):
        for chat in (None, "", "   "):
            with self.subTest(chat=chat), patch.object(notifier.requests, "get") as get:
                self.n.telegram_chat_id = chat
                self.assertEqual(self.n.get_telegram_button_taps(41), ([], 41))
                get.assert_not_called()

    def test_configured_chat_filters_sender(self):
        response = Mock()
        response.json.return_value = {"result": [
            {"update_id": 41, "message": {"from": {"id": 999}, "text": "unauthorized"}},
            {"update_id": 42, "callback_query": {"from": {"id": 12345}, "id": "x", "data": "safe"}},
            {"update_id": 43, "message": {"from": {"id": 12345}, "text": "status"}},
        ]}
        with patch.object(notifier.requests, "get", return_value=response):
            self.assertEqual(self.n.get_telegram_button_taps(41), ([
                {"callback_id": "x", "data": "safe", "sender_id": "12345"},
                {"text": "status", "sender_id": "12345"},
            ], 44))

    def test_transport_exception_not_logged_or_persisted(self):
        error = notifier.requests.exceptions.ConnectionError("synthetic URL bot" + TOKEN)
        for send in (self.n.send, self.n.send_telegram):
            with self.subTest(method=send.__name__), patch.object(notifier.requests, "post", side_effect=error), patch.object(notifier.time, "sleep"), patch.object(notifier, "_save_failed_notification") as saved, patch.object(status, "record_telegram"), self.assertLogs("notifiers", "ERROR") as logs:
                self.assertFalse(send("synthetic test"))
                self.assertNotIn(TOKEN, "\n".join(logs.output))
                self.assertNotIn(TOKEN, str(saved.call_args))
                self.assertEqual(saved.call_count, 1)

    def test_http_response_body_not_logged_or_persisted(self):
        response = Mock(status_code=401, text="synthetic response " + TOKEN)
        response.json.return_value = {"ok": False}
        with patch.object(notifier.requests, "post", return_value=response), patch.object(notifier.time, "sleep"), patch.object(notifier, "_save_failed_notification") as saved, patch.object(status, "record_telegram"), self.assertLogs("notifiers", "ERROR") as logs:
            self.assertFalse(self.n.send("synthetic test"))
            self.assertNotIn(TOKEN, "\n".join(logs.output))
            self.assertNotIn(TOKEN, str(saved.call_args))
            self.assertIn("401", str(saved.call_args))

    def test_callbacks_transport_error_does_not_expose_token(self):
        error = notifier.requests.exceptions.ConnectionError("synthetic URL bot" + TOKEN)
        with patch.object(notifier.requests, "post", side_effect=error), patch.object(notifier.requests, "get", side_effect=error), patch.object(status, "record_telegram"), self.assertLogs("notifiers", "ERROR") as logs:
            self.assertFalse(self.n.send_telegram_confirmation("test", "id"))
            self.assertFalse(self.n.send_telegram_generic_confirmation("test", "yes", "no"))
            self.assertEqual(self.n.get_telegram_button_taps(4), ([], 4))
            self.n.answer_telegram_callback("id")
            self.assertNotIn(TOKEN, "\n".join(logs.output))

    def test_failed_notification_persistence_redacts_and_retains_detail(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(notifier.ac_db, "DB_PATH", str(Path(directory)/"local.db")), self.assertLogs("notifiers", "CRITICAL") as logs:
            notifier._save_failed_notification(MARKER + " " + TOKEN, "transport " + TOKEN)
            with sqlite3.connect(str(Path(directory)/"local.db")) as conn:
                row = conn.execute("SELECT message,error FROM failed_notifications").fetchone()
            self.assertIsNotNone(row)
            self.assertIn(MARKER, row[0])
            self.assertIn("transport", row[1])
            self.assertNotIn(TOKEN, str(row))
            self.assertNotIn(TOKEN, "\n".join(logs.output))

    def test_success_contract_and_markup_preserved(self):
        response = Mock(status_code=200)
        response.json.return_value = {"ok": True}
        markup = {"inline_keyboard": [[{"text": "safe", "callback_data": "A"}]]}
        with patch.object(notifier.requests, "post", return_value=response) as post, patch.object(status, "record_telegram") as record:
            self.assertTrue(self.n.send("synthetic test", reply_markup=markup))
            self.assertEqual(post.call_args.kwargs["json"]["reply_markup"], markup)
            self.assertTrue(self.n.send_telegram("synthetic test"))
            self.assertTrue(self.n.send_telegram_generic_confirmation("test", "yes", "no"))
            self.assertEqual(post.call_count, 3)
            self.assertEqual(record.call_count, 3)

    def test_critical_notifications_do_not_import_removed_provider(self):
        with patch.dict(sys.modules, {"c_ppi_client": None}), patch.object(self.n, "send_telegram") as send:
            self.n.notify_error(MARKER + " " + TOKEN)
            self.n.notify_critical_event("test", MARKER + " " + TOKEN)
            self.assertEqual(send.call_count, 2)
            for call in send.call_args_list:
                self.assertIn(MARKER, call.args[0])
                self.assertNotIn(TOKEN, call.args[0])

    def test_persisted_telegram_summary_without_retired_provider(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(status.ac_db, "DB_PATH", str(Path(directory)/"local.db")), patch.dict(sys.modules, {"c_ppi_client": None}):
            status.record_telegram("SALIENTE", "TEST", "FALLIDO", MARKER + " " + TOKEN)
            with sqlite3.connect(str(Path(directory)/"local.db")) as conn:
                row = conn.execute("SELECT summary FROM telegram_activity").fetchone()
            self.assertIsNotNone(row)
            self.assertIn(MARKER, row[0])
            self.assertNotIn(TOKEN, row[0])

    def test_dashboard_sanitizes_without_retired_provider(self):
        with patch.dict(sys.modules, {"c_ppi_client": None}):
            result = dashboard._sanitize(MARKER + " " + TOKEN)
            self.assertIn(MARKER, result)
            self.assertNotIn(TOKEN, result)

if __name__ == "__main__":
    unittest.main()

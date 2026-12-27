"""Adversarial offline contracts for the remote READ_ONLY RC6 market monitor."""
import ast
import gzip
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import sys
import textwrap
import types
import unittest
import zipfile
from contextlib import chdir, redirect_stdout
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1] / "scripts/rc6_market_watch_readonly.py"
sys.path.insert(0, str(SOURCE.parent))
spec = importlib.util.spec_from_file_location("rc6_market_watch_readonly", SOURCE)
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)
SHA = "a" * 40
IMAGE = "sha256:" + "b" * 64
NOW = datetime(2026, 10, 14, 14, 0, tzinfo=timezone.utc)


class MonitorContracts(unittest.TestCase):
    def test_transport_diagnostics_classify_without_exporting_hosts_or_keys(self):
        for text,code in [('ssh: connect to host private.example port 22: Connection timed out','CONNECT_TIMEOUT'),
                          ('user@private: Permission denied (publickey)','AUTH_DENIED'),
                          ('Host key verification failed. private fingerprint','HOST_KEY_REJECTED')]:
            result=monitor.transport_diagnostic(text,255)
            self.assertEqual(result['class'],code)
            self.assertNotIn('private',json.dumps(result))
        self.assertEqual(monitor.transport_diagnostic('',0)['class'],'OK')
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        db = self.root / monitor.DB_REL
        db.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db) as connection:
            connection.execute("""CREATE TABLE observer_state
                (id INTEGER PRIMARY KEY, mode TEXT, process_state TEXT,
                session_state TEXT, ppi_auth TEXT, real_orders_sent INTEGER,
                heartbeat_at TEXT, last_market_data_at TEXT)""")
            connection.execute("INSERT INTO observer_state VALUES(1,?,?,?,?,?,?,?)", (
                "PRODUCTION_PAPER", "RUNNING", "MARKET_OPEN", "OK", 0,
                NOW.isoformat(), NOW.isoformat()))
            connection.execute("""CREATE TABLE candidate_identity_v2
                (can_simulate INTEGER, status TEXT)""")
            connection.executemany("INSERT INTO candidate_identity_v2 VALUES(?,?)",
                                   [(1, "AVAILABLE"), (0, "PAUSED_EXPLICIT")])
            for name in monitor.TRACKED:
                connection.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY)')
                connection.execute(f'INSERT INTO "{name}" VALUES(1)')
        self.db = db
        self.provenance_path = self.root / "data/deploy/CURRENT_STATE_V2.json"
        self.provenance_path.parent.mkdir(parents=True, exist_ok=True)
        self.provenance_path.write_text(json.dumps({
            "deploy_sha": SHA, "candidate_sha": "c" * 40,
            "image_id": IMAGE, "mode": "PRODUCTION_PAPER",
            "real_orders_sent": 0, "real_order_routes": "NOT_CALLED",
            "validation_status": "VALIDATED_RUNTIME"}))
        self.shadow_path = self.root / (
            "data/paper_v17/artifacts/observer_v17.db/dynamic-shadow/status.json")
        self.shadow_path.parent.mkdir(parents=True, exist_ok=True)
        self.write_shadow()
        self.performance_path = self.root / (
            "data/paper_v17/observer_v17.db.performance.sqlite.latest.json")
        self.performance_path.write_text(json.dumps({
            "generated_at": NOW.isoformat(), "economic_edge_validated": False,
            "forward_signal_evaluation": {"status": "NO_VERIFICADO"}}))
        self.inspect = {name: {"state": "running", "restarts": 0, "oom": False,
                               "image": IMAGE} for name in monitor.CONTAINERS}
        self.resources = {"disk_free_bytes": 10 * 1024**3,
                          "inode_free_pct": 70, "mem_available_bytes": 700 * 1024**2}

    def write_shadow(self, status="SHADOW_OBSERVING", as_of=None, real=0):
        payload = {"as_of": as_of or NOW.isoformat(), "status": status,
                   "real_orders_sent": real, "real_routes": "NOT_CALLED",
                   "entry_signal_lab_status": "NO_VERIFICADO",
                   "operational_funnel_status": "NO_VERIFICADO"}
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))

    def capture(self, at=NOW, host_state=None, expected_tree_sha=None):
        with patch.object(monitor, "independent_session", return_value={"state":"OPEN" if monitor.active_hours(at) else "CLOSED"}), patch.object(monitor, "_resources", return_value=self.resources), patch.object(
                monitor, "_host_control_state", return_value=host_state if host_state is not None else {
                    "legacy_health_timer": "inactive", "fast_health_timer": "active",
                    "observer_container": {"Status": "running"}}):
            return monitor.probe(root=self.root, at=at, expected_sha=SHA,
                                 expected_tree_sha=expected_tree_sha,
                                 inspect=self.inspect)

    def private_probe(self, inspected, *, expected_tree_sha):
        # Simulates the *output* of the existing strict _rootless_context
        # adapter; unlike capture(), the runtime call has no injected inspect.
        with patch.object(monitor, "_docker_inspect", return_value=inspected), \
                patch.object(monitor, "independent_session", return_value={"state": "OPEN"}), \
                patch.object(monitor, "_resources", return_value=self.resources), \
                patch.object(monitor, "_host_control_state", return_value={
                    "legacy_health_timer": "inactive", "fast_health_timer": "active"}):
            return monitor.probe(root=self.root, at=NOW, expected_sha=SHA,
                                 expected_tree_sha=expected_tree_sha)

    def rootless_release(self, *, source_sha, source_tree, image=IMAGE):
        # Each adversarial subtest must start from a clean PAPER/0 receipt:
        # otherwise a previous broken field masks failure of the next guard.
        current = {"candidate_sha": source_sha, "candidate_tree_sha": source_tree,
                   "deployment_backend": "ROOTLESS_SPLIT", "image_id": image,
                   "mode": "PRODUCTION_PAPER", "validation_status": "VALIDATED_RUNTIME",
                   "real_orders_sent": 0, "real_order_routes": "NOT_CALLED"}
        self.provenance_path.write_text(json.dumps(current))
        observed = {}
        for index, role in enumerate(monitor.CONTAINERS, start=1):
            observed[role] = {
                "cid": str(index) * 64, "state": "running", "restarts": 0,
                "oom": False, "image": image, "source_sha": source_sha,
                "source_tree": source_tree}
        return observed

    def rootless_context(self, command_result=None):
        identity = SimpleNamespace(
            socket="/run/user/1000/porota-rc6-docker.sock",
            environment=lambda: {"PATH": "/usr/bin:/bin"})
        return SimpleNamespace(
            roles={"observer": "1" * 64, "dashboard": "2" * 64},
            host=SimpleNamespace(identity=identity, docker=SimpleNamespace(
                command_result=command_result)))

    def codes(self, record, severity=None):
        return {f["code"] for f in record["findings"]
                if severity is None or f["severity"] == severity}

    def test_healthy_with_no_trades_or_economic_edge(self):
        observation = self.capture()
        self.assertEqual(observation["severity"], "GREEN")
        self.assertEqual(observation["readiness"], {"total": 2, "ready": 1})
        self.assertEqual(observation["cursors"]["paper_fills"], 1)
        self.assertFalse(observation["performance"]["edge_validated"])
        self.assertFalse(observation["ppi_watch_accessed"])
        self.assertEqual(observation["broker_requests"], 0)
        self.assertEqual(observation["real_order_routes_called"], 0)
        self.assertEqual(observation["host_control_state"]["legacy_health_timer"], "inactive")
        report_file = observation["performance"]["report_file"]
        self.assertEqual(report_file["status"], "VALID")
        self.assertEqual(report_file["file_type"], "REGULAR_FILE")
        self.assertEqual(report_file["size_bytes"], self.performance_path.stat().st_size)
        self.assertEqual(report_file["mtime_ns"], self.performance_path.stat().st_mtime_ns)
        self.assertEqual(report_file["limit_bytes"], monitor.MAX_JSON_BYTES)
        self.assertTrue(report_file["read_only"])

    def test_performance_report_missing_is_not_conflated_with_invalid(self):
        self.performance_path.unlink()
        snapshot = self.capture()
        self.assertEqual(snapshot["performance"]["report_file"]["status"], "MISSING")
        self.assertIsNone(snapshot["performance"]["report_file"]["size_bytes"])
        self.assertFalse(snapshot["performance"]["present"])
        self.assertIn("PERFORMANCE_REPORT_UNAVAILABLE", self.codes(snapshot))

    def test_performance_report_at_observed_size_preserves_staleness_and_redaction(self):
        generated = NOW - timedelta(hours=1)
        report = json.dumps({"generated_at": generated.isoformat(),
                             "economic_edge_validated": False,
                             "private": "PRIVATE_REPORT_DETAIL"}).encode()
        self.performance_path.write_bytes(report.ljust(589623, b" "))
        snapshot = self.capture()
        self.assertEqual(snapshot["performance"]["report_file"]["size_bytes"], 589623)
        self.assertEqual(snapshot["performance"]["report_file"]["status"], "VALID")
        self.assertIn("PERFORMANCE_REPORT_STALE", self.codes(snapshot))
        self.assertNotIn("PERFORMANCE_REPORT_UNAVAILABLE", self.codes(snapshot))
        self.assertNotIn("PRIVATE_REPORT_DETAIL", json.dumps(snapshot))

    def test_performance_report_oversize_is_metadata_only_and_does_not_open(self):
        over_limit = monitor.MAX_JSON_BYTES + 1
        self.performance_path.write_bytes(b"X" * over_limit)
        with patch.object(monitor.os, "open",
                          side_effect=AssertionError("OVERSIZE_WAS_OPENED")):
            snapshot = self.capture()
        record = snapshot["performance"]["report_file"]
        self.assertEqual(record["status"], "OVERSIZE")
        self.assertEqual(record["size_bytes"], over_limit)
        self.assertFalse(snapshot["performance"]["present"])
        self.assertIn("PERFORMANCE_REPORT_UNAVAILABLE", self.codes(snapshot))
        self.assertNotIn("OVERSIZE_WAS_OPENED", json.dumps(snapshot))

    def test_performance_report_non_regular_symlink_or_fifo_not_read(self):
        outside = self.root / "PRIVATE_TARGET.json"
        outside.write_text('{"account":"SECRET_TICKER","token":"PRIVATE_TOKEN"}')
        self.performance_path.unlink()
        self.performance_path.symlink_to(outside)
        snapshot = self.capture()
        self.assertEqual(snapshot["performance"]["report_file"]["status"],
                         "NOT_REGULAR_FILE")
        self.assertEqual(snapshot["performance"]["report_file"]["file_type"], "SYMLINK")
        self.assertIsNone(snapshot["performance"]["report_file"]["size_bytes"])
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(snapshot))
        self.assertFalse(snapshot["performance"]["present"])
        self.performance_path.unlink()
        os.mkfifo(self.performance_path)
        snapshot = self.capture()
        self.assertEqual(snapshot["performance"]["report_file"]["status"],
                         "NOT_REGULAR_FILE")
        self.assertEqual(snapshot["performance"]["report_file"]["file_type"], "OTHER")
        self.assertFalse(snapshot["performance"]["present"])

    def test_performance_report_malformed_json_object_and_depth_fail_closed(self):
        for raw in (b"PRIVATE_INVALID_JSON", b"[]", b"{}", b"[" * 1024 + b"0" + b"]" * 1024):
            with self.subTest(raw_length=len(raw)):
                self.performance_path.write_bytes(raw)
                snapshot = self.capture()
                self.assertEqual(snapshot["performance"]["report_file"]["status"],
                                 "MALFORMED")
                self.assertFalse(snapshot["performance"]["present"])
                self.assertIn("PERFORMANCE_REPORT_UNAVAILABLE", self.codes(snapshot))
                self.assertNotIn("PRIVATE_INVALID_JSON", json.dumps(snapshot))

    def test_performance_report_rejects_non_json_nan_or_infinity_constants(self):
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant):
                self.performance_path.write_text('{"generated_at":"2026-11-19T17:18:29Z",'
                                                 '"value":' + constant + '}')
                report, diagnostic = monitor.read_performance_report(self.performance_path)
                self.assertIsNone(report)
                self.assertEqual(diagnostic["status"], "MALFORMED")
                snapshot = self.capture()
                self.assertFalse(snapshot["performance"]["present"])
                self.assertIn("PERFORMANCE_REPORT_UNAVAILABLE", self.codes(snapshot))

    def test_performance_report_permission_failure_redacts_exception(self):
        with patch.object(monitor.os, "open",
                          side_effect=PermissionError("PRIVATE_ACCOUNT_TOKEN")):
            report, diagnostic = monitor.read_performance_report(self.performance_path)
        self.assertIsNone(report)
        self.assertEqual(diagnostic["status"], "UNREADABLE")
        self.assertNotIn("PRIVATE_ACCOUNT_TOKEN", json.dumps(diagnostic))

    def test_performance_report_hardlink_is_not_trusted(self):
        link = self.root / "second-hardlink.json"
        os.link(self.performance_path, link)
        report, diagnostic = monitor.read_performance_report(self.performance_path)
        self.assertIsNone(report)
        self.assertEqual(diagnostic["status"], "UNSAFE_FILE")
        self.assertEqual(diagnostic["file_type"], "REGULAR_FILE")

    def test_performance_report_fd_and_path_inode_swap_is_rejected(self):
        replacement = self.performance_path.with_suffix(".replacement")
        replacement.write_text(json.dumps({"generated_at": NOW.isoformat(),
                                           "private": "DO_NOT_LEAK"}))
        original_open = os.open
        opened_flags = []

        def open_then_replace(path, flags, *args, **kwargs):
            opened_flags.append(flags)
            fd = original_open(path, flags, *args, **kwargs)
            replacement.replace(self.performance_path)
            return fd

        with patch.object(monitor.os, "open", side_effect=open_then_replace):
            report, diagnostic = monitor.read_performance_report(self.performance_path)
        self.assertIsNone(report)
        self.assertEqual(diagnostic["status"], "CHANGED_DURING_READ")
        self.assertTrue(opened_flags[0] & os.O_NOFOLLOW)
        self.assertTrue(opened_flags[0] & os.O_NONBLOCK)
        self.assertNotIn("DO_NOT_LEAK", json.dumps(diagnostic))

    def test_performance_report_fields_are_allowlisted_in_snapshot(self):
        self.performance_path.write_text(json.dumps({
            "generated_at": NOW.isoformat(), "economic_edge_validated": {
                "ticker": "SECRET_TICKER", "token": "PRIVATE_TOKEN"},
            "forward_signal_evaluation": {"status": "account=PRIVATE_TOKEN"},
            "payload": {"account": "PRIVATE_TOKEN"}}))
        snapshot = self.capture()
        self.assertEqual(snapshot["performance"]["report_file"]["status"], "VALID")
        self.assertTrue(snapshot["performance"]["present"])
        self.assertIsNone(snapshot["performance"]["edge_validated"])
        self.assertIsNone(snapshot["performance"]["forward_status"])
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(snapshot))
        self.assertNotIn("SECRET_TICKER", json.dumps(snapshot))

    def test_exit_reader_is_observed_with_allowlisted_state_and_utc_heartbeat(self):
        heartbeat = "2026-11-17T00:52:45.885934+00:00"
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TABLE paper_exit_reader_state
                (id INTEGER PRIMARY KEY, state TEXT, heartbeat_at TEXT, detail TEXT)""")
            connection.execute("INSERT INTO paper_exit_reader_state VALUES(1,?,?,?)",
                               ("WAITING_MARKET", heartbeat,
                                "token=DO_NOT_LEAK host=private.example"))
        before = self.db.read_bytes()
        snapshot = monitor._db_snapshot(self.db)
        self.assertEqual(snapshot["sqlite_ops"]["exit_reader"], {
            "state": "WAITING_MARKET", "heartbeat_at": heartbeat})
        self.assertEqual(before, self.db.read_bytes())
        self.assertNotIn("DO_NOT_LEAK", json.dumps(snapshot))
        self.assertNotIn("private.example", json.dumps(snapshot))

    def test_exit_reader_absent_table_or_row_is_unverified(self):
        unknown = {"state": "NO_VERIFICADO", "heartbeat_at": None}
        self.assertEqual(monitor._db_snapshot(self.db)["sqlite_ops"]["exit_reader"],
                         unknown)
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TABLE paper_exit_reader_state
                (id INTEGER PRIMARY KEY, state TEXT, heartbeat_at TEXT)""")
        self.assertEqual(monitor._db_snapshot(self.db)["sqlite_ops"]["exit_reader"],
                         unknown)

    def test_exit_reader_invalid_state_or_timestamp_is_never_echoed(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TABLE paper_exit_reader_state
                (id INTEGER PRIMARY KEY, state TEXT, heartbeat_at TEXT, detail TEXT)""")
            connection.execute("INSERT INTO paper_exit_reader_state VALUES(1,?,?,?)",
                               ("token=DO_NOT_LEAK", "2026-11-17T00:52:45+00:00",
                                "password=PRIVATE"))
        record = monitor._db_snapshot(self.db)["sqlite_ops"]["exit_reader"]
        self.assertEqual(record["state"], "NO_VERIFICADO")
        self.assertNotIn("DO_NOT_LEAK", json.dumps(record))
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE paper_exit_reader_state SET state=?, heartbeat_at=?",
                               ("READY", "token=DO_NOT_LEAK"))
        record = monitor._db_snapshot(self.db)["sqlite_ops"]["exit_reader"]
        self.assertEqual(record, {"state": "READY", "heartbeat_at": None})
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE paper_exit_reader_state SET heartbeat_at=?",
                               ("2026-11-17T00:52:45",))
        self.assertIsNone(monitor._db_snapshot(self.db)["sqlite_ops"]
                          ["exit_reader"]["heartbeat_at"])

    def test_exit_reader_missing_columns_do_not_break_other_snapshot_fields(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("CREATE TABLE paper_exit_reader_state(id INTEGER PRIMARY KEY)")
        snapshot = monitor._db_snapshot(self.db)
        self.assertEqual(snapshot["sqlite_ops"]["exit_reader"], {
            "state": "NO_VERIFICADO", "heartbeat_at": None})
        self.assertEqual(snapshot["observer"]["mode"], "PRODUCTION_PAPER")

    def test_ppi_auth_last_attempt_reports_http_metadata_without_raw_detail(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TABLE api_health(
                component TEXT PRIMARY KEY, state TEXT, detail TEXT,
                checked_at TEXT, last_success_at TEXT, source TEXT)""")
            connection.execute("INSERT INTO api_health VALUES(?,?,?,?,?,?)", (
                "PPI_PRODUCTION_AUTH", "ROJO",
                "ProductionAuthResponseError: PPI_PRODUCTION_AUTH_NON_JSON_RESPONSE: "
                "HTTP=403; Content-Type=TEXT_HTML; Content-Length=228 "
                "https://private.example/?token=DO_NOT_LEAK",
                "2026-11-16T19:05:00+00:00", "2026-11-05T19:00:00+00:00", "PPI Producción"))
        result = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(result["status"], "LAST_FAILED_AUTH_RECORDED")
        self.assertEqual(result["error_class"], "ProductionAuthResponseError")
        self.assertEqual(result["http_status"], 403)
        self.assertEqual(result["response_media_type"], "TEXT_HTML")
        self.assertEqual(result["response_bytes"], 228)
        self.assertEqual(result["checked_at"], "2026-11-16T19:05:00+00:00")
        self.assertEqual(result["last_success_at"], "2026-11-05T19:00:00+00:00")
        self.assertEqual(result["provider_requests_by_probe"], 0)
        self.assertNotIn("DO_NOT_LEAK", json.dumps(result))
        self.assertNotIn("private.example", json.dumps(result))
        self.assertNotIn("url", json.dumps(result).lower())

    def test_ppi_auth_unclassified_detail_never_becomes_guessed_http_status(self):
        absent = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(absent["status"], "NO_VERIFICADO")
        self.assertIsNone(absent["http_status"])
        with sqlite3.connect(self.db) as connection:
            connection.execute("""CREATE TABLE api_health(
                component TEXT PRIMARY KEY, state TEXT, detail TEXT,
                checked_at TEXT, last_success_at TEXT, source TEXT)""")
            connection.execute("INSERT INTO api_health VALUES(?,?,?,?,?,?)", (
                "PPI_PRODUCTION_AUTH", "ROJO",
                "RuntimeError: secret=DO_NOT_LEAK http://private.example/401?token=123",
                "2026-11-16T19:05:00Z", None, "PPI Producción"))
        unknown = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(unknown["status"], "LAST_FAILED_AUTH_RECORDED")
        self.assertEqual(unknown["error_class"], "RuntimeError")
        self.assertIsNone(unknown["http_status"])
        self.assertNotIn("DO_NOT_LEAK", json.dumps(unknown))
        self.assertNotIn("private.example", json.dumps(unknown))
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE api_health SET detail=? WHERE component=?", (
                "HTTPError: 401 Client Error: Unauthorized for url: "
                "https://private.example/api?token=DO_NOT_LEAK", "PPI_PRODUCTION_AUTH"))
        http = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(http["http_status"], 401)
        self.assertEqual(http["reason"], "HTTP_ERROR_STATUS_ONLY")
        self.assertNotIn("DO_NOT_LEAK", json.dumps(http))
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE api_health SET detail=? WHERE component=?", (
                "SharedFeedUnavailable: PPI_GATEWAY_UNAVAILABLE", "PPI_PRODUCTION_AUTH"))
        local = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(local["reason"], "LOCAL_GATEWAY_ATTACH_FAILURE")
        self.assertEqual(local["gateway_attach_reason"], "PPI_GATEWAY_UNAVAILABLE")
        self.assertIsNone(local["http_status"])
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE api_health SET detail=? WHERE component=?", (
                "ProductionAuthResponseError: PPI_PRODUCTION_AUTH_PROVIDER_ERROR: "
                "HTTP=429; Content-Type=APPLICATION_JSON; Content-Length=42 DO_NOT_LEAK",
                "PPI_PRODUCTION_AUTH"))
        provider = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(provider["reason"], "PROVIDER_ERROR_HTTP_METADATA")
        self.assertEqual(provider["http_status"], 429)
        self.assertNotIn("DO_NOT_LEAK", json.dumps(provider))
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE api_health SET state='VERDE', detail='Login correcto' "
                               "WHERE component='PPI_PRODUCTION_AUTH'")
        recovered = monitor._db_snapshot(self.db)["ppi_auth_last_attempt"]
        self.assertEqual(recovered["status"], "LAST_AUTH_SUCCESS_RECORDED")
        self.assertIsNone(recovered["http_status"])

    def test_gateway_last_events_keep_local_owner_and_scanner_clocks_separate(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("DROP TABLE paper_events")
            connection.execute("""CREATE TABLE paper_events(
                id INTEGER PRIMARY KEY, event_type TEXT, event_at TEXT, detail TEXT)""")
            connection.execute("""CREATE INDEX idx_rc6_paper_event_type_at_jd
                ON paper_events(event_type, julianday(event_at))""")
            connection.executemany("INSERT INTO paper_events VALUES(NULL,?,?,?)", [
                ("PPI_GATEWAY_HOLD", NOW.isoformat(), "ProductionAuthResponseError"),
                ("PPI_GATEWAY_HOLD", (NOW - timedelta(seconds=1)).isoformat(), "TimeIsOlder"),
                ("PPI_GATEWAY_OWNER_OPEN", NOW.isoformat(), "DO_NOT_LEAK"),
                ("PPI_GATEWAY_ATTACHED", (NOW + timedelta(seconds=2)).isoformat(), "DO_NOT_LEAK"),
            ])
        events = monitor._db_snapshot(self.db)["ppi_gateway_last_events"]
        self.assertEqual(events["PPI_GATEWAY_HOLD"], {
            "error_class": "ProductionAuthResponseError", "observed_at_utc": NOW.isoformat()})
        self.assertEqual(events["PPI_GATEWAY_ATTACHED"]["observed_at_utc"],
                         (NOW + timedelta(seconds=2)).isoformat())
        self.assertNotIn("DO_NOT_LEAK", json.dumps(events))

    def test_gateway_probe_requires_product_tree_and_exports_only_local_evidence(self):
        docker = Mock()
        context = SimpleNamespace(host=SimpleNamespace(docker=docker),
                                  current={"source_tree": SHA, "source_sha": "b" * 40},
                                  roles={"observer": "c" * 64})
        with patch.object(monitor, "_rootless_context", return_value=context):
            self.assertEqual(monitor.ppi_gateway_diagnostic_host("f" * 40)["reason"],
                             "PRODUCT_TREE_MISMATCH")
            docker.command_result.assert_not_called()
            docker.command_result.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({
                "owner": "LOCAL_OWNER_OBSERVED", "guard_login_wire_attempts": 1,
                "registered_roles": ["scalping", "scanner", "exit_reader"],
                "catalog": "QUERY_KEYS_OBSERVED", "query_keys": 5,
                "provider_attested_keys": 2, "construction": "CONSTRUCTED_WITHOUT_LOGIN",
                "untrusted": "DO_NOT_LEAK",
            }))
            ready = monitor.ppi_gateway_diagnostic_host(SHA)
            self.assertEqual(ready["registered_roles"], ["exit_reader", "scalping", "scanner"])
            self.assertEqual(ready["source_sha"], "b" * 40)
            self.assertEqual(ready["global_single_session_custody"], "NO_VERIFICADO")
            self.assertEqual(ready["provider_requests_by_probe"], 0)
            self.assertEqual(ready["construction"], "CONSTRUCTED_WITHOUT_LOGIN")
            self.assertNotIn("DO_NOT_LEAK", json.dumps(ready))
            docker.command_result.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({
                "owner": "PPI_GATEWAY_UNAVAILABLE",
                "catalog": "QUERY_KEYS_OBSERVED", "query_keys": 9977,
                "provider_attested_keys": 0, "construction": "PPI_IDENTITY_COMPONENT_INVALID",
            }))
            blocked = monitor.ppi_gateway_diagnostic_host(SHA)
            self.assertEqual(blocked["owner"], "PPI_GATEWAY_UNAVAILABLE")
            self.assertEqual(blocked["catalog"], "QUERY_KEYS_OBSERVED")
            self.assertEqual(blocked["construction"], "PPI_IDENTITY_COMPONENT_INVALID")

    def test_ppi_intake_distinguishes_guard_native_and_exit_in_current_session(self):
        at = datetime(2026, 11, 25, 13, 40, tzinfo=timezone.utc)
        observed = (at - timedelta(minutes=1)).isoformat()
        old = (at - timedelta(days=1)).isoformat()
        with sqlite3.connect(self.db) as db:
            db.executescript("""CREATE TABLE universe_cycle_metrics (
                id INTEGER PRIMARY KEY, finished_at TEXT, eligible_total INTEGER,
                selected_count INTEGER, successful_count INTEGER, failed_count INTEGER, detail TEXT);
                DROP TABLE paper_events;
                CREATE TABLE paper_events (id INTEGER PRIMARY KEY, event_at TEXT, event_type TEXT, detail TEXT);
                CREATE TABLE http_audit (id INTEGER PRIMARY KEY, happened_at TEXT, method TEXT,
                    path TEXT, result TEXT);
                CREATE TABLE paper_exit_reader_state (id INTEGER PRIMARY KEY, heartbeat_at TEXT,
                    state TEXT, detail TEXT);""")
            plan = {"active_plan": {"catalog_status": "NO_ELIGIBLE_INSTRUMENTS"},
                    "native_settlement_discovery": {
                        "slots": 8, "attempted": 1, "fresh_pairs": 0, "attested": 0,
                        "reason": "PPI_NATIVE_HTTP_429"}}
            db.execute("INSERT INTO universe_cycle_metrics VALUES(NULL,?,0,0,0,0,?)",
                       (observed, "rotación; factibilidad=" + json.dumps(plan)))
            witness = ("identity5=DO_NOT_LEAK;endpoint=current;http_status=200;"
                       f"wire_received_at_utc={observed};market_timestamp_utc={old}")
            db.executemany("INSERT INTO paper_events VALUES(NULL,?,?,?)", [
                (old, "PPI_DIRECT_REST_PROBE_HOLD", "PPI_NATIVE_HTTP_403"),
                (observed, "PPI_DIRECT_REST_PROBE_HOLD", "PPI_NATIVE_HTTP_429"),
                (observed, "PPI_DIRECT_REST_PROBE_HOLD", "DO_NOT_LEAK provider body"),
                (observed, "PPI_DIRECT_REST_NATIVE_WIRE_WITNESS", witness),
            ])
            db.executemany("INSERT INTO http_audit VALUES(NULL,?,?,?,?)", [
                (observed, "GET", "/api/marketdata/current", "ALLOWED"),
                (observed, "GET", "/api/marketdata/book", "BACKPRESSURE"),
            ])
            db.execute("INSERT INTO paper_exit_reader_state VALUES(1,?,?,?)",
                       (observed, "DEGRADED", "0 errores de lectura de abiertas; round_seconds=0.0001; "
                        "baseline_cadence=NO_VERIFICADO; budget_round=BASELINE_NOT_MEASURED"))
        before = self.db.read_bytes()
        evidence = monitor._ppi_intake_evidence(self.db, at=at)
        self.assertEqual(evidence["status"], "OBSERVED")
        self.assertEqual(evidence["last_cycle"]["discovery"]["reason"], "PPI_NATIVE_HTTP_429")
        self.assertEqual(evidence["discovery_hold_events"], {"PPI_NATIVE_HTTP_429": 1, "UNCLASSIFIED": 1})
        self.assertEqual(evidence["discovery_last_hold_at_utc"]["PPI_NATIVE_HTTP_429"], observed)
        self.assertEqual(evidence["native_wire"]["current"]["latest_market_at"], old)
        self.assertNotIn("book", evidence["native_wire"])
        self.assertEqual(evidence["http_presend"]["book"], {"BACKPRESSURE": 1})
        self.assertEqual(evidence["exit_round"]["budget_round"], "BASELINE_NOT_MEASURED")
        self.assertEqual(evidence["exit_round"]["observed_book_errors"], 0)
        self.assertNotIn("DO_NOT_LEAK", json.dumps(evidence))
        self.assertEqual(self.db.read_bytes(), before)

    def test_gateway_provider_transport_exports_only_passive_timing_and_valid_limit_numbers(self):
        raw = {"last_native_http_rejection": 429, "retry_after_seconds": 1,
               "remaining_pause_seconds": 115, "response_headers": None}
        observation = monitor._gateway_provider_transport(raw)
        self.assertEqual(observation["headers"], {"status": "NO_OBSERVADO"})
        self.assertEqual(observation["retry_after_seconds"], 1)
        self.assertEqual(observation["remaining_pause_seconds"], 115)
        raw["response_headers"] = {"endpoint": "current", "limit": 100, "remaining": 0,
                                   "http_status": 429, "observed_at": NOW.isoformat(),
                                   "body": "DO_NOT_LEAK"}
        observation = monitor._gateway_provider_transport(raw)
        self.assertEqual(observation["headers"], {"status": "OBSERVED", "endpoint": "current",
                         "limit": 100, "remaining": 0, "http_status": 429, "at_utc": NOW.isoformat()})
        self.assertNotIn("DO_NOT_LEAK", json.dumps(observation))
        raw["response_headers"]["remaining"] = 101
        self.assertEqual(monitor._gateway_provider_transport(raw)["headers"], {"status": "NO_VERIFICADO"})

    def test_rootless_current_marker_uses_candidate_sha_not_removed_deploy_sha(self):
        current = json.loads(self.provenance_path.read_text())
        current.pop("deploy_sha")
        current["candidate_sha"] = "c" * 40
        current["candidate_tree_sha"] = "e" * 40
        current["deployment_backend"] = "ROOTLESS_SPLIT"
        self.provenance_path.write_text(json.dumps(current))
        for role in monitor.CONTAINERS:
            self.inspect[role].update(source_sha="c" * 40, source_tree="e" * 40)
        observation = self.capture(expected_tree_sha="e" * 40)
        self.assertNotIn("DEPLOY_PROVENANCE_INVALID", self.codes(observation))
        self.assertNotIn("CONTAINER_OR_IMAGE_UNVERIFIED", self.codes(observation))
        self.assertIn("c" * 40, json.dumps(observation["provenance"]))
        self.assertNotEqual(current["candidate_sha"], SHA)
        self.assertEqual(observation["expected_deploy_sha"], SHA)
        self.assertEqual(observation["expected_product_tree"], "e" * 40)
        self.assertEqual(observation["observed_candidate_sha"], "c" * 40)
        self.assertEqual(observation["provenance_identity"], "ROOTLESS_PRODUCT_TREE_MATCHED")

        absent = self.capture()
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(absent))
        self.assertEqual(absent["provenance_identity"], "PRODUCT_TREE_NOT_PROVIDED")
        mismatch = self.capture(expected_tree_sha="f" * 40)
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(mismatch))
        self.assertEqual(mismatch["provenance_identity"], "PRODUCT_TREE_MISMATCH")
        self.inspect["dashboard"]["source_sha"] = "d" * 40
        drift = self.capture(expected_tree_sha="e" * 40)
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(drift))
        self.assertEqual(drift["provenance_identity"], "PRIVATE_RELEASE_SOURCE_MISMATCH")

        # Missing private Docker evidence is not proof of a source mismatch.
        # Keep a preventive P0 while attributing its uncertainty honestly.
        self.inspect = {}
        unavailable = self.capture(expected_tree_sha="e" * 40)
        self.assertEqual(unavailable["provenance_identity"], "PRIVATE_RUNTIME_INSPECT_UNAVAILABLE")
        self.assertIn("CONTAINER_OR_IMAGE_UNVERIFIED", self.codes(unavailable, "P0"))
        self.assertIn("DEPLOY_PROVENANCE_UNVERIFIED", self.codes(unavailable, "P0"))
        self.assertNotIn("DEPLOY_PROVENANCE_INVALID", self.codes(unavailable))

    def test_two_distinct_physically_verified_releases_with_ahead_product_are_pending(self):
        # A branch HEAD tree is not the deployed release: both synthetic
        # prior releases must work without a per-SHA static allowlist.
        for source_sha, release_tree, product_tree in (
                ("1" * 40, "2" * 40, "3" * 40),
                ("4" * 40, "5" * 40, "6" * 40)):
            with self.subTest(source_sha=source_sha):
                private = self.rootless_release(source_sha=source_sha,
                                                source_tree=release_tree)
                snapshot = self.private_probe(private, expected_tree_sha=product_tree)
                self.assertEqual(snapshot["provenance_identity"], "PRODUCT_TREE_MISMATCH")
                self.assertEqual(snapshot["release_status"], "RELEASE_PENDING")
                self.assertIn("PRODUCT_RELEASE_PENDING", self.codes(snapshot, "P1"))
                self.assertNotIn("DEPLOY_PROVENANCE_INVALID", self.codes(snapshot))
                self.assertNotIn("DEPLOY_PROVENANCE_UNVERIFIED", self.codes(snapshot))
                self.assertEqual(snapshot["observed_candidate_sha"], source_sha)
                self.assertEqual(snapshot["expected_product_tree"], product_tree)
                self.assertEqual(snapshot["performance_evidence_capacity"]
                                 ["capacity_limit_source"], "NO_VERIFICADO")

    def test_release_pending_never_downgrades_public_private_marker_or_cid_drift(self):
        for corrupt in ("source_sha", "source_tree", "image", "duplicate_cid",
                        "missing_cid", "missing_role", "stopped"):
            with self.subTest(corrupt=corrupt):
                observed = self.rootless_release(source_sha="1" * 40,
                                                 source_tree="2" * 40)
                marker = json.loads(self.provenance_path.read_text())
                if corrupt == "source_sha":
                    marker["candidate_sha"] = "7" * 40
                elif corrupt == "source_tree":
                    marker["candidate_tree_sha"] = "8" * 40
                elif corrupt == "image":
                    marker["image_id"] = "sha256:" + "9" * 64
                elif corrupt == "duplicate_cid":
                    observed["dashboard"]["cid"] = observed["observer"]["cid"]
                elif corrupt == "missing_cid":
                    del observed["observer"]["cid"]
                elif corrupt == "missing_role":
                    del observed["dashboard"]
                elif corrupt == "stopped":
                    observed["dashboard"]["state"] = "exited"
                self.provenance_path.write_text(json.dumps(marker))
                snapshot = self.private_probe(observed, expected_tree_sha="3" * 40)
                self.assertNotEqual(snapshot.get("release_status"), "RELEASE_PENDING")
                self.assertIn(("DEPLOY_PROVENANCE_UNVERIFIED" if corrupt == "missing_role"
                               else "DEPLOY_PROVENANCE_INVALID"), self.codes(snapshot, "P0"))
                self.assertNotIn("PRODUCT_RELEASE_PENDING", self.codes(snapshot))

    def test_release_pending_requires_actual_private_inspector_not_injected_values(self):
        observed = self.rootless_release(source_sha="1" * 40, source_tree="2" * 40)
        # A direct inspect injection is for offline tests only: not physical
        # evidence, even if it has plausible CIDs, source hashes and image.
        self.inspect = observed
        injected = self.capture(expected_tree_sha="3" * 40)
        self.assertNotEqual(injected.get("release_status"), "RELEASE_PENDING")
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(injected, "P0"))
        unavailable = self.private_probe(None, expected_tree_sha="3" * 40)
        self.assertNotEqual(unavailable.get("release_status"), "RELEASE_PENDING")
        self.assertIn("DEPLOY_PROVENANCE_UNVERIFIED", self.codes(unavailable, "P0"))
        self.assertIn("CONTAINER_OR_IMAGE_UNVERIFIED", self.codes(unavailable, "P0"))

    def test_release_pending_preserves_paper_zero_and_real_route_guards(self):
        for key, invalid in (("mode", "LIVE"), ("real_orders_sent", 1),
                             ("real_order_routes", "CALLED"),
                             ("validation_status", "NO_VERIFICADO")):
            with self.subTest(key=key):
                observed = self.rootless_release(source_sha="1" * 40,
                                                 source_tree="2" * 40)
                marker = json.loads(self.provenance_path.read_text())
                marker[key] = invalid
                self.provenance_path.write_text(json.dumps(marker))
                snapshot = self.private_probe(observed, expected_tree_sha="3" * 40)
                self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(snapshot, "P0"))
                self.assertNotIn("PRODUCT_RELEASE_PENDING", self.codes(snapshot))
        observed = self.rootless_release(source_sha="1" * 40, source_tree="2" * 40)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE observer_state SET real_orders_sent=1")
        observation = self.private_probe(observed, expected_tree_sha="3" * 40)
        self.assertIn("REAL_ORDER_COUNTER_INVALID", self.codes(observation, "P0"))

    def test_private_rootless_inspection_carries_exact_source_provenance(self):
        cid = "1" * 64
        info = {"Id": cid, "Image": IMAGE, "State": {"Status": "running"}}
        context = self.rootless_context()
        context.current = {"source_sha": "c" * 40, "source_tree": "e" * 40}
        context.items = {"observer": info,
                         "dashboard": dict(info, Id="2" * 64)}
        with patch.object(monitor, "_rootless_context", return_value=context):
            rows = monitor._docker_inspect()
        self.assertEqual(rows["observer"]["source_sha"], "c" * 40)
        self.assertEqual(rows["dashboard"]["source_tree"], "e" * 40)

    def test_missing_private_oom_flag_never_certifies_release_pending(self):
        cid = "1" * 64
        context = self.rootless_context()
        context.current = {"source_sha": "1" * 40, "source_tree": "2" * 40}
        context.items = {
            "observer": {"Id": cid, "Image": IMAGE, "State": {"Status": "running"}},
            "dashboard": {"Id": "2" * 64, "Image": IMAGE,
                          "State": {"Status": "running", "OOMKilled": False}}}
        with patch.object(monitor, "_rootless_context", return_value=context):
            observed = monitor._docker_inspect()
        self.assertIsNone(observed["observer"]["oom"])
        self.assertIs(observed["dashboard"]["oom"], False)
        self.rootless_release(source_sha="1" * 40, source_tree="2" * 40)
        snapshot = self.private_probe(observed, expected_tree_sha="3" * 40)
        self.assertNotEqual(snapshot.get("release_status"), "RELEASE_PENDING")
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(snapshot, "P0"))

    def test_docker_inspection_uses_exact_private_release_pair_and_no_legacy_names(self):
        observer_cid = "1" * 64
        dashboard_cid = "2" * 64
        def item(role, cid):
            return {"Id": cid, "Image": IMAGE,
                    "State": {"Status": "running", "RestartCount": 0,
                              "OOMKilled": False},
                    "Name": "/porota-rc6-" + role + "-attempt-a"}
        context = SimpleNamespace(
            current={"image_id": IMAGE, "source_sha": SHA},
            roles={"observer": observer_cid, "dashboard": dashboard_cid},
            items={"observer": item("observer", observer_cid),
                   "dashboard": item("dashboard", dashboard_cid)})
        with patch.object(monitor, "_rootless_context", return_value=context, create=True), patch.object(
                monitor.subprocess, "run", side_effect=AssertionError("must not use default Docker")):
            containers = monitor._docker_inspect()
        self.assertEqual(set(containers), {"observer", "dashboard"})
        self.assertEqual(containers["observer"]["cid"], observer_cid)
        self.assertEqual(containers["dashboard"]["cid"], dashboard_cid)

    def rootless_production_fixture(self, *, isolated_iol=False):
        """Actual deploy receipt/daemon/container shapes, no hypothetical APIs."""
        home = self.root / "porotaadmin"
        state = home / ".local/state/porota-rc6"
        state.mkdir(parents=True)
        for directory in (home, home / ".local", home / ".local/state", state):
            directory.chmod(0o700)
        cids = {"observer": "1" * 64, "dashboard": "2" * 64}
        current = {"schema": "porota.rootless.deploy.v1", "state": "VALIDADO_RUNTIME",
                   "source_sha": SHA, "source_tree": "e" * 40,
                   "image_id": IMAGE, "attempt": "attempt-a", "roles": cids,
                   "daemon_id": "dedicated-private-daemon", "real_orders_sent": 0,
                   "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION"}
        if isolated_iol:
            current.update(shadow_isolated=True, market_provider="IOL_REST")
            cids["shadow"] = "3" * 64
        marker = state / "current.json"
        marker.write_text(json.dumps(current))
        marker.chmod(0o600)
        daemon = {"ID": current["daemon_id"], "SecurityOptions": ["name=rootless"],
                  "CgroupVersion": "2", "CgroupDriver": "systemd",
                  "DockerRootDir": str(home / ".local/share/porota-rc6/docker")}
        items = {}
        for role, cid in cids.items():
            mounts = [
                {"Type": "bind", "Destination": "/app/data", "Source": str(monitor.ROOT / "data"), "RW": True},
                {"Type": "bind", "Destination": "/app/operator", "Source": str(home / ".config/porota-rc6/operator"), "RW": False}]
            if role == "observer":
                mounts.append({"Type": "bind", "Destination": "/run/secrets/ppi_production.json",
                               "Source": str(monitor.ROOT / ".secrets/ppi_production.json"), "RW": False})
            mounts.extend({"Type": "tmpfs", "Destination": destination, "RW": True}
                          for destination in ("/tmp", "/home/botuser/.cache", "/home/botuser/.config"))
            host_config = {"ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                           "CapAdd": None, "SecurityOpt": ["no-new-privileges:true"],
                           "NetworkMode": "porota-rc6-private", "PidMode": "", "Memory": 1024**3,
                           "NanoCpus": 1000000000, "PidsLimit": 256,
                           "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=128m",
                                     "/home/botuser/.cache": "rw,noexec,nosuid,size=64m",
                                     "/home/botuser/.config": "rw,noexec,nosuid,size=16m"},
                           "PortBindings": {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}
                           if role == "dashboard" else {}}
            items[cid] = {"Id": cid, "Name": f"/porota-rc6-{role}-attempt-a", "Image": IMAGE,
                "RestartCount": 0, "State": {"Status": "running", "Running": True, "OOMKilled": False},
                "Config": {"Labels": {"io.porota.project": "rc6", "io.porota.role": role,
                                      "io.porota.attempt": "attempt-a"},
                           "Image": IMAGE, "User": "0:0", "Entrypoint": None,
                           "WorkingDir": "/app", "Cmd": ["python", "o_dashboard.py" if role == "dashboard"
                                                         else "bv_paper_runtime.py"],
                           "Env": [f"POROTA_BUILD_SHA={SHA}", f"POROTA_CANDIDATE_TREE_SHA={'e'*40}",
                                   "PAPER_V17_DB_PATH=/app/data/paper_v17/observer_v17.db",
                                   "DASHBOARD_OPERATION_MODE=PRODUCTION_PAPER",
                                   "EXECUTION_MODE=SIMULATION", "REAL_ORDER_CAPABILITY=BLOCKED"]},
                "HostConfig": host_config,
                "Mounts": mounts}
            if isolated_iol:
                config = items[cid]["Config"]
                config["Env"].append("POROTA_RC6_MARKET_PROVIDER=IOL_REST")
                host_config.update(Init=True, Memory=0, NanoCpus=0, CpuQuota=0,
                                   CpuShares={"observer": 1024, "dashboard": 512, "shadow": 256}[role])
                if role == "observer":
                    config["Env"].extend(("POROTA_RC6_SHADOW_ISOLATED=1",
                                          "POROTA_IOL_REST_CONFIG=/run/secrets/rc6_iol_rest.env"))
                    mounts[2].update(Destination="/run/secrets/rc6_iol_rest.env",
                                     Source=str(state / "attempts/attempt-a/iol-rest.env"))
                elif role == "shadow":
                    config["Cmd"].append("--dynamic-shadow-worker")
                    host_config["NetworkMode"] = "none"
        calls = []
        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            self.assertEqual(argv[:3], ["/usr/bin/docker", "--host",
                                        "unix:///run/user/1000/porota-rc6-docker.sock"])
            self.assertEqual(kwargs.get("env", {}).get("DOCKER_CONFIG"),
                             str(home / ".config/porota-rc6/client"))
            self.assertNotIn("sudo", argv)
            command = argv[3:]
            if command == ["info", "--format", "{{json .}}"]:
                value = daemon
            elif command[:2] == ["container", "inspect"] and command[2] in items:
                value = [items[command[2]]]
            elif command[:2] == ["container", "exec"] and command[2] in items:
                value = {"schema": "rc6.shadow-readonly-diagnostic.v1", "read_only": True,
                         "stages": [{"stage": "RUNTIME_INPUT", "status": "OK"}]}
            else:
                self.fail(f"Unexpected Docker operation: {command[:3]}")
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(value), stderr="secret=must_not_export")
        account = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="porotaadmin", pw_dir=str(home))
        return home, marker, current, daemon, items, runner, calls, account

    def test_rootless_product_command_and_tmpfs_contract(self):
        home, marker, current, daemon, items, runner, calls, account = self.rootless_production_fixture()
        identity = SimpleNamespace(operator=home / ".config/porota-rc6/operator")
        for role, cid in current["roles"].items():
            with self.subTest(role=role):
                item = items[cid]
                self.assertEqual(monitor._verify_rootless_item(
                    item, cid=cid, role=role, current=current, identity=identity), item)
                without_optional_mount_rows = dict(item, Mounts=[row for row in item["Mounts"]
                    if row["Type"] == "bind"])
                self.assertEqual(monitor._verify_rootless_item(
                    without_optional_mount_rows, cid=cid, role=role,
                    current=current, identity=identity), without_optional_mount_rows)
        observer = items[current["roles"]["observer"]]
        for wrong in ("bf_production_paper_observer.py", "unexpected.py"):
            with self.subTest(command=wrong):
                altered = dict(observer, Config=dict(observer["Config"], Cmd=["python", wrong]))
                with self.assertRaisesRegex(ValueError, "ROOTLESS_CONTAINER_COMMAND_CHANGED"):
                    monitor._verify_rootless_item(altered, cid=observer["Id"], role="observer",
                                                  current=current, identity=identity)
        for change in ("additional_bind", "unknown_tmpfs", "missing_tmpfs", "unsafe_flags", "wrong_size"):
            with self.subTest(change=change):
                altered = dict(observer, Mounts=list(observer["Mounts"]),
                               HostConfig=dict(observer["HostConfig"]))
                if change == "additional_bind":
                    altered["Mounts"].append({"Type": "bind", "Destination": "/other",
                                               "Source": "/other", "RW": False})
                elif change == "unknown_tmpfs":
                    altered["Mounts"].append({"Type": "tmpfs", "Destination": "/unexpected", "RW": True})
                else:
                    altered["HostConfig"]["Tmpfs"] = dict(altered["HostConfig"]["Tmpfs"])
                    if change == "missing_tmpfs":
                        del altered["HostConfig"]["Tmpfs"]["/tmp"]
                    if change == "unsafe_flags":
                        altered["HostConfig"]["Tmpfs"]["/tmp"] = "rw,nosuid,size=128m"
                    if change == "wrong_size":
                        altered["HostConfig"]["Tmpfs"]["/tmp"] = "rw,noexec,nosuid,size=256m"
                with self.assertRaises(ValueError):
                    monitor._verify_rootless_item(altered, cid=observer["Id"], role="observer",
                                                  current=current, identity=identity)

    def test_private_docker_oom_evidence_must_be_explicit_boolean(self):
        home, _, current, _, items, _, _, _ = self.rootless_production_fixture()
        identity = SimpleNamespace(operator=home / ".config/porota-rc6/operator")
        observer = items[current["roles"]["observer"]]
        for bad_state in ({"Status": "running"}, {"Status": "running", "OOMKilled": None},
                          {"Status": "running", "OOMKilled": "false"},
                          {"Status": "running", "OOMKilled": 0}):
            with self.subTest(bad_state=bad_state):
                altered = dict(observer, State=bad_state)
                with self.assertRaisesRegex(
                        ValueError, "ROOTLESS_CONTAINER_INSPECT_UNVERIFIED"):
                    monitor._verify_rootless_item(
                        altered, cid=observer["Id"], role="observer",
                        current=current, identity=identity)

    def test_rootless_resolver_requires_private_current_and_two_pinned_cids(self):
        self.check_rootless_resolver(isolated_iol=False)

    def test_rootless_isolated_iol_release_checks_and_projects_all_three_cids(self):
        self.check_rootless_resolver(isolated_iol=True)

    def test_isolated_iol_profile_rejects_shadow_and_observer_drift(self):
        home, marker, current, _, items, *_ = self.rootless_production_fixture(isolated_iol=True)
        identity = SimpleNamespace(operator=home / ".config/porota-rc6/operator", state=marker.parent)
        for role, section, field, value, reason in (
            ("shadow", "HostConfig", "NetworkMode", "bridge", "ROOTLESS_CONTAINER_ISOLATION_CHANGED"),
            ("observer", "HostConfig", "CpuShares", 512, "ROOTLESS_CONTAINER_ISOLATION_CHANGED"),
            ("shadow", "HostConfig", "NanoCpus", 10**9, "ROOTLESS_CONTAINER_ISOLATION_CHANGED"),
            ("shadow", "Config", "Cmd", ["python", "bv_paper_runtime.py"], "ROOTLESS_CONTAINER_COMMAND_CHANGED"),
            ("shadow", "Config", "Image", "sha256:" + "e" * 64, "ROOTLESS_CONTAINER_IDENTITY_CHANGED"),
        ):
            with self.subTest(role=role, field=field):
                cid = current["roles"][role]
                item = json.loads(json.dumps(items[cid]))
                item[section][field] = value
                with self.assertRaisesRegex(ValueError, reason):
                    monitor._verify_rootless_item(item, cid=cid, role=role, current=current, identity=identity)
        cid = current["roles"]["observer"]
        item = json.loads(json.dumps(items[cid]))
        item["Mounts"][2]["RW"] = True
        with self.assertRaisesRegex(ValueError, "ROOTLESS_CONTAINER_MOUNTS_CHANGED"):
            monitor._verify_rootless_item(item, cid=cid, role="observer", current=current, identity=identity)

    def check_rootless_resolver(self, *, isolated_iol):
        home, marker, current, daemon, items, runner, calls, account = self.rootless_production_fixture(
            isolated_iol=isolated_iol)
        # This source commit contains NO private copied Python helper; the
        # production Docker API has only call/json, no command_result.
        self.assertFalse((home / ".local/state/porota-rc6/releases" / SHA /
                          "source/scripts/porota_rootless_host.py").exists())
        # Runner UID/owner may differ from productive 1000; simulate metadata
        # only, while validating real file modes, symlinks and Docker shapes.
        real_lstat = Path.lstat
        real_fstat = monitor.os.fstat
        def owned_by_1000(meta):
            values = list(meta)
            values[4] = 1000
            return monitor.os.stat_result(values)
        def virtual_lstat(path):
            return owned_by_1000(real_lstat(path))
        with patch.object(monitor, "pwd", SimpleNamespace(getpwuid=lambda _: account)), \
                patch.object(monitor.os, "getuid", return_value=1000), \
                patch.object(monitor.os, "geteuid", return_value=1000), \
                patch.object(monitor.os, "getgid", return_value=1000), \
                patch.object(monitor.os, "getegid", return_value=1000), \
                patch.object(Path, "lstat", virtual_lstat), \
                patch.object(monitor.os, "fstat", side_effect=lambda fd: owned_by_1000(real_fstat(fd))), \
                patch.object(monitor, "_verify_rootless_socket", return_value=None, create=True):
            context = monitor._rootless_context(runner=runner)
            self.assertEqual(context.roles, current["roles"])
            self.assertEqual(context.current["source_sha"], SHA)
            self.assertEqual(context.items["observer"]["Id"], "1" * 64)
            self.assertEqual(context.items["dashboard"]["Id"], "2" * 64)
            if isolated_iol:
                self.assertEqual(context.items["shadow"]["Id"], "3" * 64)
            completed = context.host.docker.command_result(
                "container", "exec", current["roles"]["observer"],
                "python", "-B", "-c", "print(1)", timeout=7)
            self.assertEqual(completed.returncode, 0)
            self.assertEqual(json.loads(completed.stdout)["read_only"], True)
            self.assertEqual(len(calls), len(current["roles"]) + 2)  # info, exact inspect, exec
            self.provenance_path.write_text(json.dumps({
                "candidate_sha": SHA, "candidate_tree_sha": current["source_tree"],
                "deployment_backend": "ROOTLESS_SPLIT", "image_id": IMAGE,
                "mode": "PRODUCTION_PAPER", "validation_status": "VALIDATED_RUNTIME",
                "real_orders_sent": 0, "real_order_routes": "NOT_CALLED"}))
            real_context = monitor._rootless_context
            with patch.object(monitor, "_rootless_context",
                    side_effect=lambda: real_context(runner=runner)), patch.object(
                    monitor, "independent_session", return_value={"state": "OPEN"}), patch.object(
                    monitor, "_resources", return_value=self.resources), patch.object(
                    monitor, "_host_control_state", return_value={
                        "legacy_health_timer": "inactive", "fast_health_timer": "active"}):
                observation = monitor.probe(root=self.root, at=NOW,
                    expected_sha="f" * 40, expected_tree_sha=current["source_tree"])
            self.assertNotIn("CONTAINER_OR_IMAGE_UNVERIFIED", self.codes(observation))
            self.assertNotIn("DEPLOY_PROVENANCE_INVALID", self.codes(observation))
            self.assertEqual(observation["provenance_identity"], "ROOTLESS_PRODUCT_TREE_MATCHED")
            self.assertEqual(set(observation["containers"]), set(current["roles"]))
            self.assertEqual(observation["market_provider"], "IOL_REST" if isolated_iol else "PPI")
            # End-to-end through the real strict private current+Docker adapter:
            # a product HEAD tree ahead of this exact release is pending, not
            # a claim that the ahead tree is deployed.
            with patch.object(monitor, "_rootless_context",
                    side_effect=lambda: real_context(runner=runner)), patch.object(
                    monitor, "independent_session", return_value={"state": "OPEN"}), patch.object(
                    monitor, "_resources", return_value=self.resources), patch.object(
                    monitor, "_host_control_state", return_value={
                        "legacy_health_timer": "inactive", "fast_health_timer": "active"}):
                pending = monitor.probe(root=self.root, at=NOW,
                    expected_sha="f" * 40, expected_tree_sha="f" * 40)
                self.assertEqual(pending["provenance_identity"], "PRODUCT_TREE_MISMATCH",
                                 pending["rootless_probe_reason"])
                self.assertEqual(pending["release_status"], "RELEASE_PENDING")
                self.assertIn("PRODUCT_RELEASE_PENDING", self.codes(pending, "P1"))
                self.assertNotIn("DEPLOY_PROVENANCE_INVALID", self.codes(pending))
                daemon["ID"] = "forged-daemon"
                with self.assertRaises(ValueError):
                    real_context(runner=runner)
                missing_private = monitor.probe(root=self.root, at=NOW,
                    expected_sha="f" * 40, expected_tree_sha="f" * 40)
                self.assertNotEqual(missing_private.get("release_status"), "RELEASE_PENDING")
                self.assertIn("DEPLOY_PROVENANCE_UNVERIFIED",
                              self.codes(missing_private, "P0"))
                daemon["ID"] = current["daemon_id"]
                items[current["roles"]["dashboard"]]["Config"]["Labels"]["io.porota.role"] = "observer"
                with self.assertRaises(ValueError):
                    real_context(runner=runner)
                mismatched_cid = monitor.probe(root=self.root, at=NOW,
                    expected_sha="f" * 40, expected_tree_sha="f" * 40)
                self.assertNotEqual(mismatched_cid.get("release_status"), "RELEASE_PENDING")
                self.assertIn("DEPLOY_PROVENANCE_UNVERIFIED",
                              self.codes(mismatched_cid, "P0"))
            marker.unlink()
            marker.symlink_to(self.provenance_path)
            with self.assertRaises(ValueError):
                monitor._rootless_context(runner=runner)

    def test_root_owned_nonwritable_parent_directories_follow_product_contract(self):
        home, marker, current, daemon, items, runner, calls, account = self.rootless_production_fixture()
        real_lstat, real_fstat = Path.lstat, monitor.os.fstat
        intermediates = {home / ".local", home / ".local/state"}
        def owner(meta, uid):
            values = list(meta)
            values[4] = uid
            return monitor.os.stat_result(values)
        for intermediate_uid, expected in ((0, True), (1002, False)):
            with self.subTest(intermediate_uid=intermediate_uid):
                def lstat(path):
                    return owner(real_lstat(path),
                                 intermediate_uid if Path(path) in intermediates else 1000)
                with patch.object(monitor.pwd, "getpwuid", return_value=account), \
                        patch.object(monitor.os, "getuid", return_value=1000), \
                        patch.object(monitor.os, "geteuid", return_value=1000), \
                        patch.object(monitor.os, "getgid", return_value=1000), \
                        patch.object(monitor.os, "getegid", return_value=1000), \
                        patch.object(Path, "lstat", lstat), \
                        patch.object(monitor.os, "fstat", side_effect=lambda fd: owner(real_fstat(fd), 1000)), \
                        patch.object(monitor, "_verify_rootless_socket", return_value=None):
                    if expected:
                        self.assertEqual(monitor._rootless_context(runner=runner).roles, current["roles"])
                    else:
                        with self.assertRaisesRegex(ValueError, "ROOTLESS_RELEASE_CUSTODY"):
                            monitor._rootless_context(runner=runner)

    def test_group_writable_local_state_requires_private_ancestor(self):
        home, marker, current, daemon, items, runner, calls, account = self.rootless_production_fixture()
        real_lstat, real_fstat = Path.lstat, monitor.os.fstat
        # A writable intermediate cannot be used for path substitution only
        # when HOME or LOCAL blocks all traversal by other UIDs, while HOME
        # itself remains non-writable to group/other users.
        cases = (
            ("private-home", 0o700, 0o700, 0o770, 0o700, True),
            ("group-traversable-home-private-local", 0o750, 0o700, 0o770, 0o700, True),
            ("public-home-private-local", 0o755, 0o700, 0o770, 0o700, True),
            ("public-home", 0o755, 0o755, 0o770, 0o700, False),
            ("group-traversable-home-and-local", 0o750, 0o750, 0o770, 0o700, False),
            ("writable-home", 0o770, 0o700, 0o770, 0o700, False),
            ("world-writable-home", 0o702, 0o700, 0o770, 0o700, False),
            ("writable-local", 0o700, 0o770, 0o770, 0o700, False),
            ("world-writable-state-parent", 0o700, 0o700, 0o777, 0o700, False),
            ("exposed-state", 0o700, 0o700, 0o770, 0o750, False),
        )
        targets = (home, home / ".local", home / ".local/state",
                   home / ".local/state/porota-rc6")
        for name, *fields in cases:
            *modes, allowed = fields
            with self.subTest(name=name):
                def lstat(path):
                    meta = list(real_lstat(path))
                    meta[4] = 1000
                    if Path(path) in targets:
                        meta[0] = (meta[0] & ~0o777) | modes[targets.index(Path(path))]
                    return monitor.os.stat_result(meta)
                def fstat(fd):
                    meta = list(real_fstat(fd))
                    meta[4] = 1000
                    return monitor.os.stat_result(meta)
                with patch.object(monitor.pwd, "getpwuid", return_value=account), \
                        patch.object(monitor.os, "getuid", return_value=1000), \
                        patch.object(monitor.os, "geteuid", return_value=1000), \
                        patch.object(monitor.os, "getgid", return_value=1000), \
                        patch.object(monitor.os, "getegid", return_value=1000), \
                        patch.object(Path, "lstat", lstat), \
                        patch.object(monitor.os, "fstat", side_effect=fstat), \
                        patch.object(monitor, "_verify_rootless_socket", return_value=None):
                    if allowed:
                        self.assertEqual(monitor._rootless_context(runner=runner).roles,
                                         current["roles"])
                    else:
                        with self.assertRaisesRegex(ValueError, "ROOTLESS_RELEASE_CUSTODY"):
                            monitor._rootless_context(runner=runner)

    def test_rootless_failure_receipt_is_bounded_and_never_exports_secret(self):
        for error, expected in ((ValueError("ROOTLESS_RELEASE_CUSTODY"),
                                 "ROOTLESS_RELEASE_CUSTODY"),
                                (ValueError("ROOTLESS_CONTAINER_TMPFS_CHANGED"),
                                 "ROOTLESS_CONTAINER_TMPFS_CHANGED"),
                                (ValueError("private-token=do-not-export"),
                                 "ROOTLESS_UNCLASSIFIED"),
                                (OSError("private-token=do-not-export"),
                                 "ROOTLESS_UNCLASSIFIED")):
            with self.subTest(expected=expected), patch.object(monitor, "_rootless_context", side_effect=error):
                diagnostic = []
                self.assertIsNone(monitor._docker_inspect(diagnostics=diagnostic))
                self.assertEqual(diagnostic, [expected])
                self.assertNotIn("private-token", repr(diagnostic))

    def test_rootless_custody_metadata_is_fixed_scope_and_never_exports_paths(self):
        home, marker, current, daemon, items, runner, calls, account = self.rootless_production_fixture()
        real_lstat = Path.lstat
        def virtual_lstat(path):
            meta = list(real_lstat(path))
            meta[4] = 1000
            if Path(path) == home / ".local":
                meta[4] = 1002
                meta[0] = (meta[0] & ~0o777) | 0o770
            return monitor.os.stat_result(meta)
        with patch.object(monitor.pwd, "getpwuid", return_value=account), \
                patch.object(monitor.os, "getuid", return_value=1000), \
                patch.object(monitor.os, "geteuid", return_value=1000), \
                patch.object(Path, "lstat", virtual_lstat):
            metadata = monitor._rootless_custody_metadata()
        self.assertEqual(metadata["state"], "OBSERVED")
        self.assertEqual(set(metadata["segments"]), {"HOME", "LOCAL", "LOCAL_STATE", "STATE"})
        self.assertEqual(metadata["segments"]["LOCAL"], {
            "owner_class": "OTHER", "kind": "DIRECTORY",
            "group_write": True, "other_write": False,
            "group_or_other_any_access": True})
        self.assertEqual(metadata["segments"]["STATE"]["owner_class"], "UID1000")
        self.assertIs(metadata["segments"]["STATE"]["group_or_other_any_access"], False)
        self.assertIs(metadata["segments"]["HOME"]["group_or_other_any_access"], False)
        self.assertNotIn(str(home), json.dumps(metadata))
        with patch.object(monitor.os, "getuid", return_value=0):
            self.assertEqual(monitor._rootless_custody_metadata()["state"], "IDENTITY_UNVERIFIED")

    def test_private_socket_0660_allowed_but_world_access_never_allowed(self):
        socket = Path("/run/user/1000/porota-rc6-docker.sock")
        identity = SimpleNamespace(uid=1000, socket=socket)
        mode = {"socket": 0o660, "owner": 1000}
        def virtual_lstat(path):
            if Path(path) == socket.parent:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=1000)
            if Path(path) == socket:
                return SimpleNamespace(st_mode=stat.S_IFSOCK | mode["socket"],
                                       st_uid=mode["owner"])
            self.fail("Unexpected filesystem lookup")
        with patch.object(Path, "lstat", virtual_lstat):
            monitor._verify_rootless_socket(identity)  # Real socket was 0660.
            for socket_mode, owner in ((0o666, 1000), (0o664, 1000), (0o660, 1001)):
                mode.update(socket=socket_mode, owner=owner)
                with self.subTest(socket_mode=socket_mode, owner=owner):
                    with self.assertRaises(ValueError):
                        monitor._verify_rootless_socket(identity)

    def test_runtime_env_parser_matches_product_key_and_control_guards(self):
        home, _marker, current, _daemon, items, _runner, _calls, _account = (
            self.rootless_production_fixture())
        cid = current["roles"]["observer"]
        identity = SimpleNamespace(operator=home / ".config/porota-rc6/operator")
        def verify(lines):
            item = json.loads(json.dumps(items[cid]))
            item["Config"]["Env"] = lines
            return monitor._verify_rootless_item(
                item, cid=cid, role="observer", current=current, identity=identity)
        original = list(items[cid]["Config"]["Env"])
        self.assertEqual(verify(original)["Id"], cid)
        quoted = [line.replace("REAL_ORDER_CAPABILITY=BLOCKED",
                               "REAL_ORDER_CAPABILITY='BLOCKED'") for line in original]
        self.assertEqual(verify(quoted)["Id"], cid)
        for bad in ("lowercase_key=value", "BAD-NAME=value", "BAD\x00NAME=value",
                    "EXTRA=value\x01", "REAL_ORDER_CAPABILITY=ENABLED"):
            with self.subTest(invalid=repr(bad)):
                with self.assertRaises(ValueError):
                    verify(original + [bad])
        with self.assertRaises(ValueError):
            verify(original + ["POROTA_BUILD_SHA=" + SHA])  # Duplicate is ambiguous.

    def test_shadow_probe_executes_only_validated_private_observer_cid(self):
        calls = []
        payload = {"schema": "rc6.shadow-readonly-diagnostic.v1", "read_only": True,
                   "stages": [{"stage": "RUNTIME_INPUT", "status": "NOT_RUN_STAGE_ONLY"}]}
        def command(*args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        context = SimpleNamespace(roles={"observer": "1" * 64, "dashboard": "2" * 64},
            host=SimpleNamespace(docker=SimpleNamespace(command_result=command)))
        with patch.object(monitor, "_rootless_context", return_value=context), patch.object(
                monitor.subprocess, "run", side_effect=AssertionError("rootful Docker forbidden")):
            result = monitor.shadow_diagnostic_host()
        self.assertEqual(result["stages"], payload["stages"])
        self.assertEqual(calls[0][0][:3], ("container", "exec", "1" * 64))
        self.assertEqual(calls[0][1]["timeout"], 9)

    def test_all_optional_readers_use_private_cids_and_never_default_docker(self):
        observer_cid, dashboard_cid = "1" * 64, "2" * 64
        calls = []
        def command(*args, **kwargs):
            calls.append(args)
            if args[:2] == ("container", "exec"):
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    "status": "API_OK", "total_count": 0, "latest_event": None}))
            return SimpleNamespace(returncode=0, stdout="")
        context = SimpleNamespace(roles={"observer": observer_cid, "dashboard": dashboard_cid},
            items={"observer": {"State": {"Status": "running", "OOMKilled": False}}},
            host=SimpleNamespace(identity=SimpleNamespace(
                    socket="/run/user/1000/porota-rc6-docker.sock",
                    environment=lambda: {"PATH": "/usr/bin:/bin"}),
                docker=SimpleNamespace(command_result=command)))
        log_calls = []
        def host_run(argv, **kwargs):
            if argv[:4] == ["/usr/bin/docker", "--host",
                            "unix:///run/user/1000/porota-rc6-docker.sock", "logs"]:
                log_calls.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
            if argv[0] != "systemctl":
                raise AssertionError("default Docker was accessed")
            return SimpleNamespace(returncode=0, stdout="active\n")
        with patch.object(monitor, "_rootless_context", return_value=context), patch.object(
                monitor.subprocess, "run", side_effect=host_run):
            state = monitor._host_control_state()
            schedule = monitor.schedule_api_host()
            lifecycle = monitor.observer_lifecycle_host()
            recent = monitor.recent_critical_host()
        self.assertEqual(state["observer_container"]["Status"], "running")
        self.assertEqual(schedule["status"], "API_OK")
        self.assertEqual(lifecycle["status"], "OK")
        self.assertEqual(set(recent["containers"]), {"observer", "dashboard"})
        self.assertTrue(any(args[:2] == ("events", "--since") and
                            "container=" + observer_cid in args for args in calls))
        self.assertEqual({args[-1] for args in log_calls if "--timestamps" in args},
                         {observer_cid, dashboard_cid})
        self.assertTrue(all("porota_production_" not in str(args) for args in calls + log_calls))

    def test_normal_alert_delivery_uses_private_observer_cid_with_ack_only(self):
        calls = []
        def command(*args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0,
                                   stdout=json.dumps({"status": "SENT", "message_id": 317}))
        context = SimpleNamespace(roles={"observer": "1" * 64},
            host=SimpleNamespace(docker=SimpleNamespace(command_result=command)))
        request = {"transition_id": "a" * 64,
                   "body": "POROTA RC6 | ALERT\nRUNTIME_INVALID\nPAPER/SHADOW ONLY"}
        encoded = monitor.base64.urlsafe_b64encode(json.dumps(request).encode()).decode()
        with patch.object(monitor, "_rootless_context", return_value=context), patch.object(
                monitor.subprocess, "run", side_effect=AssertionError("rootful Docker forbidden")), patch.object(
                monitor, "deliver_transition_once", side_effect=lambda _p, _id, body, send: send(body)):
            receipt = monitor.alert_host(encoded)
        self.assertEqual(receipt["status"], "SENT")
        self.assertEqual(receipt["message_id"], "317")
        self.assertEqual(calls[0][:3], ("container", "exec", "1" * 64))

    def test_actions_monitor_drops_sudo_and_push_is_non_delivering(self):
        workflow = (SOURCE.parents[1] / ".github/workflows/rc6-market-watch-readonly.yml").read_text()
        self.assertNotIn("sudo -n timeout", workflow)
        self.assertEqual(workflow.count('"timeout '), 8)
        gateway = workflow.split("- name: Observe the exact PPI Gateway", 1)[1].split(
            "- name: Diagnose SHADOW", 1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'", gateway)
        self.assertIn("inputs.notification_mode == 'read_only'", gateway)
        self.assertIn("timeout 15 python3 - ppi-gateway-diagnostic-host", gateway)
        self.assertIn("github.event_name == 'schedule' && 'normal'", workflow)
        self.assertIn("inputs.notification_mode || 'read_only'", workflow)
        self.assertIn("for name in ('observer','dashboard')", workflow)
        self.assertIn("if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'", workflow)
        self.assertIn("tree_sha=", workflow)
        self.assertIn("--expected-tree-sha '$EXPECTED_TREE_SHA'", workflow)
        for header in ("Product branch HEAD", "Candidate source SHA",
                       "Expected product tree", "Provenance identity"):
            self.assertIn(header, workflow)

    def test_only_rootless_pair_matters_without_legacy_broker_dependency(self):
        current = self.capture()
        self.assertEqual(set(current["containers"]), {"observer", "dashboard"})
        self.inspect["dashboard"]["image"] = "sha256:" + "d" * 64
        self.assertIn("CONTAINER_IMAGE_MISMATCH:dashboard",
                      self.codes(self.capture(), "P0"))
        self.inspect["dashboard"]["image"] = IMAGE
        self.assertNotIn("CONTAINER_IMAGE_MISMATCH:dashboard", self.codes(self.capture()))

    def test_live_probe_uses_completed_db_read_clock_without_future_or_stale_bypass(self):
        future=(NOW+timedelta(milliseconds=200)).isoformat()
        with sqlite3.connect(self.root/monitor.DB_REL) as db:
            db.execute('CREATE TABLE paper_notification_worker(id INTEGER PRIMARY KEY,state TEXT,heartbeat_at TEXT)')
            db.execute("INSERT INTO paper_notification_worker VALUES(1,'RUNNING',?)",(future,))
        def capture_live():
            with patch.object(monitor,'now_utc',side_effect=[NOW,NOW+timedelta(seconds=1)]), patch.object(
                    monitor,'independent_session',return_value={'state':'OPEN'}), patch.object(
                    monitor,'_resources',return_value=self.resources), patch.object(
                    monitor,'_host_control_state',return_value={}):
                return monitor.probe(root=self.root,expected_sha=SHA,inspect=self.inspect)
        value=capture_live()
        self.assertNotIn('WORKER_HEARTBEAT_INVALID:paper_notification_worker',self.codes(value))
        self.assertEqual(value['collection_started_at'],NOW.isoformat())
        self.assertEqual(value['generated_at'],(NOW+timedelta(seconds=1)).isoformat())
        for bad in (NOW+timedelta(seconds=2),NOW-timedelta(seconds=301)):
            with sqlite3.connect(self.root/monitor.DB_REL) as db:
                db.execute('UPDATE paper_notification_worker SET heartbeat_at=?',(bad.isoformat(),))
            self.assertIn('WORKER_HEARTBEAT_INVALID:paper_notification_worker',self.codes(capture_live()))

    def test_open_contract_counts_do_not_invent_missing_ledgers_or_inflight_authority(self):
        value=self.capture()['paper_open_contracts']
        self.assertIsNone(value['paper_positions'])
        self.assertEqual(value['inflight_evaluation_or_fill'],'NO_VERIFICADO')
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE paper_positions(id INTEGER PRIMARY KEY,status TEXT)')
            db.execute("INSERT INTO paper_positions VALUES(1,'OPEN')")
        self.assertEqual(self.capture()['paper_open_contracts']['paper_positions'],1)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE paper_positions SET status='CLOSED'")
        self.assertEqual(self.capture()['paper_open_contracts']['paper_positions'],0)
        self.assertIsNone(self.capture()['paper_open_contracts']['paper_future_positions'])

    def test_independent_watchdog_ack_is_read_only_and_not_schedule_cadence(self):
        path=self.root/'data/paper_v17/market_watch_silence.json'
        path.write_text(json.dumps({'schema':'rc6.market-watch-silence.v1','status':'SILENT',
            'acknowledged_at':NOW.isoformat(),'message_id':'967','secret':'hidden'}))
        value=self.capture()['schedule_watchdog_receipt']
        self.assertEqual(value['message_id'],'967')
        self.assertEqual(value['status'],'SILENT')
        self.assertEqual(value['ack_age_seconds'],0)
        self.assertNotIn('hidden',json.dumps(value))
        path.write_text(json.dumps({'schema':'rc6.market-watch-silence.v1','status':'OK',
            'acknowledged_at':NOW.isoformat(),'message_id':'0'}))
        self.assertEqual(self.capture()['schedule_watchdog_receipt']['status'],'NO_VERIFICADO')
        path.write_text(json.dumps({'schema':'rc6.market-watch-silence.v1','status':'OK',
            'acknowledged_at':(NOW+timedelta(seconds=1)).isoformat(),'message_id':'2'}))
        self.assertEqual(self.capture()['schedule_watchdog_receipt']['status'],'NO_VERIFICADO')

    def test_shadow_sqlite_context_is_allowlisted(self):
        payload = {"as_of": NOW.isoformat(), "status": "FAIL_CLOSED",
                   "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                   "error_class": "OperationalError", "sqlite_errorcode": 9,
                   "sqlite_errorname": "SQLITE_INTERRUPT",
                   "error_module": "runtime", "error_line": 76}
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        record = self.capture()
        self.assertEqual(record["shadow"]["sqlite_errorname"], "SQLITE_INTERRUPT")
        self.assertEqual(record["shadow"]["error_module"], "runtime")
        self.assertEqual(record["shadow"]["error_line"], 76)
        self.assertIn("DYNAMIC_SHADOW_FAIL_CLOSED", self.codes(record, "P1"))

        payload.update(sqlite_errorname="SQLITE_INTERRUPT secret",
                       error_module={"path": "/app/private"},
                       error_line="76;secret")
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        rejected = self.capture()["shadow"]
        self.assertNotIn("sqlite_errorname", rejected)
        self.assertNotIn("error_module", rejected)
        self.assertNotIn("error_line", rejected)

    def test_shadow_value_error_keeps_only_reviewed_site(self):
        payload = {"as_of": NOW.isoformat(), "status": "FAIL_CLOSED",
                   "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                   "error_class": "ValueError", "error_module": "stages",
                   "error_line": 42}
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        record = self.capture()
        self.assertEqual(record["shadow"]["error_module"], "stages")
        self.assertEqual(record["shadow"]["error_line"], 42)
        self.assertIn("DYNAMIC_SHADOW_FAIL_CLOSED", self.codes(record, "P1"))

        payload["error_module"] = "stages/private-token"
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        self.assertNotIn("error_module", self.capture()["shadow"])

        payload.update(error_module="cold_audit", error_line=595)
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        observed = self.capture()["shadow"]
        self.assertEqual(observed["error_module"], "cold_audit")
        self.assertEqual(observed["error_line"], 595)
        payload["error_module"] = "cold_audit/private-token"
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        self.assertNotIn("error_module", self.capture()["shadow"])

    def test_shadow_payload_context_is_strictly_allowlisted(self):
        payload = {"as_of": NOW.isoformat(), "status": "FAIL_CLOSED",
                   "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                   "error_class": "EvidencePayloadLimit",
                   "evidence_file": "latest.json.gz",
                   "evidence_measured_bytes": 70 * 1024**2,
                   "evidence_limit_bytes": 64 * 1024**2}
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        record = self.capture()
        self.assertEqual(record["shadow"]["evidence_file"], "latest.json.gz")
        self.assertEqual(record["shadow"]["evidence_measured_bytes"], 70 * 1024**2)
        self.assertIn("DYNAMIC_SHADOW_FAIL_CLOSED", self.codes(record, "P1"))
        payload.update(evidence_file="preopen-private-token",
                       evidence_measured_bytes="private-token",
                       evidence_limit_bytes=0)
        self.shadow_path.write_text(json.dumps({
            "payload": payload, "digest": monitor.canonical_digest(payload)}))
        rejected = self.capture()["shadow"]
        self.assertNotIn("evidence_file", rejected)
        self.assertNotIn("evidence_measured_bytes", rejected)
        self.assertNotIn("evidence_limit_bytes", rejected)
        self.assertNotIn("private-token", str(rejected))

    def test_manual_shadow_diagnostic_redacts_sqlite_failure_and_never_ticks(self):
        runtime = types.ModuleType("rc6_dynamic_universe.runtime")
        shadow = types.ModuleType("rc6_shadow_runtime.worker")
        def failing_read(*args, **kwargs):
            raise sqlite3.OperationalError("secret SQL text and account data")
        class Reader:
            @staticmethod
            def _metadata(obj, at, since):
                return "readonly", []
            def tick(self, *args):
                self.fail("diagnostic must never invoke a writer")
        runtime.read_runtime = failing_read
        shadow.ShadowRuntime = Reader
        with patch.dict(sys.modules, {
                "rc6_dynamic_universe.runtime": runtime,
                "rc6_shadow_runtime.worker": shadow}), patch.dict(
                "os.environ", {"PAPER_V17_DB_PATH": str(self.db)}):
            record = monitor.shadow_diagnostic()
        self.assertEqual([x["stage"] for x in record["stages"]],
                         ["RUNTIME_INPUT", "METADATA"])
        self.assertEqual([x["status"] for x in record["stages"]],
                         ["FAIL_CLOSED", "OK"])
        self.assertEqual(record["stages"][0]["error_class"], "OperationalError")
        self.assertNotIn("secret", json.dumps(record))
        self.assertTrue(record["read_only"])

    def test_provenance_divergence_is_critical(self):
        payload = json.loads(self.provenance_path.read_text())
        payload["deploy_sha"] = "d" * 40
        self.provenance_path.write_text(json.dumps(payload))
        self.assertIn("DEPLOY_PROVENANCE_INVALID", self.codes(self.capture(), "P0"))

    def test_sql_counter_is_fail_closed(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET real_orders_sent=NULL")
        self.assertIn("REAL_ORDER_COUNTER_INVALID", self.codes(self.capture(), "P0"))

    def test_boolean_counter_is_not_exact_zero(self):
        original = monitor._db_snapshot
        def malformed(path):
            record = original(path)
            record["observer"]["real_orders_sent"] = False
            return record
        with patch.object(monitor, "_db_snapshot", side_effect=malformed):
            self.assertIn("REAL_ORDER_COUNTER_INVALID", self.codes(self.capture(), "P0"))

    def test_heartbeat_future_is_not_healthy(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET heartbeat_at=?",
                               ((NOW + timedelta(minutes=3)).isoformat(),))
        self.assertIn("OBSERVER_HEARTBEAT_INVALID", self.codes(self.capture(), "P0"))

    def test_explicit_fail_closed_is_p1_even_in_preopen(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET session_state='PREOPEN'")
        envelope = json.loads(self.shadow_path.read_text())
        envelope["payload"]["status"] = "FAIL_CLOSED"
        envelope["payload"]["error_class"] = "ValueError"
        envelope["digest"] = monitor.canonical_digest(envelope["payload"])
        self.shadow_path.write_text(json.dumps(envelope))
        observation = self.capture()
        self.assertIn("DYNAMIC_SHADOW_FAIL_CLOSED", self.codes(observation, "P1"))
        self.assertEqual(observation["shadow"]["error_class"], "ValueError")

    def test_shadow_hash_corruption_is_detected(self):
        envelope = json.loads(self.shadow_path.read_text())
        envelope["payload"]["status"] = "SHADOW_OBSERVING_MODIFIED"
        self.shadow_path.write_text(json.dumps(envelope))
        self.assertIn("DYNAMIC_SHADOW_STATUS_MISSING_OR_INVALID",
                      self.codes(self.capture(), "P1"))

    def test_shadow_stale_when_market_open(self):
        self.write_shadow(as_of=(NOW - timedelta(minutes=10)).isoformat())
        self.assertIn("DYNAMIC_SHADOW_NOT_PROGRESSING", self.codes(self.capture(), "P1"))

    def iol_open(self):
        roles = self.rootless_release(source_sha=SHA, source_tree="c" * 40)
        roles["shadow"] = dict(roles["observer"], cid="3" * 64)
        for role in roles.values():
            role["market_provider"] = "IOL_REST"
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE observer_state SET ppi_auth='NOT_ATTEMPTED'")
            db.execute("""CREATE TABLE api_health(component TEXT PRIMARY KEY, state TEXT,
                        detail TEXT, checked_at TEXT, last_success_at TEXT, source TEXT)""")
            db.executemany("INSERT INTO api_health VALUES(?, 'VERDE', 'PRIVATE_DETAIL', ?, ?, 'IOL REST')",
                           [(component, NOW.isoformat(), NOW.isoformat())
                            for component in ("IOL_REST_AUTH", "IOL_REST_MARKETDATA")])
        self.archive = dict(phase="CLOSED", as_of=(NOW - timedelta(hours=2)).isoformat(),
                            status="SHADOW_OBSERVING", real_orders_sent=0, real_routes="NOT_CALLED")
        self.shadow_path.write_text(json.dumps({"payload": self.archive,
            "digest": monitor.canonical_digest(self.archive)}))
        return roles

    def write_live_pair(self, *, selection=None, learning=None, nested_digest=None):
        release = dict(source_sha=SHA, source_tree="c" * 40)
        base = dict(as_of=(NOW - timedelta(seconds=15)).isoformat(), phase="OPEN", mode="SHADOW",
                    session=NOW.astimezone(monitor.ART).date().isoformat(), source_database_effect="READ_ONLY",
                    provider_requests=0, real_orders_sent=0, real_routes="NOT_CALLED",
                    source_identity="d" * 64, runtime_configuration="e" * 64)
        report = dict(base, status="SHADOW_OBSERVING", factual_execution="NOT_CALLED",
                      engines={"PRIVATE_ENGINE": "PRIVATE_RAW"})
        report.update(selection or {})
        lab = dict(as_of=NOW.isoformat(), source_read_truncated=False)
        labs = dict(base, **release, schema="rc6.live-learning.v1", selector_as_of=base["as_of"],
                    as_of=NOW.isoformat(), entry_authority=False, decision_effect="NONE",
                    entry_signal_lab=dict(lab, status="PROSPECTIVE_ENTRY_SHADOW_EVALUATED"),
                    economic_exit_lab=dict(lab, status="SHADOW_RUNTIME_EVALUATED", rows=["PRIVATE_POSITION"]))
        labs.update(learning or {})
        selector = dict(release, schema="rc6.live-selection.v1", report=report,
                        sha256=nested_digest or monitor.canonical_digest(report))
        for name, payload in [("live-selection", selector), ("live-learning", labs)]:
            path = self.shadow_path.with_name(name + ".json.gz")
            content = {"payload": payload, "digest": monitor.canonical_digest(payload)}
            path.write_bytes(gzip.compress(json.dumps(content).encode()))

    def test_live_pair_replaces_only_closed_liveness_and_retains_independent_clocks(self):
        roles = self.iol_open()
        self.write_live_pair()
        result = self.private_probe(roles, expected_tree_sha="c" * 40)
        self.assertEqual(result["severity"], "GREEN", result["findings"])
        self.assertEqual(result["market_provider"], "IOL_REST")
        self.assertEqual(result["observer"]["ppi_auth"], "NOT_ATTEMPTED")
        self.assertEqual(result["shadow"]["source"], "LIVE_SELECTION")
        self.assertEqual(result["shadow_age_seconds"], 15)
        self.assertEqual(result["shadow"]["learning"]["source"], "LIVE_LEARNING")
        self.assertEqual(result["shadow"]["learning"]["age_seconds"], 0)
        self.assertEqual(result["shadow_archive_age_seconds"], 7200)
        self.assertNotIn("PRIVATE_", json.dumps(result))
        self.assertFalse(result["ppi_watch_accessed"])
        self.assertEqual(result["broker_requests"], 0)
        self.write_shadow(real=1)
        self.assertIn("DYNAMIC_SHADOW_SAFETY_INVALID", self.codes(
            self.private_probe(roles, expected_tree_sha="c" * 40), "P0"))

    def test_iol_requires_private_identity_and_fresh_source_bound_health(self):
        roles = self.iol_open()
        self.write_live_pair()
        self.inspect = roles
        injected = self.capture(expected_tree_sha="c" * 40)
        self.assertIn("PPI_AUTH_NOT_OK", self.codes(injected, "P1"))
        self.assertIn("DYNAMIC_SHADOW_NOT_PROGRESSING", self.codes(injected, "P1"))
        for field, bad in (("source", "OTHER"), ("checked_at", (NOW + timedelta(seconds=1)).isoformat()),
                           ("checked_at", (NOW - timedelta(seconds=301)).isoformat()), ("state", "ROJO")):
            with self.subTest(field=field), sqlite3.connect(self.db) as db:
                db.execute("UPDATE api_health SET source='IOL REST',state='VERDE',checked_at=?",
                           (NOW.isoformat(),))
                db.execute("UPDATE api_health SET " + field + "=? WHERE component='IOL_REST_AUTH'", (bad,))
                db.execute("UPDATE api_health SET last_success_at=NULL WHERE component='IOL_REST_MARKETDATA'")
                db.commit()
                result = self.private_probe(roles, expected_tree_sha="c" * 40)
                self.assertIn("IOL_AUTH_NOT_OK", self.codes(result, "P1"))
                self.assertIn("IOL_MARKETDATA_NOT_FRESH", self.codes(result, "P1"))
                self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_live_selection_requires_valid_digest_release_phase_clock_and_safety(self):
        roles = self.iol_open()
        for selection in ({"phase": "PREOPEN"}, {"as_of": (NOW + timedelta(seconds=1)).isoformat()},
                          {"as_of": (NOW - timedelta(seconds=121)).isoformat()},
                          {"session": "2026-10-13"}, {"provider_requests": False},
                          {"factual_execution": "CALLED"}, {"real_orders_sent": 1}, {}):
            with self.subTest(selection=selection):
                self.write_live_pair(selection=selection, nested_digest=None if selection else "1" * 64)
                result = self.private_probe(roles, expected_tree_sha="c" * 40)
                self.assertIn("DYNAMIC_SHADOW_NOT_PROGRESSING", self.codes(result, "P1"))
                if "real_orders_sent" in selection or "provider_requests" in selection or "factual_execution" in selection:
                    self.assertIn("DYNAMIC_SHADOW_SAFETY_INVALID", self.codes(result, "P0"))
        self.write_live_pair()
        other = self.rootless_release(source_sha="f" * 40, source_tree="c" * 40)
        for role in roles.values():
            role["source_sha"] = other["observer"]["source_sha"]
        result = self.private_probe(roles, expected_tree_sha="c" * 40)
        self.assertIn("DYNAMIC_SHADOW_NOT_PROGRESSING", self.codes(result, "P1"))

    def test_learning_failure_does_not_mask_selector_or_leak_any_payload(self):
        roles = self.iol_open()
        for change in ({"source_sha": "b" * 40}, {"source_tree": "f" * 40},
                       {"runtime_configuration": "1" * 64}, {"source_identity": "2" * 64},
                       {"selector_as_of": NOW.isoformat()}, {"as_of": (NOW + timedelta(seconds=1)).isoformat()},
                       {"entry_authority": True}, {"real_orders_sent": False},
                       {"economic_exit_lab": {"status": "PRIVATE_RAW"}}):
            with self.subTest(change=change):
                self.write_live_pair(learning=change)
                result = self.private_probe(roles, expected_tree_sha="c" * 40)
                self.assertEqual(result["shadow"]["source"], "LIVE_SELECTION")
                self.assertIn("DYNAMIC_SHADOW_LEARNING_UNVERIFIED", self.codes(result, "P1"))
                self.assertNotIn("PRIVATE_", json.dumps(result))
                if "entry_authority" in change or "real_orders_sent" in change:
                    self.assertIn("DYNAMIC_SHADOW_SAFETY_INVALID", self.codes(result, "P0"))

    def test_live_gzip_reader_rejects_bad_digest_links_and_inflated_size(self):
        roles = self.iol_open()
        self.write_live_pair()
        path = self.shadow_path.with_name("live-learning.json.gz")
        raw = json.loads(gzip.decompress(path.read_bytes()))
        raw["digest"] = "f" * 64
        for content in (gzip.compress(json.dumps(raw).encode()), b"bad gzip",
                        gzip.compress(b" " * monitor.MAX_JSON_BYTES + b"{}")):
            path.write_bytes(content)
            result = self.private_probe(roles, expected_tree_sha="c" * 40)
            self.assertIn("DYNAMIC_SHADOW_LEARNING_UNVERIFIED", self.codes(result, "P1"))
        self.write_live_pair()
        path.rename(path.with_suffix(".original"))
        path.symlink_to(path.with_suffix(".original"))
        result = self.private_probe(roles, expected_tree_sha="c" * 40)
        self.assertIn("DYNAMIC_SHADOW_LEARNING_UNVERIFIED", self.codes(result, "P1"))

    def test_live_failure_cannot_be_hidden_by_a_fresh_archive_or_a_previous_lab(self):
        roles = self.iol_open()
        self.write_shadow()
        self.write_live_pair()
        path = self.shadow_path.with_name("live-selection.json.gz")
        failure = dict(source_sha=SHA, source_tree="c"*40, status="FAIL_CLOSED",
                       real_orders_sent=0, real_routes="NOT_CALLED", provider_requests=0,
                       as_of=NOW.isoformat(), error_class="PRIVATE_FAILURE")
        failure["failure_digest"] = monitor.canonical_digest(failure)
        data = {"payload": failure, "digest": monitor.canonical_digest(failure)}
        path.write_bytes(gzip.compress(json.dumps(data).encode()))
        result = self.private_probe(roles, expected_tree_sha="c" * 40)
        self.assertIn("DYNAMIC_SHADOW_FAIL_CLOSED", self.codes(result, "P1"))
        self.assertIn("DYNAMIC_SHADOW_NOT_PROGRESSING", self.codes(result, "P1"))
        self.assertEqual(result["shadow_archive_age_seconds"], 0)
        self.assertIsNone(result["shadow_age_seconds"])
        self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_live_pair_reads_lab_first_and_uses_completed_file_clock(self):
        self.write_live_pair()
        earlier = NOW - timedelta(seconds=2)
        parts = (self.shadow_path.parent, earlier, SHA, "c" * 40, Mock())
        with patch.object(monitor, "now_utc", return_value=NOW), \
                patch.object(monitor, "_live_payload", wraps=monitor._live_payload) as reader:
            receipt = monitor._live_shadow(*parts, live_clock=True)
            self.assertEqual([call.args[0].name for call in reader.call_args_list],
                             ["live-learning.json.gz", "live-selection.json.gz"])
            self.assertEqual(receipt["learning"]["source"], "LIVE_LEARNING")
            self.assertEqual(receipt["checked_at"], NOW.isoformat())
        self.assertEqual(monitor._live_shadow(*parts)["learning"]["source"], "NO_VERIFICADO")

    def test_iol_closed_session_keeps_archive_and_never_reads_the_live_pair(self):
        roles = self.iol_open()
        self.write_shadow()
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
        with patch.object(monitor, "_docker_inspect", return_value=roles), \
                patch.object(monitor, "independent_session", return_value={"state": "CLOSED"}), \
                patch.object(monitor, "_resources", return_value=self.resources), \
                patch.object(monitor, "_live_shadow", side_effect=AssertionError("live in CLOSED")), \
                patch.object(monitor, "_host_control_state", return_value={}):
            result = monitor.probe(root=self.root, at=NOW, expected_sha=SHA, expected_tree_sha="c" * 40)
        self.assertEqual(result["severity"], "GREEN")
        self.assertNotIn("shadow_archive", result)

    def test_source_stale_is_not_replaced_by_synthetic_data(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET last_market_data_at=?",
                               ((NOW - timedelta(minutes=30)).isoformat(),))
        current = self.capture()
        self.assertIn("PPI_MARKETDATA_NOT_FRESH", self.codes(current, "P1"))
        self.assertEqual(current["broker_requests"], 0)

    def test_closed_market_does_not_require_fills_or_live_quotes(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET session_state='MARKET_CLOSED',"
                               "last_market_data_at=?", ((NOW - timedelta(days=1)).isoformat(),))
        with patch.object(monitor, 'independent_session', return_value={'state':'CLOSED'}):
            with patch.object(monitor, '_resources', return_value=self.resources), patch.object(monitor, '_host_control_state', return_value={}):
                result=monitor.probe(root=self.root,at=NOW,expected_sha=SHA,inspect=self.inspect)
        self.assertEqual(result['severity'], 'GREEN')

    def test_observer_false_closed_does_not_blind_market_monitor(self):
        with sqlite3.connect(self.db) as connection:
            connection.execute("UPDATE observer_state SET session_state='MARKET_CLOSED',last_market_data_at=?", ((NOW-timedelta(days=1)).isoformat(),))
        result=self.capture()
        self.assertIn('OBSERVER_SESSION_DISAGREEMENT',self.codes(result,'P1'))
        self.assertIn('PPI_MARKETDATA_NOT_FRESH',self.codes(result,'P1'))

    def test_schedule_manual_push_and_retry_never_prove_cadence(self):
        fake=[{'event':'push','created_at':NOW.isoformat()},
              {'event':'workflow_dispatch','created_at':NOW.isoformat()},
              {'event':'schedule','run_attempt':2,'created_at':NOW.isoformat()}]
        self.assertEqual(monitor.schedule_health(fake,NOW,expected_open=True)['state'],'SCHEDULE_SILENT')
        real=[{'event':'schedule','status':'completed','run_attempt':1,'run_started_at':(NOW-timedelta(minutes=m)).isoformat()} for m in (1,11,21)]
        self.assertEqual(monitor.schedule_health(real,NOW,expected_open=True)['state'],'TWO_INTERVALS_OBSERVED')
        self.assertEqual(monitor.schedule_health([real[0]]*3,NOW,expected_open=True)['state'],'NO_VERIFICADO')
        self.assertEqual(monitor.schedule_health([{k:v for k,v in r.items() if k!='run_attempt'} for r in real],NOW,expected_open=True)['state'],'SCHEDULE_SILENT')
        self.assertFalse(monitor.schedule_health([],NOW,expected_open=False)['silence'])
        snapshot=self.capture()
        snapshot['schedule_watchdog_receipt']={'status':'SILENT','message_id':'932','ack_age_seconds':80000}
        monitor.add_schedule_health(snapshot,'mbalbo2023/Porota-trading',get=lambda _: {'workflow_runs':[]})
        self.assertEqual(snapshot['schedule_health']['independent_watchdog_ack'],'HISTORICAL_VERIFIED')
        self.assertEqual(snapshot['schedule_health']['state'],'SCHEDULE_SILENT')

    def test_memory_shortage_is_not_hidden(self):
        self.resources["mem_available_bytes"] = 20 * 1024**2
        self.assertIn("MEMORY_PRESSURE", self.codes(self.capture(), "P1"))

    def test_docker_oom_is_critical(self):
        self.inspect["observer"]["oom"] = True
        self.assertIn("CONTAINER_NOT_HEALTHY:observer",
                      self.codes(self.capture(), "P0"))

    def test_prior_oom_keeps_history_without_false_current_p0(self):
        self.inspect['observer']['oom']=True
        detail={'observer_container':{'Status':'running','ExitCode':0,
            'StartedAt':(NOW-timedelta(hours=2)).isoformat(),
            'FinishedAt':(NOW-timedelta(hours=3)).isoformat()}}
        value=self.capture(host_state=detail)
        self.assertIn('OOM_HISTORICAL:observer',self.codes(value,'P2'))
        self.assertNotIn('CONTAINER_NOT_HEALTHY:observer',self.codes(value,'P0'))
        detail['observer_container']['FinishedAt']=NOW.isoformat()
        self.assertIn('CONTAINER_NOT_HEALTHY:observer',self.codes(self.capture(host_state=detail),'P0'))
        detail['observer_container']['FinishedAt']=(NOW-timedelta(hours=3)).isoformat()
        with sqlite3.connect(self.db) as connection:
            connection.execute('UPDATE observer_state SET heartbeat_at=?',((NOW-timedelta(minutes=4)).isoformat(),))
        self.assertIn('CONTAINER_NOT_HEALTHY:observer',self.codes(self.capture(host_state=detail),'P0'))

    def test_p0_immediate_but_p1_needs_two_samples(self):
        first = self.capture()
        first["findings"] = [monitor.finding("ENGINE_STALE", "P1")]
        first["severity"] = "P1"
        one = monitor.classify(first)
        self.assertEqual(one["pending_confirmation"], ["ENGINE_STALE"])
        self.assertEqual(one["new_alerts"], [])
        second = dict(first, generated_at=(NOW + timedelta(minutes=10)).isoformat())
        two = monitor.classify(second, first, one)
        self.assertEqual(two["new_alerts"], ["ENGINE_STALE"])
        two = monitor.finalize_delivery(two, {"status": "SENT", "message_id": "123"})
        third = dict(second, generated_at=(NOW + timedelta(minutes=20)).isoformat())
        three = monitor.classify(third, second, two)
        self.assertEqual(three["new_alerts"], [])
        three = monitor.finalize_delivery(three, {"status": "NO_TRANSITION"})
        recovered = dict(third, findings=[], severity="GREEN",
                         generated_at=(NOW + timedelta(minutes=30)).isoformat())
        four = monitor.classify(recovered, third, three)
        self.assertEqual(four["recovered"], ["ENGINE_STALE"])
        p0 = dict(first, findings=[monitor.finding("PAPER_INVALID", "P0")], severity="P0")
        self.assertEqual(monitor.classify(p0)["new_alerts"], ["PAPER_INVALID"])

    def test_unacknowledged_transition_retries_and_recovery_requires_ack(self):
        first = self.capture()
        first["findings"] = [monitor.finding("ENGINE_STALE", "P1")]
        first["severity"] = "P1"
        one = monitor.classify(first)
        second = dict(first, generated_at=(NOW + timedelta(minutes=10)).isoformat())
        two = monitor.finalize_delivery(monitor.classify(second, first, one),
                                        {"status": "NOT_CONFIGURED"})
        self.assertEqual(two["acknowledged_codes"], [])
        third = dict(second, generated_at=(NOW + timedelta(minutes=20)).isoformat())
        retry = monitor.classify(third, second, two)
        self.assertEqual(retry["new_alerts"], ["ENGINE_STALE"])
        acknowledged = monitor.finalize_delivery(retry, {"status": "SENT", "message_id": "7"})
        self.assertEqual(acknowledged["acknowledged_codes"], ["ENGINE_STALE"])
        recovered = dict(third, findings=[], severity="GREEN",
                         generated_at=(NOW + timedelta(minutes=30)).isoformat())
        recovery = monitor.classify(recovered, third, acknowledged)
        self.assertEqual(recovery["recovered"], ["ENGINE_STALE"])
        failed = monitor.finalize_delivery(recovery, {"status": "FAILED"})
        self.assertEqual(failed["acknowledged_codes"], ["ENGINE_STALE"])
        assert monitor.prepare_alert(recovery)

    def test_same_run_prior_attempt_confirms_p1_and_requires_telegram_ack(self):
        prior = self.capture()
        prior["generated_at"] = (NOW - timedelta(minutes=10)).isoformat()
        prior["findings"] = [monitor.finding("DYNAMIC_SHADOW_FAIL_CLOSED", "P1")]
        prior["severity"] = "P1"
        earlier = monitor.classify(prior)
        with io.BytesIO() as stream:
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("snapshot.json", json.dumps(prior))
                archive.writestr("decision.json", json.dumps(earlier))
            raw = stream.getvalue()
        artifact = {"id": 123, "name": "rc6-market-watch-88", "expired": False,
                    "size_in_bytes": len(raw), "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                    "created_at": prior["generated_at"], "workflow_run": {"id": 88}}
        current = dict(prior, generated_at=NOW.isoformat())
        calls = []
        def get(url, _limit):
            calls.append(url)
            if url.endswith("/runs/88/artifacts?per_page=100"):
                return json.dumps({"artifacts": [artifact]}).encode()
            if "workflows/384354765/runs" in url:
                return json.dumps({"workflow_runs": []}).encode()
            if url.endswith("/artifacts/123/zip"):
                return raw
            self.fail("unexpected API request")
        receipt = monitor.read_previous_artifact(current, "mbalbo2023/Porota-trading",
            384354765, 88, self.root / "prior", get=get)
        self.assertEqual(receipt["run_id"], 88)
        self.assertEqual(receipt["artifact_sha256"], artifact["digest"])
        self.assertTrue(any("runs/88/artifacts" in url for url in calls))
        previous = json.loads((self.root / "prior/snapshot.json").read_text())
        decision = monitor.classify(current, previous, earlier)
        self.assertTrue(decision["previous_comparable"])
        self.assertEqual(decision["new_alerts"], ["DYNAMIC_SHADOW_FAIL_CLOSED"])
        self.assertEqual(monitor.finalize_delivery(decision, {"status": "UNVERIFIED"})[
            "acknowledged_codes"], [])
        self.assertEqual(monitor.finalize_delivery(decision, {"status": "SENT",
            "message_id": "909"})["acknowledged_codes"], ["DYNAMIC_SHADOW_FAIL_CLOSED"])
        corrupted = dict(artifact, digest="sha256:" + "0" * 64)
        self.assertIsNone(monitor.verified_previous_zip(raw, corrupted, current))
        wrong_sha = dict(current, expected_deploy_sha="d" * 40)
        self.assertIsNone(monitor.verified_previous_zip(raw, artifact, wrong_sha))
        stale = dict(current, generated_at=(NOW + timedelta(minutes=31)).isoformat())
        self.assertIsNone(monitor.verified_previous_zip(raw, artifact, stale))

    def test_other_run_lookup_stops_at_first_verified_artifact(self):
        current = self.capture()
        earlier = dict(current, generated_at=(NOW - timedelta(minutes=3)).isoformat())
        prior_decision = monitor.classify(earlier)
        with io.BytesIO() as stream:
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("snapshot.json", json.dumps(earlier))
                archive.writestr("decision.json", json.dumps(prior_decision))
            raw = stream.getvalue()
        artifact = {"id": 321, "name": "rc6-market-watch-87", "expired": False,
            "size_in_bytes": len(raw), "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "created_at": earlier["generated_at"], "workflow_run": {"id": 87}}
        calls = []
        def get(url, _limit):
            calls.append(url)
            if "/runs/88/artifacts" in url:
                return b'{"artifacts":[]}'
            if "/workflows/384354765/runs" in url:
                return json.dumps({"workflow_runs": [
                    {"id": 88, "status": "in_progress"},
                    {"id": 87, "status": "completed"},
                    {"id": 86, "status": "completed"}]}).encode()
            if "/runs/87/artifacts" in url:
                return json.dumps({"artifacts": [artifact]}).encode()
            if "/artifacts/321/zip" in url:
                return raw
            self.fail("older or unexpected run fetched")
        receipt = monitor.read_previous_artifact(current, "mbalbo2023/Porota-trading",
            384354765, 88, self.root / "lazy", get=get)
        self.assertEqual(receipt["run_id"], 87)
        self.assertEqual(len(calls), 4)
        self.assertFalse(any("/runs/86/" in url for url in calls))

    def test_default_lookup_uses_runner_gh_without_token_on_argv(self):
        current = self.capture()
        calls = []
        def invoke(command, **options):
            calls.append(command)
            options["stdout"].write(b'{"artifacts":[]}' if "/runs/88/" in command[-1]
                                    else b'{"workflow_runs":[]}')
            return subprocess.CompletedProcess(command, 0)
        with patch.object(monitor.subprocess, "run", side_effect=invoke), patch.dict(
                monitor.os.environ, {"GH_TOKEN": "private-test-token"}):
            self.assertIsNone(monitor.read_previous_artifact(current,
                "mbalbo2023/Porota-trading", 384354765, 88, self.root / "none"))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(command[:2] == ["gh", "api"] for command in calls))
        self.assertNotIn("private-test-token", str(calls))

    def test_telegram_host_transport_acks_only_message_id_and_never_exposes_token(self):
        body = "POROTA RC6 | ALERT\nOBSERVER_HEARTBEAT_INVALID"
        request={'body':body,'transition_id':'c'*64}
        encoded = monitor.base64.urlsafe_b64encode(json.dumps(request).encode()).decode()
        send = Mock(return_value=subprocess.CompletedProcess(
            [], 0, stdout='{"status":"SENT","message_id":"34"}', stderr="token=secret"))
        context = self.rootless_context(send)
        with patch.object(monitor, "_rootless_context", return_value=context), patch.object(
                monitor,'ROOT',self.root):
            receipt=monitor.alert_host(encoded)
            self.assertEqual(receipt['status'],'SENT')
            self.assertEqual(receipt['message_id'],'34')
            self.assertFalse(receipt['deduplicated'])
            self.assertTrue(monitor.alert_host(encoded)['deduplicated'])
            self.assertEqual(send.call_count,1)
        args, options = send.call_args
        self.assertEqual(args[:3], ("container", "exec", "1" * 64))
        self.assertEqual(options["timeout"], 19)
        compile(args[-2], "<telegram-child>", "exec")
        unsent = Mock(return_value=subprocess.CompletedProcess(
            [], 0, stdout='{"status":"SENT"}', stderr="token=secret"))
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(unsent)),patch.object(monitor,'ROOT',self.root):
            request['transition_id']='d'*64
            encoded=monitor.base64.urlsafe_b64encode(json.dumps(request).encode()).decode()
            self.assertEqual(monitor.alert_host(encoded)["status"], "UNVERIFIED")

    def test_same_recovery_from_two_branch_probes_delivers_once_and_new_incident_delivers(self):
        previous=self.capture(at=NOW-timedelta(minutes=10))
        previous['findings']=[monitor.finding('NO_QUOTES','P0')]
        old=monitor.classify(previous)
        monitor.finalize_delivery(old,{'status':'SENT','message_id':'980'})
        one=monitor.classify(self.capture(),previous,old)
        two=monitor.classify(self.capture(at=NOW+timedelta(minutes=1)),previous,old)
        self.assertEqual(one['notification'],'RECOVERY')
        self.assertEqual(one['transition_id'],two['transition_id'])
        sends=[]
        def send(body):
            sends.append(body)
            return {'status':'SENT','message_id':str(980+len(sends))}
        path=self.root/'receipts.sqlite'
        for decision in (one,two):
            request=json.loads(monitor.base64.urlsafe_b64decode(monitor.prepare_alert(decision)))
            receipt=monitor.deliver_transition_once(path,request['transition_id'],request['body'],send)
            monitor.finalize_delivery(decision,receipt)
            self.assertEqual(decision['acknowledged_codes'],[])
        self.assertEqual(len(sends),1)
        newer=self.capture(at=NOW+timedelta(minutes=5));newer['findings']=previous['findings']
        alarm=monitor.classify(newer)
        monitor.finalize_delivery(alarm,{'status':'SENT','message_id':'982'})
        recovery=monitor.classify(self.capture(at=NOW+timedelta(minutes=6)),newer,alarm)
        self.assertNotEqual(recovery['transition_id'],one['transition_id'])
        self.assertEqual(monitor.deliver_transition_once(path,recovery['transition_id'],'POROTA RC6 | RECOVERY',send)['status'],'SENT')
        self.assertEqual(len(sends),2)

    def test_uncertain_ack_restart_never_manufactures_ack_or_resends(self):
        path=self.root/'receipts.sqlite';calls=[]
        def crash(body):
            calls.append(body)
            raise TimeoutError('unknown remote outcome')
        first=monitor.deliver_transition_once(path,'f'*64,'POROTA RC6 | ALERT',crash)
        second=monitor.deliver_transition_once(path,'f'*64,'POROTA RC6 | ALERT',crash)
        self.assertEqual(first['status'],second['status'],'UNVERIFIED')
        self.assertEqual(len(calls),1)

    def test_delivery_concurrent_reservation_and_invalid_receipts_fail_closed(self):
        path=self.root/'receipts.sqlite';nested=[]
        def send(body):
            nested.append(monitor.deliver_transition_once(path,'e'*64,body,lambda b:self.fail('double send')))
            return {'status':'SENT','message_id':'12'}
        self.assertEqual(monitor.deliver_transition_once(path,'e'*64,'POROTA RC6 | ALERT',send)['status'],'SENT')
        self.assertEqual(nested[0]['status'],'UNVERIFIED')
        for value in (None,0,True,'0','bad'):
            result=monitor.deliver_transition_once(path,hashlib.sha256(str(value).encode()).hexdigest(),
                'POROTA RC6 | ALERT',lambda b:{'status':'SENT','message_id':value})
            self.assertEqual(result['status'],'UNVERIFIED')

    def test_incompatible_old_sha_cannot_confirm_p1(self):
        current = self.capture()
        current["findings"] = [monitor.finding("NO_QUOTES", "P1")]
        previous = dict(current, expected_deploy_sha="b" * 40,
                        generated_at=(NOW - timedelta(minutes=10)).isoformat())
        self.assertEqual(monitor.classify(current, previous)["new_alerts"], [])

    def test_expired_previous_sample_cannot_confirm_p1(self):
        current = self.capture()
        current["findings"] = [monitor.finding("NO_QUOTES", "P1")]
        previous = dict(current, generated_at=(NOW - timedelta(minutes=35)).isoformat())
        self.assertEqual(monitor.classify(current, previous)["new_alerts"], [])

    def test_transport_failure_does_not_claim_zero_orders_verified(self):
        result = monitor.transport_error()
        decision = monitor.classify(result)
        self.assertEqual(decision["new_alerts"], ["REMOTE_PROBE_UNAVAILABLE"])
        self.assertFalse(decision["real_orders_sent_verified"])

    def test_schedule_clock_is_local_and_conservative(self):
        self.assertTrue(monitor.active_hours(NOW))
        self.assertFalse(monitor.active_hours(datetime(2026, 10, 14, 12, tzinfo=timezone.utc)))
        self.assertFalse(monitor.active_hours(datetime(2026, 10, 18, 14, tzinfo=timezone.utc)))

    def test_com19031_late_reference_window_is_not_universal_market_open(self):
        art = monitor.ART
        old = datetime(2026, 10, 30, 17, 30, tzinfo=art)
        late = datetime(2026, 11, 2, 17, 30, tzinfo=art)
        after = datetime(2026, 11, 2, 18, 15, tzinfo=art)
        self.assertFalse(monitor.late_source_observation_hours(old))
        self.assertTrue(monitor.late_source_observation_hours(late))
        self.assertTrue(monitor.active_hours(late))
        self.assertFalse(monitor.active_hours(after))
        current = {'expected_session':{'state':'CLOSED','operational_day':True},
                   'generated_at':late.isoformat(), 'findings':[]}
        monitor.add_schedule_health(current, 'mbalbo2023/Porota-trading',
                                    get=lambda url:{'workflow_runs':[]})
        self.assertEqual(current['schedule_health']['state'], 'SCHEDULE_SILENT')
        current['expected_session']['operational_day'] = False
        monitor.add_schedule_health(current, 'mbalbo2023/Porota-trading',
                                    get=lambda url:{'workflow_runs':[]})
        self.assertFalse(current['schedule_health']['silence'])

    def test_com19031_main_workflow_has_last_1807_tick_and_date_aware_gate(self):
        workflow = (SOURCE.parents[1] / '.github/workflows/rc6-market-watch-readonly.yml').read_text()
        self.assertIn("cron: '7 21 * * 1-5'", workflow)
        self.assertIn('python3 scripts/rc6_market_watch_readonly.py workflow-time-gate', workflow)
        self.assertIn('NOTIFICATION_MODE: ${{ inputs.notification_mode }}', workflow)
        self.assertIn('SCHEDULE_CRON: ${{ github.event.schedule }}', workflow)

    def test_workflow_gate_uses_execution_clock_for_normal_runs_and_retries(self):
        cases = [
            ('2026-12-04T13:29:59Z', False), ('2026-12-04T13:30:00Z', True),
            ('2026-12-04T21:07:00Z', True), ('2026-12-04T21:14:59Z', True),
            ('2026-12-04T21:15:00Z', False), ('2026-12-04T21:27:43Z', False),
            ('2026-12-05T02:52:38Z', False), ('2026-12-05T15:00:00Z', False),
            ('2026-10-30T20:14:59Z', True), ('2026-10-30T20:15:00Z', False),
        ]
        for instant, permitted in cases:
            for event, mode, attempt in (('schedule', '', 1), ('schedule', '', 2),
                                         ('workflow_dispatch', 'normal', 1),
                                         ('workflow_dispatch', 'normal', 2)):
                with self.subTest(instant=instant, event=event, attempt=attempt):
                    gate = 'ACTIVE' if permitted else 'SKIP_OFF_HOURS'
                    self.check_workflow_gate(instant, event, mode, attempt, permitted, gate)

    def test_only_explicit_fresh_read_only_dispatch_can_diagnose_after_hours(self):
        instant = '2026-12-05T02:52:38Z'
        self.check_workflow_gate(instant, 'workflow_dispatch', 'read_only', 1,
                                 True, 'MANUAL_READ_ONLY_DIAGNOSTIC')
        self.check_workflow_gate(instant, 'workflow_dispatch', 'read_only', 2,
                                 False, 'SKIP_OFF_HOURS')
        self.check_workflow_gate(instant, 'schedule', 'read_only', 1, False, 'SKIP_OFF_HOURS')
        for event, mode in (('workflow_dispatch', ''), ('workflow_dispatch', 'unknown'),
                            ('push', 'read_only')):
            with self.subTest(event=event, mode=mode):
                self.check_workflow_gate('2026-12-04T15:00:00Z', event, mode, 1,
                                         False, 'SKIP_INVALID_CONTEXT')

    def test_negotiation_without_settlement_and_holiday_have_different_host_gates(self):
        for event, mode in (('schedule', ''), ('workflow_dispatch', 'normal')):
            with self.subTest(event=event):
                self.check_workflow_gate('2026-12-07T21:07:00Z', event, mode, 1,
                                         True, 'ACTIVE', 'LIMITED_T1_SOURCE_ONLY')
                self.check_workflow_gate('2026-12-08T15:00:00Z', event, mode, 1,
                                         False, 'SKIP_CLOSED_DAY', 'CLOSED')
                self.check_workflow_gate('2027-01-04T15:00:00Z', event, mode, 1,
                                         False, 'SKIP_CALENDAR_UNVERIFIED', 'NO_VERIFICADO')
        self.check_workflow_gate('2026-12-08T15:00:00Z', 'workflow_dispatch', 'read_only', 1,
                                 True, 'MANUAL_READ_ONLY_DIAGNOSTIC', 'CLOSED')

    def test_recheck_before_first_and_later_ssh_uses_the_current_clock(self):
        before = datetime.fromisoformat('2026-12-04T21:14:59Z')
        closed = datetime.fromisoformat('2026-12-04T21:15:00Z')
        for event, mode, attempt, first_permitted in (
                ('schedule', '', 1, False), ('schedule', '', 2, True),
                ('workflow_dispatch', 'normal', 1, True), ('workflow_dispatch', 'read_only', 2, False)):
            with self.subTest(event=event, attempt=attempt), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                Path('evidence').mkdir()
                env = {'GITHUB_EVENT_NAME': event, 'NOTIFICATION_MODE': mode,
                       'GITHUB_RUN_ATTEMPT': str(attempt), 'GITHUB_ENV': 'env', 'GITHUB_OUTPUT': 'output'}
                with patch.dict(os.environ, env), patch.object(monitor, 'now_utc', return_value=before) as clock, \
                     patch('rc6_market_watch_calendar.observation_day', return_value='REGULAR'), \
                     patch.object(os, 'execv', return_value=0) as transport, redirect_stdout(io.StringIO()):
                    monitor.main(['workflow-time-gate'])
                    self.assertEqual('active=1\n', Path('output').read_text())
                    if first_permitted:
                        self.assertEqual(0, monitor.main(['workflow-ssh', 'snapshot', '-i', 'fake-key']))
                        transport.assert_called_once_with('/usr/bin/ssh', ['ssh', '-i', 'fake-key'])
                    clock.return_value = closed
                    blocked = 'critical' if first_permitted else 'snapshot'
                    self.assertEqual(75, monitor.main(['workflow-ssh', blocked, '-i', 'private-arg']))
                    self.assertEqual(75, monitor.main(['workflow-ssh', 'delivery', '-i', 'private-arg']))
                    self.assertEqual(int(first_permitted), transport.call_count)
                receipt = json.loads(Path('evidence/host-window-closed.json').read_text())
                self.assertEqual(blocked, receipt['skipped_operation'])
                self.assertEqual('SKIP_OFF_HOURS', receipt['gate'])
                self.assertEqual(closed.isoformat(), receipt['observed_at_utc'])
                self.assertNotIn('private-arg', str(receipt))
                self.assertEqual('RC6_WATCH_HOST_WINDOW_CLOSED=1\n', Path('env').read_text())

    def test_fresh_manual_diagnostic_still_reaches_each_read_only_transport_after_close(self):
        env = {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'NOTIFICATION_MODE': 'read_only',
               'GITHUB_RUN_ATTEMPT': '1'}
        with chdir(self.root), patch.dict(os.environ, env), \
             patch.object(monitor, 'now_utc', return_value=datetime.fromisoformat('2026-12-04T21:15:00Z')), \
             patch('rc6_market_watch_calendar.observation_day', return_value='REGULAR'), \
             patch.object(os, 'execv', return_value=0) as transport:
            for operation in ('snapshot', 'critical', 'gateway', 'shadow', 'schedule-api', 'lifecycle', 'dashboard'):
                self.assertEqual(0, monitor.main(['workflow-ssh', operation, '-i', 'key']))
            self.assertEqual(7, transport.call_count)

    def test_workflow_guards_all_eight_transports_and_requires_a_snapshot_for_consumers(self):
        workflow = (SOURCE.parents[1] / '.github/workflows/rc6-market-watch-readonly.yml').read_text()
        steps = workflow.split('      - name: ')[1:]
        guarded = [step for step in steps if 'workflow-ssh ' in step]
        self.assertEqual(8, len(guarded))
        self.assertNotRegex(workflow, r'(?m)^\s*(?:/usr/bin/)?ssh\s')
        for source in (SOURCE, SOURCE.with_name('rc6_operator_dashboard_readonly.py')):
            for node in ast.parse(source.read_text()).body:
                if isinstance(node, ast.FunctionDef) and node.name == 'workflow_ssh':
                    continue
                self.assertFalse(any(isinstance(value, ast.Constant) and
                                     value.value in ('ssh', '/usr/bin/ssh') for value in ast.walk(node)),
                                 f'unguarded SSH call in {source.name}:{node.lineno}')
        for step in guarded:
            self.assertIn('evidence/host-window-closed.json', step)
            self.assertIn('timeout ', step)
        for name in ('Record genuine schedule', 'Read previous committed', 'Compare snapshots',
                     'Send transition', 'Fail checks'):
            step, = (step for step in steps if step.startswith(name))
            self.assertIn("if: steps.snapshot.outputs.available == '1'", step)
        capture, = (step for step in guarded if 'workflow-ssh snapshot ' in step)
        self.assertLess(capture.index('exit 0'), capture.index('transport-diagnostic'))
        self.assertLess(capture.index('transport-diagnostic'), capture.index('available=1'))
        delivery, = (step for step in guarded if 'workflow-ssh delivery ' in step)
        self.assertIn('DEFERRED_WATCH_WINDOW', delivery)
        upload, = (step for step in steps if step.startswith('Save immutable'))
        self.assertIn('evidence/host-window-closed.json', upload)

    def test_closing_while_workflow_runs_preserves_evidence_and_keeps_delivery_pending(self):
        workflow = (SOURCE.parents[1] / '.github/workflows/rc6-market-watch-readonly.yml').read_text()
        steps = workflow.split('      - name: ')[1:]
        evidence = self.root / 'evidence'
        evidence.mkdir()
        (self.root / 'scripts').symlink_to(SOURCE.parent, target_is_directory=True)
        env = dict(os.environ, DO_USER='test', DO_HOST='test.invalid', EXPECTED_SHA=SHA,
                   EXPECTED_TREE_SHA=SHA, GITHUB_OUTPUT=str(self.root / 'output'),
                   NOTIFICATION_MODE='normal')
        # Simulate only the transport refusing entry. Execute the actual downstream
        # Bash and Python transformations, with no SSH process or network access.
        prefix = """python3() {
            if [[ "${2:-}" == workflow-ssh ]]; then
                echo '{"gate":"SKIP_OFF_HOURS"}' > evidence/host-window-closed.json
                return 75
            fi
            command python3 "$@"
        }
        """
        def run_step(name):
            step, = (step for step in steps if step.startswith(name))
            body = textwrap.dedent(step.split('        run: |\n', 1)[1])
            subprocess.run(['bash', '-c', prefix + body], cwd=self.root, env=env,
                           check=True, capture_output=True, timeout=8)

        run_step('Collect bounded')
        self.assertEqual(['host-window-closed.json'], [p.name for p in evidence.iterdir()])
        self.assertFalse((self.root / 'output').exists())
        run_step('Classify recent critical')
        self.assertFalse((evidence / 'recent_critical.json').exists())
        decision = monitor.classify(monitor.transport_error())
        self.assertEqual('ALERT', decision['notification'])
        (evidence / 'decision.json').write_text(json.dumps(decision))
        run_step('Send transition')
        final = json.loads((evidence / 'decision.json').read_text())
        self.assertEqual('DEFERRED_WATCH_WINDOW', final['delivery_status'])
        self.assertEqual([], final['acknowledged_codes'])

    def check_workflow_gate(self, instant, event, mode, attempt, permitted, gate,
                            day_status='REGULAR'):
        output = self.root / 'actions-output'
        output.write_text('')
        cron = '7 21 * * 1-5' if event == 'schedule' else ''
        env = {'GITHUB_EVENT_NAME': event, 'GITHUB_RUN_ATTEMPT': str(attempt),
               'GITHUB_OUTPUT': str(output), 'NOTIFICATION_MODE': mode, 'SCHEDULE_CRON': cron}
        log = io.StringIO()
        with patch.dict(os.environ, env), redirect_stdout(log), \
             patch('rc6_market_watch_calendar.observation_day', return_value=day_status), \
             patch.object(monitor, 'now_utc', return_value=datetime.fromisoformat(instant)):
            self.assertEqual(0, monitor.main(['workflow-time-gate']))
        self.assertEqual(f'active={int(permitted)}\n', output.read_text())
        self.assertIn(f'MARKET_WATCH_TIME_GATE={gate}\n', log.getvalue())
        self.assertIn(f'event={event} run_attempt={attempt}', log.getvalue())
        self.assertIn(f'cron={cron!r}', log.getvalue())
        self.assertIn(f'observation_day={day_status}', log.getvalue())

    def test_late_mixed_observer_state_cannot_assert_spot_scope_failure(self):
        late = datetime(2026, 11, 2, 17, 30, tzinfo=monitor.ART)
        with patch.object(monitor, 'independent_session', return_value={
                'state':'CLOSED','scope':'BYMA_PAPER_SPOT','operational_day':True}), \
             patch.object(monitor, '_resources', return_value=self.resources), \
             patch.object(monitor, '_host_control_state', return_value={}):
            snapshot = monitor.probe(root=self.root, at=late, expected_sha=SHA,
                                     inspect=self.inspect)
        self.assertTrue(snapshot['late_source_observation_window'])
        self.assertEqual(snapshot['late_source_contract_scope'], 'EXACT_BYMA_T1_REFERENCE_ONLY')
        self.assertNotIn('OBSERVER_SESSION_DISAGREEMENT', self.codes(snapshot))
        self.assertIn('OBSERVER_LATE_SOURCE_SCOPE_UNVERIFIED', self.codes(snapshot, 'P2'))

    def test_limited_equity_source_does_not_open_paper_spot(self):
        at = datetime(2026, 12, 7, 17, 45, tzinfo=monitor.ART)
        session = {'state': 'CLOSED', 'operational_day': False,
                   'equity_t1_source_day': 'LIMITED_T1_SOURCE_ONLY'}
        with patch.object(monitor, 'independent_session', return_value=session), \
             patch.object(monitor, '_resources', return_value=self.resources), \
             patch.object(monitor, '_host_control_state', return_value={}):
            snapshot = monitor.probe(root=self.root, at=at, expected_sha=SHA, inspect=self.inspect)
        self.assertEqual('CLOSED', snapshot['expected_session']['state'])
        self.assertTrue(snapshot['late_source_observation_window'])
        self.assertTrue(monitor.schedule_watch_due_by_clock(at, expected_session=session))
        holiday = {'state': 'CLOSED', 'operational_day': False, 'equity_t1_source_day': 'CLOSED'}
        self.assertFalse(monitor.schedule_watch_due_by_clock(
            datetime(2026, 12, 8, 12, tzinfo=monitor.ART), expected_session=holiday))

    def test_host_diagnostic_uses_bounded_container_read_and_redacts_stderr(self):
        payload = {"schema": "rc6.shadow-readonly-diagnostic.v1", "read_only": True,
                   "stages": [{"stage": "RUNTIME_INPUT", "status": "OK"}],
                   "shadow_worker_process_count": 1,
                   "shadow_worker_processes": [{"state": "S", "wchan": "futex_wait_queue"}]}
        run = Mock(return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(payload), stderr="secret"))
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(run)):
            result = monitor.shadow_diagnostic_host()
            self.assertEqual(result["stages"], payload["stages"])
            self.assertEqual(result["shadow_worker_processes"], payload["shadow_worker_processes"])
        args, options = run.call_args
        self.assertEqual(args[:4], ("container", "exec", "1" * 64, "python"))
        self.assertEqual(options["timeout"], 9)
        compile(args[-1], "<container-diagnostic>", "exec")
        for snippet in ("EXPLAIN QUERY PLAN", "NOT INDEXED", 'result["query_stages"]',
                        'observation_limit=3001', 'result["observation_source_limit_with_sentinel"]',
                        'b"--dynamic-shadow-worker" not in argv',
                        'result["shadow_worker_process_count"]',
                        'c.set_progress_handler(expired,1000)', 'NOT_RUN_STAGE_ONLY'):
            self.assertIn(snippet, args[-1])
        self.assertNotIn('read_runtime(db,as_of=at', args[-1])
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(
                Mock(side_effect=subprocess.TimeoutExpired(cmd="docker", timeout=9, stderr="secret")))):
            failure = monitor.shadow_diagnostic_host()
        self.assertEqual(failure["status"], "CONTAINER_PROBE_TIMEOUT")
        self.assertNotIn("secret", json.dumps(failure))

    def test_host_state_survives_optional_container_diagnostic_timeout(self):
        def read(command, **kwargs):
            if command[:2] == ["systemctl", "is-active"]:
                status = "inactive" if command[-1] == "porota-functional-health-rc6.timer" else "active"
                return subprocess.CompletedProcess(command, 0, stdout=status + "\n", stderr="secret")
            if command[:2] == ['systemctl','show']:
                return subprocess.CompletedProcess(command,0,stdout='Result=success\nExecMainStatus=0\nEnv=secret\n',stderr='secret')
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({
                "Status": "running", "StartedAt": "2026-10-14T15:30:00Z",
                "ExitCode": 0, "OOMKilled": False, "Env": "secret"}), stderr="secret")
        context = self.rootless_context()
        context.items = {"observer": {"State": {
            "Status": "running", "StartedAt": "2026-10-14T15:30:00Z",
            "ExitCode": 0, "OOMKilled": False, "Env": "secret"}}}
        with patch.object(monitor.subprocess, "run", side_effect=read), patch.object(
                monitor, "_rootless_context", return_value=context):
            result = monitor._host_control_state()
        self.assertEqual(result["legacy_health_timer"], "inactive")
        self.assertEqual(result["fast_health_timer"], "active")
        self.assertEqual(result['schedule_silence_timer'],'active')
        self.assertEqual(result['schedule_silence_service'],{'Result':'success','ExecMainStatus':'0'})
        self.assertEqual(result["observer_container"]["Status"], "running")
        self.assertNotIn("secret", json.dumps(result))

    def test_manual_public_schedule_api_probe_is_bounded_and_redacted(self):
        payload = {"status": "API_OK", "total_count": 0,
                   "latest_event": None, "latest_path": None}
        call = Mock(return_value=subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(payload), stderr="secret"))
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(call)):
            result = monitor.schedule_api_host()
        self.assertEqual(result["total_count"], 0)
        self.assertTrue(result["read_only"])
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(call.call_args.kwargs["timeout"], 7)
        self.assertIn("event=schedule", call.call_args.args[-1])

    def test_manual_lifecycle_events_report_only_action_clock_and_exit(self):
        rows = [
            {"Action": "kill", "time": 1791990000,
             "Actor": {"Attributes": {"signal": "15", "env": "secret"}}},
            {"Action": "die", "time": 1791990001,
             "Actor": {"Attributes": {"exitCode": "1", "token": "secret"}}},
            {"Action": "start", "time": 1791990002},
        ]
        output = "\n".join(map(json.dumps, rows))
        events = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr="secret"))
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(events)), patch.object(
                monitor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0,
                    stdout="Traceback (most recent call last):\n", stderr="ValueError: secret")) as call:
            result = monitor.observer_lifecycle_host()
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["events"], [
            {"action": "kill", "epoch_seconds": 1791990000, "signal": 15},
            {"action": "die", "epoch_seconds": 1791990001, "exit_code": 1},
            {"action": "start", "epoch_seconds": 1791990002}])
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(result["proximate_log"]["exception_classes"], ["ValueError"])
        self.assertEqual(result["proximate_log"]["traceback_count"], 1)
        self.assertEqual(events.call_args.kwargs["timeout"], 6)
        self.assertEqual(events.call_args.args[:2], ("events", "--since"))
        self.assertIn("container=" + "1" * 64, events.call_args.args)
        self.assertEqual(call.call_args.kwargs["timeout"], 5)
        self.assertEqual(call.call_args.args[0][:4], ["/usr/bin/docker", "--host",
            "unix:///run/user/1000/porota-rc6-docker.sock", "logs"])
        self.assertEqual(call.call_args.args[0][-1], "1" * 64)

    def test_sqlite_exit_reason_is_categorical_and_redacted(self):
        event = json.dumps({"Action": "die", "time": 1791998273,
                            "Actor": {"Attributes": {"exitCode": "1"}}})
        secret = ('Traceback (most recent call last):\n'
                  '  File "/app/bf_production_paper_observer.py", line 1859, in run\n'
                  'sqlite3.OperationalError: database is locked; credential=secret')
        events = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=event, stderr=""))
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context(events)), patch.object(
                monitor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr=secret)):
            result = monitor.observer_lifecycle_host()
        self.assertEqual(result["proximate_log"]["sqlite_hints"],
                         ["SQLITE_BUSY_LOCKED"])
        self.assertEqual(result["proximate_log"]["tracebacks"], [{
            "exception_class": "sqlite3.OperationalError",
            "last_app_frame": {"module": "bf_production_paper_observer.py",
                               "line": 1859, "function": "run"}}])
        self.assertNotIn("secret", json.dumps(result))

    def test_recent_critical_signatures_are_bounded_and_redacted(self):
        log = ('Traceback (most recent call last):\n'
               '  File "/app/rc6_shadow_runtime/worker.py", line 91, in run\n'
               'sqlite3.OperationalError: database is locked; token=secret\n'
               'REAL_ORDER_CAPABILITY=ENABLED token=secret\n')
        responses = [subprocess.CompletedProcess([], 0, stdout="", stderr=log),
                     subprocess.CompletedProcess([], 0, stdout="healthy", stderr="")]
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context()), patch.object(
                monitor.subprocess, "run", side_effect=responses) as call:
            result = monitor.recent_critical_host()
        observer = result["containers"]["observer"]
        self.assertEqual(observer["traceback_count"], 1)
        self.assertEqual(observer["tracebacks"], [{
            "exception_class": "sqlite3.OperationalError",
            "last_app_frame": {"module": "worker.py", "line": 91, "function": "run"},
            "sqlite_hint": "SQLITE_BUSY_LOCKED", "observed_utc": None}])
        self.assertEqual(observer["capability_signature_count"], 1)
        self.assertEqual(result["containers"]["dashboard"]["traceback_count"], 0)
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(call.call_count, 2)
        for entry in call.call_args_list:
            self.assertEqual(entry.kwargs["timeout"], 6)
            self.assertEqual(entry.args[0][:7],
                             ["/usr/bin/docker", "--host", "unix:///run/user/1000/porota-rc6-docker.sock",
                              "logs", "--timestamps", "--since", "30m"])

    def test_recent_critical_timing_identifies_current_errors(self):
        log = ('2026-10-14T18:20:02.123456789Z Traceback (most recent call last):\n'
               '2026-10-14T18:20:02.123456789Z sqlite3.OperationalError: database is locked\n'
               '2026-10-14T18:10:02.123456789Z ValueError: secret\n')
        with patch.object(monitor, "now_utc", return_value=datetime(
                2026, 10, 14, 18, 22, tzinfo=timezone.utc)), patch.object(
                monitor, "_rootless_context", return_value=self.rootless_context()), patch.object(
                monitor.subprocess, "run", side_effect=[
                    subprocess.CompletedProcess([], 0, stdout="", stderr=log),
                    subprocess.CompletedProcess([], 0, stdout="", stderr="")]):
            result = monitor.recent_critical_host()
        current = result["containers"]["observer"]
        self.assertEqual(current["exception_lines_last_5m"], 1)
        self.assertEqual(current["tracebacks"][0]["observed_utc"],
                         "2026-10-14T18:20:02Z")
        self.assertNotIn("secret", json.dumps(result))

    def test_recent_critical_unavailable_does_not_export_stderr(self):
        with patch.object(monitor, "_rootless_context", return_value=self.rootless_context()), patch.object(
                monitor.subprocess, "run", side_effect=[
                subprocess.TimeoutExpired(["docker"], 6, stderr="secret"),
                subprocess.CompletedProcess([], 1, stdout="", stderr="secret")]):
            result = monitor.recent_critical_host()
        self.assertEqual([item["status"] for item in result["containers"].values()],
                         ["UNAVAILABLE", "UNAVAILABLE"])
        self.assertNotIn("secret", json.dumps(result))



class A363ScalpingSanitizedErrors(unittest.TestCase):
    """No trading DB, network, secrets or real market input in these tests."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE paper_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, event_at TEXT, event_type TEXT,
            detail TEXT)""")

    def tearDown(self):
        self.db.close()

    def add_event(self, kind, detail, at="2026-11-02T15:30:00+00:00"):
        self.db.execute(
            "INSERT INTO paper_events(event_at,event_type,detail) VALUES (?,?,?)",
            (at, kind, detail))

    def test_extract_code_and_utc_without_exporting_identity(self):
        self.add_event("INTRADAY_SCALPING_ERROR",
                       'GGAL: PPI_HTTP_403;shadow_identity=["GGAL","ACCIONES","BYMA","ARS","A-24HS"]')
        result = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("PPI_HTTP_403", result["events"][0]["code"])
        self.assertEqual("2026-11-02T15:30:00+00:00", result["events"][0]["event_at_utc"])
        self.assertEqual("EVIDENCE_ONLY_NO_GO", result["status"])
        self.assertNotIn("GGAL", json.dumps(result))
        self.assertNotIn("ARS", json.dumps(result))

    def test_malformed_or_confidential_detail_never_leaves(self):
        self.add_event("INTRADAY_SCALPING_ERROR",
                       'TICKER: token=secret-provider-response;shadow_identity=["SECRET"]')
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("NO_VERIFICADO", r["events"][0]["code"])
        self.assertNotIn("secret", json.dumps(r).lower())
        self.assertNotIn("TICKER", json.dumps(r))

    def test_a366_phase_forward_compatible_with_a365(self):
        self.add_event("INTRADAY_SCALPING_ERROR",
            'GGAL: PPI_VALUEERROR;phase=NORMALIZE;shadow_identity=["GGAL","ACCIONES","BYMA","ARS","A-24HS"]')
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("PPI_VALUEERROR", r["events"][0]["code"])
        self.assertEqual("NORMALIZE", r["events"][0]["phase"])
        self.assertNotIn("GGAL", json.dumps(r))
        self.assertNotIn("ARS", json.dumps(r))

    def test_a366_legacy_error_retains_code_with_unknown_phase(self):
        self.add_event("INTRADAY_SCALPING_ERROR",
            'OLD_SYM: PPI_VALUEERROR;shadow_identity=["OLD_SYM","ACCIONES","BYMA","ARS","A-24HS"]')
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("PPI_VALUEERROR", r["events"][0]["code"])
        self.assertEqual("NO_VERIFICADO", r["events"][0]["phase"])
        self.assertNotIn("OLD_SYM", json.dumps(r))

    def test_a366_malformed_phase_never_exports_secret(self):
        self.add_event("INTRADAY_SCALPING_ERROR",
            'GGAL: PPI_VALUEERROR;phase=AUTHORIZATION_SECRET;shadow_identity=["GGAL"]')
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("NO_VERIFICADO", r["events"][0]["phase"])
        self.assertNotIn("AUTHORIZATION_SECRET", json.dumps(r))

    def test_clock_rollback_code_not_ticker(self):
        self.add_event("INTRADAY_SCALPING_CLOCK_ROLLBACK", "CUSTOMER_ACCOUNT_NUMBER")
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("INTRADAY_SCALPING_CLOCK_ROLLBACK", r["events"][0]["code"])
        self.assertNotIn("CUSTOMER", json.dumps(r))

    def test_nonmatching_event_not_counted_as_no_failures(self):
        self.add_event("SOME_OTHER_EVENT", "PPI_HTTP_403")
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual("NO_VERIFICADO", r["status"])
        self.assertEqual([], r["events"])

    def test_tail_and_output_budget(self):
        for i in range(5005):
            self.add_event("OTHER", "token=SECRET")
        self.add_event("INTRADAY_SCALPING_ERROR",
                       'GGAL: PPI_TIMEOUTERROR;shadow_identity=["GGAL"]')
        r = monitor._scalping_recent_error_codes(self.db, {"paper_events"})
        self.assertEqual(1, len(r["events"]))
        self.assertEqual("PPI_TIMEOUTERROR", r["events"][0]["code"])

    def test_missing_table_or_query_failure_fail_closed(self):
        self.assertEqual("PAPER_EVENTS_TABLE_ABSENT",
                         monitor._scalping_recent_error_codes(self.db, set())["reason"])
        self.db.execute("DROP TABLE paper_events")
        self.assertEqual("ERROR_EVENT_READ_UNAVAILABLE",
                         monitor._scalping_recent_error_codes(self.db, {"paper_events"})["reason"])



class A367CalendarSubprocessRegression(unittest.TestCase):
    """Execute the real embedded Python -c probe against synthetic modules.

    Before A367 its top-level unexpected indentation caused IndentationError
    and all real host market sessions were classified UNKNOWN.
    """

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="a367-calendar-")
        self.addCleanup(self.directory.cleanup)
        self.fixture_root = Path(self.directory.name)
        (self.fixture_root / "ak_byma_calendar.py").write_text(
            'from datetime import date\n'
            'CALENDARIO_ACTUALIZADO_EL = date(2026,10,14)\n'
            'ANIOS_AUDITADOS = frozenset({2026})\n'
            'FUENTE_OFICIAL = "SYNTHETIC_CALENDAR_ONLY"\n'
            'def es_dia_habil_operativo(day):\n'
            '    return day.weekday() < 5 and day not in (date(2026,11,6), date(2026,12,7))\n',
            encoding="utf-8")
        (self.fixture_root / "co_market_sessions_hf6.py").write_text(
            'from datetime import time\n'
            'from zoneinfo import ZoneInfo\n'
            'TZ = ZoneInfo("America/Argentina/Buenos_Aires")\n'
            'BYMA_PAPER_SPOT_OPEN = time(10,30)\n'
            'BYMA_PAPER_SPOT_CLOSE = time(17,0)\n',
            encoding="utf-8")

    def session_at(self, instant):
        return monitor.independent_session(
            datetime.fromisoformat(instant), root=self.fixture_root)

    def test_monday_20261102_open_is_not_indentation_unknown(self):
        result = self.session_at("2026-11-02T14:05:00-03:00")
        self.assertEqual("OPEN", result["state"])
        self.assertIs(result["operational_day"], True)
        self.assertEqual("BYMA_PAPER_SPOT", result["scope"])
        self.assertEqual("2026-10-14", result["audited_at"])

    def test_operational_day_before_and_after_spot_gate_is_closed(self):
        for instant in ("2026-11-02T10:20:00-03:00",
                        "2026-11-02T17:30:00-03:00"):
            self.assertEqual("CLOSED", self.session_at(instant)["state"])

    def test_deployed_source_clock_is_read_separately_from_the_paper_calendar(self):
        (self.fixture_root / 'ak_byma_t1_source_clock.py').write_text(
            'def estado_negociacion_fuente_byma(day, *, market, family, settlement):\n'
            '    assert (market, family, settlement) == ("BYMA", "ACCIONES", "T+1")\n'
            '    return "LIMITED_T1_SOURCE_ONLY"\n', encoding='utf-8')
        result = self.session_at("2026-12-07T17:45:00-03:00")
        self.assertEqual("CLOSED", result["state"])
        self.assertFalse(result["operational_day"])
        self.assertEqual("LIMITED_T1_SOURCE_ONLY", result["equity_t1_source_day"])

    def test_weekend_and_holiday_fixture_are_closed(self):
        self.assertEqual("CLOSED", self.session_at(
            "2026-11-01T14:05:00-03:00")["state"])
        self.assertEqual("CLOSED", self.session_at(
            "2026-11-06T14:05:00-03:00")["state"])

    def test_unaudited_year_remains_unknown_and_fail_closed(self):
        result = self.session_at("2027-01-04T14:05:00-03:00")
        self.assertEqual("UNKNOWN", result["state"])
        self.assertIsNone(result["operational_day"])

    def test_remote_observation_review_tracks_runner_pin_and_rejects_stale_drift(self):
        import rc6_market_watch_calendar as runner
        self.assertEqual(monitor.OBSERVATION_CALENDAR_BLOB, runner.CALENDAR_GIT_BLOB)
        self.assertEqual(monitor.OBSERVATION_REVIEWED_ON, runner.OBSERVATION_REVIEWED_ON)
        calendar = self.fixture_root / "ak_byma_calendar.py"
        raw = calendar.read_bytes().replace(b"SYNTHETIC_CALENDAR_ONLY",
                                           runner.BYMA_OFFICIAL_CALENDAR_SOURCE.encode())
        calendar.write_bytes(raw)
        pin = hashlib.sha1(b"blob " + str(len(raw)).encode() + bytes(1) + raw).hexdigest()
        instant = "2026-12-15T12:23:00-03:00"
        self.assertEqual(self.session_at(instant)["state"], "UNKNOWN")
        with patch.object(monitor, "OBSERVATION_CALENDAR_BLOB", pin):
            result = self.session_at(instant)
            self.assertEqual(result["state"], "OPEN")
            self.assertEqual(result["audited_at"], "2026-12-05")
            self.assertEqual(result["product_audited_at"], "2026-10-14")
            self.assertEqual(self.session_at("2026-12-15T17:00:00-03:00")["state"], "CLOSED")
            self.assertEqual(self.session_at("2026-12-07T14:05:00-03:00")["state"], "CLOSED")
            self.assertEqual(self.session_at("2027-01-04T14:05:00-03:00")["state"], "UNKNOWN")
            calendar.write_bytes(raw + b"\n")
            self.assertEqual(self.session_at(instant)["state"], "UNKNOWN")



class PerformanceEvidencePeriodContracts(unittest.TestCase):
    """Only indexed, bounded reads from the dedicated performance evidence DB."""

    CURRENT_SOURCE_SHA = "21b6d6b3882a35f1f5ad0469df739c5b0d6d2f76"
    CANDIDATE_SOURCE_SHA = "494116c1200b1c2914369d1e0ffd186c1906d781"
    DEPLOYED_P0_SOURCE_SHA = "b3cbe57a5b4b82016a65a0e253b251abbb84a04c"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / monitor.DB_REL
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.performance = Path(str(self.path) + ".performance.sqlite")

    def events(self, *rows):
        with sqlite3.connect(self.performance) as db:
            db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, payload_json TEXT NOT NULL)")
            db.executemany("INSERT INTO events VALUES(?,?,?)",
                           [(i, at, "PRIVATE_ACCOUNT_VALUE") for i, at in rows])

    def segmented_events(self):
        self.events((1, "2026-10-01T12:00:00Z"))
        active = Path(str(self.performance) + ".segment.000001.sqlite")
        with sqlite3.connect(active) as db:
            db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL)")
            db.execute("INSERT INTO events VALUES(1,'2026-11-17T13:00:00+00:00')")
        manifest = Path(str(self.performance) + ".segments.json")
        manifest.write_text(json.dumps({
            "schema": "rc6.performance-segments.v1",
            "segments": [self.performance.name, active.name],
            "active": active.name,
        }))
        return active, manifest

    def test_segment_capacity_compares_active_shard_not_historical_sum(self):
        active, _ = self.segmented_events()
        with sqlite3.connect(self.performance) as db:
            db.execute("INSERT INTO events VALUES(2,?,?)",
                       ("2026-10-02T12:00:00Z", "X" * 100000))
        limit = active.stat().st_size + 4096
        self.assertGreater(self.performance.stat().st_size, limit)
        result = monitor.performance_evidence_capacity_stat(self.root, default_limit=limit)
        self.assertEqual(result["state"], "BELOW_DEFAULT_LIMIT_NOT_HEALTH")
        self.assertEqual(result["evidence_segments"], 2)
        self.assertEqual(result["active_evidence_bytes"], active.stat().st_size)
        self.assertEqual(result["evidence_total_bytes"], active.stat().st_size)
        self.assertGreater(result["all_segments_evidence_bytes"], limit)
        self.assertEqual(result["evidence_total_bytes"],
                         sum(result["evidence_by_component_bytes"].values()))
        self.assertEqual(result["evidence_by_component_bytes"]["db"], active.stat().st_size)
        self.assertEqual(result["recorded_period"]["status"], "OBSERVED")
        self.assertEqual(result["recorded_period"]["first_recorded_at"],
                         "2026-10-01T12:00:00+00:00")
        self.assertEqual(result["recorded_period"]["last_recorded_at"],
                         "2026-11-17T13:00:00+00:00")
        self.assertEqual(result["recorded_period"]["ordering"],
                         "SEGMENT_MANIFEST_AND_EVENT_ID_PRIMARY_KEY")

    def test_invalid_missing_or_symlinked_segment_manifest_fails_closed(self):
        active, manifest = self.segmented_events()
        invalid = {"schema": "rc6.performance-segments.v1",
                   "segments": [self.performance.name, "../PRIVATE.db"],
                   "active": "../PRIVATE.db"}
        manifest.write_text(json.dumps(invalid))
        result = monitor.performance_evidence_capacity_stat(self.root, default_limit=100000)
        self.assertEqual(result["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")
        self.assertEqual(result["recorded_period"]["status"], "NO_VERIFICADO")
        self.assertIsNone(result["evidence_total_bytes"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        manifest.write_text(json.dumps({"schema": "rc6.performance-segments.v1",
                                        "segments": [self.performance.name, active.name],
                                        "active": active.name}))
        active.unlink()
        missing = monitor.performance_evidence_capacity_stat(self.root, default_limit=100000)
        self.assertEqual(missing["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")
        active.symlink_to(self.performance)
        unsafe = monitor.performance_evidence_capacity_stat(self.root, default_limit=100000)
        self.assertEqual(unsafe["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")

    def test_bounded_deeply_nested_manifest_is_rejected_without_exception(self):
        _, manifest = self.segmented_events()
        manifest.write_text("[" * 2048 + "0" + "]" * 2048)
        result = monitor.performance_evidence_capacity_stat(self.root, default_limit=100000)
        self.assertEqual(result["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")
        self.assertIsNone(result["evidence_total_bytes"])

    def test_manifest_parser_recursion_error_is_always_fail_closed(self):
        self.segmented_events()
        with patch.object(monitor.json, "loads",
                          side_effect=RecursionError("PRIVATE_DEEPLY_NESTED_JSON")):
            result = monitor.performance_evidence_capacity_stat(
                self.root, default_limit=100000)
        self.assertEqual(result["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")
        self.assertIsNone(result["evidence_total_bytes"])
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_segmented_hot_wal_is_not_opened_or_reported_stale(self):
        active, manifest = self.segmented_events()
        writer = sqlite3.connect(active)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO events VALUES(2,'2026-11-17T15:00:00Z')")
            writer.commit()
            paths = [self.performance, active, manifest,
                     Path(str(active) + "-wal"), Path(str(active) + "-shm")]
            self.assertTrue(all(p.is_file() for p in paths))
            before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths]
            result = monitor.performance_evidence_capacity_stat(
                self.root, default_limit=256 * 1024**2)
            after = [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths]
            self.assertEqual(before, after)
            self.assertEqual(result["recorded_period"]["status"], "NO_VERIFICADO")
            self.assertEqual(result["recorded_period"]["reason"],
                             "WAL_ACTIVE_OR_PRESENT")
            self.assertIsNone(result["recorded_period"]["last_recorded_at"])
            self.assertNotIn("2026-11-17T13:00:00", json.dumps(result["recorded_period"]))
        finally:
            writer.close()

    def test_zero_length_wal_sidecar_still_prevents_immutable_sqlite_open(self):
        active, _ = self.segmented_events()
        Path(str(active) + "-wal").touch()
        with patch.object(monitor.sqlite3, "connect",
                          side_effect=AssertionError("HOT_SQLITE_OPEN_FORBIDDEN")):
            result = monitor.performance_evidence_capacity_stat(
                self.root, default_limit=256 * 1024**2)
        self.assertEqual(result["recorded_period"]["status"], "NO_VERIFICADO")
        self.assertEqual(result["recorded_period"]["reason"], "WAL_ACTIVE_OR_PRESENT")

    def test_manifest_change_during_boundary_probe_discards_all_capacity_claims(self):
        active, manifest = self.segmented_events()
        real_probe = monitor._performance_recorded_period

        def concurrent_manifest_change(path):
            result = real_probe(path)
            if path == active:
                manifest.write_text("INVALID_AFTER_SEGMENT_SNAPSHOT")
            return result

        with patch.object(monitor, "_performance_recorded_period",
                          side_effect=concurrent_manifest_change):
            result = monitor.performance_evidence_capacity_stat(
                self.root, default_limit=256 * 1024**2)
        self.assertEqual(result["state"], "NO_VERIFICADO_SEGMENT_MANIFEST")
        self.assertIsNone(result["evidence_total_bytes"])
        self.assertEqual(result["recorded_period"]["status"], "NO_VERIFICADO")

    def test_unknown_runtime_sha_never_claims_segment_capacity_limit(self):
        active, _ = self.segmented_events()
        result = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha="f" * 40)
        self.assertEqual(result["state"], "NO_VERIFICADO_CAPACITY_LIMIT")
        self.assertIsNone(result["default_capacity_bytes"])
        self.assertEqual(result["active_evidence_bytes"], active.stat().st_size)

    def test_deployed_p0_source_uses_verified_capacity_not_unknown_limit(self):
        # The deployed source and the previously audited 256 MiB source share
        # the exact rc6_performance/capture.py Git blob, so the bound is known.
        self.events((1, "2026-11-18T21:00:00Z"))
        result = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.DEPLOYED_P0_SOURCE_SHA)
        self.assertEqual(result["default_capacity_bytes"], 256 * 1024**2)
        self.assertEqual(result["capacity_limit_source"], "EXACT_RUNTIME_SOURCE_SHA")
        self.assertEqual(result["state"], "BELOW_DEFAULT_LIMIT_NOT_HEALTH")
        self.assertEqual(result["recorded_period"]["status"], "OBSERVED")

    def test_empty_files_are_explicit_not_evidence_of_fresh_reporting(self):
        stat_result = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        self.assertEqual(stat_result["state"], "NO_EVIDENCE_FILES")
        self.assertEqual(stat_result["default_capacity_bytes"], 128 * 1024**2)
        self.assertEqual(stat_result["capacity_limit_source"], "EXACT_RUNTIME_SOURCE_SHA")
        self.assertEqual(stat_result["recorded_period"]["status"], "NO_EVIDENCE_FILES")
        self.assertFalse(self.performance.exists())

    def test_first_and_last_recorded_at_by_index_without_leaking_payload(self):
        self.events((7, "2026-10-01T12:00:00Z"), (19, "2026-11-16T17:00:00+00:00"),
                    (11, "2026-10-20T14:00:00Z"))
        before = self.performance.stat().st_size
        result = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        period = result["recorded_period"]
        self.assertEqual(period["status"], "OBSERVED")
        self.assertEqual(period["first_recorded_at"], "2026-10-01T12:00:00+00:00")
        self.assertEqual(period["last_recorded_at"], "2026-11-16T17:00:00+00:00")
        self.assertEqual(period["ordering"], "EVENT_ID_PRIMARY_KEY")
        self.assertEqual(result["default_capacity_bytes"], 128 * 1024**2)
        self.assertEqual(self.performance.stat().st_size, before)
        self.assertFalse(Path(str(self.performance)+"-wal").exists())
        self.assertFalse(Path(str(self.performance)+"-shm").exists())
        self.assertNotIn("PRIVATE_ACCOUNT_VALUE", json.dumps(result))

    def test_planned_256_mib_is_only_source_bound_and_never_applied_to_current(self):
        self.events((1, "2026-10-01T12:00:00Z"))
        current = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        future = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CANDIDATE_SOURCE_SHA)
        unknown = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha="e"*40)
        self.assertEqual(current["default_capacity_bytes"], 128 * 1024**2)
        self.assertEqual(future["default_capacity_bytes"], 256 * 1024**2)
        self.assertEqual(future["capacity_limit_source"], "EXACT_RUNTIME_SOURCE_SHA")
        self.assertIsNone(unknown["default_capacity_bytes"])
        self.assertEqual(unknown["state"], "NO_VERIFICADO_CAPACITY_LIMIT")
        self.assertEqual(unknown["recorded_period"]["status"], "OBSERVED")

    def test_invalid_timestamp_or_unavailable_schema_is_no_verificado(self):
        self.events((1, "PRIVATE_INVALID_TIMESTAMP"), (2, "2026-11-16T17:00:00Z"))
        invalid = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        self.assertEqual(invalid["recorded_period"]["status"], "NO_VERIFICADO")
        self.assertNotIn("PRIVATE_INVALID_TIMESTAMP", json.dumps(invalid))
        with sqlite3.connect(self.performance) as db:
            db.execute("DROP TABLE events")
        missing = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        self.assertEqual(missing["recorded_period"]["status"], "NO_VERIFICADO")
        self.assertEqual(missing["recorded_period"]["reason"], "SQLITE_READ_OR_SCHEMA_UNAVAILABLE")

    def test_legacy_unsafe_file_classification_is_preserved_without_manifest(self):
        self.events((1, "2026-11-16T17:00:00Z"))
        outside = self.root / "PRIVATE_OUTSIDE_FILE"
        outside.write_text("NEVER_READ")
        Path(str(self.performance) + "-wal").symlink_to(outside)
        result = monitor.performance_evidence_capacity_stat(
            self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        self.assertEqual(result["state"], "NO_VERIFICADO_UNSAFE_FILE_TYPE")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_live_wal_sidecars_are_never_opened_or_rewritten(self):
        self.events((1, "2026-11-15T17:00:00Z"))
        writer = sqlite3.connect(self.performance)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("INSERT INTO events VALUES(?,?,?)",
                           (2, "2026-11-16T17:00:00Z", "PRIVATE_WAL_PAYLOAD"))
            writer.commit()
            sidecars = [Path(str(self.performance)+"-wal"), Path(str(self.performance)+"-shm")]
            self.assertTrue(all(p.is_file() and p.stat().st_size > 0 for p in sidecars))
            before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.performance, *sidecars)]
            outcome = monitor.performance_evidence_capacity_stat(
                self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
            after = [(p.stat().st_mtime_ns, p.read_bytes()) for p in (self.performance, *sidecars)]
            self.assertEqual(before, after)
            self.assertEqual(outcome["recorded_period"]["status"], "NO_VERIFICADO")
            self.assertEqual(outcome["recorded_period"]["reason"], "WAL_ACTIVE_OR_PRESENT")
            self.assertNotIn("PRIVATE_WAL_PAYLOAD", json.dumps(outcome))
        finally:
            writer.close()

    def test_unavailable_database_read_does_not_emit_exception_body(self):
        self.events((1, "2026-11-16T17:00:00Z"))
        with patch.object(monitor.sqlite3, "connect",
                          side_effect=sqlite3.OperationalError("PRIVATE_CONNECTION_ERROR")):
            outcome = monitor.performance_evidence_capacity_stat(
                self.root, runtime_source_sha=self.CURRENT_SOURCE_SHA)
        self.assertEqual(outcome["recorded_period"]["status"], "NO_VERIFICADO")
        self.assertNotIn("PRIVATE_CONNECTION_ERROR", json.dumps(outcome))


class A372PerformanceWorkerLogClassification(unittest.TestCase):
    """Only synthetic logs; non-sensitive labels and stable temporal budget."""

    def test_status_code_capacity_reached_is_preserved(self):
        line = "2026-10-14T13:59:00Z WARNING PERFORMANCE_CAPTURE:EVIDENCE_CAPACITY_REACHED user=secret"
        result = monitor._performance_log_signatures(line, at=NOW)
        self.assertEqual("DIAGNOSTIC_OBSERVED_NO_GO", result["status"])
        self.assertEqual("CAPTURE_EVIDENCE_CAPACITY_REACHED", result["observations"][0]["code"])
        self.assertNotIn("secret", json.dumps(result))

    def test_generic_exception_redacted_without_inventing_cause(self):
        line = "2026-10-14T13:59:00Z WARNING PERFORMANCE_CAPTURE_UNVERIFIED:OperationalError ticker=GGAL token=secret"
        result = monitor._performance_log_signatures(line, at=NOW)
        self.assertEqual("ERROR_OperationalError", result["observations"][0]["code"])
        self.assertNotIn("GGAL", json.dumps(result))
        self.assertNotIn("secret", json.dumps(result))

    def test_unknown_error_class_is_not_echoed(self):
        line = "2026-10-14T13:59:00Z WARNING PERFORMANCE_CAPTURE_UNVERIFIED:CustomerTokenXYZ"
        result = monitor._performance_log_signatures(line, at=NOW)
        self.assertEqual("ERROR_UNCLASSIFIED_CLASS", result["observations"][0]["code"])
        self.assertNotIn("CustomerTokenXYZ", json.dumps(result))

    def test_empty_or_unrelated_logs_are_not_green(self):
        result = monitor._performance_log_signatures("2026-10-14T13:59:00Z unrelated", at=NOW)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual([], result["observations"])

    def test_outside_window_does_not_count(self):
        lines = ("2026-10-14T13:00:00Z WARNING PERFORMANCE_CAPTURE:EVIDENCE_CAPACITY_REACHED\n"
                 "2026-10-14T14:01:00Z WARNING PERFORMANCE_CAPTURE_UNVERIFIED:ValueError")
        result = monitor._performance_log_signatures(lines, at=NOW)
        self.assertEqual("NO_VERIFICADO", result["status"])

    def test_response_budget_and_max_events(self):
        line = "2026-10-14T13:59:00Z WARNING PERFORMANCE_CAPTURE:EVIDENCE_CAPACITY_REACHED"
        many = "\n".join([line] * 24)
        result = monitor._performance_log_signatures(many, at=NOW)
        self.assertTrue(result["possibly_truncated"])
        self.assertEqual(12, len(result["observations"]))
        blocked = monitor._performance_log_signatures("x" * 262145, at=NOW)
        self.assertEqual("LOG_BUDGET_EXCEEDED", blocked["reason"])



if __name__ == "__main__":
    unittest.main()


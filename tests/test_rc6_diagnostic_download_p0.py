"""Regression: existing authenticated diagnostic ZIP stays bounded and read-only."""
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import bc_dashboard_v163 as legacy
from rc6_trader_dashboard import datasets
from rc6_secret_redaction import obfuscate_secret, redact_diagnostic_text


def _publish(root, path):
    st = path.stat()
    (root / "runtime_log_export_status.json").write_text(json.dumps({
        "state": "OK", "files": [{"file": path.name, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns}]
    }), encoding="utf-8")


class DiagnosticZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.db = self.root / "observer.db"
        self.history = self.root / "historical.db"
        with sqlite3.connect(self.db) as con:
            con.execute("CREATE TABLE observer_state(id INTEGER, mode TEXT, heartbeat_at TEXT, real_orders_sent INTEGER, detail TEXT)")
            con.execute("INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', ?, 0, 'SYNTHETIC_RAW_DB_DETAIL')",
                        (datetime.now(timezone.utc).isoformat(),))
        self.before = hashlib.sha256(self.db.read_bytes()).hexdigest()
        self.presence = self.root / "presence.json"
        self.presence.write_text('{"schema":1,"configured":{"DASHBOARD_ACCESS_TOKEN":true}}')
        self.patches = [
            patch.dict(os.environ, {"POROTA_SHARED_LOG_DIR": str(self.logs),
                                   "HIST_DB_PATH": str(self.history),
                                   "DASHBOARD_ACCESS_TOKEN": "synthetic-credential-value",
                                   "SYNTHETIC_AUTH_TOKEN": "fixture-line-one\nfixture-line-two"}),
            patch.object(legacy.runtime_status, "CONFIG_PRESENCE_PATH", str(self.presence)),
            patch.object(legacy, "_installed", False),
            patch.object(legacy, "LOG_DIR", str(self.logs)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        app=FastAPI()
        def check_auth(token, authorization, session):
            if authorization != "Bearer synthetic-authorization-fixture":
                raise HTTPException(401)
        kwargs = {"diagnostics_database_path":lambda: self.db} if "diagnostics_database_path" in __import__('inspect').signature(legacy.install).parameters else {}
        legacy.install(app, check_auth, **kwargs)
        self.client=TestClient(app)

    def download(self):
        response=self.client.get("/api/diagnostics/download",
                                 headers={"Authorization":"Bearer synthetic-authorization-fixture"})
        self.assertEqual(response.status_code,200)
        self.assertIn("application/zip",response.headers["content-type"])
        return zipfile.ZipFile(io.BytesIO(response.content))

    def test_authenticated_no_writes_no_arbitrary_reads(self):
        path=self.logs/"observer_runtime.log"
        path.write_text(("x"*70000)+"\n"+"\n".join(["ordinary"]*20)
                        +"\nsynthetic-credential-value\nfixture-line-one\nfixture-line-two\nlast safely exported line\n")
        _publish(self.logs,path)
        outside=self.root/"outside.txt"
        outside.write_text("OUTSIDE_SYNTHETIC")
        (self.logs/"forbidden.txt").symlink_to(outside)
        (self.logs/"arbitrary.bin").write_text("ARBITRARY_SYNTHETIC")
        denied=self.client.get("/api/diagnostics/download")
        self.assertEqual(denied.status_code,401)
        with self.download() as z:
            self.assertEqual(set(z.namelist()), {"resumen.json","configuracion_saneada.json","archivos/log_tail.txt"})
            summary=json.loads(z.read("resumen.json"))
            config=json.loads(z.read("configuracion_saneada.json"))
            self.assertEqual(summary["runtime"]["real_orders_sent"],0)
            self.assertEqual(summary["logs"]["state"],"AVAILABLE")
            self.assertEqual(summary["historical"]["state"],"NO_VERIFICADO")
            self.assertIsNone(config["DASHBOARD_ACCESS_TOKEN"]["default"])
            self.assertTrue(config["DASHBOARD_ACCESS_TOKEN"]["configured"])
            raw=z.read("archivos/log_tail.txt").decode()
            self.assertLessEqual(len(raw.splitlines()),10)
            self.assertLessEqual(len(raw.encode()),60010)
            self.assertIn("last safely exported line",raw)
            for forbidden in ("synthetic-credential-value","fixture-line-one","fixture-line-two","OUTSIDE_SYNTHETIC","ARBITRARY_SYNTHETIC","SYNTHETIC_RAW_DB_DETAIL"):
                self.assertNotIn(forbidden,raw+str(summary)+str(config))
        self.assertFalse(self.history.exists())
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(),self.before)

    def test_missing_or_mismatched_receipt_symlink_fail_closed(self):
        path=self.logs/"observer_runtime.log"
        outside=self.root/"outside.txt"
        outside.write_text("OUTSIDE_SYNTHETIC")
        path.symlink_to(outside)
        _publish(self.logs,path)
        with self.download() as z:
            self.assertNotIn("archivos/log_tail.txt",z.namelist())
            self.assertEqual(json.loads(z.read("resumen.json"))["logs"]["state"],"NO_VERIFICADO")
        path.unlink()
        path.write_text("valid fixture")
        _publish(self.logs,path)
        path.write_text("different length fixture")
        with self.download() as z:
            self.assertNotIn("archivos/log_tail.txt",z.namelist())
        (self.logs/"runtime_log_export_status.json").unlink()
        (self.logs/"trading_bot.log").write_text("raw fallback must not appear")
        with self.download() as z:
            self.assertNotIn("archivos/log_tail.txt",z.namelist())

    def test_historical_and_full_redaction(self):
        val="synthetic-credential-value"
        self.assertNotIn(val,obfuscate_secret(val))
        self.assertNotIn(val,redact_diagnostic_text(val))
        self.assertNotIn("fixture-line-one",redact_diagnostic_text("fixture-line-one\nfixture-line-two"))
        self.assertIn("[OFUSCADO]",redact_diagnostic_text("Bearer "+("A"*40)))

    def test_root_alias_oversized_receipt_and_partial_line(self):
        path=self.logs/"observer_runtime.log"
        path.write_text("x"*70000+"synthetic-fragment-at-boundary")
        _publish(self.logs,path)
        with self.download() as z:
            self.assertEqual(z.read("archivos/log_tail.txt"),b"\n")
        alias=self.root/"alias"
        alias.symlink_to(self.logs, target_is_directory=True)
        with patch.dict(os.environ,{"POROTA_SHARED_LOG_DIR":str(alias)}):
            with self.download() as z:
                self.assertNotIn("archivos/log_tail.txt",z.namelist())
        (self.logs/"runtime_log_export_status.json").write_bytes(b"x"*17000)
        with self.download() as z:
            self.assertNotIn("archivos/log_tail.txt",z.namelist())

    def test_canonical_non_zip_log_route_retains_bounded_fallback(self):
        (self.logs/"trading_bot.log").write_text("ordinary fixture\npassword: fixture\n")
        p=SimpleNamespace(store=SimpleNamespace(path=self.db))
        page=datasets.logs(p)
        self.assertEqual(page.state,"AVAILABLE")
        self.assertEqual([row["line"] for row in page.rows],["ordinary fixture","[REDACTED] sensitive log line"])

"""Current IOL-only introspection cannot promote a retired PPI profile.
Real isolated SQLite and actual collect/sanitize, no host or provider I/O.
"""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import os
import sqlite3
import unittest

import ops_introspection_rc6 as ops
import ops_publish_introspection_rc6 as publish

CURRENT = datetime.fromisoformat("2026-12-28T15:00:00-03:00")
HISTORICAL = datetime.fromisoformat("2026-12-22T15:00:00-03:00")
ENV = "POROTA_RC6_MARKET_PROVIDER"


@contextmanager
def fixture(now, profile, *, fresh=True, ppi_errors=True, iol_health=False):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    with TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=False):
        if profile is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = profile
        path = Path(root)/"paper_v17"/"observer.db"
        path.parent.mkdir()
        (path.parents[1]/"operation_mode.json").write_text(json.dumps({"mode":"PRODUCTION_PAPER"}))
        stamp = now.isoformat()
        market_dir=Path(root)/"market"; market_dir.mkdir()
        os.environ["POROTA_IOL_OBSERVATION_ROOT"]=str(market_dir)
        (market_dir/"iol_family_reference_latest.json").write_text(json.dumps({
            "schema":"rc6-iol-family-reference-v1","source":"IOL_REST",
            "section_states":{"caucion:ARS":"REST_NO_VERIFIED_REPO_TERMS"}}))
        with sqlite3.connect(path) as c:
            c.executescript("""
                CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,process_state TEXT,
                    session_state TEXT,heartbeat_at TEXT,real_orders_sent,ppi_auth TEXT,last_market_data_at TEXT);
                CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,opened_at TEXT,
                    closed_at TEXT,net_pnl TEXT,currency TEXT,features_json TEXT,symbol TEXT,
                    asset_class TEXT,market TEXT,settlement TEXT);
                CREATE TABLE paper_decisions(decided_at TEXT,reason TEXT);
                CREATE TABLE paper_events(event_at TEXT,event_type TEXT,paper_id TEXT,detail TEXT);
                CREATE TABLE paper_fills(paper_id TEXT,side TEXT);
                CREATE TABLE trade_gate_evaluations(evaluated_at TEXT,final_result TEXT,technical_gate TEXT,
                    patrimonial_gate TEXT,decision_key TEXT,symbol TEXT,detail_json TEXT);
                CREATE TABLE scalping_candidates(evaluated_at TEXT,action TEXT);
                CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,last_kind TEXT,last TEXT,
                    observed_at TEXT,trade_at TEXT,symbol TEXT,currency TEXT);
                CREATE TABLE api_health(component TEXT,state TEXT,detail TEXT,checked_at TEXT,last_success_at TEXT,source TEXT);
                CREATE TABLE paper_notification_outbox(event_key TEXT UNIQUE,kind TEXT,body TEXT,
                    priority INTEGER,created_at TEXT,next_attempt_at TEXT,state TEXT DEFAULT 'PENDING');
            """)
            c.execute("INSERT INTO observer_state VALUES (1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN',?,0,'OK',?)",
                      (stamp,stamp if fresh else "2026-01-01T00:00:00-03:00"))
            if ppi_errors:
                c.execute("INSERT INTO paper_events VALUES (?,'DATA_ERROR',NULL,'generic source error')",(stamp,))
            c.execute("INSERT INTO api_health VALUES ('PPI_DIRECT_REST_RECOVERY','ROJO','reason;reason=PPI_NATIVE_HTTP_429',?,?,'PPI')",
                      (stamp,stamp))
            c.execute("INSERT INTO paper_events VALUES (?,'PPI_LOGIN',NULL,'archival event')",(stamp,))
            if iol_health:
                c.execute("INSERT INTO api_health VALUES ('IOL_REST_AUTH','VERDE','',?,?,'IOL REST')",(stamp,stamp))
                c.execute("INSERT INTO api_health VALUES ('IOL_REST_MARKETDATA','VERDE','',?,?,'IOL REST')",(stamp,stamp))
            c.execute("INSERT INTO paper_decisions VALUES (?,'OBSERVE')",(stamp,))
        log=[]
        real_connect=ops.connect
        def traced(readonly=True):
            connection=real_connect(readonly)
            connection.set_trace_callback(log.append)
            return connection
        with patch.object(ops,"DB",str(path)), patch.object(ops,"datetime",Clock), patch.object(ops,"connect",traced):
            yield path,log


class CurrentSourceBoundary(unittest.TestCase):
    def test_current_missing_retired_and_invalid_source_never_label_ppi(self):
        for profile in (None,"PPI","","REAL"):
            with self.subTest(profile=profile), fixture(CURRENT,profile) as (path,sql):
                before=path.read_bytes()
                report=ops.collect()
                self.assertEqual(report["observer"]["market_provider"],"NO_VERIFICADO")
                self.assertIn("market_provider_unverified",report["anomalies"])
                self.assertEqual(ops.verdict(report),"CRITICAL")
                self.assertEqual(report["ppi_errors_1h"],[])
                self.assertEqual(report["caucion_readiness"]["state"],"NO_VERIFICADO")
                self.assertIsNone(report["caucion_readiness"]["complete_offers"])
                self.assertNotIn("ppi_errors_last_hour",report["warnings"])
                self.assertFalse(any("ppi_auth_unavailable" in s or "ppi_current_book" in s for s in report["anomalies"]))
                self.assertFalse(any("PPI_DIRECT_REST_RECOVERY" in s for s in sql))
                self.assertEqual(before,path.read_bytes())
                self.assertEqual(publish.sanitize(report)["observer"]["market_provider"],"NO_VERIFICADO")

    def test_unknown_is_critical_even_outside_the_wheel(self):
        with fixture(CURRENT.replace(hour=22),None,ppi_errors=False):
            report=ops.collect()
            self.assertIn("market_provider_unverified",report["anomalies"])
            self.assertEqual(ops.verdict(report),"CRITICAL")

    def test_current_iol_uses_only_iol_health_not_raw_ppi_auth_or_rate_limit(self):
        with fixture(CURRENT,"IOL_REST",iol_health=True) as (path,sql):
            before=path.read_bytes(); report=ops.collect()
            self.assertEqual(report["observer"]["market_provider"],"IOL_REST")
            self.assertNotIn("market_provider_unverified",report["anomalies"])
            self.assertFalse(any(s.startswith(("ppi_","iol_")) for s in report["anomalies"]))
            self.assertEqual(report["ppi_errors_1h"],[])
            self.assertEqual(report["caucion_readiness"]["state"],"IOL_REPO_NO_VERIFIED_TERMS")
            self.assertIsNone(report["caucion_readiness"]["complete_offers"])
            self.assertFalse(any("PPI_DIRECT_REST_RECOVERY" in s for s in sql))
            self.assertEqual(before,path.read_bytes())
            self.assertEqual(publish.sanitize(report)["observer"]["market_provider"],"IOL_REST")
        with fixture(CURRENT,"IOL_REST",iol_health=False):
            report=ops.collect()
            self.assertIn("iol_auth_unverified_during_open_market",report["anomalies"])

    def test_historical_ppi_default_and_explicit_are_preserved(self):
        for profile in (None,"PPI"):
            with self.subTest(profile=profile), fixture(HISTORICAL,profile,fresh=False) as (_,sql):
                report=ops.collect()
                self.assertEqual(report["observer"]["market_provider"],"PPI")
                self.assertIn("ppi_current_book_rate_limited",report["anomalies"])
                self.assertIn("ppi_errors_last_hour",report["warnings"])
                self.assertTrue(any("PPI_DIRECT_REST_RECOVERY" in s for s in sql))
                self.assertEqual(report["ppi_errors_1h"][0]["count"],1)
                self.assertEqual(publish.sanitize(report)["observer"]["market_provider"],"PPI")

    def test_publication_accepts_closed_unknown_vocabulary_without_republishing_secret(self):
        for value in ("PPI","IOL_REST","NO_VERIFICADO"):
            with self.subTest(value=value):
                self.assertEqual(publish.sanitize({"timestamp":CURRENT.isoformat(),"observer":{"market_provider":value}})["observer"]["market_provider"],value)
        for value in ("unknown_secret",None,["PPI"]):
            self.assertNotIn("market_provider",publish.sanitize({"timestamp":CURRENT.isoformat(),"observer":{"market_provider":value}})["observer"])

    def test_unknown_critical_alert_explains_unverified_source_not_ppi(self):
        with fixture(CURRENT,None) as (path,_):
            report=ops.collect(); report["verdict"]=ops.verdict(report)
            self.assertTrue(ops.enqueue_critical(report,"fixed-cut"))
            with sqlite3.connect(path) as c:
                body=c.execute("SELECT body FROM paper_notification_outbox").fetchone()[0]
            self.assertIn("fuente de mercado operativa",body)
            self.assertNotIn("PPI perdió",body)

if __name__=="__main__":
    unittest.main(verbosity=2)

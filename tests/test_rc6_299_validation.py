"""Cut-aware RC6 review. These cases never contact a provider or send messages."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rc6_trader_dashboard import views_validation as view
from rc6_trader_dashboard.projection import Store, Projection
import rc6_validation_projection as validation
import rc6_validation_publish as publisher
from tests import test_rc6_postclose_validation_publish as fixtures


CUT = datetime.fromisoformat("2026-12-15T17:49:33.151652+00:00")
PULSE = datetime.fromisoformat("2026-12-15T17:49:34.082958+00:00")


class ValidationCut(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.db = self.data / "paper_v17" / "observer_v17.db"
        self.db.parent.mkdir()
        self.marker = dict(candidate_sha="a"*40, candidate_tree_sha="b"*40, deployment_sha="c"*40,
                           image_id="sha256:"+"d"*64, download_receipt_sha256="e"*64,
                           validation_status="VALIDATED_RUNTIME", deployment_backend="ROOTLESS_SPLIT",
                           market_provider="IOL_REST", mode="PRODUCTION_PAPER", real_orders_sent=0,
                           real_order_capability="BLOCKED", real_order_routes="NOT_CALLED",
                           recorded_at=(CUT-timedelta(hours=1)).isoformat())
        (self.data / "deploy").mkdir()
        (self.data / "deploy/CURRENT_STATE_V2.json").write_text(json.dumps(self.marker))
        (self.data / "operation_mode.json").write_text(json.dumps({
            "changed_at": self.marker["recorded_at"], "mode": "PRODUCTION_PAPER", "execution": "SIMULATED",
            "apis": {"PPI_ORDERS": "BLOCKED"}}))
        self.enterContext(patch.dict(os.environ, POROTA_PAPER_DB=str(self.db), PAPER_V17_DB_PATH=str(self.db),
                                     POROTA_VALIDATION_ROOT=str(self.data / "validation"),
                                     POROTA_BUILD_SHA=self.marker["candidate_sha"],
                                     POROTA_CANDIDATE_TREE_SHA=self.marker["candidate_tree_sha"]))
        self.conn = sqlite3.connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            CREATE TABLE observer_state(id,mode,process_state,session_state,ppi_auth,heartbeat_at,
                                        last_market_data_at,real_orders_sent);
            CREATE TABLE paper_notification_outbox(id INTEGER PRIMARY KEY,event_key,kind,created_at,
                sent_at,message_id TEXT,state,attempts,last_error,body);
        """)
        self.conn.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN','',?,NULL,0)",
                          (PULSE.isoformat(),))
        first = (CUT - timedelta(minutes=2)).isoformat()
        art = datetime.fromisoformat(first).astimezone(validation.TZ_AR).isoformat()
        prefix = sha256(art.encode()).hexdigest()[:16]
        for i, phase, kind in ((1, "BAD", "RED"), (2, "GOOD", "RECOVERY")):
            when = datetime.fromisoformat(first) + timedelta(seconds=20*(i-1))
            self.conn.execute("INSERT INTO paper_notification_outbox VALUES (?,?,?,?,?,?,'SENT',1,'','never expose')",
                              (i, f"operational-health:IOL_REST_MARKETDATA:{phase}:{prefix}",
                               f"OPERATIONAL_HEALTH_{kind}", when.isoformat(),
                               (when+timedelta(seconds=1)).isoformat(), str(123456789+i)))
        self.conn.commit()
        self.pristine = self.conn.execute("SELECT * FROM paper_notification_outbox").fetchall()

    def test_pinned_cut_must_not_borrow_a_later_heartbeat(self):
        snap = validation.read(now=CUT)
        self.assertEqual(view._review_at_cut(snap, CUT)["M1"]["verified"], 2)
        self.assertNotEqual(view._review_at_cut(snap, CUT)["M2"]["status"], "VERIFIED_CURRENT")
        self.assertNotEqual(view._review_at_cut(snap, CUT)["M7"]["checks"]["Telegram"]["status"], "VERIFICADO")
        with Store(self.db, now=CUT) as store:
            page = view.render_receipts(Projection(store), activity_url="/a", campaign_url="/c", campaign=False)
        self.assertIn("2/4 criterios acreditados", page)

    def test_live_page_takes_cut_after_reading_heartbeat(self):
        class Clock(datetime):
            at = CUT
            @classmethod
            def now(cls, tz=None):
                return cls.at
        read = validation.dynamic._observer_evidence
        def while_reading(path):
            Clock.at = PULSE + timedelta(seconds=1)
            return read(path)
        for campaign in (True, False):
            Clock.at = CUT
            with patch.object(validation, "datetime", Clock), patch.object(
                    validation.dynamic, "_observer_evidence", while_reading), Store(self.db) as store:
                store.now = CUT
                page = view.render_receipts(Projection(store), activity_url="/a", campaign_url="/c", campaign=campaign)
            self.assertIn("4/4 criterios acreditados", page)
            self.assertIn("18:15 ART", page)
            self.assertNotIn("Sin rueda normal", page)
            self.assertNotIn("never expose", page)
            self.assertNotIn("123456790", page)

    def test_telegram_ack_requires_current_red_and_recovery(self):
        def status():
            current = view._review_at_cut(validation.read(now=PULSE), PULSE)
            return current["M7"]["checks"]["Telegram"]["status"]
        self.assertEqual(status(), "VERIFICADO")
        for clause in ("message_id=NULL", "message_id='0'", "message_id='123456790'", "state='PENDING'",
                       "event_key='other'", "attempts=0", "last_error='TIMEOUT'",
                       "sent_at='2026-12-15T18:00:00+00:00'", "sent_at='2026-12-15T10:00:00+00:00'"):
            with self.subTest(clause=clause):
                self.conn.execute("SAVEPOINT invalid")
                self.conn.execute("UPDATE paper_notification_outbox SET " + clause + " WHERE id=2")
                self.conn.execute("RELEASE invalid")
                self.assertNotEqual(status(), "VERIFICADO")
                self.conn.execute("DELETE FROM paper_notification_outbox")
                self.conn.executemany("INSERT INTO paper_notification_outbox VALUES (?,?,?,?,?,?,?,?,?,?)", self.pristine)
                self.conn.commit()
        self.conn.execute("UPDATE observer_state SET real_orders_sent=1")
        self.conn.commit()
        self.assertNotEqual(status(), "VERIFICADO")

    def test_receipt_cannot_cross_installation_or_day_or_mask_newer_failure(self):
        def verify(cut):
            result = view._review_at_cut(validation.read(now=cut), cut)
            self.assertEqual(result["M1"]["verified"], 4)
            self.assertEqual(result["M7"]["checks"]["Telegram"]["status"], "NO_VERIFICADO")
        next_day = PULSE + timedelta(days=1)
        self.conn.execute("UPDATE observer_state SET heartbeat_at=?", (next_day.isoformat(),))
        self.conn.commit()
        verify(next_day)
        self.conn.execute("UPDATE observer_state SET heartbeat_at=?", (PULSE.isoformat(),))
        self.conn.commit()
        mode = self.data / "operation_mode.json"
        for at in (CUT.isoformat(), self.marker["recorded_at"]):
            (self.data / "deploy/CURRENT_STATE_V2.json").write_text(json.dumps({**self.marker, "recorded_at": at}))
            mode.write_text(json.dumps({**json.loads(mode.read_text()), "changed_at": at}))
            if at == self.marker["recorded_at"]:
                self.conn.execute("INSERT INTO paper_notification_outbox(id,kind,state) VALUES(3,'OPERATIONAL_HEALTH_RED','PENDING')")
                self.conn.commit()
            verify(PULSE)
        self.conn.execute("DROP TABLE paper_notification_outbox")
        verify(PULSE)

    def test_invalid_release_not_marked_as_verified_in_detail(self):
        snap = validation.read(now=PULSE)
        check = snap["current_review"]["milestones"]["M7"]["criteria_evidence"]["Telegram"]
        check["deployment_sha"] = "a"*40
        reviewed = view._review_at_cut(snap, PULSE)["M7"]
        self.assertEqual(reviewed["checks"]["Telegram"]["status"], "NO_VERIFICADO")
        self.assertEqual(reviewed["verified"], 0)
        self.assertEqual(check["status"], "VERIFICADO")  # original evidence is immutable

    def test_live_campaign_rechecks_clock_after_read_without_extending_window(self):
        runtime = fixtures.Campaign()
        runtime.setUp()
        self.addCleanup(runtime.doCleanups)
        now, pulse = runtime.now, runtime.now + timedelta(seconds=1)
        runtime.mark_session(pulse)
        proof = {**fixtures.RELEASE, "source": publisher.runtime.PROOF_SOURCE,
                 "observed_at": now.isoformat(), "orders_guard": "BLOCKED"}
        with patch.object(publisher, "datetime") as clock:
            clock.now.side_effect = [now, now + timedelta(minutes=5)]
            outside = publisher.publish(proof, db_path=runtime.db, root=runtime.root)
            self.assertEqual(outside["state"], "NOT_DUE")
            self.assertFalse(validation.snapshot_path(runtime.root).exists())
            clock.now.side_effect = [now, pulse]
            result = publisher.publish(proof, db_path=runtime.db, root=runtime.root)
        self.assertEqual(result["state"], "PUBLISHED")
        snap = validation.read(runtime.root, now=pulse)
        self.assertEqual(snap["milestones"]["M1"]["claim_status"], "VERIFIED_CURRENT")

    def test_source_floor_is_distinct_from_holiday_and_campaign(self):
        with patch.object(validation, "postclose_eod_receipt", return_value={"reason":"NO_VERIFIED_SOURCE_RECEIPT"}) as get:
            before = validation._postclose_pulse(CUT, self.db, self.marker)
            self.assertEqual(before["reason"], "BYMA_EOD_PUBLICATION_FLOOR_NOT_REACHED")
            self.assertEqual(before["status"], "NOT_DUE")
            self.assertIn("18:15 ART", before["detail"])
            holiday = validation._postclose_pulse(CUT.replace(day=13), self.db, self.marker)
            self.assertEqual(holiday["reason"], "NON_TRADING_DAY")
            self.assertIn("Sin rueda", holiday["detail"])
            with patch.object(validation, "phase_status", return_value=(False, "CALENDAR_YEAR_UNVERIFIED")):
                self.assertEqual(validation._postclose_pulse(CUT, self.db, self.marker)["status"], "NO_VERIFICADO")
                self.assertEqual(validation._freshness_pulse(now=CUT)["status"], "NO_VERIFICADO")
            get.assert_not_called()
            at = CUT.replace(hour=21, minute=15, second=0, microsecond=0)
            self.assertEqual(validation._postclose_pulse(at, self.db, self.marker)["status"], "PENDIENTE")
            get.assert_called_once()

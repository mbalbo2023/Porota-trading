"""Regression coverage for the existing rootless postclose campaign."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from be_paper_engine import PaperStore
from cg_paper_workspace import artifact_root
from em_validation_campaign_rc6 import ledger_path, load_records
import rc6_action4_audit as action4
import rc6_scheduler_snapshot as scheduler
import rc6_validation_projection as projection
import rc6_validation_publish as publisher
from rc6_validation_runtime import PROOF_SOURCE


RELEASE = {
    "candidate_sha": "a" * 40,
    "candidate_tree_sha": "b" * 40,
    "deployment_sha": "c" * 40,
    "image_id": "sha256:" + "d" * 64,
    "download_receipt_sha256": "e" * 64,
}


class Campaign(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name) / "data"
        self.db = self.data / "paper_v17" / "observer_v17.db"
        self.store = PaperStore(str(self.db))
        self.root = self.data / "validation"
        self.env = patch.dict("os.environ", {"POROTA_BUILD_SHA": RELEASE["candidate_sha"],
                                             "POROTA_CANDIDATE_TREE_SHA": RELEASE["candidate_tree_sha"],
                                             "POROTA_PAPER_DB": str(self.db),
                                             "PAPER_V17_DB_PATH": str(self.db)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.now = datetime(2026, 11, 20, 21, 25, tzinfo=timezone.utc)
        installed_at = (self.now - timedelta(hours=2)).isoformat()
        self.write_json(self.data / "deploy" / "CURRENT_STATE_V2.json", {
            **RELEASE, "recorded_at": installed_at,
            "validation_status": "VALIDATED_RUNTIME", "deployment_backend": "ROOTLESS_SPLIT",
            "mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "real_order_capability": "BLOCKED",
            "real_order_routes": "NOT_CALLED",
        })
        self.write_json(self.data / "operation_mode.json", {
            "mode": "PRODUCTION_PAPER", "execution": "SIMULATED", "apis": {"PPI_ORDERS": "BLOCKED"},
            "changed_at": installed_at,
        })
        self.mark_session(self.now)

    @staticmethod
    def write_json(path, document):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document))

    def mark_session(self, now, *, real_orders=0, heartbeat=None):
        with self.store.connect() as db:
            db.execute("""INSERT OR REPLACE INTO observer_state
                       (id,mode,process_state,session_state,ppi_auth,heartbeat_at,real_orders_sent)
                       VALUES (1,'PRODUCTION_PAPER','WAITING_MARKET','MARKET_CLOSED','OK',?,?)""",
                       ((heartbeat or now).isoformat(), real_orders))
        self.write_json(self.data / "scheduler" / "systemd_timers.json", {
            "schema": "porota-scheduler-systemd-v1", "state": "OK", "recorded_at": now.isoformat(),
            "timers": [{"unit": unit, "enabled_state": "enabled", "active_state": "active",
                        "last_result": "success", "last_trigger": now.strftime("%a %Y-%m-%d %H:%M:%S UTC"),
                        "exec_main_status": "0"}
                       for unit in (scheduler.EXPORT_UNIT, "porota-snapshot-postclose-rc6.timer")],
        })

    def publish(self, now, **fields):
        proof = {**RELEASE, "source": PROOF_SOURCE, "observed_at": now.isoformat(),
                 "rootless_pair": True, "startup_verified": True, "orders_guard": "BLOCKED",
                 "data_free_bytes": 20 * 2**30, "docker_free_bytes": 20 * 2**30, **fields}
        return publisher.publish(proof, now=now, db_path=self.db, root=self.root)

    def test_two_audited_sessions_progress_and_retries(self):
        first = self.publish(self.now)
        self.assertEqual(first, {"state": "PUBLISHED", "session_date": "2026-11-20", "records": 12})
        latest = projection.read(self.root, now=self.now)
        self.assertEqual(latest["milestones"]["M0"]["compliance_pct"], 80)
        self.assertEqual(latest["milestones"]["M1"]["claim_status"], "VERIFIED_CURRENT")
        self.assertEqual(latest["milestones"]["M11"]["claim_status"], "BLOCKED_BY_POLICY")
        before = ledger_path(self.root).read_bytes()
        latest_bytes = projection.snapshot_path(self.root).read_bytes()
        self.assertEqual(self.publish(self.now + timedelta(minutes=2))["state"], "UNCHANGED")
        self.assertEqual(before, ledger_path(self.root).read_bytes())
        self.assertEqual(latest_bytes, projection.snapshot_path(self.root).read_bytes())

        # Reconstruct a missing latest artifact from the archived Action 4
        # and the batch already committed to the campaign ledger.
        projection.snapshot_path(self.root).unlink()
        self.assertEqual(self.publish(self.now + timedelta(minutes=3))["state"], "PUBLISHED")
        self.assertEqual(before, ledger_path(self.root).read_bytes())
        self.assertEqual(self.publish(self.now + timedelta(days=3))["state"], "NOT_DUE")
        self.assertEqual(projection.read(self.root, now=self.now + timedelta(days=3))["milestones"]["M1"]["claim_status"], "STALE")

        next_session = self.now + timedelta(days=4)
        self.mark_session(next_session)
        result = self.publish(next_session, orders_guard=None)
        self.assertEqual(result["session_date"], "2026-11-24")
        latest = projection.read(self.root, now=next_session)
        self.assertEqual(latest["milestones"]["M1"]["compliance_pct"], 75)
        self.assertEqual(latest["milestones"]["M1"]["claim_status"], "PENDING")
        self.assertEqual(len(load_records(self.root)), 24)
        self.assertEqual([day["session_date"] for day in latest["campaign_days"]], ["2026-11-24", "2026-11-20"])
        reports = artifact_root(self.db) / "reports"
        self.assertEqual(len(list((reports / "validation-action4").glob("*/*.json"))), 2)
        self.assertEqual(json.loads((reports / action4.FILENAME).read_text())["origin"]["deployment_sha"],
                         RELEASE["deployment_sha"])

    def test_unbound_and_nonzero_runtime_do_not_publish(self):
        with self.assertRaisesRegex(ValueError, "CAMPAIGN_DEPLOY_RECEIPT_UNVERIFIED"):
            self.publish(self.now, deployment_sha="f" * 40)
        self.mark_session(self.now, real_orders=1)
        with self.assertRaisesRegex(ValueError, "CAMPAIGN_PAPER_POSTCLOSE_UNVERIFIED"):
            self.publish(self.now)
        self.assertFalse(projection.snapshot_path(self.root).exists())

    def test_stale_heartbeat_and_new_release_deny_current_safety(self):
        self.mark_session(self.now, heartbeat=self.now - timedelta(minutes=10))
        self.publish(self.now)
        latest = projection.read(self.root, now=self.now)
        self.assertIsNone(latest["milestones"]["M1"]["compliance_pct"])

        path = projection.snapshot_path(self.root)
        legacy = json.loads(path.read_text())
        legacy["milestones"]["M4"].update(claim_status="VERIFIED_CURRENT", state="GREEN", evidence_status="CURRENT")
        self.write_json(path, legacy)
        manifest_path = self.data / "deploy" / "CURRENT_STATE_V2.json"
        manifest = json.loads(manifest_path.read_text())
        self.write_json(manifest_path, {**manifest, "deployment_sha": "f" * 40})
        shown = projection.read(self.root, now=self.now)
        self.assertEqual(shown["milestones"]["M4"]["claim_status"], "STALE")
        self.assertEqual(shown["summary"]["milestones_green"], 0)
        self.assertEqual(shown["installed_deployment_sha"], "f" * 40)
        self.assertTrue(any("deploy" in why for why in shown["freshness_reasons"]))
        tomorrow = projection.read(self.root, now=self.now + timedelta(days=1))
        self.assertIn("La campaña pertenece a otra rueda", tomorrow["freshness_reasons"])
        self.assertEqual(tomorrow["milestones"]["M11"]["claim_status"], "BLOCKED_BY_POLICY")

    def test_december_campaign_clocks_holidays_and_report_before_review(self):
        from scripts.rc6_source_cycle_dispatch import next_postclose_window

        dec4 = datetime(2026, 12, 4, 21, 25, tzinfo=timezone.utc)
        dec5 = dec4 + timedelta(days=1)
        dec7 = dec4 + timedelta(days=3)
        dec8 = dec4 + timedelta(days=4)
        dec9 = dec4 + timedelta(days=5)
        self.mark_session(dec4, heartbeat=dec4 - timedelta(seconds=13))
        self.assertEqual(self.publish(dec4)["state"], "PUBLISHED")
        stale_check = projection.read(self.root, now=dec4)["milestones"]["M1"]
        self.assertEqual(stale_check["compliance_pct"], 100)
        self.assertIsNone(stale_check["evidence_at"])  # Two independently observed clocks.
        self.assertEqual(stale_check["criteria_evidence"]["real_orders_sent=0"]["observed_at"],
                         (dec4 - timedelta(seconds=13)).isoformat())
        self.assertEqual(stale_check["criteria_evidence"]["order routing blocked"]["observed_at"], dec4.isoformat())

        for holiday in (dec5, dec7, dec8):
            self.mark_session(holiday)
            self.assertEqual(self.publish(holiday), {"state": "NOT_DUE", "reason": "NON_TRADING_DAY"})
            shown = projection.read(self.root, now=holiday)
            self.assertEqual(shown["calendar_state"], "NON_TRADING_DAY")
            self.assertEqual(shown["session_date"], "2026-12-04")
            self.assertEqual(shown["milestones"]["M1"]["claim_status"], "STALE")
            self.assertIsNone(shown["milestones"]["M1"]["compliance_pct"])
            self.assertEqual(shown["milestones"]["M1"]["last_check"]["compliance_pct"], 100)
            technical = shown["technical_evidence"]["M1"]["real_orders_sent=0"]
            self.assertEqual(technical["observed_at"], holiday.isoformat())
            self.assertEqual(technical["detail"], "real_orders_sent=0")
            self.assertEqual(next_postclose_window(holiday)[0].date().isoformat(), "2026-12-09")

        generated = dec9 - timedelta(hours=8)
        self.write_json(self.root / "preopen_freshness_rc6.json", {
            **RELEASE, "source": "rc6-preopen-freshness-audit/read-only", "state": "READY",
            "generated_at": generated.isoformat(), "session_date_ar": "2026-12-09",
            "expected_session_date": "2026-12-04",
            "metrics": {"available": True, "expected_session_date": "2026-12-04",
                        "fresh_total": 2, "target_total": 2, "stale_ge90_count": 0},
        })
        before = projection.read(self.root, now=generated + timedelta(minutes=1))
        self.assertEqual(before["live_preopen"]["status"], "VERIFICADO")
        self.assertEqual(before["live_preopen"]["expected_session_date"], "2026-12-04")
        self.mark_session(dec9)
        with patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}):
            self.assertEqual(self.publish(dec9)["state"], "PUBLISHED")
        after = projection.read(self.root, now=dec9)
        m3, m8 = after["milestones"]["M3"], after["milestones"]["M8"]
        self.assertEqual(m3["context_evidence"]["preopen"]["expected_session_date"], "2026-12-04")
        self.assertEqual(m3["criteria_evidence"]["freshness"]["observed_at"], generated.isoformat())
        self.assertEqual(m3["context_evidence"]["postclose"]["expected_session_date"], "2026-12-09")
        self.assertEqual(m3["context_evidence"]["postclose"]["status"], "PENDIENTE")
        self.assertEqual(m8["context_evidence"]["action4_report"]["observed_at"], dec9.isoformat())
        self.assertEqual(m8["context_evidence"]["daily_review"]["status"], "PENDIENTE")
        self.assertIsNone(m8["context_evidence"]["daily_review"]["observed_at"])
        self.assertEqual(m8["claim_status"], "PENDING")
        self.assertEqual(after["summary"]["paper_milestones_total"], 10)
        self.assertEqual(len(load_records(self.root)), 24)

    def test_future_criterion_and_foreign_build_cannot_grade_current(self):
        self.publish(self.now)
        raw = projection._read_raw(self.root)
        raw["milestones"]["M1"]["criteria_evidence"]["order routing blocked"]["observed_at"] = (
            self.now + timedelta(minutes=1)).isoformat()
        raw["milestones"]["M1"]["criteria_evidence"]["real_orders_sent=0"]["source_sha"] = "f" * 40
        raw["milestones"]["M11"].update(state="GREEN", claim_status="VERIFIED_CURRENT", compliance_pct=100)
        projection._write_atomic(projection.snapshot_path(self.root), raw)
        active = projection.read(self.root, now=self.now)
        current = active["milestones"]["M1"]
        self.assertEqual(current["criteria_status"]["order routing blocked"], "NO_VERIFICADO")
        self.assertEqual(current["criteria_status"]["real_orders_sent=0"], "NO_VERIFICADO")
        self.assertEqual(current["claim_status"], "PENDING")
        self.assertEqual(current["compliance_pct"], 50)
        self.assertEqual(active["milestones"]["M11"]["claim_status"], "BLOCKED_BY_POLICY")
        self.assertEqual(active["summary"]["milestones_green"], 0)
        with patch.dict("os.environ", {"POROTA_BUILD_SHA": "e" * 40}):
            foreign = projection.read(self.root, now=self.now)
        self.assertIsNone(foreign["installed_deployment_sha"])
        self.assertIsNone(foreign["milestones"]["M1"]["compliance_pct"])
        self.assertEqual(foreign["technical_evidence"]["M1"]["real_orders_sent=0"]["status"], "NO_VERIFICADO")

    def test_both_routes_render_the_same_attributed_receipts(self):
        from bs4 import BeautifulSoup
        from rc6_trader_dashboard.routes import build_page
        from scripts.rc6_dashboard_playwright_postdeploy import (
            EVIDENCE_FIELDS, milestone_source_contract, validate_milestone_contract,
        )

        self.publish(self.now)
        load_projection = projection.read
        paths = (("/sistema/validacion", {}), ("/analitica/contrafactuales", {"channel": "receipts"}))
        expected = ("VERIFICADO", "STALE", "NO_VERIFICADO")
        for index, status in enumerate(expected):
            cut = self.now if index == 0 else self.now + timedelta(days=1)
            if index == 2:
                projection.snapshot_path(self.root).unlink()
            with patch.object(projection, "read", side_effect=lambda *, now: load_projection(self.root, now=cut)):
                pages = [BeautifulSoup(build_page(path, query, str(self.db))[0], "html.parser") for path, query in paths]
            source_contract = milestone_source_contract(load_projection(self.root, now=cut))
            snapshots = []
            for page in pages:
                self.assertEqual(len(page.select("dialog[id^='validation-M']")), 12)
                evidence = page.select_one("#validation-M1-dialog [data-evidence-kind='campaign-criterion']"
                                           "[data-criterion='real_orders_sent=0']")
                self.assertEqual(evidence["data-status"], status)
                self.assertEqual(evidence["data-observed-at"], self.now.isoformat() if index < 2 else "")
                self.assertEqual(evidence["data-source-sha"], RELEASE["candidate_sha"] if index < 2 else "")
                self.assertEqual(evidence["data-deployment-sha"], RELEASE["deployment_sha"] if index < 2 else "")
                self.assertTrue("Fuera del avance PAPER" in page.select_one("#validation-M11-dialog").parent.get_text())
                snapshots.append([node.attrs for node in page.select("dialog[id^='validation-M'] [data-evidence-kind]")])
                for code, expected_groups in source_contract.items():
                    groups = {}
                    for node in page.select(f"#validation-{code}-dialog [data-evidence-kind]"):
                        kind = node["data-evidence-kind"]
                        if kind not in {"campaign-criterion", "campaign-context", "daily-criterion", "daily-context"}:
                            continue
                        groups.setdefault(kind, {})[node["data-criterion"]] = {
                            name: node["data-" + name.replace("_", "-")] for name in EVIDENCE_FIELDS
                            if "data-" + name.replace("_", "-") in node.attrs}
                    validate_milestone_contract(code, groups, expected_groups)
            self.assertEqual(snapshots[0], snapshots[1])

    def test_existing_daily_producer_refreshes_facts_without_creating_a_holiday_campaign(self):
        from bs4 import BeautifulSoup
        from rc6_trader_dashboard.routes import build_page

        dec4 = datetime(2026, 12, 4, 21, 25, tzinfo=timezone.utc)
        dec8 = datetime(2026, 12, 8, 18, 10, tzinfo=timezone.utc)
        self.mark_session(dec4)
        self.publish(dec4)
        campaign = projection.snapshot_path(self.root).read_bytes()
        ledger = ledger_path(self.root).read_bytes()
        self.mark_session(dec8)
        with patch.object(projection, "datetime") as clock:
            clock.now.return_value = dec8
            current = projection.refresh(self.root, full_verify=False, daily_audit=True)
        self.assertEqual(projection.snapshot_path(self.root).read_bytes(), campaign)
        self.assertEqual(ledger_path(self.root).read_bytes(), ledger)
        self.assertEqual(current["milestones"]["M3"]["context_evidence"]["postclose"]["status"], "NOT_DUE")

        shown = projection.read(self.root, now=dec8)
        self.assertEqual(shown["snapshot_status"], "STALE")
        self.assertEqual(shown["session_date"], "2026-12-04")
        self.assertEqual(shown["daily_evidence"]["status"], "OBSERVADO")
        self.assertEqual(shown["daily_evidence"]["observed_at"], dec8.isoformat())
        self.assertIsNone(shown["milestones"]["M1"]["compliance_pct"])
        self.assertEqual(shown["milestones"]["M10"]["claim_status"], "BLOCKED_BY_POLICY")
        self.assertEqual(shown["summary"]["milestones_green"], 0)
        # The daily inventory's read clock must not become an activity clock.
        activity = current["milestones"]["M4"]["context_evidence"]["paper_activity"]
        self.assertIsNone(activity["observed_at"])

        load_projection = projection.read
        with patch.object(projection, "read", side_effect=lambda *, now: load_projection(self.root, now=dec8)):
            pages = [BeautifulSoup(build_page(path, query, str(self.db))[0], "html.parser")
                     for path, query in (("/sistema/validacion", {}),
                                         ("/analitica/contrafactuales", {"channel": "receipts"}))]
        for page in pages:
            self.assertEqual(len(page.select("[data-evidence-kind='daily-criterion']")),
                             sum(len(m.exit_criteria) for m in publisher.MILESTONES if m.code not in {"M10", "M11"}))
            self.assertIn("recibo de alertas", page.select_one("#validation-M4-dialog").get_text())
            self.assertIn("firma de revisión humana", page.select_one("#validation-M8-dialog").get_text())
        snapshots = [[node.attrs for node in page.select("[data-evidence-kind^='daily-']")] for page in pages]
        self.assertEqual(*snapshots)

        # A compact artifact from another release/day or a future clock is not
        # silently presented alongside this release's campaign.
        path = projection.snapshot_path(self.root).with_name(projection.COMPACT_NAME)
        for mutate in (
            lambda value: value["release"].update(deployment_sha="f" * 40),
            lambda value: value.update(generated_at=(dec8 + timedelta(seconds=1)).isoformat()),
            lambda value: value.update(generated_at=(dec8 - timedelta(days=1)).isoformat()),
            lambda value: value.update(ledger_status="VERIFY_ERROR"),
        ):
            fresh = json.loads(json.dumps(current))
            mutate(fresh)
            self.write_json(path, fresh)
            self.assertEqual(projection.read(self.root, now=dec8)["daily_evidence"]["status"], "NO_VERIFICADO")

        nested = json.loads(json.dumps(current))
        target = nested["milestones"]["M5"]
        target.update(evidence_status="CURRENT", compliance_pct=100)
        target["criteria_evidence"]["fees/slippage"] = {
            "status": "VERIFICADO", "source": "fixture-receipt", "source_sha": RELEASE["candidate_sha"],
            "deployment_sha": RELEASE["deployment_sha"], "observed_at": (dec8 + timedelta(seconds=1)).isoformat()}
        target["criteria_evidence"]["exits"] = {
            "status": "VERIFICADO", "source": "fixture-receipt", "source_sha": "f" * 40,
            "deployment_sha": RELEASE["deployment_sha"], "observed_at": dec8.isoformat()}
        self.write_json(path, nested)
        checked = projection.read(self.root, now=dec8)["daily_evidence"]["milestones"]["M5"]
        self.assertEqual(checked["criteria_evidence"]["fees/slippage"]["status"], "NO_VERIFICADO")
        self.assertEqual(checked["criteria_evidence"]["exits"]["status"], "NO_VERIFICADO")

    def test_source_receipt_is_the_only_postclose_provenance_criterion(self):
        cut = self.now
        self.mark_session(cut)
        with patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}):
            self.publish(cut)
        row = projection.read(self.root, now=cut)["milestones"]["M3"]
        check = row["criteria_evidence"]["market publication provenance"]
        self.assertEqual(check["status"], "PENDIENTE")
        self.assertEqual(check["reason"], "IOL_EOD_SOURCE_NOT_ATTESTED")
        self.assertIn("SAMPLED", check["detail"])
        self.assertIsNone(check["observed_at"])
        self.assertEqual(check, row["context_evidence"]["postclose"])

    def test_new_release_daily_producer_credits_measured_safety_on_a_holiday(self):
        from bs4 import BeautifulSoup
        from rc6_trader_dashboard.routes import build_page

        dec4 = datetime(2026, 12, 4, 21, 25, tzinfo=timezone.utc)
        cut = datetime(2026, 12, 8, 22, 48, tzinfo=timezone.utc)
        published = cut + timedelta(seconds=1)
        self.mark_session(dec4)
        self.publish(dec4)
        campaign = projection.snapshot_path(self.root).read_bytes()
        ledger = ledger_path(self.root).read_bytes()
        release = {"candidate_sha": "1" * 40, "candidate_tree_sha": "2" * 40,
                   "deployment_sha": "3" * 40, "image_id": "sha256:" + "4" * 64,
                   "download_receipt_sha256": "5" * 64}
        installed = cut - timedelta(minutes=5)
        self.write_json(self.data / "deploy" / "CURRENT_STATE_V2.json", {
            **release, "recorded_at": installed.isoformat(), "validation_status": "VALIDATED_RUNTIME",
            "deployment_backend": "ROOTLESS_SPLIT", "mode": "PRODUCTION_PAPER", "real_orders_sent": 0,
            "real_order_capability": "BLOCKED", "real_order_routes": "NOT_CALLED",
            "physical_evidence": {"startup_verified": True, "data_free_bytes": 20 * 2**30,
                                  "docker_free_bytes": 20 * 2**30},
        })
        self.write_json(self.data / "operation_mode.json", {
            "mode": "PRODUCTION_PAPER", "execution": "SIMULATED", "apis": {"PPI_ORDERS": "BLOCKED"},
            "changed_at": installed.isoformat(),
        })
        self.mark_session(cut)
        with patch.dict("os.environ", {"POROTA_BUILD_SHA": release["candidate_sha"],
                                        "POROTA_CANDIDATE_TREE_SHA": release["candidate_tree_sha"]}):
            with patch.object(projection, "datetime") as clock:
                clock.now.side_effect = [cut, published]
                daily = projection.refresh(self.root, full_verify=False, daily_audit=True)
            self.assertEqual(daily["release"], release)
            self.assertEqual(daily["generated_at"], published.isoformat())
            self.assertEqual(daily["milestones"]["M1"]["evaluated_at"], cut.isoformat())
            m0, m1 = (daily["milestones"][code] for code in ("M0", "M1"))
            self.assertEqual(m0["compliance_pct"], 80)
            self.assertEqual(m0["criteria_status"]["backups/restore"], "SUSPENDIDO_POR_OPERADOR")
            self.assertEqual(m1["claim_status"], "VERIFIED_CURRENT")
            self.assertEqual(m1["criteria_evidence"]["real_orders_sent=0"]["observed_at"], cut.isoformat())
            self.assertEqual(m1["criteria_evidence"]["order routing blocked"]["observed_at"], installed.isoformat())
            for check in m1["criteria_evidence"].values():
                self.assertEqual(check["source_sha"], release["candidate_sha"])
                self.assertEqual(check["deployment_sha"], release["deployment_sha"])

            shown = projection.read(self.root, now=published)
            self.assertEqual(shown["daily_evidence"]["status"], "OBSERVADO")
            self.assertEqual(shown["daily_evidence"]["milestones"]["M1"]["compliance_pct"], 100)
            self.assertEqual(shown["daily_evidence"]["milestones"]["M0"]["compliance_pct"], 80)
            self.assertNotIn("M10", shown["daily_evidence"]["milestones"])
            self.assertNotIn("M11", shown["daily_evidence"]["milestones"])
            self.assertEqual(shown["milestones"]["M11"]["claim_status"], "BLOCKED_BY_POLICY")
            self.assertIsNone(shown["milestones"]["M1"]["compliance_pct"])
            self.assertEqual(shown["summary"]["milestones_green"], 0)

            load_projection = projection.read
            with patch.object(projection, "read", side_effect=lambda *, now: load_projection(self.root, now=published)):
                pages = [BeautifulSoup(build_page(path, query, str(self.db))[0], "html.parser")
                         for path, query in (("/sistema/validacion", {}),
                                             ("/analitica/contrafactuales", {"channel": "receipts"}))]
            groups = []
            for page in pages:
                self.assertIn("4/5 criterios acreditados", page.select_one('[data-daily-progress="M0"]').get_text())
                self.assertIn("4/4 criterios acreditados", page.select_one('[data-daily-progress="M1"]').get_text())
                self.assertIsNone(page.select_one('[data-daily-progress="M11"]'))
                node = page.select_one("#validation-M1-dialog [data-evidence-kind='daily-criterion']"
                                       "[data-criterion='real_orders_sent=0']")
                self.assertEqual(node["data-status"], "VERIFICADO")
                self.assertEqual(node["data-observed-at"], cut.isoformat())
                self.assertEqual(node["data-source-sha"], release["candidate_sha"])
                self.assertEqual(node["data-deployment-sha"], release["deployment_sha"])
                groups.append([n.attrs for n in page.select("[data-evidence-kind^='daily-']")])
            self.assertEqual(*groups)
        self.assertEqual(projection.snapshot_path(self.root).read_bytes(), campaign)
        self.assertEqual(ledger_path(self.root).read_bytes(), ledger)

    def test_daily_producer_does_not_credit_nonzero_stale_or_foreign_safety(self):
        cut = datetime(2026, 12, 8, 22, 48, tzinfo=timezone.utc)

        def refresh():
            with patch.object(projection, "datetime") as clock:
                clock.now.return_value = cut
                return projection.refresh(self.root, full_verify=False, daily_audit=True)

        self.mark_session(cut, real_orders=1)
        bad = refresh()["milestones"]["M1"]
        self.assertEqual(bad["criteria_status"]["real_orders_sent=0"], "INCUMPLIDO")
        self.assertEqual(bad["state"], "RED")
        self.assertNotEqual(bad["claim_status"], "VERIFIED_CURRENT")
        self.mark_session(cut, heartbeat=cut - timedelta(minutes=10))
        stale = refresh()["milestones"]["M1"]
        self.assertEqual(stale["criteria_status"]["real_orders_sent=0"], "NO_VERIFICADO")
        self.assertEqual(stale["criteria_status"]["PRODUCTION_PAPER"], "NO_VERIFICADO")
        self.assertNotEqual(stale["claim_status"], "VERIFIED_CURRENT")
        self.mark_session(cut)
        with patch.dict("os.environ", {"POROTA_BUILD_SHA": "f" * 40}):
            foreign = refresh()["milestones"]["M1"]
        self.assertTrue(all(status == "NO_VERIFICADO" for status in foreign["criteria_status"].values()))
        self.assertNotEqual(foreign["claim_status"], "VERIFIED_CURRENT")

    def test_rootless_preopen_snapshot_refreshes_the_new_art_days_compact_reading(self):
        import io
        import subprocess
        import sys
        from contextlib import redirect_stdout

        import az_maintenance_job
        import rc6_snapshot
        from scripts.porota_rootless_jobs import DOCKER_JOBS

        previous = datetime(2026, 12, 4, 21, 25, tzinfo=timezone.utc)
        prior_release_cut = datetime(2026, 12, 9, 2, 34, tzinfo=timezone.utc)
        preopen = datetime(2026, 12, 9, 13, 10, tzinfo=timezone.utc)
        self.mark_session(previous)
        self.publish(previous)
        campaign = projection.snapshot_path(self.root).read_bytes()
        ledger = ledger_path(self.root).read_bytes()
        with patch.object(projection, "datetime") as clock:
            clock.now.return_value = prior_release_cut
            projection.refresh(self.root, full_verify=False, daily_audit=True)
        self.mark_session(preopen)
        self.assertEqual(projection.read(self.root, now=preopen)["daily_evidence"]["status"], "NO_VERIFICADO")

        compact = projection.snapshot_path(self.root).with_name(projection.COMPACT_NAME)
        foreign = json.loads(compact.read_text())
        foreign.update(generated_at=preopen.isoformat(), release={**RELEASE, "deployment_sha": "f" * 40})
        self.write_json(compact, foreign)
        self.assertEqual(projection.read(self.root, now=preopen)["daily_evidence"]["status"], "NO_VERIFICADO")

        role, (command,) = DOCKER_JOBS["porota-snapshot-preopen-rc6.service"]
        self.assertEqual(role, "dashboard")
        self.assertEqual(command, ("python", "/app/rc6_snapshot.py", "--phase", "preopen"))
        stdout = io.StringIO()
        observed_at = preopen + timedelta(seconds=1)
        published_at = preopen + timedelta(seconds=2)

        def worker(args, **kwargs):
            if args[-1] == "validation_projection":
                self.assertEqual(Path(args[-2]).name, "az_maintenance_job.py")
                self.assertLessEqual(kwargs["timeout"], 45)
                with patch.object(projection, "datetime") as clock:
                    clock.now.side_effect = [observed_at, published_at]
                    az_maintenance_job.run("validation_projection")
            else:
                self.assertEqual(args[-2:], ["-m", "rc6_preopen_freshness_audit"])
            return subprocess.CompletedProcess(args, 0)

        with patch.object(sys, "argv", list(command[1:])), \
             patch.dict("os.environ", {"POROTA_VALIDATION_ROOT": str(self.root)}), \
             patch.object(rc6_snapshot, "datetime") as clock, \
             patch.object(rc6_snapshot, "_request_state", return_value={"state": {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0}}), \
             patch.object(rc6_snapshot, "write_snapshot"), \
             patch.object(rc6_snapshot.subprocess, "run", side_effect=worker), redirect_stdout(stdout):
            clock.now.return_value = preopen
            self.assertEqual(rc6_snapshot.main(), 0)

        daily = projection.read(self.root, now=published_at)["daily_evidence"]
        self.assertEqual(daily["status"], "OBSERVADO")
        self.assertEqual(daily["observed_at"], published_at.isoformat())
        self.assertEqual(daily["release"], RELEASE)
        timers = daily["milestones"]["M0"]["criteria_evidence"]["timers"]
        self.assertEqual(timers["status"], "VERIFICADO")
        self.assertEqual(timers["observed_at"], preopen.isoformat())
        self.assertEqual(daily["milestones"]["M1"]["criteria_evidence"]["real_orders_sent=0"]["observed_at"],
                         preopen.isoformat())
        self.assertEqual(json.loads(stdout.getvalue())["validation_projection_worker"], "COMPLETED")
        self.assertEqual(projection.snapshot_path(self.root).read_bytes(), campaign)
        self.assertEqual(ledger_path(self.root).read_bytes(), ledger)

    def test_live_m0_accepts_renewed_export_without_changing_the_earlier_daily_receipt(self):
        self.mark_session(self.now)
        self.publish(self.now)
        scheduler_path = self.data / "scheduler" / "systemd_timers.json"
        value = json.loads(scheduler_path.read_text())
        value["recorded_at"] = (self.now - timedelta(hours=3)).isoformat()
        self.write_json(scheduler_path, value)
        with patch.object(projection, "datetime") as clock:
            clock.now.return_value = self.now
            projection.refresh(self.root, full_verify=False, daily_audit=True)
        compact = projection.snapshot_path(self.root).with_name(projection.COMPACT_NAME)
        previous = compact.read_bytes()

        renewed = self.now + timedelta(minutes=11)
        self.mark_session(renewed)
        shown = projection.read(self.root, now=renewed)
        technical = shown["technical_evidence"]["M0"]["timers"]
        daily = shown["daily_evidence"]["milestones"]["M0"]["criteria_evidence"]["timers"]
        self.assertEqual((technical["status"], technical["observed_at"], technical["deployment_sha"]),
                         ("VERIFICADO", renewed.isoformat(), RELEASE["deployment_sha"]))
        self.assertEqual((daily["status"], daily["observed_at"]), ("STALE", value["recorded_at"]))
        self.assertEqual(compact.read_bytes(), previous)

    def test_preopen_validation_timeout_or_unsafe_state_cannot_replace_snapshot_result(self):
        import io
        import subprocess
        import sys
        from contextlib import redirect_stdout

        import rc6_snapshot

        preopen = datetime(2026, 12, 9, 13, 10, tzinfo=timezone.utc)
        cases = ((preopen, 0, "VERIFIED", 0, "NO_VERIFICADO", 2),
                 (preopen, 1, "INSUFFICIENT_EVIDENCE", 2, "BLOQUEADO", 1),
                 (preopen + timedelta(hours=1), 0, "VERIFIED", 0, "NOT_DUE", 0))

        def worker(args, **kwargs):
            if args[-1] == "validation_projection":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return subprocess.CompletedProcess(args, 0)

        for stamp, real_orders, snapshot_status, exit_code, publication, children in cases:
            with self.subTest(stamp=stamp, real_orders=real_orders):
                json_output = io.StringIO()
                state = {"state": {"mode": "PRODUCTION_PAPER", "real_orders_sent": real_orders}}
                with patch.object(sys, "argv", ["rc6_snapshot.py", "--phase", "preopen"]), \
                     patch.object(rc6_snapshot, "datetime") as clock, \
                     patch.object(rc6_snapshot, "_request_state", return_value=state), \
                     patch.object(rc6_snapshot, "write_snapshot") as write, \
                     patch.object(rc6_snapshot.subprocess, "run", side_effect=worker) as run, redirect_stdout(json_output):
                    clock.now.return_value = stamp
                    self.assertEqual(rc6_snapshot.main(), exit_code)
                self.assertEqual(write.call_args.args[0]["status"], snapshot_status)
                self.assertEqual(json.loads(json_output.getvalue())["validation_projection_worker"], publication)
                self.assertEqual(run.call_count, children)


class Scheduler(unittest.TestCase):
    def test_actual_cadence_and_closed_reuse(self):
        now = datetime(2026, 11, 22, 19, 25, tzinfo=timezone.utc)
        captured = now - timedelta(seconds=400)
        self.assertEqual(scheduler.freshness_budget(captured, now, 32), 855)
        self.assertEqual(scheduler.freshness_budget(captured, now, 2), 315)
        open_at = datetime(2026, 11, 20, 15, 25, tzinfo=timezone.utc)
        self.assertEqual(scheduler.freshness_budget(open_at, open_at, 32), 315)

    def test_monotonic_deadlines_never_invent_a_clock(self):
        now = datetime(2026, 11, 22, 19, 25, tzinfo=timezone.utc)
        self.assertEqual(scheduler.monotonic_target("1min 15s 500ms", wall=now, monotonic=70),
                         now + timedelta(seconds=5.5))
        for value in ("infinity", "0", "11s invalid", "1s", None):
            self.assertIsNone(scheduler.monotonic_target(value, wall=now, monotonic=70))

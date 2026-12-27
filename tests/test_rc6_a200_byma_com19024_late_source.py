"""A200 late SOURCE-only contract, amended by BYMA COM19031 on 28-Oct-2026.

Current authority, effective 02-Nov-2026 and explicitly replacing COM19024:
https://cdn.prod.website-files.com/6697a441a50c6b926e1972e0/6ae39100dbd9381f5489d706_BYMA-COM19031-Horarios_Negociacion_liquidacion_recepcion_de_informacion.pdf
PDF SHA256: fe31c7baf8c51692e4bbbcc9138455563025964e9ae7178337c3c55990df6af0

Historical A200 authority (BYMA, 22-Sep-2026, superseded):
https://cdn.prod.website-files.com/6697a441a50c6b926e1972e0/6ab2dda27ea9e2c80e659a15_BYMA-COM19024-Horarios_de_Negociacion_Liquidacion_Recepcion-v2.pdf
PDF SHA256: 243aa692439f225d02ed1aac9648a6b224df8cab5a1bc18f3f05f20bcfe4ab98

RV contado 24h and regular options/plazos close at 18:00; contado inmediato,
cauciones and fixed income close at 17:00. Futures have subtype-specific
hours, so the generic quote collector must never extend them by analogy.
PPT/SENEBI intraday operations close at 17:30, not the regular T+1 close.
"""

from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import iol_shadow_collector_rc6 as windows
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from scripts import rc6_iol_shadow_collect as collector
from scripts import rc6_source_cycle_dispatch as dispatch


ART = ZoneInfo("America/Argentina/Buenos_Aires")


def local(day, hour, minute=30, month=11):
    return datetime(2026, month, day, hour, minute, tzinfo=ART)


class BymaLateSourceTest(unittest.TestCase):
    def setUp(self):
        # Stage/date tests provide a synthetic custody permit only in QA.
        proof = patch.object(dispatch, "_paper_zero", return_value=None)
        proof.start()
        self.addCleanup(proof.stop)
        directory = tempfile.TemporaryDirectory(prefix="rc6-com19024-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.market = self.root / "market"
        self.market.mkdir()
        self.db = self.root / "paper.db"
        with sqlite3.connect(self.db) as connection:
            connection.executescript("""
                CREATE TABLE observer_state (id INTEGER, mode TEXT, real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
                CREATE TABLE financial_instrument_catalog (
                    ticker TEXT, instrument_type TEXT, market TEXT,
                    currency TEXT, settlement TEXT, settlement_source TEXT,
                    status TEXT, last_seen_at TEXT);
                CREATE TABLE iol_catalog_receipts(
                    ticker TEXT, instrument_type TEXT, market TEXT, currency TEXT, settlement TEXT,
                    asset_received_at TEXT, settlement_received_at TEXT, asset_sha256 TEXT,
                    settlement_sha256 TEXT, rejected_at TEXT,
                    PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
            """)

    def insert(self, ticker, family, settlement="A-24HS", *, market="BYMA",
               currency="ARS", source="PPI_FIELD", status="AVAILABLE", native=False):
        from rc6_iol_catalog_receipt import CatalogReceipt, persist
        key = (ticker, family, market, currency, settlement)
        stamp = local(2, 15).isoformat()
        with sqlite3.connect(self.db) as connection:
            connection.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?)",
                               (*key, source, status, local(2, 12).isoformat()))
            if native:
                persist(connection, CatalogReceipt(key, stamp, stamp, "a"*64, "b"*64), local(2, 16))

    def eligible(self, *, scope="OPERATIONAL", env=None):
        with patch.object(collector, "DEFAULT_DB", str(self.db)), patch.dict(
                os.environ, {"POROTA_IOL_SHADOW_UNIVERSE": "",
                             "POROTA_IOL_EVIDENCE_UNIVERSE": "", **(env or {})}, clear=False), patch.object(
                             collector, "DEFAULT_ROOT", self.market):
            return collector._late_verified_universe_with_source(local(2, 17), scope)

    def test_effective_date_and_segment_specific_close(self):
        self.assertFalse(windows.is_late_observation_window(local(30, 17, month=10)))
        self.assertFalse(windows.is_late_observation_window(local(1, 17)))
        self.assertFalse(windows.is_late_observation_window(local(2, 16, 59)))
        self.assertTrue(windows.is_late_observation_window(local(2, 17)))
        self.assertFalse(windows.is_late_observation_window(local(2, 18, 0)))
        self.assertFalse(windows.is_late_observation_window(
            datetime(2027, 1, 4, 17, 30, tzinfo=ART)))
        for family in ("ACCIONES", "CEDEARS", "OPCIONES"):
            self.assertTrue(windows.is_verified_late_contract_window(
                local(2, 17), family=family, market="BYMA",
                settlement="A-24HS", native_receipt=True))
        for family, settlement, market, source in (
            ("ACCIONES", "A-24HS", "BYMA", "PPI_FIELD"),
            ("ACCIONES", "INMEDIATA", "BYMA", "IOL_NATIVE_RECEIPT"),
            ("ACCIONES", "A-24HS", "BYMA", "REQUEST_CANDIDATE"),
            ("ACCIONES", "A-24HS", "NASDAQ", "IOL_NATIVE_RECEIPT"),
            ("BONOS", "A-24HS", "BYMA", "IOL_NATIVE_RECEIPT"),
            ("CAUCIONES", "A-24HS", "BYMA", "IOL_NATIVE_RECEIPT"),
            ("FUTUROS", "A-24HS", "BYMA", "IOL_NATIVE_RECEIPT"),
            ("FUTUROS_DOLAR", "A-24HS", "BYMA", "IOL_NATIVE_RECEIPT"),
        ):
            self.assertFalse(windows.is_verified_late_contract_window(
                local(2, 17), family=family, market=market,
                settlement=settlement, native_receipt=source == "IOL_NATIVE_RECEIPT",
                settlement_source=source))

    def test_late_catalog_requires_exact_identity_and_filters_collisions(self):
        self.insert("AAA", "ACCIONES", native=True)
        self.insert("AAA", "ACCIONES", "INMEDIATA")  # allowed T+1 remains exact
        self.insert("AAPL", "CEDEARS", source="REQUEST_CANDIDATE", native=True)
        self.insert("CALL1", "OPCIONES", native=True)
        self.insert("CI", "ACCIONES", "INMEDIATA")
        self.insert("BOND", "BONOS", native=True)
        self.insert("PESO1", "CAUCIONES")
        self.insert("DLR", "FUTUROS")
        self.insert("UNVERIFIED", "ACCIONES", source="REQUEST_CANDIDATE")
        self.insert("LEGACY_ONLY", "ACCIONES")
        self.insert("MISSING_CURRENCY", "ACCIONES", currency="UNKNOWN")
        self.insert("FOREIGN", "ACCIONES", market="NASDAQ")
        self.insert("AMBIG", "ACCIONES", currency="ARS", native=True)
        self.insert("AMBIG", "ACCIONES", currency="USD")
        self.assertEqual(self.eligible(),
                         (["AAA", "AAPL", "CALL1"], "IOL_NATIVE_EXACT_BYMA_T1_LATE_SESSION"))
        self.assertEqual(self.eligible(env={"POROTA_IOL_SHADOW_UNIVERSE": "AAA,CI,DLR"}),
                         (["AAA"], "IOL_NATIVE_EXACT_BYMA_T1_LATE_SESSION"))
        self.assertEqual(self.eligible(scope="AUDIT_ALL", env={
            "POROTA_IOL_EVIDENCE_UNIVERSE": "CALL1,BOND,DLR"}),
            (["CALL1"], "IOL_NATIVE_EXACT_BYMA_T1_LATE_SESSION"))

    def test_no_catalog_or_verified_identity_means_no_oauth_construction(self):
        with patch.object(collector, "DEFAULT_DB", str(self.db)), patch.object(
                collector, "IOLGatewayReferenceClient", side_effect=AssertionError("provider used")):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(collector.main(local(2, 17)), 0)
            self.assertIn("IOL_SHADOW_COLLECTION=NOT_DUE_LATE_NO_VERIFIED_T1", output.getvalue())
            self.assertEqual(list(self.market.iterdir()), [])

    def test_verified_late_main_uses_only_t1_and_no_refresh_client(self):
        self.insert("AAA", "ACCIONES", native=True)
        self.insert("CI", "ACCIONES", "INMEDIATA")
        observed = []

        def no_network_batch(symbols, client, **kwargs):
            observed.append((list(symbols), type(client).__name__, kwargs.get("root")))
            self.assertIsInstance(client, IOLGatewayReferenceClient)
            self.assertEqual(client.consumer, "collector")
            self.assertFalse(client.allow_renew)
            return {"symbols": [], "progress": {"ready": 1, "completed": 1}}

        with patch.object(collector, "DEFAULT_DB", str(self.db)), patch.object(
                collector, "DEFAULT_ROOT", self.market), patch.dict(os.environ, {
                    "POROTA_IOL_SHADOW_UNIVERSE": "", "POROTA_IOL_SHADOW_SCOPE": "OPERATIONAL"}), patch.object(
                collector, "_rotation", return_value=(["AAA"], 0, {})), patch.object(
                collector, "_commit_rotation", return_value={"seen": ["AAA"]}), patch.object(
                collector, "_primary_snapshot", return_value=({}, {})), patch.object(
                collector, "run_batch", side_effect=no_network_batch), patch.object(
                collector, "_publish_progress", return_value={
                    "symbols": [], "progress": {"ready": 1, "completed": 1}}), patch.object(
                collector, "consolidate", return_value={"decision_effect": "OBSERVE_ONLY"}), patch.object(
                collector.family_reference, "collect", side_effect=AssertionError("family calls not allowed")), patch.object(
                IOLGatewayReferenceClient, "owner_status", return_value={"authenticated": True}):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(collector.main(local(2, 17)), 0)
        self.assertEqual(observed, [(["AAA"], "IOLGatewayReferenceClient", self.market)])
        self.assertIn("LATE_T1_ONLY=true", output.getvalue())

    def test_late_oauth_client_denies_refresh_write_and_401_rotation(self):
        client = IOLRestReadOnly(self.root, allow_renew=False, clock=lambda: 100)
        token = client.store
        token.write_text(json.dumps({"access_token": "fixture-access-token", "renew_at": 1}), encoding="utf-8")
        token.chmod(0o600)
        before = token.read_bytes()
        with patch.object(client, "_request", side_effect=AssertionError("renewal forbidden")):
            with self.assertRaisesRegex(IOLRestError, "IOL_REST_AUTH_ON_HOLD"):
                client.authenticate()
        self.assertEqual(token.read_bytes(), before)

    def test_late_403_circuit_allows_at_most_one_transport_attempt_per_process(self):
        client = IOLRestReadOnly(self.root, allow_renew=False, clock=lambda: 100)
        client.active = {"access_token": "fixture-access-token", "renew_at": 200}
        with patch.object(client, "_request", side_effect=IOLRestError("IOL_REST_HTTP_ERROR", status_code=403)) as rpc:
            with self.assertRaisesRegex(IOLRestError, "IOL_REST_HTTP_ERROR"):
                client.call("get_asset_quote", {"symbol": "AAA", "term": "t1"})
            with self.assertRaisesRegex(IOLRestError, "IOL_REST_AUTH_ON_HOLD"):
                client.call("get_asset_quote", {"symbol": "BBB", "term": "t1"})
            with self.assertRaisesRegex(IOLRestError, "IOL_REST_CAPABILITY_UNVERIFIED"):
                client.call("place_order", {})
            self.assertEqual(rpc.call_count, 1)

    def test_dispatcher_only_runs_optional_iol_stage_after_seventeen(self):
        calls = []

        def runner(command, **kwargs):
            calls.append(Path(command[1]).name)
            target = self.market / "iol_shadow_latest.json"
            temp = target.with_suffix(".new")
            temp.write_text("{}", encoding="utf-8")
            os.replace(temp, target)
            return SimpleNamespace(returncode=0, stdout="IOL_SHADOW_COLLECTION=COMPLETE READY=1\n")

        result = dispatch.run_cycle(now=local(2, 17), db=self.db,
                                    market_root=self.market, lock=self.root / "lock", runner=runner)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(result["stages"], {"iol": "OK"})
        self.assertEqual(calls, ["rc6_iol_shadow_collect.py"])
        self.assertEqual(result["reason"], "COM19031_EXACT_LATE_T1_OBSERVE_ONLY")
        self.assertFalse((self.market / "rc6_public_sources_latest.json").exists())

    def test_no_late_contract_and_pre_effective_date_never_call_provider(self):
        calls = []

        def not_due(command, **kwargs):
            calls.append(Path(command[1]).name)
            return SimpleNamespace(returncode=0,
                stdout="IOL_SHADOW_COLLECTION=NOT_DUE_LATE_NO_VERIFIED_T1 SOURCE=EMPTY\n")

        before = dispatch.run_cycle(now=local(30, 17, month=10), db=self.db,
                                    market_root=self.market, lock=self.root / "lock", runner=not_due)
        self.assertEqual(before["status"], "NOT_DUE")
        self.assertEqual(calls, [])
        after = dispatch.run_cycle(now=local(2, 17), db=self.db,
                                   market_root=self.market, lock=self.root / "lock", runner=not_due)
        self.assertEqual(after["status"], "NOT_DUE")
        self.assertEqual(after["stages"], {"iol": "NOT_DUE_LATE_EXACT_CONTRACT"})
        self.assertEqual(calls, ["rc6_iol_shadow_collect.py"])

    def test_timer_extended_only_as_checked_source_window(self):
        timer = (Path(__file__).resolve().parents[1] /
                 "systemd/porota-iol-shadow-collector-rc6.timer").read_text(encoding="utf-8")
        self.assertIn("17:*:00 America/Argentina/Buenos_Aires", timer)
        self.assertTrue(dispatch.phase_status(local(2, 17), "late_source")[0])
        self.assertFalse(dispatch.phase_status(local(30, 17, month=10), "late_source")[0])
        self.assertFalse(dispatch.phase_status(local(2, 18, 0), "late_source")[0])
        self.assertFalse(dispatch.phase_status(
            datetime(2027, 1, 4, 17, 30, tzinfo=ART), "late_source")[0])


if __name__ == "__main__":
    unittest.main()

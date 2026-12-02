"""The integrity popup attributes coverage only to a verified generation."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from bs4 import BeautifulSoup

from rc6_shadow_runtime.persistence import EvidenceFiles, digest
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Store


AT = datetime(2026, 12, 1, 22, tzinfo=timezone.utc)


class CoverageViewTests(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.shadow = self.directory / "shadow"
        self.enterContext(patch.dict("os.environ", {
            "POROTA_SHADOW_RUNTIME_ROOT": str(self.shadow),
            "POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
        }))
        self.enterContext(patch.object(routes, "Store", lambda path: Store(path, now=AT)))

    def evidence(self):
        html, _ = routes.build_page("/sistema/evidencia", {}, self.directory / "paper.db")
        return BeautifulSoup(html, "html.parser").select_one("#terminal-content")

    def test_partial_observations_are_visible_in_evidence_popup(self):
        cases = (
            ({"observation_read_truncated": True}, "Parcial"),
            ({"observation_read_truncated": False}, "Completa en el universo leído"),
            ({}, "El informe no acredita si se truncó la muestra."),
            (["legacy"], "El informe no acredita si se truncó la muestra."),
        )
        for offset, (quality, expected) in enumerate(cases, start=1 - len(cases)):
            with self.subTest(quality=quality):
                at = AT + timedelta(seconds=offset)
                facts = {"as_of": at.isoformat(), "phase": "CLOSED", "status": "SHADOW_OBSERVING",
                         "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
                report = {**facts, "input_quality": quality}
                status = {**facts, "report_digest": digest(report), "configuration_fingerprint": "b" * 64}
                with EvidenceFiles(self.shadow) as files:
                    receipt = files.publish_generation(report, status)
                    files.write("status.json", status)

                content = self.evidence()
                dialog = content.select_one("#sistema-evidencia-dialog")
                self.assertIsNotNone(dialog)
                self.assertIsNotNone(content.select_one("button[aria-controls='sistema-evidencia-dialog']"))
                label = dialog.find("dt", string="Cobertura de observaciones")
                self.assertEqual(label.find_next_sibling("dd").get_text(strip=True), expected)
                self.assertIn(receipt["generation_id"], dialog.get_text())

    def test_unpublished_cut_cannot_attest_coverage(self):
        content = self.evidence()
        self.assertIn("No hay un manifiesto íntegro", content.get_text())
        self.assertIsNone(content.select_one("#sistema-evidencia-dialog"))

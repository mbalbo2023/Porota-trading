"""A target-year marker outside BYMA decision text is not a complete stage."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import rc6_reference_renewal as renewal
from scripts import rc6_byma_morning_watch as watch

NOW = datetime.fromisoformat("2027-01-04T09:30:00-03:00")


def calendar(*, before="", inside="", after="", heading="Calendario bursátil 2026"):
    return (
        "<html>" + before + "<h1>" + heading + "</h1>"
        + "<p>Ruedas y feriados</p>" + inside
        + "<footer>Pie " + after + "</footer></html>"
    ).encode()


class ReferenceDecisionYear(unittest.TestCase):
    def capture(self, body):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = renewal.renew_once(
                root, NOW, fetch=lambda url, headers, cap: renewal.Response(200, url, {}, body))
            self.assertEqual((root / "reference_renewal" / "byma-calendar.html").read_bytes(), body)
            self.assertEqual(result["sha256"], sha256(body).hexdigest())
            self.assertIs(result["reference_only"], True)
            self.assertIs(result["entry_authority"], False)
            self.assertEqual(result["real_orders_sent"], 0)
            return result["status"]

    def test_year_outside_visible_decision_is_incomplete(self):
        cases = {
            "meta": calendar(before='<meta name="copyright" content="2027">'),
            "navigation": calendar(before="<nav>2027</nav>"),
            "footer": calendar(after="2027"),
            "comment": calendar(inside="<!-- 2027 -->"),
            "script": calendar(inside="<script>const analytics = 2027;</script>"),
            "attribute": calendar(inside='<p data-id="2027">sin calendario nuevo</p>'),
            "template": calendar(inside="<template>2027</template>"),
            "mismatched_hidden_close": calendar(inside="<template></noscript>2027</template>"),
            "iframe": calendar(inside="<iframe>2027</iframe>"),
            "textarea": calendar(inside="<textarea>2027</textarea>"),
            "svg": calendar(inside="<svg><text>2027</text></svg>"),
            "partial_integer": calendar(inside="<p>identificador 120270</p>"),
            "partial_word": calendar(inside="<p>identificador ID2027X</p>"),
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.capture(body), "SOURCE_INCOMPLETE_STAGED")

    def test_visible_year_keeps_stage_review_only(self):
        for body in [
            calendar(heading="Calendario bursátil 2027"),
            calendar(heading="Calendario bursátil", inside="<div>1 de enero Viernes AÑO NUEVO 2027 (1)</div>"),
            calendar(heading="Calendario bursátil 20&#50;7"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.capture(body), "STAGED_REVIEW_REQUIRED")

    def test_history_signature_retains_legacy_default(self):
        body = calendar(inside="<template>2027</template>")
        # Existing historical parser intentionally includes template text.
        # Renewal classification is stricter without revising approved hashes.
        legacy = watch._stable_page_signature(body)
        self.assertEqual(legacy["scope"], "h1-to-footer-v2")
        self.assertEqual(legacy["sha256"], "585e1c1008ff2225ec3992425d54a187ad3a597239f0d5b396e53d2b76882941")


if __name__ == "__main__":
    unittest.main()

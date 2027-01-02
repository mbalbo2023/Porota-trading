"""Authority watch must fingerprint visible decision content after fake boundaries."""
import unittest

from scripts.rc6_byma_morning_watch import _decision_body, _stable_page_signature


def page(date, prefix="", inside=""):
    return (
        "<html><nav>Navegación</nav>" + prefix
        + "<h1>Calendario bursátil</h1>" + inside
        + "<table><tr><td>" + date + "</td></tr></table>"
        + "<footer>Contacto</footer></html>"
    ).encode()


class DecisionRealBoundaries(unittest.TestCase):
    def test_fake_footer_cannot_hide_calendar_change(self):
        for false_footer in (
            "<!-- <footer> template for footer omitted -->",
            "<script>const layout = '<footer>hidden';</script>",
            "<style>body:after { content: '<footer>'; }</style>",
            "<div data-example='<footer>'></div>",
            "<template><footer>placeholder</footer></template>",
            "<noscript><footer>fallback</footer></noscript>",
            "<svg><footer>foreign</footer></svg>",
            "<textarea><footer>literal text</footer></textarea>",
            "<iframe><footer>fallback content</footer></iframe>",
        ):
            with self.subTest(false_footer=false_footer):
                a = _stable_page_signature(page("24 de diciembre", inside=false_footer))
                b = _stable_page_signature(page("31 de diciembre", inside=false_footer))
                self.assertNotEqual(a["sha256"], b["sha256"])

    def test_fake_heading_cannot_shift_decision_boundary(self):
        normal = _decision_body(page("24 de diciembre"))
        for false_heading in (
            "<!-- <h1>hidden</h1> -->",
            "<script>const layout = '<h1>hidden';</script>",
            "<div data-example='<h1>'></div>",
            "<template><h1>placeholder</h1></template>",
            "<textarea><h1>literal text</h1></textarea>",
        ):
            with self.subTest(false_heading=false_heading):
                self.assertEqual(_decision_body(page("24 de diciembre", prefix=false_heading)), normal)

    def test_missing_actual_boundaries_fails_closed(self):
        for body in (
            b"<h1>Calendar</h1><!-- <footer>fake</footer> -->",
            b"<!-- <h1>hidden</h1> --><footer>real</footer>",
            b"<script>const h = '<h1>hidden';</script><footer>real</footer>",
        ):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "BYMA_DECISION_BOUNDARY_MISSING"):
                _decision_body(body)

    def test_valid_page_retains_exact_legacy_content_slice(self):
        body = b'<html>\r\n<h1 title="X">Heading</h1>\n<main>Text</main>\r\n<footer>End</footer></html>'
        self.assertEqual(_decision_body(body), b'<h1 title="X">Heading</h1>\n<main>Text</main>\r\n')


if __name__ == "__main__":
    unittest.main()

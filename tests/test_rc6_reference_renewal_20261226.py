"""Public-only staged reference capture; every HTTP response is synthetic."""
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from ak_byma_calendar import es_dia_habil_operativo, FUENTE_OFICIAL
from rc6_cafci_fci_reference import SOURCE_URL
from scripts import rc6_reference_renewal as renewal

A3_PDF_2026 = "https://a3mercados.com.ar/wp-content/uploads/2025/12/Calendario-Futuros-y-Opciones-2026-2-2.pdf"
A3_PDF_2027 = "https://a3mercados.com.ar/wp-content/uploads/2026/12/Calendario-Futuros-y-Opciones-2027.pdf"


def at(day, minute=30):
    return datetime.fromisoformat(f"{day}T09:{minute:02d}:00-03:00")


def html(year):
    return f"<html><h1>Calendario bursátil {year}</h1><p>Ruedas y feriados</p><footer>Pie</footer></html>".encode()


def a3(*links):
    return ("<html>" + "".join(f'<a href="{value}">Calendario</a>' for value in links) + "</html>").encode()


def synthetic_xlsx(day):
    # Exact deployed parser, minimal valid synthetic schema; zero live prices.
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    tree = ET.Element(ns + "worksheet")
    table = ET.SubElement(tree, ns + "sheetData")
    headers = {1:"Fondo",5:"Fecha",6:"Valor (mil cuotapartes)",19:"Codigo CNV",
               21:"Código CAFCI",24:"Sociedad Gerente",30:"Comision Ingreso",
               34:"Comision Rescate",37:"Moneda Fondo",38:"Plazo Liq."}
    values = {1:"Fondo sintético - Clase A",5:datetime.fromisoformat(day).strftime("%d/%m/%y"),
              6:"1000",19:"1935",21:"6489",24:"Gestora sintética",
              30:"0",34:"0",37:"ARS",38:"1",44:"1000"}
    def column(i):
        s = ""
        while i:
            i, rem = divmod(i - 1, 26)
            s = chr(65 + rem) + s
        return s
    for n, fields in ((8, headers), (12, values)):
        row = ET.SubElement(table, ns + "row", {"r": str(n)})
        for c, value in fields.items():
            is_text = n == 8 or c in {1,5,24,37}
            cell = ET.SubElement(row, ns + "c", {"r":column(c)+str(n), "t":"inlineStr" if is_text else "n"})
            node = ET.SubElement(cell, ns + "is") if is_text else cell
            ET.SubElement(node, ns + ("t" if is_text else "v")).text = value
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("xl/worksheets/sheet1.xml", ET.tostring(tree))
    return stream.getvalue()


class RenewalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []
        self.responses = {}

    @property
    def stage(self):
        return self.root / "reference_renewal"

    def fetch(self, url, headers, cap):
        self.calls.append((url, headers, cap))
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response

    def capture(self, moment):
        receipt = renewal.renew_once(self.root, moment, fetch=self.fetch)
        self.assertIs(receipt["reference_only"], True)
        self.assertIs(receipt["entry_authority"], False)
        self.assertEqual(receipt["real_orders_sent"], 0)
        return receipt

    def response(self, url, payload, status=200, **headers):
        self.responses[url] = renewal.Response(status, url, headers, payload)

    def state(self):
        return json.loads((self.stage/"state.json").read_text())["sources"]

    def calendars(self, year):
        self.response(FUENTE_OFICIAL, html(year), ETag='"byma"')
        self.response(renewal.A3_INDEX, a3(A3_PDF_2026 if year == 2026 else A3_PDF_2027))
        self.response(A3_PDF_2026 if year == 2026 else A3_PDF_2027, b"%PDF-1.5\nsynthetic\n%%EOF")

    def cafci(self, day, modified):
        self.response(SOURCE_URL, synthetic_xlsx(day), **{
            "Content-Disposition": f'attachment; filename="{day.replace("-", "")}_Planilla_Diaria_A.xlsx"',
            "Last-Modified": modified, "ETag": '"cafci"'})

    def test_audited_holiday_weekend_outside_window_no_io(self):
        for instant in (at("2026-12-25"), at("2026-12-26"),
                        datetime.fromisoformat("2026-10-26T10:30:00-03:00")):
            self.assertEqual(self.capture(instant)["status"], "NOT_DUE")
        self.assertFalse(self.stage.exists())
        self.assertEqual(self.calls, [])

    def test_unknown_calendar_year_bootstraps_reference_not_admission(self):
        self.calendars(2027)
        day = at("2027-01-04")
        self.assertFalse(es_dia_habil_operativo(day.date()))
        self.assertEqual(self.capture(day)["target"], 2027)
        self.assertEqual(self.capture(day)["source"], "A3_INDEX")
        self.assertEqual(self.capture(day)["source"], "A3_CALENDAR")
        self.assertEqual(self.capture(day)["status"], "NOT_DUE")
        self.assertEqual([x[0] for x in self.calls], [FUENTE_OFICIAL, renewal.A3_INDEX, A3_PDF_2027])
        self.assertFalse((self.stage/"cafci.xlsx").exists())
        self.assertFalse(es_dia_habil_operativo(day.date()))  # staged PDF is never authority

    def test_missing_next_year_link_does_not_guess_or_block_cafci(self):
        self.response(FUENTE_OFICIAL, html(2026))
        self.response(renewal.A3_INDEX, a3(A3_PDF_2026,
                      A3_PDF_2027.replace("a3mercados.com.ar", "example.org")))
        self.cafci("2026-12-23", "Wed, 23 Dec 2026 23:20:00 GMT")
        day = at("2026-12-28")
        self.assertEqual(self.capture(day)["status"], "SOURCE_INCOMPLETE_STAGED")
        self.assertEqual(self.capture(day)["status"], "SOURCE_INCOMPLETE_STAGED")
        report = self.capture(day)
        self.assertEqual((report["source"], report["target"], report["status"]),
                         ("CAFCI", "2026-12-23", "STAGED_REVIEW_REQUIRED"))
        self.assertEqual(self.capture(day)["status"], "NOT_DUE")
        self.assertEqual(len(self.calls), 3)
        self.assertFalse((self.stage/"a3-calendar.pdf").exists())

    def test_durable_claim_survives_failed_request_no_same_day_retry(self):
        self.responses[FUENTE_OFICIAL] = OSError("simulated HTTP failure")
        self.response(renewal.A3_INDEX, a3(A3_PDF_2027))
        self.response(A3_PDF_2027, b"%PDF-1.4\n%%EOF")
        self.cafci("2026-12-23", "Wed, 23 Dec 2026 23:20:00 GMT")
        day = at("2026-12-28")
        def killed(url, headers, cap):
            self.assertEqual(self.state()["BYMA_CALENDAR"]["status"], "CLAIMED")
            raise SystemExit(124)
        with self.assertRaises(SystemExit):
            renewal.renew_once(self.root, day, fetch=killed)
        for minute in (40, 50, 55):
            self.capture(at("2026-12-28", minute))
        self.assertNotIn(FUENTE_OFICIAL, [x[0] for x in self.calls])
        self.capture(at("2026-12-29"))
        self.assertEqual([x[0] for x in self.calls].count(FUENTE_OFICIAL), 1)
        self.assertEqual(self.state()["BYMA_CALENDAR"]["status"], "SOURCE_INCOMPLETE")

    def test_weekly_conditional_304_and_content_dedup_no_raw_rewrite(self):
        self.calendars(2026)
        self.cafci("2026-10-23", "Fri, 23 Oct 2026 23:20:00 GMT")
        day = at("2026-10-26")
        for _ in range(4):
            self.capture(day)
        raw = self.stage/"byma-calendar.html"
        before = raw.stat()
        original = raw.read_bytes()
        self.response(FUENTE_OFICIAL, b"", status=304)
        self.cafci("2026-10-26", "Mon, 26 Oct 2026 23:20:00 GMT")
        self.assertEqual(self.capture(at("2026-10-27"))["source"], "CAFCI")
        self.assertEqual(self.capture(at("2026-10-27"))["status"], "NOT_DUE")
        unchanged = self.capture(at("2026-11-02"))
        self.assertEqual(unchanged["status"], "UNCHANGED")
        self.assertEqual(unchanged["sha256"], sha256(original).hexdigest())
        self.assertEqual(self.calls[-1][1], {"If-None-Match": '"byma"'})
        self.assertEqual((raw.stat().st_ino, raw.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(raw.read_bytes(), original)

    def test_cafci_stale_report_does_not_replace_previous_blob(self):
        self.calendars(2026)
        self.cafci("2026-10-23", "Fri, 23 Oct 2026 23:20:00 GMT")
        day = at("2026-10-26")
        for _ in range(4):
            self.capture(day)
        raw = self.stage/"cafci.xlsx"
        before = raw.stat()
        self.response(SOURCE_URL, b"", status=304)
        stale = self.capture(at("2026-10-27"))
        self.assertEqual(stale["status"], "SOURCE_STALE")
        self.assertEqual(self.state()["CAFCI"]["accepted"]["report_date"], "2026-10-23")
        self.assertEqual((raw.stat().st_ino, raw.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(self.capture(at("2026-10-27", 40))["status"], "NOT_DUE")
        self.cafci("2026-10-27", "Tue, 27 Oct 2026 23:20:00 GMT")
        self.assertEqual(self.capture(at("2026-10-28"))["status"], "STAGED_REVIEW_REQUIRED")
        self.assertEqual(self.state()["CAFCI"]["accepted"]["report_date"], "2026-10-27")

    def test_ambiguous_pdf_and_wrong_response_origin_fail_closed(self):
        self.response(FUENTE_OFICIAL, html(2027))
        self.responses[FUENTE_OFICIAL] = renewal.Response(200, "https://example.org", {}, html(2027))
        self.response(renewal.A3_INDEX, a3(A3_PDF_2027, A3_PDF_2027.replace(".pdf", "-alternative.pdf")))
        day = at("2027-01-04")
        self.assertEqual(self.capture(day)["status"], "SOURCE_INCOMPLETE")
        self.assertEqual(self.capture(day)["status"], "SOURCE_INCOMPLETE_STAGED")
        self.assertEqual(self.capture(day)["status"], "NOT_DUE")
        self.assertFalse((self.stage/"byma-calendar.html").exists())
        self.assertFalse((self.stage/"a3-calendar.pdf").exists())

    def test_corrupt_state_and_alias_never_network(self):
        self.stage.mkdir(mode=0o700)
        bad = self.stage/"state.json"
        bad.write_text("{}")
        bad.chmod(0o600)
        with self.assertRaises(renewal.ReferenceBlocked):
            self.capture(at("2026-10-26"))
        bad.unlink()
        bad.symlink_to("/dev/null")
        with self.assertRaises(OSError):
            self.capture(at("2026-10-26"))
        self.assertEqual(self.calls, [])

    def test_content_unchanged_200_never_rewrites_evidence(self):
        self.calendars(2027)
        self.capture(at("2027-01-04"))
        raw = self.stage/"byma-calendar.html"
        before = raw.stat()
        self.assertEqual(self.capture(at("2027-01-05"))["status"], "UNCHANGED")
        self.assertEqual((raw.stat().st_ino, raw.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))


if __name__ == "__main__":
    unittest.main()

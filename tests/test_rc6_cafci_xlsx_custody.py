"""Adversarial public XLSX coordinates and bounded exact numeric reference."""
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from rc6_cafci_fci_reference import parse_cafci_daily_reference

NS="{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
HEADER={"A":"Fondo","E":"Fecha","F":"Valor (mil cuotapartes)","S":"Codigo CNV",
        "U":"Código CAFCI","X":"Sociedad Gerente","AD":"Comision Ingreso","AH":"Comision Rescate",
        "AK":"Moneda Fondo","AL":"Plazo Liq."}
CLASS={"A":"Fondo sintético","E":"30/10/26","F":"1083.156","S":"1935","U":"6489",
       "X":"Gestora sintética","AD":"0","AH":"0","AK":"ARS","AL":"1"}


def xlsx(*, ref=None, shared=None, nav=None, class_id=None):
    worksheet=ET.Element(NS+"worksheet")
    table=ET.SubElement(worksheet,NS+"sheetData")
    values=dict(CLASS)
    if nav is not None:values["F"]=nav
    if class_id is not None:values["U"]=class_id
    for number,fields in ((8,HEADER),(12,values)):
        row=ET.SubElement(table,NS+"row",r=str(number))
        for column,value in fields.items():
            address=column+str(number)
            if ref and address==ref[0]:address=ref[1]
            if shared is not None and number==12 and column=="A":
                cell=ET.SubElement(row,NS+"c",r=address,t="s")
                ET.SubElement(cell,NS+"v").text=shared
            else:
                cell=ET.SubElement(row,NS+"c",r=address,t="inlineStr")
                ET.SubElement(ET.SubElement(cell,NS+"is"),NS+"t").text=value
    out=BytesIO()
    with ZipFile(out,"w",ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml","<Types/>")
        z.writestr("xl/workbook.xml","<workbook/>")
        z.writestr("xl/worksheets/sheet1.xml",ET.tostring(worksheet))
        if shared is not None:
            strings=ET.Element(NS+"sst")
            for value in ("Fondo sintético","Fondo distinto"):
                ET.SubElement(ET.SubElement(strings,NS+"si"),NS+"t").text=value
            z.writestr("xl/sharedStrings.xml",ET.tostring(strings))
    return out.getvalue()


def parse(payload):
    return parse_cafci_daily_reference(payload,captured_at=datetime(2026,10,31,12,tzinfo=timezone.utc),
        http_last_modified_at=datetime(2026,10,30,23,tzinfo=timezone.utc),
        expected_sha256=sha256(payload).hexdigest(),source_filename="20261030_Planilla_Diaria_A.xlsx")


class CafciXlsxCustody(unittest.TestCase):
    def test_cross_row_header_and_identity_cells_never_alias(self):
        for old,new in (("A8","A12"),("U12","U13"),("F12","F8")):
            with self.subTest(ref=(old,new)),self.assertRaisesRegex(ValueError,"CAFCI_CELL_ROW_MISMATCH"):
                parse(xlsx(ref=(old,new)))

    def test_shared_string_indices_are_unsigned_and_bounded(self):
        for index in ("-1","-2","+1"," 1","2"):
            with self.subTest(index=index),self.assertRaisesRegex(ValueError,"CAFCI_SHARED_STRING_INVALID"):
                parse(xlsx(shared=index))
        good=parse(xlsx(shared="0"))
        self.assertEqual(good.classes[0].class_name,"Fondo sintético")
        self.assertFalse(good.runtime_entry_authority)

    def test_numeric_short_exponent_cannot_expand_beyond_cell_budget(self):
        for params,reason in (({"class_id":"1E501"},"CAFCI_CLASS_ID_INVALID"),
                              ({"nav":"1E-501"},"CAFCI_NAV_PER_THOUSAND_INVALID"),
                              ({"nav":"1E1000000"},"CAFCI_NAV_PER_THOUSAND_INVALID")):
            with self.subTest(params=params),self.assertRaisesRegex(ValueError,reason):
                parse(xlsx(**params))
        # Legitimate Excel scientific decimal notation and standard NAV remain.
        self.assertEqual(str(parse(xlsx(nav="1.083156E3")).classes[0].nav_per_unit),"1.083156")
        self.assertEqual(parse(xlsx(class_id="6.489E3")).classes[0].cafci_class_id,6489)

    def test_renewal_marks_cross_row_report_incomplete_without_publication(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from scripts import rc6_reference_renewal as renewal

        at = datetime.fromisoformat("2026-11-02T09:30:00-03:00")
        pdf = "https://a3mercados.com.ar/wp-content/uploads/2025/12/Calendario-Futuros-y-Opciones-2026-2-2.pdf"
        replies = {
            renewal.FUENTE_OFICIAL: (b"<html><h1>Calendario 2026</h1></html>", {}),
            renewal.A3_INDEX: (f'<html><a href="{pdf}">Calendario</a></html>'.encode(), {}),
            pdf: (b"%PDF-1.5\n%%EOF", {}),
            renewal.SOURCE_URL: (
                xlsx(ref=("U12", "U13")),
                {"Content-Disposition": 'attachment; filename="20261030_Planilla_Diaria_A.xlsx"',
                 "Last-Modified": "Fri, 30 Oct 2026 23:00:00 GMT"}),
        }

        def fetch(url, headers, cap):
            payload, response_headers = replies[url]
            return renewal.Response(200, url, response_headers, payload)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipts = [renewal.renew_once(root, at, fetch=fetch) for _ in range(4)]
            report = receipts[-1]
            self.assertEqual(report["source"], "CAFCI")
            self.assertEqual(report["status"], "SOURCE_INCOMPLETE")
            self.assertIs(report["reference_only"], True)
            self.assertIs(report["entry_authority"], False)
            self.assertEqual(report["real_orders_sent"], 0)
            self.assertFalse((root / "reference_renewal/cafci.xlsx").exists())

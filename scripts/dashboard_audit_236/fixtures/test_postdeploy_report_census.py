"""Local, credential-free regression of the read-only postdeploy ledger census."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from causal_probe import bounded_db
from postdeploy_compare import compare
from postdeploy_source import reports


RECEIPT = "2026-12-02T10:00:00.000001-03:00"
BEFORE = "2026-12-02T18:30:00.000000+05:30"
EQUAL = "2026-12-02T07:00:00.000001-06:00"
AFTER = "2026-12-02T08:00:00.000002-05:00"
PRIVATE = "fixture-private-report-path-and-account"


def comparison(initial, final, ui=0):
    tablet = {"routes": [{"path": "/analitica/reportes", "weekly_ia_rows": ui}]}
    return compare({}, tablet, {"evidence": {"report_registry": initial}},
                   {"evidence": {"report_registry": final}})["checks"]["weekly_ai_retirement"]["state"]


class ReportCensusTests(unittest.TestCase):
    def census(self, columns, samples, **options):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "paper.db"
            with closing(sqlite3.connect(file)) as write:
                write.execute(f"CREATE TABLE report_registry(id INTEGER PRIMARY KEY, {','.join(columns)}, private_detail)")
                rows = [(*row, PRIVATE) for row in samples]
                # The specific IA examples all lie outside the most recent 256 rows.
                filler = tuple("DIARIO" if col in ("report_type", "period_type") else AFTER for col in columns)
                rows.extend([(*filler, PRIVATE)] * 600)
                names = ", ".join([*columns, "private_detail"])
                params = ", ".join(["?"] * (len(columns) + 1))
                write.executemany(f"INSERT INTO report_registry({names}) VALUES ({params})", rows)
                write.commit()
            with closing(bounded_db(file)) as read:
                self.assertEqual(read.execute("PRAGMA query_only").fetchone()[0], 1)
                def authorize(action, _table, column, *_):
                    if action == sqlite3.SQLITE_READ and column == "private_detail":
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                read.set_authorizer(authorize)
                read.execute("BEGIN")
                result = reports(read, RECEIPT, **options)
            self.assertNotIn(PRIVATE, json.dumps(result))
            return result

    def test_complete_census_for_each_historical_schema(self):
        for cols in (("period_type", "created_at"), ("report_type", "generated_at")):
            with self.subTest(columns=cols):
                found = self.census(cols, [("  ia_semanal ", BEFORE)])
                self.assertEqual(found["registry_rows"], 601)
                self.assertEqual(found["registry"]["at_or_after_receipt"], 600)
                self.assertEqual(found["ia_semanal"]["before_receipt"], 1)
                self.assertTrue(found["entire_registry"])
                self.assertEqual(comparison(found, found), "PASS")
                self.assertEqual(comparison(found, found, ui=1), "NO_VERIFICADO")

    def test_first_ids_and_offset_equivalence_detect_late_report(self):
        cols = ("period_type", "report_type", "created_at", "generated_at")
        initial = self.census(cols, [("DIARIO", "IA_SEMANAL", None, BEFORE),
                                     ("IA_SEMANAL", "IA_SEMANAL", BEFORE, " ")])
        self.assertEqual(initial["ia_semanal"]["total"], 2)
        self.assertEqual(comparison(initial, initial), "PASS")
        final = self.census(cols, [("DIARIO", " ia_semanal ", BEFORE, EQUAL),
                                   ("IA_SEMANAL", "DIARIO", AFTER, None),
                                   ("IA_SEMANAL", "IA_SEMANAL", None, BEFORE)])
        self.assertEqual(final["ia_semanal"]["at_or_after_receipt"], 2)
        self.assertEqual(final["ia_semanal"]["before_receipt"], 1)
        self.assertEqual(final["registry_rows"], 603)
        self.assertEqual(comparison(initial, final), "NO_VERIFICADO")

    def test_missing_invalid_naive_and_mixed_clocks_are_explicit(self):
        cols = ("period_type", "report_type", "created_at", "generated_at")
        found = self.census(cols, [("IA_SEMANAL", None, " ", None),
                                   ("IA_SEMANAL", None, "2026-12-02T10:00:00", None),
                                   ("IA_SEMANAL", None, BEFORE, "2026-02-31T13:00:00Z"),
                                   ("IA_SEMANAL", None, AFTER, "invalid"),
                                   ("DIARIO", None, "not-a-clock", None)])
        self.assertEqual(found["ia_semanal"], {"total": 4, "before_receipt": 0, "at_or_after_receipt": 1,
                         "missing_clock": 1, "unclassified_clock": 2, "rows_with_invalid_clock": 3})
        self.assertEqual(found["registry"]["rows_with_invalid_clock"], 4)
        self.assertEqual(comparison(found, found), "NO_VERIFICADO")
        for invalid in (None, "2026-12-02 13:00:00"):
            isolated = self.census(("period_type", "generated_at"), [("IA_SEMANAL", invalid)])
            self.assertEqual(comparison(isolated, isolated), "NO_VERIFICADO")

    def test_unrelated_bad_clock_does_not_erase_valid_ia_census(self):
        found = self.census(("report_type", "created_at"), [("IA_SEMANAL", BEFORE), ("DIARIO", None)])
        self.assertEqual(found["registry"]["missing_clock"], 1)
        self.assertEqual(found["ia_semanal"]["missing_clock"], 0)
        self.assertEqual(comparison(found, found), "PASS")
        tampered = deepcopy(found)
        tampered["registry_rows"] += 1
        self.assertEqual(comparison(found, tampered), "NO_VERIFICADO")
        tampered = deepcopy(found)
        tampered["receipt_at"] = AFTER
        self.assertEqual(comparison(found, tampered), "NO_VERIFICADO")

    def test_timeout_and_missing_schema_can_never_certify_absence(self):
        timed = self.census(("period_type", "created_at"), [("IA_SEMANAL", BEFORE)], budget_seconds=0)
        self.assertFalse(timed["entire_registry"])
        self.assertEqual(timed["reason"], "REPORT_CENSUS_TIMEOUT")
        self.assertEqual(comparison(timed, timed), "NO_VERIFICADO")
        for cols, row, reason in ((("period_type",), ("IA_SEMANAL",), "REPORT_CLOCK_COLUMNS_UNAVAILABLE"),
                                  (("created_at",), (BEFORE,), "REPORT_TYPE_COLUMNS_UNAVAILABLE")):
            found = self.census(cols, [row])
            self.assertEqual(found["registry_rows"], 601)
            self.assertEqual(found["reason"], reason)
            self.assertEqual(comparison(found, found), "NO_VERIFICADO")


if __name__ == "__main__":
    unittest.main()

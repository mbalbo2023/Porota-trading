"""Archived factual locator cannot be replaced through SQLite uniqueness conflicts."""
import sqlite3
import unittest

from rc6_debt_capacity_facts import LOCATOR_SCHEMA, SCHEMA, locate, REASON, CAPTURE_KEY


def database():
    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA recursive_triggers=OFF")
    db.executescript(LOCATOR_SCHEMA)
    db.execute("INSERT INTO paper_fi_capacity_capture(id,decision_key,payload_sha256) VALUES(1,'first','a')")
    return db


class FICapacityLocatorImmutable(unittest.TestCase):
    def test_replace_same_decision_key_cannot_remove_original(self):
        with database() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "IMMUTABLE_FI_CAPACITY_CAPTURE"):
                db.execute("INSERT OR REPLACE INTO paper_fi_capacity_capture(decision_key,payload_sha256) VALUES('first','b')")
            self.assertEqual(db.execute("SELECT * FROM paper_fi_capacity_capture").fetchall(), [(1,"first","a")])

    def test_replace_same_id_with_new_decision_cannot_remove_original(self):
        with database() as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "IMMUTABLE_FI_CAPACITY_CAPTURE"):
                db.execute("REPLACE INTO paper_fi_capacity_capture(id,decision_key,payload_sha256) VALUES(1,'other','b')")
            self.assertEqual(db.execute("SELECT * FROM paper_fi_capacity_capture").fetchall(), [(1,"first","a")])

    def test_first_capture_and_existing_update_delete_guards(self):
        with database() as db:
            evidence = {"decision_key":"next","decision":{"final_result":"BLOCKED","reason":REASON},
                        "inputs_used":{"size_diagnostics":{CAPTURE_KEY:{"schema":SCHEMA}}}}
            locate(db, evidence, "c")
            locate(db, evidence, "later")
            self.assertEqual(db.execute("SELECT * FROM paper_fi_capacity_capture ORDER BY id").fetchall(),
                             [(1,"first","a"), (2,"next","c")])
            for sql in ("UPDATE paper_fi_capacity_capture SET payload_sha256='x' WHERE id=1",
                        "DELETE FROM paper_fi_capacity_capture WHERE id=1"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "IMMUTABLE_FI_CAPACITY_CAPTURE"):
                    db.execute(sql)


if __name__ == "__main__":
    unittest.main()

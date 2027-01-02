"""The admission veto reads only needed append-only evidence rows, never fetchall."""
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cp_contract_evidence_v2_hf6 as evidence
import rc6_paper_admission_gate as gate
from rc6_paper_admission_gate import _pending_identity_material_change


IDENTITY = ("OPCIONES", "SYNTHETIC", "BYMA", "ARS", "INMEDIATA")
SOURCE = "BYMA_OFFICIAL_DOCUMENTATION"
CLOCK = "2026-12-01T12:00:00+00:00"


class PendingIdentityHistory(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        evidence.init_schema(SimpleNamespace(connect=lambda: self.db))

    def record(self, payload, identity=IDENTITY, clock=CLOCK):
        family, ticker, market, currency, settlement = identity
        return evidence._record_snapshot_connection(
            self.db, family=family, ticker=ticker, market=market,
            currency=currency, settlement=settlement, source_class=SOURCE,
            source_ref="synthetic", evidence=payload, observed_at=clock, effective_at=clock)

    def count_selected_payload_rows(self):
        seen = []
        def factory(cursor, row):
            seen.append(1)
            return sqlite3.Row(cursor, row)
        self.db.row_factory = factory
        return seen

    def historical_pending(self, first, second, *, stamp=CLOCK, identity=IDENTITY):
        # The append-only store may contain provenance-only review markers from
        # historical policy. Its current writer deliberately does not create one.
        prev = self.record(first, identity=identity, clock=stamp)["evidence_hash"]
        curr = self.record(second, identity=identity, clock=stamp)["evidence_hash"]
        self.db.execute("""INSERT INTO contract_evidence_v2_changes
            (family,ticker,market,currency,settlement,source_class,previous_hash,
             current_hash,detected_at,status,detail)
            VALUES(?,?,?,?,?,?,?,?,?,'CHANGED_REVIEW_REQUIRED','historical fixture')""",
            (*identity, SOURCE, prev, curr, stamp))

    def test_real_writer_material_history_stops_at_first_veto(self):
        # Only two distinct snapshots; every alternating material transition
        # still appends a new CHANGED_REVIEW_REQUIRED row to the real schema.
        for i in range(129):
            self.record({"currency":"ARS","strike":100 + i % 2})
        self.assertEqual(self.db.execute("""SELECT count(*) FROM contract_evidence_v2_changes
                            WHERE status='CHANGED_REVIEW_REQUIRED'""").fetchone()[0], 128)
        seen = self.count_selected_payload_rows()
        self.assertTrue(_pending_identity_material_change(self.db, IDENTITY))
        self.assertEqual(len(seen), 1)

    def test_provenance_only_history_does_not_become_veto_or_get_truncated(self):
        for i in range(10):
            self.historical_pending({"strike":100,"provider_timestamp":2*i},
                                    {"strike":100,"provider_timestamp":2*i+1})
        seen = self.count_selected_payload_rows()
        self.assertFalse(_pending_identity_material_change(self.db, IDENTITY))
        self.assertEqual(len(seen), 10)

    def test_material_change_after_nonmaterial_rows_is_not_hidden(self):
        for i in range(20):
            self.historical_pending({"strike":100,"provider_timestamp":2*i},
                                    {"strike":100,"provider_timestamp":2*i+1},
                                    stamp=f"2026-12-01T12:00:{i:02d}+00:00")
        self.record({"strike":101}, clock="2026-12-01T12:01:00+00:00")
        self.assertTrue(_pending_identity_material_change(self.db, IDENTITY))

    def test_other_currency_or_already_reviewed_does_not_block_exact_contract(self):
        other = ("OPCIONES", "SYNTHETIC", "BYMA", "USD", "INMEDIATA")
        self.record({"strike":100}, identity=other)
        self.record({"strike":101}, identity=other)
        self.record({"strike":100})
        self.record({"strike":101})
        self.db.execute("""UPDATE contract_evidence_v2_changes SET status='REVIEWED'
                           WHERE family=? AND ticker=? AND market=? AND currency=? AND settlement=?""", IDENTITY)
        self.assertFalse(_pending_identity_material_change(self.db, IDENTITY))

    def test_missing_join_and_corrupt_json_still_fail_closed(self):
        self.record({"strike":100})
        self.record({"strike":101})
        self.db.execute("""UPDATE contract_evidence_v2_changes SET previous_hash='missing'
                            WHERE status='CHANGED_REVIEW_REQUIRED'""")
        self.assertTrue(_pending_identity_material_change(self.db, IDENTITY))
        self.db.execute("""UPDATE contract_evidence_v2_changes
                            SET previous_hash=current_hash WHERE status='CHANGED_REVIEW_REQUIRED'""")
        self.db.execute("UPDATE contract_evidence_v2_snapshots SET evidence_json='invalid JSON'")
        with self.assertRaises(ValueError):
            _pending_identity_material_change(self.db, IDENTITY)


def canonical_receipt_probe(kind, folder):
    """Real file open in the canonical IOL admission path.

    Tests run as an ordinary CI UID. Simulate the reviewed root ownership
    metadata only for this fixture, and the independently authorized rearm.
    All other metadata, clock/calendar, file open and admission logic is real.
    """
    now = datetime(2026, 12, 30, 12, tzinfo=gate.TZ)
    candidate = "a" * 40
    folder = Path(folder)
    receipt = folder / gate.RUNTIME_V2_RECEIPT.name
    if kind == "fifo":
        os.mkfifo(receipt, 0o600)
    else:
        if kind != "regular":
            raise ValueError("unknown test probe")
        receipt.write_text(json.dumps({
            "schema":"RC6_PAPER_PREOPEN_GATE_V2", "phase":"T_MINUS_10",
            "status":"GO_PAPER_SCALPING", "reason":"PREOPEN_GREEN_RELEASE_PAPER_ZERO",
            "market_provider":"IOL_REST", "candidate_sha":candidate,
            "trade_day_ar":now.date().isoformat(),
            "issued_at_ar":now.replace(hour=10, minute=25).isoformat()}), encoding="utf-8")
        receipt.chmod(0o600)
    real_lstat, real_fstat = os.lstat, os.fstat
    inode = real_lstat(receipt)
    def fixture_parent_owner(path, *args, **kwargs):
        actual = real_lstat(path, *args, **kwargs)
        if path == folder:
            return SimpleNamespace(st_mode=actual.st_mode, st_uid=0)
        return actual
    def fixture_file_owner(fd):
        actual = real_fstat(fd)
        if (actual.st_dev, actual.st_ino) == (inode.st_dev, inode.st_ino):
            return SimpleNamespace(st_mode=actual.st_mode, st_uid=0,
                                   st_size=actual.st_size, st_nlink=actual.st_nlink)
        return actual
    with patch.object(gate, "RUNTIME_V2_RECEIPT", receipt), \
            patch.object(gate, "evaluate_rearm", return_value=(True, "", {"candidate_sha":candidate})), \
            patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}), \
            patch.object(gate.os, "lstat", side_effect=fixture_parent_owner), \
            patch.object(gate.os, "fstat", side_effect=fixture_file_owner):
        result = gate.paper_admission_check(now=now, candidate_sha=candidate)
    print(json.dumps({"allowed":result.allowed, "reason":result.reason}))


class CanonicalReceiptRead(unittest.TestCase):
    def probe(self, kind):
        cmd = [sys.executable] + (["-O"] if sys.flags.optimize else [])
        # A pytest parent may have imported the checkout from sys.path without
        # exporting PYTHONPATH. Make the child load the same exact gate as the
        # parent while retaining local dependency paths used by isolation.
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (
            str(Path(gate.__file__).resolve().parent), env.get("PYTHONPATH"))))
        with tempfile.TemporaryDirectory(prefix="rc6-receipt-fixture-") as folder:
            cmd += [str(Path(__file__).resolve()), "--canonical-probe", kind, folder]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True,
                                        timeout=5, check=True, env=env)
            except subprocess.TimeoutExpired:
                self.fail(f"canonical IOL admission blocked opening a {kind} before fstat")
        return json.loads(result.stdout)

    def test_canonical_fifo_without_writer_is_rejected_not_blocked(self):
        self.assertEqual(self.probe("fifo"), {
            "allowed":False, "reason":"PAPER_PREOPEN_RECEIPT_UNSAFE"})

    def test_canonical_regular_t10_still_allows_after_same_validation(self):
        self.assertEqual(self.probe("regular"), {
            "allowed":True, "reason":"PREOPEN_GREEN_RELEASE_PAPER_ZERO"})


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--canonical-probe":
        canonical_receipt_probe(sys.argv[2], sys.argv[3])
    else:
        unittest.main()

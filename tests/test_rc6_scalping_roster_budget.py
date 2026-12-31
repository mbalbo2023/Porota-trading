"""Native schema roster budget/coverage regression; synthetic sqlite only."""
import ast
from contextlib import closing
from hashlib import sha256
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cg_paper_workspace import mark_new_database, identity_from_connection
from cf_intraday_scalping import init_schema
import rc6_scalping_retrospective as retro
from scripts import porota_rootless_jobs as host

AT = datetime(2026, 12, 21, 17, tzinfo=timezone.utc)

# Frozen exact _records from #319 (same projection bytes as #310). A test
# oracle, never used by runtime. Its SHA is checked independently below.
LEGACY_RECORDS_SOURCE = r'''def _records(out, run, table, order, *, history=None):
    records, consumed = [], 0
    for row in out.execute(f"SELECT * FROM {table} WHERE run_id=? ORDER BY {order} LIMIT ?", (run["id"], MAX_DETAIL)):
        encoded = row["record"]
        size = len(encoded.encode())
        if consumed + size > DETAIL_BYTES:
            break
        value = json.loads(encoded)
        if table == "scalping_audit_details":
            linked = out.execute("SELECT claim_count,candidate_count,invalid_claim_count FROM scalping_audit_evaluations WHERE run_id=? AND k=?",
                                 (run["id"], row["k"])).fetchone()
            value["linkage_state"] = ("NOT_ASSESSED" if run["stage"] != "DONE" else
                "UNLINKED_RETAINED_EVIDENCE" if linked is None or linked[0] == 0 and linked[1] == 1 else
                "EXACT" if linked[0] == linked[1] == 1 and not linked[2] else "AMBIGUOUS")
            if linked is not None:
                # The receipt list remains bounded; the authoritative count is
                # in the evaluation registry, not a dict that can overwrite rows.
                value["cycle_attempt_count"] = linked[0]
                for cycle in out.execute("""SELECT c.record FROM scalping_audit_claims j
                    JOIN scalping_audit_cycles c ON c.run_id=j.run_id AND c.source_id=j.cycle_id
                    WHERE j.run_id=? AND j.k=? ORDER BY c.source_id LIMIT ?""", (run["id"], row["k"], MAX_CYCLE_LINK_DETAIL)):
                    record = json.loads(cycle[0])
                    if record.get("evaluated_at") == value["evaluated_at"] and tuple(value["identity"]) in {tuple(k) for k in record.get("evaluated", [])}:
                        value["cycle_attempts"].append(record["attempted_at"])
                value["cycle_attempts_truncated"] = len(value["cycle_attempts"]) < linked[0]
            if history and row["k"] in history:
                value["historical_cycle_link"] = history[row["k"]]
        else:
            value.update(source_rowid=row["source_id"], source_sha256=row["source_sha256"])
        size = len(_encode(value).encode())
        if consumed + size > DETAIL_BYTES:
            break
        records.append(value)
        consumed += size
    return records, consumed
'''


class RosterBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "paper.db"
        self.root = Path(temporary.name) / "reports"
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        self.writer.row_factory = sqlite3.Row
        self.writer.execute("PRAGMA journal_mode=WAL")
        mark_new_database(self.writer)
        self.writer.executescript("CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);"
                                  "INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);")
        # Exact installed producer DDL, not an approximation or new source index.
        init_schema(SimpleNamespace(connect=lambda: self.writer))
        self.writer.commit()
        self.dataset = identity_from_connection(self.writer)["dataset_id"]
        self.env = patch.dict("os.environ", {"PAPER_V17_DB_PATH": str(self.path)})
        self.env.start(); self.addCleanup(self.env.stop)

    def populate(self, count, first=1, wide=False):
        blob = ('{"unused":"' + 'x' * 2000 + '"}') if wide else '{}'
        self.writer.executemany("INSERT INTO scalping_candidates VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            (2*i, AT.isoformat(), f"SYNTH{i}", "BONOS", "BYMA", "ARS", "A-24HS", "HOLD", "0",
             None, None, 1, "SYNTHETIC", blob) for i in range(first, first + count)))
        self.writer.executemany("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?,?)", (
            (str(i), AT.isoformat(), 0, blob) for i in range(first, first + count)))
        self.writer.commit()

    def reader(self):
        con = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        return con

    def test_wide_previous_roster_and_prefix_interrupt_new_plan_with_same_vm_budget(self):
        self.populate(15_000, wide=True)
        with closing(self.reader()) as read:
            old_roster = "SELECT COALESCE(MAX(id),0),COUNT(*) FROM scalping_candidates"
            old_prefix = "SELECT COUNT(*) FROM scalping_candidates WHERE id<=?"
            plans = [str(tuple(row)) for row in read.execute("EXPLAIN QUERY PLAN " + old_prefix, (29_990,))]
            self.assertTrue(any("INTEGER PRIMARY KEY" in plan for plan in plans))
            for sql, params in ((old_roster, ()), (old_prefix, (29_990,))):
                # Deterministic equal VM-operation budget; no wall-clock or
                # host-load assumptions. The original query is interrupted by
                # the actual SQLite progress handler, not a fabricated error.
                read.set_progress_handler(lambda: 1, 10_000)
                with self.assertRaises(sqlite3.OperationalError) as failure:
                    read.execute(sql, params).fetchone()
                self.assertEqual(failure.exception.sqlite_errorname, "SQLITE_INTERRUPT")
                read.set_progress_handler(None, 0)
            read.set_progress_handler(lambda: 1, 10_000)
            roster = retro._roster(read, "scalping_candidates", True)
            self.assertEqual(roster, (30_000, 15_000))
            self.assertEqual(retro._candidate_prefix_count(read, 29_990, roster), 14_995)
            self.assertEqual(retro._roster(read, "intraday_scalping_iol_cycles", True), (15_000, 15_000))

    def test_exact_counts_gaps_bad_rows_snapshot_and_existing_covering_index(self):
        self.populate(20, wide=True)
        self.writer.execute("DELETE FROM scalping_candidates WHERE id=4")
        self.writer.execute("UPDATE scalping_candidates SET evaluated_at='invalid clock' WHERE id=6")
        self.writer.execute("UPDATE scalping_candidates SET economics_json=? WHERE id=8", ('x' * 40_000,))
        # Large right-tail span chooses covered prefix, not a guessed id count.
        self.writer.execute("UPDATE scalping_candidates SET id=5000 WHERE id=40")
        self.writer.execute("DELETE FROM intraday_scalping_iol_cycles WHERE rowid=3")
        self.writer.commit()
        with closing(self.reader()) as read:
            roster = retro._roster(read, "scalping_candidates", True)
            self.assertEqual(roster, (5000, 19))
            for upper in (0, 6, 38, 4999, 5000, 9000):
                expected = read.execute("SELECT COUNT(*) FROM scalping_candidates WHERE id<=?", (upper,)).fetchone()[0]
                self.assertEqual(retro._candidate_prefix_count(read, upper, roster), expected)
            plan = [str(tuple(row)) for row in read.execute("EXPLAIN QUERY PLAN SELECT COUNT(*) FROM scalping_candidates INDEXED BY idx_scalping_candidates_at WHERE id<=?", (38,))]
            self.assertTrue(any("COVERING INDEX idx_scalping_candidates_at" in line for line in plan))
            self.assertEqual(retro._roster(read, "intraday_scalping_iol_cycles", True), (20, 19))
            # Another connection commits newer rows after the snapshot. Both
            # fast total and prefix retain precisely the old frozen cohort.
            self.populate(1, first=2501)
            self.assertEqual(retro._roster(read, "scalping_candidates", True), roster)
            self.assertEqual(retro._candidate_prefix_count(read, 38, roster), 18)
        with closing(self.reader()) as read:
            self.assertEqual(retro._roster(read, "scalping_candidates", True), (5002, 20))
        self.writer.execute("DROP INDEX idx_scalping_candidates_at")
        self.writer.commit()
        with closing(self.reader()) as read:
            roster = retro._roster(read, "scalping_candidates", True)
            self.assertEqual(retro._candidate_prefix_count(read, 38, roster), 18)

    def test_chunk_resumes_exactly_and_detects_deleted_prefix(self):
        self.populate(4)
        with patch.object(retro, "MAX_ROWS", 2):
            first = retro.materialize(at=AT, db_path=self.path, root=self.root)
            self.assertEqual(first["state"], "PARTIAL")
            self.assertEqual(first["coverage"]["scanned_rows"], 2)
            # The source grows while the original cohort stays frozen.
            self.populate(1, first=5)
            results = [retro.materialize(at=AT, db_path=self.path, root=self.root) for _ in range(3)]
            final = results[-1]
            self.assertEqual(final["state"], "OBSERVED")
            self.assertEqual(final["coverage"]["scanned_rows"], 8)
            self.assertEqual(final["coverage"]["candidate_source_rows"], 4)
            self.assertEqual(final["coverage"]["cycle_source_rows"], 4)
            self.assertTrue(final["coverage"]["all_retained_rows_scanned"])
            self.writer.execute("DELETE FROM scalping_candidates WHERE id=2")
            self.writer.commit()
            with self.assertRaisesRegex(ValueError, "SCALPING_RETROSPECTIVE_CANDIDATE_COHORT_CHANGED"):
                retro.materialize(at=AT, db_path=self.path, root=self.root)

    def test_completed_310_hash_and_exact_partial_continue_without_reprocessing(self):
        self.populate(4)
        for i in range(1, 5):
            key = [f"SYNTH{i}", "BONOS", "BYMA", "ARS", "A-24HS"]
            detail = {"evaluated_at": AT.isoformat(), "evaluated": [key], "evaluated_count": 1,
                      "incomplete": False, "prioritized_count": 1,
                      "variant_results": [{"identity": key, "result": "EVALUATED"}]}
            attempted = (AT - timedelta(seconds=i)).isoformat()
            self.writer.execute("UPDATE intraday_scalping_iol_cycles SET attempted_at=?,evaluated_count=1,detail=? WHERE rowid=?",
                                (attempted, json.dumps(detail), i))
        self.writer.commit()
        old_hash = retro._COMPATIBLE_PROJECTION_310
        # A completed predecessor still reuses custody without relabeling.
        other = self.root.parent / "complete-reports"
        with patch.object(retro, "PROCESSING_SHA256", old_hash):
            complete = retro.materialize(at=AT, db_path=self.path, root=other)
        self.assertEqual(complete["state"], "OBSERVED")
        old_id = complete["coverage"]["continuation"]["run_id"]
        after = retro.materialize(at=AT, db_path=self.path, root=other)
        self.assertEqual(after["coverage"]["continuation"]["run_id"], old_id)
        payload = json.loads((other / retro.FILENAME).read_text())
        self.assertEqual(payload["processing_module_sha256"], old_hash)
        self.assertEqual(payload["publication_module_sha256"], retro.PROCESSING_SHA256)
        # Freeze all four cycles plus the first candidate, like the observed
        # #310 checkpoint in CANDIDATES. Actual projection code is identical.
        with patch.object(retro, "PROCESSING_SHA256", old_hash), patch.object(retro, "MAX_ROWS", 5):
            partial = retro.materialize(at=AT, db_path=self.path, root=self.root)
        self.assertEqual(partial["state"], "PARTIAL")
        frozen = partial["coverage"]["continuation"]
        self.assertEqual(frozen["stage"], "CANDIDATES")
        self.assertEqual(partial["coverage"]["candidate_rows_scanned"], 1)
        self.assertEqual(partial["coverage"]["cycle_rows_scanned"], 4)
        manifest = partial["coverage"]["captured_cycle_manifest"]
        cursor = frozen["candidate_cursor"]
        # Observe the actual row processing functions: not a mocked success.
        visited = []
        original = retro._candidate
        def count_candidate(out, run, row, aggregate):
            visited.append(row["source_id"])
            return original(out, run, row, aggregate)
        with patch.object(retro, "_candidate", side_effect=count_candidate), patch.object(retro, "_cycle", wraps=retro._cycle) as cycles:
            resumed = retro.materialize(at=AT, db_path=self.path, root=self.root)
        self.assertEqual(cycles.call_count, 0)
        self.assertEqual(visited, [4, 6, 8])
        self.assertTrue(all(item > cursor for item in visited))
        self.assertEqual(resumed["state"], "OBSERVED")
        self.assertEqual(resumed["coverage"]["continuation"]["run_id"], frozen["run_id"])
        self.assertEqual(resumed["coverage"]["captured_cycle_manifest"], manifest)
        self.assertEqual(resumed["coverage"]["candidate_rows_scanned"], 4)
        projected = json.loads((self.root / retro.FILENAME).read_text())
        self.assertEqual(projected["processing_module_sha256"], old_hash)
        self.assertEqual(projected["publication_module_sha256"], retro.PROCESSING_SHA256)
        self.assertEqual(projected["processing_compatibility"]["state"], "EXACT_PROJECTION_COMPATIBLE")
        self.assertEqual(projected["counts"]["exactly_linked_candidates"], 4)
        self.assertEqual(projected["counts"]["census_reconciled_cycles"], 4)
        # An independent full scan over the SAME frozen observations must
        # produce identical report and census after stripping only provenance.
        full_root = self.root.parent / "full-reports"
        retro.materialize(at=AT, db_path=self.path, root=full_root)
        full = json.loads((full_root / retro.FILENAME).read_text())
        for key in ("processing_module_sha256", "processing_compatibility"):
            projected.pop(key, None); full.pop(key, None)
        self.assertEqual(projected, full)

    def test_other_partial_hash_rejected_and_310_prefix_deletion_blocks(self):
        self.populate(4)
        old_hash = retro._COMPATIBLE_PROJECTION_310
        other = self.root.parent / "other-hash"
        unrelated = retro._COMPLETED_PROJECTION_302
        with patch.object(retro, "PROCESSING_SHA256", unrelated), patch.object(retro, "MAX_ROWS", 5):
            previous = retro.materialize(at=AT, db_path=self.path, root=other)
        with patch.object(retro, "MAX_ROWS", 5):
            fresh = retro.materialize(at=AT, db_path=self.path, root=other)
        self.assertEqual(previous["state"], "PARTIAL")
        self.assertNotEqual(fresh["coverage"]["continuation"]["run_id"], previous["coverage"]["continuation"]["run_id"])
        with patch.object(retro, "PROCESSING_SHA256", old_hash), patch.object(retro, "MAX_ROWS", 5):
            partial = retro.materialize(at=AT, db_path=self.path, root=self.root)
        frozen = partial["coverage"]["continuation"]
        self.assertEqual(frozen["stage"], "CANDIDATES")
        self.writer.execute("DELETE FROM scalping_candidates WHERE id=8")
        self.writer.commit()
        with self.assertRaisesRegex(ValueError, "SCALPING_RETROSPECTIVE_CANDIDATE_COHORT_CHANGED"):
            retro.materialize(at=AT, db_path=self.path, root=self.root)
        with closing(sqlite3.connect(self.root / retro.DB_NAME)) as out:
            row = out.execute("SELECT processing_sha256,stage,candidate_cursor FROM scalping_audit_runs WHERE id=?",
                              (frozen["run_id"],)).fetchone()
            self.assertEqual(row, (old_hash, frozen["stage"], frozen["candidate_cursor"]))

    def test_exact_310_projection_source_preserved_except_reviewed_publication_read_plan(self):
        # Original #310 projection fingerprint remains independently checked:
        # _records has an explicitly reviewed publication optimization;
        # checkpoint writer changes ONLY the schema-neutral open. Reverse
        # exactly that two-line substitution before comparing the old pin.
        # Pin the old and new records source separately and the other 29
        # functions together. A future semantic edit still requires review of
        # the exact compatibility allowances, not a blind fingerprint update.
        source = Path(retro.__file__).read_text()
        lines = source.splitlines(keepends=True)
        names = ('_clock', '_identity', '_number', '_comparison', '_key', '_aggregate', '_encode',
                 '_guard', '_checkpoint_writer', '_save', '_receipt_identity', '_variant_exclusions',
                 '_record_variant_census', '_cycle', '_candidate', '_trim_details', '_chunk', '_scan_chunk',
                 '_archive_cycle_links', '_historical_links', '_records', '_census_scope', '_census_report',
                 '_report', '_prepare_publication', '_publish_report', '_compact_working', '_confirm_publication',
                 'materialize', 'materialize_until_complete')
        parts = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                start = min([node.lineno, *[d.lineno for d in node.decorator_list]]) - 1
                parts[node.name] = ''.join(lines[start:node.end_lineno])
        self.assertEqual(set(parts), set(names))
        self.assertEqual(len(parts), 30)
        self.assertEqual(sha256(LEGACY_RECORDS_SOURCE.encode()).hexdigest(),
                         "2d4d7f5a44f2ccdcae08faf12b3a226f3f1646e2e53acb15be50e81cc0b88ee0")
        self.assertEqual(sha256(parts["_records"].encode()).hexdigest(),
                         "e0a8e4a96e20593495d08f72de58cf5febb3ab792e9284cc5a4db2aced2b892d")
        new_line = "        with closing(writer(target, schema=_SCHEMA)) as out:"
        old_lines = "        with closing(_writer(target)) as out:\n            out.executescript(_SCHEMA)"
        self.assertEqual(parts["_checkpoint_writer"].count(new_line), 1)
        self.assertNotIn("rc6_counterfactual_close", source)
        parts["_checkpoint_writer"] = parts["_checkpoint_writer"].replace(new_line, old_lines)
        # StageQ successor tightens only the admission guard. Pin the exact
        # old guard, exact stricter successor and its exact shared predicate;
        # reverse this one separately reviewed delta for the original #310
        # projection oracle. The historical projection digests below MUST NOT
        # be changed. An arbitrary modification or a bypass remains RED.
        old_guard = 'def _guard(read):\n    dataset = identity_from_connection(read)["dataset_id"]\n    value = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()\n    if value is None or tuple(value) != ("PRODUCTION_PAPER", 0) or type(value[1]) is not int:\n        raise ValueError("SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED")\n    return dataset\n'
        new_guard = 'def _guard(read):\n    dataset = identity_from_connection(read)["dataset_id"]\n    if not exact_paper_ledger_zero(read):\n        raise ValueError("SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED")\n    return dataset\n'
        self.assertEqual(sha256(old_guard.encode()).hexdigest(), '6d34ddda153cdbdf06f427ca0ea87b2cb7613da01a6fc050d48a41f1a1869183')
        self.assertEqual(sha256(new_guard.encode()).hexdigest(), '597e48520716ac8a7bc6f2bfd6e55caa145abb892e1693d4a8b49bcfdebc11cd')
        self.assertEqual(parts["_guard"], new_guard)
        from rc6_workspace_identity_contract import exact_paper_ledger_zero
        self.assertIs(retro.exact_paper_ledger_zero, exact_paper_ledger_zero)
        contract_source = Path(exact_paper_ledger_zero.__code__.co_filename).read_text()
        predicate_nodes = [n for n in ast.parse(contract_source).body
                           if isinstance(n, ast.FunctionDef) and n.name == "exact_paper_ledger_zero"]
        self.assertEqual(len(predicate_nodes), 1)
        self.assertEqual(sha256(ast.get_source_segment(contract_source, predicate_nodes[0]).encode()).hexdigest(), '1581bf9c471eae0605b7a91e71464ff9a365b262835afb55a87b40611add289f')
        parts["_guard"] = old_guard
        self.assertEqual(sha256(''.join(v for k, v in parts.items() if k != "_records").encode()).hexdigest(),
                         "65017dd378f88d62ed88fdbf27381a4ba9ff9d5554d317365a8f42a9b42a7c5f")
        self.assertEqual(sha256(''.join(LEGACY_RECORDS_SOURCE if k == "_records" else v
                                        for k, v in parts.items()).encode()).hexdigest(),
                         "7e29726a51b6c36e9dc151e4bb702f066c6a49aeef9d5bba8e7adc5cce3718a1")

    def test_publication_read_plan_matches_exact_legacy_projection(self):
        # Byte-identical successful output and exact exception class/arguments
        # for malformed data, including fields that must NOT be checked when
        # their clock or identity doesn't match the candidate.
        namespace = dict(vars(retro))
        exec(compile(LEGACY_RECORDS_SOURCE, "<exact-310-publication-oracle>", "exec"), namespace)
        legacy = namespace["_records"]
        at = AT.isoformat()
        identity = ["SYNTH", "BONOS", "BYMA", "ARS", "A-24HS"]
        good = {"evaluated_at": at, "evaluated": [identity], "attempted_at": at}
        cases = [
            ("valid shared witness", [good, good]),
            ("mismatched clock skips malformed members and missing attempt",
             [{"evaluated_at": "other", "evaluated": None}, good]),
            ("unmatched identity skips missing attempt",
             [{"evaluated_at": at, "evaluated": [["OTHER"]]}, good]),
            ("matched clock malformed members", [{"evaluated_at": at, "evaluated": None}]),
            ("matched identity missing attempt", [{"evaluated_at": at, "evaluated": [identity]}]),
            ("malformed JSON object", ["{"]),
            ("malformed non-object", [None]),
            ("duplicate member", [{"evaluated_at": at, "evaluated": [identity, identity], "attempted_at": at}]),
        ]

        def outcome(fn, db, run, table="scalping_audit_details"):
            try:
                rows, consumed = fn(db, run, table, "source_id DESC",
                                    history={"1": {"run_id": 7, "source_rowid": 8}})
                return "RETURNED", retro._encode(rows), consumed
            except (TypeError, ValueError, KeyError, AttributeError) as exc:
                return "RAISED", type(exc), exc.args

        for name, cycles in cases:
            with self.subTest(case=name), closing(sqlite3.connect(":memory:")) as db:
                db.row_factory = sqlite3.Row
                db.executescript(retro._SCHEMA)
                for j, cycle in enumerate(cycles, 10):
                    encoded = cycle if isinstance(cycle, str) else json.dumps(cycle)
                    db.execute("INSERT INTO scalping_audit_cycles VALUES(?,?,?,?,?)",
                               (1, j, at, encoded, "a"*64))
                for i in (1, 2):
                    key = str(i)
                    row = {"identity": identity, "evaluated_at": at, "cycle_attempts": []}
                    db.execute("INSERT INTO scalping_audit_details VALUES(?,?,?,?,?)",
                               (1, i, at, key, json.dumps(row)))
                    db.execute("INSERT INTO scalping_audit_evaluations VALUES(?,?,?,?,?,?)",
                               (1, key, "2026-12-21", 1, len(cycles), 0))
                    for j in range(10, 10+len(cycles)):
                        db.execute("INSERT INTO scalping_audit_claims VALUES(?,?,?)", (1, key, j))
                for stage in ("CYCLES", "CANDIDATES", "DONE"):
                    run = {"id": 1, "stage": stage}
                    self.assertEqual(outcome(retro._records, db, run), outcome(legacy, db, run))
                # The bounded export decisions must also remain byte exact.
                for limit, budget in ((1, 4096), (50, 100), (50, 400)):
                    namespace["MAX_DETAIL"] = limit
                    namespace["DETAIL_BYTES"] = budget
                    try:
                        with patch.object(retro, "MAX_DETAIL", limit), patch.object(retro, "DETAIL_BYTES", budget):
                            self.assertEqual(outcome(retro._records, db, run), outcome(legacy, db, run))
                            self.assertEqual(outcome(retro._records, db, run, "scalping_audit_cycles"),
                                             outcome(legacy, db, run, "scalping_audit_cycles"))
                    finally:
                        namespace["MAX_DETAIL"] = retro.MAX_DETAIL
                        namespace["DETAIL_BYTES"] = retro.DETAIL_BYTES

    def test_roster_expiration_and_diagnostic_relay_fail_closed(self):
        self.populate(4)
        with closing(self.reader()) as read:
            with self.assertRaises(ValueError) as failure:
                retro._roster(read, "scalping_candidates", True, deadline=0)
            self.assertEqual(str(failure.exception), "SCALPING_RETROSPECTIVE_TIME_BUDGET")
            self.assertEqual(failure.exception.failure_phase, "SOURCE_CANDIDATE_ROSTER")
            read.set_progress_handler(lambda: 1, 1)
            with self.assertRaises(sqlite3.OperationalError) as failure:
                retro._roster(read, "intraday_scalping_iol_cycles", True)
            self.assertEqual(failure.exception.sqlite_errorname, "SQLITE_INTERRUPT")
            self.assertEqual(failure.exception.failure_phase, "SOURCE_CYCLE_ROSTER")
        self.assertEqual(retro.SCALPING_FAILURE_PHASES, host.LEARNING_SCALPING_FAILURE_PHASES)
        current = {"source_sha":"a"*40, "source_tree":"b"*40, "image_id":"sha256:"+"c"*64, "attempt":"123-1"}
        receipt = {"scalping":{"state":"BLOCKED", "reason":"SQLITE_INTERRUPT", "failure_phase":"SOURCE_CYCLE_ROSTER"}}
        diagnostic = host.learning_failure_diagnostic(current, SimpleNamespace(returncode=2), receipt, "DECODED", json.dumps(receipt).encode())
        self.assertTrue(host.learning_failure_receipt_valid(diagnostic, current))
        self.assertEqual(diagnostic["components"]["scalping"]["failure_phase"], "SOURCE_CYCLE_ROSTER")
        diagnostic["components"]["scalping"]["failure_phase"] = "UNREVIEWED_SECRET"
        self.assertFalse(host.learning_failure_receipt_valid(diagnostic, current))


if __name__ == "__main__": unittest.main()

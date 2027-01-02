"""Bounded IOL scheduling work without changing rotation or authority."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import rc6_iol_observation_collect as runtime


class CountedUniverse(list):
    def __init__(self, values):
        super().__init__(values)
        self.index_reads = 0

    def __getitem__(self, item):
        self.index_reads += 1
        return super().__getitem__(item)


class RotationBoundedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def rotate(self, universe, priority, *, seen=(), start=0):
        fingerprint = runtime._fingerprint(universe)
        state = {"universe_fingerprint": fingerprint,
                 "transport": runtime.REST_SOURCE, "universe_size": len(universe),
                 "cycle_id": 1, "next_index": start, "seen": list(seen)}
        (self.root / "iol_observation_rotation.json").write_text(json.dumps(state))
        with patch.object(runtime, "DEFAULT_ROOT", self.root), \
             patch.object(runtime, "bind_deploy", return_value={}), \
             patch.object(runtime, "_priority_symbols", return_value=priority):
            return runtime._rotation(universe, fingerprint)

    def test_full_priority_batch_never_indexes_background(self):
        universe = CountedUniverse(f"T{i:05}" for i in range(17_000))
        priority = list(universe[:12])
        universe.index_reads = 0
        selected, start, state = self.rotate(universe, priority)
        self.assertEqual(selected, priority)
        self.assertEqual(start, 0)
        self.assertEqual(state["background_count"], 0)
        self.assertEqual(universe.index_reads, 0)

    def test_background_stops_at_12_exact_symbols(self):
        universe = CountedUniverse(f"T{i:05}" for i in range(17_000))
        selected, start, state = self.rotate(universe, [], start=16_995)
        self.assertEqual(selected, ["T16995", "T16996", "T16997", "T16998", "T16999",
                                    "T00000", "T00001", "T00002", "T00003", "T00004", "T00005", "T00006"])
        self.assertEqual(start, 16_995)
        self.assertEqual(state["background_count"], 12)
        self.assertLessEqual(universe.index_reads, 12)

    def test_priority_seen_wrap_parity(self):
        import random
        rng = random.Random(20261231)
        for n in (1, 8, 12, 13, 40, 201):
            universe = [f"T{x}" for x in range(n)]
            for _ in range(50):
                seen = set(rng.sample(universe, rng.randrange(n)))
                priority = rng.sample(universe, rng.randrange(min(n, 12) + 1))
                start = rng.randrange(n)
                picked = [s for s in priority if s not in seen][:runtime.BATCH_SIZE]
                background = [universe[(start + offset) % n] for offset in range(n)
                              if universe[(start + offset) % n] not in picked
                              and universe[(start + offset) % n] not in seen][:max(0, runtime.BATCH_SIZE-len(picked))]
                actual, cursor, state = self.rotate(universe, priority, seen=seen, start=start)
                self.assertEqual((actual, cursor), (picked+background, start))
                self.assertEqual(state["background_count"], len(background))
                self.assertEqual(state["priority_count"], len(picked))
                self.assertEqual(set(state["seen"]), seen)


class PriorityReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "observer.db"
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE decision_evidence_snapshots (captured_at TEXT, payload_json TEXT)")
            conn.execute("CREATE TABLE paper_positions (symbol TEXT, status TEXT)")
        patcher = patch.object(runtime, "DEFAULT_DB", str(self.db))
        patcher.start()
        self.addCleanup(patcher.stop)

    def append_decisions(self, payloads):
        with sqlite3.connect(self.db) as conn:
            for payload in payloads:
                conn.execute("INSERT INTO decision_evidence_snapshots VALUES (datetime('now'),?)", (json.dumps(payload),))

    def test_malformed_advisory_snapshot_does_not_break_valid_priorities(self):
        self.append_decisions([{"decision": None}, {"decision": []}, {"decision": "bad"}, {},
                               {"decision": {"symbol":"AAA","final_result":"BUY"}},
                               {"decision": {"symbol":"BBB","action":"WATCH"}}, 
                               {"decision": {"symbol":"BBB","action":"WATCH"}}])
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO paper_positions VALUES ('CCC','OPEN')")
        self.assertEqual(runtime._priority_symbols(["AAA","BBB","CCC"]), ["CCC","AAA","BBB"])

    def test_open_positions_fill_priority_without_loading_decision_json(self):
        symbols = [f"T{i:02}" for i in range(12)]
        self.append_decisions([{"decision": {"symbol":"T01","action":"BUY"}}])
        with sqlite3.connect(self.db) as conn:
            conn.executemany("INSERT INTO paper_positions VALUES (?, 'OPEN')", [(x,) for x in symbols])
        with patch.object(runtime.json, "loads", side_effect=AssertionError("unnecessary decision decode")):
            self.assertEqual(runtime._priority_symbols(symbols), symbols)

    def test_sql_error_closes_advisory_connection(self):
        closed = []
        original = sqlite3.connect
        class Connection(sqlite3.Connection):
            def execute(self, sql, *args):
                if "decision_evidence_snapshots" in sql:
                    raise sqlite3.OperationalError("fixture error")
                return super().execute(sql, *args)
            def close(self):
                closed.append(True)
                return super().close()
        with patch.object(runtime.sqlite3, "connect", side_effect=lambda *a, **k: original(*a, **k, factory=Connection)):
            self.assertEqual(runtime._priority_symbols(["AAA"]), [])
        self.assertEqual(closed, [True])


if __name__ == "__main__":
    unittest.main()

"""Archive schema is independent of an optional consumer and retains its SQL identity contract."""
import builtins
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch


SQL_IDENTITY = "CASE WHEN json_valid(body_json) THEN json_extract(body_json, '$.identity') END"
SQL_INDEX = ("CREATE INDEX idx_iol_trade_sample_identity_time\n"
             f"          ON historical_raw_archive({SQL_IDENTITY},recorded_at,id)\n"
             "          WHERE origin='IOL_REST_TRADE_SAMPLE' AND quality='SAMPLED'")


class Store:
    def __init__(self, directory):
        self.path = Path(directory) / 'archive.db'

    def connect(self):
        return sqlite3.connect(self.path)


class ArchiveDependencyDirection(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(temporary.name)

    def test_archive_schema_initializes_without_consumer_import(self):
        from bl_candle_engine import init_schema

        original_import = builtins.__import__
        attempts = []

        def archive_only(name, *args, **kwargs):
            if name == 'rc6_iol_intraday':
                attempts.append(name)
                raise ModuleNotFoundError(name, name=name)
            return original_import(name, *args, **kwargs)

        with patch.object(builtins, '__import__', archive_only):
            init_schema(self.store)
            init_schema(self.store)  # existing database path as well
        self.assertEqual(attempts, [])
        with closing(self.store.connect()) as c, c:
            index = c.execute("SELECT sql FROM sqlite_master WHERE name=?",
                              ('idx_iol_trade_sample_identity_time',)).fetchone()
        self.assertEqual(index, (SQL_INDEX,))

    def test_iol_consumer_retains_exact_identity_index_and_bounded_query(self):
        from bl_candle_engine import init_schema
        from rc6_iol_intraday import (TRADE_SAMPLE_IDENTITY_SQL, _RECENT_SAMPLE_LIMIT,
                                      _TRADE_SAMPLE_ROWS)

        self.assertEqual(TRADE_SAMPLE_IDENTITY_SQL, SQL_IDENTITY)
        init_schema(self.store)
        identity = ['GGAL', 'ACCIONES', 'BYMA', 'ARS', 'CI']
        identity_value = json.dumps(identity, ensure_ascii=False, separators=(',', ':'))
        other_identity = ['YPFD', 'ACCIONES', 'BYMA', 'ARS', 'CI']
        data = (
            ('matching-old', 'IOL_REST_TRADE_SAMPLE', 'SAMPLED', '2026-12-30T13:01:00Z', json.dumps({'identity': identity}, separators=(',', ':'))),
            ('matching-new', 'IOL_REST_TRADE_SAMPLE', 'SAMPLED', '2026-12-30T13:02:00Z', json.dumps({'identity': identity}, separators=(',', ':'))),
            ('other-identity', 'IOL_REST_TRADE_SAMPLE', 'SAMPLED', '2026-12-30T13:02:00Z', json.dumps({'identity': other_identity}, separators=(',', ':'))),
            ('outside-range', 'IOL_REST_TRADE_SAMPLE', 'SAMPLED', '2026-12-30T12:00:00Z', json.dumps({'identity': identity}, separators=(',', ':'))),
            ('other-origin', 'OTHER', 'SAMPLED', '2026-12-30T13:02:00Z', json.dumps({'identity': identity}, separators=(',', ':'))),
            ('other-quality', 'IOL_REST_TRADE_SAMPLE', 'UNVERIFIED', '2026-12-30T13:02:00Z', json.dumps({'identity': identity}, separators=(',', ':'))),
            ('malformed-json', 'IOL_REST_TRADE_SAMPLE', 'SAMPLED', '2026-12-30T13:03:00Z', '{broken'),
        )
        sql = f"{_TRADE_SAMPLE_ROWS} AND {TRADE_SAMPLE_IDENTITY_SQL} = ? {_RECENT_SAMPLE_LIMIT}"
        self.assertTrue(sql.endswith("ORDER BY recorded_at DESC,id DESC LIMIT 1024"))
        args = ('2026-12-30T13:00:00Z', '2026-12-30T13:30:00Z', identity_value)
        with closing(self.store.connect()) as c, c:
            c.executemany("""INSERT INTO historical_raw_archive
                (row_key,origin,quality,recorded_at,body_json,body_hash) VALUES (?,?,?,?,?,'fixture')""", data)
            self.assertEqual(c.execute("SELECT sql FROM sqlite_master WHERE name=?",
                                      ('idx_iol_trade_sample_identity_time',)).fetchone(), (SQL_INDEX,))
            plan = [row[3] for row in c.execute(f"EXPLAIN QUERY PLAN {sql}", args)]
            self.assertTrue(any("SEARCH historical_raw_archive" in step and
                                "idx_iol_trade_sample_identity_time" in step for step in plan), plan)
            self.assertEqual([row[0] for row in c.execute(sql, args)], ['matching-new', 'matching-old'])


    def test_preopen_activity_retains_consumer_alias_and_exact_index(self):
        from collections import Counter
        from datetime import datetime, timezone
        from hashlib import sha256
        from time import monotonic

        from bl_candle_engine import init_schema
        from rc6_paper_preopen import _archived_activity, IDENTITY_FIELDS

        init_schema(self.store)
        identity = ['GGAL', 'ACCIONES', 'BYMA', 'ARS', 'CI']
        day = '2026-12-30'
        trade = day + 'T14:00:00.000000+00:00'
        received = day + 'T14:00:30.000000+00:00'
        receipt = 'a' * 64
        body = json.dumps({'identity': identity, 'trade_at': trade, 'wire_sha256': receipt,
                           'price': '100', 'iol_day_counter': {'nominals': '1',
                           'gateway_generation': 'b' * 64, 'stream_session': 'c' * 64}},
                          separators=(',', ':'))
        body_hash = sha256(body.encode()).hexdigest()
        books = [{**dict(zip(IDENTITY_FIELDS, identity)), 'source': 'IOL_REST', 'usable': True}]
        quality = {'source_rows_read': {}, 'budget_exhausted': [], 'truncated_sources': []}
        rejected = Counter()
        with closing(self.store.connect()) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("""INSERT INTO historical_raw_archive
                (row_key, origin, quality, recorded_at, body_json, body_hash)
                VALUES (?,'IOL_REST_TRADE_SAMPLE','SAMPLED',?,?,?)""",
                (receipt, received, body, body_hash))
            rows = _archived_activity(c, books, [day],
                 datetime(2026, 12, 30, 14, 5, tzinfo=timezone.utc), set(), quality,
                 rejected, limit=10, deadline=monotonic() + 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], {**dict(zip(IDENTITY_FIELDS, identity)), 'session': day,
            'activity_only': True, 'source': 'IOL_REST_TRADE_SAMPLE',
            'observed_at': datetime.fromisoformat(trade).isoformat(),
            'published_at': datetime.fromisoformat(received).isoformat(),
            'receipt_sha256': body_hash, 'source_clock_meaning': 'EXPLICIT_PROVIDER_EVENT'})
        self.assertEqual(dict(rejected), {})
        self.assertEqual(quality['source_rows_read'], {'iol_archived_activity': 1})


if __name__ == '__main__':
    unittest.main()

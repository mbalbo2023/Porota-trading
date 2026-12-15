"""#297. Causal provenance at the SHADOW cutoff, with the real v2 store."""
from collections import Counter
from datetime import datetime
import json
import sqlite3

import pytest

from rc6_iol_market_data import IOLMarketReader
from rc6_iol_trade_stream import TRADE_EVIDENCE
from rc6_shadow_runtime import preopen
from tests.test_rc6_shadow_preopen_runtime import A, AS_OF, CUT, _books, _history, _make_database, _read


def test_store_native_provider_clock_is_not_the_receipt_or_session_label(tmp_path):
    trading = _make_database(tmp_path / "trading.db")
    history = tmp_path / "history.db"
    _history(history)
    with sqlite3.connect(history) as db:
        db.execute("UPDATE history_versions_v2 SET metadata_json=json_remove(metadata_json,'$.source_at')")
        db.execute("UPDATE history_versions_v2 SET provider_at=NULL WHERE id=1")
        db.execute("UPDATE history_versions_v2 SET version_known_at=? WHERE id=2", (AS_OF,))
        db.execute("UPDATE history_versions_v2 SET provider_at=date||'T20:00:03Z' WHERE id=3")
        db.execute("UPDATE history_versions_v2 SET provider_at=date WHERE id=4")
        db.execute("UPDATE history_versions_v2 SET provider_at=? WHERE id=5", (CUT,))
    result = _read(trading, history)
    assert len(result["history"]) == 15
    for row in result["history"]:
        assert row["observed_at"] == row["session"] + "T20:00:00+00:00"
        assert row["published_at"] == row["session"] + "T20:00:02+00:00"
    assert result["quality"]["history_version_diagnostics"]["provider_clock_used"] == 15


def test_provider_column_cannot_authorize_malformed_or_reference_only_rows(tmp_path):
    trading = _make_database(tmp_path / "trading.db")
    history = tmp_path / "history.db"
    _history(history)
    with sqlite3.connect(history) as db:
        db.execute("UPDATE history_versions_v2 SET metadata_json=json_remove(metadata_json,'$.source_at')")
        db.execute("UPDATE history_versions_v2 SET metadata_json='invalid' WHERE id=1")
        db.execute("UPDATE history_versions_v2 SET price_basis='SOURCE_REPORTED' WHERE id=2")
        db.execute("""UPDATE history_versions_v2 SET metadata_json=json_set(metadata_json,
                   '$.readiness_implication','NONE') WHERE id=3""")
    result = _read(trading, history)
    assert len(result["history"]) == 17
    assert result["quality"]["rejected_inputs"]["HISTORY_PROVIDER_SCOPE_NO_VERIFICADO"] == 3


def test_source_sample_uses_bounded_index_range_even_with_large_unrelated_history(tmp_path):
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
          CREATE TABLE history_versions_v2(id INTEGER PRIMARY KEY, source, date, currency, settlement,
                                          observed_at, version_known_at);
          CREATE INDEX idx_history_versions_v2_source ON history_versions_v2(source,version_known_at);
          WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<20000)
          INSERT INTO history_versions_v2
          SELECT n,'IOL_MCP','2026-10-02','UNKNOWN','UNKNOWN',
                 '2026-10-02T20:00:01+00:00','2026-10-02T20:00:01+00:00' FROM seq;
          PRAGMA query_only=ON;
        """)
        db.row_factory = sqlite3.Row
        db.set_progress_handler(lambda: 1, 5000)
        stats = Counter()
        preopen._sample_iol_scope(db, ["2026-10-02"], datetime.fromisoformat(CUT), stats, 50000)
        assert stats["iol_sample_rows"] == stats["iol_sample_unknown_settlement"] == 128


def test_no_match_reports_bounded_source_sample_without_widening_identity(tmp_path):
    trading = _make_database(tmp_path / "trading.db")
    history = tmp_path / "history.db"
    _history(history)
    with sqlite3.connect(history) as db:
        db.execute("""UPDATE history_versions_v2 SET settlement='UNKNOWN', currency='UNKNOWN',
                 market='BCBA', source='IOL_REST', price_basis='SOURCE_REPORTED'""")
        db.execute("UPDATE history_versions_v2 SET version_known_at=? WHERE id=1", (AS_OF,))
    original = history.read_bytes()
    result = _read(trading, history)
    assert history.read_bytes() == original
    assert not result["history"]
    quality = result["quality"]
    assert quality["source_rows_read"]["history_versions_v2"] == 0
    stats = quality["history_version_diagnostics"]
    assert stats["empty_exact_queries"] == 1
    assert stats["iol_sample_rows"] == stats["iol_sample_in_window"] == 19
    assert stats["iol_sample_unknown_currency"] == stats["iol_sample_unknown_settlement"] == 19
    with sqlite3.connect(history) as db:
        db.execute("DROP INDEX idx_history_versions_v2_source")
    limited = _read(trading, history)
    assert not limited["history"] and not limited["quality"]["unavailable_sources"]
    assert limited["quality"]["history_version_diagnostics"]["sample_index_missing"] == 1


def _capture(*, bid_unit=None, ask_unit=None, envelope=None):
    key = preopen.identity(A)
    now = datetime.fromisoformat("2026-10-02T19:59:59+00:00")
    native = "2026-10-02T19:59:57+00:00"
    trade = dict(identity=list(key), price="100", shares="500", trade_at=native, received_at=native,
                 gateway_generation="a"*64, quote_received_at=now.isoformat())
    base = dict(symbol=key[0], market="BCBA", currency=key[3], settlement_term="T1")
    bid, ask = dict(price=99, size=20), dict(price=101, size=30)
    if bid_unit is not None:
        bid["size_unit"] = bid_unit
    if ask_unit is not None:
        ask["size_unit"] = ask_unit
    depth = dict(base, bids=[bid], asks=[ask], last_updated=native)
    if envelope is not None:
        depth["size_unit"] = envelope
    payloads = {"asset": dict(base, type="ACCIONES", units_per_lot=1),
                "quote": {**base, "prices": {"current": "100"}, "volume": {"shares": "500"}, TRADE_EVIDENCE: trade},
                "depth": depth}
    reader = IOLMarketReader(None, clock=lambda: now, gateway_evidence=True,
                             capture=lambda endpoint, identity: (payloads[endpoint], now))
    return reader.observe(key).quote


@pytest.mark.parametrize(("labels", "expected"), [
    ({}, "IOL_UNIT_MISSING"),
    ({"bid_unit": "SHARES"}, "IOL_UNIT_ONE_SIDE"),
    ({"envelope": "SHARES", "ask_unit": "UNITS"}, "IOL_UNIT_CONFLICT"),
    ({"envelope": "private-field"}, "IOL_UNIT_UNSUPPORTED"),
    ({"bid_unit": "SHARES", "ask_unit": "SHARES"}, "VERIFIED_SHARES"),
    ({"envelope": "UNITS"}, "VERIFIED_UNITS"),
])
def test_native_size_unit_passes_from_reader_to_preopen_only_if_attested(tmp_path, labels, expected):
    q = _capture(**labels)
    path = _make_database(tmp_path / "trading.db")
    _books(path)
    receipt = json.dumps(q.iol_trade_evidence)
    assert "private-field" not in receipt
    with sqlite3.connect(path) as db:
        db.executescript("""ALTER TABLE market_snapshots ADD COLUMN metadata_source TEXT;
                     ALTER TABLE market_snapshots ADD COLUMN iol_trade_evidence TEXT;""")
        db.execute("""UPDATE market_snapshots SET metadata_source=?, observed_at=?, book_at=?, bid=?, ask=?,
                   iol_trade_evidence=?""", (q.metadata_source, q.observed_at, q.book_at, str(q.bid), str(q.ask), receipt))
        db.execute("UPDATE market_snapshots SET iol_trade_evidence=? WHERE id=2", (json.dumps({"identity": list(preopen.identity(A))}),))
        db.execute("UPDATE market_snapshots SET iol_trade_evidence=? WHERE id=3", (" " * 4097,))
    result = _read(path)
    assert result["quality"]["depth_unit_diagnostics"] == {
        expected: 1, "IOL_RECEIPT_OVERSIZE": 1, "IOL_BASIS_UNRECORDED": 1}
    units = [r["depth_unit"] for r in result["preopen_observations"]]
    assert units == ["NO_VERIFICADO", "NO_VERIFICADO",
                     expected.removeprefix("VERIFIED_") if expected.startswith("VERIFIED_") else "NO_VERIFICADO"]

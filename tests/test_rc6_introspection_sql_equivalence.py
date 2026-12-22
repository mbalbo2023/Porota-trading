"""Point-in-time parity with the former introspection queries and exact catalog keys."""
import json
import sqlite3

import pytest

import ops_introspection_rc6 as introspection

DAY = "2026-12-22T00:00:00-03:00"


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()


def test_market_regime_single_order_keeps_raw_prices_tie_break_and_exact_scope(db):
    db.execute("""CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol TEXT,
        currency TEXT,last TEXT,trade_at TEXT,observed_at TEXT,last_kind TEXT)""")
    records = [
        # UTC and ART denote the same instant. Lowest and highest IDs break ties.
        (1, "A", "ARS", "001.010", "2026-12-22T03:00:00Z", DAY, "TRADE"),
        (2, "A", "ARS", "1.02", None, DAY, "TRADE"),
        (3, "A", "ARS", "0.99", "2026-12-22T01:00:00-03:00", DAY, "TRADE"),
        (4, "A", "ARS", "9.0", "2026-12-22T04:00:00Z", DAY, "TRADE"),
        # COALESCE, not a fall-back on an invalid non-null trade clock.
        (5, "A", "ARS", "999", "bad clock", DAY, "TRADE"),
        (6, "A", "ARS", "999", "2026-12-22T02:59:59Z", DAY, "TRADE"),
        (7, "A", "ARS", "999", None, DAY, "BOOK"),
        (8, "A", "ARS", "0", None, DAY, "TRADE"),
        (9, "A", "ARS", "-1", None, DAY, "TRADE"),
        (10, "A", "USD", "1e-2", None, DAY, "TRADE"),
        (11, "B", "USD", "3oops", None, DAY, "TRADE"),
        (12, "C", None, "2", None, DAY, "TRADE"),
        (13, None, "ARS", "3", None, DAY, "TRADE"),
        (14, "D", "ARS", "8.1", "2026-12-23T00:00:00Z", DAY, "TRADE"),
        (15, "D", "ARS", "7.2", "2026-12-22T00:22:00-03:00", DAY, "TRADE"),
        (16, "D", "ARS", None, None, DAY, "TRADE"),
    ]
    db.executemany("INSERT INTO market_snapshots VALUES (?,?,?,?,?,?,?)", reversed(records))
    baseline = introspection.rows(db, """WITH ranked AS (
        SELECT symbol,currency,last,
          ROW_NUMBER() OVER (PARTITION BY symbol,currency ORDER BY julianday(COALESCE(trade_at,observed_at)),id) first_rank,
          ROW_NUMBER() OVER (PARTITION BY symbol,currency ORDER BY julianday(COALESCE(trade_at,observed_at)) DESC,id DESC) last_rank
        FROM market_snapshots WHERE last_kind='TRADE' AND CAST(last AS REAL)>0
          AND julianday(COALESCE(trade_at,observed_at))>=julianday(?)
      ) SELECT symbol,currency,
        MAX(CASE WHEN first_rank=1 THEN last END) first_price,
        MAX(CASE WHEN last_rank=1 THEN last END) last_price
      FROM ranked GROUP BY symbol,currency ORDER BY symbol,currency""", (DAY,))
    optimized = introspection._market_regime_rows(db, DAY)
    assert optimized == baseline
    assert {"symbol": "A", "currency": "ARS", "first_price": "001.010", "last_price": "9.0"} in optimized
    assert introspection.breadth_observation(optimized) == introspection.breadth_observation(baseline)
    assert introspection._market_regime_rows(db, "2027-01-01") == []


def test_ingestion_keeps_missing_empty_and_nonpositive_history(db):
    empty = introspection._ingestion_counts(db)
    assert empty == {"sources": [], "last_market_date": None, "last_download": None,
                     "instruments": 0, "rows": 0, "raw": 0, "candle_versions": 0,
                     "latest_candle_known_at": None}
    db.executescript("""CREATE TABLE production_history(date_to TEXT,downloaded_at TEXT,row_count INTEGER);
        CREATE TABLE historical_raw_archive(id INTEGER);
        CREATE TABLE candle_versions(known_at TEXT);""")
    assert introspection._ingestion_counts(db) == empty
    db.executemany("INSERT INTO production_history VALUES (?,?,?)", [
        ("2026-12-01", "2026-12-03", 125), ("2026-12-09", "2026-12-08", 0),
        ("2026-12-02", "2026-12-12", -20), (None, None, None)])
    db.executemany("INSERT INTO candle_versions VALUES (?)", [(DAY,), (None,), ("2026-12-23",)])
    db.executemany("INSERT INTO historical_raw_archive VALUES (?)", [(1,), (2,)])
    assert introspection._ingestion_counts(db) == dict(empty,
        last_market_date="2026-12-09", last_download="2026-12-12", instruments=1,
        rows=105, raw=2, candle_versions=3, latest_candle_known_at="2026-12-23")


def test_hourly_aggregates_keep_sql_null_and_exact_offsets(db):
    db.executescript("""CREATE TABLE trade_gate_evaluations(evaluated_at TEXT,final_result TEXT);
        CREATE TABLE scalping_candidates(evaluated_at TEXT,action TEXT);""")
    gate_rows = [(DAY, "BLOCKED"), ("2026-12-22T03:00:00Z", "OPENED_SIMULATED"),
                 (DAY, "HOLD"), (DAY, None), ("2026-12-22T02:59:59Z", "BLOCKED"),
                 ("bad", "OPENED_SIMULATED"), ("2026-12-24", "BLOCKED")]
    scalping_rows = [(DAY, "BUY_CANDIDATE"), (DAY, "HOLD"), (DAY, None),
                     ("2026-12-22T02:59:59Z", "BUY_CANDIDATE"),
                     ("2026-12-24", "REJECTED")]
    db.executemany("INSERT INTO trade_gate_evaluations VALUES (?,?)", gate_rows)
    db.executemany("INSERT INTO scalping_candidates VALUES (?,?)", scalping_rows)
    assert introspection._hourly_gate_counts(db, DAY) == {
        "evaluated_1h": 5, "blocked_1h": 2, "opened_1h": 1}
    assert introspection._hourly_scalping_counts(db, DAY) == {
        "evaluated_1h": 4, "approved_1h": 1, "rejected_1h": 2}
    assert introspection._hourly_gate_counts(db, "2027-01-01") == {
        "evaluated_1h": 0, "blocked_1h": 0, "opened_1h": 0}
    db.execute("DROP TABLE scalping_candidates")
    assert introspection._hourly_scalping_counts(db, DAY) == {
        "evaluated_1h": 0, "approved_1h": 0, "rejected_1h": 0}


def test_sector_only_exact_open_identities_and_no_unrelated_json_decode(db, monkeypatch):
    db.executescript("""CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,
        opened_at TEXT,symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT);
        CREATE TABLE financial_instrument_catalog(ticker TEXT NOT NULL,instrument_type TEXT NOT NULL,
        market TEXT NOT NULL,currency TEXT NOT NULL,settlement TEXT NOT NULL,
        status TEXT NOT NULL,metadata_json TEXT NOT NULL,
        PRIMARY KEY(ticker,instrument_type,market,currency,settlement));""")
    base = ("GGAL", "ACCIONES", "BYMA", "ARS", "CI")
    positions = [("1", "OPEN", "2026-12-22T00:01", *base),
                 ("2", "OPEN", "2026-12-22T00:02", *base),
                 ("3", "OPEN", "2026-12-22T00:03", "GGAL", "ACCIONES", "BYMA", "USD", "CI"),
                 ("4", "OPEN", "2026-12-22T00:04", "GGAL", "ACCIONES", "BYMA", "ARS", "24"),
                 ("5", "OPEN", "2026-12-22T00:05", "GGAL", "CEDEARS", "BYMA", "ARS", "CI"),
                 ("6", "OPEN", "2026-12-22T00:06", "GGAL", "ACCIONES", "OTHER", "ARS", "CI"),
                 ("7", "OPEN", "2026-12-22T00:07", "GGAL", "ACCIONES", "BYMA", None, "CI"),
                 ("8", "CLOSED", "2026-12-22T00:08", "OTHER", "ACCIONES", "BYMA", "ARS", "CI"),
                 ("9", "OPEN", "2026-12-22T00:09", "GGAL", "ACCIONES", "BYMA", "USD", "24")]
    catalog = [(*base, "AVAILABLE", '{"sector":"Banking","sectorName":" Banking "}'),
               ("GGAL", "ACCIONES", "BYMA", "USD", "CI", "AVAILABLE", '{"sector":"Financial","industry":"Banking"}'),
               ("GGAL", "ACCIONES", "BYMA", "ARS", "24", "REJECTED", '{"sector":"Other"}'),
               ("GGAL", "CEDEARS", "BYMA", "ARS", "CI", "AVAILABLE", '["invalid"]'),
               ("GGAL", "ACCIONES", "OTHER", "ARS", "CI", "AVAILABLE", '{'),
               ("GGAL", "ACCIONES", "BYMA", "USD", "24", "AVAILABLE", '{"industryName":"Energy"}'),
               ("OTHER", "ACCIONES", "BYMA", "ARS", "CI", "AVAILABLE", '{"sector":"Closed only"}')]
    db.executemany("INSERT INTO financial_instrument_catalog VALUES (?,?,?,?,?,?,?)", catalog)
    db.executemany("INSERT INTO paper_positions VALUES (?,?,?,?,?,?,?,?)", reversed(positions))
    real_loads = json.loads
    loaded = []
    def track(payload):
        loaded.append(payload)
        return real_loads(payload)
    monkeypatch.setattr(introspection.json, "loads", track)
    actual = introspection._sector_positions(db)
    assert [r["paper_id"] for r in actual] == ["1", "2", "3", "4", "5", "6", "7", "9"]
    assert [r["sector"] for r in actual] == ["Banking", "Banking", None, None, None, None, None, "Energy"]
    assert len(loaded) == 5  # Duplicate positions still read one catalog row.
    assert not any("Closed only" in s or '"sector":"Other"' in s for s in loaded)
    assert introspection.sector_observation(actual)["mapped_positions"] == 3
    assert introspection.sector_observation(actual)["unmapped_positions"] == 5


def test_optimized_observations_do_not_defer_or_remove_critical_alerts(tmp_path, monkeypatch):
    from datetime import datetime
    from test_rc6_a903_introspection_financial_guard import _fixture

    path = _fixture(tmp_path, monkeypatch, counter=1)
    now = datetime.now(introspection.TZ).isoformat()
    monkeypatch.setattr(introspection, "byma_paper_spot_phase", lambda at: "OPEN")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    # Even old (not today's) corrupt learning PnL remains CRITICAL; the
    # observational aggregation optimization cannot conceal it or change
    # the gate/counter/auth anomalies and their Telegram transport.
    with sqlite3.connect(path) as c:
        c.executescript("""CREATE TABLE api_health(component TEXT,state TEXT,checked_at TEXT,
            last_success_at TEXT,detail TEXT,source TEXT);
            CREATE TABLE paper_notification_outbox(event_key TEXT UNIQUE,kind TEXT,body TEXT,
            priority INTEGER,created_at TEXT,next_attempt_at TEXT,state TEXT);""")
        c.execute("INSERT INTO api_health VALUES('IOL_REST_AUTH','ROJO',?,?,'','IOL REST')", (now,now))
        c.execute("INSERT INTO trade_gate_evaluations VALUES(?,'OPENED_SIMULATED','BLOCK','APPROVE','gate','GGAL','{}')", (now,))
        c.execute("""INSERT INTO paper_positions VALUES
            ('bad','CLOSED','2026-01-01','2026-01-01','NaN','ARS','{}','GGAL','ACCIONES','BYMA','CI')""")
        c.execute("INSERT INTO paper_fills VALUES('bad','SELL_SIMULATED')")
    report = introspection.collect()
    report["verdict"] = introspection.verdict(report)
    assert report["verdict"] == "CRITICAL"
    assert report["anomalies"][:4] == ["gate_contradiction_opened_simulated",
        "learning_expectancy_unverified", "real_orders_sent_nonzero",
        "iol_auth_unavailable_during_open_market"]
    assert report["economics"]["opened_1h"] == 1
    assert report["learning_expectancy"] == []
    assert introspection.enqueue_critical(report, "same-cut") is True
    assert introspection.enqueue_critical(report, "same-cut") is False
    with sqlite3.connect(path) as c:
        kind, body, priority = c.execute("SELECT kind,body,priority FROM paper_notification_outbox").fetchone()
    assert (kind, priority) == ("INTROSPECTION", 0)
    assert all(code in body for code in report["anomalies"][:3])
    assert "Gateway de IOL REST" in body

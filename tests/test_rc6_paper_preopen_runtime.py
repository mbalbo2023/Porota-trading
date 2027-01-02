"""Real SQLite contracts for the causal read-only PAPER preopen bridge."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from time import monotonic

import pytest

from cu_history_store_v2_hf6 import Candle, append_many
from rc6_dynamic_universe.tradeability import anomaly_events, freeze_preopen, rank_tradeability
import rc6_paper_preopen as preopen

AS_OF = "2026-10-05T13:15:00+00:00"
OPEN = "2026-10-05T13:30:00+00:00"
CUT = "2026-10-02T20:00:05+00:00"
A = {"ticker": "A", "instrument_type": "ACCIONES", "market": "BYMA", "currency": "ARS", "settlement": "A-24HS"}
B = {**A, "ticker": "B", "instrument_type": "CEDEARS"}
BOND = {**A, "ticker": "BOND", "instrument_type": "BONOS"}
CATALOG = [A, B, BOND]


def _sessions():
    sessions = []
    day = date(2026, 10, 2)
    while len(sessions) < 20:
        if preopen.calendar.es_dia_habil_operativo(day):
            sessions.append(day.isoformat())
        day -= timedelta(days=1)
    return sorted(sessions)


def _make_database(path, *, catalogue=CATALOG):
    with sqlite3.connect(path) as connection:
        connection.executescript("""
          CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
          INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
          CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,
            currency TEXT,settlement TEXT,status TEXT,capability TEXT);
          CREATE TABLE production_history(symbol TEXT,instrument_type TEXT,settlement TEXT,
            date_from TEXT,date_to TEXT,downloaded_at TEXT,row_count INTEGER,payload_json TEXT);
          CREATE TABLE historical_raw_archive(id INTEGER PRIMARY KEY,origin TEXT,row_key TEXT,
            body_hash TEXT,recorded_at TEXT,quality TEXT,body_json TEXT);
          CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source TEXT,observed_at TEXT,
            symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,
            book_at TEXT,bid TEXT,ask TEXT,bid_size TEXT,ask_size TEXT,contract_json TEXT);
          CREATE TABLE ppi_intraday_points(symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,
            settlement TEXT,event_at TEXT,price TEXT,volume TEXT,first_received_at TEXT,
            last_verified_at TEXT,source TEXT);
        """)
        for record in catalogue:
            connection.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'AVAILABLE','READY_PAPER_SPOT')",
                               tuple(record[name] for name in preopen.IDENTITY_FIELDS))
    return path


def _history(path, *, metadata=True, volume=100, available=None, source="PPI_PRODUCTION_HISTORY", adjusted=False):
    class FixtureStore:
        @contextmanager
        def connect(self):
            connection=sqlite3.connect(path)
            connection.row_factory=sqlite3.Row
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
    records=[]
    for day in _sessions():
        data={"source_at":day+"T20:00:00+00:00","currency":"ARS","volume_unit":"SHARES"} if metadata else {}
        records.append(Candle('A','ACCIONES','BYMA','A-24HS',day,100,101,99,100,
            volume,source,adjusted,available or day+'T20:00:02+00:00',data,
            currency='ARS',price_basis='UNKNOWN_ADJUSTED' if adjusted else 'RAW',
            volume_kind='QUANTITY' if metadata else 'UNKNOWN',
            provider_at=day+'T20:00:00+00:00' if metadata else None))
    append_many(FixtureStore(),records)


def _books(path, *, explicit_units=False, available=None):
    with sqlite3.connect(path) as connection:
        for seconds in (50, 52, 54):
            contract = {"quantity_unit": "SHARES"} if explicit_units else {"family": "ACCIONES"}
            connection.execute("""INSERT INTO market_snapshots VALUES(NULL,'PPI_CURRENT_BOOK',?,
              'A','ACCIONES','BYMA','ARS','A-24HS',?,'99.9','100.1','20','30',?)""",
              (available or f"2026-10-02T19:59:{seconds+1}+00:00", f"2026-10-02T19:59:{seconds}+00:00", json.dumps(contract)))


def _points(path, *, revised_after_cut=False):
    with sqlite3.connect(path) as connection:
        for index, day in enumerate(_sessions()[-5:]):
            for minute in (25, 30):
                event = datetime.fromisoformat(day+"T13:30:00+00:00")+timedelta(minutes=minute)
                received = event+timedelta(seconds=1)
                connection.execute("INSERT INTO ppi_intraday_points VALUES('A','ACCIONES','BYMA','ARS','A-24HS',?,?,?,?,?,'PPI_MARKETDATA_INTRADAY')",
                  (event.isoformat(), str(100 if minute == 25 else 100+index*.1), "900000", received.isoformat(), AS_OF if revised_after_cut else received.isoformat()))


def _read(path, history=None, **kwargs):
    return preopen.build_preopen_inputs(path, history, as_of=AS_OF, session_open=OPEN, cutoff=CUT, **kwargs)


def _rank(inputs):
    return rank_tradeability(CATALOG, inputs["history"], inputs["preopen_observations"], cutoff=CUT, sessions=inputs["sessions"])


def _payload(*, unit="SHARES", currency="ARS"):
    return [{"date": day+"T20:00:00+00:00", "openingPrice": 100, "max": 101, "min": 99,
             "price": 100, "volume": 100, "volume_unit": unit, "turnover": 10000,
             "turnover_currency": currency, "trades": 10} for day in _sessions()]


def _production(path, *, payload=None, available=CUT):
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO production_history VALUES('A','ACCIONES','A-24HS',?,?,?,20,?)",
                           (_sessions()[0], _sessions()[-1], available, json.dumps(payload if payload is not None else _payload())))


def test_exact_iol_trade_activity_and_depth_never_manufacture_daily_volume(tmp_path):
    path = _make_database(tmp_path/"native.db")
    _books(path)
    with sqlite3.connect(path) as db:
        db.executescript("""
          ALTER TABLE market_snapshots ADD COLUMN metadata_source TEXT;
          ALTER TABLE market_snapshots ADD COLUMN iol_trade_evidence TEXT;
          ALTER TABLE market_snapshots ADD COLUMN trade_at TEXT;
          ALTER TABLE market_snapshots ADD COLUMN last TEXT;
          ALTER TABLE market_snapshots ADD COLUMN last_kind TEXT;
          CREATE INDEX idx_snapshot_trade_window ON market_snapshots(symbol,asset_class,settlement,currency,market,
             julianday(trade_at),julianday(substr(trade_at,1,10)),id) WHERE trade_at IS NOT NULL;
        """)
        for i, at, book in db.execute("SELECT id,observed_at,book_at FROM market_snapshots").fetchall():
            proof = dict(identity=list(preopen.identity(A)), gateway_generation="c"*64,
                         trade_at=book, received_at=book, quote_received_at=at, price="100", day_nominals="512",
                         depth_basis=dict(source="IOL_REST_DEPTH_SIZE_UNIT", unit="SHARES", digest="d"*64,
                                          book_at=book, received_at=at, bid_size="20", ask_size="30"))
            if i == 1: proof["identity"][-1] = "INMEDIATA"
            if i == 2: proof["depth_basis"]["ask_size"] = "31"
            db.execute("""UPDATE market_snapshots SET metadata_source='IOL_REST', trade_at=book_at,
                        last='100',last_kind='TRADE',iol_trade_evidence=? WHERE id=?""",(json.dumps(proof), i))
    inputs = _read(path)
    assert Counter(row["depth_unit"] for row in inputs["preopen_observations"]) == {"SHARES":1,"NO_VERIFICADO":2}
    assert inputs["quality"]["status"] == "NO_VERIFICADO"
    witness, = inputs["history"]
    assert witness["activity_only"] and "volume" not in witness and "trades" not in witness
    assert preopen.identity(witness) == preopen.identity(A)
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO market_snapshots SELECT 4,source,?,symbol,asset_class,market,
                      currency,settlement,book_at,bid,ask,bid_size,ask_size,contract_json,
                      metadata_source,iol_trade_evidence,trade_at,last,last_kind
                      FROM market_snapshots WHERE id=3""", ("2026-10-02T20:00:00.000001+00:00",))
    assert _read(path)["history"] == inputs["history"]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE market_snapshots SET observed_at=? WHERE id=3", (AS_OF,))
    earlier, = _read(path)["history"]
    assert earlier["published_at"] == "2026-10-02T19:59:53+00:00"
    with sqlite3.connect(path) as db:
        db.execute("UPDATE market_snapshots SET observed_at=? WHERE id=2", (AS_OF,))
    # The remaining in-window receipt belongs to another settlement term.
    assert not _read(path)["history"]
    _production(path)
    assert len(_read(path)["history"]) == 20


def test_book_lookup_bounds_the_existing_receipt_index_on_both_sides(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _books(source)
    with sqlite3.connect(source) as c:
        c.execute("CREATE INDEX idx_rc6_market_snapshot_observed_jd ON market_snapshots(julianday(observed_at),id)")
        # Enough unrelated rows to fail a full scan under the instruction budget.
        c.execute("""WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<20000)
                     INSERT INTO market_snapshots(id,observed_at,book_at)
                     SELECT 3+n, '2026-09-30T13:30:00Z','2026-09-30T13:30:00Z' FROM seq""")
        c.execute("PRAGMA query_only=ON")
        c.row_factory = sqlite3.Row
        # Counts VM work, independently of the CI machine's wall clock.
        c.set_progress_handler(lambda: 1, 10000)
        quality = {"source_rows_read": {}, "truncated_sources": []}
        rejected = Counter()
        records = preopen._read_books(c, {"market_snapshots"},
              preopen._identity_indexes(CATALOG, CATALOG), set(_sessions()),
              datetime.fromisoformat(CUT), quality, rejected, 50000)
        assert len(records) == quality["source_rows_read"]["market_snapshots"] == 3
        assert rejected == {"DEPTH_UNIT_NO_VERIFICADO": 3}


def test_indexed_preopen_keeps_cut_clock_order_and_rejects_reversed_clocks(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _books(source, explicit_units=True)
    with sqlite3.connect(source) as c:
        c.execute("UPDATE market_snapshots SET observed_at=?,book_at=? WHERE id=1",
                  ("2026-10-02T16:45:05-03:00", "2026-10-02T19:45:05Z"))
        c.execute("UPDATE market_snapshots SET observed_at=? WHERE id=2", (CUT,))
        c.execute("UPDATE market_snapshots SET observed_at=? WHERE id=3", ("2026-10-02T19:59:53Z",))
    legacy = _read(source)
    with sqlite3.connect(source) as c:
        c.execute("CREATE INDEX idx_rc6_market_snapshot_observed_jd ON market_snapshots(julianday(observed_at),id)")
    indexed = _read(source)
    assert indexed == legacy
    assert len(indexed["preopen_observations"]) == 2
    assert indexed["quality"]["rejected_inputs"]["SOURCE_CLOCK_ORDER_INVALID"] == 1


def test_history_seek_keeps_exact_term_and_does_not_scan_unrelated_versions(tmp_path):
    history = tmp_path/"history.db"
    _history(history)
    with sqlite3.connect(history) as c:
        # Non-matching terms must not consume the limited output of the reader.
        fields = [v[1] for v in c.execute("PRAGMA table_info(history_versions_v2)") if v[1] != "id"]
        projection = ",".join("'UNKNOWN'" if name == "settlement" else name for name in fields)
        c.execute(f"INSERT INTO history_versions_v2 ({','.join(fields)}) SELECT {projection} FROM history_versions_v2")
        projection = ",".join("'OTHER'||seq.n" if name == "symbol" else name for name in fields)
        c.execute(f"""WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<12000)
                    INSERT INTO history_versions_v2 ({','.join(fields)})
                    SELECT {projection} FROM history_versions_v2 CROSS JOIN seq WHERE id=1""")
        # Use the same symbol and family as a real request. A partial index
        # seek must still traverse all these unrelated historical revisions.
        unrelated = {"settlement":"'UNKNOWN'", "currency":"'EUR'", "market":"'OTHER'", "date":"'2018-01-02'"}
        for field, value in unrelated.items():
            projection = ",".join(value if name == field else "'outside-'||seq.n" if name == "payload_hash"
                                  else name for name in fields)
            c.execute(f"""WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<3000)
                        INSERT INTO history_versions_v2 ({','.join(fields)})
                        SELECT {projection} FROM history_versions_v2 CROSS JOIN seq WHERE id=1""")
        c.execute("PRAGMA query_only=ON")
        c.row_factory = sqlite3.Row
        c.set_progress_handler(lambda: 1, 15000)
        quality = {"source_rows_read": {}, "truncated_sources": []}
        # Separate currency seeks must not duplicate results or relax identity checks.
        catalog = [A, {**A, "currency": "USD"}]
        records = preopen._read_history_versions(c, {"history_versions_v2"},
            preopen._identity_indexes(catalog, catalog), _sessions(), datetime.fromisoformat(CUT),
            quality, Counter(), 20)
        assert len(records) == quality["source_rows_read"]["history_versions_v2"] == 20
        assert not quality["truncated_sources"]
        assert all((r["currency"], r["settlement"]) == ("ARS", "A-24HS") for r in records)


@pytest.mark.parametrize("indexed", [True, False])
def test_history_does_not_reassign_a_version_to_a_different_currency_or_market(tmp_path, indexed):
    catalog = [A, {**A, "currency": "USD"}, {**A, "market": "OTHER"}]
    source = _make_database(tmp_path/"trading.db", catalogue=catalog)
    history = tmp_path/"history.db"
    _history(history)
    with sqlite3.connect(history) as c:
        if not indexed:
            c.execute("DROP INDEX idx_history_versions_v2_identity")
        # The payload still claims ARS for row 1 and BYMA for row 2.
        c.execute("UPDATE history_versions_v2 SET currency='USD' WHERE id=1")
        c.execute("""UPDATE history_versions_v2 SET market='OTHER',
                     metadata_json=json_set(metadata_json,'$.market','BYMA') WHERE id=2""")
        c.execute("""UPDATE history_versions_v2 SET metadata_json=json_remove(metadata_json,'$.currency')
                     WHERE id=3""")
    result = _read(source, history)
    assert len(result["history"]) == 17
    assert {v["session"] for v in result["history"]} == set(_sessions()[3:])
    assert result["quality"]["rejected_inputs"]["SOURCE_IDENTITY_NO_VERIFICADO"] == 3


def test_unindexed_history_preserves_valid_results(tmp_path):
    trading = _make_database(tmp_path/"trading.db")
    history = tmp_path/"history.db"
    _history(history)
    before = _read(trading, history)
    with sqlite3.connect(history) as c:
        c.execute("DROP INDEX idx_history_versions_v2_identity")
    after = _read(trading, history)
    assert before["history"] == after["history"] and len(after["history"]) == 20


def test_history_store_real_versions_feed_frozen_rank_and_keep_full_catalogue(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    history = tmp_path/"history.db"
    _history(history)
    _books(source, explicit_units=True)
    inputs = _read(source, history)
    assert len(inputs["history"]) == 20
    assert inputs["quality"]["ready_catalog_count"] == 3
    assert inputs["quality"]["source_database_effect"] == "READ_ONLY"
    report = _rank(inputs)
    assert [row["ticker"] for row in report["rows"]] == ["A", "B", "BOND"]
    assert report["rows"][0]["components"]["activity20"]["value"] == 1
    assert report["rows"][0]["components"]["median_volume"]["unit"] == "SHARES"
    assert report["rows"][0]["components"]["range_bps"]["value"] == 200
    assert report["rows"][0]["tradeable"]
    assert report["rows"][1]["components"]["activity20"]["status"] == "NO_VERIFICADO"
    frozen = freeze_preopen(report, frozen_at=AS_OF, session_open=OPEN, capacity_fingerprint="observed-capacity")
    assert len(frozen.payload["rows"]) == len(CATALOG)
    assert frozen.payload["real_orders_sent"] == 0


def test_eventless_history_store_versions_never_invent_event_or_volume_unit(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    history = tmp_path/"history.db"
    _history(history, metadata=False)
    inputs = _read(source, history)
    assert inputs["history"] == []
    assert inputs["quality"]["rejected_inputs"]["HISTORY_SOURCE_EVENT_TIME_NO_VERIFICADO"] == 20
    assert _rank(inputs)["rows"][0]["components"]["median_volume"]["value"] is None


def test_append_only_raw_history_survives_later_mutable_production_revision(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    wrapper = {"symbol": "A", "asset_class": "ACCIONES", "settlement": "A-24HS", "metadata": A,
               "payload_json": json.dumps(_payload())}
    with sqlite3.connect(source) as connection:
        connection.execute("INSERT INTO historical_raw_archive VALUES(1,'PPI_HISTORY','row','hash',?,'VALID_PAYLOAD',?)",
                           (CUT, json.dumps(wrapper)))
    _production(source, payload=[dict(row, volume=999999) for row in _payload()], available=AS_OF)
    inputs = _read(source)
    assert len(inputs["history"]) == 20
    assert all(row["volume"] == 100 for row in inputs["history"])
    assert inputs["quality"]["source_rows_read"]["historical_raw_archive"] == 1
    assert inputs["quality"]["source_rows_read"]["production_history"] == 0


def test_history_versions_reconstruct_causal_source_authority_at_cutoff(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    history = tmp_path/"history.db"
    _history(history)
    _history(history, volume=999, source="DATA912", available=CUT)
    _history(history, volume=999999, available=AS_OF)
    inputs = _read(source, history)
    assert all(row["volume"] == 100 for row in inputs["history"])
    assert all(row["source"] == "PPI_PRODUCTION_HISTORY" for row in inputs["history"])


def test_daily_raw_units_currency_and_timestamp_absence_stay_unknown(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _production(source, payload=_payload(unit="NOMINAL", currency="USD"))
    _books(source)
    inputs = _read(source)
    row = _rank(inputs)["rows"][0]
    assert row["components"]["median_volume"]["value"] is None
    assert row["components"]["median_turnover"]["value"] is None
    assert row["components"]["depth_paper_multiple"]["value"] is None
    assert inputs["quality"]["status"] == "NO_VERIFICADO"
    assert "VOLUME_UNIT_NO_VERIFICADO" in inputs["quality"]["rejected_inputs"]
    with sqlite3.connect(source) as connection:
        connection.execute("DELETE FROM production_history")
    _production(source, payload=[dict(row, date=row["date"][:10]) for row in _payload()])
    assert _read(source)["history"] == []


def test_previous_intraday_prices_drive_real_profile_without_relabeling_interval_volume(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _points(source)
    inputs = _read(source)
    assert len(inputs["intraday_history"]) == 10
    assert {row["minute_of_session"] for row in inputs["intraday_history"]} == {25, 30}
    assert all(row["volume_unit"] == "NO_VERIFICADO" and "cumulative_volume" not in row for row in inputs["intraday_history"])
    current = [{**A, "session": "2026-10-05", "minute_of_session": minute, "price": price,
                "observed_at": f"2026-10-05T13:{30+minute}:00+00:00" if minute < 30 else "2026-10-05T14:00:00+00:00",
                "published_at": f"2026-10-05T13:{30+minute}:01+00:00" if minute < 30 else "2026-10-05T14:00:01+00:00",
                "source": "IOL_REST", "usable": True} for minute, price in ((25, 100), (30, 110))]
    event = anomaly_events(inputs["intraday_history"], current, as_of="2026-10-05T14:00:02+00:00")["events"][0]
    assert event["features"]["profile_sessions"] == 5
    assert event["features"]["normalized_price_shock"] > 3
    assert event["features"]["rvol"] is None
    assert event["promotion_candidate"]
    assert event["entry_authority"] is False


def test_mutable_intraday_revision_verified_after_cutoff_cannot_reconstruct_past_value(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _points(source, revised_after_cut=True)
    assert _read(source)["intraday_history"] == []


def test_request_identity_ambiguity_never_assigns_history_to_currency_sibling(tmp_path):
    source = _make_database(tmp_path/"trading.db", catalogue=[A, {**A, "currency": "USD"}, BOND])
    _production(source)
    inputs = _read(source)
    assert inputs["history"] == []
    assert inputs["quality"]["ready_catalog_count"] == 3
    assert inputs["quality"]["rejected_inputs"]["SOURCE_IDENTITY_NO_VERIFICADO"] == 1


def test_nonready_currency_sibling_still_makes_provider_request_ambiguous(tmp_path):
    source = _make_database(tmp_path/"trading.db", catalogue=[A, {**A, "currency": "USD"}, BOND])
    with sqlite3.connect(source) as connection:
        connection.execute("UPDATE financial_instrument_catalog SET capability='DATA_ONLY' WHERE currency='USD'")
    _production(source)
    inputs = _read(source)
    assert inputs["history"] == []
    assert inputs["quality"]["ready_catalog_count"] == 2
    assert inputs["quality"]["rejected_inputs"]["SOURCE_IDENTITY_NO_VERIFICADO"] == 1


def test_explicit_later_publication_cannot_be_backdated_by_earlier_receipt(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _production(source, payload=[dict(row, published_at=AS_OF) for row in _payload()])
    inputs = _read(source)
    assert inputs["history"] == []
    assert inputs["quality"]["rejected_inputs"]["FUTURE_INFORMATION_REJECTED"] == 20


def test_oversized_payload_is_never_loaded_or_silently_used(tmp_path, monkeypatch):
    source = _make_database(tmp_path/"trading.db")
    _production(source)
    monkeypatch.setattr(preopen, "MAX_PAYLOAD_BYTES", 100)
    inputs = _read(source)
    assert inputs["history"] == []
    assert "production_history_oversized_payload" in inputs["quality"]["truncated_sources"]
    assert inputs["quality"]["payload_bytes_read"] == 0


def test_calendar_uses_audited_holidays_and_does_not_guess_unaudited_year(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    inputs = preopen.build_preopen_inputs(source, as_of="2026-10-13T13:15:00Z", session_open="2026-10-13T13:30:00Z", cutoff="2026-10-12T23:00:00Z")
    assert inputs["sessions"][-1] == "2026-10-09"
    assert "2026-10-12" not in inputs["sessions"]
    inputs = preopen.build_preopen_inputs(source, as_of="2027-01-04T13:15:00Z", session_open="2027-01-04T13:30:00Z", cutoff="2027-01-03T23:00:00Z")
    assert inputs["sessions"] == []
    assert inputs["quality"]["calendar_status"] == "AUDITED_CALENDAR_NO_VERIFICADO"


def test_reader_does_not_negotiate_wal_or_take_writer_lock(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _production(source)
    before = source.read_bytes()
    with sqlite3.connect(source, timeout=.01) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE production_history SET downloaded_at=?", (AS_OF,))
        started = monotonic()
        inputs = _read(source)
        assert monotonic()-started < .5
        assert len(inputs["history"]) == 20
        writer.rollback()
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert source.read_bytes() == before
    assert not source.with_name(source.name+"-wal").exists()
    assert not source.with_name(source.name+"-shm").exists()


def test_authorizer_forbids_source_mutations_and_closes_read_transaction(tmp_path, monkeypatch):
    source = _make_database(tmp_path/"trading.db")
    _production(source)
    original = sqlite3.connect
    forbidden = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_CREATE_TABLE,
                 sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_INDEX}
    observed = []
    def guarded(path, *args, **kwargs):
        assert str(path).endswith("?mode=ro")
        assert kwargs["uri"] is True
        connection = original(path, *args, **kwargs)
        def authorize(action, first, second, database, origin):
            if action in forbidden or (action == sqlite3.SQLITE_PRAGMA and first == "journal_mode" and second is not None):
                observed.append((action, first, second))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        return connection
    monkeypatch.setattr(preopen.sqlite3, "connect", guarded)
    assert len(_read(source)["history"]) == 20
    assert observed == []
    # An unclosed read transaction would block this DELETE-journal writer.
    with original(source, timeout=.01) as writer:
        writer.execute("UPDATE observer_state SET real_orders_sent=0")


def test_exclusive_writer_contention_is_bounded_and_explicit(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    with sqlite3.connect(source) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        started = monotonic()
        inputs = _read(source)
        assert monotonic()-started < .5
        assert inputs["history"] == []
        assert inputs["quality"]["unavailable_sources"] == ["trading:OperationalError"]
        writer.rollback()


def test_missing_sources_are_not_created_and_safety_failures_propagate(tmp_path):
    missing = tmp_path/"missing.db"
    inputs = _read(missing)
    assert not missing.exists()
    assert inputs["quality"]["unavailable_sources"] == ["trading:FileNotFoundError"]
    source = _make_database(tmp_path/"trading.db")
    inputs = _read(source, missing)
    assert inputs["quality"]["unavailable_sources"] == ["history:FileNotFoundError"]
    with sqlite3.connect(source) as connection:
        connection.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="PAPER_SAFETY_REQUIRED"):
        _read(source)


def test_full_catalogue_truncation_and_invalid_cuts_fail_closed(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    with pytest.raises(ValueError, match="CATALOG_READ_TRUNCATED"):
        _read(source, row_limit=1)
    with pytest.raises(ValueError, match="PREOPEN_CUT_READ_OPEN_ORDER_REQUIRED"):
        preopen.build_preopen_inputs(source, as_of=OPEN, session_open=OPEN, cutoff=CUT)
    with pytest.raises(ValueError, match="AWARE_TIMESTAMP_REQUIRED"):
        preopen.build_preopen_inputs(source, as_of="2026-10-05T13:15:00", session_open=OPEN, cutoff=CUT)


def test_daily_publication_before_close_and_malformed_intraday_clocks_are_rejected(tmp_path):
    source = _make_database(tmp_path/"trading.db")
    _production(source, available="2026-10-02T19:00:00+00:00")
    _points(source)
    with sqlite3.connect(source) as connection:
        connection.execute("UPDATE ppi_intraday_points SET first_received_at=?", (CUT,))
    inputs = _read(source)
    assert len(inputs["history"]) == 19
    assert inputs["intraday_history"] == []
    assert inputs["quality"]["rejected_inputs"]["INTRADAY_AVAILABILITY_CLOCK_ORDER_INVALID"] == 10
    assert _rank(inputs)["rows"][0]["components"]["activity20"]["value"] is None


@pytest.mark.parametrize("rows", [
    [(1, "PRODUCTION_PAPER", 0.0)],
    [(1.0, "PRODUCTION_PAPER", 0)],
    [(1, "PRODUCTION_PAPER", 0), (1, "PRODUCTION_PAPER", 1)],
    [(1, "PRODUCTION_PAPER", 0), (2, "PRODUCTION_PAPER", 1)],
    [(2, "PRODUCTION_PAPER", 0)],
])
def test_preopen_source_requires_exact_ledger_zero(tmp_path, rows):
    source = _make_database(tmp_path / "trading.db")
    with sqlite3.connect(source) as db:
        db.execute("DROP TABLE observer_state")
        db.execute("CREATE TABLE observer_state(id, mode, real_orders_sent)")
        db.executemany("INSERT INTO observer_state VALUES(?,?,?)", rows)
    with pytest.raises(ValueError, match="^PAPER_SAFETY_REQUIRED$"):
        _read(source)


# IOL cutover (2026-12-26 ART) is a source boundary, not a purge of history.
@pytest.mark.parametrize("origin", ["production_history", "historical_raw_archive"])
def test_preopen_retired_daily_provider_excluded_before_limit(origin):
    key = A
    sessions = {"2026-12-23", "2026-12-30"}
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE production_history(symbol,instrument_type,settlement,downloaded_at,row_count,payload_json)")
        connection.execute("CREATE TABLE historical_raw_archive(id INTEGER PRIMARY KEY,origin,recorded_at,body_json)")
        for day in sorted(sessions):
            data = [{**key, "date": day+"T20:00:00Z", "volume": 100, "volume_unit": "SHARES"}]
            received = day+"T22:00:00Z"
            if origin == "production_history":
                connection.execute("INSERT INTO production_history VALUES(?,?,?,?,?,?)", (
                    key["ticker"], key["instrument_type"], key["settlement"], received, 1, json.dumps(data)))
            else:
                wrapper = {"metadata": key, "payload_json": json.dumps(data)}
                connection.execute("INSERT INTO historical_raw_archive VALUES(NULL,'PPI_HISTORY',?,?)",
                                   (received, json.dumps(wrapper)))
        connection.execute("PRAGMA query_only=ON")
        quality = {"source_rows_read": {}, "truncated_sources": []}
        rows = preopen._read_daily(connection, {origin}, preopen._identity_indexes([key], [key]),
            sessions, preopen.stamp("2026-12-30T23:00:00Z"), quality, Counter(), 1, monotonic()+1)
    assert [(r["session"], r["source"]) for r in rows] == [("2026-12-23", "PPI_PRODUCTION_HISTORY")]
    assert quality["truncated_sources"] == []


def test_preopen_retired_history_version_excluded_before_limit():
    key = A
    day = "2026-12-30"
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("""CREATE TABLE history_versions_v2(id INTEGER PRIMARY KEY,
          symbol,instrument_type,market,currency,settlement,date,source,adjusted,observed_at,
          version_known_at,metadata_json,volume)""")
        for source, minute, volume in (("IOL_REST", "00", 50), ("PPI_API", "30", 1000)):
            received = day+f"T22:{minute}:00Z"
            metadata = {"source_at": day+"T20:00:00Z", "currency": "ARS", "volume_unit": "SHARES"}
            connection.execute("INSERT INTO history_versions_v2 VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*tuple(key[name] for name in preopen.IDENTITY_FIELDS), day, source, 0, received, received,
                 json.dumps(metadata), volume))
        connection.execute("PRAGMA query_only=ON")
        quality = {"source_rows_read": {}, "truncated_sources": []}
        rows = preopen._read_history_versions(connection, {"history_versions_v2"},
            preopen._identity_indexes([key], [key]), [day], preopen.stamp(day+"T23:00:00Z"),
            quality, Counter(), 1, monotonic()+1)
    assert [(r["source"], r["volume"]) for r in rows] == [("IOL_REST", 50)]
    assert quality["truncated_sources"] == []


def test_preopen_retired_daily_choice_respects_market_cutover():
    def row(day, received, source, volume):
        return {**A, "session": day, "source": source, "observed_at": day+"T20:00:00Z",
                "published_at": received, "volume": volume}
    before = "2026-12-23"
    after = "2026-12-30"
    old = row(before, "2026-12-23T21:00:00Z", "PPI_API", 10)
    native = row(after, "2026-12-30T21:00:00Z", "IOL_REST", 50)
    retired = row(after, "2026-12-30T22:00:00Z", "PPI_API", 1000)
    late_replay = row(before, "2026-12-26T03:00:00Z", "PPI_API", 999)
    assert preopen._chosen_daily([native, retired, late_replay, old]) == [old, native]


def test_preopen_retired_daily_art_boundary_uses_receipt_not_session():
    key = A
    day = "2026-12-23"
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE production_history(symbol,instrument_type,settlement,downloaded_at,row_count,payload_json)")
        # One second before midnight ART is archive evidence. At midnight ART
        # the provider is retired even when its event/session is from earlier.
        for received, volume in (("2026-12-26T02:59:59Z", 10), ("2026-12-26T00:00:00-03:00", 999)):
            body = [{**key, "date": day+"T20:00:00Z", "volume": volume, "volume_unit": "SHARES"}]
            connection.execute("INSERT INTO production_history VALUES(?,?,?,?,?,?)",
                              (key["ticker"], key["instrument_type"], key["settlement"], received, 1, json.dumps(body)))
        connection.execute("PRAGMA query_only=ON")
        quality = {"source_rows_read": {}, "truncated_sources": []}
        rows = preopen._read_daily(connection, {"production_history"}, preopen._identity_indexes([key], [key]),
            {day}, preopen.stamp("2026-12-30T23:00:00Z"), quality, Counter(), 1, monotonic()+1)
    assert [(r["session"], r["volume"]) for r in rows] == [(day, 10)]
    assert quality["truncated_sources"] == []


def test_preopen_retired_history_late_explicit_publication_is_not_archive():
    key = A
    day = "2026-12-23"
    with sqlite3.connect(":memory:") as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("""CREATE TABLE history_versions_v2(id INTEGER PRIMARY KEY,
          symbol,instrument_type,market,currency,settlement,date,source,adjusted,observed_at,
          version_known_at,metadata_json,volume)""")
        received = "2026-12-23T22:00:00Z"
        metadata = {"source_at": day+"T20:00:00Z", "provider_published_at": "2026-12-26T03:00:00Z",
                    "currency": "ARS", "volume_unit": "SHARES"}
        connection.execute("INSERT INTO history_versions_v2 VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*tuple(key[name] for name in preopen.IDENTITY_FIELDS), day, "PPI_API", 0, received, received,
             json.dumps(metadata), 999))
        connection.execute("PRAGMA query_only=ON")
        quality = {"source_rows_read": {}, "truncated_sources": []}
        rejected = Counter()
        rows = preopen._read_history_versions(connection, {"history_versions_v2"},
            preopen._identity_indexes([key], [key]), [day], preopen.stamp("2026-12-30T23:00:00Z"),
            quality, rejected, 10, monotonic()+1)
    assert rows == []
    assert rejected["RETIRED_DAILY_SOURCE_AFTER_CUTOVER"] == 1

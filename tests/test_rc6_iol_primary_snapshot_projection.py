"""Two-phase reference fallback retains the exact legacy cut and provider authority."""
import random
import sqlite3

from scripts import rc6_iol_shadow_collect as collector
from rc6_shadow_runtime.source_authority import source_rank


COLUMNS = ["id", "source", "symbol", "last", "observed_at", "trade_at"]
SELECT = ", ".join(COLUMNS)


def schema(c):
    return c.execute("PRAGMA table_info(market_snapshots)").fetchall()


def legacy(c):
    all_rows = c.execute(f"SELECT {SELECT} FROM market_snapshots ORDER BY id DESC LIMIT 20001").fetchall()
    return [row for row in all_rows[:20000] if not row[1] or source_rank(row[1]) == 0], len(all_rows) > 20000


def fixture(c):
    c.execute("""CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source TEXT,
                symbol TEXT,last TEXT,observed_at TEXT,trade_at TEXT)""")


def test_projection_matches_full_legacy_read_with_cap_and_multiple_chunks():
    c = sqlite3.connect(":memory:")
    fixture(c)
    rng = random.Random(12345)
    sources = ["PRODUCTION_PAPER", "IOL_REST", "PPI", "PPI_API+PPI_WEB", "  ppi  ",
               "PPI+BYMA", "BYMA", "PPI+IOL", "PPI_UNKNOWN", None, "", "\tPPI\n"]
    c.executemany("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?)", [
        (i, "PPI" if i == 1 else rng.choice(sources), f"S{i%187}", str(i/10),
         "2026-12-22T14:35:00-03:00", "2026-12-22T17:34:59Z") for i in range(1, 20002)])
    expected, truncated = legacy(c)
    got, cut = collector._primary_sqlite_rows(c, COLUMNS, schema(c), source_rank)
    assert truncated is cut is True and got == expected and len(got) > 500
    assert all(row[0] > 1 for row in got)
    assert tuple(row[0] for row in got) == tuple(sorted((row[0] for row in got), reverse=True))
    c.close()


def test_non_primary_live_rows_never_load_payload_or_expand_cut():
    c = sqlite3.connect(":memory:")
    fixture(c)
    c.executemany("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?)", [
        (i, "PRODUCTION_PAPER" if i > 1 else "PPI", "S", "1", "clock", "clock")
        for i in range(1, 20002)])
    expected = legacy(c)
    trace = []
    c.set_trace_callback(trace.append)
    assert collector._primary_sqlite_rows(c, COLUMNS, schema(c), source_rank) == expected == ([], True)
    assert not any("SELECT id, source, symbol" in sql for sql in trace)
    c.close()


def test_payload_phase_sees_same_cut_when_live_writer_updates_wal(tmp_path):
    path = tmp_path / "isolated.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    fixture(writer)
    writer.execute("INSERT INTO market_snapshots VALUES(1,'PPI','GGAL','original','clock','clock')")
    writer.commit()
    read = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    read.execute("PRAGMA query_only=ON")
    pending = []
    def concurrent_commit(sql):
        if "WHERE id IN" in sql and not pending:
            writer.execute("UPDATE market_snapshots SET last='new' WHERE id=1")
            writer.execute("INSERT INTO market_snapshots VALUES(2,'PPI','BMA','new','clock','clock')")
            writer.commit()
            pending.append(True)
    read.set_trace_callback(concurrent_commit)
    result, truncated = collector._primary_sqlite_rows(read, COLUMNS, schema(read), source_rank)
    assert pending and not truncated and result == [(1,"PPI","GGAL","original","clock","clock")]
    assert writer.execute("SELECT COUNT(*) FROM market_snapshots").fetchone() == (2,)
    read.close()
    writer.close()


def test_legacy_duplicate_ids_and_primary_key_desc_are_not_narrowed():
    for declaration in ("INTEGER", "INTEGER PRIMARY KEY DESC"):
        c = sqlite3.connect(":memory:")
        c.execute(f"""CREATE TABLE market_snapshots(id {declaration},source TEXT,symbol TEXT,
                    last TEXT,observed_at TEXT,trade_at TEXT)""")
        c.executemany("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?)", [
            (None, "PPI", "S", "10", "clock", "clock"),
            (None, "PPI", "S", "11", "clock", "clock")])
        expected = c.execute(f"SELECT {SELECT} FROM market_snapshots ORDER BY id DESC LIMIT 20001").fetchall()
        assert collector._primary_sqlite_rows(c, COLUMNS, schema(c), source_rank) == (expected, False)
        c.close()

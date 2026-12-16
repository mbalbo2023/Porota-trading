"""Exercise the installed observer's snapshot order using a real concurrent SQLite commit."""
import ast
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile


def load_reader():
    tree = ast.parse(Path(__file__).with_name("read_wheel_now.py").read_bytes())
    code, = [ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "OBSERVER"]
    probe = ast.parse(code)
    pin, = [n for n in ast.walk(probe) if isinstance(n, ast.FunctionDef) and n.name == "pin_snapshot"]
    calls = [n for n in ast.walk(probe) if isinstance(n, ast.Assign) and
             getattr(n.targets[0], "id", "") == "now"]
    assert len(calls) == 1 and calls[0].value.func.id == pin.name
    env = {}
    exec(compile(ast.Module(body=[pin], type_ignores=[]), "<snapshot>", "exec"), env)
    return env["pin_snapshot"]


def test_snapshot():
    pin = load_reader()
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "clock.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as w:
            assert w.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
            w.executescript("""
                CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
                CREATE TABLE paper_daily_risk(evaluated_at INTEGER);
                INSERT INTO paper_daily_risk VALUES(1);
            """)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as r:
                r.execute("PRAGMA query_only=1")

                def overlapping_commit():
                    w.execute("UPDATE paper_daily_risk SET evaluated_at=3")
                    return 2

                def risk():
                    return r.execute("SELECT evaluated_at FROM paper_daily_risk").fetchone()[0]

                # Negative control. BEGIN alone does not acquire a SQLite snapshot.
                r.execute("BEGIN")
                earlier = overlapping_commit()
                assert risk() > earlier
                r.rollback()
                w.execute("UPDATE paper_daily_risk SET evaluated_at=1")
                cut = pin(r, overlapping_commit)
                assert risk() == 1 < cut
                r.rollback()
                assert risk() == 3
                w.execute("UPDATE observer_state SET real_orders_sent=1")
                try:
                    pin(r, lambda: 4)
                except AssertionError:
                    pass
                else:
                    raise RuntimeError("unsafe state accepted")
    print("SQLite WAL regression passed: race reproduced, snapshot pinned, unsafe state rejected")


def test_journal():
    import json
    tree = ast.parse(Path(__file__).with_name("read_wheel_now.py").read_bytes())
    f, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "unique_journal"]
    ns = {"json": json}
    exec(compile(ast.Module(body=[f], type_ignores=[]), "<journal>", "exec"), ns)
    events = ns["unique_journal"]
    a = {"__CURSOR": "s=1", "MESSAGE": "ok", "__REALTIME_TIMESTAMP": "11"}
    b = dict(reversed(list(a.items())))
    c = dict(b, __CURSOR="s=2")
    assert list(events(json.dumps(a), "\n".join(map(json.dumps, [b, c])))) == [a, c]
    del a["__CURSOR"], b["__CURSOR"]
    assert list(events(json.dumps(a), json.dumps(b))) == [a]
    print("Journal overlap: one execution per cursor and stable fallback if absent")


if __name__ == "__main__":
    test_snapshot()
    test_journal()

"""Retirement keeps historical SQLite data intact and removes all active access."""
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1]


def test_retired_graph_has_no_entrypoint_or_environment_authority():
    assert not (ROOT / "w_agent_graph.py").exists()
    for name in ("j_main.py", "o_dashboard.py", "z_reports_engine.py", ".env.example",
                 "aa_env_guard.py", "v_config_metadata.py"):
        source = (ROOT / name).read_text()
        for forbidden in ("w_agent_graph", "LANGGRAPH_MODE", "shadow_evaluations", "REJECTED_GRAPH_GATING"):
            assert forbidden not in source, (name, forbidden)


def test_weekly_report_ignores_retired_sqlite_table_without_mutating_it(tmp_path, monkeypatch):
    import z_reports_engine as reports
    db = tmp_path / "historical.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE shadow_evaluations (id INTEGER, agreed INTEGER)")
        conn.execute("INSERT INTO shadow_evaluations VALUES (1, 1)")
    calls = []
    def query(sql, params=()):
        calls.append(sql)
        if "FROM signals" in sql and "EXECUTED" in sql:
            return [{"n": 4}]
        if "FROM ai_decisions" in sql:
            return [{"n": 2, "avg_score": 2., "vetoed": 1}]
        if "FROM closed_trades" in sql:
            return [{"d": "2026-12-24", "pnl": 100}]
        return []
    monkeypatch.setattr(reports, "_query", query)
    monkeypatch.setattr(reports.position_manager, "get_win_rate", lambda **kwargs: {"total_closed": 4})
    html = reports.generate_weekly_html_report()
    assert "P&amp;L" in html and "Alertas ejecutadas" in html and "Score macro promedio" in html
    assert calls and all("shadow_evaluations" not in sql for sql in calls)
    assert "LangGraph" not in html
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT * FROM shadow_evaluations").fetchall() == [(1, 1)]

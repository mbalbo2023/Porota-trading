"""Reproduce dashboard read-model behavior with synthetic data in a temporary directory.

Run with PYTHONPATH set to the exact product checkout. All measurements are local.
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bi_operational_services as reports
from be_paper_engine import PaperStore
from cu_history_store_v2_hf6 import DDL
from rc6_counterfactual_learning import read_bounded
from rc6_decision_evidence_report import write_counterfactual
from rc6_performance.metrics import trade_metrics
from rc6_trader_dashboard import annual, views_analytics
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store
from rc6_validation_publish import publish
from tests import test_rc6_postclose_validation_publish

NOW = datetime.fromisoformat("2026-12-02T16:01:00+00:00")
STAMP = NOW.isoformat()


def annual_selector(root):
    database = root / "history.db"
    group = "symbol,instrument_type,market,currency,settlement,price_basis,adjustment_basis"
    insert = """INSERT INTO history_canonical_v2
        SELECT printf('F%03d',i/360),'ACCIONES','BYMA','ARS','INMEDIATA',
               date('2025-12-01',printf('+%d days', i%360)),'CLOSE','RAW',
               99,102,98,100+(i%2),1,'UNITS','FIXTURE',0,1,
               '2026-11-30T20:00:00Z',NULL,'2026-11-30T20:00:00Z',
               '2026-11-30T20:00:00Z','2026-11-30T20:00:00Z',i+1,'{}' FROM nums"""
    samples = []
    with sqlite3.connect(database) as writer:
        writer.executescript(DDL)
        writer.execute("CREATE TEMP TABLE nums(i INTEGER)")
        for lower, upper in [(0, 360), (360, 288_000)]:
            writer.executemany("INSERT INTO nums VALUES (?)", ((n,) for n in range(lower, upper)))
            writer.execute(insert)
            writer.execute("DELETE FROM nums")
            writer.commit()
            with Store(database, now=NOW) as reader:
                started = time.perf_counter()
                page = Projection(reader).history()
                elapsed_ms = round(1000 * (time.perf_counter() - started))
                errors = list(reader.errors)
                filters = {
                    "identity": json.dumps(["F000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"]),
                    "price_basis": "CLOSE",
                    "adjustment_basis": "RAW",
                }
                with patch.dict(os.environ, {"HIST_DB_PATH": str(database)}):
                    html = annual.render(Projection(reader, filters), BY_KEY["analitica"], "anual")
                samples.append({
                    "synthetic_bars": upper, "expected_series": upper // 360,
                    "selector_total": page.total, "selector_reason": page.reason,
                    "select_elapsed_ms_observed": elapsed_ms, "reader_errors": errors,
                    "exact_series_opened": "Performance 2026" in html,
                })
        plan = [r[-1] for r in writer.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM "
            "(SELECT 1 FROM history_canonical_v2 GROUP BY " + group + ")"
        )]
    return {"samples": samples, "sqlite_count_plan": plan}


def counterfactuals(root):
    folder = root / "profiles"
    folder.mkdir()
    (folder / "counterfactual_learning_rc6.json").write_text(
        json.dumps({"generated_at": STAMP, "entries": []}), encoding="utf-8"
    )
    def read_fixture():
        # The legacy fallback also probes absolute paths. Keep every actual open
        # inside this synthetic fixture, even if a developer has local data.
        opener = os.open
        def local_open(path, *args, **kwargs):
            if not Path(path).resolve().is_relative_to(folder):
                raise FileNotFoundError(path)
            return opener(path, *args, **kwargs)
        with patch("rc6_counterfactual_learning.os.open", local_open):
            return read_bounded(folder, as_of=NOW)

    empty = read_fixture()
    raw = {
        "generated_at": STAMP, "decisions": [], "projection_status": "NO_VERIFICADO",
        "projection_reason": "PAPER_PRIVATE_SOURCE_UNAVAILABLE",
        "postclose_report_status": "PROVISIONAL_POSTCLOSE_SOURCE_PENDING",
        "postclose_report_reason": "POSTCLOSE_EOD_OR_SNAPSHOT_PENDING",
    }
    target = write_counterfactual(raw, root=folder)
    compact = json.loads(target.read_text(encoding="utf-8"))
    degraded = read_fixture()
    raw["decisions"] = [{
        "decision_key": "fixture", "state": "VERIFIED", "factual_decision": "HOLD",
        "evidence_at": STAMP, "symbol": "SYN", "currency": "ARS", "asset_class": "ACCIONES",
        "profiles": [
            {"name": "SHADOW_BALANCED_V1", "state": "VERIFIED", "action": "CANDIDATE_OPEN"},
            {"name": "SHADOW_AGGRESSIVE_V1", "state": "INSUFFICIENT_EVIDENCE", "action": "HOLD"},
        ],
    }]
    write_counterfactual(raw, root=folder)
    two = read_fixture()
    return {
        "published_empty": [empty["reason"], empty["total"], empty["counts"]],
        "private_source_unavailable": {
            "file_exists": target.exists(), "reader_reason": degraded["reason"],
            "reader_total": degraded["total"], "reader_counts": degraded["counts"],
            "original_reason_in_compact": "projection_reason" in compact,
        },
        "two_profiles": {
            "total": two["total"], "counts": two["counts"],
            "identity_retained": all((r["currency"], r["family"]) == ("ARS", "ACCIONES") for r in two["rows"]),
        },
    }


def daily_close(root):
    database = root / "close.db"
    trades = []
    with sqlite3.connect(database) as conn:
        conn.execute("""CREATE TABLE paper_positions(paper_id TEXT,status TEXT,currency TEXT,
            asset_class TEXT,strategy_version TEXT,net_pnl TEXT,gross_pnl TEXT,entry_cost TEXT,
            exit_cost TEXT,opened_at TEXT,closed_at TEXT,close_reason TEXT)""")
        for i in range(4):
            opened, closed = f"2026-12-02T14:0{i}:00Z", f"2026-12-02T14:1{i}:00Z"
            net, gross = str(-i - 1), str(-i + 1)
            vals = (str(i), "CLOSED", "ARS", "ACCIONES", "S1", net, gross, "1", "1", opened, closed, "STOP_PAPER")
            conn.execute("INSERT INTO paper_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", vals)
            trades.append(dict(paper_id=str(i),closed_at=closed,net_pnl=net,gross_pnl=gross,
                               entry_cost="1",exit_cost="1",entry_price="100",quantity="1",close_reason="STOP_PAPER"))
    with Store(database, now=NOW) as reader:
        row = Projection(reader).performance(today=True).rows[0]
    factual = trade_metrics(trades)
    return {
        "n": row["sample_size"], "net": row["net_pnl"], "avg_win": row["avg_win"],
        "projected_drawdown": row["drawdown"], "holding_field": "holding_time" in row,
        "reasons_field": "exit_reasons" in row, "synthetic_hold_minutes": 10,
        "factual_realized_drawdown": str(factual["realized_trade_drawdown"]),
        "stop_frequency": factual["exit_frequencies"]["STOP_PAPER"],
    }


def report_registry(root):
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    database = root / "paper_v17" / "observer_v17.db"
    store = PaperStore(str(database))
    env = {"PAPER_V17_DB_PATH": str(database), "POROTA_PAPER_DB": str(database),
           "HIST_DB_PATH": str(root / "history.db")}
    with patch.dict(os.environ, env), patch.object(reports, "REPORT_DIR", root / "reports"), patch.object(reports, "datetime", FixtureClock):
        reports.ensure_reports(store, include_today=True)
        with store.connect() as conn:
            rows = conn.execute("SELECT period_type,pdf_path,ai_path FROM report_registry ORDER BY period_type").fetchall()
        with Store(database, now=NOW) as reader:
            html = views_analytics.render(Projection(reader), BY_KEY["analitica"], "reportes")
    return {
        "types_and_files_created": [[r[0], bool(r[1] and Path(r[1]).is_file()), bool(r[2] and Path(r[2]).is_file())] for r in rows],
        "weekly_ai_in_canonical_html": "IA_SEMANAL" in html,
    }


def milestones():
    suite = unittest.defaultTestLoader.loadTestsFromModule(test_rc6_postclose_validation_publish)
    result = unittest.TestResult()
    suite.run(result)
    if not result.wasSuccessful():
        raise AssertionError("postclose milestone fixture regression")
    return {"open_phase": publish({}, now=NOW), "offline_postclose_tests": result.testsRun}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="rc6-analytics-") as data_dir:
        work = Path(data_dir)
        result = {
            "scope": "SYNTHETIC_OFFLINE",
            "annual": annual_selector(work),
            "counterfactuals": counterfactuals(work),
            "daily_close": daily_close(work),
            "registry": report_registry(work),
            "validation": milestones(),
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))

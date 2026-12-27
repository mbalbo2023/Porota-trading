"""A blocked currency join is neither a calendar error nor measured freshness."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import rc6_preopen_freshness_audit as audit
from tests.test_rc6_freshness_exact_monetary import _history


PULSE = datetime(2026, 12, 16, 13, 10, 30, tzinfo=timezone.utc)
CUT = PULSE + timedelta(minutes=5)
EXPECTED = "2026-12-15"
REASON = "TARGET_CURRENCY_AMBIGUOUS_OR_MISSING"


class Clock:
    @staticmethod
    def now(tz):
        return PULSE.astimezone(tz)


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    data = tmp_path / "data"
    db = data / "paper_v17" / "observer_v17.db"
    db.parent.mkdir(parents=True)
    root = data / "preopen"
    history = data / "market_history.db"
    marker = {
        "candidate_sha": "a" * 40, "candidate_tree_sha": "b" * 40,
        "deployment_sha": "c" * 40, "image_id": "sha256:" + "d" * 64,
        "download_receipt_sha256": "e" * 64,
        "validation_status": "VALIDATED_RUNTIME", "deployment_backend": "ROOTLESS_SPLIT",
        "recorded_at": "2026-12-15T18:00:00+00:00", "market_provider": "IOL_REST",
    }
    monkeypatch.setenv("POROTA_BUILD_SHA", marker["candidate_sha"])
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", marker["candidate_tree_sha"])
    monkeypatch.setenv("HIST_DB_PATH", str(history))
    monkeypatch.setattr(audit, "datetime", Clock)
    marker_path = data / "deploy" / "CURRENT_STATE_V2.json"
    marker_path.parent.mkdir()
    marker_path.write_text(json.dumps(marker))
    with closing(_history(history)) as conn, conn:
        conn.execute("""INSERT INTO history_canonical_v2 VALUES
                    ('X','ACCIONES','BYMA','ARS','A-24HS',?,'RAW','RAW_NO_ADJUSTMENT',1,2,1,2)""",(EXPECTED,))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
                CREATE TABLE candidate_universe(ticker,instrument_type,market,settlement,status);
                CREATE TABLE financial_instrument_catalog(ticker,instrument_type,market,currency,settlement);
                INSERT INTO candidate_universe VALUES ('X','ACCIONES','BYMA','A-24HS','AVAILABLE');
                INSERT INTO financial_instrument_catalog VALUES ('X','ACCIONES','BYMA','ARS','A-24HS');
                INSERT INTO candidate_universe VALUES ('Y','CEDEARS','BYMA','A-24HS','AVAILABLE');
                INSERT INTO financial_instrument_catalog VALUES ('Y','CEDEARS','BYMA','USD_MEP','A-24HS');
                INSERT INTO financial_instrument_catalog VALUES ('Y','CEDEARS','BYMA','USD','A-24HS');
        """)
    yield SimpleNamespace(data=data, db=db, root=root, history=history, marker=marker,
                          connect=lambda: closing(sqlite3.connect(db)))

def test_actual_preopen_producer_review_and_both_m3_views(runtime, monkeypatch):
    # Match the incident's denominator using synthetic tickers and both kinds
    # of diagnostic aliases. Rows in other families or states stay outside.
    with sqlite3.connect(runtime.db) as db:
        db.executemany("INSERT INTO candidate_universe VALUES (?,'ACCIONES','BYMA','A-24HS','AVAILABLE')",
                       [(f"T{i}",) for i in range(1341)])
        db.executemany("INSERT INTO financial_instrument_catalog VALUES (?,'ACCIONES','BYMA',?,'A-24HS')",
                       [(f"T{i}", currency) for i in range(1341)
                        for currency in (("ARS", "UNKNOWN") if i < 855 else ("ARS",))])
        db.execute("INSERT INTO candidate_universe VALUES ('U','BONOS','BYMA','A-24HS','AVAILABLE')")
        db.execute("INSERT INTO candidate_universe VALUES ('V','CEDEARS','BYMA','A-24HS','STALE')")
    connect = sqlite3.connect

    def readonly(path, *args, **kwargs):
        assert str(runtime.history) not in str(path)
        assert "mode=ro" in str(path)
        return connect(path, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(sqlite3, "connect", readonly)
        receipt = audit.refresh(db_path=runtime.db, root=runtime.root)
    assert receipt["expected_session_date"] == receipt["metrics"]["expected_session_date"] == EXPECTED
    assert receipt["state"] == "UNAVAILABLE" and receipt["history_writes"] is False
    assert receipt["readiness_implication"] == receipt["execution_price_implication"] == "NONE"
    assert receipt["fresh_total"] is receipt["metrics"]["fresh_total"] is None
    metrics = receipt["metrics"]
    assert metrics["reason"] == REASON
    assert metrics["target_total"] == 1343 and metrics["unresolved_target_total"] == 856
    assert metrics["target_total"] - metrics["unresolved_target_total"] == 487 and metrics["fresh_total"] is None
    assert receipt["generated_at"] == PULSE.isoformat() and receipt["candidate_sha"] == runtime.marker["candidate_sha"]


def test_unknown_when_store_absent_preserves_cut_and_cli_does_not_default_to_zero(runtime, monkeypatch, capsys):
    monkeypatch.setenv("HIST_DB_PATH", str(runtime.data / "absent.db"))
    doc = audit.collect(db_path=runtime.db)
    assert doc["metrics"]["reason"] == "HISTORY_DB_UNAVAILABLE"
    assert doc["expected_session_date"] == doc["metrics"]["expected_session_date"] == EXPECTED
    assert doc["fresh_total"] is None and doc["stale_ge90_count"] is None
    monkeypatch.setattr(audit, "refresh", lambda: doc)
    assert audit.main() == 0
    assert "FRESH=NO_VERIFICADO" in capsys.readouterr().out


def test_a_real_zero_is_distinct_from_a_missing_measurement(runtime):
    with sqlite3.connect(runtime.db) as db:
        db.execute("DELETE FROM financial_instrument_catalog WHERE currency='USD'")
    with closing(sqlite3.connect(runtime.history)) as db, db:
        db.execute("UPDATE history_canonical_v2 SET date='2026-11-03'")
    doc = audit.refresh(db_path=runtime.db, root=runtime.root)
    assert doc["state"] == "DEGRADED" and doc["fresh_total"] == 0
    assert doc["target_total"] == 2 and doc["metrics"]["available"] is True

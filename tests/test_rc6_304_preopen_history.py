"""A blocked currency join is neither a calendar error nor measured freshness."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

import rc6_preopen_freshness_audit as audit
import rc6_validation_projection as projection
from rc6_trader_dashboard.views_validation import render_receipts
from tests import test_rc6_postclose_validation_publish as fixtures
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
def runtime(monkeypatch):
    case = fixtures.Campaign()
    case.setUp()
    try:
        case.mark_session(CUT)
        marker_path = case.data / "deploy" / "CURRENT_STATE_V2.json"
        case.marker = {**json.loads(marker_path.read_bytes()), "market_provider": "IOL_REST"}
        case.write_json(marker_path, case.marker)
        case.history = case.data / "market_history.db"
        monkeypatch.setenv("HIST_DB_PATH", str(case.history))
        monkeypatch.setenv("POROTA_VALIDATION_ROOT", str(case.root))
        monkeypatch.setattr(audit, "datetime", Clock)
        with closing(_history(case.history)) as db, db:
            db.execute("""INSERT INTO history_canonical_v2 VALUES
                        ('X','ACCIONES','BYMA','ARS','A-24HS',?,'RAW','RAW_NO_ADJUSTMENT',1,2,1,2)""",
                       (EXPECTED,))
        with case.store.connect() as db:
            db.executescript("""
                CREATE TABLE candidate_universe(ticker,instrument_type,market,settlement,status);
                CREATE TABLE financial_instrument_catalog(ticker,instrument_type,market,currency,settlement);
                INSERT INTO candidate_universe VALUES ('X','ACCIONES','BYMA','A-24HS','AVAILABLE');
                INSERT INTO financial_instrument_catalog VALUES ('X','ACCIONES','BYMA','ARS','A-24HS');
                INSERT INTO candidate_universe VALUES ('Y','CEDEARS','BYMA','A-24HS','AVAILABLE');
                INSERT INTO financial_instrument_catalog VALUES ('Y','CEDEARS','BYMA','USD_MEP','A-24HS');
                INSERT INTO financial_instrument_catalog VALUES ('Y','CEDEARS','BYMA','USD','A-24HS');
            """)
        yield case
    finally:
        case.doCleanups()


def test_actual_preopen_producer_review_and_both_m3_views(runtime, monkeypatch):
    # Match the incident's denominator using synthetic tickers and both kinds
    # of diagnostic aliases. Rows in other families or states stay outside.
    with runtime.store.connect() as db:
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
    snapshot = projection.read(runtime.root, now=CUT)
    pre = snapshot["live_preopen"]
    assert pre["status"] == "NO_VERIFICADO" and not pre["available"] and pre["reason"] == REASON
    assert pre["target_total"] == 1343 and pre["unresolved_target_total"] == 856
    assert pre["remaining_target_total"] == 487 and pre["fresh_total"] is None
    assert pre["observed_at"] == PULSE.isoformat() and pre["source_sha"] == fixtures.RELEASE["candidate_sha"]
    m3 = snapshot["current_review"]["milestones"]["M3"]
    assert (m3["verified_count"], m3["required_count"]) == (0, 5)
    assert m3["criteria_status"]["freshness"] == m3["criteria_status"]["depth/density"] == "NO_VERIFICADO"
    assert m3["criteria_evidence"]["freshness"]["review_source"] == "LIVE_SESSION"
    for campaign in (True, False):
        html = render_receipts(SimpleNamespace(now=CUT), activity_url="/a", campaign_url="/c", campaign=campaign)
        card = BeautifulSoup(html, "html.parser").select_one("[data-milestone='M3']")
        summary = card.select_one("[data-review-reason='M3']").get_text()
        detail = card.select_one("[data-evidence-kind='review-criterion'][data-criterion='freshness']")
        assert detail["data-status"] == "NO_VERIFICADO" and detail["data-observed-at"] == PULSE.isoformat()
        assert detail["data-target-total"] == "1343" and detail["data-unresolved-target-total"] == "856"
        assert detail["data-remaining-target-total"] == "487" and "data-observed" not in detail.attrs
        assert detail["data-expected-session-date"] == EXPECTED
        for text in (summary, detail.get_text()):
            assert "856 de 1343" in text and "487" in text and "moneda" in text.lower()
            assert "sin verificar" in text and "0/1343" not in text and "difiere del calendario" not in text


@pytest.mark.parametrize(("location", "field", "value"), [
    ("metrics", "expected_session_date", "2026-12-14"),
    ("root", "expected_session_date", "2026-12-14"),
    ("root", "session_date_ar", "2026-12-14"),
    ("root", "target_total", 3),
    ("root", "scope", ["BONOS"]),
    ("root", "state", "READY"),
    ("root", "history_writes", True),
    ("root", "fresh_total", 0),
    ("metrics", "readiness_implication", "READY"),
    ("metrics", "available", True),
    ("metrics", "fresh_total", 1),
    ("metrics", "depth_counts", {"GE180": 2}),
    ("metrics", "unresolved_target_total", True),
    ("metrics", "unresolved_target_total", 3),
    ("metrics", "unresolved_target_total", 0),
    ("root", "generated_at", (CUT + timedelta(minutes=1)).isoformat()),
    ("root", "candidate_tree_sha", "f" * 40),
])
def test_discrepancies_never_substitute_verified_counts(runtime, location, field, value):
    doc = audit.collect(db_path=runtime.db)
    (doc["metrics"] if location == "metrics" else doc)[field] = value
    runtime.write_json(audit.snapshot_path(runtime.root), doc)
    pulse = projection._freshness_pulse(runtime.root, now=CUT, release=runtime.marker)
    assert pulse["status"] == ("STALE" if field == "candidate_tree_sha" else "NO_VERIFICADO")
    assert pulse["available"] is False and "unresolved_target_total" not in pulse
    assert "1 de 2" not in pulse["detail"]


def test_legacy_unavailable_receipt_missing_internal_date_stays_unverified(runtime):
    doc = audit.collect(db_path=runtime.db)
    doc["metrics"].pop("expected_session_date", None)
    doc["fresh_total"] = doc["metrics"]["fresh_total"] = 0
    doc["stale_ge90_count"] = doc["metrics"]["stale_ge90_count"] = 0
    runtime.write_json(audit.snapshot_path(runtime.root), doc)
    pulse = projection._freshness_pulse(runtime.root, now=CUT, release=runtime.marker)
    assert pulse["status"] == "NO_VERIFICADO" and "unresolved_target_total" not in pulse
    assert "fecha" in pulse["detail"] and "difiere del calendario" not in pulse["detail"]


def test_contradictory_measured_totals_cannot_promote_blocked_join(runtime):
    doc = audit.collect(db_path=runtime.db)
    doc.update(state="READY", fresh_total=2, stale_ge90_count=0)
    doc["metrics"].update(available=True, fresh_total=2, stale_ge90_count=0)
    runtime.write_json(audit.snapshot_path(runtime.root), doc)
    pulse = projection._freshness_pulse(runtime.root, now=CUT, release=runtime.marker)
    assert pulse["status"] == "NO_VERIFICADO" and not pulse["available"]
    assert "unresolved_target_total" not in pulse


def test_postclose_keeps_diagnostic_without_credit_or_reusing_it_next_day(runtime):
    audit.refresh(db_path=runtime.db, root=runtime.root)
    close = CUT.replace(hour=21, minute=25)
    runtime.mark_session(close)
    assert runtime.publish(close)["state"] == "PUBLISHED"
    m3 = projection.read(runtime.root, now=close)["milestones"]["M3"]
    check = m3["criteria_evidence"]["freshness"]
    assert check["reason"] == REASON and check["status"] == "NO_VERIFICADO"
    assert check["observed_at"] == PULSE.isoformat() and check["expected_session_date"] == EXPECTED
    assert len(m3["criteria_status"]) == 5 and "VERIFICADO" not in m3["criteria_status"].values()
    assert m3["compliance_pct"] is None and m3["claim_status"] == "PENDING"
    tomorrow = projection.read(runtime.root, now=CUT + timedelta(days=1))["live_preopen"]
    assert tomorrow["status"] == "STALE" and "unresolved_target_total" not in tomorrow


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
    with runtime.store.connect() as db:
        db.execute("DELETE FROM financial_instrument_catalog WHERE currency='USD'")
    with closing(sqlite3.connect(runtime.history)) as db, db:
        db.execute("UPDATE history_canonical_v2 SET date='2026-11-03'")
    doc = audit.refresh(db_path=runtime.db, root=runtime.root)
    pulse = projection._freshness_pulse(runtime.root, now=CUT, release=runtime.marker)
    assert doc["state"] == "DEGRADED" and doc["fresh_total"] == 0
    assert pulse["status"] == "DEGRADADO" and pulse["fresh_total"] == 0 and pulse["target_total"] == 2
    assert "unresolved_target_total" not in pulse
    doc["fresh_total"] = 2
    runtime.write_json(audit.snapshot_path(runtime.root), doc)
    assert projection._freshness_pulse(runtime.root, now=CUT, release=runtime.marker)["status"] == "NO_VERIFICADO"

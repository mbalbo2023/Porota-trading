"""Regression cases for the OPEN dashboard observations of 2 December."""
from datetime import datetime
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup

import bi_operational_services
from rc6_counterfactual_learning import read_bounded
from rc6_trader_dashboard import views_analytics
from rc6_trader_dashboard.daily import current_close, hold_reasons
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store
from scripts.rc6_source_cycle_dispatch import next_postclose_window


NOW = datetime.fromisoformat("2026-12-02T16:03:17+00:00")


def test_legacy_publications_cannot_certify_postclose_sample(tmp_path):
    for name in ("counterfactual_learning_rc6.json", "decision_evidence_latest.json"):
        (tmp_path / name).write_text(json.dumps({"generated_at": NOW.isoformat(),
            "rows": [], "sample_complete": True, "inspected_decisions": 0,
            "projection_status": "VERIFIED_PRIVATE_SOURCE"}))
    page = read_bounded(tmp_path, as_of=NOW)
    assert page["state"] == "NO_VERIFICADO"
    assert page["reason"] == "SIN_CIERRE_CONTRAFACTICO_VERIFICADO"
    assert page["total"] is None and page["counts"] == {}

def test_daily_closed_position_cohorts_and_independent_causal_sources(tmp_path):
    db = tmp_path / "journal.db"
    with sqlite3.connect(db) as writer:
        writer.executescript("""CREATE TABLE paper_positions(paper_id,status,currency,asset_class,strategy_version,
            net_pnl,gross_pnl,entry_cost,exit_cost,opened_at,closed_at,close_reason,source);
            CREATE TABLE paper_spot_sales(paper_id,net_pnl);
            INSERT INTO paper_spot_sales VALUES ('p1','-1');
            CREATE TABLE trade_gate_evaluations(evaluated_at,final_result,detail_json);
            INSERT INTO trade_gate_evaluations VALUES('2026-12-02T14:20:00Z','HOLD','{"reason_code":"SCORE_BELOW"}');""")
        def position(key, currency, net, closed, reason):
            writer.execute("INSERT INTO paper_positions VALUES(?, 'CLOSED', ?, 'ACCIONES', 'S', ?, ?, '1','1',?,?,?,'PRODUCTION_PAPER')",
                           (key, currency, str(net), str(net+2), "2026-12-02T14:00:00Z", closed, reason))
        position("p2", "ARS", -3, "2026-12-02T14:20:00Z", "STOP_PAPER")
        position("p1", "ARS", -2, "2026-12-02T14:10:00Z", "EOD_PAPER")
        position("usd", "USD", 8, "2026-12-02T14:10:00Z", "TAKE_PROFIT_PAPER")
        position("future", "ARS", 500, "2026-12-02T20:00:00Z", "EOD_PAPER")
    with Store(db, now=NOW) as s:
        projection = Projection(s)
        groups = {r["currency"]: r for r in projection.performance(today=True).rows}
        ars, usd = groups["ARS"], groups["USD"]
        assert (ars["sample_size"], ars["net_pnl"], ars["gross_pnl"], ars["costs"]) == (2, "-5", "-1", "4")
        assert "0 ganadoras en 2" in ars["avg_win_reason"] and ars["avg_win"] is None
        assert ars["holding_time"] == 900 and ars["drawdown"] == "-5" and "2/2" in ars["clock_coverage"]
        assert ars["exit_reasons"] == "EOD_PAPER (1/2) · STOP_PAPER (1/2)"
        assert (usd["net_pnl"], usd["drawdown"], usd["sample_size"]) == ("8", "0", 1)
        assert "SCORE_BELOW 1/1" in hold_reasons(projection)
        html = views_analytics.render(projection, BY_KEY["analitica"], "cierre-diario")
        assert "Corte parcial" in html and "Siguiente ventana" not in html and "muestra fuera del entrenamiento" in html
    with Store(db, now=datetime.fromisoformat("2026-12-03T16:00:00Z")) as s:
        empty = Projection(s).performance(today=True)
        assert empty.total == 0 and empty.state == "AVAILABLE"


def test_only_current_session_and_release_can_certify_daily_close(tmp_path):
    from types import SimpleNamespace
    release = {"candidate_sha": "a"*40, "deployment_sha": "b"*40}
    p = SimpleNamespace(now=datetime.fromisoformat("2026-12-02T21:10:00Z"), release_evidence=(release, ""))
    origin = {"deployment_sha": release["deployment_sha"], "commit": release["candidate_sha"]}
    receipt = {"status": "PAPER_READ_ONLY", "origin": origin, "generated_at_utc": "2026-12-02T21:08:11Z",
               "window": {"from_local": "2026-12-02T00:00:00-03:00", "to_local": "2026-12-02T18:08:11-03:00"},
               "safety": {"observer_mode": "PRODUCTION_PAPER", "sqlite": "READ_ONLY", "real_orders_sent": 0,
                          "broker_routes_called": False, "observer_session_state": "MARKET_CLOSED"},
               "dashboard_daily_report": {"periodo": "2026-12-02", "scope_evidence": {"position_source": "PRODUCTION_PAPER"}, "scope": "ALL_CONTRACT_FAMILIES_PAPER",
                                          "closure_state": "POSTCLOSE_VERIFIED"}}
    assert current_close(p, (receipt, "AVAILABLE"))
    for changed in ({"origin": {**origin, "commit": "c"*40}}, {"generated_at_utc": "2026-12-03T21:08:11Z"},
                    {"window": {**receipt["window"], "from_local": "2026-12-01T00:00:00-03:00"}}):
        assert not current_close(p, ({**receipt, **changed}, "AVAILABLE"))


def test_retired_report_hidden_before_count_and_pagination(tmp_path):
    db = tmp_path / "reports.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE report_registry(id INTEGER PRIMARY KEY,period_type,report_type,created_at,state,pdf_path,detail)")
        for i in range(20):
            c.execute("INSERT INTO report_registry VALUES (?,?,?,?,?,?,?)",
                      (i, "DIARIO" if i<12 else "IA_SEMANAL", "IA_SEMANAL" if i==0 else None,
                       NOW.isoformat(), "AMARILLO", None, "sin PDF"))
    for offset, visible in ((0,10),(10,1)):
        with Store(db, now=NOW) as store:
            p = Projection(store, {"offset": offset})
            html = views_analytics.render(p, BY_KEY["analitica"], "reportes")
            doc = BeautifulSoup(html, "html.parser")
            assert len(doc.select("tr[data-row]")) == visible and "de 11" in doc.get_text()
            assert "IA_SEMANAL" not in doc.get_text()
    with pytest.raises(ValueError, match="REPORT_TYPE_RETIRED"):
        bi_operational_services.generate_report(None, "ia_semanal", "test", None, None)


def test_missing_campaign_and_next_audited_session():
    # Retain the independent operational calendar assertion.
    friday_after = datetime.fromisoformat("2026-12-04T22:00:00Z")
    start, end = next_postclose_window(friday_after)
    assert start.date() > friday_after.date() and start.weekday() < 5 and end > start

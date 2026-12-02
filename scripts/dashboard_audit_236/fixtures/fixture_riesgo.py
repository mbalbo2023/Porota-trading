"""Reproduce R-S dashboard projections offline with synthetic records on the audited release."""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from er_dashboard_truth_projection_rc6 import iol_truth
from rc6_iol_family_reference import REST_SOURCE, collect
from rc6_shadow_runtime.persistence import EvidenceFiles, digest
from rc6_shadow_runtime.worker import durable_report_view
from rc6_trader_dashboard.datasets import shadow_rows
from rc6_trader_dashboard.generation import read_shadow
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_risk import render as risk_page
from rc6_trader_dashboard.views_system import render as system_page


NOW = datetime(2026, 12, 2, 16, 11, 57, tzinfo=timezone.utc)
STAMP = NOW.isoformat()
SAFETY = {"real_orders_sent": 0, "real_routes": "NOT_CALLED"}


def create_synthetic_db(database):
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE paper_daily_risk(day, currency, baseline_equity, limit_pct, loss_budget,
                last_equity, daily_pnl, state, latched_at, evaluated_at, detail);
            CREATE TABLE paper_positions(paper_id, status, opened_at, symbol, currency, source,
                asset_class, market, settlement);
            CREATE TABLE intraday_scalping_worker_state(id, heartbeat_at, state, selected,
                successful, failed, confirmed_identities, candidates, real_orders_sent, detail);
            CREATE TABLE observer_state(id, mode, process_state, session_state,
                heartbeat_at, real_orders_sent);
            CREATE TABLE api_health(component, state, checked_at);
        """)
        db.execute("INSERT INTO paper_daily_risk VALUES('2026-12-02','ARS','100','2.5','2.5',"
                   "'99','-1','READY',NULL,?,'Base del ledger')", (STAMP,))
        db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN',?,0)",
                   (STAMP,))
        db.execute("INSERT INTO api_health VALUES('IOL_REST_AUTH','VERDE',?)", (STAMP,))
        receipt = {"priority_source": "IOL_WEBSOCKET", "priority_reason": "IOL_WS_PRIORITY",
                   "reason": "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE", "observed": [], "evaluated": []}
        db.execute("INSERT INTO intraday_scalping_worker_state VALUES(1,?,'OBSERVING_IOL',0,0,0,0,0,0,?)",
                   (STAMP, json.dumps(receipt)))


def check_sql_views(database):
    with Store(database, now=NOW) as store:
        p = Projection(store)
        empty = p.positions()
        assert (empty.total, empty.state, empty.reason) == (0, "AVAILABLE", "")
        assert "Sin registros en este scope." in risk_page(p, BY_KEY["riesgo"], "exposicion")
        row = p.risk().rows[0]
        assert row["state"] == "READY" and row["latched_at"] is None
        rendered = risk_page(p, BY_KEY["riesgo"], "limites")
        assert all(message in rendered for message in (
            "no publicó Ticker", "Falta el reloj de Latched desde", "no publicó Soft stop",
        ))
        scalp = p.scalping_worker
        assert scalp["failed"] == 0 and "failures" not in scalp and "code" not in scalp
        rendered = system_page(p, BY_KEY["sistema"], "workers")
        assert "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE" in rendered
        assert "Falta el valor numérico de Fallos" in rendered
    with sqlite3.connect(database) as db:
        db.execute("INSERT INTO paper_positions VALUES('demo','OPEN',?,'DEMO','ARS','PAPER',"
                   "'ACCIONES','BYMA','T+1')", (STAMP,))
    with Store(database, now=NOW) as store:
        p = Projection(store)
        assert p.positions().total == 1
        assert Projection(store, {"currency": "USD"}).positions().total == 0
        assert "Falta el valor numérico de Exposición normalizada compatible" in risk_page(
            p, BY_KEY["riesgo"], "exposicion")
    return {
        "exposure": {"initial": 0, "all_open": 1, "open_usd": 0, "normalized_exposure_in_projection": False},
        "daily_risk": {"state": "READY", "latched_at": None, "inapplicable_fields_rendered": ["ticker", "latched_at", "soft_stop"]},
        "scalping": {"state": scalp["state"], "freshness": scalp["freshness"], "failed": scalp["failed"], "failures_field": False, "reason_is_raw_only_in_system": True},
    }


def check_committed_cut(directory):
    report = {"engines": {}, "event_risk": [{"symbol": "DEMO", "state": "SHADOW"}],
              "evidence_retention": {"example": True},
              "input_quality": {"observation_read_truncated": False}, "phase": "CLOSED",
              "as_of": STAMP, "status": "SHADOW_OBSERVING", **SAFETY}
    durable = durable_report_view(report, catalog_ready_count=0)
    assert "event_risk" not in durable and "evidence_retention" not in durable
    status = {"as_of": STAMP, "phase": "CLOSED", "status": "SHADOW_OBSERVING",
              "configuration_fingerprint": "a" * 64, "report_digest": digest(durable), **SAFETY}
    with EvidenceFiles(directory) as files:
        pointer = files.publish_generation(durable, status)
        files.write("status.json", status)
        full = read_shadow(directory)
        assert full["state"] == "COMMITTED_COHERENT_SHADOW"
        projection = SimpleNamespace(market_provider="IOL_REST", shadow=full, shadow_fresh=True, offset=0)
        fresh_event_status = shadow_rows(projection, "event-risk").reason
        assert fresh_event_status == "DATASET_NOT_PUBLISHED"
        files.write("idle.json", {"last_generation_id": pointer["generation_id"]})
    live = read_shadow(directory)
    history = read_shadow(directory, historical=True)
    assert live["reason"] == "LAST_GENERATION_HISTORICAL_NOT_LIVE" and "pointer" not in live
    assert history["state"] == "HISTORICAL_COHERENT_SHADOW" and history["pointer"] == full["pointer"]
    assert history["report"]["input_quality"]["observation_read_truncated"] is False
    assert {"source_watermark", "configuration_fingerprint", "files"} <= history["manifest"].keys()
    return {
        "event_risk": {"events_in_full_input": 1, "event_section_committed": False, "fresh_reader": fresh_event_status},
        "shadow_evidence": {"idle_live_reason": live["reason"], "historical_state": history["state"],
                            "historical_manifest_valid": True, "truncated": False, "retention_section_committed": False},
    }


def check_reference(directory, database):
    directory.mkdir()
    prior = (NOW - timedelta(days=34)).isoformat()
    payload = {"records": [], "cauciones": {"ARS": [{"rate": "15"}]},
               "last_known_good_at": prior, "section_observed_at": {}}
    (directory / "iol_family_reference_latest.json").write_text(json.dumps(payload), encoding="utf-8")

    class ReferenceFixture:
        source = REST_SOURCE

        def call(self, name, arguments):
            assert name == "get_caucion_rates"
            return {"result": [{"currency": arguments["currency"], "rate": "15"}]}

    family = collect(ReferenceFixture(), root=directory, db_path=str(database), now=NOW)
    truth = iol_truth(quote_payload={}, family_payload=family)
    source = family["section_states"]["caucion:ARS"]
    displayed = truth["families"]["sections"]["caucion:ARS"]["state"]
    assert family["cauciones"]["ARS"] and source == "REST_BOOK_REFERENCE_ONLY"
    assert family["live_sections"] == [] and family["last_known_good_at"] == prior
    assert family["cache_state"] == "CACHE_STALE" and displayed == "SOURCE_UNAVAILABLE"
    return {"source": source, "projected": displayed, "reference_rows": len(family["cauciones"]["ARS"]),
            "written_now": family["refreshed_at"] == STAMP, "previous_lkg_preserved": True, "cache_state": family["cache_state"]}


def main():
    with TemporaryDirectory() as work:
        root = Path(work)
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
                                     "POROTA_SHADOW_RUNTIME_ROOT": str(root / "cut")}):
            database = root / "synthetic.sqlite"
            create_synthetic_db(database)
            results = check_sql_views(database)
            results.update(check_committed_cut(root / "cut"))
            results["iol_reference"] = check_reference(root / "reference", database)
    print(json.dumps({"scope": "synthetic_offhost", "provider_calls": 0, "findings": results},
                     ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()

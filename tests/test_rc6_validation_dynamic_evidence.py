from datetime import datetime, timezone
import json
import sqlite3
from hashlib import sha256

import rc6_validation_dynamic as dynamic
from rc6_validation_runtime import EXPORT_UNIT, POSTCLOSE_UNIT, scheduler_status


def test_iol_multiday_rotation_counts_only_captures_from_publication_day_art(tmp_path, monkeypatch):
    from rc6_validation_runtime import IDENTITY

    monkeypatch.delenv("POROTA_IOL_SHADOW_CACHE_PATH", raising=False)
    now = datetime(2026, 12, 9, 3, 1, tzinfo=timezone.utc)
    release = {key: str(i) * 40 for i, key in enumerate(IDENTITY, 1)}
    release.update(image_id="sha256:" + "d" * 64, download_receipt_sha256="e" * 64)
    installed = dict(release, recorded_at="2026-12-08T12:00:00Z")
    before = "2026-12-09T02:59:59.999999Z"
    boundary = "2026-12-09T00:00:00-03:00"
    path = tmp_path / dynamic.IOL_CACHE
    path.parent.mkdir()
    row = {"market": "BCBA", "term": "t1", "asset_type": "ACCIONES", "currency": "ARS",
           "state": "READY", "source": "IOL_REST", "captured_at": before,
           "quote": {"provider_observed_at": before, "last": 10}}
    payload = {"source": "IOL_REST", "mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
               "market": "BCBA", "term": "t1", "refreshed_at": now.isoformat(),
               "progress": {"generation_started_at": "2026-12-08T16:00:00Z", "release": release,
                            "scheduled": 2, "scheduled_symbols": ["GGAL", "PAMP"], "cycle_id": 1,
                            "universe_fingerprint": sha256(b"GGAL,PAMP").hexdigest()[:16]},
               "symbols": [dict(row, symbol="GGAL"), dict(row, symbol="PAMP")]}
    path.write_text(json.dumps(payload))
    prior = dynamic._iol_coverage(tmp_path, now=now, release=installed)
    assert (prior["observed"], prior["previous_keys"], prior["missing_keys"]) == (0, 2, 2)

    # The last trade can be older. M2 measures when the response was received.
    payload["symbols"][1]["captured_at"] = boundary
    path.write_text(json.dumps(payload))
    current = dynamic._iol_coverage(tmp_path, now=now, release=installed)
    assert (current["observed"], current["previous_keys"], current["missing_keys"]) == (1, 1, 1)
    assert current["observed_at"] == now.isoformat()
    assert datetime.fromisoformat(current["last_capture_at"]) == datetime.fromisoformat(boundary)


def test_iol_coverage_counts_only_unique_valid_scheduled_keys_of_the_same_generation(tmp_path):
    from rc6_validation_runtime import IDENTITY

    now = datetime(2026, 12, 9, 18, tzinfo=timezone.utc)
    start = "2026-12-09T13:00:00+00:00"
    release = {key: str(index) * (64 if key == "download_receipt_sha256" else 40)
               for index, key in enumerate(IDENTITY, 1)}
    release["image_id"] = "sha256:" + "d" * 64
    release["recorded_at"] = "2026-12-09T12:00:00+00:00"
    scheduled = ["GGAL", "PAMP", "YPFD", "CEPU"]

    def row(symbol, **overrides):
        return {"symbol": symbol, "market": "BCBA", "term": "t1", "asset_type": "ACCIONES",
                "currency": "ARS", "source": "IOL_REST", "state": "READY", "captured_at": start,
                "quote": {"provider_observed_at": start, "last": 100}, **overrides}

    payload = {"source": "IOL_REST", "mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
               "market": "BCBA", "term": "t1", "refreshed_at": now.isoformat(),
               "progress": {"scheduled": len(scheduled), "scheduled_symbols": scheduled,
                            "universe_fingerprint": sha256(",".join(scheduled).encode()).hexdigest()[:16],
                            "cycle_id": 7, "generation_started_at": start,
                            "release": {key: release[key] for key in IDENTITY}},
               "symbols": [row("GGAL"), row("PAMP", captured_at="2026-12-08T18:00:00+00:00"),
                           row("YPFD"), row("YPFD"), row("EXTRA")]}
    path = tmp_path / dynamic.IOL_CACHE
    path.parent.mkdir()
    path.write_text(json.dumps(payload))
    observed = dynamic._iol_coverage(tmp_path, now=now, release=release)
    assert observed["observed"] == 1 and observed["target"] == 4
    assert observed["missing_keys"] == 3
    assert observed["extra_keys"] == 1 and observed["previous_keys"] == 1
    assert observed["ambiguous_keys"] == 1 and observed["status"] == "OBSERVADO"
    payload["progress"]["release"]["deployment_sha"] = "f" * 40
    path.write_text(json.dumps(payload))
    assert dynamic._iol_coverage(tmp_path, now=now, release=release)["status"] == "STALE"


def test_validation_does_not_present_bounded_old_data_as_current_evidence(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as c:
        c.executescript("""
            CREATE TABLE observer_state (
              id INTEGER PRIMARY KEY, mode TEXT, process_state TEXT,
              session_state TEXT, ppi_auth TEXT, heartbeat_at TEXT,
              last_market_data_at TEXT, real_orders_sent INTEGER
            );
            INSERT INTO observer_state VALUES
              (1, 'PRODUCTION_PAPER', 'RUNNING', 'MARKET_CLOSED', 'OK',
               '2026-09-16T12:00:00+00:00', '2026-09-16T12:00:00+00:00', 0);
            CREATE TABLE production_history (downloaded_at TEXT);
            INSERT INTO production_history VALUES ('2026-09-16T10:00:00+00:00');
            CREATE TABLE candle_versions (known_at TEXT);
            INSERT INTO candle_versions VALUES ('2026-09-16T10:05:00+00:00');
            CREATE TABLE paper_positions (paper_id TEXT);
            INSERT INTO paper_positions VALUES ('PAPER-1');
            CREATE TABLE trade_gate_evaluations (id INTEGER);
            INSERT INTO trade_gate_evaluations VALUES (1);
        """)
    monkeypatch.setenv("POROTA_PAPER_DB", str(database))
    monkeypatch.setenv("POROTA_MODE", "PRODUCTION_PAPER")
    monkeypatch.setenv("EXECUTION", "SIMULATED")
    monkeypatch.setenv("REAL_ORDER_ROUTES", "BLOCKED")

    rows = dynamic.evaluate()

    for code in ("M2", "M3", "M5"):
        assert rows[code]["state"] == "GRAY"
        assert rows[code]["claim_status"] == "PENDING"
    assert rows["M3"]["observed_evidence"] == "Sin evidencia verificable actual"


def test_paper_green_needs_runtime_row_with_zero_real_orders(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as c:
        c.execute("CREATE TABLE observer_state (id INTEGER PRIMARY KEY, mode TEXT, process_state TEXT, session_state TEXT, ppi_auth TEXT, heartbeat_at TEXT, last_market_data_at TEXT, real_orders_sent INTEGER)")
    monkeypatch.setenv("POROTA_PAPER_DB", str(database))
    monkeypatch.setenv("POROTA_MODE", "PRODUCTION_PAPER")
    monkeypatch.setenv("EXECUTION", "SIMULATED")
    monkeypatch.setenv("REAL_ORDER_ROUTES", "BLOCKED")

    rows = dynamic.evaluate()

    assert rows["M1"]["state"] == "GRAY"
    assert rows["M1"]["claim_status"] == "PENDING"
    assert rows["M1"]["observed_evidence"] == "Sin evidencia verificable actual"


def test_daily_db_probe_avoids_quick_check_but_explicit_deep_check_keeps_it(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as c:
        c.execute("CREATE TABLE observer_state (id INTEGER PRIMARY KEY)")
        c.execute("INSERT INTO observer_state VALUES (1)")
    monkeypatch.setenv("POROTA_PAPER_DB", str(database))

    assert dynamic._db_ok(deep=False) == (True, "OBSERVER_ROW_READ_ONLY")
    assert dynamic._db_ok(deep=True) == (True, "ok")


def test_m0_requires_current_scheduled_export_evidence(tmp_path):
    path = tmp_path / "scheduler" / "systemd_timers.json"
    path.parent.mkdir()
    captured = datetime(2026, 11, 23, 1, 18, 16, tzinfo=timezone.utc)
    active = {"active_state": "active", "enabled_state": "enabled"}
    exporter = {**active, "unit": EXPORT_UNIT, "service": "porota-scheduler-export-rc6.service",
                "execution_state": "RUNNING", "service_sub_state": "start",
                "service_started_at": "Mon 2026-11-23 01:18:14 UTC",
                "last_trigger": "Mon 2026-11-23 01:18:14 UTC", "last_result": "unknown"}

    def observe(**updates):
        path.write_text(json.dumps({"schema": "porota-scheduler-systemd-v1", "state": "OK",
                                   "recorded_at": captured.isoformat(),
                                   "timers": [{**exporter, **updates}, {**active, "unit": POSTCLOSE_UNIT}]}))
        return scheduler_status(tmp_path, captured)

    assert observe() == "VERIFICADO"
    assert observe(last_trigger="Mon 2026-11-23 01:17:14 UTC") == "NO_VERIFICADO"
    assert observe(service="porota-other.service") == "NO_VERIFICADO"
    assert observe(execution_state="NO_EXECUTION_OBSERVED") == "NO_VERIFICADO"
    assert observe(last_result="exit-code") == "NO_VERIFICADO"

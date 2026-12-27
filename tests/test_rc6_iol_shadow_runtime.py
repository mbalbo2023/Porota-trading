from pathlib import Path
from iol_mcp_readonly_adapter_rc6 import OAuthStoreReadOnlyMCP
from iol_shadow_collector_rc6 import CollectionPolicy
import scripts.rc6_iol_shadow_collect as runtime

def test_iol_collector_policy_is_bounded():
    policy=CollectionPolicy()
    policy.validate()
    assert policy.min_interval_seconds >= 1
    assert policy.max_calls_per_minute <= 40

def test_iol_adapter_denies_mutating_tools(tmp_path: Path):
    client=OAuthStoreReadOnlyMCP(tmp_path/"missing.json")
    try:
        client.call("place_order", {})
    except PermissionError as exc:
        assert "IOL_SHADOW_TOOL_DENIED" in str(exc)
    else:
        raise AssertionError("mutation unexpectedly admitted")

def test_configured_operational_universe_is_unique(monkeypatch):
    monkeypatch.setenv("POROTA_IOL_SHADOW_UNIVERSE", "aapl,ggal,AAPL")
    universe=runtime._operational_universe()
    assert universe == ["AAPL", "GGAL"]

def test_operational_catalog_includes_every_available_family(monkeypatch, tmp_path):
    db = tmp_path / "observer.db"
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE financial_instrument_catalog (ticker TEXT, status TEXT, instrument_type TEXT)")
        conn.executemany("INSERT INTO financial_instrument_catalog VALUES (?,?,?)", [
            ("GGAL", "AVAILABLE", "ACCIONES"), ("AAPL", "AVAILABLE", "CEDEARS"),
            ("BAD", "DISABLED", "ACCIONES"), ("BONO", "AVAILABLE", "BONOS")])
    monkeypatch.delenv("POROTA_IOL_SHADOW_UNIVERSE", raising=False)
    monkeypatch.setattr(runtime, "DEFAULT_DB", str(db))
    assert runtime._operational_universe() == ["AAPL", "BONO", "GGAL"]


def test_systemd_collector_exposes_repository_root_to_python():
    service = (Path(__file__).parents[1] / "systemd" / "porota-iol-shadow-collector-rc6.service").read_text(encoding="utf-8")
    assert "Environment=PYTHONPATH=/opt/porota-trading" in service
    assert "ExecStart=/usr/bin/python3 /opt/porota-trading/scripts/rc6_source_cycle_dispatch.py" in service
    wrapper = (Path(__file__).parents[1] / "scripts/rc6_source_cycle_dispatch.py").read_text(encoding="utf-8")
    for name in ("rc6_iol_shadow_collect.py", "rc6_public_source_capture.py",
                 "rc6_full_universe_evidence.py"):
        assert name in wrapper
    assert "PUBLIC_TTL_SECONDS = 60" in wrapper
    assert "EVIDENCE_TTL_SECONDS = 5 * 60" in wrapper


def test_configured_universe_is_intersected_with_available_operational_families(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "observer.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE financial_instrument_catalog (ticker TEXT, status TEXT, instrument_type TEXT)")
        conn.executemany("INSERT INTO financial_instrument_catalog VALUES (?,?,?)", [
            ("GGAL", "AVAILABLE", "ACCIONES"),
            ("AAPL", "AVAILABLE", "CEDEARS"),
            ("BONO", "AVAILABLE", "BONOS"),
            ("OLD", "DISABLED", "ACCIONES"),
        ])
    monkeypatch.setattr(runtime, "DEFAULT_DB", str(db))
    monkeypatch.setenv("POROTA_IOL_SHADOW_UNIVERSE", "aapl,ggal,BONO,SPY,AAPL")
    assert runtime._operational_universe_with_source() == (
        ["AAPL", "BONO", "GGAL"], "CONFIGURED_OPERATIONAL_SUBSET"
    )


def test_configured_universe_accepts_non_equity_available_family(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "observer.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE financial_instrument_catalog (ticker TEXT, status TEXT, instrument_type TEXT)")
        conn.execute("INSERT INTO financial_instrument_catalog VALUES (?,?,?)", ("BONO", "AVAILABLE", "BONOS"))
    monkeypatch.setattr(runtime, "DEFAULT_DB", str(db))
    monkeypatch.setenv("POROTA_IOL_SHADOW_UNIVERSE", "BONO,SPY")
    assert runtime._operational_universe_with_source() == (
        ["BONO"], "CONFIGURED_OPERATIONAL_SUBSET"
    )


def test_cycle_progress_counts_only_ready_rows_fresh_for_shadow_decisions(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    import json
    monkeypatch.setattr(runtime, "DEFAULT_ROOT", tmp_path)
    now = datetime.now(timezone.utc)
    (tmp_path / "iol_shadow_latest.json").write_text(json.dumps({
        "symbols": [
            {"symbol": "GGAL", "state": "READY", "captured_at": now.isoformat()},
            {"symbol": "YPFD", "state": "READY", "captured_at": (now - timedelta(seconds=121)).isoformat()},
        ],
        "telemetry": {},
    }), encoding="utf-8")
    payload = runtime._publish_progress(
        2, ["GGAL", "YPFD"], "OBSERVER_OPERATIONAL_CATALOG", "fingerprint",
        {"seen": ["GGAL", "YPFD"], "cycle_id": 3},
        {"state": "READY"},
    )
    assert payload["progress"]["completed"] == 2
    assert payload["progress"]["fresh"] == 1
    assert payload["progress"]["freshness_max_age_seconds"] == 120


def test_empty_operational_catalog_blocks_configured_fallback_symbols(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "observer.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE financial_instrument_catalog (ticker TEXT, status TEXT, instrument_type TEXT)")
    monkeypatch.setattr(runtime, "DEFAULT_DB", str(db))
    monkeypatch.setenv("POROTA_IOL_SHADOW_UNIVERSE", "GGAL")
    assert runtime._operational_universe_with_source() == (
        [], "CONFIGURED_UNIVERSE_REJECTED_BY_SCOPE"
    )
    monkeypatch.delenv("POROTA_IOL_SHADOW_UNIVERSE")
    assert runtime._operational_universe_with_source() == ([], "OPERATIONAL_CATALOG_EMPTY")


def test_validation_counts_same_generation_exact_scope_and_excludes_extra_rows(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    import json

    import rc6_validation_dynamic as validation

    market = tmp_path / "market"
    market.mkdir()
    monkeypatch.setattr(runtime, "DEFAULT_ROOT", market)
    monkeypatch.delenv("POROTA_IOL_SHADOW_CACHE_PATH", raising=False)
    now = datetime(2026, 12, 9, 20, 10, tzinfo=timezone.utc)
    start = now - timedelta(minutes=2)
    current = (now - timedelta(seconds=10)).isoformat()
    old = (start - timedelta(seconds=1)).isoformat()
    future = (now + timedelta(seconds=1)).isoformat()
    release = {"candidate_sha": 'a' * 40, "candidate_tree_sha": 'b' * 40, "deployment_sha": 'c' * 40,
               "image_id": "sha256:" + 'd' * 64, "download_receipt_sha256": 'e' * 64}
    scope = [f"ISS{index:05d}" for index in range(12060)]

    def row(symbol, **changes):
        return {"symbol": symbol, "market": "BCBA", "term": "t1", "currency": "ARS", "asset_type": "ACCIONES",
                "state": "READY", "source": "IOL_REST", "captured_at": current,
                "quote": {"last": 10, "provider_observed_at": current}, **changes}

    rows = [row(symbol) for symbol in scope]
    rows += [row(f"EXTRA{i}") for i in range(5)]
    path = market / "iol_shadow_latest.json"
    payload = {"source": "IOL_REST", "mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
               "market": "BCBA", "term": "t1", "refreshed_at": now.isoformat(), "symbols": rows}
    cycle = {"seen": scope, "cycle_id": 3, "generation_started_at": start.isoformat(), "release": release}
    path.write_text(json.dumps(payload))
    runtime._publish_progress(scope, [], "ALL_AUDITABLE_CATALOG", runtime._fingerprint(scope), cycle, {})
    installed = dict(release, recorded_at=(start - timedelta(minutes=1)).isoformat())
    exact = validation._iol_coverage(tmp_path, now=now, release=installed)
    assert (exact["observed"], exact["target"], exact["extra_keys"]) == (12060, 12060, 5)

    rows[0] = row(scope[0], captured_at=old)
    rows[1] = row(scope[1], captured_at=future)
    rows[2] = row(scope[2], currency="")
    # A duplicate for one key cannot make up for the missing symbol 3.
    rows[3] = row(scope[4])
    path.write_text(json.dumps(payload))
    receipt = runtime._publish_progress(scope, [], "ALL_AUDITABLE_CATALOG", runtime._fingerprint(scope), cycle, {})
    assert len(receipt["symbols"]) == 12065
    result = validation._iol_coverage(tmp_path, now=now, release=installed)
    assert result["status"] == "OBSERVADO"
    assert (result["observed"], result["target"]) == (12055, 12060)
    assert (result["extra_keys"], result["previous_keys"], result["ambiguous_keys"], result["unresolved_keys"]) == (5, 1, 1, 1)
    foreign = validation._iol_coverage(tmp_path, now=now, release={**installed, "deployment_sha": 'f' * 40})
    assert foreign["status"] == "STALE" and foreign["deployment_sha"] == release["deployment_sha"]
    assert validation._iol_coverage(tmp_path, now=now - timedelta(seconds=1), release=installed)["status"] == "NO_VERIFICADO"
    receipt["progress"].pop("scheduled_symbols")
    path.write_text(json.dumps(receipt))
    legacy = validation._iol_coverage(tmp_path, now=now, release=installed)
    assert legacy["status"] == "NO_VERIFICADO" and "observed" not in legacy


def test_same_package_reinstalled_advances_proof_clock_without_replaying_scope(monkeypatch, tmp_path):
    import json
    from datetime import datetime, timedelta, timezone

    import rc6_validation_dynamic as validation

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz)

    point = datetime(2026, 12, 14, 19, 38, tzinfo=timezone.utc)
    installed = point - timedelta(minutes=16)
    old = (installed - timedelta(minutes=5)).isoformat()
    release = dict(candidate_sha="a"*40, candidate_tree_sha="b"*40, deployment_sha="c"*40,
                   image_id="sha256:"+"d"*64, download_receipt_sha256="e"*64)
    marker = dict(release, recorded_at=installed.isoformat())
    monkeypatch.setattr(runtime, "datetime", Clock)
    monkeypatch.setattr(runtime, "bind_deploy", lambda *args, **kwargs: marker)
    monkeypatch.setattr(runtime, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(runtime, "BATCH_SIZE", 1)
    monkeypatch.setattr(runtime, "_priority_symbols", lambda universe: [])
    source = "ALL_AUDITABLE_CATALOG"
    scope = ["A", "B", "C"]
    fp = runtime._fingerprint(scope)
    prior = dict(transport="IOL_REST", universe_size=3, universe_fingerprint=fp, cycle_id=3,
                 next_index=1, seen=["A"], release=release, generation_started_at=old,
                 universe_source=source, catalog_cursor=17)
    (tmp_path / "iol_shadow_rotation.json").write_text(json.dumps(prior))
    batch, start, state = runtime._rotation(scope, fp, source)
    assert (batch, start, state["seen"], state["catalog_cursor"]) == (["B"], 1, ["A"], 17)
    assert state["generation_started_at"] == point.isoformat()
    cycle = runtime._commit_rotation(scope, fp, start, batch, state)
    point += timedelta(seconds=3)
    captured = (point - timedelta(seconds=1)).isoformat()
    rows = [dict(symbol=sym, market="BCBA", term="t1", currency="ARS", asset_type="ACCIONES",
                 state="READY", source="IOL_REST", captured_at=t, quote=dict(last=10, provider_observed_at=t))
            for sym, t in (("A", old), ("B", captured))]
    payload = dict(source="IOL_REST", mode="SHADOW", decision_effect="OBSERVE_ONLY",
                   market="BCBA", term="t1", refreshed_at=point.isoformat(), symbols=rows,
                   progress=dict(cycle, scheduled_symbols=scope, scheduled=3))
    proof = validation.iol_coverage_from_payload(payload, now=point, release=marker)
    assert (proof["status"], proof["observed"], proof["previous_keys"]) == ("OBSERVADO", 1, 1)
    following, index, continued = runtime._rotation(scope, fp, source)
    assert (following, index, continued["seen"]) == (["C"], 2, ["A", "B"])
    assert continued["generation_started_at"] == cycle["generation_started_at"]


def test_rotation_cycle_resets_seen_and_advances_cursor(monkeypatch, tmp_path):
    import json
    monkeypatch.setattr(runtime, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(runtime, "BATCH_SIZE", 2)
    universe = ["A", "B", "C", "D"]
    fingerprint = runtime._fingerprint(universe)
    (tmp_path / "iol_shadow_rotation.json").write_text(json.dumps({
        "schema_version": 2,
        "transport": "IOL_REST",
        "universe_size": len(universe),
        "universe_fingerprint": fingerprint,
        "cycle_id": 7,
        "next_index": 2,
        "seen": universe,
    }), encoding="utf-8")

    first, start, state = runtime._rotation(universe, fingerprint)
    assert first == ["A", "B"]
    assert start == 0
    assert state["cycle_id"] == 8
    assert state["seen"] == []
    committed = runtime._commit_rotation(universe, fingerprint, start, first, state)
    assert committed["next_index"] == 2
    assert committed["seen"] == ["A", "B"]

    second, start, state = runtime._rotation(universe, fingerprint)
    assert second == ["C", "D"]
    assert start == 2
    assert state["cycle_id"] == 8
    committed = runtime._commit_rotation(universe, fingerprint, start, second, state)
    assert committed["next_index"] == 0
    assert committed["seen"] == universe

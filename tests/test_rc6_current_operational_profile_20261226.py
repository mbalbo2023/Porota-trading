from datetime import datetime, timezone
import pytest
import rc6_operational_market_profile as source
import rc6_paper_admission_gate as gate


@pytest.mark.parametrize("profile", (None, "PPI", "", "INVALID"))
def test_current_gate_does_not_reenable_historical_source(monkeypatch, profile):
    if profile is None:
        monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    else:
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", profile)
    now = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
    assert source.market_profile(now) == source.UNKNOWN
    monkeypatch.setattr(gate, "_read_gate", lambda *a, **k: pytest.fail("historical gate read"))
    assert gate.paper_admission_check(now=now, candidate_sha="a"*40).reason == "PAPER_CURRENT_SOURCE_UNVERIFIED"
    assert gate.publish_preopen({}, now=now)["new_receipt_written"] is False


def test_current_native_and_prior_replay_boundary(monkeypatch):
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    assert source.market_profile(datetime(2026, 12, 26, 2, 59, tzinfo=timezone.utc)) == "PPI"
    assert source.market_profile(datetime(2026, 12, 26, 3, tzinfo=timezone.utc)) == source.UNKNOWN
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    assert source.market_profile(datetime(2026, 12, 28, 14, tzinfo=timezone.utc)) == "IOL_REST"


def test_current_dashboard_does_not_promote_historical_checks(tmp_path, monkeypatch):
    import sqlite3
    from rc6_trader_dashboard.projection import Projection, Store
    import er_dashboard_truth_projection_rc6 as truth
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    monkeypatch.setattr(truth, "iol_truth", lambda: {"quotes": {}, "families": {}, "source": "synthetic_offhost"})
    now = datetime(2026, 12, 28, 14, tzinfo=timezone.utc)
    db_path = tmp_path / "api.db"
    with sqlite3.connect(db_path) as db:
        db.execute("""CREATE TABLE api_health(component TEXT, state TEXT, detail TEXT,
                    checked_at TEXT, last_success_at TEXT, source TEXT)""")
        db.executemany("INSERT INTO api_health VALUES(?,?,?,?,?,?)", [
            ("PPI_PRODUCTION_AUTH", "VERDE", "old", now.isoformat(), now.isoformat(), "PPI"),
            ("IOL_REST_AUTH", "VERDE", "unconfigured", now.isoformat(), now.isoformat(), "IOL_REST"),
        ])
    with Store(db_path, now=now) as store:
        p = Projection(store)
        assert p.market_provider == "NO_VERIFICADO"
        rows = {row["component"]: row for row in p.sources().rows}
        assert "PPI_PRODUCTION_AUTH" not in rows
        assert rows["IOL_REST_AUTH"]["state"] == "NO_VERIFICADO"
        assert rows["IOL_REST_AUTH"]["role"] != "PRIMARY"

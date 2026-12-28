"""Keep IOL evidence in the canonical bounded publisher and read-only projection."""
import json
from datetime import datetime, timezone
import pytest

import iol_market_collector_rc6 as collector
import iol_market_observation_rc6 as observation
from er_dashboard_truth_projection_rc6 import iol_truth

AT = datetime(2026, 12, 4, 18, 15, tzinfo=timezone.utc)


class NativeReference:
    source = "IOL_REST"

    def __init__(self):
        self.calls = []

    def call(self, name, args):
        self.calls.append((name, args))
        assert name in {"get_asset_quote", "get_asset_info"}
        if name == "get_asset_quote":
            return {"last": 100, "bid": 99, "ask": 101, "provider_observed_at": AT.isoformat()}
        return {"type": "ACCIONES", "currency": "ARS", "units_per_lot": 1}


def run(client, root, symbols=("YPFD",), **options):
    policy = collector.CollectionPolicy(batch_size=collector.MAX_BATCH_SIZE, min_interval_seconds=1)
    clock = [0.0]
    def advance(delay):
        clock[0] += delay
    governor = collector.RateGovernor(policy, clock=lambda: clock[0], sleep=advance, jitter=lambda: 0)
    return collector.run_batch(symbols, client, root=root, policy=policy, governor=governor,
                               now=lambda: AT, **options)


def test_canonical_reference_cannot_change_paper_authority(tmp_path):
    client = NativeReference()
    with pytest.raises(TypeError, match="primary_last_by_symbol"):
        run(client, tmp_path, primary_last_by_symbol={"YPFD": 96})
    assert not client.calls and not list(tmp_path.iterdir())
    data = run(client, tmp_path)
    assert data["decision_effect"] == "OBSERVE_ONLY"
    assert data["live_decision_authority"] is data["real_money_authorized"] is False
    assert data["source"] == "IOL_REST"
    assert data["symbols"][0]["quote"]["last"] == 100
    assert "primary_comparison" not in data["symbols"][0]


def test_receipt_clock_never_supplies_missing_native_quote_clock(tmp_path):
    class MissingClock(NativeReference):
        def call(self, name, args):
            value = super().call(name, args)
            if name == "get_asset_quote":
                value.pop("provider_observed_at")
            return value

    data = run(MissingClock(), tmp_path)
    row = data["symbols"][0]
    assert row["captured_at"] == AT.isoformat()
    assert not row["quote"].get("provider_observed_at")
    assert row["source_state"] == "REFERENCE_ONLY"


def test_rolling_cache_does_not_carry_retired_comparison_into_native_receipt(tmp_path):
    client = NativeReference()
    run(client, tmp_path)
    path = collector.cache_path(tmp_path)
    previous = json.loads(path.read_text())
    previous["symbols"][0]["primary_comparison"] = {"state": "MATCH", "effective_fields": {"last": 999}}
    path.write_text(json.dumps(previous))
    data = run(client, tmp_path, symbols=("GGAL",))
    assert {row["symbol"] for row in data["symbols"]} == {"YPFD", "GGAL"}
    assert all("primary_comparison" not in row for row in data["symbols"])
    assert all(row["quote"]["last"] == 100 for row in data["symbols"])


def test_dashboard_missing_or_published_cache_reads_without_observing(tmp_path, monkeypatch):
    client = NativeReference()
    path = collector.cache_path(tmp_path)
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_CACHE_PATH", str(path))
    assert iol_truth(family_payload={})["quotes"]["state"] == "SOURCE_UNAVAILABLE"
    assert not path.exists()
    run(client, tmp_path, symbols=("GGAL",))
    calls = tuple(client.calls)
    original = path.read_bytes()
    assert json.loads(original)["symbols"][0]["symbol"] == "GGAL"
    summary = iol_truth(family_payload={})["quotes"]
    assert summary["total"] == 1 and summary["state"] == "LIVE"
    assert tuple(client.calls) == calls and path.read_bytes() == original


def test_ppi_remains_primary_for_actions():
    import cy_market_source_arbitration_hf6 as policy
    assert policy.primary_live_source("ACCIONES") == "PPI"
    assert policy.SYNCHRONOUS_SECONDARY_VALIDATION_ALLOWED is False
    assert policy.BACKGROUND_DIVERGENCE_CAN_HOLD_LIVE is False


def test_canonical_publisher_rejects_oversized_batch_before_calls_or_writes(tmp_path):
    client = NativeReference()
    symbols = [f"S{i}" for i in range(collector.MAX_BATCH_SIZE + 1)]
    with pytest.raises(ValueError, match="BATCH_TOO_LARGE"):
        run(client, tmp_path, symbols=symbols)
    assert not client.calls and not list(tmp_path.iterdir())
    run(client, tmp_path, symbols=("YPFD",))
    assert {name for name, _ in client.calls} == {"get_asset_quote", "get_asset_info"}


def test_sanitized_canonical_cache_is_readable_by_dashboard_user(tmp_path):
    run(NativeReference(), tmp_path)
    assert (collector.cache_path(tmp_path).stat().st_mode & 0o777) == 0o644


def test_parser_does_not_reintroduce_alternate_cache_writer_or_reader():
    assert not hasattr(observation, "refresh")
    assert not hasattr(observation, "collect")


def test_retired_namespace_blocks_writer_without_touching_bytes(tmp_path, monkeypatch):
    from rc6_iol_observation_paths import LEGACY_FILES
    original = b'{"source":"IOL_REST","mode":"SHADOW","symbols":[]}'
    old = tmp_path / LEGACY_FILES[0]
    old.write_bytes(original)
    client = NativeReference()
    with pytest.raises(ValueError, match="CUSTODY_REQUIRED"):
        run(client, tmp_path)
    assert old.read_bytes() == original
    assert not client.calls and list(tmp_path.iterdir()) == [old]
    assert not collector.cache_path(tmp_path).exists()


def test_legacy_and_new_environment_never_alias(tmp_path, monkeypatch):
    from rc6_iol_observation_paths import LEGACY_ENV, ROOT_ENV
    monkeypatch.setenv(ROOT_ENV, str(tmp_path))
    for key in LEGACY_ENV:
        monkeypatch.setenv(key, str(tmp_path))
        client = NativeReference()
        with pytest.raises(ValueError, match="RETIRED_CONFIGURATION"):
            run(client, tmp_path)
        assert not client.calls
        monkeypatch.delenv(key)


def test_observation_writer_rejects_alternate_cache_and_hardlink(tmp_path, monkeypatch):
    from rc6_iol_observation_paths import CACHE_ENV
    import os
    alternate = tmp_path / "other.json"
    monkeypatch.setenv(CACHE_ENV, str(alternate))
    client = NativeReference()
    with pytest.raises(ValueError, match="WRITER_CACHE_CONFLICT"):
        run(client, tmp_path)
    monkeypatch.delenv(CACHE_ENV)
    alternate.write_bytes(b"{}")
    os.link(alternate, collector.cache_path(tmp_path))
    with pytest.raises(ValueError, match="NOT_SINGLE_FILE"):
        run(client, tmp_path)
    assert not client.calls


def test_copied_old_payload_never_renews_old_market_facts(tmp_path):
    old = {"mode": "SHADOW", "source": "IOL_REST", "refreshed_at": AT.isoformat(),
           "symbols": [{"symbol": "OLD", "source": "IOL_REST", "state": "READY"}]}
    collector.cache_path(tmp_path).write_text(json.dumps(old), encoding="utf-8")
    fresh = run(NativeReference(), tmp_path)
    assert fresh["mode"] == "OBSERVE_ONLY"
    assert fresh["previous_publication_at"] is None
    assert [r["symbol"] for r in fresh["symbols"]] == ["YPFD"]

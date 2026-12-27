"""Restart, rollover, and real owner admission for the bounded EOD sweep."""
from collections import Counter
from datetime import timedelta
import json

import pytest

from be_paper_engine import PaperStore
from bl_candle_engine import run_worker
from iol_rest_readonly_rc6 import IOLRestError
import rc6_iol_daily_eod as eod
from tests.test_rc6_dynamic_daily import financial
from tests.test_rc6_iol_daily_eod import AT, GGAL, capture, database
from tests.test_rc6_iol_daily_eod_gateway import native_daily_bar
from tests.test_rc6_iol_migration_offhost import (
    _scheduled_reference_clients, open_fixture_iol_gateway, register,
)


class Source:
    def __init__(self, keys, at=AT):
        self.types = {key[0]: key[1] for key in keys}
        self.types.update(GGAL="ACCIONES", MERV="ETFS")
        self.at, self.calls, self.errors = at, [], {}

    def call(self, method, args):
        assert method == "get_daily_eod_reference"
        assert args["session"] == str(eod.latest_complete_session(self.at))
        symbol = args["symbol"]
        self.calls.append(symbol)
        if symbol in self.errors:
            raise self.errors[symbol]
        return capture(symbol, family=self.types[symbol], at=self.at)


def assert_partition(extension):
    families = list(extension["by_family"].values())
    for row in [extension, *families]:
        assert row["series"] == row["observed"] + row["held"] + row["deferred"] + row["unqueried"]
        assert row["held"] + row["deferred"] == row["retry_due"] + row["retry_wait"]
    for name in ("series", "observed", "held", "deferred", "unqueried", "retry_due", "retry_wait"):
        assert extension[name] == sum(row[name] for row in families)


def test_worker_restart_after_capacity_hold_visits_every_family_and_preserves_first_receipt(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [(f"R{i:02}", f, *GGAL[2:]) for i, f in enumerate(sorted(eod.REFERENCE_FAMILIES) * 5)]
    financial(path, keys)
    source = Source(keys)
    source.errors["R00"] = IOLRestError("IOL_GATEWAY_RATE_HOLD", failure_class="MINUTE_BUDGET")
    first = eod.collect(db_path=path, now=AT, periodic=True, client=source)
    batch = first["batch_diagnostic"]
    assert batch["backpressure"] and batch["rate_cause"] == "MINUTE_BUDGET"
    assert batch["next_turn"] == "NEXT_NORMAL_POLL" and batch["catalog_unattempted"] > 0
    ext = first["catalog_extension"]
    assert_partition(ext)
    assert ext["deferred"] == ext["retry_due"] == 1 and not ext["held"]
    old = eod._read(eod.receipt_path(path))["entries"]["GGAL|BCBA"]
    source.errors.clear()
    source.at += timedelta(seconds=15)
    monkeypatch.setattr("rc6_iol_market_gateway.IOLGatewayReferenceClient", lambda *a, **kw: source)

    class Polls:
        def __init__(self):
            self.waits = []

        def is_set(self):
            return len(self.waits) >= 2

        def wait(self, seconds):
            self.waits.append(seconds)

    for _ in range(5):
        polls = Polls()
        # Actual closed-market poll, SQLite writer, ISO runtime clock and a
        # fresh worker instance against the same durable receipt each time.
        run_worker(PaperStore(str(path)), polls, clock_fn=lambda: source.at.isoformat())
        current = eod.read_receipt(path, source.at)
        ext = current["catalog_extension"]
        assert_partition(ext)
        if ext["observed"] == ext["series"]:
            break
    assert ext["observed"] == ext["series"] == len(keys) + 1
    assert {row.split("|")[1] for row in ext["by_family"]} == eod.REFERENCE_FAMILIES
    assert Counter(source.calls) == Counter([k[0] for k in keys] + ["GGAL", "MERV", "R00"])
    assert eod._read(eod.receipt_path(path))["entries"]["GGAL|BCBA"] == old
    assert not current["paper_entry_authority"] and not current["all_families_approved"]


def test_completed_first_sweep_keeps_due_http_retries_and_rollover_evidence(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [(f"R{i}", "ACCIONES", *GGAL[2:]) for i in range(4)]
    financial(path, keys)
    source = Source(keys)
    source.errors.update(R0=IOLRestError("IOL_REST_HTTP_ERROR", status_code=500),
                         R2=IOLRestError("IOL_HTTP_404_GET_DAILY_EOD_REFERENCE", status_code=404))
    result = eod.collect(db_path=path, now=AT, periodic=True, client=source)
    ext = result["catalog_extension"]
    assert_partition(ext)
    assert ext["held"] == ext["retry_wait"] == 2 and ext["unqueried"] == ext["retry_due"] == 0
    assert ext["http_status_counts"] == {"500": 1, "404": 1}
    assert result["batch_diagnostic"]["next_turn"] == "RETRY_WAIT"
    assert not eod.resume_references(path, lambda: AT + timedelta(seconds=1), client=source)
    assert len(source.calls) == len(keys) + 2
    del source.errors["R0"]
    source.at = AT + timedelta(seconds=eod.RETRY_SECONDS)
    assert not eod.resume_references(path, lambda: source.at, client=source)
    latest = eod.read_receipt(path, source.at)
    assert latest["batch_diagnostic"]["retried"] == latest["attempted_this_run"] == 2
    assert latest["catalog_extension"]["http_status_counts"] == {"404": 1}
    source.at = AT + timedelta(days=5)
    source.errors.clear()
    next_day = eod.collect(db_path=path, now=source.at, periodic=True, client=source, max_steps=1)
    assert next_day["catalog_rollover"]["pending"] == 1
    assert next_day["catalog_rollover"]["sessions"] == {"BCBA": str(AT.date())}
    assert next_day["catalog_rollover"]["prior_receipt_sha256"] == latest["receipt_sha256"]
    # The sole step went to the stable GGAL reference. No optional series
    # inherits an observation or a HOLD from the previous session.
    assert next_day["reference_verified_native_series"] == 1
    assert next_day["catalog_extension"]["unqueried"] == ext["series"]
    assert not next_day["catalog_extension"]["http_status_counts"]
    again = eod.collect(db_path=path, now=source.at, periodic=True, client=source)
    assert again["catalog_rollover"] == next_day["catalog_rollover"]
    assert_partition(again["catalog_extension"])


def test_http_throttle_is_not_a_local_wait_or_instrument_failure(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    source = Source([])
    source.errors["GGAL"] = IOLRestError("IOL_REST_HTTP_ERROR", status_code=429, retry_after=42)
    first = eod.collect(db_path=path, now=AT, periodic=True, client=source)
    batch = first["batch_diagnostic"]
    assert batch["deferred"] == 1 and batch["held"] == 0 and batch["rate_cause"] is None
    assert batch["http_status"] == 429 and batch["next_turn"] == "SHARED_COOLDOWN"
    source.errors.clear()
    assert not eod.resume_references(path, lambda: AT + timedelta(seconds=41), client=source)
    assert len(source.calls) == 1
    source.at = AT + timedelta(seconds=42)
    eod.resume_references(path, lambda: source.at, client=source)
    assert eod.read_receipt(path, source.at)["coverage_state"] == "COMPLETE"


@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("first_periodic", [True, False])
@pytest.mark.parametrize("next_periodic", [True, False])
def test_release_and_periodic_share_pause_before_advancing_to_another_symbol(
        tmp_path, monkeypatch, status, first_periodic, next_periodic):
    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [("R0", "ACCIONES", *GGAL[2:])]
    financial(path, keys)
    source = Source(keys)
    source.errors["GGAL"] = IOLRestError("IOL_REST_HTTP_ERROR", status_code=status, retry_after=330)
    first = eod.collect(db_path=path, now=AT, periodic=first_periodic, client=source)
    before = eod.receipt_path(path).read_bytes()
    source.errors.clear()
    source.at = AT + timedelta(minutes=5)
    second = eod.collect(db_path=path, now=source.at, periodic=next_periodic, client=source)
    assert source.calls == ["GGAL"]
    assert first["batch_diagnostic"]["next_turn"] == "SHARED_COOLDOWN"
    assert second["state"] == ("NOT_DUE" if next_periodic else "DEFERRED")
    assert second["reason"] == "SHARED_COOLDOWN" and second["attempted_this_run"] == 0
    assert second["resume_after"] == (AT + timedelta(seconds=330)).isoformat()
    assert eod.receipt_path(path).read_bytes() == before
    assert eod.read_receipt(path, source.at)["receipt_sha256"] == first["receipt_sha256"]
    source.at += timedelta(seconds=30)
    eod.resume_references(path, lambda: source.at, client=source)
    if not first_periodic:
        # An idle poll cannot start the archive from a release checkpoint.
        assert source.calls == ["GGAL"]
        eod.collect(db_path=path, now=source.at, periodic=True, client=source)
    assert Counter(source.calls) == Counter(["GGAL", "GGAL", "R0", "MERV"])


def test_shared_pause_across_release_and_session_rollover_preserves_evidence(tmp_path, monkeypatch):
    from scripts.porota_rootless_jobs import Hold, native_eod_receipt

    path = database(tmp_path, monkeypatch, (GGAL,))
    at = AT.replace(day=9, minute=14, second=59)
    keys = [("R0", "ACCIONES", *GGAL[2:])]
    financial(path, keys)
    source = Source(keys, at)
    source.errors["GGAL"] = IOLRestError("IOL_REST_HTTP_ERROR", status_code=429)
    first = eod.collect(db_path=path, now=at, periodic=True, client=source)
    assert first["session"] == "2026-12-04"
    # The readiness probe must also respect the active shared pause.
    assert not eod._resume_pending(first, at)
    before = eod.receipt_path(path).read_bytes()
    current = "b" * 40
    monkeypatch.setenv("POROTA_BUILD_SHA", current)
    monkeypatch.setattr(eod, "EOD_QUERY_POLICY", "test-new-policy")
    source.errors.clear()
    source.at += timedelta(seconds=1)
    assert eod.latest_complete_session(source.at).isoformat() == "2026-12-09"
    paused = eod.collect(db_path=path, now=source.at, client=source)
    assert source.calls == ["GGAL"] and eod.receipt_path(path).read_bytes() == before
    assert paused["state"] == "DEFERRED" and paused["http_status"] == 429
    assert paused["prior_receipt_sha256"] == first["receipt_sha256"]
    assert paused["prior_source_sha"] == first["source_sha"] and paused["source_sha"] == current
    assert paused["prior_known_at"] == first["known_at"] and paused["observed_at"] == source.at.isoformat()
    assert paused["resume_after"] == (at + timedelta(seconds=eod.RETRY_SECONDS)).isoformat()
    assert native_eod_receipt(json.dumps(paused), current) == paused
    for change in (dict(source_sha=first["source_sha"]), dict(prior_source_sha=None),
                   dict(prior_receipt_sha256="x"*64), dict(attempted_this_run=False),
                   dict(attempted_this_run=1), dict(http_status=500), dict(http_status=429.0),
                   dict(resume_after=paused["observed_at"]), dict(prior_known_at=paused["resume_after"]),
                   dict(resume_after=(at+timedelta(days=1, seconds=1)).isoformat()),
                   dict(observed_at="2026-12-09T18:15:00"), dict(entries={}),
                   dict(reason="IOL_EOD_PRODUCER_BUSY"), dict(paper_entry_authority=True)):
        with pytest.raises(Hold):
            native_eod_receipt(json.dumps({**paused, **change}), current)
    source.at = at + timedelta(seconds=eod.RETRY_SECONDS)
    next_day = eod.collect(db_path=path, now=source.at, periodic=True, client=source)
    assert next_day["session"] == "2026-12-09" and next_day["source_sha"] == current
    assert Counter(source.calls) == Counter(["GGAL", "GGAL", "R0", "MERV"])


def test_pause_requires_matching_deferred_entry_and_original_clock(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    source = Source([])
    source.errors["GGAL"] = IOLRestError("IOL_REST_HTTP_ERROR", status_code=403)
    eod.collect(db_path=path, now=AT, client=source)
    receipt = eod.receipt_path(path)
    original = eod._read(receipt)
    for change in (dict(entries={}), dict(known_at=(AT + timedelta(minutes=1)).isoformat()),
                   dict(known_at=(AT - timedelta(days=1)).isoformat()),
                   dict(batch_diagnostic={**original["batch_diagnostic"], "http_status": 401})):
        body = {k: v for k, v in original.items() if k != "receipt_sha256"}
        body.update(change)
        eod._write(receipt, dict(body, receipt_sha256=eod.digest(body)))
        before = receipt.read_bytes()
        with pytest.raises(ValueError, match="IOL_EOD_SHARED_PAUSE_UNVERIFIED"):
            eod.collect(db_path=path, now=AT, client=source)
        assert source.calls == ["GGAL"] and receipt.read_bytes() == before


def test_one_step_rotation_finishes_interrupted_asset_before_changing_family(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [(f"R{i}", family, *GGAL[2:]) for i, family in enumerate(("ACCIONES", "BONOS", "ACCIONES"))]
    financial(path, keys)
    source = Source(keys)
    error = IOLRestError("IOL_GATEWAY_RATE_HOLD", failure_class="PACING_WAIT")
    error.daily_asset_pending = True
    source.errors["R0"] = error
    first = eod.collect(db_path=path, now=AT, client=source, periodic=True)
    assert first["batch_diagnostic"]["resume_stage"] == "BARS"
    assert first["batch_diagnostic"]["next_family"] == "BCBA|ACCIONES"
    source.errors.clear()
    resumed = eod.collect(db_path=path, now=AT, client=source, periodic=True, max_steps=1)
    assert source.calls == ["GGAL", "R0", "R0"]
    assert resumed["batch_diagnostic"]["retried"] == 1
    assert resumed["batch_diagnostic"]["next_family"] == "BCBA|BONOS"
    eod.collect(db_path=path, now=AT, client=source, periodic=True, max_steps=1)
    assert source.calls[-1] == "R1"


def test_legacy_deferral_is_not_a_never_requested_series_and_inventory_timeout_keeps_checkpoint(
        tmp_path, monkeypatch):
    import sqlite3
    import rc6_iol_eod_catalog as catalog

    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [(f"R{i}", "ACCIONES", *GGAL[2:]) for i in range(3)]
    financial(path, keys)
    source = Source(keys)
    source.errors["R1"] = IOLRestError("IOL_GATEWAY_RATE_HOLD")
    eod.collect(db_path=path, now=AT, client=source, periodic=True)
    receipt = eod.receipt_path(path)
    old = eod._read(receipt)
    old.pop("batch_diagnostic")
    old["catalog_progress"].pop("R1|BCBA")
    old.pop("receipt_sha256")
    old["receipt_sha256"] = eod.digest(old)
    eod._write(receipt, old)
    source.errors.clear()
    result = eod.collect(db_path=path, now=AT, client=source, periodic=True, max_steps=1)
    assert result["batch_diagnostic"]["retried"] + result["catalog_extension"]["deferred"] == 1
    with monkeypatch.context() as patch:
        def fail(*args):
            raise sqlite3.OperationalError("interrupted")
        patch.setattr(catalog, "_inventory", fail)
        failed = eod.collect(db_path=path, now=AT, client=source, periodic=True)
        assert failed["catalog_extension"]["state"] == "UNVERIFIED"
        before = list(source.calls)
        assert not eod.resume_references(path, lambda: AT + timedelta(seconds=15), client=source)
        assert source.calls == before
    source.at = AT + timedelta(seconds=30)
    eod.resume_references(path, lambda: source.at, client=source)
    result = eod.read_receipt(path, source.at)
    assert result["catalog_extension"]["state"] == "OBSERVED"
    assert result["catalog_extension"]["observed"] == result["catalog_extension"]["series"]
    assert Counter(source.calls) == Counter(["GGAL", "R0", "R1", "R1", "R2", "MERV"])


@pytest.mark.parametrize("invalidate", ["none", "expired", "bearer", "scope"])
def test_auto_slowdown_finishes_second_leg_only_for_same_short_lived_owner(
        tmp_path, tmp_path_factory, monkeypatch, invalidate):
    path = database(tmp_path, monkeypatch, (GGAL,))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=120) as (owner, rpc, wire, advance):
        collector, health = _scheduled_reference_clients(owner, rpc)
        wire.now = AT
        wire.responses["bars"] = {"symbol": "GGAL", "market": "BCBA", "currency": "ARS",
                                  "total_bars": 1, "bars": [native_daily_bar()]}
        governor = owner._rest.governor
        governor.adaptive = True
        health.call("authenticate", {})
        for _ in range(2):
            advance(61)
            governor.record_response(market_read=True, status="500", elapsed=.1, valid=False)
        assert governor.capacity_per_minute == 30
        first = eod.collect(db_path=path, now=wire.now, client=collector, periodic=True)
        batch = first["batch_diagnostic"]
        assert batch["rate_cause"] == "PACING_WAIT" and batch["resume_stage"] == "BARS"
        assert batch["wire_budget"]["rate_mode"] == "AUTO" and batch["wire_budget"]["reserved_exit"] == 2
        assert wire.calls == ["token", "GGAL"]
        elapsed = 121 if invalidate == "expired" else 15
        advance(elapsed)
        wire.now += timedelta(seconds=elapsed)
        if invalidate == "bearer":
            owner._rest.active["renew_at"] -= 1
        if invalidate == "scope":
            owner.note_scope_refresh_failed()
            owner.refresh_scope({"scanner": [GGAL], "exit_reader": [GGAL]}, reference_allowed=[GGAL])
        eod.resume_references(path, lambda: wire.now, client=collector)
        receipt = eod._read(eod.receipt_path(path))
        assert "OFFHOST_" not in json.dumps(receipt)
        if invalidate == "none":
            assert wire.calls == ["token", "GGAL", "bars"]
            row = receipt["entries"]["GGAL|BCBA"]
            assert row["capture"]["asset_observed_at"] == AT.isoformat()
            assert row["first_known_at"] == wire.now.isoformat()
            assert eod.read_receipt(path, wire.now)["coverage_state"] == "COMPLETE"
        else:
            assert wire.calls == ["token", "GGAL", "GGAL"]
            assert receipt["coverage_state"] == "PARTIAL"


def test_exit_reserve_never_funds_a_deferred_daily_read(tmp_path, tmp_path_factory, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=3) as (owner, rpc, wire, advance):
        collector, health = _scheduled_reference_clients(owner, rpc)
        register(rpc, "exit_reader")
        wire.now = AT.replace(hour=13)
        health.call("authenticate", {})
        advance(61)  # The previous OAuth start has left the rolling minute.
        result = eod.collect(db_path=path, now=wire.now, client=collector)
        batch = result["batch_diagnostic"]
        assert batch["rate_cause"] == "RESERVED_CAPACITY" and batch["http_status"] is None
        assert batch["wire_budget"]["available_non_exit"] == 0 and wire.calls == ["token"]
        for endpoint in ("asset", "depth"):
            rpc.market_read(endpoint, GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
            advance(20)
        assert wire.calls == ["token", "GGAL", "depth"]


def test_etf_clock_rechecks_only_previous_local_success_and_keeps_waits(tmp_path, monkeypatch):
    from rc6_iol_eod_catalog import Catalog

    path = database(tmp_path, monkeypatch, (GGAL,))
    keys = [(symbol, family, *GGAL[2:]) for symbol, family in (
        ("T1OLD", "ETFS"), ("T1HOLD", "ETFS"), ("OTHER", "ACCIONES"))]
    financial(path, keys)
    previous = {}
    for key in keys:
        legacy = eod.digest([str(AT.date()), [key]])
        remaining = (AT + timedelta(minutes=5)).isoformat()
        suffix = (["DEFERRED", remaining, None, None, "IOL_GATEWAY_RATE_HOLD"] if key[0] == "T1HOLD"
                  else ["OK", "1" * 64])
        previous[key[0] + "|BCBA"] = [legacy, *suffix]
    catalog = Catalog(path, AT, {}, {"catalog_progress": previous}, 16)
    assert catalog.state == "OBSERVED"
    assert "T1OLD|BCBA" in catalog.batch
    assert "T1HOLD|BCBA" not in catalog.batch and "OTHER|BCBA" not in catalog.batch
    assert catalog.progress["T1HOLD|BCBA"][1:] == previous["T1HOLD|BCBA"][1:]
    assert catalog.progress["OTHER|BCBA"] == previous["OTHER|BCBA"]

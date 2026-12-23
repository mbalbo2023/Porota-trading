"""Measured CLOSED-path redundant work: no new provider calls or freshness."""
from datetime import timedelta
import sqlite3
from types import MappingProxyType

import pytest

from iol_rest_readonly_rc6 import IOLRestError
import rc6_iol_daily_eod as eod
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_trade_stream import FrozenMarketCatalog, IOLTradeStreamPool
import rc6_reference_identity as refs
from tests.test_rc6_iol_daily_eod import AT, GGAL, AAPL, Client, database, position


@pytest.mark.parametrize("reason", ["old_release", "dry_run", "old_session", "bad_hash", "shared_pause"])
def test_idle_follower_never_scans_cohort_for_nonresumable_archive(tmp_path, monkeypatch, reason):
    path = database(tmp_path, monkeypatch, (GGAL,))
    source = Client()
    if reason == "shared_pause":
        source.error = IOLRestError("IOL_REST_HTTP_ERROR", status_code=429, retry_after=60)
    eod.collect(db_path=path, now=AT, periodic=reason != "dry_run", client=source)
    source.error = None
    if reason in ("old_release", "shared_pause"):
        monkeypatch.setenv("POROTA_BUILD_SHA", "b" * 40)
    if reason == "bad_hash":
        receipt = eod._read(eod.receipt_path(path))
        receipt["receipt_sha256"] = "0" * 64
        eod._write(eod.receipt_path(path), receipt)
    before, calls = eod.receipt_path(path).read_bytes(), list(source.calls)
    at = AT + timedelta(days=5) if reason == "old_session" else AT + timedelta(seconds=15)
    monkeypatch.setattr(eod, "_cohort", lambda *a: pytest.fail("no archive due: enumerated ledger"))
    assert not eod.resume_references(path, lambda: at, client=source)
    assert source.calls == calls
    assert eod.receipt_path(path).read_bytes() == before


def test_idle_early_gate_keeps_current_paper_safety(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    source = Client()
    eod.collect(db_path=path, now=AT, periodic=False, client=source)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    monkeypatch.setattr(eod, "_cohort", lambda *a: pytest.fail("safety failure must precede cohort"))
    with pytest.raises(ValueError, match="PAPER_SAFETY"):
        eod.resume_references(path, lambda: AT+timedelta(seconds=15), client=source)
    assert len(source.calls) == 1


@pytest.mark.parametrize("operated", [True, False])
def test_completed_archive_resumes_after_new_fixed_cohort(tmp_path, monkeypatch, operated):
    path = database(tmp_path, monkeypatch, (GGAL,))
    source = Client()
    first = eod.collect(db_path=path, now=AT, periodic=True, client=source)
    receipt_path = eod.receipt_path(path)
    before = receipt_path.read_bytes()
    at = AT + timedelta(seconds=15)
    # Rechecking a positive same-session receipt leaves it byte-for-byte intact.
    assert not eod.resume_references(path, lambda: at, client=source)
    assert receipt_path.read_bytes() == before and len(source.calls) == 1

    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                   (*AAPL, at.isoformat()))
        if operated:
            position(db, AAPL, number=99)
    source.at = at
    eod.resume_references(path, lambda: at, client=source)
    latest = eod.read_receipt(path, at)
    assert [call[1]["symbol"] for call in source.calls] == [GGAL[0], AAPL[0]]
    assert latest["fixed_cohort_sha256"] != first["fixed_cohort_sha256"]
    assert latest["required_native_series"] == 1 + operated
    # read_receipt verifies full payload and intentionally emits only summaries.
    entries = eod._read(receipt_path)["entries"]
    assert entries["GGAL|BCBA"]["first_known_at"] == AT.isoformat()
    assert entries["AAPL|BCBA"]["first_known_at"] == at.isoformat()
    assert latest["paper_entry_authority"] is False


def test_exact_frozen_transport_scope_reuse_keeps_auth_rank_and_revocation(monkeypatch):
    bearer = ["token-a"]
    pool = IOLTradeStreamPool(lambda: bearer[0], active=lambda: False)
    one, two = map(iol_trade_stream_key, (GGAL, AAPL))
    backing = {one: GGAL, two: AAPL}
    native = FrozenMarketCatalog(backing)
    backing.clear()
    assert set(native) == {one, two}
    with pytest.raises(AttributeError):
        native.__init__({})
    with pytest.raises(AttributeError):
        del native._values
    calls = []
    original = pool._wire_keys

    def witness(keys):
        if keys is native:
            calls.append(True)
        return original(keys)

    monkeypatch.setattr(pool, "_wire_keys", witness)
    pool.sync_market_catalog(native, opened=[one])
    assert pool._catalog == {one, two} and pool._opened == {one}
    generation = pool.depth_shadow._generation
    bearer[0] = "token-b"
    pool.sync_market_catalog(native, opened=[two], live_candidates=[one])
    assert calls == [True]
    assert pool._token == "token-b" and pool.depth_shadow._generation == generation + 1
    assert pool._opened == {two} and pool._live == {one}

    # Retirement or replacement of the exact catalog destroys the proof.
    pool.retire([one])
    pool.sync_market_catalog(native, opened=[two])
    assert calls == [True, True] and pool._catalog == {one, two}
    pool.sync_market_catalog(FrozenMarketCatalog({two: AAPL}))
    assert pool._catalog == {two} and one not in pool._live


def test_dynamic_mapping_proxy_is_never_trusted_as_copied_native_catalog():
    pool = IOLTradeStreamPool(lambda: "token")
    one, two = map(iol_trade_stream_key, (GGAL, AAPL))
    backing = {one: GGAL}
    proxy = MappingProxyType(backing)
    pool.sync_market_catalog(proxy)
    backing[two] = AAPL
    pool.sync_market_catalog(proxy)
    assert pool._catalog == {one, two}
    backing[("INVALID",)] = AAPL
    with pytest.raises(ValueError, match="INVALID_TRANSPORT_KEY"):
        pool.sync_market_catalog(proxy)


def test_alias_cache_uses_only_bounded_static_coordinates():
    refs._cached_daily_coordinates.cache_clear()
    first = refs._daily_key(("AAA", "OBL.NEG.", "BCBA", None, "CI"))
    second = refs._daily_key(("BBB", "OBL.NEG.", "BCBA", None, "CI"))
    assert first == ("AAA", "OBLIGACIONES", "BYMA", None, "INMEDIATA")
    assert second == ("BBB", *first[1:])
    assert refs._cached_daily_coordinates.cache_info().hits == 1
    assert refs._daily_key(("BBB", "OBL.NEG.", "BCBA", "ARS", None)) == (
        "BBB", "OBLIGACIONES", "BYMA", "ARS", None)
    assert refs._cached_daily_coordinates.cache_info().misses == 2
    before = refs._cached_daily_coordinates.cache_info()
    refs._daily_key(("BBB", "?" * 150, "BCBA", None, "CI"))
    assert refs._cached_daily_coordinates.cache_info() == before

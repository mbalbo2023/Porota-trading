"""Coverage hints cannot grant an entry or count a subscription before acknowledgement."""
from datetime import datetime, timedelta, timezone

import pytest

import rc6_iol_trade_stream as stream


def _catalog():
    # Exact, unambiguous transport mapping as supplied by the gateway.
    return {(f"{i:05}", "BCBA", "T1"): (f"{i:05}", family, "BYMA", "ARS",
             "INMEDIATA" if family == "OPCIONES" else "A-24HS")
            for i, family in enumerate(["CEDEARS"] * 1158 + ["ACCIONES"] * 121 +
                    ["BONOS"] * 31 + ["OBLIGACIONES"] * 22 + ["ETFS"] * 2 +
                    ["LETRAS"] * 38 + ["OPCIONES"] * 786 + ["BONOS"] * 6128)}


def _pool(monkeypatch):
    tick = [100.]
    monkeypatch.setattr(stream.time, "monotonic", lambda: tick[0])
    now = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
    catalog = _catalog()
    keys = list(catalog)
    live = frozenset(keys[:1334])
    pool = stream.IOLTradeStreamPool(lambda: "owner", clock=lambda: now + timedelta(seconds=tick[0]))
    pool.sync_market_catalog(catalog, opened=[keys[0]], live_candidates=live)
    pool._rotation_enabled = True
    return pool, tick, catalog, live


def test_exact_general_sweep_seeks_missing_families_without_promoting_or_starving_the_oldest(monkeypatch):
    pool, tick, catalog, live = _pool(monkeypatch)
    waiting = set(catalog) - set(pool._rotation) - set(pool._assigned)
    order = pool._waiting_order(waiting, general=True)
    for i, k in enumerate(order):
        pool._visited[k] = i
    pool._visited.update({k: 10000 for k in waiting if catalog[k][1] in ("LETRAS", "OPCIONES")})
    oldest = pool._waiting_order(waiting, general=True)[0]
    read = pool._discovery_slice(pool._waiting_order(waiting, general=True), 50)
    assert len(read) == len(set(read)) == 50
    assert oldest in read and set(read) <= waiting
    assert {"LETRAS", "OPCIONES"} <= {catalog[k][1] for k in read}
    assert pool._live == live and pool._live_seen == pool._rotation_seen == set()
    assert pool._discovery_slice(order, 1) == order[:1]


def test_spare_turns_need_fresh_full_live_ack_and_are_never_taken_from_open_or_retained(monkeypatch):
    pool, tick, catalog, live = _pool(monkeypatch)
    assert pool._spare_discovery(50) == 0
    pool._live_last_full = len(live)
    pool._live_last_seconds = 54
    assert pool._spare_discovery(50) == 0
    pool._live_started = tick[0]
    assert 0 < pool._spare_discovery(50) < 50
    tick[0] += stream.FRESH_SECONDS
    assert pool._spare_discovery(50) == 0
    pool._live_started = tick[0]
    pool._live_last_seconds = stream.FRESH_SECONDS
    assert pool._spare_discovery(50) == 0
    pool._live_last_seconds = 54
    pool._retained = set(pool._rotation)
    assert pool._spare_discovery(50) == 0
    pool._retained.clear()
    pool._live_last_full -= 1
    assert pool._spare_discovery(50) == 0


def test_pool_covers_more_than_one_general_slice_without_spending_live_continuity(monkeypatch):
    pool, tick, catalog, live = _pool(monkeypatch)
    opened, = pool._assigned
    original = pool._assigned[opened]
    extra = set()
    for _ in range(185):
        before = [s._keys() for s in pool._streams]
        for s in pool._streams:
            s._set_state("SUBSCRIBED", "owner", s._keys())
        pool._advance_rotation()
        after = [s._keys() for s in pool._streams]
        assert sum(x != y for x, y in zip(before, after)) <= 1
        assert len(set.union(*after)) == 600
        assert opened in after[original]
        assert pool._assigned == {opened: original}
        for i, batch in enumerate(after):
            if i != pool._rotating_slot:
                extra.update(batch - live)
        tick[0] += 1
    assert len(extra) > stream.MAX_TRADES
    stats = pool.coverage_metrics(include_keys=False)
    assert stats["live_sweeps_completed"] >= 2
    assert stats["live_last_full_acknowledged"] == len(live)
    assert 0 < stats["live_last_full_seconds"] <= stream.FRESH_SECONDS
    assert stats["rotating_last_full_acknowledged"] == 0
    assert pool._live == live


@pytest.mark.parametrize("incomplete", (True, False))
def test_unverified_mapping_preserves_fifo_and_never_makes_up_a_family(monkeypatch, incomplete):
    pool, tick, catalog, live = _pool(monkeypatch)
    keys = list(catalog)
    malformed = {k: ("X", "OPCIONES") for k in keys}
    pool.sync_market_catalog(malformed if incomplete else keys, opened=[keys[0]], live_candidates=live)
    assert pool._discovery_slice(keys, 10) == keys[:10]
    assert pool._spare_discovery(50) == 0

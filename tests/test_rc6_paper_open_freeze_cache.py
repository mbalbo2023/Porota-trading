"""Bound the PAPER-only immutable preopen cache without softening evidence."""
import gzip
import json
from datetime import timedelta

import pytest

from rc6_dynamic_universe.common import digest
from rc6_shadow_runtime import preopen_revision as revision
from rc6_shadow_runtime.persistence import EvidenceFiles
from rc6_shadow_runtime.worker import ShadowRuntime, _share_equal_frozen_rows, session_context
from tests.test_rc6_shadow_runtime_wiring import OPEN, PRE, make_store
from rc6_paper_selection_contract import READY, root


def test_paper_native_open_ticks_decode_once_but_retain_new_observation_cuts(
        tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", 'a'*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", 'b'*40)
    store, _ = make_store(tmp_path, count=4)
    worker = ShadowRuntime(store.path, evidence_root=root(store.path),
                           source_roots=[], paper_selection_owner=True)
    worker.tick(PRE, live_selection=True)
    decoded = []
    original = worker.files.read
    def observed(name, **kwargs):
        if name.startswith("preopen-") and kwargs.get("compact_preopen") and worker.files.path(name).exists():
            decoded.append(name)
        return original(name, **kwargs)
    monkeypatch.setattr(worker.files, "read", observed)
    first = worker.tick(OPEN+timedelta(seconds=1), live_selection=True)
    assert worker._paper_open_freeze_cache.value is not None
    second = worker.tick(OPEN+timedelta(seconds=31), live_selection=True)
    assert len(decoded) == 1
    assert first["status"] == second["status"] == READY
    assert first["as_of"] != second["as_of"]
    assert first["source_identity"] == second["source_identity"]
    assert first["selection_measurements"]["as_of"] == first["as_of"]
    assert second["selection_measurements"]["as_of"] == second["as_of"]
    for engine in first["engines"]:
        assert first["engines"][engine]["preopen_digest"] == second["engines"][engine]["preopen_digest"]
    assert second["entry_authority"] is False
    assert second["real_orders_sent"] == 0
    # The general SHADOW runtime does not share or retain this cache.
    other = ShadowRuntime(store.path, evidence_root=tmp_path/"shadow", source_roots=[])
    assert other._paper_open_freeze_cache is None


def _fixture(tmp_path):
    files = EvidenceFiles(tmp_path/"evidence")
    context = session_context(OPEN)
    source = "source"
    name = f'preopen-{context["session"]}-t10.json.gz'
    fp = {"session_open": context["opening"].isoformat(), "cutoff": context["cutoff"].isoformat(),
          "frozen_at": PRE.isoformat(), "knowledge_cutoff": PRE.isoformat(),
          "rows": [{"value": 1}]}
    payload = {"source_identity": source, "frozen": {
        engine: {"payload": fp.copy(), "digest": digest(fp)}
        for engine in ("SCALPING", "EQUITY_SPOT")}}
    with files:
        files.write(name, payload, immutable=True)
    cache = revision.OpenFreezeCache(_share_equal_frozen_rows)
    cache.bind((source, context["session"]))
    return files, context, source, name, cache


def test_mutation_and_source_identity_are_checked_even_on_cache_hit(tmp_path):
    files, context, source, name, cache = _fixture(tmp_path)
    with files:
        _, first = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                         iol=True, cache=cache)
        # Simulate mutation of a nested reference copied out of a previous cut.
        first["frozen"]["SCALPING"]["payload"]["rows"][0]["value"] = 99
        _, current = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                           iol=True, cache=cache)
        assert current["frozen"]["SCALPING"]["payload"]["rows"][0]["value"] == 1
        assert current is not first
        with pytest.raises(ValueError, match="SOURCE_IDENTITY_MISMATCH"):
            revision.read_existing(files, source_id="other", context=context, at=OPEN,
                                   iol=True, cache=cache)
        with pytest.raises(ValueError, match="INVALID_CLOCK"):
            revision.read_existing(files, source_id=source, context=context,
                                   at=PRE-timedelta(seconds=1), iol=True, cache=cache)
        cache.bind((source, "next"))
        assert cache.value is None


def test_disk_bytes_and_newest_revision_never_replaced_by_cached_cut(tmp_path):
    files, context, source, newest, cache = _fixture(tmp_path)
    oldest = newest.replace("-t10", "-t20")
    with files:
        payload = files.read(newest)
        files.write(oldest, payload, immutable=True)
        _, cached = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                          iol=True, cache=cache)
        files.path(newest).unlink()
        name, fallback = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                               iol=True, cache=cache)
        assert name == oldest and fallback is not cached
        files.write(newest, payload, immutable=True)
        assert revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                      iol=True, cache=cache)[0] == newest
        path = files.path(newest)
        original = files.read(newest)
        replacement = json.loads(json.dumps(original))
        for engine in replacement["frozen"].values():
            engine["payload"]["rows"][0]["value"] = 2
            engine["digest"] = digest(engine["payload"])
        path.unlink()
        files.write(newest, replacement, immutable=True)
        _, latest = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                          iol=True, cache=cache)
        assert latest["frozen"]["SCALPING"]["payload"]["rows"][0]["value"] == 2
        envelope = json.loads(gzip.decompress(path.read_bytes()))
        envelope["payload"]["source_identity"] = "tampered"
        # Same target, wrong digest: a cache hit must not return old authority.
        path.write_bytes(gzip.compress(json.dumps(envelope).encode()))
        with pytest.raises(ValueError, match="DIGEST_MISMATCH"):
            revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                   iol=True, cache=cache)


def test_cache_budget_and_lock_checked_without_losing_selection_input(tmp_path, monkeypatch):
    files, context, source, name, cache = _fixture(tmp_path)
    monkeypatch.setattr(revision, "_OPEN_CACHE_BYTES", 64)
    with pytest.raises(ValueError, match="LOCK_REQUIRED"):
        cache.read(files, name)
    with files:
        chosen, value = revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                              iol=True, cache=cache)
        assert chosen == name and value["source_identity"] == source
        assert cache.value is None
        def unexpected_check(_):
            raise AssertionError("same over-budget graph must not be sized again")
        monkeypatch.setattr(revision, "_cache_fits", unexpected_check)
        assert revision.read_existing(files, source_id=source, context=context, at=OPEN,
                                     iol=True, cache=cache)[1] == value
        with pytest.raises(ValueError, match="CACHE_OUTSIDE_OPEN"):
            revision.resolve(files, source_id=source, context=context, at=PRE, iol=True,
                             build=lambda _:None, cache=cache)


def test_equal_python_values_are_not_canonical_equal_rows():
    rows = [{"value": False, "zero": -0.0}]
    other = [{"value": 0, "zero": 0.0}]
    assert rows == other and digest(rows) != digest(other)
    value = {"frozen": {"SCALPING": {"payload":{"rows": rows}},
                        "EQUITY_SPOT": {"payload":{"rows": other}}}}
    before = digest(value)
    _share_equal_frozen_rows(value)
    assert digest(value) == before
    assert value["frozen"]["SCALPING"]["payload"]["rows"] is rows
    assert value["frozen"]["EQUITY_SPOT"]["payload"]["rows"] is other


def test_planner_hashes_exact_identity_once_and_keeps_previous_unchanged(monkeypatch):
    from rc6_dynamic_universe import orchestrator
    from tests.test_rc6_dynamic_orchestrator import catalog, capacity, frozen, plan, obs
    assets = catalog(12)
    previous = plan(assets)
    original = digest(previous)
    at = OPEN + timedelta(seconds=15)
    called = []
    def spy(value):
        if type(value) is tuple and len(value) == 5:
            called.append(value)
        return digest(value)
    monkeypatch.setattr(orchestrator, "digest", spy)
    current = plan(assets, at=at, previous=previous, observations=[obs(assets[0], at)],
                   cap=capacity(at), freeze=frozen(assets))
    assert digest(previous) == original
    assert len(called) == len(set(called)) == len(assets)
    assert current["checkpoint_reused"]
    assert current["real_orders_sent"] == 0

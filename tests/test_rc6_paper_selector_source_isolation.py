"""Native PAPER priority is independent of the rotating IOL audit cache."""
from datetime import timedelta
import json
import shutil

import pytest

from rc6_paper_selection_contract import root
from rc6_shadow_runtime import worker as runtime
from rc6_shadow_runtime.persistence import EvidenceFiles
from rc6_source_consolidation import SCHEMA
from rc6_dynamic_universe.sources import source_observations
from tests.test_rc6_shadow_runtime_wiring import make_store, quote, PRE, OPEN


def _public(at):
    return {"schema": SCHEMA, "decision_effect": "OBSERVE_ONLY",
            "real_money_authorized": False, "collected_at": at.isoformat(),
            "sources": [{"source": "BYMA", "status": "REACHABLE_STRUCTURED_DATA",
                         "records": [{"symbol": "S1", "family": "ACCIONES", "market": "BYMA",
                                      "currency": "ARS", "settlement": "A-24HS",
                                      "provider_observed_at": at.isoformat(),
                                      "bid": 98, "ask": 101}]}]}


def _audit(at):
    return {"source": "IOL_REST", "schema_version": 3, "symbols": [
        {"symbol": "S1", "asset_type": "ACCIONES", "market": "BCBA", "currency": "ARS",
         "term": "t1", "state": "READY", "captured_at": at.isoformat(),
         "quote": {"provider_observed_at": at.isoformat(), "bid": 99, "ask": 100,
                   "last": 100, "spread_pct": 1, "price_unit": "ARS"},
         "primary_comparison": {"state": "PRICE_DIVERGENCE", "contract_state": "BLOCKED"}}]}


def _write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def test_paper_exact_report_independent_of_audit_cache_and_keeps_native_public(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, assets = make_store(tmp_path, count=2)
    source = tmp_path / "market"; source.mkdir()
    audit = source / "iol_shadow_latest.json"
    family = source / "iol_family_reference_latest.json"
    configured = source / "custom-audit.json"
    public = source / "rc6_public_sources_latest.json"
    monkeypatch.setenv("POROTA_IOL_SHADOW_CACHE_PATH", str(configured))
    paper = root(store.path)
    producer = runtime.ShadowRuntime(store.path, evidence_root=paper,
                                     source_roots=[source], paper_selection_owner=True)
    analytics = runtime.ShadowRuntime(store.path, evidence_root=paper.parent / "dynamic-shadow",
                                      source_roots=[source], downstream_paper=True)
    assert set(producer.source_paths) == {"BYMA"}
    assert set(analytics.source_paths) == {"BYMA", "IOL_MCP", "IOL_FAMILY_REFERENCE"}
    assert {audit.resolve(), family.resolve(), configured.resolve()} <= producer.files.protected
    _write(public, _public(PRE))
    _write(audit, _audit(PRE)); _write(configured, _audit(PRE)); _write(family, {"native": True})
    assert producer._sources() == ({"BYMA": _public(PRE)}, [])
    assert source_observations(producer._sources()[0]["BYMA"], source="BYMA", as_of=PRE)["counts"]["useful"] == 1
    assert set(analytics._sources()[0]) == {"BYMA", "IOL_MCP", "IOL_FAMILY_REFERENCE"}
    # The read guard also rejects attempts to widen the selected map later.
    producer.source_paths["IOL_MCP"] = [configured]
    assert producer._sources(only={"IOL_MCP"}) == ({}, [])
    del producer.source_paths["IOL_MCP"]
    pre = producer.tick(PRE, live_selection=True)
    assert pre["status"] == "PAPER_SELECTION_OBSERVED"
    saved = tmp_path / "pre-copy"; shutil.copytree(paper, saved)
    cut = OPEN + timedelta(seconds=1)
    for asset in assets:
        store.add_quote(quote(asset, cut))
    _write(public, _public(cut))
    _write(configured, _audit(cut))
    usable = source_observations(_audit(cut), source="IOL_MCP", as_of=cut)
    assert usable["counts"]["useful"] == 1
    baseline = producer.tick(cut, live_selection=True)
    for poison in ("malformed", "absent", "changed"):
        shutil.rmtree(paper); shutil.copytree(saved, paper)
        if poison == "malformed":
            for path in (audit, family, configured): path.write_text("{bad json", encoding="utf-8")
        elif poison == "absent":
            for path in (audit, family, configured): path.unlink(missing_ok=True)
        else:
            bad = _audit(cut); bad["symbols"][0]["quote"]["ask"] = 150
            bad["symbols"][0]["primary_comparison"] = {"state": "MATCH"}
            altered = source_observations(bad, source="IOL_MCP", as_of=cut)
            assert altered["observations"][0]["fields"] != usable["observations"][0]["fields"]
            for path in (audit, family, configured): _write(path, bad)
        actual = runtime.ShadowRuntime(store.path, evidence_root=paper,
                                       source_roots=[source], paper_selection_owner=True).tick(cut, live_selection=True)
        assert actual == baseline, poison
        assert actual["entry_authority"] is False and actual["real_orders_sent"] == 0


def test_paper_public_raw_reader_rejects_audit_masquerade_or_file_alias(tmp_path):
    public = tmp_path / "rc6_public_sources_latest.json"
    audit = tmp_path / "iol_shadow_latest.json"
    _write(audit, _audit(OPEN))
    public.symlink_to(audit)
    with pytest.raises(OSError): runtime._paper_public_source_input(public)
    public.unlink()
    _write(public, _audit(OPEN))
    with pytest.raises(ValueError, match="ENVELOPE_UNVERIFIED"):
        runtime._paper_public_source_input(public)
    _write(public, _public(OPEN))
    assert runtime._paper_public_source_input(public) == _public(OPEN)
    linked = tmp_path / "hardlink"
    linked.hardlink_to(public)
    with pytest.raises(ValueError, match="FILE_UNVERIFIED"):
        runtime._paper_public_source_input(public)
    linked.unlink()


def test_paper_rejects_prior_shared_source_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, _ = make_store(tmp_path,count=1)
    paper = root(store.path)
    previous = runtime.ShadowRuntime(store.path,evidence_root=paper.parent/"dynamic-shadow",
                                     source_roots=[])
    actual = runtime.ShadowRuntime(store.path,evidence_root=paper,
                                   source_roots=[],paper_selection_owner=True)
    prior_report=previous.tick(PRE,live_selection=True)
    actual.tick(PRE,live_selection=True)
    with previous.files as files:
        checkpoint = files.read("live-selection-checkpoint.json.gz")
    assert checkpoint["runtime_configuration"] == prior_report["runtime_configuration"]
    with actual.files as files:
        current = files.read("live-selection-checkpoint.json.gz")
        assert current["runtime_configuration"] != checkpoint["runtime_configuration"]
        files.write("live-selection-checkpoint.json.gz",checkpoint)
    report = actual.tick(OPEN+timedelta(seconds=1), live_selection=True)
    assert report["checkpoint_reused"] is False
    with actual.files as files:
        fresh = files.read("live-selection-checkpoint.json.gz")
    assert fresh["runtime_configuration"] == current["runtime_configuration"]

"""Native PAPER priority is independent of the rotating IOL audit cache."""
from datetime import timedelta
import json
import shutil

import pytest

from rc6_paper_selection_contract import root
import rc6_paper_selector_core as runtime
from rc6_paper_evidence_files import EvidenceFiles
from rc6_source_consolidation import SCHEMA
from rc6_dynamic_universe.sources import source_observations
from tests.rc6_paper_selector_fixtures import make_store, quote, PRE, OPEN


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
    audit = source / "iol_observation_latest.json"
    family = source / "iol_family_reference_latest.json"
    configured = source / "custom-audit.json"
    public = source / "rc6_public_sources_latest.json"
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_CACHE_PATH", str(configured))
    paper = root(store.path)
    producer = runtime.PaperSelectionCore(store.path, evidence_root=paper,
                                     source_roots=[source])
    assert set(producer.source_paths) == {"BYMA"}
    assert {audit.resolve(), family.resolve(), configured.resolve()} <= producer.files.protected
    _write(public, _public(PRE))
    _write(audit, _audit(PRE)); _write(configured, _audit(PRE)); _write(family, {"native": True})
    assert producer._sources() == ({"BYMA": _public(PRE)}, [])
    assert source_observations(producer._sources()[0]["BYMA"], source="BYMA", as_of=PRE)["counts"]["useful"] == 1
    # The read guard also rejects attempts to widen the selected map later.
    producer.source_paths["IOL_MCP"] = [configured]
    assert producer._sources() == ({"BYMA": _public(PRE)}, [])
    del producer.source_paths["IOL_MCP"]
    pre = producer.tick(PRE)
    assert pre["status"] == "PAPER_SELECTION_OBSERVED"
    saved = tmp_path / "pre-copy"; shutil.copytree(paper, saved)
    cut = OPEN + timedelta(seconds=1)
    for asset in assets:
        store.add_quote(quote(asset, cut))
    _write(public, _public(cut))
    _write(configured, _audit(cut))
    usable = source_observations(_audit(cut), source="IOL_MCP", as_of=cut)
    assert usable["counts"]["useful"] == 1
    baseline = producer.tick(cut)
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
        actual = runtime.PaperSelectionCore(store.path, evidence_root=paper,
                                       source_roots=[source]).tick(cut)
        assert actual == baseline, poison
        assert actual["entry_authority"] is False and actual["real_orders_sent"] == 0


def test_paper_public_raw_reader_rejects_audit_masquerade_or_file_alias(tmp_path):
    public = tmp_path / "rc6_public_sources_latest.json"
    audit = tmp_path / "iol_observation_latest.json"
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
    actual = runtime.PaperSelectionCore(store.path,evidence_root=paper,source_roots=[])
    actual.tick(PRE)
    with actual.files as files:
        current = files.read("live-selection-checkpoint.json.gz")
        # An experimentally scoped historical checkpoint must never be reused.
        checkpoint = {**current, "runtime_configuration": "0" * 64}
        files.write("live-selection-checkpoint.json.gz",checkpoint)
    report = actual.tick(OPEN+timedelta(seconds=1))
    assert report["checkpoint_reused"] is False
    with actual.files as files:
        fresh = files.read("live-selection-checkpoint.json.gz")
    assert fresh["runtime_configuration"] == current["runtime_configuration"]


def test_retired_provider_receipts_cannot_change_native_paper_report(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, _ = make_store(tmp_path, count=2)
    paper = root(store.path)
    producer = runtime.PaperSelectionCore(store.path, source_roots=[])
    assert producer.tick(PRE)["status"] == "PAPER_SELECTION_OBSERVED"
    saved = tmp_path / "exact-pre"; shutil.copytree(paper, saved)
    cut = OPEN + timedelta(seconds=1)
    baseline = producer.tick(cut)
    # The historical rows must be preserved exactly, even if one cannot be
    # parsed by its obsolete decoder. They cannot affect planner telemetry.
    # Construct the actual historical format using its exact literal syntax.
    from be_paper_engine import SOURCE
    details = ("S0: PPI_INSTRUMENT_NOT_FOUND;shadow_identity=" +
               json.dumps(["S0","ACCIONES","BYMA","ARS","A-24HS"], separators=(",", ":")),
               "S1: PPI_HTTP_403;shadow_identity=malformed")
    with store.connect() as connection:
        connection.executemany("INSERT INTO paper_events(event_at,source,event_type,detail) VALUES(?,?,?,?)",
                               [(OPEN.isoformat(), SOURCE, "INTRADAY_SCALPING_ERROR", detail)
                                for detail in details])
        before = [tuple(row) for row in connection.execute("SELECT * FROM paper_events ORDER BY id")]
    shutil.rmtree(paper); shutil.copytree(saved, paper)
    actual = runtime.PaperSelectionCore(store.path, source_roots=[]).tick(cut)
    assert actual == baseline
    assert "native_ppi_errors" not in actual
    assert actual["entry_authority"] is False and actual["real_orders_sent"] == 0
    with store.connect() as connection:
        assert [tuple(row) for row in connection.execute("SELECT * FROM paper_events ORDER BY id")] == before


def test_checkpoint_from_obsolete_provider_error_policy_cannot_be_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, _ = make_store(tmp_path, count=1)
    producer = runtime.PaperSelectionCore(store.path, source_roots=[])
    producer.tick(PRE)
    from rc6_dynamic_universe.common import digest
    historical_runtime_configuration = digest({"version": runtime.VERSION, "row_limit": producer.row_limit,
        "provider_additional_requests": 0, "tick_seconds": 30,
        "policies": producer.policies, "history": str(producer.history_database),
        "sources": {k: list(map(str, v)) for k, v in producer.source_paths.items()},
        "source_policy": "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V1",
        "capacity": str(producer.capacity_path)})
    historical_checkpoint_configuration = digest({"runtime": historical_runtime_configuration,
        "capacity_policy": runtime.paper_capacity_no_promotion()["fingerprint"],
        "entry_signal_lab": "rc6.runtime-entry-signals.v1",
        "operational_funnel": "rc6.prospective-operational-funnel.v1"})
    with producer.files as files:
        checkpoint = files.read("live-selection-checkpoint.json.gz")
        assert checkpoint["runtime_configuration"] != historical_checkpoint_configuration
        files.write("live-selection-checkpoint.json.gz", {**checkpoint,
                    "runtime_configuration": historical_checkpoint_configuration})
    assert producer.tick(OPEN + timedelta(seconds=1))["checkpoint_reused"] is False

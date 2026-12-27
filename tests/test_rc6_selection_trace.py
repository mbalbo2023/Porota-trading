"""Complete, cut-bound diagnostics independent of the live selector's budget."""
from datetime import timedelta
import gzip
from types import SimpleNamespace
from time import monotonic

import pytest

from rc6_dynamic_universe.common import digest
import rc6_paper_selection_measurements as selection_measurements
import rc6_paper_selection_trace as trace
from rc6_paper_evidence_files import EvidenceFiles
from rc6_paper_selection_reader import read_paper_operational_selection as read_live_selection, STATE
from rc6_paper_selection_contract import FILE as LIVE_SELECTION_FILE, envelope, operational_report
from rc6_paper_selector_core import PaperSelectionCore, durable_report_view
from tests.rc6_paper_selector_fixtures import OPEN, PRE, make_store


SHA, TREE = "a" * 40, "b" * 40
ENGINES = ("EQUITY_SPOT", "SCALPING")


@pytest.fixture(autouse=True)
def release(monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)


def test_real_worker_after_commit_and_before_discard(tmp_path, monkeypatch):
    tmp_path.mkdir()
    store, _ = make_store(tmp_path, count=29)
    worker = PaperSelectionCore(store.path, source_roots=[])
    measured = selection_measurements.selection_measurements
    original = trace.publish
    captured = {}

    def record(report):
        captured.update({name: plan["telemetry"] for name, plan in report["engines"].items()})
        return measured(report)

    def check_commit(*args, **kwargs):
        live = read_live_selection(worker.root, as_of=OPEN)
        assert live["state"] == STATE
        captured["digest"] = live["pointer"]["generation_id"]
        return original(*args, **kwargs)

    monkeypatch.setattr(selection_measurements, "selection_measurements", record)
    monkeypatch.setattr(trace, "publish", check_commit)
    worker.tick(PRE)
    assert not (worker.root / trace.DIRECTORY).exists()
    live = worker.tick(OPEN)
    assert read_live_selection(worker.root, as_of=OPEN)["report"] == live
    assert digest(live) == captured["digest"]
    result = trace.read(worker.root, as_of=OPEN, selection_digest=captured["digest"])
    assert result["status"] == "VERIFICADO" and result["as_of"] == OPEN.isoformat()
    assert result["sha256"] == digest(EvidenceFiles(worker.root / trace.DIRECTORY).read(trace.FILE))
    for engine in ENGINES:
        rows = result["plans"][engine]
        assert len(rows) == 29 > len(live["selection_measurements"]["plans"][engine]["exclusion_examples"])
        assert [tuple(r["identity"]) for r in rows] == [tuple(r["identity"]) for r in captured[engine]]
        assert [r["rejection_reason"] for r in rows] == [r["rejection_reason"] for r in captured[engine]]
        assert all(r["first_reason"] == r["rejection_reason"][0] for r in rows)
    assert live["real_orders_sent"] == live["provider_requests"] == 0
    assert not (worker.root / "CURRENT.json").exists()

    # An optional diagnostic failure cannot replace a committed OPEN selection.
    def fail(*args, **kwargs):
        raise OSError("unavailable")
    monkeypatch.setattr(trace, "publish", fail)
    later = OPEN + timedelta(seconds=30)
    newer = worker.tick(later)
    assert read_live_selection(worker.root, as_of=later)["report"] == newer
    assert trace.read(worker.root, as_of=later)["status"] == "NO_VERIFICADO"


def _cut(n=28):
    keys = [(f"T{i//2}", "ACCIONES", "BYMA", "USD" if i % 2 else "ARS", "A-24HS")
            for i in range(n)]
    plans = {}
    for name in ENGINES:
        rows = []
        for i, key in enumerate(keys):
            reasons = [] if i == 2 else ["DISCOVERY_ONLY", "LOW_LIQUIDITY", "SOURCE_UNAVAILABLE"]
            if i == 0:
                reasons = ["WARMUP_INCOMPLETE"]
            capacity = None
            if name == "SCALPING" and i == n-1:
                reasons = ["LOW_ACTIVITY", "SCANNER_CAPACITY"]
                capacity = "SHARED_BUDGET_EXHAUSTED"
            rows.append(dict(identity=key, state="HOT" if i == 0 else "DISCOVERY",
                             exit_priority=i == 0, capacity_rejection=capacity, rejection_reason=reasons))
        plans[name] = dict(telemetry=rows, selected=keys[:2], opened_priority=keys[:1],
                           phase="OPEN", preopen_digest=digest(name), capacity={})
    report = dict(as_of=OPEN.isoformat(), status="OBSERVATION_PLAN_READY", phase="OPEN", mode="OBSERVE_ONLY",
                  engines=plans, source_database_effect="READ_ONLY", factual_execution="NOT_CALLED",
                  real_orders_sent=0, provider_requests=0, real_routes="NOT_CALLED")
    live = durable_report_view(report, catalog_ready_count=n)
    live["selection_measurements"] = selection_measurements.selection_measurements(report)
    live.update(status="PAPER_SELECTION_OBSERVED", mode="PRODUCTION_PAPER", schema="rc6.paper-operational-selection.report.v1",
                source_identity="c"*64, runtime_configuration="d"*64, session=OPEN.date().isoformat(),
                selection_authority="OBSERVATION_PRIORITY_ONLY", entry_authority=False, production_limits_modified=False)
    return report, live


def _live(files, live):
    files.write(LIVE_SELECTION_FILE, envelope(live,{"status":"RETENTION_UNAVAILABLE"},source_sha=SHA,source_tree=TREE))


def _publish(root, report, live, *, age=0, stop=None):
    with EvidenceFiles(root) as files:
        _live(files, live)
        trace.publish(files, report, live, digest(live), started=monotonic()-age, stop=stop)


@pytest.fixture
def tmp_path(tmp_path):
    return tmp_path / "paper-operational-selection"


@pytest.fixture
def archived(tmp_path):
    _publish(tmp_path, *_cut())
    return EvidenceFiles(tmp_path / trace.DIRECTORY)


def test_exact_order_exit_and_selected_are_independent_of_reasons(tmp_path, archived):
    value = trace.read(tmp_path, as_of=OPEN)
    assert value["status"] == "VERIFICADO"
    first, second, third = value["plans"]["EQUITY_SPOT"][:3]
    assert first["identity"][0] == second["identity"][0] and first["identity"] != second["identity"]
    assert first["selected"] and first["exit_priority"] and first["first_reason"] == "WARMUP_INCOMPLETE"
    assert second["selected"] and not second["exit_priority"]
    assert not third["selected"] and third["first_reason"] is None and third["rejection_reason"] == []
    other = value["plans"]["SCALPING"][-1]
    assert other["first_reason"] == "LOW_ACTIVITY"
    assert other["rejection_reason"] == ["LOW_ACTIVITY", "SCANNER_CAPACITY"]
    assert other["capacity_rejection"] == "SHARED_BUDGET_EXHAUSTED"
    assert value["plans"]["EQUITY_SPOT"][-1]["first_reason"] == "DISCOVERY_ONLY"


@pytest.mark.parametrize("kind", ["release", "tree", "clock", "digest", "preopen", "duplicate",
                                  "missing", "bad_id", "bool_id", "extra", "code", "counts", "sample", "order"])
def test_even_resealed_inconsistencies_are_not_evidence(tmp_path, archived, kind):
    payload = archived.read(trace.FILE)
    equity = payload["plans"]["EQUITY_SPOT"]
    if kind == "release":
        payload["source_sha"] = "f" * 40
    if kind == "tree":
        payload["source_tree"] = "f" * 40
    if kind == "clock":
        payload["as_of"] = PRE.isoformat()
    if kind == "digest":
        payload["selection_digest"] = "f" * 64
    if kind == "preopen":
        equity["preopen_digest"] = "f" * 64
    if kind == "duplicate":
        payload["identities"][-1] = payload["identities"][0]
    if kind == "missing":
        del payload["plans"]["SCALPING"]
    if kind == "bad_id":
        equity["ids"][-1] = -1
    if kind == "bool_id":
        equity["ids"][0] = False
    if kind == "extra":
        equity["secret"] = "not an index field"
    if kind == "code":
        equity["patterns"][0][2][0] = "<unsafe>"
    if kind == "counts":
        equity["ids"][-1] = equity["ids"][2]
    if kind == "sample":
        equity["ids"][1], equity["ids"][2] = equity["ids"][2], equity["ids"][1]
    if kind == "order":
        payload["identities"][4], payload["identities"][5] = payload["identities"][5], payload["identities"][4]
    with archived:
        archived.write(trace.FILE, payload)
    result = trace.read(tmp_path, as_of=OPEN)
    assert result["status"] == "NO_VERIFICADO" and result["reason"] and result["plans"] == {}


def test_current_clock_release_corruption_and_read_only(tmp_path, archived, monkeypatch):
    missing = tmp_path / "missing"
    assert trace.read(missing, as_of=OPEN)["status"] == "NO_VERIFICADO"
    assert not missing.exists()
    for seconds in (-1, 121):
        assert trace.read(tmp_path, as_of=OPEN+timedelta(seconds=seconds))["status"] == "NO_VERIFICADO"
    assert trace.read(tmp_path, as_of=OPEN, selection_digest="0"*64)["status"] == "NO_VERIFICADO"
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "f"*40)
    assert trace.read(tmp_path, as_of=OPEN)["status"] == "NO_VERIFICADO"
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    target = archived.path(trace.FILE)
    target.write_bytes(target.read_bytes()[:-4])
    assert trace.read(tmp_path, as_of=OPEN)["status"] == "NO_VERIFICADO"
    assert read_live_selection(tmp_path, as_of=OPEN)["state"] == STATE


@pytest.mark.parametrize("kind", ["late", "shutdown", "disk", "duplicate", "different", "partial", "unsafe",
                                  "exit", "scope", "duplicate_selected", "identity", "state_totals", "currency"])
def test_diagnostic_never_partially_certifies_or_changes_selector(tmp_path, monkeypatch, kind):
    report, live = _cut()
    rows = report["engines"]["SCALPING"]["telemetry"]
    if kind == "duplicate":
        rows[-1]["identity"] = rows[-2]["identity"]
    if kind == "different":
        rows[-1]["identity"] = ("NEW", *rows[-1]["identity"][1:])
    if kind == "partial":
        rows.pop()
    if kind == "unsafe":
        rows[-1]["rejection_reason"] = ["not a reason code"]
    if kind == "exit":
        rows[-1]["exit_priority"] = True
    if kind == "scope":
        live["selection_measurements"]["scope"] = "OTHER"
    if kind == "duplicate_selected":
        live["engines"]["SCALPING"]["selected"].append(rows[0]["identity"])
    if kind == "identity":
        for plan in report["engines"].values():
            plan["telemetry"][-1]["identity"] = ("UNKNOWN", *rows[-1]["identity"][1:])
    if kind == "state_totals":
        live["engines"]["SCALPING"]["warm_count"] = 5
    if kind == "currency":
        live["selection_measurements"]["by_currency"]["ARS"]["evaluated"] -= 1
    if kind == "disk":
        monkeypatch.setattr(trace, "disk_usage", lambda _: SimpleNamespace(free=0))
    _publish(tmp_path, report, live, age=29 if kind == "late" else 0, stop=lambda: kind == "shutdown")
    assert not (tmp_path / trace.DIRECTORY / trace.FILE).exists()
    assert read_live_selection(tmp_path, as_of=OPEN)["pointer"]["generation_id"] == digest(live)
    assert trace.read(tmp_path, as_of=OPEN)["status"] == "NO_VERIFICADO"


@pytest.mark.parametrize("failure", ["deadline", "bytes"])
def test_incomplete_write_does_not_evict_the_last_valid_file(tmp_path, archived, monkeypatch, failure):
    path = archived.path(trace.FILE)
    before = path.read_bytes()
    report, live = _cut(100)
    if failure == "deadline":
        encode = trace.canonical_ascii_chunks

        def slow_encode(payload):
            for chunk in encode(payload):
                monkeypatch.setattr(trace, "monotonic", lambda: monotonic()+30)
                yield chunk
        monkeypatch.setattr(trace, "canonical_ascii_chunks", slow_encode)
    else:
        monkeypatch.setattr(trace, "PAYLOAD_LIMIT", 4096)
    _publish(tmp_path, report, live)
    assert path.read_bytes() == before
    assert not list(path.parent.glob("*.tmp"))
    assert trace.read(tmp_path, as_of=OPEN)["status"] == "NO_VERIFICADO"
    assert read_live_selection(tmp_path, as_of=OPEN)["pointer"]["generation_id"] == digest(live)


def test_default_catalogue_ceiling_uses_one_roster_and_bounded_pattern_vectors(tmp_path):
    report, live = _cut(20000)
    _publish(tmp_path, report, live)
    data = trace.read(tmp_path, as_of=OPEN)
    assert all(len(data["plans"][name]) == 20000 for name in ENGINES)
    path = tmp_path / trace.DIRECTORY / trace.FILE
    assert len(gzip.decompress(path.read_bytes())) <= trace.PAYLOAD_LIMIT
    payload = EvidenceFiles(path.parent).read(trace.FILE)
    assert len(payload["identities"]) == 20000
    assert len(payload["plans"]["SCALPING"]["patterns"]) == 4


def test_measurement_kernel_matches_frozen_source_measurements():
    """Full frozen digests derived independently from 01393f96 and the V4 route contract.

    Only route policy metadata changes; counts, samples and all other fields
    remain exact. See RC6_323_IOL_ROUTING_POLICY_RCA_20261227.md for the
    historical-source parity witness, not a rebaseline of active output.
    """
    from copy import deepcopy
    from rc6_dynamic_universe import selection_measurement_contract as kernel

    # One computation; historical imports keep the same callable, and receipt
    # retention/trace remain independently owned by their original modules.
    assert kernel.selection_measurements is selection_measurements.selection_measurements
    assert kernel.DETAIL_ROWS == selection_measurements.DETAIL_ROWS
    assert kernel.FIELDS == selection_measurements.FIELDS
    assert kernel.SAMPLE_FIELDS == selection_measurements.SAMPLE_FIELDS
    assert kernel._sample is selection_measurements._sample
    report, live = _cut()
    assert digest(live["selection_measurements"]) == "30cc326cc40732332bde23a1d5698a3213bc87ef5e0489f0f322ab472d4882a2"

    row = report["engines"]["SCALPING"]["telemetry"][1]
    row.update(pipeline={"STRATEGY_ELIGIBLE": True, "TRADEABLE": True, "SIGNAL_READY": True},
               native_signal={"status": "OBSERVED_NATIVE_SIGNAL", "action": "BUY_CANDIDATE"},
               revisit_seconds=30, achieved_revisit_seconds=31, promoted_at=report["as_of"])
    row = report["engines"]["EQUITY_SPOT"]["telemetry"][2]
    row.update(state="WARM", pipeline={"STRATEGY_ELIGIBLE": True}, demoted_at=report["as_of"])
    missing = deepcopy(report)
    missing["engines"].pop("SCALPING")
    empty = {"as_of": report["as_of"], "engines": {}}
    for item, expected, missing_plans in (
        (report, "30f184dac907fd6067728688e3f245db7edd11a9c7ad052ce824a3c9594c2bec", []),
        (missing, "35507421293c535e42ac3114c75f14e1d72b8779e1f5c37dd877343ee4d57557", ["SCALPING"]),
        (empty, "168d9edd276b859d3acf81ed507cc72472d7e2d40651fbc5aa8727e75acbf153", ["EQUITY_SPOT", "SCALPING"]),
    ):
        before = deepcopy(item)
        result = kernel.selection_measurements(item)
        assert digest(result) == expected
        assert result["missing_plans"] == missing_plans
        assert result["entry_authority"] is False
        for family in result["families"]:
            assert family["policy_version"] == "RC6_FAMILY_OBSERVATION_POLICY_V4"
            assert family["source_authority"] == "IOL_REST_EXACT_IDENTITY_REQUIRED; EXACT_IDENTITY_COMPLEMENTS_WITH_PROVENANCE"
            assert family["entry_authority"] is False
        equity = [family for family in result["families"]
                  if family["family"] in {"ACCIONES", "CEDEARS", "ETFS"}]
        assert len(equity) == 3
        for family in equity:
            assert family["status"] == family["strategy_status"] == "OBSERVE_ONLY"
            assert family["deep_analysis_eligibility"] == "OBSERVATION_TRADEABILITY_CAPACITY_GATED"
            assert family["entry_authority"] is False
        assert item == before


def test_historical_v3_receipt_is_not_relabelled_or_promoted(tmp_path, monkeypatch):
    """A synthetic historical receipt preserves its old metadata and release binding."""
    import json

    _, live = _cut()
    for family in live["selection_measurements"]["families"]:
        family.pop("policy_version")
        family["source_authority"] = "PPI_PRIMARY_IDENTITY_CONTRACT; EXACT_IDENTITY_COMPLEMENTS_WITH_PROVENANCE"
    assert digest(live["selection_measurements"]) == "ee61d959f400acb424eae9a78c4061e76117897e3e484d1563297afaf38a4ea8"
    root = tmp_path
    root.mkdir()
    old_sha, old_tree = "1" * 40, "2" * 40
    with EvidenceFiles(root) as files:
        files.write(LIVE_SELECTION_FILE, envelope(live, {"status": "RETENTION_UNAVAILABLE"},
                                                 source_sha=old_sha, source_tree=old_tree))
    path = root / LIVE_SELECTION_FILE
    before = path.read_bytes()
    monkeypatch.setenv("POROTA_BUILD_SHA", old_sha)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", old_tree)
    result = read_live_selection(root, as_of=OPEN)
    assert result["state"] == STATE
    assert result["report"] == json.loads(json.dumps(live))
    assert result["pointer"]["generation_id"] == digest(live)
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    result = read_live_selection(root, as_of=OPEN)
    assert result["state"] == "NO_VERIFICADO"
    assert result["reason"] == "PAPER_SELECTION_RELEASE_MISMATCH"
    assert not result["report"]
    assert path.read_bytes() == before

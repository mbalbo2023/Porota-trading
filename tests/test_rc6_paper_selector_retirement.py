"""Permanent native PAPER regressions following retirement of experimental execution."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sys
from pathlib import Path

import pytest

from be_paper_engine import PaperStore, Quote, D, _decision_evidence_payload
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema
from rc6_dynamic_universe.common import digest, identity
from rc6_dynamic_universe.iol_capacity import cycle_evidence
from rc6_paper_selection_contract import FILE, root, ledger_source_identity
from rc6_paper_selection_reader import read_paper_operational_selection, STATE
from rc6_paper_selector_core import PaperSelectionCore, _paper_public_source_input
from rc6_paper_evidence_files import EvidenceFiles

OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)
PRE = OPEN - timedelta(minutes=10)
SHA = "a" * 40
TREE = "b" * 40

# Recorded from the prior native selector at 6ff3a79f over exactly this
# dataset shape and cut schedule. Only inode-dependent source_identity and
# intentionally retired diagnostic fields are excluded; no math is excluded.
GOLDEN = (
    "65d7b0fe6af8e5497cfea8fab84870ce1c03fe97906b983672e3d0b530326a3c",
    "2caf165f32f8a8c7a393886129164efaec661b978ffb6de9f1a9be09063e6e16",
    "9ae2d8e5bd4fce36db1938d4c000eb927d0af67a5443c410b72d0987ca597f98",
    "925300ad2e41a374faba88e77f80cd784e11b385705fe0ed61b117dcffb49dec",
    "6ff7fc2d64316b8b87526a43496f40a7caaf919306301d08f18eb3f9a636cade",
)


# Derived by independently transforming the 5 historical objects from
# a5476b851 (routing 16ce634/98fbfeb and source policy 62d5072), not by
# recording the current producer. The original GOLDEN above remains enforced.
GOLDEN_CURRENT = (
    "7a13f32fa0e12b7fd93046db7060fac38d4e7123f3ee4863afdc18d44d678edf",
    "25cbe26e15d0b17e7bc2a2de6a8eb2e63a84b70b97ff5a5066838848d7b07829",
    "56a2a24fa9bb61af05ddfede22ea38b5395d37f7f29d1514ee062fc4dc2c26ce",
    "d3c7ab0b3219d6b0bb3636aad46d92f96af2b26b1ef9aa4521551a87d6c3eb92",
    "3d76ba55a4bc31c2b3ae6395daa86251a9632cb6f670bfc24c5e8e531700cde2",
)

def setup_store(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    store = PaperStore(str(tmp_path / "paper.db"))
    _support_schema(store)
    init_schema(store)
    assets = [dict(ticker=f"S{n}", instrument_type="ACCIONES", market="BYMA", currency="ARS",
                   settlement="A-24HS", status="AVAILABLE", capability="READY_PAPER_SPOT")
              for n in range(4)]
    with store.connect() as c:
        for a in assets:
            c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (*identity(a), "FIXTURE", "fixture", PRE.isoformat(), "test", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
    for index in range(4):
        at = OPEN + timedelta(seconds=30*index+1)
        clock = at.isoformat()
        metrics = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
                   "session_generation": "a"*64, "wire_attempts": 12*index, "rate_limited_attempts": 0}
        budget = {"calls_per_minute": 40, "scanner_batch_limit": 5, "scanner_calls_per_instrument": 3,
                  "planned_exit_calls": 2, "batches_per_minute": 2}
        pairs = [[identity(a), clock, clock, clock, "a"*64] for a in assets]
        receipt = cycle_evidence(metrics, pairs, budget, complete=True)
        with store.connect() as c:
            c.execute("""INSERT INTO universe_cycle_metrics
                (started_at,finished_at,eligible_total,selected_count,successful_count,failed_count,
                 duration_seconds,cursor_before,cursor_after,recommended_limit,detail)
                 VALUES (?,?,4,4,4,0,0,0,0,5,?)""", (clock, clock, json.dumps({"iol_capacity_cycle": receipt})))
        for a in assets:
            store.add_quote(Quote(a["ticker"], a["instrument_type"], a["settlement"], D(100+index),
                                  D(100+index), D(100+index)+D(".2"), D(1000), D(1000), clock,
                                  currency="ARS", market="BYMA", metadata_source="IOL_REST",
                                  book_at=clock, trade_at=clock, last_kind="TRADE"))
    return store


def _project(cut):
    result = {k: cut[k] for k in ("as_of", "status", "runtime_configuration", "checkpoint_reused",
              "preopen_file", "input_quality", "selection_measurements", "engines", "real_orders_sent", "entry_authority")}
    # Never conceal a new result under an obsolete diagnostic name.
    assert not any(k in cut for k in ("entry_signal_lab", "economic_exit_lab", "operational_funnel", "family_execution"))
    for plan in result["engines"].values():
        for row in plan["telemetry"]:
            assert not any(k in row for k in ("signal_shadow", "economics_shadow", "risk_shadow"))
            row.pop("economics_result", None)
            row.pop("factual_execution", None)
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _strict_golden_digest(value):
    # Independent canonical encoder, not the selector or compact codec.
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        allow_nan=False, default=str).encode()).hexdigest()


def _golden_runtime_configuration(core, cut, source_policy):
    runtime = _strict_golden_digest({"version": "WS-CLOSE-PROGRAMMING-05-RUNTIME-v2",
        "row_limit": core.row_limit, "provider_additional_requests": 0, "tick_seconds": 30,
        "policies": core.policies, "history": str(core.history_database),
        "sources": {key: list(map(str, paths)) for key, paths in core.source_paths.items()},
        "source_policy": source_policy, "capacity": str(core.capacity_path)})
    checkpoint = _strict_golden_digest({"runtime": runtime,
        "capacity_policy": cut["capacity_policy"]["fingerprint"],
        "entry_signal_lab": "rc6.runtime-entry-signals.v1",
        "operational_funnel": "rc6.prospective-operational-funnel.v1"})
    return runtime, checkpoint


def _historical_golden_projection(core, cut, frozen):
    """Invert only reviewed label/version transitions, for the test's old digest.

    Never serialize or publish this historical copy. All other fields, including
    every score, count, clock, capacity, identity and gate, must match the old
    frozen GOLDEN; the current values and digests are independently checked.
    """
    current_runtime, current_checkpoint = _golden_runtime_configuration(
        core, cut, "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V2")
    assert core.configuration == current_runtime
    assert cut["runtime_configuration"] == current_checkpoint
    old = deepcopy(cut)
    old["runtime_configuration"] = _golden_runtime_configuration(
        core, cut, "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V1")[1]
    assert set(frozen) == set(cut["engines"]) == {"EQUITY_SPOT", "SCALPING"}
    for engine, envelope in frozen.items():
        payload = deepcopy(envelope["payload"])
        config = payload["config"]
        assert payload["version"] == config["hypothesis_version"] == "WS-PERF-03-TRADEABILITY-v3"
        assert payload["mode"] == "OBSERVE_ONLY" and config["evaluation"] == "OBSERVATION/OOS"
        assert payload["config_fingerprint"] == _strict_golden_digest(config)
        assert envelope["digest"] == _strict_golden_digest(payload) == cut["engines"][engine]["preopen_digest"]
        payload.update(version="WS-PERF-03-TRADEABILITY-v2", mode="SHADOW")
        config.update(hypothesis_version="WS-PERF-03-TRADEABILITY-v2", evaluation="SHADOW/OOS")
        payload["config_fingerprint"] = _strict_golden_digest(config)
        old["engines"][engine]["preopen_digest"] = _strict_golden_digest(payload)
    for family in old["selection_measurements"]["families"]:
        assert family.pop("policy_version") == "RC6_FAMILY_OBSERVATION_POLICY_V4"
        assert family["source_authority"] == "IOL_REST_EXACT_IDENTITY_REQUIRED; EXACT_IDENTITY_COMPLEMENTS_WITH_PROVENANCE"
        family["source_authority"] = "PPI_PRIMARY_IDENTITY_CONTRACT; EXACT_IDENTITY_COMPLEMENTS_WITH_PROVENANCE"
        if family["family"] in {"ACCIONES", "CEDEARS", "ETFS"}:
            assert family["status"] == family["strategy_status"] == "OBSERVE_ONLY"
            assert family["deep_analysis_eligibility"] == "OBSERVATION_TRADEABILITY_CAPACITY_GATED"
            family.update(status="SHADOW", strategy_status="SHADOW",
                          deep_analysis_eligibility="SHADOW_TRADEABILITY_CAPACITY_GATED")
    return old


def test_real_native_selector_golden_without_retired_runtime(tmp_path, monkeypatch):
    store = setup_store(tmp_path, monkeypatch)
    dest = root(store.path)
    core = PaperSelectionCore(store.path, source_roots=[])
    for at, previous, expected_current in zip((PRE, *(OPEN+timedelta(seconds=30*i+1) for i in range(4))), GOLDEN, GOLDEN_CURRENT):
        cut = core.tick(at)
        # Publication must be digest-valid before projection mutates only local output.
        persisted = EvidenceFiles(dest, payload_limit=4*1024**2).read(FILE)
        assert persisted["sha256"] == digest(cut)
        assert cut["source_identity"] == ledger_source_identity(store.path)
        assert cut["real_orders_sent"] == 0 and cut["entry_authority"] is False
        if at >= OPEN:
            current = read_paper_operational_selection(dest, as_of=at, expected_source_identity=cut["source_identity"])
            assert current["state"] == STATE and current["pointer"]["generation_id"] == persisted["sha256"]
        frozen = core.files.read(cut["preopen_file"])["frozen"]
        assert _project(_historical_golden_projection(core, cut, frozen)) == previous
        assert _project(deepcopy(cut)) == expected_current
    assert not (dest.parent / "dynamic-shadow").exists()
    assert not (dest / "computed-report.json.gz").exists()


def test_golden_transition_checks_policy_and_preserves_mathematical_changes(tmp_path, monkeypatch):
    store = setup_store(tmp_path, monkeypatch)
    core = PaperSelectionCore(store.path, source_roots=[])
    cut = core.tick(PRE)
    frozen = core.files.read(cut["preopen_file"])["frozen"]
    assert _project(_historical_golden_projection(core, cut, frozen)) == GOLDEN[0]
    bad = deepcopy(cut)
    bad["runtime_configuration"] = "0" * 64
    with pytest.raises(AssertionError):
        _historical_golden_projection(core, bad, frozen)
    bad = deepcopy(cut)
    bad["selection_measurements"]["families"][0]["source_authority"] = "WRONG_PROVIDER"
    with pytest.raises(AssertionError):
        _historical_golden_projection(core, bad, frozen)
    bad = deepcopy(cut)
    bad["selection_measurements"]["families"][0]["eligible"] += 1
    assert _project(_historical_golden_projection(core, bad, frozen)) != GOLDEN[0]
    # An internally re-sealed change of a numeric preopen hypothesis must
    # still fail the old parity digest, not be hidden by version translation.
    bad, altered = deepcopy(cut), deepcopy(frozen)
    for engine, envelope in altered.items():
        payload = envelope["payload"]
        payload["config"]["max_spread_bps"] += 1
        payload["config_fingerprint"] = _strict_golden_digest(payload["config"])
        envelope["digest"] = _strict_golden_digest(payload)
        bad["engines"][engine]["preopen_digest"] = envelope["digest"]
    assert _project(_historical_golden_projection(core, bad, altered)) != GOLDEN[0]


def test_selector_safe_dataset_and_legacy_source_alias_blocked(tmp_path, monkeypatch):
    store = setup_store(tmp_path, monkeypatch)
    dest = root(store.path)
    retired = dest.parent / "dynamic-shadow"
    with pytest.raises(ValueError, match="PAPER_SELECTOR_DIRECTORY_OR_PROVIDER_INVALID"):
        PaperSelectionCore(store.path, evidence_root=retired, source_roots=[])
    with pytest.raises(ValueError, match="PAPER_SELECTION_RETIRED_ANALYTICS_SOURCE_FORBIDDEN"):
        PaperSelectionCore(store.path, source_roots=[retired])
    core = PaperSelectionCore(store.path, source_roots=[])
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="PAPER_SELECTION_LEDGER_SAFETY_INVALID"):
        core.tick(PRE)
    assert not (dest / FILE).exists()
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=0")
        db.execute("UPDATE paper_workspace SET dataset_id='bad'")
    with pytest.raises(ValueError, match="PAPER_V17_UNVERIFIED_DATABASE"):
        core.tick(PRE)
    assert not (dest / FILE).exists()


def test_source_only_public_capture_and_legacy_input_not_read(tmp_path, monkeypatch):
    store = setup_store(tmp_path, monkeypatch)
    source = tmp_path / "market"; source.mkdir()
    stale = source / "iol_observation_latest.json"; stale.write_text("{not JSON")
    family = source / "iol_family_reference_latest.json"; family.write_text("not JSON")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_CACHE_PATH", str(stale))
    core = PaperSelectionCore(store.path, source_roots=[source])
    assert {stale.resolve(), family.resolve()} <= core.files.protected
    assert core._sources() == ({}, [])
    public = source / "rc6_public_sources_latest.json"
    public.symlink_to(stale)
    with pytest.raises(OSError): _paper_public_source_input(public)
    public.unlink()
    public.write_text('{"schema":"wrong"}')
    with pytest.raises(ValueError, match="ENVELOPE_UNVERIFIED"): _paper_public_source_input(public)
    assert core._sources() == ({}, [{"source": "BYMA", "reason": "SOURCE_UNAVAILABLE_OR_INVALID"}])


def test_factual_evidence_does_not_load_audit_cache_and_retains_cf_capture(monkeypatch):
    import builtins
    from rc6_deferred_profile_capture_contract import defer_at_decision
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name.startswith(("iol_shadow_decision_input_rc6", "historical_candle_shadow_rc6", "rc6_shadow_runtime")):
            pytest.fail("retired producer imported")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    quote = Quote("GGAL", "ACCIONES", "A-24HS", D(100), D(99), D(101), D(1000), D(1000),
                  OPEN.isoformat(), currency="ARS", market="BYMA", metadata_source="IOL_REST")
    payload = _decision_evidence_payload(quote, "DECISION", "NOT_CANDIDATE", "NOT_USED", "NOT_EVALUATED",
                                         "HOLD", "test", None, {}, action="HOLD", score=D(0))
    assert payload["decision"]["action"] == "HOLD"
    assert payload["quote_used"]["symbol"] == "GGAL"
    assert "iol" not in payload["inputs_used"]
    assert payload["runtime"]["real_money_authorized"] is False
    assert callable(defer_at_decision)


def test_native_json_codec_matches_stdlib_and_bounds():
    from rc6_json_codec import (FrozenJSONDict, canonical_ascii_chunks, streamed_digest,
                                _small_json_tree, _small_json_tree_python, _native_json_bound)
    values = ({"x": "雪\n", "-": -0.0}, [{"a": "x"*70000} for _ in range(2)],
              FrozenJSONDict({"status": "MISSING", "value": None}))
    for value in values:
        expected = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False).encode()
        chunks = tuple(canonical_ascii_chunks(value))
        assert b"".join(chunks) == expected
        assert max(map(len, chunks)) <= 65536
        assert streamed_digest(value) == hashlib.sha256(expected).hexdigest()
        assert _small_json_tree(value) == _small_json_tree_python(value)
        if _native_json_bound is not None:
            assert _native_json_bound.is_small(value, FrozenJSONDict, 65536, 4096) == _small_json_tree_python(value)
    with pytest.raises(TypeError): values[-1]["value"] = 1


def test_native_debt_asset_capture_preserves_rotation_without_extra_book():
    from rc6_iol_debt_asset_capture import collect_native_debt_asset
    from rc6_fixed_income_paper_contract import _market
    rows = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), w["identity"]))
            for w in _market()["instruments"].values()]
    expected = sorted({r["ticker"] for r in rows if r["market"] == "BYMA" and r["currency"] == "ARS"
                       and r["settlement"] == "A-24HS"})
    assert expected
    class Reader:
        calls = []
        def call(self, method, args):
            self.calls.append((method,args))
            assert method == "get_asset_info", "non-factual experimental provider read"
            row = next(r for r in rows if r["ticker"] == args["symbol"])
            return {"symbol": row["ticker"], "market": "BCBA", "currency": row["currency"],
                    "type": row["instrument_type"], "units_per_lot": 100}
    reader = Reader(); rotation={}
    now = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
    for symbol in expected:
        assert collect_native_debt_asset(reader, rows, {}, rotation, now) == "NATIVE_ASSET_IDENTITY_OBSERVED"
        assert reader.calls[-1] == ("get_asset_info", {"symbol":symbol,"market":"BCBA"})
    assert rotation["debt_book"] == 0
    assert len(reader.calls) == len(expected)


def test_factual_dated_asset_pins_and_native_repo_tariff():
    from rc6_fixed_income_paper_contract import _market, _coverage, SUPPLEMENTS
    from rc6_fixed_income_paper_issuer import single_payment, _registry
    from rc6_fund_nav_history import ARCHIVE_FILE, ARCHIVE_SHA256, TERMS_FILE, TERMS_SHA256, IOL_REDEMPTION_FILE, IOL_REDEMPTION_SHA256
    from rc6_iol_repo_costs import iol_repo_fees
    assert _market()["instruments"] and _coverage()
    assert all(_coverage(path, sha) for path, sha in SUPPLEMENTS)
    assert _registry()
    for path, sha in ((ARCHIVE_FILE, ARCHIVE_SHA256), (TERMS_FILE, TERMS_SHA256), (IOL_REDEMPTION_FILE, IOL_REDEMPTION_SHA256)):
        assert "reference_data/financial" in path.as_posix()
        actual = digest(json.loads(path.read_bytes())) if path == ARCHIVE_FILE else hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual == sha
    at = datetime(2026,12,16,15,tzinfo=timezone.utc)
    assert single_payment(("S26F7","LETRAS","BYMA","ARS","A-24HS"),at)["final_per_vn"] > D(1)
    fee, proof = iol_repo_fees("ARS", "PESOS7", D(100000), D(30), 7)
    assert fee > 0 and proof["cost_model"] == "IOL_PUBLIC_COLOCADORA_CEILING_V1"
    with pytest.raises(ValueError): iol_repo_fees("ARS", "DOLAR7", D(100000), D(30), 7)



def test_native_selector_does_not_load_retired_capacity_promotion(monkeypatch):
    import builtins
    from rc6_paper_selector_core import paper_capacity_no_promotion

    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name == "rc6_dynamic_universe.promotion":
            raise AssertionError("retired capacity controller invoked")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    state = paper_capacity_no_promotion()
    assert state["mode"] == "OFF"
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["production_limits_modified"] is False
    assert state["real_orders_sent"] == 0
    assert state["real_routes"] == "NOT_CALLED"
    assert paper_capacity_no_promotion()["fingerprint"] == state["fingerprint"]

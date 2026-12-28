"""Missing native evidence shares storage only after source validation."""
import copy
from datetime import datetime, timedelta, timezone
import json

import pytest

from be_paper_engine import PaperStore
from bw_daily_risk import init_schema as init_risk
from cf_intraday_scalping import init_schema as init_scalping
from rc6_dynamic_universe.common import digest
from rc6_json_codec import FrozenJSONDict, _canonical_chunks, _small_json_tree, _small_json_tree_python
from rc6_paper_selection_native_evidence import enrich_pipeline


PRE = datetime(2026, 10, 5, 13, 20, tzinfo=timezone.utc)


def plan(*, ready=False):
    return {"engines": {engine: {"telemetry": [
        {"identity": [f"S{i}", "ACCIONES", "BYMA", "ARS", "A-24HS"],
         "pipeline": {"SIGNAL_READY": ready}, "entry_authority": False} for i in range(4)]}
        for engine in ("EQUITY_SPOT", "SCALPING")}}


def store_for(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    init_risk(store)
    init_scalping(store)
    return store


def test_native_missing_defaults_exact_immutable_and_scoped_to_one_pass(tmp_path):
    store = store_for(tmp_path)
    report = plan()
    public = enrich_pipeline(store.path, copy.deepcopy(report), as_of=PRE)
    compact = enrich_pipeline(store.path, copy.deepcopy(report), as_of=PRE, compact_missing=True)
    later = enrich_pipeline(store.path, copy.deepcopy(report), as_of=PRE, compact_missing=True)
    assert digest(public) == digest(compact) == digest(later)
    rows = [r for p in compact["engines"].values() for r in p["telemetry"]]
    others = [r for p in later["engines"].values() for r in p["telemetry"]]
    for key in ("native_signal", "native_risk"):
        assert len({id(r[key]) for r in rows}) == 1 and rows[0][key] is not others[0][key]
        with pytest.raises(TypeError): rows[0][key]["status"] = "READY"
        assert _small_json_tree(rows[0][key]) == _small_json_tree_python(rows[0][key])
    assert all(r["factual_execution"] == "NOT_CALLED" and not r["entry_authority"] for r in rows)
    first = next(iter(public["engines"].values()))["telemetry"]
    first[0]["native_signal"]["status"] = "isolated-test-value"
    assert first[1]["native_signal"]["status"] == "NOT_READY"
    # The canonical encoder must see actual values even if a private mutation
    # bypasses normal immutability. Encoding hints never become authority.
    shared = rows[0]["native_signal"]
    dict.__setitem__(shared, "status", "BYPASS_MUST_STILL_ENCODE")
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert b"".join(_canonical_chunks(encoder, shared)) == encoder.encode(shared).encode()


@pytest.mark.parametrize("offset", [0, -121, 1])
def test_native_source_rows_are_never_replaced_by_cached_absence(tmp_path, offset):
    store = store_for(tmp_path)
    observed = (PRE + timedelta(seconds=offset)).isoformat()
    with store.connect() as db:
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,
            settlement,action,score,points,reason,economics_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (observed, "S0", "ACCIONES", "BYMA", "ARS", "A-24HS", "HOLD", "0.8", 17, "TEST", "{}"))
        db.execute("""INSERT INTO paper_daily_risk(day,currency,limit_pct,state,evaluated_at,detail)
            VALUES(?,?,?,?,?,?)""", (PRE.date().isoformat(), "ARS", "2", "LATCHED", observed, "{}"))
    public = enrich_pipeline(store.path, plan(ready=True), as_of=PRE)
    compact = enrich_pipeline(store.path, plan(ready=True), as_of=PRE, compact_missing=True)
    assert digest(public) == digest(compact)
    rows = compact["engines"]["SCALPING"]["telemetry"]
    assert rows[0]["native_signal"]["status"] == ("OBSERVED_NATIVE_SIGNAL" if offset == 0 else "NO_VERIFICADO")
    assert rows[1]["native_signal"]["status"] == "NO_VERIFICADO"
    assert rows[0]["native_risk"]["status"] == ("OBSERVED_NATIVE_RISK" if offset == 0 else "NO_VERIFICADO")
    assert all(not row["entry_authority"] and row["factual_execution"] == "NOT_CALLED" for row in rows)


def test_nested_metadata_freeze_rejects_unbounded_or_mutable_leaves():
    with pytest.raises(TypeError): FrozenJSONDict._from_owned_metadata_tree({"rows": [1]})
    with pytest.raises(TypeError): FrozenJSONDict._from_owned_metadata_tree({"bad": object()})
    with pytest.raises(ValueError): FrozenJSONDict._from_owned_metadata_tree({str(n): None for n in range(300)})

"""Factual decision detail projections preserve native causal identity and reject malformed evidence."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from rc6_performance.common import digest
from rc6_performance.metrics import decision_funnel

AT=datetime(2026,12,14,16,tzinfo=timezone.utc).isoformat()


def snapshot(key="one", *, detail="known", action="BUY", result="OPENED_SIMULATED"):
    return dict(decision_key=key,quote_used=dict(symbol="A",asset_class="ACCIONES",settlement="A-24HS",
                currency="ARS",market="BYMA",book_at=AT,observed_at=AT),
                decision=dict(action=action,final_result=result,reason_code="NATIVE_TEST",paper_id="p1"),
                inputs_used=dict(candidate={"action":action,"detail":detail}),
                runtime=dict(strategy_id="exact",strategy_version="v1",git_sha="a"*40,configuration_fingerprint="b"*64),
                signal_at=AT,decision_at=AT,intent_at=AT,entry_fill_committed_at=None)


def test_native_details_hash_every_distinct_decision_and_ignore_duplicate_receipt():
    rows=[snapshot("one"),snapshot("two",action="HOLD",result="BLOCKED")]
    before=deepcopy(rows)
    report=decision_funnel([*rows,deepcopy(rows[0])])
    assert rows==before
    assert report["decisions"]==2 and report["stages"]["OPENED"]==1
    assert report["observed_identities"]==1
    assert report["signal_opportunities"]=="NO_VERIFICADO"
    assert [r["snapshot_sha256"] for r in report["lineage"]]==[digest(s) for s in rows]
    assert all(row["decision_at"]==AT and row["quote_source_at"]==AT for row in report["lineage"])


@pytest.mark.parametrize("detail",["á non-ascii",Decimal("1.25"),{"nested":["original"]},2**200,1.25])
def test_native_detail_hash_retains_exact_canonical_representation(detail):
    row=snapshot(detail=detail)
    expected=digest(row)
    report=decision_funnel([row])
    assert report["lineage"][0]["snapshot_sha256"]==expected
    if isinstance(detail,dict):
        detail["nested"].append("later mutation")
        assert report["lineage"][0]["snapshot_sha256"]==expected
        assert digest(row)!=expected


@pytest.mark.parametrize("bad",[float("nan"),float("inf"),float("-inf"),"\ud800"])
def test_native_malformed_detail_cannot_produce_a_funnel(bad):
    with pytest.raises((ValueError,UnicodeError)):
        decision_funnel([snapshot("before"),snapshot("bad",detail=bad)])


def test_atomic_admission_receipt_never_becomes_second_native_decision():
    row=snapshot("one")
    admission=dict(decision_key="PAPER_ADMISSION:one",native_decision_key="one",
                   capture_phase="ATOMIC_PAPER_ADMISSION",entry_fill_committed_at=None,
                   runtime={},entry_fill_recorded_at=AT,intent_at=AT,admission_at=AT,captured_at=AT)
    report=decision_funnel([row,admission])
    assert report["decisions"]==report["stages"]["OPENED"]==1

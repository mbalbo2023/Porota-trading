"""Offhost checks against real read-only extraction plus isolated tamper tests."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import pytest
from audit_fi_net_pit import audit,attach_prior_sessions,read_member,ref

ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture(scope="module")
def source():
    w,_=read_member(ROOT/"wheel-audit-50706805711.zip","wheels_16_18.json")
    r,_=read_member(ROOT/"runtime-50716183673.zip","reports/rc6_paper_retrospective_latest.json")
    return w,r

def test_actual_wheel_and_atomic_scope_reconcile(source):
    result=audit(*source)
    assert result["sample_gaps"]==[]
    assert result["historical_census"]=={"2026-12-16":36,"2026-12-17":42,"2026-12-18":44}
    m=result["observed_reconciled_sample"]
    assert m["n"]==m["atomic_liquidation_negative"]==122
    assert m["factual_realized_net"]==D("-2184.698010")
    assert m["fixed_path_shadow_gold_fee_hypothesis_net"]==D("-1064.368010")
    assert m["factual_realized_fees"]==D("1954.51")
    assert m["fixed_path_shadow_gold_fee_hypothesis_fees"]==D("834.18")
    assert m["prior_session_exact_sample_available"]==74
    assert result["entry_authority"] is False and m["forecast_verified_count"]==0

@pytest.mark.parametrize(("fault","reason"),[
    ("scope","ATOMIC_LIQUIDITY_SCOPE_UNVERIFIED"),
    ("fill","FILL_CENSUS_MISMATCH"),
    ("entry","ADMISSION_OR_REALIZED_ARITHMETIC_MISMATCH"),
    ("clock","ATOMIC_LIQUIDITY_SCOPE_UNVERIFIED"),
])
def test_unreconciled_scope_and_cost_fail_closed(source,fault,reason):
    w,r=deepcopy(source)
    target=next(p for p in w["days"][0]["ledger"]["positions"]
                if p["key"][1]=="BONOS")
    record=next(p for p in r["operations"] if ref(p["paper_id"])==target["ref"])
    if fault=="scope":
        record["entry_assessment"]["recorded_economics"]["pass_scope"]="OTHER"
    elif fault=="fill":
        record["fills"][0]["costs"]="0"
    elif fault=="clock":
        record["entry_assessment"]["admission_at"]="2026-12-15T17:00:00+00:00"
    else:
        record["entry_assessment"]["recorded_economics"]["entry_outlay"]="1"
    result=audit(w,r)
    assert result["observed_reconciled_sample"]["n"]==121
    assert len(result["sample_gaps"])==1 and result["sample_gaps"][0]["reason"]==reason
    assert result["entry_authority"] is False

def row(day,opened,closed,key,net):
    return {"date_art":day,"admission_at":opened,"closed_at":closed,"key":key,"native_model":"frozen",
            "strategy_scope":"experiment","realized_net_return":D(net),"realized_net":D(net)}

def test_prior_samples_no_same_day_future_or_cross_identity():
    ident=["AL30","BONOS","A-24HS","ARS","BYMA"]
    current=row("2026-12-17","2026-12-17T13:30:00+00:00","2026-12-17T14:00:00+00:00",ident,"-0.03")
    true=row("2026-12-16","2026-12-16T13:30:00+00:00","2026-12-16T14:00:00+00:00",ident,"-0.01")
    same_day=row("2026-12-17","2026-12-17T13:05:00+00:00","2026-12-17T13:10:00+00:00",ident,"100")
    future=row("2026-12-16","2026-12-16T18:00:00+00:00","2026-12-17T14:00:00+00:00",ident,"100")
    other=row("2026-12-16","2026-12-16T14:00:00+00:00","2026-12-16T14:30:00+00:00",["AL30","BONOS","INMEDIATA","ARS","BYMA"],"100")
    attach_prior_sessions([current,true,same_day,future,other])
    assert current["prior_exact_session_sample"]["n"]==1
    assert current["prior_exact_session_sample"]["mean_realized_net_return"]==D("-0.01")

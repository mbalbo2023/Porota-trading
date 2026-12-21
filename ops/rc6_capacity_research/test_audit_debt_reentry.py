from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import pytest
from audit_debt_reentry import audit, audit_day, proposal
from compare_historical_outcomes import data_csv,pin

DIR=Path(__file__).parent
PROBE="00f20286a27e9675e8b74f22625c9645e1581c8ee46fd48df188e8a464129591"
CSV="01f84416234c64adcc6ae1d553758c8d5c399f61ecb670b558d8da709c6b8b24"

def input_data():
    return json.loads(pin(DIR/"wheels_16_18.json",PROBE)),data_csv(DIR/"revisiones_20261216_311.csv",CSV)

def test_actual_causal_tape_and_unchanged_quarantine_state():
    report=audit(*input_data())
    assert report["observed_selection_total"]=={"n":55,"wins":0,
        "observed_net":Decimal("-1054.022500"),"observed_fees":Decimal("918.56"),
        "observed_gross_after_slippage_before_fees":Decimal("-135.462500")}
    assert [d["same_quantity_reentries"] for d in report["days"]]==[11,21,23]
    assert [d["frozen_tape_excluded_observed_outcomes"]["n"] for d in report["days"]]==[11,21,23]
    assert [d["frozen_tape_kept_observed_outcomes"]["n"] for d in report["days"]]==[25,21,21]
    assert report["published_16_cash_gap"]["sum_cash_gap_ars"]==Decimal("230.947180")
    assert report["candidate_total_pnl"] is None and report["entry_authority"] is False
    assert sum(d["all_factual_BUY_with_prior_loss_feature_by_recorded_result"]["BLOCKED"]
               for d in report["days"])==266


def test_feature_uses_prior_closed_loss_only_not_future_outcome():
    key=("A","BONOS","A-24HS","ARS","BYMA")
    at="2026-12-16T14:05:00+00:00"
    prior={"opened_at":"2026-12-16T13:00:00+00:00",
           "closed_at":"2026-12-16T14:00:00+00:00","net":"-1","key":key}
    assert proposal(None,at,key)=="KEEP_BASELINE"
    assert proposal(prior,at,key)=="ABSTAIN_AFTER_RECORDED_LOSS"
    assert proposal(dict(prior,net="1"),at,key)=="KEEP_BASELINE"
    assert proposal(dict(prior,net="0"),at,key)=="KEEP_BASELINE"
    # No dissimilar variant and no same-clock receipt can be substituted.
    with pytest.raises(ValueError,match="PRIOR_IDENTITY_MISMATCH"):
        proposal(prior,at,("A","BONOS","INMEDIATA","ARS","BYMA"))
    with pytest.raises(ValueError,match="PRIOR_NOT_KNOWN"):
        proposal(prior,prior["closed_at"],key)
    with pytest.raises(ValueError,match="PRIOR_SESSION_MISMATCH"):
        proposal(prior,"2026-12-17T14:05:00+00:00",key)


@pytest.mark.parametrize("fault",["side","ref","scope","fee","decision_tie"])
def test_malformed_market_receipt_rejected(fault):
    probe,_=input_data()
    d=probe["days"][0]
    if fault=="side":
        d["ledger"]["fills"][0]["side"]="OTHER"
    elif fault=="ref":
        d["ledger"]["fills"][0]["ref"]="missing"
    elif fault=="scope":
        d["ledger"]["positions"][0]["opened_at"]="2026-12-15T13:00:00+00:00"
    elif fault=="fee":
        d["ledger"]["fills"][0]["costs"]="-1"
    else:
        key=d["ledger"]["positions"][0]["key"]
        lots=sorted((p for p in d["ledger"]["positions"] if p["key"]==key),key=lambda p:p["opened_at"])
        intents=sorted((i for i in d["decisions"]["intents"] if i["action"]=="BUY"
            and i["result"]=="OPENED_SIMULATED" and i["key"][1:]==key),key=lambda i:i["at"])
        assert len(lots)>=2
        intents[1]["at"]=lots[0]["closed_at"]
    with pytest.raises(ValueError):
        audit_day(d)

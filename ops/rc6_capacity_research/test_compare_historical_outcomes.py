from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import pytest
from compare_historical_outcomes import audit16, audit_probe, data_csv, pin

DIR=Path(__file__).parent
FILES=[
    ("sectores_20261216_311.csv","19bc9961e1fc04cef6db30ad0419751438a6587ec760ed2b8830fb45e6d0ae00"),
    ("trajectory.csv","8cd6a6f5d82adceba59a21cc2619d6f8805bcd85a7a0d9e1889c57dfe284d9c7"),
    ("revisiones_20261216_311.csv","01f84416234c64adcc6ae1d553758c8d5c399f61ecb670b558d8da709c6b8b24"),
    ("spot_20261216_311.csv","0fb25556258f714d7eb3174fcc811938ab1942c9665b8cc3630ad3e7dce47b54"),
]

def fixture():
    return [data_csv(DIR/path,digest) for path,digest in FILES]

def test_paired_historical_16_does_not_generate_fills():
    result=audit16(*fixture(),funds=6,cap=10)
    assert result["decision_attempts"]==281
    assert result["retained_at_factual_fill_cut"]==39
    assert result["decision_cut_preview"]=={"preview_new_blocks":14,"preview_old_has_room":14}
    assert result["cap_vetoes_observed"]==14
    assert result["factual_metrics"]["wins"]==1
    assert result["factual_metrics"]["net"]==Decimal("-2380.602940")
    assert result["new_fills"] is None and result["candidate_cartera_pnl"] is None

@pytest.mark.parametrize("mutation,index,key,value",[
    ("",0,"id","invalid-id"),
    ("",1,"slots_before","9"),
    ("",1,"net_closed","1"),
    ("",2,"fill_compra","unknown"),
    ("",3,"currency","USD"),
])
def test_invalid_receipt_cannot_pass(mutation,index,key,value):
    rows=fixture()
    rows[index][0][key]=value
    with pytest.raises(ValueError):
        audit16(*rows,funds=6,cap=10)

def test_hash_mismatch_stops():
    with pytest.raises(ValueError,match="INPUT_SHA256_MISMATCH"):
        pin(DIR/FILES[0][0],"a"*64)

def synthetic_probe():
    return {"read_only":True,"query_only":True,"real_orders_sent":0,"source_sha":"a"*40,"source_tree":"b"*40,
            "days":[{"session_date_art":"2026-12-17",
              "ledger":{"status":"OBSERVED",
                        "positions":[{"ref":"unit-test-1","key":["A","ACCIONES","A-24HS","ARS","BYMA"],
                                      "opened_at":"2026-12-17T13:00:00Z","closed_at":"2026-12-17T15:00:00Z","net":"-3"}],
                        "summary":[{"family":"ACCIONES","currency":"ARS","closed":1,"wins":0,"net":"-3"}],
                        "fills":[]},
              "decisions":{"status":"OBSERVED","intents":[{"action":"BUY","at":"2026-12-17T13:00:00Z",
                  "result":"BLOCKED","veto":"EMERGENCY_POSITION_CAP"}]}}]}

def test_probe_separate_and_no_paired_pnl():
    probe=synthetic_probe()
    out=audit_probe(probe)["2026-12-17"]
    assert out["metrics"][0]["net"]==Decimal("-3")
    assert out["candidate_cartera_pnl"] is None and out["new_fills"] is None
    assert out["paired_guard_exact"]=="NO_VERIFICADO_WITHOUT_PIT_ADMISSION_SLOTS"
    corrupted=deepcopy(probe)
    corrupted["days"][0]["ledger"]["summary"][0]["net"]="3"
    with pytest.raises(ValueError,match="PROBE_SUMMARY_MISMATCH"):
        audit_probe(corrupted)
    probe["real_orders_sent"]=1
    with pytest.raises(ValueError,match="READ_ONLY_PROBE_GUARD"):
        audit_probe(probe)


def test_probe_slot_estimate_is_ambiguous_at_factual_open_clock():
    from compare_historical_outcomes import interval_estimates
    p=synthetic_probe()["days"][0]
    p["ledger"]["futures_intervals"]=[{"opened_at":"2026-12-17T12:00:00Z","closed_at":None}]
    p["fund_events"]={"status":"OBSERVED","active_at_start":[{"ref":"f","state":"SETTLED"}],
                      "events":[{"ref":"f","state":"REDEEMED","at":"2026-12-17T13:00:00Z"}]}
    out=interval_estimates(p,p["decisions"]["intents"])
    assert out["all_slot_ranges"]=={"1:3":1}
    assert out["boundary_ambiguous"]==1 and out["candidate_verdict"] is None

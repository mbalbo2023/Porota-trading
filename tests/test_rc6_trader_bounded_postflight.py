"""Bounded postflight transport contract; no host or network."""
from copy import deepcopy
from datetime import timezone
import hashlib
import json
import sqlite3

import pytest

from bs_instrument_contracts import CASH_CURRENCIES, FAMILIES
from scripts import rc6_trader_bounded_postflight as proof
from tests import test_rc6_trader_same_cut_family_render as family
from tests import test_rc6_trader_same_cut_scalping_render as scalping
from tests import test_rc6_trader_same_cut_decision_render as decisions
from tests import test_rc6_trader_same_cut_fixed_income_render as fi
from tests import test_ws_dash_trader_terminal_08 as fixture

SHA="a"*40
TREE="b"*40
EXPECTED={"expected_release_sha":SHA,"expected_release_tree":TREE}


@pytest.fixture(autouse=True)
def release(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)


def capture(db,case):
    return proof.capture_case(db,case,now=fixture.NOW,**EXPECTED)


def valid(receipt,case):
    return proof.validate_case(receipt,case,**EXPECTED)


def aggregate(receipts):
    return proof.aggregate_cases(receipts,**EXPECTED)


def test_static_cases_no_arbitrary_route_or_filter():
    assert len(proof.CASE_IDS)==23 and len(set(proof.CASE_IDS))==23
    assert set(proof.CASE_IDS)=={"positions","risk","fci","decision","capacity","budget","fixed-income","scalping","signals",
        *("family-"+f for f in FAMILIES),*("cash-"+c for c in CASH_CURRENCIES)}
    with pytest.raises(ValueError,match="CASE_SCOPE"):
        capture("/not-read","/riesgo?sql=anything")


@pytest.mark.parametrize("case,fixture_provider",[
    ("family-ACCIONES",family),("family-ETFS",family),("scalping",scalping),
    ("decision",decisions),("signals",decisions),("fixed-income",fi)])
def test_real_bridge_receipt_is_bounded_private_and_observed(tmp_path,monkeypatch,case,fixture_provider):
    db=fixture_provider.db.__wrapped__(tmp_path,monkeypatch)
    before=hashlib.sha256(db.read_bytes()).hexdigest()
    receipt=capture(db,case)
    assert receipt["state"]=="OBSERVED" and valid(receipt,case)
    assert receipt["source_sha"]==SHA and receipt["source_tree"]==TREE
    assert receipt["universal_sql_state"]==receipt["browser_same_document_state"]==receipt["runtime_binding_state"]=="NO_VERIFICADO"
    assert receipt["source_scope_complete"] is False and receipt["admission_authority"] is False
    assert receipt["snapshot_transaction"] and receipt["real_orders_sent"]==0
    assert len(receipt["samples"])==1
    sample=receipt["samples"][0]
    assert sample["sampled_rows"]==min(10,sample["total_rows"])
    assert sample["matched_details"]==sample["sampled_rows"]
    assert set(receipt["digests"])=={"cut_sha256","source_revision_sha256","document_sha256","capture_sha256"}
    out=json.dumps(receipt)
    assert all(x not in out for x in ("PRIVATE","private fixture","<html",str(db)))
    assert hashlib.sha256(db.read_bytes()).hexdigest()==before


def test_environment_mismatch_never_invokes_existing_bridge(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA","c"*40)
    def fail(*a,**k):
        pytest.fail("wrong release read")
    monkeypatch.setattr(proof,"_capture_bridge",fail)
    receipt=capture("/not-read","positions")
    assert receipt["state"]=="BLOQUEADO" and not valid(receipt,"positions")
    assert aggregate([receipt])["state"]=="BLOQUEADO"


def test_observed_known_real_orders_contradiction_not_unknown(tmp_path,monkeypatch):
    db=family.db.__wrapped__(tmp_path,monkeypatch)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    receipt=capture(db,"family-ACCIONES")
    assert receipt["state"]=="BLOQUEADO" and valid(receipt,"family-ACCIONES")
    assert receipt["samples"]==[] and receipt["digests"] is None
    assert aggregate([receipt])["state"]=="BLOQUEADO"


@pytest.mark.parametrize("defect",["schema","wrong_case","wrong_release","oversample","detail_omission",
    "projected_complete","admitted","universal","raw_html","bool_count","digest","orders"])
def test_exact_receipt_tampering_never_acceptable(tmp_path,monkeypatch,defect):
    db=family.db.__wrapped__(tmp_path,monkeypatch)
    original=capture(db,"family-ACCIONES")
    assert valid(original,"family-ACCIONES")
    bad=deepcopy(original)
    if defect=="schema": bad["schema"]="other"
    elif defect=="wrong_case": bad["case"]="family-ETFS"
    elif defect=="wrong_release": bad["source_tree"]="c"*40
    elif defect=="oversample": bad["samples"][0]["sampled_rows"]=11
    elif defect=="detail_omission": bad["samples"][0]["matched_details"]-=1
    elif defect=="projected_complete": bad["source_scope_complete"]=True
    elif defect=="admitted": bad["admission_authority"]=True
    elif defect=="universal": bad["universal_sql_state"]="VALIDADO_RUNTIME"
    elif defect=="raw_html": bad["html"]="<html>PRIVATE</html>"
    elif defect=="bool_count": bad["samples"][0]["total_rows"]=True
    elif defect=="digest": bad["digests"]["capture_sha256"]="0"*64
    else: bad["real_orders_sent"]=1
    assert not valid(bad,"family-ACCIONES")
    assert aggregate([bad])["state"]=="BLOQUEADO"


def test_missing_duplicate_and_distinct_cuts_are_not_global_snapshot(tmp_path,monkeypatch):
    db=family.db.__wrapped__(tmp_path,monkeypatch)
    one=capture(db,"family-ACCIONES")
    two=capture(db,"family-ETFS")
    assert valid(one,"family-ACCIONES") and valid(two,"family-ETFS")
    assert one["digests"]["cut_sha256"]!=two["digests"]["cut_sha256"]
    result=aggregate([one,two])
    assert result["state"]=="NO_VERIFICADO" and result["observed_case_count"]==2
    assert result["missing_case_count"]==21 and result["global_snapshot"] is False
    assert aggregate([one,one])["state"]=="BLOQUEADO"
    reused=deepcopy(two)
    reused["digests"]=one["digests"]
    assert aggregate([one,reused])["state"]=="BLOQUEADO"


def test_real_scalping_unknown_worker_keeps_component_unknown(tmp_path,monkeypatch):
    db=scalping.db.__wrapped__(tmp_path,monkeypatch)
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE intraday_scalping_worker_state")
    receipt=capture(db,"scalping")
    assert receipt["state"]=="OBSERVED" and valid(receipt,"scalping")
    assert receipt["components"]["worker_diagnostic"]=="NO_VERIFICADO"
    result=aggregate([receipt])
    assert result["state"]=="NO_VERIFICADO" and result["incomplete_component_case_count"]==1


def test_complete_real_synthetic_case_set_never_universal(tmp_path,monkeypatch):
    from datetime import timedelta
    from tests import test_rc6_trader_same_cut_position_render as pos_fixture
    from tests import test_rc6_trader_same_cut_risk_render as risk_fixture
    from tests import test_rc6_trader_same_cut_fci_render as fci_fixture
    from tests import test_rc6_trader_same_cut_capacity_render as cap_fixture
    from tests import test_rc6_trader_fci_budget_audit as budget_fixture

    receipts=[]
    def collect(db,case,now=fixture.NOW):
        receipt=proof.capture_case(db,case,now=now,**EXPECTED)
        assert receipt["state"]=="OBSERVED", (case,receipt["reason"])
        assert valid(receipt,case)
        receipts.append(receipt)
    def folder(name):
        path=tmp_path/name;path.mkdir()
        return path

    with monkeypatch.context() as m:
        db=family.db.__wrapped__(folder("family"),m)
        for key in sorted(FAMILIES):
            collect(db,"family-"+key)
    with monkeypatch.context() as m:
        db=risk_fixture.db.__wrapped__(folder("risk"))
        collect(db,"risk")
        db=risk_fixture.cash_db.__wrapped__(db)
        for key in sorted(CASH_CURRENCIES):
            collect(db,"cash-"+key)
    collect(pos_fixture.db.__wrapped__(folder("position")),"positions")
    for case,source in (("scalping",scalping),("decision",decisions),("signals",decisions),("fixed-income",fi),("capacity",cap_fixture)):
        with monkeypatch.context() as m:
            collect(source.db.__wrapped__(folder(case),m),case)
    with monkeypatch.context() as m:
        collect(fci_fixture.db.__wrapped__(folder("fci"),m),"fci",fci_fixture.CUT)
    with monkeypatch.context() as m:
        path=folder("budget")
        book=budget_fixture.book.__wrapped__(path,m)
        db=budget_fixture.render_book.__wrapped__(book,path)
        collect(db,"budget",budget_fixture.NOW+timedelta(seconds=2))

    complete=aggregate(receipts)
    assert set(complete["case_states"])==set(proof.CASE_IDS)
    assert complete["expected_case_count"]==complete["observed_case_count"]==23
    assert complete["incomplete_component_case_count"]==complete["missing_case_count"]==0
    assert complete["state"]=="OBSERVED"
    assert complete["global_snapshot"] is False and complete["source_scope_complete"] is False
    assert complete["admission_authority"] is False and complete["universal_sql_state"]=="NO_VERIFICADO"
    assert complete["browser_same_document_state"]==complete["runtime_binding_state"]=="NO_VERIFICADO"
    bycase={r["case"]:r for r in receipts}
    assert [s["sample_kind"] for s in bycase["fci"]["samples"]]==["MOVEMENT_GROUP_DISCLOSURE"]*2
    assert bycase["capacity"]["samples"]==bycase["budget"]["samples"]==[]
    assert bycase["cash-ARS"]["samples"][0]["total_rows"]==15
    assert bycase["risk"]["samples"][0]["total_rows"]==4
    assert bycase["scalping"]["measurements"]["worker_variant_total"]==12
    duplicate=deepcopy(bycase["family-ETFS"])
    duplicate["digests"]=deepcopy(bycase["family-ACCIONES"]["digests"])
    proof._seal(duplicate)
    assert valid(duplicate,"family-ETFS")
    changed=[duplicate if r["case"]=="family-ETFS" else r for r in receipts]
    bad=aggregate(changed)
    assert bad["state"]=="BLOQUEADO" and bad["duplicate_case_or_digest_count"]>0
    assert aggregate(receipts[:-1])["state"]=="NO_VERIFICADO"


def test_rehashed_malformed_sample_does_not_pass_structural_validation(tmp_path,monkeypatch):
    receipt=capture(family.db.__wrapped__(tmp_path,monkeypatch),"family-ACCIONES")
    receipt["samples"][0]["sampled_rows"]=9
    receipt["samples"][0]["matched_details"]=9
    receipt["samples"][0]["detail_field_counts"]=receipt["samples"][0]["detail_field_counts"][:9]
    proof._seal(receipt)
    assert not valid(receipt,"family-ACCIONES")
    assert aggregate([receipt])["state"]=="BLOQUEADO"


def test_bridge_malformed_receipt_or_transient_document_never_accepted(tmp_path,monkeypatch):
    db=family.db.__wrapped__(tmp_path,monkeypatch)
    real=proof._capture_bridge
    def altered(*args):
        receipt,raw=real(*args)
        return receipt,raw+b" drift"
    monkeypatch.setattr(proof,"_capture_bridge",altered)
    receipt=capture(db,"family-ACCIONES")
    assert receipt["state"]=="BLOQUEADO" and receipt["reason"]=="BRIDGE_CONTRACT_INVALID"
    assert valid(receipt,"family-ACCIONES") and receipt["digests"] is None
    monkeypatch.setattr(proof,"_capture_bridge",lambda *a: {"private":"PRIVATE"})
    receipt=capture(db,"family-ACCIONES")
    assert receipt["state"]=="BLOQUEADO" and "PRIVATE" not in json.dumps(receipt)


def test_bridge_additional_private_value_is_never_exported(tmp_path,monkeypatch):
    db=family.db.__wrapped__(tmp_path,monkeypatch)
    real=proof._capture_bridge
    def extra(*args):
        receipt,raw=real(*args)
        receipt["unrecognized_detail"]={"private":"PRIVATE-private-fixture"}
        return receipt,raw
    monkeypatch.setattr(proof,"_capture_bridge",extra)
    receipt=capture(db,"family-ACCIONES")
    assert receipt["state"]=="OBSERVED" and valid(receipt,"family-ACCIONES")
    assert "PRIVATE" not in json.dumps(receipt) and "unrecognized_detail" not in receipt


def test_complete_observed_catalogue_with_unverified_worker_is_not_complete_bounded():
    # Inputs are structural fixture receipts here, not actual source proof.
    # The preceding complete-set test calls all actual bridges with synthetic DBs.
    at=fixture.NOW.astimezone(timezone.utc).isoformat()
    receipts=[]
    for case in proof.CASE_IDS:
        receipts.append(proof._base(case,at,(SHA,TREE),reason="BRIDGE_UNVERIFIED"))
    result=aggregate(receipts)
    assert result["state"]=="NO_VERIFICADO" and result["missing_case_count"]==0
    assert result["observed_case_count"]==0 and result["universal_sql_state"]=="NO_VERIFICADO"


def test_decision_schema_missing_is_explicit_not_certified(tmp_path,monkeypatch):
    db=decisions.db.__wrapped__(tmp_path,monkeypatch)
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE trade_gate_evaluations")
    receipt=capture(db,"decision")
    assert receipt["state"]=="OBSERVED" and valid(receipt,"decision")
    assert receipt["components"]["sampled_native_gate_schema"]=="NO_VERIFICADO"
    assert receipt["measurements"]["schema_unverified"]==receipt["measurements"]["page_native"]


def test_consumer_import_is_runtime_dependency_free():
    import subprocess
    import sys
    from pathlib import Path
    root=str(Path(__file__).resolve().parents[1])
    code=("import sys;sys.path.insert(0,sys.argv[1]);"
          "from scripts import rc6_trader_bounded_postflight as p;"
          "assert len(p.CASE_IDS)==23;"
          "assert not any(k.startswith(('rc6_trader_dashboard','fastapi','playwright')) for k in sys.modules)")
    assert subprocess.run([sys.executable,"-I","-B","-c",code,root],check=False).returncode==0

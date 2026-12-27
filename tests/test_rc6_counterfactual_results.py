"""A materialized signal census is separate from immutable entry comparisons."""
from contextlib import closing
from datetime import timedelta
import json
import sqlite3

import pytest

import rc6_counterfactual_close as close
import rc6_counterfactual_results as results
from rc6_decision_evidence_report import _canonical_hash
from rc6_dynamic_universe.common import digest
from rc6_shadow_profiles import ENTRY_RECEIPT
from test_rc6_counterfactual_close import FIRST, NOW, source, add
from test_rc6_live_entry_profiles import spot, scalping
from test_rc6_signal_comparison_278 import insert, paired_ledger


def legacy(payload):
    spot(payload)
    payload["inputs_used"].pop(ENTRY_RECEIPT)


def old_scalping():
    payload = scalping()
    payload["inputs_used"].pop(ENTRY_RECEIPT)
    payload["decision"].pop("symbol")
    payload["runtime"]["configuration_fingerprint"] = digest(results._parameters()["scalping_reconstruction"])
    return payload


def summaries(page):
    return {(x["engine"],x["profile"],x["currency"]): x for x in page["summary"]}


def test_existing_manifest_backfills_once_without_changing_prior_evidence_or_replaying_get(source, monkeypatch):
    path, db = source
    add(db, "historical", change=legacy)
    add(db, "native", change=spot)
    insert(db, old_scalping())
    db.commit()
    previous = list(db.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key"))
    with monkeypatch.context() as old:
        old.setattr(results, "materialize_cut", lambda *a, **kw:None)
        cut = close.materialize(at=NOW)
    assert results.read_page(as_of=NOW)["state"] == "NO_VERIFICADO"
    old_evidence = close.read_page(as_of=NOW,offset=0)
    later = NOW + timedelta(hours=1)
    assert close.materialize(at=later)["revision"] == cut["revision"] == 1
    assert results.read_page(as_of=NOW)["state"] == "NO_VERIFICADO"
    assert close.read_page(as_of=later,offset=0) == old_evidence
    assert previous == list(db.execute("SELECT * FROM decision_evidence_snapshots ORDER BY decision_key"))
    monkeypatch.setattr(results, "_signal", lambda *a:pytest.fail("reader or identical cut replayed inputs"))
    close.materialize(at=later+timedelta(seconds=1))
    page = results.read_page(as_of=later)
    assert page["state"] == "HISTORICAL_OBSERVABLE"
    assert page["manifest"] == cut["manifest"]
    assert page["inspected"] == page["comparable"] == page["total"] == 3
    assert page["reconstructed"] == 2 and page["native"] == 1
    assert page["excluded"] == {}
    rows = {r["decision_key"]:r for r in page["rows"]}
    assert rows["native"]["origin"] == "NATIVE"
    assert rows["historical"]["origin"] == "RECONSTRUCTED"
    assert all(r["entry_authority"] is False for r in rows.values())
    scalp = next(r for r in rows.values() if r["engine"]=="SCALPING")
    assert scalp["symbol"] == "AMAT" and scalp["family"] == "CEDEARS"
    totals = summaries(page)
    assert totals["SPOT","aggressive","ARS"]["candidates"] == 2
    assert totals["SPOT","aggressive","ARS"]["different"] == 2
    assert totals["SPOT","aggressive","ARS"]["no_fill"] == 2
    assert totals["SPOT","conservative","ARS"]["holds"] == 2
    assert all(r["scenario_net"] is None and r["delta_net"] is None for r in totals.values())
    with closing(sqlite3.connect(close._reports(path,None)/close.DB_NAME)) as ledger:
        assert ledger.execute("SELECT count(*) FROM profile_result_cuts").fetchone()[0] == 1


def test_hash_identity_clock_and_corrupt_native_receipt_are_not_backfilled(source):
    _, db = source
    add(db, "hash", change=legacy, wrong_hash=True)
    def tampered(data):
        spot(data)
        data["inputs_used"][ENTRY_RECEIPT]["entry_authority"]=True
    def future(data):
        legacy(data)
        data["quote_used"]["book_at"]=(FIRST+timedelta(seconds=1)).isoformat()
    add(db,"invalid_native",change=tampered)
    add(db,"future",change=future)
    old=old_scalping()
    old["quote_used"]["settlement"]="A-CI"
    insert(db,old)
    add(db,"aux",change=lambda data:data.update(schema="RC6_FUTURE_ATOMIC_PPI_QUOTE_V1"))
    db.commit()
    close.materialize(at=NOW)
    page=results.read_page(as_of=NOW)
    assert page["inspected"] == 5 and page["total"] == 0 and page["summary"] == []
    assert sum(page["excluded"].values())==5
    for reason in ("NATIVE_PROFILE_RECEIPT_INVALID","DECISION_HASH_MISMATCH","CONTRACT_IDENTITY_INCOMPLETE",
                   "FUTURE_QUOTE_PROOF"):
        assert page["excluded"][reason] == 1
    assert any("AFTER" in key for key in page["excluded"])


@pytest.mark.parametrize("scalp,old", [(True,False),(False,False),(False,True)])
def test_verified_fill_is_ranked_first_and_only_reconciled_lot_has_net(source,scalp,old):
    _,db=source
    paired_ledger(db,scalp=scalp)
    if old:
        original=json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key='spot'").fetchone()[0])
        original["inputs_used"].pop(ENTRY_RECEIPT)
        db.execute("UPDATE decision_evidence_snapshots SET payload_sha256=?,payload_json=? WHERE decision_key='spot'",
                   (_canonical_hash(original),json.dumps(original)))
    add(db,"late-hold",at=FIRST+timedelta(hours=1),change=legacy)
    db.commit()
    close.materialize(at=NOW)
    page=results.read_page(as_of=NOW,limit=1)
    assert page["inspected"]==3 and page["total"]==2
    row=page["rows"][0]
    assert row["paper_id"]=="PAPER-123" and row["net_pnl"]=="-12" and row["reconstructed"]==old
    assert row["close_reason"]=="END_OF_DAY" and row["followup"]=="PAPER_CLOSED"
    totals=summaries(page)
    aggressive=totals[row["engine"],"aggressive","ARS"]
    conservative=totals[row["engine"],"conservative","ARS"]
    assert aggressive["closed"]==1 and aggressive["factual_opened"]==1 and aggressive["abstained"]==0
    assert aggressive["scenario_net"]==aggressive["factual_net"]=="-12" and aggressive["delta_net"]=="0"
    assert conservative["abstained"]==1 and conservative["scenario_net"]=="0" and conservative["delta_net"]=="12"
    assert results.read_page(as_of=NOW,offset=1)["rows"][0]["decision_key"]=="late-hold"


def test_currency_filters_do_not_credit_absent_trades_or_hide_excluded(source):
    _,db=source
    for n in range(13):
        def dollar(data):
            legacy(data)
            data["quote_used"]["currency"]="USD_MEP"
        add(db,str(n),change=dollar if n%2 else legacy)
    add(db,"bad",wrong_hash=True)
    db.commit()
    close.materialize(at=NOW)
    page=results.read_page(as_of=NOW)
    assert page["comparable"]==13 and page["inspected"]==14
    assert len(page["rows"])==10 and len(page["summary"])==6
    selected=results.read_page(as_of=NOW,filters={"currency":"USD_MEP","q":"ggal","engine":"SPOT"})
    assert selected["total"]==6 and selected["comparable"]==13
    assert all(item["currency"]=="USD_MEP" and item["n"]==6 and item["factual_net"] is None
               for item in selected["summary"])
    assert results.read_page(as_of=NOW,filters={"market":"OTHER"})["total"]==0
    assert results.read_page(as_of=NOW,filters={"q":"%"})["total"]==0
    assert results.read_page(as_of=NOW,filters={"q":"GG"})["total"]==0


def test_late_receipt_produces_separate_immutable_cut(source):
    _,db=source
    add(db,"old",change=legacy)
    db.commit()
    old=close.materialize(at=NOW)
    add(db,"late",change=spot)
    db.commit()
    later=NOW+timedelta(seconds=2)
    new=close.materialize(at=later)
    assert results.read_page(as_of=later)["revision"]==new["revision"]==2
    assert results.read_page(as_of=later,manifest=old["manifest"])["total"]==1
    assert results.read_page(as_of=NOW)["total"]==1
    assert results.read_page(as_of=NOW,revision=2)["state"]=="NO_VERIFICADO"


def test_workspace_id_cannot_be_replaced_even_with_same_inode(source):
    import uuid
    path,db=source
    add(db,"original",change=spot)
    db.commit()
    close.materialize(at=NOW)
    inode=path.stat().st_ino
    assert results.read_page(as_of=NOW,source_connection=db)["total"]==1
    assert close.read_page(as_of=NOW,offset=0)["decision_total"] == 1
    db.execute("UPDATE paper_workspace SET dataset_id=?",(str(uuid.uuid4()),))
    db.commit()
    assert path.stat().st_ino==inode
    assert results.read_page(as_of=NOW)["state"]=="NO_VERIFICADO"
    assert results.read_page(as_of=NOW,source_connection=db)["rows"]==[]
    assert close.read_page(as_of=NOW,offset=0)["state"] == "NO_VERIFICADO"
    assert close.read_page(as_of=NOW,offset=0,session=NOW.date().isoformat(),revision=1)["rows"] == []


def test_exact_symbol_and_currency_filters_preserve_closed_first_order(source):
    _,db=source
    paired_ledger(db,scalp=False)
    add(db,"later",at=FIRST+timedelta(hours=1),change=legacy)
    def other_listing(payload):
        legacy(payload)
        payload["quote_used"].update(symbol="GGALD",currency="USD_MEP")
        payload["decision"]["symbol"]="GGALD"
    add(db,"dollars",at=FIRST+timedelta(hours=2),change=other_listing)
    db.commit()
    close.materialize(at=NOW)
    params={"as_of":NOW,"filters":{"q":"ggal","engine":"spot"},"limit":1}
    first=results.read_page(**params)
    assert first["total"]==2 and first["rows"][0]["followup"]=="PAPER_CLOSED"
    assert all(r["currency"]=="ARS" and r["n"]==2 for r in first["summary"])
    assert results.read_page(**params,offset=1)["rows"][0]["decision_key"]=="later"
    assert results.read_page(as_of=NOW,filters={"q":"GGALD"})["total"]==1

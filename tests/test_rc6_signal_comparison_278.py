"""Native entry comparison, signal-vs-fill separation and causal PAPER follow-up."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from be_paper_engine import _atomic_admission_snapshot
import rc6_counterfactual_close as close
from rc6_counterfactual_learning import read_bounded
import rc6_decision_evidence_report as report
from rc6_counterfactual_profiles import DEFERRED_RECEIPT, materialize_deferred, frozen_profiles
from rc6_deferred_profile_capture_contract import defer_at_decision
from rc6_trader_dashboard.counterfactuals import profile_decisions
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_analytics import render
from test_decision_evidence_snapshots_rc6 import quote
from test_rc6_counterfactual_close import FIRST, NOW, add, source
from test_rc6_live_entry_profiles import scalping, spot


def insert(db, payload):
    db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
               (payload["decision_key"], payload["captured_at"], report._canonical_hash(payload), json.dumps(payload)))


def test_native_surprises_use_signal_instead_of_postdecision_gate(source, tmp_path):
    path, db = source
    def later(payload):
        spot(payload)
        payload["inputs_used"].pop(DEFERRED_RECEIPT)
        for key in ("signal_at", "decision_at"):
            payload[key] = payload["runtime"][key] = (FIRST + timedelta(seconds=3)).isoformat()
        defer_at_decision(payload)
    add(db, "hold", change=later)
    data = scalping(reason="VALIDATED_SCALPING_CANDIDATE", score=".70")
    insert(db, data)
    db.commit()
    with Store(path, now=FIRST) as store:
        assert not profile_decisions(Projection(store)).rows
    compact = report.build(db_path=path, as_of=FIRST)
    assert all(not r.get("profiles") for r in compact["decisions"])
    close.materialize(at=NOW)
    cut = close.read_page(as_of=NOW, offset=0)
    assert len(cut["rows"]) == 6
    rows = {r["decision_key"]: r for r in cut["decision_rows"]}
    assert rows["hold"]["aggressive_outcome"] == "WOULD_WARN"
    assert rows["hold"]["conservative_outcome"] == "WOULD_REJECT"
    signal = rows[data["decision_key"]]
    assert signal["factual_decision"] == "OBSERVED_NATIVE_SIGNAL"
    assert signal["aggressive_outcome"] == "WOULD_CONFIRM"
    assert signal["conservative_outcome"] == "WOULD_WARN"
    assert signal["paper_followup"] == {"state": "PAPER_ADMISSION_UNVERIFIED"}


def test_current_coverage_distinguishes_nominal_receipts_and_evaluable_profiles(source):
    path, db = source
    add(db, "hash", change=spot, wrong_hash=True)
    add(db, "old", at="2026-12-02T02:59:59.999999+00:00", change=spot)
    add(db, "future", at=NOW + timedelta(seconds=1), change=spot)
    add(db, "legacy")
    add(db, "options", change=lambda d: d["quote_used"].update(asset_class="OPCIONES"))
    add(db, "bonds", change=lambda d: d["quote_used"].update(asset_class="BONOS"))
    insert(db, scalping(reason="INSUFFICIENT_INTRADAY_POINTS", count=5))
    db.commit()
    with Store(path, now=FIRST) as store:
        assert not profile_decisions(Projection(store)).rows
    with pytest.raises(ValueError, match="DECISION_CLOCK_AFTER_CLOSE_CUT"):
        close.materialize(at=NOW)
    db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key='future'")
    db.commit()
    close.materialize(at=NOW)
    cut = close.read_page(as_of=NOW, offset=0)
    rows = {r["decision_key"]: r for r in cut["decision_rows"]}
    assert rows["hash"]["aggressive_reason"] == "DECISION_HASH_MISMATCH"
    assert rows["legacy"]["aggressive"] is None
    not_applicable = [r for r in cut["rows"] if r["decision_key"] in {"options", "bonds"}]
    assert len(not_applicable) == 6 and all(r["action"] is None and
        r["reason"] == "ENTRY_PROFILE_FAMILY_NOT_APPLICABLE" for r in not_applicable)
    assert all(r["entry_authority"] is False for r in cut["rows"])


def test_observation_veto_is_not_the_signal_veto_and_presignal_is_not_a_signal(source):
    path, db = source
    def observation(payload):
        spot(payload)
        inputs = payload["inputs_used"]
        inputs.pop(DEFERRED_RECEIPT)
        inputs.update(observed_signal={"action": "BUY", "entry_gate_trace": None},
                      entry_gate_trace={"stage": "OBSERVATION_ONLY", "first_veto": "OBSERVATION_ONLY"})
        inputs["candidate"]["score"] = ".77"
        defer_at_decision(payload)
        native = frozen_profiles(materialize_deferred(payload, NOW))
        assert native["signal_veto"] is None and native["first_veto"] == "OBSERVATION_ONLY"

    def presignal(payload):
        spot(payload)
        payload["signal_at"] = payload["runtime"]["signal_at"] = None
        payload["inputs_used"] = {"pre_signal_rejection": True,
            "entry_gate_trace": {"stage": "PRE_SIGNAL", "first_veto": "NOT_READY"}}
        defer_at_decision(payload)
        assert frozen_profiles(materialize_deferred(payload, NOW))["observed_action"] is None

    add(db, "obs", change=observation)
    add(db, "pre", change=presignal)
    db.commit()
    close.materialize(at=NOW)
    with Store(path, now=NOW) as store:
        rows = {r["decision_key"]: r for r in profile_decisions(Projection(store)).rows}
        assert rows["obs"]["factual_decision"] == "HOLD" and rows["obs"]["aggressive_outcome"] == "WOULD_CONFIRM"
        assert rows["pre"]["aggressive_outcome"] == "INSUFFICIENT_EVIDENCE"
        assert rows["pre"]["aggressive_reason"] == "NOT_READY"


def paired_ledger(db, *, scalp, closed_at=NOW - timedelta(hours=1)):
    """Construct a signal, its immutable admission and reconciled simulated fills."""
    stamp = FIRST.isoformat()
    admitted_at = (FIRST + timedelta(seconds=1)).isoformat()
    raw = scalping(reason="VALIDATED_SCALPING_CANDIDATE", score=".72") if scalp else None
    key = "SCALPING:AMAT:CEDEARS:BYMA:ARS:A-24HS:" + stamp if scalp else "spot"
    q = replace(quote(), symbol="AMAT" if scalp else "GGAL", asset_class="CEDEARS" if scalp else "ACCIONES",
                observed_at=stamp, book_at=stamp, trade_at=stamp)
    features = {"native_decision_key": key}
    if scalp:
        features.update(signal_snapshot_key=raw["decision_key"], signal_snapshot_sha256=report._canonical_hash(raw))
        insert(db, raw)
    atomic = _atomic_admission_snapshot(q, features, "PAPER-123", admitted_at, admitted_at, ".72")
    insert(db, atomic)
    if not scalp:
        def opening(payload):
            spot(payload)
            payload["decision"].update(final_result="OPENED_SIMULATED", paper_id="PAPER-123", action="BUY")
            inputs = payload["inputs_used"]
            inputs.pop(DEFERRED_RECEIPT)
            inputs.pop("entry_gate_trace")
            inputs["candidate"]["score"] = ".72"
            inputs.update(financial_admission_snapshot_sha256=report._canonical_hash(atomic),
                          financial_admission_snapshot_key=atomic["decision_key"])
            defer_at_decision(payload)
        add(db, key, change=opening)
    db.executescript("""
        DROP TABLE paper_positions;
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT,
            source TEXT,symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,features_json TEXT,
            opened_at TEXT, quantity TEXT,entry_price TEXT,entry_cost TEXT,exit_price TEXT,exit_cost TEXT,
            gross_pnl TEXT,close_reason TEXT);
        CREATE TABLE paper_fills(paper_id TEXT,source TEXT,side TEXT,filled_at TEXT,quantity TEXT,price TEXT,costs TEXT);
    """)
    db.execute("""INSERT INTO paper_positions VALUES('PAPER-123','CLOSED','-12',?,'TEST',?,?, 'BYMA','ARS','A-24HS',
        ?,?, '1','100','1','90','1','-10','END_OF_DAY')""",
        (closed_at.isoformat(), q.symbol, q.asset_class, json.dumps(features), admitted_at))
    db.execute("INSERT INTO paper_fills VALUES('PAPER-123','TEST','BUY_SIMULATED',?,'1','100','1')", (admitted_at,))
    db.execute("INSERT INTO paper_fills VALUES('PAPER-123','TEST','SELL_SIMULATED',?,'1','90','1')", (closed_at.isoformat(),))
    db.commit()


@pytest.mark.parametrize("scalp", [False, True])
@pytest.mark.parametrize("case", ["closed", "overnight", "mismatch", "fill_mismatch"])
def test_followup_exact_paper_fills_no_phantom_counterfactual_pnl(source, scalp, case):
    path, db = source
    paired_ledger(db, scalp=scalp, closed_at=NOW + timedelta(days=1) if case == "overnight" else NOW - timedelta(hours=1))
    if case == "mismatch":
        db.execute("UPDATE paper_positions SET currency='USD'")
    if case == "fill_mismatch":
        db.execute("UPDATE paper_fills SET price='99' WHERE side='SELL_SIMULATED'")
    db.commit()
    first = close.materialize(at=NOW)
    assert first["decisions"] == first["auxiliary"] == 1
    result = close.read_page(as_of=NOW, offset=0)
    assert all("net_pnl" not in r and r["entry_authority"] is False for r in result["rows"])
    row = result["decision_rows"][0]
    evidence = row["paper_followup"]
    assert row["aggressive"] == "CANDIDATE_OPEN" and row["conservative"] == "HOLD"
    if case == "closed":
        assert evidence["state"] == "PAPER_CLOSED" and evidence["net_pnl"] == "-12"
        assert evidence["paper_id"] == "PAPER-123" and evidence["currency"] == "ARS"
        with Store(path, now=NOW) as store:
            projection = Projection(store, {"channel": "profiles"})
            assert profile_decisions(projection).rows[0]["paper_followup"] == evidence
            html = render(projection, None, "contrafactuales")
            assert "-12 ARS" in html and "END_OF_DAY" in html and "Cierre PAPER conciliado" in html
    else:
        expected = "PAPER_OPEN_AT_CUT" if case == "overnight" else "PAPER_LEDGER_UNVERIFIED"
        assert evidence["state"] == expected and "net_pnl" not in evidence and "closed_at" not in evidence
    assert close.materialize(at=NOW + timedelta(seconds=1))["revision"] == first["revision"]


def test_receipt_pagination_and_clock_exclusion_are_consistent_across_readers(source):
    path, db = source
    def after_signal(payload):
        spot(payload)
        payload["runtime"]["signal_started_at"] = (FIRST + timedelta(seconds=1)).isoformat()
    def stale_legacy(payload):
        after_signal(payload)
        payload["inputs_used"].pop(DEFERRED_RECEIPT)
        payload["quote_used"]["book_at"] = (FIRST + timedelta(seconds=2)).isoformat()
    add(db, "hold", change=spot)
    add(db, "bad-start", change=after_signal)
    add(db, "bad-price", change=stale_legacy)
    for key in range(6):
        add(db, key)
    db.commit()
    close.materialize(at=NOW)
    with Store(path, now=NOW) as store:
        page = profile_decisions(Projection(store))
        assert page.total == 9 and len(page.rows) == 9
        rows = {r["decision_key"]: r for r in page.rows}
        assert rows["bad-start"]["aggressive"] is None
        assert rows["bad-price"]["aggressive"] is None
        assert rows["hold"]["aggressive"] == "CANDIDATE_OPEN"
    rows = {r["decision_key"]: r for r in report.build(db_path=path, as_of=NOW)["decisions"]}
    for key in ("bad-start", "bad-price"):
        assert not rows[key].get("profiles")


def test_scalping_admission_gate_is_not_counted_as_second_signal(source):
    _, db = source
    data = scalping(reason="VALIDATED_SCALPING_CANDIDATE", score=".7")
    insert(db, data)

    def gate(payload):
        payload["decision"].update(final_result="BLOCKED", symbol="AMAT", reason="PATRIMONIAL_ADMISSION_REJECTED")
        payload["runtime"] = {"real_money_authorized": False, "execution_mode": "PRODUCTION_PAPER_SIMULATED"}
        payload["quote_used"].update(symbol="AMAT", asset_class="CEDEARS")
        payload["inputs_used"].update(execution_style="SCALPING_PAPER",
            signal_snapshot_key=data["decision_key"], signal_snapshot_sha256=report._canonical_hash(data))

    add(db, "SCALPING:AMAT:CEDEARS:BYMA:ARS:A-24HS:" + FIRST.isoformat(), change=gate)
    db.commit()
    receipt = close.materialize(at=NOW)
    assert receipt["auxiliary"] == 1 and receipt["decisions"] == 1
    cut = close.read_page(as_of=NOW, offset=0)
    assert cut["total"] == 3
    followup = cut["decision_rows"][0]["paper_followup"]
    assert followup["state"] == "PAPER_BLOCKED" and followup["reason"] == "PATRIMONIAL_ADMISSION_REJECTED"
    assert "net_pnl" not in followup


@pytest.mark.parametrize("case", ["quota", "observe", "wrong_currency", "previous_cycle", "ambiguous",
                                   "wrong_trade", "partial", "future", "missing_fill", "repeated", "another_book"])
def test_scalping_early_admission_requires_one_exact_completed_cycle(source, case):
    from rc6_iol_intraday import SOURCE

    path, db = source
    data = scalping(reason="VALIDATED_SCALPING_CANDIDATE", score=".70")
    for point in data["inputs_used"]["entry_signal_inputs"]["price_samples"]:
        point["source"] = SOURCE
    insert(db, data)
    if case == "another_book":
        other = json.loads(json.dumps(data))
        book = (FIRST - timedelta(seconds=1)).isoformat()
        other["decision_key"] = data["decision_key"][:-len(FIRST.isoformat())] + book
        other["inputs_used"][DEFERRED_RECEIPT]["decision_key"] = other["decision_key"]
        other["quote_used"]["book_at"] = book
        insert(db, other)
    db.execute("""CREATE TABLE intraday_scalping_iol_cycles(
        attempted_at TEXT PRIMARY KEY,completed_at TEXT,evaluated_count INTEGER,detail TEXT)""")

    def stamp(at):
        return at.isoformat(timespec="microseconds")

    key = ["AMAT", "CEDEARS", "BYMA", "USD" if case == "wrong_currency" else "ARS", "A-24HS"]
    at = FIRST - timedelta(microseconds=1) if case == "previous_cycle" else FIRST
    trade = FIRST - timedelta(seconds=1) if case == "wrong_trade" else FIRST
    completed = NOW + timedelta(seconds=1) if case == "future" else FIRST + timedelta(seconds=1)
    reason = {"observe": "OBSERVE_ONLY", "missing_fill": "OPENED_SIMULATED"}.get(case, "SCALPING_POSITION_LIMIT")
    attempted = stamp(FIRST - timedelta(seconds=2))
    cycle = dict(source=SOURCE, attempted_at=attempted, evaluated_at=stamp(at),
                 incomplete=case == "partial", evaluated=[key], prioritized_count=1, evaluated_count=1,
                 variant_results=[dict(identity=key, result="EVALUATED", admission_result=reason, local_trade_at=stamp(trade))])
    if case == "repeated":
        cycle["variant_results"] *= 2
    db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,1,?)", (attempted, stamp(completed), json.dumps(cycle)))
    if case == "ambiguous":
        cycle["attempted_at"] = stamp(FIRST - timedelta(seconds=1))
        db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,1,?)",
                   (cycle["attempted_at"], stamp(completed), json.dumps(cycle)))
    db.commit()
    close.materialize(at=NOW)
    cut = close.read_page(as_of=NOW, offset=0)
    row = cut["decision_rows"][0]
    assert row["native_profile"]["observed_action"] == "BUY_CANDIDATE"
    assert row["factual_decision"] == "OBSERVED_NATIVE_SIGNAL"
    assert row["aggressive"] == "CANDIDATE_OPEN" and row["conservative"] == "HOLD"
    followup = row["paper_followup"]
    if case in ("quota", "observe"):
        assert followup["state"] == "SCALPING_PROMOTION_RECORDED" and followup["reason"] == reason
        assert len(followup["cycle_sha256"]) == 64 and followup["as_of"] == stamp(completed)
        with Store(path, now=NOW) as store:
            html = render(Projection(store, {"channel": "profiles"}), None, "contrafactuales")
            assert reason in html
            assert ("Cupo de posiciones de Scalping completo" in html) == (case == "quota")
    else:
        assert followup == {"state": "PAPER_ADMISSION_UNVERIFIED"}
    assert "net_pnl" not in followup and "paper_id" not in followup

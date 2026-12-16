"""Regression for postclose source churn, bounded native publication and safety."""
from datetime import timedelta
import json

import pytest

import rc6_decision_evidence_report as reports
import rc6_iol_daily_eod as daily
import rc6_postclose_source_contract as source
import rc6_scalping_retrospective as scalp
from tests.test_rc6_iol_daily_eod import AT, AAPL, GGAL, Client, database
from tests.test_rc6_postclose_retrospective_wiring import AT as CLOSE, native_close, native_rows


def test_catalog_rotation_does_not_revoke_an_unchanged_operated_bar(tmp_path, monkeypatch):
    db = database(tmp_path, monkeypatch, (GGAL, AAPL), operated=(GGAL,))
    daily.collect(db_path=db, now=AT, client=Client(), max_steps=1)
    old = source.postclose_eod_receipt(AT, db_path=db)
    later = AT + timedelta(seconds=5)
    daily.collect(db_path=db, now=later, client=Client(later))
    new = source.postclose_eod_receipt(later, db_path=db)
    assert source.verified_current_source(old, AT) and source.verified_current_source(new, later)
    assert old["verified_native_series"] == new["verified_native_series"] == 1
    assert old["source_detail_sha256"] != new["source_detail_sha256"]
    assert old["required_native_sha256"] == new["required_native_sha256"]
    assert source.same_close_source(old, new)
    for field, other in (("required_native_sha256", "c"*64), ("required_native_sha256", None),
                         ("source_sha", "b"*40), ("source_success_at", later.isoformat()),
                         ("paper_dataset_id", "different"), ("session", "2026-12-03"),
                         ("required_native_series", 2), ("verified_native_series", 0)):
        assert not source.same_close_source(old, {**new, field: other}), field
    wire = daily._read(daily.receipt_path(db))
    key = next(k for k, v in wire["targets"].items() if v["required"])
    wire["entries"][key]["capture_sha256"] = "0"*64
    wire["receipt_sha256"] = daily.digest({k:v for k,v in wire.items() if k != "receipt_sha256"})
    daily._write(daily.receipt_path(db), wire)
    bad = source.postclose_eod_receipt(later, db_path=db)
    assert not source.verified_current_source(bad, later)
    assert not source.same_close_source(new, bad)


def test_receipt_switch_advances_only_a_live_cut_within_same_day(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, (GGAL,))
    next_cut = AT + timedelta(milliseconds=30)
    daily.collect(db_path=path, now=next_cut, client=Client(next_cut))
    reads = []

    def reader(at):
        reads.append(at)
        return source.postclose_eod_receipt(at, db_path=path)

    for clock in (None, lambda: AT, lambda: AT + timedelta(days=1)):
        cut, result = source.observe_close_source(AT, reader, clock)
        assert cut == AT and not source.verified_current_source(result, cut)
    assert reads == [AT]*3
    cut, result = source.observe_close_source(AT, reader, lambda: next_cut)
    assert reads[3:] == [AT, next_cut] and cut == next_cut
    assert source.verified_current_source(result, cut)
    assert not source.verified_current_source(result, AT)


def test_normal_close_resumes_durable_census_after_publication_timeout(native_close, tmp_path, monkeypatch):
    db, store, snapshot = native_close
    before = native_rows(store)
    original, confirm = scalp.materialize_until_complete, scalp._confirm_publication
    calls, completed = [], []

    def traced(**options):
        calls.append(options)
        return original(**options)

    def interrupted(out, run, report, digest, deadline):
        completed.append((run["id"], run["candidate_scanned"], run["cycle_scanned"]))
        if len(completed) == 1:
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
        return confirm(out, run, report, digest, deadline)

    monkeypatch.setattr(scalp, "materialize_until_complete", traced)
    monkeypatch.setattr(scalp, "_confirm_publication", interrupted)
    result = reports.publish(db_path=db, root=tmp_path/"recovered", postclose=True,
                             source_at=CLOSE, snapshot_path=snapshot)
    assert result["scalping"]["state"] == "OBSERVED" and result["scalping"]["resumed_after_timeout"]
    assert len(completed) == 2 and completed[0] == completed[1] and completed[0][1:] == (2, 1)
    assert all(c["at"] == CLOSE and c["publication_reserve_seconds"] == scalp.MAX_PUBLICATION_RESERVE for c in calls)
    assert [c["budget_seconds"] for c in calls] == [45, 20]
    assert native_rows(store) == before


@pytest.mark.parametrize("error,attempts", [("SCALPING_RETROSPECTIVE_TIME_BUDGET", 2),
                                            ("SCALPING_RETROSPECTIVE_SOURCE_REPLACED", 1)])
def test_postclose_never_suppresses_a_failed_retry_or_source_change(error, attempts):
    called = []

    def broken(**kw):
        called.append(kw)
        raise ValueError(error)

    with pytest.raises(ValueError, match=error):
        reports._close_scalping(materialize=broken, reserve=scalp.MAX_PUBLICATION_RESERVE, at=CLOSE)
    assert len(called) == attempts


def test_failed_window_is_archived_and_late_evidence_is_independent(tmp_path, monkeypatch):
    import sqlite3
    import rc6_snapshot as snapshots
    import rc6_postclose_review as reviews
    import rc6_postclose_recovery as repair
    db = database(tmp_path, monkeypatch, (GGAL,))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
    paths = {k:tmp_path/(k+".json") for k in ("snapshot","review","decision","alternatives")}
    monkeypatch.setattr(repair, "inputs", lambda path: paths)
    scheduled, later = AT-timedelta(minutes=5), AT+timedelta(minutes=50)
    daily.collect(db_path=db, now=scheduled, client=Client(scheduled))

    def write(cut, blocked):
        src = source.postclose_eod_receipt(cut, db_path=db)
        snapshot = snapshots.build_snapshot("postclose", cut, {
            "state":{"mode":"PRODUCTION_PAPER","real_orders_sent":0}}, eod_source=src)
        review = reviews.build_review(snapshot, cut+timedelta(seconds=1))
        decision = dict(generated_at=(cut+timedelta(seconds=2)).isoformat(),
                        read_only=True, real_orders_authorized=False,
                        postclose_eod_source=src, postclose_report_status="VERIFIED",
                        learning_production_state="BLOCKED" if blocked else "COMPLETE",
                        scalping=({"state":"BLOCKED","reason":"SCALPING_RETROSPECTIVE_TIME_BUDGET"} if blocked
                                  else {"state":"OBSERVED","coverage":{"all_retained_rows_scanned":True}}))
        for name, item in (("snapshot",snapshot),("review",review),("decision",decision),("alternatives",decision)):
            paths[name].write_text(json.dumps(item))
        return repair.fingerprint(repair.read_files(paths, db))

    failed = write(scheduled, True)
    for bad in ("0"*64, "../bad"):
        with pytest.raises(ValueError):
            repair.attest(db, later, bad)
    with pytest.raises(ValueError):
        repair.attest(db, scheduled, failed)
    assert repair.attest(db, later, failed)["on_time"] is False
    replay = write(later, False)
    release = dict(candidate_sha="a"*40,recorded_at=AT.isoformat())
    now = later + timedelta(seconds=4)
    info = repair.attest(db, now, failed, release=release)
    assert info["failed_sha256"] == failed != replay == info["recovered_sha256"]
    assert info == repair.attest(db, now, failed, release=release)
    for changed, stamp in ((release,now+timedelta(days=1)), ({**release,"candidate_sha":"f"*40},now)):
        with pytest.raises(ValueError):
            repair.attest(db, stamp, failed, release=changed)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError):
        repair.attest(db, now, failed, release=release)


def test_recovery_uses_real_time_and_never_creates_a_punctual_observation(monkeypatch):
    import rc6_postclose_recovery as repair
    import rc6_validation_publish as campaign
    import rc6_validation_projection as projection
    from tests.test_rc6_postclose_validation_publish import Campaign, RELEASE, PROOF_SOURCE, ledger_path

    case = Campaign()
    case.setUp()
    try:
        now = case.now + timedelta(hours=1)
        case.mark_session(now)
        proof = {**RELEASE, "source":PROOF_SOURCE, "observed_at":now.isoformat(), "rootless_pair":True,
                 "startup_verified":True, "orders_guard":"BLOCKED","data_free_bytes":20*2**30,"docker_free_bytes":20*2**30}
        options = dict(now=now,db_path=case.db,root=case.root)
        assert campaign.publish(proof, **options)["state"] == "NOT_DUE"
        token = "d"*64
        with pytest.raises((ValueError, OSError)):
            campaign.publish(proof, failed_sha256=token, **options)
        receipt = {"kind":"POSTCLOSE_RECOVERY","failed_sha256":token,"on_time":False}
        monkeypatch.setattr(repair, "attest", lambda *a,**kw:receipt)
        with pytest.raises(ValueError):
            campaign.publish({**proof,"orders_guard":None}, failed_sha256=token, **options)
        assert campaign.publish(proof, failed_sha256=token, **options)["records"] == 12
        result = projection.read(case.root, now=now)
        assert result["generated_at"] == now.isoformat() and result["recovery"] == receipt
        assert result["milestones"]["M4"]["criteria_evidence"]["multiple sessions"]["status"] != "VERIFICADO"
        before = ledger_path(case.root).read_bytes()
        assert campaign.publish(proof, failed_sha256=token, **options)["state"] == "UNCHANGED"
        assert ledger_path(case.root).read_bytes() == before
    finally:
        case.doCleanups()

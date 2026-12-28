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

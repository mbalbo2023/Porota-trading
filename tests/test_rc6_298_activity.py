"""#298. A missing session is unknown even when the threshold can be proved."""

from copy import deepcopy

import pytest

from rc6_dynamic_universe.tradeability import (
    freeze_preopen, freeze_preopen_owned, rank_tradeability,
)
from tests.test_rc6_dynamic_tradeability import (
    CUT, FROZEN, OPEN, audited_sessions, daily, instrument, quotes,
)


def _rank(history, *, books=None, asset=None, sessions=None, **kwargs):
    asset = asset or instrument()
    return rank_tradeability(
        [asset], history, quotes(asset) if books is None else books,
        cutoff=CUT, sessions=audited_sessions() if sessions is None else sessions, **kwargs)


@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS"])
def test_missing_last_day_stays_unknown_but_cannot_reverse_either_threshold(family):
    asset = instrument(family=family)
    row = _rank(daily(asset)[:-1], asset=asset)["rows"][0]
    assert row["tradeable"] and not row["directional_authority"]
    for window in (5, 20):
        component = row["components"][f"activity{window}"]
        assert component["value"] is None and component["status"] == "NO_VERIFICADO"
        assert component["active_sessions"] == component["observed_sessions"] == window - 1
        assert component["lower_bound"] == (window - 1) / window
        assert component["upper_bound"] == 1
        assert row["score_components"][f"activity{window}"] == component["lower_bound"]


def test_thresholds_are_inclusive_and_require_both_windows_without_duplicate_days():
    series = daily(instrument())
    rows = series[:7] + series[-3:]
    assert _rank(rows)["rows"][0]["tradeable"]
    for sample in (rows[1:] + rows[-1:], series[:8] + series[-2:]):
        row = _rank(sample)["rows"][0]
        assert row["reason_codes"] == ["INSUFFICIENT_ACTIVITY_EVIDENCE"]
    for key, threshold in (("min_activity5", 0.61), ("min_activity20", 0.51)):
        assert not _rank(rows, config={key: threshold})["rows"][0]["tradeable"]
    incomplete = _rank(series, sessions=audited_sessions()[1:])["rows"][0]
    assert "lower_bound" not in incomplete["components"]["activity20"]
    assert not incomplete["tradeable"]


def test_upper_bound_can_prove_low_but_missing_sessions_do_not_prove_no_trades():
    series = daily(instrument())[:-1]
    for record in series[-4:]:
        record.update(volume=0, trades=0, turnover=0)
    row = _rank(series)["rows"][0]
    assert row["components"]["activity5"]["upper_bound"] == 0.2
    assert row["reason_codes"] == ["LOW_ACTIVITY"]


def test_matched_trade_witnesses_never_supply_missing_depth_or_daily_volume():
    asset = instrument()
    history = [{**asset, "session": r["session"], "observed_at": r["observed_at"],
                "published_at": r["published_at"], "activity_only": True,
                "source": "IOL_REST_MATCHED_TRADE"} for r in daily(asset)[-10:]]
    books = [dict(q, depth_unit="NO_VERIFICADO") for q in quotes(asset)]
    row = _rank(history, books=books)["rows"][0]
    assert row["reason_codes"] == ["DEPTH_NO_VERIFICADO", "LIQUIDITY_UNITS_NO_VERIFICADO"]
    assert not row["tradeable"] and row["components"]["median_volume"]["value"] is None


def test_daily_knowledge_does_not_retime_books_or_grant_later_trades():
    asset = instrument()
    delayed = dict(daily(asset)[-1], observed_at="2026-10-02T18:05:08-03:00", published_at=FROZEN)
    late_book = dict(quotes(asset)[0], published_at=FROZEN)
    late_trade = dict(delayed, activity_only=True, source="IOL_REST_MATCHED_TRADE")
    next_day = dict(delayed, observed_at="2026-10-05T10:14:00-03:00")
    too_late = dict(delayed, published_at="2026-10-05T13:15:00.000001+00:00")
    sample = [delayed, too_late, late_trade, next_day]
    strict = _rank(sample)
    assert strict["rows"][0]["provenance"]["history_rows"] == 0
    report = _rank(sample, books=quotes(asset) + [late_book], knowledge_cutoff=FROZEN)
    proof = report["rows"][0]["provenance"]
    assert report["cutoff"] == CUT and report["knowledge_cutoff"] == FROZEN
    assert report["rejected_future_count"] == 4
    assert proof["history_rows"] == 1 and proof["observation_rows"] == 3
    assert proof["evidence"][0]["observed_at"] == delayed["observed_at"]
    args = dict(frozen_at=FROZEN, session_open=OPEN, capacity_fingerprint="test")
    assert freeze_preopen(report, **args).to_dict() == freeze_preopen_owned(report, **args)
    forged = deepcopy(report)
    forged["rows"][0]["provenance"]["evidence"][1].update(published_at=FROZEN, kind="DAILY")
    with pytest.raises(ValueError, match="PREOPEN_FUTURE_EVIDENCE_REJECTED"):
        freeze_preopen(forged, **args)
    with pytest.raises(ValueError, match="PREOPEN_KNOWLEDGE_CLOCK_MISMATCH"):
        freeze_preopen(_rank(sample, knowledge_cutoff=OPEN), **args)
    with pytest.raises(ValueError, match="PREOPEN_KNOWLEDGE_BEFORE_CUTOFF"):
        _rank(sample, knowledge_cutoff="2026-10-02T19:59:59+00:00")

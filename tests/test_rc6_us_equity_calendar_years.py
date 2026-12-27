"""Official regular-equity session dates only; all tests use local evidence."""
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import am_us_equity_calendar_rc6 as us
import rc6_iol_daily_eod as eod
import rc6_local_eod_history as local_eod


NY = ZoneInfo("America/New_York")
AR = ZoneInfo("America/Argentina/Buenos_Aires")
CLOSED_2026 = {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03",
               "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07",
               "2026-11-26", "2026-12-25"}
EARLY_2026 = {"2026-11-27", "2026-12-24"}
# Independently reviewed official NYSE and Nasdaq regular-equity schedule.
CLOSED_2027 = {"2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26",
               "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
               "2027-11-25", "2027-12-24"}
EARLY_2027 = {"2027-11-26"}


def all_days(year):
    current = date(year, 1, 1)
    while current.year == year:
        yield current
        current += timedelta(days=1)


@pytest.mark.parametrize("year,closed,early", [(2026, CLOSED_2026, EARLY_2026),
                                                (2027, CLOSED_2027, EARLY_2027)])
def test_exact_full_regular_year_and_unchanged_status_schema(year, closed, early):
    for day in all_days(year):
        business = day.weekday() < 5 and day.isoformat() not in closed
        assert us.us_equity_business_day(day) is business
        session = us.us_equity_regular_session(day)
        start, end = (time(9, 30), time(13) if day.isoformat() in early else time(16))
        expected = {
            "market": "US_EQUITY", "audited_year": year,
            "policy": "FAIL_CLOSED_OUTSIDE_REGULAR_US_SESSION",
        }
        if not business:
            assert session is None
            phase = "WEEKEND" if day.weekday() >= 5 else "HOLIDAY"
            assert us.calendar_status(datetime.combine(day, time(12), NY)) == {
                **expected, "phase": phase, "open_for_cedear_entries": False}
        else:
            assert session == (datetime.combine(day, start, NY), datetime.combine(day, end, NY))
            opening, closing = session
            for at, phase in ((opening-timedelta(microseconds=1), "PREOPEN"),
                              (opening, "OPEN"), (closing-timedelta(microseconds=1), "OPEN"),
                              (closing, "CLOSED")):
                assert us.us_equity_phase(at) == phase
                assert us.calendar_status(at) == {
                    **expected, "phase": phase, "open_for_cedear_entries": phase == "OPEN"}


@pytest.mark.parametrize("stamp,expected", [
    ("2027-03-12T14:29:59+00:00", "PREOPEN"), ("2027-03-12T14:30:00+00:00", "OPEN"),
    ("2027-03-15T13:29:59+00:00", "PREOPEN"), ("2027-03-15T13:30:00+00:00", "OPEN"),
    ("2027-03-15T20:00:00+00:00", "CLOSED"),
    ("2027-11-05T13:30:00+00:00", "OPEN"), ("2027-11-08T14:30:00+00:00", "OPEN"),
    ("2027-11-26T17:59:59+00:00", "OPEN"), ("2027-11-26T18:00:00+00:00", "CLOSED"),
    ("2027-12-24T16:00:00+00:00", "HOLIDAY"),
])
def test_us_clock_uses_new_york_tz_dst_and_exact_close(stamp, expected):
    assert us.us_equity_phase(datetime.fromisoformat(stamp)) == expected


@pytest.mark.parametrize("year", [2025, 2028, 2030])
def test_unknown_year_weekday_and_weekend_fail_closed(year):
    for day in (date(year, 1, 1), date(year, 1, 4)):
        at = datetime.combine(day, time(12), NY)
        assert not us.us_equity_business_day(day)
        assert us.us_equity_regular_session(day) is None
        assert us.us_equity_phase(at) == "UNAUDITED_YEAR"
        assert us.calendar_status(at) == {"market": "US_EQUITY", "audited_year": None,
                                          "phase": "UNAUDITED_YEAR", "open_for_cedear_entries": False,
                                          "policy": "FAIL_CLOSED_OUTSIDE_REGULAR_US_SESSION"}
        assert us.cedear_opening_gate("CEDEARS", at) == (False, "CEDEAR_UNDERLYING_US_UNAUDITED_YEAR")


@pytest.mark.parametrize("value", [None, "2027-01-18", datetime(2027, 1, 18, 12)])
def test_business_day_requires_exact_date_not_inadvertent_datetime(value):
    assert us.us_equity_business_day(value) is False
    assert us.us_equity_regular_session(value) is None


def test_naive_clock_cannot_admit_us_entry():
    at = datetime(2027, 1, 4, 12)
    assert us.us_equity_phase(at) == "CLOCK_UNVERIFIED"
    assert us.calendar_status(at)["audited_year"] is None
    assert us.cedear_opening_gate("CEDEAR", at) == (False, "CEDEAR_UNDERLYING_US_CLOCK_UNVERIFIED")


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
@pytest.mark.parametrize("stamp,session", [
    ("2027-01-01T12:00:00-05:00", "2026-12-31"),
    ("2027-01-04T15:59:59-05:00", "2026-12-31"),
    ("2027-01-04T16:00:00-05:00", "2027-01-04"),
    ("2027-07-05T16:30:00-04:00", "2027-07-02"),
    ("2027-11-26T12:59:59-05:00", "2027-11-24"),
    ("2027-11-26T13:00:00-05:00", "2027-11-26"),
    ("2027-12-24T16:30:00-05:00", "2027-12-23"),
])
def test_iol_latest_completed_session_cross_year_and_early_close(market, stamp, session):
    assert eod.latest_complete_session(datetime.fromisoformat(stamp), market) == date.fromisoformat(session)


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
def test_iol_source_close_uses_exact_regular_equity_family_and_day(market):
    close = eod._source_close(date(2027, 11, 26), "ACCIONES", market)
    assert close.isoformat() == "2027-11-26T13:00:00-05:00"
    assert eod._source_close(date(2027, 7, 2), "ETFS", market).isoformat() == "2027-07-02T16:00:00-04:00"
    for day, family in ((date(2027, 12, 24), "ACCIONES"), (date(2028, 1, 3), "ACCIONES"),
                        (date(2027, 11, 26), "OPCIONES"), (date(2027, 7, 2), "CEDEARS")):
        with pytest.raises(ValueError, match="IOL_EOD_SESSION_UNVERIFIED"):
            eod._source_close(day, family, market)
    with pytest.raises(ValueError, match="IOL_EOD_CALENDAR_UNVERIFIED"):
        eod.latest_complete_session(datetime.fromisoformat("2028-01-01T12:00:00-05:00"), market)
    with pytest.raises(ValueError, match="IOL_EOD_SESSION_UNVERIFIED"):
        eod.latest_complete_session(datetime.fromisoformat("2026-01-01T12:00:00-05:00"), market)


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
@pytest.mark.parametrize("family", ["ACCIONES", "ETFS"])
def test_local_eod_regular_window_projection_uses_same_aware_clock(market, family):
    series = SimpleNamespace(market=market, asset_class=family, currency="USD", settlement="A-24HS")
    for day, opened, closed in ((date(2027, 3, 12), time(11, 30), time(18)),
                                (date(2027, 3, 15), time(10, 30), time(17)),
                                (date(2027, 11, 26), time(11, 30), time(15))):
        window = local_eod._sample_session(series, day)
        assert (window.regular_open, window.regular_close) == (opened, closed)
    for day in (date(2027, 12, 24), date(2027, 11, 25), date(2028, 1, 3)):
        assert local_eod._sample_session(series, day) is None
    series.currency = "ARS"
    assert local_eod._sample_session(series, date(2027, 11, 26)) is None


def test_us_calendar_is_not_byma_paper_or_market_wide_learning_admission(tmp_path):
    import ak_byma_calendar as byma
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_shadow_runtime.learning_clock import workload_reason, fresh_phase_run_scope, postclose_session
    from scripts.rc6_source_cycle_dispatch import phase_status

    open_ar = datetime(2027, 1, 4, 13, tzinfo=AR)
    assert us.cedear_opening_gate("CEDEARS", open_ar) == (True, "")  # US component only
    assert byma.ANIOS_AUDITADOS == frozenset({2026})
    assert byma_paper_spot_phase(open_ar) == "CLOSED"
    assert phase_status(open_ar, "open") == (False, "CALENDAR_YEAR_UNVERIFIED")
    assert workload_reason(open_ar) == "UNAUDITED_CALENDAR"
    assert fresh_phase_run_scope(open_ar) is None
    postclose = datetime(2027, 1, 4, 18, 25, tzinfo=AR)
    assert postclose_session(postclose) is None
    assert fresh_phase_run_scope(postclose) is None
    with pytest.raises(ValueError, match="IOL_EOD_CALENDAR_UNVERIFIED"):
        eod.latest_complete_session(postclose, "BCBA")
    source, target = tmp_path / "never-read.sqlite", tmp_path / "never-write.sqlite"
    result = local_eod.consolidate(source, target, as_of=postclose)
    assert result["state"] == "BLOCKED" and result["reason"] == "CALENDAR_UNVERIFIED"
    assert not source.exists() and not target.exists()


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
@pytest.mark.parametrize("received,day,closing", [
    ("2027-01-01T12:00:00-05:00", "2026-12-31", "2026-12-31T16:00:00-05:00"),
    ("2027-11-26T13:01:00-05:00", "2027-11-26", "2027-11-26T13:00:00-05:00"),
])
def test_native_daily_capture_is_cross_year_or_early_close_but_not_entry_authority(market, received, day, closing):
    at = datetime.fromisoformat(received)
    session = date.fromisoformat(day)
    close = datetime.fromisoformat(closing)
    asset = {"symbol": "EXAMPLE", "market": market, "type": "ETFS", "currency": "USD",
             "observed_at": at.isoformat()}
    bar = {"date": day, "time": int(close.timestamp()), "open": 100, "high": 109,
           "low": 89, "close": 96, "volume": 874113}
    envelope = {"symbol": "EXAMPLE", "market": market, "total_bars": 1, "bars": [bar]}
    observed = eod.market_capture(asset, envelope, session, received_at=at)
    assert observed["session"] == day and observed["state"] == "NATIVE_BAR_OBSERVED"
    assert observed["bar"]["close"] == "96"
    assert observed["readiness"] == "NONE" and observed["density_authority"] is False
    assert observed["settlement"] == "UNREPORTED"
    # One second before the official close cannot become a native daily bar.
    before_close = {**bar, "time": bar["time"]-1}
    with pytest.raises(ValueError):
        eod.market_capture(asset, {**envelope, "bars": [before_close]}, session, received_at=at)

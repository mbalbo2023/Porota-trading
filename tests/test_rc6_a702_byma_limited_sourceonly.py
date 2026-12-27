"""Selected A702/A777/A809b HISTORY contracts; no collector or PAPER extension.

All dates and empty-history expectations are hand-derived. These tests use
real pure production functions, never provider requests or a live database.
"""

from datetime import date, datetime, timezone
import hashlib
import importlib.util
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import ak_byma_calendar as calendar
import co_market_sessions_hf6 as sessions
from rc6_local_eod_history import consolidate, RESERVE
from tests.fixtures.rc6_local_eod import source


ART = ZoneInfo("America/Argentina/Buenos_Aires")


def source_session(day, settlement="A-24HS"):
    return sessions.byma_source_session_for(day, market="BYMA", family="ACCIONES", settlement=settlement)


def test_history_source_nov6_t1_without_inventing_ci_session():
    day = date(2026, 11, 6)
    assert source_session(day).regular_close.hour == 17
    assert source_session(day, "CI") is None
    assert not calendar.es_dia_habil_operativo(day)


@pytest.mark.parametrize("day,hour,minute,due", [
    (6, 17, 30, False), (6, 18, 10, False), (6, 18, 15, False),
    (9, 12, 0, False), (10, 12, 0, False),
    (11, 17, 0, False), (11, 17, 30, False), (11, 18, 10, False),
    (11, 18, 15, True),
])
def test_local_eod_waits_for_operational_day_and_publication_floor(source, tmp_path, day, hour, minute, due):
    at = datetime(2026, 11, day, hour, minute, tzinfo=ART)
    with source.connect() as db:
        db.execute("UPDATE observer_state SET heartbeat_at=?", (at.isoformat(),))
    cold = tmp_path / "cold.db"
    result = consolidate(source.path, cold, as_of=at, free_bytes=RESERVE)
    assert result["state"] == ("LOCAL_EOD_READY" if due else "NOT_DUE")
    assert result["provider_requests"] == 0
    assert result["coverage_state"] == "PARTIAL"
    if not due:
        assert result["reason"] == "POSTCLOSE_WINDOW_REQUIRED"
        assert not cold.exists()
    else:
        assert result["imported"] == 0  # a floor is not a market history receipt


@pytest.mark.parametrize("at,due", [
    (datetime(2026, 10, 30, 17, 14, 59, 999999, tzinfo=ART), False),
    (datetime(2026, 10, 30, 17, 15, tzinfo=ART), True),
    (datetime(2026, 11, 2, 18, 14, 59, 999999, tzinfo=ART), False),
    (datetime(2026, 11, 2, 18, 15, tzinfo=ART), True),
    (datetime(2026, 11, 6, 18, 14, 59, 999999, tzinfo=ART), False),
    (datetime(2026, 11, 11, 18, 14, 59, 999999, tzinfo=ART), False),
    (datetime(2026, 11, 11, 21, 15, tzinfo=timezone.utc), True),
])
def test_native_eod_floor_boundary_and_utc_equivalence(source, tmp_path, at, due):
    with source.connect() as db:
        db.execute("UPDATE observer_state SET heartbeat_at=?", (at.isoformat(),))
    result = consolidate(source.path, tmp_path / "cold.db", as_of=at, free_bytes=RESERVE)
    assert result["state"] == ("LOCAL_EOD_READY" if due else "NOT_DUE")


@pytest.mark.parametrize("at", [datetime(2026, 11, 11, 18, 20), date(2026, 11, 11), None, "2026-11-11"])
def test_eod_rejects_naive_clock_instead_of_host_tz_guess(tmp_path, at):
    with pytest.raises((TypeError, ValueError)):
        consolidate(tmp_path / "missing.db", tmp_path / "cold.db", as_of=at, free_bytes=RESERVE)
    assert not (tmp_path / "cold.db").exists()


def test_history_does_not_invent_unaudited_source_sessions(tmp_path):
    at = datetime(2027, 11, 11, 20, tzinfo=ART)
    assert source_session(at.date()) is None
    assert source_session(date(2025, 12, 31)) is None
    result = consolidate(tmp_path / "missing.db", tmp_path / "cold.db", as_of=at, free_bytes=RESERVE)
    assert (result["state"], result["reason"]) == ("BLOCKED", "CALENDAR_UNVERIFIED")
    assert not (tmp_path / "cold.db").exists()


# Exact held-out dates from the audited 20 ordinary BYMA source sessions as
# of Nov 11. These assert eligibility, not a synthetic history readiness flag.
TWENTY_SESSIONS_WITHOUT_NOV6 = [
    "2026-11-11", "2026-11-05", "2026-11-04", "2026-11-03", "2026-11-02",
    "2026-10-30", "2026-10-29", "2026-10-28", "2026-10-27", "2026-10-26",
    "2026-10-23", "2026-10-22", "2026-10-21", "2026-10-20", "2026-10-19",
    "2026-10-16", "2026-10-15", "2026-10-14", "2026-10-13", "2026-10-09",
]


@pytest.mark.parametrize("settlement", ["T+1", "A-24HS", "T1", "24HS", "CI", "INMEDIATA", "T0"])
def test_audited_source_session_corpus_distinguishes_nov6(settlement):
    assert all(source_session(date.fromisoformat(day), settlement) is not None
               for day in TWENTY_SESSIONS_WITHOUT_NOV6)
    assert (source_session(date(2026, 11, 6), settlement) is not None) is (
        settlement in {"T+1", "A-24HS", "T1", "24HS"})


@pytest.mark.parametrize("settlement", ["UNKNOWN", None, "", "BOGUS", 1])
def test_source_only_session_cannot_certify_unverified_settlement(settlement):
    assert source_session(date(2026, 11, 6), settlement) is None


@pytest.mark.parametrize("family,settlement,expected", [
    ("ACCIONES", "A-24HS", "LIMITED_T1_SOURCE_ONLY"),
    ("ACCIONES", "T+1", "LIMITED_T1_SOURCE_ONLY"),
    ("CEDEARS", "A-24HS", "LIMITED_T1_SOURCE_ONLY"),
    ("BONOS", "A-24HS", "LIMITED_T1_SOURCE_ONLY"),
    ("LETRAS", "T1", "LIMITED_T1_SOURCE_ONLY"),
    ("OBLIGACIONES", "24HS", "LIMITED_T1_SOURCE_ONLY"),
    ("ETFS", "A-24HS", "CLOSED"), ("CAUCIONES", "A-24HS", "CLOSED"),
    ("OPCIONES", "A-24HS", "CLOSED"), ("FCI", "A-24HS", "CLOSED"),
    ("ACCIONES", "CI", "CLOSED"), ("ACCIONES", "UNKNOWN", "CLOSED"),
])
def test_exact_source_day_does_not_open_other_contracts(family, settlement, expected):
    spec = importlib.util.find_spec("ak_byma_t1_source_clock")
    assert spec is not None, "A777 source-only clock is not implemented"
    from ak_byma_t1_source_clock import estado_negociacion_fuente_byma
    assert estado_negociacion_fuente_byma(
        date(2026, 11, 6), market="BYMA", family=family,
        settlement=settlement) == expected


@pytest.mark.parametrize("day,expected", [
    (date(2026, 11, 6), "LIMITED_T1_SOURCE_ONLY"),
    (date(2026, 11, 9), "CLOSED"), (date(2026, 11, 10), "CLOSED"),
    (date(2026, 11, 11), "REGULAR"), (date(2027, 11, 11), "CLOSED"),
])
def test_governed_t1_source_day_without_calendar_repin(day, expected):
    assert importlib.util.find_spec("ak_byma_t1_source_clock") is not None
    from ak_byma_t1_source_clock import estado_negociacion_fuente_byma
    assert estado_negociacion_fuente_byma(
        day, market="BYMA", family="ACCIONES", settlement="A-24HS") == expected
    assert calendar.es_dia_habil_operativo(day) is (expected == "REGULAR")


def test_source_clock_rejects_wrong_market_and_non_date():
    assert importlib.util.find_spec("ak_byma_t1_source_clock") is not None
    from ak_byma_t1_source_clock import estado_negociacion_fuente_byma
    assert estado_negociacion_fuente_byma(
        date(2026, 11, 6), market="A3", family="ACCIONES", settlement="A-24HS") == "CLOSED"
    assert estado_negociacion_fuente_byma(
        datetime(2026, 11, 6, tzinfo=ART), market="BYMA", family="ACCIONES",
        settlement="A-24HS") == "CLOSED"


def test_publication_floor_is_pure_aware_time_not_a_receipt():
    floor = getattr(sessions, "byma_eod_publication_floor", None)
    assert callable(floor), "EOD source publication floor is not implemented"
    assert floor(date(2026, 10, 30)) == datetime(2026, 10, 30, 17, 15, tzinfo=ART)
    assert floor(date(2026, 11, 2)) == datetime(2026, 11, 2, 18, 15, tzinfo=ART)
    with pytest.raises(ValueError):
        floor(datetime(2026, 11, 11, 18, 20))
    with pytest.raises(ValueError):
        floor(None)


def test_paper_session_and_historical_rescue_calendar_remain_unchanged():
    # A777's historical rescue verifies these immutable bytes, independently
    # of the evolving source clock. Do not relax that gate to fix history.
    raw = (Path(__file__).resolve().parents[1] / "ak_byma_calendar.py").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "32c5b024e6166b91adaff473b4884ec838f2cb2c0f9197427ab9b6f276b15c7a")
    assert sessions.session_for("BYMA", "ACCIONES").regular_close.hour == 17
    assert sessions.byma_paper_spot_phase(datetime(2026, 11, 11, 17, 30, tzinfo=ART)) == "CLOSED"
    assert sessions.byma_paper_spot_phase(datetime(2026, 11, 6, 11, 0, tzinfo=ART)) == "CLOSED"

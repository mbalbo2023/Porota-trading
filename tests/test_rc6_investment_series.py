"""Investment observations are full-key, causal and independent of PAPER admission."""
from datetime import date, datetime, timedelta
import json
import sqlite3

import pytest

from ak_byma_t1_source_clock import estado_negociacion_fuente_byma, estado_negociacion_historica_byma
from cu_history_store_v2_hf6 import DDL
from rc6_investment_series import investment_page, investment_series
from rc6_trader_dashboard.history import HistoryReadError
from rc6_trader_dashboard.projection import Projection, Store


NOW = datetime.fromisoformat("2026-12-12T10:00:00-03:00")
OBSERVED = "2026-12-11T22:11:00+00:00"
KEY = ("XYZ", "ACCIONES", "BYMA", "ARS", "A-24HS")
RAW = ("RAW", "RAW_NO_ADJUSTMENT")
SPLIT = ("SPLIT", "SPLIT_REGISTER_2026")
NAV = ("CONIOLA", "FCI", "BCBA", "ARS", "RESCATE T+1")
RETURNS = ["return_1m_pct", "return_3m_pct", "return_12m_pct"]


@pytest.fixture
def archive(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("HIST_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path / "market"))
    with sqlite3.connect(path) as db:
        db.executescript(DDL)
    return path


def _days():
    day = date(2025, 12, 10)
    terms = {"market": "BYMA", "family": "ACCIONES", "settlement": "A-24HS"}
    while day <= date(2026, 12, 11):
        state = estado_negociacion_historica_byma(day, **terms)
        if state == "UNVERIFIED":
            state = estado_negociacion_fuente_byma(day, **terms)
        if state in ("REGULAR", "LIMITED_T1_SOURCE_ONLY"):
            yield day.isoformat()
        day += timedelta(days=1)


def _insert(path, key=KEY, bases=RAW, prices=None):
    prices = prices or dict.fromkeys(_days(), 100)
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO history_canonical_v2 VALUES(" + ",".join("?" * 24) + ")",
                       [(*key, day, *bases, price, price, price, price, 1, "QUANTITY", "TEST",
                         int(bases == SPLIT), 1, day, None, OBSERVED, OBSERVED, OBSERVED, 1, "{}")
                        for day, price in prices.items()])


def test_calendar_months_exact_monetary_basis_peak_to_trough_and_read_only(archive):
    prices = dict.fromkeys(_days(), 100)
    prices.update({"2025-12-10": 200, "2025-12-11": 80, "2026-09-11": 96,
                   "2026-11-11": 110, "2026-11-27": 125, "2026-12-01": 90, "2026-12-11": 120})
    _insert(archive, prices=prices)
    _insert(archive, key=(*KEY[:3], "USD_CCL", KEY[4]), prices={"2026-12-11": 10})
    _insert(archive, key=(*KEY[:4], "INMEDIATA"), prices={"2026-12-11": 3})
    sql = []
    with Store(archive, now=NOW, trace=sql.append) as reader:
        row = investment_series(Projection(reader), KEY)
        assert reader.connection.execute("PRAGMA query_only").fetchone()[0] == 1
    assert [row[n] for n in RETURNS] == pytest.approx([100 / 11, 25, 50])
    assert row["drawdown_pct"] == -28
    assert [row[f"drawdown_{m}m_pct"] for m in (1, 3, 12)] == [-28] * 3
    assert row["observations"] == row["expected_sessions"] == len(prices) - 1
    assert row["coverage_pct"] == 100
    assert row["as_of"] == "2026-12-11" and row["from_date"] == "2025-12-11"
    assert row["entry_authority"] is False and row["source"] == "TEST"
    assert all(q.startswith(("SELECT", "PRAGMA")) for q in sql)


def test_stale_price_series_rolls_calendar_anchor_back_and_never_extrapolates(archive):
    prices = {day: 100 for day in _days() if day <= "2026-12-04"}
    prices["2026-11-04"] = 80
    prices["2026-09-04"] = 125
    _insert(archive, prices=prices)
    with Store(archive, now=NOW) as reader:
        row = investment_series(Projection(reader), KEY)
    assert row["state"] == "HISTORICO_DESACTUALIZADO"
    assert [row[n] for n in RETURNS] == [25, -20, None]
    assert row["as_of"] == "2026-12-04" and "2026-12-11" in row["reason"]
    assert row["entry_authority"] is False


def test_missing_t1_special_session_blocks_affected_horizons(archive):
    prices = dict.fromkeys(_days(), 100)
    del prices["2026-11-06"]  # T+1 has trading, even if same-day settlement is closed.
    _insert(archive, prices=prices)
    with Store(archive, now=NOW) as reader:
        row = investment_series(Projection(reader), KEY)
    assert [row[n] for n in RETURNS] == [0, None, None]
    assert "2026-11-06" in row["reason"]
    assert row["drawdown_1m_pct"] == 0 and row["drawdown_3m_pct"] is None
    assert row["coverage_pct"] < 100 and row["from_date"] == "2026-11-11"


@pytest.mark.parametrize(("condition", "message"), [
    ("close=50", "split"),
    ("metadata_json='{\"split_factor\":1.25}'", "split"),
    ("source='OTHER'", "fuente"),
    ("adjusted=1", "ajuste"),
    ("close=0", "precio"),
    ("version_known_at='2026-12-15T14:00:00Z'", "reloj"),
    ("observed_at='2026-12-11T10:00:00Z'", "reloj"),
])
def test_never_cross_an_incomparable_or_invalid_observation(archive, condition, message):
    _insert(archive)
    with sqlite3.connect(archive) as db:
        db.execute("UPDATE history_canonical_v2 SET " + condition + " WHERE date='2026-12-11'")
    with Store(archive, now=NOW) as reader:
        row = investment_series(Projection(reader), KEY)
    assert all(row[n] is None for n in [*RETURNS, "drawdown_pct", "return_observed_pct"])
    assert message in row["reason"].lower()
    assert row["entry_authority"] is False


def test_no_implicit_or_unknown_basis_and_no_ticker_only(archive):
    _insert(archive)
    _insert(archive, bases=SPLIT)
    other = ("XYZ", "ACCIONES", "PPI", "UNKNOWN", "A-24HS")
    _insert(archive, other, ("SOURCE_REPORTED", "UNKNOWN:PPI_PRODUCTION_HISTORY_REPORTED:ACCIONES"))
    with Store(archive, now=NOW) as reader:
        p = Projection(reader)
        assert investment_series(p, KEY)["state"] == "BASE_AMBIGUA"
        assert investment_series(p, KEY[:1])["state"] == "IDENTIDAD_INCOMPLETA"
        ref = investment_series(p, other)
        assert ref["state"] == "SOLO_REFERENCIA" and "moneda" in ref["reason"]
        assert ref["drawdown_pct"] is None and ref["return_1m_pct"] is None
        assert investment_series(p, KEY, price_basis=SPLIT[0], adjustment_basis=SPLIT[1])["return_1m_pct"] == 0


def test_keyset_exact_filter_forward_reverse_same_identity_and_sql_guard(archive):
    for i in range(22):
        _insert(archive, (f"Z{i:02}", *KEY[1:]), prices={"2026-12-11": 1})
    _insert(archive, ("Z09", *KEY[1:]), bases=SPLIT, prices={"2026-12-11": 2})
    _insert(archive, ("Z09", *KEY[1:3], "USD_MEP", KEY[4]), prices={"2026-12-11": 2})
    _insert(archive, ("Z10", "CEDEARS", *KEY[2:]), prices={"2026-12-11": 2})
    with Store(archive, now=NOW) as reader:
        p = Projection(reader, {"family": "acciones", "currency": "ars"})
        first, link, prev = investment_page(p)
        assert not prev and len(first) == 10 and first[-1]["ticker"] == "Z09"
        assert all(row["return_observed_pct"] is None for row in first)
        mid, link2, prev2 = investment_page(p, link)
        assert prev2 and len(mid) == 10 and mid[0]["price_basis"] == "SPLIT"
        last, end, prev3 = investment_page(p, link2)
        assert not end and len(last) == 3
        assert investment_page(p, prev3)[0] == mid
        assert investment_page(p, prev2)[0] == first
        assert all(r["currency"] == "ARS" and r["instrument_type"] == "ACCIONES" for r in first + mid + last)
        assert len(investment_page(Projection(reader, {"q": "z09"}))[0]) == 3
        assert not investment_page(Projection(reader, {"q": "' OR 1=1 --"}))[0]
        with pytest.raises(HistoryReadError, match="CURSOR_INVALID"):
            investment_page(p, "bad")
        with pytest.raises(HistoryReadError, match="CURSOR_INVALID"):
            investment_page(Projection(reader, {"currency": "USD_CCL"}), link)
        assert json.loads(link)[0] == "after"
        with pytest.raises(HistoryReadError, match="FILTER_INVALID"):
            investment_page(Projection(reader, {"q": "Q" * 81}))


def test_native_fund_iol_dated_receipt_actual_archive_small_sample(archive):
    # Frozen dated IOL file, checked against its RC6 digest, not an invented NAV curve.
    with Store(archive, now=NOW) as reader:
        p = Projection(reader, {"family": "FCI", "q": "CONIOLA", "currency": "ARS"})
        rows, next_key, previous_key = investment_page(p)
        assert rows == [investment_series(p, NAV)] and not next_key and not previous_key
        row, = rows
        assert row["as_of"] == "2026-12-04" and row["from_date"] == "2026-11-30"
        assert row["observations"] == 5 and row["state"] == "HISTORICO_DESACTUALIZADO"
        assert row["drawdown_pct"] == pytest.approx((136.504125 / 144.597018 - 1) * 100)
        assert row["return_observed_pct"] == pytest.approx((139.886937 / 144.597018 - 1) * 100)
        assert all(row[n] is None for n in RETURNS)
        assert row["entry_authority"] is False
        assert not investment_page(Projection(reader, {"family": "FCI", "q": "CONIOLA", "currency": "USD"}))[0]
    with Store(archive, now=datetime.fromisoformat("2026-12-04T23:59:00-03:00")) as reader:
        assert not investment_page(Projection(reader, {"family": "FCI"}))[0]


def test_bad_live_nav_never_revives_frozen_price_or_erases_other_funds(archive, monkeypatch):
    from rc6_fund_paper_runtime import __name__ as runtime

    monkeypatch.setattr(runtime + "._reference", lambda store: ({"fci_nav_histories": {
        "CONIOLA": {"currency": "ARS", "broker_description": "Adcap Acciones", "marks": {}}
    }}, None, None))
    with Store(archive, now=NOW) as reader:
        nav = investment_series(Projection(reader), NAV)
        assert nav["state"] == "NO_VERIFICADO" and nav["drawdown_pct"] is None
        usd, = investment_page(Projection(reader, {"family": "FCI", "q": "ADCGLOA"}))[0]
        assert usd["observations"] == 5 and usd["currency"] == "USD"


def test_month_on_non_trading_day_uses_preceding_session_and_its_own_peak(archive):
    # 11 July 2026 was a Saturday. T+1 did trade on July 10.
    prices = {d: 100 for d in _days() if d <= "2026-08-11"}
    prices.update({"2026-06-01": 125, "2026-07-10": 95, "2026-07-14": 98})
    _insert(archive, prices=prices)
    with Store(archive, now=NOW) as reader:
        row = investment_series(Projection(reader), KEY)
        assert row["from_1m"] == "2026-07-10"
        assert row["return_1m_pct"] == pytest.approx((100 / 95 - 1) * 100)
        assert row["drawdown_1m_pct"] == -2 and row["drawdown_3m_pct"] == -24

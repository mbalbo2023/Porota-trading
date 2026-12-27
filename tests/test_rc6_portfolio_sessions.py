"""Historical session inference remains descriptive, point-in-time and read-only."""
from datetime import datetime
from math import sqrt
from random import Random
import json
import sqlite3

import pytest

from rc6_portfolio_sessions import session_diagnostics
from rc6_trader_dashboard.projection import Store

CUT = datetime.fromisoformat("2026-12-12T14:44:57.188463+00:00")


def trade(paper_id, symbol, day, net, gross_entry=100, **changes):
    return dict({
        "paper_id": paper_id, "source": "PRODUCTION_PAPER", "status": "CLOSED",
        "asset_class": "ACCIONES", "currency": "ARS", "strategy_version": "rc6",
        "symbol": symbol, "entry_cost": 1, "exit_cost": 2, "net_pnl": net, "gross_pnl": net + 3,
        "quantity": 1, "entry_price": gross_entry, "features_json": "{}",
        "opened_at": f"2026-12-{day:02d}T15:01:00Z", "closed_at": f"2026-12-{day:02d}T19:50:00Z",
    }, **changes)


def database(tmp_path, trades, *, missing=None):
    path = tmp_path / "paper.db"
    connection = sqlite3.connect(path)
    columns = [name for name in trades[0] if name != missing]
    connection.execute("CREATE TABLE paper_positions(" + ",".join(k + " TEXT" for k in columns) + ")")
    connection.executemany("INSERT INTO paper_positions VALUES(" + ",".join("?" for _ in columns) + ")",
                           [[item[col] for col in columns] for item in trades])
    connection.commit()
    connection.close()
    return path


def results(path):
    before = path.read_bytes()
    with Store(path, now=CUT) as store:
        rows, error = session_diagnostics(store)
        assert not error and not store.errors
        assert store.query_count == 2  # table_info plus one read, no per-symbol queries
        assert session_diagnostics(store) == (rows, "")
        assert store.query_count == 3
    assert path.read_bytes() == before
    return rows


def test_session_ratios_include_entry_multiplier_and_both_fees_not_equal_votes_per_trade(tmp_path):
    trades = [trade("a", "A", 1, 10), trade("b", "B", 1, -10, 300),
              trade("c", "A", 2, 6, 100, features_json='{"contract_cash_multiplier":"2"}'),
              trade("d", "B", 3, -8), trade("e", "C", 4, 5)]
    row, = results(database(tmp_path, trades[::-1]))
    assert not row["problem"] and row["entry_authority"] is False
    assert (row["trades"], row["days"], row["symbols"]) == (5, 4, 3)
    # Daily ratios are 0, 3, -8, 5 percent. Lag 1 contributes -64 to 98.
    assert row["mean_daily_net_return_pct"] == 0
    assert row["hac_lags"] == 1 and row["hac_se_pct"] == pytest.approx(sqrt(98 - 64) / 4)
    assert row["top_day"] == "2026-12-01" and row["top_day_share_pct"] == 50
    assert row["top_symbol"] == "B" and row["top_symbol_share_pct"] == 50
    assert row["without_day_min_pct"] == pytest.approx(-5/3)
    assert row["without_day_max_pct"] == pytest.approx(8/3)
    assert row["without_day_min"] == "2026-12-04" and row["without_day_max"] == "2026-12-03"
    # Removing A drops its standalone day and recomputes B on the mixed day.
    assert row["without_symbol_min"] == "A"
    assert row["without_symbol_min_pct"] == pytest.approx((-10/3 - 8 + 5) / 3)
    assert row["without_symbol_max"] == "B" and row["without_symbol_max_pct"] == 6
    assert row["later_days"] == 2 and row["later_from"] == "2026-12-03" and row["later_mean_pct"] == -1.5
    assert row["block_days"] == 2 and row["block_low_pct"] < 0 < row["block_high_pct"]
    json.dumps(row, allow_nan=False)


def test_bootstrap_resamples_whole_dates_and_truncates_last_circular_block(tmp_path):
    daily = [1, -4, 6, 10, -2]
    trades = [trade(str(i), "A", i + 1, net) for i, net in enumerate(daily)]
    row, = results(database(tmp_path, trades))
    assert row["block_days"] == 2 and row["later_days"] == 2
    rng = Random(20261212)
    sample = []
    for _ in range(2000):
        draw = []
        while len(draw) < len(daily):
            i = rng.randrange(len(daily))
            draw.extend([daily[i], daily[(i + 1) % len(daily)]])
        sample.append(sum(draw[:len(daily)]) / len(daily))
    sample.sort()
    assert row["block_low_pct"] == pytest.approx(sample[49] * .025 + sample[50] * .975)
    assert row["block_high_pct"] == pytest.approx(sample[1949] * .975 + sample[1950] * .025)
    assert row["without_symbol_min_pct"] is None and row["without_symbol_max_pct"] is None


def test_local_entry_clock_as_of_cuts_and_single_session_do_not_imply_a_time_series(tmp_path):
    trades = [trade("a", "A", 2, 2, opened_at="2026-12-02T01:25:00Z"),
              trade("b", "B", 1, 2, closed_at=CUT.isoformat()),
              trade("c", "A", 3, 999, closed_at="2026-12-12T11:44:57.188464-03:00"),
              trade("d", "B", 3, 999, status="OPEN", closed_at=None),
              trade("e", "C", 3, 999, status="CANCELLED_ADMIN"),
              trade("f", "C", 3, 999, source="SHADOW"),
              trade("g", "C", 3, 999, asset_class="BONOS")]
    row, = results(database(tmp_path, trades, missing="features_json"))
    assert row["first_day"] == row["last_day"] == "2026-12-01"
    assert row["trades"] == 2 and row["days"] == 1 and row["mean_daily_net_return_pct"] == 2
    assert row["warning"] and not row["entry_authority"]
    assert row["hac_se_pct"] is row["block_low_pct"] is row["block_high_pct"] is None
    assert row["without_day_min_pct"] is row["later_days"] is row["later_mean_pct"] is None


def test_no_pooling_across_currency_family_or_revision(tmp_path):
    trades = [trade("a", "A", 1, 3), trade("b", "A", 2, -4, strategy_version="rc3"),
              trade("c", "A", 2, 9, asset_class="CEDEARS"), trade("d", "A", 2, 8, currency="USD_MEP"),
              trade("e", "A", 2, -7, currency="USD_CCL"), trade("f", "A", 2, 10, asset_class="ETFS")]
    rows = results(database(tmp_path, trades))
    assert all(x["trades"] == x["symbols"] == x["days"] == 1 for x in rows)
    assert {(x["strategy_version"], x["asset_class"], x["currency"]): x["mean_daily_net_return_pct"]
            for x in rows} == {(t["strategy_version"], t["asset_class"], t["currency"]): t["net_pnl"]
                               for t in trades}


@pytest.mark.parametrize("invalid", [
    {"quantity": "NaN"}, {"entry_price": "0"}, {"entry_cost": -1}, {"exit_cost": None},
    {"gross_pnl": 999}, {"features_json": "{"}, {"features_json": '{"contract_cash_multiplier":null}'},
    {"features_json": '{"contract_cash_multiplier":false}'}, {"closed_at": "2026-12-01T17:00:00"},
    {"opened_at": "2026-12-04T15:00:00Z"}, {"paper_id": "a"}, {"symbol": ""},
])
def test_local_evidence_gap_invalidates_whole_group_without_hiding_it_or_other_groups(tmp_path, invalid):
    trades = [trade("a", "A", 1, 3), {**trade("b", "A", 2, 4), **invalid}, trade("c", "A", 3, 8, currency="USD_MEP")]
    good, bad = sorted(results(database(tmp_path, trades)), key=lambda x: bool(x["problem"]))
    assert good["currency"] == "USD_MEP" and good["mean_daily_net_return_pct"] == 8
    assert bad["problem"] and bad["trades"] == 2
    assert bad["mean_daily_net_return_pct"] is bad["hac_se_pct"] is None


@pytest.mark.parametrize(("missing", "cutoff"), [("entry_price", CUT), (None, CUT.replace(tzinfo=None))])
def test_schema_or_cutoff_missing_reports_no_estimate(tmp_path, missing, cutoff):
    path = database(tmp_path, [trade("a", "X", 2, -2)], missing=missing)
    with Store(path, now=cutoff) as store:
        rows, error = session_diagnostics(store)
    assert rows == [] and error

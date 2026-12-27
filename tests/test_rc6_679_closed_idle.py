"""Native PAPER valuations and risk receipts independent of any analytical worker."""
from datetime import timedelta

from be_paper_engine import PaperBroker
from rc6_paper_selection_native_evidence import enrich_pipeline
from tests.fixtures.rc6_paper_market_fixtures import OPEN, make_store

CLOSED = OPEN + timedelta(hours=7, minutes=35)  # 18:05 ART.


def test_real_paper_broker_clock_appends_four_equal_closed_valuations(tmp_path):
    store, _ = make_store(tmp_path, count=1)
    broker = PaperBroker(store)
    columns = ("currency,cash,exposure,pending_proceeds,caucion_principal,"
               "caucion_accrued,unrealized_pnl,realized_pnl,equity")
    broker.mark_equity({}, as_of=CLOSED.isoformat())
    with store.connect() as c:
        count_before = c.execute("SELECT COUNT(*) FROM paper_equity_by_currency").fetchone()[0]
        first = [tuple(r) for r in c.execute(f"SELECT {columns} FROM paper_equity_by_currency "
                                             "WHERE measured_at=? ORDER BY currency", (CLOSED.isoformat(),))]
    later = (CLOSED + timedelta(seconds=30)).isoformat()
    broker.mark_equity({}, as_of=later)
    with store.connect() as c:
        count_after = c.execute("SELECT COUNT(*) FROM paper_equity_by_currency").fetchone()[0]
        second = [tuple(r) for r in c.execute(f"SELECT {columns} FROM paper_equity_by_currency "
                                              "WHERE measured_at=? ORDER BY currency", (later,))]
    assert count_after - count_before == 4
    assert [r[0] for r in first] == ["ARS", "USD", "USD_CCL", "USD_MEP"]
    assert first == second


def test_closed_risk_supervisor_refresh_preserves_latch_and_freshness_boundary(tmp_path):
    store, assets = make_store(tmp_path, count=1)
    broker = PaperBroker(store, daily_loss_pct="2.5")
    asset = assets[0]
    identity = tuple(asset[k] for k in ("ticker", "instrument_type", "market", "currency", "settlement"))

    def risk_at(at):
        row = {"identity": identity, "pipeline": {"SIGNAL_READY": False}, "entry_authority": False}
        enrich_pipeline(store.path, {"engines": {"SCALPING": {"telemetry": [row]}}}, as_of=at)
        assert row["factual_execution"] == "NOT_CALLED"
        return row["native_risk"]

    broker.daily_risk.evaluate(CLOSED.isoformat())
    first = risk_at(CLOSED + timedelta(seconds=1))
    assert first["status"] == "OBSERVED_NATIVE_RISK"
    refreshed_at = CLOSED + timedelta(seconds=30)
    broker.daily_risk.evaluate(refreshed_at.isoformat())
    refreshed = risk_at(refreshed_at + timedelta(seconds=1))
    assert refreshed["status"] == "OBSERVED_NATIVE_RISK"
    assert refreshed["native_state"] == first["native_state"]
    assert refreshed["evaluated_at"] != first["evaluated_at"]
    assert risk_at(refreshed_at + timedelta(seconds=120))["status"] == "OBSERVED_NATIVE_RISK"
    assert risk_at(refreshed_at + timedelta(seconds=121))["status"] == "NO_VERIFICADO"
    with store.connect() as c:
        c.execute("UPDATE paper_daily_risk SET state='LATCHED',latched_at=? "
                  "WHERE currency='ARS'", (refreshed_at.isoformat(),))
    latched = risk_at(refreshed_at + timedelta(seconds=2))
    assert latched["native_state"] == "LATCHED" and latched["hard_stop_latched"] is True
    assert latched["entry_authority"] is False

"""Replay the two ADBARFA rejection paths with synthetic IOL clocks, no broker calls."""
from datetime import datetime, timedelta
import json
from pathlib import Path

from be_paper_engine import PaperStore
from co_market_sessions_hf6 import byma_eod_publication_floor
from rc6_fund_nav_history import EXACT_NAV_WINDOW_POLICY, SAME_DAY_NAV_CONFLICT, nav_attempt
from rc6_fund_paper_runtime import NATIVE_SCHEMA
from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION
from rc6_iol_family_reference import fund_daily_read_due
from rc6_paper_family_lifecycle import init_schema
from rc6_trader_dashboard.fund_movements import _rejected_nav
from tests.test_rc6_fund_native_paper import native, states
from tests.test_rc6_iol_native_fund_history import bar, setup_collector
from tests.test_rc6_iol_migration_offhost import iol_gateway


SYMBOL = "ADBARFA"
OPEN = datetime.fromisoformat("2026-12-14T10:01:31-03:00")
DAY = OPEN.date().isoformat()
FLOOR = byma_eod_publication_floor(OPEN)
RETRY = datetime.fromisoformat("2026-12-15T00:38:28-03:00")
INVALID = "FCI_DAILY_NAV_PROVENANCE_INVALID"


def test_pending_fund_clock_rejection_survives_midnight_and_recovers_once(iol_gateway, tmp_path):
    db = tmp_path / "fund.db"
    store = PaperStore(db)
    init_schema(store)
    transport, args, tick = setup_collector(iol_gateway, tmp_path, SYMBOL, db)
    older = datetime.fromisoformat("2026-12-11T19:07:00-03:00")
    transport.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(older)]}
    history = tick(OPEN, funds_only=True)["fci_nav_histories"][SYMBOL]
    entry = dict(schema=NATIVE_SCHEMA, symbol=SYMBOL, currency="ARS", market="BCBA")
    with store.connect() as conn:
        conn.execute("""INSERT INTO paper_family_lifecycle(lifecycle_id,family,instrument,currency,state,updated_at)
            VALUES('fund','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""", (SYMBOL, OPEN.isoformat()))
        conn.execute("""INSERT INTO paper_family_lifecycle_events(event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
            VALUES('requested','fund','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
            (OPEN.isoformat(), json.dumps({"fci_entry_v1": entry})))

    def collect(at, *rows):
        transport.responses["bars"] = {**args, "total_bars": len(rows), "bars": list(rows)}
        result = tick(at, funds_only=True, pending_only=True)
        return result["fci_nav_reads"][SYMBOL], result["fci_nav_histories"][SYMBOL]

    # Two preliminary values, both before the publication floor. No arbitrary selection.
    preliminary = FLOOR - timedelta(seconds=1)
    rejected, cached = collect(OPEN.replace(hour=23, minute=37), bar(OPEN), bar(preliminary, "15.3456"))
    assert cached == history
    assert rejected["reason"] == "IOL_FUND_DAILY_BARS_UNVERIFIED"
    prior = nav_attempt(rejected, SYMBOL, "ARS", RETRY, history)
    assert prior["nav_attempt_reason"] == INVALID and prior["nav_attempt_preliminary_rows"] == 2
    assert "2 registros" in _rejected_nav(dict(prior, lifecycle_id="fund"), "fund", OPEN, RETRY)
    forged = json.loads(json.dumps(rejected))
    forged["normalization_diagnostic"]["bar_layout"]["dates"][0]["before_publication_rows"] = 3
    assert "nav_attempt_reason" not in nav_attempt(forged, SYMBOL, "ARS", RETRY, history)
    legacy = json.loads(json.dumps(rejected))
    del legacy["normalization_diagnostic"]["bar_layout"]["dates"][0]["before_publication_rows"]
    saved = nav_attempt(legacy, SYMBOL, "ARS", RETRY, history)
    assert saved["nav_attempt_reason"] == INVALID and "nav_attempt_preliminary_rows" not in saved

    # On the next day the general historical parser may return a valid history row.
    # The exact obligation still requires the original provider's closing clock.
    failed, cached = collect(RETRY, bar(preliminary, "15.3456"))
    assert cached == history and failed["reason"] == INVALID
    detail = failed["nav_close_rejection"]
    assert detail["valuation_date"] == DAY and datetime.fromisoformat(detail["provider_bar_at"]) == preliminary
    assert datetime.fromisoformat(detail["publication_floor"]) == FLOOR
    assert datetime.fromisoformat(detail["received_at"]) == RETRY
    assert len(detail["response_sha256"]) == 64 and "15.3456" not in json.dumps(failed)
    report = nav_attempt(failed, SYMBOL, "ARS", RETRY, history)
    assert report["nav_attempt_reason"] == INVALID and report["nav_attempt_valuation_date"] == DAY
    tick_report = dict(report, lifecycle_id="fund")
    hint = _rejected_nav(tick_report, "fund", OPEN, RETRY)
    assert "18:14:59 ART" in hint and "18:15 ART" in hint
    assert not _rejected_nav(tick_report, "other", OPEN, RETRY)
    assert not _rejected_nav(tick_report, "fund", OPEN - timedelta(days=3), RETRY)
    assert not _rejected_nav(tick_report, "fund", OPEN, RETRY - timedelta(seconds=1))
    assert not fund_daily_read_due(root=tmp_path, db_path=str(db), pending_only=True,
                                   now=RETRY + timedelta(seconds=3599))["due"]
    broken = {**failed, "nav_close_rejection": {**detail, "provider_bar_at": FLOOR.isoformat()}}
    assert "nav_attempt_reason" not in nav_attempt(broken, SYMBOL, "ARS", RETRY, history)

    # Two different post-close NAVs remain ambiguous. A later unique close is causal.
    conflict, cached = collect(RETRY + timedelta(hours=1), bar(FLOOR), bar(FLOOR + timedelta(minutes=1), "12.5"))
    assert cached == history
    assert nav_attempt(conflict, SYMBOL, "ARS", RETRY + timedelta(hours=1), cached)["nav_attempt_reason"] == SAME_DAY_NAV_CONFLICT
    valid_at = RETRY + timedelta(hours=2)
    accepted, current = collect(valid_at, bar(FLOOR, "10.21"), bar(preliminary, "15.3456"))
    assert accepted["state"] == "BARS_OBSERVED" and "nav_close_rejection" not in accepted
    assert current["marks"][DAY]["nav"] == "10.21"
    assert current["marks"][DAY]["known_at"] == valid_at.isoformat()
    assert current["marks"][older.date().isoformat()] == history["marks"][older.date().isoformat()]
    assert not fund_daily_read_due(root=tmp_path, db_path=str(db), now=valid_at + timedelta(hours=2), pending_only=True)["due"]
    with store.connect() as conn:
        assert conn.execute("SELECT state FROM paper_family_lifecycle").fetchone()[0] == "SUBSCRIBE_REQUESTED"
        assert conn.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_legacy_direct_failure_only_reports_the_checked_scope():
    old = dict(symbol=SYMBOL, market="BCBA", currency="ARS", attempted_at=RETRY.isoformat(), state="READ_FAILED",
               stage="DAILY_BARS", reason=INVALID, normalization_policy=DAILY_BAR_POLICY_VERSION,
               nav_window_policy=EXACT_NAV_WINDOW_POLICY, requested_valuation_date=DAY)
    assert nav_attempt(old, SYMBOL, "ARS", RETRY, None)["nav_attempt_reason"] == INVALID
    for change in [dict(stage="ASSET_INFO"), dict(currency="USD"), dict(symbol="OTHER"), dict(reason="UNKNOWN"),
                   dict(requested_valuation_date="2026-12-15"), dict(nav_window_policy="OTHER"),
                   dict(attempted_at=(RETRY + timedelta(seconds=1)).isoformat())]:
        assert "nav_attempt_reason" not in nav_attempt({**old, **change}, SYMBOL, "ARS", RETRY, None)


def test_rejected_clock_reaches_real_worker_and_treasury_before_settlement(native):
    from rc6_fund_nav_history import frozen_histories, frozen_native_assets, market_capture, merge_history
    from rc6_trader_dashboard.fund_movements import render_movements
    from rc6_trader_dashboard.projection import Projection, Store

    store, broker, clock, path, publish, tick, _ = native
    path.unlink()
    description = frozen_native_assets()[SYMBOL]["description"]
    publish("2026-12-04", frozen_histories()[SYMBOL]["2026-12-04"]["nav"],
            symbol=SYMBOL, description=description)
    entered = tick()
    assert entered["state"] == "SUBSCRIBE_REQUESTED"
    key = entered["lifecycle_id"]
    ref = json.loads(path.read_text())
    identity = dict(symbol=SYMBOL, market="BCBA", currency="ARS")
    now = datetime.fromisoformat("2026-12-10T00:38:28-03:00")
    day = datetime.fromisoformat(clock[0]).date()
    ref["fci_nav_reads"][SYMBOL] = dict(identity, state="READ_FAILED", reason=INVALID,
        stage="DAILY_BARS", attempted_at=now.isoformat(), requested_valuation_date=day.isoformat(),
        normalization_policy=DAILY_BAR_POLICY_VERSION, nav_window_policy=EXACT_NAV_WINDOW_POLICY)
    path.write_text(json.dumps(ref))
    cash = broker._cash(clock[0], "ARS")
    pending = tick(now.isoformat())
    assert pending["nav_attempt_reason"] == INVALID
    assert states(store, key) == ["SUBSCRIBE_REQUESTED"] and broker._cash(clock[0], "ARS") == cash
    with Store(Path(store.path), now=now) as reader:
        html = render_movements(Projection(reader), pending)
        assert "no acredita el cierre del 09/12" in html and "Se conserva el importe comprometido" in html
        assert not reader.errors

    later = now + timedelta(hours=1)
    closing = byma_eod_publication_floor(day) + timedelta(minutes=15)
    observed = market_capture(dict(identity, type="FCI", description=description),
        dict(identity, bars=[bar(closing, "10.21")], total_bars=1), day, day, received_at=later)
    histories = ref["fci_nav_histories"]
    histories[SYMBOL] = merge_history(histories[SYMBOL], observed)
    ref["fci_nav_reads"][SYMBOL] = dict(identity, state="BARS_OBSERVED", stage="DAILY_BARS",
        attempted_at=later.isoformat(), response_sha256=observed["last_response_sha256"],
        requested_valuation_date=day.isoformat())
    path.write_text(json.dumps(ref))
    resumed = tick(later.isoformat())
    assert resumed["state"] == "SETTLED" and "nav_attempt_reason" not in resumed
    tick()
    assert states(store, key) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"]
    assert broker._cash(clock[0], "ARS") == cash

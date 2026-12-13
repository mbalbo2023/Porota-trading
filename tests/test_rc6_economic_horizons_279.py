"""Regressions of #1093 using isolated ledgers, never service or broker traffic."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from be_paper_engine import D, PaperBroker, PaperStore, STRATEGY_VERSION
from bs_instrument_contracts import InstrumentContract
from rc6_shadow_runtime import family_execution as family, fund_execution, tenure
from rc6_shadow_runtime.persistence import EvidenceFiles
from rc6_spot_horizon import entry_horizon
from rc6_trader_dashboard.components import Field, value_html
from scripts.rc6_candle_inmarket_evidence import confirm_boundary, IOL_SAMPLE_SOURCE
from test_production_paper_v1634 import quote
from tests.test_rc6_shadow_fund_execution import native_history, noon
from tests.test_rc6_family_execution_dashboard import desk, CLOSED


KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
READY = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY),
             status="AVAILABLE", capability="READY_PAPER")


def book(at, price="100"):
    contract = InstrumentContract("GGAL", "ACCIONES", "ARS", "BYMA", "A-24HS", D(1), D(1), "IOL_REST")
    return replace(quote(at=at.isoformat(), price=price), metadata_source="IOL_REST", contract=contract)


def test_shadow_restart_same_book_no_duplicate_and_later_exit_only(tmp_path, monkeypatch):
    for name, value in (("POROTA_BUILD_SHA", "c"*40), ("POROTA_CANDIDATE_TREE_SHA", "d"*40)):
        monkeypatch.setenv(name, value)
    first = noon("2026-11-04")
    last = noon("2026-12-10")
    def tick(at, quotes):
        with EvidenceFiles(tmp_path) as files:
            tenure.publish(files, [READY], quotes, at, "isolated")
        return tenure.read(tmp_path, at)
    cut = tick(first, {KEY: book(first)})
    assert cut["entry_authority"] is False and cut["real_routes_used"] == []
    assert len(cut["cases"]) == 3
    assert all(D(r["net"]) < 0 and D(r["entry"]["fee"]) > 0 for r in cut["cases"].values())
    assert tick(first, {KEY: book(first)})["updates"] == 0
    assert tick(last, {})["cases"] == cut["cases"]
    assert tick(last, {KEY: book(first)})["cases"] == cut["cases"]
    updated = tick(last, {KEY: book(last, "110")})
    closed = [r for r in updated["cases"].values() if r["state"] == "CLOSED"]
    assert [r["months"] for r in closed] == [1]
    r = closed[0]
    assert D(r["mark"]["cash"]) - D(r["entry"]["cash"]) == D(r["net"]) > 0
    assert tick(last, {KEY: book(last)})["cases"] == updated["cases"]
    with pytest.raises(ValueError):
        tick(first, {})
    with pytest.raises(ValueError):
        tenure.advance(updated, [], {}, last, "other")
    monkeypatch.setenv("POROTA_BUILD_SHA", "e"*40)
    assert tenure.read(tmp_path, last) is None


def test_calendar_month_not_thirty_days_and_no_intraday_conversion():
    assert tenure.anniversary(date(2024, 2, 29), 12) == date(2025, 2, 28)
    assert tenure.anniversary(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert tenure.anniversary(date(2026, 11, 30), 3) == date(2027, 2, 28)
    at = noon("2026-12-10")
    for q in (replace(book(at), bid_size=D(0)), replace(book(at), market="OTHER"),
              replace(book(at), contract=None), replace(book(at), opening_block_reason="BLOCKED"),
              replace(book(at), contract=replace(book(at).contract, currency="USD"))):
        assert not tenure.advance(None, [READY], {KEY: q}, at, "case")["cases"]
    assert not tenure.advance(None, [READY, READY], {KEY: book(at)}, at, "case")["cases"]
    assert not tenure.advance(None, [READY], {KEY: book(at)}, noon("2026-12-12"), "case")["cases"]


def test_fci_months_keep_separate_reservations_and_do_not_redeem_tomorrow(tmp_path):
    symbol = "BAVBALDA"
    history = native_history(symbol, "2026-12-05", [("2026-12-03", "1.08"), ("2026-12-04", "1.09")])
    def tick(day):
        with EvidenceFiles(tmp_path) as files:
            payload = family.run(files, {"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {symbol: history}},
                                         "TENURE_OBSERVE": True}, noon(day), dataset="isolated",
                                 evaluators=[(("FCI",), fund_execution.evaluate)])
        return [r for r in payload["rows"] if r["instrument"] == symbol and r.get("basis") == fund_execution.TENURE]
    first = tick("2026-12-09")
    assert sorted(r["tenure_months"] for r in first) == [1, 3, 12]
    assert {r["review_from"] for r in first} == {"2027-01-09", "2027-03-09", "2027-12-09"}
    history = native_history(symbol, "2026-12-10", [("2026-12-09", "1.10")], history)
    later = tick("2026-12-10")
    assert {r["reference"] for r in first} == {r["reference"] for r in later}
    assert all(r["entry_nav"] == "1.10" and "redemption_requested_at" not in r for r in later)


def test_search_after_100_holds_and_reject_cross_cut_index(desk, monkeypatch):
    root, page = desk
    rows = [dict(family="FCI", instrument=f"F{i:04}", currency="ARS", reference=str(i), state="HOLD",
                 reason="FCI_SHADOW_FRESH_NAV_REQUIRED", source_at=CLOSED.isoformat()) for i in range(125)]
    rows.append(dict(rows[0], state="EVALUATED", instrument="LAST", reference="case"))
    monkeypatch.setattr(family, "_evaluators", lambda: [(("FCI",), lambda *_: rows)])
    with EvidenceFiles(root) as files:
        report = family.publish(files, {}, CLOSED, "test")
    assert report["rows"][0]["instrument"] == "LAST"
    assert len(family.additional_rows(root, report)) == 26
    assert "F0124" in page(family="FCI", state="HOLD", q="F0124").get_text()
    assert not family.additional_rows(root, dict(report, as_of=noon("2026-12-04").isoformat()))
    assert not family.additional_rows(root, dict(report, source_sha="f"*40))


def test_stressed_exit_rule_reuses_only_prior_sessions_without_double_charging(tmp_path):
    broker = PaperBroker(PaperStore(str(tmp_path / "paper.db")))
    now = noon("2026-12-11")
    q = book(now)
    with broker.store.connect() as db:
        for day in ("09", "10", "11"):
            opened = noon("2026-12-"+day) + timedelta(minutes=15)
            closed = opened.replace(hour=16, minute=50)
            policy = {"exit_policy": {"max_hold_minutes":360, "eod_at":closed.isoformat()}}
            db.execute("""INSERT INTO paper_positions (paper_id,source,strategy_version,symbol,
                asset_class,market,currency,currency_source,settlement,status,quantity,entry_price,entry_cost,
                stop_price,target_price,opened_at,closed_at,close_reason,net_pnl,features_json,gross_pnl,exit_cost)
                VALUES(?,'PRODUCTION_PAPER',?,'GGAL','ACCIONES','BYMA','ARS','TEST_FIXTURE','A-24HS','CLOSED',
                '10','100','1','98','104',?,?,'EOD_PAPER','1',?,'3','1')""",
                (day, STRATEGY_VERSION, opened.isoformat(), closed.isoformat(), json.dumps(policy)))
    result = entry_horizon(broker, q, q.observed_at,
        {"eod_at":now.replace(hour=16, minute=50).isoformat(), "temporal_contract":{}}, STRATEGY_VERSION)
    test = result["stressed_window"]
    assert test["sessions"] == 2 and test["shadow_filter"] == "ABSTAIN"
    assert D(test["session_mean_net_return"]) == (3 - D(test["full_rate"])*2003)/1000
    assert result["decision_effect"] == "OBSERVE_ONLY"


def test_boundary_requires_progress_and_final_green():
    start = datetime(2026, 12, 11, 19, 50, 2, tzinfo=timezone.utc)
    def cut(t, due, hb=None):
        return dict(sample_source=IOL_SAMPLE_SOURCE, status="RED" if due else "GREEN",
                    observed_at=(start + timedelta(seconds=t)).isoformat(), oldest_due_age_s=2 if due else None,
                    heartbeat_at=(start + timedelta(seconds=t if hb is None else hb)).isoformat(),
                    checks=dict(dirty_due_bars_zero=not due, candle_heartbeat_fresh=True), dirty_due_bars=due)
    first = cut(0,137)
    def check(rows):
        return confirm_boundary(first, iter(rows).__next__, sleep=lambda _:None)
    receipt = check([cut(2,37),cut(4,0)])
    assert receipt["status"] == "GREEN"
    assert [r["dirty_due_bars"] for r in receipt["boundary_observations"]] == [137,37]
    assert check([cut(2,0,0)])["status"] == "RED"
    assert check([cut(t,1) for t in range(2,13,2)])["status"] == "RED"
    assert confirm_boundary(dict(first, oldest_due_age_s=90), lambda:pytest.fail())["status"] == "RED"


def test_long_detail_preserves_last_clock_and_masks_sensitive_content():
    rendered = value_html({"evidence": {"prefix":"x"*4200,"secret":"unsafe","until":"2026-12-11T17:00:01Z"}},
                          Field("evidence","Detalle"))
    assert "2026-12-11T17:00:01Z" in rendered and "unsafe" not in rendered

def test_tenure_reads_native_pair_without_scalping_and_does_not_revive_an_older_quote(tmp_path):
    from tests.test_rc6_shadow_runtime_wiring import make_store
    from rc6_dynamic_universe.runtime import read_runtime
    at = noon("2026-12-10")
    store, _ = make_store(tmp_path, count=0)
    with store.connect() as c:
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (*KEY, "FIXTURE", "fixture", at.isoformat(), "test", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
    q = book(at)
    proof = dict(identity=list(KEY), gateway_generation="b"*64, trade_at=q.trade_at,
                 price=str(q.last), received_at=q.trade_at, quote_received_at=q.observed_at)
    q = replace(q, iol_trade_evidence=proof)
    def snapshot():
        live = {}
        inputs = read_runtime(store.path, as_of=at, market_provider="IOL_REST", live_selection=True,
                              tenure_quotes=live)
        assert not inputs["iol_windows"] and inputs["safety"]["real_orders_sent"] == 0
        return tenure.advance(None,inputs["catalog"],live,at,"paper")["cases"]
    store.add_quote(q)
    assert sorted(r["months"] for r in snapshot().values()) == [1,3,12]
    for bad in (replace(q,bid_size=D(0)), replace(q,contract=None), replace(q,iol_trade_evidence=None),
                replace(q,iol_trade_evidence=dict(proof,price="123")),
                replace(q,observed_at=(at+timedelta(minutes=1)).isoformat()),
                replace(q,opening_block_reason="HOLD")):
        store.add_quote(bad)
        assert not snapshot()
        store.add_quote(q)
        assert len(snapshot()) == 3

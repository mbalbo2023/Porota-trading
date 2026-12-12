from datetime import datetime
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_futures_visor import CONTRACTS, VisorFuturesFeed
from rc6_ppi_future_contract_policy import standard_dlr_terms


def instant(hhmmss):
    return datetime.fromisoformat(f"2026-12-11T{hhmmss}+00:00")


def frame(seq, trade, *, symbol="ENE27", bid="1680.5", offer="1681", size=878):
    fields = [
        f"rx_DDF_DLR_{symbol}", str(seq), "651", bid, offer, str(size),
        bid, f"2026-12-11T{trade}Z", *[""] * 13,
    ]
    return "M:" + "|".join(fields)


def test_sequenced_full_book_survives_unchanged_trade_but_not_reconnection():
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(281257, "17:10:59"), instant("17:11:01"))
    assert feed.active_quotes(instant("17:11:01")) == {}

    feed.record(frame(281258, "17:11:01"), instant("17:11:02"))
    initial = feed.active_quotes(instant("17:11:03"))["DLR/ENE27"]
    feed.record(frame(299613, "17:11:01", size=778), instant("17:11:15"))
    updated = feed.active_quotes(instant("17:11:15"))["DLR/ENE27"]
    assert updated.ask_size == 778
    assert updated.trade_at == initial.trade_at
    assert updated.a3_book_evidence["sequence"] == 299613
    assert updated.a3_book_evidence["clock_basis"] == "SYNCHRONIZED_SNAPSHOT_RECEIPT"
    assert not feed.current(initial, instant("17:11:15"))

    feed.record(frame(299613, "17:11:01", size=778), instant("17:11:20"))
    assert feed.active_quotes(instant("17:11:20"))["DLR/ENE27"] == updated
    assert feed.active_quotes(instant("17:13:16")) == {}

    feed.invalidate("A3_VISOR_DISCONNECTED")
    assert not feed.current(updated, instant("17:11:15"))
    feed.start_session(instant("17:11:21"))
    feed.record(frame(299613, "17:11:01", size=778), instant("17:11:22"))
    assert feed.active_quotes(instant("17:11:22")) == {}
    feed.record(frame(300462, "17:11:22"), instant("17:11:23"))
    fresh = feed.active_quotes(instant("17:11:23"))["DLR/ENE27"]
    assert fresh.a3_book_evidence["session"] != updated.a3_book_evidence["session"]


def test_conflicting_anchor_retracts_other_contracts_in_the_session():
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(12, "17:11:01"), instant("17:11:02"))
    feed.record(frame(22, "17:10:01", symbol="FEB27"), instant("17:11:03"))
    quotes = feed.active_quotes(instant("17:11:04"))
    proof = quotes["DLR/FEB27"].a3_book_evidence
    assert proof["anchor_sequence"] == 12
    assert proof["anchor_frame_sha256"] == quotes["DLR/ENE27"].a3_book_evidence["frame_sha256"]
    with pytest.raises(ValueError, match="A3_VISOR_ANCHOR_CONFLICT"):
        feed.record(frame(12, "17:11:01", size=999), instant("17:11:05"))
    assert feed.observation(instant("17:11:06")) == ("A3_VISOR_ANCHOR_CONFLICT", {})
    assert not feed.sequences and feed.anchor is None


def test_sequence_regression_and_invalid_latest_book_fail_closed():
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(12, "17:11:01"), instant("17:11:02"))
    feed.record(frame(13, "17:11:02", offer="1"), instant("17:11:03"))
    assert feed.active_quotes(instant("17:11:03")) == {}
    feed.record(frame(15, "17:11:03"), instant("17:11:04"))
    with pytest.raises(ValueError, match="A3_VISOR_SEQUENCE_REGRESSED"):
        feed.record(frame(14, "17:11:03"), instant("17:11:05"))
    assert feed.active_quotes(instant("17:11:05")) == {}


def test_2027_authority_comes_from_exact_reviewed_cem_contracts():
    assert set(CONTRACTS) == {"DLR/DIC26", "DLR/ENE27", "DLR/FEB27"}
    assert CONTRACTS["DLR/ENE27"].expires_at == "2027-01-29T15:00:00-03:00"
    assert CONTRACTS["DLR/FEB27"].expires_at == "2027-02-26T15:00:00-03:00"
    assert standard_dlr_terms("DLR/ENE27") is None
    assert standard_dlr_terms("DLR/MAR27", visor=True) is None


@pytest.mark.parametrize("symbol", ["DIC26", "ENE27", "FEB27"])
def test_canonical_paper_entry_mark_and_exit_use_the_current_sequenced_book(tmp_path, monkeypatch, symbol):
    import rc6_paper_admission_gate as gate

    location = str(tmp_path / "paper.sqlite")
    monkeypatch.setenv("PAPER_V17_DB_PATH", location)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(gate, "admission_status", lambda: (True, ""))
    at = [instant("17:11:02")]
    store = PaperStore(location)
    broker = PaperBroker(
        store, initial_cash="10000000", risk_pct="0.05", participation="1",
        max_position_pct="1", max_total_exposure_pct="1",
        clock_fn=lambda: at[0].isoformat(), daily_loss_pct="5", daily_soft_stop_pct="4",
        ai_mode="OFF", admission_guard=lambda *_: (True, ""),
    )
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    broker.a3_future_feed = feed
    feed.start_session(instant("17:11:00"))
    feed.record(frame(281258, "17:11:01", symbol=symbol), at[0])
    q = feed.active_quotes(at[0])[f"DLR/{symbol}"]
    store.add_quote(q)
    entry, reason, lifecycle = broker.admit_paper_candidate(q, Decimal("0.80"), {"samples": 8})
    assert entry, reason
    assert store.active_future_positions()[0]["lifecycle_id"] == lifecycle

    feed.invalidate("A3_VISOR_DISCONNECTED")
    broker.supervise_futures(at[0].isoformat())
    assert not broker._close_future(q, store.active_future_positions()[0], "EOD_PAPER")
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_future_marks").fetchone()[0] == 0

    feed.start_session(instant("17:11:09"))
    at[0] = instant("17:11:13")
    feed.record(frame(300462, "17:11:12", symbol=symbol, bid="1770", offer="1770.5"), at[0])
    broker.supervise_futures(at[0].isoformat())
    assert store.active_future_positions() == []
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        receipts = {
            item[0] for item in db.execute("SELECT schema_version FROM decision_evidence_snapshots")
        }
        assert "RC6_FUTURE_ATOMIC_A3_VISOR_QUOTE_V1" in receipts

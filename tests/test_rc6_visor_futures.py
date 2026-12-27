from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from functools import partial
import json
import os
from types import SimpleNamespace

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


@pytest.mark.parametrize("size,rotate", [(999, False), (0, False), (999, True), (0, True)])
def test_conflicting_anchor_retracts_other_contracts_in_the_session(size, rotate):
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(12, "17:11:01"), instant("17:11:02"))
    feed.record(frame(22, "17:10:01", symbol="FEB27"), instant("17:11:03"))
    quotes = feed.active_quotes(instant("17:11:04"))
    proof = quotes["DLR/FEB27"].a3_book_evidence
    assert proof["anchor_sequence"] == 12
    assert proof["anchor_frame_sha256"] == quotes["DLR/ENE27"].a3_book_evidence["frame_sha256"]
    if rotate:
        feed.record(frame(30, "17:11:03", symbol="DIC26"), instant("17:11:04"))
        assert feed.anchor.symbol == "DLR/DIC26"
    with pytest.raises(ValueError, match="A3_VISOR_ANCHOR_CONFLICT"):
        feed.record(frame(12, "17:11:01", size=size), instant("17:11:05"))
    assert feed.observation(instant("17:11:06")) == ("A3_VISOR_ANCHOR_CONFLICT", {})
    assert not feed.sequences and feed.anchor is None


@pytest.mark.parametrize("invalid", [{"size": 0}, {"offer": "1"}])
def test_unexecutable_snapshot_fences_duplicates_and_older_books(invalid):
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(10, "17:11:01"), instant("17:11:02"))
    feed.record(frame(12, "17:11:02", **invalid), instant("17:11:03"))
    assert feed.active_quotes(instant("17:11:03")) == {}
    feed.record(frame(12, "17:11:02"), instant("17:11:04"))
    assert feed.active_quotes(instant("17:11:04")) == {}
    with pytest.raises(ValueError, match="A3_VISOR_SEQUENCE_REGRESSED"):
        feed.record(frame(11, "17:11:03"), instant("17:11:05"))
    assert feed.observation(instant("17:11:05")) == ("A3_VISOR_SEQUENCE_REGRESSED", {})


def test_unexecutable_receipt_can_neither_regress_nor_refresh_the_stream_clock():
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(12, "17:11:01", size=0), instant("17:11:02"))
    assert feed.anchor is None
    feed.record(frame(13, "17:10:59", symbol="FEB27"), instant("17:11:03"))
    assert feed.active_quotes(instant("17:11:03")) == {}
    with pytest.raises(ValueError, match="A3_VISOR_SEQUENCE_REGRESSED"):
        feed.record(frame(11, "17:11:02"), instant("17:11:04"))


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


@pytest.fixture
def visor_runtime(tmp_path, monkeypatch):
    """An isolated runtime ledger with operator, release and T-10 proofs."""
    import rc6_paper_admission_gate as gate
    from scripts import rc6_operator_paper_rearm as operator
    from tests.test_rc6_a180_operator_rearm import prepared

    directory, marker, frozen, approval = prepared(tmp_path)
    monkeypatch.setattr(operator, "OPERATOR_DIR_RUNTIME", directory)
    monkeypatch.setattr(operator, "MARKER_RUNTIME", marker)
    monkeypatch.setattr(operator, "FROZEN_RUNTIME", frozen)
    monkeypatch.setenv("POROTA_BUILD_SHA", approval["candidate_sha"])
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", approval["candidate_tree_sha"])
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    if os.geteuid() != 0:
        # GitHub's non-root runner cannot create namespace-root files. Keep
        # the real intent, release and session checks on these local fixtures.
        def read_approval(root):
            return json.loads((root / operator.RECEIPT_NAME).read_text())

        read_gate = gate._read_gate
        monkeypatch.setattr(gate, "evaluate_rearm", partial(operator.evaluate_rearm, read_receipt=read_approval))
        monkeypatch.setattr(gate, "_read_gate", lambda path, **_: read_gate(path, root_owned=False))
    daily = directory / "paper-preopen-v2.json"
    monkeypatch.setattr(gate, "RUNTIME_V2_RECEIPT", daily)
    daily.write_text(json.dumps({
        "schema": "RC6_PAPER_PREOPEN_GATE_V2", "phase": "T_MINUS_10",
        "issued_at_ar": "2026-12-11T10:20:06-03:00", "trade_day_ar": "2026-12-11",
        "market_provider": "IOL_REST", "candidate_sha": approval["candidate_sha"],
        "status": "GO_PAPER_SCALPING", "reason": "PREOPEN_GREEN_RELEASE_PAPER_ZERO",
    }))
    at = [instant("17:18:02")]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at[0].astimezone(tz)

    monkeypatch.setattr(gate, "datetime", Clock)
    assert gate.paper_admission_check().t10_state == "T10_CURRENT"
    location = str(tmp_path / "paper.sqlite")
    monkeypatch.setenv("PAPER_V17_DB_PATH", location)
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "50000000")
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    monkeypatch.setenv("PAPER_AI_GATE_MODE", "OFF")
    monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE", "REPORT_ONLY")
    store = PaperStore(location)
    with store.connect() as db:
        db.execute("INSERT INTO paper_exit_reader_state VALUES (1,?,'READY','fixture')", (at[0].isoformat(),))
    return store, at, daily


@pytest.mark.parametrize("symbol", ["DIC26", "ENE27", "FEB27"])
@pytest.mark.parametrize("revoke_before_commit", [False, True])
def test_runtime_clock_requires_live_authority_at_commit_but_keeps_exit(
        visor_runtime, monkeypatch, symbol, revoke_before_commit):
    from bv_paper_runtime import run_clock
    import rc6_futures_visor as visor

    store, at, daily = visor_runtime
    feeds = []

    class ReplayFeed(VisorFuturesFeed):
        def __init__(self, **limits):
            super().__init__(**limits)
            feeds.append(self)
            self.start_session(instant("17:11:00"))
            for i in range(8):
                price = 1500 + 10 * i
                stamp = instant(f"17:{11+i}:02")
                self.record(frame(100 + i, f"17:{11+i}:01", symbol=symbol,
                                  bid=str(price), offer=str(price + 1)), stamp)
                if i < 7:
                    store.add_quote(self.active_quotes(stamp)[f"DLR/{symbol}"])

        def serve(self, stop):
            pass  # The replay never opens a transport.

    monkeypatch.setattr(visor, "VisorFuturesFeed", ReplayFeed)
    if revoke_before_commit:
        locked = PaperBroker._future_locked_admission

        def revoke(self, *args, **kwargs):
            daily.unlink()
            return locked(self, *args, **kwargs)

        monkeypatch.setattr(PaperBroker, "_future_locked_admission", revoke)

    class Stop:
        ticks = 0

        def is_set(self):
            return self.ticks >= 2

        def wait(self, _):
            self.ticks += 1
            if self.ticks == 1 and not revoke_before_commit:
                daily.unlink()
                at[0] = instant("17:18:06")
                feeds[0].record(frame(108, "17:18:05", symbol=symbol, bid="1770", offer="1770.5"), at[0])

    children = SimpleNamespace(gateway_role="iol_gateway", poll=lambda: None, close=lambda: None, snapshot=dict)
    run_clock(store, children, Stop(), clock_fn=lambda: at[0].isoformat(), interval=0)
    with store.connect() as db:
        decisions = [tuple(row) for row in db.execute("SELECT final_result,reason FROM trade_gate_evaluations")]
        positions = [tuple(row) for row in db.execute("SELECT symbol,status FROM paper_future_positions")]
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        if revoke_before_commit:
            assert decisions == [("BLOCKED", "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID")]
            assert positions == []
        else:
            assert decisions == [("OPENED_SIMULATED", "FUTURES_PAPER_OPENED_SIMULATED")]
            assert positions == [(f"DLR/{symbol}", "CLOSED")]
            assert db.execute("SELECT COUNT(*) FROM paper_future_marks").fetchone()[0] > 0


def test_visor_guard_rejects_other_sources_contracts_sessions_and_stale_trades(visor_runtime, monkeypatch):
    import rc6_paper_admission_gate as gate

    store, at, daily = visor_runtime
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:17:00"))
    feed.record(frame(12, "17:18:01"), at[0])
    q = feed.active_quotes(at[0])["DLR/ENE27"]
    guard = partial(gate.visor_futures_admission_guard, feed=feed)
    assert guard(q, store) == (True, "")
    assert gate.paper_admission_guard(q, store) == (False, "IOL_SPECIALIZED_ENTRY_EVIDENCE_REQUIRED")
    for change in ({"metadata_source": "IOL_REST"}, {"a3_book_evidence": None},
                   {"symbol": "DLR/MAR27"}, {"ask_size": Decimal("0")}):
        assert guard(replace(q, **change), store) == (False, "IOL_FUTURES_BOOK_UNVERIFIED")
    assert guard(replace(q, contract=CONTRACTS["DLR/FEB27"]), store) == (False, "PAPER_EXACT_CONTRACT_MISMATCH")
    feed.record(frame(13, "17:00:00", symbol="FEB27"), at[0])
    assert guard(feed.active_quotes(at[0])["DLR/FEB27"], store) == (False, "TRADE_STALE")
    with monkeypatch.context() as other:
        other.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
        assert guard(q, store) == (False, "A3_VISOR_PROFILE_REQUIRED")
    with monkeypatch.context() as other:
        other.setenv("POROTA_CANDIDATE_TREE_SHA", "f" * 40)
        assert guard(q, store) == (False, "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM")
    feed.start_session(at[0])
    assert guard(q, store) == (False, "IOL_FUTURES_BOOK_UNVERIFIED")
    daily.unlink()
    assert guard(q, store) == (False, "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID")


@pytest.mark.parametrize("symbol", ["DIC26", "ENE27", "FEB27"])
def test_canonical_paper_entry_mark_and_exit_use_the_current_sequenced_book(visor_runtime, symbol):
    import rc6_paper_admission_gate as gate

    store, at, _ = visor_runtime
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    broker = PaperBroker(
        store, initial_cash="10000000", risk_pct="0.05", participation="1",
        max_position_pct="1", max_total_exposure_pct="1",
        clock_fn=lambda: at[0].isoformat(), daily_loss_pct="5", daily_soft_stop_pct="4",
        ai_mode="OFF", admission_guard=partial(gate.visor_futures_admission_guard, feed=feed),
    )
    broker.a3_future_feed = feed
    feed.start_session(instant("17:18:00"))
    feed.record(frame(281258, "17:18:01", symbol=symbol), at[0])
    q = feed.active_quotes(at[0])[f"DLR/{symbol}"]
    store.add_quote(q)
    entry, reason, lifecycle = broker.admit_paper_candidate(q, Decimal("0.80"), {"samples": 8})
    assert entry, reason
    assert store.active_future_positions()[0]["lifecycle_id"] == lifecycle

    # Native A3 keeps its own exact position/contract and sequenced quote.
    # The general IOL exit collector must never fetch that position or use
    # a retired PPI-era futures Book adapter, even when it is the only open.
    from bv_paper_runtime import collect_exit_books
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from unittest.mock import patch
    reader = IOLGatewayMarketReader(object(), consumer="exit_reader")
    with patch.object(reader, "observe", side_effect=AssertionError("IOL_MUST_NOT_READ_A3")) as observe:
        verified = set()
        assert collect_exit_books(reader, store, object(), at[0].isoformat(), verified=verified) == 0
        assert not verified and observe.call_count == 0
    persisted = store.latest_quote({"symbol": f"DLR/{symbol}", "asset_class": "FUTUROS",
                                    "market": "A3", "currency": "ARS", "settlement": "INMEDIATA"})
    assert persisted.contract == CONTRACTS[f"DLR/{symbol}"]
    assert persisted.book_at == q.book_at and persisted.bid == q.bid
    assert persisted.metadata_source == q.metadata_source == "A3_VISOR_SEQUENCED"

    feed.invalidate("A3_VISOR_DISCONNECTED")
    broker.supervise_futures(at[0].isoformat())
    assert not broker._close_future(q, store.active_future_positions()[0], "EOD_PAPER")
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_future_marks").fetchone()[0] == 0

    feed.start_session(instant("17:18:09"))
    at[0] = instant("17:18:13")
    feed.record(frame(300462, "17:18:12", symbol=symbol, bid="1770", offer="1770.5"), at[0])
    broker.supervise_futures(at[0].isoformat())
    assert store.active_future_positions() == []
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        receipts = {
            item[0] for item in db.execute("SELECT schema_version FROM decision_evidence_snapshots")
        }
        assert "RC6_FUTURE_ATOMIC_A3_VISOR_QUOTE_V1" in receipts


def test_native_quote_clock_uses_shared_contract_without_transport_or_mode_manager(monkeypatch):
    import builtins
    import be_paper_engine as paper
    import rc6_futures_visor as visor
    import rc6_a3_book_contract as book
    from rc6_market_quote_contract import Quote, D
    from rc6_runtime_default_contract import PAPER_DEFAULTS
    from porota_mode_manager import PAPER_DEFAULTS as legacy_defaults

    assert paper.Quote is Quote and paper.D is D
    assert visor.book_clock_error is book.book_clock_error
    assert visor.snapshot_identity_valid is book.snapshot_identity_valid
    assert visor.CONTRACTS is book.CONTRACTS
    assert legacy_defaults is PAPER_DEFAULTS
    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(281258, "17:11:01"), instant("17:11:02"))
    q = feed.active_quotes(instant("17:11:03"))["DLR/ENE27"]
    assert type(q) is Quote
    real_import = builtins.__import__
    def without_worker(name, *args, **kwargs):
        if name in {"be_paper_engine", "rc6_futures_visor", "porota_mode_manager"}:
            raise AssertionError("pure quote proof loaded runtime authority")
        return real_import(name, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(builtins, "__import__", without_worker)
        assert q.time_error(instant("17:11:03"), require_trade=True) == ""
        damaged = replace(q, a3_book_evidence={**q.a3_book_evidence, "anchor_sequence": 0})
        assert damaged.time_error(instant("17:11:03"), require_trade=True) == "A3_VISOR_BOOK_PROOF_UNVERIFIED"

"""Surviving factual #279 regressions, independent of retired tenure trials.

The hypothetical 1/3/12-month Shadow cases and their dashboard pages are no
longer an operational product. Native FCI cash, exact class, payment custody
and maturity are separately guarded by test_rc6_fund_native_paper.py and
native strategy/allocation suites. The checks below cover retained real
source observations, canonical detail, and bounded publication.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from be_paper_engine import D, PaperStore, Quote
from bs_instrument_contracts import InstrumentContract
from rc6_paper_admission_gate import iol_market_quote_reason
from rc6_paper_evidence_files import EvidenceFiles, EvidencePayloadLimit
from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
from rc6_trader_dashboard.components import Field, value_html
from scripts.rc6_candle_inmarket_evidence import confirm_boundary, IOL_SAMPLE_SOURCE

KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")


def book(at):
    contract = InstrumentContract("GGAL", "ACCIONES", "ARS", "BYMA", "A-24HS", D(1), D(1), "IOL_REST")
    stamp = at.isoformat()
    proof = dict(identity=list(KEY), gateway_generation="b"*64, trade_at=stamp,
                 price="100", received_at=stamp, quote_received_at=stamp)
    return Quote("GGAL", "ACCIONES", "A-24HS", D(100), D("99.90"), D("100.10"), D(1000), D(1000), stamp,
        currency="ARS", market="BYMA", metadata_source="IOL_REST", contract=contract,
        book_at=stamp, trade_at=stamp, last_kind="TRADE", iol_trade_evidence=proof)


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

def test_native_latest_pair_does_not_revive_an_older_quote(tmp_path):
    at = datetime.fromisoformat("2026-12-10T12:00:00-03:00")
    store = PaperStore(str(tmp_path / "paper.db"))
    q = book(at)
    position = dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), KEY))
    def valid():
        with store.connect() as db:
            latest = quote_from_snapshot(latest_quote_row(db, position))
        return bool(latest.contract and latest.contract.key == KEY and not iol_market_quote_reason(latest, at))
    store.add_quote(q)
    assert valid()
    for bad in (replace(q, bid_size=D(0)), replace(q, contract=None),
                replace(q, iol_trade_evidence=None),
                replace(q, iol_trade_evidence=dict(q.iol_trade_evidence, price="123")),
                replace(q, observed_at=(at + timedelta(minutes=1)).isoformat()),
                replace(q, opening_block_reason="HOLD")):
        store.add_quote(bad)
        assert not valid()
        store.add_quote(q)
        assert valid()


def test_paper_writer_never_replaces_a_readable_cut_with_an_oversize_report(tmp_path):
    with EvidenceFiles(tmp_path) as files:
        files.write("demo.json", {"known": "good"})
        before = files.read("demo.json")
        prior = files.payload_limit
        with pytest.raises(EvidencePayloadLimit):
            files.write("demo.json", {"payload": "A"*2048}, payload_limit=1024)
        assert files.read("demo.json") == before and files.payload_limit == prior
        files.write("unrelated.json", {"pad": "A"*2048})
        assert len(files.read("unrelated.json")["pad"]) == 2048


def test_publication_limit_cannot_expand_the_store_budget(tmp_path):
    with EvidenceFiles(tmp_path, payload_limit=1024) as files:
        for bad in (0, -1, 2.5, True):
            with pytest.raises(ValueError, match="INVALID_EVIDENCE_BUDGET"):
                files.write("demo.json", {}, payload_limit=bad)
        with pytest.raises(EvidencePayloadLimit):
            files.write("demo.json", {"pad": "a"*2048}, payload_limit=4*1024**2)
        assert files.read("demo.json") is None

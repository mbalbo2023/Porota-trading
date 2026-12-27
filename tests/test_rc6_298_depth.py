"""IOL source labels through the scanner, PAPER SQLite and SHADOW reader."""
from collections import Counter
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from be_paper_engine import PaperStore
from rc6_iol_market_gateway import IOLGatewayMarketReader
from rc6_iol_trade_stream import last_trade
from rc6_shadow_runtime.preopen import IDENTITY_FIELDS, _reported_unit
from tests.test_rc6_iol_migration_offhost import GGAL, iol_gateway, register


def _persist(tmp_path, gateway, depth):
    server, client, transport, _ = gateway
    register(client, "scanner")
    now = transport.now
    event = {"type": "T", "code": 200, "msg": {"S": GGAL[0], "M": "BCBA", "T": transport.term,
             "D": (now - timedelta(seconds=2)).isoformat(), "P": 100, "X": 100, "TS": 600}}
    wire, evidence = last_trade(event, now - timedelta(seconds=1))
    server.trade_stream = SimpleNamespace(want=lambda key: None, state="SUBSCRIBED",
        observation=lambda key: (evidence, "") if key == wire else (None, "IOL_TRADE_SAMPLE_ABSENT"))
    transport.overrides[GGAL[0]] = {"units_per_lot": 1}
    transport.overrides["quote"] = {"volume": {"shares": 100, "amount": 10000}}
    transport.overrides["depth"] = depth
    market = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: now)
    observed = market.observe(GGAL, priority="HOT")
    assert transport.calls == ["token", GGAL[0], "quote", "depth"]
    assert observed.quote.iol_trade_evidence["day_nominals"] == "600"
    assert "depth_trace" not in evidence
    store = PaperStore(str(tmp_path / "spot.db"))
    store.add_quote(observed.quote)
    with store.connect() as db:
        snapshot = dict(db.execute("SELECT * FROM market_snapshots").fetchone())
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    assert store.quote_from_snapshot(snapshot).iol_trade_evidence == observed.quote.iol_trade_evidence
    raw = snapshot["iol_trade_evidence"]
    assert len(raw.encode()) <= 4096 and "unknown-private-value" not in raw
    native = json.loads(raw)
    assert (native.get("depth_basis") or native["depth_trace"])["digest"] == observed.book.data_sha256
    return {**snapshot, "native_evidence": native}


def _read(snapshot):
    return _reported_unit(snapshot, dict(zip(IDENTITY_FIELDS, GGAL)), Counter())


@pytest.mark.parametrize(("payload", "labels", "reason"), [
    ({}, "---", "IOL_UNIT_MISSING"),
    ({"size_unit": "unknown-private-value"}, "X--", "IOL_UNIT_UNSUPPORTED"),
    ({"size_unit": "UNITS", "sizeUnit": "SHARES"}, "C--", "IOL_UNIT_CONFLICT"),
    ({"size_unit": "SHARES"}, "S--", "VERIFIED_SHARES"),
    ({"bids": [{"price": 99, "size": 2, "size_unit": "UNITS"}, {"price": 99.9, "size": 7}],
      "asks": [{"price": 100.1, "size": 1, "size_unit": "SHARES"}]}, "--S", "IOL_UNIT_ONE_SIDE"),
    ({"bids": [{"price": 99.9, "size": 2, "sizeUnit": "units"}],
      "asks": [{"price": 100.1, "size": 1, "size_unit": "UNITS"}]}, "-UU", "VERIFIED_UNITS"),
])
def test_298_depth_labels_are_bound_to_the_persisted_best_levels(tmp_path, iol_gateway, payload, labels, reason):
    row = _persist(tmp_path, iol_gateway, payload)
    proof = row["native_evidence"]
    assert proof["depth_trace"]["labels"] == labels
    assert _read(row)[1] == reason
    if reason.startswith("IOL_"):
        assert _read({**row, "contract_json": '{"quantity_unit":"SHARES"}'}) == ("NO_VERIFICADO", reason)
    proof.pop("depth_basis" if "depth_basis" in proof else "depth_unit_reason")
    assert _read(row) == ("NO_VERIFICADO", "IOL_DEPTH_PROJECTION_LOST")


def test_298_modified_sql_row_or_projection_cannot_qualify(tmp_path, iol_gateway):
    row = _persist(tmp_path, iol_gateway, {"size_unit": "SHARES"})
    for field in ("bid", "ask", "bid_size", "ask_size", "observed_at", "book_at"):
        assert _read({**row, field: "0"}) == ("NO_VERIFICADO", "IOL_DEPTH_PROJECTION_MISMATCH")
    proof = row["native_evidence"]
    proof["depth_basis"]["unit"] = "UNITS"
    assert _read(row) == ("NO_VERIFICADO", "IOL_DEPTH_PROJECTION_MISMATCH")
    proof["depth_basis"]["unit"] = "SHARES"
    proof["depth_trace"]["labels"] = "---"
    assert _read(row) == ("NO_VERIFICADO", "IOL_DEPTH_PROJECTION_MISMATCH")

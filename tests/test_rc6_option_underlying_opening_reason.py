"""Diagnostic only: preserve known source/capacity veto without granting an option."""
from dataclasses import replace
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore, Quote
from tests.test_rc6_option_paper_strategy import _inputs, _iol_option_quote, AT


@pytest.mark.parametrize("original,expected", [
    ("IOL_GATEWAY_RATE_HOLD", "IOL_GATEWAY_RATE_HOLD"),
    ("PPI_FULL_KEY_NOT_PROVIDER_ATTESTED", "PPI_FULL_KEY_NOT_PROVIDER_ATTESTED"),
    ("PROVIDER_SECRET_RAW_42", "UNDERLYING_OPENING_CAUSE_UNCLASSIFIED"),
    ("provider raw\nprivate", "UNDERLYING_OPENING_CAUSE_UNCLASSIFIED"),
])
def test_option_underlying_veto_retains_only_known_reason_code(tmp_path, monkeypatch, original, expected):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr("rc6_paper_runtime_safety.runtime_admission_context",
                        lambda store: (True, ""))
    store = PaperStore(str(tmp_path / "option.db"))
    broker = PaperBroker(store, clock_fn=lambda: AT.isoformat())
    q = _iol_option_quote(_inputs()[0])
    identity = ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
    with store.connect() as c:
        c.execute("""CREATE TABLE financial_instrument_catalog (
            ticker, instrument_type, market, currency, settlement, status, capability)""")
        c.execute("""CREATE TABLE candidate_identity_v2 (
            ticker, instrument_type, market, currency, settlement, status, can_simulate)""")
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?)",
                  identity + ("AVAILABLE", "READY_PAPER_SPOT"))
        c.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?)", identity + ("AVAILABLE", 1))
    stamp = AT.isoformat()
    receipt = {"identity": list(identity), "gateway_generation": "a" * 64,
               "trade_at": stamp, "received_at": stamp, "quote_received_at": stamp, "price": "100"}
    parent = Quote("GGAL", "ACCIONES", "INMEDIATA", Decimal(100), Decimal(100), Decimal("100.1"),
                   Decimal(500), Decimal(500), stamp, currency="ARS", market="BYMA",
                   metadata_source="IOL_REST", book_at=stamp, trade_at=stamp, last_kind="TRADE",
                   iol_trade_evidence=receipt)
    store.add_quote(replace(parent, opening_block_reason=original))
    action, score, reason, features = broker._decide_option(q, AT)
    assert (action, score, reason) == ("HOLD", 0, "OPTION_UNDERLYING_OPENING_BLOCKED")
    audit = features["underlying_receipt"]
    assert audit["status"] == "UNDERLYING_OPENING_BLOCKED"
    assert audit["opening_block_reason_code"] == expected
    assert audit["entry_authority"] is False and features["signal_ready"] is False
    if original != expected:
        assert original not in repr(features)
    assert not store.open_positions()
    # A later valid parent snapshot must not inherit that cause, even if a
    # caller reuses the diagnostic dictionary and the signal is not mature.
    store.add_quote(parent)
    broker._option_underlying_evidence(q, AT, diagnostics=audit)
    assert "opening_block_reason_code" not in audit
    assert audit["status"] != "UNDERLYING_OPENING_BLOCKED"

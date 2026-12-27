"""Pure native A3 book identity and clock proof, without a stream or orders."""
from __future__ import annotations

from decimal import Decimal
import re

from bs_instrument_contracts import InstrumentContract, aware_datetime
from rc6_a3_future_contract_policy import (
    A3_TZ, VISOR_CONTRACT_KNOWN_AT, VISOR_CONTRACT_SOURCE, VISOR_DLR_EXPIRY_DAYS,
    paper_session_state, standard_dlr_terms,
)


SOURCE = "A3_VISOR_SEQUENCED"
CLOCK_BASIS = "SYNCHRONIZED_SNAPSHOT_RECEIPT"
SECURITIES = {f"rx_DDF_DLR_{symbol.split('/')[1]}": symbol for symbol in VISOR_DLR_EXPIRY_DAYS}
SECURITY_BY_SYMBOL = {symbol: identity for identity, symbol in SECURITIES.items()}


def visor_contract(symbol):
    terms = standard_dlr_terms(symbol, visor=True)
    if terms is None:
        raise ValueError("A3_VISOR_CONTRACT_UNREVIEWED")
    return InstrumentContract(
        symbol=symbol, family="FUTUROS", currency="ARS", market="A3", settlement="INMEDIATA",
        cash_multiplier=Decimal("1000"), minimum_quantity=Decimal("1"), quantity_step=Decimal("1"),
        paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE", paper_margin_rate=Decimal("1"),
        metadata_source=VISOR_CONTRACT_SOURCE, **terms,
    )


CONTRACTS = {symbol: visor_contract(symbol) for symbol in VISOR_DLR_EXPIRY_DAYS}


def snapshot_identity_valid(quote):
    evidence = quote.get("a3_book_evidence")
    return (
        quote.get("metadata_source") == SOURCE
        and isinstance(evidence, dict)
        and evidence.get("security_id") == SECURITY_BY_SYMBOL.get(quote.get("symbol"))
        and quote.get("symbol") in CONTRACTS
        and (quote.get("asset_class"), quote.get("market"), quote.get("currency"), quote.get("settlement"))
        == ("FUTUROS", "A3", "ARS", "INMEDIATA")
    )


def book_clock_error(quote, as_of, *, book_seconds, trade_seconds):
    """Validate a local receipt for a live full snapshot and its stream anchor."""
    if not snapshot_identity_valid(quote):
        return "A3_VISOR_BOOK_PROOF_REQUIRED"
    evidence = quote["a3_book_evidence"]
    try:
        at = aware_datetime(as_of)
        captured = aware_datetime(quote["observed_at"])
        started = aware_datetime(evidence["subscribed_at"])
        anchor_trade = aware_datetime(evidence["anchor_trade_at"])
        anchor_received = aware_datetime(evidence["anchor_received_at"])
        if (
            evidence["clock_basis"] != CLOCK_BASIS
            or not re.fullmatch(r"[0-9a-f]{32}", evidence["session"])
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["frame_sha256"])
            or type(evidence["sequence"]) is not int or evidence["sequence"] <= 0
            or evidence["anchor_symbol"] not in CONTRACTS
            or type(evidence["anchor_sequence"]) is not int or evidence["anchor_sequence"] <= 0
            or not re.fullmatch(r"[0-9a-f]{64}", evidence["anchor_frame_sha256"])
            or (evidence["anchor_symbol"] == quote["symbol"] and (
                evidence["anchor_sequence"] > evidence["sequence"] or
                (evidence["anchor_sequence"] == evidence["sequence"] and
                 evidence["anchor_frame_sha256"] != evidence["frame_sha256"])))
            or aware_datetime(quote["book_at"]) != captured
            or not aware_datetime(VISOR_CONTRACT_KNOWN_AT) <= started <= anchor_trade <= anchor_received <= captured <= at
            or at.astimezone(A3_TZ).date() != started.astimezone(A3_TZ).date()
            or paper_session_state(captured)
        ):
            return "A3_VISOR_BOOK_PROOF_UNVERIFIED"
        if ((at - captured).total_seconds() > book_seconds
                or (anchor_received - anchor_trade).total_seconds() > book_seconds
                or (at - anchor_trade).total_seconds() > trade_seconds):
            return "A3_VISOR_BOOK_OR_STREAM_STALE"
    except (ValueError, TypeError, KeyError, OverflowError):
        return "A3_VISOR_BOOK_PROOF_UNVERIFIED"
    return ""

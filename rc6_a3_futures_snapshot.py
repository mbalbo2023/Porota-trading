"""Bounded, offline-verifiable A3 DLR samples for SHADOW research."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, DecimalException
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from fd_a3_identity_mapper_rc6 import align_dlr
from porota_mode_manager import PAPER_DEFAULTS
from rc6_performance.common import canonical, digest, number, stamp
from rc6_ppi_future_contract_policy import A3_TZ, paper_session_state, standard_dlr_terms

SCHEMA = "porota.rc6.a3.futures-snapshot.v1"
SOURCE = "A3_PRIMARY_PRODUCTION_WS"
BOOK_MAX_AGE = timedelta(seconds=int(PAPER_DEFAULTS["PAPER_BOOK_MAX_AGE_SECONDS"]))
TRADE_MAX_AGE = timedelta(seconds=int(PAPER_DEFAULTS["PAPER_TRADE_MAX_AGE_SECONDS"]))
_MAX_BYTES = 8192
_QUOTE_KEYS = {"bid", "ask", "bid_size", "ask_size", "last", "last_size", "book_at", "trade_at", "observed_at"}
_PAYLOAD_KEYS = {
    "schema", "source", "authority", "real_routes_used", "symbol", "provider_symbol",
    "provider_market", "currency", "expires_at", "cash_multiplier", "min_price_increment",
    "contract_received_at", "frame_sha256", "quote",
}


def evaluate(payload, *, as_of):
    """Return a research quote after revalidating identity, depth and causality.

    The source-frame digest links the collection. The local receipt digest
    detects changes in storage and does not authenticate provider bytes.
    """
    if (not isinstance(payload, dict) or payload.keys() != _PAYLOAD_KEYS
            or payload["schema"] != SCHEMA or payload["source"] != SOURCE
            or payload["authority"] != "SHADOW_ONLY" or payload["real_routes_used"] != []
            or payload["provider_market"] != "ROFX" or payload["currency"] != "ARS"
            or not isinstance(payload["frame_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", payload["frame_sha256"])):
        raise ValueError("A3_SNAPSHOT_PROVENANCE_UNVERIFIED")

    symbol, provider = payload["symbol"], payload["provider_symbol"]
    terms = standard_dlr_terms(symbol)
    if terms is None or symbol != symbol.strip().upper():
        raise ValueError("A3_DLR_SERIES_UNREVIEWED")
    if provider != symbol and provider != align_dlr(porota_symbol=symbol, a3_symbol=provider).a3_symbol:
        raise ValueError("A3_CONTRACT_IDENTITY_MISMATCH")
    try:
        expiry, at, observed_expiry = (stamp(value) for value in (
            terms["expires_at"], as_of, payload["expires_at"],
        ))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("A3_SNAPSHOT_CLOCK_INVALID") from None
    tick = Decimal(terms["price_tick"])
    if (observed_expiry != expiry or number(payload["cash_multiplier"]) != 1000
            or number(payload["min_price_increment"]) != tick):
        raise ValueError("A3_CONTRACT_TERMS_MISMATCH")
    if at < stamp(terms["price_tick_known_at"]) or at >= expiry or paper_session_state(at):
        raise ValueError("OUTSIDE_FUTURES_PAPER_WINDOW")

    quote = payload["quote"]
    if not isinstance(quote, dict) or quote.keys() != _QUOTE_KEYS:
        raise ValueError("A3_SNAPSHOT_QUOTE_INVALID")
    try:
        received, book, trade, contract_seen = (stamp(value) for value in (
            quote["observed_at"], quote["book_at"], quote["trade_at"], payload["contract_received_at"],
        ))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("A3_SNAPSHOT_CLOCK_INVALID") from None
    day = at.astimezone(A3_TZ).date()
    for value, label, max_age in ((received, "RECEIPT", BOOK_MAX_AGE),
                                  (book, "BOOK", BOOK_MAX_AGE),
                                  (trade, "TRADE", TRADE_MAX_AGE)):
        if (value > received or not timedelta(0) <= at - value <= max_age
                or value.astimezone(A3_TZ).date() != day or paper_session_state(value)):
            raise ValueError(f"A3_{label}_STALE_OR_FUTURE")
    if (not timedelta(0) <= received - contract_seen <= BOOK_MAX_AGE
            or contract_seen.astimezone(A3_TZ).date() != day or paper_session_state(contract_seen)):
        raise ValueError("A3_CONTRACT_RECEIPT_STALE_OR_FUTURE")

    try:
        bid, ask, last = (number(quote[k], positive=True) for k in ("bid", "ask", "last"))
        sizes = [number(quote[k], positive=True) for k in ("bid_size", "ask_size", "last_size")]
        if (ask < bid or any(price % tick for price in (bid, ask, last))
                or any(size != size.to_integral_value() for size in sizes)):
            raise ValueError("A3_SNAPSHOT_PRICE_GRID_OR_DEPTH_INVALID")
    except DecimalException:
        raise ValueError("A3_SNAPSHOT_PRICE_GRID_OR_DEPTH_INVALID") from None

    return {**quote, "symbol": symbol, "market": "A3", "asset_class": "FUTUROS",
            "currency": "ARS", "settlement": "INMEDIATA", "last_kind": "TRADE", "source": SOURCE}


def _read(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("A3_SNAPSHOT_SIZE_LIMIT")
    return raw


def save(path, payload):
    """Publish one private-size snapshot atomically. Identical retries are safe."""
    evaluate(payload, as_of=payload["quote"]["observed_at"])
    sha256 = digest(payload)
    raw = (canonical({"snapshot": payload, "sha256": sha256}) + "\n").encode()
    if len(raw) > _MAX_BYTES:
        raise ValueError("A3_SNAPSHOT_SIZE_LIMIT")
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, prefix=".a3-future-", delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                os.link(staged, path)
            except FileExistsError:
                if _read(path) != raw:
                    raise ValueError("A3_SNAPSHOT_ALREADY_EXISTS") from None
        finally:
            staged.unlink()
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    return sha256


def replay(path, *, as_of):
    try:
        envelope = json.loads(_read(path))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("A3_SNAPSHOT_INVALID_JSON") from None
    if (not isinstance(envelope, dict) or envelope.keys() != {"snapshot", "sha256"}
            or envelope["sha256"] != digest(envelope["snapshot"])):
        raise ValueError("A3_SNAPSHOT_DIGEST_MISMATCH")
    payload = envelope["snapshot"]
    quote = evaluate(payload, as_of=as_of)
    return {
        "schema": SCHEMA, "state": "OBSERVED", "authority": "SHADOW_ONLY", "quote": quote,
        "sha256": envelope["sha256"], "frame_sha256": payload["frame_sha256"],
        "provider_symbol": payload["provider_symbol"], "real_routes_used": [],
    }

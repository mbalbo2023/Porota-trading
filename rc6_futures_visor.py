"""Read-only, sequenced top of book for the three reviewed A3 DLR series."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from threading import Lock
from uuid import uuid4

from bs_instrument_contracts import InstrumentContract, aware_datetime, decimal_value
from rc6_ppi_future_contract_policy import (
    A3_TZ, VISOR_CONTRACT_KNOWN_AT, VISOR_CONTRACT_SOURCE, VISOR_DLR_EXPIRY_DAYS,
    paper_session_state, standard_dlr_terms,
)


SOURCE = "A3_VISOR_SEQUENCED"
CLOCK_BASIS = "SYNCHRONIZED_SNAPSHOT_RECEIPT"
ORIGIN = "https://visordeprecios.a3mercados.com.ar"
SOCKET = "wss://visordeprecios.a3mercados.com.ar/ws?session_id=undefined&conn_id=undefined"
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


@dataclass(frozen=True)
class Snapshot:
    symbol: str
    sequence: int
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    last: Decimal
    trade_at: datetime | None
    received_at: datetime
    frame_sha256: str


def parse_snapshot(frame, at):
    # Primary's md stream uses complete level-one records. Sequence is not a
    # sequence of updates for this instrument alone: jumps do not imply gaps.
    fields = frame[2:].split("|")
    symbol = SECURITIES[fields[0]]
    if len(fields) != 21:
        raise ValueError("A3_VISOR_SNAPSHOT_INCOMPLETE")
    sequence = int(fields[1])
    contract = CONTRACTS[symbol]
    bid_size, bid, ask, ask_size = (
        decimal_value(value, "A3 top of book", positive=True) for value in fields[2:6]
    )
    contract.quantity(bid_size)
    contract.quantity(ask_size)
    contract.price(bid, price_kind="QUOTE")
    contract.price(ask, price_kind="QUOTE")
    trade_at = aware_datetime(fields[7]) if fields[7] else None
    last = decimal_value(fields[6] or "0", "A3 last", nonnegative=True)
    if sequence <= 0 or bid > ask or (trade_at is not None and (last <= 0 or trade_at > at)):
        raise ValueError("A3_VISOR_SNAPSHOT_INVALID")
    if trade_at is not None:
        contract.price(last, price_kind="TRADE")
    return Snapshot(
        symbol, sequence, bid, ask, bid_size, ask_size, last, trade_at, at,
        sha256(frame.encode()).hexdigest(),
    )


class VisorFuturesFeed:
    """One connection, with a live trade anchor and a fence for each snapshot."""

    def __init__(self, *, book_seconds, trade_seconds, session_allowed=None):
        self.book_seconds = book_seconds
        self.trade_seconds = trade_seconds
        # The controller owns the optional calendar/held-EXIT gate. In the
        # hot receive path this is only an in-process Event, never a DB read.
        self.session_allowed = session_allowed if session_allowed is not None else lambda: True
        self.lock = Lock()
        self.session = None
        self.subscribed_at = None
        self.anchor = None
        self.quotes = {}
        self.sequences = {}
        self.state = "WAITING_FOR_MARKET"

    def start_session(self, at):
        with self.lock:
            self.session = uuid4().hex
            self.subscribed_at = at
            self.anchor = None
            self.quotes.clear()
            self.sequences.clear()
            self.state = "WAITING_FOR_LIVE_TRADE"

    def invalidate(self, state):
        with self.lock:
            self._invalidate_locked(state)

    def _invalidate_locked(self, state):
        self.session = None
        self.anchor = None
        self.quotes.clear()
        self.sequences.clear()
        self.state = state

    def record(self, frame, at):
        if not isinstance(frame, str) or not frame.startswith("M:"):
            return
        header = frame[2:].split("|", 2)
        symbol = SECURITIES.get(header[0])
        if symbol is None:
            return
        from be_paper_engine import Quote

        with self.lock:
            if self.session is None:
                return
            try:
                sequence = int(header[1])
                if sequence <= 0:
                    raise ValueError("A3_VISOR_SEQUENCE_INVALID")
            except (ValueError, IndexError):
                self.quotes.pop(symbol, None)
                return
            if at < self.subscribed_at:
                self._invalidate_locked("A3_VISOR_RECEIPT_BEFORE_SESSION")
                raise ValueError("A3_VISOR_RECEIPT_BEFORE_SESSION")
            previous = self.sequences.get(symbol, 0)
            if sequence == previous:
                existing = self.quotes.get(symbol)
                digest = sha256(frame.encode()).hexdigest()
                # Other books may still use an older anchor after rotation.
                anchor = self.anchor
                borrowed = (quote.a3_book_evidence for quote in self.quotes.values())
                if ((anchor and anchor.symbol == symbol and anchor.sequence == previous
                     and anchor.frame_sha256 != digest)
                        or any(proof["anchor_symbol"] == symbol and proof["anchor_sequence"] == previous
                               and proof["anchor_frame_sha256"] != digest for proof in borrowed)):
                    self._invalidate_locked("A3_VISOR_ANCHOR_CONFLICT")
                    raise ValueError("A3_VISOR_ANCHOR_CONFLICT")
                if existing and existing.a3_book_evidence["frame_sha256"] != digest:
                    self.quotes.pop(symbol, None)
                return
            if sequence < previous:
                # Invalidate every book before the transport reconnects.
                self._invalidate_locked("A3_VISOR_SEQUENCE_REGRESSED")
                raise ValueError("A3_VISOR_SEQUENCE_REGRESSED")
            # An empty, crossed or otherwise unexecutable book still supersedes
            # the previous sequence. It must never become a clock anchor.
            self.sequences[symbol] = sequence
            try:
                snapshot = parse_snapshot(frame, at)
            except (ValueError, TypeError, ArithmeticError):
                self.quotes.pop(symbol, None)
                return
            trade = snapshot.trade_at
            if (trade and self.subscribed_at <= trade <= at
                    and (at - trade).total_seconds() <= self.book_seconds
                    and (self.anchor is None or trade > self.anchor.trade_at)):
                self.anchor = snapshot
            if self.anchor is None or (at - self.anchor.trade_at).total_seconds() > self.trade_seconds:
                self.quotes.clear()
                self.state = "WAITING_FOR_LIVE_TRADE"
                return
            evidence = {
                "clock_basis": CLOCK_BASIS, "session": self.session, "security_id": SECURITY_BY_SYMBOL[symbol],
                "subscribed_at": self.subscribed_at.isoformat(), "sequence": snapshot.sequence,
                "sequence_scope": "FULL_SNAPSHOT_PER_SYMBOL", "continuity": "NO_INCREMENTAL_CHAIN_CLAIM",
                "previous_sequence": previous or None,
                "anchor_scope": "SAME_SERIES" if self.anchor.symbol == symbol else "STREAM_OTHER_SERIES",
                "anchor_symbol": self.anchor.symbol, "anchor_trade_at": self.anchor.trade_at.isoformat(),
                "anchor_received_at": self.anchor.received_at.isoformat(),
                "anchor_sequence": self.anchor.sequence, "anchor_frame_sha256": self.anchor.frame_sha256,
                "frame_sha256": snapshot.frame_sha256,
            }
            stamp = at.isoformat()
            self.quotes[symbol] = Quote(
                symbol, "FUTUROS", "INMEDIATA", snapshot.last, snapshot.bid, snapshot.ask,
                snapshot.bid_size, snapshot.ask_size, stamp, contract=CONTRACTS[symbol],
                market="A3", currency="ARS", metadata_source=SOURCE, book_at=stamp,
                trade_at=trade.isoformat() if trade else None, last_kind="TRADE" if trade else "UNKNOWN",
                a3_book_evidence=evidence,
            )
            self.state = "OBSERVED"

    def observation(self, at):
        with self.lock:
            quotes = {
                symbol: quote for symbol, quote in self.quotes.items()
                if not book_clock_error(vars(quote), at, book_seconds=self.book_seconds,
                                        trade_seconds=self.trade_seconds)
            } if self.session is not None else {}
            state = "A3_VISOR_BOOK_OR_STREAM_STALE" if self.state == "OBSERVED" and not quotes else self.state
            return state, quotes

    def active_quotes(self, at):
        return self.observation(at)[1]

    def _current_reason_locked(self, quote, at):
        if self.session is None:
            return "A3_VISOR_NO_LIVE_SESSION", None
        current = self.quotes.get(quote.symbol)
        if current is None:
            return "A3_VISOR_NO_SYMBOL_BOOK", None
        reason = book_clock_error(vars(current), at, book_seconds=self.book_seconds,
                                  trade_seconds=self.trade_seconds)
        if reason:
            return reason, current
        return ("" if current == quote else "A3_VISOR_BOOK_SUPERSEDED"), current

    def current(self, quote, at):
        with self.lock:
            return not self._current_reason_locked(quote, at)[0]

    def current_diagnostic(self, quote, at):
        """Read the exact same admission predicate under one feed lock. Only
        public market receipt clocks/sequences are recorded, never frames,
        prices, credentials or the stream session token.
        """
        with self.lock:
            reason, current = self._current_reason_locked(quote, at)
            result = {"reason": reason or "READY"}
            for prefix, sample in (("candidate", quote), ("latest", current)):
                if sample is None:
                    continue
                evidence = getattr(sample, "a3_book_evidence", None)
                sequence = evidence.get("sequence") if isinstance(evidence, dict) else None
                if type(sequence) is int and sequence > 0:
                    result[prefix + "_sequence"] = sequence
                try:
                    result[prefix + "_observed_at"] = aware_datetime(sample.observed_at).isoformat()
                except (ValueError, TypeError, AttributeError, OverflowError):
                    pass
            return not reason, result

    def serve(self, stop):
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect

        request = json.dumps({
            "_req": "S", "topicType": "md", "topics": ["md." + name for name in SECURITIES],
            "replace": False,
        })
        while not stop.is_set():
            if not self.session_allowed():
                self.invalidate("FUTURES_CALENDAR_YEAR_UNVERIFIED_NO_ACTIVE_EXIT")
                stop.wait(5)
                continue
            if paper_session_state(datetime.now(timezone.utc)):
                self.invalidate("OUTSIDE_FUTURES_PAPER_WINDOW")
                stop.wait(5)
                continue
            disconnected = "A3_VISOR_DISCONNECTED"
            try:
                with connect(SOCKET, origin=ORIGIN, open_timeout=5, close_timeout=2, max_size=1048576) as socket:
                    if not self.session_allowed():
                        continue
                    self.start_session(datetime.now(timezone.utc))
                    socket.send(request)
                    while (not stop.is_set() and self.session_allowed()
                           and not paper_session_state(datetime.now(timezone.utc))):
                        try:
                            raw = socket.recv(timeout=1)
                        except TimeoutError:
                            continue
                        if not self.session_allowed():
                            break
                        if not isinstance(raw, str):
                            raise ValueError("A3_VISOR_UNEXPECTED_FRAME_TYPE")
                        at = datetime.now(timezone.utc)
                        for frame in json.loads(raw) if raw.startswith("[") else (raw,):
                            self.record(frame, at)
            except (OSError, ValueError, WebSocketException):
                disconnected = "A3_VISOR_CONNECTION_UNAVAILABLE"
            finally:
                # No quote outlives the connection that supplied it.
                self.invalidate(disconnected)
            stop.wait(5)

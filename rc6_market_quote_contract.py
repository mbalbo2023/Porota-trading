"""Shared immutable market quote contract; no broker, provider I/O or order authority."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from bs_instrument_contracts import InstrumentContract, cash_currency, utc_microseconds


def D(value, default="0") -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


@dataclass(frozen=True)
class Quote:
    symbol: str
    asset_class: str
    settlement: str
    last: Decimal
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    observed_at: str
    contract: Optional[InstrumentContract] = None
    currency: Optional[str] = None
    market: Optional[str] = None
    metadata_source: Optional[str] = None
    opening_block_reason: str = ""
    book_at: Optional[str] = None
    trade_at: Optional[str] = None
    last_kind: str = "UNKNOWN"
    # Optional diagnostic SHA from a freshly CAPTURED native PPI Book1 event.
    # Not a PPI signature or an admission authority.
    ppi_book1_event_sha256: Optional[str] = None
    ppi_native_rest_book: Optional[dict] = None
    iol_trade_evidence: Optional[dict] = None
    iol_native_rest_book: Optional[dict] = None
    a3_book_evidence: Optional[dict] = None

    def time_error(self, as_of, *, require_trade=False, max_age_seconds=120,
                   max_trade_age_seconds=None):
        """Validate native clocks or a separately qualified sequenced snapshot.

        Un libro fresco sirve para salir aunque el último negocio sea antiguo.
        Para una entrada por señal, también se exige último negocio fresco.
        """
        try:
            at = utc_microseconds(as_of)
            received = utc_microseconds(self.observed_at)
            if not 0 <= at - received <= D(max_age_seconds) * 1_000_000:
                return "RECEIPT_STALE_OR_FUTURE"
            if self.metadata_source == "A3_VISOR_SEQUENCED":
                from rc6_runtime_default_contract import PAPER_DEFAULTS
                from rc6_a3_book_contract import book_clock_error

                error = book_clock_error(
                    vars(self), as_of, book_seconds=max_age_seconds,
                    trade_seconds=(max_trade_age_seconds if max_trade_age_seconds is not None
                                   else int(PAPER_DEFAULTS["PAPER_TRADE_MAX_AGE_SECONDS"])),
                )
                if error:
                    return error
            fields = [(self.book_at, "BOOK", max_age_seconds)]
            if require_trade:
                if self.last_kind != "TRADE":
                    return "LAST_IS_NOT_A_TRADE"
                fields.append((self.trade_at, "TRADE",
                               max_age_seconds if max_trade_age_seconds is None
                               else max_trade_age_seconds))
            for value, label, allowed_age in fields:
                if not value:
                    return label + "_TIME_MISSING"
                source_at = utc_microseconds(value)
                if source_at > received or source_at > at:
                    return label + "_TIME_FUTURE"
                if at - source_at > D(allowed_age) * 1_000_000:
                    return label + "_STALE"
        except (ValueError, TypeError):
            return "INVALID_OR_NAIVE_TIMESTAMP"
        return ""

    def monetary_identity(self):
        currency = cash_currency(self.currency)
        market = str(self.market or "").strip().upper()
        if not market or market == "UNKNOWN":
            raise ValueError("Falta mercado confirmado de la cotización")
        if self.contract and (self.contract.currency != currency or self.contract.market != market):
            raise ValueError("Moneda/mercado de la cotización contradice el contrato")
        return currency, market

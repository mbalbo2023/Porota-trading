"""IOL market data to the existing PAPER quote contract.

The caller chooses the source-clock evidence. An HTTP capture clock is
never a last trade or order book timestamp. The offhost harness exercises
this adapter without creating an operating-mode or release authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re

from be_paper_engine import Quote
from bs_instrument_contracts import ARCHIVED_SPOT_UNIT_CONVENTION, FAMILIES, aware_datetime, decimal_value
from iol_rest_readonly_rc6 import IOLRestError
from rc6_dynamic_universe.iol_dispatch import ETF_QUANTITY_ERROR, etf_quantity_conflict
from rc6_multisource_discovery import canonical_family
from rc6_iol_trade_stream import (TRADE_EVIDENCE, TRADE_HOLDS, TRADE_STATUS,
                                  MATCH_DIAGNOSTIC_VALUES, matched_trade)


MARKETS = {"BYMA": "BCBA", "NYSE": "NYSE", "NASDAQ": "NASDAQ"}
TERMS = {"INMEDIATA": "T0", "A-24HS": "T1"}
SPOT = frozenset({"ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"})
OPTION_STREAM_TERM = "T1"
OPTION_PREMIUM_IDENTITY = ("OPCIONES", "BYMA", "ARS", "INMEDIATA")


@dataclass(frozen=True)
class MarketCapture:
    provider_at: str
    received_at: str
    data_sha256: str


@dataclass(frozen=True)
class IOLObservation:
    quote: Quote
    current: MarketCapture | None
    book: MarketCapture
    reads: tuple[dict, ...] = ()


def read_iol_market_payload(rest, endpoint, identity):
    """Issue exactly the requested kind of market read with the existing REST client."""
    symbol, _, market, _, term = identity
    venue = MARKETS[market]
    if endpoint == "asset":
        return rest.call("get_asset_info", {"symbol": symbol, "market": venue})
    return rest.read_market_data(endpoint, symbol, venue, TERMS[term])


def _wire_currency(asset, identity):
    """Prove the venue separately from IOL's generic USD transport unit."""
    symbol, family, market, currency, _ = identity
    native = asset.get("currency")
    if currency in ("USD_MEP", "USD_CCL"):
        if market != "BYMA" or family == "OPCIONES":
            raise IOLRestError("IOL_ASSET_CURRENCY_UNVERIFIED")
        related = asset.get("related_symbols")
        if native == "USD" or related is not None:
            field = "dollar" if currency == "USD_MEP" else "cable"
            if (not isinstance(related, dict) or related.get(field) != symbol
                    or any(related.get(k) == symbol for k in ("ars", "dollar", "cable") if k != field)):
                error = IOLRestError("IOL_ASSET_DOLLAR_VENUE_UNVERIFIED")
                cause = ("LINKS_ABSENT" if related is None else
                         "LINKS_INVALID" if not isinstance(related, dict) else
                         "LINK_MISSING" if not related.get(field) else
                         "LINK_MISMATCH" if related.get(field) != symbol else "LINK_DUPLICATE")
                error.scanner_evidence = {"venue_field": field, "venue_reason": cause}
                raise error
        if native == "USD":
            return native
    if native != currency:
        raise IOLRestError("IOL_ASSET_CURRENCY_UNVERIFIED")
    return native


def _one_rest_lot(value):
    # The REST schema specifies a number. A boolean is not a quoted lot.
    return type(value) in (int, float) and value == 1


def _check_local_etf_lot(response, endpoint, *, required):
    """Require independent confirmation on the economic leg being read."""
    if ((required and "lot_size" not in response)
            or any(not _one_rest_lot(response[k]) for k in ("lot_size", "units_per_lot") if k in response)):
        raise IOLRestError(f"IOL_LOCAL_ETF_{endpoint}_LOT_UNVERIFIED")


def _check_local_etf_quantity(trading, invalid, term, *, model_amount=False):
    """Keep the first binding constraint and its reported number, without inferring a unit."""
    def reject(field, condition, value=None):
        error = IOLRestError(ETF_QUANTITY_ERROR)
        error.scanner_evidence = {"term": term, "quantity_field": field,
                                  "quantity_condition": condition, "quantity_value": value}
        raise error from None

    if not isinstance(trading, dict) or not isinstance(invalid, dict) or "trading_info" in invalid:
        reject("trading_info", "INVALID_TYPE")
    for field in ("lot_size", "minimum_quantity", "minimum_investment"):
        if field in invalid:
            cause = invalid[field]
            reject(field, cause if cause in ("NEGATIVE", "NON_FINITE", "INVALID_TYPE") else "INVALID_VALUE")
        if field not in trading:
            continue
        raw = trading[field]
        if model_amount and field == "minimum_investment":
            # IOL REST schema separates the monetary floor from the unit
            # floor. Preserve it for actual notional validation, not as lots.
            try:
                if type(raw) not in (int, float):
                    reject(field, "INVALID_TYPE")
                decimal_value(raw, "MERV native amount", nonnegative=True)
            except (ValueError, TypeError, ArithmeticError):
                reject(field, "INVALID_VALUE")
            continue
        try:
            value = decimal_value(raw, "MERV native quantity", positive=True)
            issue = etf_quantity_conflict(field, value)
        except (TypeError, ValueError, ArithmeticError):
            reject(field, "INVALID_VALUE")
        if issue:
            if type(raw) not in (int, float):
                reject(field, "INVALID_TYPE")
            reject(field, issue, raw)


def validate_asset_identity(asset, identity):
    symbol, family, market, currency, _ = identity
    if (not isinstance(asset, dict)
            or (asset.get("symbol"), asset.get("market")) != (symbol, MARKETS[market])):
        raise IOLRestError("IOL_ASSET_IDENTITY_MISMATCH")
    _wire_currency(asset, identity)
    # Check both the normalized type and any preserved provider labels.
    # Never allow a normalization to hide a contradictory native family.
    labels = [asset[k] for k in ("type", "asset_type", "provider_asset_type") if k in asset]
    if not labels or any(not isinstance(v, str) or canonical_family(v) != family for v in labels):
        error = IOLRestError("IOL_ASSET_FAMILY_UNVERIFIED")
        mismatch = next((v for v in labels if not isinstance(v, str) or canonical_family(v) != family), None)
        native = mismatch.strip().upper() if isinstance(mismatch, str) else ""
        # A direct capture can bypass REST normalization. A short string
        # alone does not establish that a label is safe to publish.
        recognized = (re.fullmatch(r"[A-ZÁÉÍÓÚÑ0-9./ -]{1,40}", native)
                      and canonical_family(native) in FAMILIES | {"INDICES"})
        error.scanner_evidence = {"mapping": "canonical_family.v1",
                                  "source_family": native if recognized else "UNVERIFIED"}
        raise error
    from rc6_etf_native_paper_model import exact_variant
    if exact_variant(identity):
        # IOL's REST asset schema (developers.iolinversiones.com/api/llms)
        # uses trading_info.lot_size, distinct from the MCP units_per_lot.
        # Only the exact local ETF may proceed to REST quote and depth
        # corroboration. Never use the old stock alias or override a conflict.
        trading = asset.get("provider_trading_info", {})
        try:
            value = asset.get("units_per_lot")
            if value is None:
                if family != "ETFS" or not isinstance(trading, dict) or not _one_rest_lot(trading.get("lot_size")):
                    raise ValueError("native lot absent")
            elif type(value) is bool or decimal_value(value, "MERV units per lot", positive=True) != 1:
                raise ValueError("unit conflict")
        except (ValueError, TypeError, ArithmeticError):
            error = IOLRestError("IOL_LOCAL_ETF_UNIT_UNVERIFIED")
            error.scanner_evidence = {"term": identity[4], "unit_field": "units_per_lot",
                                      "unit_state": "MISSING" if asset.get("units_per_lot") is None else
                                      "CONFLICT_OR_INVALID"}
            raise error from None
        _check_local_etf_quantity(trading, asset.get("provider_trading_info_invalid", {}), identity[4],
                                  model_amount=family == "ETFS")


def iol_trade_stream_key(identity):
    """Return the IOL subscription key for the exact economic identity.

    IOL documents options under T1 in its WebSocket API. BYMA settles the
    premium immediately and the exercise in T+1. The subscription term does
    not alter either economic leg or authorize a REST term substitution.
    """
    symbol, family, market, _, term = identity
    if family == "OPCIONES":
        if tuple(identity[1:]) != OPTION_PREMIUM_IDENTITY:
            raise IOLRestError("IOL_MARKET_IDENTITY_UNSUPPORTED")
        return symbol, MARKETS[market], OPTION_STREAM_TERM
    return symbol, MARKETS[market], TERMS[term]


def iol_option_trade_binding(identity, evidence):
    return (
        tuple(identity[1:]) == OPTION_PREMIUM_IDENTITY
        and isinstance(evidence, dict)
        and evidence.get("identity") == list(identity)
        and evidence.get("transport_key") == list(iol_trade_stream_key(identity))
    )


def _instant(stamp):
    try:
        return aware_datetime(stamp).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise IOLRestError("IOL_MARKET_CLOCK_UNVERIFIED") from None


def _positive(value):
    try:
        return decimal_value(value, "IOL", positive=True)
    except ValueError:
        raise IOLRestError("IOL_MARKET_NUMERIC_UNVERIFIED") from None


def _best_level_with_row(levels, *, bid):
    if not isinstance(levels, list) or not levels or any(not isinstance(level, dict) for level in levels):
        raise IOLRestError("IOL_BOOK_TWO_SIDED_UNVERIFIED")
    best_price = best_size = best_row = None
    tied = False
    for row in levels:
        price, size = _positive(row.get("price")), _positive(row.get("size"))
        if best_price is None or (price > best_price if bid else price < best_price):
            best_price, best_size, best_row = price, size, row
            tied = False
        elif price == best_price:
            tied = True
    # Validate every level, even a non-best one, before ambiguity is checked.
    if tied:
        raise IOLRestError("IOL_BOOK_BEST_LEVEL_AMBIGUOUS")
    return best_price, best_size, best_row


def _best_level(levels, *, bid):
    price, size, _ = _best_level_with_row(levels, bid=bid)
    return price, size


def _depth_units(depth, bid, ask):
    """Compatibility path when the caller has only the two prices."""
    bid_row = next(row for row in depth["bids"] if _positive(row["price"]) == bid)
    ask_row = next(row for row in depth["asks"] if _positive(row["price"]) == ask)
    return _depth_units_from_best(depth, bid_row, ask_row)


def _depth_units_from_best(depth, bid_row, ask_row):
    """Use only labels on the response and on the two actual best levels.

    Keep a bounded presence map in that order, without storing provider text.
    A trade's X/shares, its nominal counter and the asset lot have different
    meanings. None of them states the unit of a resting order's size.
    """
    levels = (depth, bid_row, ask_row)
    tags = [{str(row[k]).strip().upper() for k in ("size_unit", "sizeUnit") if k in row}
            for row in levels]
    labels = "".join("-" if not values else "C" if len(values) > 1 else
                     {"SHARES": "S", "UNITS": "U"}.get(next(iter(values)), "X")
                     for values in tags)
    units = set.union(*tags)
    if len(units) > 1:
        return None, "IOL_UNIT_CONFLICT", labels
    if not units:
        return None, "IOL_UNIT_MISSING", labels
    if not tags[0] and not (tags[1] and tags[2]):
        return None, "IOL_UNIT_ONE_SIDE", labels
    unit, = units
    if unit not in {"SHARES", "UNITS"}:
        return None, "IOL_UNIT_UNSUPPORTED", labels
    return unit, None, labels


def _book_unit_result(depth, bid, ask):
    return _depth_units(depth, bid, ask)[:2]


def _depth_projection(identity, digest, labels, result, book_at, observed_at, bid, ask, bid_size, ask_size):
    # Local integrity check, distinct from the authenticated Gateway receipt.
    fields = [identity, digest, labels, result, book_at, observed_at,
              str(bid), str(ask), str(bid_size), str(ask_size)]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def depth_trace_error(native, identity, row):
    """Detect a lost or changed projection before consuming its unit in SHADOW."""
    bad = "IOL_DEPTH_PROJECTION_MISMATCH"
    trace = native.get("depth_trace")
    if not isinstance(trace, dict) or native.get("identity") != list(identity):
        return bad
    basis = native.get("depth_basis")
    reason = native.get("depth_unit_reason")
    if basis is None and reason is None:
        return "IOL_DEPTH_PROJECTION_LOST"
    if basis is not None and (not isinstance(basis, dict) or reason is not None):
        return bad
    source = basis if basis is not None else trace
    digest, labels = source.get("digest"), trace.get("labels")
    if not (isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest)
            and isinstance(labels, str) and re.fullmatch("[-SUXC]{3}", labels)):
        return bad
    expected = _depth_projection(identity, digest, labels, source.get("unit") if basis is not None else reason,
                                 row["book_at"], row["observed_at"], row["bid"], row["ask"],
                                 row["bid_size"], row["ask_size"])
    return None if trace.get("projection") == expected else bad


def _book_unit(depth, bid, ask):
    """A provider size label, never a default derived from asset class or lot."""
    return _book_unit_result(depth, bid, ask)[0]


def _capture(data, *, received, venue_key, currency, source_time):
    if not isinstance(data, dict) or (
            data.get("symbol"), data.get("market"), data.get("settlement_term")) != venue_key:
        raise IOLRestError("IOL_MARKET_IDENTITY_MISMATCH")
    if data.get("currency") not in (None, currency):
        raise IOLRestError("IOL_MARKET_CURRENCY_MISMATCH")
    event = _instant(source_time)
    if event > received:
        raise IOLRestError("IOL_MARKET_CLOCK_IN_FUTURE")
    try:
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise IOLRestError("IOL_MARKET_DATA_UNVERIFIED") from None
    return MarketCapture(event.isoformat(), received.isoformat(), hashlib.sha256(canonical.encode()).hexdigest())


class IOLMarketReader:
    """GET-only market observations for verified five-part instrument mappings."""

    def __init__(self, rest, *, trade_clock=None, clock=None, capture=None, gateway_evidence=False,
                 catalog_received=None):
        self.rest = rest
        self.trade_clock = trade_clock
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.capture = capture
        self.gateway_evidence = gateway_evidence
        self.catalog_received = catalog_received

    def _read(self, endpoint, identity):
        if self.capture is not None:
            payload, received_at = self.capture(endpoint, identity)
        else:
            payload = read_iol_market_payload(self.rest, endpoint, identity)
            received_at = self.clock()
        return payload, _instant(received_at)

    def observe(self, identity, *, contract=None, exit_only=False, max_age_seconds=120):
        symbol, family, market, currency, term = identity
        if family not in SPOT or market not in MARKETS or term not in TERMS:
            raise IOLRestError("IOL_MARKET_IDENTITY_UNSUPPORTED")
        if family == "OPCIONES" and tuple(identity[1:]) != OPTION_PREMIUM_IDENTITY:
            raise IOLRestError("IOL_MARKET_IDENTITY_UNSUPPORTED")
        if contract is not None and contract.key != tuple(identity):
            raise IOLRestError("IOL_EXACT_CONTRACT_MISMATCH")
        venue_key = symbol, MARKETS[market], TERMS[term]
        # The depth response can omit currency. Bind it to an independent exact
        # asset response as well as to the symbol/market/term depth response.
        asset, asset_at = self._read("asset", identity)
        try:
            validate_asset_identity(asset, identity)
        except IOLRestError as exc:
            if str(exc) in {"IOL_ASSET_DOLLAR_VENUE_UNVERIFIED", "IOL_LOCAL_ETF_UNIT_UNVERIFIED"} and self.gateway_evidence:
                from rc6_readonly_unix_transport import _sha
                exc.scanner_evidence.update(asset_at=asset_at.isoformat(), asset_sha256=_sha(asset))
            raise
        # The independently admitted native one-unit spot contract must
        # renew that exact economics on the live asset, not only on the
        # collector's prior reference. A later contradiction vetoes the key.
        from rc6_etf_native_paper_model import exact_variant
        local_etf = family == "ETFS" and exact_variant(identity)
        archived_spot = False
        if contract is not None:
            from rc6_iol_reference_inventory import NATIVE_SPOT_SOURCE
            from rc6_operational_market_profile import current_source_scope
            # A live read does not requalify generic or explicit archived
            # economics. Preserve held EXIT; final admission independently
            # rechecks the native catalog receipt or exact local ETF model.
            archived_spot = (not exit_only and family in {"ACCIONES", "CEDEARS", "ETFS"}
                             and current_source_scope(self.clock())
                             and contract.metadata_source != NATIVE_SPOT_SOURCE
                             and not (local_etf and contract.metadata_source == "BYMA_FIMA_MERV_REFERENCE"))
            if (contract.metadata_source == NATIVE_SPOT_SOURCE or
                    (archived_spot and contract.metadata_source == ARCHIVED_SPOT_UNIT_CONVENTION)) and (
                    asset.get("term") != TERMS[term] or not _one_rest_lot(asset.get("units_per_lot"))):
                raise IOLRestError("IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")
        # Preserve the unmodified asset, quote, depth and hashes. The quote
        # emitted to the ledger always uses the exact five-part local key.
        wire_currency = asset["currency"]
        require_rest_lots = local_etf and asset.get("units_per_lot") is None
        native_term = asset.get("term")
        if self.catalog_received and isinstance(native_term, str) and native_term.strip().upper() == venue_key[2]:
            self.catalog_received()

        current = None
        evidence = None
        if not exit_only:
            raw, received = self._read("quote", identity)
            # A cached asset may be older, never from after this fresh read.
            # These receipt clocks are distinct from provider event clocks.
            if received < asset_at:
                raise IOLRestError("IOL_MARKET_CLOCK_UNVERIFIED")
            if not isinstance(raw, dict) or raw.get("currency") != wire_currency:
                raise IOLRestError("IOL_QUOTE_CURRENCY_UNVERIFIED")
            if (raw.get("symbol"), raw.get("market"), raw.get("settlement_term")) != venue_key:
                raise IOLRestError("IOL_MARKET_IDENTITY_MISMATCH")
            if local_etf:
                _check_local_etf_lot(raw, "QUOTE", required=require_rest_lots)
            if self.catalog_received:
                self.catalog_received()
            evidence = raw.get(TRADE_EVIDENCE) if self.gateway_evidence else None
            source_time = matched_trade(evidence, raw, received)
            if family == "OPCIONES" and evidence is not None and not iol_option_trade_binding(identity, evidence):
                raise IOLRestError("IOL_OPTION_STREAM_TRANSPORT_UNVERIFIED")
            if source_time is None and self.trade_clock is not None and family != "OPCIONES":
                source_time = self.trade_clock(raw)
                evidence = None
            if source_time is None:
                hold = raw.get(TRADE_STATUS) if self.gateway_evidence else None
                error = IOLRestError(hold if isinstance(hold, str) and hold in TRADE_HOLDS
                                     else "IOL_LAST_TRADE_CLOCK_UNVERIFIED")
                clocks = raw.get("gateway_match_clocks")
                if self.gateway_evidence and isinstance(clocks, dict):
                    error.scanner_evidence = {}
                    for field in ("before_trade_at", "before_received_at", "after_trade_at", "after_received_at",
                                  "quote_started_at", "quote_received_at"):
                        try:
                            error.scanner_evidence[field] = _instant(clocks[field]).isoformat()
                        except (KeyError, TypeError, IOLRestError):
                            pass
                    for field, allowed in MATCH_DIAGNOSTIC_VALUES.items():
                        value = clocks.get(field)
                        if isinstance(value, str) and value in allowed:
                            error.scanner_evidence[field] = value
                raise error
            current = _capture(raw, received=received, venue_key=venue_key,
                               currency=wire_currency, source_time=source_time)
            if (received - _instant(current.provider_at)).total_seconds() > max_age_seconds:
                raise IOLRestError("IOL_LAST_TRADE_STALE")
            prices = raw.get("prices")
            last = _positive(prices.get("current") if isinstance(prices, dict) else None)

        depth, received = self._read("depth", identity)
        # A PAPER decision cannot use a quote or asset receipt that is from
        # after its final book receipt (e.g. a wall-clock correction mid-read).
        if received < asset_at or (current is not None and received < _instant(current.received_at)):
            raise IOLRestError("IOL_MARKET_CLOCK_UNVERIFIED")
        book = _capture(depth, received=received, venue_key=venue_key, currency=wire_currency,
                        source_time=depth.get("last_updated") if isinstance(depth, dict) else None)
        if local_etf:
            _check_local_etf_lot(depth, "DEPTH", required=require_rest_lots)
        bid, bid_size, bid_row = _best_level_with_row(depth.get("bids"), bid=True)
        ask, ask_size, ask_row = _best_level_with_row(depth.get("asks"), bid=False)
        if bid > ask:
            raise IOLRestError("IOL_BOOK_CROSSED")
        if isinstance(evidence, dict) and family in {"CEDEARS", "ACCIONES", "ETFS"}:
            # Preserve explicit units with the exact existing receipt. Nothing
            # reported for a different trade, term or snapshot is transferable.
            unit, reason, labels = _depth_units_from_best(depth, bid_row, ask_row)
            evidence = {k: v for k, v in evidence.items()
                        if k not in ("depth_basis", "depth_unit_reason", "depth_trace", "local_etf_lot",
                                     "local_etf_amount_minimum")}
            if local_etf:
                from rc6_etf_minimum_investment import observed_amount
                # This local projection is NOT yet an authenticated Gateway
                # receipt. The Gateway adapter binds it after all 3 reads.
                evidence["local_etf_amount_minimum"] = observed_amount(
                    asset, identity, asset_at, current, book)
            if require_rest_lots:
                # This proves the lot, never the unit of a resting order's size.
                evidence["local_etf_lot"] = {
                    "source": "IOL_REST_ASSET_QUOTE_DEPTH", "lot_size": depth["lot_size"],
                    "asset_received_at": asset_at.isoformat(), "quote_sha256": current.data_sha256,
                    "depth_sha256": book.data_sha256}
            trace = dict(labels=labels, projection=_depth_projection(
                identity, book.data_sha256, labels, unit or reason, book.provider_at,
                book.received_at, bid, ask, bid_size, ask_size))
            if unit:
                evidence["depth_basis"] = dict(
                    unit=unit, source="IOL_REST_DEPTH_SIZE_UNIT", digest=book.data_sha256,
                    book_at=book.provider_at, received_at=book.received_at,
                    bid_size=str(bid_size), ask_size=str(ask_size))
            else:
                evidence["depth_unit_reason"] = reason
                trace["digest"] = book.data_sha256
            evidence["depth_trace"] = trace
        quote = Quote(symbol, family, term, last if current else bid, bid, ask, bid_size, ask_size,
                      book.received_at, contract=contract, currency=currency, market=market,
                      metadata_source="IOL_REST", book_at=book.provider_at,
                      trade_at=current.provider_at if current else None,
                      last_kind="TRADE" if current else "REFERENCE",
                      opening_block_reason=("IOL_EXIT_OBSERVATION_ONLY" if exit_only else
                                            "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED" if archived_spot else ""),
                      iol_trade_evidence=evidence)
        quote.monetary_identity()
        error = quote.time_error(_instant(self.clock()).isoformat(), require_trade=not exit_only,
                                 max_age_seconds=max_age_seconds)
        if error:
            raise IOLRestError(error)
        return IOLObservation(quote, current, book)


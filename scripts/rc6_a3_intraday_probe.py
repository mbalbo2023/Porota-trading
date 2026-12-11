"""Verify the direct A3 DLR source in the isolated read-only environment."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path

from requests.exceptions import RequestException

from bs_instrument_contracts import aware_datetime, decimal_value
from cx_a3_primary_readonly_hf6 import (
    A3Config,
    A3PrimaryReadOnlyClient,
    A3ReadOnlyError,
    DEFAULT_PRODUCTION_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
)
from fd_a3_identity_mapper_rc6 import A3IdentityError, align_dlr
import rc6_a3_futures_snapshot as snapshots
from rc6_ppi_future_contract_policy import A3_TZ, paper_session_state, standard_dlr_terms


SCHEMA = "porota.rc6.a3.intraday-readonly.v1"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _receipt():
    return {
        "schema": SCHEMA, "state": "BLOQUEADO", "source": snapshots.SOURCE,
        "authority": "OBSERVATION_ONLY", "real_routes_used": [], "authenticated": False,
        "contract_verified": False,
    }


def _exact_contract(response, symbol, expires_at):
    expected_id = {"marketId": "ROFX", "symbol": symbol}
    if response.get("status") != "OK":
        raise A3ReadOnlyError("A3_CONTRACT_RESPONSE_UNVERIFIED")
    instruments = response.get("instruments")
    instrument = response.get("instrument")
    if instrument is None and isinstance(instruments, list) and len(instruments) == 1:
        instrument = instruments[0]
    elif instruments is not None:
        raise A3ReadOnlyError("A3_CONTRACT_RESPONSE_AMBIGUOUS")
    if not isinstance(instrument, dict) or instrument.get("instrumentId") != expected_id:
        raise A3ReadOnlyError("A3_CONTRACT_IDENTITY_MISMATCH")
    if (instrument.get("maturityDate") != expires_at.strftime("%Y%m%d")
            or instrument.get("currency") != "ARS"
            or not str(instrument.get("cficode", "")).startswith("F")):
        raise A3ReadOnlyError("A3_CONTRACT_TERMS_MISMATCH")
    try:
        multiplier = decimal_value(instrument.get("contractMultiplier"), "A3 multiplier", positive=True)
    except ValueError:
        raise A3ReadOnlyError("A3_CONTRACT_MULTIPLIER_UNVERIFIED") from None
    if multiplier != 1000:
        raise A3ReadOnlyError("A3_CONTRACT_MULTIPLIER_UNVERIFIED")
    return instrument


def _provider_clock(value, received_at, max_age, label):
    if type(value) is not int or value <= 0:
        raise A3ReadOnlyError(f"A3_{label}_PROVIDER_CLOCK_MISSING")
    try:
        observed_at = EPOCH + timedelta(milliseconds=value)
    except OverflowError:
        raise A3ReadOnlyError(f"A3_{label}_PROVIDER_CLOCK_INVALID") from None
    if not timedelta(0) <= received_at - observed_at <= max_age:
        raise A3ReadOnlyError(f"A3_{label}_STALE_OR_FUTURE")
    if paper_session_state(observed_at) or (
        observed_at.astimezone(A3_TZ).date() != received_at.astimezone(A3_TZ).date()
    ):
        raise A3ReadOnlyError(f"A3_{label}_OUTSIDE_CURRENT_SESSION")
    return observed_at.isoformat()


def _level(entries):
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise ValueError("A3 top level unavailable")
    level = entries[0]
    size = decimal_value(level.get("size"), "A3 book quantity", positive=True)
    if size != size.to_integral_value():
        raise ValueError("A3 quantity is not a count of contracts")
    return decimal_value(level.get("price"), "A3 book price", positive=True), size


def _quote_fields(message, received_at):
    market_data = message.get("marketData")
    if not isinstance(market_data, dict):
        raise A3ReadOnlyError("A3_MARKET_DATA_INVALID")
    try:
        bid, bid_size = _level(market_data.get("BI"))
        ask, ask_size = _level(market_data.get("OF"))
        if bid > ask:
            raise ValueError("A3 crossed book")
    except ValueError:
        raise A3ReadOnlyError("A3_TWO_SIDED_BOOK_UNVERIFIED") from None
    book_at = _provider_clock(message.get("timestamp"), received_at, snapshots.BOOK_MAX_AGE, "BOOK")
    last_trade = market_data.get("LA")
    try:
        if not isinstance(last_trade, dict):
            raise ValueError("A3 last trade unavailable")
        last = decimal_value(last_trade.get("price"), "A3 trade price", positive=True)
        quantity = decimal_value(last_trade.get("size"), "A3 trade quantity", positive=True)
        if quantity != quantity.to_integral_value():
            raise ValueError("A3 quantity is not a count of contracts")
    except ValueError:
        raise A3ReadOnlyError("A3_LAST_TRADE_UNVERIFIED") from None
    trade_at = _provider_clock(last_trade.get("date"), received_at, snapshots.TRADE_MAX_AGE, "TRADE")
    return {
        "bid": str(bid), "ask": str(ask), "bid_size": str(bid_size), "ask_size": str(ask_size),
        "last": str(last), "last_size": str(quantity), "book_at": book_at, "trade_at": trade_at,
        "observed_at": received_at.isoformat(),
    }


def _utc_now():
    return datetime.now(timezone.utc)


def probe(config, symbol, provider_symbol=None, *, clock=_utc_now, session=None, snapshot_out=None):
    """Authenticate then attest one exact, dated observation. No ledger writes."""
    result = _receipt()
    try:
        config.validate()
        if config.environment != "PRODUCTION" or config.base_url != DEFAULT_PRODUCTION_BASE_URL:
            raise A3ReadOnlyError("A3_PRODUCTION_ENDPOINT_UNVERIFIED")
        terms = standard_dlr_terms(symbol)
        if not terms:
            raise A3ReadOnlyError("A3_DLR_SERIES_UNREVIEWED")
        expires_at = aware_datetime(terms["expires_at"])
        started_at = aware_datetime(clock())
        if started_at >= expires_at or paper_session_state(started_at):
            raise A3ReadOnlyError("OUTSIDE_FUTURES_PAPER_WINDOW")
        normalized = symbol.strip().upper()
        target = provider_symbol if provider_symbol is not None else normalized
        if target != normalized:
            aligned = align_dlr(porota_symbol=normalized, a3_symbol=target)
            if target != aligned.a3_symbol:
                raise A3ReadOnlyError("A3_CONTRACT_IDENTITY_MISMATCH")

        result.update(symbol=normalized, provider_symbol=target, market="ROFX",
                      requested_at=started_at.isoformat())
        bounded_config = replace(config, timeout_seconds=min(config.timeout_seconds, DEFAULT_TIMEOUT_SECONDS))
        client = A3PrimaryReadOnlyClient(bounded_config, session=session)
        client.authenticate()
        result["authenticated"] = True
        instrument = _exact_contract(client.get_instrument_details(target), target, expires_at)
        result.update(contract_verified=True, expires_at=expires_at.isoformat())
        if snapshot_out is not None:
            contract_received_at = aware_datetime(clock()).isoformat()
            try:
                tick = decimal_value(instrument.get("minPriceIncrement"), "A3 price increment", positive=True)
            except ValueError:
                raise A3ReadOnlyError("A3_CONTRACT_TICK_UNVERIFIED") from None
            if tick != Decimal(terms["price_tick"]):
                raise A3ReadOnlyError("A3_CONTRACT_TERMS_MISMATCH")

        reason = "A3_EXACT_FRAME_MISSING"
        with closing(client.production_market_data_frames(target)) as frames:
            for raw in frames:
                try:
                    message = json.loads(raw, parse_float=Decimal)
                except (TypeError, ValueError, RecursionError) as error:
                    raise A3ReadOnlyError("A3_MARKET_DATA_INVALID") from error
                if not isinstance(message, dict) or str(message.get("type", "")).upper() != "MD":
                    continue
                if message.get("instrumentId") != {"symbol": target, "marketId": "ROFX"}:
                    reason = "A3_FRAME_IDENTITY_MISMATCH"
                    continue
                received_at = aware_datetime(clock())
                if received_at >= expires_at or paper_session_state(received_at):
                    raise A3ReadOnlyError("OUTSIDE_FUTURES_PAPER_WINDOW")
                try:
                    quote = _quote_fields(message, received_at)
                except A3ReadOnlyError as error:
                    reason = str(error)
                    continue
                frame = raw.encode("utf-8") if isinstance(raw, str) else raw
                frame_sha256 = hashlib.sha256(frame).hexdigest()
                if snapshot_out is not None:
                    payload = {
                        "schema": snapshots.SCHEMA, "source": snapshots.SOURCE,
                        "authority": "SHADOW_ONLY", "real_routes_used": [],
                        "symbol": normalized, "provider_symbol": target, "provider_market": "ROFX",
                        "currency": instrument["currency"], "expires_at": expires_at.isoformat(),
                        "cash_multiplier": str(instrument["contractMultiplier"]),
                        "min_price_increment": str(tick), "contract_received_at": contract_received_at,
                        "frame_sha256": frame_sha256, "quote": quote,
                    }
                    try:
                        snapshots.evaluate(payload, as_of=received_at)
                    except ValueError as error:
                        reason = str(error)
                        continue
                    result["snapshot_sha256"] = snapshots.save(snapshot_out, payload)
                return dict(
                    result, state="OBSERVED", reason="A3_EXACT_INTRADAY_SAMPLE_OBSERVED",
                    received_at=received_at.isoformat(), book_at=quote["book_at"], trade_at=quote["trade_at"],
                    frame_sha256=frame_sha256,
                )
        raise A3ReadOnlyError(reason)
    except (A3ReadOnlyError, A3IdentityError) as error:
        return dict(result, reason=str(error))
    except RequestException:
        return dict(result, reason="A3_HTTPS_UNAVAILABLE")
    except OSError:
        return dict(result, reason="A3_SNAPSHOT_IO_ERROR")
    except ValueError as error:
        return dict(result, reason=str(error))
    except ModuleNotFoundError as error:
        if not error.name or error.name.split(".")[0] != "websockets":
            raise
        return dict(result, reason="A3_WEBSOCKET_DEPENDENCY_UNAVAILABLE")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--symbol", help="Exact Porota/PPI DLR series")
    mode.add_argument("--replay-snapshot", type=Path, help="Validate a saved snapshot offline")
    parser.add_argument("--provider-symbol", help="Optional checked compact A3 identity")
    parser.add_argument("--snapshot-out", type=Path, help="Save one SHADOW snapshot after verification")
    parser.add_argument("--as-of", help="Aware replay cutoff (ISO 8601)")
    args = parser.parse_args(argv)
    if args.replay_snapshot:
        if not args.as_of or args.provider_symbol or args.snapshot_out:
            parser.error("--replay-snapshot requires --as-of and accepts no collection arguments")
        try:
            result = snapshots.replay(args.replay_snapshot, as_of=args.as_of)
        except (ValueError, OSError) as error:
            reason = "A3_SNAPSHOT_IO_ERROR" if isinstance(error, OSError) else str(error)
            result = {"schema": snapshots.SCHEMA, "state": "BLOQUEADO", "reason": reason,
                      "authority": "SHADOW_ONLY", "real_routes_used": []}
        print(json.dumps(result, sort_keys=True))
        return 0 if result["state"] == "OBSERVED" else 2
    if args.as_of:
        parser.error("--as-of applies to --replay-snapshot")
    try:
        result = probe(A3Config.from_env(), args.symbol, args.provider_symbol, snapshot_out=args.snapshot_out)
    except ValueError:
        result = dict(_receipt(), reason="A3_PROBE_CONFIGURATION_INVALID")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["state"] == "OBSERVED" else 2


if __name__ == "__main__":
    raise SystemExit(main())

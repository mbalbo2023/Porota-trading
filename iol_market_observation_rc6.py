"""IOL observation payload contract and pure quote parser for the canonical collector."""
from __future__ import annotations
from datetime import datetime
import math
from typing import Any
from rc6_iol_observation_paths import cache_path

MODE="OBSERVE_ONLY"
DECISION_EFFECT="OBSERVE_ONLY"
SOURCE="IOL_MCP"
DEFAULT_MARKET="BCBA"

def _number(value: Any) -> float | None:
    try:
        number = float(value) if value not in (None,"") and not isinstance(value,bool) else None
        return number if number is not None and math.isfinite(number) else None
    except (TypeError,ValueError): return None

def _first_number(*values: Any) -> float | None:
    for value in values:
        if isinstance(value, dict):
            value = value.get("value") or value.get("amount") or value.get("price")
        number=_number(value)
        if number is not None: return number
    return None

def _quote_summary(payload: dict) -> dict:
    """Normalize IOL market data and preserve its provider trade timestamp."""
    if not isinstance(payload,dict): return {}
    trade=payload.get("trade") if isinstance(payload.get("trade"),dict) else {}
    bid=_first_number(payload.get("bid"),payload.get("best_bid"),payload.get("buy_price"),trade.get("bid"))
    ask=_first_number(payload.get("ask"),payload.get("best_ask"),payload.get("sell_price"),trade.get("ask"))
    bid_size=_first_number(payload.get("bid_size"),payload.get("best_bid_size"),payload.get("buy_quantity"),trade.get("bid_size"))
    ask_size=_first_number(payload.get("ask_size"),payload.get("best_ask_size"),payload.get("sell_quantity"),trade.get("ask_size"))
    last=_first_number(payload.get("last"),payload.get("last_price"),payload.get("price"),
                       payload.get("unit_price"),trade.get("last"),trade.get("price"),
                       trade.get("unit_price"),trade.get("lot_price"))
    provider_observed_at=None
    for raw_time in (payload.get("provider_observed_at"),payload.get("timestamp"),payload.get("observed_at"),payload.get("date"),
                     trade.get("timestamp"),trade.get("observed_at"),trade.get("date")):
        try:
            parsed=datetime.fromisoformat(str(raw_time).replace("Z","+00:00"))
            if parsed.tzinfo is not None:
                provider_observed_at=parsed.isoformat()
                break
        except (TypeError,ValueError):
            continue
    spread=(ask-bid)/bid*100.0 if bid is not None and ask is not None and bid>0 and ask>=bid else None
    # Preserve both IOL price bases. For fixed income the API exposes a
    # per-nominal `unit_price` and a quoted-lot/per-100 `lot_price`.
    # Collapsing them into one number made contract validation impossible and
    # encouraged accidental unit conversions. `last` keeps its historical
    # behavior; family-specific contract code must choose the explicit basis.
    unit_price=_first_number(payload.get("unit_price"),trade.get("unit_price"))
    lot_price=_first_number(payload.get("lot_price"),trade.get("lot_price"))
    native_book = payload.get("provider_book_at")
    return {"last":last,"bid":bid,"ask":ask,"bid_size":bid_size,"ask_size":ask_size,"spread_pct":spread,
            "unit_price":unit_price,"lot_price":lot_price,
            "variation_pct":_first_number(payload.get("variation"),payload.get("variation_pct"),trade.get("variation")),
            "cash_volume":_first_number(payload.get("cash_volume"),payload.get("volume_amount"),trade.get("cash_volume")),
            "provider_observed_at":provider_observed_at, **({"provider_book_at":native_book} if native_book else {})}

"""Native monetary minimum for the exact local MERV ETF, not a quantity.

IOL REST public schema https://developers.iolinversiones.com/api/llms
GET /broker/assets/{symbol}: trading_info.minimum_investment is distinct from
lot_size and minimum_quantity. The amount is in the asset's verified currency
of operation, ARS in this narrowly scoped model. No account tariff, order
route, freshness substitution, or fabricated native amount is introduced.
"""
from dataclasses import replace
import re

from bs_instrument_contracts import aware_datetime, decimal_value
from rc6_readonly_unix_transport import _sha

SCHEMA = "rc6.iol.local-etf-minimum-investment.v1"
FIELDS = {"schema", "identity", "currency", "amount", "asset_at", "asset_sha256",
          "quote_at", "quote_sha256", "depth_at", "depth_sha256"}
GATEWAY_FIELDS = {"generation", "asset_receipt_sha256", "quote_receipt_sha256",
                  "depth_receipt_sha256"}
HASH = re.compile(r"[0-9a-f]{64}\Z")
ERROR = "IOL_ETF_MINIMUM_INVESTMENT_EVIDENCE_INVALID"
BELOW = "IOL_ETF_MINIMUM_INVESTMENT_NOTIONAL_INSUFFICIENT"


def applicable(identity):
    from rc6_etf_native_paper_model import exact_variant
    return exact_variant(identity) and identity[1] == "ETFS"


def native_asset_terms(asset, identity):
    """Project verified payload fields without carrying provider free text."""
    if not applicable(identity) or asset.get("currency") != identity[3]:
        raise ValueError(ERROR)
    trading = asset.get("provider_trading_info", {})
    raw = trading.get("minimum_investment")
    if raw is not None and type(raw) not in (int, float):
        raise ValueError(ERROR)
    # None is *not supplied*, never a claimed zero. An explicit positive
    # reported amount is checked in full against the eventual notional.
    amount = None if raw is None else str(decimal_value(raw, "ETF minimum", nonnegative=True))
    return {"amount": amount, "asset_sha256": _sha(asset)}


def observed_amount(asset, identity, asset_at, quote, book):
    """Projection of the normalized native asset read; not entry authority."""
    return {"schema": SCHEMA, "identity": list(identity), "currency": identity[3],
            **native_asset_terms(asset, identity), "asset_at": asset_at.isoformat(),
            "quote_at": quote.received_at, "quote_sha256": quote.data_sha256,
            "depth_at": book.received_at, "depth_sha256": book.data_sha256}


def bind_gateway(quote, receipts):
    """Attach the digest-verified original Gateway read receipts, no refetch."""
    evidence = dict(quote.iol_trade_evidence)
    fact = dict(evidence["local_etf_amount_minimum"])
    if (set(fact) != FIELDS or len(receipts) != 3
            or [r["endpoint"] for r in receipts] != ["asset", "quote", "depth"]
            or [aware_datetime(r["received_at"]) for r in receipts] !=
               [aware_datetime(fact[name]) for name in ("asset_at", "quote_at", "depth_at")]
            or receipts[0].get("etf_native_amount") !=
               {k: fact[k] for k in ("amount", "asset_sha256")}
            or any(r["generation"] != evidence["gateway_generation"] for r in receipts)):
        raise ValueError(ERROR)
    fact.update(generation=evidence["gateway_generation"],
                **{r["endpoint"] + "_receipt_sha256": r["receipt_sha256"] for r in receipts})
    fact["projection_sha256"] = _sha(fact)
    evidence["local_etf_amount_minimum"] = fact
    result = replace(quote, iol_trade_evidence=evidence)
    minimum_for_quote(result, quote.observed_at)
    return result


def minimum_for_quote(quote, at):
    """Check exact identity, original native time, receipt hashes and amount."""
    from rc6_iol_market_gateway import SCANNER_ASSET_TTL_SECONDS
    try:
        identity = (quote.symbol, quote.asset_class, quote.market, quote.currency, quote.settlement)
        evidence = quote.iol_trade_evidence
        fact = evidence["local_etf_amount_minimum"]
        unsigned = {k:v for k,v in fact.items() if k != "projection_sha256"}
        if (quote.metadata_source != "IOL_REST" or not applicable(identity)
                or set(fact) != FIELDS | GATEWAY_FIELDS | {"projection_sha256"}
                or fact["schema"] != SCHEMA or fact["identity"] != list(identity)
                or fact["currency"] != identity[3]
                or fact["generation"] != evidence["gateway_generation"]
                or evidence["identity"] != list(identity)
                or any(type(fact[x]) is not str or not HASH.fullmatch(fact[x]) for x in
                       ("generation", "asset_sha256", "quote_sha256", "depth_sha256",
                        "asset_receipt_sha256", "quote_receipt_sha256", "depth_receipt_sha256",
                        "projection_sha256"))
                or _sha(unsigned) != fact["projection_sha256"]
                or (evidence.get("depth_basis") or evidence.get("depth_trace") or {}).get("digest") != fact["depth_sha256"]):
            raise ValueError(ERROR)
        asset, native_quote, depth, observed, now = map(aware_datetime,
            (fact["asset_at"], fact["quote_at"], fact["depth_at"], quote.observed_at, at))
        if (not asset <= native_quote <= depth == observed <= now
                or native_quote != aware_datetime(evidence["quote_received_at"])):
            raise ValueError(ERROR)
        if (now - asset).total_seconds() > SCANNER_ASSET_TTL_SECONDS:
            raise ValueError("IOL_ETF_MINIMUM_INVESTMENT_EVIDENCE_STALE")
        raw = fact["amount"]
        if raw is None:
            return None, fact
        if type(raw) is not str:
            raise ValueError(ERROR)
        amount = decimal_value(raw, "ETF minimum", nonnegative=True)
        if str(amount) != raw:
            raise ValueError(ERROR)
        return amount, fact
    except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise ValueError(ERROR) from exc


def admission_amount(quote, at, notional):
    """Apply reported financial floor without sizing up or weakening limits."""
    amount, fact = minimum_for_quote(quote, at)
    notional = decimal_value(notional, "ETF notional", positive=True)
    return {"identity": fact["identity"], "currency": fact["currency"],
            "minimum_investment": fact["amount"], "entry_notional": str(notional),
            "asset_at": fact["asset_at"], "projection_sha256": fact["projection_sha256"],
            "passed": amount is None or notional >= amount}

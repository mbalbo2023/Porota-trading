"""Latest exact-identity IOL catalog witness from the existing scanner round."""
from dataclasses import dataclass
from datetime import timezone
import re

from bs_instrument_contracts import aware_datetime


KEY = ("ticker", "instrument_type", "market", "currency", "settlement")
CLOCKS = ("asset_received_at", "settlement_received_at")
DIGESTS = ("asset_sha256", "settlement_sha256")
HASH = re.compile(r"[0-9a-f]{64}\Z")
IDENTITY_REJECTIONS = frozenset({"IOL_ASSET_IDENTITY_MISMATCH", "IOL_REST_ASSET_IDENTITY_UNVERIFIED",
    "IOL_ASSET_CURRENCY_UNVERIFIED", "IOL_ASSET_FAMILY_UNVERIFIED", "IOL_MARKET_IDENTITY_MISMATCH",
    "IOL_MARKET_CURRENCY_MISMATCH", "IOL_QUOTE_CURRENCY_UNVERIFIED", "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED",
    "IOL_REVIEW_LIVE_BASIS_UNVERIFIED", "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED", "FI_SHADOW_LOT_MISMATCH", "FI_IOL_NATIVE_NOMINAL_UNITS_INVALID"})


@dataclass(frozen=True)
class CatalogReceipt:
    identity: tuple[str, str, str, str, str]
    asset_received_at: str
    settlement_received_at: str
    asset_sha256: str
    settlement_sha256: str


def clocks(row, cutoff):
    """Read the native response clocks without substituting a publication time."""
    try:
        if not all(isinstance(row.get(name), str) and HASH.fullmatch(row[name]) for name in DIGESTS):
            return None
        asset, settlement = (aware_datetime(row.get(name)) for name in CLOCKS)
        if asset <= settlement <= cutoff:
            return asset, settlement
    except (ValueError, TypeError, OverflowError):
        return None
    return None


def from_gateway(identity, asset, settlement):
    """Use the digest-verified native responses after exact identity validation."""
    generation = asset["generation"]
    if (asset["endpoint"] != "asset" or settlement["endpoint"] not in {"asset", "quote"}
            or not isinstance(generation, str) or not HASH.fullmatch(generation)
            or settlement["generation"] != generation):
        raise ValueError("IOL_CATALOG_GENERATION_MISMATCH")
    return CatalogReceipt(tuple(identity), asset["received_at"], settlement["received_at"],
                          asset["receipt_sha256"], settlement["receipt_sha256"])


def _iso(stamp):
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def persist(connection, receipt, cutoff):
    at = clocks(vars(receipt), aware_datetime(cutoff))
    if at is None:
        raise ValueError("IOL_CATALOG_CLOCK_UNVERIFIED")
    # Keep the first complete term proof for a given asset receipt. Cache hits and
    # out-of-order writes cannot advance or rewind the native asset clock.
    connection.execute("""INSERT INTO iol_catalog_receipts
        (ticker,instrument_type,market,currency,settlement,asset_received_at,settlement_received_at,
         asset_sha256,settlement_sha256) VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(ticker,instrument_type,market,currency,settlement) DO UPDATE SET
          asset_received_at=excluded.asset_received_at,
          settlement_received_at=excluded.settlement_received_at,
          asset_sha256=excluded.asset_sha256,settlement_sha256=excluded.settlement_sha256
        WHERE excluded.asset_received_at>iol_catalog_receipts.asset_received_at""",
        (*receipt.identity, *map(_iso, at), receipt.asset_sha256, receipt.settlement_sha256))


def reject(connection, identity, cutoff):
    """Record a newer identity contradiction without changing any source clocks."""
    connection.execute("""INSERT INTO iol_catalog_receipts
        (ticker,instrument_type,market,currency,settlement,asset_received_at,settlement_received_at,
         asset_sha256,settlement_sha256,rejected_at) VALUES(?,?,?,?,?,'','','','',?)
        ON CONFLICT(ticker,instrument_type,market,currency,settlement) DO UPDATE SET rejected_at=excluded.rejected_at
        WHERE iol_catalog_receipts.rejected_at IS NULL OR excluded.rejected_at>iol_catalog_receipts.rejected_at""",
        (*identity, _iso(aware_datetime(cutoff))))

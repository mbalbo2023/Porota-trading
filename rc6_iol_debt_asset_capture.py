"""Rotating native debt asset capture (read-only provider route, no quote or orders)."""
from datetime import datetime, timezone

from co_market_sessions_hf6 import byma_paper_spot_open
from rc6_multisource_discovery import canonical_family
from rc6_fixed_income_terms_contract import (
    _market, _source_date, _receipt_groups, _coverage_at, _key,
    _archived_schedule, _schedule, FAMILIES
)

def _asset_identity_matches(key, row):
    return (row.get("symbol"), canonical_family(row.get("asset_type")), row.get("market"),
            row.get("currency"), str(row.get("term") or "").upper()) == (
                key[0], key[1], "BCBA", key[3], "T1")


def collect_native_debt_asset(client, catalog, prior, rotation, now=None):
    """Acquisition-only native identity witness; no experimental quote or depth."""
    at = now or datetime.now(timezone.utc)
    if not byma_paper_spot_open(at) or at < _source_date(_market()["known_at"]):
        return "NOT_DUE_OR_NO_ELIGIBLE_ASSET"
    witnesses = {tuple(w["identity"]) for w in _market()["instruments"].values()}
    groups = _receipt_groups(prior, at)
    coverage = _coverage_at(at)
    keys, routes = {}, {}
    for row in catalog:
        key = _key(row)
        if key[2] == "BYMA" and key[4] == "A-24HS":
            routes.setdefault(key[0], set()).add(key)
        if key[2:] != ("BYMA", "ARS", "A-24HS") or key[1] not in FAMILIES:
            continue
        if key not in witnesses:
            try:
                base = _archived_schedule(coverage.get(key), key, at)
                _schedule(groups.get(key, []), prior.get("source"), key, base, at, receipt=coverage.get(key))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
        if len(groups.get(key, [])) <= 1:
            keys.setdefault(key[0], set()).add(key)
    eligible = sorted(symbol for symbol, variants in keys.items() if len(variants) == len(routes[symbol]) == 1)
    if not eligible:
        return "NOT_DUE_OR_NO_ELIGIBLE_ASSET"
    index = int(rotation.get("debt_book", 0)) % len(eligible)
    symbol = eligible[index]
    rotation["debt_book"] = (index + 1) % len(eligible)
    asset = client.call("get_asset_info", {"symbol": symbol, "market": "BCBA"})
    book = {"symbol": asset.get("symbol"), "market": asset.get("market"), "currency": asset.get("currency"),
            "asset_type": asset.get("type"), "term": "T1", "units_per_lot": asset.get("units_per_lot"),
            "source": "IOL_REST"}
    if not _asset_identity_matches(next(iter(keys[symbol])), book):
        raise ValueError("FI_NATIVE_ASSET_IDENTITY_MISMATCH")
    # The actual provider adapter records the native asset receipt. Do not
    # request extra quote/depth, publish another decision or change entries.
    return "NATIVE_ASSET_IDENTITY_OBSERVED"

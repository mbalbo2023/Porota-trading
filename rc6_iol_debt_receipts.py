"""Materialize dated SHADOW references from public IOL reads, offline.

Input: one <symbol>.json array [asset, analytics, simulation, T+1 quote]
and <symbol>.utc capture timestamp for each unambiguous prior simulation gap.
With --recover-quote, revisit only validated payments missing the price basis.
Output: a separate snapshot. Never update prior knowledge or retrieve accounts.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from iol_rest_readonly_rc6 import SYMBOL
from rc6_iol_debt_nominals import valid_nominal_provenance
from rc6_iol_family_reference import _fixed_flow_reference, _quote_price_bases, fixed_reference_row
from rc6_multisource_discovery import canonical_family, canonical_market, canonical_settlement


def dated_reference(key, raw, captured_at):
    at = datetime.fromisoformat(captured_at.strip().replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("CAPTURE_CLOCK_UNVERIFIED")
    clock = at.astimezone(timezone.utc).isoformat()
    asset, analytics, simulation, quote = json.loads(raw)
    if (not all(isinstance(part, dict) for part in (asset, analytics, simulation, quote))
            or key[2:] != ("BYMA", "ARS", "A-24HS")
            or key != (asset.get("symbol"), canonical_family(asset.get("type")),
                       canonical_market(asset.get("market")), asset.get("currency"),
                       canonical_settlement(asset.get("term")))
            or analytics.get("ticker") != key[0] or simulation.get("ticker") != key[0]):
        raise ValueError("DEBT_RECEIPT_IDENTITY_UNVERIFIED")
    # Validate every explicit quote identity before accepting prices or
    # reducing a partial receipt to a payment-only reference. A REST T0
    # must not pass just because the MCP term on the asset is T1.
    for view in (quote, quote.get("trade", {})):
        if (not isinstance(view, dict)
                or any(name in view and view[name] != expected for name, expected in (
                    ("symbol", key[0]), ("ticker", key[0]), ("term", "T1"),
                    ("currency", key[3]), ("market", "BCBA")))
                or any(name in view and canonical_settlement(view[name]) != key[4]
                       for name in ("settlement_term", "settlement"))
                or any(name in view and canonical_family(view[name]) != key[1]
                       for name in ("asset_type", "provider_asset_type"))):
            raise ValueError("DEBT_RECEIPT_QUOTE_IDENTITY_UNVERIFIED")
    item = {"identity": list(key), "known_at": clock,
            "public_receipt_sha256": hashlib.sha256(raw).hexdigest()}
    if _quote_price_bases(quote)[0] is None:
        payment = _fixed_flow_reference(analytics, simulation, asset.get("units_per_lot"),
                                        received_at=clock, identity_key=key)
        if payment["reason"]:
            raise ValueError(payment["reason"])
        item.update(reason="FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE",
                    payment_reference=payment)
        return item
    identity = dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), key))
    row = fixed_reference_row(identity, asset, analytics, simulation, quote,
                              observed_at=clock, received_at=clock)
    financial = row["fixed_income_analytics"]
    if financial["provider_flow_reason"]:
        raise ValueError(financial["provider_flow_reason"])
    if not valid_nominal_provenance(financial, row["financial_contract_v17"]):
        raise ValueError("SIMULATED_NOMINALS_UNVERIFIED")
    return {**item, "record": row}


def _check_quote_recovery(key, gap, raw, item):
    """A payment cannot supply a price. Require an independently complete new capture."""
    from rc6_shadow_runtime import debt_execution as debt

    prior = debt._coverage(debt.ADAPTIVE_FILE, debt.ADAPTIVE_SHA256).get(key)
    if not prior or prior != {**gap, "schedule_sha256": debt.ADAPTIVE_SHA256}:
        raise ValueError("DEBT_RECEIPT_PRIOR_UNVERIFIED")
    at = debt._source_date(item["known_at"])
    quote = json.loads(raw)[3]
    trade = quote.get("trade") or {}
    if "record" not in item or None in _quote_price_bases(quote):
        raise ValueError("DEBT_RECEIPT_QUOTE_BASIS_UNVERIFIED")
    if not debt._source_date(prior["known_at"]) < debt._source_date(trade.get("timestamp")) <= at:
        raise ValueError("DEBT_RECEIPT_QUOTE_CLOCK_UNVERIFIED")
    terms = debt._archived_schedule(item, key, at)
    checked = debt.debt_issuer.check_terms(key, terms, at)
    payment = prior.get("payment_reference") or {}
    if (not checked.get("issuer_check") or payment.get("entry_authority") is not False
            or payment.get("status") != "RECONCILED_PROVIDER_CALCULATION"
            or payment.get("nominal_unit") != "CASH_PER_NOMINAL"
            or payment.get("flows") != checked["flows"]):
        raise ValueError("DEBT_RECEIPT_PAYMENT_UNVERIFIED")


def supplement(prior, directory, *, recover_quote=False):
    reason = ("FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE" if recover_quote
              else "FI_SHADOW_PROVIDER_SIMULATION_UNAVAILABLE")
    gaps = [row for row in prior["instruments"] if row.get("reason") == reason]
    keys = [tuple(row["identity"]) for row in gaps]
    if not keys or len(set(k[0] for k in keys)) != len(keys):
        raise ValueError("DEBT_RECEIPT_SCOPE_UNVERIFIED")
    rows = []
    for key, gap in zip(keys, gaps):
        if not SYMBOL.fullmatch(key[0]):
            raise ValueError("DEBT_RECEIPT_SYMBOL_INVALID")
        raw = (directory / (key[0] + ".json")).read_bytes()
        clock = (directory / (key[0] + ".utc")).read_text(encoding="utf-8")
        item = dated_reference(key, raw, clock)
        if recover_quote:
            _check_quote_recovery(key, gap, raw, item)
        rows.append(item)
    result = {"source": "IOL_MCP", "authority": "DATED_REFERENCE_ONLY",
              "real_orders_sent": 0, "instruments": rows}
    if recover_quote:
        result.update(entry_authority=False, issuer_terms_verified=False)
    return result


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--recover-quote", action="store_true")
    args = parser.parse_args()
    print(json.dumps(supplement(json.loads(args.prior.read_bytes()), args.directory, recover_quote=args.recover_quote),
                     ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))

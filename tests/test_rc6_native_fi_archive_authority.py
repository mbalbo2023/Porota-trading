"""Factual pinned fixed-income schedule/market proof and native rejection."""
import json
from hashlib import sha256
from datetime import datetime, timezone
from decimal import Decimal
import pytest
import rc6_iol_family_reference as reference
import rc6_fixed_income_paper_contract as debt
AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)

def test_all_archived_lots_match_one_nominal_simulations_and_reconciled_flows():
    market = debt._market()
    assert set(market["instruments"]) == {"AL30", "AL35", "AO29", "YMCJO"}
    for row in market["instruments"].values():
        one = row["one_nominal_simulation"]
        assert one["nominals"] == 1 and one["payment_currency"] == "USD"
        assert Decimal(row["unit_ars"]) == Decimal(one["amount_invested_ars"])
        assert Decimal(row["unit_ars"]) * row["lot_vn"] == Decimal(row["last_lot_ars"])
        assert Decimal(row["cash_multiplier"]) * row["lot_vn"] == 1
        flows = row["flows_per_nominal"]
        assert len(flows) == row["flow_count"] and flows[-1]["payment_date"] == row["maturity"]
        raw = json.dumps(flows, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
        assert sha256(raw).hexdigest() == row["flow_digest"]
        assert all(len(digest) == 64 for digest in row["source_hashes"].values())


def test_inconsistent_dollar_series_or_payment_venue_cannot_supply_a_schedule():
    key = ("CS51O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    witness = debt._coverage()[key]
    r = witness["record"]
    identity = dict(zip(("ticker","instrument_type","market","currency","settlement"), key))
    linked = witness["related_identity"]
    asset = {**linked, "symbol": key[0], "currency": "ARS"}
    mismatch = {**linked, "related_symbols": {**linked["related_symbols"], "ars": "OTHER"}}
    with pytest.raises(ValueError, match="FIXED_RELATED_SERIES_UNVERIFIED"):
        reference.fixed_reference_row(identity, asset, {"ticker":"CS51D"}, {"ticker":"CS51D"}, {},
            observed_at=witness["known_at"], received_at=witness["known_at"], related_asset=mismatch)
    with pytest.raises(ValueError, match="FIXED_QUOTE_CURRENCY_MISMATCH"):
        reference.fixed_reference_row(identity, asset, {"ticker":"CS51D"}, {"ticker":"CS51D"},
            {"trade":{"lot_price":{"currency":"USD"}}}, observed_at=witness["known_at"],
            received_at=witness["known_at"], related_asset=linked)
    financial = r["fixed_income_analytics"]
    assert financial["dirty_price"] is None and financial["technical_value"] is None
    wrong = {**r, "fixed_income_analytics": {**financial, "provider_payment_currency":"CCL"}}
    with pytest.raises(ValueError, match="FI_MODEL_FLOW_CURRENCY_UNVERIFIED"):
        debt._schedule([wrong], "IOL_MCP", key, None, AT)
    wrong = {**r, "fixed_income_analytics": {**financial, "model_tir":0.23}}
    assert debt._schedule([wrong], "IOL_MCP", key, None, AT)["tir"] is None


def test_249_archived_source_receipts_preserve_schedule_payment_venues_without_entry_authority():
    evidence = debt._coverage()
    assert len(evidence) == 31
    venues = {"USD": set(), "USD_MEP": set(), "USD_CCL": set()}
    for key, receipt in evidence.items():
        assert all(r["received_by"] <= receipt["known_at"] and len(r["sha256"]) == 64 for r in receipt["requests"])
        if "record" in receipt:
            flows = receipt["record"]["fixed_income_analytics"]["flows"]
            assert flows["value"][-1]["payment_date"] == receipt["record"]["fixed_income_analytics"]["maturity_date"][:10]
            assert flows["entry_authority"] is False
            venues[flows["payment_currency"]].add(key[0])
        else:
            assert receipt["reason"]
    assert {venue: len(symbols) for venue, symbols in venues.items()} == {"USD": 6, "USD_MEP": 12, "USD_CCL": 2}
    assert venues["USD_CCL"] == {"CAC5O", "CLI1O"}

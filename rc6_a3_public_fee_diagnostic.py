"""Partial, release-bound A3 PAPER fee observation; never authorizes a trade.

There is no verified current A3 rights schedule or causal FX for the fee basis.
The public IOL commission component is not a total actionable cost.
"""
import os

from bs_instrument_contracts import aware_datetime
from rc6_iol_public_secondary_cost_model import KNOWN_AT, IOL_OBSERVED_AT


def native_forward(q, at):
    native = (getattr(q,"metadata_source",None) == "A3_VISOR_SEQUENCED"
              or getattr(q,"a3_book_evidence",None) is not None
              or os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST")
    if not native:
        return False
    try:
        return aware_datetime(at) >= aware_datetime(KNOWN_AT)
    except (TypeError, ValueError):
        # Invalid current evidence cannot choose historical authority.
        return True


def diagnostic():
    return {
        "schema": "rc6.a3-public-paper-fee-observation.v1",
        "state": "PARTIAL_PUBLIC_SCENARIO",
        "entry_authority": False,
        "binding_error": "FUTURES_A3_RIGHTS_FX_COST_UNVERIFIED",
        "public_broker_commission_fraction": "0.0015",
        "commission_basis": "CONTRACT_NOTIONAL",
        "commission_vat": None,
        "a3_rights": None,
        "rights_fx": None,
        "total_leg_rate": None,
        "account_terms": "NO_VERIFICADO",
        "historical_tariff": "NO_VERIFICADO",
        "source_evidence": {
           "iol": {
              "url": "https://www.invertironline.com/tarifas",
              "observed_at": IOL_OBSERVED_AT,
              "raw_sha256": "31a8948f7910eec039d597159982f88c0f5fd24c0da887d02696526fd0b3b46b",
              "artifact": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51971857796/artifacts/17920364918",
           },
           "a3": {
              "status": "OFFICIAL_PRODUCT_HTTP_503_AND_OLD_GUIDE_REDIRECT_NOT_ACCEPTED",
              "artifact": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51976308957/artifacts/17923310687",
              "zip_sha256": "37a15fd9272c913768ae07a6339dadb5c31001347f25f3d0d80fd15fe4ee45cb",
           },
        },
        "real_routes_used": [],
    }

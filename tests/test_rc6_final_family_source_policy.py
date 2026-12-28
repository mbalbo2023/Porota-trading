"""#462 S/T: canonical family caller, financial priority and source boundaries."""
from copy import deepcopy
from datetime import timedelta
import ast
import json
from pathlib import Path
import sqlite3

import pytest

from bs_instrument_contracts import FAMILIES
from rc6_dynamic_universe.routing import strategy_route
from rc6_source_authority_contract import resolve_field, source_rank
from rc6_source_consolidation import consolidate
from tests.rc6_native_family_source_fixtures import (
    AT, instrument, clocked, fixture_db, snapshot, source_row, by_ticker,
)


POLICY_FIELDS = {"policy_version", "strategy_owner", "lifecycle_owner", "strategy_status",
    "observation_policy", "discovery_policy", "cadence_class", "source_authority",
    "tradeability_selection_policy", "deep_analysis_eligibility", "reason_codes", "entry_authority"}


def fixed_row(record, **values):
    return source_row(record, quote_basis_nominal=clocked(100, source="PPI"),
        quantity_step_nominal=clocked(1, source="PPI"), minimum_nominal=clocked(1, source="PPI"),
        cash_multiplier=clocked(.01, source="PPI"), **values)


def quote_claim(record, **values):
    return {**record, "symbol": record["ticker"], "family": record["instrument_type"],
        "term": record["settlement"], "source_at": AT.isoformat(), "received_at": AT.isoformat(),
        "last": 100, "price_unit": "PER_SHARE", **values}


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_policy_complete_for_each_family_without_assigned_entry_authority(family):
    route = strategy_route(family)
    assert POLICY_FIELDS <= route.keys()
    assert route["entry_authority"] is False and route["financial_family_quotas"] is False
    assert all(route[field] for field in POLICY_FIELDS - {"reason_codes", "entry_authority"})
    if family not in {"ACCIONES", "CEDEARS", "ETFS"}:
        assert route["strategy_status"] == "STRATEGY_NOT_VALIDATED"
        assert route["status"] == "OBSERVE_ONLY"
        assert not route["equity_scanner_eligible"] and not route["scalping_scanner_eligible"]
        assert "STRATEGY_NOT_VALIDATED" in route["reason_codes"]
        assert not strategy_route(family, scalping=True)["generic_equity"]




















def test_resolver_latest_invalid_path_cannot_resurrect_old_values_or_suppress_other_path():
    def candidate(value, source, seconds=0, **kwargs):
        return {"value": value, "source": source, "source_at": (AT+timedelta(seconds=seconds)).isoformat(),
                "received_at": (AT+timedelta(seconds=seconds)).isoformat(), **kwargs}
    resolved = resolve_field([candidate(100, "PPI", -30), candidate(None, "PPI", valid=False),
                             candidate(101, "IOL")], as_of=AT)
    assert resolved["value"] == 101 and resolved["authority"] == "IOL_COMPLEMENT"
    assert next(row for row in resolved["candidates"] if row["source"] == "PPI")["rejection_reason"] == "SOURCE_UNAVAILABLE"
    assert resolved["provider_state"] == "NO_VERIFICADO"
    conflict = resolve_field([candidate(100, "PPI"), candidate(110, "PPI")], as_of=AT)
    assert conflict["value"] is None and conflict["review_required"]
    assert conflict["conflicts"][0]["reason"] == "DUPLICATE_SOURCE_EVIDENCE_CONFLICT"
    assert source_rank("UNVERIFIED_PPI_HYPOTHESIS") == 3


@pytest.mark.parametrize("native", [None, "15:04", "2026-10-02T15:04:00"])
def test_fresh_capture_does_not_validate_legacy_provider_clock(native):
    ppi = {**quote_claim(instrument("GGAL", "ACCIONES")), "source_at": None,
           "provider_observed_at": native, "observed_at": AT.isoformat()}
    result = consolidate([ppi], [], as_of=AT)["rows"][0]
    assert result["freshness"]["PPI"] == "UNKNOWN"
    assert result["field_provenance"]["last"]["candidates"][0]["source_at"] is None
    assert result["field_provenance"]["last"]["status"] == "NO_VERIFICADO"
    assert result["validated_effective_fields"]["last"]["value"] is None
    assert result["canonical_identity"] == ["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]
    assert not result["selection_eligible"] and not result["entry_authority"]


def test_legacy_consolidation_distinguishes_currencies_and_preserves_duplicate_conflicts(monkeypatch):
    monkeypatch.setattr("rc6_source_consolidation._now", lambda: AT.isoformat())
    ars = quote_claim(instrument("SAME", "ACCIONES"), last=100)
    usd = quote_claim(instrument("SAME", "ACCIONES", currency="USD"), last=10)
    result = consolidate([ars, usd], [{**ars, "bid": 99.9}])
    assert len(result["rows"]) == 2
    rows = {row["currency"]: row for row in result["rows"]}
    assert rows["ARS"]["validated_effective_fields"]["last"]["value"] == 100
    assert rows["USD"]["validated_effective_fields"]["last"]["value"] == 10
    assert rows["ARS"]["validated_effective_fields"]["bid"]["source"] == "IOL"
    assert rows["USD"]["effective_fields"]["bid"]["value"] is None
    conflicted = consolidate([ars, {**ars, "last": 150}], [])
    row = conflicted["rows"][0]
    assert row["review_status"] == "CONFLICT_REVIEW_REQUIRED"
    assert row["duplicate_conflicts"]["PPI"]
    assert row["effective_fields"]["last"]["value"] is None
    assert not row["selection_eligible"] and not row["entry_authority"]
    assert len(row["source_candidates"]["PPI"]) == 2


def test_legacy_ambiguous_identity_remains_reference_and_native_timestamp_beats_capture(monkeypatch):
    monkeypatch.setattr("rc6_source_consolidation._now", lambda: AT.isoformat())
    record = quote_claim(instrument("GGAL", "ACCIONES"))
    missing = {key: value for key, value in record.items() if key != "currency"}
    row = consolidate([missing], [{**record, "last": 101}])["rows"][0]
    assert row["canonical_identity"] is None and row["currency"] is None
    assert not row["selection_eligible"]
    stale = {**record, "source_at": None, "timestamp": (AT-timedelta(hours=1)).isoformat(), "observed_at": AT.isoformat()}
    row = consolidate([stale], [])["rows"][0]
    assert row["freshness"]["PPI"] == "STALE"
    assert row["validated_effective_fields"]["last"]["value"] is None
    assert row["field_provenance"]["last"]["candidates"][0]["source_at"] == stale["timestamp"]


def test_collector_never_injects_capture_as_provider_timestamp():
    tree = ast.parse(Path("scripts/rc6_iol_observation_collect.py").read_text())
    injections = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr == "setdefault"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "provider_observed_at"]
    assert not injections
    assert "rc6_consolidated_ppi_iol_latest.json" not in Path("scripts/rc6_iol_observation_collect.py").read_text()






def test_consolidation_preserves_exact_identity_and_normalizes_aliases():
    ppi = quote_claim(instrument("GGAL", "ACCIONES"), bid=99, ask=101, book_at=AT.isoformat())
    compatible = {**ppi, "market": "BCBA", "settlement": "T1", "term": "T1"}
    result = consolidate([ppi], [compatible], as_of=AT)
    assert result["identity_reviews"] == [] and len(result["rows"]) == 1
    assert result["rows"][0]["canonical_identity"] == ["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]
    wrong = {**ppi, "currency": "USD", "bid": 10}
    rows = consolidate([{**ppi, "bid": None}], [wrong], as_of=AT)["rows"]
    by_currency = {row["currency"]: row for row in rows}
    assert set(by_currency) == {"ARS", "USD"}
    assert by_currency["ARS"]["validated_effective_fields"]["bid"]["value"] is None
    assert by_currency["USD"]["identity_primary_source"] == "COMPLEMENT_REFERENCE_ONLY"
    assert not by_currency["USD"]["selection_eligible"]
    assert all(not row["entry_authority"] for row in rows)


def test_resolver_duplicate_evidence_is_bounded_and_preserves_review():
    candidates = [{"value": value, "source": "PPI", "source_at": AT.isoformat(), "received_at": AT.isoformat()} for value in range(100)]
    result = resolve_field(candidates, as_of=AT)
    assert result["input_count"] == 100
    assert result["value"] is None and result["review_required"]
    assert result["evidence_truncated"] and len(result["candidates"]) <= 16


def test_collector_cannot_read_retired_primary_snapshots():
    import scripts.rc6_iol_observation_collect as collector
    assert not hasattr(collector, "_primary_snapshot")
    assert not hasattr(collector, "_primary_sqlite_rows")
    assert collector._parse_time("2026-10-02T15:04:00") is None


def test_full_evidence_preserves_currency_catalog_and_native_source_identity(tmp_path, monkeypatch):
    import scripts.rc6_full_universe_evidence as evidence
    catalog = [instrument("SAME", "ACCIONES"), instrument("SAME", "ACCIONES", currency="USD")]
    path = fixture_db(tmp_path, catalog)
    for record, price in zip(catalog, [100, 10]):
        snapshot(path, record, price=price, bid=price*.999, ask=price*1.001)
    monkeypatch.setattr(evidence, "DB", str(path))
    monkeypatch.setattr(evidence, "ROOT", tmp_path)
    monkeypatch.setattr(evidence, "now", lambda: AT)
    monkeypatch.delenv("POROTA_PRIMARY_LAST_CACHE_PATH", raising=False)
    assert len(evidence.catalog_rows()) == 2
    source = evidence.primary_rows(AT)
    assert source["SAME"]["canonical_identity"] is None
    report = evidence.build()
    assert report["universe"]["catalog_count"] == report["universe"]["ledger_count"] == 2
    prices = {row["currency"]: float(row["sources"]["PPI"]["fields"]["last"]) for row in report["instruments"]}
    assert prices == {"ARS": 100, "USD": 10}
    assert all(not row["entry_authority"] for row in report["instruments"])
    assert all(row["sources"]["PPI"]["identity"] == row["canonical_identity"] for row in report["instruments"])
    for row in report["instruments"]:
        joined = row["source_reconciliation"]
        assert joined["schema"] == "rc6-consolidated-source-comparison-v2"
        assert joined["rows"]
        assert joined["decision_effect"] == "OBSERVE_ONLY" and joined["entry_authority"] is False
        for comparison in joined["rows"]:
            assert "shadow_promotion" not in comparison
            assert comparison["comparison_conflict_free"] is (comparison["review_status"] == "NO_CURRENT_CONFLICT")
            assert comparison["live_decision_authority"] is comparison["entry_authority"] is comparison["real_money_authorized"] is False


def test_full_evidence_public_capture_is_not_freshness_or_paper_authority(tmp_path, monkeypatch):
    import scripts.rc6_full_universe_evidence as evidence
    record = instrument("GGAL", "ACCIONES")
    path = fixture_db(tmp_path, [record])
    monkeypatch.setattr(evidence, "DB", str(path))
    monkeypatch.setattr(evidence, "ROOT", tmp_path)
    monkeypatch.setattr(evidence, "now", lambda: AT)
    monkeypatch.delenv("POROTA_PRIMARY_LAST_CACHE_PATH", raising=False)
    public_path = tmp_path / "rc6_public_sources_latest.json"
    public = {"collected_at": AT.isoformat(), "sources": [{"source": "BYMA", "observed_at": AT.isoformat(),
        "records": [quote_claim(record, source_at=None)]}]}
    public_path.write_text(json.dumps(public))
    source, metadata = evidence.byma_rows()
    assert evidence.source_view(source["GGAL"], "BYMA", AT)["freshness"]["state"] == "UNKNOWN"
    assert metadata["capture_clock_basis"] == "AVAILABILITY_ONLY"
    public["sources"][0]["records"][0]["source_at"] = AT.isoformat()
    public_path.write_text(json.dumps(public))
    report = evidence.build()
    from scripts.rc6_a420_primary_source_layout_ro import _family_aggregate
    assert report["schema"] == "rc6-full-universe-instrument-evidence-v2"
    assert report["paper_only"] is True
    assert "paper_shadow_ready" not in report["counts"]
    rollup = _family_aggregate(report, now=AT, digest="a"*64)
    assert rollup["status"] == "OBSERVED_AGGREGATE"
    assert not rollup["paper_ready"]
    row = report["instruments"][0]
    assert row["sources"]["BYMA"]["freshness"]["state"] == "FRESH"
    assert row["status"] == "OBSERVATION_PARTIAL" and not row["paper_auto_enabled"]
    assert not row["sources"]["BYMA"]["entry_authority"]


def test_full_evidence_missing_native_book_stays_pending_without_paper_entry(tmp_path, monkeypatch):
    import scripts.rc6_full_universe_evidence as evidence
    record = instrument("GGAL", "ACCIONES") | {"symbol": "GGAL", "family": "ACCIONES",
                                                "capability": "READY_PAPER_SPOT"}
    ppi = quote_claim(record, source="PPI", last=100,
                      source_at=AT.isoformat(), received_at=AT.isoformat())
    key = evidence._exact_key(record)
    assert key == evidence._exact_key(ppi)
    monkeypatch.setattr(evidence, "now", lambda: AT)
    monkeypatch.setattr(evidence, "catalog_rows", lambda: [record])
    monkeypatch.setattr(evidence, "primary_rows", lambda at: {key: ppi})
    monkeypatch.setattr(evidence, "iol_rows", lambda: {})
    monkeypatch.setattr(evidence, "byma_rows", lambda: ({}, {}))
    monkeypatch.setattr(evidence, "ROOT", tmp_path)
    result = evidence.build()
    row = result["instruments"][0]
    # R1: a PPI-labelled last/received clock without a provider Book clock
    # cannot be promoted to native scanner evidence or PAPER source readiness.
    assert row["status"] == "PENDING_EVIDENCE"
    assert row["paper_contract_ready"] is False
    assert row["paper_auto_enabled"] is False and row["signal_authorized"] is False
    assert row["entry_authority"] is False
    assert result["counts"]["paper_contract_ready"] == 0
    assert result["counts"]["paper_auto_enabled"] == 0


def test_full_evidence_unavailable_iol_is_path_scoped_with_native_reference_visible(tmp_path, monkeypatch):
    import scripts.rc6_full_universe_evidence as evidence
    record = instrument("GGAL", "ACCIONES")
    monkeypatch.setattr(evidence, "ROOT", tmp_path)
    row = quote_claim(record, state="UNAVAILABLE", source_path="IOL:quote:GGAL")
    (tmp_path / "iol_observation_latest.json").write_text(json.dumps({"symbols": [row]}))
    view = evidence.source_view(evidence.iol_rows()["GGAL"], "IOL", AT)
    assert view["present"] and view["structured"] and view["freshness"]["state"] == "FRESH"
    assert not view["selection_eligible"] and view["provider_available"] is None
    assert view["source_path"] == "IOL:quote:GGAL"




def test_source_paths_are_namespaced_by_source_and_cannot_displace_primary():
    ppi = {"source": "PPI", "source_path": "current", "value": 100,
           "source_at": (AT-timedelta(seconds=30)).isoformat(), "received_at": (AT-timedelta(seconds=30)).isoformat()}
    iol = {"source": "IOL", "source_path": "current", "value": 110,
           "source_at": AT.isoformat(), "received_at": AT.isoformat()}
    field = resolve_field([ppi, iol], as_of=AT)
    assert field["value"] == 100 and field["source"] == "PPI" and field["review_required"]
    assert {row["source"] for row in field["candidates"]} == {"PPI", "IOL"}






def test_legacy_strict_selection_requires_actual_primary_origin_and_receipt_clock():
    record = quote_claim(instrument("GGAL", "ACCIONES"), source="PPI", bid=99, ask=101, book_at=AT.isoformat())
    assert consolidate([record], [], as_of=AT)["rows"][0]["selection_eligible"]
    no_receipt = {key: value for key, value in record.items() if key != "received_at"}
    consolidated = consolidate([no_receipt], [], as_of=AT)["rows"][0]
    assert not consolidated["selection_eligible"]
    assert consolidated["validated_effective_fields"]["last"]["value"] is None
    mixed = {**record, "source": "PPI+IOL"}
    consolidated = consolidate([mixed], [], as_of=AT)["rows"][0]
    assert not consolidated["selection_eligible"]
    assert consolidated["identity_primary_source"] == "COMPLEMENT_REFERENCE_ONLY"
    assert consolidated["field_provenance"]["last"]["authority"] == "IOL_COMPLEMENT"
    assert consolidated["review_status"] == "CONFLICT_REVIEW_REQUIRED"


@pytest.mark.parametrize("invalid_price", [True, float("nan"), float("inf"), 0])
def test_legacy_strict_selection_cannot_promote_non_price_values(invalid_price):
    record = quote_claim(instrument("GGAL", "ACCIONES"), source="PPI", last=invalid_price,
                         bid=99, ask=101, book_at=AT.isoformat())
    consolidated = consolidate([record], [], as_of=AT)["rows"][0]
    assert not consolidated["selection_eligible"]
    json.dumps(consolidated, allow_nan=False)
    if isinstance(invalid_price, float):
        assert consolidated["source_candidates"]["PPI"][0]["last"]["status"] == "NO_VERIFICADO_NON_FINITE_NUMBER"


def test_source_authority_neutral_contract_matches_frozen_receipts_and_consumers():
    """Receipts frozen on exact 81b96f57; no provider transport or new authority."""
    from datetime import datetime, timezone
    from rc6_dynamic_universe.common import digest
    import rc6_source_authority_contract as contract
    import rc6_family_readiness as readiness
    import rc6_source_consolidation as consolidation
    from tests.test_rc6_source_consolidation import _quote, AS_OF
    from tests.test_rc6_family_readiness import _ypfd_report, _verified_comparison

    assert readiness.source_rank is contract.source_rank
    assert consolidation.resolve_field is contract.resolve_field

    at = datetime(2026, 10, 29, 15, 0, 2, tzinfo=timezone.utc)
    def c(value, source, seconds=0, **kw):
        return dict(value=value, source=source, source_at=(at+timedelta(seconds=seconds)).isoformat(),
                    received_at=(at+timedelta(seconds=seconds)).isoformat(), **kw)

    cases = (
        ([c(100, "PPI", -30), c(None, "PPI", valid=False), c(101, "IOL")], {},
         "79d704444de0b849e6e195467a045218a38e9f908772c7dd71528c72dfc00f19"),
        ([c(100, "PPI"), c(110, "PPI")], {},
         "428f1daea729d492a93b115cf00561fe3931b795b432ef1ed1e34f7fa1b76708"),
        ([c(100, "PPI+IOL"), c(102, "PPI", 1), c(99, "BYMA", -5)], {},
         "b1c11580a55d781869841748d5d7cd4810e9286c35c117f6895832f67548dcfc"),
        ([{"value": 100, "source": "PPI", "source_at": None, "received_at": at.isoformat()},
          c(101, "IOL")], {"static": True},
         "89cb4cf0879e420296013d20f643fd17324defb9ffa53fab32e83f015a0d1e6a"),
        ([c(i, "PPI") for i in range(21)] + [c(100, "BYMA", 1)], {},
         "ce42cb64610353ff4abc16f472f26aa64a7d0dc9f772ccf0eebc823fded98258"),
    )
    for rows, kwargs, expected in cases:
        before = deepcopy(rows)
        result = contract.resolve_field(rows, as_of=at, **kwargs)
        assert digest(result) == expected
        assert result["entry_authority"] is False and result["provider_state"] == "NO_VERIFICADO"
        assert rows == before

    ranks = ["PPI", "PPI_MARKETDATA_CURRENT", "PPI+IOL", "PPI+BYMA",
             "UNVERIFIED_PPI_HYPOTHESIS", "IOL_REST", "BYMA_PUBLIC", None]
    claims = {"ranks": [(x, contract.source_rank(x), contract.authority(x)) for x in ranks],
              "native": contract.native_time({"captured_at": at.isoformat(), "source_at": None, "trade_at": "native"}),
              "receipt": contract.receipt_time({"captured_at": "receipt", "trade_at": "native"})}
    assert digest(claims) == "f9945d9bb26a4df0e160d28f8c6416f5028e75a4ef618abac9be8ac5b1fe5f09"
    for doc, expected in (
        (consolidate([_quote()], [_quote(last=101, volume=200)], as_of=AS_OF),
         "a2d056a3264e22a9ccada6993ea63f3ec1ebc752ab355ae84b4a2e1063dfe83f"),
        (consolidate([_quote()], [_quote(last=70)], as_of=AS_OF),
         "3c9751836e93a7688ef8cdc0e874c0b3eb10a94018f60b051fe3538e88712350"),
        (_ypfd_report(_verified_comparison()),
         "038eceb07907ca0194847f4d1f0465a8d286ff6dd4e84770e7df8f3825a2a8b3"),
    ):
        assert digest(doc) == expected

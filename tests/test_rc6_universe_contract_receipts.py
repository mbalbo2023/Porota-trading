"""Causal PAPER blockers and read-only contract receipts across families."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from dataclasses import replace
import json
from hashlib import sha256
from pathlib import Path

import pytest

from bs_instrument_contracts import InstrumentContract
from rc6_fixed_income_paper_model import nominal_terms
import rc6_fixed_income_terms_contract as debt


def spec(key):
    return InstrumentContract(key[0], key[1], key[3], key[2], key[4], Decimal(".01"),
                              Decimal(1), "PPI_CATALOG:SYNTHETIC", minimum_quantity=Decimal(1))


def test_all_archived_negative_reviews_are_causal_and_identity_specific():
    # The first release as well as subsequent extensions contains negative
    # reviews. These are factual source blockers, never substitute schedules.
    receipts = [row for row in debt._coverage().values() if row.get("reason")]
    assert receipts
    for row in receipts:
        key = tuple(row["identity"])
        known = datetime.fromisoformat(row["known_at"])
        with pytest.raises(ValueError, match="^FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED$"):
            nominal_terms(key, spec(key), known - timedelta(microseconds=1), snapshot={})
        with pytest.raises(ValueError, match="^" + debt._archived_reason(row) + "$"):
            nominal_terms(key, spec(key), known, snapshot={})
        other = (key[0], "LETRAS", *key[2:])
        with pytest.raises(ValueError, match="^FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED$"):
            nominal_terms(other, spec(other), known, snapshot={})


def test_later_archive_can_resolve_a_prior_rejection_only_from_its_actual_capture():
    candidates = debt._coverage(debt.ADAPTIVE_FILE, debt.ADAPTIVE_SHA256)
    key, update = next((k, r) for k, r in candidates.items()
                       if "record" in r and debt._coverage().get(k, {}).get("reason"))
    clock = datetime.fromisoformat(update["known_at"])
    before = clock - timedelta(microseconds=1)
    with pytest.raises(ValueError, match="^" + debt._archived_reason(debt._coverage_at(before)[key]) + "$"):
        nominal_terms(key, spec(key), before, snapshot={})
    verified = nominal_terms(key, spec(key), clock, snapshot={})
    assert verified["reference"] == debt.ADAPTIVE_SHA256 + ":" + key[0]
    assert verified["flows"][-1]["payment_date"] == verified["maturity"]


def test_public_review_is_pinned_dated_and_used_by_paper():
    from scripts.porota_validate_deploy_artifact import is_runtime_relevant

    path = debt.REVIEW_FILE
    assert is_runtime_relevant("reference_data/financial/" + path.name)
    assert sha256(path.read_bytes()).hexdigest() == debt.REVIEW_SHA256
    source = json.loads(path.read_bytes())
    assert source["real_orders_sent"] == 0 and source["entry_authority"] is False
    assert source["issuer_terms_verified"] is False
    archive = debt._coverage(path, debt.REVIEW_SHA256)
    assert len(archive) == 6 and sum("record" in row for row in archive.values()) == 2
    mismatch = next(row for key, row in archive.items() if key[0] == "YMCIO")
    assert "30/6/2029" in mismatch["description"]
    assert mismatch["analytics_maturity_date"] == mismatch["simulation_maturity_date"] == "2029-07-02"
    assert mismatch["reason"] == "FI_SHADOW_IOL_MATURITY_MISMATCH" and "record" not in mismatch
    observed = max(datetime.fromisoformat(row["known_at"]) for row in archive.values())
    for key, receipt in archive.items():
        at = datetime.fromisoformat(receipt["known_at"])
        assert len(bytes.fromhex(receipt["public_receipt_sha256"])) == 32
        assert key not in debt._coverage_at(at - timedelta(microseconds=1))
        with pytest.raises(ValueError, match="^FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED$"):
            nominal_terms(key, spec(key), at - timedelta(microseconds=1), snapshot={})
        if "record" in receipt:
            terms = nominal_terms(key, spec(key), at, snapshot={})
            assert terms["reference"] == debt.REVIEW_SHA256 + ":" + key[0]
            assert terms["flows"][-1]["payment_date"] == terms["maturity"]
        else:
            with pytest.raises(ValueError, match="^" + debt._archived_reason(receipt) + "$"):
                nominal_terms(key, spec(key), at, snapshot={})


def test_archived_contradiction_vetoes_even_an_older_available_schedule():
    archive = debt._coverage(debt.REVIEW_FILE, debt.REVIEW_SHA256)
    key, receipt = next((k, row) for k, row in archive.items() if "record" in row)
    observed = datetime.fromisoformat(receipt["known_at"])
    conflict = {**receipt, "reason": "FI_SHADOW_IOL_MATURITY_MISMATCH"}
    del conflict["record"]
    matched = [receipt["record"]]
    with pytest.raises(ValueError, match="^FI_MODEL_IOL_MATURITY_MISMATCH$"):
        debt._schedule(matched, "IOL_MCP", key, None, observed, receipt=conflict)
    conflict["known_at"] = (observed - timedelta(microseconds=1)).isoformat()
    restored = debt._schedule(matched, "IOL_MCP", key, None, observed, receipt=conflict)
    assert restored["flows"]
    conflict["analytics_maturity_date"] = restored["maturity"]
    with pytest.raises(ValueError, match="^FI_MODEL_IOL_MATURITY_MISMATCH$"):
        debt._schedule(matched, "IOL_MCP", key, None, observed, receipt=conflict)


@pytest.mark.parametrize("family", sorted(debt.FAMILIES))
def test_rejected_mcp_schedule_must_be_dated_exact_and_from_the_right_source(family):
    at = datetime(2026, 12, 13, tzinfo=timezone.utc)
    key = ("SYNTH", family, "BYMA", "ARS", "A-24HS")
    analysis = {"provider_flow_reason": "FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED",
                "provider_flow_status": "NO_VERIFICADO",
                "provider_flow_received_at": at.isoformat()}
    row = dict(ticker=key[0], instrument_type=family, market="BYMA", currency="ARS",
               settlement="A-24HS", source="IOL_COMPLEMENTARY", transport="IOL_MCP",
               observed_at=at.isoformat(), fixed_income_analytics=analysis)

    def check(candidate, code):
        with pytest.raises(ValueError, match="^" + code + "$"):
            nominal_terms(key, spec(key), at, snapshot={"records": [candidate]})

    check(row, "FI_MODEL_PROVIDER_FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED")
    generic = "FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED"
    check({**row, "source": "OTHER"}, generic)
    check({**row, "currency": "USD"}, generic)
    check({**row, "fixed_income_analytics": {**analysis, "provider_flow_reason": "UNTRUSTED"}}, generic)
    check({**row, "fixed_income_analytics": {**analysis,
           "provider_flow_received_at": (at + timedelta(microseconds=1)).isoformat()}}, generic)


@pytest.mark.parametrize("family,lot", [("ACCIONES", 100), ("CEDEARS", 10)])
def test_scanner_prefers_contract_settlement_and_rejects_ambiguous_shadow_parent(family, lot):
    from bf_production_paper_observer import _iol_option_dependencies
    key = ("SERIES", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
    series = key[0], key[1], key[4]
    catalog = {key: {"raw": {"financial_contract_v17": {"underlying": "SPOT", "cash_multiplier": str(lot)}}}}
    late = ("SPOT", family, "A-24HS")
    immediate = (*late[:2], "INMEDIATA")
    exact = {late: (*late[:2], "BYMA", "ARS", late[2])}
    assert _iol_option_dependencies(catalog, exact, [key]) == {series: late}
    exact[immediate] = (*late[:2], "BYMA", "ARS", immediate[2])
    assert _iol_option_dependencies(catalog, exact, [key]) == {series: immediate}
    del exact[immediate]
    other = ("SPOT", "ACCIONES" if family == "CEDEARS" else "CEDEARS", late[2])
    exact[other] = (*other[:2], "BYMA", "ARS", late[2])
    assert _iol_option_dependencies(catalog, exact, [key]) == {}
    assert _iol_option_dependencies(catalog, {late: (*late[:2], "BYMA", "USD", late[2])}, [key]) == {}


@pytest.mark.parametrize("family,lot", [("ACCIONES", 100), ("CEDEARS", 10)])
def test_exact_t1_observation_remains_ineligible_for_immediate_option(tmp_path, monkeypatch, family, lot):
    import bf_production_paper_observer as scanner
    import bu_instrument_catalog as catalog
    from be_paper_engine import PaperBroker, PaperStore, Quote
    from tests.test_rc6_option_paper_strategy import _inputs, _iol_option_quote, AT

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "options.db"))
    scanner._support_schema(store)
    monkeypatch.setattr("cg_paper_workspace.database_path", lambda: Path(store.path))
    broker = PaperBroker(store, clock_fn=lambda: AT.isoformat())
    q = _iol_option_quote(_inputs()[0])
    q = replace(q, contract=replace(q.contract, cash_multiplier=Decimal(lot)))
    key = ("GGAL", family, "BYMA", "ARS", "A-24HS")
    known = (AT - timedelta(minutes=12)).isoformat()
    raw = dict(ticker=key[0], type=family, market="BYMA", currency="ARS", _discovery_source="PPI_PRIMARY")
    with store.connect() as c:
        catalog.sync_candidate_universe(c, known)
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (*key, "REQUEST_CANDIDATE", "", known, "TEST", "AVAILABLE", "READY_PAPER_SPOT", json.dumps(raw)))
        c.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
                  (*key, 0, "AVAILABLE", "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED", known))
    for i in range(8):
        stamp = (AT - timedelta(minutes=7-i)).isoformat()
        price = Decimal(100) + Decimal(".18") * i
        receipt = {"identity": list(key), "gateway_generation": "a" * 64,
                   "trade_at": stamp, "received_at": stamp, "quote_received_at": stamp, "price": str(price)}
        store.add_quote(Quote("GGAL", family, key[-1], price, price, price + Decimal(".1"),
                              Decimal(500), Decimal(500), stamp, currency="ARS", market="BYMA",
                              metadata_source="IOL_REST", book_at=stamp, trade_at=stamp,
                              last_kind="TRADE", iol_trade_evidence=receipt))
    # A forbidden settlement may explain HOLD but must never read the
    # alternative signal vector or compute a directional counterfactual.
    monkeypatch.setattr(store, "signal_prices", lambda *a, **k: pytest.fail("T+1 signal vector read"))
    action, score, reason, features = broker._decide_option(q, AT)
    assert (action, score, reason) == ("HOLD", 0, "OPTION_UNDERLYING_SETTLEMENT_OBSERVATION_ONLY")
    assert not features["signal_ready"] and not features["entry_authority"]
    assert features["underlying_identity"] == list(key)
    assert features["execution"] == "REFERENCE_ONLY"
    assert features["underlying_receipt"]["status"] == "UNDERLYING_REFERENCE_SETTLEMENT_ONLY"
    assert "sample_ids" not in features["underlying_receipt"]
    assert "observed_trade_count" not in features
    assert features["underlying_receipt"]["required_settlement"] == "INMEDIATA"
    assert features["underlying_receipt"]["observation_only"] is True
    assert "underlying_direction_aligned" not in features
    assert "underlying_momentum" not in features
    assert "quantity" not in features and not store.open_positions()
    # A gateway restart must prevent even the reference observation.
    other = replace(q, iol_trade_evidence={**q.iol_trade_evidence, "gateway_generation": "b" * 64})
    action, score, reason, features = broker._decide_option(other, AT)
    assert action == "HOLD" and "underlying_identity" not in features
    assert reason == features["reason_code"] == "OPTION_UNDERLYING_GENERATION_MISMATCH"
    assert features["underlying_receipt"]["status"] == "UNDERLYING_GENERATION_MISMATCH"
    with store.connect() as c:
        c.execute("UPDATE candidate_identity_v2 SET status='PAUSED_EXPLICIT'")
    action, score, reason, features = broker._decide_option(q, AT)
    assert action == "HOLD" and "underlying_identity" not in features
    assert reason == features["reason_code"] == "OPTION_UNDERLYING_IDENTITY_MISSING"
    assert features["underlying_receipt"]["status"] == "UNDERLYING_IDENTITY_MISSING"

def test_dated_reason_projection_preserves_all_pinned_negative_receipts(tmp_path):
    # Scope is the complete finite set of release-pinned historical rejection
    # codes; unknown archived values never become a recognized native conflict.
    prior = set()
    for path, digest in ((debt.SCHEDULE_FILE, debt.SCHEDULE_SHA256), *debt.SUPPLEMENTS):
        for row in debt._coverage(path, digest).values():
            if reason := row.get("reason"):
                prior.add(reason)
                expected = debt._DATED_REASON_CODES[reason]
                assert expected.startswith("FI_MODEL_")
                assert debt._archived_reason(row) == expected
                assert row["reason"] == reason
    assert prior == set(debt._DATED_REASON_CODES)
    assert debt._archived_reason({"reason": "FI_SHADOW_UNREVIEWED"}) == "FI_MODEL_ARCHIVED_REJECTION_UNRECOGNIZED"
    assert debt._archived_reason({}) is None

    # A future archive pin cannot silently add an unmapped rejection.
    changed = tmp_path / "unknown-reason.json"
    changed.write_text(json.dumps({"instruments": [{"identity": ["UNKNOWN", "BONOS", "BYMA", "ARS", "A-24HS"],
                                                     "reason": "FI_SHADOW_UNREVIEWED"}]}))
    with pytest.raises(ValueError, match="^FI_MODEL_ARCHIVED_REJECTION_UNRECOGNIZED$"):
        debt._coverage(changed, sha256(changed.read_bytes()).hexdigest())

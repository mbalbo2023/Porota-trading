"""Exercise reviewed expiry terms and the independent EXIT scope, with no wire I/O."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from cp_contract_evidence_v2_hf6 import evidence_hash
from rc6_contract_bridge import normalize_group
from rc6_ppi_option_contract_policy import OPTION_DERIVED_SOURCE_REF, standard_long_option_evidence
from rc6_sector_coverage import StreamCandidateHints, _scan_row
from bu_instrument_catalog import contract_for

EXPIRED = ("TESTC1800D", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
ACTIVE = ("TESTC1800F", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
PARENT = ("TEST", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
CUT = datetime.fromisoformat("2026-12-18T15:30:00-03:00")
NOW = datetime.fromisoformat("2026-12-21T11:00:00-03:00")
SEEN = datetime.fromisoformat("2026-12-17T12:00:00-03:00")
FIELDS = ("ticker", "instrument_type", "market", "currency", "settlement")


def option(key, expiry):
    description = f"Opción compra TEST AR$ 1800 Vto. {expiry}"
    raw = dict(ticker=key[0], type="OPCIONES", market="BYMA", currency="ARS",
               settlement="INMEDIATA", _discovery_source="PPI_PRIMARY", description=description)
    row = {**dict(zip(FIELDS, key)), "status": "AVAILABLE", "capability": "NEEDS_OPTION_CONTRACT",
           "settlement_source": "PPI_FIELD", "description": description,
           "last_seen_at": SEEN.isoformat(), "metadata_json": raw, "raw": raw}
    evidence = standard_long_option_evidence(row, {"TEST": "ACCIONES"})
    assert evidence
    result = normalize_group([{"ticker": key[0], "family": key[1], "market": key[2],
                               "currency": key[3], "settlement": key[4],
                               "source_ref": OPTION_DERIVED_SOURCE_REF,
                               "source_class": "DERIVED_OFFICIAL_RULE",
                               "observed_at": SEEN.isoformat(), "evidence": evidence,
                               "evidence_hash": evidence_hash(evidence)}], now=NOW)
    assert result["contract_bridge"]["status"] == "NORMALIZED"
    raw["financial_contract_v17"] = result["financial_contract_v17"]
    raw["_contract_bridge"] = result["contract_bridge"]
    row["capability"] = "READY_PAPER_OPTION_LONG"
    assert contract_for(row).key == key
    return row


@pytest.fixture
def mapped(monkeypatch):
    import es_policy_context_rc6 as policy
    monkeypatch.setattr(policy, "_candidate_mapping",
                        lambda *a: {"sector": "TEST_SECTOR", "resolution": "EXACT"})
    monkeypatch.setattr(policy, "_explicit_sector_map", lambda *a, **k: {})
    import rc6_fixed_income_paper_model as debt
    monkeypatch.setattr(debt, "reference_snapshot", lambda *a: None)


def classify(key, row, at):
    return _scan_row(key, row, {}, at, {"TEST": [PARENT]}, None)


def test_expired_exact_contract_is_lifecycle_only_at_aware_cutoff(mapped):
    row = option(EXPIRED, "18/12/2026")
    assert classify(EXPIRED, row, CUT - timedelta(microseconds=1))["entry"] == "REQUIRES_LIVE_GATES"
    result = classify(EXPIRED, row, CUT.astimezone(timezone.utc))
    assert (result["entry"], result["reason"], result["missing"]) == (
        "HOLD", "OPTION_CONTRACT_EXPIRED", "OPTION_LIFECYCLE_ONLY")
    assert classify(ACTIVE, option(ACTIVE, "19/02/2027"), NOW)["entry"] == "REQUIRES_LIVE_GATES"


@pytest.mark.parametrize("modify", [
    lambda row: row["raw"]["financial_contract_v17"]["field_provenance"]["expires_at"].update(source_ref="UNVERIFIED"),
    lambda row: row["raw"]["financial_contract_v17"].update(expires_at="2026-12-17T15:30:00-03:00"),
    lambda row: row["raw"]["financial_contract_v17"]["field_provenance"]["expires_at"].update(observed_at="2026-12-22T15:30:00-03:00"),
])
def test_unverified_expiry_does_not_invent_expiration(mapped, modify):
    row = option(EXPIRED, "18/12/2026")
    modify(row)
    result = classify(EXPIRED, row, NOW)
    assert result["reason"] != "OPTION_CONTRACT_EXPIRED"
    # Not a READY or trading grant; the independent current live gate still owns the decision.
    assert result["reason"] == "PENDING_LIVE_EVALUATION"


def test_expiry_drops_priority_not_scanner_reference_or_open_exit(mapped, monkeypatch):
    import bu_instrument_catalog as catalog
    import bv_paper_runtime as runtime

    expired = option(EXPIRED, "18/12/2026")
    active = option(ACTIVE, "19/02/2027")
    inventory = {EXPIRED: expired, ACTIVE: active, PARENT: {}}
    original = deepcopy(inventory)
    keys = frozenset(inventory)
    store = SimpleNamespace(connect=lambda: SimpleNamespace(close=lambda: None),
        exit_positions=lambda: ([dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), EXPIRED))], []))
    monkeypatch.setattr(catalog, "iol_spot_catalog", lambda *a, **k: inventory)
    monkeypatch.setattr(runtime, "iol_reference_inventory", lambda *a, **k: (keys, keys, frozenset()))

    hints = StreamCandidateHints()
    allowed, opened, references, _ = runtime._iol_gateway_scopes(store, now=NOW, hints=hints)
    assert EXPIRED not in hints.candidates and ACTIVE in hints.candidates and PARENT in hints.candidates
    assert allowed["scanner"] == allowed["exit_reader"] == keys
    assert EXPIRED in opened and EXPIRED in references
    assert inventory == original


def test_active_expiry_fast_path_does_not_parse_ppi_provenance(mapped, monkeypatch):
    import bu_instrument_catalog as catalog
    import rc6_ppi_option_contract_policy as option_policy

    active = option(ACTIVE, "19/02/2027")
    def not_needed(*a, **k):
        pytest.fail("Unelapsed candidate must not re-audit expiration provenance")
    monkeypatch.setattr(catalog, "ppi_option_full_key_evidence_reason", not_needed)
    monkeypatch.setattr(option_policy, "parse_ppi_option_description", not_needed)
    assert classify(ACTIVE, active, NOW)["entry"] == "REQUIRES_LIVE_GATES"


@pytest.mark.parametrize("revision", ["NONE", "EXTENDED", "UNVERIFIED"])
def test_expiry_within_cache_checks_only_due_current_identity(mapped, monkeypatch, revision):
    import bu_instrument_catalog as catalog
    import rc6_sector_coverage as coverage

    rows = {EXPIRED: option(EXPIRED, "18/12/2026"),
            ACTIVE: option(ACTIVE, "19/02/2027"), PARENT: {}}
    keys = frozenset(rows)
    store = SimpleNamespace(connect=lambda: SimpleNamespace(close=lambda: None))
    hints = StreamCandidateHints()
    before = CUT - timedelta(seconds=30)
    hints.refresh(store, rows, keys, before)
    assert hints.candidates == keys
    initial_clock = hints._as_of

    # No classification/audit of the other (possibly thousands of) keys.
    inspected = []
    original = catalog.contract_for
    def contract_for_spy(row):
        inspected.append(row["ticker"])
        return original(row)
    def no_census(*a, **k):
        pytest.fail("Expiry cache hit must not rerun the full census")
    monkeypatch.setattr(catalog, "contract_for", contract_for_spy)
    monkeypatch.setattr(coverage, "_scan_row", no_census)
    hints.refresh(store, rows, keys, CUT-timedelta(microseconds=1))
    assert inspected == []

    if revision == "EXTENDED":
        rows[EXPIRED] = option(EXPIRED, "19/02/2027")
    elif revision == "UNVERIFIED":
        rows[EXPIRED]["raw"]["financial_contract_v17"]["field_provenance"]["expires_at"]["source_ref"] = "UNKNOWN"
    expected = keys - {EXPIRED} if revision == "NONE" else keys
    hints.refresh(store, rows, keys, CUT.astimezone(timezone.utc))
    assert hints.candidates == expected
    assert inspected == [EXPIRED[0]]
    assert hints._as_of == initial_clock  # TTL not reset by an incremental update.
    hints.refresh(store, rows, keys, CUT+timedelta(seconds=1))
    assert inspected == [EXPIRED[0]]  # no repeated work from an expired/unknown clock.


@pytest.mark.parametrize("unknown_clock", [None, "unverified", "2026-12-18T15:30:00"])
def test_unavailable_optional_expiry_does_not_invalidate_underlying(mapped, monkeypatch, unknown_clock):
    import bu_instrument_catalog as catalog

    row = option(EXPIRED, "18/12/2026")
    # Simulate the adapter returning a verified parent but an unavailable
    # optional expiry clock, without claiming real InstrumentContract permits it.
    monkeypatch.setattr(catalog, "contract_for",
                        lambda _: SimpleNamespace(underlying="TEST", expires_at=unknown_clock))
    result = classify(EXPIRED, row, NOW)
    # Identical structural classification to the old code before expiry hints.
    assert (result["entry"], result["reason"], result["missing"]) == (
        "REQUIRES_LIVE_GATES", "PENDING_LIVE_EVALUATION", "OPTION_TRADE_AND_UNDERLYING_BOOK")

"""Inventory uses native evidence, never an inferred currency, option or term."""
from collections import Counter
from datetime import datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

from bu_instrument_catalog import complement_matches_primary, init_schema
from bv_paper_runtime import iol_reference_inventory
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import validate_asset_identity
from rc6_multisource_discovery import _rows, canonical_family

NOW = datetime.fromisoformat("2026-12-13T16:10:00-03:00")
BYMA = "BYMA_PUBLIC_COMPLEMENTARY"
IOL = "IOL_COMPLEMENTARY"
PRIMARY = "REQUEST_CANDIDATE"


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "inventory.db"
    store = SimpleNamespace(path=path, connect=lambda: sqlite3.connect(path))
    init_schema(store)
    return store


def add(store, key, source=PRIMARY, *, status="AVAILABLE", metadata=None, seen=NOW):
    if metadata is None:
        metadata = {"ticker": key[0], "type": key[1], "market": key[2], "currency": key[3],
                    "_discovery_source": "PPI_PRIMARY"}
    with sqlite3.connect(store.path) as db:
        db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*key, source, "", seen.isoformat(), "FIXTURE", status, "NONE", json.dumps(metadata)))


def observe(store, scan=()):
    routes, causes, rows, extra = Counter(), Counter(), {}, set()
    scanner, refs, terms = iol_reference_inventory(
        store, now=NOW, routes=routes, identity_counts=causes, daily_only=extra, row_causes=rows,
        spot_catalog=scan)
    assert scanner == set(scan)
    assert not (extra & (refs | terms | scanner))
    assert sum(routes.values()) == sum(causes.values()) == len(rows)
    assert routes == Counter(route for route, _ in rows.values())
    assert causes == Counter(reason for _, reason in rows.values())
    return refs, extra, rows


@pytest.mark.parametrize("family", ["ACCIONES", "BONOS", "CEDEARS", "ETFS", "LETRAS", "OBLIGACIONES"])
@pytest.mark.parametrize("venue", ["USD_CCL", "USD_MEP"])
@pytest.mark.parametrize("source", [IOL, BYMA])
def test_generic_transport_label_cannot_displace_a_native_non_scanner_key(catalog, family, venue, source):
    key = ("NEW1", family, "BYMA", venue, "A-24HS")
    generic = (*key[:3], "USD", "INMEDIATA")
    add(catalog, key)
    add(catalog, generic, source)
    refs, extra, rows = observe(catalog)
    assert refs == {key} and not extra
    assert rows == {key: ("NATIVE_OHLCV", "EXACT_REFERENCE"),
                    generic: ("ALIAS_REFERENCE", "GENERIC_USD_ALIAS")}
    # A wire USD still needs an independent exact venue link at read time.
    asset = {"symbol": key[0], "type": family, "currency": "USD", "market": "BCBA"}
    with pytest.raises(IOLRestError, match="DOLLAR_VENUE_UNVERIFIED"):
        validate_asset_identity(asset, key)
    validate_asset_identity(dict(asset, related_symbols={"dollar" if venue == "USD_MEP" else "cable": key[0]}), key)


@pytest.mark.parametrize(("kind", "reason"), [
    ("primary_usd", "AMBIGUOUS_CURRENCY"), ("two_venues", "AMBIGUOUS_CURRENCY"),
    ("other_family", "AMBIGUOUS_FAMILY"), ("family_and_currency", "AMBIGUOUS_FAMILY_CURRENCY"),
    ("bad_primary", "AMBIGUOUS_CURRENCY")])
def test_conflicting_and_unattested_keys_never_turn_into_aliases(catalog, kind, reason):
    key = ("DUAL", "BONOS", "BYMA", "USD_CCL", "INMEDIATA")
    add(catalog, key, metadata={} if kind == "bad_primary" else None)
    other = ("DUAL", "LETRAS" if "family" in kind else "BONOS", "BYMA",
             "USD_CCL" if kind == "other_family" else "USD", "A-24HS")
    add(catalog, other, PRIMARY if kind == "primary_usd" else BYMA)
    if kind == "two_venues":
        add(catalog, (*key[:3], "USD_MEP", key[4]))
    refs, extra, rows = observe(catalog)
    assert {other, key} <= refs and not extra
    assert set(rows.values()) == {("NATIVE_OHLCV", reason)}


def test_aliases_and_term_variants_cannot_authorize_intraday(catalog):
    alias = ("T1C", "ON", "BCBA", "PESOS", "T0")
    normalized = ("T1C", "OBLIGACIONES", "BYMA", "ARS", "INMEDIATA")
    add(catalog, alias, IOL, status="OBSERVED_SHADOW")
    assert observe(catalog) == (set(), {normalized}, {alias: ("NATIVE_OHLCV", "EXACT_REFERENCE")})
    live = (*normalized[:4], "A-24HS")
    add(catalog, live)
    refs, extra, rows = observe(catalog, [live])
    assert refs == {live} and not extra
    assert rows[alias] == ("ALIAS_REFERENCE", "OTHER_TERM_ALIAS")


def test_missing_labels_and_other_routes_are_visible_and_cannot_grant_reads(catalog):
    rows = [
        (("B","BONOS","BYMA","UNKNOWN","A-24HS"), "UNKNOWN_CURRENCY"),
        (("B","OPCIONES","UNKNOWN","UNKNOWN","INMEDIATA"), "UNKNOWN_MARKET_CURRENCY"),
        (("B","ACCIONES","UNKNOWN","ARS","INMEDIATA"), "UNKNOWN_MARKET"),
        (("B/123","BONOS","BYMA","ARS","A-24HS"), "SYMBOL_FORMAT"),
        (("B","INDICES","BYMA","ARS",""), "SETTLEMENT"),
        (("B","CAUCIÓN","BCBA","ARS","INMEDIATA"), "CAUCION_RATE_AND_TERM"),
        (("B","FUTURO","ROFEX","USD","INMEDIATA"), "A3_CONTRACT_CLOSE"),
        (("B/123","FCI","BYMA","ARS","INMEDIATA"), "SYMBOL_FORMAT"),
        (("B","FCI","BYMA","UNKNOWN","INMEDIATA"), "UNKNOWN_CURRENCY"),
        (("B","FCI","BYMA","ARS","INMEDIATA"), "FUND_NAV")]
    for key, _ in rows:
        add(catalog, key, BYMA, status="OBSERVED_SHADOW")
    refs, extra, causes = observe(catalog)
    assert not refs and not extra
    for key, reason in rows:
        assert causes[key][1] == reason
        if key[1] == "FCI" and reason != "FUND_NAV":
            assert causes[key][0] == "UNVERIFIED_IDENTITY"


@pytest.mark.parametrize("change", ["", "underlying", "option_type", "strike_price", "expires_at", "missing",
                                    "expired", "other_market", "provenance", "same_symbol_other_venue"])
def test_missing_option_venue_needs_exact_current_ppi_series_not_a_ticker(catalog, change):
    key = ("NEWOPT", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
    raw = dict(ticker=key[0], type="OPCIONES", market="BYMA", currency="ARS",
               description="Opción compra XXX AR$ 456 Vto. 18/12/2026", _discovery_source="PPI_PRIMARY")
    if change == "provenance":
        raw["_discovery_source"] = "IOL_COMPLEMENTARY"
    add(catalog, key, metadata=raw, seen=NOW.replace(month=10) if change == "expired" else NOW)
    if change == "same_symbol_other_venue":
        add(catalog, (*key[:2], "A3", *key[3:]))
    shadow = (*key[:2], "UNKNOWN", "UNKNOWN", key[-1])
    info = dict(option_type="C", strike_price="456.00", underlying="XXX", expires_at="2026-12-18T15:30:00-03:00")
    if change in info:
        info[change] = "DIFFERENT"
    observed = dict(ticker=key[0], instrument_type="OPCIONES", market="UNKNOWN", settlement=key[-1],
                    option_chain_evidence=info, identity_evidence={"settlement_explicit": True},
                    _discovery_source=IOL)
    if change == "other_market":
        observed["market"] = "ROFEX"
    if change == "missing":
        observed.pop("option_chain_evidence")
    add(catalog, shadow, IOL, status="OBSERVED_SHADOW", metadata=observed)
    refs, extra, rows = observe(catalog)
    assert refs == {key} and not extra
    assert rows[shadow] == (("UNVERIFIED_IDENTITY", "UNKNOWN_MARKET_CURRENCY")
                            if change else ("ALIAS_REFERENCE", "PPI_OPTION_SERIES_ALIAS"))
    with sqlite3.connect(catalog.path) as db:
        assert json.loads(db.execute("SELECT metadata_json FROM financial_instrument_catalog WHERE market='UNKNOWN'")
                          .fetchone()[0]) == observed


@pytest.mark.parametrize("isin", ["", "OTHER", "AR0001234567"])
def test_byma_missing_currency_requires_independent_identity_and_attested_term(catalog, isin):
    key = ("CASH", "BONOS", "BYMA", "ARS", "A-24HS")
    raw = dict(ticker="CASH", type="BONOS", market="BYMA", currency="ARS", settlement=key[-1],
               isin="AR0001234567", _discovery_source="PPI_PRIMARY")
    add(catalog, key, "PPI_FIELD", metadata=raw)
    shadow = (*key[:3], "UNKNOWN", key[-1])
    other = dict(ticker="CASH", instrument_type="BONOS", market="BYMA", settlement=key[-1],
                 isin=isin, _discovery_source=BYMA, identity_evidence={"settlement_explicit": True,
                                                                   "market_explicit": True})
    add(catalog, shadow, BYMA, status="OBSERVED_SHADOW", metadata=other)
    refs, extra, rows = observe(catalog)
    assert refs == {key} and not extra
    assert rows[shadow][1] == ("PPI_CURRENCY_ALIAS" if isin == raw["isin"] else "UNKNOWN_CURRENCY")


def test_explicit_provider_labels_conflict_closed(tmp_path):
    path = tmp_path / "provider.json"
    rows = [dict(symbol="BQ", family="TÍT. PÚBLICOS", moneda="PESOS", settlement_code="T0"),
            dict(symbol="BQ2", family="OBLIGACIÓN NEGOCIABLE", currency_code="USD", moneda="ARS",
                 settlement_code="T0", term="T1")]
    path.write_text(json.dumps(dict(sources=[dict(source="BYMA", status="SCRAPED_PUBLIC_DATA", records=rows)])))
    good, bad = _rows(path, "BYMA")
    assert (good["instrument_type"], good["currency"], good["settlement"]) == ("BONOS", "ARS", "INMEDIATA")
    assert (bad["instrument_type"], bad["currency"], bad["settlement"]) == ("OBLIGACIONES", None, "UNKNOWN")
    assert not bad["identity_evidence"]["currency_explicit"] and not bad["identity_evidence"]["settlement_explicit"]
    assert not complement_matches_primary(dict(ticker="BQ2", instrument_type="OBLIGACIONES", market="BYMA",
                                               currency="ARS", settlement="A-24HS"), bad)
    assert canonical_family("BONOS / LETRAS") == "BONOS / LETRAS"
    key = ("BQ", "BONOS", "BYMA", "ARS", "INMEDIATA")
    asset = {"symbol": "BQ", "type": "BONOS", "provider_asset_type": "TÍT. PÚBLICOS",
             "market": "BCBA", "currency": "ARS"}
    validate_asset_identity(asset, key)
    with pytest.raises(IOLRestError, match="FAMILY_UNVERIFIED"):
        validate_asset_identity(dict(asset, provider_asset_type="LETRAS"), key)


@pytest.mark.parametrize("historical", ["OBSERVED_REFERENCE", "OBSERVED_SHADOW"])
def test_reference_only_inventory_read_and_candidate_projection_never_grant_entry(tmp_path, historical):
    from be_paper_engine import PaperStore
    from bu_instrument_catalog import persist, sync_candidate_universe
    from rc6_reference_observation_status import OBSERVED_REFERENCE

    from bf_production_paper_observer import _support_schema
    catalog = PaperStore(tmp_path / "reference.db")
    init_schema(catalog)
    _support_schema(catalog)
    key = ("FUND0", "FCI", "BYMA", "ARS", "INMEDIATA")
    add(catalog, key, BYMA, status=historical)
    with sqlite3.connect(catalog.path) as db:
        original = db.execute("SELECT * FROM financial_instrument_catalog").fetchone()
    refs, daily, rows = observe(catalog)
    assert not refs and not daily and rows[key][1] == "FUND_NAV"
    # A read of either spelling retains its exact dated source row. A new
    # derived candidate publication is neutral, and still never READY.
    with sqlite3.connect(catalog.path) as db:
        assert db.execute("SELECT * FROM financial_instrument_catalog").fetchone() == original
        sync_candidate_universe(db, NOW.isoformat())
        allowed,status,detail = db.execute("SELECT can_simulate,status,detail FROM candidate_identity_v2").fetchone()
        assert (allowed,status) == (0,OBSERVED_REFERENCE)
        assert "CATALOG_STATUS:"+OBSERVED_REFERENCE in detail
        assert db.execute("SELECT * FROM financial_instrument_catalog").fetchone() == original
        # Reused metadata cannot create a second writer for the historical state.
        persist(db, dict(ticker="FUND1", instrument_type=key[1], market=key[2], currency=key[3],
            settlement=key[4], settlement_source=BYMA, description="new reference",
            last_seen_at=NOW.isoformat(), run_id="NEW", status=historical, capability="NONE", raw={}))
        assert db.execute("SELECT status FROM financial_instrument_catalog WHERE ticker='FUND1'").fetchone()[0] == OBSERVED_REFERENCE

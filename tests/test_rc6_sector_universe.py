"""Release-fixed facts + native aliases. No network, simulated orders or writes to the catalog in policy."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

import ck_policy_gate_hf6 as gate
import es_policy_context_rc6 as policy
import rc6_sector_identity as identity

NOW = "2026-12-14T11:10:00-03:00"
CAJA = {"ALAB": 8713, "AMZN": 8468, "ASTS": 8714, "BBD": 8431, "BKNG": 8639,
        "TRAN": 849, "BHIP": 751, "GD30": 81086, "BDC36": 85245, "BACGO": 84446,
        "S26F7": 9432, "YM42O": 59036, "VIST": 8527}


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.delenv("POROTA_SECTOR_MAP_PATH", raising=False)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE financial_instrument_catalog(
            ticker, instrument_type, market, currency, settlement, settlement_source,
            metadata_json, status, PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE paper_positions(
            symbol, asset_class, market, currency, settlement, features_json, status, paper_id, net_pnl, closed_at);
    """)
    yield db
    db.close()


def candidate(symbol, family="CEDEARS", currency="ARS", settlement="A-24HS", **kwargs):
    return dict(symbol=symbol, family=family, market="BYMA", currency=currency, settlement=settlement, **kwargs)


def record(db, key, *, source="REQUEST_CANDIDATE", status="AVAILABLE", **metadata):
    symbol, family, market, currency, settlement = (key[x] for x in
        ("symbol", "family", "market", "currency", "settlement"))
    raw = dict(ticker=symbol, type=family, market=market, currency=currency, _discovery_source="PPI_PRIMARY")
    raw.update(metadata)
    db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?)",
               (symbol, family, market, currency, settlement, source, json.dumps(raw), status))


def active_map(db):
    return policy._explicit_sector_map(db, at=NOW)


def test_registry_integrity_and_failure_on_changed_receipt(tmp_path, monkeypatch):
    counts = identity.validate_registry()
    assert set(counts) == {"ACCIONES", "BONOS", "CEDEARS", "OBLIGACIONES", "LETRAS", "ETFS"}
    assert sum(counts.values()) >= 500
    copy = tmp_path / "reference.json"
    copy.write_bytes(identity.REFERENCE.read_bytes() + b" ")
    monkeypatch.setattr(identity, "REFERENCE", copy)
    with pytest.raises(ValueError, match="SECTOR_REFERENCE_DIGEST"):
        identity.validate_registry()


@pytest.mark.parametrize("key, expected", [
    (candidate("ALAB"), "TECNOLOGIA"), (candidate("AMZN"), "COMUNICACIONES"),
    (candidate("ASTS"), "COMUNICACIONES"), (candidate("BBD"), "FINANCIERO"),
    (candidate("BKNG"), "COMUNICACIONES"),
    (candidate("TRAN", "ACCIONES"), "ENERGIA"), (candidate("BHIP", "ACCIONES"), "FINANCIERO"),
    (candidate("GD30", "BONOS"), "SOBERANO_ARGENTINA"),
    (candidate("BDC36", "BONOS"), "SUBSOBERANO_ARGENTINA"),
    (candidate("BACGO", "OBLIGACIONES"), "FINANCIERO"),
    (candidate("S26F7", "LETRAS"), "SOBERANO_ARGENTINA"),
    (candidate("MERV", "ETFS", settlement="INMEDIATA"), "INDICE_ACCIONES_ARGENTINA"),
])
def test_exact_provider_keys_have_reproducible_provenance(catalog, key, expected):
    record(catalog, key, cajaValoresCode=CAJA.get(key["symbol"]))
    before = catalog.total_changes
    mapping = active_map(catalog)
    row = policy._candidate_mapping(mapping, key)
    assert row["sector"] == expected
    assert row["source"].startswith("https://") and row["sector_source"].startswith("https://")
    assert row["reference_sha256"] == identity.REFERENCE_SHA256
    assert policy.sector_reason(mapping, key) == row["resolution"]
    assert not policy._candidate_mapping(policy._explicit_sector_map(catalog, at="2026-12-11T16:00:00-03:00"), key)
    assert catalog.total_changes == before


@pytest.mark.parametrize("fact,basis", [
    (dict(isin="ARBCOM460176"), "REVIEWED_PPI_ISIN"),
    (dict(cajaValoresCode="008468"), "REVIEWED_PPI_CAJA"),
])
def test_new_issue_variant_requires_explicit_qualified_identity(catalog, fact, basis):
    key = candidate("ALIAS", currency="USD_CCL")
    record(catalog, key, **fact)
    m = active_map(catalog)
    row = policy._candidate_mapping(m, key)
    assert row["sector"] == "COMUNICACIONES" and row["resolution"] == basis
    assert row["source_identity"] == ("ALIAS", "CEDEARS", "BYMA", "USD_CCL", "A-24HS")
    assert row["reference_identity"] == ("AMZN", "CEDEARS", "BYMA", "ARS")
    for change in (dict(currency="USD_MEP"), dict(family="ACCIONES"), dict(market="NYSE")):
        assert policy._candidate_mapping(m, {**key, **change}) is None


@pytest.mark.parametrize("metadata", [
    dict(isin="ARBCOM460176", cajaValoresCode=8431),
    dict(isin="ARDEUT116001"), dict(cajaValoresCode=8431),
    dict(isin="ARBCOM460177"), dict(type="ACCIONES"), dict(currency="USD_MEP"),
    dict(market="NASDAQ"), dict(ticker="BBD"), dict(settlement="INMEDIATA"),
])
def test_provider_contract_or_program_conflicts_block(catalog, metadata):
    key = candidate("AMZN")
    record(catalog, key, **metadata)
    m = active_map(catalog)
    assert policy._candidate_mapping(m, key) is None
    assert policy.sector_reason(m, key) == "SECTOR_IDENTITY_CONFLICT"
    option = candidate("OPT", "OPCIONES", underlying="AMZN")
    assert policy.sector_reason(m, option) == "SECTOR_IDENTITY_CONFLICT"


def test_untrusted_labels_suffixes_stale_and_missing_identities_remain_closed(catalog):
    for ticker in ("AMZND", "AMZNC", "AMZN", "UNKNOWN_CO"):
        record(catalog, candidate(ticker, currency="USD_MEP"), sector="FINANCIERO",
               description="Banco Macro YPF Argentina", industry="energy", issuer="ABC")
    record(catalog, candidate("BBD"), source="IOL_COMPLEMENTARY", isin="ARDEUT116001")
    record(catalog, candidate("BKNG"), _discovery_source="BYMA_PUBLIC_COMPLEMENTARY")
    record(catalog, candidate("AVISO"), status="STALE", isin="ARBCOM460176")
    m = active_map(catalog)
    for symbol in ("AMZND", "AMZNC", "AMZN", "UNKNOWN_CO", "BBD", "BKNG", "AVISO"):
        assert policy._candidate_mapping(m, candidate(symbol, currency="USD_MEP")) is None
        assert policy._candidate_mapping(m, candidate(symbol)) is None
    assert policy.sector_reason(m, candidate("FALTA", currency="UNKNOWN")) == "SECTOR_IDENTITY_INCOMPLETE"


def test_issuer_is_exact_cuit_scoped_and_ambiguous_record_is_not_usable(catalog):
    key = candidate("NUEVASERIE", "OBLIGACIONES")
    record(catalog, key, issuer_cuit="30546689979")
    row = policy._candidate_mapping(active_map(catalog), key)
    assert row["sector"] == "ENERGIA" and row["resolution"] == "REVIEWED_PPI_ISSUER"
    assert row["issuer_cuit"] == "30546689979" and row["effective_at"]
    for symbol, cuit in (("YM42O", "30500010084"), ("OTRA", "30546676117")):
        other = candidate(symbol, "OBLIGACIONES")
        record(catalog, other, cuitEmisor=cuit)
        assert policy.sector_reason(active_map(catalog), other) == "SECTOR_IDENTITY_CONFLICT"


def test_dynamic_option_inheritance_and_locked_recount_use_identical_resolver(catalog):
    for symbol, family in (("TRAN", "ACCIONES"), ("YM42O", "OBLIGACIONES"), ("VIST", "CEDEARS")):
        record(catalog, candidate(symbol, family), cajaValoresCode=CAJA[symbol])
    key = candidate("NUEVAOPCION", "OPCIONES", underlying="TRAN")
    mapping = active_map(catalog)
    assert policy.sector_reason(mapping, candidate("OPT", "OPCIONES")) == "SECTOR_UNDERLYING_MISSING"
    assert policy.sector_reason(mapping, candidate("OPT", "OPCIONES", underlying="X")) == (
        "SECTOR_UNDERLYING_UNVERIFIED")
    preview = policy.collect(SimpleNamespace(connect=lambda: catalog), at=NOW, candidate=key)
    assert preview["candidate_sector"] == "ENERGIA"
    assert preview["candidate_sector_mapping"] == policy._candidate_mapping(mapping, key)
    assert gate.sector_verdict(preview["sectors"], preview["candidate_sector"], limit=2)["state"] == "PASS"
    catalog.execute("INSERT INTO paper_positions VALUES('YM42O','OBLIGACIONES','BYMA','ARS','A-24HS',"
                    "'{}','OPEN',1,NULL,NULL)")
    catalog.execute("INSERT INTO paper_positions VALUES('OP2','OPCIONES','BYMA','ARS','INMEDIATA',"
                    "?,'OPEN',2,NULL,NULL)", (json.dumps({"financial_contract": {"underlying": "VIST"}}),))
    catalog.commit()
    catalog.execute("BEGIN IMMEDIATE")
    locked = policy.locked_sector_context(catalog, key, at=NOW)
    assert locked["candidate_sector_mapping"] == preview["candidate_sector_mapping"]
    verdict = gate.sector_verdict(locked["sectors"], locked["candidate_sector"], limit=2)
    assert verdict["reason"] == "SECTOR_CONCENTRATION_LIMIT_ENERGIA"
    catalog.execute("UPDATE paper_positions SET features_json='{}' WHERE paper_id=2")
    locked = policy.locked_sector_context(catalog, key, at=NOW)
    assert locked["sector_reason"] == "SECTOR_OPEN_EXPOSURE_UNVERIFIED"
    assert locked["sectors"]["unmapped_positions"] == 1
    assert locked["candidate_sector"] is None
    assert catalog.in_transaction


def test_replay_respects_reference_clock_in_preview_and_transaction(catalog):
    key = candidate("ASTS")
    record(catalog, key, cajaValoresCode=8714)
    store = SimpleNamespace(connect=lambda: catalog)
    for at, sector in (("2026-12-11T17:00:00-03:00", None), (NOW, "COMUNICACIONES")):
        preview = policy.collect(store, at=at, candidate=key)
        catalog.execute("BEGIN IMMEDIATE")
        locked = policy.locked_sector_context(catalog, key, at=at)
        assert preview["candidate_sector"] == locked["candidate_sector"] == sector
        assert preview["candidate_sector_mapping"] == locked["candidate_sector_mapping"]
        catalog.rollback()


def test_no_program_from_ticker_alone_and_no_mixing_of_independent_maps(catalog, tmp_path, monkeypatch):
    key = candidate("AMZN")
    record(catalog, key)
    assert policy.sector_reason(active_map(catalog), key) == "SECTOR_EVIDENCE_MISSING"
    catalog.execute("DELETE FROM financial_instrument_catalog")
    record(catalog, key, cajaValoresCode=8468)
    custom = tmp_path / "other.csv"
    custom.write_text("ticker,family,market,currency,settlement,sector,source,reviewed\n"
                      "GGAL,ACCIONES,BYMA,ARS,A-24HS,BANKS,OTHER,true\n", encoding="utf-8")
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(custom))
    sectors = active_map(catalog)
    assert policy._candidate_mapping(sectors, key) is None
    assert policy._candidate_mapping(sectors, candidate("GGAL", "ACCIONES"))["sector"] == "BANKS"


def test_multiple_caja_lines_sharing_isin_need_a_distinguishing_identifier(catalog):
    shared = "US040114HU71"
    ambiguous = candidate("OTHER", "BONOS")
    record(catalog, ambiguous, isin=shared)
    for symbol, caja in (("GD38", 81090), ("71090", 71090)):
        key = candidate(symbol, "BONOS")
        record(catalog, key, isin=shared, cajaValoresCode=caja)
        mapped = policy._candidate_mapping(active_map(catalog), key)
        assert mapped["sector"] == "SOBERANO_ARGENTINA"
        assert mapped["reference_identity"][0] == symbol
    assert policy.sector_reason(active_map(catalog), ambiguous) == "SECTOR_IDENTITY_CONFLICT"


def test_csv_sector_is_not_visible_before_review_in_preview_or_locked_recount(catalog):
    store = SimpleNamespace(connect=lambda: catalog)
    key = candidate("A3", "ACCIONES")
    for at, expected in (("2026-12-11T19:37:03Z", None), ("2026-12-11T19:37:04Z", "FINANCIERO")):
        preview = policy.collect(store, at=at, candidate=key)
        catalog.execute("BEGIN IMMEDIATE")
        locked = policy.locked_sector_context(catalog, key, at=at)
        assert preview["candidate_sector"] == locked["candidate_sector"] == expected
        catalog.rollback()
        mapping = policy._explicit_sector_map(catalog, at=at)
        assert policy._candidate_mapping(mapping, candidate("AL30", "BONOS"))["sector"] == "SOBERANO_ARGENTINA"
        assert bool(policy._candidate_mapping(mapping, {**key, "settlement": "INMEDIATA"})) == bool(expected)
    before = policy._explicit_sector_map(catalog, at="2026-12-10T20:00:00Z")
    assert policy._candidate_mapping(before, candidate("AL30", "BONOS")) is None


def test_dated_override_cannot_leak_future_or_invalid_evidence(catalog, tmp_path, monkeypatch):
    custom = tmp_path / "other.csv"
    custom.write_text(
        "ticker,family,market,currency,settlement,sector,source,effective_at,reviewed\n"
        "GGAL,ACCIONES,BYMA,ARS,A-24HS,BANKS,OLD,2026-09-10,true\n"
        "GGAL,ACCIONES,BYMA,ARS,A-24HS,OTHER,FUTURE,2026-12-20T08:00:00Z,true\n"
        "A3,ACCIONES,BYMA,ARS,A-24HS,BANKS,INVALID,not-a-date,true\n", encoding="utf-8")
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(custom))
    sectors = active_map(catalog)
    key = candidate("GGAL", "ACCIONES")
    assert policy._candidate_mapping(sectors, key)["sector"] == "BANKS"
    assert policy._candidate_mapping(sectors, candidate("A3", "ACCIONES")) is None
    later = policy._explicit_sector_map(catalog, at="2026-12-20T08:00:00Z")
    assert policy.sector_reason(later, key) == "SECTOR_IDENTITY_CONFLICT"


def test_new_batch_uses_own_clock_for_exact_and_native_variants(catalog):
    # PPI receipt 16690863679, active sector exposure only. No schedule or live book.
    targets = [candidate(ticker, "BONOS", currency) for ticker, currency in (
        ("TXMJ0", "ARS"), ("TXJ0C", "USD_CCL"), ("TXJ0D", "USD_MEP"))]
    for key in targets:
        record(catalog, key, cajaValoresCode=9415, isin="AR0268283071")
    existing = candidate("ALAB")
    record(catalog, existing, cajaValoresCode=8713)
    earlier = policy._explicit_sector_map(catalog, at="2026-12-13T23:08:10Z")
    current = policy._explicit_sector_map(catalog, at="2026-12-13T23:08:11Z")
    assert policy._candidate_mapping(earlier, existing) == policy._candidate_mapping(current, existing)
    for key in targets:
        assert policy._candidate_mapping(earlier, key) is None
        row = policy._candidate_mapping(current, key)
        assert row["sector"] == "SOBERANO_ARGENTINA" and row["issuer_cuit"] == "30546676117"
        assert row["effective_at"] == "2026-12-13T20:08:11-03:00"
        assert row["reference_identity"] == ("TXMJ0", "BONOS", "BYMA", "ARS")
        assert row["source_identity"] == (key["symbol"], "BONOS", "BYMA", key["currency"], "A-24HS")
    from rc6_sector_coverage import _contract_block
    for key in targets:
        exact = policy._candidate_mapping(current, key)["source_identity"]
        reason, _ = _contract_block(exact, {}, None, {}, None, None)
        assert reason == ("FI_MODEL_REFERENCE_UNAVAILABLE" if key["currency"] == "ARS"
                          else "FI_SHADOW_NATIVE_QUOTE_ONLY")


def test_new_sector_requires_identity_and_cannot_relabel_a_closed_fund(catalog):
    bond = candidate("TXMJ0", "BONOS")
    fund = candidate("REIT", "ACCIONES")
    record(catalog, bond)
    record(catalog, fund, cajaValoresCode=28968, isin="AR0381934139")
    mapping = active_map(catalog)
    assert policy._candidate_mapping(mapping, bond) is None
    assert policy._candidate_mapping(mapping, fund) is None
    wrong = candidate("TXJ0C", "BONOS", "USD_CCL")
    record(catalog, wrong, cajaValoresCode=9414, isin="AR0268283071")
    assert policy.sector_reason(active_map(catalog), wrong) == "SECTOR_IDENTITY_CONFLICT"


def test_observations_stop_at_the_decision_even_with_late_receipt_or_same_millisecond(catalog):
    catalog.execute("""CREATE TABLE market_snapshots(
        id INTEGER PRIMARY KEY, symbol, currency, last, last_kind, trade_at, observed_at)""")
    before = "2026-12-11T13:00:00-03:00"
    cutoff = "2026-12-11T17:00:00Z"
    after = "2026-12-11T14:00:00.000001-03:00"
    catalog.executemany("""INSERT INTO market_snapshots(symbol,currency,last,last_kind,trade_at,observed_at)
        VALUES(?,'ARS',?,'TRADE',?,?)""", [
        ("GGAL", 100, before, before), ("GGAL", 99, cutoff, cutoff),
        ("GGAL", 110, after, after), ("LATE", 100, before, after),
        ("FUTURE", 100, after, cutoff), ("NEXT", 100, NOW, NOW)])
    catalog.executemany("""INSERT INTO paper_positions(status,paper_id,currency,net_pnl,closed_at)
        VALUES('CLOSED',?,'ARS',?,?)""", [(1, 1, cutoff), (2, 3, after), (3, 10, NOW)])
    store = SimpleNamespace(connect=lambda: catalog)
    result = policy.collect(store, at=cutoff)
    assert result["expectancy_samples"][0]["net_total"] == "1.0000"
    assert result["breadth"]["symbols"] == result["breadth"]["falling"] == 1
    later = policy.collect(store, at=after)
    assert later["expectancy_samples"][0]["net_total"] == "4.0000"
    assert later["breadth"]["rising"] == 1

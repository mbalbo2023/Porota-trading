"""Compare the rotating EOD key projection to the uncached scanner path."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bu_instrument_catalog as catalog
from bv_paper_runtime import iol_reference_inventory
from rc6_iol_eod_catalog import Catalog, _Reader, _inventory


NOW = datetime.fromisoformat("2026-12-15T22:40:00-03:00")
DEBT = ("TESTON", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")


def _add(db, key, metadata=None):
    raw = {"ticker": key[0], "type": key[1], "market": key[2], "currency": key[3],
           "_discovery_source": "PPI_PRIMARY"}
    if key[1] not in {"ACCIONES", "CEDEARS"}:
        raw["financial_contract_v17"] = {
            "currency": key[3], "market": key[2], "settlement": key[4],
            "quantity_step": "1", "minimum_quantity": "1", "cash_multiplier": ".01",
            "metadata_source": "PPI"}
        if key[1] == "OPCIONES":
            raw["financial_contract_v17"].update(
                cash_multiplier="100", expires_at="2026-12-18T15:30:00-03:00",
                underlying="GGAL", strike="543.00", option_right="CALL")
            raw["description"] = "Opción compra GGAL AR$ 543 Vto. 18/12/2026"
    capability = "READY_PAPER_OPTION_LONG" if key[1] == "OPCIONES" else "READY_PAPER_SPOT"
    db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (*key, "REQUEST_CANDIDATE", "", NOW.isoformat(), "TEST", "AVAILABLE",
                capability, json.dumps(raw if metadata is None else metadata)))
    db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)",
               (*key, 0, "AVAILABLE", "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED", NOW.isoformat()))


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "_EOD_VERIFIED_ROWS", frozenset())
    path = tmp_path / "inventory.sqlite"
    catalog.init_schema(SimpleNamespace(connect=lambda: sqlite3.connect(path)))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE candidate_identity_v2(
            ticker, instrument_type, market, currency, settlement, can_simulate, status, detail,
            checked_at, PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        _add(db, DEBT)
    return path


def _mixed_catalog(db, divisor=1):
    # Compact CI cohort. A divisor of one generates the 10,496 synthetic
    # instruments used for the off-host comparison with the #302 code.
    sizes = {"BONOS": 2670, "ACCIONES": 154, "CEDEARS": 1350,
             "OBLIGACIONES": 4112, "LETRAS": 42, "OPCIONES": 2168}
    keys = set()
    for family, count in sizes.items():
        for i in range(max(1, count // divisor)):
            symbol = f"R{len(keys):05}"
            option = family == "OPCIONES"
            term = "INMEDIATA" if option else "A-24HS"
            currency = "ARS" if option else ("ARS", "ARS", "USD_CCL", "USD_MEP")[i % 4]
            key = (symbol, family, "BYMA", currency, term)
            _add(db, key)
            keys.add(key)
            if option:
                alias = (symbol, family, "UNKNOWN", "UNKNOWN", term)
                status = "OBSERVED_SHADOW"
                raw = dict(ticker=symbol, instrument_type=family, market="UNKNOWN", settlement=term,
                           option_chain_evidence=dict(option_type="C", strike_price="543.00",
                                                      underlying="GGAL", expires_at="2026-12-18T15:30:00-03:00"),
                           identity_evidence={"settlement_explicit": True}, _discovery_source="IOL_COMPLEMENTARY")
            elif currency != "ARS":
                alias = (symbol, family, "BYMA", "USD", term)
                status, raw = "AVAILABLE", {}
            else:
                continue
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (*alias, "IOL_COMPLEMENTARY", "", NOW.isoformat(), "TEST", status, "NONE", json.dumps(raw)))
    return keys


def compare(path, at=NOW):
    routes, causes, extra = Counter(), Counter(), set()
    scan, refs, _ = iol_reference_inventory(_Reader(path), now=at, routes=routes,
                                            identity_counts=causes, daily_only=extra)
    actual_routes, actual_causes = Counter(), Counter()
    observed = _inventory(path, at, False, actual_routes, actual_causes)
    assert observed == (scan, refs | extra)
    assert (actual_routes, actual_causes) == (routes, causes)
    return scan


def test_mixed_catalog_keeps_daily_aliases_and_rechecks_clocks(database):
    with closing(sqlite3.connect(database)) as db, db:
        primary = _mixed_catalog(db, divisor=100)
    assert primary <= compare(database)
    assert primary <= compare(database)
    _, references = _inventory(database, NOW, False, Counter(), identities := Counter())
    assert primary <= references
    assert not any(key[3] == "USD" for key in references)
    assert identities["PPI_OPTION_SERIES_ALIAS"] == 21
    assert identities["GENERIC_USD_ALIAS"] > 0
    # Identical bytes can age out as alias evidence. They must be read
    # and checked again even when the scanner projection is fully warm.
    later = NOW + timedelta(seconds=catalog.PAPER_PPI_IDENTITY_LKG_SECONDS + 1)
    assert primary <= compare(database, later)
    _inventory(database, later, False, Counter(), expired := Counter())
    assert expired["PPI_OPTION_SERIES_ALIAS"] == 0
    assert expired["UNKNOWN_MARKET_CURRENCY"] == 21


def test_unchanged_eod_avoids_reparsing_contracts_without_caching_scanner_data(database, monkeypatch):
    original, calls = catalog.contract_for, []

    def counted(row):
        calls.append(row["ticker"])
        return original(row)

    monkeypatch.setattr(catalog, "contract_for", counted)
    assert DEBT in compare(database)
    assert calls == ["TESTON", "TESTON"]
    assert DEBT in compare(database)
    assert calls == ["TESTON"] * 3  # Only the ordinary scanner parsed again.
    assert all(type(value) is bytes and len(value) == 32 for value in catalog._EOD_VERIFIED_ROWS)
    projected = catalog.iol_spot_catalog(_Reader(database), now=NOW, include_contracts=True)
    assert projected[DEBT]["raw"]["financial_contract_v17"]["quantity_step"] == "1"
    assert calls == ["TESTON"] * 4


@pytest.mark.parametrize("change", ["currency", "metadata", "ledger", "source", "time", "retry", "pause"])
def test_later_veto_cannot_reuse_the_previous_projection(database, change):
    assert DEBT in compare(database)
    with closing(sqlite3.connect(database)) as db, db:
        if change == "currency":
            _add(db, (*DEBT[:3], "USD_CCL", DEBT[4]))
        elif change == "metadata":
            db.execute("""UPDATE financial_instrument_catalog SET
                metadata_json=json_set(metadata_json,'$.financial_contract_v17.quantity_step','2')""")
        elif change == "source":
            db.execute("UPDATE financial_instrument_catalog SET settlement_source='PPI_FIELD'")
        elif change == "ledger":
            db.execute("UPDATE candidate_identity_v2 SET detail='UNRESOLVED_PRIMARY'")
        elif change == "time":
            db.execute("UPDATE financial_instrument_catalog SET last_seen_at=?",
                       ((NOW + timedelta(microseconds=1)).isoformat(),))
        elif change == "pause":
            db.execute("UPDATE candidate_identity_v2 SET status='PAUSED_EXPLICIT'")
        else:
            db.execute("""CREATE TABLE complementary_contract_retry(
                    ticker,instrument_type,market,currency,settlement,reason)""")
            db.execute("INSERT INTO complementary_contract_retry VALUES(?,?,?,?,?,?)", (*DEBT, "AMBIGUOUS"))
    assert DEBT not in compare(database)


def test_reference_hint_cannot_resolve_the_daily_merv_conflict_or_become_a_stock(database):
    stock = ("MERV", "ACCIONES", "BYMA", "ARS", "A-24HS")
    fund = ("MERV", "ETFS", "BYMA", "ARS", "INMEDIATA")
    before_listing = NOW.replace(month=11, day=3)
    with closing(sqlite3.connect(database)) as db, db:
        _add(db, stock)
        db.execute("UPDATE financial_instrument_catalog SET last_seen_at=? WHERE ticker='MERV'",
                   (before_listing.isoformat(),))
    assert stock in compare(database, before_listing)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (*fund, "BYMA_PUBLIC_COMPLEMENTARY", "", NOW.isoformat(), "TEST",
                    "OBSERVED_SHADOW", "IOL_ETF_EXECUTION_TARIFF_UNVERIFIED", "{}"))
    current = compare(database)
    assert stock not in current and fund in current and (*fund[:4], "A-24HS") in current
    result = Catalog(database, NOW, {}, {}, 16)
    assert result.state == "OBSERVED" and "MERV|BCBA" not in result.series
    assert result.ambiguity_counts == {"AMBIGUOUS_FAMILY": 1}

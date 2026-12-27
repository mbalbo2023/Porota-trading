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
    monkeypatch.setattr(catalog, "_SCANNER_VERIFIED_ROWS", frozenset(), raising=False)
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
    assert DEBT in _scanner_plan(database)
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
    assert DEBT not in _scanner_plan(database)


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


def _scanner_plan(database, now=NOW):
    return catalog.iol_spot_catalog(_Reader(database), now=now, include_contracts=True,
                                    scanner_plan=True)


def test_scanner_plan_matches_full_read_and_pins_only_this_cycle(database, monkeypatch):
    from bf_production_paper_observer import _iol_option_dependencies
    from rc6_dynamic_universe.common import digest
    from rc6_dynamic_universe.iol_dispatch import FAMILY_ERROR, family_rechecks, trace_plan

    with closing(sqlite3.connect(database)) as db, db:
        _mixed_catalog(db, 100)
        parent = ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
        _add(db, parent)
    full = catalog.iol_spot_catalog(_Reader(database), now=NOW, include_contracts=True)
    first = _scanner_plan(database)
    assert list(first) == list(full) and dict(first) == full and DEBT in first
    assert all(type(x) is bytes and len(x) == 32 for x in catalog._SCANNER_VERIFIED_ROWS)
    assert catalog._EOD_VERIFIED_ROWS == frozenset()
    assert len(catalog._SCANNER_VERIFIED_ROWS) <= 16384

    original = catalog.contract_for
    calls = []
    def counted(record):
        calls.append(record["ticker"])
        return original(record)
    monkeypatch.setattr(catalog, "contract_for", counted)
    warm = _scanner_plan(database)
    exact = {(k[0], k[1], k[4]): k for k in full}
    options = {k: 1 for k in full if k[1] == "OPCIONES"}
    deps = _iol_option_dependencies(warm, exact, options)
    assert deps and deps == _iol_option_dependencies(full, exact, options)
    assert dict(warm) == full and calls == []

    plan = {"read_scopes": [{"identity": DEBT}]}
    trace_plan(plan, warm, {}, exact, [], {}, generation="session", at=NOW.isoformat())
    expected = digest(full[DEBT])
    assert plan["read_scopes"][0]["catalog_digest"] == expected
    row = dict(identity=DEBT, at=NOW.isoformat(), reason=FAMILY_ERROR, generation="session",
               catalog_digest=expected)
    def pending(view):
        return family_rechecks({"iol_family_rechecks": [row]}, view, set(), at=NOW.isoformat(),
                               generation="session", ttl=120)
    assert pending(warm) == {DEBT: row}
    # Even fields outside contract validation must come from this cycle.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE financial_instrument_catalog SET last_seen_at=? WHERE ticker=?",
                   ((NOW - timedelta(seconds=1)).isoformat(), DEBT[0]))
    current = _scanner_plan(database)
    assert current[DEBT]["last_seen_at"] != warm[DEBT]["last_seen_at"]
    assert pending(current) == {} and pending(warm) == {DEBT: row}
    assert calls == []
    # A full admission checks the new input again, irrespective of the plan.
    record = catalog.iol_spot_catalog(_Reader(database), now=NOW, identity=DEBT, include_contracts=True)
    assert record[DEBT] == current[DEBT] and calls == [DEBT[0]]


def test_scanner_plan_never_mixes_eod_or_exact_lookup(database):
    for kwargs in (dict(eod_keys_only=True, include_contracts=True),
                   dict(identity=DEBT, include_contracts=True), dict(include_contracts=False)):
        with pytest.raises(ValueError):
            catalog.iol_spot_catalog(_Reader(database), now=NOW, scanner_plan=True, **kwargs)

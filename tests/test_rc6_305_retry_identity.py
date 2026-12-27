"""An exact recheck must observe the same retry veto as bulk discovery."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as scanner
import bu_instrument_catalog as catalog
import rc6_paper_admission_gate as admission
from be_paper_engine import PaperStore
from rc6_iol_market_gateway import IOLGatewayMarketReader
from rc6_iol_trade_stream import last_trade
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register
from tests.fixtures.rc6_paper_admission_fixtures import ReplayClock, _preopen


STAMP = AT.isoformat()
REQUEST = (GGAL[0], GGAL[1], GGAL[-1])
RETRY = """INSERT INTO complementary_contract_retry VALUES(
    ?,?,?,?,?,'IOL_COMPLEMENTARY',NULL,'PENDING_SPECIAL',?,?,1)"""
AMBIGUOUS = "COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches=2"


@pytest.fixture
def store(tmp_path):
    db = PaperStore(tmp_path / "paper.db")
    scanner._support_schema(db)
    return db


def seed(store, key=GGAL, *, attested=True):
    raw = dict(ticker=key[0], type=key[1], market=key[2], currency=key[3])
    if attested:
        raw["settlement"] = key[4]
    with store.connect() as db:
        catalog.persist(db, catalog.normalize_record(raw, key[4], STAMP, "PPI_FIXTURE"))
        catalog.sync_candidate_universe(db, STAMP)


def scan(store, key=None):
    return catalog.iol_spot_catalog(store, now=AT, include_contracts=True, identity=key)


@pytest.mark.parametrize("key,reason,veto", [
    (GGAL, AMBIGUOUS, True),
    ((" gGaL ", *GGAL[1:]), AMBIGUOUS, True),
    (("GGAL", "\u2003acciones\u00a0", *GGAL[2:]), AMBIGUOUS, True),
    (("GGal", "ACCIONES", " byma ", "ars", "a-24hs"), "ambıg", True),
    (("GGAL\t", *GGAL[1:]), AMBIGUOUS, True),
    (("GGAL", "CEDEARS", *GGAL[2:]), AMBIGUOUS, False),
    (("GGAL", "ACCIONES", "A3", *GGAL[3:]), AMBIGUOUS, False),
    ((*GGAL[:3], "USD_MEP", GGAL[-1]), AMBIGUOUS, False),
    ((*GGAL[:-1], "INMEDIATA"), AMBIGUOUS, False),
    (("GGALD", *GGAL[1:]), AMBIGUOUS, False),
    (GGAL, "NEEDS_CONTRACT", False),
])
def test_exact_catalog_and_partial_refresh_respect_the_same_five_fields(store, key, reason, veto):
    seed(store)
    with store.connect() as db:
        db.execute(RETRY, (*key, reason, STAMP))

    # A previously projected candidate can predate the current veto.
    assert (GGAL in scan(store)) is not veto
    assert scan(store, GGAL).get(GGAL) == scan(store).get(GGAL)
    with store.connect() as db:
        query = "SELECT can_simulate,detail FROM candidate_identity_v2"
        catalog.sync_candidate_universe(db, STAMP, only_instrument=GGAL[:2])
        partial = tuple(db.execute(query).fetchone())
        catalog.sync_candidate_universe(db, STAMP)
        assert partial == tuple(db.execute(query).fetchone())
        assert partial == ((0, "RETRY_IDENTITY_AMBIGUOUS") if veto else (1, "READY_PAPER_SPOT"))


def test_retry_unicode_and_non_native_symbols_match_python_scope(store):
    cases = ["\u2003GgAl", "ggal\u3000", "GgAℓ", "ABﬃ", "ABß", "ABıC", "A_1.A-b",
             "líder", "DLR/NOV26", "a"*41, "A", "a", "1", "12"]
    with store.connect() as db:
        db.executemany(RETRY, ((ticker, *GGAL[1:], AMBIGUOUS, STAMP) for ticker in cases))
        all_keys = catalog._candidate_retry_ambiguities(db)
        assert all_keys == {(name.strip().upper(), *GGAL[1:]) for name in cases}
        for key in all_keys:
            assert catalog._candidate_retry_ambiguities(db, key[:2]) == {key}


@pytest.mark.parametrize("family", ["ETFS", " etfs "])
def test_merv_retry_cannot_release_unattested_stock_alias_or_veto_sibling_term(store, family):
    stock = ("MERV", *GGAL[1:])
    etf = ("MERV", "ETFS", *GGAL[2:])
    other = (*etf[:-1], "INMEDIATA")
    seed(store, stock, attested=False)
    assert etf in scan(store) and stock not in scan(store)
    with store.connect() as db:
        db.execute(RETRY, (etf[0], family, *etf[2:], AMBIGUOUS, STAMP))
    bulk = scan(store)
    for key in (stock, etf, other):
        assert (key in bulk) == (key == other)
        assert scan(store, key).get(key) == bulk.get(key)


def test_scanner_preserves_open_position_book_and_rechecks_previously_eligible_quote(
        store, tmp_path, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(ReplayClock, "value", AT)
    monkeypatch.setattr(admission, "datetime", ReplayClock)
    monkeypatch.setattr(scanner, "now_iso", lambda: STAMP)
    _preopen(tmp_path, monkeypatch, iol=True)
    seed(store)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, http, advance):
        register(client, "scanner")
        event = {"type": "T", "code": 200, "msg": {"S": "GGAL", "M": "BCBA", "T": http.term,
                 "P": http.price, "X": 100, "D": (AT - timedelta(seconds=3)).isoformat()}}
        wire, tick = last_trade(event, AT - timedelta(seconds=2))
        server.trade_stream = SimpleNamespace(want=lambda key: None, state="SUBSCRIBED",
                                              observation=lambda key: (tick, "") if key == wire else (None, ""))
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: AT)
        prior = scanner._read_scanner_quote(reader, store, *REQUEST, identity=GGAL, priority="HOT", persist_iol=True)
        assert admission.paper_admission_guard(prior, store) == (True, "")
        with store.connect() as db:
            db.execute("""INSERT INTO paper_positions(
                paper_id,source,strategy_version,symbol,asset_class,settlement,status,quantity,entry_price,
                entry_cost,stop_price,target_price,opened_at,features_json,currency,market,currency_source)
                VALUES ('PAPER-test','PRODUCTION_PAPER','fixture',?,?,?,'OPEN','1','100','1','90','110',
                        ?,'{}','ARS','BYMA','PPI_FIELD')""", (*REQUEST, STAMP))
            db.execute(RETRY, (" gGaL ", *GGAL[1:], AMBIGUOUS, STAMP))
            assert db.execute("SELECT can_simulate FROM candidate_identity_v2").fetchone()[0] == 1

        requests, _, _, _, plan = scanner._cycle_plan(store, iol=True)
        assert REQUEST in requests and not any(tuple(row["identity"]) == GGAL for row in plan["read_scopes"])
        advance(60)
        current = scanner._read_scanner_quote(reader, store, *REQUEST, identity=GGAL,
                                               priority="OPENED_CRITICAL", persist_iol=True)
        assert current.book_at and current.bid > 0 and current.ask > 0
        assert store.latest_quote(store.open_position("GGAL")) == current
        assert current.opening_block_reason == catalog.quote_terms(None)["opening_block_reason"]
        assert admission.paper_admission_guard(prior, store) == (False, current.opening_block_reason)
        assert admission.paper_admission_guard(current, store) == (False, current.opening_block_reason)
        with store.connect() as db:
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_exact_lookup_does_not_walk_the_family_or_retry_ledger(store):
    seed(store)
    steps = 0

    def progress():
        nonlocal steps
        steps += 100
        return 0

    def connect():
        db = store.connect()
        db.execute("PRAGMA query_only=ON")
        db.set_progress_handler(progress, 100)
        return db

    assert GGAL in scan(SimpleNamespace(connect=connect), GGAL)
    cold_baseline = steps
    steps = 0

    with store.connect() as db:
        db.executemany(RETRY, ((f"GGAL{i:04}", *GGAL[1:],
                                AMBIGUOUS if i < 2205 else "NEEDS_CONTRACT", STAMP) for i in range(4472)))
        db.executemany("""INSERT INTO financial_instrument_catalog
            SELECT ?,instrument_type,market,currency,settlement,settlement_source,description,
            last_seen_at,run_id,status,capability,metadata_json FROM financial_instrument_catalog
            WHERE ticker='GGAL'""", ((f"G{i:04}",) for i in range(1500)))

    assert GGAL in scan(SimpleNamespace(connect=connect), GGAL)
    # Compare fresh connections to the same schema. Opening sqlite_master alone
    # can cost over 100k VM instructions with the complete PAPER schema.
    # The extra rows must not add even one instruction per unrelated retry.
    assert cold_baseline > 0
    assert steps - cold_baseline < 4472


def test_recheck_shared_observation_time_once_per_call_without_reusing_a_verdict(store, monkeypatch):
    seed(store)
    seed(store, ("YPFD", *GGAL[1:]))
    original = catalog._candidate_timestamp_is_fresh
    visits = []

    def trace(*args, **kwargs):
        visits.append(args[:2])
        return original(*args, **kwargs)

    monkeypatch.setattr(catalog, "_candidate_timestamp_is_fresh", trace)
    assert GGAL in scan(store)
    assert len(visits) == 1
    earlier = AT - timedelta(microseconds=1)
    assert GGAL not in catalog.iol_spot_catalog(store, now=earlier, include_contracts=True)
    assert len(visits) == 2 and visits[0][1] != visits[1][1]

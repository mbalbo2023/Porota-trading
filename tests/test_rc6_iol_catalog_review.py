"""Passive reference rotation through the real Gateway, SQLite and scanner scope."""
from datetime import timedelta
from decimal import Decimal
import json

import pytest

import bu_instrument_catalog as catalog
import cp_contract_evidence_v2_hf6 as v2
import rc6_iol_catalog_review as active_review
from tests.fixtures import legacy_catalog_review_replay as review


@pytest.fixture(autouse=True)
def historical_review_evaluator(monkeypatch):
    """Archive replay only: preserve exact prior paired-proof expectations.

    The production IOL evaluator is independently covered by the native
    economics suite and never grants this old diagnostic observation scope.
    """
    monkeypatch.setattr(active_review, "reviewed_candidates",
        lambda connection, store, now, identity, **_kwargs: review.reviewed_candidates(connection, store, now, identity))
    monkeypatch.setattr(active_review, "collect_review", lambda *args, **kwargs: review.collect_review(*args, **kwargs))
from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from bv_paper_runtime import _iol_gateway_scopes
from rc6_iol_market_gateway import IOLGatewayReferenceClient
from tests.test_rc6_iol_migration_offhost import AT, open_fixture_iol_gateway

CCL = ("AERDC", "OBLIGACIONES", "BYMA", "USD_CCL", "A-24HS")
MEP = ("AERDD", "OBLIGACIONES", "BYMA", "USD_MEP", "A-24HS")
LINKS = {"ars": "AERDO", "dollar": "AERDD", "cable": "AERDC"}
OLD = (AT - timedelta(days=16)).isoformat()


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    store = PaperStore(str(tmp_path / "paper.db"))
    _support_schema(store)
    v2.init_schema(store)
    return store


def seed(store, key=CCL, *, basis=100, change=False, alias=False, **overrides):
    raw = {"ticker": key[0], "type": key[1], "market": key[2], "currency": key[3],
           "nominalInPrice": basis, "isin": "AR0123456789"}
    if change:
        raw["_contract_bridge"] = {"status": "BLOCKED", "gaps": ["CHANGE_REVIEW_REQUIRED"]}
    record = catalog.normalize_record({**raw, **overrides}, key[4], OLD, "PPI_ORIGINAL")
    with store.connect() as db:
        catalog.persist(db, record)
        if alias:
            catalog.persist(db, {**record, "instrument_type": "ON", "status": "STALE"})
            for family in ("OBLIGACIONES", "ON"):
                db.execute("INSERT INTO complementary_contract_retry VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (key[0], family, *key[2:], "CONTRACT_EVIDENCE_V2", OLD, "PENDING_SPECIAL",
                     "COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches=2", OLD, 1))
        catalog.sync_candidate_universe(db, AT.isoformat())


def transition(store, key=CCL, *, extra=False, incomplete=False):
    for basis in (1, 100):
        ppi = {"market": key[2], "currency": key[3], "settlement": key[4],
               "ppi_nominal_in_price": basis, "price_quote_unit": basis}
        if extra and basis == 100:
            ppi["maturity"] = "2030-12-30"
        rule = {"paper_quantity_min": "1", "paper_quantity_step": "1",
                "paper_cash_multiplier": str(Decimal(1) / basis)}
        for source, body in ((review.PPI, ppi), (review.RULE, rule)):
            if incomplete and basis == 100 and source == review.RULE:
                continue
            v2.record_snapshot(store, family=key[1], ticker=key[0], market=key[2],
                currency=key[3], settlement=key[4], source_class=source, source_ref=review.SOURCES[source],
                evidence=body, observed_at=OLD)


def scan(store, identity=None, now=AT):
    return catalog.iol_spot_catalog(store, now=now, identity=identity, include_contracts=True)


def collect(store, tmp_path, tmp_path_factory, key=CCL, **fields):
    roles, opened, refs, verified_t1 = _iol_gateway_scopes(store, now=AT)
    assert key in refs and key not in roles["scanner"]
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, collector_slots=3) as gateway:
        server, local, transport, _ = gateway
        server.refresh_scope(roles, opened=opened, reference_allowed=refs, verified_t1=verified_t1)
        transport.currency = "USD"
        transport.overrides[key[0]] = {"related_symbols": LINKS, "default_settlement_term": "T1",
                                       "units_per_lot": 100, **fields}
        client = IOLGatewayReferenceClient(store.path, consumer="collector")
        client._request = local._request
        assert review.collect_review(client, db_path=store.path, root=tmp_path, now=AT)
        assert transport.calls == ["token", key[0]]
        assert not review.collect_review(client, db_path=store.path, root=tmp_path, now=AT)
        assert transport.calls == ["token", key[0]]
    return review._load(tmp_path)["|".join(key)]


@pytest.mark.parametrize("key,basis,alias", [(CCL, 100, False), (MEP, 1, False), (MEP, 100, True)])
def test_excluded_identity_reaches_scanner_without_fabricating_ppi(runtime, tmp_path, tmp_path_factory, key, basis, alias):
    seed(runtime, key, basis=basis, alias=alias)
    row = collect(runtime, tmp_path, tmp_path_factory, key, units_per_lot=basis)
    assert row["reason"] == "RECHECK_NATIVE_BOOK"
    record = scan(runtime, key)[key]
    assert record == scan(runtime)[key]
    assert key in _iol_gateway_scopes(runtime, now=AT)[0]["scanner"]
    assert record["iol_contract_review"]["legacy_alias"] == alias
    terms = catalog.quote_terms(record, now=AT, iol_live_settlement=True)
    assert not terms["opening_block_reason"]
    assert terms["contract"].cash_multiplier * basis == 1
    assert terms["contract"].minimum_quantity == terms["contract"].quantity_step == 1
    assert catalog.quote_terms(record, now=AT)["opening_block_reason"]
    with runtime.connect() as db:
        rows = db.execute("""SELECT f.status,f.last_seen_at,f.capability,p.can_simulate
              FROM financial_instrument_catalog f JOIN candidate_identity_v2 p
              USING(ticker,instrument_type,market,currency,settlement)""").fetchall()
        assert len(rows) == 1 + alias
        assert all(tuple(r[1:]) == (OLD, review.MISSING, 0) for r in rows)
        assert db.execute("SELECT COUNT(*) FROM contract_evidence_v2_snapshots").fetchone()[0] == 0
    assert key not in scan(runtime, key, AT + timedelta(days=1))
    assert key not in scan(runtime, key, AT - timedelta(seconds=1))
    with runtime.connect() as db:
        db.execute("UPDATE candidate_identity_v2 SET detail='MANUAL_HOLD'")
    assert key not in scan(runtime)


@pytest.mark.parametrize("case,reason", [
    ("incomplete", "NOMINAL_V2_CHANGE_PAIR_REQUIRED"), ("other", "NOMINAL_V2_OTHER_CHANGE"),
    ("paired", "RECHECK_NATIVE_BOOK")])
def test_only_exact_paired_v2_delta(runtime, tmp_path, tmp_path_factory, case, reason):
    seed(runtime, change=True)
    transition(runtime, extra=case == "other", incomplete=case == "incomplete")
    row = collect(runtime, tmp_path, tmp_path_factory)
    assert row["reason"] == reason
    assert (CCL in scan(runtime, CCL)) == (case == "paired")
    if case == "paired":
        assert set(row["change_hashes"]) == {review.RULE, review.PPI}
        with runtime.connect() as db:
            assert db.execute("""SELECT count(*) FROM contract_evidence_v2_changes
                  WHERE status='CHANGED_REVIEW_REQUIRED'""").fetchone()[0] == 2
            db.execute("UPDATE contract_evidence_v2_current SET evidence_hash='bad'")
        assert CCL not in scan(runtime)


@pytest.mark.parametrize("fields,expected", [
    ({"units_per_lot": 1}, "PPI_IOL_QUOTE_BASIS_CONFLICT"),
    ({"units_per_lot": None}, "NOMINAL_BASIS_UNVERIFIED"),
    ({"default_settlement_term": "T0"}, "IOL_CATALOG_TERM_UNVERIFIED"),
    ({"currency": "ARS"}, "IOL_ASSET_CURRENCY_UNVERIFIED"),
    ({"trading_info": {"minimum_quantity": 10}}, "IOL_QUANTITY_GRID_CONFLICT"),
    ({"related_symbols": {**LINKS, "dollar": "AERDC"}}, "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED")])
def test_provider_mismatch_never_promotes(runtime, tmp_path, tmp_path_factory, fields, expected):
    seed(runtime)
    assert collect(runtime, tmp_path, tmp_path_factory, **fields)["reason"] == expected
    assert CCL not in scan(runtime)


@pytest.mark.parametrize("case,reason", [("stale", "PPI_CATALOG_NOT_AVAILABLE"),
    ("alias", "PPI_LEGACY_ON_ALIAS_UNVERIFIED"), ("conflict", "PPI_WIRE_IDENTITY_AMBIGUOUS")])
def test_cold_discovery_does_not_resurrect_stale_or_ambiguous_keys(runtime, tmp_path, tmp_path_factory, case, reason):
    seed(runtime, alias=case == "alias")
    with runtime.connect() as db:
        if case == "stale":
            db.execute("UPDATE financial_instrument_catalog SET status='STALE'")
        if case == "alias":
            db.execute("""UPDATE financial_instrument_catalog SET metadata_json=json_remove(metadata_json,'$.isin')
                          WHERE instrument_type='ON'""")
        if case == "conflict":
            db.execute("""INSERT INTO financial_instrument_catalog SELECT ticker,instrument_type,market,'ARS',
                settlement,settlement_source,description,last_seen_at,run_id,status,capability,metadata_json
                FROM financial_instrument_catalog""")
    assert collect(runtime, tmp_path, tmp_path_factory)["reason"] == reason
    assert CCL not in scan(runtime)


@pytest.mark.parametrize("units,error", [(100, None), (None, "IOL_REVIEW_LIVE_BASIS_UNVERIFIED"),
                                          (1, "FI_MODEL_LOT_MISMATCH")])
def test_native_recheck_never_uses_the_passive_asset_as_live_evidence(
        runtime, tmp_path, tmp_path_factory, monkeypatch, units, error):
    import bf_production_paper_observer as observer
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import register

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    seed(runtime)
    collect(runtime, tmp_path, tmp_path_factory)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, CCL) as (_, client, transport, advance):
        register(client, "scanner")
        transport.currency = "USD"
        transport.overrides[CCL[0]] = {"related_symbols": LINKS, "default_settlement_term": "T1",
                                       "units_per_lot": units}
        transport.overrides["depth"] = {"currency": "USD"}
        transport.now += timedelta(seconds=5)
        monkeypatch.setattr(observer, "now_iso", lambda: transport.now.isoformat())
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now,
                                        trade_clock=lambda quote: quote["last_updated"])

        def read():
            return observer._read_scanner_quote(reader, runtime, CCL[0], CCL[1], CCL[4],
                                                identity=CCL, priority="HOT", persist_iol=True)

        if error:
            with pytest.raises((ValueError, review.IOLRestError), match=error):
                read()
            assert CCL not in scan(runtime, CCL, transport.now)
        else:
            quote = read()
            assert quote.contract.cash_multiplier == Decimal("0.01")
            assert quote.iol_native_rest_book["asset"]["units_per_lot"] == 100
        assert transport.calls == [CCL[0], "quote", "depth"]  # Reused bearer.
        with runtime.connect() as db:
            assert not db.execute("SELECT 1 FROM paper_fills").fetchone()


@pytest.mark.parametrize("family_first,cash_priority,background,used", [
    (False, False, 1, True), (False, True, 1, False), (True, False, 1, False), (False, False, 0, False)])
def test_installed_rotation_preserves_exit_cash_and_batch_limit(
        tmp_path, monkeypatch, family_first, cash_priority, background, used):
    from scripts import rc6_iol_observation_collect as collector
    from types import SimpleNamespace

    keys = ["HOT"] + [f"X{i}" for i in range(11)]
    state = {"family_first": family_first, "background_count": background}
    client = SimpleNamespace(calls_total=0, calls_oauth=0, owner_status=lambda: None)
    calls = []
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_SCOPE", "AUDIT_ALL")
    monkeypatch.setattr(collector, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(collector, "IOLGatewayReferenceClient", lambda *a, **k: client)
    monkeypatch.setattr(collector, "_evidence_universe_with_source", lambda: (keys, "ALL_AUDITABLE_CATALOG"))
    monkeypatch.setattr(collector, "_rotation", lambda *a: (keys, 0, state))
    monkeypatch.setattr(collector, "_collect_family_references", lambda *a, **k: calls.append("family") or "UPDATED")
    monkeypatch.setattr(collector.family_reference, "cash_reference_priority", lambda **k: cash_priority)
    monkeypatch.setattr(collector, "run_batch", lambda batch, *a, **k: calls.extend(batch))
    monkeypatch.setattr(collector, "_publish_progress", lambda *a: {})
    monkeypatch.setattr(review, "collect_review", lambda *a, **k: calls.append("catalog") or True)
    # Old observability files are evidence, not current inputs or outputs.
    previous = tmp_path / "primary_last.json"
    previous.write_bytes(b"historical input")
    obsolete = tmp_path / "rc6_consolidated_ppi_iol_latest.json"
    obsolete.write_bytes(b"historical output")
    monkeypatch.setenv("POROTA_PRIMARY_LAST_CACHE_PATH", str(previous))
    assert collector.main(AT) == 0
    assert previous.read_bytes() == b"historical input"
    assert obsolete.read_bytes() == b"historical output"
    assert ("catalog" in calls) == used
    assert len(calls) == collector.BATCH_SIZE + 1  # One family turn, same spot budget.
    assert calls.index("HOT") < calls.index("X0")
    assert (calls[0] == "family") == (cash_priority or family_first)
    cycle = json.loads((tmp_path / "iol_observation_rotation.json").read_text())
    assert cycle["background_count"] == background - used
    assert (keys[-1] in cycle["seen"]) != used


def test_bad_transport_symbol_and_closed_session_spend_zero_slots(runtime, tmp_path):
    seed(runtime, ("BAD C", *CCL[1:]))
    assert not review.collect_review(None, db_path=runtime.path, root=tmp_path, now=AT)
    assert next(iter(review._load(tmp_path).values()))["reason"] == "IOL_SYMBOL_NOT_ROUTABLE"
    seed(runtime)
    assert not review.collect_review(None, db_path=runtime.path, root=tmp_path, now=AT.replace(hour=22))
    assert CCL not in scan(runtime)


def test_modified_passive_receipt_revokes_only_its_own_key(runtime, tmp_path, tmp_path_factory):
    seed(runtime)
    collect(runtime, tmp_path, tmp_path_factory)
    path = tmp_path / review.FILE
    doc = json.loads(path.read_text())
    assert CCL in scan(runtime)
    doc["reviews"]["|".join(CCL)]["receipt"]["payload"]["description"] = "tampered"
    path.write_text(json.dumps(doc))
    assert CCL not in scan(runtime)


@pytest.mark.parametrize("key", (CCL, MEP))
def test_later_native_contradiction_holds_scanner_until_a_new_exact_proof(
        runtime, tmp_path, tmp_path_factory, key):
    from rc6_iol_reference_inventory import publish

    seed(runtime, key)
    first = collect(runtime, tmp_path, tmp_path_factory, key)
    assert key in scan(runtime)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key, collector_slots=5) as gateway:
        _, local, transport, _ = gateway
        client = IOLGatewayReferenceClient(runtime.path, consumer="collector")
        client._request = local._request
        for second, currency, basis in ((1, "ARS", 100), (2, "USD", 1), (3, "USD", 100)):
            stamp = transport.now = AT + timedelta(seconds=second)
            transport.currency = currency
            transport.overrides[key[0]] = {"related_symbols": LINKS, "default_settlement_term": "T1",
                                           "units_per_lot": basis}
            client.call("get_asset_info", {"symbol": key[0], "market": "BCBA"})
            latest = client.last_reference_receipt
            publish(client, tmp_path)
            if currency == "ARS":
                with runtime.connect() as db:
                    status = review.catalog_review_status(db, runtime.path, stamp, [key])[key]
                    assert (status["state"], status["reason"]) == ("BLOCKED", "IOL_ASSET_CURRENCY_UNVERIFIED")
            if second < 3:
                assert key not in scan(runtime, key, stamp) and key not in scan(runtime, now=stamp)
                assert key not in _iol_gateway_scopes(runtime, now=stamp)[0]["scanner"]
            else:
                assert key not in scan(runtime, key, stamp - timedelta(microseconds=1))
                proof = scan(runtime, key, stamp)[key]["iol_contract_review"]
                assert proof["asset_sha256"] == latest["receipt_sha256"] != first["receipt"]["receipt_sha256"]
                assert proof["received_at"] == latest["received_at"] == stamp.isoformat()
                assert key in scan(runtime, now=stamp)
                assert key in _iol_gateway_scopes(runtime, now=stamp)[0]["scanner"]
        assert transport.calls == [key[0]] * 3


@pytest.mark.parametrize("changed", ("POROTA_BUILD_SHA", "POROTA_CANDIDATE_TREE_SHA"))
def test_old_negative_reassessed_with_original_asset_clock_after_release(
        runtime, tmp_path, tmp_path_factory, monkeypatch, changed):
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    seed(runtime)
    with runtime.connect() as db:
        original = db.execute("SELECT detail FROM candidate_identity_v2").fetchone()[0]
        db.execute("UPDATE candidate_identity_v2 SET detail='MANUAL_HOLD'")
    denied = collect(runtime, tmp_path, tmp_path_factory)
    assert denied["reason"] == "PAPER_OPERATOR_OR_LEDGER_HOLD"
    assert (denied["source_sha"], denied["source_tree"]) == ("a" * 40, "b" * 40)
    with runtime.connect() as db:
        db.execute("UPDATE candidate_identity_v2 SET detail=?", (original,))
    later = AT + timedelta(minutes=2)
    assert CCL not in scan(runtime, CCL, later)
    monkeypatch.setenv(changed, "c" * 40)
    assert CCL not in scan(runtime, CCL, AT + timedelta(days=1))
    assert CCL not in scan(runtime, CCL, AT - timedelta(seconds=1))
    assert CCL in scan(runtime, CCL, later)
    assert not review.collect_review(None, db_path=runtime.path, root=tmp_path, now=later)
    rechecked = review._load(tmp_path)["|".join(CCL)]
    assert rechecked["reason"] == "RECHECK_NATIVE_BOOK"
    assert rechecked["receipt"] == denied["receipt"]
    assert rechecked["checked_at"] == denied["checked_at"]
    assert rechecked["source_sha" if changed == "POROTA_BUILD_SHA" else "source_tree"] == "c" * 40
    assert scan(runtime, CCL, later)[CCL]["iol_contract_review"]["received_at"] == AT.isoformat()


def _capture_asset(store, root, temp_factory, key, *, term="T1", method="get_asset_info"):
    from rc6_iol_reference_inventory import publish
    from tests.test_rc6_iol_migration_offhost import GGAL

    route = key if key[1] != "FCI" else GGAL
    with open_fixture_iol_gateway(root, temp_factory, route, collector_slots=3) as gateway:
        _, local, transport, _ = gateway
        transport.symbol = key[0]
        transport.family = key[1]
        transport.currency = key[3]
        transport.overrides[key[0]] = {"default_settlement_term": term, "units_per_lot": 1}
        client = IOLGatewayReferenceClient(store.path, consumer="collector")
        client._request = local._request
        client.call(method, {"symbol": key[0], "market": "BCBA"})
        publish(client, root)
        assert not client.catalog_asset_receipts


def test_cross_family_review_checks_static_contracts_not_last_seen(runtime, tmp_path, tmp_path_factory):
    from bs_instrument_contracts import FAMILIES
    from rc6_iol_reference_inventory import assess_families
    from tests.test_rc6_iol_migration_offhost import GGAL
    from rc6_iol_catalog_receipt import CatalogReceipt, persist
    eq = GGAL
    cedear = ("AAPL", "CEDEARS", "BYMA", "ARS", "A-24HS")
    fund = ("QAFUND", "FCI", "BYMA", "ARS", "A-24HS")
    debt = ("GD30", "BONOS", "BYMA", "ARS", "A-24HS")
    for family in sorted(FAMILIES):
        key = {"ACCIONES": eq, "CEDEARS": cedear, "FCI": fund, "BONOS": debt}.get(
            family, ("QA" + family, family, "BYMA", "ARS", "A-24HS"))
        seed(runtime, key)
    with runtime.connect() as db:
        persist(db, CatalogReceipt(cedear, AT.isoformat(), AT.isoformat(), "1"*64, "2"*64), AT)
        before = list(map(tuple, db.execute("SELECT * FROM candidate_identity_v2")))
    _capture_asset(runtime, tmp_path, tmp_path_factory, eq)
    _capture_asset(runtime, tmp_path, tmp_path_factory, debt)
    _capture_asset(runtime, tmp_path, tmp_path_factory, fund, method="get_fci_asset_info", term=None)
    asof = AT + timedelta(minutes=20)
    result = assess_families(runtime.path, tmp_path, now=asof)
    assert set(result) == FAMILIES
    assert review.family_catalog_assessments(runtime.path, asof) == result
    assert review.family_catalog_assessments(runtime.path, AT) == {}
    for family in ("ACCIONES", "CEDEARS"):
        assert result[family]["corroborated"] == result[family]["contract_verified"] == 1
        assert result[family]["assessment_at"] == asof.isoformat()
        assert result[family]["source_as_of"] == AT.isoformat()
    assert result["BONOS"]["corroborated"] == 1 and result["BONOS"]["contract_verified"] == 0
    for family in ("FCI", "CAUCIONES", "FUTUROS"):
        assert result[family]["checked"] == 1 and result[family]["corroborated"] == 0
    with runtime.connect() as db:
        assert before == list(map(tuple, db.execute("SELECT * FROM candidate_identity_v2")))
        assert not db.execute("SELECT 1 FROM financial_instrument_catalog WHERE last_seen_at<>?", (OLD,)).fetchone()
        status = review.catalog_review_status(db, runtime.path, asof, [eq, debt, fund])
        assert status[eq]["state"] == "FRESH" and status[fund]["reason"] == "IOL_CATALOG_TERM_UNVERIFIED"
        assert review.catalog_review_status(db, runtime.path, AT + timedelta(days=14, seconds=1), [eq])[eq]["state"] == "STALE"
        with pytest.raises(ValueError, match="PAGE_TOO_LARGE"):
            review.catalog_review_status(db, runtime.path, asof, [eq] * 11)


def test_closed_cycle_rechecks_once_without_external_calls(runtime, tmp_path, monkeypatch):
    import bf_production_paper_observer as observer
    from rc6_iol_reference_inventory import SUMMARY
    seed(runtime)
    at = observer._closed_iol_contract_checks(runtime, 0)
    initial = (tmp_path / SUMMARY).stat()
    assert observer._closed_iol_contract_checks(runtime, at) == at
    assert initial.st_mtime_ns == (tmp_path / SUMMARY).stat().st_mtime_ns
    assert json.loads((tmp_path / SUMMARY).read_text())["entry_authority"] is False


def test_cold_reference_rotates_across_spot_families_before_retry(runtime, tmp_path):
    from rc6_iol_reference_inventory import cold_asset
    keys = [("AAPL", "CEDEARS"), ("ALUA", "ACCIONES"), ("BMA", "ACCIONES")]
    for symbol, family in keys:
        seed(runtime, (symbol, family, "BYMA", "ARS", "A-24HS"))
    cycle = {}
    calls = []

    class Client:
        def call(self, method, args):
            assert method == "get_asset_info"
            calls.append(args["symbol"])
            raise review.IOLRestError("IOL_GATEWAY_RATE_HOLD")

    for _ in range(len(keys)):
        assert cold_asset(Client(), db_path=runtime.path, root=tmp_path, cycle=cycle, now=AT)
    assert calls == ["ALUA", "AAPL", "BMA"]
    assert not cold_asset(Client(), db_path=runtime.path, root=tmp_path, cycle=cycle, now=AT.replace(hour=22))


def test_passive_exact_term_does_not_cross_tenor_or_clear_a_later_contradiction(runtime, tmp_path, tmp_path_factory):
    from rc6_iol_catalog_receipt import reject
    from tests.test_rc6_iol_migration_offhost import GGAL
    cash = (*GGAL[:-1], "INMEDIATA")
    seed(runtime, cash)
    seed(runtime, GGAL)
    _capture_asset(runtime, tmp_path, tmp_path_factory, GGAL)
    with runtime.connect() as db:
        result = review.catalog_review_status(db, runtime.path, AT, [GGAL, cash])
        assert result[GGAL]["state"] == "FRESH"
        assert result[cash]["state"] == "NO_VERIFICADO"
        reject(db, GGAL, AT)
        assert review.catalog_review_status(db, runtime.path, AT, [GGAL])[GGAL]["state"] == "BLOCKED"


def test_closed_runtime_boot_censuses_legacy_alias_and_prior_book_without_renewing_clocks(tmp_path, monkeypatch):
    from datetime import datetime
    from be_paper_engine import Quote
    import bf_production_paper_observer as observer
    from rc6_fixed_income_iol_evidence import create_iol_book
    import rc6_iol_market_gateway as gateway
    import rc6_ppi_gateway_reader_adapter as ppi
    from rc6_iol_reference_inventory import SUMMARY
    from scripts.porota_rootless_host import runtime_environments

    settings, _ = runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture"}, "a"*40, "b"*40,
                                       provider="IOL_REST")
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("POROTA_IOL_OBSERVATION_ROOT", raising=False)
    path = tmp_path / "paper_v17" / "observer_v17.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setattr(observer, "DB_PATH", str(path))
    monkeypatch.setattr(observer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(observer, "STOP", False)
    store = observer.runtime_store(str(path))
    _support_schema(store)
    key = ("AEC3O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    seed(store, key)
    seed(store, alias=True)
    import rc6_iol_reference_inventory as inventory
    before = datetime.fromisoformat("2026-12-12T14:38:35+00:00")

    class ControlledClock(datetime):
        @classmethod
        def now(cls, zone=None):
            return before.astimezone(zone)

    monkeypatch.setattr(inventory, "datetime", ControlledClock)
    asset_at = (before - timedelta(hours=20)).isoformat()
    depth_at = (before - timedelta(hours=20) + timedelta(seconds=2)).isoformat()
    asset = {"symbol": key[0], "type": key[1], "market": "BCBA", "currency": "ARS", "units_per_lot": 100}
    depth = {"symbol": key[0], "market": "BCBA", "currency": "ARS", "settlement_term": "T1",
             "last_updated": asset_at, "bids": [{"price": "99", "size": "2"}],
             "asks": [{"price": "101", "size": "2"}]}
    proof = create_iol_book(key, asset=asset, asset_at=asset_at, depth=depth, depth_at=depth_at,
                            depth_monotonic_ns=1, generation="1"*64, consumer="scanner", depth_sha256="2"*64)
    store.add_quote(Quote(key[0], key[1], key[4], Decimal(100), Decimal(99), Decimal(101), Decimal(2), Decimal(2),
                          depth_at, market="BYMA", currency="ARS", metadata_source="IOL_REST", iol_native_rest_book=proof))
    with store.connect() as db:
        frozen = list(map(tuple, db.execute("SELECT * FROM candidate_identity_v2")))
        assert not db.execute("SELECT 1 FROM iol_catalog_receipts").fetchone()
    phase = observer._market_phase(datetime.fromisoformat("2026-12-12T11:38:35-03:00"))
    assert phase == "CLOSED"
    monkeypatch.setattr(observer, "_market_phase", lambda: phase)
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "1")

    class BeforeGateway(BaseException):
        pass

    def attach(*args, **kwargs):
        assert (tmp_path / "market" / SUMMARY).is_file()
        raise BeforeGateway()

    monkeypatch.setattr(gateway, "connect_iol_gateway_reader", attach)
    monkeypatch.setattr(ppi, "connect_paper_gateway_reader", lambda *a, **k: pytest.fail("unexpected PPI"))
    with pytest.raises(BeforeGateway):
        observer.run()
    summary = json.loads((tmp_path / "market" / SUMMARY).read_text())
    assert (summary["source_sha"], summary["source_tree"]) == ("a"*40, "b"*40)
    result = review.family_catalog_assessments(store.path, before)["OBLIGACIONES"]
    monkeypatch.setenv("POROTA_BUILD_SHA", "c"*40)
    assert not review.family_catalog_assessments(store.path, before)
    assert result["checked"] == 3 and result["corroborated"] == 1 and result["contract_verified"] == 0
    assert result["source_as_of"] == asset_at
    assert datetime.fromisoformat(result["assessment_at"]) >= before
    with store.connect() as db:
        assert frozen == list(map(tuple, db.execute("SELECT * FROM candidate_identity_v2")))
        assert not db.execute("SELECT 1 FROM iol_catalog_receipts").fetchone()
        assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state").fetchone()) == ("PRODUCTION_PAPER", 0)


def test_non_cash_reference_and_unknown_currency_do_not_displace_excluded_key(runtime):
    from tests.test_rc6_iol_dollar_venues import MEP as equity

    seed(runtime, equity)
    seed(runtime, CCL)
    with runtime.connect() as db:
        for family, currency in (("INDICES", "ARS"), (equity[1], "UNKNOWN")):
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (equity[0], family, equity[2], currency, equity[-1], "BYMA_PUBLIC_COMPLEMENTARY",
                 "", OLD, "BYMA", "STALE", "MISSING_CURRENCY_OR_MARKET", "{}"))
        assert list(review._excluded(db)) == ["|".join(CCL)]


@pytest.mark.parametrize("altered", (False, True))
def test_legacy_unlabelled_on_needs_exact_raw_fields_and_isin(runtime, tmp_path, tmp_path_factory, altered):
    seed(runtime, alias=True)
    with runtime.connect() as db:
        db.execute("""UPDATE financial_instrument_catalog SET metadata_json=json_remove(metadata_json,'$._discovery_source')
                      WHERE instrument_type='ON'""")
        if altered:
            db.execute("""UPDATE financial_instrument_catalog SET metadata_json=json_set(metadata_json,'$.currency','ARS')
                          WHERE instrument_type='ON'""")
    collect(runtime, tmp_path, tmp_path_factory)
    assert (CCL in scan(runtime)) != altered


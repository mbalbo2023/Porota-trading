"""Normal REST collector → PAPER sweep with explicit receive-clock assumptions."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bt_caucion_paper import CaucionOffer, validate_position
from bf_production_paper_observer import _support_schema
import bu_instrument_catalog as catalog
import rc6_caucion_repo_book as repo
import rc6_paper_admission_gate as gate
from scripts import rc6_operator_paper_rearm as operator
from tests.test_rc6_iol_caucion_book_runtime import _read_tick
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients

AT = datetime(2026, 12, 9, 19, 40, tzinfo=timezone.utc)
DUE = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
KEY = ("PESOS1", "CAUCIONES", "BYMA", "ARS", "INMEDIATA")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    source = tmp_path / "reference"
    source.mkdir()
    path = tmp_path / "data" / "paper_v17" / "observer.sqlite"
    for name, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "PAPER_V17_DB_PATH": str(path),
                        "PAPER_INITIAL_CAPITAL_ARS": "2000000", "PAPER_CAUCION_SWEEP_MODE": "ACTIVE_PAPER",
                        "POROTA_BUILD_SHA": "a" * 40, "POROTA_CANDIDATE_TREE_SHA": "b" * 40,
                        "POROTA_IOL_SHADOW_ROOT": str(source)}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(gate, "admission_status", lambda **_: (True, ""))
    def no_extra_publisher(*args, **kwargs):
        raise FileNotFoundError
    monkeypatch.setattr(operator, "_root_owned_receipt", no_extra_publisher)
    store = PaperStore(str(path))
    _support_schema(store)
    record = catalog.normalize_record({"ticker": KEY[0], "type": KEY[1], "market": KEY[2],
                                      "currency": "Pesos", "_discovery_source": "PPI_PRIMARY"},
                                      "INMEDIATA", AT.isoformat(), "SYNTHETIC_NATIVE_REPO")
    with store.connect() as connection:
        catalog.persist(connection, record)
        catalog.sync_candidate_universe(connection, AT.isoformat())
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    return store, source


def publish(source, rows):
    path = source / "iol_family_reference_latest.json"
    value = {"schema": "rc6-iol-family-reference-v1", "source": "IOL_REST",
             "section_states": {"caucion:ARS": "REST_BOOK_REFERENCE_ONLY"},
             "section_observed_at": {"caucion:ARS": AT.isoformat()}, "cauciones": {"ARS": rows}}
    path.write_text(json.dumps(value))


def native_rows(tmp_path, tmp_path_factory, *, available=1000000):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, collector_slots=20, rate=150) as (
            server, client, http, _):
        http.now = AT
        http.responses["terms"] = [{"term_days": 1, "term_id": 10,
                                     "due_date": "2026-12-10", "min_amount": 1000}]
        http.responses["quotes"] = [{"position": 1, "bid": {"rate": 30, "amount": available},
                                      "ask": {"rate": 31, "amount": 2000000}}]
        collector, _ = _scheduled_reference_clients(server, client)
        result = collector.call("get_caucion_rates", {"currency": "ARS", "caucion_type": "colocadora"})
        assert http.calls[-2:] == ["terms", "quotes"]
        return result["rates"]


@pytest.mark.parametrize("available,principal", [(1000000, 100000), (50000, 5000)])
def test_legacy_native_lot_restarts_and_settles_once_after_fill_guard(
        runtime, tmp_path, tmp_path_factory, available, principal, monkeypatch):
    store, source = runtime
    assert _read_tick(store, AT)["code"] == "IOL_REPO_REFERENCE_MISSING"
    rows = native_rows(tmp_path, tmp_path_factory, available=available)
    publish(source, rows)
    # Construct the historic v1 lot in a test-only scope. Restore the new
    # guard before restart/settlement to exercise backwards compatibility.
    with monkeypatch.context() as historical:
        historical.setattr(repo, "_native_counterparty_fill_error", lambda: "")
        placed = _read_tick(store, AT + timedelta(seconds=1))
    assert placed["state"] == "PLACED_SIMULATED", placed
    repeated = _read_tick(PaperStore(store.path), AT + timedelta(seconds=2))
    assert repeated["paper_id"] == placed["paper_id"]
    with store.connect() as connection:
        position = dict(connection.execute("SELECT * FROM paper_cauciones").fetchone())
        assert connection.execute("SELECT COUNT(*) FROM paper_cauciones").fetchone()[0] == 1
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        terms = json.loads(position["terms_json"])
    model = terms["paper_model_evidence"]
    assert terms["paper_fill_policy"] == repo.NATIVE_FILL_POLICY
    assert model["provider_book_at"] is None and model["provider_book_clock_verified"] is False
    assert model["freshness_basis"] == "LOCAL_HTTP_RECEIPT_PAPER_MODEL"
    assert model["account_tariff_verified"] is False
    assert Decimal(position["principal"]) == principal
    broker = PaperBroker(store, initial_cash="2000000")
    assert broker._cash(AT + timedelta(seconds=2), "ARS") == Decimal(2000000) - principal
    assert broker.settle_cauciones(DUE - timedelta(seconds=1)) == []
    assert broker.settle_cauciones(DUE) == [placed["paper_id"]]
    assert broker.settle_cauciones(DUE) == []
    assert broker._cash(DUE, "ARS") == (Decimal(2000000) + Decimal(position["gross_interest"])
                                      - Decimal(position["total_fees"]))


@pytest.mark.parametrize("mutation,reason", [
    ("stale", "IOL_REPO_REFERENCE_STALE_OR_FUTURE"),
    ("borrower", "IOL_REPO_REFERENCE_IDENTITY_UNVERIFIED"),
    ("bid_conflict", "IOL_REPO_REFERENCE_BID_CONFLICT"),
    ("maturity", "IOL_REPO_REFERENCE_MATURITY_UNVERIFIED"),
    ("duplicate", "IOL_REPO_REFERENCE_IDENTITY_UNVERIFIED"),
])
def test_native_reference_cannot_launder_side_clock_or_exact_term(
        runtime, tmp_path, tmp_path_factory, mutation, reason):
    store, source = runtime
    rows = native_rows(tmp_path, tmp_path_factory)
    if mutation == "stale":
        rows[0]["received_at"] = (AT - timedelta(seconds=91)).isoformat()
        # The batch itself was captured before its row; neither clock is fresh.
        section = AT - timedelta(seconds=92)
    else:
        section = AT
    if mutation == "borrower":
        rows[0]["side"] = "TOMADORA"
    elif mutation == "bid_conflict":
        rows[0]["tna"] = 80
    elif mutation == "maturity":
        rows[0]["due_date"] = "2026-12-11"
    elif mutation == "duplicate":
        rows.append(dict(rows[0]))
    publish(source, rows)
    if mutation == "stale":
        path = source / "iol_family_reference_latest.json"
        value = json.loads(path.read_text())
        value["section_observed_at"]["caucion:ARS"] = section.isoformat()
        path.write_text(json.dumps(value))
    offers, errors = repo.iol_offers_from_store(store, at=AT)
    assert not offers and errors == [reason]
    assert _read_tick(store, AT)["state"] == "HOLD"
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM paper_cauciones").fetchone()[0] == 0


def test_fund_only_write_preserves_repo_proof_but_never_refreshes_the_book(
        runtime, tmp_path, tmp_path_factory, monkeypatch):
    import rc6_iol_family_reference as family

    store, source = runtime
    rows = native_rows(tmp_path, tmp_path_factory)
    publish(source, rows)
    monkeypatch.setattr(family, "_fund_asset_candidate", lambda *a, **k: (None, set()))
    client = type("FundReader", (), {"source": "IOL_REST"})()
    current = AT + timedelta(seconds=20)
    updated = family.collect(client, root=source, db_path=store.path, now=current, funds_only=True)
    assert updated["collection_scope"] == "FCI_ONLY"
    assert updated["cauciones"]["ARS"] == rows
    assert updated["section_states"]["caucion:ARS"] == "REST_BOOK_REFERENCE_ONLY"
    assert updated["section_observed_at"]["caucion:ARS"] == AT.isoformat()
    offers, errors = repo.iol_offers_from_store(store, at=current)
    assert not offers and errors == [repo.COUNTERPARTY_FILL_UNVERIFIED]
    assert repo.iol_offers_from_store(store, at=AT + timedelta(seconds=91)) == (
        [], ["IOL_REPO_REFERENCE_STALE_OR_FUTURE"])


def test_native_costs_are_frozen_and_modified_ledger_fees_cannot_settle(
        runtime, tmp_path, tmp_path_factory, monkeypatch):
    store, source = runtime
    publish(source, native_rows(tmp_path, tmp_path_factory))
    with monkeypatch.context() as historical:
        historical.setattr(repo, "_native_counterparty_fill_error", lambda: "")
        assert _read_tick(store, AT + timedelta(seconds=1))["state"] == "PLACED_SIMULATED"
    with store.connect() as connection:
        position = dict(connection.execute("SELECT * FROM paper_cauciones").fetchone())
    offer = CaucionOffer(**json.loads(position["terms_json"]))
    from rc6_shadow_runtime import repo_execution
    monkeypatch.setitem(repo_execution.IOL_COMMISSION_PCT, "ARS", Decimal("99"))
    assert offer.economics(Decimal(position["principal"]))[1] == Decimal(position["total_fees"])
    changed = dict(position, total_fees="0")
    with pytest.raises(ValueError, match="Costo no concuerda con el modelo PAPER conservado"):
        validate_position(changed)


def test_installed_layout_reads_dataset_market_without_env_or_operator_ownership(
        runtime, tmp_path, tmp_path_factory, monkeypatch):
    store, _ = runtime
    monkeypatch.delenv("POROTA_IOL_SHADOW_ROOT")
    source = tmp_path / "data" / "market"
    source.mkdir()
    publish(source, native_rows(tmp_path, tmp_path_factory))
    def operator_not_needed(*args, **kwargs):
        raise AssertionError("native PAPER model must not read a root-owned publisher pin")
    monkeypatch.setattr(operator, "_root_owned_receipt", operator_not_needed)
    held = _read_tick(store, AT + timedelta(seconds=1))
    assert held["state"] == "HOLD" and held["code"] == repo.COUNTERPARTY_FILL_UNVERIFIED


@pytest.mark.parametrize("ask_amount", [None, 1, 2000000])
def test_new_reference_book_never_grants_fill_from_same_side_or_unverified_ask(
        runtime, tmp_path, tmp_path_factory, ask_amount):
    store, source = runtime
    rows = native_rows(tmp_path, tmp_path_factory, available=1000000)
    if ask_amount is None:
        rows[0]["provider_book_sides"].pop("ask")
    else:
        rows[0]["provider_book_sides"]["ask"]["amount"] = ask_amount
    # Exact bid and even a positive ask are observations, not proof of
    # matching/queue execution. The reference is not modified by the gate.
    publish(source, rows)
    reference = (source / "iol_family_reference_latest.json").read_bytes()
    assert repo.iol_offers_from_store(store, at=AT) == ([], [repo.COUNTERPARTY_FILL_UNVERIFIED])
    tick = _read_tick(store, AT + timedelta(seconds=1))
    assert tick["state"] == "HOLD" and tick["code"] == repo.COUNTERPARTY_FILL_UNVERIFIED
    assert (source / "iol_family_reference_latest.json").read_bytes() == reference
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM paper_caucion_allocations").fetchone()[0] == 0
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_direct_runtime_admission_cannot_reuse_legacy_bid_offer(runtime, tmp_path, tmp_path_factory):
    from di_caucion_cash_sweep_runtime_hf6 import daily_sweep_request_id
    store, source = runtime
    rows = native_rows(tmp_path, tmp_path_factory)
    publish(source, rows)
    with store.connect() as db:
        offers, errors = repo._native_reference_offers(store, db, AT)
    legacy, = offers
    assert not errors
    broker = PaperBroker(store, initial_cash="2000000")
    with pytest.raises(ValueError, match=repo.COUNTERPARTY_FILL_UNVERIFIED):
        broker.place_caucion(legacy, 100000, daily_sweep_request_id(AT), AT)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_cauciones").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_legacy_dashboard_bid_label_does_not_claim_tomador_or_fill():
    from rc6_trader_dashboard.family_execution import _row
    original = {"family": "CAUCIONES", "state": "OPEN", "source_at": AT.isoformat(),
                "instrument": "PESOS1", "reason": "REPO_SHADOW_PLACED",
                "basis": "OBSERVED_INPUT_MODEL", "provenance": {
                    "fill_assumption": "TEN_PERCENT_OF_OBSERVED_BID", "entry_authority": False}}
    projected = _row(original, AT)
    label = projected["price_assumption"]
    assert "monto bid del colocador" in label and "no acredita liquidez de contraparte ni ejecución" in label
    assert original["provenance"]["fill_assumption"] == "TEN_PERCENT_OF_OBSERVED_BID"

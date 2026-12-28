"""FI requalification through the regular catalogue, IOL scanner and PAPER ledger.

All responses and ledgers are isolated fixtures; released nominal assumptions
are exercised without substituting fees or fabricating PPI settlement proof.
"""
from dataclasses import asdict
from datetime import timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from be_paper_engine import PaperBroker, PaperStore
import bf_production_paper_observer as observer
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
import bu_instrument_catalog as catalog
from bv_paper_runtime import _collect_iol_exit_round, _iol_gateway_scopes
from cd_spot_ledger import partition
from rc6_fixed_income_event_ledger import snapshot_at
from rc6_fixed_income_sale_witness import ExitReaderSaleWitness
from rc6_iol_market_gateway import IOLGatewayMarketReader
import rc6_iol_market_gateway as gateway
import rc6_paper_admission_gate as admission
import rc6_paper_causal_decision_receipt as causal
from tests.test_rc6_etf_native_paper_model import Clock, preopen_fixture
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests.test_rc6_native_fixed_income_paper_model import AT, contract, model_env


def seed_catalog(store, spec, *, metadata=None, seen=AT):
    observer._support_schema(store)
    store.state(mode="PRODUCTION_PAPER", real_orders_sent=0)
    raw = {"ticker": spec.symbol, "type": spec.family, "market": spec.market,
           "currency": spec.currency, "_discovery_source": "PPI_PRIMARY",
           "financial_contract_v17": asdict(spec)}
    if metadata is not None:
        raw.update(metadata)
    record = catalog.normalize_record(raw, spec.settlement, seen.isoformat(), "SYNTHETIC_PPI")
    with store.connect() as db:
        catalog.persist(db, record)
        catalog.sync_candidate_universe(db, AT.isoformat())
        ledger = dict(db.execute("SELECT * FROM candidate_identity_v2 WHERE ticker=?", (spec.symbol,)).fetchone())
    return record, ledger


def _exercise_regular_fi_path(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price, *, drift=False):
    import rc6_fixed_income_paper_market_sale as sale

    spec = contract(symbol, family)
    store = PaperStore(str(tmp_path / "native-fi.db"))
    _, ledger = seed_catalog(store, spec)
    assert ledger["can_simulate"] == 0
    assert ledger["detail"] == (
        "PAUSED_EXPLICIT:ON_CONTRACT_UNRESOLVED;" if family == "OBLIGACIONES" else ""
    ) + "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED"
    assert ledger["status"] == ("PAUSED_EXPLICIT" if family == "OBLIGACIONES" else "AVAILABLE")
    monkeypatch.setattr(Clock, "value", AT)
    monkeypatch.setattr(admission, "datetime", Clock)
    monkeypatch.setattr(observer, "now_iso", lambda: Clock.value.isoformat())
    preopen_fixture(tmp_path, monkeypatch)
    # The installed cycle planner and Gateway owner must both expose the key;
    # a direct IOL reader observation would miss the original integration bug.
    assert spec.key in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    symbols, _, _, _, plan = observer._cycle_plan(store, iol=True)
    assert (symbol, family, spec.settlement) in symbols
    assert spec.key in {tuple(row["identity"]) for row in plan["read_scopes"]}
    scopes, _, _, _ = _iol_gateway_scopes(store, now=AT)
    assert spec.key in scopes["scanner"] and spec.key in scopes["exit_reader"]
    # Read scope changes neither the original PPI ledger nor its evidence.
    with store.connect() as db:
        assert dict(db.execute("SELECT * FROM candidate_identity_v2 WHERE ticker=?", (symbol,)).fetchone()) == ledger

    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    actual_sale = sale.apply_paper_market_sale
    partials = []

    def sell_half_first(*args, **kwargs):
        if not partials:
            kwargs["nominal"] = "5"
        result = actual_sale(*args, **kwargs)
        partials.append(result)
        return result

    monkeypatch.setattr(sale, "apply_paper_market_sale", sell_half_first)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, advance):
        http.now, http.price = AT, price
        http.responses[symbol] = {"symbol": symbol, "market": "BCBA", "currency": "ARS",
                                  "asset_type": family, "units_per_lot": 100}
        register(client, "scanner")
        register(client, "exit_reader")
        server.trade_stream = SimpleNamespace(state="SUBSCRIBED", want=lambda key: None,
            observation=lambda key: ({"trade_at": (http.now - timedelta(seconds=2)).isoformat(),
                "received_at": (http.now - timedelta(seconds=1)).isoformat(),
                "price": str(http.price), "shares": "100"}, ""))
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01", ai_mode="OFF",
                             economics_mode="BINDING", clock_fn=lambda: http.now.isoformat(),
                             session_policy=PaperSessionPolicy(), admission_guard=admission.paper_admission_guard)
        q = observer._read_scanner_quote(scanner, store, symbol, family, spec.settlement,
                                         identity=spec.key, priority="HOT", persist_iol=True)
        assert q.contract == spec and not q.opening_block_reason
        assert admission.paper_admission_guard(q, store) == (True, "")
        assert broker.decide(q)[0] == "BUY"
        broker.on_quote(q)
        position, = store.open_positions()
        assert Decimal(position["quantity"]) == 10
        features = json.loads(position["features_json"])
        assert features["economics"]["passed"] is True
        assert features["economics"]["scenario_is_forecast"] is False
        assert features["fixed_income_runtime_evidence"]["issuer_terms_verified"] is False
        assert features["fixed_income_runtime_evidence"]["oos_edge_verified"] is False
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(broker, clock_fn=lambda: http.now.isoformat())

        def collect():
            return _collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)[0]

        http.now += timedelta(minutes=35)
        cuts = []
        for expected in ("EXIT_PARTIAL", "CLOSED"):
            Clock.value = http.now
            advance(60)
            assert collect() == "READY"
            pending = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
            assert pending.reason == "FI_NATIVE_SIGNED_BOOK2_PENDING", pending
            http.now += timedelta(milliseconds=10)
            decision = witness.acknowledge(position["paper_id"])
            http.now += timedelta(seconds=2)
            http.price = price * (1.01 if expected == "EXIT_PARTIAL" else 1.02)
            if drift and expected == "CLOSED":
                from rc6_fixed_income_sale_witness import read_witness

                http.responses[symbol]["units_per_lot"] = 1
                advance(121)  # A fresh native asset, beyond the existing cache TTL.
                assert collect() == "DEGRADED"
                # The authenticated Gateway still retains the actual first
                # Book2. Even a valid signature cannot change its price basis.
                witness.witness_first_later_book(decision)
                signed = read_witness(store, decision)
                assert signed["payload"]["book2"]["asset"]["units_per_lot"] == 1
                with pytest.raises(ValueError, match="FI_MODEL_LOT_MISMATCH"):
                    actual_sale(store, broker, paper_id=position["paper_id"],
                                applied_at=http.now.isoformat(), witness=signed)
                with store.connect() as db:
                    assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 2
                    assert db.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 1
                    assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
                held, = PaperStore(store.path).open_positions()
                assert Decimal(held["quantity"]) == 5
                return
            assert collect() == "READY"
            result = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
            assert result.state == expected, result
            cuts.append(http.now)
            if expected == "EXIT_PARTIAL":
                restarted_store = PaperStore(store.path)
                position, = restarted_store.open_positions()
                assert Decimal(position["quantity"]) == 5
                restarted = PaperBroker(restarted_store, initial_cash="10000000", risk_pct=".01", ai_mode="OFF",
                    economics_mode="BINDING", clock_fn=lambda: http.now.isoformat(),
                    session_policy=PaperSessionPolicy(), admission_guard=admission.paper_admission_guard)
                supervisor = PositionExitSupervisor(restarted, clock_fn=lambda: http.now.isoformat())
                http.now += timedelta(seconds=2)
    assert not PaperStore(store.path).open_positions()
    with store.connect() as db:
        root = db.execute("SELECT * FROM paper_positions").fetchone()
        fills = [dict(row) for row in db.execute("SELECT * FROM paper_fills ORDER BY id")]
        assert [row["side"] for row in fills] == ["BUY_SIMULATED", "SELL_SIMULATED", "SELL_SIMULATED"]
        assert db.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 2
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert snapshot_at(db, root["paper_id"], cuts[0]).residual_nominal == 5
        assert snapshot_at(db, root["paper_id"], cuts[1]).residual_nominal == 0
        remaining, slices = partition(db, root, cuts[-1])
        assert remaining is None and len(slices) == 2
        assert sum((Decimal(row["quantity"]) for row in slices), Decimal(0)) == 10
        assert sum((Decimal(row["entry_cost"]) for row in slices), Decimal(0)) == Decimal(root["entry_cost"])
        gross = sum((Decimal(row["quantity"]) * (Decimal(row["price"]) - Decimal(root["entry_price"]))
                     * spec.cash_multiplier for row in fills[1:]), Decimal(0))
        fees = sum((Decimal(row["costs"]) for row in fills), Decimal(0))
        assert sum((Decimal(row["net_pnl"]) for row in slices), Decimal(0)) == gross - fees


FI_CASES = [pytest.param("BONOS", "AL30", 84000, id="BONOS"),
            pytest.param("LETRAS", "S29E7", 99, id="LETRAS"),
            pytest.param("OBLIGACIONES", "YMCJO", 163000, id="OBLIGACIONES")]


@pytest.mark.parametrize(("family", "symbol", "price"), FI_CASES)
def test_regular_catalog_scanner_guard_buy_signed_partial_restart_final(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price):
    _exercise_regular_fi_path(tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price)


@pytest.mark.parametrize(("family", "symbol", "price"), FI_CASES)
def test_signed_native_book2_unit_drift_after_partial_restart_cannot_fill(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price):
    _exercise_regular_fi_path(tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price, drift=True)


@pytest.mark.parametrize(("family", "symbol"), [("BONOS", "AL30"), ("LETRAS", "S29E7"),
                                               ("OBLIGACIONES", "YMCJO")])
@pytest.mark.parametrize("mutation", ["missing_contract", "conflict", "operator_pause", "other_reason", "ambiguous",
                                      "malformed_json"])
def test_requalification_cannot_replace_contract_pause_or_identity(
        tmp_path, monkeypatch, model_env, family, symbol, mutation):
    spec = contract(symbol, family)
    store = PaperStore(str(tmp_path / "blocked.db"))
    record, _ = seed_catalog(store, spec)
    with store.connect() as db:
        if mutation in {"missing_contract", "conflict"}:
            raw = record["raw"]
            if mutation == "missing_contract":
                raw.pop("financial_contract_v17")
            else:
                raw["_contract_conflicts"] = [{"field": "currency"}]
            db.execute("UPDATE financial_instrument_catalog SET metadata_json=?", (json.dumps(raw, default=str),))
        elif mutation == "operator_pause":
            db.execute("UPDATE candidate_identity_v2 SET status='PAUSED_EXPLICIT',detail='OPERATOR_PAUSED'")
        elif mutation == "other_reason":
            db.execute("UPDATE candidate_identity_v2 SET detail=detail||';IDENTITY_INCOMPLETE'")
        elif mutation == "malformed_json":
            db.execute("UPDATE financial_instrument_catalog SET metadata_json='not-json'")
        else:
            changed = dict(record, currency="USD", settlement="INMEDIATA", status="STALE")
            catalog.persist(db, changed)
    assert spec.key not in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    assert not store.open_positions()


@pytest.mark.parametrize(("mutation", "reason"), [
    ("missing_flow", "FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED"),
    ("future_flow", "FI_MODEL_TERMS_NOT_KNOWN"),
    ("nominal_conflict", "FI_MODEL_NOMINAL_CONTRACT_CONFLICT"),
    ("insufficient_cash", "CASH"),
])
def test_normal_scanner_read_scope_is_not_permission_to_bypass_nominal_inputs_or_cash(
        tmp_path, tmp_path_factory, monkeypatch, model_env, mutation, reason):
    from dataclasses import replace
    from tests.fixtures.rc6_paper_market_fixtures import letter_record

    record = letter_record()
    spec = contract("S29E7", "LETRAS")
    if mutation == "missing_flow":
        record["fixed_income_analytics"].pop("flows")
    elif mutation == "future_flow":
        record["fixed_income_analytics"]["flows"]["received_at"] = (AT + timedelta(days=1)).isoformat()
    elif mutation == "nominal_conflict":
        spec = replace(spec, cash_multiplier=Decimal(".1"))
    Path(os.environ["POROTA_IOL_OBSERVATION_ROOT"]).joinpath("iol_family_reference_latest.json").write_text(
             json.dumps({"source": "IOL_REST", "records": [record]}))
    store = PaperStore(str(tmp_path / "source-hold.db"))
    seed_catalog(store, spec)
    monkeypatch.setattr(Clock, "value", AT)
    monkeypatch.setattr(admission, "datetime", Clock)
    monkeypatch.setattr(observer, "now_iso", lambda: Clock.value.isoformat())
    preopen_fixture(tmp_path, monkeypatch)
    assert spec.key in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.now, http.price = AT, 99
        register(client, "scanner")
        server.trade_stream = SimpleNamespace(state="SUBSCRIBED", want=lambda key: None,
            observation=lambda key: ({"trade_at": (http.now - timedelta(seconds=2)).isoformat(),
                "received_at": (http.now - timedelta(seconds=1)).isoformat(), "price": "99", "shares": "100"}, ""))
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        q = observer._read_scanner_quote(scanner, store, spec.symbol, spec.family, spec.settlement,
                                        identity=spec.key, priority="HOT", persist_iol=True)
        assert q.contract == spec and not q.opening_block_reason
        # The observation path remains intact, but the final native admission
        # now rejects missing/late/contradictory independent economics itself.
        expected = (True, "") if mutation == "insufficient_cash" else (False, reason)
        assert admission.paper_admission_guard(q, store) == expected
        broker = PaperBroker(store, initial_cash=".01" if mutation == "insufficient_cash" else "10000000",
            risk_pct=".01", ai_mode="OFF", economics_mode="BINDING", clock_fn=lambda: http.now.isoformat(),
            session_policy=PaperSessionPolicy(), admission_guard=admission.paper_admission_guard)
        result = broker.decide(q)
        if mutation == "insufficient_cash":
            # A model candidate is not an order: final broker admission owns
            # the available cash and risk caps, after the model decision.
            assert result[0] == "BUY"
        else:
            assert result[0] == "HOLD" and reason in result[2], result
        broker.on_quote(q)
        assert not store.open_positions()
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_missing_option_series_still_cannot_requalify_settlement(tmp_path):
    from bs_instrument_contracts import InstrumentContract

    spec = InstrumentContract("GFGC5000D", "OPCIONES", "ARS", "BYMA", "INMEDIATA",
        Decimal(100), Decimal(1), "SYNTHETIC_PPI", expires_at="2026-12-18T21:00:00+00:00",
        underlying="GGAL", strike=Decimal(5000), option_right="CALL", minimum_quantity=Decimal(1))
    store = PaperStore(str(tmp_path / "missing-option.db"))
    seed_catalog(store, spec, metadata={"financial_contract_v17": None})
    assert spec.key not in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)


@pytest.mark.parametrize("mutation", ["iol_only_series", "missing_current_underlying"])
def test_option_read_requalification_never_supplies_series_or_underlying_entry_proof(tmp_path, mutation):
    from bs_instrument_contracts import InstrumentContract

    spec = InstrumentContract("GFGC5000D", "OPCIONES", "ARS", "BYMA", "INMEDIATA",
        Decimal(100), Decimal(1), "SYNTHETIC_PPI", expires_at="2026-12-18T18:30:00+00:00",
        underlying="GGAL", strike=Decimal(5000), option_right="CALL", minimum_quantity=Decimal(1))
    store = PaperStore(str(tmp_path / "option-source.db"))
    metadata = {"description": "Opción compra GGAL AR$ 5000 Vto. 18/12/2026"}
    if mutation == "iol_only_series":
        metadata["_contract_complement_source"] = "IOL_COMPLEMENTARY"
    record, _ = seed_catalog(store, spec, metadata=metadata)
    if mutation == "iol_only_series":
        assert spec.key not in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
    else:
        # Read scope is deliberately weaker than authority. A contract alone
        # cannot replace the existing current option+underlying source policy.
        assert spec.key in catalog.iol_spot_catalog(store, now=AT, include_contracts=True)
        assert admission._option_admission_reason(store, record, spec, AT)
    assert not store.open_positions()


def _native_nominal_receipt():
    from rc6_fixed_income_iol_evidence import create_iol_book

    key = contract("AL30", "BONOS").key
    return create_iol_book(key, asset={"symbol": "AL30", "market": "BCBA", "currency": "ARS",
        "type": "BONOS", "units_per_lot": 100}, asset_at=AT.isoformat(),
        depth={"symbol": "AL30", "market": "BCBA", "currency": "ARS", "settlement_term": "T1",
               "last_updated": (AT - timedelta(seconds=1)).isoformat(),
               "bids": [{"price": 84000, "size": 100}], "asks": [{"price": 84100, "size": 100}]},
        depth_at=AT.isoformat(), depth_monotonic_ns=1, generation="a" * 64,
        consumer="scanner", depth_sha256="b" * 64)


@pytest.mark.parametrize("value", [True, 0, -1, "NaN", "Infinity", "not-a-unit", None])
def test_present_invalid_native_nominal_unit_is_never_treated_as_missing(value):
    from rc6_fixed_income_iol_evidence import iol_native_book_fields
    from rc6_ppi_shared_feed import _sha

    receipt = _native_nominal_receipt()
    receipt["asset"]["units_per_lot"] = value
    receipt["receipt_sha256"] = _sha({k: v for k, v in receipt.items() if k != "receipt_sha256"})
    with pytest.raises(ValueError, match="FI_IOL_NATIVE_NOMINAL_UNITS_INVALID"):
        iol_native_book_fields(receipt, contract("AL30", "BONOS").key)


def test_native_unit_is_hash_bound_and_old_absent_receipt_retains_explicit_model_assumption():
    from rc6_fixed_income_iol_evidence import iol_book_contract_units, iol_native_book_fields
    from rc6_ppi_shared_feed import _sha

    spec = contract("AL30", "BONOS")
    receipt = _native_nominal_receipt()
    assert receipt["asset"]["units_per_lot"] == 100
    iol_book_contract_units(receipt, spec)
    receipt["asset"]["units_per_lot"] = 1
    with pytest.raises(ValueError, match="FI_IOL_GATEWAY_BOOK_RECEIPT_UNVERIFIED"):
        iol_native_book_fields(receipt, spec.key)
    receipt["receipt_sha256"] = _sha({k: v for k, v in receipt.items() if k != "receipt_sha256"})
    with pytest.raises(ValueError, match="FI_MODEL_LOT_MISMATCH"):
        iol_book_contract_units(receipt, spec)
    receipt["asset"].pop("units_per_lot")
    receipt["receipt_sha256"] = _sha({k: v for k, v in receipt.items() if k != "receipt_sha256"})
    iol_native_book_fields(receipt, spec.key)
    iol_book_contract_units(receipt, spec)


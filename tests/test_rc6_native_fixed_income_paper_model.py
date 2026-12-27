"""Native IOL PAPER lifecycle with explicit, unprofessed intraday assumptions.

Synthetic market responses and isolated ledgers; no live readiness/issuer/OOS
claim. The positive path uses the real scanner receipt and signed EXIT writer.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
from pathlib import Path
from zoneinfo import ZoneInfo
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from bs_instrument_contracts import InstrumentContract
from bv_paper_runtime import _collect_iol_exit_round
from rc6_fixed_income_event_ledger import snapshot_at
from rc6_fixed_income_iol_evidence import iol_reviewed_policy
from rc6_fixed_income_paper_model import SCHEMA, AUTHORITY, policy_digest
from rc6_fixed_income_sale_authority import deployed_exit_signing_model, sale_release_anchor
from rc6_fixed_income_sale_witness import ExitReaderSaleWitness
from rc6_iol_market_gateway import IOLGatewayMarketReader
import rc6_iol_market_gateway as gateway
import rc6_paper_causal_decision_receipt as causal
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register
from tests.fixtures.rc6_paper_market_fixtures import letter_record


AT = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)


def test_december_12_schedules_are_exact_dated_and_not_order_authority():
    from rc6_fixed_income_paper_model import nominal_terms
    import rc6_fixed_income_terms_contract as debt

    rows = debt._coverage(debt.SUPPLEMENT_FILE, debt.SUPPLEMENT_SHA256)
    assert len(rows) == 57
    assert sum("record" in row for row in rows.values()) == 26
    for key, row in rows.items():
        spec = contract(key[0], key[1])
        known = datetime.fromisoformat(row["known_at"])
        assert debt._coverage_at(known - timedelta(microseconds=1)).get(key) != row
        if "record" in row:
            terms = nominal_terms(key, spec, known, snapshot={})
            assert terms["reference"] == debt.SUPPLEMENT_SHA256 + ":" + key[0]
            assert terms["flows"][-1]["payment_date"] == terms["maturity"]
            assert row["record"]["fixed_income_analytics"]["flows"]["entry_authority"] is False
            with pytest.raises(ValueError, match="FI_MODEL_SCHEDULE_IDENTITY_MISMATCH"):
                debt._archived_schedule({**row, "record": {**row["record"], "ticker": "OTHER"}}, key, known)
        else:
            with pytest.raises(ValueError, match=debt._archived_reason(row)):
                nominal_terms(key, spec, known, snapshot={})


@pytest.fixture
def model_env(tmp_path, monkeypatch):
    for key in ("POROTA_FI_EVIDENCE_MANIFEST_SHA256", "POROTA_FI_IOL_MARKET_POLICY_SHA256",
                "POROTA_FI_MARKET_SALE_POLICY_SHA256"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_BUILD_SHA": "a" * 40,
                       "POROTA_CANDIDATE_TREE_SHA": "b" * 40, "DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER",
                       "EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED",
                       "ALLOW_REAL_ORDERS": "false", "POROTA_IOL_OBSERVATION_ROOT": str(tmp_path / "reference"),
                       "PAPER_SECTOR_CONCENTRATION_POLICY": "OBSERVATION_ONLY"}.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / "reference"
    root.mkdir()
    (root / "iol_family_reference_latest.json").write_text(json.dumps({"source": "IOL_REST",
                                                                    "records": [letter_record()]}))
    return sale_release_anchor("a" * 40, "b" * 40)


def contract(symbol, family):
    return InstrumentContract(symbol, family, "ARS", "BYMA", "A-24HS", Decimal(".01"),
                              Decimal(1), "PPI_CATALOG:SYNTHETIC_EXACT_NOMINAL",
                              minimum_quantity=Decimal(1))


def current_quote(server, client, transport, spec, at):
    transport.now = at
    register(client, "scanner")
    trade = {"trade_at": (at - timedelta(seconds=2)).isoformat(),
             "received_at": (at - timedelta(seconds=1)).isoformat(),
             "price": str(transport.price), "shares": "100"}
    server.trade_stream = SimpleNamespace(state="SUBSCRIBED", want=lambda key: None,
                                         observation=lambda key: (trade, ""))
    reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
    return reader.observe(spec.key, contract=spec, priority="HOT").quote


@pytest.mark.parametrize("symbol,currency,other", [
    ("AL30D", "USD_MEP", "USD_CCL"), ("AL30C", "USD_CCL", "USD_MEP"),
])
def test_iol_nominal_dollar_book_preserves_wire_unit_and_proves_exact_venue(
        tmp_path, tmp_path_factory, model_env, symbol, currency, other):
    from rc6_fixed_income_iol_evidence import (
        iol_contract_reason, iol_entry_market_evidence, iol_native_book_fields)
    from rc6_fixed_income_paper_model import nominal_terms
    from rc6_ppi_shared_feed import _sha

    spec = replace(contract(symbol, "BONOS"), currency=currency)
    links = {"ars": "AL30", "dollar": "AL30D", "cable": "AL30C"}
    assert not iol_contract_reason(spec.key, spec)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 50
        http.currency = "USD"
        http.overrides[symbol] = {"related_symbols": {**links, "extra": "discard"}, "units_per_lot": 100}
        http.overrides["depth"] = {"currency": "USD"}
        q = current_quote(server, client, http, spec, AT)
    receipt = q.iol_native_rest_book
    assert q.currency == currency and receipt["identity"] == list(spec.key)
    assert receipt["asset"]["currency"] == receipt["depth"]["currency"] == "USD"
    assert receipt["asset"]["related_symbols"] == links
    assert iol_entry_market_evidence(q, spec.key, AT) == receipt["receipt_sha256"]
    assert receipt["paper_ready"] is False and receipt["order_route"] == "NOT_PRESENT"
    # A valid market receipt cannot import the ARS-only schedule or budget.
    with pytest.raises(ValueError, match="FI_MODEL_EXACT_NOMINAL_VARIANT_REQUIRED"):
        nominal_terms(spec.key, spec, AT, snapshot={})
    for change, reason in [
        ({"identity": list(replace(spec, currency=other).key)}, "ASSET_MISMATCH"),
        ({"asset": {**receipt["asset"], "related_symbols": {}}}, "ASSET_MISMATCH"),
        ({"asset": {**receipt["asset"], "related_symbols": {"cable": symbol, "dollar": symbol}}},
         "ASSET_MISMATCH"),
        ({"depth": {**receipt["depth"], "currency": currency}}, "DEPTH_OR_CLOCK_UNVERIFIED"),
    ]:
        invalid = {**receipt, **change}
        with pytest.raises(ValueError, match="RECEIPT_UNVERIFIED"):
            iol_native_book_fields(invalid, invalid["identity"])
        invalid.pop("receipt_sha256")
        invalid["receipt_sha256"] = _sha(invalid)
        with pytest.raises(ValueError, match=reason):
            iol_native_book_fields(invalid, invalid["identity"])


def test_ae38_missing_exact_cashflow_stops_before_paper_economics(tmp_path, tmp_path_factory, monkeypatch, model_env):
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.projection import Projection, Store
    from rc6_trader_dashboard.views_live import render

    spec = contract("AE38", "BONOS")
    store = PaperStore(str(tmp_path / "missing-schedule.sqlite"))
    broker = PaperBroker(store, economics_mode="BINDING", clock_fn=lambda: AT.isoformat())
    monkeypatch.setattr(broker, "_candidate_economics", lambda *_: pytest.fail("economics reached"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        broker.on_quote(q)

    with Store(store.path, now=AT) as dashboard:
        projection = Projection(dashboard)
        row, = projection.decisions().rows
        html = render(projection, BY_KEY["en-vivo"], "decisiones")
    assert row["identity"] == '["AE38","BONOS","BYMA","ARS","A-24HS"]'
    assert (row["result_display"], row["signal"], row["economics"]) == ("HOLD", "NOT_EVALUATED", "NOT_EVALUATED")
    assert row["reason"] == "STRATEGY_NOT_VALIDATED: FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED"
    assert row["strategy"] == "Validación de renta fija PAPER"
    assert "Falta un cronograma de pagos por valor nominal" in html
    assert "Evaluación económica y costos" not in html
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM trade_gate_evaluations").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("family,symbol,price", [
    ("BONOS", "AL30", 84000), ("OBLIGACIONES", "YMCJO", 163000), ("LETRAS", "S29E7", 99),
])
def test_native_model_opens_restarts_and_sells_only_signed_later_book(
        tmp_path, tmp_path_factory, monkeypatch, model_env, family, symbol, price):
    spec = contract(symbol, family)
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    store = PaperStore(str(tmp_path / "paper.sqlite"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = price
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01",
                             economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        positions = store.open_positions()
        with store.connect() as connection:
            last = connection.execute("SELECT reason,features_json FROM paper_decisions ORDER BY id DESC LIMIT 1").fetchone()
        assert len(positions) == 1, (last[0], json.loads(last[1]))
        position = positions[0]
        features = json.loads(position["features_json"])
        assert features["paper_model"] == SCHEMA
        assert features["fixed_income_runtime_evidence"]["oos_edge_verified"] is False
        assert features["fixed_income_runtime_evidence"]["issuer_terms_verified"] is False
        assert features["economics"]["full_principal_risk"]
        assert features["economics"]["scenario_is_forecast"] is False
        assert Decimal(position["quantity"]) == 10
        assert iol_reviewed_policy(store, spec.key, spec, AT)[0]["economic_policy_authority"] == AUTHORITY

        # The normal source-independent EXIT actor must still observe ACK and
        # the first subsequent native book, including after a broker restart.
        restarted = PaperBroker(PaperStore(store.path), initial_cash="10000000", risk_pct=".01",
                                economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(restarted, clock_fn=lambda: http.now.isoformat())
        http.now = AT + timedelta(minutes=35)
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        def collect():
            return _collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)[0]

        assert collect() == "READY"
        pending = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert pending.reason == "FI_NATIVE_SIGNED_BOOK2_PENDING", pending
        assert store.open_positions()
        http.now += timedelta(milliseconds=10)
        witness.acknowledge(position["paper_id"])
        http.now += timedelta(seconds=2)
        http.price = price * 1.01
        assert collect() == "READY"
        closed = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
        assert closed.state == "CLOSED", closed
        with store.connect() as connection:
            view = snapshot_at(connection, position["paper_id"], http.now)
            assert view.residual_nominal == 0
            assert [row[0] for row in connection.execute("SELECT side FROM paper_fills ORDER BY id")] == [
                "BUY_SIMULATED", "SELL_SIMULATED"]
            assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 1
        assert not store.open_positions()

        from bt_caucion_paper import init_schema, pending_proceeds
        from cr_pending_settlement_diagnostics_hf6 import receipt_page, snapshot
        from rc6_trader_dashboard.projection import Store

        # A schema restart must not manufacture a generic receivable from
        # the same SELL that the native fixed-income ledger already owns.
        init_schema(store)
        with store.connect() as db:
            native = db.execute("SELECT * FROM paper_fi_native_sales").fetchone()
            assert db.execute("SELECT COUNT(*) FROM paper_sale_receivables").fetchone()[0] == 0
            # Simulate a copy left by an older release. Its proceeds and clock
            # must not replace or supplement the authoritative native receipt.
            db.execute("INSERT INTO paper_sale_receivables VALUES(?,?,?,?,?)",
                       (native["paper_id"], "ARS", "99999", None, "PENDING_CONFIRMATION"))
        init_schema(store)
        expected = Decimal(native["net_proceeds"])
        assert pending_proceeds(store, http.now) == expected
        with Store(store.path, now=http.now) as view:
            rows, total = receipt_page(view, currency="ARS", start=AT, end=AT + timedelta(days=1),
                                       cut=http.now, offset=0, limit=1)
            assert not view.errors and total == len(rows) == 1
            assert rows[0]["origin"] == "PAPER_FI_NATIVE_SALES"
            assert rows[0]["reference"] == f"FILL:{native['fill_id']}"
            assert Decimal(rows[0]["net_proceeds"]) == expected
        audit = snapshot(store, http.now)
        assert len(audit["rows"]) == 1
        assert Decimal(audit["by_currency"]["ARS"]["live_pending"]) == expected
        with store.connect() as db:
            assert db.execute("SELECT net_proceeds FROM paper_sale_receivables").fetchone()[0] == "99999"


def test_versioned_model_starts_exit_signer_without_private_policy_file(model_env):
    model = deployed_exit_signing_model()
    assert model["release"] == model_env
    assert model["policy"] == policy_digest()
    assert model["quantity_model"] == "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS"


def test_native_letter_partial_and_final_sales_reconcile_in_historical_consumers(
        tmp_path, tmp_path_factory, monkeypatch, model_env):
    """A native sale is never a generic spot fill, including a partial LETRA."""
    from pathlib import Path
    from cd_spot_ledger import partition
    from cg_paper_workspace import runtime_store
    import rc6_fixed_income_paper_market_sale as sale
    import rc6_monthly_learning as monthly
    import rc6_paper_retrospective as retrospective

    path = tmp_path / "letter-partials.sqlite"
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "10000000")
    spec = contract("S29E7", "LETRAS")
    signer = Ed25519PrivateKey.generate()
    public = signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", causal._sha(public))
    store = runtime_store(path)
    actual_sale = sale.apply_paper_market_sale
    partials = []

    def sell_half_first(*args, **kwargs):
        if not partials:
            kwargs["nominal"] = "5"
        result = actual_sale(*args, **kwargs)
        partials.append(result)
        return result

    monkeypatch.setattr(sale, "apply_paper_market_sale", sell_half_first)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 99
        q = current_quote(server, client, http, spec, AT)
        broker = PaperBroker(store, initial_cash="10000000", risk_pct=".01",
                             economics_mode="BINDING", clock_fn=lambda: http.now.isoformat())
        store.add_quote(q)
        broker.on_quote(q)
        positions = store.open_positions()
        with store.connect() as db:
            last = db.execute("SELECT reason,features_json FROM paper_decisions ORDER BY id DESC LIMIT 1").fetchone()
        assert len(positions) == 1, (last[0], json.loads(last[1]))
        position, = positions
        register(client, "exit_reader")
        reader = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        monkeypatch.setattr(gateway, "IOLGatewayClient", type(client))
        monkeypatch.setattr(gateway, "iol_gateway_socket_path", lambda _: server.socket_path)
        witness = ExitReaderSaleWitness(store, exit_signer=signer)
        supervisor = PositionExitSupervisor(broker, clock_fn=lambda: http.now.isoformat())
        monkeypatch.setattr(causal, "_now", lambda: http.now.isoformat())

        def collect():
            return _collect_iol_exit_round(reader, store, PaperSessionPolicy(), http.now.isoformat(),
                Event(), beat=lambda: None, deadline_seconds=120, sale_witness=witness)[0]

        http.now = AT + timedelta(minutes=35)
        cuts = []
        for expected in ("EXIT_PARTIAL", "CLOSED"):
            assert collect() == "READY"
            pending = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
            assert pending.reason == "FI_NATIVE_SIGNED_BOOK2_PENDING", pending
            http.now += timedelta(milliseconds=10)
            witness.acknowledge(position["paper_id"])
            http.now += timedelta(seconds=2)
            http.price = 100 if expected == "EXIT_PARTIAL" else 101
            assert collect() == "READY"
            result = supervisor.supervise(position, store.latest_quote(position), http.now.isoformat())
            assert result.state == expected, result
            with store.connect() as db:
                assert db.execute("SELECT state FROM paper_exit_intents WHERE paper_id=?",
                                  (position["paper_id"],)).fetchone()[0] == expected
            cuts.append(http.now)
            if expected == "EXIT_PARTIAL":
                position, = PaperStore(str(path)).open_positions()
                assert Decimal(position["quantity"]) == 5
                http.now += timedelta(seconds=2)


    # Native partial sales must keep their own fill, time and proceeds even
    # when paging one at a time. A later closing fill cannot hide the first.
    from cr_pending_settlement_diagnostics_hf6 import receipt_page
    from rc6_trader_dashboard.projection import Store
    with Store(path, now=cuts[1]) as view:
        for index, cut in enumerate(cuts):
            refs = []
            for offset in range(index + 1):
                rows, total = receipt_page(view, currency="ARS", start=AT, end=AT + timedelta(days=1),
                                           cut=cut, offset=offset, limit=1)
                assert not view.errors and total == index + 1 and len(rows) == 1
                assert rows[0]["origin"] == "PAPER_FI_NATIVE_SALES"
                refs.append(rows[0]["reference"])
            assert refs == [f"FILL:{receipt['fill_id']}" for receipt in reversed(partials[:index+1])]

    # Select this isolated fixture as the historical reader's native source;
    # the trading fixture above uses its ordinary explicit-store constructor.
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    with store.connect() as db:
        db.execute("BEGIN")
        root = db.execute("SELECT * FROM paper_positions").fetchone()
        fills = [dict(row) for row in db.execute("SELECT * FROM paper_fills ORDER BY id")]
        before = tuple(db.execute("SELECT COUNT(*),SUM(id) FROM paper_fills").fetchone())
        assert [row["side"] for row in fills] == ["BUY_SIMULATED", "SELL_SIMULATED", "SELL_SIMULATED"]
        assert db.execute("SELECT COUNT(*) FROM paper_spot_sales").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM paper_fi_native_sales").fetchone()[0] == 2
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        expected_gross = sum((Decimal(row["quantity"]) * (Decimal(row["price"]) - Decimal(root["entry_price"]))
                              * spec.cash_multiplier for row in fills[1:]), Decimal(0))
        expected_fees = sum((Decimal(row["costs"]) for row in fills), Decimal(0))
        for cut, quantity, realized in ((cuts[0] - timedelta(microseconds=1), 10, 0),
                                        (cuts[0], 5, 1), (cuts[1], 0, 2)):
            remaining, slices = partition(db, root, cut)
            assert (Decimal(remaining["quantity"]) if remaining else Decimal(0)) == quantity
            assert len(slices) == realized
            assert sum((Decimal(row["quantity"]) for row in slices), Decimal(0)) + quantity == 10
            if realized == 2:
                assert sum((Decimal(row["entry_cost"]) for row in slices), Decimal(0)) == Decimal(root["entry_cost"])
                assert sum((Decimal(row["gross_pnl"]) for row in slices), Decimal(0)) == expected_gross
                assert sum((Decimal(row["net_pnl"]) for row in slices), Decimal(0)) == expected_gross - expected_fees
        assert tuple(db.execute("SELECT COUNT(*),SUM(id) FROM paper_fills").fetchone()) == before
    for cut, quantity, realized in ((cuts[0], 5, 1), (cuts[1], 0, 2)):
        summary = retrospective.materialize(at=cut)
        report = json.loads(Path(summary["path"]).read_text())
        row, = report["operations"]
        assert report["state"] == "COMPLETE" and row["ledger_state"] == "RECONCILED"
        assert Decimal(row["remaining_quantity"]) == quantity and row["realized_slices"] == realized
        assert report["totals"]["unreconciled_spot_positions"] == 0
    with store.connect() as db:
        db.executescript(monthly.SOURCE_SCHEMA)
        result = monthly._position_totals(db, AT - timedelta(days=1), cuts[-1] + timedelta(days=1))
        assert result["close_state"] == "RECONCILED" and result["sample_size"] == 1
        assert Decimal(result["costs"]) == expected_fees
        assert Decimal(result["net_pnl"]) == expected_gross - expected_fees
        assert tuple(db.execute("SELECT COUNT(*),SUM(id) FROM paper_fills").fetchone()) == before


def test_recorded_buy_cannot_extend_model_horizon_before_cash_commit(
        tmp_path, tmp_path_factory, monkeypatch, model_env):
    spec = contract("AL30", "BONOS")
    monkeypatch.setattr(causal, "PINNED_RELEASE_SHA256", model_env)
    monkeypatch.setattr(causal, "PINNED_DECISION_SIGNER_KEY_SHA256", "c" * 64)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        store = PaperStore(str(tmp_path / "changed-plan.sqlite"))
        broker = PaperBroker(store, initial_cash="10000000", clock_fn=lambda: AT.isoformat())
        store.add_quote(q)
        action, score, reason, features = broker.decide(q)
        assert action == "BUY", reason
        plan = features["fixed_income_exit_plan"]
        plan.update(max_hold_minutes=60, exit_at=(AT + timedelta(hours=1)).isoformat())
        strategy = features["strategy"]
        key = f"{strategy}:{q.symbol}:{q.asset_class}:{q.settlement}:{q.currency}:{q.market}:{q.observed_at[:16]}:BUY"
        features["native_decision_key"] = key
        assert store.record_decision(key, q, action, score, reason, features)
        opened, reason, _ = broker.admit_paper_candidate(q, score, features)
        assert not opened and reason == "PAPER_SPECIALIZED_DECISION_VERIFICATION_FAILED"
        assert not store.open_positions()
        with store.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["wrong_scale", "stale", "missing_trade", "unknown_terms"])
def test_missing_real_inputs_still_hold_without_new_private_pin(
        tmp_path, tmp_path_factory, monkeypatch, model_env, kind):
    spec = contract("AL30" if kind != "unknown_terms" else "NOFLOW", "BONOS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = 84000
        q = current_quote(server, client, http, spec, AT)
        if kind == "wrong_scale":
            q = replace(q, contract=replace(spec, cash_multiplier=Decimal(1)))
        elif kind == "stale":
            q = replace(q, book_at=(AT - timedelta(minutes=10)).isoformat())
        elif kind == "missing_trade":
            q = replace(q, iol_trade_evidence=None)
        broker = PaperBroker(PaperStore(str(tmp_path / "rejected.sqlite")), initial_cash="10000000",
                             clock_fn=lambda: AT.isoformat())
        result = broker._decide_fixed_income(q, AT.isoformat())
        assert result[0] == "HOLD"
        assert "RELEASE_PIN_MISSING" not in result[2]
        assert not broker.store.open_positions()


def test_deploy_manifest_tracks_the_verified_schedule_extension():
    from hashlib import sha256
    from scripts.porota_validate_deploy_artifact import is_runtime_relevant
    import rc6_fixed_income_terms_contract as debt

    assert is_runtime_relevant(debt.SUPPLEMENT_FILE.relative_to(Path(__file__).resolve().parents[1]).as_posix())
    assert sha256(debt.SUPPLEMENT_FILE.read_bytes()).hexdigest() == debt.SUPPLEMENT_SHA256


def test_native_fi_frozen_policy_digest_preserves_physical_release_receipts(monkeypatch):
    # Actual #299 and #314 physical receipts retain these exact model-pins.
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", "LEGACY")
    assert policy_digest() == "2a172b952d72456cac304748d7fc514b099e696122ab5b6fb8d3b83a1eb63bdc"
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", "PRE_REVIEW_FULL_PRINCIPAL_V1")
    assert policy_digest() == "8ceb44c0d075dc48250a4fc82485f2e933da2faa5ec1f3a1c4e7c7842732665a"


@pytest.mark.parametrize("symbol,family,price", [
    ("AL30", "BONOS", 84000), ("YMCJO", "OBLIGACIONES", 163000), ("S29E7", "LETRAS", 99),
])
def test_native_fi_factual_receipt_preserves_frozen_economics_without_hypotheses(
        tmp_path, tmp_path_factory, model_env, monkeypatch, symbol, family, price):
    from hashlib import sha256
    from rc6_fixed_income_paper_contract import CASE_SCHEMA, OBSERVED, _row
    from rc6_fixed_income_paper_model import nominal_terms, strategy_inputs

    # Frozen actual output of the historical comparison at authenticated tree
    # 1ec06e4ab70373142f1435495503988de1e9c410 (cb7ab710). Captured offline
    # using this exact synthetic quote/terms fixture; all three prior tests
    # passed. Captured exact prior bytes before the receipt-v2 change. They
    # remain archive-only; test current economics without old computations.
    historical_digests = {
        "AL30": "00b79ddaf4e170ac056a0bbb7dc624ae1dddb1c0adf67e53851a170bed0b0e00",
        "YMCJO": "f5dbf3cc5caf461b560da050f31442f732a4e3b587a90abbc430906dd8bbf7fa",
        "S29E7": "ba2be04c61ea60495de2a2e033b19a5c832daaa8be6b18e172cc4143e48ef4c7",
    }
    spec = contract(symbol, family)
    monkeypatch.setenv("PAPER_FI_PROPOSAL_POLICY", "LEGACY")
    store = PaperStore(str(tmp_path / "frozen-model.sqlite"))
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, spec.key) as (server, client, http, _):
        http.price = price
        quote = current_quote(server, client, http, spec, AT)
    terms = nominal_terms(spec.key, spec, AT, store=store)
    with pytest.raises(ValueError, match="FI_MODEL_OBSERVED_BASIS_REQUIRED"):
        _row(spec.key, AT.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat(),
             "HISTORICAL_REPLAY", terms)
    prior_bytes = (Path(__file__).resolve().parents[1] / "docs/audit" / ("RC6_323_FI_V1_SYNTHETIC_" + symbol + ".json")).read_bytes()
    assert sha256(prior_bytes).hexdigest() == historical_digests[symbol]
    prior = json.loads(prior_bytes)
    assert len(prior["detail"].pop("scenarios")) == 3  # Frozen data, no evaluator.
    prior.update(schema=CASE_SCHEMA, state="ENTRY_CANDIDATE",
                 reason="FI_MODEL_LIQUIDITY_ENTRY",
                 reference=prior["reference"].replace("FI-INTRADAY-V1", "FI-INTRADAY-V2", 1))
    prior["evidence"]["authority"] = "MODEL_INPUT_ONLY"
    prior["events"][0]["kind"] = "MODELED_ENTRY_CANDIDATE"

    # Price only the actual proposed entry, not an unused three-way exit shock
    # ladder. Under the LEGACY quantity policy there is exactly one cost call.
    from rc6_performance.costs import paper_quote_cost_contract
    policy_type = type(paper_quote_cost_contract(quote, AT))
    original_leg_cost = policy_type.leg_cost
    priced = []
    def guard_leg_cost(self, gross, **kwargs):
        priced.append(gross)
        return original_leg_cost(self, gross, **kwargs)
    monkeypatch.setattr(policy_type, "leg_cost", guard_leg_cost)

    actual = strategy_inputs(store, quote, AT)
    assert actual["case"]["basis"] == OBSERVED
    assert actual["case"] == prior
    assert priced == [Decimal(prior["detail"]["entry_gross"])]
    assert actual["runtime_evidence"]["case_schema"] == CASE_SCHEMA
    assert actual["case"]["evidence"]["entry_authority"] is False
    assert actual["runtime_evidence"]["model_policy_sha256"] == policy_digest()
    assert actual["runtime_evidence"]["model"] == SCHEMA
    assert actual["runtime_evidence"]["paper_only"] is True
    assert actual["runtime_evidence"]["real_routes_used"] == []


def test_native_fi_contract_import_runs_with_no_shadow_package():
    import subprocess
    import sys
    from pathlib import Path

    script = """
import importlib.abc
import sys
class RejectShadow(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'rc6_shadow_runtime' or fullname.startswith('rc6_shadow_runtime.'):
            raise AssertionError('PAPER import depends on SHADOW: ' + fullname)
sys.meta_path.insert(0, RejectShadow())
from datetime import datetime, timezone
from decimal import Decimal
from bs_instrument_contracts import InstrumentContract
from rc6_fixed_income_paper_model import nominal_terms, policy_digest
from rc6_fixed_income_horizon import HORIZON
at = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
spec = InstrumentContract('AL30','BONOS','ARS','BYMA','A-24HS',Decimal('.01'),Decimal(1),
                          'PPI_CATALOG:SYNTHETIC_EXACT_NOMINAL', minimum_quantity=Decimal(1))
assert nominal_terms(spec.key, spec, at, snapshot={})['lot'] == Decimal(100)
assert HORIZON.total_seconds() == 1800
assert len(policy_digest()) == 64
assert not any(name == 'rc6_shadow_runtime' or name.startswith('rc6_shadow_runtime.') for name in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr



def test_native_fi_assets_pinned_and_digest_failure_is_fail_closed(tmp_path, monkeypatch):
    from hashlib import sha256
    from scripts.porota_validate_deploy_artifact import is_runtime_relevant
    import rc6_fixed_income_terms_contract as native
    import rc6_fixed_income_paper_issuer as native_issuer

    pins = ((native.MARKET_FILE, native.MARKET_SHA256),
            (native.SCHEDULE_FILE, native.SCHEDULE_SHA256),
            *native.SUPPLEMENTS,
            (native_issuer.ISSUER_FILE, native_issuer.ISSUER_SHA256),
            (native_issuer.DEC15_FILE, native_issuer.DEC15_SHA256))
    assert len(pins) == 9
    for path, digest in pins:
        assert sha256(path.read_bytes()).hexdigest() == digest
        assert is_runtime_relevant(path.relative_to(Path(__file__).resolve().parents[1]).as_posix())
    assert is_runtime_relevant("rc6_fixed_income_paper_contract.py")
    assert is_runtime_relevant("rc6_fixed_income_terms_contract.py")
    assert is_runtime_relevant("rc6_fixed_income_paper_issuer.py")

    tampered = tmp_path / "tampered-reference.json"
    tampered.write_text("{}")
    native._market.cache_clear()
    native_issuer._registry.cache_clear()
    try:
        monkeypatch.setattr(native, "MARKET_FILE", tampered)
        with pytest.raises(ValueError, match="FI_MODEL_MARKET_REFERENCE_DIGEST"):
            native._market()
        with pytest.raises(ValueError, match="FI_MODEL_SCHEDULE_REFERENCE_DIGEST"):
            native._coverage(tampered, native.SCHEDULE_SHA256)
        monkeypatch.setattr(native_issuer, "ISSUER_FILE", tampered)
        with pytest.raises(ValueError, match="FI_MODEL_ISSUER_REFERENCE_DIGEST"):
            native_issuer._registry()
    finally:
        native._market.cache_clear()
        native_issuer._registry.cache_clear()

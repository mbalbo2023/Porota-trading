"""Dashboard regressions for discrepancies found in the December PAPER audit."""
import sqlite3
from datetime import datetime
from types import SimpleNamespace


import rc6_validation_projection as validation
from rc6_shadow_runtime.persistence import EvidenceFiles, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA, digest
from rc6_shadow_runtime.selection_measurements import FIELDS
from rc6_trader_dashboard import views_trading, views_universe, views_live, views_instruments, views_risk
from rc6_trader_dashboard.components import definition_list
from rc6_trader_dashboard.daily import hold_reasons
from rc6_trader_dashboard.datasets import shadow_rows
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Page, Projection, Store
from rc6_trader_dashboard.view_common import worker_detail, selection_context

NOW = datetime.fromisoformat("2026-12-12T12:40:00+00:00")
FRIDAY = "2026-12-11T17:00:00+00:00"
GENERIC = "Falta el valor numérico"


def test_no_sample_and_waiting_worker_preserve_factual_zero():
    p = SimpleNamespace(filters={}, positions=lambda **kw: Page("paper_positions", [], 0, "AVAILABLE"),
                        close_win_rate_today=lambda: dict(state="EMPTY", win_rate=None, sample=0))
    html = views_live.render(p, BY_KEY["en-vivo"], "cierres")
    assert GENERIC not in html and "Porcentaje indefinido con cero cierres" in html
    worker = dict(worker="Scalping", state="WAITING_MARKET", failed=0, confirmed_identities=0, candidates=0,
                  heartbeat_budget_seconds=120, real_orders_sent=0, evaluated_count=0)
    detail = definition_list(worker, worker_detail(worker))
    assert "El worker espera la rueda" in detail and GENERIC not in detail
    assert "Variantes frescas" not in detail and "Variantes evaluadas</dt><dd>0" in detail


def test_caucion_hold_has_no_principal_and_no_duplicate_reason(tmp_path):
    db = tmp_path / "ledger.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE paper_caucion_cash_sweep_attempts(attempt_id,request_id,evaluated_at,status,code,result_json)")
        conn.execute("INSERT INTO paper_caucion_cash_sweep_attempts VALUES (1,'abc',?,'HOLD','NO_BOOK','{}')", (FRIDAY,))
    with Store(db, now=NOW) as store:
        p = Projection(store, {"caucion_view": "decisiones"})
        html = views_trading.render(p, BY_KEY["trading"], "cauciones")
    assert GENERIC not in html and "Sin oferta elegida" in html and html.count("NO_BOOK") == 2


def test_catalog_cut_and_candidate_status_identical_in_both_routes():
    def catalog(**kw):
        return Page("catalog", [dict(family="BONOS", symbol="2707", currency="USD_MEP", settlement="A-24HS",
                                     status="STALE", market="BYMA", readiness="CATALOG_BLOCKED",
                                     catalog_reason="PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED")], 1, "AVAILABLE")
    p = SimpleNamespace(filters={}, catalog=catalog, market_provider="PPI")
    for view, key, tab in ((views_instruments, "instrumentos", "buscador"), (views_trading, "trading", "renta-fija")):
        html = view.render(p, BY_KEY[key], tab)
        assert "Ficha de catálogo vencida" in html and "Candidato con impedimento" in html
        assert "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED" in html


def test_partial_family_v2_is_not_full_paper_economics():
    item = dict(family="BONOS", catalog_count=0, status="OBSERVE_ONLY", entry_authority=False)
    payload = dict(schema="RC6_SHADOW_FAMILY_RUNTIME_V2", families=[item], instruments_scope="FULL_COMPUTED_AUDIT")
    p = SimpleNamespace(filters={"family_view": "shadow"}, offset=0, shadow_fresh=True,
                        shadow={"report": {"family_routing": payload, "as_of": FRIDAY}})
    for view, key, tab in ((views_trading, "trading", "resumen"), (views_universe, "universo", "familias")):
        html = view.render(p, BY_KEY[key], tab)
        assert "Recibo parcial" in html and "Inventario del corte SHADOW" in html
        assert "CURRENT.json · committed SHADOW generation · family_routing" in html
        assert "PnL neto" not in html and GENERIC not in html
    item["catalog_count"] = False
    assert not shadow_rows(p, "families").rows
    payload["schema"] = "UNRECOGNIZED"
    assert not shadow_rows(p, "strategies").rows


def test_release_mismatch_keeps_history_separate_and_rejects_digest_tampering(tmp_path, monkeypatch):
    root = tmp_path / "shadow"
    for key, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_SHADOW_RUNTIME_ROOT": str(root),
                       "POROTA_BUILD_SHA": "a"*40, "POROTA_CANDIDATE_TREE_SHA": "b"*40}.items():
        monkeypatch.setenv(key, value)
    data = dict(schema="rc6.live-selection-measurements.v1", as_of=FRIDAY, entry_authority=False,
                by_currency={"ARS": dict(dict.fromkeys(FIELDS, 0), evaluated=23, hot=5)}, missing_plans=[])
    report = dict(mode="SHADOW", source_database_effect="READ_ONLY", factual_execution="NOT_CALLED",
                  real_routes="NOT_CALLED", real_orders_sent=0, provider_requests=0, as_of=FRIDAY,
                  phase="OPEN", status="SHADOW_OBSERVING", selection_measurements=data)
    envelope = dict(schema=LIVE_SELECTION_SCHEMA, report=report, sha256=digest(report),
                    source_sha="c"*40, source_tree="d"*40)
    with EvidenceFiles(root) as files:
        files.write(LIVE_SELECTION_FILE, envelope)
    db = tmp_path / "paper.db"
    db.touch()
    with Store(db, now=NOW) as store:
        p = Projection(store)
        p.shadow = dict(report=dict(as_of=NOW.isoformat()), state="COMMITTED_COHERENT_SHADOW")
        p.shadow_fresh = True
        # An old SHADOW receipt is never even a historical operational fallback.
        assert "HOT 5" not in selection_context(p) and "cccccccccccc" not in selection_context(p)
        assert p.counts()["HOT"] is None and p.live_cohort == {}
        for kind in ("opportunities", "capacity", "discovery", "tradeability", "exclusions"):
            assert shadow_rows(p, kind).reason.startswith("PAPER_SELECTION_")
        report["real_orders_sent"] = 1
        with EvidenceFiles(root) as files:
            files.write(LIVE_SELECTION_FILE, envelope)
        assert Projection(store).live_cohort == {}


def test_daily_hold_queries_use_dated_partial_indexes(tmp_path):
    from be_paper_engine import PaperStore
    from rc6_trader_dashboard.daily import hold_reasons
    from rc6_trader_dashboard.projection import Projection, Store

    path = tmp_path / "paper.db"
    PaperStore(str(path))
    plans = []

    class Trace(Store):
        def query(self, sql, params=()):
            if "julianday(" in sql and ("paper_decisions" in sql or "trade_gate_evaluations" in sql):
                plans.extend(row["detail"] for row in self.connection.execute("EXPLAIN QUERY PLAN "+sql, params))
            return super().query(sql, params)

    with Trace(path, now=datetime.fromisoformat(FRIDAY)) as store:
        result = hold_reasons(Projection(store))
        assert "HOLD del motor PAPER 0" in result and not store.errors
    for index in ("idx_gate_hold_session", "idx_decision_hold_session"):
        assert any("SEARCH" in step and index in step for step in plans), plans


def test_gate_and_decision_totals_are_independent(tmp_path):
    db = tmp_path / "gates.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""CREATE TABLE paper_decisions(source,action,decided_at);
                            CREATE TABLE trade_gate_evaluations(evaluated_at,final_result,detail_json);""")
        conn.executemany("INSERT INTO paper_decisions VALUES('PRODUCTION_PAPER',?,?)",
                         [(k, FRIDAY) for k in ["HOLD"]*4421 + ["BUY"]*280])
        conn.executemany("INSERT INTO trade_gate_evaluations VALUES(?,?,'{}')",
                         [(FRIDAY, k) for k in ["BLOCKED"]*277 + ["ALLOW"]*3])
    with Store(db, now=NOW) as store:
        result = hold_reasons(Projection(store), datetime.fromisoformat(FRIDAY).date())
        assert "HOLD del motor PAPER 4421" in result and "BLOCKED 277 · HOLD 0" in result


def test_weekend_previous_campaign_does_not_green_milestones(monkeypatch, tmp_path):
    marker = dict.fromkeys(validation.IDENTITY, "a"*40)
    marker.update(recorded_at="2026-12-12T08:00:00+00:00")
    campaign = dict(schema_version=3, milestones={}, ledger_status="FULLY_VERIFIED", generated_at=FRIDAY,
                    session_date="2026-12-11", audit_kind="POSTCLOSE_READ_ONLY",
                    release={**marker, "deployment_sha": "e"*40})
    monkeypatch.setattr(validation, "bind_deploy", lambda *a, **kw: marker)
    monkeypatch.setattr(validation, "_read_raw", lambda *a: campaign)
    monkeypatch.setattr(validation.dynamic, "_observer_evidence", lambda *a: {})
    for name in ("technical_observations", "_freshness_pulse", "_daily_evidence"):
        monkeypatch.setattr(validation, name, lambda *a, **kw: {})
    result = validation.read(tmp_path, now=NOW)
    assert result["snapshot_status"] == "STALE" and result["real_money_state"] == "BLOCKED"
    assert "Campaña de release anterior" in result["freshness_reasons"]
    assert "Sin rueda PAPER normal en la fecha ART" in result["freshness_reasons"]
    assert set(result["milestones"]) == {"M10", "M11"}


def test_five_settled_funds_with_zero_spot_no_cash_double_counting(tmp_path):
    from be_paper_engine import PaperBroker, PaperStore
    from rc6_paper_family_lifecycle import PaperFundTerms, apply_paper_event

    path = tmp_path / "fund.db"
    store = PaperStore(str(path))
    broker = PaperBroker(store, initial_cash="20000")
    for i in range(5):
        symbol = f"TEST{i}"
        terms = PaperFundTerms(symbol, "FCI", "ARS", "FCI", "INMEDIATA",
                               "SYNTHETIC_EXACT_CLASS", paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT")
        broker.family_paper.subscribe_fund(terms, lifecycle_id=symbol, event_id=f"{i}-open", amount="1000",
                                           occurred_at="2026-10-27T12:00:00+00:00")
        for j, state in enumerate(("PENDING", "NAV_APPLIED", "SETTLED"), start=1):
            apply_paper_event(store, lifecycle_id=symbol, event_id=f"{i}-{j}", family="FCI", instrument=symbol,
                              currency="ARS", to_state=state, amount="0", occurred_at=f"2026-10-27T12:0{j}:00+00:00")
    balance = dict(currency="ARS", exposure="5000", cash="13000", pending_proceeds="2000", equity="20000",
                   measured_at=FRIDAY, caucion_principal="0", caucion_accrued="0",
                   futures_unrealized_pnl="0", reconciliation_delta="0", reconciliation_state="Conciliado")
    with Store(path, now=NOW) as db:
        p = Projection(db)
        p.balances = lambda: Page("balance", [balance], 1, "AVAILABLE")
        assert p.positions().total == 0
        html = views_risk.portfolio_bridge(p)
        assert "5 SETTLED" in html and "sin NAV acreditado" in html
        result = views_risk.exposure_breakdown(p, balance)
        assert result["spot_residual"] == "0" and result["fund_assets"] == "5000"
        assert db.connection.total_changes == 0


def test_rem_no_retroactive_version_at_open():
    from rc6_trader_dashboard.monthly_performance import _merge_benchmarks
    row = _merge_benchmarks({"month": "2026-11", "period_state": "PARTIAL"}, NOW)
    assert row["rem_open_pct"] is None and "Sin estimación" in row["rem_open_pct_reason"]
    assert row["rem_pct"] == "1.8"


def test_scalping_keeps_last_ranked_identity_and_deferred_count():
    from rc6_iol_trade_stream import MAX_TRADES
    rows = [{"identity": [f"T{i}", "ACCIONES", "BYMA", "ARS", "A-24HS"],
             "result": "IOL_SCALPING_CAPACITY_DEFERRED"} for i in range(MAX_TRADES)]
    p = SimpleNamespace(scalping_worker=dict(as_of=FRIDAY, freshness="FRESH", state="OK",
                        detail={"deferred_count": MAX_TRADES, "dispatched_count": 0}, variant_results=rows))
    html = views_trading.scalping_status(p)
    assert f"T{MAX_TRADES - 1} · ACCIONES" in html and "Postergadas en este ciclo" in html


def test_carry_requires_same_contract_and_clock():
    import json
    from rc6_spot_carry import POLICY
    from rc6_trader_dashboard.paper_evidence import carry_terms
    from rc6_trader_dashboard.view_common import POSITION_DETAIL

    identity = dict(paper_id="p", symbol="DEMO", asset_class="CEDEARS", market="BYMA", currency="ARS",
                    settlement="A-24HS", opened_at="2026-12-11T16:00:00+00:00", entry_price="123")
    receipt = dict(decision="EXIT", evaluated_at=FRIDAY, reference_net="0")
    payload = dict(**receipt, schema="rc6.paper-spot-carry.v1", policy=POLICY, identity=identity, reason="TEST")
    receipt["receipt_json"] = json.dumps(payload)
    row = dict(identity, status="OPEN")
    carry_terms(row, receipt, NOW)
    assert "Decisión de permanencia PAPER" in definition_list(row, POSITION_DETAIL(row))
    wrong = dict(identity, settlement="INMEDIATA")
    carry_terms(wrong, receipt, NOW)
    assert "carry" not in wrong


def test_provider_flow_guard_and_option_sample():
    from rc6_trader_dashboard.paper_evidence import _fixed_income_hold_terms
    from rc6_trader_dashboard.view_common import decision_detail
    row = {"features": {"underlying_receipt": {"sample_count": 0}}}
    _fixed_income_hold_terms(row, {}, "STRATEGY_NOT_VALIDATED:FI_SHADOW_PROVIDER_FLOW_DATE_OR_PERIOD_MISMATCH")
    assert row["signal"] == "NOT_EVALUATED" and "período de pago" in row["first_filter"]
    assert "features.underlying_receipt.sample_count" in [field.key for field in decision_detail(row)]

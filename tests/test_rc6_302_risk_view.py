"""The risk panel shows unpaid automatic ARS principal, independently of NAV."""
from datetime import datetime
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from be_paper_engine import PaperBroker, PaperStore
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX, PaperFundTerms, apply_paper_event
from rc6_trader_dashboard import routes, views_risk
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_rc6_fci_dashboard_receipts import receipt, render


STAMP = "2026-10-27T12:00:00+00:00"
BEFORE_PAYMENT = datetime.fromisoformat("2026-10-27T12:04:59+00:00")
NEXT_DAY = datetime.fromisoformat("2026-10-28T12:00:00+00:00")


@pytest.fixture
def book(tmp_path, monkeypatch):
    from scripts.porota_rootless_host import runtime_environments

    observer, dashboard = runtime_environments(
        {}, {"DASHBOARD_ACCESS_TOKEN": "fixture"}, "a" * 40, "b" * 40, provider="IOL_REST")
    for key in ("POROTA_RC6_MARKET_PROVIDER", "PAPER_DAILY_SOFT_STOP_PCT", "MAX_DAILY_LOSS_PCT",
                "PAPER_FCI_MAX_BUDGET_SHARE", "PAPER_FCI_TREASURY_POLICY"):
        assert dashboard[key] == observer[key]
        monkeypatch.setenv(key, dashboard[key])
    store = PaperStore(str(tmp_path / "funds.db"))
    broker = PaperBroker(store, initial_cash="200000", daily_loss_pct="2.5", daily_soft_stop_pct="2")
    with store.connect() as db:
        db.execute("""INSERT INTO paper_daily_risk VALUES
            ('2026-10-27','ARS','200000','2.5','5000','200000','0','READY',NULL,?,'test')""", (STAMP,))
    for symbol, amount, steps in (("PEND", "1000", 1), ("HELD", "1100", 3),
                                  ("PAY", "1200", 5), ("MANUAL", "1500", 0)):
        key = symbol if symbol == "MANUAL" else FCI_PARKING_PREFIX + "2026-10-27:" + symbol
        terms = PaperFundTerms(symbol, "FCI", "ARS", "FCI", "INMEDIATA",
                               "SYNTHETIC_EXACT_CLASS", paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT")
        broker.family_paper.subscribe_fund(terms, lifecycle_id=key, event_id=symbol + "-open",
                                           amount=amount, occurred_at=STAMP)
        stages = ("PENDING", "NAV_APPLIED", "SETTLED", "REDEEM_REQUESTED", "REDEEMED")
        for i, state in enumerate(stages[:steps], 1):
            apply_paper_event(store, lifecycle_id=key, event_id=f"{symbol}-{i}", family="FCI",
                              instrument=symbol, currency="ARS", to_state=state,
                              amount="1250" if state == "REDEEMED" else "0",
                              occurred_at=f"2026-10-27T12:0{i}:00+00:00")
    return store


def panel(html):
    section = BeautifulSoup(html, "html.parser").select_one("[data-fci-risk]")
    return {dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(" ", strip=True)
            for dt in section.select("dt")}


@pytest.mark.parametrize("path", ["/riesgo", "/riesgo/limites"])
def test_fci_reserve_as_of_payment_and_policy_at_query(book, monkeypatch, path):
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=BEFORE_PAYMENT))
    html, _ = routes.build_page(path, {}, book.path)
    data = panel(html)
    assert data["Suscripciones sin pago de rescate"] == "3"
    assert data["Pendiente de liquidar"] == "1.000,00 ARS"
    assert data["Principal de tenencias liquidadas"] == "1.100,00 ARS"
    assert data["Principal en rescate"] == "1.200,00 ARS"
    assert data["Principal reservado hasta el pago"] == "3.300,00 ARS"
    assert data["Presupuesto proyectado de riesgo"] == "4.000,00 ARS"
    assert data["Porción ocupada por FCI"] == "82,50 %"
    assert data["Tope de FCI para nuevas suscripciones"] == "50,00 %"
    assert data["Tope proyectado de principal FCI"] == "2.000,00 ARS"
    assert "La simulación aplica la política vigente" in html
    assert "Fechas de valuación" not in data
    with Store(book.path, now=NEXT_DAY) as db:
        p = Projection(db)
        after = panel(views_risk.fund_risk_panel(p))
        assert after["Principal en rescate"] == "0,00 ARS"
        assert after["Principal reservado hasta el pago"] == "2.100,00 ARS"
        assert after["Porción ocupada por FCI"] == "52,50 %"
        assert "27/10/2026" in after["Evaluación de referencia"]
        assert "28/10/2026" in after["Corte de fondos"]
        monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "1.5")
        assert panel(views_risk.fund_risk_panel(p))["Porción ocupada por FCI"] == "70,00 %"
        assert views_risk.fund_risk_panel(Projection(db, {"currency": "USD"})) == ""
        assert db.connection.execute("PRAGMA query_only").fetchone()[0] == 1
        assert db.connection.total_changes == 0


@pytest.mark.parametrize("invalid", ["future", "loss", "config", "policy", "provider"])
def test_unverified_budget_never_becomes_zero_or_available_cash(book, monkeypatch, invalid):
    with book.connect() as db:
        if invalid == "future":
            db.execute("UPDATE paper_daily_risk SET evaluated_at='2026-10-27T17:00:00+00:00'")
        if invalid == "loss":
            db.execute("UPDATE paper_daily_risk SET loss_budget='10000'")
    if invalid == "config":
        monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "NaN")
    if invalid == "policy":
        monkeypatch.setenv("PAPER_FCI_TREASURY_POLICY", "invalid")
    if invalid == "provider":
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    with Store(book.path, now=BEFORE_PAYMENT) as db:
        html = views_risk.fund_risk_panel(Projection(db))
        assert panel(html)["Principal reservado hasta el pago"] == "3.300,00 ARS"
        assert "Falta una base diaria" in html and "Porción ocupada" not in html


def test_nav_is_shown_separately_from_committed_principal(book, monkeypatch):
    import rc6_fund_paper_runtime as runtime

    with book.connect() as db:
        db.execute("""UPDATE paper_family_lifecycle_events
            SET detail_json=json_object('fci_entry_v1',json_object('schema',?)) WHERE event_id='HELD-open'""",
            (runtime.NATIVE_SCHEMA,))
    with Store(book.path, now=NEXT_DAY) as db:
        p = Projection(db)
        assert "Falta conciliar" in views_risk.fund_risk_panel(p)
        # Exercise the renderer with a dated mark returned by the verifier.
        monkeypatch.setattr(runtime, "validate_native_lifecycle", lambda *a: dict(
            state="SETTLED", paid=Decimal("1100"), value=Decimal("1132"), mark={"valuation_date": "2026-10-27"}))
        data = panel(views_risk.fund_risk_panel(p))
        assert data["Valor de tenencias y rescates a las últimas cuotapartes"] == "1.132,00 ARS"
        assert data["Fechas de valuación"] == "2026-10-27"
        assert data["Principal reservado hasta el pago"] == "2.100,00 ARS"
        assert data["Porción ocupada por FCI"] == "52,50 %"


@pytest.mark.parametrize("code,reason", [
    ("FCI_SHARED_RISK_RESERVE", "reservar capacidad de riesgo a otras familias"),
    ("FCI_TREASURY_NAV_DECLINING", "cuotaparte diaria verificada es menor"),
    ("FCI_TREASURY_POLICY_INVALID", "validar la política de tesorería"),
    ("FCI_TREASURY_SHARE_INVALID", "proporción del presupuesto de riesgo"),
    ("FCI_TREASURY_CLASS_UNVERIFIED", "acredita la clase"),
    ("FCI_TREASURY_CLASS_INELIGIBLE", "fuera de la política de tesorería"),
    ("FCI_TREASURY_AWAIT_SPOT", "apertura de la rueda spot"),
    ("FCI_TREASURY_KEEP_LIQUID", "Se conserva el fondo"),
    ("FCI_TREASURY_REVIEW_NAV_REQUIRED", "cuotaparte con fecha verificada"),
    ("FCI_TREASURY_EXIT_MANDATE", "mandato de tesorería"),
    ("FCI_TREASURY_EXIT_BUDGET", "tope de riesgo"),
    ("FCI_TREASURY_EXIT_NAV_EROSION", "por debajo del principal suscripto"),
])
def test_treasury_explains_decision_without_claiming_payment(receipt, code, reason):
    state = "REDEEM_REQUESTED" if "EXIT" in code else "HOLD"
    item = dict(symbol="FUND", code=code, state=state, real_routes_used=[])
    receipt.update(code=code, state=state, instrument_results=[item])
    page = render(receipt)
    assert reason in page.select_one("[data-fci-symbol='FUND']").get_text()
    assert "Rescate acreditado" not in page.get_text()


def test_treasury_review_needs_a_reason_and_payment_needs_a_verified_nav(receipt, monkeypatch):
    from rc6_fund_paper_strategy import NATIVE_PAPER_POLICY

    receipt.update(paper_policy=NATIVE_PAPER_POLICY["schema"])
    monkeypatch.delenv("PAPER_FCI_TREASURY_POLICY", raising=False)
    assert "Permanencia de 1 día hábil" in render(receipt).get_text()
    monkeypatch.setenv("PAPER_FCI_TREASURY_POLICY", "unsupported")
    assert "Falta verificar la política" in render(receipt).get_text()
    monkeypatch.setenv("PAPER_FCI_TREASURY_POLICY", "ARS_CLASSIC_T0_REVIEW_V1")
    policy = render(receipt).select_one("[data-fci-policy]").get_text()
    assert "fondos de dinero clásicos en ARS con rescate T+0" in policy
    assert "primera revisión" in policy and "cada nueva valuación" in policy
    assert "La solicitud mantiene el principal reservado" in policy
    assert "cuotaparte verificada de la fecha de rescate" in policy
    receipt.update(release=["c" * 40, "d" * 40])
    assert not render(receipt).select_one("[data-fci-policy]")


@pytest.mark.parametrize("fault", [
    "DELETE FROM paper_family_lifecycle_events WHERE event_id='HELD-open'",
    "UPDATE paper_family_lifecycle_events SET occurred_at='unknown' WHERE event_id='PEND-open'",
    "UPDATE paper_family_lifecycle SET ledger_total='0' WHERE instrument='HELD'",
    "UPDATE paper_family_lifecycle_events SET amount='0' WHERE event_id='PAY-5'",
])
def test_unreconciled_events_cannot_hide_unpaid_principal(book, fault):
    with book.connect() as db:
        db.execute(fault)
    with Store(book.path, now=NEXT_DAY) as db:
        html = views_risk.fund_risk_panel(Projection(db))
        assert "Falta conciliar" in html
        assert "Porción ocupada" not in html


def test_current_soft_stop_is_not_applied_to_historical_limits(book):
    with book.connect() as db:
        db.execute("UPDATE paper_daily_risk SET limit_pct='1.5',loss_budget='3000'")
    with Store(book.path, now=NEXT_DAY) as db:
        html = views_risk.fund_risk_panel(Projection(db))
        assert panel(html)["Presupuesto proyectado de riesgo"] == "4.000,00 ARS"
        assert "El principal ya alcanza o supera el tope" in html
        assert db.connection.execute("SELECT loss_budget FROM paper_daily_risk").fetchone()[0] == "3000"

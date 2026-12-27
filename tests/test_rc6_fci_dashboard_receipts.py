"""The native PAPER worker's bounded receipt is rendered without invented zeros."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from rc6_fund_paper_strategy import NATIVE_PAPER_POLICY
from rc6_trader_dashboard.views_trading import FCI_TICK_SQL, fund_paper_status


NOW = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)


@pytest.fixture
def receipt(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    return {"worker": "caucion_cash_sweep", "release": ["a" * 40, "b" * 40],
            "evaluated_at": (NOW - timedelta(seconds=2)).isoformat(),
            "real_routes_used": [], "state": "HOLD", "code": "FCI_NATIVE_INVENTORY_INVALID"}


def render(receipt, *, now=NOW):
    row = {"source": "PRODUCTION_PAPER", "event_at": (now - timedelta(seconds=1)).isoformat(),
           "detail": json.dumps(receipt)}
    p = SimpleNamespace(store=SimpleNamespace(query=lambda sql: [row]), now=now)
    return BeautifulSoup(fund_paper_status(p), "html.parser")


@pytest.mark.parametrize("state", ["NO_BARS_RETURNED", "READ_FAILED", None])
def test_nav_attempt_dashboard_contract_without_a_dated_nav(receipt, state):
    from scripts.rc6_dashboard_playwright_postdeploy import FCI_SOURCE_FIELDS, validate_fci_receipt_contract

    item = {"symbol": "FUND", "state": "HOLD", "real_routes_used": [], "code": "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN"}
    if state:
        item.update(nav_attempt_at=(NOW - timedelta(minutes=1)).isoformat(),
                    nav_attempt_stage="DAILY_BARS", nav_attempt_state=state)
        if state == "READ_FAILED":
            item["nav_attempt_reason"] = "FCI_DAILY_NAV_CONFLICTING_SAME_DATE"
    receipt.update(native_symbols=1, native_ars=1, instrument_results=[item])
    page = render(receipt)
    detail = page.select_one("[data-fci-symbol='FUND'] div[data-fci-nav-attempt-at]")
    assert bool(detail) == bool(state)
    assert not page.select_one("[data-fci-source]")
    observed = {"symbol": "FUND", "reason": item["code"]}
    if state:
        assert "Último intento" in detail.get_text() and state not in detail.get_text()
        assert ("cuotapartes incompatibles" if state == "READ_FAILED" else "sin barras") in detail.get_text()
        observed.update({k: detail.get("data-fci-" + k.replace("_", "-")) for k in FCI_SOURCE_FIELDS})
    actual = {"state": receipt["state"], "code": receipt["code"], "at": receipt["evaluated_at"],
              "native": "1", "ars": "1", "instruments": [observed]}
    validate_fci_receipt_contract(actual, receipt)
    if state:
        observed["nav_attempt_state"] = "BARS_OBSERVED"
        with pytest.raises(ValueError, match="SOURCE_CLOCKS_MISMATCH"):
            validate_fci_receipt_contract(actual, receipt)


@pytest.mark.parametrize("corrupt", [{"nav_attempt_at": NOW.isoformat()}, {"nav_attempt_reason": "PRIVATE_PROVIDER_DATA"},
                                    {"nav_attempt_stage": "ASSET_INFO"}, {"nav_attempt_state": ["PRIVATE_PROVIDER_DATA"]}])
def test_invalid_nav_attempt_is_not_republished_from_worker(receipt, corrupt):
    item = {"symbol": "FUND", "state": "HOLD", "real_routes_used": [], "code": "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN",
            "nav_attempt_at": (NOW - timedelta(minutes=1)).isoformat(), "nav_attempt_state": "NO_BARS_RETURNED",
            "nav_attempt_stage": "DAILY_BARS", **corrupt}
    receipt.update(native_symbols=1, native_ars=1, instrument_results=[item])
    page = render(receipt)
    assert page.select_one("[data-fci-symbol='FUND']") and not page.select_one("[data-fci-nav-attempt-at]")
    assert "PRIVATE_PROVIDER_DATA" not in str(page)


def test_missing_native_inventory_counts_retain_their_field_causes(receipt):
    page = render(receipt)
    panel = page.select_one("[data-fci-paper='FRESH']")
    assert "data-fci-native" not in panel.attrs
    assert "Los conteos no fueron medidos" in page.get_text()
    cards = page.select(".metric-card")
    assert len(cards) == 3
    assert "lectura válida del inventario nativo" in cards[0].get_text()
    assert "moneda observada por IOL" in cards[1].get_text()
    assert "lectura del mandato de clase y canal" in cards[2].get_text()
    assert "FCI_NATIVE_INVENTORY_INVALID" not in page.get_text()


def test_measured_empty_inventory_is_a_zero_not_missing_evidence(receipt):
    receipt.update(code="FCI_NATIVE_INVENTORY_EMPTY", native_symbols=0, native_ars=0, mandated_classes=0,
                   instrument_results=[], paper_policy=NATIVE_PAPER_POLICY["schema"])
    page = render(receipt)
    assert page.select_one("[data-fci-native='0'][data-fci-ars='0'][data-fci-mandates='0']")
    assert [card.select_one(".metric-value").get_text(strip=True) for card in page.select(".metric-card")] == ["0"] * 3
    assert "0 resultados de símbolos" in page.get_text()
    assert "Inventario publicado: 0 símbolos; 0 en ARS" in page.get_text()
    assert "Son supuestos PAPER" in page.get_text()


def test_native_results_above_legacy_size_keep_per_symbol_reasons_and_policy(receipt):
    receipt.update(native_symbols=12, native_ars=12, mandated_classes=0,
                   state="NAV_MARKED", code="FCI_NATIVE_PAPER_NAV_MARKED", paper_policy=NATIVE_PAPER_POLICY["schema"],
                   instrument_results=[{"symbol": f"FUND{i}", "state": "HOLD", "real_routes_used": [],
                                        "code": "FCI_NATIVE_REDEMPTION_TERM_UNPUBLISHED"} for i in range(12)])
    assert 1000 < len(json.dumps(receipt).encode()) < 32768
    assert "32768" in FCI_TICK_SQL
    page = render(receipt)
    assert page.select_one("[data-fci-state='NAV_MARKED']")
    assert len(page.select("[data-fci-symbol]")) == 12
    assert "12 resultados de símbolos" in page.get_text()
    assert "plazo de rescate acreditado para este símbolo y moneda" in page.get_text()
    policy = page.select_one("[data-fci-policy]")
    assert policy["data-fci-policy"] == NATIVE_PAPER_POLICY["schema"]
    assert "no términos comerciales del bróker" in policy.get_text()
    receipt["instrument_results"][0]["real_routes_used"] = ["ORDER"]
    assert render(receipt).select_one("[data-fci-paper='NO_VERIFICADO']")


def test_unknown_policy_does_not_display_the_current_version_assumptions(receipt):
    receipt.update(paper_policy="rc6.fci.native-paper-policy.foreign", native_symbols=1, native_ars=1)
    page = render(receipt)
    assert not page.select("[data-fci-policy]")
    assert "esta versión no puede interpretar" in page.get_text()


def test_native_source_clocks_and_zero_day_redemption_are_kept_distinct(receipt):
    symbol = {"symbol": "FUND", "state": "HOLD", "real_routes_used": [],
              "code": "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING", "source": "IOL_REST_NATIVE_DAILY_NAV",
              "nav_valuation_date": "2026-12-04", "nav_known_at": "2026-12-05T13:00:00+00:00",
              "last_read_at": "2026-12-08T15:00:00+00:00", "redemption_business_days": 0,
              "redemption_known_at": "2026-12-05T14:00:00+00:00"}
    receipt.update(native_symbols=1, native_ars=1, instrument_results=[symbol])
    page = render(receipt)
    fields = page.select_one("[data-fci-symbol='FUND'] [data-fci-source]")
    assert fields["data-fci-nav-known-at"] == symbol["nav_known_at"]
    assert fields["data-fci-last-read-at"] == symbol["last_read_at"]
    assert fields["data-fci-redemption-business-days"] == "0"
    assert "Primera recepción del valor" in fields.get_text()
    assert "Última consulta del histórico" in fields.get_text()
    symbol["nav_known_at"] = (NOW + timedelta(seconds=1)).isoformat()
    invalid = render(receipt)
    assert not invalid.select("[data-fci-nav-known-at]")
    assert "Falta la primera recepción válida" in invalid.get_text()
    assert invalid.select_one("[data-fci-redemption-business-days='0']")


def test_same_day_subscription_shows_waiting_for_its_valuation_date(receipt):
    code = "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV"
    receipt.update(state="SUBSCRIBE_REQUESTED", code=code, native_symbols=1, native_ars=1,
                   instrument_results=[{"symbol": "FUND", "state": "SUBSCRIBE_REQUESTED",
                                        "code": code, "real_routes_used": [],
                                        "lifecycle_state": "SUBSCRIBE_REQUESTED",
                                        "expected_valuation_date": "2026-12-09"}])
    page = render(receipt)
    assert page.select_one(f"[data-fci-paper='FRESH'][data-fci-code='{code}']")
    detail = page.select_one("[data-fci-symbol='FUND']").get_text(" ", strip=True)
    assert "Suscripción solicitada" in detail
    assert "después del cierre" in detail
    assert "Fecha de valuación pendiente 2026-12-09" in detail


def test_same_day_close_shows_value_first_receipt_and_native_clock(receipt):
    now = datetime.fromisoformat("2026-12-09T19:15:00-03:00")
    receipt.update(evaluated_at=(now - timedelta(seconds=2)).isoformat(), state="SETTLED", code="FCI_NATIVE_PAPER_SETTLED",
                   native_symbols=1, native_ars=1, instrument_results=[{
                       "symbol": "IOLCAMA", "state": "SETTLED", "code": "FCI_NATIVE_PAPER_SETTLED",
                       "real_routes_used": [], "source": "IOL_REST_NATIVE_DAILY_NAV",
                       "nav_valuation_date": "2026-12-09", "nav_value": "12.830271",
                       "nav_provider_at": "2026-12-09T19:06:00-03:00",
                       "nav_known_at": "2026-12-09T19:10:00-03:00",
                       "last_read_at": "2026-12-09T19:12:00-03:00",
                   }])
    detail = render(receipt, now=now).select_one("[data-fci-symbol='IOLCAMA'] div[data-fci-source]")
    assert detail["data-fci-nav-value"] == "12.830271"
    assert detail["data-fci-nav-provider-at"] == "2026-12-09T19:06:00-03:00"
    assert detail["data-fci-nav-known-at"] == "2026-12-09T19:10:00-03:00"
    assert detail["data-fci-last-read-at"] == "2026-12-09T19:12:00-03:00"


def test_provenance_rejection_is_specific_and_read_only(receipt):
    code = "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV"
    receipt.update(state="SUBSCRIBE_REQUESTED", code=code, native_symbols=1, native_ars=1,
                   instrument_results=[{"symbol": "FUND", "state":"SUBSCRIBE_REQUESTED",
                       "code":code, "real_routes_used":[], "nav_attempt_at":receipt["evaluated_at"],
                       "nav_attempt_stage":"DAILY_BARS", "nav_attempt_state":"READ_FAILED",
                       "nav_attempt_reason":"FCI_DAILY_NAV_PROVENANCE_INVALID"}])
    assert "hora de origen de la cuotaparte" in render(receipt).get_text(" ", strip=True)


def test_due_redemption_distinguishes_waiting_for_nav_from_waiting_for_the_window(receipt):
    code = "FCI_NATIVE_PAPER_REDEMPTION_WAITING_NAV"
    receipt.update(state="REDEEM_REQUESTED", code=code, native_symbols=1, native_ars=1,
                   instrument_results=[{"symbol": "FUND", "state": "REDEEM_REQUESTED",
                                        "code": code, "real_routes_used": [],
                                        "lifecycle_state": "REDEEM_REQUESTED",
                                        "expected_valuation_date": "2026-12-08",
                                        "redemption_due_date": "2026-12-08",
                                        "redemption_earliest_settlement_date": "2026-12-09"}])
    page = render(receipt)
    detail = page.select_one("[data-fci-symbol='FUND']").get_text(" ", strip=True)
    assert "El efectivo espera la cuotaparte de su fecha de valuación" in detail
    assert "Primera fecha posible de acreditación PAPER 2026-12-09" in detail

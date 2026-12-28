from decimal import Decimal

import rc6_published_cost_diagnostics as costs


def test_personal_tax_is_out_of_scope_without_configuration(monkeypatch):
    monkeypatch.delenv("PAPER_GAIN_TAX_RATE", raising=False)
    result = costs.published_cost_diagnostic(Decimal("100"))
    assert result == {
        "state": "NOT_APPLICABLE",
        "rate": None,
        "amount": "0",
        "effect": "PERSONAL_TAXES_OUT_OF_SCOPE",
        "published_costs_source": "au_fee_schedule",
    }


def test_personal_tax_environment_cannot_bind_published_costs(monkeypatch):
    monkeypatch.setenv("PAPER_GAIN_TAX_RATE", "0.35")
    result = costs.published_cost_diagnostic(Decimal("100"))
    assert result["state"] == "NOT_APPLICABLE"
    assert result["amount"] == "0"
    assert result["effect"] == "PERSONAL_TAXES_OUT_OF_SCOPE"
    assert result["published_costs_source"] == "au_fee_schedule"


def test_take_profit_diagnostic_does_not_change_execution():
    result = costs.net_take_profit("100", "105", "10", "1", "1", "1")
    assert result["effect"] == "DIAGNOSTIC_ONLY"
    assert result["state"] == "PARTIAL"
    assert Decimal(result["net_pnl_after_published_costs"]) == Decimal("48")
    assert result["published_costs_note"]["effect"] == "PERSONAL_TAXES_OUT_OF_SCOPE"
    assert "net_pnl_known" not in result


def test_unverified_settlement_diagnostic_stays_fail_closed():
    assert costs.settlement_diagnostic("A-24HS", None, "PENDING_CONFIRMATION", None) == {
        "state": "PENDING_CONFIRMATION", "available_at": None,
        "basis": "PENDING_CONFIRMATION", "effect": "FAIL_CLOSED",
    }

from pathlib import Path

from be_paper_engine import PaperBroker, PaperStore
from cf_sale_settlement import modeled_sale_settlement, validated_sale_settlement


# Bare PaperBroker remains guarded too: _open() requires DailyRisk for the
# concurrent-risk budget, so the canonical 2.5% hard limit is not optional.
def test_isolated_broker_keeps_canonical_daily_risk_guard(tmp_path):
    broker = PaperBroker(PaperStore(str(tmp_path / 'isolated.db')))
    assert broker.daily_risk is not None
    assert str(broker.daily_risk.limit_pct) == '2.5'
    assert broker.economics_mode == 'REPORT_ONLY'


def test_runtime_explicitly_builds_daily_risk_and_defaults_economics_to_report_only(tmp_path, monkeypatch):
    from bv_paper_runtime import broker_from_environment
    monkeypatch.delenv('PAPER_ECONOMIC_GATE_MODE', raising=False)
    monkeypatch.setenv('MAX_DAILY_LOSS_PCT', '2.5')
    monkeypatch.setenv('PAPER_DAILY_SOFT_STOP_PCT', '1.5')
    broker = broker_from_environment(PaperStore(str(tmp_path / 'runtime.db')),
                                     clock_fn=lambda: '2026-09-07T11:00:00-03:00',
                                     session_policy=None, require_supervisor=False)
    assert broker.economics_mode == 'REPORT_ONLY'
    assert broker.daily_risk is not None
    assert str(broker.daily_risk.limit_pct) == '2.5'
    assert str(broker.daily_risk.soft_limit_pct) == '1.5'


def test_t1_pending_confirmation_never_releases_cash_by_inferred_clock():
    traded = '2026-09-04T16:00:00-03:00'
    assert modeled_sale_settlement('A-24HS', traded) is None
    assert modeled_sale_settlement('T+1', traded) is None
    assert validated_sale_settlement('A-24HS', traded, None, 'PENDING_CONFIRMATION') is None
    # This is deliberately independent of how many days have elapsed: this
    # function validates evidence, not the current clock.
    assert validated_sale_settlement('T+1', traded, None, 'PENDING_CONFIRMATION') is None


def test_source_keeps_real_money_blocked():
    import _version
    assert _version.MODE == 'PRODUCTION_PAPER'
    assert _version.EXECUTION == 'SIMULATED'
    assert _version.REAL_ORDER_CAPABILITY == 'BLOCKED'


def test_retired_economic_setting_is_rejected_not_live_alias(tmp_path, monkeypatch):
    import pytest
    from bv_paper_runtime import broker_from_environment
    from porota_mode_manager import paper_settings
    from rc6_runtime_default_contract import recorded_economics_mode

    store = PaperStore(str(tmp_path / "reject-retired-economic-setting.db"))
    for bad in ("SHADOW", "UNREVIEWED"):
        with pytest.raises(ValueError, match="PAPER_ECONOMIC_GATE_MODE"):
            PaperBroker(store, economics_mode=bad)
        monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE", bad)
        with pytest.raises(ValueError, match="PAPER_ECONOMIC_GATE_MODE"):
            broker_from_environment(store)
        # Frozen manager emits an explicit new setting, not an alias for
        # manually supplying the archived token to the runtime.
        assert paper_settings({"PAPER_ECONOMIC_GATE_MODE": bad})["PAPER_ECONOMIC_GATE_MODE"] == "REPORT_ONLY"
    assert recorded_economics_mode("SHADOW") == "SHADOW"
    assert recorded_economics_mode("REPORT_ONLY") == "REPORT_ONLY"
    assert recorded_economics_mode("UNREVIEWED") is None

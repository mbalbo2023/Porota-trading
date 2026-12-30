from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def test_active_dashboard_has_no_selector_timing_reader_or_fields():
    # Guard the exact callsites across all active dashboard modules. No new
    # measurement or read of historical timing just because a page is opened.
    for path in (ROOT / "rc6_trader_dashboard").glob("*.py"):
        contents=path.read_text(encoding="utf8")
        assert "paper_selector_timing" not in contents, path.name
        assert "selector_timing." not in contents, path.name
        assert "selector_wall_seconds" not in contents, path.name
        assert "selector_cpu_seconds" not in contents, path.name


def test_capacity_details_ignore_legacy_timing_without_erasing_worker_and_financial_fields():
    from rc6_trader_dashboard.view_common import CAPACITY_DETAIL, PERFORMANCE, PERFORMANCE_DETAIL
    row={"engine":"SCALPING","selector_timing":{"state":"OBSERVED","selector_wall_seconds":1,
                                                  "selector_cpu_seconds":.5},
         "paper_worker":{"state":"RUNNING","as_of":"2026-12-29T18:00:00+00:00",
                         "batch_limit":8,"selected":2,"successful":1}}
    keys={field.key for field in CAPACITY_DETAIL(row)}
    assert not any(key.startswith("selector_timing.") for key in keys)
    assert "paper_worker.state" in keys and "paper_worker.batch_limit" in keys
    assert {"net_pnl","costs","profit_factor"} <= {field.key for field in PERFORMANCE}
    assert {"gross_pnl","drawdown","win_rate"} <= {field.key for field in PERFORMANCE_DETAIL}


def test_system_evidence_renders_selector_functional_receipt_without_timing_access(monkeypatch):
    from rc6_trader_dashboard import views_system

    class Projection:
        runtime={}
        release_evidence=({},None)

        @property
        def paper_selector_timing(self):
            raise AssertionError("legacy selector timing is forbidden in live rendering")

        def paper_selection_worker(self):
            return {"state":"RUNNING","source":"TEST_FIXTURE",
                    "as_of":"2026-12-29T18:00:00+00:00",
                    "age_seconds":2,"freshness":"FRESH"}

    monkeypatch.setattr(views_system,"_real_order_receipt",lambda *args: ("TEST_PAPER_ZERO_RECEIPT",None))
    html=views_system.render(Projection(),"sistema","evidencia")
    assert "TEST_PAPER_ZERO_RECEIPT" in html and "Selector operativo PAPER" in html
    assert "TEST_FIXTURE" in html and "Timing del selector" not in html

"""Reproduce the multi-day, truncated wire and the postflight navigation boundary."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

import rc6_iol_daily_eod as daily
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from rc6_iol_daily_bar import valid_normalization_diagnostic
from scripts import rc6_dashboard_playwright_postdeploy as dashboard

DAY = date(2026, 12, 11)
START = datetime.fromisoformat("2026-12-10T11:00:00-03:00")
HOLD = "IOL_EOD_PREVIOUS_DATE_INTRADAY_IN_ENVELOPE"
ORIGINAL = "http://localhost/analitica/salidas"
NEXT = ORIGINAL + "?q=private&offset=10"


def wire(symbol, count, *, shift=0, repeat=False, wrong_count=False):
    client = object.__new__(IOLRestReadOnly)
    seen = []
    def get(path, params):
        seen.append(params)
        return dict(symbol=symbol, market="BCBA", total_bars=count + int(wrong_count),
                    bars=[dict(date=(START.date()+timedelta(days=shift)).isoformat(), time=int((START + timedelta(days=shift, seconds=0 if repeat else i)).timestamp()),
                               open=100, high=101, low=99, close=100, volume=1) for i in range(count)])
    client._get = get
    with pytest.raises(IOLRestError) as caught:
        daily.read_session_envelope(client, symbol, "BCBA", DAY)
    assert len(seen) == 1
    diag = caught.value.normalization_diagnostic
    assert valid_normalization_diagnostic(diag)
    assert diag["row_count"] == count and diag["bar_layout"]["scanned_rows"] == 366
    return str(caught.value), diag


@pytest.mark.parametrize("symbol,rows", [("AL30", 3088), ("AL35", 1133), ("AO29", 1251), ("BMA", 1492)])
def test_previous_session_can_fill_diagnostic_sample_without_evidence_of_target(symbol, rows):
    reason, diag = wire(symbol, rows)
    assert reason == diag["specific_validation_reason"] == HOLD
    assert reason in daily.NORMALIZATION_FAILURES and diag["bar_layout"]["truncated"]
    assert diag["bar_layout"]["dates"][0]["valuation_date"] == "2026-12-10"


@pytest.mark.parametrize("kwargs", [{"repeat": True}, {"shift": -1}, {"wrong_count": True}])
def test_no_granularity_inference_on_repeated_clock_wrong_window_or_bad_count(kwargs):
    assert wire("BMA", 1492, **kwargs)[0] == "IOL_REST_HISTORICAL_RESPONSE_UNVERIFIED"


def test_preserve_direct_target_evidence():
    assert wire("BMA", 1492, shift=1)[0] == daily.INTRADAY


class Page:
    url = ORIGINAL
    def goto(self, url, **kwargs):
        self.url = url
        return SimpleNamespace(status=200, ok=True, url=url)


@pytest.mark.parametrize("stop", ["click", "response", "rows", None])
def test_pagination_restores_initial_context_and_cannot_hide_failure(monkeypatch, stop):
    page = Page()
    row = {"path": "/analitica/salidas", "controls": {"pagination": "NO_NEXT_PAGE"}}
    link = SimpleNamespace(get_attribute=lambda name: NEXT)
    findings = []
    def click(current, _, target, proof):
        current.url = target
        proof["stage"] = "CLICK"
        if stop == "click":
            raise TimeoutError("sensitive input")
        proof.update(stage="VIEW", get_status=503 if stop=="response" else 200)
        return SimpleNamespace(ok=stop!="response", status=proof['get_status'], url=target)
    def details(page, deadline):
        if stop == "rows":
            raise TimeoutError("private detail")
        return {"unverified_labels": {"unexplained": 0}}
    monkeypatch.setattr(dashboard, "click_document", click)
    monkeypatch.setattr(dashboard, "audit_row_details", details)
    def run():
        dashboard._audit_next_page(page, link, ORIGINAL, row, SimpleNamespace(evaluate=lambda _: {}), findings, 100)
    if stop in ("click", "rows"):
        with pytest.raises(TimeoutError):
            run()
    else:
        run()
    assert page.url == ORIGINAL and row["pagination_event"]["restored"]
    assert row["controls"]["pagination"] == ("BLOQUEADO" if stop else "CHECKED")
    assert row["pagination_event"]["stage"] == {"click":"CLICK", "response":"VIEW", "rows":"DETAILS", None:"COMPLETE"}[stop]
    assert "sensitive" not in str(row) and "private" not in str(row)
    if stop == "response":
        assert row["pagination_event"]["get_status"] == 503

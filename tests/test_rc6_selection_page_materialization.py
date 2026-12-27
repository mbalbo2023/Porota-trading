"""Operational PAPER tables count/filter/sort all, decorate only visible rows."""
from datetime import datetime, timezone
from types import SimpleNamespace
import copy
import pytest
from rc6_trader_dashboard import datasets

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
STAMP = NOW.isoformat()


def projection(count=2000, *, offset=0, filters=None, examples=True):
    rows = []
    for i in range(count):
        rows.append({"identity": [f"T{i:05}", "ACCIONES" if i % 2 else "BONOS",
                                  "BYMA", "ARS" if i % 3 else "USD", "A-24HS"],
                     "state": ("HOT", "WARM", "DISCOVERY")[i % 3], "strategy": "EQUITY_SPOT",
                     "rank": i // 3 + 1, "entry_authority": False,
                     "strategy_source_at": STAMP, "rejection_reason": ["SCANNER_CAPACITY", "DISCOVERY_ONLY"] if i % 2 else [],
                     "prospective_hot": i % 4 == 0,
                     "capacity_rejection": "SHARED_BUDGET_EXHAUSTED" if i % 2 else None,
                     "promoted_at": STAMP if i % 5 == 0 else None,
                     "rank_components": {"depth_paper_multiple": {"status": "VERIFIED_INPUT","p50": "2","samples": 5}}})
    plans = {}
    measurements = {}
    for name, sample in (("EQUITY_SPOT", rows[:count//2]), ("SCALPING", rows[count//2:])):
        plans[name] = {"telemetry": sample, "selected": [row["identity"] for row in sample],
                       "opened_priority": [row["identity"] for row in sample[::50]],
                       "capacity": {"safe_limit": 400}, "preopen_digest": "a"*64}
        m = {"evaluated": len(sample), "retained": len(sample), "with_reasons": sum(bool(r["rejection_reason"]) for r in sample)}
        if examples:
            m.update(exclusion_examples=[r for r in sample if r["rejection_reason"]][:20],
                     event_examples=[r for r in sample if r["promoted_at"]][:5])
        measurements[name] = m
    report = {"engines": plans, "as_of": STAMP,
              "selection_measurements": {"plans": measurements, "missing_plans": []}}
    return SimpleNamespace(offset=offset, filters=filters or {}, now=NOW, market_provider="IOL_REST",
        paper_selection={"state": "PAPER_OPERATIONAL_SELECTION", "report": report,
                         "pointer": {"generation_id": "b"*64}, "manifest": {"configuration_fingerprint": "c"*64}})


@pytest.mark.parametrize("kind,offset,filters,expected_total", [
    ("opportunities", 0, {}, 2000),
    ("opportunities", 13, {"family": "BONOS"}, 1000),
    ("opportunities", 9000, {}, 2000),
    ("discovery", 7, {"state": "DISCOVERY"}, 666),
    ("tradeability", 0, {"q": "T0012"}, 10),
    ("tradeability", 0, {"q": "MISSING"}, 0),
    ("exclusions", 17, {}, 40),
    ("events", 8, {}, 10),
])
def test_materializes_only_the_filtered_sorted_visible_page(monkeypatch, kind, offset, filters, expected_total):
    p = projection(offset=offset, filters=filters)
    before = copy.deepcopy(p.paper_selection)
    monkeypatch.setattr(datasets, "open_capacity_gap", lambda *_: "NO_OPEN")
    observed = []
    monkeypatch.setattr(datasets, "freshness", lambda stamp, now: observed.append(stamp) or "FRESH")
    page = datasets.selection_rows(p, kind)
    assert page.total == expected_total
    assert len(page.rows) == min(10, max(0, expected_total-offset))
    assert len(observed) == len(page.rows)
    assert all(row["entry_authority"] is False and row["mode"] == "PRODUCTION_PAPER" for row in page.rows)
    assert p.paper_selection == before  # no input mutation or cached decorated list


def test_global_stable_sort_and_historical_sample_semantics(monkeypatch):
    monkeypatch.setattr(datasets, "open_capacity_gap", lambda *_: "NO_OPEN")
    p = projection(count=100, offset=5, examples=False)
    raw = [r for plan in p.paper_selection["report"]["engines"].values() for r in plan["telemetry"]]
    expected = sorted(raw, key=lambda r: ({"HOT":0,"WARM":1,"DISCOVERY":2}.get(r["state"],3),
                                          r["rank"] or 10**9,r["identity"][0]))
    page = datasets.selection_rows(p, "opportunities")
    assert [row["symbol"] for row in page.rows] == [r["identity"][0] for r in expected[5:15]]
    events = datasets.selection_rows(p, "events")
    assert events.total == 20 and [row["symbol"] for row in events.rows] == [
        r["identity"][0] for r in raw if r["promoted_at"]][5:15]
    assert "entry_authority=false" in events.reason


def test_malformed_structural_rows_ignored_and_cross_plan_duplicate_order_is_stable(monkeypatch):
    monkeypatch.setattr(datasets, "open_capacity_gap", lambda *_: "NO_OPEN")
    p = projection(count=6, examples=False)
    plans = p.paper_selection["report"]["engines"]
    first = plans["EQUITY_SPOT"]["telemetry"][0]
    duplicate = copy.deepcopy(first)
    first["candidate_clock_detail"] = "first_engine"
    duplicate["candidate_clock_detail"] = "second_engine"
    plans["EQUITY_SPOT"]["telemetry"][:0] = [None, "bad", {}, {"identity": ["BAD"]}]
    plans["SCALPING"]["telemetry"].insert(0, duplicate)
    old_source = copy.deepcopy(p.paper_selection)
    page = datasets.selection_rows(p, "opportunities")
    assert page.total == 7  # Cross-engine duplicate is two observations, not one contract.
    duplicates = [r for r in page.rows if r["symbol"] == first["identity"][0]]
    assert [r["engine"] for r in duplicates] == ["EQUITY_SPOT", "SCALPING"]
    assert [r["candidate_clock_detail"] for r in duplicates] == ["first_engine", "second_engine"]
    assert p.paper_selection == old_source


@pytest.mark.parametrize("kind", ["opportunities", "discovery", "tradeability", "events", "exclusions"])
def test_empty_measured_and_unmeasured_totals_remain_distinct(monkeypatch, kind):
    monkeypatch.setattr(datasets, "open_capacity_gap", lambda *_: "NO_OPEN")
    p = projection(count=0, examples=True)
    measured = datasets.selection_rows(p, kind)
    assert measured.total == 0 and measured.state == "AVAILABLE" and measured.rows == []
    p.paper_selection["report"].pop("selection_measurements")
    legacy = datasets.selection_rows(p, kind)
    assert legacy.total is None and legacy.state == datasets.UNKNOWN and legacy.rows == []


@pytest.mark.parametrize("field,value", [
    ("rejection_reason", ["VALID", 123]), ("rejection_reason", None),
    ("rank_components", ["unexpected"]), ("rank_components", {"depth_paper_multiple": ["unexpected"]}),
    ("capacity_rejection", ["unexpected"]), ("state", ["unexpected"]), ("rank", "unexpected"),
    ("identity", ["T1999", "ACCIONES", "BYMA", {"bad": 1}, "A-24HS"]),
])
def test_hidden_malformed_renderer_field_is_fail_closed_not_a_fabricated_total(monkeypatch, field, value):
    p = projection(count=40, filters={"q": "T00000"}, examples=False)
    p.paper_selection["report"]["engines"]["SCALPING"]["telemetry"][-1][field] = value
    monkeypatch.setattr(datasets, "open_capacity_gap", lambda *_: "NO_OPEN")
    monkeypatch.setattr(datasets, "freshness", lambda *_: pytest.fail("invalid full source was decorated"))
    result = datasets.selection_rows(p, "opportunities")
    assert result.rows == [] and result.total is None and result.state == datasets.UNKNOWN
    assert result.reason == "Telemetría de selección PAPER inválida · campos de detalle no verificables; no se acredita el total."

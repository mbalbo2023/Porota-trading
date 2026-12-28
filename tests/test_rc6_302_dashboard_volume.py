"""#1093, 15 Dec. Replay counts, never the production ledger or provider data."""
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import yaml

from be_paper_engine import PaperStore
from cd_spot_ledger import partition
import cf_intraday_scalping as scalping
from cg_paper_workspace import artifact_root
import rc6_scalping_retrospective as retrospective
from scripts import rc6_dashboard_playwright_postdeploy as visual
from tests.ci_trader_terminal_browser import daily_volume_fixture
from tests.test_rc6_scalping_retrospective import AT, KEYS, assert_accounted, comparison


def test_daily_plan_uses_the_installed_reader_and_detects_missing_index(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    assert daily_volume_fixture(path, AT) == {
        "paper_positions": 174, "paper_fills": 398, "paper_decisions": 40318, "trade_gate_evaluations": 40318}
    target = visual.SEMANTIC_PATH + "?kind=daily_hold_plan"
    args = visual.semantic_request(urlsplit(target))
    with pytest.raises(ValueError, match="SOURCE_REQUEST_SCOPE"):
        visual.semantic_request(urlsplit(target + "&sql=select"))
    observed = json.loads(subprocess.check_output([sys.executable, "-B", "-c", visual.SOURCE_PROBE, *args]))
    visual.check_daily_hold_plan(observed)
    with pytest.raises(ValueError, match="DAILY_HOLD_PLAN_UNVERIFIED"):
        visual.check_daily_hold_plan({**observed, "indexed": {"paper_decisions": True}})
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        sales = [partition(db, row)[1] for row in db.execute("SELECT * FROM paper_positions")]
        assert sum(len(parts) == 2 for parts in sales) == 50
        assert sum(int(sale["net_pnl"]) for parts in sales for sale in parts) == 348
        db.execute("DROP INDEX idx_gate_hold_session")
    # The full-session economic index is an independent valid access path.
    # Losing the partial index alone must not be misreported as a SQL scan.
    observed = visual.daily_hold_plan(path, now=AT)
    visual.check_daily_hold_plan(observed)
    with sqlite3.connect(path) as db:
        db.execute("DROP INDEX idx_gate_economic_session")
        db.execute("DROP INDEX idx_decision_hold_session")
    observed = visual.daily_hold_plan(path, now=AT)
    assert observed["access"] == {"paper_decisions": "SCAN", "trade_gate_evaluations": "SCAN"}
    with pytest.raises(ValueError, match="DAILY_HOLD_PLAN_UNVERIFIED"):
        visual.check_daily_hold_plan(observed)


@pytest.mark.parametrize("sent", [True, False])
def test_menu_timeout_preserves_only_first_attempt_metrics(monkeypatch, sent):
    origin, target = "https://fixture.local/home", "https://fixture.local/close?filter=private"
    page, link = Mock(url=origin), Mock()
    page.goto.return_value = Mock(status=200, url=origin)
    link.count.return_value = 1
    link.get_attribute.return_value = target
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(visual, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def click(page, link, target, proof):
        listener = page.on.call_args.args[1]
        request = Mock(method="GET", frame=page.main_frame, url=target if sent else target + "&other=private")
        request.is_navigation_request.return_value = True
        if page.on.call_count == 1:
            proof.update(stage="GET_RESPONSE", click_ms=41)
            clock.now = .042
            listener(request)
            clock.now = 10
            raise TimeoutError("private message")
        assert "request_ms" not in proof
        clock.now += .023
        proof.update(stage="VIEW", click_ms=23)
        return "retried"

    monkeypatch.setattr(visual, "click_document", click)
    proof = {}
    assert visual.menu_document(page, link, target, proof, TimeoutError) == "retried"
    assert proof["retry_after"] == {"stage": "GET_RESPONSE", "click_ms": 41, "attempt_ms": 10000,
                                    **({"request_ms": 42} if sent else {})}
    assert proof["attempt_ms"] == 23 and "private" not in json.dumps(proof)
    assert page.on.call_args_list == page.remove_listener.call_args_list


@pytest.mark.parametrize("stage", ["CLICK", "DIALOG", "LABEL_AUDIT"])
def test_detail_failure_stays_red_even_after_modal_opened(monkeypatch, stage):
    # The release image runs pytest without the browser dependency. Chromium
    # exercises the real DOM separately in ci_trader_terminal_browser.py.
    api = SimpleNamespace(Error=TimeoutError, TimeoutError=TimeoutError)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    page, buttons, button, dialog = Mock(), Mock(), Mock(), Mock()
    page.locator.side_effect = [buttons, dialog]
    snapshot = {"targets": ["row-1-dialog"], "tables": [{"rows": 1, "triggers": 1, "invalid_rows": 0}],
                "unscoped_rows": 0, "other_tables": 0}
    buttons.evaluate_all.return_value = snapshot.copy()
    buttons.nth.return_value = button
    button.evaluate.return_value = True
    if stage == "CLICK":
        button.click.side_effect = TimeoutError("private selector")
        buttons.evaluate_all.side_effect = [snapshot.copy(), {"trigger": True, "enabled": False, "modal": False}]
    elif stage == "DIALOG":
        button.evaluate.side_effect = [{"error": "MISSING_TARGET"}, True]
    else:
        dialog.evaluate.side_effect = TimeoutError("private content")
        button.evaluate.side_effect = [dict(layout=True, fields=True, label=True, dailyRisk=False), True]
    result = visual.audit_row_details(page, float("inf"))
    failure = result["first_failure"]
    assert failure["stage"] == stage and failure["row"] == 1 and failure["elapsed_ms"] >= 0
    assert failure["reason"] == ("MISSING_TARGET" if stage == "DIALOG" else "TIMEOUT")
    assert "private" not in json.dumps(result)
    button.click.assert_called_once_with(timeout=1_200, no_wait_after=True)
    assert buttons.evaluate_all.call_count == (2 if stage == "CLICK" else 1)
    if stage == "LABEL_AUDIT":
        assert all(result[key] == result["available"] for key in visual.DETAIL_CHECKS)
        checks = dict.fromkeys(("primary_destinations_match", "subview_destinations_match",
                                 "active_primary", "active_subview"), True)
        totals = {key: result[key] for key in ("available", *visual.DETAIL_CHECKS)}
        clean = {**totals, "daily_risk_contract": True}
        receipt = dict(paper_only_navigation=dict(visual.RETIRED_PRESENTATION),
                       menu_navigation_count=len(visual.CANONICAL_PATHS), first_page_details=totals,
                       tablet_first_page_details=totals, selected_identity=dict(state="CHECKED", routes=[{"details": totals}] * 4),
                       routes=[dict(path=path, menus=checks, first_page_details=clean, tablet_first_page_details=clean)
                               for path in visual.CANONICAL_PATHS])
        receipt["routes"][0]["first_page_details"] = {**clean, "first_failure": failure}
        with pytest.raises(ValueError, match="DASHBOARD_DETAIL_COVERAGE_INCOMPLETE"):
            visual.require_full_coverage(receipt)


def test_chromium_impact_includes_upstream_producers():
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/porota-predeploy-v2.yml"
    steps = yaml.safe_load(workflow.read_text())["jobs"]["artifact-gate"]["steps"]
    run, = (step["run"] for step in steps if step.get("id") == "trader_browser")
    guard = run.replace("\\\n", " ").split("git diff --quiet", 1)[1].split("; then", 1)[0]
    args = shlex.split(guard)
    assert args[:3] == ["$BASE_SHA", "$CANDIDATE_SHA", "--"]
    paths = set(args[3:])
    assert {"rc6_trader_dashboard", "scripts/rc6_dashboard_playwright_postdeploy.py",
            "tests/ci_trader_terminal_browser.py", "be_paper_engine.py", "bf_production_paper_observer.py",
            "rc6_iol_market_gateway.py", "cf_intraday_scalping.py", "rc6_dynamic_universe",
            "rc6_performance", "rc6_paper_retrospective.py", "rc6_counterfactual*.py",
            "iol_market_collector_rc6.py", "iol_market_observation_rc6.py", "rc6_iol_observation_paths.py",
            "rc6_scalping_retrospective.py", "rc6_paper_family_lifecycle.py", "rc6_iol_daily_eod.py",
            "rc6_iol_eod_catalog.py", "rc6_iol_family_reference.py", "bm_exit_supervisor.py",
            "rc6_spot_carry.py", "rc6_fund_paper_runtime.py", "rc6_fund_paper_strategy.py",
            "rc6_fund_treasury.py", "rc6_spot_horizon.py"} <= paths


def test_301_scale_census_reaches_dashboard_with_exact_counts_and_digest(tmp_path, monkeypatch):
    """#301 retained sizes, with 991 links and 16,317 explicit exclusions across 1,024 cycles."""
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    store = PaperStore(str(path))
    scalping.init_schema(store)
    old = AT - timedelta(days=1)
    cycles = [AT + timedelta(seconds=5 * i) for i in range(1024)]
    excluded = [{"identity": [f"SYN{i}", *KEYS[1][1:]], "result": "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY"}
                for i in range(16)]

    def candidates():
        for i in range(102639):
            at = cycles[i] if i < 991 else old + timedelta(microseconds=i)
            yield (scalping._stamp(at), *KEYS[0], "HOLD", "0.8", "100", "1", 15, "SCORE_BELOW",
                   json.dumps(comparison(at)) if i < 2483 else "{}")

    with store.connect() as db:
        db.executemany("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)", candidates())
        for i, at in enumerate(cycles):
            evaluated = [KEYS[0]] if i < 991 else []
            variants = [{"identity": key, "result": "EVALUATED"} for key in evaluated]
            variants.extend(excluded[:16 if i < 957 else 15])
            data = dict(evaluated_at=scalping._stamp(at), evaluated=evaluated, evaluated_count=len(evaluated),
                        incomplete=False, variant_results=variants, prioritized_count=len(variants))
            db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?,?)",
                       (scalping._stamp(at), scalping._stamp(at + timedelta(seconds=1)),
                        len(evaluated), json.dumps(data)))
    root = artifact_root(path) / "reports"
    result = retrospective.materialize_until_complete(
        at=cycles[-1] + timedelta(minutes=1), db_path=path, root=root,
        publication_reserve_seconds=retrospective.MAX_PUBLICATION_RESERVE)
    raw = visual.read_release_report("scalping", expected_sha="a" * 40)
    report = json.loads(raw)
    assert_accounted(report)
    assert report["state"] == "OBSERVED" and report["coverage"]["all_retained_rows_scanned"]
    assert report["coverage"]["continuation"]["stage"] == "DONE"
    for name, total in (("candidate_rows", 102639), ("cycle_rows", 1024), ("exactly_linked_candidates", 991),
                        ("comparable_candidate_rows", 2483), ("census_pre_evaluation_exclusions", 16317)):
        assert report["counts"][name] == total
    with sqlite3.connect(root / retrospective.DB_NAME) as journal:
        prepared, published = journal.execute(
            "SELECT prepared_sha256,published_sha256 FROM scalping_audit_publications WHERE run_id=?",
            (report["coverage"]["continuation"]["run_id"],)).fetchone()
    assert prepared == published == result["sha256"] == sha256(raw).hexdigest()


@pytest.mark.parametrize("expired", [False, True])
def test_detail_coverage_cannot_stop_at_six_full_tables(monkeypatch, expired):
    """Seven visible tables with ten rows each; all 70 must be clicked."""
    api = SimpleNamespace(Error=TimeoutError, TimeoutError=TimeoutError)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    from scripts.porota_actions_host import dashboard_table_details_complete
    page, buttons, button, dialog = Mock(), Mock(), Mock(), Mock()
    page.locator.side_effect = [buttons] + [dialog] * 70
    targets = [f"row-{i}-dialog" for i in range(70)]
    buttons.evaluate_all.return_value = {"targets": targets,
        "tables": [{"rows": 10, "triggers": 10, "invalid_rows": 0} for _ in range(7)],
        "unscoped_rows": 0, "other_tables": 0}
    buttons.nth.return_value = button
    button.evaluate.side_effect = [result for _ in range(70) for result in
        (dict(layout=True, fields=True, label=True, dailyRisk=False), True)]
    dialog.evaluate.return_value = {"total": 0, "explained": 0, "unexplained": 0,
        "reason_types": {}, "unexplained_fields": {}}
    result = visual.audit_row_details(page, -1 if expired else float("inf"))
    assert result["available"] == 70
    if expired:
        assert button.click.call_count == 0
        assert result["first_failure"]["reason"] == "DEADLINE"
        assert not dashboard_table_details_complete(result)
        return
    assert button.click.call_count == 70
    assert dashboard_table_details_complete(result)
    assert [call.args[0] for call in buttons.nth.call_args_list] == list(range(70))

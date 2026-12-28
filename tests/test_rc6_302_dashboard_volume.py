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
from tests.ci_trader_terminal_browser import DAILY_VOLUME_EXPECTED_CELLS, daily_volume_fixture
from tests.test_rc6_scalping_retrospective import AT, KEYS, assert_accounted, comparison


def test_daily_plan_uses_the_installed_reader_and_detects_missing_index(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    assert daily_volume_fixture(path, AT) == {
        "paper_positions": 174, "paper_fills": 398, "paper_decisions": 40318, "trade_gate_evaluations": 40318}
    # Reuse the browser fixture, not the dashboard formatting helper, to catch
    # stale acceptance expectations in source CI before the long image gate.
    from functools import partial
    from lxml.html import fromstring
    from rc6_trader_dashboard.projection import Store
    from rc6_trader_dashboard.routes import build_page

    with sqlite3.connect(path) as db:
        closed = db.execute("""SELECT COUNT(*), COUNT(DISTINCT paper_id),
            SUM(CAST(net_pnl AS NUMERIC)),
            SUM(CAST(entry_cost AS NUMERIC) + CAST(exit_cost AS NUMERIC))
            FROM paper_positions WHERE status='CLOSED'""").fetchone()
    assert closed == (174, 174, 348, 696)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr("rc6_trader_dashboard.routes.Store", partial(Store, now=AT))
    html, _ = build_page("/analitica/cierre-diario", {}, path)
    document = fromstring(html)
    rows = document.xpath("//table[@id='main-table']//tr[@data-row]")
    assert len(rows) == 1
    for label, expected in DAILY_VOLUME_EXPECTED_CELLS:
        cells = rows[0].xpath(".//td[@data-label=$label]", label=label)
        assert len(cells) == 1
        assert cells[0].text_content().strip() == expected, label
    assert dict(DAILY_VOLUME_EXPECTED_CELLS)["Muestra (trades)"] == str(closed[1])
    assert "174/174 cierres con causa registrada" in rows[0].text_content()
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


@pytest.fixture
def postflight_api(monkeypatch):
    from bs_instrument_contracts import CASH_CURRENCIES,FAMILIES
    from types import ModuleType
    module=ModuleType('scripts.rc6_trader_bounded_postflight')
    module.CASE_IDS=('positions','risk','fci','decision','capacity','budget','fixed-income','scalping',
        *('family-'+name for name in sorted(FAMILIES)),*('cash-'+name for name in sorted(CASH_CURRENCIES)),'signals')
    module.PRIVATE_FIELD_CASES=frozenset({"positions","fixed-income","scalping","decision","signals",*("family-"+v for v in FAMILIES)})
    def capture(database,case,*,expected_release_sha,expected_release_tree):
        return {'schema':'rc6.trader-bounded-postflight-case.v1','case_id':case,'state':'OBSERVED',
            'release_sha':expected_release_sha,'release_tree':expected_release_tree}
    def validate(value,case,*,expected_release_sha,expected_release_tree):
        expected=capture(None,case,expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree)
        return type(value) is dict and value in (expected,{**expected,'state':'BLOQUEADO'},{**expected,'state':'NO_VERIFICADO'})
    module.capture_case=capture;module.validate_case=validate
    monkeypatch.setitem(sys.modules,module.__name__,module)
    expected={'source_sha':'a'*40,'source_tree':'b'*40,'image_id':'sha256:'+'c'*64,'attempt':'42-1','dashboard_cid':'d'*64}
    return module,expected


def _semantic(case):
    from urllib.parse import urlencode
    return visual.SEMANTIC_PATH+'?'+urlencode({'kind':'bounded_postflight_case','case_id':case})


def test_postflight_transport_exact_case_whitelist(postflight_api):
    module,_=postflight_api
    assert len(module.CASE_IDS)==23
    for case in module.CASE_IDS:
        assert visual.semantic_request(urlsplit(_semantic(case)))==('bounded_postflight_case',case)
    for invalid in ('/riesgo','family-FCIx','cash-EUR','../positions','positions;id','POSITIONS',''):
        with pytest.raises(ValueError,match='SOURCE_REQUEST_SCOPE'):
            visual.semantic_request(urlsplit(_semantic(invalid)))
    for target in (_semantic('risk')+'&sql=select',_semantic('risk')+'&case_id=risk',_semantic('risk')+'&at=now',
                   'https://example.org'+_semantic('risk'),_semantic('risk')+'#foo',visual.SEMANTIC_PATH+'?kind=bounded_postflight_case'):
        with pytest.raises(ValueError,match='SOURCE_REQUEST_SCOPE'):
            visual.semantic_request(urlsplit(target))
    assert visual.semantic_request(urlsplit(visual.SEMANTIC_PATH+'?kind=trader_sql_audit'))==('trader_sql_audit','')


def test_postflight_session_unique_exact_cases_and_completed_finish(postflight_api):
    module,_=postflight_api
    session=visual.BoundedPostflightSession(module.CASE_IDS[:2])
    for kind,case in (('trader_sql_audit',''),('bounded_postflight_case','budget')):
        with pytest.raises(ValueError):session.authorize(kind,case)
    session.authorize('bounded_postflight_case','positions')
    with pytest.raises(ValueError):session.authorize('bounded_postflight_case','positions')
    with pytest.raises(ValueError):session.finish()
    session.complete('positions');session.authorize('bounded_postflight_case','risk');session.complete('risk');session.finish()
    for bad in ([],['risk','risk'],list(module.CASE_IDS[:7]),['/riesgo'],['unknown']):
        with pytest.raises(ValueError):visual.BoundedPostflightSession(bad)


def test_postflight_container_exec_only_exact_cid_case_and_release(postflight_api):
    module,expected=postflight_api
    current={key:value for key,value in expected.items() if key!='dashboard_cid'}
    current['roles']={'dashboard':expected['dashboard_cid']}
    case='positions';value=module.capture_case(None,case,expected_release_sha=expected['source_sha'],expected_release_tree=expected['source_tree'])
    docker=Mock();docker.call.return_value=json.dumps(value)
    assert json.loads(visual.bounded_postflight_case_bytes(docker,current,expected,case))==value
    docker.call.assert_called_once_with('container','exec',expected['dashboard_cid'],'python','-B','-c',visual.SOURCE_PROBE,
                                        'bounded_postflight_case',case,expected['source_sha'],expected['source_tree'],timeout=12)
    for bad in ({**value,'raw_html':'private'}, {**value,'case_id':'risk'}, {**value,'release_sha':'e'*40}):
        docker.call.return_value=json.dumps(bad)
        with pytest.raises(ValueError):visual.bounded_postflight_case_bytes(docker,current,expected,case)
    for bad in ('{"case_id":"positions","case_id":"risk"}','{"x":NaN}','x'*(visual.POSTFLIGHT_CASE_LIMIT+1)):
        docker.call.return_value=bad
        with pytest.raises(ValueError):visual.bounded_postflight_case_bytes(docker,current,expected,case)
    docker.reset_mock()
    with pytest.raises(ValueError):visual.bounded_postflight_case_bytes(docker,current,expected,'/riesgo')
    with pytest.raises(ValueError):visual.bounded_postflight_case_bytes(docker,current,{**expected,'dashboard_cid':'f'*64},case)
    docker.call.assert_not_called()


def test_postflight_source_probe_fixed_argv_no_unvalidated_output(postflight_api,monkeypatch,tmp_path,capsys):
    module,expected=postflight_api
    import cg_paper_workspace
    seen=[];original=module.capture_case
    def capture(*args,**kw):
        seen.append((args,kw));return original(*args,**kw)
    monkeypatch.setattr(module,'capture_case',capture)
    monkeypatch.setattr(cg_paper_workspace,'database_path',lambda:tmp_path/'fixture.db')
    monkeypatch.setattr(sys,'argv',['-c','bounded_postflight_case','risk',expected['source_sha'],expected['source_tree']])
    exec(visual.SOURCE_PROBE,{})
    assert json.loads(capsys.readouterr().out)['case_id']=='risk'
    assert seen==[((tmp_path/'fixture.db','risk'),{'expected_release_sha':expected['source_sha'],'expected_release_tree':expected['source_tree']})]
    monkeypatch.setattr(sys,'argv',['-c','bounded_postflight_case','/riesgo',expected['source_sha'],expected['source_tree']])
    with pytest.raises(ValueError):exec(visual.SOURCE_PROBE,{})
    assert len(seen)==1 and not capsys.readouterr().out


def _browser_receipt(expected):
    return {'schema':visual.SCHEMA,'state':'VERIFICADO','read_only':True,'real_orders_sent':0,
            'trader_sql_reconciliation_state':'NO_VERIFICADO',**expected}


def test_postflight_transport_only_commits_verified_chunks_preserves_red(postflight_api,monkeypatch):
    from contextlib import contextmanager
    module,expected=postflight_api
    sessions=[]
    @contextmanager
    def tunnel(coordinates,env,*,postflight_cases):
        assert coordinates==expected
        sessions.append(tuple(postflight_cases));yield 'http://127.0.0.1:12345'
        if len(sessions)==2:raise ValueError('private fixture failure')
    def read(base_url,case,coordinates):
        value=module.capture_case(None,case,expected_release_sha=coordinates['source_sha'],expected_release_tree=coordinates['source_tree'])
        return {**value,'state':'BLOQUEADO'} if case=='positions' else value
    monkeypatch.setattr(visual,'dashboard_tunnel',tunnel)
    monkeypatch.setattr(visual,'read_bounded_postflight_case',read)
    receipt=_browser_receipt(expected);visual.attach_bounded_postflight(receipt,expected,{})
    assert sessions==[module.CASE_IDS[:6],module.CASE_IDS[6:12]]
    transport=receipt['trader_bounded_postflight_transport']
    assert transport['state']=='NO_VERIFICADO' and transport['verified_sessions']==1 and transport['case_count']==6
    assert transport['reason']=='DASHBOARD_POSTFLIGHT_TRANSPORT_UNAVAILABLE'
    assert transport['runtime_binding_state']==transport['browser_same_document_state']=='NO_VERIFICADO'
    assert not transport['admission_authority'] and transport['read_only']
    assert [x['case_id'] for x in receipt['trader_bounded_postflight_cases']]==list(module.CASE_IDS[:6])
    assert receipt['trader_bounded_postflight_cases'][0]['state']=='BLOQUEADO'
    assert receipt['state']=='VERIFICADO' and receipt['trader_sql_reconciliation_state']=='NO_VERIFICADO'
    assert 'private fixture failure' not in json.dumps(receipt)


def test_postflight_transport_all_chunks_and_no_overflow(postflight_api,monkeypatch):
    from contextlib import contextmanager
    module,expected=postflight_api;sessions=[]
    @contextmanager
    def tunnel(coordinates,env,*,postflight_cases):
        sessions.append(tuple(postflight_cases));yield 'http://127.0.0.1:12345'
    monkeypatch.setattr(visual,'dashboard_tunnel',tunnel)
    monkeypatch.setattr(visual,'read_bounded_postflight_case',lambda url,case,coord:module.capture_case(None,case,
        expected_release_sha=coord['source_sha'],expected_release_tree=coord['source_tree']))
    receipt=_browser_receipt(expected);visual.attach_bounded_postflight(receipt,expected,{})
    assert list(map(len,sessions))==[6,6,6,5]
    assert [x['case_id'] for x in receipt['trader_bounded_postflight_cases']]==list(module.CASE_IDS)
    observed=receipt['trader_bounded_postflight_transport']
    assert observed['state']=='OBSERVED' and observed['reason'] is None and observed['verified_sessions']==4 and observed['case_count']==23
    assert all(observed[key]==value for key,value in expected.items())
    assert visual.encode_dashboard_receipt(receipt)
    sessions.clear()
    receipt={**_browser_receipt(expected),'padding':'x'*(visual.DASHBOARD_RECEIPT_MAX_BYTES-4096)}
    visual.attach_bounded_postflight(receipt,expected,{})
    assert not sessions and receipt['trader_bounded_postflight_cases']==[]
    assert receipt['trader_bounded_postflight_transport']['reason']=='DASHBOARD_POSTFLIGHT_RECEIPT_BOUND'
    assert visual.encode_dashboard_receipt(receipt)


def test_postflight_http_client_accepts_only_fixed_loopback_and_strict_json(postflight_api,monkeypatch):
    module,expected=postflight_api
    case='risk'
    raw=json.dumps(module.capture_case(None,case,expected_release_sha=expected['source_sha'],expected_release_tree=expected['source_tree'])).encode()
    connection=Mock();factory=Mock(return_value=connection)
    monkeypatch.setattr(visual,'HTTPConnection',factory)
    reply=connection.getresponse.return_value
    reply.status=200;reply.read.return_value=raw
    def headers(items):
        reply.getheaders.return_value=items
        reply.getheader.side_effect=lambda name,default=None:next((v for k,v in items if k.lower()==name.lower()),default)
    good=[('Content-Type','application/json'),('Content-Length',str(len(raw)))]
    headers(good)
    assert visual.read_bounded_postflight_case('http://127.0.0.1:12345',case,expected)==json.loads(raw)
    factory.assert_called_once_with('127.0.0.1',12345,timeout=15)
    connection.request.assert_called_once_with('GET',_semantic(case),headers={'Cache-Control':'no-cache'})
    reply.read.assert_called_once_with(visual.POSTFLIGHT_CASE_LIMIT+1)
    connection.close.assert_called_once_with()
    for bad in ('https://127.0.0.1:12345','http://localhost:12345','http://user@127.0.0.1:12345',
                'http://127.0.0.1:12345/','http://127.0.0.1:12345?x=1','http://127.0.0.1:12345#x'):
        factory.reset_mock()
        with pytest.raises(ValueError):visual.read_bounded_postflight_case(bad,case,expected)
        factory.assert_not_called()
    for bad in ([*good,('content-length','1')],[*good,('Transfer-Encoding','chunked')],
                [('Content-Type','text/html'),good[1]], [good[0],('Content-Length','999999')]):
        headers(bad);reply.read.reset_mock()
        with pytest.raises(ValueError):visual.read_bounded_postflight_case('http://127.0.0.1:12345',case,expected)
        reply.read.assert_not_called()
    headers(good);reply.read.return_value=raw[:-1]
    with pytest.raises(ValueError):visual.read_bounded_postflight_case('http://127.0.0.1:12345',case,expected)


def test_postflight_server_separates_case_only_and_browser_scopes(postflight_api):
    module,_=postflight_api
    for target in ('/riesgo','/health',visual.SEMANTIC_PATH+'?kind=trader_sql_audit',_semantic('risk')):
        session=visual.BoundedPostflightSession(module.CASE_IDS[:1])
        with pytest.raises(ValueError):visual.semantic_session_request(urlsplit(target),session)
        assert session.attempted==0
    with pytest.raises(ValueError):visual.semantic_session_request(urlsplit(_semantic('positions')),None)
    assert visual.semantic_session_request(urlsplit(visual.SEMANTIC_PATH+'?kind=trader_sql_audit'),None)==('trader_sql_audit','')
    session=visual.BoundedPostflightSession(module.CASE_IDS[:1])
    assert visual.semantic_session_request(urlsplit(_semantic('positions')),session)==('bounded_postflight_case','positions')
    with pytest.raises(ValueError):visual.semantic_session_request(urlsplit(_semantic('positions')),session)


def _family_inline_fixture_snapshot(document):
    """Extract the same resolved DOM shape from real synthetic-render HTML."""
    from bs4 import BeautifulSoup
    root=BeautifulSoup(document,"html.parser")
    panels=[p for p in root.select("#terminal-content section.panel")
            if p.find("h2",recursive=False) and p.find("h2",recursive=False).get_text(strip=True)=="Fuentes por familia · evidencia histórica"]
    snapshot={"section_count":len(panels)}
    if len(panels)!=1:
        return snapshot
    panel=panels[0]
    tables=panel.find_all("table",recursive=False)
    snapshot["table_count"]=len(tables)
    if len(tables)!=1:
        return snapshot
    table=tables[0];bodies=table.find_all("tbody",recursive=False);trs=bodies[0].find_all("tr",recursive=False)
    pager=panel.find_all("nav",attrs={"aria-label":"Paginación de referencias por familia"},recursive=False)
    snapshot.update(family_heading=panel.h3.get_text(strip=True),headers=[h.get_text(strip=True) for h in table.select("thead th")],
                    body_count=len(bodies),row_count=len(trs),rows=[],pager_count=len(pager),
                    pager_text=pager[0].span.get_text(strip=True) if pager else "",
                    pager_links=[{"text":a.get_text(strip=True),"href":a.get("href"),"controls":a.get("aria-controls")} for a in pager[0].find_all("a")] if pager else [])
    for tr in trs[:11]:
        cells=tr.find_all(["th","td"],recursive=False)
        snapshot["rows"].append({"cells":len(cells),"name":cells[0].get_text(" ",strip=True),
            "fact":cells[1].get_text(" ",strip=True) if len(cells)>1 else "",
            "detail":cells[2].get_text(" ",strip=True) if len(cells)>2 else "",
            "labels":[cells[0].get("scope"),*(c.get("data-label") for c in cells[1:])],
            "link_count":len(cells[2].find_all("a")) if len(cells)>2 else 0,
            "links":[a.get("href") for a in cells[2].find_all("a")] if len(cells)>2 else [],
            "visible":True,"dialogs":len(tr.select("dialog,button[data-detail-dialog]"))})
    return snapshot


@pytest.fixture
def historical_family_pages(tmp_path,monkeypatch):
    import sqlite3
    from rc6_trader_dashboard.routes import build_page
    db=tmp_path/"family-refs.db";sqlite3.connect(db).close()
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    def fetch(family):
        return build_page("/trading",{"family_view":"fuentes","family":family},db)[0]
    return fetch


def test_all_canonical_historical_families_exact_independent_first_page_denominator(historical_family_pages):
    plan=visual.family_source_plan()
    expected={"ACCIONES":1,"CEDEARS":199,"BONOS":3,"LETRAS":2,"OBLIGACIONES":1,"ETFS":2,
              "OPCIONES":346,"FUTUROS":1,"CAUCIONES":6,"FCI":22}
    assert set(plan)==set(expected)
    for family,total in expected.items():
        assert len(plan[family])==total
        snapshot=_family_inline_fixture_snapshot(historical_family_pages(family))
        proof=visual.verify_family_inline_page(snapshot,family,plan[family])
        assert proof["total"]==total and proof["sampled"]==min(10,total)
        assert proof["inline_details_checked"]==proof["identity_matches"]==min(10,total)
        assert proof["detail_mode"]=="INLINE_HISTORICAL_REFERENCE"
        assert proof["full_source_field_parity"]==proof["sql_reconciliation_state"]=="NO_VERIFICADO"
        assert proof["admission_authority"] is False
        assert "GGAL" not in json.dumps(proof)


@pytest.mark.parametrize("defect",["omitted","duplicated","reordered","wrong_count","missing_table",
    "extra_table","detail_hidden","wrong_fact","wrong_source","blank_detail","fake_dialog","pager","truncated_links","bool_count"])
def test_historical_first_page_drift_rejected(historical_family_pages,defect):
    plan=visual.family_source_plan()["CEDEARS"]
    snap=_family_inline_fixture_snapshot(historical_family_pages("CEDEARS"))
    if defect=="omitted": snap["rows"].pop();snap["row_count"]-=1
    elif defect=="duplicated": snap["rows"][1]=snap["rows"][0]
    elif defect=="reordered": snap["rows"][0],snap["rows"][1]=snap["rows"][1],snap["rows"][0]
    elif defect=="wrong_count": snap["row_count"]=11
    elif defect=="missing_table": snap["table_count"]=0
    elif defect=="extra_table": snap["table_count"]=2
    elif defect=="detail_hidden": snap["rows"][0]["visible"]=False
    elif defect=="wrong_fact": snap["rows"][0]["fact"]="WRONG"
    elif defect=="wrong_source": snap["rows"][0]["links"]=["https://fixture.invalid/"]
    elif defect=="blank_detail": snap["rows"][0]["detail"]=""
    elif defect=="fake_dialog": snap["rows"][0]["dialogs"]=1
    elif defect=="truncated_links": snap["rows"][0]["link_count"]=33
    elif defect=="bool_count": snap["section_count"]=True
    else: snap["pager_text"]="1–10 de 10"
    with pytest.raises(ValueError,match="DASHBOARD_FAMILY_FIRST_PAGE_MISMATCH"):
        visual.verify_family_inline_page(snap,"CEDEARS",plan)


@pytest.mark.parametrize("mode",["complete","time_cut","late_tablet","contradiction","navigation_drift","unavailable"])
def test_family_browser_first_pages_keep_strict_budget_and_explicit_partial(historical_family_pages,monkeypatch,mode):
    # Synthetic Playwright adapter uses exact locally rendered documents,
    # no browser tunnel, provider, network, screenshot, or runtime claim.
    monkeypatch.setitem(sys.modules,"playwright.sync_api",SimpleNamespace(Error=TimeoutError))
    clock=SimpleNamespace(now=10.0)
    monkeypatch.setattr(visual,"time",SimpleNamespace(monotonic=lambda:clock.now))
    plan=visual.family_source_plan()
    snapshots={family:_family_inline_fixture_snapshot(historical_family_pages(family)) for family in plan}
    destinations={label:visual._family_source_href(family) for family,label in visual.FAMILY_SOURCE_LABELS.items()}

    class Sample:
        def __init__(self):
            self.requests=[];self.viewports=[]
        def goto(self,url,*,wait_until,timeout):
            assert wait_until=="domcontentloaded" and 0<timeout<=8000
            self.url=url;self.family=urlsplit(url).query.split("family=")[1]
            self.requests.append(self.family)
            if mode=="unavailable" and len(self.requests)==2:
                return SimpleNamespace(ok=False)
            return SimpleNamespace(ok=True)
        def set_viewport_size(self,size):
            self.size=size
            self.viewports.append((self.family,size["width"]))
        def evaluate(self,script):
            assert script==visual.FAMILY_INLINE_SNAPSHOT
            import copy
            snap=copy.deepcopy(snapshots[self.family])
            if mode=="time_cut" and len(self.viewports)==2:
                clock.now=31
            if mode=="late_tablet" and len(self.viewports)==4:
                clock.now=31
            if mode=="contradiction" and len(self.viewports)==4:
                snap["rows"][0]["detail"]="wrong"
            if mode=="navigation_drift" and len(self.viewports)==4:
                self.url="http://fixture.test/trading"
            return snap

    sample=Sample()
    result=visual.audit_family_first_pages(sample,"http://fixture.test",destinations,31)
    assert result["source_kind"]=="IMMUTABLE_HISTORICAL_FILE"
    assert result["sql_reconciliation_state"]==result["full_source_field_parity"]=="NO_VERIFICADO" and result["admission_authority"] is False
    assert set(result["families"])==set(plan)
    if mode=="complete":
        assert result["state"]=="OBSERVED" and result["observed_families"]==10
        assert len(sample.requests)==10 and len(sample.viewports)==20
        for family,case in result["families"].items():
            assert case["desktop"]==case["tablet"] and case["state"]=="OBSERVED"
    elif mode in {"contradiction","navigation_drift"}:
        assert result["state"]=="BLOQUEADO" and result["observed_families"]==1
        assert result["families"]["CEDEARS"]["state"]=="BLOQUEADO"
    else:
        assert result["state"]=="NO_VERIFICADO" and result["observed_families"]==(0 if mode=="time_cut" else 1)
        if mode=="late_tablet":
            assert result["families"]["CEDEARS"]["state"]=="NO_VERIFICADO"
            assert "desktop" in result["families"]["CEDEARS"] and "tablet" not in result["families"]["CEDEARS"]
    assert "GGAL" not in json.dumps(result) and "wrong" not in json.dumps(result)


def test_same_document_browser_binds_exact_bytes_and_both_viewports(monkeypatch):
    raw=b"<html>synthetic private source fact</html>"
    expected={'source_sha':'a'*40,'source_tree':'b'*40,'image_id':'sha256:'+'c'*64,
              'attempt':'42-1','dashboard_cid':'d'*64}
    case={'state':'OBSERVED','case':'positions','route':'/riesgo/posiciones','source_sha':expected['source_sha'],
          'source_tree':expected['source_tree'],'digests':{'document_sha256':sha256(raw).hexdigest(),
          'capture_sha256':'e'*64},'samples':[{'sample_id':'main-table','sample_kind':'TABLE_ROW_DIALOG',
          'total_rows':1,'sampled_rows':1,'matched_details':1}]}
    plan={'case':'positions','route':'/riesgo/posiciones','variant':'positions','source_kind':'SQL',
          'sample_tables':{'main-table':'main-table'},'source_scope_complete':False}
    monkeypatch.setattr(visual,'_case_json',lambda *_:b'{}')
    monkeypatch.setattr(visual,'_postflight_case_ids',lambda:('positions',))
    monkeypatch.setattr(visual,'_same_document_plan',lambda _case:plan)
    snapshot=[{'table_id':'main-table','visible':True,'rows':[{'row_id':'private-target','visible':True}],
               'pager':'1–1 de 1'}]
    proof={'available':1,'table_coverage':{'tables':[{'rows':1,'triggers':1,'invalid_rows':0}],
           'unique_targets':True,'unscoped_rows':0,'other_tables':0},
           **dict.fromkeys(visual.DETAIL_CHECKS,1)}
    monkeypatch.setattr(visual,'_same_document_tables',lambda page:snapshot)
    monkeypatch.setattr(visual,'audit_row_details',lambda page,deadline,**kwargs:proof)
    browser=Mock()
    context=browser.new_context.return_value
    page=context.new_page.return_value
    response=page.goto.return_value
    response.ok=True
    response.body.return_value=raw
    page.url=visual.SAME_DOCUMENT_URL
    response.url=visual.SAME_DOCUMENT_URL
    def goto(url,**_kwargs):
        request=Mock();request.method="GET";request.url=url
        request.is_navigation_request.return_value=True
        route=Mock();route.request=request
        context.route.call_args.args[1](route)
        assert route.fulfill.call_args.kwargs['body']==raw
        return response
    page.goto.side_effect=goto
    result=visual.audit_same_document(browser,case,raw,expected,deadline=float("inf"))
    assert result['state']=='OBSERVED', result
    assert result['independent_browser_fields_state']=='NO_VERIFICADO'
    assert result['source_scope_complete'] is False and result['universal_sql_state']=='NO_VERIFICADO'
    assert browser.new_context.call_count==2 and context.close.call_count==2
    assert [call.kwargs['viewport']['width'] for call in browser.new_context.call_args_list]==[1440,800]
    assert 'private-target' not in json.dumps(result) and 'synthetic private source fact' not in json.dumps(result)
    browser.reset_mock()
    result=visual.audit_same_document(browser,case,raw+b"drift",expected,deadline=float("inf"))
    assert result['state']=='BLOQUEADO'
    assert browser.new_context.call_count==0


@pytest.mark.parametrize("defect", ["none","duplicate","omitted","count","attribute","identity"])
def test_same_document_private_field_plan_counts_exact_source(defect):
    private={"main-table":[{"row_id":"fixture-row","row_fields":[["Ticker",["fixture-value",[]]]],
            "detail_fields":[["Clock",["private-clock",[["time","datetime","2026-12-28T00:00:00Z"]]]]]}]}
    sample={"main-table":{"sampled_rows":1,"total_rows":1,"row_source_field_matches":1,
                          "dialog_source_field_matches":1}}
    mapping={"main-table":"main-table"}
    tables=[{"table_id":"main-table","visible":True,"rows":[{"row_id":"fixture-row","visible":True}],
             "pager":"1–1 de 1"}]
    if defect=="duplicate":
        private["main-table"][0]["row_fields"] *= 2
    elif defect=="omitted":
        private["main-table"]=[]
    elif defect=="count":
        sample["main-table"]["row_source_field_matches"]=2
    elif defect=="attribute":
        private["main-table"][0]["detail_fields"][0][1][1][0][1]="onclick"
    elif defect=="identity":
        tables[0]["rows"][0]["row_id"]="different-row"
    if defect=="none":
        assert visual._private_source_facts(private,sample,mapping)=={"fixture-row-dialog":private["main-table"][0]}
        assert visual._same_document_source_counts(tables,sample,mapping,private)==(1,1,1)
    else:
        with pytest.raises(ValueError):
            visual._private_source_facts(private,sample,mapping)
            visual._same_document_source_counts(tables,sample,mapping,private)


@pytest.mark.parametrize("matches", [True, False])
def test_same_document_reuses_actual_modal_click_and_source_signature_parity(monkeypatch,matches):
    api=SimpleNamespace(Error=TimeoutError,TimeoutError=TimeoutError)
    monkeypatch.setitem(sys.modules,"playwright.sync_api",api)
    page,buttons,button,dialog=Mock(),Mock(),Mock(),Mock()
    page.locator.side_effect=[buttons,dialog]
    target="fixed-row-dialog"
    buttons.evaluate_all.return_value={"targets":[target],
        "tables":[{"rows":1,"triggers":1,"invalid_rows":0}],"unscoped_rows":0,"other_tables":0}
    buttons.nth.return_value=button
    button.evaluate.side_effect=[{"layout":True,"fields":True,"label":True,"dailyRisk":False,
                                  "independent":matches},True]
    dialog.evaluate.return_value={"total":0,"explained":0,"unexplained":0,"reason_types":{},
                                  "unexplained_fields":{}}
    fact={"row_id":"fixed-row","row_fields":[["Ticker",["PRIVATE-SYNTHETIC",[]]]],
          "detail_fields":[["Clock",["PRIVATE-CLOCK",[]]]]}
    proof=visual.audit_row_details(page,float("inf"),source_facts={target:fact})
    assert button.click.call_count==1
    assert button.evaluate.call_args_list[0].args[1]=={"target":target,"source":fact}
    assert proof["source_rows_matched"]==int(matches)
    assert proof["source_row_fields_matched"]==proof["source_dialog_fields_matched"]==int(matches)
    assert visual.dashboard_table_details_complete(proof) is matches
    assert "PRIVATE-" not in json.dumps(proof)
    if not matches:
        assert proof["first_failure"]["reason"]=="SOURCE_FIELD_MISMATCH"


def test_same_document_wire_is_private_bounded_and_canonical(monkeypatch):
    expected={"source_sha":"a"*40,"source_tree":"b"*40}
    document=b"PRIVATE SYNTHETIC HTML"
    receipt={"case":"positions","state":"OBSERVED","digests":{"document_sha256":sha256(document).hexdigest()},
             "samples":[{"sample_id":"main-table","sample_kind":"TABLE_ROW_DIALOG","sampled_rows":1,
                        "row_source_field_matches":1,"dialog_source_field_matches":1}]}
    private={"main-table":[{"row_id":"fixture-row","row_fields":[["Ticker",["PRIVATE",[]]]],
                            "detail_fields":[["Clock",["PRIVATE-CLOCK",[]]]]}]}
    monkeypatch.setattr(visual,"_case_json",lambda *_:b"{}")
    monkeypatch.setattr(visual,"_same_document_plan",lambda _:{"sample_tables":{"main-table":"main-table"}})
    wire=visual._same_document_wire("positions",receipt,document,private,expected)
    assert visual._decode_same_document_wire(wire,"positions",expected)==(receipt,document,private)
    packet=json.loads(wire)
    for mutation in ({**packet,"document_base64":"not-base64"},{**packet,"document_base64":"d3Jvbmc="},
                     {**packet,"document_state":"NO_VERIFICADO"},{**packet,"extra":"private"}):
        with pytest.raises(ValueError):
            visual._decode_same_document_wire(json.dumps(mutation).encode(),"positions",expected)
    with pytest.raises(ValueError):
        visual._decode_same_document_wire(wire,"risk",expected)
    large=b"x"*visual.BODY_LIMIT
    receipt["digests"]["document_sha256"]=sha256(large).hexdigest()
    bounded=visual._same_document_wire("positions",receipt,large,private,expected)
    assert len(bounded)<visual.BODY_LIMIT
    assert visual._decode_same_document_wire(bounded,"positions",expected)==(receipt,None,None)
    assert b"PRIVATE" not in bounded


def test_same_document_session_isolated_from_ordinary_source(postflight_api):
    module,_=postflight_api
    target=visual.SEMANTIC_PATH+"?kind="+visual.SAME_DOCUMENT_KIND+"&case_id=positions"
    assert visual.semantic_request(urlsplit(target))==(visual.SAME_DOCUMENT_KIND,"positions")
    with pytest.raises(ValueError):
        visual.semantic_session_request(urlsplit(target),None)
    old=visual.BoundedPostflightSession(module.CASE_IDS[:1])
    with pytest.raises(ValueError):
        visual.semantic_session_request(urlsplit(target),old)
    same=visual.BoundedPostflightSession(module.CASE_IDS[:1],kind=visual.SAME_DOCUMENT_KIND)
    with pytest.raises(ValueError):
        visual.semantic_session_request(urlsplit(_semantic("positions")),same)
    assert visual.semantic_session_request(urlsplit(target),same)==(visual.SAME_DOCUMENT_KIND,"positions")
    same.complete("positions");same.finish()


def test_same_document_transport_captures_once_and_never_exports_private_packet(postflight_api,monkeypatch):
    from contextlib import contextmanager
    module,expected=postflight_api
    reads=[];sessions=[];proofs=[]
    @contextmanager
    def tunnel(coords,env,*,postflight_cases,same_document_cases):
        assert same_document_cases is True
        sessions.append(postflight_cases)
        yield "http://127.0.0.1:12345"
    def read(url,case,coords):
        reads.append(case)
        return module.capture_case(None,case,expected_release_sha=coords["source_sha"],
                    expected_release_tree=coords["source_tree"]),b"PRIVATE DOCUMENT",{"PRIVATE":"FACT"}
    def verify(browser,value,document,coords,*,private_tables,deadline):
        assert document==b"PRIVATE DOCUMENT" and private_tables=={"PRIVATE":"FACT"}
        proofs.append(value["case_id"])
        return {"case":value["case_id"],"state":"NO_VERIFICADO","source_scope_complete":False}
    monkeypatch.setattr(visual,"dashboard_tunnel",tunnel)
    monkeypatch.setattr(visual,"read_same_document_case",read)
    monkeypatch.setattr(visual,"read_bounded_postflight_case",lambda *_:pytest.fail("duplicate source read"))
    monkeypatch.setattr(visual,"audit_same_document",verify)
    receipt=_browser_receipt(expected)
    visual.attach_bounded_postflight(receipt,expected,{},browser=Mock())
    assert reads==proofs==list(module.CASE_IDS)
    assert len(sessions)==4 and len(receipt["trader_same_document_cases"])==23
    assert receipt["trader_bounded_postflight_transport"]["browser_same_document_state"]=="NO_VERIFICADO"
    assert receipt["trader_sql_reconciliation_state"]=="NO_VERIFICADO"
    assert "PRIVATE" not in json.dumps(receipt)

@pytest.mark.parametrize("rows,blocked", [
    (None,False), ([],False),
    ([{"state":"NO_VERIFICADO","source_scope_complete":False}],False),
    ([{"state":"OBSERVED","source_scope_complete":False,"universal_sql_state":"NO_VERIFICADO"}],False),
    ([{"state":"BLOQUEADO","source_scope_complete":False}],True),
    ([{"state":"OBSERVED","source_scope_complete":True}],True),
    ([{"state":"OBSERVED","source_scope_complete":False,"universal_sql_state":"VALIDADO_RUNTIME"}],True),
    ([{"state":"EXTRA","source_scope_complete":False}],True),
])
def test_same_document_red_is_not_hidden_by_navigation_green(rows,blocked):
    receipt={"state":"VERIFICADO","trader_sql_reconciliation_state":"NO_VERIFICADO"}
    if rows is not None:
        receipt["trader_same_document_cases"]=[
            {"schema":visual.SAME_DOCUMENT_SCHEMA,"case":"positions","universal_sql_state":"NO_VERIFICADO",
             "runtime_binding_state":"NO_VERIFICADO","admission_authority":False,"read_only":True,**row}
            for row in rows]
    visual.keep_same_document_red(receipt)
    assert receipt["state"]==("BLOQUEADO" if blocked else "VERIFICADO")
    assert receipt["trader_sql_reconciliation_state"]=="NO_VERIFICADO"
    assert ("reason" in receipt)==blocked

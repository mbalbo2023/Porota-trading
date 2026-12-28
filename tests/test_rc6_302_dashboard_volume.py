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


@pytest.fixture
def postflight_api(monkeypatch):
    from bs_instrument_contracts import CASH_CURRENCIES,FAMILIES
    from types import ModuleType
    module=ModuleType('scripts.rc6_trader_bounded_postflight')
    module.CASE_IDS=('positions','risk','fci','decision','capacity','budget','fixed-income','scalping',
        *('family-'+name for name in sorted(FAMILIES)),*('cash-'+name for name in sorted(CASH_CURRENCIES)))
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
    assert len(module.CASE_IDS)==22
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
    assert list(map(len,sessions))==[6,6,6,4]
    assert [x['case_id'] for x in receipt['trader_bounded_postflight_cases']]==list(module.CASE_IDS)
    observed=receipt['trader_bounded_postflight_transport']
    assert observed['state']=='OBSERVED' and observed['reason'] is None and observed['verified_sessions']==4 and observed['case_count']==22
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

"""Offhost source/table/dialog parity, not universal SQL or browser evidence."""
import hashlib
import json
import re
import sqlite3

import pytest

from rc6_trader_dashboard.projection import Projection
from rc6_trader_dashboard import routes
from scripts import rc6_trader_same_cut_position_render as audit
from tests import test_ws_dash_trader_terminal_08 as fixture


@pytest.fixture
def db(tmp_path):
    return fixture.database.__wrapped__(tmp_path)


def capture(db):
    return audit.capture_position_render(db, now=fixture.NOW)


def test_same_cut_first_10_and_exact_document_digest_not_browser_or_universal(db):
    with sqlite3.connect(db) as c:
        for index in range(12):
            c.execute("""INSERT INTO paper_positions SELECT ?,?,asset_class,market,currency,settlement,
                source,strategy_version,status,?,entry_price,entry_cost,stop_price,target_price,
                opened_at,closed_at,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,
                max_favorable,max_adverse FROM paper_positions WHERE paper_id='open-1'""",
                (f'secret-paper-{index:02d}',f'PRIVATE{index:02d}', str(11+index)))
            c.execute('INSERT INTO paper_position_marks VALUES(?,?,?,?)',
                      (f'secret-paper-{index:02d}', '104', fixture.STAMP, fixture.STAMP))
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    proof, document = audit.capture_position_render(db, now=fixture.NOW,
        expected_release_sha='a'*40, expected_release_tree='b'*40)
    assert proof['state'] == 'OBSERVED' and proof['route'] == '/riesgo/posiciones'
    assert proof['table_id'] == 'main-table' and proof['total_rows'] == 13 and proof['sampled_rows'] == 10
    assert proof['row_identity_matches'] == proof['dialog_identity_matches'] == 10
    assert proof['row_field_matches'] == 50 and proof['dialog_field_matches'] == 150
    assert proof['visible_rows'] == 10 and proof['page_limit'] == 10 and proof['pager_parity']
    assert proof['row_projection_field_matches'] == 80
    assert len(proof['full_detail_field_counts']) == 10
    assert sum(proof['full_detail_field_counts']) == proof['dialog_projection_field_matches'] > 150
    for scope in proof['coverage_source_evidence']:
        table = scope['tables'][0]
        assert table['total_rows'] == 13 and len(table['rows']) == 10 and not scope['complete']
        assert [r['ordinal'] for r in table['rows']] == list(range(10))
    assert proof['universal_sql_state'] == proof['browser_same_document_state'] == 'NO_VERIFICADO'
    assert proof['read_only'] and proof['query_only'] and proof['snapshot_transaction']
    assert proof['real_orders_sent'] == 0 and type(proof['real_orders_sent']) is int
    assert type(document) is bytes and proof['document_sha256'] == hashlib.sha256(document).hexdigest()
    exported = json.dumps(proof)
    assert all(value not in exported for value in ('open-1','secret-paper','PRIVATE','<html','T000'))
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_render_and_independent_sql_share_one_pinned_snapshot_even_with_writer(db, monkeypatch):
    with sqlite3.connect(db) as c:
        c.execute('PRAGMA journal_mode=WAL')
    original = Projection.positions
    observed = []
    def positions(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        observed.append(self.store.connection)
        if len(observed) == 1:
            # Simulate a concurrent legitimate writer after the SQL check's
            # first projection read, before the real canonical page renderer.
            with sqlite3.connect(db) as writer:
                writer.execute("UPDATE paper_positions SET quantity='999' WHERE paper_id='open-1'")
        return result
    monkeypatch.setattr(Projection, 'positions', positions)
    proof, document = capture(db)
    assert proof['state'] == 'OBSERVED' and len(observed) >= 2
    assert all(connection is observed[0] for connection in observed)
    assert b'999' not in re.search(rb"<td data-label='Cantidad original'[^>]*>.*?</td>", document).group(0)
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT quantity FROM paper_positions WHERE paper_id='open-1'").fetchone()[0] == '999'


@pytest.mark.parametrize('defect', ['wrong_cell','wrong_dialog','missing_table','duplicate_table','wrong_row_id','wrong_clock_attr','duplicate_dialog_id'])
def test_source_projection_green_but_wrong_actual_render_never_green(db, monkeypatch, defect):
    actual = routes.build_page
    def tampered(*args, **kwargs):
        document, headers = actual(*args, **kwargs)
        if defect == 'wrong_cell':
            document = re.sub(r"(<td data-label='Cantidad original'[^>]*>).*?(</td>)",r'\1WRONG\2',document,count=1)
        elif defect == 'wrong_dialog':
            document = re.sub(r'(<dt>Moneda</dt><dd>).*?(</dd>)',r'\1WRONG\2',document,count=1)
        elif defect == 'missing_table':
            document = document.replace("id='main-table'","id='missing-table'",1)
        elif defect == 'duplicate_table':
            document = document.replace('</body>',"<table class='terminal-table' id='main-table'></table></body>",1)
        elif defect == 'wrong_row_id':
            document = re.sub(r"<tr id='main-table-[0-9a-f]{12}' data-row='true'>", "<tr id='wrong' data-row='true'>",document,count=1)
        elif defect == 'wrong_clock_attr':
            document = re.sub(r"(<td data-label='Apertura'[^>]*><time datetime=')[^']+", r"\g<1>2026-01-01T00:00:00Z",document,count=1)
        else:
            target = re.search(r"<dialog id='(main-table-[0-9a-f]{12}-dialog)'",document).group(1)
            document = document.replace('</body>',f"<div id='{target}'></div></body>",1)
        return document, headers
    monkeypatch.setattr(routes,'build_page',tampered)
    proof, document = capture(db)
    assert proof['state'] == 'BLOQUEADO' and document is None
    assert proof['universal_sql_state'] == proof['browser_same_document_state'] == 'NO_VERIFICADO'
    assert 'WRONG' not in json.dumps(proof)


def test_empty_measured_table_vs_unreadable_sql(db):
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM paper_positions WHERE status='OPEN'")
    proof, document = capture(db)
    assert proof['state'] == 'OBSERVED' and proof['total_rows'] == proof['sampled_rows'] == 0
    assert proof['row_field_matches'] == proof['dialog_field_matches'] == 0 and document is not None
    with sqlite3.connect(db) as c:
        c.execute('DROP TABLE paper_positions')
    proof, document = capture(db)
    assert proof['state'] == 'NO_VERIFICADO' and proof['total_rows'] is None and document is None


def test_paper_ledger_nonzero_blocks_before_render(db):
    with sqlite3.connect(db) as c:
        c.execute('UPDATE observer_state SET real_orders_sent=1')
    proof, document = capture(db)
    assert proof['state'] == 'BLOQUEADO' and proof['total_rows'] is None and document is None


def test_lost_transaction_after_render_never_returns_document(db, monkeypatch):
    actual = routes.build_page
    def lost(*args, **kwargs):
        document, headers = actual(*args, **kwargs)
        kwargs['_store'].connection.rollback()
        return document, headers
    monkeypatch.setattr(routes,'build_page',lost)
    proof, document = capture(db)
    assert proof['state'] == proof['source_check_state'] == 'NO_VERIFICADO' and document is None
    assert proof['snapshot_transaction'] is False and proof['real_orders_sent'] is None


def test_contract_bridge_partial_source_and_actual_denominators(db):
    from scripts import rc6_trader_same_cut_coverage as coverage

    release_sha, release_tree = "a" * 40, "b" * 40
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha=release_sha,
        expected_release_tree=release_tree)
    assert proof["state"] == "OBSERVED" and document is not None
    assert proof["source_coverage_state"] == "NO_VERIFICADO"
    assert proof["source_scope_complete"] is False
    assert proof["page_offset"] == 0 and proof["page_limit"] == 10
    assert proof["visible_rows"] == proof["total_rows"] == proof["sampled_rows"] == 1
    assert proof["full_row_field_count"] == 8
    assert proof["full_detail_field_counts"][0] > proof["dialog_field_matches"]
    assert proof["row_projection_field_matches"] == 8
    assert proof["dialog_projection_field_matches"] == proof["full_detail_field_counts"][0]
    assert proof["pager_parity"] is True
    evidence = proof["coverage_source_evidence"]
    assert len(evidence) == 2
    assert {e["viewport"] for e in evidence} == coverage.VIEWPORTS
    assert evidence[0]["capture"] == evidence[1]["capture"]
    for record in evidence:
        assert record["complete"] is False and record["truncated"] is False
        assert record["capture"]["document_sha256"] == hashlib.sha256(document).hexdigest()
        table = record["tables"][0]
        assert table["source_kind"] == "SQL" and table["independent_read_only"] is True
        assert table["complete"] is False and table["total_rows"] == 1
        assert table["rows"] == [{"ordinal":0, "row_fields":5, "detail_fields":15}]
    # Even an otherwise plausible source/DOM transport may not present this
    # partial source as complete same-cut coverage. No browser data fabricated.
    plan = tuple(coverage.ViewSpec(audit.ROUTE, "default", viewport,
        (coverage.TableSpec(audit.TABLE_ID, "SQL", 8, "REQUIRED", 16),))
        for viewport in ("desktop", "tablet"))
    result = coverage.validate_coverage(plan, evidence, [],
                 expected_release_sha=release_sha, expected_release_tree=release_tree)
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == "INCOMPLETE_OR_TRUNCATED"
    assert proof["browser_same_document_state"] == proof["runtime_binding_state"] == "NO_VERIFICADO"
    assert all(secret not in json.dumps(proof) for secret in ("T000", "open-1", "<html"))


def test_partial_bridge_capture_is_not_reused(db):
    kwargs = {"now":fixture.NOW, "expected_release_sha":"a"*40, "expected_release_tree":"b"*40}
    first, first_document = audit.capture_position_render(db, **kwargs)
    second, second_document = audit.capture_position_render(db, **kwargs)
    assert first["state"] == second["state"] == "OBSERVED"
    a, b = [p["coverage_source_evidence"][0]["capture"] for p in (first, second)]
    assert a["capture_sha256"] != b["capture_sha256"]
    assert a["cut_sha256"] != b["cut_sha256"]
    assert a["document_sha256"] == hashlib.sha256(first_document).hexdigest()
    assert b["document_sha256"] == hashlib.sha256(second_document).hexdigest()


@pytest.mark.parametrize("defect", ["wrong_total", "missing_pager", "extra_row_field",
                                   "missing_unverified_detail", "tampered_projection_only",
                                   "wrong_page_link"])
def test_full_render_and_pagination_drift_blocks_partial_evidence(db, monkeypatch, defect):
    if defect == "wrong_page_link":
        with sqlite3.connect(db) as c:
            for n in range(10):
                c.execute("""INSERT INTO paper_positions SELECT ?,?,asset_class,market,currency,settlement,
                    source,strategy_version,status,quantity,entry_price,entry_cost,stop_price,target_price,
                    opened_at,closed_at,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,
                    max_favorable,max_adverse FROM paper_positions WHERE paper_id='open-1'""",
                    (f"test-private-{n}",f"TEST{n}"))
    real = routes.build_page
    def tampered(*args, **kwargs):
        text, headers = real(*args, **kwargs)
        if defect == "wrong_total":
            text = text.replace("<span>1–1 de 1</span>", "<span>1–1 de 9</span>", 1)
        elif defect == "missing_pager":
            text = re.sub(r"<nav class='pager' aria-label='Paginación de main-table'>.*?</nav>", "", text, count=1)
        elif defect == "extra_row_field":
            text = text.replace("<td data-label='Detalle'>", "<td data-label='Extra'>BAD</td><td data-label='Detalle'>", 1)
        elif defect == "missing_unverified_detail":
            text = re.sub(r"<div><dt>Stop</dt><dd>.*?</dd></div>", "", text, count=1)
        elif defect == "tampered_projection_only":
            text = re.sub(r"(<td data-label='Motor ejecutor'[^>]*>).*?(</td>)",r"\1BAD\2",text,count=1)
        else:
            text = text.replace("href='/riesgo/posiciones?offset=10'", "href='/riesgo/posiciones?offset=11'", 1)
        return text, headers
    monkeypatch.setattr(routes, "build_page", tampered)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "BLOQUEADO" and document is None
    assert proof["coverage_source_evidence"] is None
    assert "BAD" not in json.dumps(proof)


def test_release_binding_is_paired_and_never_claims_runtime(db):
    proof, document = audit.capture_position_render(db, now=fixture.NOW, expected_release_sha="a"*40)
    assert proof["state"] == "NO_VERIFICADO" and document is None
    assert proof["coverage_source_evidence"] is None
    proof, document = capture(db)
    assert proof["state"] == "OBSERVED" and document is not None
    assert proof["coverage_source_evidence"] is None
    assert proof["runtime_binding_state"] == "NO_VERIFICADO"


def test_rollback_and_rebegin_even_if_caught_cannot_certify_same_cut(db, monkeypatch):
    real = routes.build_page
    def attempted(*args, **kwargs):
        document, headers = real(*args, **kwargs)
        connection = kwargs["_store"].connection
        try:
            connection.rollback()
            connection.execute("BEGIN")
        except sqlite3.Error:
            pass
        return document, headers
    monkeypatch.setattr(routes, "build_page", attempted)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "NO_VERIFICADO" and document is None
    assert proof["coverage_source_evidence"] is None


def test_query_only_switch_even_if_caught_blocks_capture(db, monkeypatch):
    real = routes.build_page
    def attempted(*args, **kwargs):
        document, headers = real(*args, **kwargs)
        connection = kwargs["_store"].connection
        try:
            connection.execute("PRAGMA query_only=OFF")
            connection.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
        return document, headers
    monkeypatch.setattr(routes, "build_page", attempted)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "NO_VERIFICADO" and document is None
    assert proof["coverage_source_evidence"] is None


@pytest.mark.parametrize("drift", ["replace_restore", "authorizer_clear", "isolation_toggle"])
def test_shared_guard_blocks_caught_transient_render_drift(db, monkeypatch, drift):
    from rc6_trader_dashboard.projection import Store

    real = routes.build_page
    def attempted(*args, **kwargs):
        document, headers = real(*args, **kwargs)
        store = kwargs["_store"]
        c = store.connection
        try:
            if drift == "replace_restore":
                with Store(db, now=fixture.NOW) as replacement:
                    try:
                        store.connection = replacement.connection
                    finally:
                        store.connection = c
            elif drift == "authorizer_clear":
                c.set_authorizer(None)
            else:
                c.execute("PRAGMA read_uncommitted=ON")
                c.execute("PRAGMA read_uncommitted=OFF")
        except sqlite3.Error:
            pass
        return document, headers
    monkeypatch.setattr(routes, "build_page", attempted)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "NO_VERIFICADO" and document is None
    assert proof["snapshot_transaction"] is False
    assert proof["coverage_source_evidence"] is None


@pytest.mark.parametrize("phase", ["child_active", "child_cleared"])
def test_position_render_parent_deadline_interrupts_nested_sql(db, monkeypatch, phase):
    import time

    ticks = [100.]
    monkeypatch.setattr(time, "monotonic", lambda: ticks[0])
    real = routes.build_page
    def attempted(*args, **kwargs):
        output = real(*args, **kwargs)
        c = kwargs["_store"].connection
        c.set_progress_handler(lambda: 0, 100)
        if phase == "child_cleared":
            c.set_progress_handler(None, 0)
        try:
            ticks[0] += audit.BUDGET_S + 1
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                c.execute("""WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL
                    SELECT x+1 FROM n WHERE x<10000) SELECT SUM(x) FROM n""").fetchone()
        finally:
            c.set_progress_handler(None, 0)
        return output
    monkeypatch.setattr(routes, "build_page", attempted)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "NO_VERIFICADO" and document is None
    assert proof["snapshot_transaction"] is False
    assert proof["coverage_source_evidence"] is None


def test_shorter_child_progress_interrupt_and_clear_still_allows_exact_parent_cut(db, monkeypatch):
    real = routes.build_page
    def measured(*args, **kwargs):
        output = real(*args, **kwargs)
        c = kwargs["_store"].connection
        query = """WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL
            SELECT x+1 FROM n WHERE x<10000) SELECT SUM(x) FROM n"""
        c.set_progress_handler(lambda: 1, 100)
        try:
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                c.execute(query).fetchone()
        finally:
            c.set_progress_handler(None, 0)
        assert c.execute(query).fetchone()[0] == 50005000
        return output
    monkeypatch.setattr(routes, "build_page", measured)
    proof, document = audit.capture_position_render(
        db, now=fixture.NOW, expected_release_sha="a"*40, expected_release_tree="b"*40)
    assert proof["state"] == "OBSERVED" and document is not None
    assert proof["snapshot_transaction"] is True
    assert proof["document_sha256"] == hashlib.sha256(document).hexdigest()
    assert proof["source_scope_complete"] is False

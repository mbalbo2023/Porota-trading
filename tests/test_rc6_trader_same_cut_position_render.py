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
    captured = []
    proof, document = audit.capture_position_render(db, now=fixture.NOW,
        expected_release_sha='a'*40, expected_release_tree='b'*40,
        private_fields_sink=captured.append)
    assert proof['state'] == 'OBSERVED' and len(observed) >= 2
    row, = captured[0]['main-table']
    assert dict(row['row_fields'])['Cantidad original'] == ['10,00', []]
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


@pytest.fixture
def residual_db(db):
    from datetime import timedelta
    start = (fixture.NOW - timedelta(minutes=5)).isoformat()
    with sqlite3.connect(db) as c:
        c.executescript("""CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,source TEXT,
            side TEXT,filled_at TEXT,quantity TEXT,price TEXT,costs TEXT,slippage TEXT);
            CREATE INDEX idx_spot_fills_position_side ON paper_fills(paper_id,side);
            CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,entry_cost TEXT,
            gross_pnl TEXT,net_pnl TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT,reason TEXT);
            CREATE INDEX idx_spot_sales_position ON paper_spot_sales(paper_id);""")
        c.execute("UPDATE paper_positions SET opened_at=? WHERE paper_id='open-1'", (start,))
        c.execute("INSERT INTO paper_fills VALUES(1,'open-1','PRODUCTION_PAPER','BUY_SIMULATED',?,'10','100','1','0')", (start,))
        c.execute("INSERT INTO paper_fills VALUES(2,'open-1','PRODUCTION_PAPER','SELL_SIMULATED',?,'3','105','0.1','0')", (fixture.STAMP,))
        c.execute("""INSERT INTO paper_spot_sales VALUES(2,'open-1','0.3','15','14.6','314.9',?,
            'fixture','fixture')""", (fixture.STAMP,))
    return db


def test_residual_quantity_independent_sql_and_detail_only_in_same_cut(residual_db):
    proof, raw = audit.capture_position_render(residual_db, now=fixture.NOW,
                expected_release_sha='a'*40, expected_release_tree='b'*40)
    assert proof["state"] == "OBSERVED" and raw is not None
    assert proof["residual_quantity_state"] == "OBSERVED"
    assert proof["residual_quantity_source_rows"] == proof["residual_quantity_render_matches"] == 1
    assert proof["residual_quantity_unverified_rows"] == 0
    assert proof["row_field_matches"] == 5 and proof["dialog_field_matches"] == 16
    assert proof["financial_lots_exit_pnl_state"] == proof["universal_sql_state"] == "NO_VERIFICADO"
    assert proof["coverage_source_evidence"][0]["tables"][0]["rows"] == [
        {"ordinal":0,"row_fields":5,"detail_fields":16}]
    assert proof["source_scope_complete"] is False and b"Cantidad remanente verificada" in raw
    assert "open-1" not in json.dumps(proof)


def test_projection_and_html_agree_on_wrong_residual_still_blocked(residual_db,monkeypatch):
    real=Projection.positions
    def wrong(self,*a,**kw):
        page=real(self,*a,**kw)
        for row in page.rows:
            if row["paper_id"]=="open-1":
                row["remaining_quantity"]="999"
        return page
    monkeypatch.setattr(Projection,"positions",wrong)
    captured=[]
    proof,raw=audit.capture_position_render(residual_db, now=fixture.NOW,
        expected_release_sha='a'*40, expected_release_tree='b'*40,
        private_fields_sink=captured.append)
    assert proof["state"]=="BLOQUEADO" and raw is None and captured==[]
    assert proof["reason"]=="POSITION_RESIDUAL_PROJECTION_MISMATCH"
    assert "999" not in json.dumps(proof)


@pytest.mark.parametrize("sql",[
    "DELETE FROM paper_spot_sales WHERE fill_id=2",
    "UPDATE paper_spot_sales SET paper_id='other' WHERE fill_id=2",
    "INSERT INTO paper_spot_sales VALUES(99,'open-1','0','0','0','0',NULL,'fixture','fixture')",
    "UPDATE paper_fills SET source='PAPER' WHERE id=2",
    "UPDATE paper_fills SET quantity='-3' WHERE id=2",
    "UPDATE paper_fills SET quantity='10' WHERE id=2",
    "UPDATE paper_fills SET filled_at='2026-10-05T10:00:00Z' WHERE id=2",
    "UPDATE paper_fills SET quantity='11' WHERE id=1",
])
def test_residual_source_contradiction_not_promoted_even_when_projection_refuses(residual_db,sql):
    with sqlite3.connect(residual_db) as c:c.executescript(sql)
    proof,raw=capture(residual_db)
    assert proof["state"]=="BLOQUEADO" and raw is None
    assert proof["reason"]=="POSITION_RESIDUAL_SOURCE_CONTRADICTION"


@pytest.mark.parametrize("sql",[
    "DELETE FROM paper_fills WHERE id=1",
    "DROP TABLE paper_spot_sales",
    "UPDATE paper_positions SET asset_class='OPCIONES' WHERE paper_id='open-1'",
])
def test_absent_opening_sidecar_or_outside_scope_does_not_infer_residual(residual_db,sql):
    with sqlite3.connect(residual_db) as c:c.executescript(sql)
    proof,raw=capture(residual_db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["residual_quantity_state"]=="NO_VERIFICADO"
    assert proof["residual_quantity_source_rows"]==proof["residual_quantity_render_matches"]==0
    assert proof["residual_quantity_unverified_rows"]==1 and proof["dialog_field_matches"]==15


def test_future_sale_is_not_subtracted_from_historical_cut(residual_db):
    from datetime import timedelta
    future=(fixture.NOW+timedelta(microseconds=1)).isoformat()
    with sqlite3.connect(residual_db) as c:c.execute("UPDATE paper_fills SET filled_at=? WHERE id=2",(future,))
    proof,raw=capture(residual_db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["residual_quantity_render_matches"]==1
    # Production projection and independent SQL see the historical quantity.
    detail=re.search(rb"<dt>Cantidad remanente verificada</dt><dd>(.*?)</dd>",raw).group(1)
    assert b"10" in detail and b"7" not in detail


def test_missing_projection_residual_is_not_counted_as_sql_render_match(residual_db,monkeypatch):
    real=Projection.positions
    def unavailable(self,*a,**kw):
        page=real(self,*a,**kw)
        for row in page.rows:row["remaining_quantity"]=None
        return page
    monkeypatch.setattr(Projection,"positions",unavailable)
    proof,raw=capture(residual_db)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["residual_quantity_source_rows"]==1
    assert proof["residual_quantity_render_matches"]==0
    assert proof["residual_quantity_state"]=="NO_VERIFICADO" and proof["dialog_field_matches"]==15


def test_residual_first_ten_mixed_rows_preserve_per_dialog_coverage(residual_db):
    with sqlite3.connect(residual_db) as c:
        for n in range(12):
            key=f"zz-private-{n:02d}"
            c.execute("""INSERT INTO paper_positions SELECT ?,?,asset_class,market,currency,settlement,
                source,strategy_version,status,quantity,entry_price,entry_cost,stop_price,target_price,
                opened_at,closed_at,exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,
                max_favorable,max_adverse FROM paper_positions WHERE paper_id='open-1'""", (key,key))
        c.execute("""INSERT INTO paper_fills SELECT 3,'zz-private-00',source,side,filled_at,
                     quantity,price,costs,slippage FROM paper_fills WHERE id=1""")
        # The thirteenth parent is outside the requested visible page. This
        # contradiction is NOT independently measured and not certified here.
        c.execute("""INSERT INTO paper_fills SELECT 4,'zz-private-11',source,side,filled_at,
                     '-1',price,costs,slippage FROM paper_fills WHERE id=2""")
    captured=[]
    proof,raw=audit.capture_position_render(residual_db,now=fixture.NOW,
                  expected_release_sha="a"*40,expected_release_tree="b"*40,
                  private_fields_sink=captured.append)
    assert proof["state"]=="OBSERVED" and raw is not None
    assert proof["total_rows"]==13 and proof["sampled_rows"]==10
    rows = captured[0]["main-table"]
    assert len(rows) == 10
    assert [row["row_id"] for row in rows] == [
        "main-table-" + hashlib.sha256(f"{key}:{index}".encode()).hexdigest()[:12]
        for index,key in enumerate(["open-1"] + [f"zz-private-{n:02d}" for n in range(9)])]
    assert [len(row["detail_fields"]) for row in rows] == [16,16]+[15]*8
    assert all(len(row["row_fields"]) == 5 for row in rows)
    assert proof["residual_quantity_render_matches"]==2 and proof["residual_quantity_unverified_rows"]==8
    assert proof["dialog_field_matches"]==152
    details=proof["coverage_source_evidence"][0]["tables"][0]["rows"]
    assert [row["detail_fields"] for row in details]==[16,16]+[15]*8
    assert proof["source_scope_complete"] is False and proof["universal_sql_state"]=="NO_VERIFICADO"
    assert "zz-private" not in json.dumps(proof)


@pytest.mark.parametrize("sql",[
    "UPDATE paper_fills SET filled_at='missing',quantity='-3' WHERE id=2",
    "UPDATE paper_fills SET filled_at='missing',quantity='11' WHERE id=1",
])
def test_measured_residual_quantity_contradiction_not_hidden_by_missing_clock(residual_db,sql):
    with sqlite3.connect(residual_db) as c:c.execute(sql)
    proof,raw=capture(residual_db)
    assert proof["state"]=="BLOQUEADO" and raw is None
    assert proof["reason"]=="POSITION_RESIDUAL_SOURCE_CONTRADICTION"


def test_residual_sql_uses_same_snapshot_as_projection_during_concurrent_fill_update(residual_db,monkeypatch):
    with sqlite3.connect(residual_db) as c:c.execute("PRAGMA journal_mode=WAL")
    real=Projection.positions
    observations=[]
    def positions(self,*a,**kw):
        page=real(self,*a,**kw)
        observations.append(self.store.connection)
        if len(observations)==1:
            with sqlite3.connect(residual_db) as writer:
                writer.execute("UPDATE paper_fills SET quantity='4' WHERE id=2")
                writer.execute("""UPDATE paper_spot_sales SET entry_cost='0.4',
                    gross_pnl='20',net_pnl='19.5',net_proceeds='419.9' WHERE fill_id=2""")
        return page
    monkeypatch.setattr(Projection,"positions",positions)
    proof,raw=capture(residual_db)
    assert proof["state"]=="OBSERVED" and proof["residual_quantity_render_matches"]==1
    assert raw is not None and len(observations)>=2 and all(c is observations[0] for c in observations)
    detail=re.search(rb"<dt>Cantidad remanente verificada</dt><dd>(.*?)</dd>",raw).group(1)
    assert b"7" in detail and b"6" not in detail
    with sqlite3.connect(residual_db) as c:
        assert c.execute("SELECT quantity FROM paper_fills WHERE id=2").fetchone()[0]=="4"


def test_private_sink_contains_only_independently_checked_position_facts(residual_db):
    captured = []
    before = hashlib.sha256(residual_db.read_bytes()).hexdigest()
    proof, raw = audit.capture_position_render(
        residual_db, now=fixture.NOW, expected_release_sha='a'*40,
        expected_release_tree='b'*40, private_fields_sink=captured.append)
    assert proof['state'] == 'OBSERVED' and len(captured) == 1
    assert proof['document_sha256'] == hashlib.sha256(raw).hexdigest()
    assert proof['source_scope_complete'] is False
    assert proof['universal_sql_state'] == proof['browser_same_document_state'] == 'NO_VERIFICADO'
    assert set(captured[0]) == {'main-table'}
    row, = captured[0]['main-table']
    assert set(row) == {'row_id', 'row_fields', 'detail_fields'}
    assert row['row_id'] == 'main-table-' + hashlib.sha256(b'open-1:0').hexdigest()[:12]
    assert json.loads(json.dumps(captured[0])) == captured[0]  # exact private wire shape
    assert len(row['row_fields']) == proof['row_field_matches'] == 5
    assert len(row['detail_fields']) == proof['dialog_field_matches'] == 16
    checked_row = dict(row['row_fields'])
    checked_detail = dict(row['detail_fields'])
    assert set(checked_row) == {'Instrumento', 'Apertura', 'Cantidad original',
                               'Precio de entrada', 'Frescura de la marca'}
    assert checked_row['Instrumento'] == ['T000', []]
    assert checked_row['Cantidad original'] == ['10,00', []]
    assert checked_row['Precio de entrada'] == ['100,00 ARS', []]
    assert checked_row['Apertura'][1] == [['time', 'datetime', '2026-10-05T15:55:00+00:00']]
    assert checked_detail['Cantidad remanente verificada'] == ['7,00', []]
    assert checked_detail['Moneda'] == ['ARS', []]
    assert checked_detail['Marca indicativa'] == ['103,00 ARS', []]
    assert all(checked_detail[label] == signature for label, signature in row['row_fields'])
    assert set(checked_detail) - set(checked_row) == {
        'Familia', 'Mercado', 'Moneda', 'Settlement', 'Costos de entrada pagados',
        'Marca indicativa', 'Reloj de la marca', 'Registro de la marca',
        'Versión nativa del motor', 'Fuente', 'Cantidad remanente verificada'}
    exported = json.dumps(proof)
    assert all(secret not in exported for secret in (row['row_id'], 'T000', '7,00', '100,00 ARS'))
    assert hashlib.sha256(residual_db.read_bytes()).hexdigest() == before


@pytest.mark.parametrize('defect', ('missing_detail', 'extra_detail', 'forged_value', 'rollback', 'no_release'))
def test_private_sink_never_delivers_unverified_or_ambiguous_render(db, monkeypatch, defect):
    calls = []
    real = routes.build_page
    def tampered(*args, **kwargs):
        document, headers = real(*args, **kwargs)
        if defect == 'missing_detail':
            document = re.sub(r"<div><dt>Moneda</dt><dd>.*?</dd></div>", '', document, count=1)
        elif defect == 'extra_detail':
            document = document.replace('<dt>Moneda</dt><dd>ARS</dd>',
                '<dt>Moneda</dt><dd>ARS</dd></div><div><dt>EXTRA</dt><dd>BAD</dd>', 1)
        elif defect == 'forged_value':
            document = re.sub(r"(<td data-label='Cantidad original'[^>]*>).*?</td>", r'\g<1>999</td>', document, count=1)
        elif defect == 'rollback':
            kwargs['_store'].connection.rollback()
        return document, headers
    monkeypatch.setattr(routes, 'build_page', tampered)
    release = {} if defect == 'no_release' else {'expected_release_sha':'a'*40, 'expected_release_tree':'b'*40}
    proof, raw = audit.capture_position_render(db, now=fixture.NOW, private_fields_sink=calls.append, **release)
    assert proof['state'] != 'OBSERVED' and raw is None and calls == []
    assert 'BAD' not in json.dumps(proof)


def test_private_sink_missing_residual_and_measured_empty_are_distinct(db):
    captured = []
    kwargs = {'now': fixture.NOW, 'expected_release_sha': 'a'*40,
              'expected_release_tree': 'b'*40, 'private_fields_sink': captured.append}
    proof, raw = audit.capture_position_render(db, **kwargs)
    assert proof['state'] == 'OBSERVED' and raw
    row, = captured[0]['main-table']
    assert len(row['detail_fields']) == proof['dialog_field_matches'] == 15
    assert 'Cantidad remanente verificada' not in dict(row['detail_fields'])
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM paper_positions WHERE status='OPEN'")
    proof, raw = audit.capture_position_render(db, **kwargs)
    assert proof['state'] == 'OBSERVED' and raw and proof['total_rows'] == 0
    assert captured[1] == {'main-table': []}

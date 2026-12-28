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
    proof, document = capture(db)
    assert proof['state'] == 'OBSERVED' and proof['route'] == '/riesgo/posiciones'
    assert proof['table_id'] == 'main-table' and proof['total_rows'] == 13 and proof['sampled_rows'] == 10
    assert proof['row_identity_matches'] == proof['dialog_identity_matches'] == 10
    assert proof['row_field_matches'] == 50 and proof['dialog_field_matches'] == 150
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

"""Rootless host transaction with the actual native FI ledger (no Docker)."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

from scripts import porota_rootless_host as host
from rc6_fixed_income_admin_cancel import plan_open_fi_admin_cancel, validate_cancellation
from test_rc6_fixed_income_admin_cancel import broker, PAPER  # reuse synthetic native BUY fixture


def test_actual_fi_ledger_closes_only_after_rootless_writer_retirement(broker):
    path = Path(broker.store.path)
    at = datetime(2026, 12, 22, 20, 50, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at.replace(tzinfo=None)

    with closing(broker.store.connect()) as connection:
        plan = plan_open_fi_admin_cancel(connection, PAPER, at.isoformat())
    before = host.database_snapshot(path)
    old = {'source_sha': 'a'*40, 'source_tree': 'b'*40, 'attempt': '99-1',
           'roles': {'observer': 'a'*64, 'dashboard': 'b'*64}}
    new = {'source_sha': 'e'*40, 'source_tree': 'f'*40, 'attempt': '100-1'}
    transfer = host.NativeFundTransfer(None, old, new)
    state = {'Running': True, 'Restarting': False}
    manager = SimpleNamespace(check_role=lambda *_: {'State': state})
    request = host.fi_admin_request(hashlib.sha256(PAPER.encode()).hexdigest(), '123', plan['plan_sha256'])
    admin = host.FiAdminCancellation(manager, transfer, request)
    with patch.object(host, 'datetime', Clock), patch.object(transfer, 'verify_owner'):
        with host.paper_exit_handoff(path, before, allow_native_fund_handoff=True,
                predecessor=transfer, fi_admin=admin, read_only=True):
            pass
        with host.paper_exit_handoff(path, before, allow_native_fund_handoff=True,
                predecessor=transfer, fi_admin=admin):
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as observer:
                assert observer.execute('SELECT status FROM paper_positions').fetchone()[0] == 'OPEN'
            state['Running'] = False
        admin.confirm(path)
    assert host.database_snapshot(path) == before
    with closing(broker.store.connect()) as connection:
        checked = validate_cancellation(connection, PAPER)
        assert checked['receipt_sha256'] == admin.receipt['receipt_sha256']
        assert checked['authority']['predecessor_attempt'] == old['attempt']
        assert checked['authority']['approval_comment_id'] == request['approval_comment_id']
        assert connection.execute("SELECT count(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == 0
    assert admin.receipt['verified_after_start'] is True
    assert PAPER not in json.dumps(admin.receipt)

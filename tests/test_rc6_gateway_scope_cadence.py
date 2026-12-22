"""Gateway scope refresh keeps native identity and EXIT while avoiding repeated static checks."""
from contextlib import closing
from datetime import timedelta
import sqlite3
from types import SimpleNamespace

import bu_instrument_catalog as catalog
from bv_paper_runtime import _iol_gateway_scopes
from rc6_iol_eod_catalog import _Reader
from tests.test_rc6_303_catalog_identity import database, DEBT, NOW, _mixed_catalog


FIELDS = ("symbol", "asset_class", "market", "currency", "settlement")


def test_gateway_scope_cold_warm_and_revisions_match_full_snapshot(database, monkeypatch):
    with closing(sqlite3.connect(database)) as db, db:
        _mixed_catalog(db, divisor=100)
    reader = _Reader(database)
    positions = [dict(zip(FIELDS, DEBT)), dict(zip(FIELDS, DEBT))]
    store = SimpleNamespace(path=database, connect=reader.connect,
                            exit_positions=lambda: (positions, []))
    class Hints:
        def refresh(self, store, inventory, scanner, now):
            # The lazy map supplies freshly materialized rows on demand.
            self.candidates = frozenset(k for k in scanner if k == DEBT and inventory[k]["raw"])
        def clear(self):
            self.candidates = frozenset()

    original = catalog.iol_spot_catalog
    # Keep the baseline independent of the optimized path and its static cache.
    def full(*args, **kwargs):
        kwargs.pop("scanner_plan", None)
        return original(*args, **kwargs)

    def scopes(at):
        hints = Hints()
        daily = set()
        result = _iol_gateway_scopes(store, now=at, daily_only=daily, hints=hints)
        return result, daily, hints.candidates

    def compare(at):
        with monkeypatch.context() as ctx:
            ctx.setattr(catalog, "iol_spot_catalog", full)
            expected = scopes(at)
        actual = scopes(at)
        assert actual == expected
        return actual

    first, _, _ = compare(NOW)
    assert first[1] == (DEBT, DEBT)
    assert DEBT in first[0]["scanner"] and DEBT in first[2] and DEBT not in first[3]
    assert compare(NOW + timedelta(seconds=15))[0] == first

    # New ledger veto and existing EXIT obligation must both be observed.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE candidate_identity_v2 SET status='PAUSED_EXPLICIT', detail='OPERATOR_PAUSED' WHERE ticker=?", (DEBT[0],))
    changed, _, _ = compare(NOW + timedelta(seconds=30))
    assert DEBT not in changed[0]["scanner"] and changed[1] == (DEBT, DEBT)
    positions.pop()
    assert compare(NOW + timedelta(seconds=45))[0][1] == (DEBT,)

    # Static cache never authorizes expired catalogue clocks or old review rows.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE financial_instrument_catalog SET last_seen_at='2000-01-01T00:00:00+00:00'")
    assert compare(NOW + timedelta(seconds=60))[0][1] == (DEBT,)


def test_gateway_scope_warm_skips_static_contract_reparse(database, monkeypatch):
    reader = _Reader(database)
    store = SimpleNamespace(path=database, connect=reader.connect, exit_positions=lambda: ([], []))
    calls = []
    original = catalog.contract_for

    def counted(row):
        calls.append(row["ticker"])
        return original(row)

    monkeypatch.setattr(catalog, "contract_for", counted)
    first = _iol_gateway_scopes(store, now=NOW)
    assert DEBT in first[0]["scanner"] and calls == [DEBT[0]]
    assert _iol_gateway_scopes(store, now=NOW + timedelta(seconds=15)) == first
    assert calls == [DEBT[0]]
    # Changed raw input cannot hit the static row digest.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE financial_instrument_catalog SET metadata_json=metadata_json || ' ' WHERE ticker=?", (DEBT[0],))
    assert _iol_gateway_scopes(store, now=NOW + timedelta(seconds=30)) == first
    assert calls == [DEBT[0], DEBT[0]]


def test_closed_only_skips_advisory_census_without_retiring_native_scope(tmp_path, monkeypatch):
    from datetime import datetime
    from be_paper_engine import PaperStore
    from rc6_sector_coverage import StreamCandidateHints
    from tests.test_rc6_sector_coverage_dashboard import seed
    import es_policy_context_rc6 as policy

    store = PaperStore(str(seed(tmp_path, monkeypatch)))
    # Preserve an EXIT obligation even when the WS candidate hints are empty.
    etf = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    monkeypatch.setattr(store, "exit_positions", lambda: ([dict(zip(FIELDS, etf))], []))
    hints = StreamCandidateHints()
    calls = []
    original = policy._explicit_sector_map

    def count(*args, **kwargs):
        calls.append(kwargs["at"])
        return original(*args, **kwargs)

    monkeypatch.setattr(policy, "_explicit_sector_map", count)
    for raw, active, expected_calls in (
            ("2026-12-14T10:14:59-03:00", False, 0),
            ("2026-12-14T10:15:00-03:00", True, 1),
            ("2026-12-14T10:30:00-03:00", True, 2),
            ("2026-12-14T17:00:00-03:00", False, 2),
            ("2026-12-14T17:00:15-03:00", False, 2),
            ("2026-12-15T10:15:00-03:00", True, 3)):
        at = datetime.fromisoformat(raw)
        daily, expected_daily = set(), set()
        expected = _iol_gateway_scopes(store, now=at, daily_only=expected_daily)
        actual = _iol_gateway_scopes(store, now=at, daily_only=daily, hints=hints)
        assert actual == expected and daily == expected_daily
        assert actual[1] == (etf,) and etf in actual[0]["scanner"]
        assert len(calls) == expected_calls
        if active:
            assert etf in hints.candidates
        else:
            assert hints.candidates == frozenset() and hints._as_of is None

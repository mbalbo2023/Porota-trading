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


def test_native_identity_hot_path_preserves_exact_validation_without_generator(monkeypatch):
    import pytest
    import rc6_iol_market_gateway as gateway

    class StrSubclass(str):
        pass

    class TupleSubclass(tuple):
        pass

    # Existing subclass handling must retain the original validation; neither
    # unicode/string subclasses nor a noncanonical wire coordinate is accepted.
    assert gateway._identity(TupleSubclass(DEBT)) == DEBT
    with pytest.raises(ValueError, match='IOL_GATEWAY_EXACT_IDENTITY_REQUIRED'):
        gateway._identity((StrSubclass(DEBT[0]), *DEBT[1:]))
    with pytest.raises(ValueError, match='IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED'):
        gateway._identity(('DLR/DIC26', 'FUTUROS', 'A3', 'ARS', 'INMEDIATA'))
    def fail_generator(*args):
        pytest.fail('native exact tuple/list must validate coordinates without a generator')
    monkeypatch.setattr(gateway, 'any', fail_generator, raising=False)
    assert gateway._identity(DEBT) == gateway._identity(list(DEBT)) == DEBT
    index = ('MERVAL', 'INDICES', 'BYMA', 'ARS', 'A-24HS')
    assert gateway._identity(index, daily_reference=True) == index
    with pytest.raises(ValueError, match='IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED'):
        gateway._identity(index)
    with pytest.raises(ValueError, match='IOL_GATEWAY_EXACT_IDENTITY_REQUIRED'):
        gateway._identity((None, *DEBT[1:]))
    with pytest.raises(ValueError, match='IOL_GATEWAY_EXACT_IDENTITY_REQUIRED'):
        gateway._identity(DEBT[:4])


def test_gateway_reference_inventory_reads_positional_tuples_without_mutating_row_factory(database, monkeypatch):
    import rc6_reference_identity as reference
    from bv_paper_runtime import iol_reference_inventory
    original = reference.reference_plan
    with closing(sqlite3.connect(database)) as db, db:
        # Exercise nontrivial aliases; historical labels do not grant T+1.
        _mixed_catalog(db, divisor=100)
        db.execute("UPDATE financial_instrument_catalog SET settlement_source='PPI_FIELD' WHERE ticker=?", (DEBT[0],))
    reader = _Reader(database)
    expected_daily = set()
    expected = iol_reference_inventory(reader, now=NOW, daily_only=expected_daily)
    cuts = []
    def positional(connection, inventory, scanner, now, **kwargs):
        assert connection.in_transaction
        assert connection.row_factory is sqlite3.Row
        assert all(type(row) is tuple for row in inventory)
        cuts.append(len(inventory))
        return original(connection, inventory, scanner, now, **kwargs)
    monkeypatch.setattr(reference, 'reference_plan', positional)
    actual_daily = set()
    actual = iol_reference_inventory(reader, now=NOW, daily_only=actual_daily)
    assert cuts and cuts[0] > len(actual[0])
    assert actual == expected and actual_daily == expected_daily
    assert DEBT not in actual[2]


def test_verified_quiet_key_projection_matches_full_scope_and_not_active(database):
    """Quiet gateway reduces raw-row residency, not native/reference identities."""
    import pytest
    from datetime import datetime
    from rc6_sector_coverage import StreamCandidateHints

    reader = _Reader(database)
    positions = [dict(zip(FIELDS, DEBT)), dict(zip(FIELDS, DEBT))]
    store = SimpleNamespace(path=database, connect=reader.connect,
                            exit_positions=lambda: (positions, []))

    def compare(at):
        full_daily, quiet_daily = set(), set()
        full_hints, quiet_hints = StreamCandidateHints(), StreamCandidateHints()
        full = _iol_gateway_scopes(store, now=at, daily_only=full_daily, hints=full_hints)
        quiet = _iol_gateway_scopes(store, now=at, daily_only=quiet_daily, hints=quiet_hints,
                                    quiet_keys_only=True)
        assert quiet == full and quiet_daily == full_daily
        assert quiet_hints.candidates == full_hints.candidates == frozenset()
        assert quiet[1] == (DEBT, DEBT)
        return quiet

    with closing(sqlite3.connect(database)) as db, db:
        _mixed_catalog(db, divisor=100)
    original = compare(NOW)
    assert DEBT in original[0]["scanner"] and DEBT in original[2] and DEBT not in original[3]
    with closing(sqlite3.connect(database)) as db, db:
        # Source-label changes alone are not a PPI attestation. Preserve the
        # scanner's fail-closed guard while comparing both projections.
        db.execute("UPDATE financial_instrument_catalog SET settlement_source='PPI_FIELD' WHERE ticker=?",
                   (DEBT[0],))
    source_only = compare(NOW)
    assert DEBT not in source_only[0]["scanner"] and DEBT in source_only[2]
    with closing(sqlite3.connect(database)) as db, db:
        # Complete the actual five-coordinate provider observation and publish
        # a matching available ledger rather than merely changing a label.
        db.execute("""UPDATE financial_instrument_catalog
                      SET metadata_json=json_set(metadata_json,'$.settlement',?)
                      WHERE ticker=?""", (DEBT[4], DEBT[0]))
        db.execute("UPDATE candidate_identity_v2 SET can_simulate=1, detail='READY_PAPER_SPOT' WHERE ticker=?",
                   (DEBT[0],))
    first = compare(NOW)
    assert DEBT in first[0]["scanner"] and DEBT in first[2] and DEBT not in first[3]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""UPDATE candidate_identity_v2
                      SET can_simulate=0, status='PAUSED_EXPLICIT', detail='OPERATOR_PAUSED'
                      WHERE ticker=?""", (DEBT[0],))
    after = compare(NOW + timedelta(seconds=15))
    assert DEBT not in after[0]["scanner"] and DEBT in after[1]
    for active in ("2026-12-14T10:15:00-03:00", "2026-12-14T17:30:00-03:00"):
        with pytest.raises(ValueError, match="IOL_GATEWAY_QUIET_KEYS_OUTSIDE_CLOSED"):
            _iol_gateway_scopes(store, now=datetime.fromisoformat(active), quiet_keys_only=True)

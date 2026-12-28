"""The native FI reader never reuses stale or mutable collector economics."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from rc6_fixed_income_paper_model import (
    _MAX_REFERENCE_BYTES, _nominal_reference_snapshot, _reference_route_index,
    nominal_terms, reference_snapshot,
)
import rc6_fixed_income_paper_model as model
import rc6_fixed_income_paper_contract as debt
from test_rc6_native_fixed_income_paper_model import contract


AT = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
KEY = ('AL30', 'BONOS', 'BYMA', 'ARS', 'A-24HS')


def row(symbol='AL30', family='BONOS', currency='ARS', at=AT, term='A-24HS'):
    return {'ticker': symbol, 'instrument_type': family, 'market': 'BYMA', 'currency': currency,
            'settlement': term, 'observed_at': at.isoformat(), 'marker': {'value': 1}}


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv('POROTA_IOL_OBSERVATION_ROOT', str(tmp_path))
    _reference_route_index.cache_clear()
    yield tmp_path/'iol_family_reference_latest.json', SimpleNamespace(path=str(tmp_path/'paper.db'))
    _reference_route_index.cache_clear()


def publish(path, records):
    path.write_text(json.dumps({'source': 'IOL_MCP', 'records': records}))


def test_same_route_exact_group_cutoff_and_mutation_isolation(source, monkeypatch):
    path, store = source
    records = [row(), row(currency='USD_MEP'), row(family='LETRAS', at=AT+timedelta(seconds=1)),
               row(symbol='OTHER'), row(term='INMEDIATA'), row(family='ACCIONES'),
               {**row(), 'observed_at': 'not-a-clock'}, None, 3, 'malformed']
    publish(path, records)
    original = Path.open
    reads = []
    sizes = []
    class TracedStream:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def fileno(self):
            return self.stream.fileno()
        def read(self, size):
            sizes.append(size)
            return self.stream.read(size)
    def counted(file, *args, **kwargs):
        stream = original(file, *args, **kwargs)
        if file == path:
            reads.append(file)
            return TracedStream(stream)
        return stream
    monkeypatch.setattr(Path, 'open', counted)
    full = reference_snapshot(store)
    reads.clear()
    sizes.clear()
    for at in (AT-timedelta(seconds=1), AT, AT+timedelta(seconds=1)):
        relevant = _nominal_reference_snapshot(store, KEY)
        assert len(relevant['records']) == 4
        assert debt._receipt_groups(relevant, at).get(KEY, []) == debt._receipt_groups(full, at).get(KEY, [])
        relevant['records'][0]['marker']['value'] = 999
    assert len(reads) == 1
    assert sizes == [path.stat().st_size + 1]
    assert _nominal_reference_snapshot(store, KEY)['records'][0]['marker']['value'] == 1


def test_atomic_replacement_and_in_place_rewrite_with_preserved_mtime(source):
    path, store = source
    publish(path, [row()])
    assert _nominal_reference_snapshot(store, KEY)['records'][0]['marker']['value'] == 1
    before = path.stat()
    updated = row()
    updated['marker']['value'] = 2
    temp = path.with_suffix('.new')
    publish(temp, [updated])
    os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(temp, path)
    assert _nominal_reference_snapshot(store, KEY)['records'][0]['marker']['value'] == 2
    replaced = path.stat()
    updated['marker']['value'] = 3
    publish(path, [updated])
    os.utime(path, ns=(replaced.st_atime_ns, replaced.st_mtime_ns))
    assert path.stat().st_size == replaced.st_size
    assert _nominal_reference_snapshot(store, KEY)['records'][0]['marker']['value'] == 3


def test_change_during_cached_read_is_unavailable_not_prior_economics(source, monkeypatch):
    path, store = source
    publish(path, [row()])
    assert _nominal_reference_snapshot(store, KEY)['records']
    original = model._reference_route_index
    def replace(path_arg, version):
        result = original(path_arg, version)
        publish(path, [row(symbol='DIFFERENT')])
        return result
    monkeypatch.setattr(model, '_reference_route_index', replace)
    with pytest.raises(ValueError, match='FI_MODEL_REFERENCE_UNAVAILABLE'):
        _nominal_reference_snapshot(store, KEY)


def test_bounds_and_missing_dated_fallback(source):
    path, store = source
    assert _nominal_reference_snapshot(store, KEY) == {}
    path.write_text('{invalid')
    with pytest.raises(ValueError, match='FI_MODEL_REFERENCE_UNAVAILABLE'):
        _nominal_reference_snapshot(store, KEY)
    with path.open('wb') as handle:
        handle.truncate(_MAX_REFERENCE_BYTES + 1)
    with pytest.raises(ValueError, match='FI_MODEL_REFERENCE_UNAVAILABLE'):
        _nominal_reference_snapshot(store, KEY)


def test_nominal_terms_implicit_matches_full_explicit_source(source):
    path, store = source
    publish(path, [row(symbol='NOTHELD', family='LETRAS')])
    spec = contract('AL30', 'BONOS')
    assert nominal_terms(KEY, spec, AT, store=store) == nominal_terms(KEY, spec, AT, snapshot=reference_snapshot(store))


def test_conflicting_currency_and_family_stays_ambiguous_in_nominal_model(source):
    path, store = source
    spec = contract('AL30', 'BONOS')
    publish(path, [row(), row(currency='USD_MEP'), row(family='LETRAS')])
    full = reference_snapshot(store)
    for supplied in (None, full):
        with pytest.raises(ValueError, match='FI_MODEL_SCHEDULE_AMBIGUOUS'):
            nominal_terms(KEY, spec, AT, store=store, snapshot=supplied)


def test_noniterable_records_preserves_legacy_error(source):
    path, store = source
    publish(path, 4)
    spec = contract('AL30', 'BONOS')
    for supplied in (None, reference_snapshot(store)):
        with pytest.raises(TypeError):
            nominal_terms(KEY, spec, AT, store=store, snapshot=supplied)

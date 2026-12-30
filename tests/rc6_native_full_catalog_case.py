"""Synthetic full-cardinality native PAPER selection, measured in a fresh process."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import resource
import sqlite3
import sys
import time

from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from cf_intraday_scalping import init_schema
from rc6_dynamic_universe.common import digest
from rc6_paper_evidence_files import EvidenceFiles
from rc6_paper_selection_contract import FILE, PAYLOAD_LIMIT, root, ledger_source_identity
from rc6_paper_selection_reader import STATE, read_paper_operational_selection
from rc6_paper_selector_core import PaperSelectionCore


# Exact predecessor synthetic cardinality, not a sampled or provider dataset.
SHAPE = {
    'BONOS': (3012, 2414), 'OBLIGACIONES': (5018, 3639), 'FCI': (1082, 1060),
    'ACCIONES': (198, 163), 'CEDEARS': (2441, 1266), 'LETRAS': (53, 38),
    'FUTUROS': (203, 0), 'OPCIONES': (2502, 1317), 'CAUCIONES': (10, 5),
    'ON': (91, 0), 'INDICES': (1, 0),
}
OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)
PRE = OPEN - timedelta(minutes=10)


def _rows():
    for family, (total, ready) in SHAPE.items():
        for n in range(total):
            yield (f'LOAD_{family}_{n:05d}', family, 'BYMA',
                   ('ARS', 'USD_MEP', 'USD_CCL')[n % 3], 'A-24HS', 'SYNTHETIC',
                   'synthetic public-cardinality fixture', PRE.isoformat(), 'stress-full-catalog',
                   'AVAILABLE' if n < ready else 'PAUSED_EXPLICIT',
                   'READY_PAPER_SPOT' if n < ready else 'NO_VERIFICADO', '{}')


def _file_sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def run(folder):
    folder.mkdir(parents=True)
    os.environ.update(POROTA_RC6_MARKET_PROVIDER='IOL_REST',
                      POROTA_BUILD_SHA='a' * 40, POROTA_CANDIDATE_TREE_SHA='b' * 40,
                      POROTA_RUNTIME_SCHEMA_READY='0')
    database = folder / 'paper.db'
    store = PaperStore(str(database))
    _support_schema(store)
    init_schema(store)
    with closing(store.connect()) as db, db:
        db.executemany('INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', _rows())
    del store
    gc.collect()  # fixture-owned connection closure before immutable byte measurement
    with closing(sqlite3.connect(database)) as db:
        assert db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
    before = (_file_sha(database), database.stat().st_ino, database.stat().st_size)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
        counts = {family: (total, ready) for family, total, ready in db.execute(
            "SELECT instrument_type,COUNT(*),SUM(status='AVAILABLE' AND capability LIKE 'READY_PAPER%') "
            "FROM financial_instrument_catalog GROUP BY instrument_type")}
    assert counts == SHAPE, counts
    identity = ledger_source_identity(database)
    dest = root(database)
    core = PaperSelectionCore(database, source_roots=[])
    cuts = []
    last_publication = None
    # Deterministic fixture clock only; real monotonic elapsed and RSS measurements
    # cover actual native work, including preopen fixture freeze and publication.
    for at in (PRE, OPEN + timedelta(seconds=1), OPEN + timedelta(seconds=31)):
        started = time.monotonic()
        result = core.tick(at)
        publication = time.monotonic()
        assert result['catalog_ready_count'] == 9902, result['catalog_ready_count']
        assert result['source_identity'] == identity
        assert result['real_orders_sent'] == result['provider_requests'] == 0
        assert result['entry_authority'] is False
        assert result['source_database_effect'] == 'READ_ONLY'
        assert result['real_routes'] == result['factual_execution'] == 'NOT_CALLED'
        persisted = EvidenceFiles(dest, payload_limit=PAYLOAD_LIMIT).read(FILE)
        assert persisted['sha256'] == digest(result)
        if at < OPEN:
            continue
        observed = read_paper_operational_selection(dest, as_of=at, expected_source_identity=identity)
        assert observed['state'] == STATE, observed.get('reason')
        assert observed['pointer']['generation_id'] == persisted['sha256']
        assert observed['report'] == persisted['report'] == result
        assert result['checkpoint_reused'] is True
        assert set(result['engines']) == {'EQUITY_SPOT', 'SCALPING'}
        # The in-process selector timing profile was retired. Bind the proof
        # directly to the persisted cut and its independent native reader.
        assert not hasattr(core, 'last_live_selector_profile')
        cut = {'as_of': result['as_of'], 'generation_id': persisted['sha256'],
               'catalog_ready_count': result['catalog_ready_count'],
               'engine_telemetry_count': {key: plan['telemetry_total'] for key, plan in result['engines'].items()},
               'reader_generation_id': observed['pointer']['generation_id'],
               'reader_state': observed['state'],
               'tick_wall_seconds': publication - started,
               'previous_publication_age_seconds': None if last_publication is None else publication-last_publication}
        print('RC6_NATIVE_FULL_CATALOG_CUT=' + json.dumps(cut, sort_keys=True), flush=True)
        cuts.append(cut)
        last_publication = publication
    after = (_file_sha(database), database.stat().st_ino, database.stat().st_size)
    assert before == after, (before, after)
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    result = {'catalog_count': sum(total for total, _ in counts.values()),
              'ready_fixture_count': sum(ready for _, ready in counts.values()),
              'cuts': cuts, 'source_ledger_bytes_unchanged': True, 'provider_requests': 0, 'real_orders_sent': 0,
              'process_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              'proc_peak_rss_kib': int(status['VmHWM'].split()[0])}
    (folder/'full-catalog.json').write_text(json.dumps(result, indent=2) + '\n')
    print('RC6_NATIVE_FULL_CATALOG_SUMMARY=' + json.dumps(result, sort_keys=True), flush=True)


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve())

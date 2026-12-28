"""Causal offline guards for Issue #600; no provider or production access."""
from datetime import datetime, timedelta, date
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import stat
from types import SimpleNamespace

import pytest

from bl_candle_engine import Bar, CandleArchive, Series
from co_market_sessions_hf6 import byma_paper_spot_phase
from cv_history_store_adapter_hf6 import HistoricalStore
from rc6_local_eod_history import consolidate, RESERVE
from rc6_paper_evidence_files import EvidenceFiles
from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import CAPACITY_READY, FILE, envelope, failure, operational_report
from rc6_paper_selection_measurements import retain_live_receipt
from rc6_paper_selection_reader import read_paper_operational_selection
from scripts import rc6_history_cutoff_repair_once as repair
from tests.fixtures.rc6_local_eod import NOW, sample, source

def test_local_eod_independent_idempotent_and_monetary(source,tmp_path):
    sample(source); sample(source,'USD'); sample(source,settlement='24HS')
    cold=tmp_path/'history.db'
    before=source.path
    result=consolidate(before,cold,as_of=NOW,free_bytes=RESERVE)
    assert result['state']=='LOCAL_EOD_READY' and result['imported']==3
    assert result['provider_requests']==0 and not result['history_v2_writes']
    assert consolidate(before,cold,as_of=NOW,free_bytes=RESERVE)['imported']==0
    with sqlite3.connect(cold) as c:
        rows=c.execute('SELECT identity_json,body_json FROM history_local_daily_v1').fetchall()
        assert len(rows)==3
        for _,raw in rows:
            body=json.loads(raw)
            assert body['quality']=='SAMPLED' and body['coverage_state']=='PARTIAL'
            assert body['captured_minutes']==1 and body['missing_minutes']==389
            assert body['volume'] is body['trades'] is body['vwap'] is None
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name='history_canonical_v2'").fetchone()[0]==0
    with source.connect() as c:
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name='local_eod_cursor_v1'").fetchone()[0]==0


def test_local_eod_byma_t1_keeps_source_close_with_separate_ci_and_paper(source, tmp_path):
    as_of = datetime.fromisoformat('2026-11-24T18:15:00-03:00')
    with source.connect() as connection:
        connection.execute('UPDATE observer_state SET heartbeat_at=?', (as_of.isoformat(),))
    archive = CandleArchive(source)
    for settlement in ('A-24HS', 'CI'):
        series = Series('GGAL', 'ACCIONES', 'BYMA', 'ARS', settlement, '1m',
                        'PRODUCTION_PAPER_SNAPSHOTS', 'RAW', 'OBSERVED_NOMINAL_PRICE',
                        'TRADE_SAMPLES', 'UNKNOWN')
        for clock, price in [('16:59', '100'), ('17:35', '101'), ('17:59', '102'), ('18:00', '103')]:
            start = datetime.fromisoformat(f'2026-11-24T{clock}:00-03:00')
            bar = Bar(start, *[Decimal(price)] * 4, samples=1, quality='SAMPLED')
            archive.put(series, bar, known_at=start + timedelta(minutes=1))

    cold = tmp_path / 'history.db'
    result = consolidate(source.path, cold, as_of=as_of, free_bytes=RESERVE)
    assert result['state'] == 'LOCAL_EOD_READY'
    assert (result['imported'], result['rejected'], result['daily_groups']) == (4, 4, 2)
    assert result['real_orders_sent'] == result['provider_requests'] == 0
    assert byma_paper_spot_phase(as_of.replace(hour=17, minute=35)) == 'CLOSED'

    with sqlite3.connect(cold) as connection:
        rows = connection.execute('SELECT identity_json,body_json FROM history_local_daily_v1')
        daily = {json.loads(identity)['settlement']: json.loads(body) for identity, body in rows}
        assert connection.execute('SELECT COUNT(*) FROM local_eod_receipts_v1').fetchone()[0] == 8

    t1, ci = daily['A-24HS'], daily['CI']
    assert (t1['expected_minutes'], t1['captured_minutes'], t1['missing_minutes']) == (450, 3, 447)
    assert (ci['expected_minutes'], ci['captured_minutes'], ci['missing_minutes']) == (390, 1, 389)
    assert t1['close'] == '102' and ci['close'] == '100'
    assert t1['coverage_state'] == ci['coverage_state'] == 'PARTIAL'


def test_crash_does_not_publish_cursor_or_daily(source,tmp_path):
    sample(source)
    def crash(): raise RuntimeError('fixture crash')
    cold=tmp_path/'history.db'
    with pytest.raises(RuntimeError):
        consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE,before_commit=crash)
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT count(*) FROM local_eod_cursor_v1').fetchone()[0]==0
        assert c.execute('SELECT count(*) FROM history_local_daily_v1').fetchone()[0]==0
    assert consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)['imported']==1


def test_local_hot_snapshot_ends_before_cold_publication(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local
    sample(source); sample(source,'USD')
    connections=[]; original_connect=sqlite3.connect; original_put=CandleArchive.put
    def connect(database,*args,**kwargs):
        connection=original_connect(database,*args,**kwargs)
        if 'mode=ro' in str(database): connections.append(connection)
        return connection
    def put(*args,**kwargs):
        assert len(connections)==1 and not connections[0].in_transaction
        return original_put(*args,**kwargs)
    monkeypatch.setattr(local.sqlite3,'connect',connect)
    monkeypatch.setattr(CandleArchive,'put',put)
    assert consolidate(source.path,tmp_path/'history.db',as_of=NOW,free_bytes=RESERVE)['imported']==2


def test_cold_preparation_neither_holds_hot_snapshot_nor_spends_its_sql_budget(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local
    sample(source)
    connections=[];shift=[0];original_connect=sqlite3.connect
    original_init=local.init_schema;original_clock=local.time.monotonic
    def connect(database,*args,**kwargs):
        connection=original_connect(database,*args,**kwargs)
        if 'mode=ro' in str(database): connections.append(connection)
        return connection
    def prepare(*args,**kwargs):
        assert len(connections)==1 and not connections[0].in_transaction
        original_init(*args,**kwargs)
        shift[0]=3  # Cold work exceeds HOT2s, but remains within its own15s.
    monkeypatch.setattr(local.sqlite3,'connect',connect)
    monkeypatch.setattr(local,'init_schema',prepare)
    monkeypatch.setattr(local.time,'monotonic',lambda:original_clock()+shift[0])
    result=consolidate(source.path,tmp_path/'history.db',as_of=NOW,free_bytes=RESERVE)
    assert result['state']=='LOCAL_EOD_READY' and result['imported']==1


@pytest.mark.parametrize('change',['open','position','unsafe'])
def test_runtime_admission_is_rechecked_after_cold_preparation(source,tmp_path,monkeypatch,change):
    import rc6_local_eod_history as local
    sample(source);original=local.init_schema
    def changed(*args,**kwargs):
        original(*args,**kwargs)
        with source.connect() as c:
            if change=='open': c.execute("UPDATE observer_state SET session_state='MARKET_OPEN'")
            elif change=='position': c.execute("INSERT INTO paper_positions VALUES('OPEN')")
            else: c.execute('UPDATE observer_state SET real_orders_sent=1')
    monkeypatch.setattr(local,'init_schema',changed)
    cold=tmp_path/'history.db'
    if change=='unsafe':
        with pytest.raises(ValueError,match='PAPER_SAFETY_REQUIRED'):
            consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
    else:
        result=consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
        assert result['state']=='BLOCKED'
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT COUNT(*) FROM local_eod_cursor_v1').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM history_local_daily_v1').fetchone()[0]==0


def test_cold_preparation_has_its_own_finite_budget(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local
    sample(source);original_init=local.init_schema;original_clock=local.time.monotonic
    def expired(*args,**kwargs):
        original_init(*args,**kwargs)
        monkeypatch.setattr(local.time,'monotonic',lambda:original_clock()+16)
    monkeypatch.setattr(local,'init_schema',expired)
    cold=tmp_path/'history.db'
    with pytest.raises(ValueError,match='COLD_PREPARE_BUDGET'):
        consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
    with sqlite3.connect(cold) as c:
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='local_eod_cursor_v1'").fetchone()


def test_local_oversize_source_payload_is_rejected_before_publication(source,tmp_path):
    sample(source)
    with source.connect() as c:
        c.execute('UPDATE candle_versions SET body_json=?',('x'*65537,))
    cold=tmp_path/'history.db'
    with pytest.raises(sqlite3.DataError):
        consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT COUNT(*) FROM local_eod_cursor_v1').fetchone()[0]==0


def test_local_cold_deadline_rolls_back_complete_batch(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local
    sample(source); cold=tmp_path/'history.db'
    original=local.time.monotonic
    with monkeypatch.context() as patch:
        def expired(): patch.setattr(local.time,'monotonic',lambda:original()+20)
        with pytest.raises(ValueError,match='COLD_WRITE_BUDGET'):
            consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE,before_commit=expired)
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT COUNT(*) FROM local_eod_cursor_v1').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM history_local_daily_v1').fetchone()[0]==0


def test_late_revision_appends_at_real_publication_time(source,tmp_path):
    cold=tmp_path/'history.db'; sample(source)
    consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
    sample(source,price='101',known='2026-10-16T20:21:00+00:00')
    later=NOW+timedelta(minutes=2)
    consolidate(source.path,cold,as_of=later,free_bytes=RESERVE)
    with sqlite3.connect(cold) as c:
        rows=c.execute('SELECT known_at,body_json FROM history_local_daily_v1 ORDER BY known_at').fetchall()
    assert len(rows)==2 and datetime.fromisoformat(rows[1][0])==later
    assert json.loads(rows[0][1])['close']=='100' and json.loads(rows[1][1])['close']=='101'


def test_local_disk_and_market_admission_do_not_write(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local

    cold=tmp_path/'history.db'
    monkeypatch.setattr(local.shutil, 'disk_usage', lambda _: SimpleNamespace(free=RESERVE-1))
    result = consolidate(source.path, cold, as_of=NOW)
    assert (result['state'], result['reason']) == ('DEFERRED_DISK', 'HOST_RESERVE_REQUIRED')
    assert not cold.exists()
    assert consolidate(source.path,cold,as_of=NOW-timedelta(hours=1))['state']=='NOT_DUE'
    assert not cold.exists()
    with source.connect() as c: c.execute("UPDATE observer_state SET session_state='MARKET_OPEN'")
    assert consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)['state']=='BLOCKED'
    assert not cold.exists()


def test_local_disk_reserve_drop_rolls_back_receipt_and_cursor(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local

    sample(source)
    cold = tmp_path/'history.db'
    with monkeypatch.context() as patch:
        free = iter((RESERVE, local.DISK_RESERVE-1))
        patch.setattr(local.shutil, 'disk_usage', lambda _: SimpleNamespace(free=next(free)))
        result = consolidate(source.path, cold, as_of=NOW)
    assert (result['state'], result['reason']) == ('DEFERRED_DISK', 'HOST_RESERVE_REQUIRED')
    with sqlite3.connect(cold) as connection:
        assert connection.execute('SELECT COUNT(*) FROM local_eod_cursor_v1').fetchone() == (0,)
        assert connection.execute('SELECT COUNT(*) FROM local_eod_receipts_v1').fetchone() == (0,)
        assert connection.execute('SELECT COUNT(*) FROM local_eod_provenance_v1').fetchone() == (0,)
    assert consolidate(source.path, cold, as_of=NOW, free_bytes=RESERVE)['imported'] == 1


def test_local_no_samples_is_not_a_zero_candle_and_corruption_is_atomic(source,tmp_path):
    cold=tmp_path/'history.db'
    assert consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)['imported']==0
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT count(*) FROM history_local_daily_v1').fetchone()[0]==0
    sample(source)
    with source.connect() as c:
        c.execute("UPDATE candle_versions SET body_hash='corrupt'")
    with pytest.raises(ValueError,match='DIGEST_MISMATCH'):
        consolidate(source.path,cold,as_of=NOW,free_bytes=RESERVE)
    with sqlite3.connect(cold) as c:
        assert c.execute('SELECT cursor FROM local_eod_cursor_v1').fetchone()[0]==0


def test_local_rejects_future_revision(source,tmp_path):
    sample(source,known=NOW+timedelta(minutes=1))
    with pytest.raises(ValueError,match='FUTURE_VERSION'):
        consolidate(source.path,tmp_path/'history.db',as_of=NOW,free_bytes=RESERVE)


def test_local_archives_above_old_cold_cap_without_rewriting_provenance(source,tmp_path,monkeypatch):
    import rc6_local_eod_history as local

    cold = tmp_path/'history.db'
    sample(source)
    assert consolidate(source.path, cold, as_of=NOW, free_bytes=RESERVE)['imported'] == 1
    with sqlite3.connect(cold) as connection:
        first_receipt = connection.execute('SELECT * FROM local_eod_receipts_v1').fetchone()
        first_provenance = connection.execute('SELECT * FROM local_eod_provenance_v1').fetchone()
        connection.execute('CREATE TABLE history_canonical_v2(record TEXT, source TEXT)')
        connection.execute('INSERT INTO history_canonical_v2 VALUES(?,?)', ('retained', 'PPI_PRODUCTION_HISTORY_REPORTED'))

    original_stat = Path.stat
    def cold_stat(path, *args, **kwargs):
        info = original_stat(path, *args, **kwargs)
        if path != cold:
            return info
        values = list(info)
        values[stat.ST_SIZE] = 2*1024**3+1
        return type(info)(values)

    statements = []
    original_connect = local._ColdStore.connect
    def traced_connect(store):
        connection = original_connect(store)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(Path, 'stat', cold_stat)
    monkeypatch.setattr(local._ColdStore, 'connect', traced_connect)
    sample(source, price='101', known=NOW+timedelta(seconds=1))
    result = consolidate(source.path, cold, as_of=NOW+timedelta(minutes=1), free_bytes=RESERVE)
    assert (result['state'], result['imported'], result['cursor']) == ('LOCAL_EOD_READY', 1, 2)
    assert result['provider_requests'] == result['real_orders_sent'] == 0
    assert not any('max_page_count' in sql.lower() for sql in statements)
    with sqlite3.connect(cold) as connection:
        receipts = connection.execute('SELECT * FROM local_eod_receipts_v1 ORDER BY version_id').fetchall()
        provenance = connection.execute('SELECT * FROM local_eod_provenance_v1 ORDER BY version_id').fetchall()
        assert len(receipts) == len(provenance) == 2
        assert receipts[0] == first_receipt and provenance[0] == first_provenance
        assert connection.execute('SELECT * FROM history_canonical_v2').fetchall() == [
            ('retained', 'PPI_PRODUCTION_HISTORY_REPORTED')]


def test_repair_never_unions_currency_or_price_basis(tmp_path, monkeypatch):
    import ct_ppi_history_salvage_hf6 as salvage

    # A short, audited window isolates identity from the annual coverage guard.
    monkeypatch.setattr(repair, "BOOTSTRAP_START", repair.CUTOFF - timedelta(days=4))
    contract_id = "issue600-synthetic"
    monkeypatch.setattr(salvage, "VERIFIED_PPI_HISTORY_CONTRACTS", frozenset({contract_id}))
    metadata = json.dumps({"history_quality": "FULL_OHLC", "provider_contract_id": contract_id})
    store = HistoricalStore(str(tmp_path / "history.db"))
    with store.connect() as c:
        c.execute("""CREATE TABLE history_canonical_v2(
            symbol TEXT, instrument_type TEXT, market TEXT, settlement TEXT,
            currency TEXT, price_basis TEXT, adjustment_basis TEXT, date TEXT,
            adjusted INTEGER, source TEXT, metadata_json TEXT)""")
        rows = [
            ("ARS", "RAW", "RAW_NO_ADJUSTMENT", "2026-09-17", 0),
            ("ARS", "RAW", "RAW_NO_ADJUSTMENT", "2026-09-21", 0),
            ("USD", "RAW", "RAW_NO_ADJUSTMENT", "2026-09-18", 0),
            ("ARS", "SPLIT", "SPLIT_SOURCE", "2026-09-18", 1),
        ]
        c.executemany(
            "INSERT INTO history_canonical_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [("GGAL", "ACCIONES", "BYMA", "CI", *row, "PPI_PRODUCTION_HISTORY", metadata)
             for row in rows],
        )
    key=('GGAL','ACCIONES','BYMA','CI','ARS','RAW','RAW_NO_ADJUSTMENT')
    result=repair._coverage(store,key)
    assert not result['complete'] and result['missing']==1
    assert result["first_missing"] == "2026-09-18"
    with pytest.raises(ValueError,match='FULL_SERIES'):
        repair._latest(store,key[:4])
    assert repair._live_identity_unambiguous([key],key)
    usd=(*key[:4],'USD',*key[5:])
    assert not repair._live_identity_unambiguous([key,usd],key)


def test_native_history_coverage_stale_gap_holiday_future_and_unknown_calendar(tmp_path, monkeypatch):
    import ct_ppi_history_salvage_hf6 as salvage
    from co_market_sessions_hf6 import byma_source_session_for

    # A hand-derived audited 3-session window, rather than the removed
    # experimental reader's 20-day readiness classifier. Actual rescue
    # coverage may attest the baseline only if exact source rows prove it.
    monkeypatch.setattr(repair, "BOOTSTRAP_START", date(2026, 9, 17))
    contract = "issue600-coverage-fixture"
    monkeypatch.setattr(salvage, "VERIFIED_PPI_HISTORY_CONTRACTS", frozenset({contract}))
    metadata = json.dumps({"history_quality": "FULL_OHLC", "provider_contract_id": contract})
    key = ("AAPL", "CEDEARS", "BYMA", "CI", "ARS", "RAW", "RAW_NO_ADJUSTMENT")
    store = HistoricalStore(str(tmp_path / "history.db"))
    dates = ("2026-09-17", "2026-09-18", "2026-09-21", "2026-09-22")
    with store.connect() as db:
        db.execute("""CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,
            settlement TEXT,currency TEXT,price_basis TEXT,adjustment_basis TEXT,date TEXT,
            adjusted INTEGER,source TEXT,metadata_json TEXT)""")
        db.executemany("INSERT INTO history_canonical_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(*key, day, 0, "PPI_PRODUCTION_HISTORY", metadata) for day in dates])
    complete = repair._coverage(store, key)
    assert complete["complete"] and complete["expected"] == complete["present"] == 3
    assert complete["latest"] == repair.CUTOFF  # future row beyond cut not visible
    with store.connect() as db:
        db.execute("DELETE FROM history_canonical_v2 WHERE date='2026-09-21'")
    stale = repair._coverage(store, key)
    assert not stale["complete"] and stale["reason"] == "CUTOFF_NOT_REACHED"
    with store.connect() as db:
        db.execute("INSERT INTO history_canonical_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (*key, "2026-09-21", 0, "PPI_PRODUCTION_HISTORY", metadata))
        db.execute("DELETE FROM history_canonical_v2 WHERE date='2026-09-18'")
    gap = repair._coverage(store, key)
    assert not gap["complete"] and gap["reason"] == "MISSING_BYMA_SESSIONS"
    assert gap["first_missing"] == "2026-09-18"
    assert byma_source_session_for(date(2026, 10, 12), market="BYMA", family="CEDEARS", settlement="CI") is None
    assert byma_source_session_for(date(2027, 10, 16), market="BYMA", family="CEDEARS", settlement="CI") is None
    with pytest.raises(ValueError, match="FULL_SERIES_IDENTITY_REQUIRED"):
        repair._coverage(store, (*key[:3], "UNKNOWN", *key[4:]))
    monkeypatch.setattr(repair, "BOOTSTRAP_START", date(2025, 9, 20))
    assert repair._coverage(store, key)["reason"] == "BASELINE_CALENDAR_UNAUDITED"


SELECTION_AT = datetime.fromisoformat("2026-12-23T14:24:00-03:00")
SHA, TREE, SOURCE = "a" * 40, "b" * 40, "c" * 64


def native_capacity_fixture(key):
    """Synthetic IOL envelope for writer/reader tests, not a live measurement."""
    measured = [key, ["YPFD", "ACCIONES", "BYMA", "ARS", "CI"]]
    clock = SELECTION_AT.isoformat()
    return {"status": CAPACITY_READY, "mode": "PRODUCTION_PAPER", "source": "IOL_REST",
            "safe_limit": 1, "shared_global_slots": 1, "slots_by_endpoint": dict.fromkeys(
                ("current", "book", "intraday"), 1),
            "reason_codes": [], "production_limit_modified": False,
            "real_orders_sent": 0, "real_routes": "NOT_CALLED",
            "configuration_fingerprint": digest({"fixture": "issue600-native-capacity-config"}),
            "evidence_digest": digest({"fixture": "issue600-native-capacity-cycles", "measured": measured}),
            "generated_at": clock, "expires_at": (SELECTION_AT + timedelta(seconds=60)).isoformat(),
            "measured_identities": measured, "completed_cycles": 3,
            "measured_clocks": {digest(value): [clock, clock, clock] for value in measured}}


def committed_selection(root, *, capacity=None):
    key = ["GGAL", "ACCIONES", "BYMA", "ARS", "CI"]
    if capacity is None:
        capacity = native_capacity_fixture(key)
    plan = {"selected": [key], "opened_priority": [], "phase": "OPEN", "capacity": capacity,
            "telemetry": [{"identity": key, "entry_authority": False}]}
    report = operational_report({"as_of": SELECTION_AT.isoformat(), "session": "2026-12-23",
        "mode": "OBSERVE_ONLY", "status": "OBSERVATION_PLAN_READY", "phase": "OPEN",
        "real_orders_sent": 0, "real_routes": "NOT_CALLED", "provider_requests": 0,
        "source_database_effect": "READ_ONLY", "factual_execution": "NOT_CALLED",
        "production_limits_modified": False, "source_identity": SOURCE,
        "runtime_configuration": "d" * 64, "engines": {"EQUITY_SPOT": plan, "SCALPING": plan}})
    with EvidenceFiles(root) as files:
        receipt = retain_live_receipt(files, report, digest(report), SHA, TREE)
        files.write(FILE, envelope(report, receipt, source_sha=SHA, source_tree=TREE))
    return report, receipt


def test_real_selection_writer_reader_and_failure_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    root = tmp_path / "paper-operational-selection"
    report, receipt = committed_selection(root)
    def read(at):
        return read_paper_operational_selection(root, as_of=at, expected_source_identity=SOURCE)
    current = read(SELECTION_AT)
    assert current["state"] == "PAPER_OPERATIONAL_SELECTION" and current["report"] == report
    assert current["report"]["entry_authority"] is False and current["retained_receipt"] == receipt
    for engine in current["report"]["engines"].values():
        assert engine["capacity"] == native_capacity_fixture(engine["selected"][0])
    # A stale or weekend receipt can never be represented as live authority.
    stale = read(SELECTION_AT + timedelta(seconds=121))
    assert stale["state"] == "NO_VERIFICADO" and stale["reason"] == "PAPER_SELECTION_STALE"
    saturday = datetime.fromisoformat("2026-12-26T12:00:00-03:00")
    weekend = read(saturday)
    assert weekend["state"] == "NO_VERIFICADO" and weekend["report"] == {}
    assert weekend["reason"] == "PAPER_SELECTION_PHASE_NOT_OPEN"
    # The historical retained receipt remains accessible by its exact digest,
    # never as authority for a current selection or an opening.
    retained = EvidenceFiles(root / receipt["directory"]).read(receipt["file"])
    item, = retained["entries"]
    assert item["receipt_sha256"] == receipt["sha256"] == digest({k: v for k,v in item.items() if k != "receipt_sha256"})
    assert item["selection_digest"] == digest(report)
    failed_at = SELECTION_AT + timedelta(seconds=1)
    with EvidenceFiles(root) as files:
        files.write(FILE, failure(failed_at, source_sha=SHA, source_tree=TREE, last_success_at=report["as_of"]))
    failed = read(failed_at)
    assert failed["state"] == "FAIL_CLOSED" and failed["report"] == {}
    assert EvidenceFiles(root / receipt["directory"]).read(receipt["file"]) == retained


def test_selection_tamper_and_missing_artifact_never_invent_data(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    root = tmp_path / "paper-operational-selection"
    def read():
        return read_paper_operational_selection(root, as_of=SELECTION_AT, expected_source_identity=SOURCE)
    assert read()["report"] == {} and not root.exists()
    report, receipt = committed_selection(root)
    assert read()["state"] == "PAPER_OPERATIONAL_SELECTION"
    with EvidenceFiles(root) as files:
        forged = envelope(report, receipt, source_sha=SHA, source_tree=TREE)
        forged["report"] = {**report, "provider_requests": 1}
        files.write(FILE, forged)  # valid outer receipt, corrupt inner report digest
    assert read()["reason"] == "PAPER_SELECTION_DIGEST_MISMATCH"
    with EvidenceFiles(root) as files:
        files.write(FILE, envelope(report, receipt | {"directory": "../../other"}, source_sha=SHA, source_tree=TREE))
    assert read()["reason"] == "PAPER_SELECTION_RETENTION_INVALID"
    # Retired pointer path traversal cannot become a native reader input.
    (root / FILE).unlink()
    (root / "CURRENT.json").write_text(json.dumps({"payload": {"file": "../../other"}}))
    assert read()["report"] == {} and read()["reason"] == "PAPER_SELECTION_NOT_PUBLISHED"


@pytest.mark.parametrize("capacity", [
    {}, {"status": CAPACITY_READY}, {"mode": "PRODUCTION_PAPER"},
    {"status": CAPACITY_READY, "mode": "SIMULATION"},
    {"status": "UNVERIFIED", "mode": "PRODUCTION_PAPER"},
])
def test_issue600_invalid_native_capacity_never_publishes_selection(tmp_path, capacity):
    root = tmp_path / "paper-operational-selection"
    with pytest.raises(ValueError, match="^PAPER_SELECTION_CAPACITY_NATIVE_REQUIRED$"):
        committed_selection(root, capacity=capacity)
    assert not root.exists()


def test_sql_deadline_is_not_spent_allocating_thousands_of_catalog_rows(tmp_path,monkeypatch):
    import time
    from rc6_dynamic_universe import runtime
    path=tmp_path/'runtime.db'
    with sqlite3.connect(path) as c:
        c.executescript('''CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,status TEXT,capability TEXT);
        CREATE TABLE paper_positions(paper_id INTEGER PRIMARY KEY,symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,status TEXT);''')
        c.executemany('INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?)',
            [(str(i),'ACCIONES','BYMA','ARS','CI','AVAILABLE','READY_PAPER_SPOT') for i in range(3000)])
    original=sqlite3.connect
    allocations=[]
    def slow_row(cursor,row):
        time.sleep(.001)
        allocations.append(1)
        return sqlite3.Row(cursor,row)
    class Connection(sqlite3.Connection):
        def __setattr__(self,name,value):
            super().__setattr__(name,slow_row if name=='row_factory' and value is sqlite3.Row else value)
    monkeypatch.setattr(runtime.sqlite3,'connect',lambda *a,**k: original(*a,**k,factory=Connection))
    result=runtime.read_runtime(path,as_of=NOW,query_budget_seconds=.2)
    assert len(result['full_catalog'])==3000
    assert len(allocations)<20
    assert result['safety']['real_orders_sent']==0

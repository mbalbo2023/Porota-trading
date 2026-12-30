import json
from datetime import datetime, timedelta, timezone

import bf_production_paper_observer as observer
import bu_instrument_catalog as catalog
from be_paper_engine import PaperStore


def _fresh():
    return datetime.now(timezone.utc).isoformat()


def _synthetic_ppi_full_key(ticker, family):
    """Literal fake provider identity, not a PPI request-only settlement."""
    return {
        "_discovery_source": "PPI_PRIMARY", "ticker": ticker,
        "type": family, "market": "BYMA", "currency": "ARS",
        "settlement": "A-24HS",
    }


def _store(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    return store


def test_periodic_reconcile_defers_open_market_writer_and_runs_after_close(
        tmp_path, monkeypatch):
    store = _store(tmp_path)
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "SPY", "CEDEARS", "BYMA", "ARS", "A-24HS", "PPI_FIELD", "SPY",
            "2026-09-01T00:00:00+00:00", "legacy", "STALE",
            "HISTORY_UNAVAILABLE_PPI", json.dumps({}),
        ))
    complementary = {
        "ticker": "SPY", "instrument_type": "CEDEARS", "market": "BYMA",
        "currency": "ARS", "settlement": "A-24HS", "source": "IOL_COMPLEMENTARY",
        "observed_at": _fresh(),
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [complementary])
    assert observer._periodic_complementary_reconcile(store, "OPEN", 0) == 0
    with store.connect() as c:
        assert c.execute("SELECT status FROM financial_instrument_catalog WHERE ticker='SPY'").fetchone()[0] == "STALE"
        assert c.execute("""SELECT COUNT(*) FROM paper_events
          WHERE event_type='COMPLEMENTARY_CATALOG_RECONCILIATION'""").fetchone()[0] == 0
    completed = observer._periodic_complementary_reconcile(store, "CLOSED", 0)
    assert completed > 0
    with store.connect() as c:
        assert c.execute("SELECT capability FROM financial_instrument_catalog WHERE ticker='SPY'").fetchone()[0] == "READY_PAPER_SPOT"
        assert c.execute("""SELECT COUNT(*) FROM paper_events
          WHERE event_type='COMPLEMENTARY_CATALOG_RECONCILIATION'""").fetchone()[0] == 1


def test_closed_scanner_skips_repeated_full_catalog_but_preopen_refreshes(monkeypatch):
    now = [10_000.0]
    calls = []
    heap_calls = []
    events = []
    monkeypatch.setattr(observer.time, "time", lambda: now[0])
    monkeypatch.setattr(observer, "COMPLEMENTARY_RECONCILE_SECONDS", 300)
    monkeypatch.setattr(observer, "OFFHOURS_RECONCILE_SECONDS", 3600)
    monkeypatch.setattr(observer, "_reconcile_complementary_catalog",
                        lambda store: calls.append(store))
    monkeypatch.setattr(observer, "_release_idle_catalog_heap",
                        lambda: heap_calls.append(True) or {"allocator_trim_available": True})

    class Store:
        def event(self, kind, detail):
            events.append((kind, json.loads(detail)))

    store = Store()
    completed = observer._periodic_complementary_reconcile(store, "CLOSED", 0)
    assert calls == [store]
    assert len(heap_calls) == 1
    assert events == [("CLOSED_CATALOG_HEAP_RELEASE",
                       {"allocator_trim_available": True})]
    now[0] += 300
    assert observer._periodic_complementary_reconcile(store, "CLOSED", completed) == completed
    assert calls == [store]
    assert observer._periodic_complementary_reconcile(store, "PREOPEN", completed) == now[0]
    assert calls == [store, store]
    assert len(heap_calls) == 1
    now[0] += 300
    assert observer._periodic_complementary_reconcile(store, "OPEN", now[0]-300) == now[0]-300
    assert calls == [store, store]
    now[0] += 3600
    assert observer._periodic_complementary_reconcile(store, "CLOSED", completed) == now[0]
    assert calls == [store, store, store]
    assert len(heap_calls) == 2


def test_closed_catalog_heap_release_preserves_live_objects_without_sampling_rss(monkeypatch):
    import gc
    import weakref

    class LiveReader:
        def __init__(self):
            self.catalog = {"GGAL": "ACTIVE"}

    live = LiveReader()
    reference = weakref.ref(live)
    original_collect = gc.collect
    calls = []

    def collect():
        calls.append("collect")
        return original_collect()

    monkeypatch.setattr(gc, "collect", collect)
    class Allocator:
        def __init__(self):
            self.argtypes = None
            self.restype = None

        def __call__(self, pad):
            assert pad == 0
            calls.append("trim")
            return 1

    allocator = Allocator()
    monkeypatch.setattr("ctypes.CDLL", lambda _: type("Lib", (), {"malloc_trim": allocator})())
    def reject_rss(*args, **kwargs):
        raise AssertionError("Heap release must not sample process resource utilization")
    monkeypatch.setattr(observer, "open", reject_rss, raising=False)
    result = observer._release_idle_catalog_heap()
    assert result == {"allocator_trim_available": True}
    assert calls == ["collect", "trim"]
    assert reference() is live and live.catalog == {"GGAL": "ACTIVE"}
    monkeypatch.setattr("ctypes.CDLL", lambda _: object())
    assert observer._release_idle_catalog_heap() == {"allocator_trim_available": False}
    assert calls == ["collect", "trim", "collect"]
    assert reference() is live and live.catalog == {"GGAL": "ACTIVE"}


def test_reconcile_matches_legacy_on_alias_without_discovery_marker(tmp_path, monkeypatch):
    store = _store(tmp_path)
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "YMC1O","ON","BYMA","ARS","A-24HS","PPI_FIELD","ON",
            "2026-09-01T00:00:00+00:00","legacy","STALE",
            "NEEDS_NOMINAL_UNITS",json.dumps({}),
        ))
    comp = {
        "ticker":"YMC1O","instrument_type":"OBLIGACIONES","market":"BYMA",
        "currency":"ARS","settlement":"A-24HS","source":"IOL_COMPLEMENTARY",
        "observed_at":_fresh(),
        "financial_contract_v17":{
            "family":"OBLIGACIONES","currency":"ARS","market":"BYMA",
            "settlement":"A-24HS","cash_multiplier":"0.01",
            "quantity_step":"100",
            "metadata_source":"IOL_EXACT_FIXED_CONTRACT",
        },
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    with store.connect() as c:
        catalog.sync_candidate_universe(c, _fresh())
    original_sync = catalog.sync_candidate_universe

    def before_final_projection(connection, checked_at, **kwargs):
        for table in ("candidate_universe", "candidate_identity_v2"):
            status, detail = connection.execute(
                f"SELECT status,detail FROM {table} WHERE ticker='YMC1O'").fetchone()
            assert status == "PAUSED_EXPLICIT"
            assert detail == "PAUSED_EXPLICIT:CATALOG_RECONCILIATION"
            assert "PENDING" not in detail
        return original_sync(connection, checked_at, **kwargs)

    monkeypatch.setattr(catalog, "sync_candidate_universe", before_final_projection)
    assert observer._reconcile_complementary_catalog(store) == 1
    with store.connect() as c:
        row=c.execute("""SELECT status,capability,metadata_json FROM financial_instrument_catalog
                         WHERE ticker='YMC1O' AND instrument_type='ON'""").fetchone()
        candidate=c.execute("""SELECT can_simulate,status,detail FROM candidate_universe
                               WHERE ticker='YMC1O' AND instrument_type='ON'""").fetchone()
    assert tuple(row[:2]) == ("AVAILABLE","READY_PAPER_SPOT")
    meta=json.loads(row[2])
    assert meta["_contract_complement_source"]=="IOL_COMPLEMENTARY"
    # The legacy ON alias is preserved in the catalog, but its unresolved
    # full-key identity is an explicit WS15 pause rather than generic AVAILABLE.
    assert tuple(candidate[:2]) == (0,"PAUSED_EXPLICIT")
    assert str(candidate[2]).startswith("PAUSED_EXPLICIT:ON_CONTRACT_UNRESOLVED")
    assert "PPI_FRESHNESS_STALE" in candidate[2]


def test_reconcile_accepts_static_v2_policy_inside_ppi_lkg_window(tmp_path, monkeypatch):
    store = _store(tmp_path)
    # Keep the PPI identity older than the dynamic 24h evidence TTL but well
    # inside its 14-day LKG window, regardless of when CI runs.
    observed = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "LKG1", "BONOS", "BYMA", "ARS", "A-24HS", "PPI_FIELD", "LKG1",
            observed, "PPI-RUN", "AVAILABLE", "NEEDS_NOMINAL_UNITS",
            json.dumps(_synthetic_ppi_full_key("LKG1", "BONOS")),
        ))
    comp = {
        "ticker": "LKG1", "instrument_type": "BONOS", "market": "BYMA",
        "currency": "ARS", "settlement": "A-24HS",
        "source": "CONTRACT_EVIDENCE_V2", "observed_at": observed,
        "contract_bridge": {"status": "NORMALIZED", "observed_at": observed},
        "financial_contract_v17": {
            "family": "BONOS", "currency": "ARS", "market": "BYMA",
            "settlement": "A-24HS", "cash_multiplier": "0.01",
            "quantity_step": "1", "minimum_quantity": "1",
            "metadata_source": "CONTRACT_EVIDENCE_V2_BOUND",
        },
        "identity_evidence": {
            "market_explicit": True, "currency_explicit": True,
            "settlement_explicit": True,
        },
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    monkeypatch.setattr("rc6_contract_bridge.complements_from_store", lambda _store: [])
    assert observer._reconcile_complementary_catalog(store) == 1
    with store.connect() as c:
        row = c.execute("""SELECT capability FROM financial_instrument_catalog
          WHERE ticker='LKG1'""").fetchone()
        candidate = c.execute("""SELECT can_simulate,detail FROM candidate_identity_v2
          WHERE ticker='LKG1'""").fetchone()
    assert row[0] == "READY_PAPER_SPOT"
    assert tuple(candidate) == (1, "READY_PAPER_SPOT")


def test_reconcile_revives_legacy_spot_from_exact_fresh_observation(tmp_path, monkeypatch):
    store = _store(tmp_path)
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "SPY","CEDEARS","BYMA","ARS","A-24HS","PPI_FIELD","SPY",
            "2026-09-01T00:00:00+00:00","legacy","STALE",
            "HISTORY_UNAVAILABLE_PPI",json.dumps({}),
        ))
    comp={
        "ticker":"SPY","instrument_type":"CEDEARS","market":"BYMA",
        "currency":"ARS","settlement":"A-24HS","source":"IOL_COMPLEMENTARY",
        "observed_at":_fresh(),
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    assert observer._reconcile_complementary_catalog(store) == 1
    with store.connect() as c:
        row=c.execute("""SELECT status,capability FROM financial_instrument_catalog
                         WHERE ticker='SPY'""").fetchone()
    assert tuple(row)==("AVAILABLE","READY_PAPER_SPOT")


def test_complement_only_byma_etf_can_enter_only_when_normalized_paper_ready(tmp_path, monkeypatch):
    store = _store(tmp_path)
    comp={
        "ticker":"ETFTEST","instrument_type":"ETF","market":"BYMA",
        "currency":"ARS","settlement":"A-24HS","source":"IOL_COMPLEMENTARY",
        "observed_at":_fresh(),"description":"ETF Test",
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    assert observer._reconcile_complementary_catalog(store) == 1
    with store.connect() as c:
        row=c.execute("""SELECT instrument_type,status,capability FROM financial_instrument_catalog
                         WHERE ticker='ETFTEST'""").fetchone()
    assert tuple(row)==("ETFS","AVAILABLE","READY_PAPER_SPOT")


def test_complement_only_non_ready_family_is_not_inserted(tmp_path, monkeypatch):
    store = _store(tmp_path)
    comp={
        "ticker":"OPTTEST","instrument_type":"OPCIONES","market":"BYMA",
        "currency":"ARS","settlement":"INMEDIATA","source":"IOL_COMPLEMENTARY",
        "observed_at":_fresh(),
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    assert observer._reconcile_complementary_catalog(store) == 0
    with store.connect() as c:
        assert c.execute("""SELECT COUNT(*) FROM financial_instrument_catalog
                            WHERE ticker='OPTTEST'""").fetchone()[0] == 0


def test_observer_applies_iol_then_byma_without_overwriting_ppi_identity(tmp_path, monkeypatch):
    store=_store(tmp_path)
    ppi_last="2026-09-25T18:00:00+00:00"
    with store.connect() as db:
        db.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "AAPL","CEDEARS","BYMA","ARS","A-24HS","PPI_FIELD","Apple PPI",
            ppi_last,"PPI-RUN","STALE","HISTORY_UNAVAILABLE_PPI",
            json.dumps({"_discovery_source":"PPI_PRIMARY"}),
        ))
    iol={
        "ticker":"AAPL","instrument_type":"CEDEARS","market":"BYMA","currency":"ARS",
        "settlement":"A-24HS","source":"IOL_COMPLEMENTARY",
        "source_channel":"IOL_OBSERVATION","observed_at":_fresh(),
        "identity_evidence":{"market_explicit":True,"currency_explicit":True,"settlement_explicit":True},
    }
    byma={
        "ticker":"AAPL","instrument_type":"CEDEARS","market":"BYMA","currency":None,
        "settlement":"A-24HS","source":"BYMA_PUBLIC_COMPLEMENTARY",
        "source_channel":"BYMA_PUBLIC","observed_at":_fresh(),
        "identity_evidence":{"market_explicit":True,"currency_explicit":False,"settlement_explicit":True},
    }
    monkeypatch.setattr(observer,"complementary_discovery",lambda _root:[iol,byma])
    assert observer._reconcile_complementary_catalog(store)==1
    with store.connect() as db:
        row=dict(db.execute("""SELECT * FROM financial_instrument_catalog
                              WHERE ticker='AAPL' AND instrument_type='CEDEARS'""").fetchone())
    meta=json.loads(row["metadata_json"])
    assert row["currency"]=="ARS"
    assert row["settlement"]=="A-24HS"
    assert row["description"]=="Apple PPI"
    assert row["last_seen_at"]==ppi_last
    assert row["run_id"]=="PPI-RUN"
    assert row["status"]=="AVAILABLE"
    assert row["capability"]=="READY_PAPER_SPOT"
    assert meta["_source_precedence"]=="PPI_PRIMARY>IOL_COMPLEMENTARY>BYMA_PUBLIC_COMPLEMENTARY"
    assert meta["_applied_complement_sources"]==["IOL_COMPLEMENTARY","BYMA_PUBLIC_COMPLEMENTARY"]


def test_missing_contract_is_recorded_and_retried_when_no_complement_arrives(tmp_path, monkeypatch):
    store = _store(tmp_path)
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "GD30", "BONOS", "BYMA", "ARS", "A-24HS", "PPI_FIELD", "GD30",
            "2026-09-25T18:00:00+00:00", "PPI-RUN", "STALE",
            "NEEDS_NOMINAL_UNITS", json.dumps({"_discovery_source": "PPI_PRIMARY"}),
        ))
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [])
    assert observer._reconcile_complementary_catalog(store) == 0
    with store.connect() as c:
        row = c.execute("""SELECT state,reason,attempts
          FROM complementary_contract_retry WHERE ticker='GD30'""").fetchone()
    assert tuple(row) == ("PENDING_RETRY", "NEEDS_NOMINAL_UNITS", 1)

    assert observer._reconcile_complementary_catalog(store) == 0
    with store.connect() as c:
        attempts = c.execute("""SELECT attempts FROM complementary_contract_retry
          WHERE ticker='GD30'""").fetchone()[0]
    assert attempts == 2


def test_ambiguous_complement_is_kept_as_special_retry_without_mutation(tmp_path, monkeypatch):
    store = _store(tmp_path)
    rows = [
        ("YMCIO", "OBLIGACIONES", "OBSERVED_REFERENCE"),
        ("YMCIO", "ON", "STALE"),
    ]
    with store.connect() as c:
        for ticker, family, status in rows:
            c.execute("""INSERT INTO financial_instrument_catalog
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
                ticker, family, "BYMA", "ARS", "A-24HS", "PPI_FIELD", ticker,
                "2026-09-25T18:00:00+00:00", "PPI-RUN", status,
                "NEEDS_NOMINAL_UNITS", json.dumps({"_discovery_source": "PPI_PRIMARY"}),
            ))
    comp = {
        "ticker": "YMCIO", "instrument_type": "OBLIGACIONES", "market": "BYMA",
        "currency": "ARS", "settlement": "A-24HS", "source": "IOL_COMPLEMENTARY",
        "observed_at": _fresh(),
    }
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [comp])
    assert observer._reconcile_complementary_catalog(store) == 0
    with store.connect() as c:
        pending = c.execute("""SELECT instrument_type,state,reason,attempts
          FROM complementary_contract_retry
          WHERE ticker='YMCIO' AND source='IOL_COMPLEMENTARY'
          ORDER BY instrument_type""").fetchall()
        unchanged = c.execute("""SELECT instrument_type,status,capability
          FROM financial_instrument_catalog WHERE ticker='YMCIO'
          ORDER BY instrument_type""").fetchall()
    assert [tuple(row) for row in pending] == [
        ("OBLIGACIONES", "PENDING_SPECIAL", "COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches=2", 1),
        ("ON", "PENDING_SPECIAL", "COMPLEMENTARY_IDENTITY_AMBIGUOUS:matches=2", 1),
    ]
    assert [tuple(row) for row in unchanged] == [
        ("OBLIGACIONES", "OBSERVED_REFERENCE", "NEEDS_NOMINAL_UNITS"),
        ("ON", "STALE", "NEEDS_NOMINAL_UNITS"),
    ]


def test_bounded_projection_yields_wal_writer_and_keeps_partial_candidates_closed(
        tmp_path, monkeypatch):
    store = _store(tmp_path)
    with store.connect() as c:
        for number in range(65):
            c.execute("""INSERT INTO financial_instrument_catalog
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
                f"T{number:03d}", "CEDEARS", "BYMA", "ARS", "A-24HS", "PPI_FIELD",
                "Test", _fresh(), "test", "STALE", "NEEDS_CONTRACT", "{}"))
    pauses = []

    def between_batches(_seconds):
        with store.connect() as peer:
            peer.execute("BEGIN IMMEDIATE")
            pauses.append(peer.execute(
                "SELECT COUNT(*) FROM candidate_universe WHERE can_simulate=1").fetchone()[0])
            peer.rollback()

    monkeypatch.setattr(catalog.time, "sleep", between_batches)
    with store.connect() as c:
        catalog.sync_candidate_universe(c, _fresh(), bounded_batch=16)
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM candidate_universe").fetchone()[0] == 65
        assert c.execute("SELECT COUNT(*) FROM candidate_identity_v2").fetchone()[0] == 65
    assert len(pauses) >= 4 and pauses == [0] * len(pauses)


def test_bounded_refresh_keeps_unchanged_ready_and_closes_removed_before_batches(
        tmp_path, monkeypatch):
    store = _store(tmp_path)
    fresh = _fresh()
    with store.connect() as c:
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "KEEP", "CEDEARS", "BYMA", "ARS", "A-24HS", "PPI_FIELD",
            "Test", fresh, "PPI-RUN", "AVAILABLE", "READY_PAPER_SPOT",
            json.dumps(_synthetic_ppi_full_key("KEEP", "CEDEARS"))))
        c.execute("""INSERT INTO financial_instrument_catalog
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
            "REMOVE", "CEDEARS", "BYMA", "ARS", "A-24HS", "PPI_FIELD",
            "Test", fresh, "PPI-RUN", "AVAILABLE", "READY_PAPER_SPOT",
            json.dumps(_synthetic_ppi_full_key("REMOVE", "CEDEARS"))))
        catalog.sync_candidate_universe(c, fresh)
        for number in range(65):
            c.execute("""INSERT INTO financial_instrument_catalog
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
                f"T{number:03d}", "CEDEARS", "BYMA", "ARS", "A-24HS",
                "PPI_FIELD", "Test", fresh, "test", "STALE",
                "NEEDS_CONTRACT", "{}"))
        c.execute("DELETE FROM financial_instrument_catalog WHERE ticker='REMOVE'")

    observed = []
    def between_batches(_seconds):
        with store.connect() as peer:
            peer.execute("BEGIN IMMEDIATE")
            assert peer.execute("SELECT state FROM candidate_refresh_state WHERE id=1").fetchone()[0] == "RUNNING"
            observed.append(dict(peer.execute(
                "SELECT ticker,can_simulate FROM candidate_identity_v2 "
                "WHERE ticker IN ('KEEP','REMOVE')").fetchall()))
            peer.rollback()

    monkeypatch.setattr(catalog.time, "sleep", between_batches)
    with store.connect() as c:
        catalog.sync_candidate_universe(c, _fresh(), bounded_batch=16)
    assert len(observed) >= 5
    assert all(rows == {"KEEP": 1} for rows in observed)
    with store.connect() as connection:
        assert connection.execute("SELECT state FROM candidate_refresh_state WHERE id=1").fetchone()[0] == "COMPLETE"


def test_complementary_reconcile_projects_after_releasing_writer(tmp_path, monkeypatch):
    store = _store(tmp_path)
    monkeypatch.setattr(observer, "complementary_discovery", lambda _root: [])
    with store.connect() as c:
        catalog.sync_candidate_universe(c, _fresh())
        c.execute("""INSERT INTO candidate_universe VALUES(?,?,?,?,?,?,?,?)""",
                  ("KEEP", "CEDEARS", "A-24HS", "BYMA", 1, "AVAILABLE", "ready", _fresh()))
        c.execute("""INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?,?,?)""",
                  ("KEEP", "CEDEARS", "BYMA", "ARS", "A-24HS", 1,
                   "AVAILABLE", "ready", _fresh()))
    original = catalog.sync_candidate_universe
    calls = []

    def verified(connection, checked_at, **kwargs):
        assert kwargs["bounded_batch"] == 64
        assert not connection.in_transaction
        assert connection.execute(
            "SELECT can_simulate FROM candidate_identity_v2 WHERE ticker='KEEP'").fetchone()[0] == 1
        with store.connect() as peer:
            peer.execute("BEGIN IMMEDIATE")
            peer.rollback()
        calls.append(True)
        return original(connection, checked_at, **kwargs)

    monkeypatch.setattr(catalog, "sync_candidate_universe", verified)
    assert observer._reconcile_complementary_catalog(store) == 0
    assert calls == [True]

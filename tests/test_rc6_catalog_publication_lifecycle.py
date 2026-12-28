"""Catalog publication and scanner recovery preserve gateway custody."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as observer
import bu_instrument_catalog as catalog
import bv_paper_runtime as runtime
import cr_contract_evidence_v2_mass_hf6 as mass
import rc6_ppi_gateway_reader_adapter as gateway
from be_paper_engine import PaperStore
from rc6_ppi_shared_feed import SharedFeedUnavailable
from scripts import rc6_zero_known_error_runtime_audit as audit
from tests.test_ws_integ_03_runtime_audit import _snapshot


def prepared(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    with store.connect() as connection:
        connection.execute("CREATE TABLE candidate_refresh_state(id INTEGER PRIMARY KEY, state TEXT, checked_at TEXT)")
        connection.execute("INSERT INTO candidate_refresh_state VALUES(1,'COMPLETE',?)",
                           (datetime.now(timezone.utc).isoformat(),))
    monkeypatch.setattr(observer, "_candidate_universe", lambda: [
        ("FIXTURE", "ACCIONES", "A-24HS", "BYMA", False, "ACCIONES")])
    monkeypatch.setattr(observer, "CATALOG_QUERY_SLEEP_SECONDS", 0)
    monkeypatch.setattr(observer, "complementary_discovery", lambda *_args: [])
    return store


def state(store):
    with store.connect() as connection:
        return connection.execute("SELECT state FROM candidate_refresh_state WHERE id=1").fetchone()[0]


@pytest.mark.parametrize("phase", ("provider", "policy"))
def test_old_complete_marker_is_not_visible_during_catalog_generation(tmp_path, monkeypatch, phase):
    store = prepared(tmp_path, monkeypatch)
    seen = {}
    class Reader:
        def search_instruments(self, *_args, **_kwargs):
            seen["provider"] = state(store)
            return []
    def policy(*_args, **_kwargs):
        seen["policy"] = state(store)
        return {"catalog_available": 0, "real_routes_used": 0}
    monkeypatch.setattr(mass, "collect", policy)
    assert observer._download_catalog(Reader(), store) == 0
    assert seen[phase] == "RUNNING"
    assert state(store) == "COMPLETE"


def test_complement_revalidation_is_running_before_final_projection(tmp_path, monkeypatch):
    store = prepared(tmp_path, monkeypatch)
    original = catalog.sync_candidate_universe
    seen = []
    def project(connection, checked_at, **kwargs):
        seen.append(state(store))
        return original(connection, checked_at, **kwargs)
    monkeypatch.setattr(catalog, "sync_candidate_universe", project)
    observer._reconcile_complementary_catalog(store)
    assert seen == ["RUNNING"]
    assert state(store) == "COMPLETE"


@pytest.mark.parametrize("declared_index", (None, "INDICE"))
def test_only_a_declared_index_filter_runs_and_remains_observational(
        tmp_path, monkeypatch, declared_index):
    store = prepared(tmp_path, monkeypatch)
    market_day = datetime(2026, 11, 26, tzinfo=observer.TZ).date()
    monkeypatch.setattr(observer, "_candidate_universe", lambda *, include_reference_indices=False:
                        observer.ppi_query_plan(day=market_day, prefixes_per_family=1,
                                                include_reference_indices=include_reference_indices))
    declared = ["ETF"] + ([declared_index] if declared_index else [])
    calls = []
    with store.connect() as connection:
        catalog.persist_family_coverage(
            connection, {"instrument_types": ["INDICES"]}, [], [], "previous", observer.now_iso())

    class Reader:
        def market_configuration(self):
            return {"instrument_types": declared, "markets": ["BYMA"], "settlements": ["A-24HS"],
                    "quantity_types": [], "operation_terms": [], "operation_types": [],
                    "operations": []}

        def search_instruments(self, ticker, provider_type, *, name, market):
            calls.append((provider_type, market))
            assert ticker and name
            symbol = "TEST_ETF" if provider_type == "ETF" else "TEST_INDEX"
            return [{"ticker": symbol, "type": provider_type, "market": market, "currency": "ARS"}]

    assert observer._download_catalog(Reader(), store) == len(declared)
    assert calls == [(kind, "BYMA") for kind in declared]
    with store.connect() as connection:
        rows = {row[0]: tuple(row[1:]) for row in connection.execute(
            "SELECT instrument_type,status,capability,settlement FROM financial_instrument_catalog")}
        assert rows["ETFS"] == ("AVAILABLE", "READY_PAPER_SPOT", "A-24HS")
        index = connection.execute("""SELECT declared,discovery_status FROM catalog_family_coverage
            WHERE instrument_type='INDICES'""").fetchone()
        if declared_index:
            assert rows["INDICES"] == ("OBSERVED_REFERENCE", "INDEX_REFERENCE_ONLY", "")
            assert tuple(index) == (1, "INSTRUMENTS_OBSERVED")
        else:
            assert "INDICES" not in rows
            assert tuple(index) == (0, "NOT_ENUMERATED")


def test_policy_exception_leaves_failed_generation_not_previous_complete(tmp_path, monkeypatch):
    store = prepared(tmp_path, monkeypatch)
    class Reader:
        def search_instruments(self, *_args, **_kwargs):
            return []
    def fail(*_args, **_kwargs):
        raise RuntimeError("POLICY_FIXTURE_FAILURE")
    monkeypatch.setattr(mass, "collect", fail)
    with pytest.raises(RuntimeError, match="POLICY_FIXTURE_FAILURE"):
        observer._download_catalog(Reader(), store)
    assert state(store) == "FAILED"


@pytest.mark.parametrize(("rotation", "prior_state"), [
    ("configuration", None),
    ("configuration", "FAILED"),
    ("search", "COMPLETE"),
])
def test_owner_change_retries_without_publishing_partial_catalog(
        tmp_path, monkeypatch, rotation, prior_state):
    store = prepared(tmp_path, monkeypatch)
    now = datetime(2026, 11, 26, 0, 30, tzinfo=observer.TZ)
    old = (now - timedelta(days=1)).isoformat()
    monkeypatch.setattr(observer, "now_iso", now.isoformat)
    source = "PPI_PRODUCTION_CATALOG"
    reason = "PPI_GATEWAY_OWNER_CHANGED"
    old_config = {"instrument_types": ["ACCIONES"], "markets": ["BYMA"], "settlements": [],
                  "quantity_types": [], "operation_terms": [], "operation_types": [], "operations": []}
    record = {"type": "ACCIONES", "currency": "ARS", "market": "BYMA", "settlement": "A-24HS"}
    with store.connect() as connection:
        if prior_state is None:
            connection.execute("DELETE FROM candidate_refresh_state")
        else:
            connection.execute("UPDATE candidate_refresh_state SET state=?,checked_at=?",
                               (prior_state, old))
        catalog.persist(connection, catalog.normalize_record(
            dict(record, ticker="PREVIOUS"), "A-24HS", old, "previous"))
        catalog.persist_family_coverage(connection, old_config, [], [], "previous", old)
        connection.execute("INSERT INTO broker_market_configuration VALUES('markets',?,?)",
                           (old, '["BYMA"]'))
        connection.execute("INSERT INTO source_sync VALUES(?,'VERDE',?,?,1,'previous')",
                           (source, old, old))
    monkeypatch.setattr(observer, "_candidate_universe", lambda: [
        (ticker, "ACCIONES", "A-24HS", "BYMA", False, "ACCIONES")
        for ticker in ("FIRST", "SECOND", "THIRD")])
    monkeypatch.setattr(observer, "_history_daily_sync_due", lambda *args: True)
    calls = []

    class Reader:
        def market_configuration(self):
            assert state(store) == "RUNNING"
            calls.append("configuration")
            if rotation == "configuration":
                raise SharedFeedUnavailable(reason)
            return dict(old_config, markets=["BYMA", "NASDAQ"])

        def search_instruments(self, ticker, *_args, **_kwargs):
            calls.append(ticker)
            if ticker == "SECOND":
                raise SharedFeedUnavailable(reason)
            return [dict(record, ticker=ticker)]

        def close(self):
            calls.append("close")

    monkeypatch.setattr(observer, "_download_histories",
                        lambda *args, **kwargs: pytest.fail("History used the obsolete reader"))
    assert observer._daily_sync(Reader(), store, now) is True
    assert calls == (["configuration", "close"] if rotation == "configuration"
                     else ["configuration", "FIRST", "SECOND", "close"])
    with store.connect() as connection:
        marker = connection.execute("SELECT state,checked_at FROM candidate_refresh_state").fetchone()
        assert (tuple(marker) if marker else None) == ((prior_state, old) if prior_state else None)
        assert connection.execute("SELECT ticker FROM financial_instrument_catalog").fetchone()[0] == "PREVIOUS"
        assert connection.execute("SELECT COUNT(*) FROM financial_instrument_catalog").fetchone()[0] == 1
        assert connection.execute("SELECT run_id FROM catalog_family_coverage").fetchone()[0] == "previous"
        assert tuple(connection.execute("SELECT checked_at,payload_json FROM broker_market_configuration "
                                        "WHERE name='markets'").fetchone()) == (old, '["BYMA"]')
        assert connection.execute("SELECT COUNT(*) FROM catalog_query_results").fetchone()[0] == 0
        assert tuple(connection.execute(
            "SELECT status,last_success_at,detail FROM source_sync WHERE source=?", (source,)
        ).fetchone()) == ("DEFERRED_GATEWAY_REATTACH", old, reason)
    retry = timedelta(seconds=observer.GATEWAY_LOCAL_ATTACH_RETRY_SECONDS)
    assert not observer._source_sync_due(store, source, now + retry - timedelta(seconds=1))
    assert observer._source_sync_due(store, source, now + retry)


@pytest.mark.parametrize("rotation", ["OWNER_GENERATION", "SCANNER_REGISTRATION", "UNCHANGED"])
def test_preopen_rechecks_the_scanner_pin_before_publishing_ready(tmp_path, monkeypatch, rotation):
    import os
    import rc6_iol_market_gateway as iol_gateway
    from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer

    store = prepared(tmp_path, monkeypatch)
    start = 100_000
    clock = [start]
    attachments, ready, requests, readers = [], [], [], []
    pid = os.getpid()
    tick = ReadOnlyUnixFeedServer.process_starttime(pid)
    assert tick is not None
    generation = ["a" * 64]
    registered = [True]

    class Client(iol_gateway.IOLGatewayClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            attachments.append(clock[0])
            # New attachment is registered by the supervisor.
            registered[0] = True

        def _request(self, packet, *, require_owner_identity=False):
            # Exercise real pin validation, replacing just the AF_UNIX
            # wire with a deterministic provider-free receipt.
            assert packet == {"op": "owner_status"} and require_owner_identity
            requests.append(clock[0])
            return {"schema": self.control_schema, "state": "OPEN",
                    "provider": "IOL_REST", "wire_budget_attached": True,
                    "owner_pid": pid, "session_generation": generation[0],
                    "authenticated": False,
                    "registered_clients": {"scanner": {"pid": pid, "proc_starttime": tick}}
                    if registered[0] else {}}

    class Reader(iol_gateway.IOLGatewayMarketReader):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            readers.append(self)

    def broker(*args, **kwargs):
        # Simulate restart/role revocation during PAPER init, after
        # attach but before READY_PREOPEN publication.
        if rotation == "OWNER_GENERATION":
            generation[0] = "b" * 64
        elif rotation == "SCANNER_REGISTRATION":
            registered[0] = False
        return SimpleNamespace(settle_cauciones=lambda: None)

    def sleep(seconds):
        clock[0] += seconds
        assert clock[0] <= start + 60
        with store.connect() as connection:
            item = connection.execute("""SELECT process_state,ppi_auth,real_orders_sent
                FROM observer_state WHERE id=1""").fetchone()
        if item[0] == "READY_PREOPEN":
            ready.append(tuple(item))
            monkeypatch.setattr(observer, "STOP", True)

    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(observer, "STOP", False)
    monkeypatch.setattr(observer, "runtime_store", lambda _: store)
    monkeypatch.setattr(observer, "_market_phase", lambda: "PREOPEN")
    monkeypatch.setattr(observer, "_public_probe", lambda *_: None)
    monkeypatch.setattr(observer.operations, "service_tick", lambda *_: None)
    monkeypatch.setattr(observer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(observer, "time", SimpleNamespace(
        time=lambda: clock[0], monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(iol_gateway, "IOLGatewayClient", Client)
    monkeypatch.setattr(iol_gateway, "IOLGatewayMarketReader", Reader)
    monkeypatch.setattr(gateway, "connect_paper_gateway_reader",
                        lambda *_a, **_kw: pytest.fail("retired PPI gateway reached"))
    monkeypatch.setattr(runtime, "broker_from_environment", broker)

    assert observer.run() == 0
    assert all(reader.client is None for reader in readers)
    expected = [start] if rotation == "UNCHANGED" else [
        start, start + observer.GATEWAY_LOCAL_ATTACH_RETRY_SECONDS]
    assert attachments == expected
    assert len(readers) == len(expected)
    # Every attach and READY_PREOPEN candidate independently proves the
    # owner identity. No OAuth or provider GET or false PPI auth.
    assert len(requests) == 2 * len(expected)
    assert ready == [("READY_PREOPEN", "NOT_ATTEMPTED", 0)]
    with store.connect() as connection:
        reasons = [row[0] for row in connection.execute("""SELECT detail FROM paper_events
            WHERE event_type='IOL_GATEWAY_REATTACH_REQUIRED'""")]
    assert reasons == ({"OWNER_GENERATION": ["IOL_GATEWAY_UNAVAILABLE"],
                        "SCANNER_REGISTRATION": ["IOL_GATEWAY_UNREGISTERED_CLIENT"],
                        "UNCHANGED": []}[rotation])


@pytest.mark.parametrize(("reason", "continue_rotation"), [
    ("PPI_NATIVE_DEMAND_IDENTITY_DENIED", True),
    ("PPI_NATIVE_HTTP_429", False),
    ("PPI_DIRECT_PROVIDER_429_BREAKER", False),
])
def test_only_a_per_identity_gateway_denial_can_continue_the_rotation(
        monkeypatch, reason, continue_rotation):
    keys = {
        "ACCIONES": ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"),
        "CEDEARS": ("AAPL", "CEDEARS", "BYMA", "ARS", "A-24HS"),
    }
    seen = []

    def candidates(_store, *, family, **kwargs):
        return [keys[family]] if family in keys else []

    def observe(_reader, _store, key, **kwargs):
        seen.append(key)
        if key == keys["ACCIONES"]:
            return {"status": "PROVIDER_OR_CONTRACT_HOLD", "reason": reason, "native_receipts": []}
        return {"status": "FRESH_OBSERVED", "native_receipts": ["current", "book"]}

    monkeypatch.setattr(observer, "STOP", False)
    monkeypatch.setattr(observer, "_ppi_direct_rest_probe_candidates", candidates)
    monkeypatch.setattr(observer, "_ppi_rest_probe_keys", lambda *args, **kwargs: [])
    monkeypatch.setattr(observer, "_observe_native_candidate", observe)
    monkeypatch.setattr(observer, "_pulse_observed_progress", lambda _store, last: last)
    _, _, result = observer._discover_native_settlements(
        object(), object(), slots=2, deadline=observer.time.monotonic() + 15,
        cursor=0, after={}, last_pulse=0)

    assert result["fresh_pairs"] == int(continue_rotation)
    if continue_rotation:
        assert seen == [keys["ACCIONES"], keys["CEDEARS"]]
        assert result["identities_denied_by_gateway"] == [list(keys["ACCIONES"])]
        assert "reason" not in result
    else:
        assert seen == [keys["ACCIONES"]]
        assert result["reason"] == reason


@pytest.mark.parametrize("value,age,error", (
    ("RUNNING", 0, RuntimeError), ("RUNNING", 301, AssertionError),
    ("FAILED", 0, AssertionError),
))
def test_incomplete_generation_cannot_be_certified_even_above_all_ready_floors(monkeypatch, value, age, error):
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_CAUCION_SWEEP_MODE", "ACTIVE_PAPER")
    snapshot = _snapshot()
    snapshot["database"]["readiness"]["refresh"] = {
        "state": value, "checked_at": (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()}
    with pytest.raises(error, match="CANDIDATE_REFRESH"):
        audit._assert_snapshot(snapshot)


def test_first_runtime_baseline_is_taken_after_generation_completes(monkeypatch):
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_CAUCION_SWEEP_MODE", "ACTIVE_PAPER")
    pending = _snapshot()
    pending["database"]["readiness"]["refresh"] = {
        "state": "RUNNING", "checked_at": datetime.now(timezone.utc).isoformat()}
    complete = _snapshot()
    complete["database"]["readiness"]["refresh"] = {
        "state": "COMPLETE", "checked_at": datetime.now(timezone.utc).isoformat()}
    snapshots = iter((pending, pending, complete))
    monkeypatch.setattr(audit, "collect", lambda _label: next(snapshots))
    monkeypatch.setattr(audit.time, "sleep", lambda _seconds: None)
    assert audit.consistent_snapshot("immediate", attempts=3) is complete


def test_completed_generation_still_cannot_lower_a_family_floor(monkeypatch):
    monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
    monkeypatch.setenv("PAPER_CAUCION_SWEEP_MODE", "ACTIVE_PAPER")
    snapshot = _snapshot()
    snapshot["database"]["readiness"]["refresh"] = {
        "state": "COMPLETE", "checked_at": datetime.now(timezone.utc).isoformat()}
    snapshot["database"]["readiness"]["by_family"]["FCI"] -= 1
    with pytest.raises(AssertionError):
        audit._assert_snapshot(snapshot)

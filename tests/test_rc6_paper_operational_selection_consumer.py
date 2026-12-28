"""PAPER selector provenance, exact capacity and observation-only dispatch."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import gzip
import json
from types import SimpleNamespace
import sqlite3

import pytest

from rc6_dynamic_universe import iol_capacity as cap
from rc6_dynamic_universe.common import digest
from rc6_paper_selection_reader import (
    CAPACITY_STATUS, DIRECTORY, FILENAME, PUBLISHER, REPORT_SCHEMA, SCHEMA,
    STATE, read_paper_operational_selection,
)

AT = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
KEY = ("SYNTH", "ACCIONES", "BYMA", "ARS", "A-24HS")
MISMATCH = (*KEY[:3], "USD_MEP", KEY[4])
SHA, TREE, GEN = "b" * 40, "c" * 40, "a" * 64


def capacity():
    return {"status": CAPACITY_STATUS, "mode": "PRODUCTION_PAPER", "safe_limit": 1,
            "evidence_digest": GEN, "configuration_fingerprint": "e" * 64,
            "generated_at": (AT-timedelta(seconds=10)).isoformat(),
            "expires_at": (AT+timedelta(seconds=60)).isoformat(),
            "reason_codes": [], "measured_identities": [KEY]}


def report():
    row = {"identity": list(KEY), "state": "HOT", "pipeline": {"STRATEGY_ELIGIBLE": True,
            "TRADEABLE": True, "SIGNAL_READY": True, "CATALOG_READY": True, "OBSERVABLE": True},
           "entry_authority": False, "exit_priority": False, "signal_result": "SAMPLES_READY",
           "rejection_reason": [], "strategy_source_at": AT.isoformat(), "book_at": AT.isoformat()}
    engine = {"capacity": {**capacity(), "measured_identities": [list(KEY)]}, "telemetry": [row], "selected": [list(KEY)], "opened_priority": [],
              "phase": "OPEN", "preopen_digest": "d" * 64, "mode": "PRODUCTION_PAPER"}
    return {"schema": REPORT_SCHEMA, "mode": "PRODUCTION_PAPER", "status": "PAPER_SELECTION_OBSERVED",
            "selection_authority": "OBSERVATION_PRIORITY_ONLY", "entry_authority": False, "source_identity": "f"*64,
            "source_database_effect": "READ_ONLY", "factual_execution": "NOT_CALLED",
            "real_routes": "NOT_CALLED", "real_orders_sent": 0, "provider_requests": 0,
            "production_limits_modified": False, "phase": "OPEN", "as_of": AT.isoformat(), "session": "2026-12-14",
            "engines": {"SCALPING": deepcopy(engine), "EQUITY_SPOT": deepcopy(engine)}}


def payload(value=None):
    value = report() if value is None else value
    return {"schema": SCHEMA, "publisher": PUBLISHER, "source_sha": SHA, "source_tree": TREE,
            "report": value, "sha256": digest(value), "retained_receipt": {"status": "RETENTION_UNAVAILABLE"}}


def write(root, value, *, outer=None):
    root.mkdir(exist_ok=True, parents=True)
    document = {"digest": digest(value), "payload": value} if outer is None else outer
    with gzip.open(root/FILENAME, "wt") as stream:
        json.dump(document, stream)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    return tmp_path/DIRECTORY


def test_selection_accepts_exact_operational_proof_and_no_shadow_fallback(root):
    from rc6_paper_evidence_files import EvidenceFiles
    # Same neutral serialized file format as the producer, but distinct root.
    shadow = root.parent/"dynamic-shadow"
    with EvidenceFiles(shadow) as files:
        files.write("live-selection.json.gz", payload())
    assert read_paper_operational_selection(root, as_of=AT)["state"] == "NO_VERIFICADO"
    with EvidenceFiles(root) as files:
        files.write(FILENAME, payload())
    result = read_paper_operational_selection(root, as_of=AT)
    assert result["state"] == STATE and result["report"] == report()
    assert result["pointer"] == {"generation_id": digest(report())}
    assert result["retained_receipt"] == {"status": "RETENTION_UNAVAILABLE"}
    assert cap.paper_scalping_priority(capacity(), result["report"], as_of=AT, limit=4) == (
        (KEY,), "IOL_SCALPING_PAPER_PRIORITY")
    assert read_paper_operational_selection(shadow, as_of=AT)["state"] != STATE


@pytest.mark.parametrize("field,value", [
    ("mode", "SHADOW"), ("status", "SHADOW_OBSERVING"),
    ("schema", "rc6.dynamic-shadow-runtime.v1"), ("entry_authority", True), ("source_identity", "bad"),
    ("selection_authority", "ENTRY"), ("provider_requests", 1), ("real_orders_sent", False),
    ("factual_execution", "CALLED"), ("production_limits_modified", True),
    ("real_routes", "CALLED"), ("phase", "PREOPEN"), ("session", "2026-12-15"),
])
def test_rejects_legacy_or_unsafe_report_even_if_digest_exact(root, field, value):
    body = report()
    body[field] = value
    write(root, payload(body))
    result = read_paper_operational_selection(root, as_of=AT)
    assert result["state"] == "NO_VERIFICADO" and result["report"] == {}


@pytest.mark.parametrize("field,value", [
    ("publisher", "SHADOW"), ("schema", "rc6.live-selection.v1"), ("source_sha", "e"*40),
    ("source_tree", "e"*40), ("sha256", "0"*64),
    ("retained_receipt", {"directory": "../../private", "sha256": "a"*64}),
])
def test_rejects_wrong_provenance(root, field, value):
    data = payload()
    data[field] = value
    write(root, data)
    assert read_paper_operational_selection(root, as_of=AT)["report"] == {}


def test_rejects_future_stale_corrupt_and_failure(root):
    data = payload()
    write(root, data)
    assert read_paper_operational_selection(root, as_of=AT-timedelta(seconds=1))["reason"] == "PAPER_SELECTION_FUTURE_CLOCK"
    assert read_paper_operational_selection(root, as_of=AT+timedelta(seconds=121))["reason"] == "PAPER_SELECTION_STALE"
    write(root, data, outer={"digest": "0"*64, "payload": data})
    assert read_paper_operational_selection(root, as_of=AT)["reason"] == "PAPER_SELECTION_DIGEST_MISMATCH"
    write(root, {"schema": SCHEMA, "publisher": PUBLISHER, "source_sha": SHA, "source_tree": TREE,
                 "status": "FAIL_CLOSED", "as_of": AT.isoformat()})
    assert read_paper_operational_selection(root, as_of=AT)["state"] == "FAIL_CLOSED"
    (root/FILENAME).write_bytes(b"not gzip")
    assert read_paper_operational_selection(root, as_of=AT)["report"] == {}


def test_forbids_aliases_and_expanded_oversize(root):
    original = root.parent/"dynamic-shadow"
    write(original, payload())
    root.symlink_to(original, target_is_directory=True)
    assert read_paper_operational_selection(root, as_of=AT)["state"] != STATE
    root.unlink()
    root.mkdir()
    (root/FILENAME).hardlink_to(original/FILENAME)
    assert read_paper_operational_selection(root, as_of=AT)["state"] != STATE
    (root/FILENAME).unlink()
    with gzip.open(root/FILENAME, "wb") as stream:
        stream.write(b" "*(4*1024**2+1))
    assert read_paper_operational_selection(root, as_of=AT)["report"] == {}


@pytest.mark.parametrize("fault", ["wrong_currency", "duplicate_telemetry", "duplicate_selected",
                                    "entry_authority", "exit_priority", "capacity_rejection",
                                    "opened", "not_measured", "stale_signal", "capacity_digest", "shadow_mode"])
def test_scalping_priority_is_exact_measured_observation_only(fault):
    body, measured = report(), capacity()
    engine = body["engines"]["SCALPING"]
    row = engine["telemetry"][0]
    if fault == "wrong_currency":
        row["identity"] = list(MISMATCH)
        engine["selected"] = [list(MISMATCH)]
    elif fault == "duplicate_telemetry":
        engine["telemetry"].append(deepcopy(row))
    elif fault == "duplicate_selected":
        engine["selected"].append(list(KEY))
    elif fault in ("entry_authority", "exit_priority", "capacity_rejection"):
        row[fault] = True
    elif fault == "opened":
        engine["opened_priority"] = [list(KEY)]
    elif fault == "not_measured":
        measured["measured_identities"] = []
    elif fault == "stale_signal":
        row["strategy_source_at"] = (AT-timedelta(minutes=10)).isoformat()
    elif fault == "capacity_digest":
        engine["capacity"]["evidence_digest"] = "f"*64
    elif fault == "shadow_mode":
        body["mode"] = "SHADOW"
    keys, _ = cap.paper_scalping_priority(measured, body, as_of=AT, limit=1)
    assert not keys


def test_reader_integration_recomputes_local_capacity_and_never_reads_shadow(root, monkeypatch):
    from cg_paper_workspace import artifact_root, mark_new_database
    from rc6_paper_selection_reader import paper_selection_source_identity
    import builtins

    database = root.parent/"observer.sqlite"
    with sqlite3.connect(database) as connection:
        mark_new_database(connection)
        connection.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER)")
        connection.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
        source = paper_selection_source_identity(database, connection)
    actual_root = artifact_root(database)/DIRECTORY
    current = capacity()
    base = {**current, "status": CAPACITY_STATUS, "mode": "PRODUCTION_PAPER", "shared_global_slots": 1,
            "slots_by_endpoint": {"current": 1}}
    cycles = [{"finished_at": (AT-timedelta(seconds=20)).isoformat()}]
    monkeypatch.setattr(cap, "read_cycles", lambda connection, through, release: cycles if release == [SHA,TREE] else [])
    monkeypatch.setattr(cap, "paper_capacity", lambda *args, **kwargs: current)
    monkeypatch.setattr(cap, "safe_iol_capacity", lambda *args, **kwargs: base)
    import_original = builtins.__import__
    def guard(name, *args, **kwargs):
        if name.startswith("rc6_shadow_runtime"):
            pytest.fail("PAPER attempted retired dependency")
        return import_original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guard)
    metrics = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED"}
    store = SimpleNamespace(path=database)
    held, empty = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert held["safe_limit"] == 0 and empty == {}
    legacy = payload()
    write(actual_root, legacy)
    held, empty = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert held["reason_codes"] == ["PAPER_SELECTION_DATASET_MISMATCH"] and empty == {}
    expected = {**report(), "source_identity": source}
    write(actual_root, payload(expected))
    verified, body = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert verified["safe_limit"] == 1 and verified["status"] == CAPACITY_STATUS
    assert body == expected
    current["configuration_fingerprint"] = "0"*64
    held, empty = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert held["safe_limit"] == 0 and empty == {}
    current["configuration_fingerprint"] = base["configuration_fingerprint"]
    current["measured_identities"] = [MISMATCH]
    held, empty = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert held["safe_limit"] == 0 and empty == {}
    current["measured_identities"] = [KEY]
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    held, empty = cap.read_paper_selection(store, metrics, as_of=AT, budget={})
    assert held["safe_limit"] == 0 and empty == {}


def test_unavailable_selection_cannot_reuse_old_grants():
    old = {"status": "APPLIED", "expires_at": (AT+timedelta(minutes=1)).isoformat()}
    plan = {"iol_rest_budget": {"scanner_batch_limit": 1},
            "iol_paper_selection": old, "iol_paper_priorities": [KEY],
            "iol_equity_turns": [{"identity": KEY}], "opening_identities": ["native"]}
    request = (KEY[0], KEY[1], KEY[4])
    selected, out = cap.prioritize_paper_equities((request,), plan, {request: KEY}, [],
            {"status": "NO_VERIFICADO", "safe_limit": 0, "reason_codes": ["PAPER_SELECTION_NOT_PUBLISHED"]},
            {}, as_of=AT)
    assert selected == (request,) and out["opening_identities"] == ["native"]
    assert out["iol_paper_selection"]["status"] == "BASELINE"
    assert "iol_paper_priorities" not in out and "iol_equity_turns" not in out


def test_reader_parent_alias_is_not_paper_owned(root):
    outside = root.parent/"outside"
    write(outside/DIRECTORY, payload())
    alias = root.parent/"alias"
    alias.symlink_to(outside, target_is_directory=True)
    assert read_paper_operational_selection(alias/DIRECTORY, as_of=AT)["report"] == {}


def test_cycle_scope_uses_exact_current_release_even_without_legacy_bound_dispatch():
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at TEXT,finished_at TEXT,detail TEXT)")
        for i in range(3):
            cut = (AT-timedelta(seconds=3-i)).isoformat()
            scan = {"source_sha": SHA if i else "f"*40, "source_tree": TREE}
            cycle = {"complete": True}
            detail = json.dumps({"paper_family_scan": scan, "iol_capacity_cycle": cycle})
            connection.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)", (i,cut,cut,detail))
        legacy = cap.read_cycles(connection, through=AT)
        current = cap.read_cycles(connection, through=AT, release=[SHA,TREE])
        assert all(c.get("complete") for c in legacy)
        assert current[0] == {} and all(c.get("complete") for c in current[1:])
        assert cap.safe_iol_capacity(current, as_of=AT)["safe_limit"] == 0
    finally:
        connection.close()


@pytest.mark.parametrize("rows", [
    [(1, "PRODUCTION_PAPER", 0.0)],
    [(1.0, "PRODUCTION_PAPER", 0)],
    [(1, "PRODUCTION_PAPER", 0), (1, "PRODUCTION_PAPER", 5)],
    [(1, "PRODUCTION_PAPER", 0), (2, "PRODUCTION_PAPER", 5)],
    [(2, "PRODUCTION_PAPER", 0)],
])
def test_selection_consumer_requires_exact_ledger_zero(tmp_path, rows):
    from cg_paper_workspace import mark_new_database
    from rc6_paper_selection_reader import paper_selection_source_identity
    path = tmp_path / "paper.db"
    with sqlite3.connect(path) as db:
        mark_new_database(db)
        db.execute("CREATE TABLE observer_state(id, mode, real_orders_sent)")
        db.executemany("INSERT INTO observer_state VALUES(?,?,?)", rows)
        with pytest.raises(ValueError, match="^PAPER_SELECTION_RUNTIME_UNVERIFIED$"):
            paper_selection_source_identity(path, db)

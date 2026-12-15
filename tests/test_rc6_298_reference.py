"""Exercise native receipt production, actual worker identity and discovery isolation."""
from datetime import datetime, timedelta
import json
import sqlite3

import pytest

import rc6_iol_daily_eod as eod
from rc6_shadow_runtime import preopen_reference as references
from rc6_shadow_runtime.worker import ShadowRuntime
from tests.test_rc6_iol_daily_eod import AAPL, AT, GGAL, Client, database


def read(path, contracts=(GGAL, AAPL), *, now=AT, session="2026-12-04", source=None):
    if source is None:
        source = ShadowRuntime(path)._metadata(now, now.isoformat())[0]
    fields = ("ticker", "instrument_type", "market", "currency", "settlement")
    return references.read_references(path, catalog=[dict(zip(fields, k)) for k in contracts],
                                      session=session, knowledge_cutoff=now, source_identity=source)


def rewrite(path, change):
    target = eod.receipt_path(path)
    payload = eod._read(target)
    payload.pop("receipt_sha256")
    change(payload)
    payload["source_cohort_sha256"] = eod.digest(payload["targets"])
    payload["receipt_sha256"] = eod.digest(payload)
    eod._write(target, payload)


def test_native_references_bind_worker_and_remain_symbol_only(tmp_path, monkeypatch):
    keys = (GGAL, (*GGAL[:4], "INMEDIATA"), AAPL)
    path = database(tmp_path, monkeypatch, keys)
    receipt = eod.collect(db_path=path, now=AT, client=Client())
    morning = AT.replace(day=9, hour=9)
    source = ShadowRuntime(path)._metadata(morning, morning.isoformat())[0]
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("unexpected SQLite open"))
    hints, audit = read(path, keys, now=morning, source=source)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert audit["state"] == "OBSERVED" and audit["receipt_sha256"] == receipt["receipt_sha256"]
    assert audit["provider_requests"] == audit["archive_reads"] == 0
    assert set(hints) == {GGAL[:4], AAPL[:4]}
    for hint in hints.values():
        assert set(hint) == {"session", "provider_at", "known_at", "capture_sha256", "scope",
                             "settlement", "entry_authority"}
        assert hint["scope"] == "SYMBOL_ONLY" and hint["settlement"] == "UNREPORTED"
        assert hint["entry_authority"] is False and hint["known_at"] == AT.isoformat()
        assert datetime.fromisoformat(hint["provider_at"]) == AT.replace(minute=0)
    json.dumps(audit, allow_nan=False)


def test_absent_incomplete_or_cross_dataset_receipts_cannot_seed_a_plan(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch)
    assert read(path)[1]["state"] == "ABSENT"
    assert not eod.receipt_path(path).parent.exists()
    eod.collect(db_path=path, now=AT, client=Client())
    assert not read(path, source="0" * 64)[0]
    assert not read(path, session="2026-12-03")[0]
    assert not read(path, now=AT-timedelta(microseconds=1))[0]
    assert not read(path, now=AT.replace(day=9))[0]
    target = eod.receipt_path(path)
    payload = eod._read(target)
    payload["state"] = "TAMPERED"
    eod._write(target, payload)
    assert read(path)[1]["state"] == "NO_VERIFICADO"


@pytest.mark.parametrize("other", [
    ("GGAL", "ACCIONES", "BYMA", "USD", "INMEDIATA"),
    ("GGAL", "CEDEARS", "BYMA", "ARS", "INMEDIATA"),
])
def test_native_series_rejects_ambiguous_family_or_currency(tmp_path, monkeypatch, other):
    path = database(tmp_path, monkeypatch)
    eod.collect(db_path=path, now=AT, client=Client())
    hints, audit = read(path, (GGAL, other, AAPL))
    assert set(hints) == {AAPL[:4]} and audit["rejected"]["AMBIGUOUS_SYMBOL"] == 1
    assert read(path, (other,))[0] == {}


@pytest.mark.parametrize("change", ["quantity", "settlement", "query", "time", "digest"])
def test_invalid_record_isolated_even_with_valid_envelope(tmp_path, monkeypatch, change):
    path = database(tmp_path, monkeypatch)
    eod.collect(db_path=path, now=AT, client=Client())
    def mutate(payload):
        entry = payload["entries"]["GGAL|BCBA"]
        capture = entry["capture"]
        if change == "quantity":
            capture["bar"]["volume"] = "0"
        elif change == "settlement":
            capture["settlement"] = GGAL[4]
        elif change == "query":
            entry["last_query_at"] = (AT + timedelta(minutes=1)).isoformat()
        elif change == "time":
            capture["known_at"] = (AT + timedelta(seconds=1)).isoformat()
        entry["capture_sha256"] = "0"*64 if change == "digest" else eod.digest(capture)
    rewrite(path, mutate)
    assert set(read(path)[0]) == {AAPL[:4]}


def test_rotating_archive_binds_immutable_record_and_never_scans(tmp_path, monkeypatch):
    keys = [(f"EX{i:04d}", *GGAL[1:]) for i in range(eod.MAX_STEPS + 1)]
    path = database(tmp_path, monkeypatch, keys, operated=())
    for _ in range(2):
        eod.collect(db_path=path, now=AT, client=Client(), max_steps=1)
    archived, current = keys[0][:4], keys[1][:4]
    hints, audit = read(path, keys)
    assert set(hints) == {archived, current} and audit["archive_reads"] == 1
    assert not read(path, ((*archived, "INMEDIATA"),))[0]
    with monkeypatch.context() as patch:
        patch.setattr(references, "MAX_RECORDS", 0)
        assert read(path, keys)[1]["rejected"]["RECORD_LIMIT"] == 1
    record = eod.receipt_path(path).parent / "iol_daily_eod_records" / (hints[archived]["capture_sha256"]+".json")
    alias = tmp_path / "forbidden.json"
    record.rename(alias)
    record.symlink_to(alias)
    assert set(read(path, keys)[0]) == {current}

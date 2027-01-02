"""Exact local fixtures: no provider, host, or production DB access."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest
import rc6_iol_family_reference as family


@pytest.mark.parametrize("stage", ("serialize", "fsync", "chmod", "replace"))
def test_failed_publication_removes_only_own_tmp_and_preserves_good_snapshot(tmp_path, monkeypatch, stage):
    path = tmp_path / "iol_family_reference_latest.json"
    old = b'{"previous":"good"}\n'
    path.write_bytes(old)
    unrelated = tmp_path / ".iol-family-another-owner.tmp"
    unrelated.write_bytes(b"foreign")
    def fail(*args, **kwargs):
        raise OSError("synthetic write failure")
    value = {"new": [1, 2, 3]}
    exception = OSError
    if stage == "serialize":
        value = {"new": object()}
        exception = TypeError
    else:
        monkeypatch.setattr(family.os, stage, fail)
    with pytest.raises(exception):
        family._atomic(path, value)
    assert path.read_bytes() == old
    assert unrelated.read_bytes() == b"foreign"
    assert set(tmp_path.iterdir()) == {path, unrelated}


def test_atomic_success_preserves_exact_serialization_and_replaces_only_destination(tmp_path):
    path = tmp_path / "iol_family_reference_latest.json"
    path.write_bytes(b"old")
    family._atomic(path, {"z": 1, "a": "ñ"})
    assert path.read_text() == '{"a":"ñ","z":1}\n'
    assert path.stat().st_mode & 0o777 == 0o644
    assert set(tmp_path.iterdir()) == {path}


def test_failed_catalog_query_closes_real_read_only_connection(tmp_path, monkeypatch):
    db = tmp_path / "missing-table.db"
    with closing(sqlite3.connect(db)):
        pass
    original = sqlite3.connect
    connections = []
    def track(*args, **kwargs):
        con = original(*args, **kwargs)
        connections.append(con)
        return con
    monkeypatch.setattr(family.sqlite3, "connect", track)
    assert family._catalog(str(db)) == []
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_catalog_uses_exact_path_even_with_uri_reserved_characters(tmp_path):
    db = tmp_path / "catalog #?% exact.db"
    with closing(sqlite3.connect(db)) as con:
        con.execute("CREATE TABLE financial_instrument_catalog(ticker, instrument_type, market, currency, settlement, status)")
        con.execute("INSERT INTO financial_instrument_catalog VALUES ('AL30','BONOS','BYMA','ARS','INMEDIATA','AVAILABLE')")
        con.commit()
    before = db.read_bytes()
    assert [row["ticker"] for row in family._catalog(str(db))] == ["AL30"]
    assert db.read_bytes() == before
    missing = tmp_path / "missing #?.db"
    assert family._catalog(str(missing)) == []
    assert not missing.exists()


@pytest.mark.parametrize("bad", (None, True, [], {}, "invalid", 1.5, -1))
def test_corrupt_rotation_cursor_resets_only_scheduling_metadata(bad):
    state = {"fixed_index": bad, "other": 8}
    assert family._rotate(["BONDB", "BONDA"], state, "fixed_index") == "BONDA"
    assert state == {"fixed_index": 1, "other": 8}
    assert family._rotate(["BONDB", "BONDA"], state, "fixed_index") == "BONDB"
    assert state["fixed_index"] == 0


@pytest.mark.parametrize("key,value", (("fund_source_index", "bad"), ("fund_asset_index_broker", {})))
def test_corrupt_fund_source_and_pool_cursor_do_not_suppress_bounded_fund_discovery(key, value):
    state = {key: value}
    inventory = [{"asset": "FONDOA", "market": "BCBA", "currency": "ARS"}]
    catalog = [{"ticker":"FONDO1","instrument_type":"FCI","market":"BYMA","currency":"ARS","settlement":"INMEDIATA"}]
    seen = [family._fund_asset_candidate(catalog, inventory, state)[0] for _ in range(2)]
    assert seen == ["FONDOA", "FONDO1"]


@pytest.mark.parametrize("rotation", ("bad", {"option_underlying_index": {"not": "an integer"}}))
def test_only_corrupt_rotation_recovers_without_faking_freshness_or_authority(tmp_path, monkeypatch, rotation):
    path = tmp_path / "iol_family_reference_latest.json"
    prior_time = "2026-11-29T17:00:00+00:00"
    # A legitimate old observation remains old; no fresh section succeeds.
    path.write_text(json.dumps({"rotation": rotation, "records": [], "cauciones": {},
                                "last_known_good_at": prior_time}), encoding="utf-8")
    monkeypatch.setattr(family, "_catalog", lambda db: [])
    class Unavailable:
        def call(self, name, args):
            raise ValueError("synthetic provider unavailable")
    result = family.collect(Unavailable(), root=tmp_path, db_path=str(tmp_path / "unused"),
                            now=datetime(2026,11,30,17,tzinfo=timezone.utc))
    assert result["real_money_authorized"] is False
    assert result["decision_effect"] == "OBSERVE_ONLY"
    assert result["live_sections"] == []
    assert result["last_known_good_at"] == prior_time
    assert result["cache_state"] == "SOURCE_UNAVAILABLE"
    assert result["rotation"]["option_underlying_index"] == 0

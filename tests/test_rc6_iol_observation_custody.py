"""Local fixtures for read-only market archive inventory; no live host."""
import hashlib
import json
import os

import pytest

from rc6_iol_observation_custody import HISTORICAL_PAYLOAD_MODE, inspect_namespace
from rc6_iol_observation_paths import FILES, LEGACY_ENV, LEGACY_FILES, ROOT_ENV, CACHE_ENV

SHA = "a" * 40


def payload(index, *, historical=True):
    body = {"schema_version": (3, 3, 2, 1)[index]}
    if index == 1:
        return {**body, "transport": "IOL_REST", "seen": []}
    body.update(source="IOL_REST", mode=HISTORICAL_PAYLOAD_MODE if historical else "OBSERVE_ONLY")
    if index in (0, 2):
        body.update(real_money_authorized=False, live_decision_authority=False,
                    decision_effect="OBSERVE_ONLY")
    key, value = (("symbols", []), None, ("completed", {}), ("entries", {}))[index]
    return {**body, key: value}


def put(root, index, *, current=False, data=None):
    path = root / (FILES if current else LEGACY_FILES)[index]
    raw = json.dumps(data if data is not None else payload(index)).encode() + b"\n"
    path.write_bytes(raw)
    return path, raw


def inventory(root, **kw):
    return inspect_namespace(root, environment=kw.pop("environment", {}), generation=SHA, **kw)


def test_absent_is_typed_and_read_only(tmp_path):
    result = inventory(tmp_path)
    assert [x["relationship"] for x in result["files"]] == ["ABSENT"] * 4
    assert result["phase"] == "READ_ONLY" and result["writes"] == 0
    assert result["drain_verified"] is result["archive_verified"] is False
    assert result["authority"] == "NONE"
    assert not list(tmp_path.iterdir())


def test_exact_historical_files_have_hash_owner_inode_and_typed_archive_requirement(tmp_path):
    files = [put(tmp_path, index) for index in range(4)]
    before = [path.stat() for path, _ in files]
    result = inventory(tmp_path)
    for row, (path, raw), original in zip(result["files"], files, before):
        receipt = row["previous"]
        assert row["relationship"] == "ARCHIVE_REQUIRED"
        assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
        assert receipt["inode"] == original.st_ino
        assert receipt["owner_uid"] == original.st_uid
        assert receipt["mtime_ns"] == original.st_mtime_ns
        assert receipt["size"] == len(raw)
        assert path.read_bytes() == raw and path.stat().st_mtime_ns == original.st_mtime_ns
    assert len(list(tmp_path.iterdir())) == 4


def test_duplicate_identical_requires_archive_and_divergent_is_blocked(tmp_path):
    original, raw = put(tmp_path, 0)
    duplicate, _ = put(tmp_path, 0, current=True)
    assert inventory(tmp_path)["files"][0]["relationship"] == "IDENTICAL_DUPLICATE"
    duplicate.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="DIVERGENT_DUPLICATE"):
        inventory(tmp_path)
    assert original.read_bytes() == raw


def test_current_only_valid_and_no_legacy_mode_relabel(tmp_path):
    path, _ = put(tmp_path, 0, current=True, data=payload(0, historical=False))
    assert inventory(tmp_path)["files"][0]["relationship"] == "CURRENT_ONLY"
    path.write_bytes(json.dumps(payload(0)).encode())
    with pytest.raises(ValueError, match="SOURCE_MODE_INVALID"):
        inventory(tmp_path)


def test_unknown_schema_size_authority_and_duplicate_json_rejected(tmp_path):
    path, raw = put(tmp_path, 0)
    with pytest.raises(ValueError, match="SIZE_INVALID"):
        inventory(tmp_path, maximum_bytes=2)
    for data, reason in (
        (dict(payload(0), schema_version=991), "SCHEMA_INVALID"),
        (dict(payload(0), real_money_authorized=True), "AUTHORITY_INVALID"),
    ):
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError, match=reason):
            inventory(tmp_path)
    path.write_bytes(raw.replace(b'{"schema_version": 3', b'{"schema_version": 3, "schema_version": 3'))
    with pytest.raises(ValueError, match="DUPLICATE_JSON_KEY"):
        inventory(tmp_path)


def test_links_blocked_before_read(tmp_path):
    source, raw = put(tmp_path, 0)
    alternate = tmp_path / FILES[0]
    alternate.symlink_to(source)
    with pytest.raises(ValueError, match="UNSAFE_FILE"):
        inventory(tmp_path)
    alternate.unlink()
    os.link(source, alternate)
    with pytest.raises(ValueError, match="UNSAFE_FILE"):
        inventory(tmp_path)
    assert source.read_bytes() == raw


def test_installed_root_cache_conflicts_block_even_if_files_absent(tmp_path):
    old_root = next(name for name in LEGACY_ENV if name.endswith("_ROOT"))
    old_cache = next(name for name in LEGACY_ENV if name.endswith("_CACHE_PATH"))
    with pytest.raises(ValueError, match="ROOT_CONFLICT"):
        inventory(tmp_path, environment={old_root: str(tmp_path), ROOT_ENV: str(tmp_path / "another")})
    with pytest.raises(ValueError, match="CACHE_CONFLICT"):
        inventory(tmp_path, environment={old_cache: str(tmp_path / LEGACY_FILES[0]),
                                         CACHE_ENV: str(tmp_path / "unknown.json")})
    assert inventory(tmp_path, environment={
        old_root: str(tmp_path), ROOT_ENV: str(tmp_path),
        old_cache: str(tmp_path / LEGACY_FILES[0]), CACHE_ENV: str(tmp_path / FILES[0]),
    })["environment"]["legacy_present"] == sorted([old_root, old_cache])

"""Read-only inventory for the one-way observation namespace transition.

This module does not move or remove a file, acquire deploy ownership, contact
the provider, or claim that the installed collector has drained. Its receipt
must be revalidated under the actual deploy mutex and source-cycle lock before
any future physical archival. No live code relies on this receipt for authority.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from rc6_iol_observation_paths import (
    FILES, LEGACY_ENV, LEGACY_FILES, ROOT_ENV, CACHE_ENV, observation_root,
)

SCHEMA = "rc6.iol.observation-namespace-inventory.v1"
MAX_BYTES = 128 * 1024**2
SCHEMAS = ({3}, {2, 3}, {2}, {1})
HISTORICAL_PAYLOAD_MODE = "SHADOW"


def _require(predicate, reason):
    if not predicate:
        raise ValueError(reason)


def _config(root, environment):
    """Validate exact installed coordinates without recording env values."""
    for old in LEGACY_ENV:
        suffix = old.rsplit("_", 1)[-1]
        # CACHE_PATH has two components; derive its corresponding new key
        # from the full old prefix rather than from a partial suffix.
        new = next((key for key in (ROOT_ENV, CACHE_ENV, "POROTA_IOL_OBSERVATION_MODE",
                                    "POROTA_IOL_OBSERVATION_SCOPE", "POROTA_IOL_OBSERVATION_UNIVERSE")
                    if old.endswith(key.split("OBSERVATION_", 1)[1])), None)
        assert new is not None
        before, after = environment.get(old), environment.get(new)
        if new == ROOT_ENV:
            _require(all(value is None or Path(value) == root for value in (before, after)),
                     "IOL_CUSTODY_ROOT_CONFLICT")
        elif new == CACHE_ENV:
            _require(before is None or Path(before) == root / LEGACY_FILES[0],
                     "IOL_CUSTODY_CACHE_CONFLICT")
            _require(after is None or Path(after) == root / FILES[0],
                     "IOL_CUSTODY_CACHE_CONFLICT")
        else:
            _require(before is None or after is None or before == after,
                     "IOL_CUSTODY_ENV_CONFLICT")
            if suffix == "MODE":
                _require(all(value is None or value == "OBSERVE_ONLY" for value in (before, after)),
                         "IOL_CUSTODY_MODE_CONFLICT")
            if suffix == "SCOPE":
                _require(all(value is None or value in ("OPERATIONAL", "AUDIT_ALL") for value in (before, after)),
                         "IOL_CUSTODY_SCOPE_CONFLICT")
    return {"legacy_present": sorted(LEGACY_ENV.intersection(environment)),
            "current_root_configured": ROOT_ENV in environment,
            "current_cache_configured": CACHE_ENV in environment}


def _pairs_unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "IOL_CUSTODY_DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _read(path, root_stat, maximum_bytes):
    try:
        listed = path.lstat()
    except FileNotFoundError:
        return None
    _require(stat.S_ISREG(listed.st_mode) and listed.st_nlink == 1
             and listed.st_dev == root_stat.st_dev and not os.path.ismount(path),
             "IOL_CUSTODY_UNSAFE_FILE")
    _require(0 < listed.st_size <= maximum_bytes, "IOL_CUSTODY_SIZE_INVALID")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        initial = os.fstat(stream.fileno())
        raw = stream.read(maximum_bytes + 1)
        final = os.fstat(stream.fileno())
    again = path.lstat()
    def identity(item):
        return (item.st_dev, item.st_ino, item.st_mode, item.st_nlink,
                item.st_uid, item.st_gid, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
    _require(identity(listed) == identity(initial) == identity(final) == identity(again)
             and len(raw) == listed.st_size, "IOL_CUSTODY_FILE_CHANGED")
    try:
        payload = json.loads(raw, object_pairs_hook=_pairs_unique)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("IOL_CUSTODY_JSON_INVALID") from error
    _require(isinstance(payload, dict), "IOL_CUSTODY_SCHEMA_INVALID")
    return raw, payload, {
        "status": "PRESENT", "sha256": hashlib.sha256(raw).hexdigest(),
        "size": listed.st_size, "device": listed.st_dev, "inode": listed.st_ino,
        "owner_uid": listed.st_uid, "group_gid": listed.st_gid,
        "mode": stat.S_IMODE(listed.st_mode), "mtime_ns": listed.st_mtime_ns,
        "ctime_ns": listed.st_ctime_ns, "schema_version": payload.get("schema_version"),
    }


def _validate(payload, index, *, historical):
    schema = payload.get("schema_version")
    _require(type(schema) is int and schema in SCHEMAS[index], "IOL_CUSTODY_SCHEMA_INVALID")
    allowed_sources = ("IOL_REST", "IOL_MCP") if historical else ("IOL_REST",)
    if index == 1:
        _require(payload.get("transport") in allowed_sources and
                 isinstance(payload.get("seen"), list), "IOL_CUSTODY_ROTATION_INVALID")
        return
    mode = HISTORICAL_PAYLOAD_MODE if historical else "OBSERVE_ONLY"
    _require(payload.get("mode") == mode and payload.get("source") in allowed_sources,
             "IOL_CUSTODY_SOURCE_MODE_INVALID")
    if index in (0, 2):
        _require(payload.get("real_money_authorized") is False and
                 payload.get("live_decision_authority") is False and
                 payload.get("decision_effect") == "OBSERVE_ONLY", "IOL_CUSTODY_AUTHORITY_INVALID")
    shape = (("symbols", list), None, ("completed", dict), ("entries", dict))[index]
    _require(isinstance(payload.get(shape[0]), shape[1]), "IOL_CUSTODY_SCHEMA_INVALID")


def inspect_namespace(root, *, environment, generation, maximum_bytes=MAX_BYTES):
    """Read-only; reject unknown/drifting/unsafe data; exact byte hashes only."""
    _require(isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{40}", generation),
             "IOL_CUSTODY_GENERATION_INVALID")
    _require(type(maximum_bytes) is int and 0 < maximum_bytes <= MAX_BYTES,
             "IOL_CUSTODY_SIZE_BOUND_INVALID")
    root = observation_root(root, environ={})
    root_stat = root.lstat()
    config = _config(root, environment)
    rows = []
    for index, (legacy_name, current_name) in enumerate(zip(LEGACY_FILES, FILES)):
        historical = _read(root / legacy_name, root_stat, maximum_bytes)
        current = _read(root / current_name, root_stat, maximum_bytes)
        if historical:
            _validate(historical[1], index, historical=True)
        if historical and current:
            _require(historical[0] == current[0], "IOL_CUSTODY_DIVERGENT_DUPLICATE")
        elif current:
            _validate(current[1], index, historical=False)
        rows.append({
            "legacy": legacy_name,
            "previous": historical[2] if historical else {"status": "ABSENT"},
            "current": current_name,
            "destination": current[2] if current else {"status": "ABSENT"},
            "relationship": "IDENTICAL_DUPLICATE" if historical and current else
                            "ARCHIVE_REQUIRED" if historical else
                            "CURRENT_ONLY" if current else "ABSENT",
        })
    receipt = {"schema": SCHEMA, "generation": generation, "root": str(root),
               "environment": config, "files": rows,
               "phase": "READ_ONLY", "writes": 0, "drain_verified": False,
               "archive_verified": False, "authority": "NONE"}
    receipt["inventory_sha256"] = hashlib.sha256(json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    return receipt

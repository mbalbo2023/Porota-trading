"""Neutral operator-intent record and private rootless custody contract.

No deployment or PAPER engine imports. Neither validation nor reading grants
release authority; explicit operator changes retain their existing callers.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo


TZ = ZoneInfo("America/Argentina/Buenos_Aires")
RECEIPT_NAME = "paper-rearm-v1.json"
LEGACY_REARM_SCHEMA = "RC6_OPERATOR_PAPER_REARM_V1"
REARM_SCHEMA = "RC6_OPERATOR_PAPER_INTENT_V2"
REARM_STATUS = "PAPER_REARM_AUTHORIZED"
PAUSE_STATUS = "PAPER_PAUSED_BY_OPERATOR"
SHA = re.compile(r"[0-9a-f]{40}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
# Legacy V1 expiration was a *historical issuance format*, never a reason to
# revoke a verified owner's consent automatically. New V2 records have no TTL.
LEGACY_ISSUANCE_MAX_AGE = timedelta(days=30)
MAX_JSON_BYTES = 16 * 1024

_ACTIVE_KEYS = frozenset({
    "schema", "status", "candidate_sha", "candidate_tree_sha", "image_id",
    "deploy_run_id", "deploy_run_attempt", "runtime_validation_run_id",
    "operator_comment_id", "operator_github_login", "rearm_run_id",
    "issued_at_ar", "paper_mode", "real_orders_sent", "real_order_routes",
    "ppi_watch_untouched",
})
_PAUSED_KEYS = frozenset({
    "schema", "status", "candidate_sha", "candidate_tree_sha",
    "operator_comment_id", "operator_github_login", "rearm_run_id",
    "issued_at_ar",
})


def _distinct_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("OPERATOR_REARM_DUPLICATE_KEY")
        result[key] = value
    return result


def _strict_object(raw):
    def reject_constant(_):
        raise ValueError("OPERATOR_REARM_NONFINITE")

    value = json.loads(raw, object_pairs_hook=_distinct_pairs,
                       parse_constant=reject_constant)
    if type(value) is not dict:
        raise ValueError("OPERATOR_REARM_NOT_OBJECT")
    return value


def _timestamp(value):
    if type(value) is not str or len(value) > 40:
        raise ValueError("OPERATOR_REARM_TIMESTAMP_INVALID")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None or moment.utcoffset() != moment.astimezone(TZ).utcoffset():
        raise ValueError("OPERATOR_REARM_TIMESTAMP_NOT_ART")
    return moment.astimezone(TZ)


def _validated_intent(receipt, at):
    """Validate provenance, including V1's original issuance, without a TTL.

    V1 is a previously Actions-authorized, root-owned owner receipt. Its
    expires_at_ar remains immutable legacy evidence, not a command to revoke
    the operator. Only a new, explicit PAUSE can revoke an ACTIVE intent.
    """
    schema = receipt.get("schema")
    status = receipt.get("status")
    if (receipt.get("operator_github_login") != "mbalbo2023"
            or type(receipt.get("operator_comment_id")) is not int
            or receipt["operator_comment_id"] < 1
            or type(receipt.get("rearm_run_id")) is not int
            or receipt["rearm_run_id"] < 1
            or not isinstance(receipt.get("candidate_sha"), str)
            or not SHA.fullmatch(receipt["candidate_sha"])
            or not isinstance(receipt.get("candidate_tree_sha"), str)
            or not SHA.fullmatch(receipt["candidate_tree_sha"])):
        raise ValueError("OPERATOR_INTENT_PROVENANCE_INVALID")
    issued = _timestamp(receipt.get("issued_at_ar"))
    if issued > at:
        raise ValueError("OPERATOR_INTENT_FUTURE_ISSUANCE")
    if schema == REARM_SCHEMA and status == PAUSE_STATUS:
        if set(receipt) != _PAUSED_KEYS:
            raise ValueError("OPERATOR_PAUSE_RECORD_INVALID")
        return status
    if (status != REARM_STATUS
            or schema not in {REARM_SCHEMA, LEGACY_REARM_SCHEMA}
            or set(receipt) != (_ACTIVE_KEYS | {"expires_at_ar"}
                                    if schema == LEGACY_REARM_SCHEMA else _ACTIVE_KEYS)
            or not isinstance(receipt.get("image_id"), str)
            or not IMAGE_ID.fullmatch(receipt["image_id"])
            or receipt.get("paper_mode") != "PRODUCTION_PAPER"
            or type(receipt.get("real_orders_sent")) is not int
            or receipt["real_orders_sent"] != 0
            or receipt.get("real_order_routes") != "NOT_CALLED"
            or receipt.get("ppi_watch_untouched") is not True
            or any(type(receipt.get(k)) is not int or receipt[k] < 1
                   for k in ("deploy_run_id", "deploy_run_attempt",
                             "runtime_validation_run_id"))):
        raise ValueError("OPERATOR_INTENT_ACTIVE_RECORD_INVALID")
    if schema == LEGACY_REARM_SCHEMA:
        expiry = _timestamp(receipt.get("expires_at_ar"))
        if not timedelta(seconds=1) <= expiry - issued <= LEGACY_ISSUANCE_MAX_AGE:
            raise ValueError("OPERATOR_INTENT_LEGACY_ISSUANCE_INVALID")
    return status


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def directory(home):
    return Path(home) / '.config/porota-rc6/operator'


def private_directory(path, *, create=True):
    path = Path(path).absolute()
    require('..' not in path.parts and
            not any(p.is_symlink() for p in (path, *path.parents)), 'INTENT_PATH_ALIAS')
    operator = path.parent if path.name == 'history' else path
    home = operator.parents[2]
    require(operator == home / '.config/porota-rc6/operator', 'INTENT_CANONICAL_PATH_REQUIRED')
    components = ('.config', 'porota-rc6', 'operator')
    if path != operator:
        components += ('history',)

    # Match the host reader's custody contract before making any directory.
    # Pin each parent while opening/creating its child; never follow aliases.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(home, flags)
    try:
        home_meta = os.fstat(fd)
        require(stat.S_ISDIR(home_meta.st_mode) and home_meta.st_uid == os.getuid()
                and not home_meta.st_mode & 0o022, 'INTENT_PARENT_UNTRUSTED')
        for index, child in enumerate(components):
            if create:
                try:
                    os.mkdir(child, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            next_fd = os.open(child, flags, dir_fd=fd)
            try:
                meta = os.fstat(next_fd)
                final = index >= 2
                require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and
                        (stat.S_IMODE(meta.st_mode) == 0o700 if final else
                         not meta.st_mode & 0o022),
                        'INTENT_DIRECTORY_UNSAFE' if final else 'INTENT_PARENT_UNTRUSTED')
            except BaseException:
                os.close(next_fd)
                raise
            os.close(fd)
            fd = next_fd
    finally:
        os.close(fd)
    return path


def private_read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid()
                and meta.st_nlink == 1 and stat.S_IMODE(meta.st_mode) == 0o600
                and 0 < meta.st_size <= MAX_JSON_BYTES, 'INTENT_FILE_UNSAFE')
        raw = os.read(fd, MAX_JSON_BYTES + 1)
        require(len(raw) == meta.st_size, 'INTENT_FILE_CHANGED')
        return raw
    finally:
        os.close(fd)


def pause_summary(receipt, raw, now):
    """Return only an exact validated owner PAUSE projection (no authority)."""
    if _validated_intent(receipt, now.astimezone(TZ)) != PAUSE_STATUS:
        return None
    return {
        "status": PAUSE_STATUS,
        "receipt_sha256": hashlib.sha256(raw).hexdigest(),
        "operator_comment_id": receipt["operator_comment_id"],
        "rearm_run_id": receipt["rearm_run_id"],
        "issued_at_ar": receipt["issued_at_ar"],
        "candidate_sha": receipt["candidate_sha"],
        "candidate_tree_sha": receipt["candidate_tree_sha"],
    }


def trusted_rootless_pause(*, home, directory, now):
    """Read the caller-verified canonical SSH account's V2 PAUSE, fail-closed.

    The caller independently verifies account identity. Custody and schema
    checks are the same ones used by the existing operator writer/reader.
    No directories are created and no release or order authority is granted.
    """
    if not isinstance(now, datetime) or now.tzinfo is None:
        return None
    try:
        expected = Path(home) / '.config/porota-rc6/operator'
        require(Path(directory) == expected, 'OPERATOR_ROOTLESS_CANONICAL_PATH_REQUIRED')
        target = private_directory(expected, create=False) / RECEIPT_NAME
        raw = private_read(target)
        return pause_summary(_strict_object(raw), raw, now)
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None

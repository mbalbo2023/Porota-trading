"""Read only the release-bound, PAPER-owned operational selection receipt.

No experimental reader, file, writer, fallback or provider route is used here.
The receipt grants observation priority only, never authority to enter.
"""
import gzip
import json
import os
from pathlib import Path
import re
import stat
import zlib

from co_market_sessions_hf6 import byma_paper_spot_open, TZ
from rc6_dynamic_universe.common import digest, stamp

DIRECTORY = "paper-operational-selection"
FILENAME = "operational-selection.json.gz"
SCHEMA = "rc6.paper-operational-selection.v1"
REPORT_SCHEMA = "rc6.paper-operational-selection.report.v1"
PUBLISHER = "PAPER_OPERATIONAL_SELECTOR"
STATE = "PAPER_OPERATIONAL_SELECTION"
from rc6_paper_selection_contract import CAPACITY_READY as CAPACITY_STATUS
_MAX_BYTES = 4 * 1024**2
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")


def _reject_duplicate_fields(items):
    value = {}
    for name, item in items:
        if name in value:
            raise ValueError("PAPER_SELECTION_DUPLICATE_FIELD")
        value[name] = item
    return value


def _read(root):
    # Open fixed basename relative to the opened private directory. Refuse
    # symlink/hardlink replacement or non-regular files without opening a
    # blocking FIFO. Bounds cover both compressed and expanded bytes.
    root = Path(root).absolute()
    if root.name != DIRECTORY or any(parent.is_symlink() for parent in root.parents):
        raise ValueError("PAPER_SELECTION_DIRECTORY_INVALID")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not 0 < info.st_size <= _MAX_BYTES):
                raise ValueError("PAPER_SELECTION_FILE_INVALID")
            with gzip.GzipFile(fileobj=stream, mode="rb") as compressed:
                data = compressed.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise ValueError("PAPER_SELECTION_FILE_INVALID")
            envelope = json.loads(data, object_pairs_hook=_reject_duplicate_fields)
        if (not isinstance(envelope, dict) or set(envelope) != {"digest", "payload"}
                or not isinstance(envelope["payload"], dict)
                or envelope["digest"] != digest(envelope["payload"])):
            raise ValueError("PAPER_SELECTION_DIGEST_MISMATCH")
        return envelope["payload"]
    finally:
        os.close(directory)


def _retention(receipt, cut):
    if receipt == {"status": "RETENTION_UNAVAILABLE"}:
        return receipt
    if (not isinstance(receipt, dict) or receipt.get("as_of") != cut
            or not re.fullmatch(r"live-receipts-[0-6]", str(receipt.get("directory")))
            or not re.fullmatch(r"quarter-(?:[0-8][0-9]|9[0-5])\.json\.gz", str(receipt.get("file")))
            or not _SHA64.fullmatch(str(receipt.get("sha256")))):
        raise ValueError("PAPER_SELECTION_RETENTION_INVALID")
    return {key: receipt[key] for key in ("directory", "file", "sha256", "as_of")}


def paper_selection_source_identity(database, connection):
    """Bind selection to the actual verified PAPER dataset in the caller's read snapshot."""
    from rc6_workspace_identity_contract import checked_path, identity_from_connection
    path = checked_path(database)
    dataset = identity_from_connection(connection)["dataset_id"]
    state = connection.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    if state is None or tuple(state) != ("PRODUCTION_PAPER", 0):
        raise ValueError("PAPER_SELECTION_RUNTIME_UNVERIFIED")
    info = path.stat()
    return digest({"dataset": dataset, "path": str(path), "inode": info.st_ino, "device": info.st_dev})


def report_authority(report):
    """Structural source authority; never validate a market signal or entry."""
    return (isinstance(report, dict) and report.get("schema") == REPORT_SCHEMA
            and report.get("mode") == "PRODUCTION_PAPER"
            and isinstance(report.get("source_identity"), str)
            and _SHA64.fullmatch(report["source_identity"]) is not None
            and report.get("selection_authority") == "OBSERVATION_PRIORITY_ONLY"
            and report.get("entry_authority") is False
            and report.get("source_database_effect") == "READ_ONLY"
            and report.get("factual_execution") == "NOT_CALLED"
            and report.get("real_routes") == "NOT_CALLED"
            and type(report.get("real_orders_sent")) is int and report["real_orders_sent"] == 0
            and type(report.get("provider_requests")) is int and report["provider_requests"] == 0
            and report.get("production_limits_modified") is False)


def read_paper_operational_selection(root, *, as_of, expected_source_identity=None, include_schedule=False):
    """Verify immutable source coordinates, schema, safety and same-day clock."""
    def unavailable(reason, **context):
        return {"state": "NO_VERIFICADO", "reason": reason, "report": {}, **context}

    try:
        payload = _read(root)
        now = stamp(as_of)
        release, tree = os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
        if (not _SHA40.fullmatch(release) or not _SHA40.fullmatch(tree)
                or payload.get("source_sha") != release or payload.get("source_tree") != tree):
            return unavailable("PAPER_SELECTION_RELEASE_MISMATCH")
        if payload.get("schema") != SCHEMA or payload.get("publisher") != PUBLISHER:
            return unavailable("PAPER_SELECTION_SOURCE_MISMATCH")
        if payload.get("status") == "FAIL_CLOSED":
            cut = stamp(payload["as_of"])
            if cut > now:
                return unavailable("PAPER_SELECTION_FUTURE_CLOCK")
            return unavailable("PAPER_SELECTION_ATTEMPT_FAILED", state="FAIL_CLOSED",
                               last_attempt_at=payload["as_of"])
        if set(payload) != {"schema", "publisher", "source_sha", "source_tree", "report", "sha256",
                            "retained_receipt"}:
            return unavailable("PAPER_SELECTION_ENVELOPE_INVALID")
        report = payload["report"]
        if payload["sha256"] != digest(report):
            return unavailable("PAPER_SELECTION_DIGEST_MISMATCH")
        if not report_authority(report):
            return unavailable("PAPER_SELECTION_SAFETY_UNVERIFIED")
        if expected_source_identity is not None and report["source_identity"] != expected_source_identity:
            return unavailable("PAPER_SELECTION_DATASET_MISMATCH")
        cut = stamp(report["as_of"])
        if cut > now:
            return unavailable("PAPER_SELECTION_FUTURE_CLOCK")
        observed = {"last_attempt_at": report["as_of"], "last_success_at": report["as_of"]}
        if report.get("status") != "PAPER_SELECTION_OBSERVED":
            return unavailable("PAPER_SELECTION_PLAN_UNAVAILABLE", last_attempt_at=report["as_of"])
        if (report.get("phase") != "OPEN" or not byma_paper_spot_open(now)
                or not byma_paper_spot_open(cut)
                or report.get("session") != cut.astimezone(TZ).date().isoformat()):
            return unavailable("PAPER_SELECTION_PHASE_NOT_OPEN", **observed)
        if (now - cut).total_seconds() > 120 or cut.astimezone(TZ).date() != now.astimezone(TZ).date():
            return unavailable("PAPER_SELECTION_STALE", **observed)
        receipt = _retention(payload["retained_receipt"], report["as_of"])
        result = {"state": STATE, "reason": "PAPER_OPERATIONAL_SELECTION_VERIFIED",
                "report": report, **observed, "pointer": {"generation_id": payload["sha256"]},
                "retained_receipt": receipt,
                "manifest": {"configuration_fingerprint": report.get("runtime_configuration")}}
        if include_schedule:
            from rc6_paper_selector_schedule import selection_attempt
            result["schedule"] = selection_attempt(root,report)
        return result
    except FileNotFoundError:
        return unavailable("PAPER_SELECTION_NOT_PUBLISHED")
    except ValueError as exc:
        reason = str(exc)
        return unavailable(reason if re.fullmatch(r"PAPER_SELECTION_[A-Z_]+", reason)
                           else "PAPER_SELECTION_UNVERIFIED")
    except (EOFError, OSError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, zlib.error):
        return unavailable("PAPER_SELECTION_UNVERIFIED")

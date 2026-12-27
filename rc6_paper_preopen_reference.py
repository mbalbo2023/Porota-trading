"""Read native IOL close evidence as a symbol-only discovery hint.

The EOD producer attests a symbol, family, venue and currency. It cannot
attest a settlement, an order-book unit or the volume of an individual
variant. Do not pass this output to the per-variant activity calculator.
"""
from collections import Counter, defaultdict
import re
from time import monotonic

from rc6_workspace_identity_contract import checked_path
import rc6_iol_daily_eod as eod
from rc6_dynamic_universe.common import digest, identity, stamp
from rc6_dynamic_universe.tradeability import EQUITY_FAMILIES


# Never walk the archive. Limit dereferences of the producer's rotating index,
# as well as their combined bytes, independently of the single main receipt.
MAX_RECORDS = 128
_INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError,
            RecursionError, ArithmeticError)


def _receipt(database, session, cutoff, source_identity):
    path = eod.receipt_path(database)
    if any(directory.is_symlink() for directory in path.parents):
        raise ValueError("EOD_ALIAS")
    payload = eod._read(path)
    dataset = payload["paper_dataset_id"]
    info = database.stat()
    # Use the same native metadata contract; no second DB connection or ledger scan.
    if (not isinstance(dataset, str) or not dataset or source_identity != digest({
            "dataset": dataset, "path": str(database), "inode": info.st_ino, "device": info.st_dev})):
        raise ValueError("EOD_DATASET_MISMATCH")
    receipt_digest = payload.pop("receipt_sha256")
    if (eod.digest(payload) != receipt_digest or payload["schema"] != eod.SCHEMA
            or payload["source"] != "IOL_REST" or payload["scope"] != eod.SCOPE
            or payload["query_policy"] != eod.EOD_QUERY_POLICY
            or not re.fullmatch(r"[0-9a-f]{40}", payload["source_sha"])
            or payload["settlement"] != "UNREPORTED" or payload["density_authority"] is not False
            or payload["paper_entry_authority"] is not False or payload["all_families_approved"] is not False
            or not isinstance(payload["targets"], dict) or len(payload["targets"]) > eod.MAX_KEYS
            or payload["source_cohort_sha256"] != eod.digest(payload["targets"])
            or not isinstance(payload["entries"], dict) or not isinstance(payload["catalog_progress"], dict)):
        raise ValueError("EOD_RECEIPT_UNVERIFIED")
    known = stamp(payload["known_at"])
    if (known > cutoff or payload["session"] != session
            or eod.latest_complete_session(known).isoformat() != session
            or eod.latest_complete_session(cutoff).isoformat() != session):
        raise ValueError("EOD_SESSION_MISMATCH")
    return payload, receipt_digest, known, path.parent / "iol_daily_eod_records"


def _reference(capture, checksum, target, session, known):
    if (not eod._valid_capture(capture, target, session, known)
            or eod.digest(capture) != checksum or not capture["bar"]
            or eod._amount(capture["bar"]["volume"]) <= 0):
        return None
    return {"session": session, "provider_at": capture["bar"]["provider_bar_at"],
            "known_at": capture["known_at"], "capture_sha256": checksum,
            "scope": "SYMBOL_ONLY", "settlement": "UNREPORTED", "entry_authority": False}


def read_references(database, *, catalog, session, knowledge_cutoff, source_identity):
    """Return hints indexed by the first four identity fields and a compact audit."""
    started = monotonic()
    hints, rejected = {}, Counter()
    info = {"state": "NO_VERIFICADO", "entry_authority": False, "rejected": rejected,
            "archive_reads": 0, "archive_bytes": 0, "provider_requests": 0}
    try:
        payload, receipt, known, directory = _receipt(
            checked_path(database), session, stamp(knowledge_cutoff), source_identity)
        info.update(session=session, receipt_sha256=receipt, known_at=known.isoformat())
        targets = payload["targets"]
        extension = payload["catalog_extension"]
        progress = (payload["catalog_progress"] if extension.get("state") == "OBSERVED"
                    and extension.get("sessions", {}).get("BCBA") == session else {})
        groups = defaultdict(set)
        for row in catalog:
            if row.get("market") == "BYMA" and row.get("status", "AVAILABLE") == "AVAILABLE":
                label = row["ticker"] + "|BCBA"
                if label in targets or label in progress:
                    groups[label].add(identity(row))
        for label, keys in sorted(groups.items()):
            if len({key[:4] for key in keys}) != 1:
                rejected["AMBIGUOUS_SYMBOL"] += 1
                continue
            contracts = sorted(keys)
            symbol, family = contracts[0][:2]
            if family not in EQUITY_FAMILIES:
                continue
            target = {"symbol": symbol, "market": "BCBA", "keys": contracts}
            try:
                if label in targets:
                    # Never fall back to an older rotation if this batch failed.
                    expected = targets[label]
                    entry = payload["entries"].get(label, {})
                    if entry.get("state") != "NATIVE_BAR_OBSERVED":
                        continue
                    capture, checksum = entry["capture"], entry["capture_sha256"]
                    if (expected["symbol"] != symbol or expected["market"] != "BCBA"
                            or not expected["keys"] or any(tuple(key) not in keys for key in expected["keys"])
                            or not stamp(capture["known_at"]) <= stamp(entry["last_query_at"]) <= known):
                        raise ValueError("EOD_TARGET_MISMATCH")
                else:
                    pointer = progress[label]
                    if pointer[1] != "OK":
                        continue
                    # Catalog.checkpoint binds a rotated pointer to the exact
                    # session and the original unambiguous set of contracts.
                    scope = [session, contracts]
                    if family == "ETFS":
                        scope.append("BYMA_ETF_T1_CLOSE_V2")
                    fingerprint, _, checksum = pointer
                    if (fingerprint != eod.digest(scope) or not eod.HASH.fullmatch(checksum)
                            or directory.is_symlink()):
                        raise ValueError("EOD_POINTER_MISMATCH")
                    if info["archive_reads"] >= MAX_RECORDS:
                        rejected["RECORD_LIMIT"] += 1
                        continue
                    info["archive_reads"] += 1
                    path = directory / (checksum + ".json")
                    size = path.lstat().st_size
                    if info["archive_bytes"] + size > eod.FILE_LIMIT:
                        rejected["BYTE_LIMIT"] += 1
                        continue
                    info["archive_bytes"] += size
                    capture = eod._read(path)
                hint = _reference(capture, checksum, target, session, known)
                if hint is None:
                    rejected["UNVERIFIED_OR_INACTIVE"] += 1
                else:
                    hints[contracts[0][:4]] = hint
            except _INVALID:
                rejected["INVALID_RECORD"] += 1
        info["state"] = "OBSERVED" if hints else "NO_MATCH"
    except FileNotFoundError:
        info["state"] = "ABSENT"
    except _INVALID:
        hints.clear()
        rejected["INVALID_RECEIPT_OR_SCOPE"] += 1
    info.update(symbols=len(hints), rejected=dict(rejected),
                elapsed_ms=round((monotonic() - started) * 1000, 3))
    return hints, info

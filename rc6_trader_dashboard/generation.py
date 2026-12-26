"""Adapter to the read-only committed generation reader owned by #466.

There is deliberately no fallback reader for latest/checkpoint/status and no
copy of the engine's persistence implementation in this workstream.
"""
from importlib import import_module
from datetime import datetime, timezone
import os
import hashlib
import json
from pathlib import Path

AWAITING = "NO_VERIFICADO_AWAITING_RECONCILIATION"
PAYLOAD_LIMIT = 4 * 1024 * 1024


def read_shadow(root: Path, reader=None, *, historical=False, as_of=None):
    missing = {"state": AWAITING, "reason": "CANONICAL_GENERATION_READER_NOT_AVAILABLE", "report": {}}
    if reader is None:
        # The canonical no-session liveness receipt is not a generation.
        # Preserve retrospective access, and never read old CURRENT as live
        # merely because the SHADOW process is correctly parked.
        if not historical and os.getenv("POROTA_BUILD_SHA") and os.getenv("POROTA_CANDIDATE_TREE_SHA"):
            from rc6_shadow_runtime.daily_work import read_parked, parked_expected, read_prior_safety
            from rc6_shadow_runtime.learning_clock import workload_reason
            at = as_of or datetime.now(timezone.utc)
            try:
                if parked_expected(root, at) is not None:
                    parked = read_parked(root, os.environ["POROTA_BUILD_SHA"],
                                         os.environ["POROTA_CANDIDATE_TREE_SHA"], at)
                    return {"state": "SHADOW_PARKED_NOT_DUE", "reason": parked["reason"],
                            "report": {}, "parked": parked, "prior_safety": read_prior_safety(root, at)}
                if workload_reason(at) in {"POSTCLOSE_WINDOW_MISSED", "UNAUDITED_CALENDAR"}:
                    return {"state": "NO_VERIFICADO", "reason": workload_reason(at), "report": {}}
            except (OSError, ValueError, TypeError, KeyError):
                return {"state": "NO_VERIFICADO", "reason": "SHADOW_PARKED_RECEIPT_UNVERIFIED", "report": {}}
        try:
            reader = import_module("rc6_shadow_runtime.persistence").read_committed_generation
        except (ImportError, AttributeError):
            return missing
    try:
        cut = reader(root, payload_limit=PAYLOAD_LIMIT,**({'require_current_status':False} if historical else {}))
        pointer, manifest = cut["pointer"], cut["manifest"]
        ident = pointer["generation_id"]
        encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str,
                             allow_nan=False).encode()
        if (not ident or manifest["generation_id"] != ident
                or pointer["sequence"] != manifest["sequence"]
                or hashlib.sha256(encoded).hexdigest() != pointer["manifest_sha256"]):
            raise ValueError("GENERATION_ENVELOPE_MISMATCH")
        watermark, fingerprint = manifest["source_watermark"], manifest["configuration_fingerprint"]
        for role in ("report", "status", *(("checkpoint",) if "checkpoint" in cut else ())):
            member = cut[role]
            if (member["generation_id"] != ident or member["source_watermark"] != watermark
                    or member["configuration_fingerprint"] != fingerprint
                    or member["as_of"] != watermark["as_of"]):
                raise ValueError("GENERATION_MEMBER_MISMATCH")
            payload_bytes = json.dumps(member, sort_keys=True, separators=(",", ":"), default=str,
                                       allow_nan=False).encode()
            if hashlib.sha256(payload_bytes).hexdigest() != manifest["files"][role]["payload_digest"]:
                raise ValueError("GENERATION_MEMBER_DIGEST_MISMATCH")
        report = cut["report"]
        if type(report.get("real_orders_sent")) is not int or report["real_orders_sent"] != 0 or report.get("real_routes") != "NOT_CALLED":
            raise ValueError("GENERATION_SAFETY_UNVERIFIED")
        return {"state": "HISTORICAL_COHERENT_SHADOW" if historical else "COMMITTED_COHERENT_SHADOW",
                "reason": "HISTORICAL_EVIDENCE_NOT_LIVE" if historical else "", "report": report,
                "pointer": pointer, "manifest": manifest, "status": cut["status"]}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        if isinstance(exc, ValueError) and str(exc) == "COMMITTED_GENERATION_MISSING":
            return {"state": AWAITING, "reason": "COMMITTED_GENERATION_NOT_PUBLISHED", "report": {}}
        if isinstance(exc, ValueError) and str(exc) == "GENERATION_IDLE_MARKET_CLOSED":
            return {"state": "SHADOW_IDLE_MARKET_CLOSED",
                    "reason": "LAST_GENERATION_HISTORICAL_NOT_LIVE", "report": {},
                    "idle": getattr(exc, "heartbeat", {})}
        # Never surface an arbitrary provider/path/exception message.
        return {"state": "NO_VERIFICADO", "reason": "COMMITTED_GENERATION_REJECTED",
                "error_class": type(exc).__name__, "report": {}}

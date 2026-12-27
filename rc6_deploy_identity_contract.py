"""Factual deployed-release binding; independent of retired milestone audit."""
import json
from pathlib import Path
import re

from rc6_scheduler_snapshot import instant


IDENTITY = {
    "candidate_sha": r"[0-9a-f]{40}",
    "candidate_tree_sha": r"[0-9a-f]{40}",
    "deployment_sha": r"[0-9a-f]{40}",
    "image_id": r"sha256:[0-9a-f]{64}",
    "download_receipt_sha256": r"[0-9a-f]{64}",
}
DEPLOY_REF = "deploy/CURRENT_STATE_V2.json"


def read_object(path, max_bytes=256 * 1024):
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(max_bytes + 1)
        if len(raw) <= max_bytes:
            value = json.loads(raw)
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, TypeError, RecursionError):
        pass
    return {}


def bind_deploy(data, *, build, tree, now):
    marker = read_object(data / DEPLOY_REF)
    recorded = instant(marker.get("recorded_at"))
    if (marker.get("validation_status") != "VALIDATED_RUNTIME"
            or marker.get("deployment_backend") != "ROOTLESS_SPLIT"
            or marker.get("candidate_sha") != build or marker.get("candidate_tree_sha") != tree
            or recorded is None or recorded > now
            or any(not re.fullmatch(pattern, str(marker.get(key) or ""))
                   for key, pattern in IDENTITY.items())):
        return {}
    return marker

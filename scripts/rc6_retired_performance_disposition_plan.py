"""Synthetic, pure custody projection only. No file I/O, lock, remote, delete or CLI.
Inputs are PRIVATE reviewed inventory rows and already-produced classifier proof.
This function is not a trust boundary: a missing physical binding always remains
NO_VERIFICADO, even for a valid projected successor.
"""
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re

from scripts.rc6_retired_runtime_custody import _ARTIFACT_NAMES, MAX_BYTES, MAX_ENTRIES

BASE = "paper_v17/observer_v17.db.performance.sqlite"
RETIRED_ARTIFACT_PREFIX = "paper_v17/artifacts/observer_v17.db/"
MAX_SEGMENTS = 128
HEX = re.compile("[0-9a-f]{64}\\Z")
SEGMENT = re.compile(re.escape(BASE) + r"\.segment\.[0-9]{6,}\.sqlite\Z")
SIDECARS = ("-wal", "-shm", "-journal")


def need(ok, code):
    if not ok:
        raise ValueError(code)


def parts(name):
    need(type(name) is str and 0 < len(name) <= 4096 and not name.startswith("/"), "INVENTORY_PATH")
    p = PurePosixPath(name)
    need(p.as_posix() == name and all(x not in (".", "..") for x in p.parts), "INVENTORY_PATH")
    valid = (name.startswith(BASE) or
            name.startswith(RETIRED_ARTIFACT_PREFIX) and name.removeprefix(RETIRED_ARTIFACT_PREFIX).split("/")[0] in _ARTIFACT_NAMES)
    need(valid, "INVENTORY_SCOPE")
    return p.parts


def exact_inventory(rows):
    """Reproduce existing v3 canonical digest for *complete* supplied tuples."""
    need(type(rows) in (list, tuple) and len(rows) <= MAX_ENTRIES, "INVENTORY_BOUND")
    paths = {}
    nbytes = files = 0
    for row in rows:
        need(type(row) in (list, tuple) and len(row) in (2, 4), "INVENTORY_ROW")
        kind, name = row[:2]
        p = parts(name)
        need(p not in paths, "INVENTORY_DUPLICATE")
        need((kind == "DIR" and len(row) == 2) or
             (kind == "FILE" and len(row) == 4 and type(row[2]) is int and row[2] >= 0
              and type(row[3]) is str and HEX.fullmatch(row[3]) is not None), "INVENTORY_ROW")
        if kind == "FILE":
            nbytes += row[2]
            files += 1
            need(nbytes <= MAX_BYTES, "INVENTORY_BOUND")
        paths[p] = tuple(row)
    # Existing inventory visits roots lexicographically, then each directory
    # depth-first in sorted child order. Every nested in-scope ancestor must
    # exist as a directory row; noninventory common parents are not rows.
    for p in paths:
        root_len = 2 if p[1].startswith("observer_v17.db.performance.sqlite") else 4
        need(len(p) >= root_len and all(paths.get(p[:n], (None,))[0] == "DIR"
                   for n in range(root_len,len(p))), "INVENTORY_ANCESTOR")
    ordered = [paths[p] for p in sorted(paths)]
    need([tuple(r) for r in rows] == ordered, "INVENTORY_ORDER")
    aggregate = sha256()
    for row in ordered:
        aggregate.update(json.dumps(row,separators=(",",":")).encode("ascii")+b"\n")
    return {"schema":"rc6.retired-history.v3","files":files,"entries":len(ordered),
            "bytes":nbytes,"cold2_archive_policy":"DECOMMISSIONED_OUT_OF_SCOPE",
            "inventory_sha256":aggregate.hexdigest()}


def project(prior, rows, *, members, manifest_raw, classifier_results):
    """Project one complete manifest group; never provide executable deletions.

    Require all segment content duplicate only; sidecars/unknown segment
    provenance remain hold. Retain other retired artifacts, unknown performance
    metadata and unrelated roots. This is a synthetic counterfactual, not a
    durable plan of record or permission to invoke physical effects.
    """
    need(exact_inventory(rows) == prior, "PRIOR_CUSTODY_MISMATCH")
    files = {r[1]:r for r in rows if r[0] == "FILE"}
    names = {r[1] for r in rows}
    need(type(members) is tuple and 1 <= len(members) <= MAX_SEGMENTS and members[0] == BASE and
         all(type(x) is str and (x == BASE or SEGMENT.fullmatch(x)) for x in members)
         and len(set(members)) == len(members) and set(members) <= files.keys(), "MANIFEST_MEMBERS")
    # Unlisted segment roots (even dirs) are a membership ambiguity.
    need({n for n in names if SEGMENT.fullmatch(n)} == set(members[1:]), "UNLISTED_SEGMENT")
    mf = BASE+".segments.json"
    proposed = set(members)
    if mf not in names:
        need(manifest_raw is None and members == (BASE,), "MANIFEST_ABSENT")
    else:
        need(mf in files and type(manifest_raw) is bytes and 0 < len(manifest_raw) <= 16384
             and files[mf][2] == len(manifest_raw) and files[mf][3] == sha256(manifest_raw).hexdigest(),
             "MANIFEST_BYTES")
        def unique(pairs):
            out={}
            for k,v in pairs:
                need(k not in out,"MANIFEST_AMBIGUOUS")
                out[k]=v
            return out
        parsed=json.loads(manifest_raw,object_pairs_hook=unique)
        expected_names=[PurePosixPath(x).name for x in members]
        need(parsed == {"schema":"rc6.performance-segments.v1","segments":expected_names,
                        "active":expected_names[-1]}, "MANIFEST_SHAPE")
        proposed.add(mf)
    need(not any(member+suffix in names for member in members for suffix in SIDECARS),
         "SIDECAR_CUSTODY_UNVERIFIED")
    need(type(classifier_results) is dict and set(classifier_results)==set(members),"CLASSIFIER_QUORUM")
    total_events=0
    for member in members:
        c=classifier_results[member]
        need(type(c) is dict and set(c)=={"schema","state","reason","checked_events",
                                    "deletion_authority","requires_physical_custody_attestation"}
             and c["schema"]=="rc6.retired-performance-disposition-content.v1"
             and c["state"]=="DUPLICATE_CONTENT_ONLY"
             and c["reason"]=="EXACT_NATIVE_DUPLICATES_PROVEN"
             and c["deletion_authority"] is False
             and c["requires_physical_custody_attestation"] is True
             and type(c["checked_events"]) is int and 0<c["checked_events"]<=100000,
             "CLASSIFIER_RETAIN")
        total_events+=c["checked_events"]
    successor=exact_inventory([r for r in rows if r[1] not in proposed])
    return {"state":"PROJECTED_METADATA_ONLY","prior_inventory":prior,
            "projected_inventory":successor,"projected_removed_files":len(proposed),
            "projected_logical_bytes":prior["bytes"]-successor["bytes"],
            "duplicate_events_checked":total_events,
            "physical_custody":"NO_VERIFICADO","deletion_authority":False,
            "runtime_authority":False}

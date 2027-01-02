"""Exact additive P1/B4 source-custody transition; no release authority.

The local reviewing guard pins the intent bytes. Managed A14 must separately
authenticate those bytes, predecessor/candidate trees and the controller
closure. A local match is not protected admission or physical evidence.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as custody

INTENT = "ops/policy/rc6-p1-b4-source-transition-intent-v1.json"
SCHEMA = "rc6.p1-b4.source-transition-intent.v1"
INHERITED = frozenset(("scripts/porota_actions_host.py", "scripts/porota_rootless_host.py",
                       "tests/test_porota_actions_host.py", "tests/test_porota_rootless_host.py"))
NEW = frozenset(("tests/test_rc6_canonical_inode_reserve.py",
                 "tests/test_rc6_b4_retirement_lock_ownership.py"))
PATHS = INHERITED | NEW | {"scripts/rc6_disk_space_guard.py"}
FALSE = frozenset(("automatic_go", "execution_authority", "artifact_admission", "selector_admission",
                   "release_authority", "runtime_authority", "mutation_authority", "root_authority",
                   "skip_authority", "dispatch_authority", "delegation_authority"))


class Hold(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise Hold("P1_B4_CURRENT_SOURCE_" + message)


def pinvalid(value):
    return (type(value) is dict and set(value) == {"mode", "git_blob", "sha256", "size"}
            and value["mode"] == "100644" and type(value["size"]) is int
            and 0 < value["size"] <= 2 * 1024 * 1024
            and type(value["git_blob"]) is str and len(value["git_blob"]) == 40
            and custody.hex_digest(value["sha256"])
            and all(c in "0123456789abcdef" for c in value["git_blob"]))


def unique(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "DUPLICATE_JSON")
        result[key] = value
    return result


def observe(root, *, managed, has_v3, expected_digest):
    root = Path(root)
    intent = root / INTENT
    if not intent.exists() and not intent.is_symlink():
        return None
    need(managed and has_v3 and custody.hex_digest(expected_digest), "STAGE")
    raw = custody._source_bytes(root, INTENT, frozenset({INTENT}))
    need(len(raw) <= 65536 and hashlib.sha256(raw).hexdigest() == expected_digest, "INTENT_PIN")
    doc = json.loads(raw, object_pairs_hook=unique)
    need(type(doc) is dict and set(doc) == {"schema", "paths", "authority"}
         and doc["schema"] == SCHEMA and type(doc["authority"]) is dict
         and set(doc["authority"]) == FALSE and all(v is False for v in doc["authority"].values())
         and type(doc["paths"]) is dict and set(doc["paths"]) == PATHS, "SCOPE")
    pairs = {}
    for name, pair in doc["paths"].items():
        need(type(pair) is dict and set(pair) == {"before", "after"} and pinvalid(pair["after"]), "ROW")
        old, new = pair["before"], pair["after"]
        if name in NEW:
            need(old is None, "NEW_PATH")
        else:
            need(pinvalid(old) and old["git_blob"] != new["git_blob"]
                 and old["sha256"] != new["sha256"], "PREDECESSOR")
        data = custody._source_bytes(root, name, PATHS)
        need(len(data) == new["size"] and hashlib.sha256(data).hexdigest() == new["sha256"]
             and hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest() == new["git_blob"], "POSTIMAGE")
        if name in INHERITED:
            pairs[name] = (old["sha256"], new["sha256"])
    need(set(pairs) == INHERITED, "EFFECTIVE_SCOPE")
    return pairs


def effective(pins, transition):
    if transition is None:
        return pins
    need(type(pins) is dict and type(transition) is dict and set(transition) == INHERITED, "PIN_SCOPE")
    selected = set(pins) & INHERITED
    need(all(pins[p] == transition[p][0] for p in selected), "PIN_FROM")
    return {**pins, **{p: transition[p][1] for p in selected}}

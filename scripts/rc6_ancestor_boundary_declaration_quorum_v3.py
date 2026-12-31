"""Pure exact-source declaration coverage for non-authorizing V3 witness."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from scripts.rc6_control_selector_identity import selectors

MODULE = re.compile(r"tests/test_[A-Za-z0-9_]+[.]py\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
MAX_SOURCE = 512 * 1024
MAX_NODES = 10000


class DeclarationHold(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise DeclarationHold("V3_DECLARATION_" + code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def declaration_inventory(sources, pins):
    """Bind the declaration fingerprint to exact, separately supplied source pins."""
    require(type(sources) is dict and type(pins) is dict
            and 0 < len(sources) <= 32 and set(sources) == set(pins), "SOURCE_SCOPE")
    declared = {}
    module_counts = {}
    for path in sorted(pins):
        data, pin = sources[path], pins[path]
        require(type(path) is str and MODULE.fullmatch(path) is not None
                and type(data) is bytes and 0 < len(data) <= MAX_SOURCE
                and type(pin) is str and HEX.fullmatch(pin) is not None
                and hashlib.sha256(data).hexdigest() == pin, "SOURCE_PIN")
        entries = selectors(path, data)
        require(bool(entries) and not set(entries).intersection(declared), "DECLARATIONS")
        declared.update(entries)
        module_counts[path] = len(entries)
    require(0 < len(declared) <= MAX_NODES, "DECLARATION_BOUND")
    return declared, module_counts


def declaration_id(node):
    """Retain declaration identity; never normalize parameterized execution nodes."""
    require(type(node) is str and 0 < len(node) <= 4096
            and all(32 <= ord(c) != 127 for c in node), "NODE")
    base, bracket, param = node.partition("[")
    parts = base.split("::")
    require(len(parts) >= 2 and MODULE.fullmatch(parts[0]) is not None
            and all(part.isidentifier() for part in parts[1:])
            and (not bracket or (param.endswith("]") and len(param) > 1)), "NODE_ID")
    return base


def verify_declarations(collected, selected, *, sources, pins):
    """Require every exact static declaration; full nodes remain separate quorum."""
    expected, modules = declaration_inventory(sources, pins)
    require(type(collected) is list and type(selected) is list
            and 0 < len(collected) <= MAX_NODES and collected == selected,
            "COLLECTION")
    require(all(type(n) is str for n in collected)
            and len(set(collected)) == len(collected), "DUPLICATE_NODE")
    observed = Counter(declaration_id(n) for n in collected)
    require(set(observed) == set(expected), "COVERAGE")
    return {"schema": "rc6.v3-declaration-quorum.v2",
            "declaration_modules": modules, "declared": len(expected),
            "source_pins_sha256": digest(pins),
            "source_declarations_sha256": digest(expected),
            "declaration_node_counts": {digest(n): observed[n] for n in sorted(observed)},
            "collected_nodes_sha256": digest(collected),
            "selector_admission": False, "delegation_authority": False,
            "automatic_go": False}


def verify_summary(value, *, sources, pins, module_nodes, collection_sha256):
    """Consumer independently rederives pinned test inventory; no raw node IDs.

    A valid count/digest response is not independently trusted execution. The
    caller must separately establish same-run authenticated artifact provenance.
    """
    expected, declarations = declaration_inventory(sources, pins)
    require(type(value) is dict and set(value) == {"schema", "declaration_modules", "declared",
            "source_pins_sha256", "source_declarations_sha256", "declaration_node_counts",
            "collected_nodes_sha256", "selector_admission", "delegation_authority", "automatic_go"}, "SUMMARY_SHAPE")
    require(value["schema"] == "rc6.v3-declaration-quorum.v2"
            and type(value["declared"]) is int and value["declared"] == len(expected)
            and type(value["declaration_modules"]) is dict
            and all(type(v) is int for v in value["declaration_modules"].values())
            and value["declaration_modules"] == declarations
            and value["source_pins_sha256"] == digest(pins)
            and value["source_declarations_sha256"] == digest(expected)
            and type(collection_sha256) is str and HEX.fullmatch(collection_sha256) is not None
            and value["collected_nodes_sha256"] == collection_sha256
            and all(value[k] is False for k in ("selector_admission", "delegation_authority", "automatic_go")), "SUMMARY_BINDING")
    counts = value["declaration_node_counts"]
    names = {digest(n): n for n in expected}
    require(len(names) == len(expected) and type(counts) is dict and set(counts) == set(names)
            and all(type(v) is int and 0 < v <= MAX_NODES for v in counts.values())
            and sum(counts.values()) <= MAX_NODES, "SUMMARY_DECLARATIONS")
    modules = dict.fromkeys(declarations, 0)
    for key, n in names.items():
        modules[n.partition("::")[0]] += counts[key]
    require(type(module_nodes) is dict and all(type(v) is int for v in module_nodes.values())
            and modules == module_nodes, "SUMMARY_MODULES")


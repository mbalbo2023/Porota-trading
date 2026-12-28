"""Pure proposed receipt issuer for the held dual-control partition.

The separately trusted caller must acquire the reviewed plan pin, exact
independent *full* collection for each declared phase (including dynamic
parameters), and raw sealed JUnit digest/file from actually observed
execution. This function verifies their content; it does not authenticate
those anchors, execute candidate code, publish artifacts, or grant authority.
Never pass a candidate-controlled path as the trusted caller's evidence.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from scripts import rc6_ci_junit_quorum as junit
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_dual_suite_plan as dual


PHASES = ("HISTORICAL", "CURRENT")
IDENTITY_KEYS = {"repository", "workflow_path", "candidate_sha",
                 "candidate_tree_sha", "run_id", "run_attempt"}
SCOPE_KEYS = {"current_modules", "historical_modules", "historical_exact_nodes",
              "historical_whole_module_nodes"}
# Match the producer's bounded three-file evidence contract. These are the
# bytes AFTER acquisition/decryption in the independent issuer trust domain.
SEALED_FILE_LIMITS = {"collected.json": 16 * 1024 * 1024,
                      "executed.json": 16 * 1024 * 1024,
                      "junit.xml": junit.MAX_XML_BYTES}
SEALED_ANCHOR_KEYS = {"identity", "phase", "scope_sha256", "plan_sha256", "collected_manifest",
                      "pytest_exit_code", "file_sha256"}


class IssuerHold(ValueError):
    """Stable error code only: no evidence bytes or node IDs in diagnostics."""


def require(condition, reason):
    if not condition:
        raise IssuerHold(reason)


def _exact(row, keys):
    return type(row) is dict and set(row) == keys


def _nonzero_hex(text, pattern):
    return type(text) is str and pattern.fullmatch(text) is not None and any(
        digit != "0" for digit in text)


def _identity(expected):
    require(_exact(expected, IDENTITY_KEYS)
            and expected["repository"] == dual.REPO
            and expected["workflow_path"] == dual.CONTROL_WORKFLOW
            and all(_nonzero_hex(expected[name], dual.SHA)
                    for name in ("candidate_sha", "candidate_tree_sha"))
            and expected["candidate_sha"] != dual.HISTORY
            and expected["candidate_tree_sha"] != dual.HISTORY_TREE
            and all(type(expected[name]) is int and expected[name] > 0
                    for name in ("run_id", "run_attempt")),
            "CONTROL_ISSUER_IDENTITY_UNVERIFIED")


def _unique_strings(values):
    require(type(values) is list and len(values) <= 100_000
            and all(type(value) is str and 0 < len(value) <= shards.MAX_NODEID_CHARS
                    for value in values)
            and len(values) == len(set(values)),
            "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    return set(values)


def _node_parts(node):
    # Split at the first '[' only for a pytest declaration identity; the
    # unmodified complete node ID is always retained for collection/JUnit
    # quorum, so parameters cannot be normalized or silently collapsed.
    base, bracket, _ = node.partition("[")
    parts = base.split("::")
    require(len(parts) >= 2 and dual.PATH.fullmatch(parts[0]) is not None
            and all(part.isidentifier() for part in parts[1:])
            and (not bracket or node.endswith("]")),
            "CONTROL_ISSUER_NODE_SCOPE_UNVERIFIED")
    return parts[0], base


def _scope(plan, trusted_plan_sha256):
    require(type(plan) is dict and _nonzero_hex(trusted_plan_sha256, dual.DIGEST)
            and dual.canonical_digest(plan) == trusted_plan_sha256
            and plan.get("schema") == "rc6.dual-suite-plan.v4"
            and plan.get("state") == "SOURCE_BRIDGE_HOLD_PROPOSAL"
            and plan.get("historical_commit") == dual.HISTORY
            and plan.get("historical_tree") == dual.HISTORY_TREE
            and plan.get("release_receipt_trust") == "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER"
            and plan.get("application_partition_activated") is False
            and plan.get("automatic_go") is False,
            "CONTROL_ISSUER_PLAN_UNVERIFIED")
    future = plan.get("future_control")
    require(_exact(future, SCOPE_KEYS), "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    current, historical, moved, whole = (_unique_strings(future[key]) for key in (
        "current_modules", "historical_modules", "historical_exact_nodes",
        "historical_whole_module_nodes"))
    require(current and historical and not current & historical
            and all(dual.PATH.fullmatch(module) is not None for module in current | historical)
            and not moved & whole,
            "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    for nodes, modules in ((moved, current), (whole, historical)):
        for node in nodes:
            path, base = _node_parts(node)
            require(path in modules and base == node, "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    return current, historical, moved, whole


def _check_node_scope(nodes, phase, scope):
    current, historical, moved, whole = scope
    required_modules = current if phase == "CURRENT" else historical
    covered_modules = set()
    for node in nodes:
        module, base = _node_parts(node)
        if phase == "CURRENT":
            require(module in current and base not in moved,
                    "CONTROL_ISSUER_NODE_SCOPE_UNVERIFIED")
            covered_modules.add(module)
        elif module in historical:
            covered_modules.add(module)
        else:
            # Mixed modules may contribute *only* the explicit moved nodes
            # to the historical checkout (no extra parametrized alternatives).
            require(node in moved, "CONTROL_ISSUER_NODE_SCOPE_UNVERIFIED")
    require(covered_modules == required_modules,
            "CONTROL_ISSUER_REQUIRED_MODULE_MISSING")
    if phase == "HISTORICAL":
        require(moved | whole <= set(nodes), "CONTROL_ISSUER_HISTORICAL_NODE_MISSING")


def _counter(element, name):
    value = element.get(name)
    require(type(value) is str and re.fullmatch(r"[0-9]{1,8}", value) is not None,
            "CONTROL_ISSUER_JUNIT_AGGREGATE_UNVERIFIED")
    return int(value)


def _check_junit_aggregates(path, proof):
    # The existing node-ID quorum proves the exact testcase hashes. Also
    # refuse contradictory JUnit summary counters. Read again by the same
    # bounded parser and compare the bytes to the exact earlier proof digest.
    root, raw = junit._xml(path)
    require(hashlib.sha256(raw).hexdigest() == proof["junit_xml_sha256"],
            "CONTROL_ISSUER_JUNIT_CHANGED")
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    require(suites and len(suites) == len(list(root.iter("testsuite"))),
            "CONTROL_ISSUER_JUNIT_AGGREGATE_UNVERIFIED")
    cases = 0
    for suite in suites:
        direct_cases = len(suite.findall("testcase"))
        # Successful unittest subtests can increase 'tests' without creating
        # distinct testcase elements. Never use that aggregate as node count.
        require(direct_cases > 0 and _counter(suite, "tests") >= direct_cases
                and all(_counter(suite, name) == 0
                        for name in ("failures", "errors", "skipped")),
                "CONTROL_ISSUER_JUNIT_AGGREGATE_UNVERIFIED")
        cases += direct_cases
    require(cases == proof["executed"], "CONTROL_ISSUER_JUNIT_AGGREGATE_UNVERIFIED")
    if root.tag == "testsuites":
        require(all(name not in root.attrib or _counter(root, name) == 0
                    for name in ("failures", "errors", "skipped"))
                and ("tests" not in root.attrib or _counter(root, "tests") >= cases),
                "CONTROL_ISSUER_JUNIT_AGGREGATE_UNVERIFIED")


def _phase(plan, expected, phase, anchor, observation, scope):
    require(_exact(anchor, {"collected_manifest", "junit_sha256"})
            and _nonzero_hex(anchor["junit_sha256"], dual.DIGEST)
            and _exact(observation, {"collected_manifest", "executed_manifest",
                                     "junit_file", "pytest_exit_code"}),
            "CONTROL_ISSUER_PHASE_SCHEMA")
    collected = shards._validate_manifest(anchor["collected_manifest"])
    reported = shards._validate_manifest(observation["collected_manifest"])
    executed = shards._validate_manifest(observation["executed_manifest"])
    sha, tree = ((dual.HISTORY, dual.HISTORY_TREE) if phase == "HISTORICAL" else
                 (expected["candidate_sha"], expected["candidate_tree_sha"]))
    require((collected["source_sha"], collected["source_tree_sha"]) == (sha, tree)
            and collected == reported == executed,
            "CONTROL_ISSUER_COLLECTION_IDENTITY_UNVERIFIED")
    nodes = collected["nodeids"]
    _check_node_scope(nodes, phase, scope)
    path = junit._path(observation["junit_file"])
    proof = junit.verify_junit(collected, executed, path, observation["pytest_exit_code"])
    require(proof["status"] == "GREEN_JUNIT_NODEID_PROOF"
            and proof["junit_xml_sha256"] == anchor["junit_sha256"]
            and proof["discovered"] == proof["executed"] == len(nodes)
            and all(proof[field] == 0 for field in ("failures", "errors", "skipped", "xfail")),
            "CONTROL_ISSUER_JUNIT_PROOF_UNVERIFIED")
    _check_junit_aggregates(path, proof)
    partition = {
        "phase": phase, "source_sha": sha, "source_tree_sha": tree,
        "scope_sha256": dual._scope_digest(plan, phase),
        "collected": len(nodes), "executed": proof["executed"],
        "failed": 0, "errors": 0, "skipped": 0,
        "collected_nodeids_sha256": dual.canonical_digest(nodes),
        "executed_nodeids_sha256": dual.canonical_digest(executed["nodeids"]),
        "status": "PASS",
    }
    evidence = {
        "phase": phase,
        "collection_sha256": collected["collection_sha256"],
        "junit_xml_sha256": proof["junit_xml_sha256"],
    }
    return partition, evidence, set(nodes)


def propose_control_receipt(*, plan, expected, trusted_plan_sha256, anchors, observed):
    """Match proposed partition content, not physical custody or release.

    `anchors` must be obtained independently, never from the reporting
    producer: each phase contains the exact trusted full collection manifest
    and its independently acquired sealed JUnit SHA-256. A matching output
    does not authenticate who produced those inputs. The returned `receipt`
    is the existing proposed wire shape; `evidence` contains digests only.
    This function does not write a receipt or interact with API credentials.
    """
    try:
        _identity(expected)
        scope = _scope(plan, trusted_plan_sha256)
        require(_exact(anchors, set(PHASES)) and _exact(observed, set(PHASES)),
                "CONTROL_ISSUER_PHASE_SCHEMA")
        partitions, evidence = [], []
        covered = set()
        for phase in PHASES:
            partition, digest, nodes = _phase(plan, expected, phase, anchors[phase],
                                              observed[phase], scope)
            require(not covered & nodes, "CONTROL_ISSUER_DUPLICATE_PHASE_NODE")
            covered.update(nodes)
            partitions.append(partition)
            evidence.append(digest)
        receipt = {**expected, "schema": "rc6.control-ci-partition.v1",
                   "plan_sha256": trusted_plan_sha256, "partitions": partitions,
                   "automatic_go": False, "artifact_admission": False}
        dual.validate_receipt_shape(plan, receipt, expected)
    except IssuerHold:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise IssuerHold("CONTROL_ISSUER_EVIDENCE_UNVERIFIED") from None
    return {"status": "PROPOSED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY",
            "trusted_provenance": "NO_VERIFICADO", "physical_custody_certified": False,
            "release_authority": False, "artifact_admission": False,
            "runtime_authority": False, "application_exclusions_activated": False,
            "automatic_go": False, "receipt": receipt, "evidence": evidence}


def propose_sealed_control_receipt(*, plan, expected, trusted_plan_sha256,
                                   anchors, phase_files):
    """Bounded post-transfer ingress into the existing proposed content issuer.

    Each phase must have exactly the runner's three evidence files, supplied
    as immutable bytes (NOT paths, ZIP names or mutable producer objects).
    Its independent collector/custodian supplies an exact phase/run-bound
    anchor with the approved full collection, observed exit code, and SHA256
    of every sealed file. The trusted caller must acquire these independently
    from actually isolated execution and an authenticated private channel.
    A hash supplied by a producer alongside its own bytes is NOT such proof.

    This code cannot certify acquisition, publisher isolation, channel privacy,
    runner process termination or the authority of the caller. It does not
    transport/upload, invoke candidate code or change existing receipt semantics.
    """
    try:
        _identity(expected)
        _scope(plan, trusted_plan_sha256)
        require(_exact(anchors, set(PHASES)) and _exact(phase_files, set(PHASES)),
                "CONTROL_ISSUER_SEALED_PHASE_SCHEMA")
        existing_anchors, observations, sealed_digests, xml = {}, {}, {}, {}
        for phase in PHASES:
            anchor, files = anchors[phase], phase_files[phase]
            require(_exact(anchor, SEALED_ANCHOR_KEYS)
                    and _exact(files, set(SEALED_FILE_LIMITS)),
                    "CONTROL_ISSUER_SEALED_PHASE_SCHEMA")
            _identity(anchor["identity"])
            require(anchor["identity"] == expected and anchor["phase"] == phase
                    and anchor["scope_sha256"] == dual._scope_digest(plan, phase)
                    and anchor["plan_sha256"] == trusted_plan_sha256
                    and type(anchor["pytest_exit_code"]) is int and anchor["pytest_exit_code"] == 0,
                    "CONTROL_ISSUER_SEALED_ANCHOR_UNVERIFIED")
            pins = anchor["file_sha256"]
            require(_exact(pins, set(SEALED_FILE_LIMITS)),
                    "CONTROL_ISSUER_SEALED_FILE_PINS_REQUIRED")
            verified = {}
            for name, maximum in SEALED_FILE_LIMITS.items():
                raw = files[name]
                require(type(raw) is bytes and 0 < len(raw) <= maximum
                        and _nonzero_hex(pins[name], dual.DIGEST)
                        and hashlib.sha256(raw).hexdigest() == pins[name],
                        "CONTROL_ISSUER_SEALED_FILE_UNVERIFIED")
                verified[name] = raw
            sealed_digests[phase] = dict(pins)
            existing_anchors[phase] = {
                "collected_manifest": anchor["collected_manifest"],
                "junit_sha256": pins["junit.xml"],
            }
            observations[phase] = {
                "collected_manifest": dual.strict_json(verified["collected.json"]),
                "executed_manifest": dual.strict_json(verified["executed.json"]),
                "pytest_exit_code": anchor["pytest_exit_code"],
            }
            xml[phase] = verified["junit.xml"]
        # The existing quorum uses a file-oriented JUnit API. Materialize the
        # already verified bytes only in an issuer-created 0700 directory,
        # using fixed exclusive filenames, never a caller/producer path.
        # Existing issuer rechecks the exact JUnit digest across both reads.
        # This remains safe ONLY inside the independent issuer process domain.
        with tempfile.TemporaryDirectory(prefix="rc6-sealed-issuer-") as scratch:
            root = Path(scratch)
            info = root.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o700,
                    "CONTROL_ISSUER_PRIVATE_SCRATCH_REQUIRED")
            for phase in PHASES:
                path = root / (phase + ".xml")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    require(stream.write(xml[phase]) == len(xml[phase]),
                            "CONTROL_ISSUER_SEALED_WRITE_UNVERIFIED")
                observations[phase]["junit_file"] = path
            result = propose_control_receipt(
                plan=plan, expected=expected, trusted_plan_sha256=trusted_plan_sha256,
                anchors=existing_anchors, observed=observations)
        return {**result, "status": "PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY",
                "sealed_input_sha256": sealed_digests}
    except IssuerHold:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise IssuerHold("CONTROL_ISSUER_SEALED_INPUT_UNVERIFIED") from None

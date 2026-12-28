"""Two held role entrypoints over sterile source preparation and sealed evidence.

OFFHOST only. Collector and executor must live in different externally
authenticated domains; this module cannot establish that. No real runtime
adapter exists yet. Never pass runner.collect_control_partition or
runner.run_control_partition directly: their present ambient Python launcher
is not the pinned CP311 private root. No adapter => HOLD, no fallback.

A future reviewed adapter must run the existing per-phase runner under the
exact verified python/bin/python3.11 and site/ overlay, readonly mounts,
-I -S -B and explicit verified overlay import path, exact tool/plugin pins,
namespace/drain guard and sealed evidence contract, without ambient pytest.
It must bind the actual role job ID and return the actual runner's receipt
plus role_job_id and runtime_binding_sha256.
An injected adapter and its assertions are NOT authenticated by this module.
Returned phase_payloads are private raw bytes; never log or upload them via an
unapproved channel. The caller must arrange authenticated private transport.
A separate custodian must acquire/pin collection bytes before execution;
no collector receipt here is independent authority, and no issuer runs here.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_local_ingress as ingress
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_partition_runner as runner
from scripts import rc6_control_python_root as private_python
from scripts import rc6_dual_suite_plan as dual

SCHEMA = "rc6.control-local-collection-set.v1"
MAX_ANCHOR = 16 * 1024
ANCHOR_KEYS = {"schema", "purpose", "identity", "plan_sha256", "ingress_pins_sha256",
               "runtime_binding_sha256", "collector_job_id", "execution_job_id", "phases"}
PHASE_KEYS = {"source_sha", "source_tree_sha", "scope_sha256", "collection_sha256", "bytes_sha256", "bytes_size"}
RUNTIME_KEYS = {"private_root", "staging_root", "inventory_bytes", "expected_inventory_sha256", "expected_asset_sha256"}
NON_AUTHORITY = {"automatic_go": False, "release_authority": False, "artifact_admission": False,
                 "runtime_authority": False, "physical_custody_certified": False}


class OrchestrationHold(ValueError):
    """Fixed reason, never private paths or raw evidence."""


def require(ok, reason):
    if not ok:
        raise OrchestrationHold("CONTROL_PHASE_ORCHESTRATION_" + reason)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def _job(value):
    return type(value) is int and 0 < value < 10**19


def _binding_from_report(report, runtime_inputs):
    """Content binding only; identical to the per-role remeasurement contract."""
    require(type(runtime_inputs) is dict and set(runtime_inputs) == RUNTIME_KEYS, "RUNTIME_INPUTS")
    require(report["status"] == "PRIVATE_ROOT_BYTE_MATCH_ONLY"
            and report["python"] == "3.11.18" and report["platform"] == "linux-x86_64"
            and report["abi"] == private_python.ABI and report["wheels_verified"] == 9
            and report["inventory_sha256"] == runtime_inputs["expected_inventory_sha256"]
            and report["expected_asset_sha256"] == runtime_inputs["expected_asset_sha256"]
            and report["wheel_lock_sha256"] == private_python.wheelhouse.LOCK_SHA256
            and report["dependency_closure"] == "DECLARED_BASE_REQUIREMENTS_CLOSED"
            and all(report[key] is True for key in ("runtime_inventory_content_match", "overlay_content_match",
                                                    "wheel_record_payloads_match"))
            and all(report[key] is False for key in ("release_authority", "runtime_verified",
                                                      "physical_custody_certified")), "RUNTIME_CONTENT")
    binding = {key: report[key] for key in ("python", "platform", "abi", "inventory_sha256",
                                           "expected_asset_sha256", "wheel_lock_sha256")}
    return _digest(_canonical(binding))


def _runtime(runtime_inputs):
    require(type(runtime_inputs) is dict and set(runtime_inputs) == RUNTIME_KEYS, "RUNTIME_INPUTS")
    report = private_python.verify_private_python_root(**runtime_inputs)
    binding = _binding_from_report(report, runtime_inputs)
    root = runner._directory(runtime_inputs["private_root"])
    info = root.lstat()
    require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, "RUNTIME_PRIVATE")
    return root, binding


def _manifest(raw, plan, pins, phase, selected):
    require(type(raw) is bytes and 0 < len(raw) <= runner.MAX_MANIFEST_BYTES, "COLLECTION_BYTES")
    manifest = shards._validate_manifest(dual.strict_json(raw))
    require((manifest["source_sha"], manifest["source_tree_sha"]) ==
            (selected["source_sha"], selected["source_tree_sha"]), "COLLECTION_SOURCE")
    issuer._check_node_scope(manifest["nodeids"], phase, issuer._scope(plan, pins["plan_sha256"]))
    return manifest


def _anchor(raw, expected_sha256, collections, *, pins, ingress_sha, binding, selected, plan,
            collector_job_id, execution_job_id):
    require(_job(collector_job_id) and _job(execution_job_id) and collector_job_id != execution_job_id,
            "INDEPENDENT_JOB_IDS")
    require(type(raw) is bytes and 0 < len(raw) <= MAX_ANCHOR
            and issuer._nonzero_hex(expected_sha256, dual.DIGEST) and _digest(raw) == expected_sha256,
            "COLLECTION_ANCHOR_PIN")
    anchor = dual.strict_json(raw)
    require(issuer._exact(anchor, ANCHOR_KEYS) and _canonical(anchor) == raw
            and anchor["schema"] == SCHEMA and anchor["purpose"] == "OFFHOST_PHASE_EXECUTION_ONLY"
            and anchor["identity"] == pins["identity"] and anchor["plan_sha256"] == pins["plan_sha256"]
            and anchor["ingress_pins_sha256"] == ingress_sha and anchor["runtime_binding_sha256"] == binding
            and _job(anchor["collector_job_id"]) and _job(anchor["execution_job_id"])
            and anchor["collector_job_id"] == collector_job_id and anchor["execution_job_id"] == execution_job_id
            and issuer._exact(anchor["phases"], set(issuer.PHASES))
            and issuer._exact(collections, set(issuer.PHASES)), "COLLECTION_ANCHOR")
    issuer._identity(anchor["identity"])
    manifests = {}
    covered = set()
    for phase in issuer.PHASES:
        row, data = anchor["phases"][phase], collections[phase]
        require(issuer._exact(row, PHASE_KEYS) and type(data) is bytes
                and type(row["bytes_size"]) is int and 0 < row["bytes_size"] <= runner.MAX_MANIFEST_BYTES
                and row["bytes_size"] == len(data) and _digest(data) == row["bytes_sha256"]
                and all(row[key] == selected[phase][key] for key in ("source_sha", "source_tree_sha", "scope_sha256")),
                "COLLECTION_ANCHOR_PHASE")
        manifest = _manifest(data, plan, pins, phase, selected[phase])
        nodes = set(manifest["nodeids"])
        require(manifest["collection_sha256"] == row["collection_sha256"] and not nodes & covered, "COLLECTION_ANCHOR_SCOPE")
        covered.update(nodes)
        manifests[phase] = manifest
    return manifests


def _sealed(receipt, *, phase, selected, pins, binding, role, evidence_parent, plan, anchor, collector_job_id, role_job_id):
    require(type(receipt) is dict and receipt.get("phase") == phase
            and all(receipt.get(key) == selected[key] for key in ("source_sha", "source_tree_sha", "scope_sha256"))
            and receipt.get("plan_sha256") == pins["plan_sha256"]
            and receipt.get("runtime_binding_sha256") == binding
            and _job(receipt.get("role_job_id")) and receipt["role_job_id"] == role_job_id
            and receipt.get("namespace_drain_observed") is True and receipt.get("isolated_output_sealed") is True
            and receipt.get("trusted_provenance") == "NO_VERIFICADO"
            and all(receipt.get(key) is False for key in NON_AUTHORITY), "ADAPTER_RECEIPT")
    if role == "COLLECT":
        require(receipt.get("status") == "LOCAL_CONTROL_COLLECTION_SEAL_ONLY"
                and receipt.get("identity") == pins["identity"]
                and _job(receipt.get("collector_job_id")) and receipt["collector_job_id"] == collector_job_id
                and type(receipt.get("collection_exit_code")) is int and receipt["collection_exit_code"] == 0,
                "COLLECT_RECEIPT")
        issuer._identity(receipt["identity"])
        limits = {"collected.json": runner.MAX_MANIFEST_BYTES}
    else:
        require(receipt.get("status") == "LOCAL_PARTITION_EVIDENCE_MATCH_ONLY", "EXECUTE_RECEIPT")
        limits = issuer.SEALED_FILE_LIMITS
    require(issuer._exact(receipt.get("file_sha256"), set(limits)), "SEALED_PINS")
    evidence = runner._directory(receipt["local_evidence_dir"])
    info = evidence.lstat()
    identity = (info.st_dev, info.st_ino)
    require(evidence.parent == evidence_parent and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o500
            and set(path.name for path in evidence.iterdir()) == set(limits), "SEALED_DIRECTORY")
    payload = {}
    for name, limit in limits.items():
        path = evidence / name
        before = path.lstat()
        require(stat.S_ISREG(before.st_mode) and stat.S_IMODE(before.st_mode) == 0o400,
                "SEALED_FILE_MODE")
        raw = runner._read_regular(path, limit, private=True)
        after = path.lstat()
        pin = receipt["file_sha256"][name]
        require(issuer._nonzero_hex(pin, dual.DIGEST) and _digest(raw) == pin
                and (before.st_dev, before.st_ino, before.st_size, before.st_ctime_ns) ==
                    (after.st_dev, after.st_ino, after.st_size, after.st_ctime_ns), "SEALED_FILE_CONTENT")
        payload[name] = raw
    runner._same_directory(evidence, identity)
    require(set(path.name for path in evidence.iterdir()) == set(limits), "SEALED_DIRECTORY")
    collected = _manifest(payload["collected.json"], plan, pins, phase, selected)
    count = collected["discovered"]
    require(type(receipt.get("collected")) is int and receipt["collected"] == count
            and receipt.get("collection_sha256") == collected["collection_sha256"], "SEALED_COLLECTION")
    if role == "EXECUTE":
        executed = _manifest(payload["executed.json"], plan, pins, phase, selected)
        require(collected == executed == anchor and type(receipt.get("executed")) is int
                and receipt["executed"] == count, "SEALED_EXECUTION_COLLECTION")
        # Reuse the exact JUnit quorum at the handoff boundary, binding its
        # file read to the raw immutable bytes we actually return.
        proof = runner.junit.verify_junit(collected, executed, evidence/"junit.xml", 0)
        require(proof["junit_xml_sha256"] == _digest(payload["junit.xml"]), "SEALED_JUNIT_DIGEST")
        issuer._check_junit_aggregates(evidence/"junit.xml", proof)
        require(_digest(runner._read_regular(evidence/"junit.xml", limits["junit.xml"], private=True))
                == proof["junit_xml_sha256"], "SEALED_JUNIT_DRIFT")
    # Producer and adapter origin remain explicitly unauthenticated.
    descriptor = {**{key: selected[key] for key in ("source_sha", "source_tree_sha", "scope_sha256")},
                  "collection_sha256": collected["collection_sha256"], "collected": count,
                  "file_sha256": {name: _digest(raw) for name, raw in payload.items()}}
    return payload, descriptor


def _role(*, role, pins_json, expected_pins_sha256, bundles, private_parent, runtime_inputs, runtime_adapter,
          collector_job_id, execution_job_id=None, collection_anchor_json=None, expected_collection_anchor_sha256=None,
          collections=None):
    try:
        require(role in {"COLLECT", "EXECUTE"} and callable(runtime_adapter)
                and runtime_adapter not in (runner.collect_control_partition, runner.run_control_partition),
                "RUNTIME_ADAPTER_REQUIRED")
        require(_job(collector_job_id) and (role == "COLLECT" or
                (_job(execution_job_id) and execution_job_id != collector_job_id)), "INDEPENDENT_JOB_IDS")
        pins = ingress._pins(pins_json, expected_pins_sha256)
        require(type(runtime_inputs) is dict and set(runtime_inputs) == RUNTIME_KEYS, "RUNTIME_INPUTS")
        runtime_inputs = dict(runtime_inputs)
        runtime_root, binding = _runtime(runtime_inputs)
        parent = runner._directory(private_parent)
        info = parent.lstat()
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, "PRIVATE_PARENT")
        if role == "EXECUTE":
            require(type(collections) is dict, "COLLECTION_SET")
            collections = dict(collections)
        with tempfile.TemporaryDirectory(prefix="rc6-control-role-", dir=parent) as directory:
            prepared = ingress.prepare_local_control_ingress(pins_json=pins_json,
                expected_pins_sha256=expected_pins_sha256, bundles=bundles, private_parent=Path(directory))
            phase_paths = prepared["phases"]
            plan = dual.strict_json(runner._read_regular(
                Path(phase_paths["CURRENT"]["local_source_root"]) / dual.POLICY, ingress.MAX_PLAN_BYTES))
            selected = {phase: runner.phase_selection(plan=plan, expected=pins["identity"],
                            trusted_plan_sha256=pins["plan_sha256"], phase=phase) for phase in issuer.PHASES}
            anchors = {}
            if role == "EXECUTE":
                anchors = _anchor(collection_anchor_json, expected_collection_anchor_sha256, collections,
                    pins=pins, ingress_sha=expected_pins_sha256, binding=binding, selected=selected, plan=plan,
                    collector_job_id=collector_job_id, execution_job_id=execution_job_id)
            payloads, descriptors = {}, {}
            covered = set()
            role_job_id = collector_job_id if role == "COLLECT" else execution_job_id
            for phase in issuer.PHASES:
                row = phase_paths[phase]
                root, evidence_parent, _ = runner._phase_source_context(
                    row["local_source_root"], row["local_evidence_parent"], selected[phase], plan,
                    pins["plugin_sha256"], pins["namespace_tool_sha256"])
                require(not list(evidence_parent.iterdir()), "EVIDENCE_PARENT")
                kwargs = {"phase": phase, "plan": dual.strict_json(_canonical(plan)),
                          "trusted_plan_sha256": pins["plan_sha256"], "expected": dict(pins["identity"]),
                          "source_root": root, "evidence_parent": evidence_parent,
                          "trusted_plugin_pins": dict(pins["plugin_sha256"]),
                          "namespace_tool_pins": dict(pins["namespace_tool_sha256"])}
                if role == "COLLECT":
                    kwargs["collector_job_id"] = collector_job_id
                else:
                    kwargs["trusted_collection"] = dual.strict_json(_canonical(anchors[phase]))
                receipt = runtime_adapter(role=role, role_job_id=role_job_id, runtime_root=runtime_root,
                                          runtime_binding_sha256=binding, **kwargs)
                runner._check_source(root, selected[phase], plan)
                payloads[phase], descriptors[phase] = _sealed(receipt, phase=phase, selected=selected[phase],
                    pins=pins, binding=binding, role=role, evidence_parent=evidence_parent, plan=plan,
                    anchor=anchors.get(phase), collector_job_id=collector_job_id, role_job_id=role_job_id)
                nodes = set(dual.strict_json(payloads[phase]["collected.json"])["nodeids"])
                require(not covered & nodes, "PHASE_NODE_OVERLAP")
                covered.update(nodes)
            for phase in issuer.PHASES:
                root = Path(phase_paths[phase]["local_source_root"])
                runner._check_source(root, selected[phase], plan)
            require(_runtime(runtime_inputs) == (runtime_root, binding), "RUNTIME_DRIFT")
        return {"status": ("LOCAL_CONTROL_COLLECTION_PAIR_MATCH_ONLY" if role == "COLLECT"
                           else "LOCAL_CONTROL_EXECUTION_PAIR_MATCH_ONLY"),
                "identity": pins["identity"], "plan_sha256": pins["plan_sha256"],
                "ingress_pins_sha256": expected_pins_sha256, "runtime_binding_sha256": binding,
                "collector_job_id": collector_job_id, "execution_job_id": execution_job_id,
                "collection_anchor_sha256": expected_collection_anchor_sha256,
                "phases": descriptors, "phase_payloads": payloads, "private_workspace_discarded": True,
                "trusted_provenance": "NO_VERIFICADO", "trusted_runtime_adapter_authenticated": False,
                "independent_collection_certified": False, "actual_runner_execution_verified": False,
                "hosted_identity_verified": False, "network_isolation_certified": False, **NON_AUTHORITY}
    except OrchestrationHold:
        raise
    except Exception:
        raise OrchestrationHold("CONTROL_PHASE_ORCHESTRATION_UNVERIFIED") from None


def collect_control_pair(*, pins_json, expected_pins_sha256, bundles, private_parent,
                         runtime_inputs, runtime_adapter, collector_job_id):
    """Collector-domain entrypoint. Returns sealed local bytes, never an independent pin."""
    return _role(role="COLLECT", pins_json=pins_json, expected_pins_sha256=expected_pins_sha256,
        bundles=bundles, private_parent=private_parent, runtime_inputs=runtime_inputs,
        runtime_adapter=runtime_adapter, collector_job_id=collector_job_id)


def execute_control_pair(*, pins_json, expected_pins_sha256, bundles, private_parent,
                         runtime_inputs, runtime_adapter, collector_job_id, execution_job_id,
                         collection_anchor_json, expected_collection_anchor_sha256, collections):
    """Executor-domain entrypoint. Both independently pinned collections must match before either launch."""
    return _role(role="EXECUTE", pins_json=pins_json, expected_pins_sha256=expected_pins_sha256,
        bundles=bundles, private_parent=private_parent, runtime_inputs=runtime_inputs,
        runtime_adapter=runtime_adapter, collector_job_id=collector_job_id, execution_job_id=execution_job_id,
        collection_anchor_json=collection_anchor_json, expected_collection_anchor_sha256=expected_collection_anchor_sha256,
        collections=collections)

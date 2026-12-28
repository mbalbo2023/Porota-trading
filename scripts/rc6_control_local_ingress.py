"""OFFHOST two-phase sterile preparation only; caller supplies independent pins.

No network, workflow execution, pytest, dependency acquisition, or authority.
The separately supplied pin-envelope digest is a caller-provided expectation,
not proof that the caller or the pinned source is independently authenticated.
Never serialize the returned private local paths into logs/artifacts/job outputs.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_control_partition_runner as runner
from scripts import rc6_control_source_preparation as source
from scripts import rc6_dual_suite_plan as dual

SCHEMA = "rc6.control-local-ingress-pins.v1"
MAX_PINS_BYTES = 16 * 1024
MAX_PLAN_BYTES = 512 * 1024
PIN_FIELDS = {"schema", "purpose", "identity", "plan_sha256", "bundle_sha256",
              "plugin_sha256", "namespace_tool_sha256"}


class IngressHold(ValueError):
    """Fixed local preparation rejection, never includes paths or input bytes."""


def require(ok, code):
    if not ok:
        raise IngressHold("CONTROL_LOCAL_INGRESS_" + code)


def _digest(value):
    return issuer._nonzero_hex(value, dual.DIGEST)


def _pins(raw, expected_digest):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_PINS_BYTES
            and _digest(expected_digest), "PINS_REQUIRED")
    require(hashlib.sha256(raw).hexdigest() == expected_digest, "PINS_DIGEST_MISMATCH")
    pins = dual.strict_json(raw)
    require(type(pins) is dict and set(pins) == PIN_FIELDS
            and pins["schema"] == SCHEMA and pins["purpose"] == "OFFHOST_PREPARATION_ONLY"
            and json.dumps(pins, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode() == raw, "PINS_SCHEMA")
    issuer._identity(pins["identity"])
    require(pins["identity"]["run_attempt"] == 1 and _digest(pins["plan_sha256"]), "PINS_IDENTITY")
    for key, names in (("bundle_sha256", issuer.PHASES),
                       ("plugin_sha256", runner.TRUSTED_PLUGIN_FILES),
                       ("namespace_tool_sha256", ("unshare", "bwrap", "setpriv"))):
        row = pins[key]
        require(type(row) is dict and set(row) == set(names)
                and all(_digest(v) for v in row.values()), "PINS_SCHEMA")
    require(len(set(pins["bundle_sha256"].values())) == 2, "PHASE_BUNDLES_DISTINCT")
    return pins


def _bundles(paths):
    require(type(paths) is dict and set(paths) == set(issuer.PHASES), "PHASE_BUNDLES_REQUIRED")
    result, identities = {}, set()
    for phase in issuer.PHASES:
        path = Path(paths[phase]).absolute()
        require(path.resolve(strict=True) == path, "BUNDLE_PATH")
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= source.MAX_BUNDLE
                and (info.st_dev, info.st_ino) not in identities, "BUNDLE_PATH")
        result[phase] = path
        identities.add((info.st_dev, info.st_ino))
    return result


def prepare_local_control_ingress(*, pins_json, expected_pins_sha256, bundles, private_parent):
    """Prepare and cross-check both local roots, with empty disjoint evidence dirs.

    Strict namespace *pins* are parsed, but actual binaries, Python/wheels,
    hosted coordinates, transport, independent manifests and execution are
    outside this gate. The caller owns disposable private scratch on success.
    """
    workspace = None
    try:
        require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0
                and 0 not in os.getgroups(), "UNPRIVILEGED_REQUIRED")
        pins = _pins(pins_json, expected_pins_sha256)
        inputs = _bundles(bundles)
        parent = Path(private_parent).absolute()
        info = parent.lstat()
        require(parent.resolve(strict=True) == parent and stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "PRIVATE_PARENT_REQUIRED")
        workspace = Path(tempfile.mkdtemp(prefix="rc6-control-ingress-", dir=parent))
        phase_dirs = {}
        for phase in issuer.PHASES:
            phase_root = workspace / phase
            phase_root.mkdir(mode=0o700)
            scratch, evidence = phase_root / "source", phase_root / "evidence"
            scratch.mkdir(mode=0o700)
            evidence.mkdir(mode=0o700)
            phase_dirs[phase] = (scratch, evidence)
        identity = pins["identity"]
        results = {}
        # Authenticate the local CURRENT plan against the separate expected
        # digest before any historical plan selection.
        plan = None
        for phase in ("CURRENT", "HISTORICAL"):
            scratch, evidence = phase_dirs[phase]
            sha, tree = ((identity["candidate_sha"], identity["candidate_tree_sha"])
                         if phase == "CURRENT" else (dual.HISTORY, dual.HISTORY_TREE))
            prepared = source.prepare_sterile_checkout(
                bundle=inputs[phase], bundle_sha256=pins["bundle_sha256"][phase],
                source_sha=sha, source_tree_sha=tree, private_parent=scratch)
            root = Path(prepared["local_source_root"])
            if phase == "CURRENT":
                observed = runner._read_regular(root / dual.POLICY, MAX_PLAN_BYTES)
                plan = dual.strict_json(observed)
            selected = runner.phase_selection(
                phase=phase, plan=plan, expected=identity, trusted_plan_sha256=pins["plan_sha256"])
            # Use the exact existing runner's source/selector, plugin-pin and
            # strict checkout-config checks, not its execution entrypoint.
            runner._phase_source_context(root, evidence, selected, plan,
                                         pins["plugin_sha256"], pins["namespace_tool_sha256"])
            require((selected["source_sha"], selected["source_tree_sha"]) == (sha, tree)
                    and not list(evidence.iterdir()), "PHASE_SOURCE")
            results[phase] = {"local_source_root": str(root), "local_evidence_parent": str(evidence),
                              "source_sha": sha, "source_tree_sha": tree,
                              "bundle_sha256": prepared["bundle_sha256"],
                              "scope_sha256": selected["scope_sha256"]}
        return {"status": "LOCAL_CONTROL_INGRESS_PREPARED_MATCH_ONLY",
                "expected_pins_sha256": expected_pins_sha256, "plan_sha256": pins["plan_sha256"],
                "phases": results, "trusted_provenance": "NO_VERIFICADO",
                "collector_executed": False, "namespace_tools_verified": False,
                "runtime_dependencies_verified": False, "hosted_identity_verified": False,
                "network_isolation_certified": False, "independent_collection_certified": False, "physical_custody_certified": False,
                "artifact_admission": False, "release_authority": False,
                "runtime_authority": False, "automatic_go": False}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RecursionError, subprocess.SubprocessError) as exc:
        if workspace is not None:
            try:
                shutil.rmtree(workspace)
            except OSError:
                raise IngressHold("CONTROL_LOCAL_INGRESS_PRIVATE_DISPOSAL_REQUIRED") from None
        if isinstance(exc, IngressHold):
            raise
        raise IngressHold("CONTROL_LOCAL_INGRESS_UNVERIFIED") from None

"""One-shot V3 metadata-only wire actor, without acquisition authority.

Only an externally authenticated, unconsumed exact authority may transport
this source. The fixed predecessor pins identify bytes, not archive origin.
Never emits physical runtime, release, PAUSE, paper or real-order proof.
"""
import hashlib
import json
import sys
import types

ROLE = "EXACT_ANCESTOR_BOUNDARY_METADATA_ONLY_V3"
SCHEMA = "rc6.ancestor-boundary-metadata-wire.v3"
COMPONENT_SCHEMA = "rc6.ancestor-boundary-metadata-component.v3"
PASS = "METADATA_BOUNDARY_MATCH_ONLY"
PREVIOUS_RUN = 52889646511
PREVIOUS_ARTIFACT = 18298078588
PREVIOUS_ZIP_SHA = "3cceb6d94785a5defb6bb08297d1edf679715641ee3d9990fba3cbb1a407e2d5"
PREVIOUS_RECEIPT_SHA = "0cb081e59e3a0df5a407b21410bee83adfc984bf0f00543e9f55e665574fabed"
IDENTITY_PIN = "b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"
COMPONENT_PIN = "19b69ffbbf215c0ab5de7ac1ec742d83336eb81f3a5ebdc42a77c73d38179441"
MAX_WIRE = 4096
MAX_SOURCE = 256 * 1024

# Duplicates the *finite categorical wire vocabulary* intentionally. The
# component source is immutable, and its exact vocabulary is compared before
# observation. The wire decoder does not execute host sources.
_ROLES = (
    "ROOT", "HOME_PARENT", "LOGIN", "CONFIG", "POROTA", "OPERATOR", "INTENT",
    "CLIENT", "RUN", "RUN_USER", "RUNTIME", "SOCKET", "USR", "BIN", "DOCKER",
    "CLIENT_CONFIG", "CLIENT_CONTEXTS", "CLIENT_PLUGINS", "CUT", "AUDIT", "IDENTITY",
)
_CLASSES = (
    "ABSENT", "ALIAS_OR_KIND", "ACCESS_DENIED", "IO_UNVERIFIED",
    "DIRECTORY_CUSTODY", "FILE_CUSTODY", "MOUNT_UNVERIFIED", "METADATA_DRIFT",
    "PRIVATE_MODE", "EXECUTABLE_MODE", "FORBIDDEN_INPUT_PRESENT", "AUDIT_DENIED",
    "FD_SCOPE", "UNVERIFIED",
)
COMPONENT_STAGES = frozenset(f"BOUNDARY_{role}_{kind}" for role in _ROLES for kind in _CLASSES)
HOST_STAGES = frozenset(("REQUEST", "HOST_IDENTITY", "MEMORY_SOURCE", "WIRE")) | COMPONENT_STAGES
TRANSPORT_STAGES = frozenset(
    "TRANSPORT_" + value for value in (
        "CREDENTIALS", "PAYLOAD", "SSH_SETUP", "SSH_COMMAND", "SSH_IO",
        "SSH_TIMEOUT", "SSH_STDOUT_BOUND", "REMOTE_EXIT", "REMOTE_OUTPUT",
        "WIRE_VALIDATION",
    )
)
_REQUEST_KEYS = frozenset((
    "role", "previous_receipt_sha256", "metadata_id", "metadata_region",
    "identity_guard", "component",
))
_STAGE = "REQUEST"


class Hold(ValueError):
    pass


def need(ok):
    if not ok:
        raise Hold("ANCESTOR_BOUNDARY_METADATA_HOST_UNVERIFIED")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def exact(raw, pin):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_SOURCE)
    need(hashlib.sha256(raw).hexdigest() == pin)


def _same(value, expected):
    return (
        type(value) is dict and value.keys() == expected.keys()
        and all(type(value[key]) is type(item) and value[key] == item
                for key, item in expected.items())
    )


def _module(name, raw, pin):
    exact(raw, pin)
    need(name not in sys.modules)
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(raw, "<reviewed-boundary-source>", "exec"), module.__dict__)
    return module


def _component_expected(stage=None):
    return {
        "schema": COMPONENT_SCHEMA,
        "state": PASS if stage is None else "HOLD",
        "stage": stage,
        "scope": "FIXED_HOST_COMPONENT_ONLY",
        "physical_runtime": "NO_VERIFICADO",
        "current_binding": "NO_VERIFICADO",
        "installed_source_custody": "NOT_AUTHENTICATED",
        "real_orders_sent": None,
        "paper_mode": None,
        "root_authority": False,
        "repair_authority": False,
        "mutation_authority": False,
        "runtime_authority": False,
        "release_authority": False,
        "automatic_go": False,
        "server_enforced_read_only": False,
    }


def wire(stage=None):
    need(stage is None or (type(stage) is str and stage in HOST_STAGES | TRANSPORT_STAGES))
    return {
        **_component_expected(stage),
        "schema": SCHEMA,
        "role": ROLE,
        "previous_diagnostic_run_id": PREVIOUS_RUN,
        "previous_artifact_id": PREVIOUS_ARTIFACT,
        "previous_artifact_sha256": PREVIOUS_ZIP_SHA,
        "previous_receipt_sha256": PREVIOUS_RECEIPT_SHA,
    }


def component_result(result):
    need(type(result) is dict)
    stage = result.get("stage")
    need(stage is None or (type(stage) is str and stage in COMPONENT_STAGES))
    # Exact scope prevents a local fixture from becoming a host receipt.
    need(_same(result, _component_expected(stage)))
    return wire(stage)


def _observe(request):
    global _STAGE
    _STAGE = "REQUEST"
    need(type(request) is dict and request.keys() == _REQUEST_KEYS)
    need(type(request["role"]) is str and request["role"] == ROLE)
    need(type(request["previous_receipt_sha256"]) is str
         and request["previous_receipt_sha256"] == PREVIOUS_RECEIPT_SHA)

    _STAGE = "MEMORY_SOURCE"
    # Check both exact source byte digests before any source execution.
    exact(request["identity_guard"], IDENTITY_PIN)
    exact(request["component"], COMPONENT_PIN)
    identity = _module("_rc6_boundary_v3_identity", request["identity_guard"], IDENTITY_PIN)
    component = _module("_rc6_boundary_v3_component", request["component"], COMPONENT_PIN)
    need(component.SCHEMA == COMPONENT_SCHEMA and component.STAGES == COMPONENT_STAGES)

    _STAGE = "HOST_IDENTITY"
    expected = identity.validate_expected_identity(request["metadata_id"], request["metadata_region"])
    identity.verify_fixed_account()
    need(identity.verify(*expected) == expected)
    # Authentication completes before the component installs its permanent
    # audit hook; the component has no selectors, caller paths or payload.
    _STAGE = "BOUNDARY_CUT_UNVERIFIED"
    result = component.observe_fixed_after_authenticated_identity()
    _STAGE = "WIRE"
    return component_result(result)


def main():
    # Construct the full bounded wire before writing; if output itself fails,
    # never attempt a second receipt. The transport rejects short/foreign data.
    try:
        result = _observe(globals()["RC6_FIXED_REQUEST"])
        raw = canonical(result)
        need(0 < len(raw) <= MAX_WIRE)
    except BaseException:
        try:
            raw = canonical(wire(_STAGE))
            result = {"state": "HOLD"}
            need(0 < len(raw) <= MAX_WIRE)
        except BaseException:
            return 2
    try:
        written = sys.stdout.buffer.write(raw)
        need(written == len(raw))
        sys.stdout.buffer.flush()
    except BaseException:
        return 2
    return 2 if result["state"] == "HOLD" else 0


if __name__ == "__main__":
    raise SystemExit(main())

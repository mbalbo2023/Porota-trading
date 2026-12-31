"""Strict V3 source envelope and wire parser; NO SSH acquisition/CLI.

The separately authenticated authority must supply row-authenticated source
pins and exact checkout. No receipt or predecessor bytes are host payload.
"""
import json

from scripts import rc6_ancestor_boundary_host_v3 as host
from scripts import rc6_droplet_identity_guard as identity
from scripts import rc6_fci_namespace_transport as prior

ACTOR = "scripts/rc6_ancestor_boundary_host_v3.py"
COMPONENT = "scripts/rc6_ancestor_boundary_metadata_v3.py"
IDENTITY = "scripts/rc6_droplet_identity_guard.py"
SOURCE_PATHS = (ACTOR, COMPONENT, IDENTITY)
MAX_STDIN = prior.MAX_STDIN
MAX_WIRE = host.MAX_WIRE
STAGES = host.TRANSPORT_STAGES


class TransportHold(ValueError):
    def __init__(self, stage):
        self.stage = stage if type(stage) is str and stage in STAGES else "TRANSPORT_SSH_IO"
        super().__init__("ANCESTOR_BOUNDARY_METADATA_" + self.stage + "_UNVERIFIED")


def need(ok, stage):
    if not ok:
        raise TransportHold(stage)


def transport_hold(stage):
    need(type(stage) is str and stage in STAGES, "TRANSPORT_WIRE_VALIDATION")
    return host.wire(stage)


def decode_wire(raw, returncode, *, allow_transport=False):
    stage = "TRANSPORT_WIRE_VALIDATION"
    try:
        need(type(raw) is bytes and 0 < len(raw) <= MAX_WIRE, stage)
        need(type(returncode) is int and returncode in (0, 2), stage)
        need(type(allow_transport) is bool, stage)

        def pairs(items):
            result = {}
            for key, value in items:
                need(key not in result, stage)
                result[key] = value
            return result

        def bad(_):
            raise TransportHold(stage)

        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=bad)
        need(type(result) is dict and host.canonical(result) == raw, stage)
        wanted = result.get("stage")
        if returncode == 0:
            need(wanted is None and host._same(result, host.wire()), stage)
        else:
            stages = host.HOST_STAGES | STAGES if allow_transport else host.HOST_STAGES
            need(type(wanted) is str and wanted in stages, stage)
            need(host._same(result, host.wire(wanted)), stage)
        return result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, OverflowError, RecursionError):
        raise TransportHold(stage) from None


def build_payload(root, source_pins, metadata):
    stage = "TRANSPORT_PAYLOAD"
    try:
        need(type(source_pins) is dict and {ACTOR, COMPONENT} <= source_pins.keys(), stage)
        need(source_pins[COMPONENT] == host.COMPONENT_PIN, stage)
        need(IDENTITY not in source_pins or source_pins[IDENTITY] == host.IDENTITY_PIN, stage)
        need(type(metadata) is tuple and len(metadata) == 2, stage)
        meta_id, meta_region = identity.validate_expected_identity(*metadata)
        # Fixed source paths only, never arbitrary pin-map keys.
        actor = prior.exact_bytes(root, ACTOR, source_pins)
        component = prior.exact_bytes(root, COMPONENT, {COMPONENT: host.COMPONENT_PIN})
        guard = prior.exact_bytes(root, IDENTITY, {IDENTITY: host.IDENTITY_PIN})
        host.exact(component, host.COMPONENT_PIN)
        host.exact(guard, host.IDENTITY_PIN)
        request = {
            "role": host.ROLE,
            "previous_receipt_sha256": host.PREVIOUS_RECEIPT_SHA,
            "metadata_id": meta_id,
            "metadata_region": meta_region,
            "identity_guard": guard,
            "component": component,
        }
        # Exact V2 stdin source envelope technique, stripped to V3 metadata
        # only: no operator intent, pause, runtime, DB, archive or Docker data.
        raw = ("RC6_FIXED_REQUEST = " + repr(request) + "\n").encode() + actor
        need(0 < len(raw) <= MAX_STDIN, stage)
        return raw
    except (ValueError, TypeError, KeyError, AttributeError, OSError, UnicodeError, OverflowError):
        raise TransportHold(stage) from None

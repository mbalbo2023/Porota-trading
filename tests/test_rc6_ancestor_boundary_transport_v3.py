"""V3 new strict parser and fixed source envelope; no live transport."""
import ast
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_ancestor_boundary_host_v3 as host
from scripts import rc6_ancestor_boundary_metadata_v3 as metadata_component
from scripts import rc6_ancestor_boundary_transport_v3 as transport
from scripts import rc6_droplet_identity_guard as identity_guard


def parse(raw, code=2, **kwargs):
    return transport.decode_wire(raw, code, **kwargs)


def source_checkout(directory):
    root = Path(directory)
    pins = {}
    for relative, module in (
        (transport.ACTOR, host), (transport.COMPONENT, metadata_component),
        (transport.IDENTITY, identity_guard),
    ):
        p = root / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        data = Path(module.__file__).read_bytes()
        p.write_bytes(data)
        pins[relative] = hashlib.sha256(data).hexdigest()
    return root, pins


class TransportTests(unittest.TestCase):
    def test_canonical_strict_wire(self):
        for stage in (None, "WIRE", "BOUNDARY_OPERATOR_PRIVATE_MODE"):
            with self.subTest(stage=stage):
                value = host.wire(stage)
                self.assertEqual(parse(host.canonical(value), 0 if stage is None else 2), value)

    def test_wire_rejects_bad_shape_type_canonical_bounds(self):
        for raw, code in (
            (host.canonical(host.wire()), 2),
            (host.canonical(host.wire("WIRE")), 0),
            (host.canonical(host.wire()), False),
            (host.canonical({**host.wire(), "root_authority": 0}), 0),
            (host.canonical({**host.wire(), "paper_mode": "PRODUCTION_PAPER"}), 0),
            (host.canonical({**host.wire(), "real_orders_sent": 0}), 0),
            (host.canonical({**host.wire(), "stage": "BOUNDARY_UNKNOWN_UNVERIFIED", "state": "HOLD"}), 2),
            (host.canonical({**host.wire(), "scope": "FIXTURE_ONLY"}), 0),
            (host.canonical({**host.wire(), "previous_receipt_sha256": "a" * 64}), 0),
            (host.canonical(host.wire()) + b"\n", 0),
            (b'{"stage":null,"stage":null}', 0),
            (b'{"value":NaN}', 0),
            (b'\xff', 0),
            (b"x" * (host.MAX_WIRE + 1), 0),
        ):
            with self.subTest(raw=raw[:100], code=code):
                with self.assertRaisesRegex(transport.TransportHold, "WIRE_VALIDATION"):
                    parse(raw, code)

    def test_transport_only_failure_cannot_be_remote_component(self):
        raw = host.canonical(transport.transport_hold("TRANSPORT_SSH_IO"))
        with self.assertRaisesRegex(transport.TransportHold, "WIRE_VALIDATION"):
            parse(raw)
        with self.assertRaisesRegex(transport.TransportHold, "WIRE_VALIDATION"):
            parse(raw, allow_transport=1)
        self.assertEqual(parse(raw, allow_transport=True), host.wire("TRANSPORT_SSH_IO"))
        with self.assertRaisesRegex(transport.TransportHold, "WIRE_VALIDATION"):
            transport.transport_hold("WIRE")

    def test_build_fixed_source_envelope_no_business_bytes(self):
        with tempfile.TemporaryDirectory(prefix="rc6-v3-envelope-") as directory:
            root, pins = source_checkout(directory)
            # Unrelated row pins never read.
            pins["not-a-source/fixture"] = "a" * 64
            raw = transport.build_payload(root, pins, ("123456", "fixture1"))
            envelope, actor = raw.split(b"\n", 1)
            self.assertEqual(actor, (root / transport.ACTOR).read_bytes())
            self.assertLessEqual(len(raw), transport.MAX_STDIN)
            name, value = envelope.decode().split(" = ", 1)
            request = ast.literal_eval(value)
            self.assertEqual(name, "RC6_FIXED_REQUEST")
            self.assertEqual(set(request), {
                "role", "previous_receipt_sha256", "metadata_id", "metadata_region",
                "identity_guard", "component",
            })
            self.assertEqual(request["previous_receipt_sha256"], host.PREVIOUS_RECEIPT_SHA)
            self.assertEqual(request["identity_guard"], (root / transport.IDENTITY).read_bytes())
            self.assertEqual(request["component"], (root / transport.COMPONENT).read_bytes())

    def test_build_tamper_and_malformed_source_fails_closed(self):
        for bad in ("actor", "component", "identity", "identity-pin", "symlink",
                    "hardlink", "invalid-selector", "selector-type", "missing-pin", "overbound"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory(prefix="rc6-v3-red-") as directory:
                root, pins = source_checkout(directory)
                selectors = ("123456", "fixture1")
                if bad in ("actor", "component", "identity"):
                    path = {"actor": transport.ACTOR, "component": transport.COMPONENT,
                            "identity": transport.IDENTITY}[bad]
                    (root / path).write_bytes(b"altered")
                elif bad == "identity-pin":
                    pins[transport.IDENTITY] = "a" * 64
                elif bad == "symlink":
                    p = root / transport.ACTOR
                    q = p.with_name("copy")
                    p.rename(q)
                    p.symlink_to(q)
                elif bad == "hardlink":
                    p = root / transport.ACTOR
                    p.with_name("alias").hardlink_to(p)
                elif bad == "invalid-selector":
                    selectors = ("123456\n", "fixture1")
                elif bad == "selector-type":
                    selectors = ["123456", "fixture1"]
                elif bad == "missing-pin":
                    del pins[transport.ACTOR]
                bound = 1 if bad == "overbound" else transport.MAX_STDIN
                with patch.object(transport, "MAX_STDIN", bound):
                    with self.assertRaisesRegex(transport.TransportHold, "TRANSPORT_PAYLOAD"):
                        transport.build_payload(root, pins, selectors)

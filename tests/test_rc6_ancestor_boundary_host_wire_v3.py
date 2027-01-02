"""New V3 host/component composition; no live selectors, host or network."""
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from scripts import rc6_ancestor_boundary_host_v3 as host
from scripts import rc6_ancestor_boundary_metadata_v3 as metadata
from scripts import rc6_ancestor_boundary_transport_v3 as transport
from scripts import rc6_droplet_identity_guard as identity

HOST_BYTES = Path(host.__file__).read_bytes()
COMPONENT_BYTES = Path(metadata.__file__).read_bytes()
GUARD_BYTES = Path(identity.__file__).read_bytes()


def request():
    return {
        "role": host.ROLE,
        "previous_receipt_sha256": host.PREVIOUS_RECEIPT_SHA,
        "metadata_id": "123456",
        "metadata_region": "fixture1",
        "identity_guard": GUARD_BYTES,
        "component": COMPONENT_BYTES,
    }


class HostCompositionTests(unittest.TestCase):
    def test_component_categorical_scope_and_enum_are_exact(self):
        self.assertEqual(metadata.STAGES, host.COMPONENT_STAGES)
        self.assertEqual(host.component_result(metadata.receipt()), host.wire())
        for stage in metadata.STAGES:
            with self.subTest(stage=stage):
                self.assertEqual(host.component_result(metadata.receipt(stage)), host.wire(stage))
        wire = host.wire()
        self.assertEqual(wire["physical_runtime"], "NO_VERIFICADO")
        self.assertEqual(wire["current_binding"], "NO_VERIFICADO")
        self.assertIsNone(wire["paper_mode"])
        self.assertIsNone(wire["real_orders_sent"])
        for key in (
            "root_authority", "repair_authority", "mutation_authority", "runtime_authority",
            "release_authority", "automatic_go", "server_enforced_read_only",
        ):
            self.assertIs(wire[key], False)

    def test_component_promotion_rejected(self):
        for change in (
            {"scope": "FIXTURE_ONLY"},
            {"real_orders_sent": 0},
            {"paper_mode": "PRODUCTION_PAPER"},
            {"automatic_go": 0},
            {"runtime_authority": True},
            {"physical_runtime": "VALIDADO_RUNTIME"},
            {"stage": "TRANSPORT_SSH_IO", "state": "HOLD"},
            {"new_field": "arbitrary"},
        ):
            with self.subTest(change=change), self.assertRaises(host.Hold):
                host.component_result({**metadata.receipt(), **change})

    def test_source_request_red_before_execution(self):
        for change in (
            {"payload": b"fixture"},
            {"previous_receipt_sha256": "a" * 64},
            {"identity_guard": b"altered"},
            {"component": b"altered"},
        ):
            with self.subTest(change=change), patch.object(host, "_module") as skipped:
                with self.assertRaises(host.Hold):
                    host._observe({**request(), **change})
                skipped.assert_not_called()

    def test_identity_completed_before_component_observation(self):
        for identity_ok in (True, False):
            events = []
            def verified_account():
                events.append("account")
            def verify(expected_id, region):
                events.append("metadata")
                if not identity_ok:
                    raise ValueError("synthetic private rejection")
                return expected_id, region
            def observe():
                events.append("observe")
                return metadata.receipt("BOUNDARY_CUT_METADATA_DRIFT")
            mock_identity = types.SimpleNamespace(
                validate_expected_identity=identity.validate_expected_identity,
                verify_fixed_account=verified_account, verify=verify,
            )
            mock_component = types.SimpleNamespace(
                SCHEMA=metadata.SCHEMA, STAGES=metadata.STAGES,
                observe_fixed_after_authenticated_identity=observe,
            )
            def load(name, raw, pin):
                return mock_identity if name.endswith("_identity") else mock_component
            with self.subTest(identity_ok=identity_ok), patch.object(host, "_module", side_effect=load):
                if identity_ok:
                    self.assertEqual(host._observe(request()), host.wire("BOUNDARY_CUT_METADATA_DRIFT"))
                    self.assertEqual(events, ["account", "metadata", "observe"])
                else:
                    with self.assertRaises(ValueError):
                        host._observe(request())
                    self.assertEqual(events, ["account", "metadata"])
                    self.assertEqual(host._STAGE, "HOST_IDENTITY")

    def test_permanent_audit_fd_scope_and_wire_output_on_fixture_rejection(self):
        # Isolated synthetic root intentionally lacks HOME_PARENT. No real
        # host paths/socket. Prove final wire with the permanent hook active.
        child = r'''
import os,sys,types
host=types.ModuleType("host")
exec(compile(HOST_BYTES,"<host-wire>","exec"),host.__dict__)
component=host._module("_rc6_test_component",COMPONENT_BYTES,host.COMPONENT_PIN)
# Hosted CI fixture UID can differ from the fixed physical UID. Demonstrate
# the unmodified account guard fails closed first, then adjust ONLY this
# synthetic fixture instance so FD/audit/wire composition is portable.
assert os.getuid()==os.geteuid() and os.getgid()==os.getegid()
root_fd=os.open(FIXTURE,component.DIR_FLAGS)
if (os.getuid(),os.getgid())!=(component.UID,component.GID):
    refused=component.observe_local_fixture(root_fd)
    assert refused["stage"]=="BOUNDARY_IDENTITY_FD_SCOPE"
    assert refused["scope"]=="FIXTURE_ONLY"
    component.UID,component.GID=os.getuid(),os.getgid()
    component.LOGIN_OWNER=(component.UID,component.GID)
original_open=os.open
opened=[root_fd]
def track_open(*args,**kwargs):
    fd=original_open(*args,**kwargs)
    opened.append(fd)
    return fd
os.open=track_open
result=component.observe_local_fixture(root_fd)
assert result["scope"]=="FIXTURE_ONLY"
assert result["stage"]=="BOUNDARY_HOME_PARENT_ABSENT",result
for fd in set(opened):
    try:os.fstat(fd)
    except OSError:pass
    else:raise AssertionError("owned descriptor leaked")
try:sys.audit("socket.__new__")
except component.Hold:pass
else:raise AssertionError("audit ceased before wire")
host.RC6_FIXED_REQUEST={}
def reject_fixture(_):
    host._STAGE="WIRE"
    return host.component_result(result)
host._observe=reject_fixture
raise SystemExit(host.main())
'''
        with tempfile.TemporaryDirectory(prefix="rc6-v3-wire-") as fixture:
            p = subprocess.run(
                [sys.executable, "-I", "-B", "-S", "-"],
                input=(f"HOST_BYTES={HOST_BYTES!r}\nCOMPONENT_BYTES={COMPONENT_BYTES!r}\n"
                       f"FIXTURE={fixture!r}\n" + child).encode(),
                capture_output=True, timeout=8,
            )
        self.assertEqual(p.stderr, b"", p.stderr.decode(errors="replace"))
        self.assertEqual(p.returncode, 2)
        self.assertEqual(transport.decode_wire(p.stdout, 2), host.wire("WIRE"))

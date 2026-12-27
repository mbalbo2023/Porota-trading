"""Neutral wire hashing preserves historical proof; IOL owns all active reads."""
from pathlib import Path
import os
import subprocess
import sys
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class NeutralIOLReceiptBoundaryTest(TestCase):
    def test_exact_c4668a47_wire_hashes_and_archival_compatibility(self):
        from rc6_readonly_unix_transport import _canonical_bytes, _sha
        # The archived pure local serializer still exposes its original API.
        # These literal digest sentinels were computed from its actual
        # c4668a47 definitions, before the neutral extraction.
        from rc6_ppi_shared_feed import _canonical_bytes as archived_bytes, _sha as archived_sha

        fixtures = (
            ({}, "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"),
            ({"símbolo": "AL30", "tipo": "BONOS",
              "depth": {"bids": [{"price": 99.125, "size": 12}],
                        "asks": [{"price": 99.3, "size": 40}]}},
             "33f0ffd0f89b7a53771cb7e77903a2e1bcc0907ecf0d65321ab92e2632bb4116"),
            ([None, False, 1.2, "ñ", {"z": 1, "a": 2}],
             "3a9aea70d1ba11113cc4bcb5b96d8bbed5bed1db1d17423c84dc7a7d2c2517fe"),
            ({"asset": {"currency": "USD"}, "session_fingerprint": "a" * 64},
             "98a753ac0dc3c12d432fbca4ec84739cf5c44d544703b3a51b9c49f28221e2ff"),
        )
        for data, expected in fixtures:
            with self.subTest(expected=expected):
                self.assertEqual(_canonical_bytes(data), archived_bytes(data))
                self.assertEqual(_sha(data), expected)
                self.assertEqual(archived_sha(data), expected)
        for encode in (_canonical_bytes, _sha, archived_bytes, archived_sha):
            with self.assertRaises(ValueError):
                encode({"value": float("nan")})

    def test_iol_native_import_and_receipt_boundary_without_archived_module(self):
        # A fresh interpreter makes any eager/lazy retired import a hard
        # failure, even when this pytest worker has imported archived fixtures.
        script = r'''
import importlib.abc
import sys
from types import ModuleType

class DenyArchivedProvider(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith(("rc6_ppi_", "ppi_client", "signalrcore")):
            raise AssertionError("RETIRED_PROVIDER_IMPORT_FORBIDDEN:" + fullname)

sys.meta_path.insert(0, DenyArchivedProvider())
from rc6_readonly_unix_transport import _sha
import rc6_iol_reference_inventory as inventory
import rc6_fixed_income_iol_evidence
import rc6_fixed_income_sale_authority as sale

# Real native inventory verification; mutation invalidates the exact receipt.
record = {"provider":"IOL_REST", "consumer":"collector", "method":"get_asset_info",
          "arguments":{"symbol":"AL30","market":"BCBA"}, "session_generation":"a"*64,
          "payload":{"symbol":"AL30"}, "received_at":"2026-12-18T12:00:00-03:00"}
record["receipt_sha256"] = _sha(record)
assert inventory.native_receipt(record, "AL30")[1] == record["payload"]
record["payload"]["symbol"] = "AL31"
try:
    inventory.native_receipt(record, "AL30")
except ValueError as error:
    assert str(error) == "IOL_CATALOG_RECEIPT_INVALID"
else:
    raise AssertionError("ALTERED_RECEIPT_ACCEPTED")

# The native branch owns dispatch; the economic parser is tested separately.
called = []
sale.iol_native_book_fields = lambda receipt, identity: called.append((receipt, identity)) or {"bound":True}
identity = ("AL30","BONOS","BYMA","ARS","A-24HS")
assert sale.native_book_fields({"source":"IOL_REST","consumer":"exit_reader"}, identity) == {"bound":True}
try:
    sale.native_book_fields({"source":"IOL_REST","consumer":"scanner"}, identity)
except ValueError as error:
    assert str(error) == "FI_IOL_BOOK_NOT_EXIT_READER"
else:
    raise AssertionError("SCANNER_BOOK_GRANTED_EXIT_AUTHORITY")
assert len(called) == 1

# Unknown/malformed input must fail before loading the archived schema.
for receipt in (None, {}, {"source":"UNKNOWN"}):
    try:
        sale.native_book_fields(receipt, identity)
    except ValueError as error:
        assert str(error) == "FI_MARKET_SALE_NATIVE_BOOK_INVALID"
    else:
        raise AssertionError("UNBOUND_NATIVE_BOOK_ACCEPTED")

# An archived price observation may be preserved, but cannot acquire a
# second market book from that old owner in an active IOL release.
for source in ("PPI", "UNKNOWN"):
    try:
        sale._read_first_book2("/not-a-live-database", {"book1":{"source":source}}, None, None)
    except ValueError as error:
        assert str(error) == "FI_MARKET_SALE_ACTIVE_PROVIDER_MISMATCH"
    else:
        raise AssertionError("RETIRED_MARKET_READ_ACCEPTED")

# Fake local client only to exercise the dispatch boundary without a provider.
gateway = ModuleType("rc6_iol_market_gateway")
class IOLGatewayClient:
    def __init__(self, *, socket_path, timeout_seconds):
        assert socket_path == "/synthetic-iol-gateway" and timeout_seconds == 2
    def owner_status(self):
        return {"owner":"synthetic"}
    def first_sale_book2(self, book, *, cutoff_at, cutoff_ns):
        assert book == {"source":"IOL_REST"}
        assert cutoff_at == "fixture-cutoff" and cutoff_ns == 42
        return {"read":"synthetic"}
gateway.IOLGatewayClient = IOLGatewayClient
gateway.iol_gateway_socket_path = lambda _: "/synthetic-iol-gateway"
sys.modules["rc6_iol_market_gateway"] = gateway
assert sale._read_first_book2("fixture-db", {"book1":{"source":"IOL_REST"}},
                             "fixture-cutoff", 42) == {"read":"synthetic"}
assert not any(name.startswith(("rc6_ppi_", "ppi_client", "signalrcore")) for name in sys.modules)
print("IOL_RECEIPT_BOUNDARY_PASS")
'''
        env = dict(os.environ, POROTA_RC6_MARKET_PROVIDER="IOL_REST", PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(result.stdout.strip(), "IOL_RECEIPT_BOUNDARY_PASS")

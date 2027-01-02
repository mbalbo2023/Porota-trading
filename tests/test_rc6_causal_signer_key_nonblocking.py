"""Real local Linux filesystem regressions for the independent PAPER signer."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from rc6_paper_causal_decision_receipt import _private_ed25519_key


class TestCausalSignerKeyNonblocking(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.path = self.root / "signer"
        self.signer = Ed25519PrivateKey.generate()
        self.raw = self.signer.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
            serialization.NoEncryption())

    def write_key(self, raw=None, mode=0o600):
        self.path.write_bytes(self.raw if raw is None else raw)
        self.path.chmod(mode)

    def test_public_observer_rejects_fifo_with_no_peer_before_opening_db(self):
        os.mkfifo(self.path, mode=0o600)
        # No writer ever opens this FIFO. A subprocess isolates the regression
        # and the timeout reaps the buggy process rather than hanging CI.
        db = self.root / "db"
        program = """
import json
import sys
from pathlib import Path
from rc6_paper_causal_decision_receipt import attest_after_commit
print(json.dumps(attest_after_commit(
    Path(sys.argv[1]), decision_key="PAPER_TEST_ONLY",
    signing_key_path=Path(sys.argv[2]),
    expected_release_sha256="a" * 64)))
"""
        result = subprocess.run(
            [sys.executable, *(["-O"] if sys.flags.optimize else []), "-c",
             program, str(db), str(self.path)],
            capture_output=True, text=True, check=True, timeout=5)
        proof = json.loads(result.stdout)
        self.assertEqual(proof["reason"], "CAUSAL_SIGNER_PRIVATE_KEY_PERMISSION_HOLD")
        self.assertEqual(proof["state"], "NO_VERIFICADO")
        self.assertIs(proof["signature_created"], False)
        self.assertIs(proof["fill_accredited"], False)
        self.assertEqual(proof["real_orders_sent"], 0)
        self.assertFalse(db.exists())

    def test_regular_private_key_same_signature(self):
        self.write_key()
        message = b"synthetic PAPER-only regression"
        loaded = _private_ed25519_key(self.path)
        self.assertEqual(loaded.sign(message), self.signer.sign(message))
        self.signer.public_key().verify(loaded.sign(message), message)

    def test_group_readable_key_still_holds(self):
        self.write_key(mode=0o640)
        with self.assertRaisesRegex(ValueError, "CAUSAL_SIGNER_PRIVATE_KEY_PERMISSION_HOLD"):
            _private_ed25519_key(self.path)

    def test_hard_link_still_holds(self):
        self.write_key()
        os.link(self.path, self.root / "second")
        with self.assertRaisesRegex(ValueError, "CAUSAL_SIGNER_PRIVATE_KEY_PERMISSION_HOLD"):
            _private_ed25519_key(self.path)

    def test_symbolic_link_still_holds(self):
        self.write_key()
        link = self.root / "link"
        link.symlink_to(self.path)
        with self.assertRaises(OSError):
            _private_ed25519_key(link)

    def test_under_and_oversized_keys_still_hold(self):
        for size in (0, 31, 33, 4096):
            with self.subTest(size=size):
                self.write_key(raw=b"x" * size)
                with self.assertRaisesRegex(ValueError, "CAUSAL_SIGNER_PRIVATE_KEY_FORMAT_HOLD"):
                    _private_ed25519_key(self.path)


if __name__ == "__main__":
    unittest.main()

"""Synthetic fixture tests only: no access to physical or protected runtime."""
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "scripts/rc6_ancestor_mode_metadata.py"
SPEC = importlib.util.spec_from_file_location("rc6_ancestor_mode_metadata_under_test", MODULE)
mode = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mode)


class TestAncestorMode(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name) / "fixture-root"
        root.mkdir(mode=0o700)
        self.root = root
        self.paths = {"ROOT": root}
        path = root
        for name, category in mode.CHAIN:
            path = path / name
            path.mkdir(mode=0o700)
            self.paths[category] = path
        # Never opened: deliberately not a valid current manifest.
        (path / "current.json").write_bytes(b"UNTRUSTED CONTENT NEVER EXPORT")

    def observe(self):
        try:
            return mode._walk_fixed_chain(self.root)
        except mode._Hold as exc:
            return mode._wire("HOLD", category=exc.category, reason=exc.reason)

    def assert_safe_wire(self, receipt):
        self.assertEqual(receipt["current_binding"], "NO_VERIFICADO")
        self.assertIsNone(receipt["real_orders_sent"])
        self.assertFalse(receipt["server_enforced_read_only"])
        for key in ("mutation_authority", "repair_authority", "release_authority", "automatic_go"):
            self.assertIs(receipt[key], False)
        self.assertNotIn(str(self.root), repr(receipt))
        self.assertNotIn("UNTRUSTED CONTENT", repr(receipt))
        self.assertNotIn("current.json", repr(receipt))

    def test_clean_chain_is_not_installed_source_success(self):
        receipt = self.observe()
        self.assertEqual(receipt["state"], "NO_UNSAFE_ANCESTOR_OBSERVED")
        self.assertIsNone(receipt["ancestor_category"])
        self.assertIsNone(receipt["write_class"])
        self.assertEqual(receipt["installed_source_custody"], "NOT_AUTHENTICATED")
        self.assert_safe_wire(receipt)

    def test_every_category_and_write_class(self):
        for category, path in self.paths.items():
            for bits, expected in ((0o020, "GROUP_WRITE"), (0o002, "OTHER_WRITE"),
                                   (0o022, "GROUP_AND_OTHER_WRITE")):
                with self.subTest(category=category, bits=bits):
                    path.chmod(0o700 | bits)
                    try:
                        receipt = self.observe()
                        self.assertEqual(receipt["state"], "UNSAFE_ANCESTOR_OBSERVED")
                        self.assertEqual(receipt["ancestor_category"], category)
                        self.assertEqual(receipt["write_class"], expected)
                        self.assert_safe_wire(receipt)
                    finally:
                        path.chmod(0o700)

    def test_never_descend_past_insecure_ancestor_even_if_later_missing(self):
        self.paths["LOCAL"].chmod(0o720)
        last = self.paths["STATE"]
        (last / "current.json").unlink()
        last.rmdir()
        original = mode.os.open
        opened = []
        flags = mode._flags()
        def observing_open(name, actual, *, dir_fd=None):
            self.assertEqual(actual, flags)
            opened.append(name)
            return original(name, actual, dir_fd=dir_fd)
        with patch.object(mode, "_flags", return_value=flags), patch.object(mode.os, "open", observing_open):
            receipt = self.observe()
        self.assertEqual(opened, [self.root, "home", "porotaadmin", ".local"])
        self.assertEqual(receipt["ancestor_category"], "LOCAL")
        self.assertEqual(receipt["write_class"], "GROUP_WRITE")

    def test_symlink_not_followed(self):
        target = self.paths["LOCAL"].with_name("absent-or-foreign")
        self.paths["LOCAL"].rename(target)
        self.paths["LOCAL"].symlink_to(target, target_is_directory=True)
        receipt = self.observe()
        self.assertEqual(receipt["state"], "HOLD")
        self.assertEqual(receipt["reason"], "ANCESTOR_ALIAS")
        self.assertEqual(receipt["ancestor_category"], "LOCAL")
        self.assert_safe_wire(receipt)

    def test_nondirectory_is_rejected(self):
        p = self.paths["STATE"]
        (p / "current.json").unlink()
        p.rmdir()
        p.write_bytes(b"foreign data")
        receipt = self.observe()
        self.assertEqual(receipt["reason"], "ANCESTOR_KIND")
        self.assertEqual(receipt["ancestor_category"], "STATE")

    def test_mode_drift_rejected(self):
        original = mode._descriptor
        triggered = False
        def unstable(fd, category):
            nonlocal triggered
            result = original(fd, category)
            if category == "HOME" and not triggered:
                self.paths["HOME"].chmod(0o720)
                triggered = True
            return result
        with patch.object(mode, "_descriptor", side_effect=unstable):
            receipt = self.observe()
        self.assertTrue(triggered)
        self.assertEqual(receipt["state"], "HOLD")
        self.assertEqual(receipt["reason"], "ANCESTOR_DRIFT")
        self.assertEqual(receipt["ancestor_category"], "HOME")
        self.assertIsNone(receipt["write_class"])

    def test_name_replacement_drift_rejected(self):
        original = mode._descriptor
        triggered = False
        def replaced(fd, category):
            nonlocal triggered
            result = original(fd, category)
            if category == "LOCAL_STATE" and not triggered:
                path = self.paths["LOCAL_STATE"]
                path.rename(path.with_name("state-replaced"))
                path.mkdir(mode=0o700)
                triggered = True
            return result
        with patch.object(mode, "_descriptor", side_effect=replaced):
            receipt = self.observe()
        self.assertTrue(triggered)
        self.assertEqual(receipt["state"], "HOLD")
        self.assertEqual(receipt["reason"], "ANCESTOR_DRIFT")
        self.assertIsNone(receipt["write_class"])

    def test_account_gate_public_entrypoint_with_untrusted_identity(self):
        account = SimpleNamespace(pw_uid=1000, pw_name="porotaadmin", pw_dir=mode.HOME)
        cases = ((0, 0, account), (1000, 0, account), (1001, 1001, account),
                 (1000, 1000, SimpleNamespace(pw_uid=1001, pw_name="porotaadmin", pw_dir=mode.HOME)),
                 (1000, 1000, SimpleNamespace(pw_uid=1000, pw_name="other", pw_dir=mode.HOME)),
                 (1000, 1000, SimpleNamespace(pw_uid=1000, pw_name="porotaadmin", pw_dir=str(self.root))))
        for uid, euid, candidate in cases:
            with self.subTest(uid=uid, euid=euid, account=candidate):
                with patch.object(mode.os, "getuid", return_value=uid), patch.object(mode.os, "geteuid", return_value=euid), \
                        patch.object(mode.pwd, "getpwuid", return_value=candidate), patch.object(mode, "_walk_fixed_chain") as walk:
                    receipt = mode.observe_current_ancestor_mode()
                self.assertEqual(receipt["reason"], "ACCOUNT_UNVERIFIED")
                self.assertEqual(receipt["state"], "HOLD")
                walk.assert_not_called()

    def test_public_entrypoint_can_only_select_literal_root(self):
        account = SimpleNamespace(pw_uid=1000, pw_name="porotaadmin", pw_dir=mode.HOME)
        witness = {"test_only": True}
        with patch.object(mode.os, "getuid", return_value=1000), patch.object(mode.os, "geteuid", return_value=1000), \
                patch.object(mode.pwd, "getpwuid", return_value=account), patch.object(mode, "_walk_fixed_chain", return_value=witness) as walk:
            self.assertIs(mode.observe_current_ancestor_mode(), witness)
        walk.assert_called_once_with("/")
        with self.assertRaises(TypeError):
            mode.observe_current_ancestor_mode(self.root)

    def test_private_raw_errors_cannot_escape(self):
        account = SimpleNamespace(pw_uid=1000, pw_name="porotaadmin", pw_dir=mode.HOME)
        with patch.object(mode.os, "getuid", return_value=1000), patch.object(mode.os, "geteuid", return_value=1000), \
                patch.object(mode.pwd, "getpwuid", return_value=account), patch.object(mode, "_walk_fixed_chain", side_effect=RuntimeError(str(self.root))):
            receipt = mode.observe_current_ancestor_mode()
        self.assertEqual(receipt["reason"], "INTERNAL_UNVERIFIED")
        self.assert_safe_wire(receipt)


if __name__ == "__main__":
    unittest.main()

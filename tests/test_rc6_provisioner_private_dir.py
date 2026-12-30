"""New generic provisioner custody: no host repairs or runtime dispatch."""
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from scripts import porota_rootless_host as host


class ProvisionerPrivateDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.before = self.identity(self.root)

    @staticmethod
    def identity(path):
        s = path.stat()
        return s.st_dev, s.st_ino, s.st_uid, s.st_gid, s.st_mode

    def test_group_writable_umask_all_missing_levels_private_and_reentry_unchanged(self):
        old = os.umask(0o002)
        try:
            path = self.root / ".local/state/porota-rc6"
            with patch.object(host.os, "fchmod", side_effect=AssertionError("no repairs")), \
                 patch.object(host.os, "chmod", side_effect=AssertionError("no repairs")):
                self.assertEqual(host.private_dir(path), path)
                levels = (path, path.parent, path.parent.parent)
                self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in levels], [0o700]*3)
                before = [(self.identity(p), p.stat().st_ctime_ns) for p in levels]
                self.assertEqual(host.private_dir(path), path)
                self.assertEqual(before, [(self.identity(p), p.stat().st_ctime_ns) for p in levels])
        finally:
            os.umask(old)
        self.assertEqual(self.before, self.identity(self.root))

    def test_existing_readable_outer_ancestor_and_private_target_preserved(self):
        outer = self.root / "outer"
        outer.mkdir(mode=0o755)
        outer.chmod(0o755)
        before = self.identity(outer)
        target = outer / "existing"
        target.mkdir(mode=0o700)
        target_before = self.identity(target)
        self.assertEqual(host.private_dir(target), target)
        self.assertEqual(self.identity(outer), before)
        self.assertEqual(self.identity(target), target_before)

    def test_existing_group_writable_parent_fails_before_mutation(self):
        parent = self.root / "state"
        parent.mkdir(mode=0o775)
        parent.chmod(0o775)
        before = self.identity(parent)
        with patch.object(host.os, "chmod", side_effect=AssertionError("no repairs")), \
             patch.object(host.os, "fchmod", side_effect=AssertionError("no repairs")), \
             self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(parent / "porota-rc6")
        self.assertEqual(self.identity(parent), before)
        self.assertEqual(list(parent.iterdir()), [])

    def test_existing_nonprivate_target_rejected_without_repair(self):
        target = self.root / "target"
        target.mkdir(mode=0o755)
        target.chmod(0o755)
        before = self.identity(target)
        with self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(target)
        self.assertEqual(self.identity(target), before)

    def test_arbitrary_sticky_world_writable_ancestor_is_not_trusted(self):
        parent = self.root / "unsafe"
        parent.mkdir(mode=0o700)
        parent.chmod(0o1777)
        before = self.identity(parent)
        with self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(parent / "child")
        self.assertEqual(self.identity(parent), before)
        self.assertEqual(list(parent.iterdir()), [])

    def test_symlink_ancestor_is_never_followed(self):
        actual = self.root / "actual"
        actual.mkdir(mode=0o700)
        alias = self.root / "alias"
        alias.symlink_to(actual, target_is_directory=True)
        with self.assertRaisesRegex(host.Hold, "PATH_ALIAS"):
            host.private_dir(alias / "child")
        self.assertEqual(list(actual.iterdir()), [])

    def test_real_alias_swap_after_old_precheck_never_creates_in_alias(self):
        parent = self.root / "parent"
        parent.mkdir(mode=0o700)
        actual = self.root / "actual"
        actual.mkdir(mode=0o700)
        original = host.no_alias
        def swap_after_precheck(path):
            result = original(path)
            parent.rename(self.root / "old-parent")
            parent.symlink_to(actual, target_is_directory=True)
            return result
        with patch.object(host, "no_alias", side_effect=swap_after_precheck), \
             self.assertRaisesRegex(host.Hold, "PATH_ALIAS"):
            host.private_dir(parent / "child")
        self.assertEqual(list(actual.iterdir()), [])
        self.assertEqual(list((self.root / "old-parent").iterdir()), [])

    def test_symlink_substitution_after_no_alias_before_open_holds(self):
        parent = self.root / "parent"
        parent.mkdir(mode=0o700)
        actual = self.root / "actual"
        actual.mkdir(mode=0o700)
        original = host.os.open
        def change_at_open(name, flags, *args, **kwargs):
            if name == "parent" and kwargs.get("dir_fd") is not None:
                parent.rename(self.root / "old-parent")
                parent.symlink_to(actual, target_is_directory=True)
            return original(name, flags, *args, **kwargs)
        with patch.object(host.os, "open", side_effect=change_at_open), \
             self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(parent / "child")
        self.assertEqual(list(actual.iterdir()), [])
        self.assertEqual(list((self.root / "old-parent").iterdir()), [])

    def test_ancestor_inode_swap_after_open_detected_before_descendant_create(self):
        parent = self.root / "parent"
        parent.mkdir(mode=0o700)
        original = host.os.stat
        swapped = False
        def change_at_lookup(name, *args, **kwargs):
            nonlocal swapped
            if name == "child" and kwargs.get("dir_fd") is not None and not swapped:
                swapped = True
                parent.rename(self.root / "old-parent")
                parent.mkdir(mode=0o700)
            return original(name, *args, **kwargs)
        with patch.object(host.os, "stat", side_effect=change_at_lookup), \
             self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(parent / "child")
        self.assertTrue(swapped)
        self.assertEqual(list(parent.iterdir()), [])
        self.assertEqual(list((self.root / "old-parent").iterdir()), [])

    def test_concurrent_creation_after_missing_lookup_is_not_blessed(self):
        target = self.root / "target"
        original = host.os.mkdir
        def race(name, mode=0o777, *, dir_fd=None):
            if name == "target" and dir_fd is not None:
                original(name, mode=0o700, dir_fd=dir_fd)
            return original(name, mode=mode, dir_fd=dir_fd)
        with patch.object(host.os, "mkdir", side_effect=race), \
             self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(target)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
        self.assertEqual(host.private_dir(target), target)

    def test_foreign_owner_is_rejected_without_filesystem_mutation(self):
        parent = self.root / "parent"
        parent.mkdir(mode=0o700)
        original = host.os.fstat
        key = self.identity(parent)[:2]
        def foreign(fd):
            result = original(fd)
            if (result.st_dev, result.st_ino) == key:
                fields = list(result)
                fields[4] = result.st_uid + 1
                return os.stat_result(fields)
            return result
        with patch.object(host.os, "fstat", side_effect=foreign), \
             self.assertRaisesRegex(host.Hold, "PRIVATE_DIRECTORY_REQUIRED"):
            host.private_dir(parent / "child")
        self.assertEqual(list(parent.iterdir()), [])



class ProvisionerSourceCustodyTests(unittest.TestCase):
    @staticmethod
    def inputs():
        import json
        from scripts import rc6_workflow_authority_guard as guard
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "ops/policy/retired-workflows.json").read_bytes())
        return root, manifest, guard

    def test_exact_source_pins_and_predecessors(self):
        root, manifest, guard = self.inputs()
        custody = guard.provisioner_custody
        opts = guard._provisioner_custody_validation(managed=True)
        row, old = custody.validate_row(manifest, **opts)
        current = custody.effective_pins(old, row)
        self.assertEqual({p for p in old if old[p] != current[p]}, custody.TRANSITION)
        self.assertTrue(all(row[k] is False for k in custody.FALSE_FIELDS))
        pins = manifest[custody.PREVIOUS_ACCESS]["current_bounded_files_sha256"]
        effective = custody.bounded_effective_pins(root, manifest, pins, **opts)
        self.assertEqual({p for p in pins if pins[p] != effective[p]}, {custody.HOST})
        self.assertFalse(guard.verify(root)["release_admission"])

    def test_invalid_successor_even_if_rehashed(self):
        from copy import deepcopy
        root, manifest, guard = self.inputs()
        c = guard.provisioner_custody
        for defect in ("authority", "old_host", "old_catalog", "old_access", "old_actor", "arbitrary"):
            altered = deepcopy(manifest)
            row = altered[c.REVISION]
            if defect == "authority":
                row["existing_directory_repair_authority"] = True
            elif defect == "old_host":
                row["prior_host_sha256"] = "1"*64
            elif defect == "old_catalog":
                row["prior_catalog_files_sha256"][next(iter(c.TRANSITION))] = "1"*64
            elif defect == "old_access":
                altered[c.PREVIOUS_ACCESS]["automatic_go"] = True
            elif defect == "old_actor":
                altered[c.ancestor.REVISION]["automatic_go"] = True
            else:
                row["current_catalog_files_sha256"]["scripts/arbitrary.py"] = "1"*64
            opts = guard._provisioner_custody_validation(managed=True)
            opts["expected_revision_sha256"] = c.ancestor.a386.first.digest_row(row)
            with self.subTest(defect=defect), self.assertRaises(c.Hold):
                c.validate_row(altered, **opts)

    def test_missing_row_and_stage_fail_closed(self):
        root, manifest, guard = self.inputs()
        custody = guard.provisioner_custody
        with self.assertRaises(custody.Hold):
            custody.validate_row(manifest, **guard._provisioner_custody_validation(managed=False))
        del manifest[custody.REVISION]
        with self.assertRaises(custody.Hold):
            custody.validate_row(manifest, **guard._provisioner_custody_validation(managed=True))


if __name__ == "__main__":
    unittest.main()

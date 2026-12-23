"""Synthetic kernel and procfs fixtures. No file lock or remote connection is acquired."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.dashboard_audit_236 import lock_holders_318 as probe


TARGET = (8, 255, 100)
READ = "2: FLOCK ADVISORY READ 41 08:ff:100 0 EOF"
WRITE = "5: FLOCK ADVISORY WRITE 73 08:ff:100 0 EOF"
WAIT = "5: -> FLOCK ADVISORY WRITE 77 08:ff:100 0 EOF"


@contextmanager
def account_workspace():
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary) / "fixture-account"
        state = home / ".local" / "state" / "porota-rc6"
        state.mkdir(parents=True, mode=0o700)
        # Legitimate, traversable ancestors may grant the user's group write access.
        for ancestor in (home, state.parent.parent, state.parent):
            ancestor.chmod(0o775)
        lock = state / "deploy.lock"
        lock.touch(mode=0o600)
        account = SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid(), pw_name="fixture-account")
        with patch.object(probe.pwd, "getpwuid", return_value=account):
            yield state, lock


class LockObservation(unittest.TestCase):
    def test_canonical_private_state_and_lock_with_group_writable_ancestors(self):
        with account_workspace() as (_, lock), patch.object(probe, "table_snapshot", return_value=([], 0)):
            meta = lock.stat()
            self.assertEqual(probe.lock_identity(), (os.major(meta.st_dev), os.minor(meta.st_dev), meta.st_ino))
            sample = probe.sample()
            self.assertEqual((sample["state"], sample["holder_count"]), ("OBSERVED", 0))

    def test_terminal_and_ancestor_aliases_are_refused(self):
        for alias, operation in (("lock", "DEPLOY_LOCK_OPEN"), ("state", "PRIVATE_STATE_OPEN"),
                                 ("parent", "STATE_PARENT_OPEN")):
            with self.subTest(alias=alias), account_workspace() as (state, lock):
                entry = {"lock": lock, "state": state, "parent": state.parent}[alias]
                other = entry.with_name("other")
                entry.rename(other)
                entry.symlink_to(other)
                sample = probe.sample()
                self.assertEqual(sample["stage"], operation)
                self.assertIn(sample["reason"], ("ENOTDIR", "ELOOP"))
                self.assertIsNone(sample["holder_count"])

    def test_state_and_lock_still_require_private_modes(self):
        for target, operation in (("state", "PRIVATE_STATE_METADATA"), ("lock", "DEPLOY_LOCK_DESCRIPTOR")):
            with self.subTest(target=target), account_workspace() as (state, lock):
                (state if target == "state" else lock).chmod(0o750 if target == "state" else 0o640)
                sample = probe.sample()
                self.assertEqual(sample["stage"], operation)
                self.assertIsNone(sample["holder_count"])

    def test_foreign_owner_and_replaced_named_file_are_independently_rejected(self):
        with account_workspace() as (state, lock):
            inode = lock.stat().st_ino
            real_fstat = os.fstat
            def foreign_lock(fd):
                meta = real_fstat(fd)
                if meta.st_ino == inode:
                    return SimpleNamespace(st_mode=meta.st_mode, st_uid=os.getuid() + 1)
                return meta
            with patch.object(probe.os, "fstat", side_effect=foreign_lock):
                failure = probe.sample()
                self.assertEqual((failure["stage"], failure["reason"]), ("DEPLOY_LOCK_DESCRIPTOR", "FOREIGN_FILE_OWNER"))
                self.assertIsNone(failure["holder_count"])
            (state / "replacement").touch(mode=0o600)
            real_stat = os.stat
            def change_name(path, *args, **kwargs):
                if path == "deploy.lock":
                    fd = kwargs["dir_fd"]
                    os.replace("replacement", "deploy.lock", src_dir_fd=fd, dst_dir_fd=fd)
                return real_stat(path, *args, **kwargs)
            with patch.object(probe.os, "stat", side_effect=change_name):
                failure = probe.sample()
                self.assertEqual((failure["stage"], failure["reason"]), ("DEPLOY_LOCK_NAME", "DESCRIPTOR_NAME_MISMATCH"))
                self.assertIsNone(failure["holder_count"])

    def test_window_records_eleven_cuts_and_keeps_partial_status(self):
        cuts = [{"state": "OBSERVED", "holder_count": 0}] * 10 + [{"state": "NO_VERIFICADO", "holder_count": None}]
        with patch.object(probe, "sample", side_effect=cuts), patch.object(probe, "installed_marker", return_value={}), \
             patch.object(probe.time, "monotonic", return_value=100.0), patch.object(probe.time, "sleep") as wait:
            result = probe.observe()
        self.assertEqual([args.args[0] for args in wait.call_args_list], list(range(0, 51, 5)))
        self.assertEqual((result["state"], result["verified_samples"], result["requested_samples"]), ("PARTIAL", 10, 11))
        self.assertIsNone(result["samples"][-1]["holder_count"])

    def test_kernel_device_inode_and_modes(self):
        for line, expected in ((READ, ("SH", 41)), (WRITE, ("EX", 73))):
            with self.subTest(line=line):
                self.assertEqual(probe.parse_locks(line, TARGET), ([expected], 0))
        table = "\n".join((READ, READ.replace("2:", "9:", 1), WAIT, WRITE.replace("08:ff", "08:fe"),
                            WRITE.replace("08:ff", "09:ff"), WRITE.replace(":100 ", ":101 "),
                            WRITE.replace("FLOCK", "POSIX"), WRITE.replace("FLOCK", "OFDLCK")))
        self.assertEqual(probe.parse_locks(table, TARGET), ([("SH", 41), ("SH", 41)], 1))
        self.assertEqual(probe.parse_locks("", TARGET), ([], 0))

    def test_malformed_and_oversized_table_fail_closed(self):
        for table in (READ.replace("READ", "UNKNOWN"), READ.replace("08:ff", "invalid"),
                      READ.replace("FLOCK", "UNKNOWN"), "\n".join([READ] * 33)):
            with self.subTest(table=table[:70]), self.assertRaises(ValueError):
                probe.parse_locks(table, TARGET)
        with patch.object(probe, "lock_identity", return_value=TARGET), \
             patch.object(probe, "table_snapshot", side_effect=PermissionError):
            sample = probe.sample()
        self.assertEqual(sample["state"], "NO_VERIFICADO")
        self.assertTrue(all(sample[key] is None for key in ("holder_count", "shared", "exclusive", "waiting_requests", "holders")))

    def test_kernel_or_named_inode_change_is_not_an_observed_zero(self):
        for identities, tables in (([TARGET, (*TARGET[:2], 101)], [([], 0), ([], 0)]),
                                   ([TARGET], [([], 0), ([("EX", 51)], 0)])):
            with self.subTest(identities=identities), patch.object(probe, "lock_identity", side_effect=identities), \
                 patch.object(probe, "table_snapshot", side_effect=tables):
                result = probe.sample()
            self.assertEqual(result["reason"], "LOCK_CHANGED_DURING_SAMPLE")
            self.assertIsNone(result["holder_count"])

    def test_unattributed_kernel_record_keeps_its_count(self):
        snapshots = ([("SH", -1)], 1)
        with patch.object(probe, "lock_identity", return_value=TARGET), patch.object(probe, "table_snapshot", return_value=snapshots):
            result = probe.sample()
        self.assertEqual((result["state"], result["holder_count"], result["shared"], result["exclusive"], result["waiting_requests"]),
                         ("OBSERVED", 1, 1, 0, 1))
        self.assertEqual(result["holders"], [{"mode": "SH", "pid": None, "comm": None, "unit": None}])

    def test_only_porota_systemd_unit_and_allowed_comm_leave_procfs(self):
        group = "0::/private.slice/porota-universe-rc6.service/child\n"
        self.assertEqual(probe.porota_unit(group), "porota-universe-rc6.service")
        self.assertEqual(probe.porota_unit("4:name=systemd:/private/porota-abc.service"), "porota-abc.service")
        for value in ("3:memory:/private/porota-abc.service", "0::/private/other.service",
                      "0::/private/porota-!key.service", group + "1:name=systemd:/other/porota-other.service"):
            self.assertIsNone(probe.porota_unit(value))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "cgroup").write_text(group)
            original_open = probe.os.open
            def fixture_open(path, flags, **kwargs):
                return original_open(directory if str(path).startswith("/proc/") else path, flags, **kwargs)
            with patch.object(probe.os, "open", side_effect=fixture_open):
                for name, expected in (("python3.11", "python3.11"), ("private-looking", "OTHER")):
                    (directory / "comm").write_text(name)
                    self.assertEqual(probe.owner_details("SH", 123),
                        {"mode": "SH", "pid": 123, "comm": expected, "unit": "porota-universe-rc6.service"})


if __name__ == "__main__":
    unittest.main()

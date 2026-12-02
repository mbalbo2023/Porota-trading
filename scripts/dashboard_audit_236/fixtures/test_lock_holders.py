"""Synthetic kernel and procfs fixtures. No file lock or remote connection is acquired."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.dashboard_audit_236 import lock_holders as probe


TARGET = (8, 255, 100)
READ = "2: FLOCK ADVISORY READ 41 08:ff:100 0 EOF"
WRITE = "5: FLOCK ADVISORY WRITE 73 08:ff:100 0 EOF"
WAIT = "5: -> FLOCK ADVISORY WRITE 77 08:ff:100 0 EOF"


class LockObservation(unittest.TestCase):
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

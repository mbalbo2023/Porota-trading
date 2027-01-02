"""Local real kernel file-descriptor regression, no Porota runtime or host."""
import fcntl
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import porota_rootless_host as host


class RetirementLockCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        identity = SimpleNamespace(uid=os.getuid(), state=state)
        self.h = SimpleNamespace(identity=identity)
        self.lock = state / "deploy.lock"
        self.owner = self.open(create=True)
        self.other = self.open()

    def open(self, create=False):
        flags = os.O_RDWR | os.O_CLOEXEC
        if create:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(self.lock, flags, 0o600)
        self.addCleanup(os.close, fd)
        return fd

    def verify(self, fd):
        return host.Host.retirement_lock_held(self.h, fd)

    def reject(self, fd):
        with self.assertRaises(host.Hold):
            self.verify(fd)

    def test_exact_exclusive_open_description(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.verify(self.owner)

    def test_same_description_duplicate(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        duplicate = os.dup(self.owner)
        self.addCleanup(os.close, duplicate)
        self.verify(duplicate)

    def test_shared_lock_is_not_exclusive(self):
        fcntl.flock(self.owner, fcntl.LOCK_SH | fcntl.LOCK_NB)
        self.reject(self.owner)

    def test_other_open_description_is_not_owner(self):
        fcntl.flock(self.other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.reject(self.owner)

    def test_unlocked_is_not_exclusive(self):
        self.reject(self.owner)

    def test_unlocked_after_acquiring_is_not_exclusive(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(self.owner, fcntl.LOCK_UN)
        self.reject(self.owner)

    def test_probe_is_required_to_match_owner_inode(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        distinct_path = self.lock.with_name("foreign")
        distinct_owner = os.open(distinct_path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        self.addCleanup(os.close, distinct_owner)
        fcntl.flock(distinct_owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Deterministic model of a path replaced/returned from a separate
        # open across the check; these are real different locked inodes.
        real = host.private_lock_fd
        def mocked(path, uid, *, create=False, existing_fd=None):
            if existing_fd is None:
                return os.open(distinct_path, os.O_RDONLY | os.O_CLOEXEC)
            return real(path, uid, create=create, existing_fd=existing_fd)
        with patch.object(host, "private_lock_fd", side_effect=mocked):
            self.reject(self.owner)

    def test_changed_named_inode_is_not_same_lock(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lock.rename(self.lock.with_name("old"))
        self.open(create=True)
        self.reject(self.owner)

    def test_bad_fdinfo_is_not_proof(self):
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(f"/proc/self/fdinfo/{self.owner}", "rb") as real:
            actual = real.read(4097)
        meta = os.fstat(self.owner)
        real_pid = str(os.getpid()).encode()
        inode = str(meta.st_ino).encode()
        substitutions = (
            (b"FLOCK", b"POSIX"), (b"WRITE", b"READ"),
            (b" " + real_pid + b" ", b" 0 "),
            (b":" + inode + b" 0 EOF", b":0 0 EOF"),
            (b"0 EOF", b"1 EOF"),
        )
        for old, new in substitutions:
            with self.subTest(old=old):
                changed = actual.replace(old, new)
                self.assertNotEqual(actual, changed)
                with patch("builtins.open", return_value=io.BytesIO(changed)):
                    self.reject(self.owner)
        with patch("builtins.open", return_value=io.BytesIO(actual + actual)):
            self.reject(self.owner)
        with patch("builtins.open", return_value=io.BytesIO(b"x" * 4097)):
            self.reject(self.owner)
        with patch("builtins.open", side_effect=OSError("fixture")):
            self.reject(self.owner)

    def test_noninteger_descriptor_rejected(self):
        self.reject(True)


if __name__ == "__main__":
    unittest.main()

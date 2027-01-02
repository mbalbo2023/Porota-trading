"""Regression: an FD-budget failure borrowing a live scratch cannot leak an FD."""
import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rc6_audit_evidence import sqlite_scratch as scratch


class PartialBorrowTests(unittest.TestCase):
    def test_partial_dup_failure_closes_first_descriptor_keeps_owner(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory) / 'scratch'
            root.mkdir(mode=0o700)
            owner = scratch._Lease(root, (32 * 1024**2, 0, 0), 0)
            owner.acquire()
            duplicated = []
            real_dup = os.dup

            def dup_with_exhaustion(fd):
                if duplicated:
                    raise OSError(errno.EMFILE, 'fixture fd exhaustion')
                first = real_dup(fd)
                duplicated.append(first)
                return first

            try:
                with patch.object(scratch.os, 'dup', side_effect=dup_with_exhaustion):
                    with self.assertRaisesRegex(scratch.SnapshotError, 'SCRATCH_UNAVAILABLE'):
                        with scratch.private_scratch(Path(directory) / 'source.sqlite', main_bytes=4096, wal_bytes=0, source_shm_bytes=0,
                                                     scratch_root=root, max_scratch_bytes=32 * 1024**2,
                                                     reserve_bytes=0, min_free_inode_percent=0, owner_lease=owner):
                            self.fail('must not publish a scratch on failed borrow')
                self.assertEqual(len(duplicated), 1)
                with self.assertRaises(OSError) as caught:
                    os.fstat(duplicated[0])
                self.assertEqual(caught.exception.errno, errno.EBADF)
                owner.verify()
                self.assertEqual(os.fstat(owner.root_fd).st_ino, root.stat().st_ino)
                self.assertEqual(set(owner._active_leases), {owner})
            finally:
                for fd in duplicated:
                    try:
                        os.close(fd)
                    except OSError as error:
                        if error.errno != errno.EBADF:
                            raise
                owner.close()


    def test_successful_borrow_closes_sibling_descriptors_only(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory) / 'scratch'
            root.mkdir(mode=0o700)
            owner = scratch._Lease(root, (32 * 1024**2, 0, 0), 0)
            owner.acquire()
            try:
                with scratch.private_scratch(Path(directory) / 'source.sqlite', main_bytes=4096,
                                             wal_bytes=0, source_shm_bytes=0, scratch_root=root,
                                             max_scratch_bytes=32 * 1024**2, reserve_bytes=0,
                                             min_free_inode_percent=0, owner_lease=owner) as (path, sibling):
                    descriptors = (sibling.root_fd, sibling.lock_fd)
                    sibling.verify()
                    self.assertTrue(path.is_dir())
                for fd in descriptors:
                    with self.assertRaises(OSError) as caught:
                        os.fstat(fd)
                    self.assertEqual(caught.exception.errno, errno.EBADF)
                owner.verify()
                self.assertFalse(path.exists())
                self.assertEqual(set(owner._active_leases), {owner})
            finally:
                owner.close()


if __name__ == '__main__':
    unittest.main()

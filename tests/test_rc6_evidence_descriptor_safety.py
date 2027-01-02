"""Descriptor guards must fail closed before unbounded FIFO reads."""
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from rc6_dynamic_universe.common import digest
from rc6_paper_evidence_files import EvidenceFiles, EvidencePayloadLimit

class EvidenceDescriptorSafety(TestCase):
    def test_fifo_rejected_without_blocking_any_reader_role(self):
        for name, compact in (("latest.json.gz",False),("status.json",False),
                              ("preopen-2026-12-31.json.gz",True)):
            with self.subTest(name=name), TemporaryDirectory() as root:
                os.mkfifo(Path(root)/name,0o600)
                code = (
                    "from rc6_paper_evidence_files import EvidenceFiles\n"
                    f"try: EvidenceFiles({root!r}).read({name!r},compact_preopen={compact!r})\n"
                    "except ValueError as error:\n"
                    " if str(error) == 'PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN': raise SystemExit(0)\n"
                    " raise\n"
                    "raise SystemExit(3)\n"
                )
                # Hard watchdog exists only in test harness. A worker must
                # reject without relying on any external timeout.
                result = subprocess.run([sys.executable,"-c",code],timeout=1.5,capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr.decode())

    def test_regular_legacy_and_compact_receipts_preserve_same_payload_and_digest(self):
        with TemporaryDirectory() as root, EvidenceFiles(root) as files:
            payload={"day":"2026-12-31","rows":[{"ticker":"GGAL","count":4,
                    "observed_at":"2026-12-31T12:00:00+00:00"}]}
            for name in ("latest.json.gz","status.json","preopen-2026-12-31.json.gz"):
                files.write(name,payload)
                self.assertEqual(files.read(name),payload)
            got,receipt=files.read("preopen-2026-12-31.json.gz",compact_preopen=True,
                                   with_verified_preopen_digest=True)
            self.assertEqual(got,payload)
            self.assertEqual(receipt,digest(payload))
            files.write("preopen-2026-12-31.json.gz",payload,immutable=True)
            with self.assertRaisesRegex(ValueError,"PAPER_EVIDENCE_IMMUTABLE_FREEZE_CONFLICT"):
                files.write("preopen-2026-12-31.json.gz",{"other":"changed"},immutable=True)

    def test_actual_descriptor_type_rechecked_after_lexical_custody(self):
        with TemporaryDirectory() as root:
            files=EvidenceFiles(root)
            name="latest.json.gz"
            path=Path(root)/name
            path.write_bytes(b"ordinary")
            real_open=os.open
            def swap_before_open(target,flags,*args,**kwargs):
                if Path(target)==path:
                    path.unlink()
                    os.mkfifo(path,0o600)
                    self.assertTrue(flags & os.O_NONBLOCK)
                return real_open(target,flags,*args,**kwargs)
            with patch("rc6_paper_evidence_files.os.open",side_effect=swap_before_open):
                with self.assertRaisesRegex(ValueError,"PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN"):
                    files.read(name)

    def test_fifo_lock_rejected_and_never_reports_writer_lock(self):
        with TemporaryDirectory() as root:
            os.mkfifo(Path(root)/"writer.lock",0o600)
            files=EvidenceFiles(root)
            with self.assertRaisesRegex(ValueError,"PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN"):
                with files:
                    self.fail("FIFO is not an authoritative writer lock")
            self.assertIsNone(files.lock)

    def test_payload_cap_and_regular_hardlink_guard_preserved(self):
        with TemporaryDirectory() as root:
            path=Path(root)/"latest.json.gz"
            wire=json.dumps({"payload":{"too_large":"x"*300},"digest":"ignore"}).encode()
            path.write_bytes(gzip.compress(wire))
            with self.assertRaises(EvidencePayloadLimit):
                EvidenceFiles(root,payload_limit=128).read("latest.json.gz")
            os.link(path,Path(root)/"alias.gz")
            with self.assertRaisesRegex(ValueError,"PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN"):
                EvidenceFiles(root).read("latest.json.gz")

    def test_observed_lock_inode_rechecked_after_nonblocking_exclusion(self):
        with TemporaryDirectory() as root:
            path=Path(root)/"writer.lock"
            files=EvidenceFiles(root)
            import fcntl
            real_flock=fcntl.flock
            def swap_after_lock(fd,operation):
                real_flock(fd,operation)
                path.rename(Path(root)/"old_lock")
                path.write_text("replacement")
            with patch("rc6_paper_evidence_files.fcntl.flock",side_effect=swap_after_lock):
                with self.assertRaisesRegex(ValueError,"PAPER_EVIDENCE_FILE_ALIAS_FORBIDDEN"):
                    with files:
                        self.fail("Namespace lock replacement must stop the writer")
            self.assertIsNone(files.lock)

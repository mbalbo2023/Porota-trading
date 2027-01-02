"""The existing byte quota must govern the *temporary* stage, not only rename."""
import base64
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rc6_paper_evidence_files as subject

class _Probe:
    def __init__(self, wrapped, wait):
        self.wrapped = wrapped
        self.wait = wait
    def __enter__(self):
        self.wrapped.__enter__()
        return self
    def __exit__(self, *args):
        return self.wrapped.__exit__(*args)
    def __getattr__(self, name):
        return getattr(self.wrapped, name)
    def write(self, data):
        n = self.wrapped.write(data)
        self.wrapped.flush()
        self.wait.append(self.wrapped.tell())
        return n

def _bytes_payload():
    raw = random.Random(42).randbytes(32_768)
    return base64.b64encode(raw).decode("ascii")

class EvidenceStagePeakQuota(unittest.TestCase):
    def test_plain_and_compressed_never_cross_existing_quota(self):
        for suffix in (".json", ".json.gz"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                with subject.EvidenceFiles(Path(folder)/"evidence", maximum_bytes=2048) as files:
                    name = "latest"+suffix
                    files.write(name, {"value":"verified"})
                    target = files.path(name)
                    prior = target.read_bytes()
                    prior_size = sum(p.lstat().st_size for p in files.root.iterdir())
                    observed = []
                    real = subject.tempfile.NamedTemporaryFile
                    def monitored(*args, **kwargs):
                        return _Probe(real(*args, **kwargs), observed)
                    with patch.object(subject.tempfile, "NamedTemporaryFile", side_effect=monitored):
                        with self.assertRaises(subject.EvidenceCapacityReached):
                            files.write(name, {"value":_bytes_payload()})
                    self.assertTrue(observed)
                    self.assertEqual(target.read_bytes(), prior)
                    self.assertEqual(files.read(name), {"value":"verified"})
                    self.assertEqual(sorted(p.name for p in files.root.iterdir()), [name,"writer.lock"])
                    self.assertLessEqual(prior_size+max(observed), files.maximum_bytes)
    def test_invalid_payload_is_not_misclassified_as_capacity(self):
        # A capacity rejection authorizes diagnostic retention to evict; an
        # invalid payload must retain the more specific original exception.
        for suffix in (".json", ".json.gz"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                with subject.EvidenceFiles(Path(folder)/"evidence", maximum_bytes=512, payload_limit=4096) as files:
                    name = "latest"+suffix
                    files.write(name, {"value":"verified"})
                    with self.assertRaises(subject.EvidencePayloadLimit):
                        files.write(name, {"value":_bytes_payload()})
                    with self.assertRaises(ValueError) as error:
                        files.write(name, {"a":"a"*1024,"z":float("nan")})
                    self.assertNotIsInstance(error.exception, subject.EvidenceCapacityReached)
                    self.assertEqual(files.read(name), {"value":"verified"})
    def test_fit_preserves_format_and_digest(self):
        for suffix in (".json", ".json.gz"):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                with subject.EvidenceFiles(Path(folder)/"evidence", maximum_bytes=10000) as files:
                    name = "latest"+suffix
                    payload = {"unicode":"áé", "values":[1,2,3],"clock":"2026-12-31T08:00:00-03:00"}
                    files.write(name,payload)
                    first = files.path(name).read_bytes()
                    self.assertEqual(files.read(name),payload)
                    files.write(name,payload)
                    self.assertEqual(files.path(name).read_bytes(),first)
                    self.assertEqual(files.read(name),payload)

if __name__ == "__main__":
    unittest.main(verbosity=2)

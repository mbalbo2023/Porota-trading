"""A combined XML testcase must be the exact verified snapshot, not a reread."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from scripts import rc6_ci_junit_quorum as q
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_ci_pytest_identity as identity

def snapshot(path,nodeids,*,invalid=False):
    suite=ET.Element("testsuite")
    for n in nodeids:
        case=ET.SubElement(suite,"testcase",name=n)
        props=ET.SubElement(case,"properties")
        ET.SubElement(props,"property",name=identity.PROPERTY,
                      value="0"*64 if invalid else identity.nodeid_digest(n))
        if invalid:
            ET.SubElement(case,"failure")
    path.write_bytes(ET.tostring(suite))

class TestVerifiedSnapshot(unittest.TestCase):
    def test_aggregation_consumes_only_exact_validated_snapshot(self):
        nodeids=["tests/test_snapshot.py::test_a","tests/test_snapshot.py::test_b"]
        m=shards.manifest("a"*40,"b"*40,nodeids)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); src=root/"shard.xml"; dst=root/"aggregate.xml"
            snapshot(src,nodeids)
            receipts=[{"shard_index":0,"manifest":m,"junit_file":src,"pytest_exit_code":0}]
            prior=q._xml
            calls=0
            def swapped_after_read(path):
                nonlocal calls
                calls+=1
                verified=prior(path)
                if calls==1:
                    snapshot(src,nodeids,invalid=True)
                return verified
            with patch.object(q,"_xml",side_effect=swapped_after_read):
                receipt=q.verify_parallel(m,receipts,1,dst)
            actual=ET.parse(dst).getroot()
            self.assertEqual(receipt["status"],"GREEN_QUORUM_OFFLINE_ONLY")
            self.assertIsNone(actual.find(".//failure"))
            self.assertEqual([p.get("value") for p in actual.findall(".//property")],
                             [identity.nodeid_digest(n) for n in nodeids])
            self.assertEqual(calls,1,"must not reread already verified XML")
            self.assertFalse(receipt["automatic_go"] or receipt["runtime_authority"])

    def test_malformed_initial_snapshot_preserves_previous_output(self):
        nodeids=["tests/test_snapshot.py::test_a"]
        m=shards.manifest("a"*40,"b"*40,nodeids)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); src=root/"shard.xml"; dst=root/"aggregate.xml"
            snapshot(src,nodeids,invalid=True)
            dst.write_bytes(b"existing evidence")
            receipts=[{"shard_index":0,"manifest":m,"junit_file":src,"pytest_exit_code":0}]
            with self.assertRaises(q.JunitQuorumRed):
                q.verify_parallel(m,receipts,1,dst)
            self.assertEqual(dst.read_bytes(),b"existing evidence")

if __name__=="__main__":
    unittest.main()

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from scripts import rc6_managed_account_stage_metadata as m

class StageMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.root.chmod(0o700)
        self.fd=os.open(self.root,m.DIR);self.addCleanup(os.close,self.fd)
        self.owner=os.getuid(),os.getgid()
    def stage(self,name="stage.private01"):
        stage=self.root/name;stage.mkdir(mode=0o700)
        return stage
    def probe(self,**kw):
        out=m.scan_state_fd(self.fd,self.owner,**kw)
        m.validate_receipt(out,require_fixed_account=False)
        return out
    def test_fixed_metabytes_redacted_regular_files_not_opened(self):
        stage=self.stage();release=stage/"release";release.mkdir()
        (stage/"source").mkdir();(stage/"source"/"secret").write_bytes(b"not read")
        (stage/"download.json").write_bytes(b"secret-json")
        tar=release/"porota-predeploy-image.tar.gz";tar.write_bytes(b"x"*8192)
        bundle=release/"porota-deploy-bundle-v2.tgz";bundle.write_bytes(b"y"*4096)
        real_open=os.open
        def guarded_open(name,flags,*args,**kw):
            self.assertTrue(flags&os.O_DIRECTORY);return real_open(name,flags,*args,**kw)
        with patch.object(m.os,"open",side_effect=guarded_open):
            out=self.probe()
        self.assertEqual(out["state"],"OBSERVED")
        r=out["stages"][0]
        self.assertEqual(r["stage_ref"],m.stage_ref(stage.name))
        self.assertEqual(r["known_files"]["image_tar"]["logical_bytes"],8192)
        expected=sum(p.stat().st_blocks*512 for p in (stage/"download.json",tar,bundle))
        self.assertEqual(r["known_file_allocated_bytes"],expected)
        self.assertFalse(out["regular_file_mount_identity_verified"])
        self.assertFalse(out["complete_stage_bytes"])
        raw=json.dumps(out);self.assertNotIn(stage.name,raw);self.assertNotIn("secret",raw)
        self.assertFalse(out["cleanup_authority"]);self.assertIsNone(out["reclaimable_bytes"])
    def test_missing_release_is_not_independent_absence_or_zero(self):
        self.stage();out=self.probe();r=out["stages"][0]
        self.assertEqual(r["release_directory"],"NOT_PRESENT_AT_SAMPLE")
        self.assertEqual(r["known_files"]["image_tar"],{"state":"PARENT_NOT_PRESENT_AT_SAMPLE"})
        self.assertEqual(r["known_files"]["download_receipt"],{"state":"NOT_PRESENT_AT_SAMPLE"})
        self.assertFalse(out["complete_stage_bytes"])
    def test_stage_symlink_held_no_payload(self):
        dir=self.stage("ordinary");os.symlink(dir,self.root/"stage.alias")
        out=self.probe();self.assertEqual(out["state"],"PARTIAL")
        self.assertEqual(out["stages"][0]["state"],"HOLD")
        self.assertNotIn("known_files",out["stages"][0])
    def test_group_writable_stage_held(self):
        stage=self.stage();stage.chmod(0o770)
        out=self.probe();self.assertEqual(out["stages"][0]["reason"],"ANCESTOR_OWNER_OR_MODE")
    def test_hardlinked_tar_held(self):
        stage=self.stage();r=stage/"release";r.mkdir()
        tar=r/"porota-predeploy-image.tar.gz";tar.write_bytes(b"x");os.link(tar,r/"alias")
        out=self.probe();self.assertEqual(out["stages"][0]["reason"],"FILE_IDENTITY_UNVERIFIED")
    def test_same_device_other_directory_mount_held(self):
        self.stage()
        with patch.object(m,"mount_id",side_effect=lambda fd:10 if fd==self.fd else 20):
            out=self.probe()
        self.assertEqual(out["stages"][0]["reason"],"DIRECTORY_MOUNT_UNVERIFIED")
    def test_unclassified_stage_like_name_partial_not_eligible(self):
        self.stage("stage.!")
        out=self.probe();self.assertEqual(out["state"],"PARTIAL")
        self.assertEqual(out["unclassified_stage_like_entries"],1)
        self.assertEqual(out["stages"],[]);self.assertNotIn("stage.!",json.dumps(out))
    def test_top_entry_budget_suppresses_all_totals(self):
        self.stage("stage.a");self.stage("stage.b")
        out=self.probe(max_top=1);self.assertEqual(out["reason"],"TOP_ENTRY_BUDGET")
        self.assertNotIn("stages",out)
    def test_stage_count_bound(self):
        self.stage("stage.a");self.stage("stage.b")
        self.assertEqual(self.probe(max_stages=1)["reason"],"STAGE_COUNT_BUDGET")
    def test_time_bound(self):
        self.stage()
        c=iter([0.,3.])
        self.assertEqual(self.probe(clock=lambda:next(c))["reason"],"TIME_BUDGET")
    def test_verified_account_required_for_transport_receipt(self):
        self.stage();out=self.probe()
        with self.assertRaises(m.Hold):m.validate_receipt(out)
        out["account_verified"]=True
        m.strict_json(json.dumps(out).encode())
    def test_forged_permit_and_extra_fields_rejected(self):
        self.stage();out=self.probe();out["account_verified"]=True
        for field,value in (("cleanup_authority",True),("host_mutations",1),("raw_path","x"),
                            ("regular_file_mount_identity_verified",True),
                            ("stage_writer_exclusion_verified",True)):
            r=copy.deepcopy(out);r[field]=value
            with self.subTest(field=field),self.assertRaises(m.Hold):m.validate_receipt(r)
    def test_duplicate_stage_ref_and_mismatched_byte_total_rejected(self):
        self.stage("stage.a");self.stage("stage.b")
        out=self.probe();out["account_verified"]=True
        r=copy.deepcopy(out);r["stages"][1]["stage_ref"]=r["stages"][0]["stage_ref"]
        with self.assertRaises(m.Hold):m.validate_receipt(r)
        r=copy.deepcopy(out);r["stages"][0]["known_file_allocated_bytes"]=1
        with self.assertRaises(m.Hold):m.validate_receipt(r)
    def test_strict_json_duplicate_and_nonfinite_rejected(self):
        for raw in (b'{"state":"HOLD","state":"OBSERVED"}',b'{"value":NaN}'):
            with self.assertRaises(m.Hold):m.strict_json(raw)
    def test_malformed_and_overdeep_receipt_sanitized(self):
        for raw in (b'{"secret-no-close":', b'\xff', b'['*2000+b']'*2000, b'null'):
            with self.subTest(size=len(raw)),self.assertRaisesRegex(m.Hold,"^RECEIPT_UNVERIFIED$"):
                m.strict_json(raw)
    def test_output_bound(self):
        with self.assertRaisesRegex(m.Hold,"^OUTPUT_BOUND$"):
            m.strict_json(b"x"*(m.MAX_OUTPUT+1))
    def test_wrong_uid_cannot_open_root(self):
        with patch.object(m.os,"getuid",return_value=0),patch.object(m.os,"open",side_effect=AssertionError("forbidden")):
            out=m.observe_fixed_account()
        self.assertEqual(out["state"],"HOLD");self.assertFalse(out["account_verified"])
    def test_remote_cli_arbitrary_arguments_rejected_without_execution(self):
        proc=subprocess.run([sys.executable,"-I","-S","-B",str(Path(m.__file__)),"/arbitrary"],capture_output=True,timeout=5)
        self.assertEqual(proc.returncode,2);out=m.strict_json(proc.stdout)
        self.assertEqual(out["reason"],"ARGUMENTS_FORBIDDEN")
        self.assertNotIn(b"/arbitrary",proc.stdout)

if __name__=="__main__":unittest.main()

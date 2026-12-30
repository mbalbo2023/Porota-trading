import copy
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_ancestor_disk_metadata as p


class Disk(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.owner=(os.getuid(),os.getgid())
        self.data=self.root/"opt/porota-trading/data"
        self.paper=self.data/"paper_v17"
        self.market=self.data/"market"
        self.local=self.root/"home/fixture/.local"
        self.store=self.local/"share/porota-rc6/docker"
        self.state=self.local/"state/porota-rc6"
        src=self.state/"releases"/("a"*40)/"source"
        for d in (self.paper,self.market,self.store,src):
            d.mkdir(parents=True,mode=0o700)
        self.obs=self.paper/"observer_v17.db"
        self.hist=self.data/"market_history.db"
        for f in (self.obs,self.hist,src/"fixture.py"):
            f.write_bytes(b"payload-inspection-forbidden")
            f.chmod(0o600)
        (src.parent/"release.json").write_text("fixture")
        (src.parent/"release.json").chmod(0o600)

    def observe(self):
        # Synthetic root/opt/home owner while all descendants use actual inode,
        # permission, mount and size observations on local fixtures.
        root_owned={os.stat(d).st_ino for d in (self.root,self.root/"opt",self.root/"home")}
        real_stat, real_fstat=os.stat,os.fstat
        class Meta:
            def __init__(self,s): self.s=s;self.st_uid=0;self.st_gid=0
            def __getattr__(self,k):return getattr(self.s,k)
        def convert(s):return Meta(s) if s.st_ino in root_owned else s
        fd=os.open(self.root,p.FLAGS)
        try:
            with patch.object(p.os,"stat",side_effect=lambda *a,**k:convert(real_stat(*a,**k))), patch.object(p.os,"fstat",side_effect=lambda *a,**k:convert(real_fstat(*a,**k))):
                return p._observe(fd,self.owner,login="fixture")
        finally:os.close(fd)

    def test_full_receipt_exact_sizes_and_two_free_definitions(self):
        # A busy shared CI filesystem can change between independent statvfs
        # calls, even when this private fixture never writes. Capture the real
        # kernel observation used by the receipt, not a later global cut.
        identity=self.data.stat()
        expected=[]
        real_fstat,real_fstatvfs=os.fstat,os.fstatvfs
        def measured(fd):
            meta=real_fstat(fd)
            v=real_fstatvfs(fd)
            if (meta.st_dev,meta.st_ino)==(identity.st_dev,identity.st_ino):
                expected.append(v)
            return v
        with patch.object(p.os,"fstatvfs",side_effect=measured):
            r=self.observe()
        self.assertEqual(r["state"],"OBSERVED",r)
        self.assertEqual(p.validate_disk_receipt(r),r)
        self.assertEqual(len(expected),1)
        v=expected[0]
        fs=r["filesystems"]["data"]
        self.assertEqual(fs["total_bytes"],v.f_blocks*v.f_frsize)
        self.assertEqual(fs["free_bytes"],v.f_bfree*v.f_frsize)
        self.assertEqual(fs["available_bytes"],v.f_bavail*v.f_frsize)
        self.assertEqual(fs["total_inodes"],v.f_files)
        self.assertEqual(fs["free_inodes"],v.f_ffree)
        self.assertEqual(fs["available_inodes"],v.f_favail)
        self.assertEqual(r["databases"]["observer"]["main"]["logical_bytes"],self.obs.stat().st_size)
        self.assertEqual(r["databases"]["observer"]["main"]["allocated_bytes"],self.obs.stat().st_blocks*512)
        self.assertEqual(r["databases"]["observer"]["wal"],{"state":"OBSERVED","present":False,"logical_bytes":0,"allocated_bytes":0})
        self.assertEqual(r["release_sources"]["releases"],1)
        self.assertEqual(r["release_sources"]["files"],1)
        self.assertFalse(r["deletion_authority"])
        self.assertEqual(r["binding"],"NO_VERIFICADO")

    def test_filesystem_free_and_available_are_distinct_kernel_fields(self):
        # Filesystems need not reserve a percentage for root, so actual CI
        # free/available can coincide. A controlled statvfs observation proves
        # the independent byte and inode formulas even on those filesystems.
        import types
        v=types.SimpleNamespace(f_frsize=8192,f_blocks=10000,f_bfree=8000,f_bavail=7000,
                                f_files=5000,f_ffree=4000,f_favail=3000)
        fd=os.open(self.data,p.FLAGS)
        try:
            with patch.object(p.os,"fstatvfs",return_value=v) as read:
                fs=p.filesystem(fd)
            read.assert_called_once_with(fd)
            self.assertEqual(fs["total_bytes"],81920000)
            self.assertEqual(fs["free_bytes"],65536000)
            self.assertEqual(fs["available_bytes"],57344000)
            self.assertEqual((fs["total_inodes"],fs["free_inodes"],fs["available_inodes"]),
                             (5000,4000,3000))
        finally:os.close(fd)

    def test_private_ancestor_hold_does_not_block_root_or_open_descendant(self):
        (self.local/"state").chmod(0o775)
        real=os.open
        def guarded(name,flags,*a,**k):
            # The state parent may be opened to check custody; its child must not.
            if name=="porota-rc6" and os.fstat(k.get("dir_fd",0)).st_ino == (self.local/"state").stat().st_ino:
                raise AssertionError("unsafe descendant opened")
            return real(name,flags,*a,**k)
        with patch.object(p.os,"open",side_effect=guarded):
            r=self.observe()
        self.assertEqual(r["state"],"PARTIAL")
        self.assertEqual(r["filesystems"]["root"]["state"],"OBSERVED")
        self.assertEqual(r["filesystems"]["data"]["state"],"OBSERVED")
        self.assertEqual(r["filesystems"]["release_state"]["reason"],"DIRECTORY_OWNER_MODE")
        self.assertEqual(r["release_sources"]["state"],"HOLD")
        p.validate_disk_receipt(r)

    def test_symlink_and_hardlink_files_hold(self):
        wal=self.paper/"observer_v17.db-wal"
        wal.symlink_to(self.obs)
        self.assertEqual(self.observe()["databases"]["observer"]["wal"]["state"],"HOLD")
        wal.unlink()
        os.link(self.obs,wal)
        r=self.observe()
        self.assertEqual(r["databases"]["observer"]["main"]["state"],"HOLD")
        self.assertEqual(r["databases"]["observer"]["wal"]["state"],"HOLD")

    def test_residual_release_scope_bound_no_partial_total(self):
        with patch.object(p,"MAX_ENTRIES",3):
            r=self.observe()
        self.assertEqual(r["release_sources"]["state"],"HOLD")
        self.assertNotIn("logical_bytes",r["release_sources"])
        self.assertEqual(r["filesystems"]["root"]["state"],"OBSERVED")

    def test_no_payload_or_database_open(self):
        real=os.open
        def guarded(name,flags,*a,**k):
            self.assertFalse(flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC))
            self.assertFalse(str(name).endswith((".db","-wal","-shm",".py","release.json")))
            return real(name,flags,*a,**k)
        with patch.object(p.os,"open",side_effect=guarded),patch.object(p.os,"unlink",side_effect=AssertionError):
            self.assertEqual(self.observe()["state"],"OBSERVED")

    def test_metadata_change_between_cuts_hold(self):
        parent=os.open(self.paper,p.FLAGS)
        real=os.stat
        calls=0
        class Changed:
            def __init__(self,s):self.s=s;self.st_size=s.st_size+1
            def __getattr__(self,k):return getattr(self.s,k)
        def stat_change(*a,**k):
            nonlocal calls
            calls+=1;val=real(*a,**k)
            return Changed(val) if calls==2 else val
        try:
            with patch.object(p.os,"stat",side_effect=stat_change):
                x=p.scope(lambda:p.file_stat(parent,self.obs.name,self.owner,os.fstat(parent).st_dev,False))
                self.assertEqual(x,{"state":"HOLD","reason":"FILE_METADATA_DRIFT"})
        finally:os.close(parent)

    def test_validator_rejects_authority_unknown_keys_bad_band_and_sizes(self):
        r=self.observe()
        for mutation in ("binding","unknown","band","bytes","bool"):
            x=copy.deepcopy(r)
            if mutation=="binding":x["binding"]="VERIFIED"
            elif mutation=="unknown":x["raw_path"]="/secret"
            elif mutation=="band":x["filesystems"]["root"]["headroom"]="UNTRUSTED"
            elif mutation=="bytes":x["databases"]["observer"]["main"]["allocated_bytes"]=1
            else:x["payload_bytes_read"]=False
            with self.assertRaisesRegex(ValueError,"ANCESTOR_DISK_RECEIPT_UNVERIFIED"):
                p.validate_disk_receipt(x)

    def test_identity_denial_no_root_open(self):
        with patch.object(p.os,"getuid",return_value=999),patch.object(p.os,"open",side_effect=AssertionError):
            r=p.observe_fixed_disk()
        self.assertEqual(r["state"],"HOLD")
        self.assertEqual(r["reason"],"IDENTITY_UNVERIFIED")
        p.validate_disk_receipt(r)

    def test_no_paths_or_identity_filenames_exported(self):
        s=json.dumps(self.observe())
        self.assertNotIn(str(self.root),s)
        self.assertNotIn("observer_v17",s)
        self.assertNotIn("fixture.py",s)

if __name__=="__main__":unittest.main()

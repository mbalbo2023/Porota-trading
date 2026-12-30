"""Local fixtures exercise the typed successor; never point at production."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_fci_promote6_installed_source_stage as s

def blob(obj):
    return json.dumps(obj,sort_keys=True).encode()

class TestInstalled(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="rc6-successor-synthetic-",dir=Path.home())
        self.addCleanup(self.tmp.cleanup)
        self.home=Path(self.tmp.name).resolve(strict=True)
        self.root=self.home/"root"
        self.state=self.home/".local/state/porota-rc6"
        self.release=self.state/"releases"/s.PINNED_SOURCE
        self.src=self.release/"source"
        for d in (self.src/"scripts",self.root/"data/deploy"):
            d.mkdir(mode=0o700,parents=True)
        # Path.mkdir(parents=True) gives intermediate dirs default modes
        # derived from the runner umask (often 0002), not the leaf's mode.
        # Set every synthetic directory explicitly, including intermediates;
        # no chmod or mode assumption on the surrounding runner's HOME.
        for d in (self.home, *self.home.rglob("*")):
            if d.is_dir():
                d.chmod(0o700)
        pins={}; rows=[]
        self.files={}
        for name in s.INSTALLED_PINS:
            rel=name.replace(".","/")+".py"
            p=self.src/rel
            raw=('# synthetic '+name).encode()
            self.write(p,raw)
            self.files[name]=p
            pins[name]=s.sha(raw)
            rows.append({"path":rel,"sha256":s.sha(raw),"bytes":len(raw)})
        self.manifest={"schema_version":1,"status":"GREEN","files":rows,"file_count":len(rows)}
        self.manifest_p=self.root/"data/deploy/porota-deploy-bundle-v2-manifest.json"
        self.write(self.manifest_p,blob(self.manifest),0o644)
        self.coords={"source_sha":s.PINNED_SOURCE,"source_tree":s.PINNED_TREE,
                     "image_id":s.PINNED_IMAGE,"attempt":s.PINNED_ATTEMPT}
        self.expected={**self.coords,"roles":{"observer":"a","dashboard":"b"},
                       "database":{"real_orders_sent":0},"operator_pause":{"successor_gate":"test"}}
        self.release_obj={**self.coords,"schema":"porota.release.v1",
                          "operating_mode":"PRODUCTION_PAPER","execution_mode":"SIMULATION",
                          "real_order_capability":"BLOCKED","real_orders_sent_required":0,
                          "members":{"porota-deploy-bundle-v2-manifest.json":{
                            "sha256":s.sha(blob(self.manifest)),"bytes":len(blob(self.manifest))}}}
        self.release_p=self.release/"release.json"
        self.current_p=self.state/"current.json"
        self.current={**self.expected,"schema":"porota.rootless.deploy.v1","state":"VALIDADO_RUNTIME",
                      "phase":"COMPLETE","operating_mode":"PRODUCTION_PAPER","execution_mode":"SIMULATION",
                      "real_orders_sent":0}
        self.sync_release()
        for attr,value in (("ROOT",self.root),("INSTALLED_PINS",pins)):
            p=patch.object(s,attr,value);p.start();self.addCleanup(p.stop)
    def write(self,p,raw,mode=0o600):
        p.write_bytes(raw);p.chmod(mode)
    def sync_release(self):
        raw=blob(self.release_obj)
        self.digest=s.sha(raw)
        self.write(self.release_p,raw)
        self.expected["release_manifest_sha256"]=self.digest
        self.current["release_manifest_sha256"]=self.digest
        self.sync_current()
    def sync_current(self):
        self.write(self.current_p,blob(self.current))
    def sync_manifest(self):
        raw=blob(self.manifest)
        self.write(self.manifest_p,raw,0o644)
        self.release_obj["members"][self.manifest_p.name]={"sha256":s.sha(raw),"bytes":len(raw)}
        self.sync_release()
    def call(self,**kw):
        # GitHub runner uid and HOME ancestor modes need not model the
        # deployed host. Only in this synthetic fixture, normalize ownership
        # beneath self.home and simulate trusted outer ancestors. Real fixture
        # mode/link/type/size/mtime changes stay visible to the source checks.
        orig_stat=s._stat;orig_fstat=os.fstat
        class Owned:
            def __init__(self,meta):self.meta=meta
            def __getattr__(self,name):return 1000 if name=="st_uid" else getattr(self.meta,name)
        class TrustedOuter:
            def __init__(self,meta):self.meta=meta
            def __getattr__(self,name):
                return self.meta.st_mode & ~0o022 if name=="st_mode" else getattr(self.meta,name)
        def fixture_stat(path,stage):
            m=orig_stat(path,stage);p=Path(path)
            if p.is_relative_to(self.home):return Owned(m)
            if p in self.home.parents:return TrustedOuter(m)
            return m
        with patch.object(s,"PINNED_RELEASE",self.digest),patch.object(s,"_stat",fixture_stat),patch.object(os,"fstat",lambda fd:Owned(orig_fstat(fd))):
            return s.installed_sources(self.home,self.expected,kw.get("digest",self.digest),kw.get("uid",1000))
    def assert_stage(self,stage,**kw):
        with self.assertRaises(s.InstalledHold) as c: self.call(**kw)
        self.assertEqual(c.exception.stage,stage)
        hold=s.sanitized_hold(c.exception)
        self.assertEqual(hold["stage"],stage)
        self.assertIsNone(hold["real_orders_sent"])
        self.assertIs(hold["archive_authority"],False)
        self.assertNotIn(str(self.home),json.dumps(hold))
    def test_ok(self):
        self.assertEqual(set(self.call()[0]),set(s.INSTALLED_PINS))
    def test_admission_uid(self): self.assert_stage("ADMISSION_COORDINATES",uid=0)
    def test_prior_release(self): self.assert_stage("ADMISSION_COORDINATES",digest="1"*64)
    def test_root_missing(self):
        self.src.rename(self.release/"not-source")
        self.assert_stage("PRIVATE_ROOT_MISSING")
    def test_root_mode(self):
        self.release.chmod(0o777)
        self.assert_stage("PRIVATE_ROOT_MODE")
    def test_intermediate_fixture_ancestor_mode(self):
        # This intermediate is not in the shorter PRIVATE_ROOT tuple:
        # read_exact must still detect its insecure group write bit.
        (self.home/".local").chmod(0o775)
        self.assert_stage("CURRENT_READ_ANCESTOR_MODE")
    def test_fixture_directory_modes_explicit(self):
        directories=[self.home, *(d for d in self.home.rglob("*") if d.is_dir())]
        self.assertTrue(directories)
        self.assertTrue(all(d.stat().st_mode & 0o777 == 0o700 for d in directories))
        self.assertEqual(set(self.call()[0]),set(s.INSTALLED_PINS))
    def test_current_alias(self):
        p=self.current_p.with_name("alias-real")
        self.current_p.rename(p);self.current_p.symlink_to(p)
        self.assert_stage("CURRENT_READ_ANCESTOR_ALIAS")
    def test_current_private(self):
        self.current_p.chmod(0o644)
        self.assert_stage("CURRENT_READ_MODE")
    def test_current_hardlink(self):
        os.link(self.current_p,self.current_p.with_name("hardlink"))
        self.assert_stage("CURRENT_READ_LINKS")
    def test_current_duplicate_key(self):
        self.write(self.current_p,b'{"schema":1,"schema":2}')
        self.assert_stage("CURRENT_JSON")
    def test_current_state(self):
        self.current["state"]="BLOQUEADO";self.sync_current()
        self.assert_stage("CURRENT_STATE")
    def test_current_phase(self):
        self.current["phase"]="POSTFLIGHT";self.sync_current()
        self.assert_stage("CURRENT_PHASE")
    def test_current_role(self):
        self.current["roles"]={"observer":"fake"};self.sync_current()
        self.assert_stage("CURRENT_ROLES")
    def test_current_database(self):
        self.current["database"]={"real_orders_sent":1};self.sync_current()
        self.assert_stage("CURRENT_DATABASE")
    def test_bool_not_int(self):
        self.current["real_orders_sent"]=False;self.sync_current()
        self.assert_stage("CURRENT_ORDER_GUARD")
    def test_current_pause(self):
        self.current["operator_pause"]={"changed":True};self.sync_current()
        self.assert_stage("CURRENT_PAUSE")
    def test_release_changed(self):
        self.release_p.write_bytes(b"wrong")
        self.assert_stage("RELEASE_DIGEST")
    def test_release_order_authority(self):
        self.release_obj["real_order_capability"]="ALLOWED";self.sync_release()
        self.assert_stage("RELEASE_ORDER_GUARD")
    def test_manifest_changed(self):
        self.manifest_p.write_bytes(b"wrong")
        self.assert_stage("MANIFEST_DIGEST")
    def test_manifest_ancestor_writable(self):
        self.manifest_p.parent.chmod(0o777)
        self.assert_stage("MANIFEST_READ_ANCESTOR_MODE")
    def test_manifest_count(self):
        self.manifest["file_count"]+=1;self.sync_manifest()
        self.assert_stage("MANIFEST_SCHEMA")
    def test_manifest_duplicate(self):
        self.manifest["files"].append(self.manifest["files"][0])
        self.manifest["file_count"]+=1;self.sync_manifest()
        self.assert_stage("MANIFEST_ROWS")
    def test_missing_module_manifest(self):
        self.manifest["files"].pop(0);self.manifest["file_count"]-=1;self.sync_manifest()
        self.assert_stage("MODULE_MANIFEST_MISSING")
    def test_module_manifest_pin(self):
        self.manifest["files"][0]["sha256"]="1"*64;self.sync_manifest()
        self.assert_stage("MODULE_MANIFEST_PIN")
    def test_module_bytes(self):
        next(iter(self.files.values())).write_bytes(b"wrong")
        self.assert_stage("MODULE_ACTUAL_PIN")
    def test_module_size(self):
        self.manifest["files"][0]["bytes"]+=1;self.sync_manifest()
        self.assert_stage("MODULE_SIZE")
    def test_module_dir_mode(self):
        (self.src/"scripts").chmod(0o755)
        self.assert_stage("MODULE_ANCESTOR_MODE")
    def test_module_symlink(self):
        p=next(iter(self.files.values()))
        target=p.with_name("target");p.rename(target);p.symlink_to(target)
        self.assert_stage("MODULE_READ_ANCESTOR_ALIAS")
    def test_module_hardlink(self):
        p=next(iter(self.files.values()));os.link(p,p.with_name("link"))
        self.assert_stage("MODULE_READ_LINKS")
    def test_current_reobserve(self):
        old=s.read_exact
        def changed(*args,**kwargs):
            data=old(*args,**kwargs)
            return data+b"changed" if kwargs.get("prefix")=="CURRENT_RECHECK" else data
        with patch.object(s,"read_exact",changed):
            self.assert_stage("CURRENT_REOBSERVATION")
    def test_unknown_sanitized(self):
        e=s.sanitized_hold(RuntimeError("secret"))
        self.assertEqual(e["stage"],"INTERNAL_UNVERIFIED")
        self.assertNotIn("secret",json.dumps(e))

if __name__ == "__main__":
    unittest.main()

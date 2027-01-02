"""Local fixtures for root storage diagnostic, never host sudo."""
from contextlib import closing
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from scripts import rc6_managed_root_disk_audit as d
from scripts import rc6_root_storage_bootstrap_authority as a
from scripts import rc6_workflow_authority_guard as g
ROOT=Path(__file__).resolve().parents[1]

class RootDiskAudit(unittest.TestCase):
    def test_launcher_digest_denies_wrong_executable_bytes(self):
        good=b"print('FIXTURE_ONLY')\n"; h=hashlib.sha256(good).hexdigest()
        argv=d.exact_command(h,len(good))
        self.assertEqual(tuple(argv[:-1]),d.ROOT_COMMAND)
        self.assertEqual(argv[0],"/usr/bin/unshare")
        self.assertNotIn("sh",argv)
        ok=subprocess.run([sys.executable,"-I","-S","-B","-c",argv[-1]],input=good,capture_output=True)
        self.assertEqual((ok.returncode,ok.stdout),(0,b"FIXTURE_ONLY\n"))
        for raw in (good+b"x",b"print('WRONG_BYTES')\n",b""):
            child=subprocess.run([sys.executable,"-I","-S","-B","-c",argv[-1]],input=raw,capture_output=True)
            self.assertEqual(child.returncode,2)
            self.assertEqual(child.stdout,b"")
    def test_rootless_or_unshared_identity_holds_before_mount(self):
        for defect in ("euid","sudo_user","namespace"):
            with self.subTest(defect=defect),patch.object(d.os,"geteuid",return_value=1000 if defect=="euid" else 0),patch.object(d.os,"getuid",return_value=0),patch.dict(d.os.environ,{"SUDO_USER":"other" if defect=="sudo_user" else "porotaadmin","SUDO_UID":"1000"},clear=True),patch.object(d.pwd,"getpwnam",return_value=type("P",(),{"pw_uid":1000,"pw_gid":1000})()),patch.object(d.os,"readlink",return_value="same"),patch.object(d,"mount_call") as mount:
                self.assertEqual(d.observe_root()["state"],"HOLD")
                mount.assert_not_called()
    def test_scope_fd_alias_and_numeric_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"safe").mkdir();(p/"alias").symlink_to(p/"safe")
            fd=d.fixed_directory(p/"safe")
            try:self.assertEqual(d.capacity(fd)["device"],(p/"safe").stat().st_dev)
            finally:os.close(fd)
            with self.assertRaises(OSError):d.fixed_directory(p/"alias")
    def test_no_secret_or_authority_from_receipt(self):
        out=d.empty()
        self.assertEqual(d.validate_root_receipt(out),out)
        for field,value in (("host_mutations",1),("cleanup_authority",True),("runtime","VALIDADO_RUNTIME"),("raw","PRIVATE")):
            t=deepcopy(out);t[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):d.validate_root_receipt(t)
        t=deepcopy(out);t["state"]="OBSERVED";t["reason"]="DIAGNOSTIC_ONLY"
        with self.assertRaises(ValueError):d.validate_root_receipt(t)
    def test_db_path_mount_hold_and_borrowed_tx_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"fixture.db"
            with closing(sqlite3.connect(db)) as c:
                c.execute("CREATE TABLE t(x)");c.execute("INSERT INTO t VALUES (1)")
                self.assertEqual(d.audit_connection(c)["reason"],"CONNECTION_NOT_FRESH")
                self.assertTrue(c.in_transaction)
                self.assertEqual(c.execute("SELECT count(*) FROM t").fetchone(),(1,))
                c.rollback()
            self.assertEqual(d.audit_path(db)["state"],"HOLD")
    def test_docker_projection_not_reclaim(self):
        raw={"LayersSize":120,"Images":[{"Id":"PRIVATE","Size":100,"SharedSize":80}],"Containers":[],
             "Volumes":[{"Name":"SECRET","UsageData":{"Size":5,"RefCount":0}}],"BuildCache":[]}
        r=d.docker_df_projection(raw)
        self.assertEqual(r["images"]["reported_per_image_exclusive_sum"],20)
        self.assertIsNone(r["reclaimable_bytes"])
        self.assertNotIn("PRIVATE",str(r));self.assertNotIn("SECRET",str(r))
        out=d.empty();out.update(state="PARTIAL",reason="DIAGNOSTIC_ONLY",root_effective_verified=True,private_mount_namespace_verified=True,docker=r)
        self.assertEqual(d.validate_root_receipt(out),out)
        raw["Images"][0]["SharedSize"]=101
        self.assertEqual(d.docker_df_projection(raw)["state"],"HOLD")
    def test_exact_successor_keeps_old_graph_and_raw_digest(self):
        raw=(ROOT/a.WORKFLOW).read_bytes()
        self.assertEqual(hashlib.sha256(a.project_previous(raw)).hexdigest(),a.WORKFLOW_PREVIOUS_SHA256)
        doc=g._yaml(ROOT/a.WORKFLOW)
        old=g.yaml.load(a.project_previous(raw),Loader=g._UniqueLoader)
        self.assertEqual(a.project_graph(doc,old),old)
        self.assertIs(doc["jobs"]["host"]["if"],False)
        self.assertEqual(doc["jobs"]["host"],old["jobs"]["host"])
        g._compact_role("HOST_MAINTENANCE",old)
        self.assertEqual(hashlib.sha256((ROOT/a.ROOT_AUDIT).read_bytes()).hexdigest(),a.ROOT_AUDIT_SHA256)
        with self.assertRaises(a.Hold):a.project_previous(raw+b"\n")
        for defect in ("actor","branch","attempt","env","command","pin","path","mutex","original"):
            with self.subTest(defect=defect):
                t=deepcopy(doc);job=t["jobs"]["root-storage"]
                if defect=="actor":job["if"]=job["if"].replace("151845499","1")
                if defect=="branch":job["if"]=job["if"].replace("refs/heads/main","refs/heads/test")
                if defect=="attempt":job["if"]=job["if"].replace("github.run_attempt == 1","true")
                if defect=="env":job["steps"][2]["env"]["DO_SSH_KEY"]="wrong"
                if defect=="command":job["steps"][2]["run"]+="sudo true"
                if defect=="pin":job["steps"][1]["run"] += "true"
                if defect=="path":job["steps"][3]["with"]["path"]="/"
                if defect=="mutex":t["concurrency"]["cancel-in-progress"]=True
                if defect=="original":t["jobs"]["host"]["if"]=True
                with self.assertRaises(a.Hold):a.project_graph(t,old)
    def test_sqlite_sample_and_pager_are_bounded_not_whole_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"fixture.db"
            with closing(sqlite3.connect(db)) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("CREATE TABLE candle_samples(series_id TEXT,event_at TEXT,price REAL,PRIMARY KEY(series_id,event_at,price))")
                c.executemany("INSERT INTO candle_samples VALUES (?,?,?)", (("PRIVATE",str(i),i) for i in range(300)))
                c.commit()
                raw_before={p.name: p.stat().st_size for p in Path(tmp).iterdir()}
                ro=sqlite3.connect("file:"+str(db)+"?mode=ro",uri=True)
                try:
                    result=d.audit_connection(ro,include_dbstat=True)
                    self.assertEqual(result["state"],"DIAGNOSTIC_ONLY")
                    self.assertEqual(ro.execute("PRAGMA query_only").fetchone(),(1,))
                    self.assertEqual(ro.execute("PRAGMA trusted_schema").fetchone(),(0,))
                    self.assertFalse(ro.in_transaction)
                    self.assertEqual(result["tables"]["candle_samples"]["sample_rows"],256)
                    self.assertFalse(result["tables"]["candle_samples"]["whole_table"])
                    self.assertEqual(result["page_metrics"]["state"],"OBSERVED_SQLITE_PAGE_GEOMETRY")
                    self.assertFalse(result["wal_checkpoint_executed"])
                    self.assertNotIn("PRIVATE",str(result))
                    self.assertEqual(raw_before,{p.name:p.stat().st_size for p in Path(tmp).iterdir()})
                    t=d.empty();t.update(state="PARTIAL",reason="DIAGNOSTIC_ONLY",root_effective_verified=True,private_mount_namespace_verified=True)
                    t["databases"]["observer"]=result
                    self.assertEqual(d.validate_root_receipt(t),t)
                    t["state"]="OBSERVED"
                    with self.assertRaises(ValueError):d.validate_root_receipt(t)
                finally:ro.close()
    def test_fixed_database_and_conventional_log_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"paper_v17").mkdir()
            db=root/"paper_v17/observer_v17.db"
            db.write_bytes(b"fixture")
            (db.parent/(db.name+"-wal")).write_bytes(b"wal")
            (db.parent/(db.name+"-shm")).symlink_to(db)
            fd=d.fixed_directory(root)
            try:
                observed=d.fixed_db_file_metadata(fd,d.DB_PATHS["observer"])
                self.assertEqual(observed["db"]["logical_bytes"],7)
                self.assertEqual(observed["wal"]["logical_bytes"],3)
                self.assertEqual(observed["shm"],{"state":"NO_VERIFICADO"})
                self.assertEqual(d.fixed_db_file_metadata(fd,d.DB_PATHS["history"])["db"],{"state":"NOT_PRESENT_AT_SAMPLE"})
            finally:os.close(fd)
            containers=root/"containers";containers.mkdir();name="a"*64
            (containers/name).mkdir()
            (containers/name/(name+"-json.log")).write_bytes(b"12345")
            (containers/name/(name+"-json.log.1.gz")).write_bytes(b"123")
            (containers/name/"SECRET").write_bytes(b"do not count")
            (containers/"unknown").mkdir()
            fd=d.fixed_directory(containers)
            try:
                logs=d.rootless_json_log_metadata(fd)
                self.assertEqual(logs["matched_files"],2)
                self.assertEqual(logs["logical_bytes"],8)
                self.assertEqual(logs["unknown_directory_entries"],1)
                self.assertFalse(logs["whole_docker_logs"])
                self.assertNotIn(name,str(logs));self.assertNotIn("SECRET",str(logs))
                t=d.empty();t.update(state="PARTIAL",reason="DIAGNOSTIC_ONLY",root_effective_verified=True,private_mount_namespace_verified=True,rootless_json_logs=logs)
                t["database_files"]["observer"]=observed
                self.assertEqual(d.validate_root_receipt(t),t)
                t["rootless_json_logs"]["raw_name"]="SECRET"
                with self.assertRaises(ValueError):d.validate_root_receipt(t)
            finally:os.close(fd)
    def test_unprivileged_capacity_cut_independent_of_sudo_and_no_artifact_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with patch.dict(d.SCOPES,{key:str(p) for key in d.CAPACITY_SCOPES}),patch.object(d.os,"getuid",return_value=1000),patch.object(d.os,"geteuid",return_value=1000),patch.object(d.pwd,"getpwuid",return_value=type("P",(),{"pw_name":"porotaadmin"})()),patch.object(d,"mount_call") as mount:
                cut=d.observe_capacity()
                self.assertEqual(cut["state"],"OBSERVED")
                self.assertEqual(d.validate_capacity_receipt(cut),cut)
                self.assertFalse(cut["automatic_go"])
                self.assertEqual(cut["artifact_required_bytes"],"NO_VERIFICADO")
                mount.assert_not_called()
                cut["filesystems"]["data"]["floor_ok"]=not cut["filesystems"]["data"]["floor_ok"]
                with self.assertRaises(ValueError):d.validate_capacity_receipt(cut)
        self.assertEqual(d.validate_capacity_receipt(d.empty_capacity()),d.empty_capacity())
    def test_bootstrap_source_pins_exact(self):
        self.assertEqual(a.verify_sources(ROOT),a.project_previous((ROOT/a.WORKFLOW).read_bytes()))
    def test_main_guard_projection_stage_and_partial_source_denied(self):
        import shutil
        workflow=ROOT/a.WORKFLOW
        self.assertEqual(g._root_storage_bootstrap_projection(ROOT,workflow,a.WORKFLOW_PREVIOUS_SHA256,managed=True),
                         a.project_previous(workflow.read_bytes()))
        with self.assertRaises(g.WorkflowAuthorityRed):
            g._root_storage_bootstrap_projection(ROOT,workflow,a.WORKFLOW_PREVIOUS_SHA256,managed=False)
        with self.assertRaises(g.WorkflowAuthorityRed):
            g._root_storage_bootstrap_projection(ROOT,workflow,"0"*64,managed=True)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in (a.WORKFLOW,a.MODULE,a.ROOT_AUDIT,a.ROOT_AUDIT_TEST,*a.PIN_PAIRS):
                target=root/name;target.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(ROOT/name,target)
            (root/a.ROOT_AUDIT).unlink()
            with self.assertRaises(g.WorkflowAuthorityRed):
                g._root_storage_bootstrap_projection(root,root/a.WORKFLOW,a.WORKFLOW_PREVIOUS_SHA256,managed=True)
    def test_untrusted_bootstrap_bytes_never_execute(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/a.MODULE
            path.parent.mkdir()
            marker=root/"UNTRUSTED_MUST_NOT_RUN"
            path.write_text("from pathlib import Path\nPath("+repr(str(marker))+").touch()\n")
            with self.assertRaisesRegex(g.WorkflowAuthorityRed,"ROOT_STORAGE_BOOTSTRAP_DENIED"):
                g._root_storage_bootstrap_transition(root,managed=True)
            self.assertFalse(marker.exists())
            with self.assertRaisesRegex(g.WorkflowAuthorityRed,"ROOT_STORAGE_BOOTSTRAP_STAGE"):
                g._root_storage_bootstrap_transition(root,managed=False)
            self.assertFalse(marker.exists())
    def test_bootstrap_module_cache_and_aliases_denied(self):
        import sys,types
        fake=types.ModuleType("scripts.rc6_root_storage_bootstrap_authority")
        fake.PIN_PAIRS={"untrusted":("a","b")}
        with patch.dict(sys.modules,{"scripts.rc6_root_storage_bootstrap_authority":fake}):
            self.assertEqual(g._root_storage_bootstrap_transition(ROOT,managed=True),a.PIN_PAIRS)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/a.MODULE;path.parent.mkdir()
            target=root/"alias.py";target.write_bytes((ROOT/a.MODULE).read_bytes())
            path.symlink_to(target)
            with self.assertRaisesRegex(g.WorkflowAuthorityRed,"ROOT_STORAGE_BOOTSTRAP_DENIED"):
                g._root_storage_bootstrap_module(root)
            path.unlink();os.link(target,path)
            with self.assertRaisesRegex(g.WorkflowAuthorityRed,"ROOT_STORAGE_BOOTSTRAP_DENIED"):
                g._root_storage_bootstrap_module(root)
            path.unlink();path.write_bytes(target.read_bytes())
            self.assertEqual(g._root_storage_bootstrap_module(root).PIN_PAIRS,a.PIN_PAIRS)
    def test_historical_fixture_and_plan_inverses_and_effective_pins(self):
        transition=g._root_storage_bootstrap_transition(ROOT,managed=True)
        self.assertEqual(transition,a.PIN_PAIRS)
        for name,(old,current) in a.PIN_PAIRS.items():
            raw=(ROOT/name).read_bytes()
            self.assertEqual(hashlib.sha256(a.project_source(name,raw)).hexdigest(),old)
            self.assertEqual(a.effective({name:old,"unchanged":"x"},transition),{name:current,"unchanged":"x"})
            with self.assertRaises(ValueError):a.project_source(name,raw+b"\n")
            with self.assertRaises(ValueError):a.effective({name:"0"*64},transition)
        with self.assertRaises(ValueError):a.effective({}, {})
        with self.assertRaises(g.WorkflowAuthorityRed):g._root_storage_bootstrap_transition(ROOT,managed=False)
    def test_sudo_denial_retains_independent_capacity_receipt(self):
        import json
        from contextlib import contextmanager
        from scripts import porota_actions_host as h
        @contextmanager
        def connection(_):
            yield ["fixture-ssh"],[],"fixture"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with patch.dict(d.SCOPES,{key:str(p) for key in d.CAPACITY_SCOPES}),patch.object(d.os,"getuid",return_value=1000),patch.object(d.os,"geteuid",return_value=1000),patch.object(d.pwd,"getpwuid",return_value=type("P",(),{"pw_name":"porotaadmin"})()):
                cut=d.observe_capacity()
            cap=subprocess.CompletedProcess([],0,json.dumps(cut).encode(),b"")
            deny=subprocess.CompletedProcess([],1,b"",b"")
            with patch.object(h,"connection",connection),patch.object(h,"ssh_run",side_effect=[cap,deny]) as ssh:
                self.assertEqual(d.run_receipt(p/"root.json",p/"cut.json"),2)
                self.assertEqual(json.loads((p/"cut.json").read_text()),cut)
                self.assertEqual(json.loads((p/"root.json").read_text())["state"],"HOLD")
                self.assertEqual(ssh.call_count,2)
    def test_worker_timeout_no_result_reuse(self):
        import time
        result=d.bounded_worker(lambda:time.sleep(1),0.05)
        self.assertEqual(result,{"state":"NO_VERIFICADO"})
    def test_storage_age_inodes_and_non_atomic_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/"f").write_bytes(b"fixture");os.link(p/"f",p/"link");os.mkfifo(p/"fifo")
            fd=d.fixed_directory(p)
            try:
                out=d.scope_metadata(fd)
                self.assertEqual(out["regular_files"],1)
                self.assertEqual(out["duplicate_hardlinks"],1)
                self.assertEqual(out["special_files"],1)
                self.assertFalse(out["cleanup_authority"] or out["scopes_additive"])
                self.assertEqual(d.scope_metadata(fd,max_entries=1)["status"],"HOLD")
            finally:os.close(fd)

if __name__=="__main__":unittest.main()

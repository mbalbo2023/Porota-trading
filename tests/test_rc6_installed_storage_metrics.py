"""New storage evidence and budget regression, with a real temporary filesystem."""
from __future__ import annotations

import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import os
import unittest
from unittest.mock import patch

from scripts import rc6_installed_storage_metrics as m


class InstalledStorageMetricsTest(unittest.TestCase):
    def setUp(self):
        # This is always private off-host test data, never a deployed DB.
        self.tmp = TemporaryDirectory(dir=os.getcwd())
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.paper = self.data / "paper_v17"
        self.store = self.root / "docker"
        self.state = self.root / "state"
        self.releases = self.state / "releases"
        for p in (self.paper, self.store, self.releases/"release-a"):
            p.mkdir(mode=0o700, parents=True)
        self.observer = self.paper / "observer_v17.db"
        self.history = self.data / "market_history.db"
        self.observer.write_bytes(b"not a database")
        self.history.write_bytes(b"not a database either")
        (self.paper / "observer_v17.db-wal").write_bytes(b"WAL")
        (self.releases/"release-a"/"source.py").write_bytes(b"some source bytes")
        self.identity = SimpleNamespace(uid=os.geteuid(), store=self.store, state=self.state)
        self.manager = SimpleNamespace(root=self.root, identity=self.identity)
        meta = self.observer.stat()
        self.expected = {"device":meta.st_dev,"inode":meta.st_ino,
                         "paper_mode":"PRODUCTION_PAPER","real_orders_sent":0}

    def observe(self):
        return m.observe_installed_storage(self.manager, {"database":self.expected})

    def test_exact_db_and_filesystem_and_source_counts(self):
        actual = self.observe()
        self.assertEqual(actual["state"], "OBSERVED")
        self.assertEqual(actual["payload_bytes_read"], 0)
        self.assertEqual(actual["host_mutations"], 0)
        self.assertFalse(actual["deletion_authority"])
        self.assertEqual(actual["observer_db"]["main"]["logical_bytes"], self.observer.stat().st_size)
        self.assertEqual(actual["observer_db"]["main"]["allocated_bytes"], self.observer.stat().st_blocks*512)
        self.assertEqual(actual["observer_db"]["-wal"]["logical_bytes"], 3)
        self.assertEqual(actual["observer_db"]["-shm"], {"present":False,"logical_bytes":0,"allocated_bytes":0})
        self.assertEqual(actual["history_db"]["main"]["logical_bytes"], self.history.stat().st_size)
        self.assertEqual(actual["release_sources"]["files"], 1)
        self.assertEqual(actual["release_sources"]["logical_bytes"], 17)
        for scope in ("data","docker","state"):
            self.assertEqual(actual["filesystems"][scope]["device"], self.data.stat().st_dev)
        # Neither filename nor host path nor contents are serialized.
        raw = json.dumps(actual)
        for secret in (str(self.root),"release-a","source.py","not a database"):
            self.assertNotIn(secret, raw)

    def test_never_opens_payload_or_attempts_or_external(self):
        attempts = self.state/"attempts"
        attempts.mkdir()
        (attempts/"secret.env").write_text("password")
        (self.root/"not-our-scope").mkdir()
        real_open, real_scandir = os.open, os.scandir
        def guarded_open(path, flags, *args, **kw):
            self.assertTrue(flags & os.O_DIRECTORY)
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertNotIn(str(path), ("attempts","secret.env","observer_v17.db","market_history.db","source.py"))
            return real_open(path, flags, *args, **kw)
        def guarded_scan(fd, *args, **kw):
            self.assertNotIn("attempts", os.readlink(f"/proc/self/fd/{fd}"))
            return real_scandir(fd,*args,**kw)
        with patch.object(m.os,"open",guarded_open), patch.object(m.os,"scandir",guarded_scan):
            self.assertEqual(self.observe()["state"],"OBSERVED")

    def test_replacement_db_identity_rejected_and_other_metrics_preserved(self):
        self.observer.rename(self.paper/"prior")
        self.observer.write_bytes(b"another")
        report=self.observe()
        self.assertEqual(report["state"],"PARTIAL")
        self.assertEqual(report["observer_db"],{"state":"BLOQUEADO","reason":"OBSERVER_DATABASE_IDENTITY_CHANGED"})
        self.assertEqual(report["filesystems"]["data"]["state"],"OBSERVED")

    def test_sidecar_symlink_and_hardlink_rejected(self):
        link=self.paper/"observer_v17.db-wal"
        link.unlink()
        link.symlink_to(self.history)
        result=self.observe()
        self.assertEqual(result["observer_db"]["state"],"BLOQUEADO")
        link.unlink()
        os.link(self.history,link)
        self.assertEqual(self.observe()["observer_db"]["state"],"BLOQUEADO")

    def test_release_alias_and_fifo_fail_closed(self):
        p=self.releases/"release-a"/"alias"
        p.symlink_to(self.observer)
        self.assertEqual(self.observe()["release_sources"]["state"],"BLOQUEADO")
        p.unlink()
        os.mkfifo(p)
        self.assertEqual(self.observe()["release_sources"]["state"],"BLOQUEADO")

    def test_budget_failure_no_partial_retained_files_or_claim(self):
        with patch.object(m,"MAX_ENTRIES",1):
            observed=self.observe()
        self.assertEqual(observed["state"],"PARTIAL")
        self.assertEqual(observed["release_sources"],{"state":"BLOQUEADO","reason":"RELEASE_METADATA_BUDGET"})
        with patch.object(m,"MAX_SECONDS",-1):
            observed=self.observe()
        self.assertEqual(observed["release_sources"]["reason"],"RELEASE_METADATA_BUDGET")

    def test_binding_bad_safety_and_bool_rejected(self):
        for change in ({"real_orders_sent":1},{"real_orders_sent":False},{"paper_mode":"LIVE"},{"device":True}):
            with self.subTest(change=change):
                self.expected.update(change)
                self.assertEqual(self.observe()["state"],"BLOQUEADO")
                self.expected.update({"device":self.observer.stat().st_dev,
                    "paper_mode":"PRODUCTION_PAPER","real_orders_sent":0})

    def test_missing_history_does_not_report_zero_database(self):
        self.history.unlink()
        report=self.observe()
        self.assertEqual(report["history_db"],{"state":"BLOQUEADO","reason":"DATABASE_FILE_MISSING"})
        self.assertEqual(report["state"],"PARTIAL")

    def test_fixed_thresholds_and_inode_admission(self):
        def test(free, inodes):
            vfs=SimpleNamespace(f_frsize=1024,f_blocks=20*m.GIB//1024,
                 f_bavail=free//1024,f_files=100,f_favail=inodes)
            with m._open_path(self.data,os.geteuid()) as fd, patch.object(m.os,"fstatvfs",return_value=vfs):
                return m._filesystem(fd)["headroom"]
        for free,inodes,expected in ((8*m.GIB,10,"GREEN"),(7*m.GIB,9,"BELOW_RESERVE_OR_INODES"),
            (6*m.GIB,10,"EARLY_WARNING"),(2*m.GIB,10,"EARLY_WARNING"),
            (m.GIB,10,"BELOW_RESERVE_OR_INODES"),(0,10,"CRITICAL")):
            self.assertEqual(test(free,inodes),expected)

    def test_net_loss_linear_scenario_not_exponential_or_authority(self):
        prior={"device":1,"total_bytes":20*m.GIB,"free_bytes":10*m.GIB}
        current={**prior,"free_bytes":9*m.GIB}
        result=m.compare_filesystems(prior,current,elapsed_seconds=3600)
        self.assertEqual(result["net_loss_bytes"],m.GIB)
        self.assertEqual(result["seconds_to_green_threshold"],7200)
        self.assertEqual(result["seconds_to_reserve"],25200)
        self.assertEqual(m.compare_filesystems(current,prior,elapsed_seconds=3600)["seconds_to_reserve"],None)
        with self.assertRaises(m.StorageHold):
            m.compare_filesystems(prior,{**current,"device":2},elapsed_seconds=3600)
        with self.assertRaises(m.StorageHold):
            m.compare_filesystems(prior,current,elapsed_seconds=True)

    def test_actual_policy_thresholds_and_installed_integration(self):
        repo=Path(__file__).resolve().parents[1]
        disk=json.loads((repo/"ops/policy/rc6-disk-housekeeping-v1.json").read_text())["disk"]
        self.assertEqual((m.GREEN_FREE,m.RESERVE,m.CRITICAL,m.MIN_INODE_PERCENT),
           (disk["green_free_bytes"],disk["post_cleanup_min_free_bytes"],disk["critical_free_bytes"],disk["min_inode_free_percent"]))
        # Exercise the exact real postflight adapter body without booting
        # Docker/systemd. The old source lacks storage entirely (RED baseline).
        parsed=ast.parse((repo/"scripts/rc6_iol_installed_inventory.py").read_text())
        func=next(node for node in parsed.body if isinstance(node,ast.FunctionDef) and node.name=="run_host_inventory")
        def require(ok,reason):
            if not ok: raise RuntimeError(reason)
        class Hold(Exception): pass
        from datetime import datetime, timezone
        ns={"require":require,"Hold":Hold,"SCHEMA":"porota.iol.installed-inventory.v1",
            "_runtime_from_container":lambda *a,**k:{"observer":{"real_orders_sent":0}},
            "_scheduler_inventory":lambda:{"timers":{}},"_scheduled_t10":lambda *a,**k:{},
            "_dashboard":lambda *a,**k:{}, "datetime":datetime,"timezone":timezone}
        compiled=ast.Module(body=[func],type_ignores=[])
        exec(compile(compiled,"installed function","exec"),ns)
        current={"state":"VALIDADO_RUNTIME","market_provider":"IOL_REST","attempt":"test",
            "source_sha":"a"*40,"source_tree":"b"*40,"image_id":"sha256:"+"c"*64,
            "database":self.expected}
        report=ns["run_host_inventory"](self.manager,current)
        self.assertIn("storage",report)
        self.assertEqual(report["storage"]["state"],"OBSERVED")
        self.assertEqual(report["real_orders_sent"],0)
        self.assertEqual(report["source_sha"],current["source_sha"])
        self.assertTrue(report["read_only"])


if __name__=="__main__":
    unittest.main()

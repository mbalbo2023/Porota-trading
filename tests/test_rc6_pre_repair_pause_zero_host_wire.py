"""Portable host/transport wire regression. All observation fixtures synthetic."""
import hashlib
import json
import os
import sqlite3
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from scripts import rc6_pre_repair_pause_zero_host as host
from scripts import rc6_pre_repair_pause_zero_core as core
from scripts import rc6_pre_repair_pause_zero_adapter as adapter
from scripts import rc6_pre_repair_pause_zero_transport as transport
from scripts import rc6_fci_namespace_transport as prior

ROOT=Path(__file__).resolve().parents[1]
def raw(name):return (ROOT/"scripts"/(name+".py")).read_bytes()
def sha(x):return hashlib.sha256(x).hexdigest()
def fake_argv():
    return ("/usr/bin/ssh",*prior.SSH_FLAGS,"-i","/tmp/rc6-audit-ssh-fixture/key","-o",
            "UserKnownHostsFile=/tmp/rc6-audit-ssh-fixture/known_hosts","--","porotaadmin@fixed.invalid",
            shlex.join(prior.REMOTE_COMMAND))
def success_component():
    return {"schema":"rc6.pre-repair-pause-zero-component.v1","state":host.PASS,"paper_mode":"PRODUCTION_PAPER",
            "real_orders_sent":0,"pause_sha256":host.PAUSE_SHA,"current_binding":"NO_VERIFICADO",
            "installed_source_custody":"NOT_AUTHENTICATED","mutation_authority":False,"repair_authority":False,
            "release_authority":False,"automatic_go":False}

class Test(unittest.TestCase):
    def test_exact_source_pins(self):
        for name,pin in (("rc6_pre_repair_pause_zero_core",host.CORE_PIN),("rc6_pre_repair_pause_zero_adapter",host.ADAPTER_PIN),
                         ("rc6_droplet_identity_guard",host.IDENTITY_PIN),("rc6_current_metadata_devnull",host.NULL_PIN)):
            self.assertEqual(sha(raw(name)),pin,name)
    def test_wire_and_stage_strict(self):
        self.assertEqual(host.component_result(success_component()),host.wire())
        self.assertEqual(transport.decode_wire(host.canonical(host.wire()),0),host.wire())
        for stage in host.HOST_STAGES:
            self.assertEqual(transport.decode_wire(host.canonical(host.wire(stage=stage)),2),host.wire(stage=stage))
        x=host.wire(stage="TRANSPORT_SSH_TIMEOUT")
        with self.assertRaises(transport.TransportHold):transport.decode_wire(host.canonical(x),2)
        self.assertEqual(transport.decode_wire(host.canonical(x),2,allow_transport=True),x)
        for patch_ in ({"real_orders_sent":False},{"real_orders_sent":1},{"automatic_go":True},{"repair_authority":True},
                       {"current_binding":"VALIDATED_RUNTIME"},{"physical_runtime":"VALIDATED_RUNTIME"},
                       {"stage":"UNKNOWN"},{"password":"fixture"},{"previous_receipt_sha256":"0"*64}):
            with self.subTest(patch_=patch_),self.assertRaises(transport.TransportHold):
                transport.decode_wire(host.canonical({**host.wire(),**patch_}),0)
        for bad in (b'{"schema":1,"schema":2}',b'{"state":NaN}',host.canonical(host.wire())+b" ",b"not JSON",b"x"*4097):
            with self.assertRaises(transport.TransportHold):transport.decode_wire(bad,0)
        with self.assertRaises(transport.TransportHold):transport.decode_wire(host.canonical(host.wire()),2)
        with self.assertRaises(transport.TransportHold):transport.decode_wire(host.canonical(host.wire(stage="OBSERVATION")),0)
        with self.assertRaises(host.Hold):host.component_result({**success_component(),"real_orders_sent":False})
    def test_transport_actual_local_pipe_no_ssh(self):
        response=host.canonical(host.wire(stage="OBSERVATION"));real=subprocess.Popen; seen=[]
        def spawn(argv,**kw):
            seen.append(argv)
            return real(("/usr/bin/python3","-I","-B","-S","-c",
                         "import sys; x=sys.stdin.buffer.read(); assert x==b'fixture'; sys.stdout.buffer.write("+repr(response)+"); sys.exit(2)"),**kw)
        rc,out=transport._bounded_exchange(fake_argv(),b"fixture",_popen=spawn)
        self.assertEqual(rc,2);self.assertEqual(transport.decode_wire(out,rc)["stage"],"OBSERVATION")
        with self.assertRaises(transport.TransportHold):
            transport._bounded_exchange(fake_argv()[:-1]+("arbitrary command",),b"fixture",_popen=spawn)
        self.assertEqual(len(seen),1)
    def test_payload_rejects_wrong_source(self):
        pins={name:sha((ROOT/name).read_bytes()) for name in (transport.ACTOR,transport.CORE,transport.ADAPTER)}
        with self.assertRaises(prior.TransportHold):
            transport.build_payload(ROOT,{**pins,transport.CORE:"0"*64},("123456","nyc1"),b"x",b"y",{})
        with self.assertRaises(core.Hold):
            transport.build_payload(ROOT,pins,("123456","nyc1"),b"x",b"y",{})
    def test_real_wal_and_exact_query_guard(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"observer_v17.db";writer=sqlite3.connect(path)
            try:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0],"wal")
                writer.executescript("CREATE TABLE observer_state(id,mode,real_orders_sent);CREATE TABLE paper_workspace(id,dataset_id);INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);INSERT INTO paper_workspace VALUES(1,'fixture');")
                writer.commit()
                for p in Path(td).iterdir():p.chmod(0o600)
                def capture():
                    fd=os.open(td,adapter.DIR_FLAGS)
                    try:return (),adapter._db_fixture(fd,(os.getuid(),os.getgid()),base_mount=adapter.mount(fd))
                    finally:os.close(fd)
                side=adapter.Sidecars(capture);baseline=side()
                q=adapter.QueryModule(path.as_uri()+"?mode=ro",side)
                with self.assertRaises(adapter.Hold):q.connect(path.as_uri()+"?mode=rw",uri=True,timeout=3)
                r=q.connect(q.uri,uri=True,timeout=3)
                try:
                    with self.assertRaises(adapter.Hold):r.execute("DELETE FROM observer_state")
                    r.execute(adapter.QUERIES[0]);r.execute(adapter.QUERIES[1])
                    self.assertEqual(r.execute(adapter.QUERIES[2]).fetchall(),[(1,"PRODUCTION_PAPER",0)])
                    self.assertEqual(r.execute(adapter.QUERIES[3]).fetchall(),[(1,"fixture")])
                    with self.assertRaises(adapter.Hold):r.execute("COMMIT")
                finally:r.close()
                self.assertEqual(side(),baseline)
                self.assertEqual(writer.execute("SELECT real_orders_sent FROM observer_state").fetchone(),(0,))
                # Unexpected journal and symlink alias fail before SQL.
                j=Path(str(path)+"-journal");j.symlink_to(path)
                try:
                    with self.assertRaises(adapter.Hold):side()
                finally:j.unlink()
            finally:writer.close()
    def test_metadata_mode_and_path_denials(self):
        with tempfile.TemporaryDirectory() as td:
            parent=os.open(td,adapter.DIR_FLAGS)
            try:
                path=Path(td)/"paper_v17";path.mkdir(mode=0o700)
                owner={(os.getuid(),os.getgid())}
                with adapter._directory(parent,"paper_v17",owner):pass
                path.chmod(0o720)
                with self.assertRaises(adapter.Hold):
                    with adapter._directory(parent,"paper_v17",owner):pass
                path.chmod(0o700)
                alias=Path(td)/"config.json";alias.symlink_to(path)
                with self.assertRaises(adapter.Hold):adapter._absent(parent,"config.json")
            finally:os.close(parent)
        r=types.SimpleNamespace(active_pid=None,allowed=lambda *args:False)
        hook=adapter.audit(r)
        hook("open",("paper_v17",None,adapter.DIR_FLAGS))
        hook("sqlite3.connect",(adapter.DB.as_uri()+"?mode=ro",))
        for event,args in (("open",("state",None,adapter.DIR_FLAGS)),("open",("observer_v17.db",None,os.O_RDONLY)),
                           ("open",(str(adapter.HOME/".local/state/porota-rc6/current.json"),None,os.O_RDONLY)),
                           ("os.chmod",()),("sqlite3.connect",(adapter.DB.as_uri()+"?mode=rw",))):
            with self.subTest(event=event,args=args),self.assertRaises(adapter.Hold):hook(event,args)
    def test_real_isolated_child_wire_synthetic_cut(self):
        # Tests load the actual pinned host/core/adapter, then deliberately
        # replace physical identity and runtime adapters *inside this fixture*.
        # There is no production seam, no real socket/SSH or host path access.
        child=r'''
import contextlib,hashlib,sys,types,pathlib,os
h=types.ModuleType("host");sys.modules["host"]=h
exec(compile(HOST,"<actual-host-source>","exec"),h.__dict__)
h.PREVIOUS_RECEIPT_SHA=hashlib.sha256(b"ancestor-fixture").hexdigest()
h.RUNTIME_SHA=hashlib.sha256(b"runtime-fixture").hexdigest()
base=h._module
order=[]
def module(name,source,pin):
    m=base(name,source,pin)
    if name.endswith("_core"):
        m.candidate=lambda *args:None
        m.original_document=lambda *args:None
        m.MemoryLoader=lambda *args:None
    if name.endswith("_identity"):
        m.verify_fixed_account=lambda:order.append("account")
        m.verify=lambda *args:order.append("identity")
    if name.endswith("_fixed_null"):
        @contextlib.contextmanager
        def streams():
            assert order==["account","identity"];order.append("null")
            yield object()
        m.fixed_null_streams=streams
    if name.endswith("_adapter"):
        def observe(c,ancestor,runtime,sources,pair):
            assert order==["account","identity","null"]
            if FAILURE=="sidecars":
               return {"schema":"rc6.pre-repair-pause-zero-component.v1","state":"HOLD","stage":"OBSERVATION","real_orders_sent":None,
                    "current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED","mutation_authority":False,
                    "repair_authority":False,"release_authority":False,"automatic_go":False}
            pause={"receipt_sha256":h.PAUSE_SHA};db={"device":1,"inode":2,"real_orders_sent":0}
            doc={"database":db,"operator_pause":{"intent":pause},"daemon_id":"fixture","roles":{"dashboard":"d","observer":"o"}}
            ident=types.SimpleNamespace(uid=1000,gid=1000,name="porotaadmin",home=pathlib.Path("/home/porotaadmin"))
            class Fake:
                def __init__(self,*args,**kw):pass
                def boundary(self):return "fixture"
                def check_role(self,doc,role):
                    return {"Id":doc["roles"][role],"State":{"Running":FAILURE!="role","Restarting":False,"Pid":2,"StartedAt":"fixture"},"RestartCount":0}
                def read_operator_pause(self):return None if FAILURE=="pause" else pause
                def observe_transition_pause(self,*args):return c.GATE
            try:
                return c.observe_cuts(types.SimpleNamespace(Host=Fake,database_snapshot=lambda _:db),ident,doc,
                    audited_docker=object(),sidecar_identity=lambda:((1,2,1000),(1,3,1000),(1,4,1000)))
            except c.Hold:
                return {"schema":"rc6.pre-repair-pause-zero-component.v1","state":"HOLD","stage":"OBSERVATION","real_orders_sent":None,
                    "current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED","mutation_authority":False,
                    "repair_authority":False,"release_authority":False,"automatic_go":False}
        m.observe_after_verified_identity=observe
    return m
h._module=module
req={"role":h.ROLE,"previous_receipt_sha256":h.PREVIOUS_RECEIPT_SHA,"metadata_id":"123456","metadata_region":"nyc1",
     "core":CORE,"adapter":ADAPTER,"identity_guard":IDENTITY,"null_guard":NULL,"ancestor_raw":b"ancestor-fixture",
     "runtime_raw":b"runtime-fixture","canonical_sources":{}}
if FAILURE=="arbitrary":req["command"]="not allowed"
# Restore production receipt pins only for serialization, after input verification.
try:r=h._observe(req)
except h.Hold:r=h.wire(stage=h._STAGE)
r["previous_receipt_sha256"]=REAL_PREVIOUS
sys.stdout.buffer.write(h.canonical(r));sys.exit(0 if r["state"]==h.PASS else 2)
'''
        fields={"HOST":raw("rc6_pre_repair_pause_zero_host"),"CORE":raw("rc6_pre_repair_pause_zero_core"),
                "ADAPTER":raw("rc6_pre_repair_pause_zero_adapter"),"IDENTITY":raw("rc6_droplet_identity_guard"),
                "NULL":raw("rc6_current_metadata_devnull"),"REAL_PREVIOUS":host.PREVIOUS_RECEIPT_SHA}
        for failure in ("none","sidecars","pause","role","arbitrary"):
            with self.subTest(failure=failure):
                prefix="".join(k+"="+repr(v)+"\n" for k,v in {**fields,"FAILURE":failure}.items())
                out=subprocess.run(["/usr/bin/python3","-I","-B","-S","-"],input=(prefix+child).encode(),capture_output=True,timeout=15)
                self.assertIn(out.returncode,(0,2),out.stderr)
                receipt=transport.decode_wire(out.stdout,out.returncode)
                self.assertEqual(receipt["state"],host.PASS if failure=="none" else "HOLD")
                self.assertEqual(receipt["real_orders_sent"],0 if failure=="none" else None)
                self.assertFalse(receipt["repair_authority"])
if __name__=="__main__":unittest.main()

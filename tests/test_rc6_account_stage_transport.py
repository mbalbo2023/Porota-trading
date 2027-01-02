import ast
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from scripts import rc6_account_stage_transport as m
BASE=Path(__file__).resolve().parents[1]

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);(self.root/"scripts").mkdir()
        source_paths={
            m.IDENTITY_PATH:BASE/m.IDENTITY_PATH,
            m.PAYLOAD_PATH:BASE/m.PAYLOAD_PATH,
            m.TEMPLATE_PATH:BASE/m.TEMPLATE_PATH,
        }
        for path,source in source_paths.items():(self.root/path).write_bytes(source.read_bytes())
        self.raws=m.read_exact_sources(self.root)
        self.env={**m.BASE_CONTEXT,"GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":"1234",
                  "DO_HOST":"test.invalid","DO_USER":"porotaadmin","DO_SSH_KEY":"fixture-private",
                  "DO_KNOWN_HOSTS":"fixture-known","RC6_EXPECTED_DO_ID":"987654","RC6_EXPECTED_DO_REGION":"fixture1"}
        self.event=json.dumps({"inputs":{"operation":m.OPERATION}}).encode()
        self.wire_program=m.build_wire_program(self.raws)
        self.remote=types.ModuleType("remote_fixture")
        # Module name is not __main__; no host/metadata access occurs.
        exec(compile(self.wire_program,"<local-template>","exec"),self.remote.__dict__)
        self.probe=types.ModuleType("probe_fixture")
        exec(compile(self.raws[m.PAYLOAD_PATH],"<local-payload-parser>","exec"),self.probe.__dict__)
        self.receipt={"schema":self.probe.SCHEMA,"state":"OBSERVED","reason":"DIAGNOSTIC_ONLY",
          "account_verified":True,"state_directory_device":1,"state_directory_mount_id":1,
          "top_entries_examined":0,"stage_entries":0,"unclassified_stage_like_entries":0,"stages":[],**self.probe.NO_AUTH}
    def successful(self):
        return m.Capture(0,json.dumps(self.remote.wire(True,self.receipt,"DIAGNOSTIC_ONLY")).encode(),b"")
    def call(self,fn,env=None,event=None):
        return m.proposed_observation(self.env if env is None else env,self.event if event is None else event,
                                      self.root,capture=fn)
    def forbid(self,*a,**k):raise AssertionError("unexpected transport")
    def test_one_fixed_nonroot_call_and_no_raw_secret_in_receipt(self):
        calls=[];paths=[]
        def fake(argv,data,**opts):
            calls.append(argv)
            self.assertEqual(data,self.wire_program)
            self.assertEqual(opts,{"deadline":20,"max_out":65536,"max_err":4096})
            self.assertEqual(argv[0],"/usr/bin/ssh")
            self.assertEqual(argv[-2],"porotaadmin@test.invalid")
            self.assertEqual(shlex.split(argv[-1]),["/usr/bin/python3","-I","-S","-B","-","--expected-id","987654","--expected-region","fixture1"])
            self.assertIn("ClearAllForwardings=yes",argv);self.assertIn("StrictHostKeyChecking=yes",argv)
            self.assertIn("IdentityAgent=none",argv);self.assertIn("ProxyCommand=none",argv)
            self.assertNotIn("sudo"," ".join(argv));self.assertNotIn("scp"," ".join(argv))
            key=Path(argv[argv.index("-i")+1]);known=Path(next(x.split("=",1)[1] for x in argv if x.startswith("UserKnownHostsFile=")))
            for path in (key,known):self.assertEqual(path.stat().st_mode&0o777,0o600);paths.append(path)
            return self.successful()
        out=self.call(fake);self.assertEqual(len(calls),1)
        self.assertEqual(out["state"],"OBSERVED");self.assertTrue(out["identity_reported_by_same_wire"])
        self.assertTrue(out["wire_shape_verified"]);self.assertEqual(out["wire_program_sha256"],m.sha(self.wire_program))
        self.assertEqual(out["coordinates"]["run_id"],"1234")
        self.assertFalse(out["cleanup_authority"]);self.assertFalse(out["remote_process_exit_independently_verified"])
        self.assertTrue(all(not p.exists() for p in paths))
        raw=json.dumps(out)
        for secret in ("fixture-private","fixture-known","987654","fixture1","test.invalid"):
            self.assertNotIn(secret,raw)
    def test_exact_predecessor_ssh_options_preserved_and_only_tightened(self):
        source=(BASE/"scripts/porota_actions_host.py").read_bytes()
        self.assertEqual(m.sha(source),"7b577eafac88bd2a14a0bebcc483ef55e7b24bad455fe7609e38dd99dcbdc213")
        module=ast.parse(source)
        connection=next(n for n in module.body if isinstance(n,ast.FunctionDef) and n.name=="connection")
        assignment=next(n for n in ast.walk(connection) if isinstance(n,ast.Assign)
                         and any(isinstance(t,ast.Name) and t.id=="options" for t in n.targets))
        with m.strict_argv(m.config_values(self.env)) as argv:
            keypath=Path(argv[argv.index("-i")+1])
            hostpath=Path(next(x.split("=",1)[1] for x in argv if x.startswith("UserKnownHostsFile=")))
            old=eval(compile(ast.Expression(assignment.value),"<exact-options>","eval"),
                     {"__builtins__":{"str":str}},{"keypath":keypath,"hostpath":hostpath})
            self.assertEqual(argv[1:1+len(old)],old)
            self.assertEqual(argv[1+len(old):-2],["-o","ClearAllForwardings=yes","-o","ForwardAgent=no",
              "-o","ForwardX11=no","-o","PermitLocalCommand=no","-o","RequestTTY=no","-o","EscapeChar=none",
              "-o","ConnectionAttempts=1","-T"])
    def test_remote_template_source_pin_not_bypassable(self):
        with self.assertRaisesRegex(ValueError,"^SOURCE_PIN$"):
            self.remote.verified_module(b"aW1wb3J0IG9z",m.SOURCE_PINS[m.IDENTITY_PATH],"_bad")
    def test_context_and_event_drift_never_transport(self):
        for key in (*m.BASE_CONTEXT,"GITHUB_SHA","GITHUB_WORKFLOW_SHA","GITHUB_RUN_ID"):
            env=dict(self.env);env[key]="wrong"
            with self.subTest(key=key):self.assertEqual(self.call(self.forbid,env=env)["reason"],"CONTEXT_UNVERIFIED")
        for input_raw in (b'{"inputs":{"operation":"inspect-root-storage"}}',b'{"inputs":{"operation":"inspect-account-stage-metadata","path":"/"}}',
                          b'{"inputs":{},"inputs":{"operation":"inspect-account-stage-metadata"}}'):
            self.assertEqual(self.call(self.forbid,event=input_raw)["reason"],"CONTEXT_UNVERIFIED")
    def test_payload_or_identity_pin_drift_holds_before_transport(self):
        for path in m.SOURCE_PINS:
            p=self.root/path;p.write_bytes(self.raws[path]+b" ")
            self.assertEqual(self.call(self.forbid)["reason"],"SOURCE_PIN")
            p.write_bytes(self.raws[path])
    def test_source_symlink_and_hardlink_rejected(self):
        p=self.root/m.PAYLOAD_PATH;target=self.root/"elsewhere";p.rename(target);p.symlink_to(target)
        self.assertEqual(self.call(self.forbid)["reason"],"SOURCE_IO")
        p.unlink();os.link(target,p)
        self.assertEqual(self.call(self.forbid)["reason"],"SOURCE_IO")
    def test_bad_config_never_transport(self):
        for k,v in (("DO_USER","root"),("DO_HOST","-option"),("DO_SSH_KEY",""),("RC6_EXPECTED_DO_ID",";rm"),("RC6_EXPECTED_DO_REGION","missing")):
            env=dict(self.env);env[k]=v
            with self.subTest(k=k):self.assertEqual(self.call(self.forbid,env=env)["reason"],"CONFIG_UNVERIFIED")
    def test_no_probe_if_same_interpreter_identity_fails(self):
        identity=types.SimpleNamespace(verify_fixed_account=lambda:None,verify=lambda *a:(_ for _ in ()).throw(ValueError("secret")))
        calls=[]
        def load(encoded,pin,name):
            calls.append(name);return identity
        with patch.object(self.remote,"verified_module",side_effect=load):
            wire,code=self.remote.execute(["--expected-id","987654","--expected-region","fixture1"])
        self.assertEqual(calls,["_rc6_pinned_identity"]);self.assertEqual(code,2)
        self.assertEqual(wire["reason"],"IDENTITY_UNVERIFIED");self.assertIsNone(wire["probe"])
    def test_same_interpreter_order_identity_then_probe_no_network(self):
        calls=[]
        identity=types.SimpleNamespace(verify_fixed_account=lambda:calls.append("account"),verify=lambda *a:calls.append("physical"))
        payload=types.SimpleNamespace(validate_receipt=lambda r:self.receipt,observe_fixed_account=lambda:calls.append("probe"))
        with patch.object(self.remote,"verified_module",side_effect=[identity,payload]):
            wire,code=self.remote.execute(["--expected-id","987654","--expected-region","fixture1"])
        self.assertEqual(calls,["account","physical","probe"]);self.assertEqual(code,0)
        self.assertEqual(wire["probe"],self.receipt)
    def test_illegal_remote_arguments_fail_before_module_load(self):
        with patch.object(self.remote,"verified_module",side_effect=self.forbid):
            for args in ([],["--expected-id","987654","--expected-region","fixture1","--path","/"],["--expected-id",";bad","--expected-region","fixture1"]):
                wire,code=self.remote.execute(args);self.assertEqual(code,2);self.assertEqual(wire["reason"],"SELECTORS_UNVERIFIED")
    def test_corrupt_wire_never_exposes_raw_stderr_or_extra_fields(self):
        good=self.successful()
        variants=[m.Capture(0,good.stdout,b"fixture-secret-stderr"),m.Capture(0,b"fixture-secret-stdout",b""),m.Capture(255,good.stdout,b""),
                  m.Capture(2,good.stdout,b"")]
        wire=json.loads(good.stdout)
        for key,value in (("identity_verified",False),("payload_sha256","0"*64),("additional","fixture-secret")):
            altered=dict(wire);altered[key]=value;variants.append(m.Capture(0,json.dumps(altered).encode(),b""))
        for result in variants:
            out=self.call(lambda *a,**k:result)
            self.assertEqual(out["state"],"HOLD");self.assertEqual(out["reason"],"WIRE_UNVERIFIED")
            self.assertIsNone(out["observation"]);self.assertNotIn("fixture-secret",json.dumps(out))
    def test_probe_hold_preserved_not_success(self):
        raw=self.remote.wire(True,self.probe.hold("TIME_BUDGET",account=True),"PROBE_HOLD")
        out=self.call(lambda *a,**k:m.Capture(2,json.dumps(raw).encode(),b""))
        self.assertEqual(out["state"],"HOLD");self.assertEqual(out["reason"],"PROBE_HOLD")
        self.assertEqual(out["observation"]["reason"],"TIME_BUDGET")
        self.assertFalse(out["writer_exclusion_verified"])
    def test_stream_error_timeout_typed_without_remote_completion(self):
        for reason in ("TRANSPORT_TIMEOUT","TRANSPORT_OUTPUT_BOUND","TRANSPORT_IO"):
            def bad(*a,**k):raise m.Hold(reason)
            out=self.call(bad)
            self.assertEqual(out["reason"],reason);self.assertFalse(out["remote_process_exit_independently_verified"])

class BoundedCaptureTests(unittest.TestCase):
    # These local subprocesses execute only synthetic Python code, not ssh.
    def capture(self,code,data=b"x"*100000,**kw):
        return m._capture([sys.executable,"-I","-S","-B","-c",code],data,**kw)
    def test_full_duplex_drains_all_three_streams(self):
        code="import sys;sys.stdout.buffer.write(b'o'*32000);sys.stdout.flush();sys.stderr.buffer.write(b'e'*1024);sys.stderr.flush();x=sys.stdin.buffer.read();sys.stdout.buffer.write(str(len(x)).encode())"
        result=self.capture(code)
        self.assertEqual(result.code,0);self.assertEqual(result.stdout,b"o"*32000+b"100000");self.assertEqual(result.stderr,b"e"*1024)
    def test_stdout_cap_before_accumulation(self):
        code="import sys;sys.stdout.buffer.write(b'x'*1000000);sys.stdout.flush();sys.stdin.buffer.read()"
        with self.assertRaisesRegex(m.Hold,"^TRANSPORT_OUTPUT_BOUND$"):self.capture(code,max_out=1024)
    def test_stderr_cap_before_accumulation(self):
        code="import sys;sys.stderr.buffer.write(b'x'*1000000);sys.stderr.flush();sys.stdin.buffer.read()"
        with self.assertRaisesRegex(m.Hold,"^TRANSPORT_OUTPUT_BOUND$"):self.capture(code,max_err=512)
    def test_timeout_when_input_or_output_blocks(self):
        code="import time;time.sleep(10)"
        with self.assertRaisesRegex(m.Hold,"^TRANSPORT_TIMEOUT$"):self.capture(code,deadline=.15)
    def test_early_child_exit_with_unconsumed_input_is_hold(self):
        with self.assertRaisesRegex(m.Hold,"^TRANSPORT_IO$"):self.capture("pass")

if __name__=="__main__":unittest.main()

import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from scripts import rc6_a14_prior_acquisition as a


def fixture(role="product"):
    body=b"synthetic archive, not historical evidence"
    aid, _, _, jid=a.PINS[role]
    pin=(aid,len(body),hashlib.sha256(body).hexdigest(),jid)
    time=lambda s:f"2026-12-31T14:3{s}Z"
    artifact={"id":aid,"name":f"rc6-v3-route-{role}-{a.RUN}-1","expired":False,
              "size_in_bytes":pin[1],"digest":"sha256:"+pin[2],"created_at":time("5:01"),"updated_at":time("5:01")}
    detail={**artifact,"workflow_run":{"id":a.RUN,"head_sha":a.SHA,"repository_id":a.RID,"head_repository_id":a.RID}}
    other=({"id":a.PINS["control"][0]}, {"id":a.SELECTOR_ID})
    run={"id":a.RUN,"run_attempt":1,"head_sha":a.SHA,"workflow_id":a.WORKFLOW_ID,
         "event":"pull_request","status":"completed","conclusion":"failure","path":".github/workflows/ci.yml",
         "repository":{"id":a.RID},"head_repository":{"id":a.RID},"run_started_at":time("1:18"),"updated_at":time("8:06")}
    job={"id":jid,"run_id":a.RUN,"run_attempt":1,"head_sha":a.SHA,"status":"completed","conclusion":"success",
         "name":f"Observe V3 legacy {role} routes only (HOLD)","started_at":time("2:40"),"completed_at":time("6:12")}
    paths=[a.ROOT+f"runs/{a.RUN}/attempts/1",a.ROOT+f"runs/{a.RUN}/artifacts?per_page=100",
           a.ROOT+f"artifacts/{aid}",a.ROOT+f"runs/{a.RUN}/attempts/1/jobs?per_page=100"]
    return pin,body,dict(zip(paths,[run,{"total_count":3,"artifacts":[artifact,*other]},detail,{"total_count":1,"jobs":[job]}]))


class Client:
    def __init__(self, values, body):
        self.values=values
        self.body=body
        self.downloads=[]
        self.drift=False
    def get(self,path):
        result=copy.deepcopy(self.values[path])
        if self.drift and self.downloads:
            result["drift"]=True
        return result
    def archive(self,path,size):
        self.downloads.append((path,size))
        return self.body


class AcquisitionTests(unittest.TestCase):
    def test_exact_pins_before_and_after_single_download(self):
        pin,body,values=fixture()
        with mock.patch.dict(a.PINS,{"product":pin}):
            c=Client(values,body)
            self.assertEqual(a.acquisition("product",c),body)
            self.assertEqual(c.downloads,[(a.ROOT+f"artifacts/{pin[0]}/zip",len(body))])

    def test_metadata_mutations_block_before_download(self):
        attacks=[
            (0,"run_attempt",2),(0,"head_sha","a"*40),(0,"conclusion","success"),
            (1,"total_count",4),(2,"expired",True),(2,"size_in_bytes",1),(2,"digest","sha256:"+"a"*64),
            (2,"workflow_run",{"id":a.RUN}),(2,"created_at","2026-12-31T14:39:01Z"),
            (3,"jobs",[]),
        ]
        for i,k,v in attacks:
            pin,body,values=fixture()
            list(values.values())[i][k]=v
            with self.subTest(key=k),mock.patch.dict(a.PINS,{"product":pin}):
                c=Client(values,body)
                with self.assertRaises(a.Hold):a.acquisition("product",c)
                self.assertEqual(c.downloads,[])

    def test_wrong_zip_and_metadata_drift_block(self):
        pin,body,values=fixture()
        with mock.patch.dict(a.PINS,{"product":pin}):
            for bad in (b"corrupt",b"x"*len(body)):
                with self.assertRaisesRegex(a.Hold,"ARCHIVE_PIN"):
                    a.acquisition("product",Client(values,bad))
            c=Client(values,body);c.drift=True
            with self.assertRaisesRegex(a.Hold,"REST_DRIFT"):
                a.acquisition("product",c)

    def test_redirect_allowlist_and_no_token_on_signed_storage(self):
        self.assertTrue(a.storage("https://safe.blob.core.windows.net/a?sig=s"))
        for bad in ("http://safe.blob.core.windows.net/a","https://evil.example/a",
                    "https://user@safe.blob.core.windows.net/a","https://127.0.0.1/a",
                    "https://safe.blob.core.windows.net:123/a"):
            self.assertFalse(a.storage(bad))
        class Payload:
            status=200
            def __enter__(self):return self
            def __exit__(self,*exc):return None
            def read(self,n):return b"abc"
        from urllib.error import HTTPError
        from io import BytesIO
        redirect="https://safe.blob.core.windows.net/a?sig=s"
        client=a.ReadOnly("synthetic")
        client.opener=mock.Mock()
        client.opener.open.side_effect=[HTTPError("https://api.github.com",302,"m",{"Location":redirect},BytesIO()),Payload()]
        self.assertEqual(client.archive(a.ROOT+"artifacts/1/zip",3),b"abc")
        first,second=[c.args[0] for c in client.opener.open.call_args_list]
        self.assertEqual(first.headers["Authorization"],"Bearer synthetic")
        self.assertNotIn("Authorization",second.headers)
        self.assertEqual(second.full_url,redirect)

    def test_private_file_exclusive(self):
        with tempfile.TemporaryDirectory() as d:
            a.write_private(d,"control",b"fixture")
            p=Path(d)/"rc6-a14-prior-control.json"
            self.assertEqual(p.read_bytes(),b"fixture")
            self.assertEqual(p.stat().st_mode&0o777,0o600)
            with self.assertRaises(FileExistsError):a.write_private(d,"control",b"changed")
            self.assertEqual(p.read_bytes(),b"fixture")




class DurableProjectionTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]
    BASE = "a"*40
    TIP = "b"*40
    def source(self, name, raw=None):
        import base64
        raw = (self.ROOT/name).read_bytes() if raw is None else raw
        return {"type":"file", "path":name,"encoding":"base64","content":base64.b64encode(raw).decode(),
                "size":len(raw),"sha":hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()}
    def context(self, role, *, bootstrap=False):
        base=self.BASE; branch=a.REPO_ROOT+"/branches/main"; sha=self.TIP
        env={"GITHUB_EVENT_NAME":"push", "GITHUB_REF":"refs/heads/main", "GITHUB_REF_PROTECTED":"true", "GITHUB_SHA":sha}
        event={"ref":"refs/heads/main","before":base,"after":sha,"forced":False,"deleted":False}
        run={"id":42,"run_attempt":1,"workflow_id":a.WORKFLOW_ID,"head_sha":base,"head_branch":"main","event":"push",
             "status":"completed","conclusion":"success","path":".github/workflows/ci.yml","repository":{"id":a.RID},"head_repository":{"id":a.RID}}
        jobs=[]
        for name,r in (("Isolated source product regression (no release artifact)","product"),
                       ("Independent current and historical control regression","control"),
                       ("Repository tests / application when present",None)):
            jobs.append({"name":name,"run_id":42,"run_attempt":1,"head_sha":base,"status":"completed","conclusion":"success",
                         "steps":[] if r is None else [{"name":f"Acquire exact authenticated historical {r} source evidence","status":"completed","conclusion":"success"}]})
        run_path=a.ROOT+"runs/42/attempts/1"
        query=a.ROOT+f"workflows/{a.WORKFLOW_ID}/runs?branch=main&event=push&head_sha={base}&status=success&per_page=100"
        values={branch:{"name":"main","protected":True,"commit":{"sha":sha}},
                a.REPO_ROOT+"/git/commits/"+sha:{"sha":sha,"parents":[{"sha":base}]},
                query:{"total_count":1,"workflow_runs":[run]},run_path:run,
                run_path+"/jobs?per_page=100":{"total_count":len(jobs),"jobs":jobs},
                **{a.content_path(p,base):self.source(p) for p in a.CLOSURE}}
        if bootstrap:values[a.content_path(a.CERT,base)]=None
        c=Client(values,b"synthetic, no archive retrieval")
        c.optional_content=c.get
        return c,env,event

    def test_exact_projection_census_and_role_proof(self):
        from scripts import rc6_a14_canonical_route as route
        from scripts import rc6_a14_prior_archive as archive
        raw=(self.ROOT/a.CERT).read_bytes();plan=route.parse_plan((self.ROOT/route.PLAN).read_bytes())
        for role,n in (("control",503),("product",659)):
            nodes,phases=a.cert_role(raw,role)
            self.assertEqual((len(nodes),len(phases)),(n,3*n))
            receipt=archive.verify_projection(role,raw,plan[role],route.CENSUSES[role])
            self.assertEqual(receipt["node_census_sha256"],route.CENSUSES[role][1])
            self.assertIsNone(receipt["subtests_sha256"])
            with self.assertRaises(archive.Hold):archive.verify_projection(role,raw,{"invalid::scope":"invalid"},route.CENSUSES[role])
        for bad in (raw+b" ",raw.replace(b'"phase_order":[',b'"phase_order":[0,',1)):
            with self.assertRaises(a.Hold):a.cert_role(bad,"product")

    def test_green_protected_base_uses_no_archive(self):
        c,env,event=self.context("product")
        with mock.patch.object(a,"acquisition",side_effect=AssertionError("network archive forbidden")):
            raw,mode=a.obtain("product",c,self.ROOT,env,event)
            self.assertEqual(raw,(self.ROOT/a.CERT).read_bytes())
            self.assertEqual(mode,"PROTECTED_GREEN_BASE_EXACT_PROJECTION")
            self.assertEqual(c.downloads,[])

    def test_baseless_authentication_must_compare_live(self):
        c,env,event=self.context("product",bootstrap=True)
        with mock.patch.object(a,"acquisition",return_value=b"synthetic archive") as live:
            with mock.patch.object(a,"compare_live",side_effect=a.Hold("synthetic comparison red")) as compare:
                with self.assertRaises(a.Hold):a.obtain("product",c,self.ROOT,env,event)
                live.assert_called_once();compare.assert_called_once()
        with mock.patch.object(a,"acquisition",side_effect=a.Hold("expired no initial trust")):
            with self.assertRaises(a.Hold):a.obtain("product",c,self.ROOT,env,event)

    def test_no_durable_fallback_on_base_contradiction(self):
        for defect in ("unprotected","forced","wrong_parent","certificate","closure","red_run","red_job","step_skipped","no_aggregate","wrong_run_sha","fake_branch","stale_pr"):
            c,env,event=self.context("product")
            rows=c.values;branch=rows[a.REPO_ROOT+"/branches/main"]
            run={k:v for k,v in rows.items() if k.endswith("attempts/1")};attempt=next(iter(run.values()))
            jobs=next(v for k,v in rows.items() if k.endswith("jobs?per_page=100"))["jobs"]
            if defect=="unprotected":branch["protected"]=False
            if defect=="forced":event["forced"]=True
            if defect=="wrong_parent":rows[a.REPO_ROOT+"/git/commits/"+self.TIP]["parents"][0]["sha"]="c"*40
            if defect=="certificate":rows[a.content_path(a.CERT,self.BASE)]=self.source(a.CERT,b"mutated")
            if defect=="closure":rows[a.content_path(a.CLOSURE[1],self.BASE)]=self.source(a.CLOSURE[1],b"mutated")
            if defect=="red_run":attempt["conclusion"]="failure"
            if defect=="red_job":jobs[0]["conclusion"]="failure"
            if defect=="step_skipped":jobs[1]["steps"][0]["conclusion"]="skipped"
            if defect=="no_aggregate":jobs[-1]["name"]="untrusted"
            if defect=="wrong_run_sha":attempt["head_sha"]="c"*40
            if defect=="fake_branch":env["GITHUB_REF_PROTECTED"]="false"
            if defect=="stale_pr":env["GITHUB_EVENT_NAME"]="pull_request";event={"pull_request":{"base":{"sha":self.BASE,"ref":"main","repo":{"id":a.RID}}}}
            with self.subTest(defect=defect),mock.patch.object(a,"acquisition",side_effect=AssertionError("no fallback")):
                with self.assertRaises(a.Hold):a.obtain("product",c,self.ROOT,env,event)

    def test_pr_base_and_branch_drift(self):
        c,env,event=self.context("product")
        env["GITHUB_EVENT_NAME"]="pull_request"
        c.values[a.REPO_ROOT+"/branches/main"]["commit"]["sha"]=self.BASE
        event={"pull_request":{"base":{"sha":self.BASE,"ref":"main","repo":{"id":a.RID}}}}
        self.assertEqual(a.obtain("product",c,self.ROOT,env,event)[1],"PROTECTED_GREEN_BASE_EXACT_PROJECTION")
        original=c.get
        count=0
        def drift(path):
            nonlocal count
            result=original(path)
            if path==a.REPO_ROOT+"/branches/main":
                count+=1
                if count>1:result["commit"]["sha"]=self.TIP
            return result
        c.get=drift
        with self.assertRaisesRegex(a.Hold,"BASE_DRIFT"):a.obtain("product",c,self.ROOT,env,event)

if __name__=="__main__":unittest.main()

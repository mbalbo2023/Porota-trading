"""Synthetic metadata lineage fixtures; no GitHub requests or asset download."""
import base64
from copy import deepcopy
import hashlib
import io
import json
import os
import textwrap

import pytest

from scripts import rc6_cp311_metadata_lineage_observation as lineage
from scripts import rc6_cp311_release_asset_metadata as metadata


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":")).encode()


def git_id(kind,raw):
    return hashlib.sha1(kind.encode()+b" "+str(len(raw)).encode()+b"\0"+raw).hexdigest()


def fixture(monkeypatch, manifest_change=None):
    # Independently constructed miniature Git blob/tree; only tests replace
    # the immutable production coordinates. No source fixture authenticates.
    files=[]
    for name in lineage.ASSET_PINS:
        if name=="hashes.sha256":
            continue
        stem=name.removeprefix("python-3.11.18-").removesuffix(".tar.gz")
        platform,version,arch=stem.split("-")
        files.append({"filename":name,"arch":arch,"platform":platform,
                      "platform_version":version,"download_url":lineage.DOWNLOAD_BASE+name})
    manifest=[{"version":"3.11.18","stable":True,"release_url":metadata.PAGE+"/tag/"+metadata.TAG,
               "files":files}]
    if manifest_change:
        manifest_change(manifest)
    raw=canonical(manifest)
    blob=git_id("blob",raw)
    tree=git_id("tree",b"100644 versions-manifest.json\0"+bytes.fromhex(blob))
    monkeypatch.setattr(metadata,"EXPECTED_MANIFEST_BLOB",blob)
    monkeypatch.setattr(lineage,"MANIFEST_SIZE",len(raw))
    monkeypatch.setattr(lineage,"MANIFEST_TREE",tree)
    def commit(sha,tree):
        return {"sha":sha,"url":lineage.UPSTREAM+"/commits/"+sha,
                "commit":{"tree":{"sha":tree,"url":lineage.UPSTREAM+"/git/trees/"+tree},
                          "verification":{"verified":True,"reason":"valid","verified_at":"2026-12-16T04:08:13Z",
                                          "signature":"-----BEGIN PGP SIGNATURE-----\nfixture\n-----END PGP SIGNATURE-----",
                                          "payload":"tree "+tree+"\nparent fixture\n\nfixture"}}}
    ref={"ref":"refs/tags/"+metadata.TAG,"url":lineage.UPSTREAM+"/git/refs/tags/"+metadata.TAG,
         "object":{"type":"commit","sha":lineage.TAG_COMMIT,"url":lineage.UPSTREAM+"/git/commits/"+lineage.TAG_COMMIT}}
    rows=[]
    for name,(asset_id,size,digest) in lineage.ASSET_PINS.items():
        rows.append({"id":asset_id,"name":name,"size":size,"digest":"sha256:"+digest,"state":"uploaded",
                     "url":metadata.API+"/assets/"+str(asset_id),"browser_download_url":lineage.DOWNLOAD_BASE+name,
                     "content_type":metadata.OBSERVED_PARAMETERIZED_LABEL[3] if name==metadata.FILENAME else "application/octet-stream",
                     "created_at":"2026-10-22T03:40:41Z","updated_at":"2026-10-22T03:40:41Z"})
    release={"id":lineage.RELEASE_ID,"tag_name":metadata.TAG,"draft":False,"prerelease":False,"immutable":False,
             "url":metadata.API+"/"+str(lineage.RELEASE_ID),"assets_url":metadata.API+"/"+str(lineage.RELEASE_ID)+"/assets",
             "html_url":metadata.PAGE+"/tag/"+metadata.TAG,"created_at":"2026-10-22T03:40:41Z",
             "published_at":"2026-10-22T03:40:41Z","assets":rows}
    target=next(x for x in rows if x["name"]==metadata.FILENAME)
    checksum=next(x for x in rows if x["name"]=="hashes.sha256")
    docs={"MANIFEST_COMMIT":commit(metadata.EXPECTED_MANIFEST_COMMIT,tree),
          "MANIFEST_TREE":{"sha":tree,"url":lineage.UPSTREAM+"/git/trees/"+tree,"truncated":False,"tree":[
              {"path":"versions-manifest.json","mode":"100644","type":"blob","sha":blob,"size":len(raw),
               "url":lineage.UPSTREAM+"/git/blobs/"+blob}]},
          "MANIFEST_BLOB":{"sha":blob,"size":len(raw),"encoding":"base64","content":base64.b64encode(raw).decode(),
                           "url":lineage.UPSTREAM+"/git/blobs/"+blob},
          "TAG_COMMIT":commit(lineage.TAG_COMMIT,lineage.TAG_TREE)}
    for suffix in ("BEFORE","AFTER"):
        docs.update({"TAG_REF_"+suffix:deepcopy(ref),"RELEASE_"+suffix:deepcopy(release),
                     "ASSET_"+suffix:deepcopy(target),"CHECKSUM_"+suffix:deepcopy(checksum),
                     "INVENTORY_PAGE1_"+suffix:deepcopy(rows),"INVENTORY_PAGE2_"+suffix:[]})
    return docs


def evaluate(docs):
    return lineage.verify_metadata_lineage({name:canonical(row) for name,row in docs.items()})


def test_exact_synthetic_source_and_complete_assets_bind_but_never_authenticate(monkeypatch):
    docs=fixture(monkeypatch)
    out=evaluate(docs)
    assert out["state"]=="PINNED_UPSTREAM_METADATA_MATCH_ONLY"
    assert out["manifest_source_pin_match"] is out["tag_ref_pin_match"] is out["inventory_complete_pin_match"] is True
    assert out["manifest_blob_sha256"]==hashlib.sha256(base64.b64decode(docs["MANIFEST_BLOB"]["content"])).hexdigest()
    assert out["listed_asset_count"]==9 and out["manifest_archive_count"]==8
    assert out["inventory_page_counts"]==[9,0]
    assert out["checksum_content_verified"] is False
    assert out["decision"]=="HOLD" and out["trusted_provenance"]=="NO_VERIFICADO"
    for key in ("manifest_source_authenticated","tag_ref_authenticated","inventory_complete_authenticated",
                "actual_github_observed","release_authority","automatic_go","asset_bytes_verified",
                "runtime_verified","physical_custody_certified","hosted_identity_verified"):
        assert out[key] is False
    assert "fixture" not in json.dumps(out)


def test_actual_public_manifest_tree_pin_reconstructs_git_tree_not_just_claimed_sha():
    # Direct entries observed from the fixed official public tree REST record.
    # This source fixture is intentionally offline and not an authentication.
    entries=[
        (".github","040000","tree","f71a5cc4a25d21acce1cbf64d596a28d0f6ec338"),
        (".gitignore","100644","blob","d720a53e5f32b92240735a8694d2995297ecd8ef"),
        (".gitmodules","100644","blob","891db8303a1cacb4d22d705a985a42f506139447"),
        ("CODE_OF_CONDUCT.md","100644","blob","517657b8fdd393b4f1b11faebeb23f914b69c6b8"),
        ("CONTRIBUTING.md","100644","blob","73fe6e35fdab8bb50b594ac9daf426ba10bd95a1"),
        ("LICENSE","100644","blob","f42f5abe9d3dc5745e3b86bd964041f2ea6b1b2f"),
        ("README.md","100644","blob","33ad57cd52384ea647b00225c3eabc50ebeff659"),
        ("SECURITY.md","100644","blob","f0b196fb7e3a728938963ed37ebda416c6748953"),
        ("builders","040000","tree","aaac336067245994779672decd2cb5d3cb795d78"),
        ("config","040000","tree","426c5e4b05c5e0ef83c42a3701e330090de639c6"),
        ("helpers","160000","commit","6fbb1f0f2098254142702dba05fe75cd8e77c4ae"),
        ("installers","040000","tree","5c88cff046d897d0fd299b0691484bf033e7e1ff"),
        ("tests","040000","tree","164009996da67371e44a1815bd488d8b2095b096"),
        ("versions-manifest.json","100644","blob","da5c27bfed40eba9f756f8d76f547dc630820144"),
    ]
    rows=[dict(path=p,mode=m,type=t,sha=s) for p,m,t,s in entries]
    rows[-1].update(size=866755,url=lineage.UPSTREAM+"/git/blobs/"+rows[-1]["sha"])
    tree={"sha":"bd6cad32052acad8a5de5178489f0ad9d2d2e3d5","url":lineage.UPSTREAM+"/git/trees/"+lineage.MANIFEST_TREE,
          "truncated":False,"tree":rows}
    lineage._tree(tree)
    tree["tree"][0]["sha"]="a"*40
    with pytest.raises(ValueError,match="TREE_DIGEST"):
        lineage._tree(tree)


def test_git_blob_api_base64_line_wrap_does_not_change_object_identity(monkeypatch):
    docs=fixture(monkeypatch)
    raw=docs["MANIFEST_BLOB"]["content"]
    docs["MANIFEST_BLOB"]["content"]="\n".join(textwrap.wrap(raw,60))+"\n"
    assert evaluate(docs)["manifest_blob_sha256"]==hashlib.sha256(base64.b64decode(raw)).hexdigest()


def test_duplicate_keys_in_exact_metadata_response_refused(monkeypatch):
    docs=fixture(monkeypatch)
    wire={name:canonical(row) for name,row in docs.items()}
    wire["TAG_REF_AFTER"]=wire["TAG_REF_AFTER"].replace(b'"ref":',b'"ref":"wrong","ref":',1)
    with pytest.raises(ValueError,match="RC6_CP311_METADATA_LINEAGE_"):
        lineage.verify_metadata_lineage(wire)


@pytest.mark.parametrize("change", [
    lambda d:d["MANIFEST_COMMIT"]["commit"]["verification"].update(verified=False),
    lambda d:d["MANIFEST_COMMIT"]["commit"]["verification"].update(payload="tree "+"b"*40),
    lambda d:d["MANIFEST_TREE"]["tree"].append(deepcopy(d["MANIFEST_TREE"]["tree"][0])),
    lambda d:d["MANIFEST_TREE"].update(truncated=True),
    lambda d:d["MANIFEST_BLOB"].update(size=1),
    lambda d:d["MANIFEST_BLOB"].update(content="AAAA"),
    lambda d:d["TAG_REF_AFTER"]["object"].update(sha="b"*40),
    lambda d:d["TAG_COMMIT"]["commit"]["verification"].update(reason="unsigned"),
    lambda d:d["INVENTORY_PAGE1_BEFORE"].pop(),
    lambda d:d["INVENTORY_PAGE1_AFTER"].append(deepcopy(d["INVENTORY_PAGE1_AFTER"][0])),
    lambda d:d["INVENTORY_PAGE2_AFTER"].append(deepcopy(d["INVENTORY_PAGE1_AFTER"][0])),
    lambda d:d["CHECKSUM_AFTER"].update(digest="sha256:"+"a"*64),
    lambda d:d["ASSET_AFTER"].update(size=5),
    lambda d:d["RELEASE_AFTER"].update(immutable=True),
    lambda d:d.pop("TAG_REF_AFTER"),
])
def test_ref_blob_inventory_signature_or_asset_drift_fails_closed(monkeypatch,change):
    docs=fixture(monkeypatch)
    change(docs)
    with pytest.raises(ValueError,match="RC6_CP311_METADATA_LINEAGE_"):
        evaluate(docs)


@pytest.mark.parametrize("change", [lambda d:d.append(deepcopy(d[0])),
                                    lambda d:d[0].update(stable=False),
                                    lambda d:d[0]["files"][0].update(download_url="https://example.com/a"),
                                    lambda d:d[0]["files"].pop()])
def test_even_re_pinned_manifest_rejects_wrong_cp311_coordinate(monkeypatch,change):
    docs=fixture(monkeypatch,manifest_change=change)
    with pytest.raises(ValueError,match="RC6_CP311_METADATA_LINEAGE_"):
        evaluate(docs)


def test_exact_get_scope_no_redirected_secret_or_full_archive_request():
    all_stages=lineage.stage_specs()
    assert len(all_stages)==16
    for stage,(url,bound) in all_stages.items():
        request=lineage._stage_request(stage,"fixture-token")
        assert request.full_url==url and request.get_method()=="GET"
        assert request.unredirected_hdrs["Authorization"]=="Bearer fixture-token"
        assert "Authorization" not in request.headers
        assert url.startswith(lineage.UPSTREAM+"/") and "releases/download/" not in url
        assert bound==(lineage.MAX_BLOB_RESPONSE if stage=="MANIFEST_BLOB" else metadata.MAX_METADATA_BYTES)
    for stage in ("ASSET_DOWNLOAD","https://example.com","CHECKSUM_DOWNLOAD"):
        with pytest.raises(ValueError,match="RC6_CP311_METADATA_LINEAGE_"):
            lineage._stage_request(stage,"fixture-token")


class Response:
    def __init__(self,url,body,*,status=200,headers=None):
        self.url,self.status,self.headers=url,status,headers or {}
        self.stream=io.BytesIO(body)
    def geturl(self):return self.url
    def read(self,amount):return self.stream.read(amount)
    def __enter__(self):return self
    def __exit__(self,*args):pass


@pytest.mark.parametrize("defect",["next-page","wrong-url","redirect","body-bound","length-mismatch","encoding"])
def test_metadata_transport_refuses_drift_and_bounded_http_errors(defect):
    stage="INVENTORY_PAGE1_BEFORE";url,bound=lineage.stage_specs()[stage]
    class Opener:
        def open(self,request,timeout):
            assert request.full_url==url
            if defect=="next-page":
                return Response(url,b"[]",headers={"Link":"<https://api.github.com/next>; rel=\"next\""})
            if defect=="wrong-url":return Response(url+"x",b"[]")
            if defect=="redirect":return Response(url,b"[]",status=302)
            if defect=="body-bound":return Response(url,b"x"*(bound+1))
            if defect=="length-mismatch":return Response(url,b"[]",headers={"Content-Length":"9"})
            return Response(url,b"[]",headers={"Content-Encoding":"gzip"})
    with pytest.raises(ValueError,match="RC6_CP311_METADATA_LINEAGE_"):
        lineage._read_stage(Opener(),stage,"fixture-token")


def test_transport_exception_never_discloses_token_or_remote_text():
    class Opener:
        def open(self,request,timeout):
            raise RuntimeError("Bearer fixture-token remote private text")
    with pytest.raises(lineage.LineageHold) as exc:
        lineage._read_stage(Opener(),"MANIFEST_BLOB","fixture-token")
    assert exc.value.stage=="MANIFEST_BLOB"
    assert str(exc.value)=="RC6_CP311_METADATA_LINEAGE_HTTP_UNAVAILABLE"


def test_complete_fake_wire_still_no_authenticated_flags_and_no_asset_requests(monkeypatch):
    docs=fixture(monkeypatch)
    expected=iter(lineage.stage_specs().items())
    calls=[]
    class Opener:
        def open(self,request,timeout):
            stage,(url,bound)=next(expected)
            assert request.full_url==url and request.get_method()=="GET" and "releases/download/" not in url
            assert request.unredirected_hdrs["Authorization"]=="Bearer fixture-token"
            calls.append(stage)
            return Response(url,canonical(docs[stage]))
    out=lineage._collect(Opener(),"fixture-token")
    assert len(calls)==16 and not out["actual_github_observed"]
    assert not out["manifest_source_authenticated"] and not out["inventory_complete_authenticated"]
    assert "fixture-token" not in json.dumps(out)


def test_cli_failed_context_strips_token_before_gate_and_never_network(tmp_path,monkeypatch):
    monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    monkeypatch.setenv(lineage.public.METADATA_TOKEN_ENV,"fixture-token")
    def fail_gate():
        assert lineage.public.METADATA_TOKEN_ENV not in os.environ
        raise lineage.public.ObservationHold("CONTEXT")
    monkeypatch.setattr(lineage.public,"_require_system_python",fail_gate)
    calls=[]
    monkeypatch.setattr(lineage.public,"_public_opener",lambda:calls.append("network"))
    out=tmp_path/"metadata.json"
    assert lineage.main(["--output",str(out)])==2
    receipt=json.loads(out.read_text())
    assert receipt["state"]=="BLOQUEADO" and receipt["decision"]=="HOLD"
    assert not receipt["manifest_source_authenticated"] and not receipt["protected_main_context_gate_passed"]
    assert not calls and "fixture-token" not in out.read_text()
    assert out.stat().st_mode&0o777==0o600
    assert lineage.main(["--output",str(out)])==2  # no overwrite

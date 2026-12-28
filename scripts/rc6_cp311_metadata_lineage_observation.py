"""Held CP311 upstream metadata lineage, without downloading any release asset.

The legacy authenticated asset observer authenticates four REST requests only.
Here the fixed upstream Git source objects and complete paginated inventory are
observed separately. GitHub's verified-commit assertion is not local signature
verification of a source commit, much less a signature/attestation of the
archive bytes. No approval, checksum-file content, runtime or release authority.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.error

from scripts import rc6_cp311_release_asset_metadata as metadata
from scripts import rc6_cp311_public_observation as public
from scripts import rc6_hosted_toolchain_measurement as measurement

SCHEMA="rc6.cp311-upstream-metadata-lineage-observation.v1"
UPSTREAM="https://api.github.com/repos/actions/python-versions"
DOWNLOAD_BASE=metadata.PAGE+"/download/"+metadata.TAG+"/"
RELEASE_ID=423814510
MANIFEST_TREE="bd6cad32052acad8a5de5178489f0ad9d2d2e3d5"
MANIFEST_SIZE=866755
TAG_COMMIT="9834b4e4911ca2950ff6c3b7547f09eacc006848"
TAG_TREE="66abfd7da793cf6fad44d81a8d0db04fcb55c79a"
MAX_BLOB_RESPONSE=1536*1024
MAX_TREE_ENTRIES=10000
MAX_MANIFEST_VERSIONS=512
TRANSPORT="AUTHENTICATED_EXACT_UPSTREAM_LINEAGE_GET_ONLY"
# Independently observed public REST release row coordinates, not approval.
# Exact complete inventory corroborated by page 1 (9 rows) and page 2 (0).
ASSET_PINS={
    "hashes.sha256":(676813335,821,"615c062066ea638c208514f9be39f3dea98feec69a7ae6088f1a2bff54335da0"),
    "python-3.11.18-linux-22.04-arm64.tar.gz":(676813329,92031575,"6ebe82e90fd81bd4eb34fed9b02a4028fd06c155a4a755d4ad81c76db9631cd2"),
    "python-3.11.18-linux-22.04-x64.tar.gz":(676813320,93394921,"2fd26e1f81ede41906d1e76d5d4de447a904e7fb42bd7635fc4dac0753f607b2"),
    "python-3.11.18-linux-24.04-arm64.tar.gz":(676813327,91439942,"6838120f353f3bbbeb7b234843c4a6c32e5039ee5350acdcd47726c8e7067fa9"),
    "python-3.11.18-linux-24.04-x64.tar.gz":(676813336,92610561,"099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc"),
    "python-3.11.18-linux-26.04-arm64.tar.gz":(676813332,91748129,"ca47d73ce9f1862e18a4ed679b17d0c828abfe1a020a1a9717806db12f7c705d"),
    "python-3.11.18-linux-26.04-x64.tar.gz":(676813321,93476873,"0a446ea4a20256d83f10c38f05707e6028a8ecd462abcf2e89ee48fc0c3e32e7"),
    "python-3.11.18-rhel-10-x64.tar.gz":(676813326,93034215,"e4f5840a11c56c13aa44a61a6d84d5c47e8d3c1c5a50e6beb8633c0787ed64be"),
    "python-3.11.18-rhel-9-x64.tar.gz":(676813331,93546503,"a9ed7752f5330f905de32cccca795e684a94f1776596c598f7153560f0dcb845"),
}
HEX40=re.compile(r"[a-f0-9]{40}")


class LineageHold(ValueError):
    """Only fixed labels, never a remote body/header/token/URL."""
    def __init__(self,reason,*,stage=None):
        self.stage=stage if stage in stage_specs() else None
        super().__init__("RC6_CP311_METADATA_LINEAGE_"+reason)


def require(ok,reason,*,stage=None):
    if not ok:
        raise LineageHold(reason,stage=stage)


def stage_specs():
    """Fixed exact API paths, never derived from a response or user input."""
    limit=metadata.MAX_METADATA_BYTES
    tag=UPSTREAM+"/git/ref/tags/"+metadata.TAG
    release=metadata.API+"/"+str(RELEASE_ID)
    asset=metadata.API+"/assets/"+str(ASSET_PINS[metadata.FILENAME][0])
    checksum=metadata.API+"/assets/"+str(ASSET_PINS["hashes.sha256"][0])
    specs={
        "TAG_REF_BEFORE":(tag,limit),"TAG_COMMIT":(UPSTREAM+"/commits/"+TAG_COMMIT,limit),
        "MANIFEST_COMMIT":(UPSTREAM+"/commits/"+metadata.EXPECTED_MANIFEST_COMMIT,limit),
        "MANIFEST_TREE":(UPSTREAM+"/git/trees/"+MANIFEST_TREE,limit),
        "MANIFEST_BLOB":(UPSTREAM+"/git/blobs/"+metadata.EXPECTED_MANIFEST_BLOB,MAX_BLOB_RESPONSE),
    }
    for suffix in ("BEFORE","AFTER"):
        specs.update({"RELEASE_"+suffix:(public.RELEASE_URL,limit),"ASSET_"+suffix:(asset,limit),
            "CHECKSUM_"+suffix:(checksum,limit),
            "INVENTORY_PAGE1_"+suffix:(release+"/assets?per_page=100&page=1",limit),
            "INVENTORY_PAGE2_"+suffix:(release+"/assets?per_page=100&page=2",limit)})
    specs["TAG_REF_AFTER"]=(tag,limit)
    return specs


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _git_id(kind,raw):
    # Git SHA-1 is the existing object address, not a signing algorithm.
    return hashlib.sha1(kind.encode()+b" "+str(len(raw)).encode()+b"\0"+raw,usedforsecurity=False).hexdigest()


def _json(raw,limit):
    require(type(raw) is bytes and 0<len(raw)<=limit,"JSON_BOUND")
    return metadata.rest.load_unique_json(raw)


def _commit(row,sha,tree):
    require(type(row) is dict and row.get("sha")==sha and row.get("url")==UPSTREAM+"/commits/"+sha,"COMMIT_IDENTITY")
    commit=row.get("commit")
    require(type(commit) is dict and commit.get("tree")=={"sha":tree,"url":UPSTREAM+"/git/trees/"+tree},"COMMIT_TREE")
    ver=commit.get("verification")
    require(type(ver) is dict and ver.get("verified") is True and ver.get("reason")=="valid"
            and type(ver.get("signature")) is str and 0<len(ver["signature"])<=16384
            and ver["signature"].startswith("-----BEGIN PGP SIGNATURE-----")
            and type(ver.get("payload")) is str and 0<len(ver["payload"])<=65536
            and ver["payload"].splitlines()[0]=="tree "+tree,"COMMIT_VERIFICATION")
    metadata.rest._utc_timestamp(ver.get("verified_at"),"TIMESTAMP")


def _tag(row):
    require(type(row) is dict and row.get("ref")=="refs/tags/"+metadata.TAG
            and row.get("url")==UPSTREAM+"/git/refs/tags/"+metadata.TAG
            and row.get("object")=={"type":"commit","sha":TAG_COMMIT,"url":UPSTREAM+"/git/commits/"+TAG_COMMIT},"TAG_REF")


def _tree(row):
    require(type(row) is dict and row.get("sha")==MANIFEST_TREE
            and row.get("url")==UPSTREAM+"/git/trees/"+MANIFEST_TREE
            and row.get("truncated") is False and type(row.get("tree")) is list
            and 0<len(row["tree"])<=MAX_TREE_ENTRIES,"TREE_IDENTITY")
    entries={};encoded=[]
    modes={"100644":"blob","100755":"blob","120000":"blob","040000":"tree","160000":"commit"}
    for item in row["tree"]:
        require(type(item) is dict and type(item.get("path")) is str and type(item.get("mode")) is str
                and item["mode"] in modes and item.get("type")==modes[item["mode"]]
                and type(item.get("sha")) is str and HEX40.fullmatch(item["sha"]) is not None,"TREE_ENTRY")
        path=item["path"]
        require(0<len(path)<=256 and path not in entries and path not in {".",".."}
                and "/" not in path and all(ord(c)>=32 and ord(c)!=127 for c in path),"TREE_PATH")
        entries[path]=item
        name=path.encode("utf-8")
        key=name+(b"/" if item["type"]=="tree" else b"")
        raw=item["mode"].lstrip("0").encode()+b" "+name+b"\0"+bytes.fromhex(item["sha"])
        encoded.append((key,raw))
    require(_git_id("tree",b"".join(raw for _,raw in sorted(encoded)))==MANIFEST_TREE,"TREE_DIGEST")
    target=entries.get("versions-manifest.json")
    require(type(target) is dict and target["mode"]=="100644" and target["sha"]==metadata.EXPECTED_MANIFEST_BLOB
            and type(target.get("size")) is int and target["size"]==MANIFEST_SIZE
            and target.get("url")==UPSTREAM+"/git/blobs/"+metadata.EXPECTED_MANIFEST_BLOB,"MANIFEST_TREE_BLOB")


def _manifest(row):
    blob=metadata.EXPECTED_MANIFEST_BLOB
    require(type(row) is dict and row.get("sha")==blob and row.get("url")==UPSTREAM+"/git/blobs/"+blob
            and type(row.get("size")) is int and row["size"]==MANIFEST_SIZE and row.get("encoding")=="base64"
            and type(row.get("content")) is str and 0<len(row["content"])<=MAX_BLOB_RESPONSE,"BLOB_IDENTITY")
    encoded=row["content"].replace("\n","")
    raw=base64.b64decode(encoded,validate=True)
    require(len(raw)==MANIFEST_SIZE and base64.b64encode(raw).decode()==encoded
            and _git_id("blob",raw)==blob,"BLOB_DIGEST")
    versions=_json(raw,MANIFEST_SIZE)
    require(type(versions) is list and 0<len(versions)<=MAX_MANIFEST_VERSIONS and all(type(x) is dict for x in versions),"MANIFEST_SHAPE")
    matches=[x for x in versions if x.get("version")=="3.11.18"]
    require(len(matches)==1 and matches[0].get("stable") is True
            and matches[0].get("release_url")==metadata.PAGE+"/tag/"+metadata.TAG,"MANIFEST_RELEASE")
    files=matches[0].get("files")
    require(type(files) is list and len(files)==len(ASSET_PINS)-1,"MANIFEST_FILES")
    seen=set()
    for row in files:
        require(type(row) is dict and type(row.get("filename")) is str,"MANIFEST_FILE")
        name=row["filename"]
        require(name in ASSET_PINS and name!="hashes.sha256" and name not in seen,"MANIFEST_FILE")
        platform,version,arch=name.removeprefix("python-3.11.18-").removesuffix(".tar.gz").split("-")
        require(row.get("platform")==platform and row.get("platform_version")==version and row.get("arch")==arch
                and row.get("download_url")==DOWNLOAD_BASE+name,"MANIFEST_FILE_COORDINATE")
        seen.add(name)
    require(seen==set(ASSET_PINS)-{"hashes.sha256"},"MANIFEST_FILE_SET")
    return _sha(raw),len(seen)


def _asset(row):
    require(type(row) is dict and type(row.get("name")) is str and row["name"] in ASSET_PINS,"ASSET_NAME")
    name=row["name"]
    asset_id,size,digest=ASSET_PINS[name]
    require(type(row.get("id")) is int and row["id"]==asset_id and type(row.get("size")) is int and row["size"]==size
            and row.get("digest")=="sha256:"+digest and row.get("state")=="uploaded"
            and row.get("url")==metadata.API+"/assets/"+str(asset_id)
            and row.get("browser_download_url")==DOWNLOAD_BASE+name,"ASSET_PIN")
    return {"id":asset_id,"name":name,"size":size,"digest":"sha256:"+digest,
            **metadata._time_window(row,"created_at","updated_at")}


def _inventory(rows):
    require(type(rows) is list and len(rows)==len(ASSET_PINS),"INVENTORY_COUNT")
    values=[_asset(row) for row in rows]
    require(len({row["id"] for row in values})==len(ASSET_PINS) and
            {row["name"] for row in values}==set(ASSET_PINS),"INVENTORY_SET")
    return sorted(values,key=lambda row:row["id"])


def _base():
    return {"schema":SCHEMA,"decision":"HOLD","trusted_provenance":"NO_VERIFICADO",
            "manifest_source_authenticated":False,"tag_ref_authenticated":False,
            "inventory_complete_authenticated":False,"hosted_identity_verified":False,
            "actual_github_observed":False,"asset_bytes_verified":False,"checksum_content_verified":False,
            "runtime_verified":False,"physical_custody_certified":False,"release_authority":False,
            "automatic_go":False,"artifact_admission":False,"binary_attestation_verified":False}


def verify_metadata_lineage(raw_by_stage):
    """Pure exact comparison; synthetic input cannot authenticate anything."""
    try:
        specs=stage_specs()
        require(type(raw_by_stage) is dict and set(raw_by_stage)==set(specs),"STAGE_SET")
        rows={stage:_json(raw_by_stage[stage],bound) for stage,(_,bound) in specs.items()}
        _tag(rows["TAG_REF_BEFORE"]);_tag(rows["TAG_REF_AFTER"])
        _commit(rows["TAG_COMMIT"],TAG_COMMIT,TAG_TREE)
        _commit(rows["MANIFEST_COMMIT"],metadata.EXPECTED_MANIFEST_COMMIT,MANIFEST_TREE)
        _tree(rows["MANIFEST_TREE"])
        blob_sha256,archive_count=_manifest(rows["MANIFEST_BLOB"])
        asset_id=ASSET_PINS[metadata.FILENAME][0]
        # Reuse strict existing release/target comparison and timestamp
        # checks. The complete all-asset check is additional, not a replacement.
        matched=metadata.validate_cp311_release_asset_metadata(
            release_before=raw_by_stage["RELEASE_BEFORE"],asset_before=raw_by_stage["ASSET_BEFORE"],
            release_after=raw_by_stage["RELEASE_AFTER"],asset_after=raw_by_stage["ASSET_AFTER"],requested_asset_id=asset_id)
        require(matched["release_id"]==RELEASE_ID,"RELEASE_PIN")
        inventories=[]
        for suffix in ("BEFORE","AFTER"):
            release=rows["RELEASE_"+suffix]
            listing=_inventory(release.get("assets"))
            require(_inventory(rows["INVENTORY_PAGE1_"+suffix])==listing and rows["INVENTORY_PAGE2_"+suffix]==[],
                    "INVENTORY_PAGINATION")
            target=next(row for row in listing if row["name"]==metadata.FILENAME)
            checksum=next(row for row in listing if row["name"]=="hashes.sha256")
            require(_asset(rows["ASSET_"+suffix])==target and _asset(rows["CHECKSUM_"+suffix])==checksum,
                    "INDIVIDUAL_ASSET_MATCH")
            inventories.append(listing)
        require(inventories[0]==inventories[1],"INVENTORY_DRIFT")
        listing=inventories[0]
        return {**_base(),"state":"PINNED_UPSTREAM_METADATA_MATCH_ONLY",
                "manifest_source_pin_match":True,"tag_ref_pin_match":True,"inventory_complete_pin_match":True,
                "github_commit_signature_assertions_match":True,"manifest_commit":metadata.EXPECTED_MANIFEST_COMMIT,
                "manifest_tree":MANIFEST_TREE,"manifest_blob_git_sha":metadata.EXPECTED_MANIFEST_BLOB,
                "manifest_blob_sha256":blob_sha256,"manifest_blob_size":MANIFEST_SIZE,"manifest_archive_count":archive_count,
                "tag_ref":"refs/tags/"+metadata.TAG,"tag_commit":TAG_COMMIT,"tag_tree":TAG_TREE,
                "release_id":RELEASE_ID,"release_immutable_observed":matched["release_immutable_observed"],
                "listed_asset_count":len(listing),"inventory_page_counts":[9,0],
                "asset_inventory_sha256":matched["asset_inventory_sha256"],
                "complete_inventory_sha256":_sha(json.dumps(listing,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()),
                "asset_id":asset_id,"asset_size":ASSET_PINS[metadata.FILENAME][1],
                "asset_sha256":ASSET_PINS[metadata.FILENAME][2],
                "checksum_asset_id":ASSET_PINS["hashes.sha256"][0],"checksum_asset_size":ASSET_PINS["hashes.sha256"][1],
                "checksum_asset_sha256":ASSET_PINS["hashes.sha256"][2],
                "metadata_sha256":{stage:_sha(raw_by_stage[stage]) for stage in specs}}
    except LineageHold:
        raise
    except (ValueError,TypeError,KeyError,UnicodeError,binascii.Error,OverflowError,RecursionError,AttributeError,IndexError):
        raise LineageHold("METADATA_INVALID") from None


def _stage_request(stage,token):
    require(type(stage) is str and stage in stage_specs(),"REQUEST_SCOPE")
    require(type(token) is str and re.fullmatch(r"[A-Za-z0-9._-]{1,4096}",token) is not None,"TOKEN")
    url,_=stage_specs()[stage]
    request=public._request(url,api=True)
    # Unredirected request header only; production opener permits no redirect.
    request.add_unredirected_header("Authorization","Bearer "+token)
    return request


def _one_header(response,name,stage):
    headers=response.headers
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else ([headers[name]] if name in headers else [])
    require(len(values)<=1,"HTTP_HEADER",stage=stage)
    return values[0] if values else None


def _read_stage(opener,stage,token):
    request=_stage_request(stage,token)
    url,bound=stage_specs()[stage]
    try:
        with opener.open(request,timeout=public.HTTP_TIMEOUT) as response:
            require(type(response.status) is int and response.status==200 and response.geturl()==url
                    and _one_header(response,"Content-Encoding",stage) in (None,"identity"),"HTTP_IDENTITY",stage=stage)
            # A complete page-1 and empty page-2 may advertise previous/first
            # links, but never a further next relation. No links are followed.
            link=_one_header(response,"Link",stage)
            if stage.startswith("INVENTORY_") and link is not None:
                require(type(link) is str and len(link)<=4096 and re.search(r"\bnext\b",link,re.I) is None,
                        "HTTP_PAGINATION",stage=stage)
            length=_one_header(response,"Content-Length",stage)
            require(length is None or (type(length) is str and re.fullmatch(r"[1-9][0-9]{0,8}",length)
                    and int(length)<=bound),"HTTP_BOUND",stage=stage)
            raw=response.read(bound+1)
            require(type(raw) is bytes and 0<len(raw)<=bound and (length is None or len(raw)==int(length)),
                    "HTTP_BOUND",stage=stage)
            return raw
    except LineageHold:
        raise
    except urllib.error.HTTPError as error:
        error.close()
        raise LineageHold("HTTP_UNAVAILABLE",stage=stage) from None
    except public.ObservationHold as error:
        raise LineageHold("DEADLINE" if error.reason=="DEADLINE" else "HTTP_UNAVAILABLE",stage=stage) from None
    except Exception:
        # A transport exception may carry an authorization header or remote
        # body. Never echo it or fall back to unauthenticated requests.
        raise LineageHold("HTTP_UNAVAILABLE",stage=stage) from None


def _collect(opener,token):
    return verify_metadata_lineage({stage:_read_stage(opener,stage,token) for stage in stage_specs()})


def main(argv=None):
    """Optional protected-main-only metadata GET; not an admitted workflow."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args(argv)
    token=os.environ.pop(public.METADATA_TOKEN_ENV,None)
    coords={};gate=False
    try:
        runner_temp=Path(os.environ["RUNNER_TEMP"]).absolute()
        out=args.output.absolute()
        require(runner_temp.resolve(strict=True)==runner_temp and runner_temp.is_dir() and out.parent==runner_temp,"OUTPUT")
        fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except (OSError,ValueError,KeyError):
        return 2
    try:
        public._require_system_python()
        coords=measurement.context(os.environ)
        with tempfile.TemporaryDirectory(prefix="rc6-cp311-metadata-lineage-",dir=runner_temp) as directory:
            measurement.gate_host(Path(directory),coords)
            gate=True
            # No injected opener may qualify these authentication flags. The
            # only transport here is the existing proxy-free/no-redirect TLS
            # opener and the exact stage-specific unredirected token header.
            with public._deadline():
                result=_collect(public._public_opener(),token)
        result.update(metadata_transport=TRANSPORT,actual_github_observed=True,
                      manifest_source_authenticated=True,tag_ref_authenticated=True,
                      inventory_complete_authenticated=True,
                      source_signature_semantics="GITHUB_API_VERIFIED_COMMIT_ASSERTION_ONLY")
        code=0
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        # Fixed codes only; a failure remains explicitly non-authorizing.
        result={**_base(),"state":"BLOQUEADO","reason":str(error) if isinstance(error,LineageHold) else "CONTEXT"}
        if isinstance(error,LineageHold) and error.stage is not None:
            result["failure_stage"]=error.stage
        code=2
    finally:
        token=None
    result.update(coords,protected_main_context_gate_passed=gate,metadata_transport_requested=TRANSPORT)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as stream:
            json.dump(result,stream,sort_keys=True,separators=(",",":"),allow_nan=False)
            stream.write("\n")
    except (OSError,ValueError,TypeError):
        return 2
    return code


if __name__=="__main__":
    raise SystemExit(main())

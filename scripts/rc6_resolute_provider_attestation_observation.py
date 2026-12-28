"""Public provider attestation LIST metadata only; no bundle fetch or authority.

Official GitHub REST repository-attestations API, version 2026-03-10:
https://docs.github.com/en/rest/repos/attestations#list-attestations
The public endpoint permits unauthenticated GET on a public repository.
The subject is the previously pinned provider SBOM ZIP, NOT a VM image,
an installed binary, loaded policy, or a POROTA release artifact.
The fixed first page is deliberately not an exhaustive inventory: no links,
cursors, signed bundle URLs or remotely supplied paths are ever followed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from scripts import rc6_cp311_public_observation as public
from scripts import rc6_hosted_toolchain_measurement as measurement
from scripts import rc6_provider_direct_namespace_observation as provider
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

SCHEMA="rc6.resolute-provider-attestation-list-observation.v1"
SOURCE="https://api.github.com/repos/actions/runner-images/attestations/"
REPOSITORY_ID=190416463  # exact official public actions/runner-images repository ID
SUBJECT="sha256:"+provider.PROVIDER_SBOM_ZIP_SHA256
API_VERSION="2026-03-10"
PAGE_SIZE=30
URL=SOURCE+SUBJECT+"?per_page=30"
MAX_BYTES=1024*1024
MAX_LINK=8192
MAX_BUNDLE_URL=8192


class MetadataHold(ValueError):
    """Only fixed local classifications; no headers, bodies, or URLs."""


def require(ok,reason):
    if not ok:
        raise MetadataHold(reason)


def _base():
    return {"schema":SCHEMA,"decision":"HOLD","state":"BLOQUEADO","reason":"OBSERVATION_UNAVAILABLE",
            "provider_release":dict(provider.PROVIDER_RELEASE),"repository_id":REPOSITORY_ID,
            "attestation_subject_digest":SUBJECT,"attestation_subject_scope":"PROVIDER_SBOM_ZIP_ONLY",
            "api_version":API_VERSION,"scope":"PUBLIC_UNAUTHENTICATED_FIXED_FIRST_PAGE_GET_ONLY",
            "rows_listed":None,"http_status":None,"pagination_link_present":None,
            "pagination_traversed":False,"attestation_absence":"NO_VERIFICADO",
            "actual_github_observed":False,"protected_main_context_gate_passed":False,
            "bundle_downloaded":False,"signature_verified":False,"signer_identity_verified":False,
            "timestamps_verified":False,"image_identity_verified":False,
            "provider_distribution_custody":"NO_VERIFICADO","runner_custody":"NO_VERIFICADO",
            "loaded_policy_byte_identity":"NO_VERIFICADO","receipt_authentication":"NO_VERIFICADO",
            "binary_transformation_cause":"NO_VERIFICADO","artifact_admission":False,
            "release_authority":False,"automatic_go":False,"runtime_verified":False}


def _one_header(response,name):
    headers=response.headers
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else ([headers[name]] if name in headers else [])
    require(len(values)<=1,"HTTP_HEADER")
    return values[0] if values else None


def _safe_metadata_url(value):
    # A syntactic check only. This can be a time-limited signed URL. Neither
    # its origin, its query, nor any other part of it is copied or requested.
    if type(value) is not str or not 0<len(value)<=MAX_BUNDLE_URL or not value.isascii() or any(
            not 33<=ord(ch)<=126 for ch in value):
        return False
    try:
        parsed=urllib.parse.urlsplit(value)
        return (parsed.scheme=="https" and parsed.hostname is not None and parsed.username is None
                and parsed.password is None and parsed.port in (None,443) and bool(parsed.path)
                and not parsed.fragment and "\\" not in value)
    except ValueError:
        return False


def _count_rows(raw):
    try:
        require(type(raw) is bytes and 0<len(raw)<=MAX_BYTES,"METADATA_INVALID")
        data=rest.load_unique_json(raw)
        require(type(data) is dict and set(data)=={"attestations"},"METADATA_INVALID")
        rows=data["attestations"]
        require(type(rows) is list and len(rows)<=PAGE_SIZE,"METADATA_INVALID")
        seen=set()
        for row in rows:
            # Only the documented listing representation is admitted. An
            # unknown representation, e.g. an inline bundle, is not evidence
            # of either presence or absence and is never persisted.
            require(type(row) is dict and set(row)=={"repository_id","bundle_url","initiator"}
                    and type(row["repository_id"]) is int and row["repository_id"]==REPOSITORY_ID
                    and type(row["initiator"]) is str and 0<len(row["initiator"])<=128
                    and _safe_metadata_url(row["bundle_url"]),"METADATA_INVALID")
            require(row["bundle_url"] not in seen,"METADATA_INVALID")
            seen.add(row["bundle_url"])
        return len(rows)
    except Exception:
        # JSON parser exceptions may contain raw URI/query/body snippets.
        raise MetadataHold("METADATA_INVALID") from None


def collect_first_page(opener):
    """Read one bounded fixed endpoint; injected transport conveys no attestation.

    The real CLI uses the existing proxy-free, no-redirect, CA-validated
    opener and overall deadline. No environment credentials are consulted.
    """
    result=_base()
    request=urllib.request.Request(URL,method="GET",headers={
        "Accept":"application/vnd.github+json","Accept-Encoding":"identity",
        "X-GitHub-Api-Version":API_VERSION,"User-Agent":"RC6-Provider-Attestation-Metadata/1"})
    try:
        with opener.open(request,timeout=public.HTTP_TIMEOUT) as response:
            status=response.status
            result["http_status"]=status if type(status) is int and 100<=status<=599 else None
            require(response.geturl()==URL,"HTTP_IDENTITY")
            require(type(status) is int and status==200,"HTTP_UNAVAILABLE")
            require(_one_header(response,"Location") is None and
                    _one_header(response,"Content-Encoding") in (None,"identity"),"HTTP_IDENTITY")
            content_type=_one_header(response,"Content-Type")
            require(type(content_type) is str and content_type.split(";",1)[0].strip().lower() in
                    {"application/json","application/vnd.github+json"},"HTTP_HEADER")
            length=_one_header(response,"Content-Length")
            transfer=_one_header(response,"Transfer-Encoding")
            require(transfer in (None,"chunked") and not (transfer and length is not None),"HTTP_HEADER")
            require(length is None or (type(length) is str and re.fullmatch(r"[1-9][0-9]{0,8}",length)
                    is not None and int(length)<=MAX_BYTES),"HTTP_BOUND")
            link=_one_header(response,"Link")
            require(link is None or (type(link) is str and len(link)<=MAX_LINK),"HTTP_HEADER")
            raw=response.read(MAX_BYTES+1)
            require(type(raw) is bytes and 0<len(raw)<=MAX_BYTES and
                    (length is None or len(raw)==int(length)),"HTTP_BOUND")
            count=_count_rows(raw)
        result.update(state="PUBLIC_ATTESTATION_LISTING_ONLY",rows_listed=count,
                      reason=("BUNDLE_ROWS_LISTED_ON_FIRST_PAGE_ONLY" if count else
                              "NO_BUNDLE_ROWS_LISTED_ON_FIRST_PAGE_ONLY"),
                      pagination_link_present=link is not None,metadata_sha256=hashlib.sha256(raw).hexdigest(),
                      metadata_bytes=len(raw))
    except urllib.error.HTTPError as error:
        try:
            status=error.code
            result["http_status"]=status if type(status) is int and 100<=status<=599 else None
            result["reason"]="HTTP_UNAVAILABLE" if error.geturl()==URL else "HTTP_IDENTITY"
        finally:
            error.close()
    except MetadataHold as error:
        result["reason"]=str(error)
    except public.ObservationHold as error:
        result["reason"]="DEADLINE" if error.reason=="DEADLINE" else "HTTP_UNAVAILABLE"
    except Exception:
        result["reason"]="HTTP_UNAVAILABLE"
    return result


def main(argv=None,*,env=os.environ):
    """Source-only optional CLI; no workflow registration or provider execution."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args(argv)
    result=_base();coords={};gate=False
    try:
        runner_temp=Path(env["RUNNER_TEMP"]).absolute()
        out=args.output.absolute()
        require(runner_temp.resolve(strict=True)==runner_temp and runner_temp.is_dir()
                and out.parent==runner_temp,"OUTPUT")
        fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except (OSError,ValueError,KeyError):
        return 2
    try:
        public._require_system_python()
        coords=measurement.context(env)
        with tempfile.TemporaryDirectory(prefix="rc6-provider-attestation-list-",dir=runner_temp) as directory:
            measurement.gate_host(Path(directory),coords)
            gate=True
            with public._deadline():
                result=collect_first_page(public._public_opener())
        result["actual_github_observed"]=result["state"]=="PUBLIC_ATTESTATION_LISTING_ONLY"
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
        result={**_base(),"reason":"CONTEXT" if not gate else "OBSERVATION_UNAVAILABLE"}
    result.update(coords,protected_main_context_gate_passed=gate)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as file:
            json.dump(result,file,sort_keys=True,separators=(",",":"),allow_nan=False)
            file.write("\n")
    except (OSError,ValueError,TypeError):
        return 2
    return 0 if result["actual_github_observed"] else 2


if __name__=="__main__":
    raise SystemExit(main())

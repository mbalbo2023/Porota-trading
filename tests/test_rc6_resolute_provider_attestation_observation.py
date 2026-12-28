"""Metadata-only tests: every HTTP response below is synthetic; no network."""
from contextlib import nullcontext
from email.message import Message
import hashlib
import io
import json
import urllib.error

import pytest

from scripts import rc6_resolute_provider_attestation_observation as observation


EXPECTED_SUBJECT="sha256:c43cc5031dc9d5f5e3e69f3755e50eb41808a0f3a56819c18d5855039c23235c"
EXPECTED_URL=("https://api.github.com/repos/actions/runner-images/attestations/"+EXPECTED_SUBJECT+"?per_page=30")
PRIVATE_URL="https://example.invalid/bundle.json.sn?sig=DO_NOT_REPORT_THIS_QUERY"


def envelope(rows):
    return json.dumps({"attestations":rows},separators=(",",":")).encode()


def row(url=PRIVATE_URL,repository_id=190416463):
    return {"repository_id":repository_id,"bundle_url":url,"initiator":"workflow"}


class Response:
    def __init__(self,raw,*,status=200,url=EXPECTED_URL,headers=()):
        self.raw=raw;self.status=status;self.url=url
        self.headers=Message()
        self.headers.add_header("Content-Type","application/json; charset=utf-8")
        for key,value in headers:self.headers.add_header(key,value)
    def geturl(self):return self.url
    def read(self,n):return self.raw[:n]
    def __enter__(self):return self
    def __exit__(self,*_):return False


class Opener:
    def __init__(self,response):self.response=response;self.calls=[]
    def open(self,request,*,timeout):
        self.calls.append((request,timeout))
        if isinstance(self.response,Exception):raise self.response
        return self.response


def assert_hold(out):
    assert out["decision"]=="HOLD"
    assert out["provider_distribution_custody"]=="NO_VERIFICADO"
    assert out["runner_custody"]=="NO_VERIFICADO"
    assert out["loaded_policy_byte_identity"]=="NO_VERIFICADO"
    assert out["attestation_absence"]=="NO_VERIFICADO"
    for key in ("bundle_downloaded","signature_verified","signer_identity_verified","timestamps_verified",
                "image_identity_verified","artifact_admission","release_authority","automatic_go"):
        assert out[key] is False


def test_exact_public_subject_one_page_no_header_auth_and_no_bundle_follow():
    raw=envelope([row()]);opener=Opener(Response(raw,headers=[("Content-Length",str(len(raw))),
        ("Link",'<https://example.invalid/non-provider?after=SECRET_CURSOR>; rel="next"')]))
    result=observation.collect_first_page(opener)
    assert len(opener.calls)==1
    request,_=opener.calls[0]
    assert request.full_url==EXPECTED_URL and request.get_method()=="GET"
    assert request.get_header("Authorization") is None and request.get_header("Cookie") is None
    assert request.get_header("X-github-api-version")=="2026-03-10"
    assert result["attestation_subject_digest"]==EXPECTED_SUBJECT
    assert result["state"]=="PUBLIC_ATTESTATION_LISTING_ONLY"
    assert result["reason"]=="BUNDLE_ROWS_LISTED_ON_FIRST_PAGE_ONLY"
    assert result["rows_listed"]==1 and result["pagination_link_present"] is True
    assert result["pagination_traversed"] is False and result["metadata_sha256"]==hashlib.sha256(raw).hexdigest()
    assert result["actual_github_observed"] is False # injected transport isn't physical evidence
    assert_hold(result)
    assert "DO_NOT_REPORT" not in json.dumps(result) and "SECRET_CURSOR" not in json.dumps(result)


def test_empty_response_is_first_page_zero_not_absence():
    result=observation.collect_first_page(Opener(Response(envelope([]))))
    assert result["reason"]=="NO_BUNDLE_ROWS_LISTED_ON_FIRST_PAGE_ONLY"
    assert result["rows_listed"]==0 and result["pagination_link_present"] is False
    assert_hold(result)


@pytest.mark.parametrize("status",[301,403,404,429,500])
def test_http_unavailable_does_not_become_absence(status):
    error=urllib.error.HTTPError(EXPECTED_URL,status,"DO_NOT_REPORT_THIS_ERROR",{},io.BytesIO(b"hidden"))
    result=observation.collect_first_page(Opener(error))
    assert result["state"]=="BLOQUEADO" and result["reason"]=="HTTP_UNAVAILABLE"
    assert result["http_status"]==status and result["rows_listed"] is None
    assert "DO_NOT_REPORT" not in json.dumps(result)
    assert_hold(result)


def test_http_error_with_foreign_origin_does_not_certify_github_response():
    error=urllib.error.HTTPError("https://example.invalid?sig=DO_NOT_REPORT",404,"hidden",{},io.BytesIO(b"hidden"))
    result=observation.collect_first_page(Opener(error))
    assert result["reason"]=="HTTP_IDENTITY" and result["rows_listed"] is None
    assert result["actual_github_observed"] is False and "DO_NOT_REPORT" not in json.dumps(result)
    assert_hold(result)


@pytest.mark.parametrize("raw",[
    b'{"attestations":[],"attestations":[]}',
    b'{"attestations":null}',b'{"attestations":[NaN]}',b'{"other":[]}',
    envelope([row(repository_id=1)]),envelope([row(repository_id=True)]),
    envelope([row("https://user:DO_NOT_REPORT@example.invalid/secret")]),
    envelope([row("http://example.invalid/bundle")]),
    envelope([row("https://example.invalid/bundle#fragment")]),
    envelope([row(),row()]),envelope([row(f"https://example.invalid/{i}") for i in range(31)]),
    envelope([{"repository_id":190416463,"initiator":"workflow","bundle":{"anything":True}}]),
])
def test_invalid_listings_fail_closed_and_no_body_report(raw):
    result=observation.collect_first_page(Opener(Response(raw)))
    assert result["state"]=="BLOQUEADO" and result["reason"]=="METADATA_INVALID"
    assert result["rows_listed"] is None and "DO_NOT_REPORT" not in json.dumps(result)
    assert_hold(result)


@pytest.mark.parametrize("response",[
    Response(b'{"attestations":[]}',url="https://example.invalid/redirect"),
    Response(b'{"attestations":[]}',headers=[("Content-Encoding","gzip")]),
    Response(b'{"attestations":[]}',headers=[("Content-Length","18"),("Content-Length","18")]),
    Response(b'{"attestations":[]}',headers=[("Content-Length","999")]),
    Response(b'{"attestations":[]}',headers=[("Content-Type","application/json")]),
    Response(b'{"attestations":[]}',headers=[("Content-Length","19"),("Transfer-Encoding","chunked")]),
    Response(b'{"attestations":[]}',headers=[("Link","a"),("Link","b")]),
    Response(b'{"attestations":[]}',headers=[("Link","x"*8193)]),
    Response(b"x"*(1024*1024+1)),
])
def test_origin_header_size_and_no_redirect_guards(response):
    result=observation.collect_first_page(Opener(response))
    assert result["state"]=="BLOQUEADO" and result["rows_listed"] is None
    assert_hold(result)


def test_cli_only_labels_actual_get_after_stock_protected_main_and_discards_raw(tmp_path,monkeypatch):
    from scripts import rc6_cp311_public_observation as public
    from scripts import rc6_hosted_toolchain_measurement as measurement
    env={"RUNNER_TEMP":str(tmp_path),"GITHUB_TOKEN":"DO_NOT_REPORT_TOKEN"}
    coords={"source_sha":"a"*40,"run_id":42,"run_attempt":1}
    calls=[];opener=Opener(Response(envelope([row()])))
    monkeypatch.setattr(public,"_require_system_python",lambda:None)
    monkeypatch.setattr(measurement,"context",lambda env:coords)
    monkeypatch.setattr(measurement,"gate_host",lambda work,coordinates:calls.append(work))
    monkeypatch.setattr(public,"_deadline",nullcontext)
    monkeypatch.setattr(public,"_public_opener",lambda:opener)
    target=tmp_path/"receipt.json"
    assert observation.main(["--output",str(target)],env=env)==0
    out=json.loads(target.read_text());assert out["actual_github_observed"] is True
    assert out["protected_main_context_gate_passed"] is True and out["source_sha"]==coords["source_sha"]
    assert len(calls)==1 and not calls[0].exists() and len(opener.calls)==1
    assert "DO_NOT_REPORT" not in target.read_text() and list(tmp_path.iterdir())==[target]
    assert_hold(out)


def test_cli_context_failure_never_requests_and_output_cannot_overwrite(tmp_path,monkeypatch):
    from scripts import rc6_cp311_public_observation as public
    from scripts import rc6_hosted_toolchain_measurement as measurement
    monkeypatch.setattr(public,"_require_system_python",lambda:None)
    def fail(_):raise measurement.MeasurementHold("DO_NOT_REPORT_FAILURE")
    monkeypatch.setattr(measurement,"context",fail)
    monkeypatch.setattr(public,"_public_opener",lambda:pytest.fail("network before gate"))
    target=tmp_path/"receipt.json";env={"RUNNER_TEMP":str(tmp_path)}
    assert observation.main(["--output",str(target)],env=env)==2
    out=json.loads(target.read_text());assert out["actual_github_observed"] is False and out["reason"]=="CONTEXT"
    assert_hold(out);original=target.read_bytes()
    assert observation.main(["--output",str(target)],env=env)==2 and target.read_bytes()==original


def test_cli_404_after_gate_remains_unavailable_not_no_attestation(tmp_path,monkeypatch):
    from scripts import rc6_cp311_public_observation as public
    from scripts import rc6_hosted_toolchain_measurement as measurement
    error=urllib.error.HTTPError(EXPECTED_URL,404,"hidden",{},io.BytesIO(b"hidden"));opener=Opener(error)
    monkeypatch.setattr(public,"_require_system_python",lambda:None)
    monkeypatch.setattr(measurement,"context",lambda env:{"source_sha":"a"*40,"run_id":42,"run_attempt":1})
    monkeypatch.setattr(measurement,"gate_host",lambda work,coordinates:None)
    monkeypatch.setattr(public,"_deadline",nullcontext)
    monkeypatch.setattr(public,"_public_opener",lambda:opener)
    target=tmp_path/"receipt.json"
    assert observation.main(["--output",str(target)],env={"RUNNER_TEMP":str(tmp_path)})==2
    out=json.loads(target.read_text())
    assert out["protected_main_context_gate_passed"] is True and out["actual_github_observed"] is False
    assert out["http_status"]==404 and out["rows_listed"] is None and len(opener.calls)==1
    assert_hold(out)

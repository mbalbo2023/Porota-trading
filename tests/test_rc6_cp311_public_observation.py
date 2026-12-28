"""Synthetic GET-only transport doubles. No actual network, extraction or execution."""
import copy
import hashlib
import io
import json
from pathlib import Path
import urllib.error

import pytest

from scripts import rc6_cp311_release_asset_metadata as metadata

PAYLOAD = b"synthetic-archive-bytes-not-executed"
STAMP = "2026-10-26T02:53:00Z"
RELEASE_URL = metadata.API + "/tags/" + metadata.TAG
ASSET_URL = metadata.API + "/assets/501"
CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/123/abcd-1234?signature=fixture"


def rows():
    asset = {"id": 501, "name": metadata.FILENAME, "state": "uploaded", "size": len(PAYLOAD),
             "digest": "sha256:" + hashlib.sha256(PAYLOAD).hexdigest(), "content_type": "application/gzip",
             "url": ASSET_URL, "browser_download_url": metadata.DOWNLOAD_URL,
             "created_at": STAMP, "updated_at": STAMP}
    release = {"id": 11, "tag_name": metadata.TAG, "draft": False, "prerelease": False,
               "url": metadata.API + "/11", "assets_url": metadata.API + "/11/assets",
               "html_url": metadata.PAGE + "/tag/" + metadata.TAG,
               "created_at": STAMP, "published_at": STAMP, "assets": [copy.deepcopy(asset)]}
    return release, asset, copy.deepcopy(release), copy.deepcopy(asset)


def raw(row):
    return json.dumps(row, sort_keys=True).encode()


class Response(io.BytesIO):
    def __init__(self, url, data, *, status=200, headers=None):
        super().__init__(data)
        self.status, self.url = status, url
        self.headers = headers or {}
    def geturl(self):
        return self.url


class FakeOpener:
    def __init__(self, *, redirect=True, mutation=None):
        self.calls = []
        self.redirect = redirect
        self.mutation = mutation
        self.release, self.asset, self.release_after, self.asset_after = rows()

    def open(self, request, *, timeout):
        url = request.full_url
        assert request.get_method() == "GET" and request.data is None
        assert 0 < timeout <= 60
        assert all(k.lower() not in {"authorization", "proxy-authorization", "cookie"} for k, _ in request.header_items())
        self.calls.append(url)
        if url == RELEASE_URL:
            row = self.release if self.calls.count(url) == 1 else self.release_after
            if self.mutation == "release_redirect":
                raise urllib.error.HTTPError(url, 302, "fixture", {"Location": CDN}, None)
            if self.mutation == "missing_digest":
                row["assets"][0].pop("digest", None)
            if self.mutation == "after_drift" and self.calls.count(url) == 2:
                row["assets"][0]["updated_at"] = "2026-10-26T02:54:00Z"
            return Response(url, raw(row))
        if url == ASSET_URL:
            row = self.asset if self.calls.count(url) == 1 else self.asset_after
            if self.mutation == "metadata_conflict":
                row["size"] += 1
            return Response(url, raw(row))
        if url == metadata.DOWNLOAD_URL and self.redirect:
            location = "https://evil.invalid/signed?secret=fixture" if self.mutation == "bad_redirect" else CDN
            raise urllib.error.HTTPError(url, 302, "fixture", {"Location": location}, None)
        if url in (metadata.DOWNLOAD_URL, CDN):
            if self.mutation == "redirect_chain":
                raise urllib.error.HTTPError(url, 302, "fixture", {"Location": CDN}, None)
            response_url = "https://evil.invalid/signed?secret=fixture" if self.mutation == "wrong_final" else url
            payload = { "wrong_bytes": b"x" * len(PAYLOAD), "short": PAYLOAD[:-1],
                       "long": PAYLOAD+b"x" }.get(self.mutation, PAYLOAD)
            headers = {"Content-Length": str(len(payload))}
            if self.mutation == "content_encoding":
                headers["Content-Encoding"] = "gzip"
            return Response(response_url, payload, headers=headers)
        pytest.fail("unexpected outbound fixture URL")


@pytest.mark.parametrize("redirect", [False, True])
def test_public_get_sequence_exact_bytes_and_private_disposal(tmp_path, redirect, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    parent = tmp_path / "private"
    parent.mkdir(mode=0o700)
    opener = FakeOpener(redirect=redirect)
    monkeypatch.setenv("GH_TOKEN", "never-pass-fixture")
    monkeypatch.setenv("HTTPS_PROXY", "https://bad.invalid")
    result = observation.observe_public_cp311_asset(private_parent=parent, opener=opener)
    assert result["status"] == "SYNTHETIC_CP311_PUBLIC_BYTE_MATCH_ONLY"
    assert result["download_sha256"] == "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()
    assert result["download_size"] == len(PAYLOAD)
    assert result["local_byte_match"] is True
    for flag in ("actual_github_observed", "asset_bytes_verified", "runtime_verified",
                 "release_authority", "automatic_go", "physical_custody_certified"):
        assert result[flag] is False
    expected = [RELEASE_URL, ASSET_URL, metadata.DOWNLOAD_URL]
    if redirect:
        expected.append(CDN)
    assert opener.calls == expected + [RELEASE_URL, ASSET_URL]
    assert list(parent.iterdir()) == []
    assert "signature=fixture" not in json.dumps(result) and str(parent) not in json.dumps(result)


@pytest.mark.parametrize("mutation", ["release_redirect", "missing_digest", "metadata_conflict",
                                      "bad_redirect", "redirect_chain", "wrong_final", "wrong_bytes",
                                      "short", "long", "content_encoding", "after_drift"])
def test_public_observation_hold_no_raw_paths_and_cleanup(tmp_path, mutation):
    from scripts import rc6_cp311_public_observation as observation
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    fake = FakeOpener(mutation=mutation)
    with pytest.raises(observation.ObservationHold) as exc:
        observation.observe_public_cp311_asset(private_parent=private, opener=fake)
    assert "fixture" not in str(exc.value) and str(private) not in str(exc.value)
    if mutation in {"missing_digest", "metadata_conflict"}:
        assert exc.value.reason == "METADATA_IDENTITY"
    if mutation == "after_drift":
        assert exc.value.reason == "METADATA_RECHECK"
    assert list(private.iterdir()) == []
    if mutation in {"release_redirect", "missing_digest", "metadata_conflict"}:
        assert metadata.DOWNLOAD_URL not in fake.calls


@pytest.mark.parametrize("url", [
    "http://release-assets.githubusercontent.com/github-production-release-asset/123/abcd",
    "https://evil.invalid/github-production-release-asset/123/abcd",
    "https://release-assets.githubusercontent.com.evil.invalid/github-production-release-asset/123/abcd",
    "https://user:pass@release-assets.githubusercontent.com/github-production-release-asset/123/abcd",
    "https://release-assets.githubusercontent.com:444/github-production-release-asset/123/abcd",
    "https://release-assets.githubusercontent.com/other/123/abcd",
    "https://release-assets.githubusercontent.com/github-production-release-asset/123/../abcd",
    "https://release-assets.githubusercontent.com/github-production-release-asset/123/abcd#fragment",
])
def test_release_cdn_rejects_unapproved_redirect(url):
    from scripts import rc6_cp311_public_observation as observation
    assert observation.allowed_release_redirect(url) is False
    assert observation.allowed_release_redirect(CDN) is True


def test_cli_exclusive_output_and_synthetic_never_claims_hosted(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    output = tmp_path / "observation.json"
    coords = {"source_sha": "a"*40, "run_id": 7, "run_attempt": 1}
    monkeypatch.setattr(observation.measurement, "context", lambda env: coords)
    monkeypatch.setattr(observation.measurement, "gate_host", lambda work, context: None)
    monkeypatch.setattr(observation, "_require_system_python", lambda: None)
    fake = FakeOpener()
    # Synthetic transport never yields a hosted success exit or authenticated bytes.
    code = observation.main(["--output", str(output)], env={"RUNNER_TEMP": str(tmp_path)}, opener=fake)
    assert code != 0
    result = json.loads(output.read_bytes())
    assert result["actual_github_observed"] is False and result["asset_bytes_verified"] is False
    assert result["automatic_go"] is False and result["runtime_verified"] is False
    previous = output.read_bytes()
    calls = list(fake.calls)
    assert observation.main(["--output", str(output)], env={"RUNNER_TEMP": str(tmp_path)}, opener=fake) != 0
    assert output.read_bytes() == previous and fake.calls == calls


def test_actual_transport_builder_disables_proxy_redirect_and_requires_tls(monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    import ssl
    import urllib.request
    handlers = []
    monkeypatch.setenv("HTTPS_PROXY", "https://bad.invalid")
    monkeypatch.setenv("GH_TOKEN", "fixture-not-used")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: handlers.extend(args))
    observation._public_opener()  # builds handlers only, no open call
    proxy, redirect, https = handlers
    assert proxy.proxies == {}
    assert redirect.redirect_request(None, None, 302, "", {}, CDN) is None
    assert https._context.verify_mode == ssl.CERT_REQUIRED and https._context.check_hostname is True


def test_wall_deadline_cleans_private_bytes_and_restores_alarm(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    import signal
    import time
    parent = tmp_path / "private"
    parent.mkdir(mode=0o700)
    before = signal.getsignal(signal.SIGALRM)
    monkeypatch.setattr(observation, "WALL_SECONDS", 0.03)
    class Slow(FakeOpener):
        def open(self, request, *, timeout):
            if request.full_url == metadata.DOWNLOAD_URL:
                time.sleep(0.2)
            return super().open(request, timeout=timeout)
    with pytest.raises(observation.ObservationHold, match="DEADLINE"):
        observation.observe_public_cp311_asset(private_parent=parent, opener=Slow())
    assert signal.getsignal(signal.SIGALRM) is before
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert list(parent.iterdir()) == []


def test_cli_context_hold_does_not_open_network_or_export_exception(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    out = tmp_path / "hold.json"
    monkeypatch.setattr(observation, "_require_system_python", lambda: None)
    def blocked(env):
        raise ValueError("private-error-must-never-leave")
    monkeypatch.setattr(observation.measurement, "context", blocked)
    fake = FakeOpener()
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(tmp_path)}, opener=fake) == 2
    result = json.loads(out.read_bytes())
    assert result["status"] == "BLOQUEADO" and result["protected_main_context_gate_passed"] is False
    assert result["actual_github_observed"] is result["runtime_verified"] is False
    assert "private-error" not in out.read_text() and fake.calls == []


def test_cli_outside_runner_temp_rejected_before_any_gate_or_network(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    temp = tmp_path / "runner"
    temp.mkdir()
    out = tmp_path / "outside.json"
    monkeypatch.setattr(observation, "_require_system_python", lambda: pytest.fail("outside path"))
    fake = FakeOpener()
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(temp)}, opener=fake) == 2
    assert not out.exists() and fake.calls == []


@pytest.mark.parametrize(("index", "kind", "stage", "status", "condition", "reason"), [
    (0, "http_403", "RELEASE_BEFORE", 403, "HTTP_ERROR", "HTTP_IDENTITY"),
    (1, "http_429", "ASSET_BEFORE", 429, "HTTP_ERROR", "HTTP_IDENTITY"),
    (0, "http_wrong_url", "RELEASE_BEFORE", 403, "HTTP_ERROR_URL_MISMATCH", "HTTP_IDENTITY"),
    (0, "status_mismatch", "RELEASE_BEFORE", 206, "STATUS_MISMATCH", "HTTP_IDENTITY"),
    (0, "status_invalid", "RELEASE_BEFORE", None, "STATUS_MISMATCH", "HTTP_IDENTITY"),
    (1, "url_mismatch", "ASSET_BEFORE", 200, "URL_MISMATCH", "HTTP_IDENTITY"),
    (0, "encoding", "RELEASE_BEFORE", 200, "CONTENT_ENCODING_MISMATCH", "HTTP_IDENTITY"),
    (4, "encoding_duplicate", "RELEASE_AFTER", 200, "CONTENT_ENCODING_DUPLICATE", "HTTP_IDENTITY"),
    (5, "http_403", "ASSET_AFTER", 403, "HTTP_ERROR", "HTTP_IDENTITY"),
    (2, "redirect_status", "DOWNLOAD_ORIGIN", 307, "REDIRECT_STATUS_MISMATCH", "REDIRECT"),
    (2, "redirect_wrong_url", "DOWNLOAD_ORIGIN", 302, "REDIRECT_URL_MISMATCH", "REDIRECT"),
    (2, "redirect_duplicate", "DOWNLOAD_ORIGIN", 302, "LOCATION_DUPLICATE", "HTTP_IDENTITY"),
    (2, "redirect_location", "DOWNLOAD_ORIGIN", 302, "REDIRECT_LOCATION_UNAPPROVED", "REDIRECT"),
    (3, "http_403", "DOWNLOAD_CDN", 403, "HTTP_ERROR", "REDIRECT"),
    (3, "url_mismatch", "DOWNLOAD_CDN", 200, "URL_MISMATCH", "HTTP_IDENTITY"),
    (3, "encoding", "DOWNLOAD_CDN", 200, "CONTENT_ENCODING_MISMATCH", "HTTP_IDENTITY"),
    (3, "length_duplicate", "DOWNLOAD_CDN", 200, "CONTENT_LENGTH_DUPLICATE", "HTTP_IDENTITY"),
])
def test_http_failure_receipt_preserves_bounded_stage_status_and_condition(
        tmp_path, monkeypatch, index, kind, stage, status, condition, reason):
    from email.message import Message
    from scripts import rc6_cp311_public_observation as observation

    private_marker = "synthetic-private-raw-header-url"
    wrong = f"https://evil.invalid/?signature={private_marker}"

    class Mutant(FakeOpener):
        def open(self, request, *, timeout):
            if len(self.calls) != index:
                return super().open(request, timeout=timeout)
            url = request.full_url
            if kind.startswith(("http_", "redirect_")):
                self.calls.append(url)
                code = {"http_403": 403, "http_429": 429, "http_wrong_url": 403,
                        "redirect_status": 307, "redirect_wrong_url": 302,
                        "redirect_duplicate": 302, "redirect_location": 302}[kind]
                headers = Message()
                headers["Location"] = wrong if kind == "redirect_location" else CDN
                if kind == "redirect_duplicate":
                    headers["Location"] = wrong
                headers["X-Private-Header"] = private_marker
                raise urllib.error.HTTPError(wrong if kind in {"http_wrong_url", "redirect_wrong_url"} else url,
                                             code, private_marker, headers, None)
            response = super().open(request, timeout=timeout)
            if kind == "status_mismatch":
                response.status = 206
            if kind == "status_invalid":
                response.status = private_marker
            if kind == "url_mismatch":
                response.url = wrong
            if kind == "encoding":
                response.headers["Content-Encoding"] = private_marker
            if kind in {"encoding_duplicate", "length_duplicate"}:
                headers = Message()
                name = "Content-Encoding" if kind == "encoding_duplicate" else "Content-Length"
                headers[name] = "identity" if kind == "encoding_duplicate" else str(len(PAYLOAD))
                headers[name] = private_marker
                response.headers = headers
            return response

    monkeypatch.setattr(observation.measurement, "context",
                        lambda env: {"source_sha": "a"*40, "run_id": 7, "run_attempt": 1})
    monkeypatch.setattr(observation.measurement, "gate_host", lambda work, context: None)
    monkeypatch.setattr(observation, "_require_system_python", lambda: None)
    out = tmp_path / "observation.json"
    opener = Mutant()
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(tmp_path)}, opener=opener) == 2
    result = json.loads(out.read_bytes())
    assert result["reason"] == "RC6_CP311_PUBLIC_OBSERVATION_" + reason
    assert result["http_diagnostic"] == {"stage": stage, "status": status, "condition": condition}
    assert result["protected_main_context_gate_passed"] is result["hosted_identity_verified"] is False
    assert result["status"] == "BLOQUEADO" and result["actual_github_observed"] is False
    assert result["asset_bytes_verified"] is result["release_authority"] is result["automatic_go"] is False
    assert len(opener.calls) == index + 1
    assert private_marker not in out.read_text() and "signature=fixture" not in out.read_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["observation.json"]


def test_hosted_gated_capability_receipt_survives_http_hold(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    out = tmp_path / "actual-hold.json"
    monkeypatch.setattr(observation, "_require_system_python", lambda: None)
    monkeypatch.setattr(observation.measurement, "context", lambda env: {"source_sha": "a"*40})
    calls = []
    monkeypatch.setattr(observation.measurement, "gate_host", lambda work, coords: calls.append("gate"))
    marker = {"state": "RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD", "release_authority": False, "automatic_go": False}
    def capability():
        calls.append("capability")
        return marker
    monkeypatch.setattr(observation.runner_capability, "observe", capability)
    def blocked(**kwargs):
        calls.append("public")
        raise observation.ObservationHold("HTTP_IDENTITY", stage="RELEASE_BEFORE", status=403,
                                          condition="HTTP_ERROR")
    monkeypatch.setattr(observation, "observe_public_cp311_asset", blocked)
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(tmp_path)}) == 2
    result = json.loads(out.read_bytes())
    assert calls == ["gate", "capability", "public"]
    assert result["runner_namespace_observation"] == marker
    assert result["status"] == "BLOQUEADO" and result["release_authority"] is False
    assert result["asset_bytes_verified"] is False and result["runtime_verified"] is False
    assert result["protected_main_context_gate_passed"] is True
    assert result["hosted_identity_verified"] is result["actual_github_observed"] is False
    assert result["http_diagnostic"] == {"stage": "RELEASE_BEFORE", "status": 403, "condition": "HTTP_ERROR"}

def test_synthetic_or_failed_gate_does_not_observe_live_runner(tmp_path, monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    monkeypatch.setattr(observation, "_require_system_python", lambda: None)
    monkeypatch.setattr(observation.measurement, "context", lambda env: {"source_sha": "a"*40})
    monkeypatch.setattr(observation.measurement, "gate_host", lambda work, coords: None)
    monkeypatch.setattr(observation.runner_capability, "observe", lambda: pytest.fail("must not observe"))
    out = tmp_path / "synthetic.json"
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(tmp_path)}, opener=FakeOpener()) == 2
    synthetic = json.loads(out.read_bytes())
    assert "runner_namespace_observation" not in synthetic
    assert synthetic["protected_main_context_gate_passed"] is synthetic["hosted_identity_verified"] is False
    def denied(work, coords):
        raise ValueError("blocked gate")
    monkeypatch.setattr(observation.measurement, "gate_host", denied)
    out = tmp_path / "denied.json"
    assert observation.main(["--output", str(out)], env={"RUNNER_TEMP": str(tmp_path)}) == 2
    before_gate = json.loads(out.read_bytes())
    assert "runner_namespace_observation" not in before_gate
    assert before_gate["protected_main_context_gate_passed"] is before_gate["hosted_identity_verified"] is False


def _archive_observation_payload(*, defect=None):
    import gzip
    import struct
    import tarfile
    from scripts import rc6_control_python_root as root
    # Tiny in-memory ELF, not runnable. Main executable only.
    prefix=b"/fixture/toolcache/Python/3.11.18/x64"
    path=b"../private/unapproved" if defect=="relative" else prefix+b"/lib"
    strings=b"\0libpython3.11.so.1.0\0"+path+b"\0"
    data=bytearray(512+len(strings))
    data[:16]=b"\x7fELF\x02\x01\x01"+b"\0"*9
    struct.pack_into("<HHI",data,16,3,62,1)
    struct.pack_into("<Q",data,32,64)
    struct.pack_into("<HHH",data,52,64,56,2)
    base=0x400000
    tags=[(1,1),(5,base+512),(10,len(strings)),(29,strings.index(path)),(0,0)]
    struct.pack_into("<IIQQQQQQ",data,64,1,5,0,base,base,len(data),len(data),0x1000)
    struct.pack_into("<IIQQQQQQ",data,120,2,6,256,base+256,base+256,16*len(tags),16*len(tags),8)
    for i,tag in enumerate(tags):
        struct.pack_into("<qQ",data,256+16*i,*tag)
    data[512:]=strings
    body={name:(bytes(data) if name=="bin/python3.11" else b"synthetic") for name in root.REQUIRED_RUNTIME}
    dirs={p for name in body for p in root._parents(name)}
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode="w",format=tarfile.GNU_FORMAT) as archive:
        def add(name,kind,mode,content=b"",link=""):
            info=tarfile.TarInfo("./"+name);info.type=kind;info.mode=mode;info.size=len(content);info.linkname=link
            archive.addfile(info,io.BytesIO(content) if content else None)
        add("",tarfile.DIRTYPE,0o755)
        if defect in {"dir_mode","dir_size","dir_link","dir_all"}:
            add("private-directory-fixture",tarfile.DIRTYPE,0o777 if defect in {"dir_mode","dir_all"} else 0o755,
                b"private-payload-fixture" if defect in {"dir_size","dir_all"} else b"",
                "private-link-fixture" if defect in {"dir_link","dir_all"} else "")
        if defect=="extension":
            add("private-"+"x"*120,tarfile.REGTYPE,0o644,b"fixture")
        for name in sorted(dirs):add(name,tarfile.DIRTYPE,0o755)
        for name in ("setup.sh","build_output.txt","tools_structure.txt"):
            if defect=="missing_sidecar" and name=="tools_structure.txt":continue
            add(name,tarfile.REGTYPE,0o755 if name=="setup.sh" else 0o644,b"never execute")
        for name,content in body.items():
            add(name,tarfile.REGTYPE,0o755 if name=="bin/python3.11" else 0o644,content)
    return gzip.compress(buffer.getvalue(),mtime=0)


def _inspect_fixture(tmp_path,monkeypatch,defect=None,*,pin=True):
    from scripts import rc6_cp311_public_observation as observation
    payload=_archive_observation_payload(defect=defect)
    monkeypatch.setattr(__import__(__name__),"PAYLOAD",payload)
    parent=tmp_path/"private"
    parent.mkdir(mode=0o700)
    fake=FakeOpener(redirect=False)
    if pin:
        monkeypatch.setattr(observation,"ARCHIVE_OBSERVATION_PIN",
                            (11,501,len(payload),"sha256:"+hashlib.sha256(payload).hexdigest()))
    return observation,parent,fake,payload


def test_archive_observation_candidate_only_before_private_disposal(tmp_path,monkeypatch):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch)
    import subprocess
    monkeypatch.setattr(subprocess,"run",lambda *a,**k:pytest.fail("unexpected execution"))
    result=observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    assert result["status"]=="SYNTHETIC_CP311_PUBLIC_BYTE_MATCH_ONLY"
    candidate=result["archive_observation"]
    assert candidate["status"]=="CANDIDATE_ARCHIVE_AND_DYNAMIC_PROFILE_ONLY"
    assert candidate["layout"]["runtime_prefix"]==""
    assert candidate["layout"]["member_path_style"]=="DOT_PREFIXED"
    assert candidate["layout"]["tar_format"]=="GNU_BASIC"
    assert candidate["layout"]["excluded_entries"]["setup.sh"]=={"type":"file","mode":0o755}
    from scripts import rc6_cp311_archive_inventory as archive
    assert candidate["layout_sha256"]==archive._digest(archive._canonical(candidate["layout"]))
    assert len(candidate["inventory_sha256"])==64 and candidate["inventory_bytes_count"]>0
    assert candidate["elf_dynamic_profile"]["candidate_absolute_prefix"]=="/fixture/toolcache/Python/3.11.18/x64"
    assert candidate["elf_dynamic_profile"]["runpath_classes"]==["OBSERVED_ABSOLUTE_PREFIX_LIB"]
    assert candidate["elf_dynamic_profile"]["needed_classes"]=={"CP311_VERSIONED_SHARED_SONAME":1}
    for flag in ("layout_independently_approved","inventory_independently_approved","prefix_independently_approved",
                 "runtime_verified","extraction_performed","execution_performed","release_authority","automatic_go"):
        assert candidate[flag] is False
    assert result["asset_bytes_verified"] is False and not list(parent.iterdir())
    assert "inventory_bytes" not in candidate and "never execute" not in json.dumps(result)


@pytest.mark.parametrize("defect,stage,reason",[
    ("extension","HEADER_CENSUS","UNSUPPORTED_TAR_EXTENSION"),
    ("missing_sidecar","HEADER_CENSUS","FLAT_SIDECAR_SHAPE"),
    ("relative","ELF_DYNAMIC_PROFILE","ELF_SEARCH_SHAPE")])
def test_archive_observation_holds_unsupported_shape(tmp_path,monkeypatch,defect,stage,reason):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch,defect)
    result=observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    candidate=result["archive_observation"]
    assert candidate["status"]=="BLOQUEADO" and candidate["stage"]==stage and candidate["reason"]==reason
    assert candidate["layout_independently_approved"] is candidate["release_authority"] is False
    assert not list(parent.iterdir())
    if defect=="extension":
        assert candidate["header_census"]["unsupported_kind"]=="GNU_LONGNAME"
        assert "layout_sha256" not in candidate
        assert "private-"+("x"*120) not in json.dumps(candidate)
    if defect=="relative":
        assert len(candidate["inventory_sha256"])==64
        assert "private/unapproved" not in json.dumps(candidate)


@pytest.mark.parametrize("defect,mode,mode_allowed,size_zero,link_empty",[
    ("dir_mode",0o777,False,True,True),
    ("dir_size",0o755,True,False,True),
    ("dir_link",0o755,True,True,False),
    ("dir_all",0o777,False,False,False)])
def test_archive_observation_directory_rejection_predicates_are_sanitized(
        tmp_path,monkeypatch,defect,mode,mode_allowed,size_zero,link_empty):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch,defect)
    result=observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    candidate=result["archive_observation"]
    assert candidate["status"]=="BLOQUEADO" and candidate["stage"]=="HEADER_CENSUS"
    assert candidate["reason"]=="CONTROL_CP311_ARCHIVE_TAR_DIR"
    assert candidate["header_census"]["directory_rejection"]=={
        "header_ordinal":2,"mode":mode,"mode_allowed":mode_allowed,
        "size_zero":size_zero,"link_empty":link_empty}
    assert candidate["header_census"]["complete"] is False
    assert "layout_sha256" not in candidate and "inventory_sha256" not in candidate
    for flag in ("layout_independently_approved","inventory_independently_approved","prefix_independently_approved",
                 "runtime_verified","extraction_performed","execution_performed","release_authority","automatic_go"):
        assert candidate[flag] is False
    serialized=json.dumps(candidate)
    assert all(value not in serialized for value in ("private-directory-fixture","private-link-fixture","private-payload-fixture"))
    assert not list(parent.iterdir())


def test_archive_candidate_v2_must_be_explicit_and_never_self_approves(tmp_path):
    from scripts import rc6_cp311_archive_inventory as archive
    from scripts import rc6_cp311_archive_observation as observation
    payload=_archive_observation_payload(defect="dir_mode")
    asset=tmp_path/metadata.FILENAME;asset.write_bytes(payload)
    args={"asset_path":asset,"expected_asset_sha256":hashlib.sha256(payload).hexdigest(),
          "expected_asset_size":len(payload)}
    default=observation.observe_candidate_archive(**args)
    assert default["status"]=="BLOQUEADO" and default["reason"]=="CONTROL_CP311_ARCHIVE_TAR_DIR"
    candidate=observation.observe_candidate_archive(**args,candidate_layout_schema=archive.LAYOUT_SCHEMA_V2)
    assert candidate["status"]==observation.SUCCESS
    assert candidate["layout"]["schema"]==archive.LAYOUT_SCHEMA_V2
    for flag in ("layout_independently_approved","inventory_independently_approved","prefix_independently_approved",
                 "runtime_verified","extraction_performed","execution_performed","release_authority","automatic_go"):
        assert candidate[flag] is False
    unknown=observation.observe_candidate_archive(**args,candidate_layout_schema="unreviewed")
    assert unknown["status"]=="BLOQUEADO" and unknown["reason"]=="UNSUPPORTED_LAYOUT_SCHEMA"


def test_public_archive_v2_is_explicit_and_requires_inspection(tmp_path,monkeypatch):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch,"dir_mode")
    with pytest.raises(observation.ObservationHold,match="ARCHIVE_LAYOUT_SCOPE"):
        observation.observe_public_cp311_asset(private_parent=parent,opener=fake,archive_layout_v2=True)
    assert not fake.calls and not list(parent.iterdir())
    legacy=observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    assert legacy["archive_observation"]["reason"]=="CONTROL_CP311_ARCHIVE_TAR_DIR"
    candidate=observation.observe_public_cp311_asset(private_parent=parent,opener=FakeOpener(redirect=False),
                                                     inspect_archive=True,archive_layout_v2=True)
    assert candidate["archive_observation"]["status"]==observation.archive_observation.SUCCESS
    assert candidate["archive_observation"]["layout"]["schema"]==observation.archive_inventory.LAYOUT_SCHEMA_V2
    assert candidate["archive_observation"]["release_authority"] is candidate["asset_bytes_verified"] is False
    assert not list(parent.iterdir())


@pytest.mark.parametrize("v2",[False,True])
def test_cli_archive_v2_is_forwarded_only_when_explicit(tmp_path,monkeypatch,v2):
    from scripts import rc6_cp311_public_observation as observation
    monkeypatch.setattr(observation,"_require_system_python",lambda:None)
    monkeypatch.setattr(observation.measurement,"context",lambda env:{"source_sha":"a"*40})
    monkeypatch.setattr(observation.measurement,"gate_host",lambda work,coords:None)
    def source(**kwargs):
        assert kwargs["inspect_archive"] is True
        assert ("archive_layout_v2" in kwargs) is v2
        if v2:assert kwargs["archive_layout_v2"] is True
        return {"actual_github_observed":False,"archive_observation":{"status":observation.archive_observation.SUCCESS},
                "release_authority":False,"automatic_go":False}
    monkeypatch.setattr(observation,"observe_public_cp311_asset",source)
    output=tmp_path/"observation.json"
    args=["--output",str(output),"--inspect-archive"]+(["--archive-layout-v2"] if v2 else [])
    assert observation.main(args,env={"RUNNER_TEMP":str(tmp_path)},opener=FakeOpener())==2
    result=json.loads(output.read_bytes())
    assert result["release_authority"] is result["automatic_go"] is False


def test_cli_v2_without_inspect_holds_before_context_or_transport_and_scrubs_token(tmp_path,monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    monkeypatch.setattr(observation,"_require_system_python",lambda:pytest.fail("unexpected context gate"))
    monkeypatch.setattr(observation,"observe_public_cp311_asset",lambda **kwargs:pytest.fail("unexpected transport"))
    monkeypatch.setenv(observation.METADATA_TOKEN_ENV,"synthetic-fixture")
    env={"RUNNER_TEMP":str(tmp_path),observation.METADATA_TOKEN_ENV:"synthetic-fixture"}
    output=tmp_path/"held.json"
    assert observation.main(["--output",str(output),"--archive-layout-v2"],env=env)==2
    result=json.loads(output.read_bytes())
    assert result["reason"]=="RC6_CP311_PUBLIC_OBSERVATION_ARCHIVE_LAYOUT_SCOPE"
    assert result["actual_github_observed"] is result["release_authority"] is False
    assert observation.METADATA_TOKEN_ENV not in env and observation.METADATA_TOKEN_ENV not in observation.os.environ
    assert "synthetic-fixture" not in output.read_text()


def test_archive_observation_prior_pin_required_before_download(tmp_path,monkeypatch):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch,pin=False)
    with pytest.raises(observation.ObservationHold,match="ARCHIVE_PRIOR_PIN"):
        observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    assert metadata.DOWNLOAD_URL not in fake.calls and not list(parent.iterdir())


def test_archive_observation_metadata_drift_prevents_header_access(tmp_path,monkeypatch):
    observation,parent,fake,payload=_inspect_fixture(tmp_path,monkeypatch)
    fake.mutation="after_drift"
    monkeypatch.setattr(observation.archive_observation,"observe_candidate_archive",
                        lambda **kwargs:pytest.fail("inspected before independent metadata recheck"))
    with pytest.raises(observation.ObservationHold,match="METADATA_RECHECK"):
        observation.observe_public_cp311_asset(private_parent=parent,opener=fake,inspect_archive=True)
    assert not list(parent.iterdir())


def test_archive_observation_cli_hold_preserves_verified_raw_byte_match(tmp_path,monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    monkeypatch.setattr(observation,"_require_system_python",lambda:None)
    monkeypatch.setattr(observation.measurement,"context",lambda env:{"source_sha":"a"*40})
    monkeypatch.setattr(observation.measurement,"gate_host",lambda work,coords:None)
    monkeypatch.setattr(observation.runner_capability,"observe",lambda:{"release_authority":False})
    def source(**kwargs):
        assert kwargs["inspect_archive"] is True
        return {"actual_github_observed":True,"asset_bytes_verified":True,"release_authority":False,
                "archive_observation":{"status":"BLOQUEADO","reason":"UNSUPPORTED_TAR_EXTENSION"}}
    monkeypatch.setattr(observation,"observe_public_cp311_asset",source)
    output=tmp_path/"held-archive.json"
    assert observation.main(["--output",str(output),"--inspect-archive"],
                            env={"RUNNER_TEMP":str(tmp_path)})==2
    result=json.loads(output.read_bytes())
    assert result["asset_bytes_verified"] is True
    assert result["archive_observation"]["status"]=="BLOQUEADO" and result["release_authority"] is False


AUTH_FIXTURE="fixture-token-not-a-real-credential"


class AuthenticatedFakeOpener(FakeOpener):
    def __init__(self, *, denied_at=None, denied_status=403, **kwargs):
        super().__init__(**kwargs)
        self.authenticated=[]
        self.denied_at=denied_at
        self.denied_status=denied_status

    def open(self, request, *, timeout):
        url=request.full_url
        headers={key.lower():value for key,value in request.header_items()}
        if url in (RELEASE_URL,ASSET_URL):
            assert headers.get("authorization")=="Bearer "+AUTH_FIXTURE
            # Defense in depth: it is not a redirect-forwarded header.
            assert request.unredirected_hdrs.get("Authorization")=="Bearer "+AUTH_FIXTURE
            assert "Authorization" not in request.headers
            self.authenticated.append(url)
            request.remove_header("Authorization")
        else:
            assert "authorization" not in headers
        if self.denied_at==len(self.calls):
            self.calls.append(url)
            raise urllib.error.HTTPError(url,self.denied_status,AUTH_FIXTURE,
                                        {"Location":"https://evil.invalid/"+AUTH_FIXTURE},None)
        return super().open(request,timeout=timeout)


def _metadata_auth_fixture(monkeypatch):
    from scripts import rc6_cp311_public_observation as observation
    monkeypatch.setattr(observation,"ARCHIVE_OBSERVATION_PIN",
                        (11,501,len(PAYLOAD),"sha256:"+hashlib.sha256(PAYLOAD).hexdigest()))
    return observation


@pytest.mark.parametrize("redirect",[False,True])
def test_authenticated_metadata_exact_get_only_no_auth_on_download(tmp_path,monkeypatch,redirect):
    observation=_metadata_auth_fixture(monkeypatch)
    parent=tmp_path/"private";parent.mkdir(mode=0o700)
    fake=AuthenticatedFakeOpener(redirect=redirect)
    grant=observation._MetadataAuthorization(AUTH_FIXTURE)
    result=observation.observe_public_cp311_asset(private_parent=parent,opener=fake,
                                                 _metadata_authorization=grant)
    assert fake.authenticated==[RELEASE_URL,ASSET_URL,RELEASE_URL,ASSET_URL]
    expected=[RELEASE_URL,ASSET_URL,metadata.DOWNLOAD_URL]
    if redirect:expected.append(CDN)
    assert fake.calls==expected+[RELEASE_URL,ASSET_URL]
    assert result["metadata_transport"]=="AUTHENTICATED_EXACT_METADATA_GET_ONLY"
    assert result["actual_github_observed"] is result["asset_bytes_verified"] is False
    assert result["release_authority"] is result["automatic_go"] is False
    assert AUTH_FIXTURE not in json.dumps(result) and AUTH_FIXTURE not in repr(grant)
    assert not list(parent.iterdir())


@pytest.mark.parametrize("url,stage",[
    (RELEASE_URL+"?extra=1","RELEASE_BEFORE"),
    (RELEASE_URL+"/","RELEASE_AFTER"),
    (ASSET_URL+"/501","ASSET_BEFORE"),
    (ASSET_URL.replace("/501","/502"),"ASSET_AFTER"),
    (ASSET_URL,"RELEASE_BEFORE"),
    (RELEASE_URL,"ASSET_AFTER"),
    (metadata.DOWNLOAD_URL,"DOWNLOAD_ORIGIN"),
    (CDN,"ASSET_BEFORE"),
    ("https://api.github.com.evil.invalid/"+AUTH_FIXTURE,"RELEASE_BEFORE"),
],ids=["query","suffix","nested-asset","other-asset","release-stage","asset-stage","download","cdn","lookalike-host"])
def test_authenticated_metadata_request_refuses_nonexact_url_or_stage(monkeypatch,url,stage):
    observation=_metadata_auth_fixture(monkeypatch)
    grant=observation._MetadataAuthorization(AUTH_FIXTURE)
    with pytest.raises(observation.ObservationHold,match="AUTH_METADATA_SCOPE") as exc:
        grant.request(url,stage=stage)
    assert AUTH_FIXTURE not in str(exc.value)


@pytest.mark.parametrize("value",[None,"","bad\nheader","bad\rheader"," spaces ","x"*4097],
                         ids=["missing","empty","linefeed","carriage-return","spaces","oversized"])
def test_authenticated_metadata_rejects_malformed_token_no_content(monkeypatch,value):
    observation=_metadata_auth_fixture(monkeypatch)
    with pytest.raises(observation.ObservationHold,match="AUTH_METADATA_TOKEN") as exc:
        observation._MetadataAuthorization(value)
    assert str(exc.value)=="RC6_CP311_PUBLIC_OBSERVATION_AUTH_METADATA_TOKEN"


@pytest.mark.parametrize("status,index",[(403,0),(429,1),(302,0),(403,4),(302,5)])
def test_authenticated_metadata_denial_or_redirect_no_fallback(tmp_path,monkeypatch,status,index):
    observation=_metadata_auth_fixture(monkeypatch)
    parent=tmp_path/"private";parent.mkdir(mode=0o700)
    fake=AuthenticatedFakeOpener(denied_at=index,denied_status=status)
    with pytest.raises(observation.ObservationHold) as exc:
        observation.observe_public_cp311_asset(private_parent=parent,opener=fake,
                    _metadata_authorization=observation._MetadataAuthorization(AUTH_FIXTURE))
    stage={0:"RELEASE_BEFORE",1:"ASSET_BEFORE",4:"RELEASE_AFTER",5:"ASSET_AFTER"}[index]
    assert exc.value.http_diagnostic=={"stage":stage,"status":status,"condition":"HTTP_ERROR"}
    assert len(fake.calls)==index+1 and AUTH_FIXTURE not in str(exc.value)
    assert not list(parent.iterdir())


def test_authenticated_metadata_release_pin_required_before_asset_get(tmp_path,monkeypatch):
    observation=_metadata_auth_fixture(monkeypatch)
    parent=tmp_path/"private";parent.mkdir(mode=0o700)
    fake=AuthenticatedFakeOpener()
    fake.release["assets"][0].update(id=502,url=ASSET_URL.replace("/501","/502"))
    with pytest.raises(observation.ObservationHold,match="ARCHIVE_PRIOR_PIN"):
        observation.observe_public_cp311_asset(private_parent=parent,opener=fake,
                    _metadata_authorization=observation._MetadataAuthorization(AUTH_FIXTURE))
    assert fake.calls==[RELEASE_URL] and not list(parent.iterdir())


def test_authenticated_metadata_cli_scrubs_env_before_gate_and_synthetic_denied(tmp_path,monkeypatch):
    import os
    observation=_metadata_auth_fixture(monkeypatch)
    token_env="RC6_PUBLIC_METADATA_TOKEN"
    monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    monkeypatch.setenv(token_env,AUTH_FIXTURE)
    monkeypatch.setattr(observation,"_require_system_python",lambda:None)
    def context(env):
        assert token_env not in env and token_env not in os.environ
        return {"source_sha":"a"*40,"run_id":7,"run_attempt":1}
    monkeypatch.setattr(observation.measurement,"context",context)
    monkeypatch.setattr(observation.measurement,"gate_host",lambda work,coords:None)
    monkeypatch.setattr(observation.runner_capability,"observe",lambda:{"release_authority":False})
    out=tmp_path/"synthetic-denied.json";fake=AuthenticatedFakeOpener()
    assert observation.main(["--output",str(out),"--authenticated-metadata"],opener=fake)==2
    assert fake.calls==[] and token_env not in os.environ
    synthetic=json.loads(out.read_bytes())
    assert synthetic["protected_main_context_gate_passed"] is synthetic["hosted_identity_verified"] is False
    assert AUTH_FIXTURE not in out.read_text()
    monkeypatch.setenv(token_env,AUTH_FIXTURE)
    def checked(work,coords):
        assert token_env not in os.environ
    monkeypatch.setattr(observation.measurement,"gate_host",checked)
    # Test-only patched opener builder; actual CLI gate path, no network.
    fake=AuthenticatedFakeOpener(denied_at=0)
    monkeypatch.setattr(observation,"_public_opener",lambda:fake)
    out=tmp_path/"hosted-denied.json"
    assert observation.main(["--output",str(out),"--authenticated-metadata"])==2
    result=json.loads(out.read_bytes())
    assert fake.calls==[RELEASE_URL] and token_env not in os.environ
    assert result["http_diagnostic"]=={"stage":"RELEASE_BEFORE","status":403,"condition":"HTTP_ERROR"}
    assert result["metadata_transport_requested"]=="AUTHENTICATED_EXACT_METADATA_GET_ONLY"
    assert result["protected_main_context_gate_passed"] is True
    assert result["hosted_identity_verified"] is result["actual_github_observed"] is False
    assert result["asset_bytes_verified"] is False and AUTH_FIXTURE not in out.read_text()


def test_authenticated_metadata_ungated_real_library_refuses_before_transport(tmp_path,monkeypatch):
    observation=_metadata_auth_fixture(monkeypatch)
    private=tmp_path/"private";private.mkdir(mode=0o700)
    monkeypatch.setattr(observation,"_public_opener",lambda:pytest.fail("ungated network"))
    with pytest.raises(observation.ObservationHold,match="AUTH_METADATA_CONTEXT"):
        observation.observe_public_cp311_asset(private_parent=private,
                    _metadata_authorization=observation._MetadataAuthorization(AUTH_FIXTURE))
    assert not list(private.iterdir())


def test_authenticated_metadata_unexpected_transport_error_is_sanitized(tmp_path,monkeypatch):
    observation=_metadata_auth_fixture(monkeypatch)
    private=tmp_path/"private";private.mkdir(mode=0o700)
    class Failure:
        def open(self,request,*,timeout):
            raise RuntimeError("unexpected private fixture "+AUTH_FIXTURE)
    with pytest.raises(observation.ObservationHold) as exc:
        observation.observe_public_cp311_asset(private_parent=private,opener=Failure(),
                    _metadata_authorization=observation._MetadataAuthorization(AUTH_FIXTURE))
    assert str(exc.value)=="RC6_CP311_PUBLIC_OBSERVATION_UNAVAILABLE"
    assert not list(private.iterdir())


def test_authenticated_metadata_cli_real_transport_separate_from_public_download(tmp_path,monkeypatch):
    import os
    observation=_metadata_auth_fixture(monkeypatch)
    monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    monkeypatch.setenv("RC6_PUBLIC_METADATA_TOKEN",AUTH_FIXTURE)
    monkeypatch.setattr(observation,"_require_system_python",lambda:None)
    def context(env):
        assert "RC6_PUBLIC_METADATA_TOKEN" not in env and "RC6_PUBLIC_METADATA_TOKEN" not in os.environ
        return {"source_sha":"a"*40,"run_id":7,"run_attempt":1}
    monkeypatch.setattr(observation.measurement,"context",context)
    monkeypatch.setattr(observation.measurement,"gate_host",lambda work,coords:None)
    monkeypatch.setattr(observation.runner_capability,"observe",lambda:{"release_authority":False})
    public,metadata_get=FakeOpener(),AuthenticatedFakeOpener()
    clients=iter((public,metadata_get))
    monkeypatch.setattr(observation,"_public_opener",lambda:next(clients))
    out=tmp_path/"test-observation.json"
    # Tests replace the real transport builder; all bytes are fixture-only.
    assert observation.main(["--output",str(out),"--authenticated-metadata"])==0
    assert public.calls==[metadata.DOWNLOAD_URL,CDN]
    assert metadata_get.calls==metadata_get.authenticated==[RELEASE_URL,ASSET_URL,RELEASE_URL,ASSET_URL]
    assert next(clients,None) is None and "RC6_PUBLIC_METADATA_TOKEN" not in os.environ
    result=json.loads(out.read_bytes())
    assert result["metadata_transport"]=="AUTHENTICATED_EXACT_METADATA_GET_ONLY"
    assert result["release_authority"] is result["automatic_go"] is False and AUTH_FIXTURE not in out.read_text()


def test_authenticated_metadata_default_cli_discards_explicit_env_without_using_it(tmp_path,monkeypatch):
    import os
    observation=_metadata_auth_fixture(monkeypatch)
    monkeypatch.setenv("RUNNER_TEMP",str(tmp_path))
    monkeypatch.setenv("RC6_PUBLIC_METADATA_TOKEN",AUTH_FIXTURE)
    monkeypatch.setattr(observation,"_require_system_python",lambda:None)
    def context(env):
        assert "RC6_PUBLIC_METADATA_TOKEN" not in env and "RC6_PUBLIC_METADATA_TOKEN" not in os.environ
        return {"source_sha":"a"*40,"run_id":7,"run_attempt":1}
    monkeypatch.setattr(observation.measurement,"context",context)
    monkeypatch.setattr(observation.measurement,"gate_host",lambda work,coords:None)
    fake=FakeOpener()
    out=tmp_path/"default.json"
    assert observation.main(["--output",str(out)],opener=fake)==2
    assert fake.calls==[RELEASE_URL,ASSET_URL,metadata.DOWNLOAD_URL,CDN,RELEASE_URL,ASSET_URL]
    result=json.loads(out.read_bytes())
    assert "metadata_transport" not in result and "metadata_transport_requested" not in result
    assert AUTH_FIXTURE not in out.read_text()

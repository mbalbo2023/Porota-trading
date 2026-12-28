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

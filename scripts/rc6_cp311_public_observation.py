"""Public GET-only CP311 release asset observation; no extraction or execution.

The protected-main CLI is the hosted observation wrapper. Raw download bytes
stay in disposable private scratch. Public metadata plus matching bytes do not
authenticate the manifest/tag independently or qualify any runtime.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from scripts import rc6_cp311_release_asset_metadata as metadata
from scripts import rc6_cp311_archive_observation as archive_observation
from scripts import rc6_cp311_archive_inventory as archive_inventory
from scripts import rc6_hosted_toolchain_measurement as measurement
from scripts import rc6_runner_apparmor_observation as runner_capability

SCHEMA = "rc6.cp311-public-asset-observation.v1"
RELEASE_URL = f"{metadata.API}/tags/{metadata.TAG}"
CHUNK = 1024 * 1024
WALL_SECONDS = 240
HTTP_TIMEOUT = 45
USER_AGENT = "rc6-cp311-public-asset-observation"
METADATA_TOKEN_ENV = "RC6_PUBLIC_METADATA_TOKEN"
AUTH_METADATA_TRANSPORT = "AUTHENTICATED_EXACT_METADATA_GET_ONLY"
# Prior protected-main byte-match observation: run 52234244812, artifact
# 18025356834, exact release + asset identity. This is a byte pin, not
# upstream provenance, layout approval or release authority.
ARCHIVE_OBSERVATION_PIN = (423814510, *metadata.OBSERVED_PARAMETERIZED_LABEL[:3])
CDN_PATHS = {
    "release-assets.githubusercontent.com": "github-production-release-asset",
    "objects.githubusercontent.com": "github-production-release-asset-2e65be",
}
REASONS = {"CONTEXT", "PRIVATE_SCRATCH", "DEADLINE", "HTTP_IDENTITY", "METADATA_BOUND",
           "METADATA_IDENTITY", "METADATA_RECHECK", "REDIRECT", "DOWNLOAD_BOUND", "DOWNLOAD_DIGEST",
           "PRIVATE_FILE", "ARCHIVE_PRIOR_PIN", "ARCHIVE_LAYOUT_SCOPE", "UNAVAILABLE", "AUTH_METADATA_TOKEN",
           "AUTH_METADATA_CONTEXT", "AUTH_METADATA_SCOPE"}


HTTP_STAGES = frozenset(("RELEASE_BEFORE", "ASSET_BEFORE", "DOWNLOAD_ORIGIN", "DOWNLOAD_CDN",
                         "RELEASE_AFTER", "ASSET_AFTER"))
_DUPLICATE = {"Content-Encoding": "CONTENT_ENCODING_DUPLICATE",
              "Content-Length": "CONTENT_LENGTH_DUPLICATE", "Location": "LOCATION_DUPLICATE"}
HTTP_CONDITIONS = frozenset(("HTTP_ERROR", "HTTP_ERROR_URL_MISMATCH", "STATUS_MISMATCH",
                            "URL_MISMATCH", "CONTENT_ENCODING_MISMATCH",
                            "REDIRECT_STATUS_MISMATCH", "REDIRECT_URL_MISMATCH",
                            "REDIRECT_LOCATION_UNAPPROVED", *_DUPLICATE.values()))


class ObservationHold(ValueError):
    """Fixed categories and bounded numeric status only; no remote text."""
    def __init__(self, reason, *, stage=None, status=None, condition=None):
        self.reason = reason if reason in REASONS else "UNAVAILABLE"
        self.http_diagnostic = None
        if (type(stage) is str and stage in HTTP_STAGES and type(condition) is str
                and condition in HTTP_CONDITIONS):
            self.http_diagnostic = {"stage": stage, "condition": condition,
                                    "status": status if type(status) is int and 100 <= status <= 599 else None}
        super().__init__("RC6_CP311_PUBLIC_OBSERVATION_" + self.reason)


def require(ok, reason):
    if not ok:
        raise ObservationHold(reason)


def _http_require(ok, reason, stage, status, condition):
    if not ok:
        raise ObservationHold(reason, stage=stage, status=status, condition=condition) from None


def _http_error(exc, url, stage, reason):
    # urllib reports ordinary non-200 HTTP responses as HTTPError. Keep the
    # actual bounded status and whether origin identity matched, never the URL
    # or exception text (which can include a signed CDN query).
    return ObservationHold(reason, stage=stage, status=exc.code,
                           condition="HTTP_ERROR" if exc.geturl() == url else "HTTP_ERROR_URL_MISMATCH")


def allowed_release_redirect(url):
    if type(url) is not str or not 0 < len(url) <= 8192 or not url.isascii() or any(
            ord(ch) <= 32 or ord(ch) >= 127 for ch in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        prefix = CDN_PATHS.get(parsed.netloc)
        return (parsed.scheme == "https" and prefix is not None and not parsed.fragment
                and re.fullmatch(rf"/{prefix}/[1-9][0-9]{{0,19}}/[A-Za-z0-9-]{{1,128}}", parsed.path)
                is not None)
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _public_opener():
    # Never inherit a proxy, Authorization header, credential handler or
    # redirect policy. This fixed public origin requires no GitHub token.
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                      urllib.request.HTTPSHandler(context=tls))


@contextmanager
def _deadline():
    # Synchronous main-thread CLI only. Bound slow-drip reads across every GET
    # and local stream hash, not only individual socket timeouts.
    require(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "DEADLINE")

    def expired(signum, frame):
        raise ObservationHold("DEADLINE")

    prior = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, WALL_SECONDS)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prior)


def _request(url, *, api=False):
    headers = {"User-Agent": USER_AGENT, "Accept": ("application/vnd.github+json" if api
                                                   else "application/octet-stream"),
               "Accept-Encoding": "identity"}
    if api:
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    return urllib.request.Request(url, headers=headers, method="GET")


class _MetadataAuthorization:
    """Ephemeral CLI-only metadata grant; never an opener-wide header.

    The only production construction site is after the protected-main
    hosted context gate. No token content, length or response error text is
    returned; Python string lifetime is not a secure memory-erasure claim.
    """
    __slots__ = ("_token", "_hosted_coordinates")

    def __init__(self, token, *, _hosted_coordinates=None):
        require(type(token) is str and re.fullmatch(r"[A-Za-z0-9._-]{1,4096}", token) is not None,
                "AUTH_METADATA_TOKEN")
        self._token = token
        self._hosted_coordinates = None if _hosted_coordinates is None else dict(_hosted_coordinates)

    def _clear(self):
        self._token = None
        self._hosted_coordinates = None

    def request(self, url, *, stage):
        expected = (RELEASE_URL if stage in ("RELEASE_BEFORE", "RELEASE_AFTER") else
                    f"{metadata.API}/assets/{ARCHIVE_OBSERVATION_PIN[1]}"
                    if stage in ("ASSET_BEFORE", "ASSET_AFTER") else None)
        require(type(url) is str and expected is not None and url == expected,
                "AUTH_METADATA_SCOPE")
        require(self._token is not None, "AUTH_METADATA_TOKEN")
        request = _request(url, api=True)
        # Even beyond the existing _NoRedirect handler, urllib must never
        # carry this credential on a redirected Request.
        request.add_unredirected_header("Authorization", "Bearer " + self._token)
        return request


def _header(response, name, *, stage, status):
    values = response.headers
    if hasattr(values, "get_all"):
        all_values = values.get_all(name, [])
        _http_require(len(all_values) <= 1, "HTTP_IDENTITY", stage, status, _DUPLICATE[name])
        return all_values[0] if all_values else None
    return values.get(name)


def _identity(response, url, *, stage):
    status = response.status
    _http_require(type(status) is int and status == 200, "HTTP_IDENTITY", stage, status, "STATUS_MISMATCH")
    _http_require(response.geturl() == url, "HTTP_IDENTITY", stage, status, "URL_MISMATCH")
    _http_require(_header(response, "Content-Encoding", stage=stage, status=status) in (None, "identity"),
                  "HTTP_IDENTITY", stage, status, "CONTENT_ENCODING_MISMATCH")


def _get_json(opener, url, *, stage, authorization=None):
    try:
        request = (_request(url, api=True) if authorization is None else
                   authorization.request(url, stage=stage))
        with opener.open(request, timeout=HTTP_TIMEOUT) as response:
            _identity(response, url, stage=stage)
            raw = response.read(metadata.MAX_METADATA_BYTES + 1)
            require(type(raw) is bytes and 0 < len(raw) <= metadata.MAX_METADATA_BYTES, "METADATA_BOUND")
            return raw
    except urllib.error.HTTPError as exc:
        try:
            hold = _http_error(exc, url, stage, "HTTP_IDENTITY")
        finally:
            exc.close()
        raise hold from None
    except ObservationHold:
        raise
    except Exception:
        # Do not expose unexpected transport exceptions (which might retain
        # a request/header/remote payload) in authenticated mode. No fallback.
        if authorization is not None:
            raise ObservationHold("UNAVAILABLE") from None
        raise


def _select(release_raw):
    row = metadata._raw(release_raw)
    assets = row.get("assets")
    require(type(assets) is list and 0 < len(assets) <= metadata.MAX_RELEASE_ASSETS, "METADATA_IDENTITY")
    targets = [item for item in assets if type(item) is dict and item.get("name") == metadata.FILENAME]
    require(len(targets) == 1 and metadata._id(targets[0].get("id")), "METADATA_IDENTITY")
    selected_id = targets[0]["id"]
    return selected_id, metadata._release(row, selected_id)


def _stream(response, url, path, *, size, digest, stage):
    _identity(response, url, stage=stage)
    declared = _header(response, "Content-Length", stage=stage, status=response.status)
    require(declared is None or (type(declared) is str and declared == str(size)), "DOWNLOAD_BOUND")
    h, total = hashlib.sha256(), 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as file:
        while True:
            block = response.read(min(CHUNK, size - total + 1))
            require(type(block) is bytes, "DOWNLOAD_BOUND")
            if not block:
                break
            total += len(block)
            require(total <= size and file.write(block) == len(block), "DOWNLOAD_BOUND")
            h.update(block)
        require(total == size and "sha256:" + h.hexdigest() == digest, "DOWNLOAD_DIGEST")
        file.flush()
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size == size and info.st_uid == os.getuid()
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600, "PRIVATE_FILE")
        os.fchmod(file.fileno(), 0o400)
    # Verify the actual private sealed file before any optional read-only
    # candidate inspection/disposal. Never extract, execute or return bytes.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        current = os.fstat(file.fileno())
        require(stat.S_ISREG(current.st_mode) and current.st_size == size and current.st_nlink == 1
                and current.st_uid == os.getuid() and stat.S_IMODE(current.st_mode) == 0o400
                and (info.st_dev, info.st_ino) == (current.st_dev, current.st_ino), "PRIVATE_FILE")
        check, count = hashlib.sha256(), 0
        while block := file.read(min(CHUNK, size - count + 1)):
            count += len(block)
            require(count <= size, "DOWNLOAD_BOUND")
            check.update(block)
        require(count == size and "sha256:" + check.hexdigest() == digest, "DOWNLOAD_DIGEST")
    return {"download_size": size, "download_sha256": digest}


def _download(opener, path, pin):
    url = metadata.DOWNLOAD_URL
    stage = "DOWNLOAD_ORIGIN"
    try:
        response = opener.open(_request(url), timeout=HTTP_TIMEOUT)
    except urllib.error.HTTPError as exc:
        try:
            _http_require(type(exc.code) is int and exc.code == 302, "REDIRECT", stage, exc.code,
                          "REDIRECT_STATUS_MISMATCH")
            _http_require(exc.geturl() == url, "REDIRECT", stage, exc.code, "REDIRECT_URL_MISMATCH")
            location = _header(exc, "Location", stage=stage, status=exc.code)
            _http_require(allowed_release_redirect(location), "REDIRECT", stage, exc.code,
                          "REDIRECT_LOCATION_UNAPPROVED")
        finally:
            exc.close()
        # Exactly one new token-free request to reviewed release CDN; every
        # further redirect is HOLD. Never print the signed query.
        url = location
        stage = "DOWNLOAD_CDN"
        try:
            response = opener.open(_request(url), timeout=HTTP_TIMEOUT)
        except urllib.error.HTTPError as redirect:
            try:
                hold = _http_error(redirect, url, stage, "REDIRECT")
            finally:
                redirect.close()
            raise hold from None
    with response:
        return _stream(response, url, path, size=pin["size"], digest=pin["digest"], stage=stage)


def observe_public_cp311_asset(*, private_parent, opener=None, inspect_archive=False, archive_layout_v2=False,
                               _metadata_authorization=None):
    """Read public HTTPS metadata and one exact asset; never qualifies CP311.

    Real transport is used only when no opener is supplied. An injected
    transport is explicitly synthetic and cannot mark actual GitHub/bytes.
    The private metadata authorization is constructed by the gated CLI;
    it is never used for bytes/CDN or an arbitrary asset selected by metadata.
    """
    synthetic = opener is not None
    try:
        require(type(archive_layout_v2) is bool and (not archive_layout_v2 or inspect_archive), "ARCHIVE_LAYOUT_SCOPE")
        parent = Path(private_parent).absolute()
        info = parent.lstat()
        require(parent.resolve(strict=True) == parent and stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "PRIVATE_SCRATCH")
        require(_metadata_authorization is None or type(_metadata_authorization) is _MetadataAuthorization,
                "AUTH_METADATA_SCOPE")
        authenticated = _metadata_authorization is not None
        if authenticated and not synthetic:
            # No accidentally ungated real library path. The CLI constructs
            # this private binding only after checking the hosted checkout.
            require(_metadata_authorization._hosted_coordinates is not None, "AUTH_METADATA_CONTEXT")
            try:
                require(measurement.context(os.environ) == _metadata_authorization._hosted_coordinates,
                        "AUTH_METADATA_CONTEXT")
            except (ValueError, OSError, TypeError, KeyError):
                raise ObservationHold("AUTH_METADATA_CONTEXT") from None
        client = opener if synthetic else _public_opener()
        # A separate real metadata opener and per-request unredirected
        # authorization. The public download opener never receives this grant.
        metadata_client = (_public_opener() if authenticated and not synthetic else client)
        auth = {"authorization": _metadata_authorization} if authenticated else {}
        with _deadline(), tempfile.TemporaryDirectory(prefix="rc6-cp311-download-", dir=parent) as directory:
            release_before = _get_json(metadata_client, RELEASE_URL, stage="RELEASE_BEFORE", **auth)
            asset_id, before = _select(release_before)
            if authenticated:
                require((before["release_id"], asset_id, before["target"]["size"], before["target"]["digest"])
                        == ARCHIVE_OBSERVATION_PIN, "ARCHIVE_PRIOR_PIN")
            asset_url = f"{metadata.API}/assets/{asset_id}"
            asset_before = _get_json(metadata_client, asset_url, stage="ASSET_BEFORE", **auth)
            pin = metadata._asset(metadata._raw(asset_before), asset_id)
            require(before["target"] == pin, "METADATA_IDENTITY")
            if inspect_archive or authenticated:
                require((before["release_id"], asset_id, pin["size"], pin["digest"])
                        == ARCHIVE_OBSERVATION_PIN, "ARCHIVE_PRIOR_PIN")
            path = Path(directory) / (metadata.FILENAME if inspect_archive else "asset.tar.gz")
            downloaded = _download(client, path, pin)
            release_after = _get_json(metadata_client, RELEASE_URL, stage="RELEASE_AFTER", **auth)
            asset_after = _get_json(metadata_client, asset_url, stage="ASSET_AFTER", **auth)
            try:
                matched = metadata.validate_cp311_release_asset_metadata(
                    release_before=release_before, asset_before=asset_before,
                    release_after=release_after, asset_after=asset_after, requested_asset_id=asset_id)
            except metadata.AssetMetadataHold:
                raise ObservationHold("METADATA_RECHECK") from None
            extra = {"metadata_transport": AUTH_METADATA_TRANSPORT} if authenticated else {}
            if inspect_archive:
                # Inside the exact disposable private stage, only after both
                # metadata observations and sealed byte match.
                extra["archive_observation"] = archive_observation.observe_candidate_archive(
                    asset_path=path, expected_asset_sha256=ARCHIVE_OBSERVATION_PIN[3][7:],
                    expected_asset_size=ARCHIVE_OBSERVATION_PIN[2],
                    **({"candidate_layout_schema": archive_inventory.LAYOUT_SCHEMA_V2} if archive_layout_v2 else {}))
        return {**matched, **downloaded, **extra, "schema": SCHEMA,
                "status": ("SYNTHETIC_CP311_PUBLIC_BYTE_MATCH_ONLY" if synthetic
                           else "PUBLIC_CP311_ASSET_BYTE_MATCH_ONLY"),
                "local_byte_match": True, "actual_github_observed": not synthetic,
                "asset_bytes_verified": not synthetic, "hosted_identity_verified": False}
    except (metadata.AssetMetadataHold, metadata.rest.PostrunEvidenceRed):
        raise ObservationHold("METADATA_IDENTITY") from None
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError,
            http.client.HTTPException, urllib.error.URLError) as exc:
        if isinstance(exc, ObservationHold):
            raise
        raise ObservationHold("UNAVAILABLE") from None
    except Exception:
        if _metadata_authorization is not None:
            raise ObservationHold("UNAVAILABLE") from None
        raise


def _require_system_python():
    require(sys.version_info[:2] == (3, 12)
            and Path(sys.executable).resolve(strict=True) == Path("/usr/bin/python3.12").resolve(strict=True),
            "CONTEXT")


def main(argv=None, *, env=os.environ, opener=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--inspect-archive", action="store_true",
                        help="Read-only candidate layout/inventory/ELF of prior exact observed asset")
    parser.add_argument("--archive-layout-v2", action="store_true",
                        help="Explicit read-only V2 candidate layout; requires --inspect-archive")
    parser.add_argument("--authenticated-metadata", action="store_true",
                        help="Use the protected Actions token only for exact prior asset metadata GETs")
    args = parser.parse_args(argv)
    # Remove the one step-scoped credential before ANY host/context subprocess,
    # even when the explicit option is absent or the output/gates later reject.
    # Never consult ambient GH_TOKEN/GITHUB_TOKEN or subprocess environment.
    try:
        token = env.pop(METADATA_TOKEN_ENV, None)
        if env is not os.environ:
            os.environ.pop(METADATA_TOKEN_ENV, None)
        if not args.authenticated_metadata:
            token = None
    except (AttributeError, TypeError, OSError):
        return 2
    # Reserve the exact new output before any network work. Never overwrite
    # an earlier result or place even sanitized output outside runner temp.
    try:
        runner_temp = Path(env["RUNNER_TEMP"]).absolute()
        output = args.output.absolute()
        require(runner_temp.resolve(strict=True) == runner_temp and runner_temp.is_dir()
                and output.parent == runner_temp, "PRIVATE_FILE")
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except (OSError, ValueError, TypeError, KeyError):
        return 2
    coords = {}
    capability = None
    grant = None
    context_gate_passed = False
    try:
        require(not args.archive_layout_v2 or args.inspect_archive, "ARCHIVE_LAYOUT_SCOPE")
        if args.authenticated_metadata:
            # Actual CLI environment only; injected transport cannot use an
            # ambient credential or claim an authenticated hosted observation.
            require(opener is None and env is os.environ, "AUTH_METADATA_CONTEXT")
        _require_system_python()
        coords = measurement.context(env)
        with tempfile.TemporaryDirectory(prefix="rc6-cp311-observe-", dir=runner_temp) as directory:
            work = Path(directory)
            measurement.gate_host(work, coords)
            # Latch only after the local context AND host/checkout gates.
            # A later HTTP denial is not a failed gate; an injected transport
            # never represents a real hosted gate even on a matching fixture.
            context_gate_passed = opener is None
            # Same hosted read-only observation job: collect fixed capability
            # fields even if the independent public asset request is rejected.
            # No profile, kernel, or runner setting is modified.
            if opener is None:
                capability = runner_capability.observe()
            if args.authenticated_metadata:
                grant = _MetadataAuthorization(token, _hosted_coordinates=coords)
                token = None
            result = observe_public_cp311_asset(private_parent=work, opener=opener,
                                                 **({"inspect_archive": True} if args.inspect_archive else {}),
                                                 **({"archive_layout_v2": True} if args.archive_layout_v2 else {}),
                                                 **({"_metadata_authorization": grant} if grant is not None else {}))
        result["protected_main_context_gate_passed"] = context_gate_passed
        # Local environment/checkout gates are not independent REST identity.
        result["hosted_identity_verified"] = False
        code = 0 if (result["actual_github_observed"] is True and
                     (not args.inspect_archive or result["archive_observation"]["status"] ==
                      archive_observation.SUCCESS)) else 2
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ObservationHold) else "RC6_CP311_PUBLIC_OBSERVATION_CONTEXT"
        result = {"schema": SCHEMA, "status": "BLOQUEADO", "reason": reason,
                  "trusted_provenance": "NO_VERIFICADO", "actual_github_observed": False,
                  "manifest_source_authenticated": False, "tag_ref_authenticated": False,
                  "inventory_complete_authenticated": False, "asset_bytes_verified": False,
                  "runtime_verified": False, "hosted_identity_verified": False,
                  "protected_main_context_gate_passed": context_gate_passed,
                  "physical_custody_certified": False, "release_authority": False, "automatic_go": False}
        if isinstance(exc, ObservationHold) and exc.http_diagnostic is not None:
            result["http_diagnostic"] = exc.http_diagnostic
        code = 2
    finally:
        token = None
        if grant is not None:
            grant._clear()
    if args.authenticated_metadata:
        result["metadata_transport_requested"] = AUTH_METADATA_TRANSPORT
    if capability is not None:
        result["runner_namespace_observation"] = capability
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump({**result, **coords}, file, sort_keys=True, separators=(",", ":"), allow_nan=False)
            file.write("\n")
    except (OSError, ValueError, TypeError):
        return 2
    return code


if __name__ == "__main__":
    raise SystemExit(main())

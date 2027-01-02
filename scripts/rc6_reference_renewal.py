"""Bounded public reference capture. Never publishes trading authority.

Invoked by the existing rootless IOL health timer, one claim/request per
invocation during the preopen reference window. Raw evidence is staged outside
the operative reference maps; review and release remain separate.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.message import Message
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.error import HTTPError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

from ak_byma_calendar import ANIOS_AUDITADOS, FUENTE_OFICIAL, es_dia_habil_operativo
from rc6_cafci_fci_reference import MAX_COMPRESSED_BYTES, SOURCE_URL, parse_cafci_daily_reference
from scripts.rc6_byma_morning_watch import (
    DECISION_BOUNDARY_IGNORED_TAGS, _decision_body, _stable_page_signature, _visible_text,
)

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
A3_INDEX = "https://a3mercados.com.ar/info-de-mercado"
SCHEMA = "porota.reference-renewal.v1"
SOURCES = {
    "BYMA_CALENDAR": (FUENTE_OFICIAL, "byma-calendar.html", 2_000_000),
    "A3_INDEX": (A3_INDEX, "a3-index.html", 2_000_000),
    "A3_CALENDAR": (None, "a3-calendar.pdf", 4_000_000),
    "CAFCI": (SOURCE_URL, "cafci.xlsx", MAX_COMPRESSED_BYTES),
}
STATUS = frozenset({
    "NOT_DUE", "CLAIMED", "UNAVAILABLE", "SOURCE_INCOMPLETE", "SOURCE_STALE",
    "STAGED_REVIEW_REQUIRED", "SOURCE_INCOMPLETE_STAGED", "UNCHANGED",
})
HEX = re.compile(r"[a-f0-9]{64}")


class ReferenceBlocked(Exception):
    """A local custody or source evidence failure, never an entry decision."""


@dataclass(frozen=True)
class Response:
    status: int
    url: str
    headers: object
    body: bytes


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _local(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ReferenceBlocked("CLOCK_UNVERIFIED")
    return now.astimezone(TZ)


def in_window(now):
    local = _local(now)
    return (local.weekday() < 5 and time(9, 30) <= local.time() < time(10, 30)
            and (local.year not in ANIOS_AUDITADOS or es_dia_habil_operativo(local.date())))


def _prior_session(day):
    # Never infer that an unaudited year or unexplained date gap was a holiday.
    if not es_dia_habil_operativo(day):
        return None
    for offset in range(1, 11):
        prior = day - timedelta(days=offset)
        if prior.year not in ANIOS_AUDITADOS:
            return None
        if es_dia_habil_operativo(prior):
            return prior
    return None


def _pdf_url(value, year):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parts = urlsplit(urljoin(A3_INDEX, value))
        if (parts.scheme != "https" or parts.netloc != "a3mercados.com.ar"
                or parts.query or parts.fragment):
            return None
        path = unquote(parts.path)
        name = Path(path).name.lower()
        if (not path.startswith("/wp-content/uploads/") or any(x in path.split("/") for x in (".", ".."))
                or not name.endswith(".pdf") or str(year) not in name
                or "calendario" not in name or not ("futuro" in name and "opcion" in name)):
            return None
        return parts.geturl()
    except (ValueError, UnicodeError):
        return None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value)


def _a3_link(body, year):
    parser = _Links()
    parser.feed(body.decode("utf-8"))
    links = sorted({link for value in parser.links if (link := _pdf_url(value, year))})
    return links[0] if len(links) == 1 else None


def _custody(root):
    root = Path(root)
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ReferenceBlocked("REFERENCE_ROOT_UNVERIFIED")
    stage = root / "reference_renewal"
    try:
        stage.mkdir(mode=0o700)
    except FileExistsError:
        pass
    info = stage.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ReferenceBlocked("REFERENCE_STAGE_UNSAFE")
    return stage


def _read(path, cap):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077 or not 0 < info.st_size <= cap):
            raise ReferenceBlocked("REFERENCE_FILE_UNSAFE")
        data = stream.read(cap + 1)
        if len(data) != info.st_size or len(data) > cap:
            raise ReferenceBlocked("REFERENCE_FILE_CHANGED")
        return data


def _atomic(path, payload):
    # fsync the claim before making any network request. A killed child leaves
    # CLAIMED (not retryable) for the same source and eligible window.
    try:
        previous = path.lstat()
    except FileNotFoundError:
        previous = None
    if previous is not None and (not stat.S_ISREG(previous.st_mode)
            or previous.st_nlink != 1 or previous.st_uid != os.geteuid() or previous.st_mode & 0o077):
        raise ReferenceBlocked("REFERENCE_FILE_UNSAFE")
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _state(stage):
    try:
        state = json.loads(_read(stage / "state.json", 65_536))
    except FileNotFoundError:
        return {"schema": SCHEMA, "sources": {}}
    if (not isinstance(state, dict) or set(state) != {"schema", "sources"}
            or state["schema"] != SCHEMA or not isinstance(state["sources"], dict)
            or not set(state["sources"]) <= set(SOURCES)):
        raise ReferenceBlocked("REFERENCE_STATE_INVALID")
    for source, row in state["sources"].items():
        if not isinstance(row, dict) or row.get("status") not in STATUS:
            raise ReferenceBlocked("REFERENCE_STATE_INVALID")
        _local(datetime.fromisoformat(row["attempted_at"]))
        if not isinstance(row.get("window"), str) or len(row["window"]) > 32:
            raise ReferenceBlocked("REFERENCE_STATE_INVALID")
        accepted = row.get("accepted")
        if accepted is not None:
            if not isinstance(accepted, dict) or not HEX.fullmatch(str(accepted.get("sha256", ""))):
                raise ReferenceBlocked("REFERENCE_STATE_INVALID")
            if source == "A3_CALENDAR":
                if _pdf_url(accepted.get("url"), accepted.get("target")) != accepted.get("url"):
                    raise ReferenceBlocked("REFERENCE_STATE_INVALID")
            elif accepted.get("url") != SOURCES[source][0]:
                raise ReferenceBlocked("REFERENCE_STATE_INVALID")
    return state


def _save(stage, state):
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > 65_536:
        raise ReferenceBlocked("REFERENCE_STATE_TOO_LARGE")
    _atomic(stage / "state.json", payload)


def _plan(now, state):
    today = now.date()
    known = today.year in ANIOS_AUDITADOS
    target = today.year + int(today.month == 12 and today.day >= 15
                              and today.year + 1 not in ANIOS_AUDITADOS)
    bootstrap = not known or target not in ANIOS_AUDITADOS
    prev = _prior_session(today)
    week = f"{today.isocalendar().year}-W{today.isocalendar().week:02d}"
    sources = state["sources"]
    a3 = sources.get("A3_INDEX", {}).get("accepted", {})
    pdf = _pdf_url(a3.get("linked_pdf"), target) if a3.get("target") == target else None
    plan = [
        ("BYMA_CALENDAR", target, FUENTE_OFICIAL),
        ("A3_INDEX", target, A3_INDEX),
        ("A3_CALENDAR", target, pdf),
        ("CAFCI", prev.isoformat() if prev else None, SOURCE_URL),
    ]
    for source, expected, url in plan:
        if expected is None or url is None:
            continue
        row = sources.get(source, {})
        accepted = row.get("accepted", {})
        daily = (source == "CAFCI" or bootstrap or row.get("status") in {
            "CLAIMED", "UNAVAILABLE", "SOURCE_STALE", "SOURCE_INCOMPLETE", "SOURCE_INCOMPLETE_STAGED"}
            or accepted.get("target") != expected)
        window = str(expected) if source == "CAFCI" else today.isoformat() if daily else week
        if row:
            attempted = _local(datetime.fromisoformat(row["attempted_at"]))
            if attempted.date() >= today:
                continue
            if row.get("window") == window and row.get("target") == expected and row.get("url") == url:
                continue
            # Changing from initial daily bootstrap to weekly cadence cannot
            # cause a second same-week request for a healthy accepted object.
            if not daily and attempted.date().isocalendar()[:2] == today.isocalendar()[:2]:
                continue
        return source, expected, url, window
    return None


def _get(url, headers, limit):
    # No credentials, proxy, cookies, redirects, or SDK. Only a literal
    # official URL (or validated same-origin official calendar PDF) gets here.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    req = Request(url, headers={"User-Agent": "POROTA-RC6-public-reference/1", **headers}, method="GET")
    try:
        with opener.open(req, timeout=4) as response:
            return Response(response.status, response.geturl(), response.headers, response.read(limit + 1))
    except HTTPError as exc:
        if exc.code == 304:
            return Response(304, exc.geturl(), exc.headers, b"")
        raise


def _header(headers, name):
    value = headers.get(name)
    return value if isinstance(value, str) and 0 < len(value) <= 1024 and "\r" not in value and "\n" not in value else None


def _evidence(source, target, url, body, headers, captured):
    digest = sha256(body).hexdigest()
    accepted = {"url": url, "target": target, "sha256": digest,
                "captured_at": captured.isoformat(), "etag": _header(headers, "ETag"),
                "last_modified": _header(headers, "Last-Modified")}
    status = "STAGED_REVIEW_REQUIRED"
    if source == "BYMA_CALENDAR":
        accepted["semantic_sha256"] = _stable_page_signature(body)["sha256"]
        # The raw page can mention an unrelated year in navigation, comments,
        # analytics, attributes or hidden templates. Only a full year token
        # inside the actual visible decision area is a reference-stage signal.
        # This still requires human review; it never grants calendar authority.
        visible = _visible_text(_decision_body(body),
                                ignored_tags=DECISION_BOUNDARY_IGNORED_TAGS)
        if not re.search(r"(?<!\w)" + re.escape(str(target)) + r"(?!\w)", visible):
            status = "SOURCE_INCOMPLETE_STAGED"
    elif source == "A3_INDEX":
        accepted["linked_pdf"] = _a3_link(body, target)
        if not accepted["linked_pdf"]:
            status = "SOURCE_INCOMPLETE_STAGED"
    elif source == "A3_CALENDAR":
        if not body.startswith(b"%PDF-") or b"%%EOF" not in body[-1024:]:
            raise ValueError("A3_PDF_INCOMPLETE")
    elif source == "CAFCI":
        disposition = _header(headers, "Content-Disposition")
        if not disposition or not accepted["last_modified"]:
            raise ValueError("CAFCI_HTTP_ATTESTATION_MISSING")
        message = Message()
        message["Content-Disposition"] = disposition
        filename = message.get_filename()
        modified = parsedate_to_datetime(accepted["last_modified"])
        report = parse_cafci_daily_reference(
            body, captured_at=captured, http_last_modified_at=modified,
            expected_sha256=digest, source_filename=filename, source_url=url,
        )
        if report.report_date.isoformat() != target:
            return "SOURCE_STALE", None
        accepted["filename"] = filename
        accepted["report_date"] = report.report_date.isoformat()
    return status, accepted


def _receipt(status, source=None, target=None, digest=None):
    return {"schema": SCHEMA, "status": status, "source": source, "target": target,
            "sha256": digest, "reference_only": True, "entry_authority": False, "real_orders_sent": 0}


def renew_once(root, now, *, fetch=_get):
    if not in_window(now):
        return _receipt("NOT_DUE")
    local = _local(now)
    stage = _custody(root)
    state = _state(stage)
    plan = _plan(local, state)
    if plan is None:
        return _receipt("NOT_DUE")
    source, target, url, window = plan
    previous = state["sources"].get(source, {}).get("accepted")
    row = state["sources"][source] = {"attempted_at": local.isoformat(), "window": window,
                                     "target": target, "url": url, "status": "CLAIMED"}
    if previous is not None:
        row["accepted"] = previous
    _save(stage, state)
    _, filename, cap = SOURCES[source]
    path = stage / filename
    headers = {}
    if previous and previous.get("url") == url:
        for field, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
            value = previous.get(field)
            if isinstance(value, str) and 0 < len(value) <= 1024 and "\r" not in value and "\n" not in value:
                headers[header] = value
    status = "UNAVAILABLE"
    digest = None
    try:
        response = fetch(url, headers, cap)
        if response.url != url or not isinstance(response.body, bytes):
            raise ValueError("REFERENCE_URL_UNVERIFIED")
        if response.status == 304:
            if not previous or not headers:
                raise ValueError("REFERENCE_304_WITHOUT_PRIOR")
            body = _read(path, cap)
            digest = sha256(body).hexdigest()
            if digest != previous["sha256"]:
                raise ValueError("REFERENCE_304_PRIOR_HASH_MISMATCH")
            # Re-evaluate target-year/date even when the server says unchanged.
            prior_headers = {"ETag": previous.get("etag"), "Last-Modified": previous.get("last_modified")}
            if previous.get("filename"):
                prior_headers["Content-Disposition"] = f'attachment; filename="{previous["filename"]}"'
            status, accepted = _evidence(source, target, url, body, prior_headers, now)
        elif response.status == 200 and 0 < len(response.body) <= cap:
            body = response.body
            status, accepted = _evidence(source, target, url, body, response.headers, now)
        else:
            raise ValueError("REFERENCE_HTTP_UNAVAILABLE")
        if accepted is not None:
            digest = accepted["sha256"]
            same = previous is not None and previous["sha256"] == digest
            if same:
                # No file rewrite on unchanged content, but prove custody.
                if sha256(_read(path, cap)).hexdigest() != digest:
                    raise ReferenceBlocked("REFERENCE_PRIOR_HASH_MISMATCH")
                accepted["captured_at"] = previous["captured_at"]
                if status == "STAGED_REVIEW_REQUIRED":
                    status = "UNCHANGED"
            else:
                _atomic(path, body)
            row["accepted"] = accepted
    except (OSError, ValueError, ReferenceBlocked, TypeError, KeyError, RecursionError):
        status = "SOURCE_INCOMPLETE"
        digest = None
    row["status"] = status
    _save(stage, state)
    return _receipt(status, source, target, digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--at", required=True)
    args = parser.parse_args()
    try:
        result = renew_once(args.root, datetime.fromisoformat(args.at))
    except (OSError, ValueError, ReferenceBlocked, KeyError, TypeError, RecursionError):
        result = _receipt("UNAVAILABLE")
    print("RC6_REFERENCE_RENEWAL=" + json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

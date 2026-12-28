#!/usr/bin/env python3
"""Navigate the installed dashboard in Chromium through a private Actions tunnel."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import socket
from socketserver import UnixStreamServer
import stat
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from uuid import UUID, uuid4


SOURCE = Path(__file__).resolve().parents[1]
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))

from rc6_trader_dashboard import SCHEMA as PROJECTION_SCHEMA
from rc6_trader_dashboard.navigation import CANONICAL_PATHS, DESTINATIONS, UNFILTERED_DESKS, view_path
from bs_instrument_contracts import FAMILIES
from scripts.porota_actions_host import (DASHBOARD_RECEIPT_ERRORS, DASHBOARD_RECEIPT_SCHEMA,
    DASHBOARD_DETAIL_CHECKS, DASHBOARD_DETAIL_COMPARISON, DASHBOARD_EXPLAINED_SCOPE,
    DASHBOARD_RECEIPT_MAX_BYTES, _decode_receipt_object,
    connection, dashboard_detail_coverage_complete, dashboard_table_details_complete, decode_receipt, encode_dashboard_receipt,
    require, validate_runtime_receipt)


SCHEMA = DASHBOARD_RECEIPT_SCHEMA
BODY_LIMIT = 2 * 1024**2
PROXY_SECONDS = 420
PRIMARY_ROUTES = tuple(item.path for item in DESTINATIONS)
NAVIGATION_LABELS = {item.path: item.label for item in DESTINATIONS} | {
    view_path(item, tab): label for item in DESTINATIONS for tab, label in item.tabs if view_path(item, tab) != item.path}
SUBROUTES = {item.key: tuple(view_path(item, tab) for tab, _ in item.visible_tabs) for item in DESTINATIONS}
HISTORICAL_ANNUAL_PATH = "/analitica/anual"
DETAIL_CHECKS = DASHBOARD_DETAIL_CHECKS
FCI_SOURCE_FIELDS = ("source", "nav_valuation_date", "nav_value", "nav_provider_at", "nav_known_at",
                     "last_read_at", "redemption_business_days", "redemption_known_at",
                     "nav_attempt_at", "nav_attempt_stage", "nav_attempt_state", "nav_attempt_reason")
DAILY_RISK_WORKER_ROUTES = frozenset(("/sistema", "/sistema/salud", "/sistema/workers", "/en-vivo/workers"))
SEMANTIC_PATH = "/__rc6_readonly_source_evidence"
REPORT_LIMIT = 16 * 1024 * 1024
POSTFLIGHT_KIND = "bounded_postflight_case"
SAME_DOCUMENT_KIND = "bounded_postflight_document_case"
SAME_DOCUMENT_URL = "https://rc6-same-document.invalid/"
SAME_DOCUMENT_SCHEMA = "rc6.trader-same-document-browser.v1"
SAME_DOCUMENT_WIRE_SCHEMA = "rc6.trader-same-document-wire.v1"
POSTFLIGHT_CASE_LIMIT = 32 * 1024
POSTFLIGHT_CHUNK = 6
POSTFLIGHT_CASE_COUNT = 23
POSTFLIGHT_SCHEMA = "rc6.trader-bounded-postflight-transport.v1"
RELEASE_REPORTS = {
    "paper_retrospective": ("rc6_paper_retrospective_latest.json", "rc6.paper-retrospective.v1", "NATIVE_PAPER_WAL", "dataset_id"),
    "scalping": ("scalping_retrospective_latest.json", "rc6.scalping-retrospective.v1", "RETAINED_NATIVE_PAPER_SQLITE", "paper_dataset_id"),
}
SOURCE_PROBE = """import json,sys,sqlite3
from scripts.rc6_dashboard_playwright_postdeploy import fci_source_receipt
from cg_paper_workspace import database_path
if sys.argv[1] in {'paper_retrospective','scalping'}:
 from scripts.rc6_dashboard_playwright_postdeploy import read_release_report
 sys.stdout.buffer.write(read_release_report(sys.argv[1],expected_sha=sys.argv[2]))
elif sys.argv[1]=='daily_hold_plan':
 from scripts.rc6_dashboard_playwright_postdeploy import daily_hold_plan
 print(json.dumps(daily_hold_plan(database_path()),separators=(',',':')))
elif sys.argv[1]=='trader_sql_audit':
 from scripts.rc6_trader_sql_audit import audit_trader_sql
 print(json.dumps(audit_trader_sql(database_path()),separators=(',',':'),allow_nan=False))
elif sys.argv[1]=='bounded_postflight_case':
 from scripts.rc6_dashboard_playwright_postdeploy import local_bounded_postflight_case
 if len(sys.argv)!=5: raise ValueError('DASHBOARD_POSTFLIGHT_CASE_SCOPE')
 print(local_bounded_postflight_case(database_path(),sys.argv[2],expected_sha=sys.argv[3],expected_tree=sys.argv[4]))
elif sys.argv[1]=='bounded_postflight_document_case':
 from scripts.rc6_dashboard_playwright_postdeploy import local_same_document_case
 if len(sys.argv)!=5: raise ValueError('DASHBOARD_POSTFLIGHT_CASE_SCOPE')
 print(local_same_document_case(database_path(),sys.argv[2],expected_sha=sys.argv[3],expected_tree=sys.argv[4]))
elif sys.argv[1]=='fci':
 with sqlite3.connect(database_path().as_uri()+'?mode=ro',uri=True,timeout=.2) as db:
  db.execute('PRAGMA query_only=ON')
  print(json.dumps(fci_source_receipt(db,sys.argv[2]),separators=(',',':')))
else:
 raise ValueError('DASHBOARD_SOURCE_REQUEST_SCOPE')
"""


def daily_hold_plan(database, *, now=None):
    """Compile the actual closing-view projections without reading the ledger twice."""
    from rc6_trader_dashboard.daily import hold_reasons
    from rc6_trader_dashboard.projection import Projection, Store, TZ

    tables = ("paper_decisions", "trade_gate_evaluations")
    access = dict.fromkeys(tables, "NO_VERIFICADO")
    indexed = dict.fromkeys(tables, False)

    class Plans(Store):
        def query(self, sql, params=()):
            if sql.startswith("PRAGMA table_info("):
                return super().query(sql, params)
            # The producer owns the SQL, predicates and clock bindings. A scan
            # of an aggregate CTE is not a scan of the underlying ledger.
            rows = super().query("EXPLAIN QUERY PLAN " + sql, params)
            for row in rows:
                words = row["detail"].split()
                if len(words) < 2 or words[0] not in ("SEARCH", "SCAN"):
                    continue
                method, table = words[:2]
                if table in access and access[table] != "SCAN":
                    access[table] = method
                    indexed[table] = "INDEX" in words
            return []

    with Plans(database, now=now) as store:
        session = store.now.astimezone(TZ).date()
        hold_reasons(Projection(store), session)
        return {"session_art": session.isoformat(), "access": access, "indexed": indexed, "errors": len(store.errors)}


def check_daily_hold_plan(plan):
    require(plan.get("access") == {"paper_decisions": "SEARCH", "trade_gate_evaluations": "SEARCH"}
            and isinstance(plan.get("indexed"), dict) and all(plan["indexed"].get(table) is True for table in plan["access"])
            and type(plan.get("errors")) is int and plan["errors"] == 0, "DASHBOARD_DAILY_HOLD_PLAN_UNVERIFIED")


def fci_source_receipt(db, evaluated_at):
    """Find one exact current receipt alongside older incomplete events."""
    rows = db.execute("""SELECT CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END
        FROM paper_events INDEXED BY idx_rc6_paper_event_type_at_jd WHERE event_type='FCI_PAPER_TICK'
        ORDER BY julianday(event_at) DESC,id DESC LIMIT 12""")
    matches = []
    for (raw,) in rows:
        if not isinstance(raw, str):
            continue
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and value.get("evaluated_at") == evaluated_at:
            matches.append(value)
    return matches[0] if len(matches) == 1 else {}


def semantic_request(target):
    query = parse_qs(target.query, keep_blank_values=True)
    require(target.path == SEMANTIC_PATH and not target.netloc and not target.scheme and not target.fragment
            and all(len(values) == 1 for values in query.values()), "DASHBOARD_SOURCE_REQUEST_SCOPE")
    kind, stamp = query.get("kind", [""])[0], query.get("at", [""])[0]
    if kind in (POSTFLIGHT_KIND, SAME_DOCUMENT_KIND):
        case = query.get("case_id", [""])[0]
        require(set(query) == {"kind", "case_id"} and case in _postflight_case_ids(), "DASHBOARD_SOURCE_REQUEST_SCOPE")
        return kind, case
    require(kind in {"fci", "daily_hold_plan", "trader_sql_audit", *RELEASE_REPORTS}
            and set(query) == ({"kind", "at"} if kind == "fci" else {"kind"})
            and (kind != "fci" or re.fullmatch(r"[0-9T:.+Z-]{20,40}", stamp)), "DASHBOARD_SOURCE_REQUEST_SCOPE")
    return kind, stamp


def _postflight_api():
    # Only loaded in the separate diagnostic, never in the browser traversal.
    from importlib import import_module
    return import_module("scripts.rc6_trader_bounded_postflight")


def _postflight_case_ids():
    cases = _postflight_api().CASE_IDS
    require(type(cases) is tuple and len(cases) == POSTFLIGHT_CASE_COUNT
            and all(type(case) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case) for case in cases)
            and len(set(cases)) == len(cases), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    return cases


def _postflight_chunk(cases):
    require(type(cases) in (tuple, list) and 1 <= len(cases) <= POSTFLIGHT_CHUNK
            and all(type(case) is str and case in _postflight_case_ids() for case in cases)
            and len(set(cases)) == len(cases), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    return tuple(cases)


class BoundedPostflightSession:
    """Only one successful response per exact, ordered case in this session."""
    def __init__(self, cases, *, kind=POSTFLIGHT_KIND):
        require(kind in (POSTFLIGHT_KIND, SAME_DOCUMENT_KIND), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
        self.kind = kind
        self.cases = _postflight_chunk(cases)
        self.attempted = 0
        self.completed = 0

    def authorize(self, kind, case):
        require(kind == self.kind and self.completed == self.attempted < len(self.cases)
                and case == self.cases[self.attempted], "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
        self.attempted += 1

    def complete(self, case):
        require(self.completed < self.attempted == self.completed + 1
                and case == self.cases[self.completed], "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
        self.completed += 1

    def finish(self):
        require(self.completed == self.attempted == len(self.cases), "DASHBOARD_POSTFLIGHT_SESSION_UNVERIFIED")


def semantic_session_request(target, session):
    kind, stamp = semantic_request(target)
    if session is None:
        require(kind not in (POSTFLIGHT_KIND, SAME_DOCUMENT_KIND), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    else:
        session.authorize(kind, stamp)
    return kind, stamp


def _case_json(value, case, expected_sha, expected_tree):
    require(case in _postflight_case_ids() and all(type(pin) is str and re.fullmatch(r"[0-9a-f]{40}", pin)
            for pin in (expected_sha, expected_tree)), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    require(_postflight_api().validate_case(value, case, expected_release_sha=expected_sha,
                expected_release_tree=expected_tree) is True, "DASHBOARD_POSTFLIGHT_CASE_UNVERIFIED")
    # Match the eventual browser aggregate's JSON whitespace/escaping bound;
    # the helper's strict per-case schema forbids raw HTML or arbitrary payload.
    raw = json.dumps(value, sort_keys=True, allow_nan=False).encode("utf-8")
    require(0 < len(raw) <= POSTFLIGHT_CASE_LIMIT, "DASHBOARD_POSTFLIGHT_CASE_SIZE")
    return raw


def _decode_case(raw, case, expected):
    require(type(raw) is bytes and 0 < len(raw) <= POSTFLIGHT_CASE_LIMIT, "DASHBOARD_POSTFLIGHT_CASE_SIZE")
    value = _decode_receipt_object(raw, limit=POSTFLIGHT_CASE_LIMIT, prefix="DASHBOARD_POSTFLIGHT_CASE")
    _case_json(value, case, expected["source_sha"], expected["source_tree"])
    return value


def local_bounded_postflight_case(database, case, *, expected_sha, expected_tree):
    require(case in _postflight_case_ids() and all(type(pin) is str and re.fullmatch(r"[0-9a-f]{40}", pin)
            for pin in (expected_sha, expected_tree)), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    value = _postflight_api().capture_case(database, case, expected_release_sha=expected_sha,
                                           expected_release_tree=expected_tree)
    return _case_json(value, case, expected_sha, expected_tree).decode("utf-8")


def bounded_postflight_case_bytes(docker, current, expected, case):
    require(case in _postflight_case_ids() and coordinates(current) == expected,
            "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    raw = docker.call("container", "exec", expected["dashboard_cid"], "python", "-B", "-c", SOURCE_PROBE,
                      POSTFLIGHT_KIND, case, expected["source_sha"], expected["source_tree"], timeout=12)
    require(type(raw) is str and 0 < len(raw) <= POSTFLIGHT_CASE_LIMIT, "DASHBOARD_POSTFLIGHT_CASE_SIZE")
    value = _decode_case(raw.encode("utf-8"), case, expected)
    return _case_json(value, case, expected["source_sha"], expected["source_tree"])


def _same_document_wire(case, receipt, document, private_tables, expected):
    _case_json(receipt, case, expected["source_sha"], expected["source_tree"])
    observed = receipt["state"] == "OBSERVED"
    require((observed and type(document) is bytes and 0 < len(document) <= BODY_LIMIT and
             hashlib.sha256(document).hexdigest() == receipt["digests"]["document_sha256"]) or
            (not observed and document is None and private_tables is None),
            "DASHBOARD_SAME_DOCUMENT_DIGEST")
    packet = {"schema": SAME_DOCUMENT_WIRE_SCHEMA, "receipt": receipt,
              "document_base64": base64.b64encode(document).decode("ascii") if observed else None,
              "private_tables": private_tables, "document_state": "OBSERVED" if observed else "NO_VERIFICADO"}
    raw = json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > BODY_LIMIT:
        # Keep the bounded source receipt without transmitting oversized private
        # content. Do not increase the existing tunnel body budget.
        packet.update(document_base64=None, private_tables=None, document_state="NO_VERIFICADO")
        raw = json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    require(0 < len(raw) <= BODY_LIMIT, "DASHBOARD_SAME_DOCUMENT_WIRE_BOUND")
    return raw


def _decode_same_document_wire(raw, case, expected):
    packet = _decode_receipt_object(raw, limit=BODY_LIMIT, prefix="DASHBOARD_SAME_DOCUMENT")
    require(set(packet) == {"schema", "receipt", "document_base64", "private_tables", "document_state"} and
            packet["schema"] == SAME_DOCUMENT_WIRE_SCHEMA and
            packet["document_state"] in ("OBSERVED", "NO_VERIFICADO"),
            "DASHBOARD_SAME_DOCUMENT_WIRE")
    receipt = packet["receipt"]
    _case_json(receipt, case, expected["source_sha"], expected["source_tree"])
    private_tables = packet["private_tables"]
    if packet["document_state"] == "NO_VERIFICADO":
        require(packet["document_base64"] is None and private_tables is None, "DASHBOARD_SAME_DOCUMENT_WIRE")
        return receipt, None, None
    require(receipt["state"] == "OBSERVED" and type(packet["document_base64"]) is str,
            "DASHBOARD_SAME_DOCUMENT_WIRE")
    document = base64.b64decode(packet["document_base64"], validate=True)
    require(0 < len(document) <= BODY_LIMIT and base64.b64encode(document).decode("ascii") == packet["document_base64"] and
            hashlib.sha256(document).hexdigest() == receipt["digests"]["document_sha256"],
            "DASHBOARD_SAME_DOCUMENT_DIGEST")
    if private_tables is not None:
        require(case in _postflight_api().PRIVATE_FIELD_CASES, "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
        plan = _same_document_plan(case)
        samples = {s["sample_id"]:s for s in receipt["samples"] if s["sample_kind"] == "TABLE_ROW_DIALOG"}
        _private_source_facts(private_tables, samples, plan["sample_tables"])
    return receipt, document, private_tables


def local_same_document_case(database, case, *, expected_sha, expected_tree):
    require(case in _postflight_case_ids() and all(type(pin) is str and re.fullmatch(r"[0-9a-f]{40}", pin)
            for pin in (expected_sha, expected_tree)), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    private = []
    receipt, document = _same_document_api().capture_same_document(
        database, case, expected_release_sha=expected_sha, expected_release_tree=expected_tree,
        private_fields_sink=private.append)
    require(len(private) <= 1 and (not private or case in _postflight_api().PRIVATE_FIELD_CASES), "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
    expected = {"source_sha":expected_sha, "source_tree":expected_tree}
    raw = _same_document_wire(case, receipt, document, private[0] if private else None, expected)
    _decode_same_document_wire(raw, case, expected)
    return raw.decode("utf-8")


def same_document_case_bytes(docker, current, expected, case):
    require(case in _postflight_case_ids() and coordinates(current) == expected,
            "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    raw = docker.call("container", "exec", expected["dashboard_cid"], "python", "-B", "-c", SOURCE_PROBE,
                      SAME_DOCUMENT_KIND, case, expected["source_sha"], expected["source_tree"], timeout=12)
    require(type(raw) is str and 0 < len(raw) <= BODY_LIMIT, "DASHBOARD_SAME_DOCUMENT_WIRE_BOUND")
    body = raw.encode("utf-8")
    _decode_same_document_wire(body, case, expected)
    return body


def validate_release_report(raw, kind, *, expected_sha, dataset=None, known_at=None, now=None):
    require(kind in RELEASE_REPORTS and isinstance(raw, bytes) and 0 < len(raw) <= REPORT_LIMIT,
            "DASHBOARD_RELEASE_REPORT_SIZE_OR_SCOPE")
    _, schema, source, dataset_field = RELEASE_REPORTS[kind]
    value = json.loads(raw)
    require(isinstance(value, dict) and value.get("schema") == schema and value.get("source") == source
            and value.get("release_sha") == expected_sha and re.fullmatch(r"[0-9a-f]{40}", expected_sha),
            "DASHBOARD_RELEASE_REPORT_PROVENANCE")
    identity = value.get(dataset_field)
    require(isinstance(identity, str) and str(UUID(identity)) == identity and (dataset is None or identity == dataset),
            "DASHBOARD_RELEASE_REPORT_DATASET")
    clock = datetime.fromisoformat(str(value.get("known_at")).replace("Z", "+00:00"))
    require(clock.tzinfo is not None and clock.utcoffset() is not None
            and clock <= (now or datetime.now(timezone.utc))
            and (known_at is None or clock == datetime.fromisoformat(known_at.replace("Z", "+00:00"))),
            "DASHBOARD_RELEASE_REPORT_CLOCK")
    if kind == "paper_retrospective":
        safety = value.get("safety") or {}
        require(value.get("state") == "COMPLETE" and safety.get("mode") == "PRODUCTION_PAPER"
                and type(safety.get("native_real_orders_sent")) is int and safety["native_real_orders_sent"] == 0,
                "DASHBOARD_RELEASE_REPORT_PAPER_SAFETY")
    else:
        require(value.get("state") in {"OBSERVED", "PARTIAL"} and type(value.get("real_orders_sent")) is int
                and value["real_orders_sent"] == 0, "DASHBOARD_RELEASE_REPORT_PAPER_SAFETY")
    return value


def read_release_report(kind, *, expected_sha):
    from cg_paper_workspace import artifact_root, checked_path, database_path, read_identity

    require(kind in RELEASE_REPORTS and os.getenv("POROTA_BUILD_SHA") == expected_sha,
            "DASHBOARD_RELEASE_REPORT_RELEASE")
    database = database_path()
    path = checked_path(artifact_root(database) / "reports" / RELEASE_REPORTS[kind][0])
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= REPORT_LIMIT,
                "DASHBOARD_RELEASE_REPORT_FILE")
        raw = stream.read(REPORT_LIMIT + 1)
        after = os.fstat(stream.fileno())
    require((before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns)
            and len(raw) == before.st_size, "DASHBOARD_RELEASE_REPORT_CHANGED")
    validate_release_report(raw, kind, expected_sha=expected_sha, dataset=read_identity(database)["dataset_id"])
    return raw


def container_report_bytes(docker, current, kind):
    """The generic Docker text reader caps at 1 MiB and strips bytes; do neither here."""
    require(kind in RELEASE_REPORTS, "DASHBOARD_RELEASE_REPORT_SCOPE")
    command = ("/usr/bin/docker", "--host", f"unix://{docker.identity.socket}", "container", "exec",
               current["roles"]["dashboard"], "python", "-B", "-c", SOURCE_PROBE, kind, current["source_sha"])
    result = docker.run(command, check=False, text=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        timeout=15, env=docker.identity.environment(), cwd="/")
    require(result.returncode == 0 and isinstance(result.stdout, bytes) and 0 < len(result.stdout) <= REPORT_LIMIT,
            "DASHBOARD_RELEASE_REPORT_CONTAINER_READ")
    return result.stdout
SECONDARY_ROUTES = {"/sistema/scheduler?offset=20": "sistema/scheduler",
                    "/trading/cauciones?caucion_view=decisiones": "trading/cauciones",
                    "/trading?inversion=cartera": "trading/resumen",
                    "/trading?inversion=cartera&family=FCI": "trading/resumen",
                    "/analitica/contrafactuales?channel=profiles": "analitica/contrafactuales",
                    "/analitica/contrafactuales?channel=gates": "analitica/contrafactuales",
                    "/analitica/contrafactuales?channel=exits": "analitica/contrafactuales"}
UNKNOWN_AUDIT = r"""root => {
    const normalize = value => (value || '').normalize('NFD').replace(/\p{Diacritic}/gu, '').trim().toLowerCase();
    const textPattern = /(?:^|[^\p{L}\p{N}])(NO[_\s-]+VERIFICAD[OA])(?=$|[^\p{L}\p{N}])/giu;
    const hasVisibleText = element => element && element.getClientRects().length &&
        getComputedStyle(element).visibility === 'visible' && element.textContent.trim().length > 0;
    const legacyReason = /(?:\bfalta(?:n)?\b|\brequiere\b|\brevisar\b|\bsin (?:reloj|registros|eventos|datos|recibo|evidencia|publicaci[oó]n|consulta)\b|\bausente\b|\bvencid[oa]\b|\bno (?:disponible|publicad[oa]|acreditad[oa])\b|\bfuera del l[ií]mite\b)/iu;
    const typedReason = /(?:\bPAPER_SELECTION_(?:STALE|NOT_PUBLISHED|UNVERIFIED)\b|\bSELECT_EXACT_IDENTITY_FOR_(?:MARKET|CONTRACT)\b)/u;
    function field(element) {
        const cell = element.closest('td[data-label]');
        const definition = element.closest('dd');
        const card = element.closest('.metric-card');
        const header = element.closest('.strip-item');
        const label = normalize(definition?.previousElementSibling?.textContent || cell?.dataset.label ||
            card?.querySelector('h2')?.textContent || header?.querySelector('b')?.textContent);
        if (/reloj|heartbeat|hora|fecha|ejecucion|cadencia/.test(label)) return 'CLOCK';
        if (/proveedor|fuente|autoridad|procedencia/.test(label)) return 'SOURCE';
        if (/motivo|bloqueo|alcance|cobertura/.test(label)) return 'REASON_OR_SCOPE';
        if (/frescu|vigenc|calidad/.test(label)) return 'FRESHNESS_OR_QUALITY';
        if (/riesgo|estado|readiness|selector|sesion|modo|autenticacion|capacidad/.test(label)) return 'STATE';
        if (/costo|precio|tasa|volumen|pnl|libro|caja|patrimonio|limite|score|muestra/.test(label)) return 'MARKET_OR_METRIC';
        if (/ticker|nombre|mercado|familia|moneda|settlement|contrato|instrumento/.test(label)) return 'IDENTITY';
        if (element.closest('nav')) return 'NAVIGATION';
        return cell || definition ? 'OTHER_FIELD' : 'PAGE_TEXT';
    }
    function currentOpenCapacityReason(element) {
        if (normalize(element.textContent) !== 'capacidad open vigente no verificada') return false;
        const view = element.closest('#terminal-content')?.dataset.view;
        if (view === 'en-vivo/resumen' && element.matches('.preview-list > li > small')) {
            return normalize(element.closest('section')?.querySelector(':scope > h2')?.textContent) === 'capacidad & coverage';
        }
        return ['en-vivo/capacidad', 'universo/coverage'].includes(view) &&
            element.matches('dialog.row-dialog dl.facts > div > dd') &&
            normalize(element.previousElementSibling?.textContent) === 'motivo';
    }
    const tally = {total: 0, explained: 0, unexplained: 0, reason_types: {}, unexplained_fields: {}};
    const bump = (map, key, count) => { map[key] = (map[key] || 0) + count; };
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const el = node.parentElement;
        if (!el || el.closest('script,style,template,noscript,.sr-only,[hidden],[aria-hidden="true"],dialog:not([open])') ||
                !hasVisibleText(el)) continue;
        const count = [...node.nodeValue.matchAll(textPattern)].length;
        if (!count) continue;
        tally.total += count;
        const wrapper = el.closest('.unverified-value');
        const explanation = wrapper?.querySelector('.unverified-reason');
        if (hasVisibleText(explanation) && normalize(explanation.textContent).replace(textPattern, '').length > 10) {
            tally.explained += count;
            bump(tally.reason_types, 'VISIBLE_REASON', count);
            continue;
        }
        if (currentOpenCapacityReason(el)) {
            tally.explained += count;
            bump(tally.reason_types, 'VISIBLE_OPEN_CAPACITY_REASON', count);
            continue;
        }
        const sameField = el.closest('dd,td,.strip-item,.metric-card,li,.notice,.source-line,p') || el;
        const phrase = (sameField.textContent || '').trim();
        if (phrase.length <= 480 && (legacyReason.test(phrase) || typedReason.test(phrase))) {
            tally.explained += count;
            bump(tally.reason_types, 'INLINE_REASON', count);
        } else {
            tally.unexplained += count;
            bump(tally.unexplained_fields, field(el), count);
        }
    }
    return tally;
}"""
REMOTE_INIT = """import os, pathlib, re, runpy, sys
sha = sys.argv[1]
assert re.fullmatch('[0-9a-f]{40}', sha) and os.getuid() == os.geteuid() > 0
script = pathlib.Path.home() / '.local/state/porota-rc6/releases' / sha / 'source/scripts/rc6_dashboard_playwright_postdeploy.py'
assert all(not p.is_symlink() for p in (script, *script.parents))
sys.argv = [str(script), '--serve', *sys.argv[2:]]
runpy.run_path(str(script), run_name='__main__')
"""


def coordinates(receipt):
    result = {key: receipt[key] for key in ("source_sha", "source_tree", "image_id", "attempt")}
    result["dashboard_cid"] = receipt["roles"]["dashboard"]
    patterns = {"source_sha": r"[0-9a-f]{40}", "source_tree": r"[0-9a-f]{40}",
                "image_id": r"sha256:[0-9a-f]{64}", "attempt": r"[1-9][0-9]*-[1-9][0-9]*",
                "dashboard_cid": r"[0-9a-f]{64}"}
    require(all(isinstance(result[key], str) and re.fullmatch(pattern, result[key])
                for key, pattern in patterns.items()), "DASHBOARD_RELEASE_IDENTITY_INVALID")
    return result


def serve(expected, socket_path, *, postflight_cases=None, same_document_cases=False):
    from scripts.porota_rootless_host import DB_RELATIVE, Hold, Identity, database_snapshot, parse_env
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    root = Path("/opt/porota-trading")
    identity = Identity.current()
    directory = socket_path.parent
    require(not same_document_cases or postflight_cases is not None, "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    session = None if postflight_cases is None else BoundedPostflightSession(
        postflight_cases, kind=SAME_DOCUMENT_KIND if same_document_cases else POSTFLIGHT_KIND)
    require(re.fullmatch(r"porota-rc6-visual-[0-9a-f]{32}", directory.name) and
            directory.parent == Path("/tmp") and socket_path.name == "dashboard.sock", "DASHBOARD_SOCKET_SCOPE")
    with scheduler_lock(identity):
        manager, current, _ = verified_host(root, identity)
        require(coordinates(current) == expected, "DASHBOARD_RUNTIME_MISMATCH")
        item = manager.check_role(current, "dashboard")
        token = None
        if session is None:
            environment = parse_env("\n".join(item["Config"]["Env"]))
            token = environment.get("DASHBOARD_ACCESS_TOKEN", "")
            require(bool(token) and "\n" not in token and "\r" not in token, "DASHBOARD_AUTH_UNAVAILABLE")
        else:
            # A case-only tunnel neither reads the dashboard bearer token nor
            # serves arbitrary routes. The scheduler lock spans start/finish.
            require(database_snapshot(root / DB_RELATIVE) == current["database"], "DASHBOARD_DATABASE_IDENTITY_CHANGED")

        class Proxy(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(5)
                super().setup()

            def log_message(self, *_args):
                pass

            def do_GET(self):
                target = urlsplit(self.path)
                if target.path == SEMANTIC_PATH and not target.netloc and not target.scheme:
                    try:
                        kind, stamp = semantic_session_request(target, session)
                    except (ValueError, ImportError):
                        self.send_error(404)
                        return
                    try:
                        report = kind in RELEASE_REPORTS
                        if session is not None:
                            require(manager.check_role(current, "dashboard")["State"].get("Running") is True,
                                    "DASHBOARD_RUNTIME_CHANGED")
                            read_case = same_document_case_bytes if kind == SAME_DOCUMENT_KIND else bounded_postflight_case_bytes
                            body = read_case(manager.docker, current, expected, stamp)
                        elif report:
                            body = container_report_bytes(manager.docker, current, kind)
                        else:
                            raw = manager.docker.call("container", "exec", current["roles"]["dashboard"],
                                "python", "-B", "-c", SOURCE_PROBE, kind, stamp, timeout=12)
                            body = json.dumps(json.loads(raw), separators=(",", ":")).encode()
                        require(len(body) <= (REPORT_LIMIT if report else BODY_LIMIT), "DASHBOARD_SOURCE_EVIDENCE_SIZE")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        if session is not None:
                            session.complete(stamp)
                    except (Hold, OSError, ValueError, TypeError, ImportError, RecursionError, subprocess.SubprocessError):
                        self.send_error(502)
                    return
                if session is not None:
                    self.send_error(404)
                    return
                if (target.netloc or target.scheme or "token" in parse_qs(target.query, keep_blank_values=True) or
                        (target.path not in CANONICAL_PATHS.keys() | {"/health", "/favicon.ico"}
                         and self.path not in RETIRED_PRESENTATION)):
                    self.send_error(404)
                    return
                upstream = HTTPConnection("127.0.0.1", 8000, timeout=8)
                try:
                    upstream.request("GET", self.path, headers={"Authorization": f"Bearer {token}",
                                                               "Cache-Control": "no-cache"})
                    reply = upstream.getresponse()
                    body = reply.read(BODY_LIMIT + 1)
                    if len(body) > BODY_LIMIT:
                        self.send_error(502)
                        return
                    self.send_response(reply.status)
                    for name in ("Content-Type", "X-Porota-Projection", "Cache-Control", "Server-Timing"):
                        value = reply.getheader(name)
                        if value is not None:
                            self.send_header(name, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (OSError, ValueError, HTTPException):
                    self.close_connection = True
                finally:
                    upstream.close()

        directory.mkdir(mode=0o700)
        try:
            with UnixStreamServer(str(socket_path), Proxy) as server, selectors.DefaultSelector() as selector:
                selector.register(sys.stdin, selectors.EVENT_READ, "control")
                selector.register(server, selectors.EVENT_READ, "dashboard")
                print("DASHBOARD_PROXY_READY", flush=True)
                deadline = time.monotonic() + PROXY_SECONDS
                while time.monotonic() < deadline:
                    for key, _mask in selector.select(max(0, deadline - time.monotonic())):
                        if key.data == "control":
                            require(sys.stdin.readline() == "finish\n", "DASHBOARD_PROXY_INTERRUPTED")
                            if session is not None:
                                session.finish()
                            require(manager.check_role(current, "dashboard")["State"].get("Running") is True,
                                    "DASHBOARD_RUNTIME_CHANGED")
                            require(database_snapshot(root / DB_RELATIVE) == current["database"],
                                    "DASHBOARD_DATABASE_IDENTITY_CHANGED")
                            print("DASHBOARD_PROXY_VERIFIED", flush=True)
                            return
                        server.handle_request()
                raise ValueError("DASHBOARD_PROXY_TIMEOUT")
        finally:
            socket_path.unlink(missing_ok=True)
            directory.rmdir()


def read_signal(stream, expected):
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        require(bool(selector.select(25)) and stream.readline(64) == expected + b"\n", "DASHBOARD_TUNNEL_UNVERIFIED")


@contextmanager
def dashboard_tunnel(expected, env, *, postflight_cases=None, same_document_cases=False):
    require(not same_document_cases or postflight_cases is not None, "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    cases = None if postflight_cases is None else _postflight_chunk(postflight_cases)
    with connection(env) as (ssh, _, target):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        remote_socket = f"/tmp/porota-rc6-visual-{uuid4().hex}/dashboard.sock"
        forward = f"127.0.0.1:{port}:{remote_socket}"
        argv = ["/usr/bin/python3", "-I", "-B", "-c", REMOTE_INIT,
                expected["source_sha"], json.dumps(expected), remote_socket]
        if cases is not None:
            argv.extend(["--postflight-cases", json.dumps(cases, separators=(",", ":"))])
            if same_document_cases:
                argv.append("--same-document-cases")
        command = shlex.join(argv)
        with subprocess.Popen([*ssh[:-1], "-o", "ExitOnForwardFailure=yes", "-L", forward, target, command],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                read_signal(process.stdout, b"DASHBOARD_PROXY_READY")
                yield f"http://127.0.0.1:{port}"
                process.stdin.write(b"finish\n")
                process.stdin.flush()
                read_signal(process.stdout, b"DASHBOARD_PROXY_VERIFIED")
                require(process.wait(timeout=10) == 0, "DASHBOARD_TUNNEL_UNVERIFIED")
            finally:
                process.stdin.close()
                if process.poll() is None:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()


def unknown_rollup(checks):
    result = {key: sum(row[key] for row in checks) for key in ("total", "explained", "unexplained")}
    for name in ("reason_types", "unexplained_fields"):
        combined = Counter()
        for row in checks:
            combined.update(row[name])
        result[name] = dict(sorted(combined.items()))
    return result


def audit_menus(page, view):
    primary = page.locator("#porota-canonical-nav a")
    secondary = page.locator(".subnav a")
    destinations = "links => links.map(link => new URL(link.href).pathname)"
    primary_active = page.locator("#porota-canonical-nav a[aria-current='page']")
    subview_active = page.locator(".subnav a[aria-current='page']")
    active_subviews = subview_active.evaluate_all(destinations)
    return {"primary_links": primary.count(), "subview_links": secondary.count(),
            "primary_destinations_match": tuple(primary.evaluate_all(destinations)) == PRIMARY_ROUTES,
            "subview_destinations_match": tuple(secondary.evaluate_all(destinations)) == SUBROUTES[view[0]],
            "active_primary": tuple(primary_active.evaluate_all(destinations)) == (SUBROUTES[view[0]][0],),
            "active_subview": (not active_subviews if view == CANONICAL_PATHS[HISTORICAL_ANNUAL_PATH] else
                               len(active_subviews) == 1 and CANONICAL_PATHS.get(active_subviews[0]) == view)}


def daily_risk_detail_matches(dialog):
    return dialog.evaluate("""dialog => {
        const facts = group => Object.fromEntries([...group.children].map(node =>
            [node.querySelector(':scope > dt')?.innerText.trim(), node.querySelector(':scope > dd')]));
        const outer = facts(dialog.querySelector('.dialog-body > dl'));
        if (['Heartbeat', 'Órdenes reales', 'Último intento', 'Posiciones supervisadas', 'Excepción de coverage']
                .some(label => label in outer)) return false;
        const diary = outer['Diario por moneda'];
        if (!diary || outer['Fuente de la medición']?.innerText.trim() !== 'paper_daily_risk' ||
                !/^\\d{4}-\\d{2}-\\d{2}$/.test(outer['Fecha ART de la evaluación']?.innerText.trim())) return false;
        const evaluations = [...diary.querySelectorAll('li > dl')].map(facts);
        const latest = outer['Última observación']?.querySelector('time')?.dateTime;
        if (evaluations.length === 0) return !latest && !!diary.querySelector('.unverified-reason');
        const dates = [];
        const currencies = new Set();
        for (const row of evaluations) {
            const currency = row['Moneda']?.innerText.trim();
            const grade = row['Vigencia de la evaluación']?.querySelector('[data-status]')?.dataset.status;
            const evaluated = row['Evaluación'];
            const stamp = evaluated?.querySelector('time')?.dateTime;
            if (!currency || currencies.has(currency) || !row['Estado al evaluar'] ||
                    !row['Edad de la evaluación (s)'] || !evaluated) return false;
            currencies.add(currency);
            if (stamp) {
                if (!['FRESH', 'STALE'].includes(grade) || !Number.isFinite(Date.parse(stamp))) return false;
                dates.push(Date.parse(stamp));
            } else if (['FRESH', 'STALE'].includes(grade) || !evaluated.querySelector('.unverified-reason')) {
                return false;
            }
        }
        return dates.length ? Date.parse(latest) === Math.max(...dates) : !latest;
    }""")


def audit_row_details(page, deadline, *, source_facts=None):
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout

    buttons = page.locator("#terminal-content tr[data-row='true'] button[data-detail-dialog]")
    # Snapshot the original references once. A real click must still reach
    # that same target on every row, even if a table was replaced meanwhile.
    snapshot = buttons.evaluate_all("""buttons => {
        const tables = [...document.querySelectorAll('#terminal-content .data-panel > table.terminal-table')];
        const known = new Set(tables);
        return {
            targets: buttons.map(b => b.getAttribute('aria-controls')),
            tables: tables.map(table => {
                let rows = 0, triggers = 0, invalid_rows = 0, empty = 0;
                for (const row of table.querySelectorAll(':scope > tbody > tr')) {
                    const detailButtons = [...row.querySelectorAll('button[data-detail-dialog]')]
                        .filter(b => b.closest('tr') === row);
                    if (row.dataset.row === 'true') {
                        rows++;
                        triggers += detailButtons.length;
                        if (detailButtons.length !== 1) invalid_rows++;
                    } else if (row.children.length === 1 && row.firstElementChild.matches('td.empty')
                            && !detailButtons.length) {
                        empty++;
                    } else {
                        invalid_rows++;
                    }
                }
                // The renderer emits exactly one explained empty row instead
                // of a blank body. An empty tbody is not a measured zero.
                if (empty !== (rows === 0 ? 1 : 0)) invalid_rows++;
                return {rows, triggers, invalid_rows};
            }),
            unscoped_rows: [...document.querySelectorAll('#terminal-content tr[data-row="true"]')]
                .filter(row => !known.has(row.closest('table'))).length,
            other_tables: [...document.querySelectorAll('#terminal-content table')]
                .filter(table => !known.has(table)).length
        };
    }""")
    targets = snapshot.pop("targets")
    snapshot["unique_targets"] = len(targets) == len(set(targets))
    observed = {"available": len(targets), **dict.fromkeys(DETAIL_CHECKS, 0), "table_coverage": snapshot}
    if source_facts is not None:
        observed.update(source_rows_matched=0, source_row_fields_matched=0, source_dialog_fields_matched=0)
        require(type(source_facts) is dict and set(source_facts) <= set(targets),
                "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
    findings = []

    def failed(stage, reason):
        if "first_failure" in observed:
            return
        failure = observed["first_failure"] = {"row": ordinal, "stage": stage, "reason": reason,
                                                "elapsed_ms": round((time.monotonic() - started) * 1000)}
        if stage == "CLICK":
            # A single non-waiting read after a failed pointer action. Never
            # log selectors, HTML, labels, Playwright errors or a second click.
            try:
                failure["after_click"] = buttons.evaluate_all("""(rows, i) => {
                    const b = rows[i], d = b && document.getElementById(b.dataset.detailDialog);
                    const box = b?.getBoundingClientRect();
                    const hit = box && document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
                    return {trigger: !!b, enabled: !!b && !b.disabled, center_hit: !!hit && b.contains(hit),
                            linked: !!d && b.getAttribute('aria-controls') === d.id, modal: !!d?.matches(':modal')};
                }""", ordinal - 1)
            except Error:
                failure["after_click"] = None

    # Each rendered generic table is independently limited to ten rows by
    # dashboard_table_details_complete. Never truncate a later table because
    # earlier tables consumed an arbitrary route-wide count. The shared
    # deadline remains fail-closed and preserves the first missing row.
    for ordinal, target in enumerate(targets, 1):
        started = time.monotonic()
        if started >= deadline:
            failed("BEFORE_CLICK", "DEADLINE")
            break
        observed["attempted"] += 1
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target):
            failed("TRIGGER", "INVALID_TARGET")
            continue
        button = buttons.nth(ordinal - 1)
        stage = "CLICK"
        try:
            # The delegated handler calls showModal() synchronously. No
            # document navigation follows a row click. Inspect its effect
            # immediately, without waiting for unrelated navigation signals.
            button.click(timeout=1_200, no_wait_after=True)
            stage = "DIALOG"
            # Check the modal and its complete fields against one DOM state.
            private_fact = source_facts.get(target) if source_facts is not None else None
            parity = button.evaluate(r"""(button, expected) => {
                const {target, source} = expected;
                if (button.getAttribute('aria-controls') !== target || button.dataset.detailDialog !== target)
                    return {error: 'TRIGGER_CHANGED'};
                const matches = document.querySelectorAll('#' + CSS.escape(target));
                if (matches.length > 1) return {error: 'AMBIGUOUS_TARGET'};
                const dialog = matches[0];
                if (!(dialog instanceof HTMLDialogElement)) return {error: 'MISSING_TARGET'};
                if (!dialog.open || !dialog.matches(':modal')) return {error: 'NOT_OPEN'};
                if (!dialog.contains(document.activeElement)) return {error: 'NOT_FOCUSED'};
                const normalize = text => (text || '').replace(/\s+/g, ' ').trim();
                const title = document.getElementById(dialog.getAttribute('aria-labelledby'));
                const withinViewport = element => {
                    const box = element?.getBoundingClientRect();
                    return !!box && box.width > 0 && box.height > 0 && box.left >= -1 && box.top >= -1 &&
                        box.right <= innerWidth + 1 && box.bottom <= innerHeight + 1;
                };
                const facts = [...dialog.querySelectorAll('.dialog-body > dl.facts > div')].map(d => [
                    normalize(d.querySelector(':scope > dt')?.textContent), normalize(d.querySelector(':scope > dd')?.textContent)]);
                const rows = [...button.closest('tr').querySelectorAll('td[data-label]:not([data-label="Detalle"])')];
                const signature = node => [normalize(node.textContent), [...node.querySelectorAll('*')].flatMap(e =>
                    ['datetime','value','data-status'].filter(k => e.hasAttribute(k)).map(k => [e.localName,k,e.getAttribute(k)]))];
                const match = (wanted, actual) => wanted.every(([label, value]) => {
                    const candidates = actual.filter(([key]) => key === label);
                    return candidates.length === 1 && JSON.stringify(signature(candidates[0][1])) === JSON.stringify(value);
                });
                let independent = null;
                if (source !== null) {
                    const actualRows = rows.map(c => [normalize(c.dataset.label), c]);
                    const actualFacts = [...dialog.querySelectorAll('.dialog-body > dl.facts > div')].map(d => [
                        normalize(d.querySelector(':scope > dt')?.textContent), d.querySelector(':scope > dd')]);
                    independent = button.closest('tr').id === source.row_id &&
                        actualFacts.every(f => f[1]) && match(source.row_fields, actualRows) &&
                        match(source.detail_fields, actualFacts);
                }
                return {independent, label: !!title && normalize(button.textContent) === normalize(title.textContent),
                    dailyRisk: button.innerText.trim().endsWith('· Riesgo diario'),
                    layout: withinViewport(dialog) && withinViewport(dialog.querySelector('.dialog-heading button')),
                    fields: facts.length > 0 && rows.every(cell => facts.some(([field, value]) =>
                        field === normalize(cell.dataset.label) && value === normalize(cell.textContent)))};
            }""", {"target": target, "source": private_fact})
            if "error" in parity:
                failed(stage, parity["error"])
                continue
            observed["opened"] += 1
            stage = "PARITY"
            observed["labels_match"] += int(parity["label"])
            observed["fields_match"] += int(parity["fields"])
            observed["layout_match"] += int(parity["layout"])
            if private_fact is not None:
                if parity.get("independent") is True:
                    observed["source_rows_matched"] += 1
                    observed["source_row_fields_matched"] += len(private_fact["row_fields"])
                    observed["source_dialog_fields_matched"] += len(private_fact["detail_fields"])
                else:
                    failed(stage, "SOURCE_FIELD_MISMATCH")
            if not all(parity[field] for field in ("label", "fields", "layout")):
                failed(stage, "MISMATCH")
            dialog = page.locator("dialog[id=" + json.dumps(target) + "]")
            if parity["dailyRisk"]:
                stage = "DAILY_RISK"
                observed["daily_risk_contract"] = daily_risk_detail_matches(dialog)
                if not observed["daily_risk_contract"]:
                    failed(stage, "MISMATCH")
            stage = "LABEL_AUDIT"
            findings.append(dialog.evaluate(UNKNOWN_AUDIT))
        except Error as error:
            failed(stage, "TIMEOUT" if isinstance(error, PlaywrightTimeout) else "INTERACTION")
        finally:
            try:
                page.keyboard.press("Escape")
                restored = button.evaluate("b => document.activeElement === b")
                observed["focus_restored"] += int(restored)
                if not restored:
                    failed("RESTORE_FOCUS", "MISMATCH")
            except Error as error:
                failed("RESTORE_FOCUS", "TIMEOUT" if isinstance(error, PlaywrightTimeout) else "INTERACTION")
    observed["unverified_labels"] = unknown_rollup(findings)
    return observed



def _same_document_api():
    from importlib import import_module
    return import_module("scripts.rc6_trader_same_cut_source")


def _same_document_plan(case):
    return _same_document_api().case_plan(case)


def _same_document_tables(page):
    # Transient DOM identity/order and pagination only; no value is exported.
    return page.locator("#terminal-content .data-panel > table.terminal-table").evaluate_all(r"""tables => {
        const visible = e => !!e && e.getClientRects().length > 0 &&
            getComputedStyle(e).visibility === 'visible' && getComputedStyle(e).display !== 'none';
        const normalized = text => (text || '').replace(/\s+/g, ' ').trim();
        return tables.map(t => ({
            table_id:t.id, visible:visible(t),
            rows:[...t.querySelectorAll(':scope > tbody > tr[data-row="true"]')].map(r => ({
                row_id:r.id, visible:visible(r) && visible(r.querySelector('button[data-detail-dialog]'))
            })),
            pager:normalized(t.parentElement.querySelector(':scope > nav.pager > span')?.textContent)
        }));
    }""")


def _private_source_facts(private_tables, source_samples, table_map):
    """Validate the partial independent private field plan against source counts."""
    if private_tables is None:
        return None
    require(type(private_tables) is dict and set(private_tables) == set(table_map.values()) and
            bool(private_tables), "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
    result = {}
    for sample_id, table_id in table_map.items():
        sample = source_samples[sample_id]
        records = private_tables[table_id]
        require(type(records) is list and len(records) == sample["sampled_rows"],
                "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
        field_counts = [0, 0]
        for record in records:
            require(type(record) is dict and set(record) == {"row_id", "row_fields", "detail_fields"},
                    "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
            row_id = record["row_id"]
            require(type(row_id) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,113}", row_id) is not None and
                    row_id + "-dialog" not in result, "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
            for i, kind in enumerate(("row_fields", "detail_fields")):
                fields = record[kind]
                require(type(fields) is list and 0 < len(fields) <= 100,
                        "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
                labels = []
                for field in fields:
                    require(type(field) is list and len(field) == 2, "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
                    label, sig = field
                    require(type(label) is str and 0 < len(label) <= 160 and type(sig) is list and len(sig) == 2 and
                            type(sig[0]) is str and len(sig[0]) <= 8192 and type(sig[1]) is list and len(sig[1]) <= 100,
                            "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
                    for attr in sig[1]:
                        require(type(attr) is list and len(attr) == 3 and
                                all(type(v) is str and 0 < len(v) <= 1024 for v in attr) and
                                attr[1] in {"datetime", "value", "data-status"},
                                "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
                    labels.append(label)
                require(len(labels) == len(set(labels)), "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
                field_counts[i] += len(fields)
            result[row_id + "-dialog"] = record
        require(field_counts == [sample["row_source_field_matches"], sample["dialog_source_field_matches"]],
                "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
    return result


def _same_document_source_counts(tables, source_samples, table_map, private_tables):
    require(type(tables) is list and len(tables) <= 64, "DASHBOARD_SAME_DOCUMENT_TABLE_SCOPE")
    observed = {}
    for table in tables:
        require(type(table) is dict and set(table) == {"table_id", "visible", "rows", "pager"} and
                type(table["table_id"]) is str and table["table_id"] not in observed and
                table["visible"] is True and type(table["rows"]) is list and len(table["rows"]) <= 10 and
                type(table["pager"]) is str, "DASHBOARD_SAME_DOCUMENT_TABLE_SCOPE")
        rows = table["rows"]
        require(all(type(r) is dict and set(r) == {"row_id", "visible"} and r["visible"] is True and
                    type(r["row_id"]) is str and bool(r["row_id"]) for r in rows) and
                len({r["row_id"] for r in rows}) == len(rows), "DASHBOARD_SAME_DOCUMENT_TABLE_SCOPE")
        observed[table["table_id"]] = table
    all_ids = [r["row_id"] for t in tables for r in t["rows"]]
    require(len(all_ids) == len(set(all_ids)), "DASHBOARD_SAME_DOCUMENT_TABLE_SCOPE")
    samples = 0
    for sample_id, table_id in table_map.items():
        sample = source_samples[sample_id]
        n, total = sample["sampled_rows"], sample["total_rows"]
        table = observed.get(table_id)
        require(type(table) is dict and type(n) is int and type(total) is int and
                0 <= total and n == min(10, total) and n == len(table["rows"]),
                "DASHBOARD_SAME_DOCUMENT_SOURCE_DENOMINATOR")
        range_text = f"1–{n}" if n else "0"
        total_text = f"{total:,}".replace(",", ".")
        require(table["pager"] == f"{range_text} de {total_text}",
                "DASHBOARD_SAME_DOCUMENT_SOURCE_DENOMINATOR")
        if private_tables is not None:
            require([r["row_id"] for r in table["rows"]] == [r["row_id"] for r in private_tables[table_id]],
                    "DASHBOARD_SAME_DOCUMENT_SOURCE_IDENTITY")
        samples += n
    return len(tables), len(all_ids), samples


def audit_same_document(browser, case_receipt, raw, expected, *, private_tables=None, deadline):
    """Observe the same bounded source-render bytes, not a second live GET.

    Fresh contexts may load exactly one intercepted document each. Existing
    modal checks are reused. Missing private plans/other tables remain unknown.
    """
    case = case_receipt.get("case") if type(case_receipt) is dict else None
    result = {"schema": SAME_DOCUMENT_SCHEMA, "case": None, "state": "NO_VERIFICADO",
              "reason": "DASHBOARD_SAME_DOCUMENT_UNAVAILABLE", "viewports": [],
              "independent_browser_fields_state": "NO_VERIFICADO", "source_scope_complete": False,
              "universal_sql_state": "NO_VERIFICADO", "runtime_binding_state": "NO_VERIFICADO",
              "admission_authority": False, "read_only": True}
    try:
        require(case in _postflight_case_ids(), "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
        result["case"] = case
        _case_json(case_receipt, case, expected["source_sha"], expected["source_tree"])
        if case_receipt["state"] != "OBSERVED":
            require(raw is None and private_tables is None, "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
            return result
        if raw is None and private_tables is None:
            result["reason"] = "DASHBOARD_SAME_DOCUMENT_WIRE_DOCUMENT_UNAVAILABLE"
            return result
        digest = case_receipt["digests"]["document_sha256"]
        require(type(raw) is bytes and 0 < len(raw) <= BODY_LIMIT and
                hashlib.sha256(raw).hexdigest() == digest, "DASHBOARD_SAME_DOCUMENT_DIGEST")
        plan = _same_document_plan(case)
        require(type(plan) is dict and plan.get("case") == case and plan.get("source_scope_complete") is False
                and plan.get("route") == case_receipt.get("route") and type(plan.get("sample_tables")) is dict, "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
        source_samples = {s["sample_id"]: s for s in case_receipt["samples"]
                          if s["sample_kind"] == "TABLE_ROW_DIALOG"}
        table_map = plan["sample_tables"]
        require(set(table_map) == set(source_samples) and len(set(table_map.values())) == len(table_map),
                "DASHBOARD_SAME_DOCUMENT_SOURCE_SCOPE")
        source_facts = _private_source_facts(private_tables, source_samples, table_map)
        first_snapshot = None
        result.update(document_sha256=digest, capture_sha256=case_receipt["digests"]["capture_sha256"],
                      source_sha=expected["source_sha"], source_tree=expected["source_tree"],
                      route=plan["route"], variant=plan["variant"])
        for name, viewport in (("desktop", {"width":1440,"height":900}),
                               ("tablet", {"width":800,"height":1100})):
            require(time.monotonic() < deadline, "DASHBOARD_SAME_DOCUMENT_DEADLINE")
            context = browser.new_context(viewport=viewport, service_workers="block", accept_downloads=False)
            traffic = Counter()
            def restrict(route):
                req = route.request
                if not traffic["served"] and req.method == "GET" and req.url == SAME_DOCUMENT_URL and req.is_navigation_request():
                    traffic["served"] += 1
                    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=raw,
                                  headers={"Cache-Control":"no-store",
                                           "Content-Security-Policy":"default-src 'none'; script-src 'unsafe-inline'; "
                                           "style-src 'unsafe-inline'; img-src data:; connect-src 'none'; "
                                           "base-uri 'none'; form-action 'none'; frame-src 'none'; object-src 'none'"})
                else:
                    traffic["blocked"] += 1
                    route.abort()
            try:
                context.route("**/*", restrict)
                context.route_web_socket("**/*", lambda ws: ws.close())
                page = context.new_page()
                page.on("pageerror", lambda _error: traffic.update(("errors",)))
                page.set_default_timeout(1200)
                timeout = 8000 if deadline == float("inf") else min(8000, max(1, int((deadline-time.monotonic())*1000)))
                response = page.goto(SAME_DOCUMENT_URL, wait_until="domcontentloaded", timeout=timeout)
                require(response is not None and response.ok and response.url == page.url == SAME_DOCUMENT_URL and
                        traffic["served"] == 1 and hashlib.sha256(response.body()).hexdigest() == digest and
                        not traffic["errors"],
                        "DASHBOARD_SAME_DOCUMENT_RESPONSE")
                tables = _same_document_tables(page)
                count, rows, samples = _same_document_source_counts(tables, source_samples, table_map, private_tables)
                require(first_snapshot is None or tables == first_snapshot, "DASHBOARD_SAME_DOCUMENT_VIEWPORT_DRIFT")
                first_snapshot = tables
                proof = audit_row_details(page, deadline, source_facts=source_facts)
                require(dashboard_table_details_complete(proof) and proof["available"] == rows and
                        len(proof["table_coverage"]["tables"]) == count and not traffic["errors"] and
                        page.url == SAME_DOCUMENT_URL and _same_document_tables(page) == tables,
                        "DASHBOARD_SAME_DOCUMENT_DETAIL_MISMATCH")
                value = {"viewport": name, "document_sha256": digest, "table_count": count,
                         "generic_rows": rows, "details_checked": proof["opened"],
                         "source_table_count":len(table_map), "source_sample_rows":samples,
                         "other_table_count":proof["table_coverage"]["other_tables"],
                         "table_coverage":[{"rows":t["rows"],"details_checked":t["triggers"]}
                                           for t in proof["table_coverage"]["tables"]],
                         "source_samples":[{"sample_id":sample_id, "total_rows":source_samples[sample_id]["total_rows"],
                                            "sampled_rows":source_samples[sample_id]["sampled_rows"]}
                                           for sample_id in table_map],
                         "blocked_requests":traffic["blocked"], "independent_rows":0,
                         "independent_row_fields":0, "independent_dialog_fields":0}
                if source_facts is not None:
                    require(proof["source_rows_matched"] == len(source_facts) == samples and
                            proof["source_row_fields_matched"] == sum(len(f["row_fields"]) for f in source_facts.values()) and
                            proof["source_dialog_fields_matched"] == sum(len(f["detail_fields"]) for f in source_facts.values()),
                            "DASHBOARD_SAME_DOCUMENT_SOURCE_FIELDS")
                    value.update(independent_rows=proof["source_rows_matched"],
                                 independent_row_fields=proof["source_row_fields_matched"],
                                 independent_dialog_fields=proof["source_dialog_fields_matched"])
                result["viewports"].append(value)
            finally:
                context.close()
        result.update(state="OBSERVED", reason=None)
        if source_facts:
            result["independent_browser_fields_state"] = "OBSERVED"
    except Exception as exc:
        # No private values/selectors, exception payloads or HTML in proof.
        reason = str(exc) if isinstance(exc, ValueError) else ""
        result.update(state="BLOQUEADO", reason=reason if re.fullmatch(r"DASHBOARD_SAME_DOCUMENT_[A-Z_]{1,60}", reason)
                      else "DASHBOARD_SAME_DOCUMENT_UNAVAILABLE")
    return result


def capture_menu_timing(proof, header):
    """Only record aggregate durations, never the upstream header or query text."""
    if not isinstance(header, str) or len(header) > 128:
        return
    match = re.fullmatch(r"projection;dur=(\d{1,7}\.\d{2})(?:, store;dur=(\d{1,7}\.\d{2}))?", header)
    if not match:
        return
    total = float(match[1])
    if total > proof["response_ms"] + 1:
        return
    proof["server_projection_ms"] = total
    proof["outside_projection_ms"] = round(max(0, proof["response_ms"] - total), 2)
    if match[2] and float(match[2]) <= total:
        proof["store_query_ms"] = float(match[2])


def click_document(page, link, target, proof):
    # A slow projection must not consume the pointer-action timeout. Listen to
    # the main-frame GET before clicking, then wait for that document to load.
    start = time.monotonic()
    proof["stage"] = "CLICK"
    with page.expect_event("framenavigated", predicate=lambda frame: frame == page.main_frame and frame.url == target,
                           timeout=10_000):
        with page.expect_response(lambda r: r.url == target and r.request.method == "GET"
                                  and r.request.is_navigation_request() and r.request.frame == page.main_frame,
                                  timeout=10_000) as observed:
            link.evaluate("a => a.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'})")
            link.click(timeout=3_000, no_wait_after=True)
            proof["click_ms"] = round((time.monotonic() - start) * 1000)
            proof["stage"] = "GET_RESPONSE"
        response = observed.value
        proof["get_status"] = response.status
        proof["response_ms"] = round((time.monotonic() - start) * 1000)
        capture_menu_timing(proof, getattr(response, "headers", {}).get("server-timing"))
        proof["stage"] = "DOCUMENT_COMMIT"
    # An href may reload the current URL. Only the new main-frame commit is
    # allowed to satisfy this load-state check.
    proof["stage"] = "DOCUMENT"
    page.wait_for_load_state("domcontentloaded", timeout=8_000)
    proof["document_ms"] = round((time.monotonic() - start) * 1000)
    proof["stage"] = "VIEW"
    return response


def menu_document(page, link, target, proof, timeout_error):
    """Retry one timed-out document GET. A direct visit never proves a click."""
    origin = page.url

    def attempt():
        start = time.monotonic()

        def observe(request):
            if (request.method == "GET" and request.url == target and request.is_navigation_request()
                    and request.frame == page.main_frame):
                proof.setdefault("request_ms", round((time.monotonic() - start) * 1000))

        page.on("request", observe)
        try:
            return click_document(page, link, target, proof)
        finally:
            proof["attempt_ms"] = round((time.monotonic() - start) * 1000)
            page.remove_listener("request", observe)

    try:
        return attempt()
    except timeout_error:
        if (proof.get("stage") != "GET_RESPONSE" or "click_ms" not in proof
                or page.url not in (origin, target) or origin == target
                or urlsplit(origin)[:2] != urlsplit(target)[:2]):
            raise
        proof["retry_after"] = {key: proof.pop(key) for key in
                                ("stage", "click_ms", "request_ms", "attempt_ms") if key in proof}
        proof["stage"] = "RESTORE_ORIGIN"
        # Cancel the outstanding navigation and bind the existing locator to
        # the same menu, with identical filters, before a second real click.
        restored = page.goto(origin, wait_until="domcontentloaded", timeout=8_000)
        if (restored is None or restored.status != 200 or restored.url != origin or page.url != origin
                or link.count() != 1 or not link.is_visible()
                or urljoin(origin, link.get_attribute("href") or "") != target):
            raise
        return attempt()


def audit_route(page, base_url, path, view, row):
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout

    target = base_url + path
    selector = "#porota-canonical-nav" if path in PRIMARY_ROUTES else ".subnav"
    navigation = "PRIMARY_MENU" if path in PRIMARY_ROUTES else "SUBMENU"
    if path == HISTORICAL_ANNUAL_PATH:
        if urlsplit(page.url).path != "/analitica/historico":
            page.goto(base_url + "/analitica/historico", wait_until="domcontentloaded", timeout=8_000)
        require(page.locator(".subnav a[href^='/analitica/anual']").count() == 0,
                "DASHBOARD_ANNUAL_TAB_STILL_VISIBLE")
        link = page.locator("#terminal-content").get_by_role(
            "link", name="Abrir análisis anual por instrumento", exact=True)
        navigation = "HISTORICAL_CONTENT_LINK"
    else:
        link = page.locator(selector).get_by_role("link", name=NAVIGATION_LABELS[path], exact=True)
    response = None
    expected_url = target
    row["menu_click_verified"] = False
    matches = link.count()
    if matches == 1 and link.is_visible():
        href = link.get_attribute("href")
        clicked_url = urljoin(page.url, href) if href else ""
        clicked = urlsplit(clicked_url)
        if clicked._replace(query="") == urlsplit(target):
            row["retained_filter_count"] = len(parse_qs(clicked.query, keep_blank_values=True))
            proof = row["menu_event"] = {}
            try:
                response = menu_document(page, link, clicked_url, proof, PlaywrightTimeout)
                expected_url = clicked_url
                row["navigation"] = navigation
            except Error:
                row["menu_navigation_failure"] = "MENU_" + proof["stage"] + "_UNVERIFIED"
        else:
            row["menu_navigation_failure"] = "MENU_LINK_TARGET_OR_VISIBILITY_UNVERIFIED"
    else:
        row["menu_navigation_failure"] = ("MENU_LINK_MISSING" if matches == 0 else
            "MENU_LINK_AMBIGUOUS" if matches > 1 else "MENU_LINK_TARGET_OR_VISIBILITY_UNVERIFIED")
    if response is None:
        row["navigation"] = "DIRECT_FALLBACK"
        response = page.goto(target, wait_until="domcontentloaded", timeout=8_000)
    row["http_status"] = response.status if response is not None else None
    content = page.locator("#terminal-content")
    strip = page.locator("#terminal-header #operational-strip")
    strip_expected = view == ("en-vivo", "resumen")
    checks = {"HTTP": response is not None and response.status == 200,
              "URL": response is not None and response.url == expected_url and page.url == expected_url,
              "PROJECTION": response is not None and response.headers.get("x-porota-projection") == PROJECTION_SCHEMA,
              "VIEW": content.is_visible() and content.get_attribute("data-view") == "/".join(view),
              "PAPER": page.locator("#porota-paper-mode").get_attribute("aria-label") == "MODO SIMULACIÓN PRODUCTIVA",
              "OPERATIONAL_STRIP": (strip.count() == 1 and strip.is_visible()) if strip_expected else strip.count() == 0}
    row["verified"] = all(checks.values())
    if not row["verified"]:
        row["failed_checks"] = [key for key, passed in checks.items() if not passed]
    row["menu_click_verified"] = row["verified"] and row["navigation"] == navigation
    if row["verified"]:
        row["operational_strip_visible"] = strip_expected
        row["menus"] = audit_menus(page, view)
        row["horizontal_overflow_px"] = page.evaluate("() => Math.max(0, document.documentElement.scrollWidth - innerWidth)")
        row["unverified_labels"] = page.locator("body").evaluate(UNKNOWN_AUDIT)


def _filter_navigation(page, control, path, *, search, deadline):
    expires_at = min(deadline, time.monotonic() + 8)

    def timeout_ms():
        return max(1, int((expires_at - time.monotonic()) * 1_000))

    def matches(url):
        location = urlsplit(url)
        values = parse_qs(location.query)
        return location.path == path and (values.get("q") == [search] if search else "q" not in values)

    with page.expect_response(
        lambda response: response.request.is_navigation_request() and response.request.method == "GET"
        and matches(response.url), timeout=timeout_ms(),
    ) as navigated:
        control.click(timeout=timeout_ms(), no_wait_after=True)
    page.wait_for_url(matches, wait_until="domcontentloaded", timeout=timeout_ms())
    return navigated.value.ok


def _audit_next_page(page, link, original_url, row, scope, findings, deadline):
    """Bind the click to its GET. Leave failures red even after restoring the menu."""
    counts = row["controls"]
    counts["pagination"] = "BLOQUEADO"
    proof = row["pagination_event"] = {"stage": "LINK", "restored": False}
    target = urljoin(page.url, link.get_attribute("href") or "")
    parts = urlsplit(target)
    if (parts._replace(query="") != urlsplit(original_url)._replace(query="")
            or parse_qs(parts.query, keep_blank_values=True).get("offset") != ["10"]):
        return
    try:
        response = click_document(page, link, target, proof)
        if not (response.ok and response.url == page.url == target):
            return
        proof["stage"] = "DETAILS"
        findings.append(scope.evaluate(UNKNOWN_AUDIT))
        later_rows = audit_row_details(page, deadline)
        row["later_page_details"] = later_rows
        findings.append(later_rows["unverified_labels"])
        proof["stage"] = "COMPLETE"
    finally:
        # Salidas, Histórico and Anual share a page. Preserve the failing
        # phase without logging request queries, user data or error strings.
        restored = page.goto(original_url, wait_until="domcontentloaded", timeout=8_000)
        proof["restored"] = bool(restored and restored.ok and page.url == original_url)
    if proof["restored"]:
        counts["pagination"] = "CHECKED"


def audit_controls(page, row, deadline):
    from playwright.sync_api import Error

    scope = page.locator("#terminal-content")
    original_url = page.url
    buttons = scope.locator("button[data-detail-dialog]:visible:not(tr[data-row] button)")
    disclosures = scope.locator("details > summary:visible")
    forms = scope.locator("form.filters[method='get']:visible")
    counts = {"non_row_dialogs": buttons.count(), "dialogs_closed_by_button": 0,
              "disclosures": disclosures.count(), "disclosures_checked": 0,
              "filters": forms.count(), "filters_checked": 0, "pagination": "NO_NEXT_PAGE"}
    row["controls"] = counts
    findings = []
    for button in buttons.all():
        if time.monotonic() >= deadline:
            break
        target = button.get_attribute("aria-controls")
        if not target or not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", target):
            continue
        dialog = scope.locator("dialog[id=" + json.dumps(target) + "]")
        try:
            button.click(timeout=1_200)
            if dialog.count() == 1 and dialog.evaluate("d => d.open && d.matches(':modal')"):
                findings.append(dialog.evaluate(UNKNOWN_AUDIT))
                dialog.get_by_role("button", name="Cerrar detalle", exact=True).click(timeout=1_200)
                counts["dialogs_closed_by_button"] += int(not dialog.evaluate("d => d.open"))
        except Error:
            page.keyboard.press("Escape")
    for summary in disclosures.all():
        if time.monotonic() >= deadline:
            break
        parent = summary.locator("xpath=..")
        opened = parent.evaluate("d => d.open")
        try:
            summary.click(timeout=1_200)
            if parent.evaluate("d => d.open") != opened:
                if not opened:
                    findings.append(parent.evaluate(UNKNOWN_AUDIT))
                summary.click(timeout=1_200)
                counts["disclosures_checked"] += int(parent.evaluate("d => d.open") == opened)
        except Error:
            continue
    path = row["path"]
    for form in forms.all():
        if time.monotonic() >= deadline:
            break
        row["filter_stage"] = "APPLY"
        search = "RC6_AUDIT_FILTER"
        form.locator("input[name='q']").fill(search)
        began = time.monotonic()
        apply = form.get_by_role("button", name=re.compile(r"^Aplicar (?:período y )?filtros$"))
        if (not _filter_navigation(page, apply, path, search=search, deadline=deadline)
                or scope.get_attribute("data-view") != "/".join(CANONICAL_PATHS[path])):
            continue
        applied_ms = round((time.monotonic() - began) * 1_000)
        findings.append(scope.evaluate(UNKNOWN_AUDIT))
        row["filter_stage"] = "CLEAR"
        began = time.monotonic()
        clear = scope.get_by_role("link", name=re.compile(r"^(?:Limpiar|Restablecer) filtros$"))
        if _filter_navigation(page, clear, path, search=None, deadline=deadline):
            counts["filters_checked"] += 1
            row.pop("filter_stage")
        row.setdefault("filter_timing", []).append(
            {"apply_ms": applied_ms, "clear_ms": round((time.monotonic() - began) * 1_000)})
    next_page = scope.get_by_role("link", name="Mostrar 10 más", exact=True).first
    if next_page.count():
        _audit_next_page(page, next_page, original_url, row, scope, findings, deadline)
    row["controls_unverified_labels"] = unknown_rollup(findings)


def audit_selected_identity(page, base_url, deadline):
    page.goto(base_url + "/instrumentos/mercado", wait_until="domcontentloaded", timeout=8_000)
    content = page.locator("#terminal-content")
    selector = content.get_by_role("link", name="Elegir instrumento", exact=True)
    catalog = base_url + "/instrumentos"
    entry = click_document(page, selector, catalog, {})
    require(entry.status == 200 and content.get_attribute("data-view") == "instrumentos/buscador",
            "DASHBOARD_CATALOG_CTA_UNVERIFIED")
    search = content.get_by_role("search")
    search.get_by_role("searchbox").fill("RC6_AUDIT_FILTER")
    require(_filter_navigation(page, search.get_by_role("button", name="Buscar en el catálogo"),
                               "/instrumentos", search="RC6_AUDIT_FILTER", deadline=deadline), "DASHBOARD_CATALOG_SEARCH_FAILED")
    require(_filter_navigation(page, search.get_by_role("link", name="Ver catálogo completo"),
                               "/instrumentos", search=None, deadline=deadline), "DASHBOARD_CATALOG_CLEAR_FAILED")
    button = page.locator("#terminal-content tr[data-row]").filter(
        has=page.locator("dialog a[href^='/instrumentos/ficha?identity=']")).locator("button[data-detail-dialog]").first
    if not button.count():
        return {"state": "BLOQUEADO", "reason": "CATALOG_NO_SELECTABLE_IDENTITY", "routes": []}
    button.click(timeout=2_000)
    table_row = button.locator("xpath=ancestor::tr[1]")
    cells = table_row.locator("td[data-label='Aptitud de catálogo']")
    list_aptitude = cells.inner_text().strip() if cells.count() == 1 else None
    list_reason = page.locator("dialog[open] dl.facts > div").filter(
        has=page.locator("dt", has_text=re.compile(r"^Motivo de aptitud$")))
    reason = list_reason.locator("dd").inner_text().strip() if list_reason.count() == 1 else None
    link = page.locator("dialog[open] a[href^='/instrumentos/ficha?identity=']").first
    if not link.count():
        return {"state": "BLOQUEADO", "reason": "CATALOG_ROW_WITHOUT_EXACT_IDENTITY", "routes": []}
    selected_url = urljoin(page.url, link.get_attribute("href"))
    require(urlsplit(selected_url)._replace(query="") == urlsplit(catalog + "/ficha"), "DASHBOARD_SELECTION_LINK_INVALID")
    selected = click_document(page, link, selected_url, {})
    identity = parse_qs(urlsplit(page.url).query).get("identity", [])
    keys = json.loads(identity[0]) if len(identity) == 1 else None
    require(selected.status == 200 and isinstance(keys, list) and len(keys) == 5
            and all(isinstance(key, str) and key for key in keys), "DASHBOARD_SELECTION_INVALID")
    routes, findings = [], []
    catalog_detail = None
    for tab in ("ficha", "mercado", "contrato", "evidencia"):
        path = "/instrumentos/" + tab
        link = page.locator(".subnav").get_by_role("link", name=NAVIGATION_LABELS[path], exact=True)
        target = urljoin(page.url, link.get_attribute("href"))
        target_parts = urlsplit(target)
        require(target_parts._replace(query="") == urlsplit(base_url + path)
                and parse_qs(target_parts.query).get("identity") == identity, "DASHBOARD_SELECTED_LINK_LOST_IDENTITY")
        response = click_document(page, link, target, {})
        require(response.status == 200 and response.headers.get("x-porota-projection") == PROJECTION_SCHEMA
                and content.get_attribute("data-view") == "instrumentos/" + tab,
                "DASHBOARD_SELECTED_ROUTE_FAILED")
        if tab == "ficha":
            require(content.get_by_role("heading", name="Identidad canónica", exact=True).is_visible(),
                    "DASHBOARD_EXACT_IDENTITY_NOT_PROJECTED")
            fields = content.locator(".panel > dl.facts > div")
            aptitude = fields.filter(has=page.locator("dt", has_text=re.compile(r"^Aptitud de catálogo$")))
            detail_reason = fields.filter(has=page.locator("dt", has_text=re.compile(r"^Motivo de aptitud$")))
            catalog_detail = bool(list_aptitude and reason and aptitude.count() == 1
                and detail_reason.count() == 1 and aptitude.locator("dd").inner_text().strip() == list_aptitude
                and detail_reason.locator("dd").inner_text().strip() == reason)
            require(catalog_detail, "DASHBOARD_CATALOG_STATE_OR_REASON_MISMATCH")
        findings.append(content.evaluate(UNKNOWN_AUDIT))
        rows = audit_row_details(page, deadline)
        findings.append(rows["unverified_labels"])
        controls = {"path": path}
        audit_controls(page, controls, deadline)
        findings.append(controls["controls_unverified_labels"])
        routes.append({"path": path, "details": rows, "controls": controls["controls"]})
    back = page.locator(".subnav").get_by_role("link", name="Buscador", exact=True)
    target = urljoin(page.url, back.get_attribute("href"))
    require(urlsplit(target)._replace(query="") == urlsplit(catalog)
            and parse_qs(urlsplit(target).query).get("identity") == identity
            and click_document(page, back, target, {}).status == 200, "DASHBOARD_CATALOG_RETURN_LOST_IDENTITY")
    cleared = click_document(page, search.get_by_role("link", name="Ver catálogo completo"), catalog, {})
    require(cleared.status == 200 and page.url == catalog and content.get_attribute("data-view") == "instrumentos/buscador",
            "DASHBOARD_CATALOG_FULL_SCOPE_FAILED")
    return {"state": "CHECKED", "routes": routes, "catalog_search_and_return": True,
            "catalog_state_and_reason_match": catalog_detail,
            "unverified_labels": unknown_rollup(findings)}


def _assert_retired_campaign_link_absent(navigation, expect):
    expect(navigation.get_by_role("link", name="Recibos M0 a M11", exact=True)).to_have_count(0)


def audit_learning_receipts(page, base_url, receipt, *, installed=False):
    from playwright.sync_api import expect

    learning = receipt["learning_receipts"] = {}
    path = base_url + "/analitica/contrafactuales"
    page.goto(base_url + "/analitica", wait_until="domcontentloaded", timeout=8_000)
    tab = page.locator("nav.subnav").get_by_role("link", name="Aprendizaje", exact=True)
    response = click_document(page, tab, path, learning.setdefault("menu_navigation", {}))
    require(response.status == 200, "DASHBOARD_LEARNING_NAVIGATION_FAILED")
    comparison = page.get_by_role("table", name="Comparación por decisión", exact=True)
    for label in ("Motor actual", "Agresivo", "Conservador"):
        expect(comparison.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
    learning["decision_comparison_visible"] = True
    results = page.locator("#profile-outcomes")
    if results.count():
        count = int(results.get_attribute("data-comparable"))
        learning["profile_comparison"] = {"session": results.get_attribute("data-session"),
                                          "comparable": count,
                                          "panels": results.locator("[data-comparison-profile]").count()}
        if count:
            for role in ("aggressive", "balanced", "conservative"):
                require(results.locator(f"[data-comparison-profile='{role}']").count() > 0,
                        "DASHBOARD_PROFILE_SUMMARY_INCOMPLETE")
            expect(comparison.get_by_role("columnheader", name="Balanceado", exact=True)).to_be_visible()
    navigation = page.get_by_role("navigation", name="Aprendizaje", exact=True)
    links = navigation.get_by_role("link").all()
    urls = [item.get_attribute("href") for item in links]
    require(len(set(urls)) == len(urls) == 5 and navigation.locator("a[aria-current=page]").count() == 1,
            "DASHBOARD_LEARNING_DUPLICATE_LINKS")
    learning["distinct_sections"] = len(urls)
    returns = navigation.get_by_role("link", name="Rendimiento real", exact=True)
    response = click_document(page, returns, path + "?channel=rendimiento", learning.setdefault("returns_navigation", {}))
    require(response.status == 200, "DASHBOARD_LEARNING_RETURNS_NAVIGATION_FAILED")
    expect(page.get_by_role("heading", name="Rendimiento real", exact=True)).to_be_visible()
    month = page.get_by_label("Mes de rendimiento")
    expect(month).to_have_attribute("min", "2026-11")
    max_month = month.get_attribute("max") or ""
    require(re.fullmatch(r"\d{4}-\d\d", max_month), "DASHBOARD_LEARNING_MONTHLY_CUT_INVALID")
    if installed or max_month >= "2026-11":
        november = page.get_by_role("article").filter(has=page.get_by_role("heading", name="Noviembre 2026", exact=True))
        for label in ("IPC nacional INDEC", "Estimación REM BCRA", "Win rate"):
            expect(november.get_by_text(label, exact=True)).to_be_visible()
        learning["november_return_benchmarks_visible"] = True
    else:
        learning["monthly_fixture_cut"] = max_month

    # The former campaign channels are intentionally absent. The remaining
    # learning routes are verified without consulting any campaign publisher.
    _assert_retired_campaign_link_absent(navigation, expect)


def audit_analytics_history(page, base_url, receipt):
    from playwright.sync_api import expect

    path = base_url + "/analitica"
    observed = receipt["analytics_history"] = {}
    page.goto(path, wait_until="domcontentloaded", timeout=8_000)
    link = page.get_by_role("link", name="Ver salidas de este período", exact=True)
    href = link.get_attribute("href")
    filters = parse_qs(urlsplit(href).query)
    require(urlsplit(href).path == "/analitica/salidas" and {"desde", "hasta"} <= filters.keys(),
            "DASHBOARD_PERFORMANCE_PERIOD_UNVERIFIED")
    response = click_document(page, link, urljoin(base_url, href), observed.setdefault("period_exits", {}))
    require(response.ok, "DASHBOARD_PERIOD_EXITS_FAILED")
    expect(page.get_by_label("Desde ART")).to_have_value(filters["desde"][0])
    expect(page.get_by_label("Hasta ART")).to_have_value(filters["hasta"][0])
    page.goto(path + "/historico", wait_until="domcontentloaded", timeout=8_000)
    link = page.get_by_role("link", name="Consultar historial de cierres PAPER", exact=True)
    response = click_document(page, link, path + "/salidas", observed.setdefault("historical_exits", {}))
    require(response.ok, "DASHBOARD_HISTORICAL_EXITS_FAILED")
    expect(page.get_by_role("heading", name="Salidas factuales PAPER", exact=True)).to_be_visible()


def audit_cash_receipts(page, base_url, receipt):
    from playwright.sync_api import expect

    path = base_url + "/riesgo"
    page.goto(path, wait_until="domcontentloaded", timeout=8_000)
    observations = receipt["cash_ledger"] = {}
    balances = page.get_by_role("table", name="Patrimonio y caja PAPER por moneda", exact=True)
    for label in ("Patrimonio PAPER", "Caja disponible", "Cobros a liquidar", "Corte del ledger"):
        expect(balances.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
    link = page.get_by_role("link", name="Ver recibos ARS", exact=True)
    response = click_document(page, link, path + "?caja=cobros&currency=ARS", observations.setdefault("ars_receipts", {}))
    require(response.ok, "DASHBOARD_CASH_RECEIPTS_FAILED")
    expect(page.get_by_label("Fecha de venta ART", exact=True)).to_be_visible()
    sales = page.get_by_role("table", name="Cobros de ventas PAPER", exact=True)
    for label in ("Fecha hábil esperada", "Disponibilidad modelada PAPER", "Estado al corte"):
        expect(sales.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
    observations["receipt_clocks_visible"] = True


# The historical source menu is not the current catalogue or a SQL ledger.
# This independent plan uses the pinned record's row grain, selected direct
# source fields and source URLs, never the renderer's _references generator.
FAMILY_SOURCE_TARGET = "/trading?family_view=fuentes"
FAMILY_SOURCE_LABELS = {"ACCIONES":"Acciones","CEDEARS":"CEDEARs","BONOS":"Bonos","LETRAS":"Letras",
    "OBLIGACIONES":"Obligaciones negociables","ETFS":"ETFs","OPCIONES":"Opciones","FUTUROS":"Futuros",
    "CAUCIONES":"Cauciones","FCI":"FCI"}
FAMILY_SOURCE_FIRST_PAGE_SECONDS = 30


def family_source_plan():
    from rc6_multisource_discovery import (FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256,
                                           dated_family_source_record)
    record=dated_family_source_record(FAMILY_SOURCE_RECORD,FAMILY_SOURCE_RECORD_SHA256)
    data=record["families"]
    require(set(data)==set(FAMILIES)==set(FAMILY_SOURCE_LABELS),"DASHBOARD_FAMILY_SOURCE_RECORD")
    plan={family:[] for family in FAMILY_SOURCE_LABELS}

    def add(family,name,fact,detail=(),links=()):
        require(type(name) is str and bool(name.strip()) and
                all(type(part) is str and bool(part.strip()) for part in (*fact,*detail,*links)),
                "DASHBOARD_FAMILY_SOURCE_RECORD")
        plan[family].append((name,tuple(fact),tuple(detail),tuple(links)))

    def quote(family,identity,facts,source_urls,detail=()):
        symbol,contract,venue,currency,term=identity
        require(contract==family,"DASHBOARD_FAMILY_SOURCE_RECORD")
        add(family,f"{symbol} · {term}",(venue,currency,*facts),detail,source_urls)

    a=data["ACCIONES"]
    quote("ACCIONES",a["variant_sample"],(f"{a['quote']['display_units_per_lot']} por lote",),
          (record["runtime_wheel_receipt"]["url"],),("sin publicar la hora nativa del libro",))
    programs=data["CEDEARS"]["programs"]
    issuers={r[0]:r for r in programs["issuer_exact_symbol_matches"]}
    for symbol,market,ratio in programs["venue_exact_symbol_matches"]:
        parts=[programs["venue_listed_pdf_date"]];links=[programs["venue_listed_pdf"]]
        if symbol in issuers:
            parts.append(issuers[symbol][2]);links.append(programs["issuer_source"])
        add("CEDEARS",symbol,(ratio,market),parts,links)
    for symbol,item in programs["supplemented_exact_tickers"].items():
        link=item.get("venue_source") or item.get("issuer_notice") or item["issuer_source"]
        add("CEDEARS",symbol,(item["ratio"],item["underlying_market"]),(),(link,))
    for family in ("BONOS","LETRAS","OBLIGACIONES","ETFS"):
        d=data[family]
        for variant in d["variants"]:
            facts=[f"{variant['quote']['display_units_per_lot']} por lote"]
            details=["sin publicar la hora nativa del libro"]
            if family=="ETFS":
                links=(d["broker_product"],d["published_broker_tariffs"])
            else:
                facts.append(variant["issuer_maturity_date"]);links=(variant["issuer_source"],)
            quote(family,variant["identity"],facts,links,details)
    options=data["OPCIONES"]["reference"]
    for symbol,underlying,right,strike,_expiry,_paired,bulletin in options["series_observations"]:
        links=[options["listing_and_clearing"]]
        if bulletin:
            links.append(options["venue_series_listings"][bulletin]["url"])
        add("OPCIONES",symbol,(underlying,right,f"ejercicio {strike}"),
            (options["venue_premium_settlement"],options["provider_settlement_label"]),links)
    contract=data["FUTUROS"]["public_contract"]
    add("FUTUROS",contract["code"],(contract["market"],f"{contract['notional_usd']:,}".replace(",",".")),
        (contract["quote_and_settlement_currency"],),(contract["source"],))
    d=data["CAUCIONES"]
    for currency,terms in d["reference_terms"].items():
        for item in terms:
            day="día" if item["days"]==1 else "días"
            add("CAUCIONES",f"{currency} · {item['days']} {day}",
                (str(item["min_amount"]),currency),(item["due_date"][:10],),(d["venue"],))
    d=data["FCI"];ref=d["public_class_reference"]
    for item in ref["sample"]:
        add("FCI",item["class_name"],(str(item["cafci_class_id"]),item["nav_per_unit"],item["nav_effective_date"]),
            (f"{item['settlement_days_reported']} días",),(ref["official_class_page"],))
    # Optional dated IOL+CAFCI comparison narratives use another receipt.
    # The base file only supports the exact symbol, description and currency.
    for item in d["iol_catalog"]:
        add("FCI",item["asset"],(item["description"],item["currency"]))
    require(all(0<len(rows)<=10000 and len({row[0] for row in rows})==len(rows) for rows in plan.values()),
            "DASHBOARD_FAMILY_SOURCE_RECORD")
    return plan


def _family_source_href(family,offset=None):
    require(family in FAMILY_SOURCE_LABELS,"DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
    query=FAMILY_SOURCE_TARGET+"&family="+family
    return query if offset is None else query+"&offset="+str(offset)


def verify_family_inline_page(snapshot,family,specs):
    """Private DOM-versus-record subset; emit only aggregate coverage counts."""
    reason="DASHBOARD_FAMILY_FIRST_PAGE_MISMATCH"
    total=len(specs);n=min(10,total)
    require(family in FAMILY_SOURCE_LABELS and type(snapshot) is dict and
            all(type(snapshot.get(k)) is int and snapshot[k]==1 for k in
                ("section_count","table_count","body_count","pager_count")) and
            snapshot.get("family_heading")==FAMILY_SOURCE_LABELS[family] and
            snapshot.get("headers")==["Instrumento o plazo","Dato comprobado","Detalle y fuente"] and
            type(snapshot.get("row_count")) is int and snapshot["row_count"]==n and n>0 and
            type(snapshot.get("rows")) is list and len(snapshot["rows"])==n,reason)
    pager=snapshot.get("pager_links")
    require(snapshot.get("pager_text")==f"1–{n} de {total:,}".replace(",",".") and
            type(pager) is list and len(pager)==int(total>10),reason)
    if pager:
        link=pager[0]
        require(type(link) is dict and link.get("text")=="Mostrar 10 más"
                and link.get("controls")=="referencias por familia" and type(link.get("href")) is str,reason)
        parsed=urlsplit(link["href"])
        require(parsed.path=="/trading" and not (parsed.netloc or parsed.scheme or parsed.fragment)
                and parse_qs(parsed.query,keep_blank_values=True)=={"family":[family],"family_view":["fuentes"],"offset":["10"]},reason)
    detail_anchors=linked=0
    def norm(value):
        return " ".join(value.split()) if type(value) is str else ""
    for rendered,(name,facts,details,links) in zip(snapshot["rows"],specs[:n]):
        require(type(rendered) is dict and type(rendered.get("cells")) is int and rendered["cells"]==3 and rendered.get("visible") is True and
                rendered.get("labels")==["row","Dato comprobado","Detalle y fuente"] and
                type(rendered.get("dialogs")) is int and rendered["dialogs"]==0 and
                norm(rendered.get("name"))==norm(name) and bool(norm(rendered.get("fact"))) and
                bool(norm(rendered.get("detail"))) and type(rendered.get("links")) is list and
                type(rendered.get("link_count")) is int and rendered["link_count"]==len(rendered["links"])<=32 and
                all(type(link) is str for link in rendered["links"]),reason)
        require(all(norm(v) in norm(rendered["fact"]) for v in facts) and
                all(norm(v) in norm(rendered["detail"]) for v in details) and
                all(rendered["links"].count(v)==1 for v in links),reason)
        detail_anchors+=bool(details);linked+=bool(links)
    return {"state":"OBSERVED","total":total,"sampled":n,"identity_matches":n,"inline_details_checked":n,
            "source_fact_anchor_rows":n,"source_detail_anchor_rows":detail_anchors,
            "source_link_anchor_rows":linked,"detail_mode":"INLINE_HISTORICAL_REFERENCE",
            "full_source_field_parity":"NO_VERIFICADO","sql_reconciliation_state":"NO_VERIFICADO",
            "admission_authority":False}


FAMILY_INLINE_SNAPSHOT = r"""() => {
    const text = el => {
        const t=(el?.textContent || '').replace(/\s+/g,' ').trim();
        return t.length <= 8192 ? t : null;
    };
    const panels=[...document.querySelectorAll('#terminal-content section.panel')]
        .filter(p=>text(p.querySelector(':scope > h2'))==='Fuentes por familia · evidencia histórica');
    const result={section_count:panels.length};
    if(panels.length!==1) return result;
    const panel=panels[0], tables=[...panel.querySelectorAll(':scope > table')];
    result.table_count=tables.length;
    if(tables.length!==1) return result;
    const table=tables[0], bodies=[...table.tBodies], rows=[...table.querySelectorAll(':scope > tbody > tr')];
    const pagers=[...panel.querySelectorAll(':scope > nav[aria-label="Paginación de referencias por familia"]')];
    const visible=el=>!!el && el.getClientRects().length>0 && getComputedStyle(el).visibility==='visible';
    Object.assign(result,{family_heading:text(panel.querySelector(':scope > h3')),
        headers:[...table.querySelectorAll(':scope > thead th')].slice(0,4).map(text),
        body_count:bodies.length,row_count:rows.length,pager_count:pagers.length,
        pager_text:text(pagers[0]?.querySelector(':scope > span')),
        pager_links:[...(pagers[0]?.querySelectorAll(':scope > a') || [])].slice(0,3).map(a=>({
            text:text(a),href:a.getAttribute('href'),controls:a.getAttribute('aria-controls')
        })),rows:rows.slice(0,11).map(r=>{
            const c=[...r.cells];
            return {cells:c.length,name:text(c[0]),fact:text(c[1]),detail:text(c[2]),
                labels:[c[0]?.getAttribute('scope'),...c.slice(1,4).map(x=>x.getAttribute('data-label'))],
                link_count:c[2]?.querySelectorAll('a').length || 0,
                links:[...(c[2]?.querySelectorAll('a') || [])].slice(0,32).map(a=>a.getAttribute('href')),
                visible:c.length===3 && c[0].tagName==='TH' && c[1].tagName==='TD' && c[2].tagName==='TD'
                    && c.every(visible),
                dialogs:r.querySelectorAll('dialog,button[data-detail-dialog]').length};
        })});
    return result;
}"""


def _family_remaining_ms(deadline,maximum=8000):
    available=int((deadline-time.monotonic())*1000)
    if available<=0:
        raise TimeoutError("DASHBOARD_FAMILY_SOURCE_BUDGET")
    return min(maximum,available)


def audit_family_first_pages(sample,base_url,destinations,deadline):
    """Bound extra read-only family observations within the existing session."""
    from playwright.sync_api import Error as BrowserError
    from rc6_multisource_discovery import FAMILY_SOURCE_RECORD_SHA256
    result={"schema":"rc6.family-historical-first-page-browser.v1","state":"NO_VERIFICADO",
            "reason":"DASHBOARD_FAMILY_SOURCE_BUDGET","source_kind":"IMMUTABLE_HISTORICAL_FILE",
            "source_record_sha256":FAMILY_SOURCE_RECORD_SHA256,"expected_families":len(FAMILIES),
            "observed_families":0,"sql_reconciliation_state":"NO_VERIFICADO",
            "full_source_field_parity":"NO_VERIFICADO","admission_authority":False,
            "families":{family:{"state":"NO_VERIFICADO"} for family in FAMILY_SOURCE_LABELS}}
    try:
        plan=family_source_plan()
    except (ValueError,OSError,KeyError,TypeError):
        result["reason"]="DASHBOARD_FAMILY_SOURCE_RECORD"
        return result
    deadline=min(deadline,time.monotonic()+FAMILY_SOURCE_FIRST_PAGE_SECONDS)
    for family,label in FAMILY_SOURCE_LABELS.items():
        view=result["families"][family]
        try:
            href=destinations.get(label)
            require(href==_family_source_href(family),"DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
            url=base_url+href
            response=sample.goto(url,wait_until="domcontentloaded",timeout=_family_remaining_ms(deadline))
            if not response or not response.ok:
                result["reason"]="DASHBOARD_FAMILY_SOURCE_UNAVAILABLE"
                break
            require(sample.url==url,"DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
            for viewport,size in (("desktop",{"width":1440,"height":900}),("tablet",{"width":800,"height":1100})):
                _family_remaining_ms(deadline)
                sample.set_viewport_size(size)
                measured=verify_family_inline_page(sample.evaluate(FAMILY_INLINE_SNAPSHOT),family,plan[family])
                require(sample.url==url,"DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
                _family_remaining_ms(deadline)
                view[viewport]=measured
            view["state"]="OBSERVED"
            result["observed_families"]+=1
        except (TimeoutError,BrowserError):
            result["reason"]="DASHBOARD_FAMILY_SOURCE_BUDGET_OR_UNAVAILABLE"
            break
        except (ValueError,TypeError,KeyError):
            view["state"]="BLOQUEADO"
            result.update(state="BLOQUEADO",reason="DASHBOARD_FAMILY_FIRST_PAGE_MISMATCH")
            break
    if result["observed_families"]==len(FAMILIES):
        result.update(state="OBSERVED",reason=None)
    return result


def audit_family_sources(page, base_url, *, deadline):
    from playwright.sync_api import expect

    menu = page.get_by_role("link", name="Fuentes por familia", exact=True)
    target = "/trading?family_view=fuentes"
    expect(menu).to_have_attribute("href", target, timeout=_family_remaining_ms(deadline,5000))
    checks = {}
    sample = page.context.new_page()
    try:
        response = sample.goto(base_url + target, wait_until="domcontentloaded", timeout=_family_remaining_ms(deadline))
        require(response is not None and response.ok, "DASHBOARD_FAMILY_SOURCES_UNAVAILABLE")
        choices = sample.get_by_role("navigation", name="Elegir familia", exact=True).get_by_role("link")
        links=choices.all()
        destinations = {link.inner_text(timeout=_family_remaining_ms(deadline,5000)):
                        link.get_attribute("href",timeout=_family_remaining_ms(deadline,5000)) for link in links}
        require(len(links)==len(FAMILIES) and destinations=={label:_family_source_href(family)
                for family,label in FAMILY_SOURCE_LABELS.items()}, "DASHBOARD_FAMILY_SOURCE_MENU_INCOMPLETE")
        for label, family, query, key, fact, source in (
            ("CEDEARs", "CEDEARS", "XLU", "XLU", "15:1 CEDEARs por subyacente", "Fuente del programa"),
            ("Opciones", "OPCIONES", "GFGC2400DI", "GFGC2400DI", "ejercicio 2400", "Aviso BYMA 19046"),
            ("FCI", "FCI", "3697", "IOL Cash Management - Clase A", "12.769453 ARS al 2026-12-03", "Clase CAFCI"),
        ):
            href = destinations.get(label)
            require(href == target + "&family=" + family, "DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
            response = sample.goto(base_url + href + "&q=" + query, wait_until="domcontentloaded", timeout=_family_remaining_ms(deadline))
            require(response is not None and response.ok, "DASHBOARD_FAMILY_SOURCE_SEARCH_FAILED")
            row = sample.locator("tr").filter(has=sample.get_by_role("rowheader", name=key, exact=True))
            expect(row).to_contain_text(fact,timeout=_family_remaining_ms(deadline,5000))
            expect(row.get_by_role("link", name=source, exact=True)).to_be_visible(timeout=_family_remaining_ms(deadline,5000))
            checks[family] = key
            if family == "FCI":
                candidate = sample.locator("tr").filter(has=sample.get_by_role("rowheader", name="IOLCAMA", exact=True))
                expect(candidate).to_contain_text("Dos cierres coinciden con IOL Cash Management - Clase A",timeout=_family_remaining_ms(deadline,5000))
                expect(candidate).to_contain_text("CAFCI 3697",timeout=_family_remaining_ms(deadline,5000))
                expect(candidate).to_contain_text("12.769453 el 2026-12-03",timeout=_family_remaining_ms(deadline,5000))
                expect(candidate).to_contain_text("12.815083 el 2026-12-04",timeout=_family_remaining_ms(deadline,5000))
                expect(candidate.get_by_role("link", name="Conciliación IOL y CAFCI", exact=True)).to_be_visible(timeout=_family_remaining_ms(deadline,5000))
                checks["IOLCAMA"] = "CAFCI_3697_TWO_DATED_NAVS"
        checks["canonical_first_pages"]=audit_family_first_pages(sample,base_url,destinations,deadline)
    finally:
        sample.close()
    return checks


RETIRED_PRESENTATION = {
    "/trading?family_view=shadow": 410,
    "/trading?family_view=motores": 410,
    "/universo/familias?family_view=shadow": 410,
    "/universo/familias?family_view=motores": 410,
    "/analitica/experimentos": 404,
    "/riesgo/event-risk": 404,
    "/validacion": 404,
    "/sistema/validacion": 404,
    "/analitica/contrafactuales?channel=receipts": 410,
    "/analitica/contrafactuales?channel=receipt-history": 410,
}


def audit_paper_only_navigation(page, base_url):
    """Require negative evidence for the removed UI; no producer query is made."""
    from playwright.sync_api import expect

    checks = {}
    sample = page.context.new_page()
    try:
        for path, expected in RETIRED_PRESENTATION.items():
            response = sample.goto(base_url + path, wait_until="domcontentloaded", timeout=8_000)
            require(response is not None and response.status == expected,
                    "DASHBOARD_RETIRED_PRESENTATION_ROUTE_REACHABLE")
            checks[path] = response.status
        for path in ("/trading", "/universo/familias", "/analitica/contrafactuales", "/sistema/workers", "/sistema/evidencia"):
            response = sample.goto(base_url + path, wait_until="domcontentloaded", timeout=8_000)
            require(response is not None and response.ok, "DASHBOARD_PAPER_ONLY_PRESENTATION_UNAVAILABLE")
            expect(sample.locator("#porota-paper-mode")).to_contain_text("PAPER ONLY")
            expect(sample.locator("a[href*='family_view=shadow'],a[href*='family_view=motores'],"
                                  "a[href='/analitica/experimentos'],a[href='/riesgo/event-risk'],a[href='/validacion'],a[href='/sistema/validacion'],a[href*='channel=receipts'],a[href*='channel=receipt-history']")).to_have_count(0)
    finally:
        sample.close()
    return checks


def source_evidence(page, base_url, kind, stamp=""):
    reply = page.request.get(base_url + SEMANTIC_PATH + "?" + urlencode({"kind": kind, **({"at": stamp} if stamp else {})}),
                             timeout=15_000)
    require(reply.ok, "DASHBOARD_DIRECT_SOURCE_READ_FAILED")
    value = reply.json()
    require(isinstance(value, dict) and bool(value), "DASHBOARD_DIRECT_SOURCE_RECEIPT_MISSING")
    return value


def _read_postflight_wire(base_url, case, *, kind, limit):
    require(case in _postflight_case_ids(), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    origin = urlsplit(base_url)
    require(origin.scheme == "http" and type(origin.port) is int and 0 < origin.port <= 65535
            and origin.netloc == f"127.0.0.1:{origin.port}" and not origin.path
            and not origin.query and not origin.fragment, "DASHBOARD_POSTFLIGHT_TUNNEL_REQUIRED")
    require(kind in (POSTFLIGHT_KIND, SAME_DOCUMENT_KIND), "DASHBOARD_POSTFLIGHT_CASE_SCOPE")
    target = SEMANTIC_PATH + "?" + urlencode({"kind": kind, "case_id": case})
    conn = HTTPConnection("127.0.0.1", origin.port, timeout=15)
    try:
        conn.request("GET", target, headers={"Cache-Control": "no-cache"})
        reply = conn.getresponse()
        headers = reply.getheaders()
        lengths = [value for name, value in headers if name.lower() == "content-length"]
        types = [value for name, value in headers if name.lower() == "content-type"]
        size = lengths[0] if len(lengths) == 1 else ""
        require(reply.status == 200 and types == ["application/json"]
                and not any(name.lower() == "transfer-encoding" for name, _ in headers)
                and re.fullmatch(r"[1-9][0-9]{0,6}", size) and int(size) <= limit,
                "DASHBOARD_POSTFLIGHT_CASE_UNVERIFIED")
        raw = reply.read(limit + 1)
        require(len(raw) == int(size), "DASHBOARD_POSTFLIGHT_CASE_SIZE")
        return raw
    finally:
        conn.close()


def read_bounded_postflight_case(base_url, case, expected):
    return _decode_case(_read_postflight_wire(base_url, case, kind=POSTFLIGHT_KIND, limit=POSTFLIGHT_CASE_LIMIT),
                        case, expected)


def read_same_document_case(base_url, case, expected):
    return _decode_same_document_wire(_read_postflight_wire(base_url, case, kind=SAME_DOCUMENT_KIND, limit=BODY_LIMIT),
                                      case, expected)


def attach_bounded_postflight(receipt, expected, env, *, browser=None):
    """Separate read-only sessions: keep only each completed verified chunk.

    No changes to browser traversal or SQL scope claims. Partial verified
    case receipts (including financial RED) survive a later failed session.
    The independent host consumer must validate the exact prefix and cases.
    """
    cases_key, transport_key = "trader_bounded_postflight_cases", "trader_bounded_postflight_transport"
    require(cases_key not in receipt and transport_key not in receipt
            and coordinates({**expected, "roles": {"dashboard": expected["dashboard_cid"]}}) == expected
            and all(receipt.get(key) == value for key, value in expected.items())
            and receipt.get("read_only") is True and type(receipt.get("real_orders_sent")) is int
            and receipt["real_orders_sent"] == 0, "DASHBOARD_POSTFLIGHT_COORDINATES")
    rows = []
    document_rows = []
    document_key = "trader_same_document_cases"
    require(browser is None or document_key not in receipt, "DASHBOARD_POSTFLIGHT_COORDINATES")
    document_evidence = {document_key: document_rows} if browser is not None else {}
    transport = {"schema": POSTFLIGHT_SCHEMA, "state": "NO_VERIFICADO",
        "reason": "DASHBOARD_POSTFLIGHT_TRANSPORT_UNAVAILABLE", "read_only": True,
        "verified_sessions": 0, "case_count": 0, **expected,
        "browser_same_document_state": "NO_VERIFICADO", "runtime_binding_state": "NO_VERIFICADO", "admission_authority": False}
    # If the existing browser aggregate has no room even for transport status,
    # leave its contract untouched; absence is an unverified diagnostic.
    try:
        initial = encode_dashboard_receipt({**receipt, cases_key: rows, transport_key: transport, **document_evidence})
    except ValueError:
        return
    receipt.update({cases_key: rows, transport_key: transport, **document_evidence})
    size = len(initial)
    browser_deadline = time.monotonic() + PROXY_SECONDS - 25
    try:
        all_cases = _postflight_case_ids()
        for offset in range(0, len(all_cases), POSTFLIGHT_CHUNK):
            chunk = all_cases[offset:offset + POSTFLIGHT_CHUNK]
            # Reserve the maximum encoded size of the whole next chunk before
            # starting it, plus JSON delimiters and fixed metadata growth.
            per_case = POSTFLIGHT_CASE_LIMIT + (4096 if browser is not None else 4)
            if size + len(chunk) * per_case + 1024 > DASHBOARD_RECEIPT_MAX_BYTES:
                transport["reason"] = "DASHBOARD_POSTFLIGHT_RECEIPT_BOUND"
                return
            pending, packets, pending_documents = [], [], []
            options = {"same_document_cases": True} if browser is not None else {}
            with dashboard_tunnel(expected, env, postflight_cases=chunk, **options) as base_url:
                for case in chunk:
                    if browser is None:
                        value = read_bounded_postflight_case(base_url, case, expected)
                    else:
                        value, document, private = read_same_document_case(base_url, case, expected)
                        packets.append((value, document, private))
                    _case_json(value, case, expected["source_sha"], expected["source_tree"])
                    pending.append(value)
            # All private packets are transient; the scheduler lock/tunnel is
            # released before browser work and only sanitized proof is retained.
            if browser is not None:
                for value, document, private in packets:
                    pending_documents.append(audit_same_document(browser, value, document, expected,
                                             private_tables=private, deadline=browser_deadline))
                packets.clear()
            # Exiting the tunnel successfully requires the host's verified
            # finish signal, matching CID and immutable DB identity. Never
            # commit any portion of a failed/incomplete session.
            next_transport = {**transport, "verified_sessions": transport["verified_sessions"] + 1,
                              "case_count": len(rows) + len(pending)}
            next_documents = {document_key: [*document_rows, *pending_documents]} if browser is not None else {}
            size = len(encode_dashboard_receipt({**receipt, cases_key: [*rows, *pending],
                                                  transport_key: next_transport, **next_documents}))
            rows.extend(pending)
            document_rows.extend(pending_documents)
            transport.update(next_transport)
        transport.update(state="OBSERVED", reason=None)
    except Exception:
        # The diagnostic cannot amend the earlier browser observation or expose
        # an exception payload. Keep verified cases and their contradictions.
        transport["reason"] = "DASHBOARD_POSTFLIGHT_TRANSPORT_UNAVAILABLE"


def export_release_reports(base_url, runtime, destination):
    """Preserve the exact producer bytes already attested in runtime.json."""
    details = (runtime.get("release_evidence") or {}).get("details") or {}
    destination = Path(destination)
    require(not destination.is_symlink(), "DASHBOARD_RELEASE_REPORT_OUTPUT_ALIAS")
    destination.mkdir(parents=True, exist_ok=True)
    origin = urlsplit(base_url)
    require(origin.scheme == "http" and origin.hostname == "127.0.0.1" and origin.port,
            "DASHBOARD_RELEASE_REPORT_TUNNEL_REQUIRED")
    exports = {}
    for kind, (filename, _, _, dataset_field) in RELEASE_REPORTS.items():
        expected = (details.get(kind) or {}).get("sha256")
        require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected),
                "DASHBOARD_RELEASE_REPORT_MANIFEST_HASH_MISSING")
        upstream = HTTPConnection(origin.hostname, origin.port, timeout=30)
        try:
            upstream.request("GET", SEMANTIC_PATH + "?" + urlencode({"kind": kind}))
            response = upstream.getresponse()
            raw = response.read(REPORT_LIMIT + 1)
            require(response.status == 200 and hashlib.sha256(raw).hexdigest() == expected,
                    "DASHBOARD_RELEASE_REPORT_MANIFEST_HASH_MISMATCH")
        finally:
            upstream.close()
        value = validate_release_report(raw, kind, expected_sha=runtime["source_sha"], known_at=details.get("known_at"))
        require(not (destination / filename).is_symlink(), "DASHBOARD_RELEASE_REPORT_OUTPUT_ALIAS")
        staged = destination / ("." + filename + "." + uuid4().hex + ".tmp")
        try:
            staged.write_bytes(raw)
            staged.replace(destination / filename)
        finally:
            staged.unlink(missing_ok=True)
        exports[kind] = {"file": "reports/" + filename, "sha256": expected, "bytes": len(raw),
                         "schema": value["schema"], "dataset_id": value[dataset_field], "known_at": value["known_at"]}
    require(len({value["dataset_id"] for value in exports.values()}) == 1,
            "DASHBOARD_RELEASE_REPORT_DATASETS_DIFFER")
    return exports


def validate_fci_receipt_contract(actual, expected):
    for key, field in (("code", "code"), ("state", "state"), ("at", "evaluated_at"),
                       ("native", "native_symbols"), ("ars", "native_ars"), ("mandates", "mandated_classes"),
                       ("unevaluated", "unevaluated_instruments"), ("truncated", "truncated_instruments")):
        require(actual.get(key) == (str(expected[field]) if expected.get(field) is not None else None),
                "DASHBOARD_FCI_SOURCE_VALUES_MISMATCH")
    results = expected.get("instrument_results", [])
    require(len(actual["instruments"]) == len(results), "DASHBOARD_FCI_SOURCE_SYMBOLS_MISMATCH")
    for observed, raw in zip(actual["instruments"], results):
        require(observed["symbol"] == raw["symbol"] and observed["reason"] == raw["code"],
                "DASHBOARD_FCI_SOURCE_REASON_MISMATCH")
        for key in FCI_SOURCE_FIELDS:
            require(observed.get(key) == (str(raw[key]) if raw.get(key) is not None else None),
                    "DASHBOARD_FCI_SOURCE_CLOCKS_MISMATCH")
    if expected.get("paper_policy"):
        require(actual.get("policy") == expected["paper_policy"], "DASHBOARD_FCI_POLICY_VERSION_MISMATCH")


def audit_fci_paper(page, base_url, receipt, *, installed):
    from playwright.sync_api import expect

    ledger = page.locator("[data-fund-ledger]")
    expect(ledger.get_by_role("heading", name="Movimientos de FCI · PAPER", exact=True)).to_be_visible()
    groups = [int(h.get_attribute("data-fund-count")) for h in ledger.locator("[data-fund-count]").all()]
    movements = []
    for row in ledger.locator("[data-fund-movement]").all():
        summary = row.locator("summary")
        summary.click()
        expect(row.locator("dl")).to_be_visible()
        status = row.get_attribute("data-fund-movement")
        symbol = row.get_attribute("data-fund-instrument")
        require(symbol and symbol in summary.inner_text() and "Secuencia" in row.inner_text()
                and ("Efectivo acreditado" in row.inner_text()) == (status == "REDEEMED"),
                "DASHBOARD_FCI_MOVEMENT_INCOHERENT")
        movements.append([symbol, status])
        summary.click()
    if installed:
        require(len(groups) == 2 and len(movements) == sum(min(10, n) for n in groups),
                "DASHBOARD_FCI_DURABLE_MOVEMENT_MISSING")
    receipt["fund_movements"] = {"totals": groups, "opened": movements}
    fund = page.locator("[data-fci-paper]")
    expect(fund.get_by_role("heading", name="FCI · última evaluación PAPER", exact=True)).to_be_visible()
    freshness = fund.get_attribute("data-fci-paper")
    require(freshness in {"FRESH", "STALE", "NO_VERIFICADO"}, "DASHBOARD_FCI_RECEIPT_STATE_INVALID")
    result = {"state": freshness, "code": fund.get_attribute("data-fci-code")}
    if freshness == "NO_VERIFICADO":
        require("recibo" in fund.inner_text().lower(), "DASHBOARD_FCI_MISSING_REASON_ABSENT")
        receipt["fci_paper"] = result
        return
    actual = {key: fund.get_attribute("data-fci-" + key)
              for key in ("code", "state", "at", "native", "ars", "mandates", "unevaluated", "truncated")}
    actual["instruments"] = []
    disclosures = fund.locator("details")
    for detail in disclosures.all():
        detail.locator("summary").click()
        require(detail.get_attribute("open") is not None, "DASHBOARD_FCI_DETAILS_NOT_OPEN")
    for item in fund.locator("[data-fci-symbol]").all():
        symbol, code = item.get_attribute("data-fci-symbol"), item.get_attribute("data-fci-reason")
        require(bool(symbol and code) and code not in item.inner_text(), "DASHBOARD_FCI_UNTRANSLATED_REASON")
        values = {"symbol": symbol, "reason": code}
        details = item.locator("div[data-fci-source],div[data-fci-redemption-known-at],div[data-fci-nav-attempt-at]")
        source = details.first if details.count() else None
        for key in FCI_SOURCE_FIELDS:
            values[key] = source.get_attribute("data-fci-" + key.replace("_", "-")) if source is not None else None
        actual["instruments"].append(values)
    policy = fund.locator("[data-fci-policy]")
    actual["policy"] = policy.get_attribute("data-fci-policy") if policy.count() else None
    if policy.count():
        require("supuestos PAPER" in policy.inner_text() and "reserva mínima" in policy.inner_text(),
                "DASHBOARD_FCI_POLICY_ASSUMPTIONS_MISSING")
    if installed:
        validate_fci_receipt_contract(actual, source_evidence(page, base_url, "fci", actual["at"]))
    for detail in reversed(disclosures.all()):
        detail.locator("summary").click()
    result.update(worker_state=actual["state"], observed_at=actual["at"], native_symbols=actual["native"],
                  native_ars=actual["ars"], symbols=actual["instruments"], policy=actual["policy"],
                  source_values_match=installed)
    receipt["fci_paper"] = result


def navigate(base_url, receipt, *, channel="chrome", installed=False):
    from playwright.sync_api import Error, expect, sync_playwright

    def restrict(route):
        if route.request.method == "GET" and route.request.url.startswith(base_url + "/"):
            route.continue_()
        else:
            route.abort()

    deadline = time.monotonic() + PROXY_SECONDS - 25
    desktop = {"width": 1440, "height": 900}
    tablet = {"width": 800, "height": 1100}
    with sync_playwright() as playwright:
        with playwright.chromium.launch(channel=channel) as browser:
            context = browser.new_context(viewport=desktop, service_workers="block")
            context.route("**/*", restrict)
            page = context.new_page()
            page.set_default_timeout(5_000)
            errors = []
            page.on("pageerror", lambda _error: errors.append(True))
            health = page.goto(base_url + "/health", timeout=10_000)
            require(health is not None and health.ok and health.json().get("status") == "ok", "DASHBOARD_HEALTH_FAILED")
            if installed:
                receipt["daily_hold_plan"] = source_evidence(page, base_url, "daily_hold_plan")
                from scripts.rc6_trader_sql_audit import trader_source_audit_acceptable
                receipt["trader_source_sql_audit"] = source_evidence(page, base_url, "trader_sql_audit")
                require(trader_source_audit_acceptable(receipt["trader_source_sql_audit"], receipt),
                        "DASHBOARD_TRADER_SOURCE_AUDIT_INCONSISTENT")
            page.goto(base_url + "/", wait_until="domcontentloaded", timeout=8_000)
            for path, view in CANONICAL_PATHS.items():
                started = time.monotonic()
                row = {"path": path, "http_status": None, "verified": False, "navigation": "NO_VERIFICADO"}
                receipt["routes"].append(row)
                if started >= deadline - 30:
                    row["reason"] = "DASHBOARD_NAVIGATION_TIMEOUT"
                    continue
                try:
                    audit_route(page, base_url, path, view, row)
                    if row["verified"]:
                        if path in {"/trading", "/universo/familias"}:
                            trading = path == "/trading"
                            activity_title = "Seguimiento PAPER por familia"
                            coverage_title = "Cobertura PAPER por familia · catálogo y escáner"
                            families = page.get_by_role("table", name=activity_title if trading else coverage_title, exact=True)
                            expect(families).to_be_visible()
                            expect(page.get_by_role("table", name=coverage_title if trading else activity_title, exact=True)).to_have_count(0)
                            labels = families.locator("td[data-label='Familia']").all_text_contents()
                            require(len(labels) == len(FAMILIES) and set(labels) == FAMILIES,
                                    "DASHBOARD_PAPER_FAMILY_COVERAGE_INCOMPLETE")
                            row["paper_family_coverage"] = sorted(labels)
                            if trading:
                                expect(families.get_by_role("columnheader", name="Motivo observado del corte", exact=True)).to_be_visible()
                                row["family_source_queries"] = audit_family_sources(page, base_url, deadline=deadline - 30)
                                require(row["family_source_queries"]["canonical_first_pages"]["state"] != "BLOQUEADO",
                                        "DASHBOARD_FAMILY_FIRST_PAGE_MISMATCH")
                                receipt["paper_only_navigation"] = audit_paper_only_navigation(page, base_url)
                            else:
                                for label in ("Variantes en catálogo", "Variantes en el registro de aptitud", "Aptas en el registro de catálogo",
                                              "Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos"):
                                    expect(families.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
                                expect(families.get_by_role("columnheader", name="Motivo observado del corte", exact=True)).to_have_count(0)
                                expect(page.get_by_role("link", name="Ver seguimiento PAPER por familia", exact=True)).to_have_attribute("href", "/trading")
                                expect(page.get_by_role("link", name="Fuentes por familia", exact=True)).to_have_attribute(
                                    "href", "/trading?family_view=fuentes")
                        if path == "/riesgo/liquidez":
                            quotes = page.get_by_role("table", name="Liquidez de salida de posiciones PAPER · libro spot", exact=True)
                            expect(quotes).to_be_visible()
                            for label in ("Liquidez de salida observada", "Cantidad remanente verificada", "Profundidad del lado de salida",
                                          "Precio de salida observado", "Reloj del libro de salida", "Supervisor de salida"):
                                expect(quotes.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
                            expect(quotes.get_by_role("columnheader", name="Cantidad original", exact=True)).to_have_count(0)
                            expect(page.get_by_role("link", name="Consultar reserva y prioridad de lecturas de salida", exact=True)).to_have_attribute("href", "/en-vivo/capacidad")
                        if path == "/riesgo/pnl":
                            expect(page.get_by_role("link", name="Consultar drawdown de cartera PAPER ARS · Rendimiento real", exact=True)).to_have_attribute(
                                "href", "/analitica/contrafactuales?channel=rendimiento")
                        if path == "/trading/tesoreria":
                            audit_fci_paper(page, base_url, receipt, installed=installed)
                        row["first_page_details"] = audit_row_details(page, deadline - 30)
                        page.set_viewport_size(tablet)
                        try:
                            row["tablet_first_page_details"] = audit_row_details(page, deadline - 30)
                        finally:
                            page.set_viewport_size(desktop)
                        audit_controls(page, row, deadline - 30)
                except Error as exc:
                    row.update(verified=False, reason="DASHBOARD_VIEW_UNVERIFIED",
                               browser_failure="TIMEOUT" if type(exc).__name__ == "TimeoutError" else "INTERACTION")
                row["elapsed_ms"] = round((time.monotonic() - started) * 1000)

            details = [row["first_page_details"] for row in receipt["routes"] if "first_page_details" in row]
            tablet_details = [row["tablet_first_page_details"] for row in receipt["routes"] if "tablet_first_page_details" in row]
            for name, observations in (("first_page_details", details), ("tablet_first_page_details", tablet_details)):
                receipt[name] = {key: sum(row[key] for row in observations) for key in ("available", *DETAIL_CHECKS)}
            checks = [row["unverified_labels"] for row in receipt["routes"] if "unverified_labels" in row]
            checks += [row["controls_unverified_labels"] for row in receipt["routes"]
                       if "controls_unverified_labels" in row]
            receipt["unverified_labels"] = unknown_rollup(checks + [row["unverified_labels"] for row in details])
            receipt["tablet_detail_labels"] = unknown_rollup([row["unverified_labels"] for row in tablet_details])
            receipt["menu_navigation_count"] = sum(row.get("menu_click_verified", False) for row in receipt["routes"])
            receipt["javascript_error_count"] = len(errors)
            require(all(row["verified"] for row in receipt["routes"]), "DASHBOARD_ROUTES_FAILED")
            secondary_results = {}
            secondary_checks = []
            for path, view in SECONDARY_ROUTES.items():
                response = page.goto(base_url + path, wait_until="domcontentloaded", timeout=6_000)
                secondary_results[path] = bool(response and response.status == 200 and
                    page.locator("#terminal-content").get_attribute("data-view") == view)
                if path.startswith("/trading?inversion=cartera"):
                    require(secondary_results[path] and page.locator("#investment-families details").count() == 10,
                            "DASHBOARD_PORTFOLIO_FAMILIES")
                    require(page.locator("#investment-tenure").count() == 0, "DASHBOARD_RETIRED_TENURE_VISIBLE")
                    page.locator("#goal-cash").fill("125")
                    page.locator("#goal-reserve").fill("25")
                    page.locator("#goal-target").fill("110")
                    page.locator("#goal-calculate").click()
                    expected_rate = "tasa efectiva anual neta requerida 10,00 %"
                    require(expected_rate in page.locator("#goal-result").inner_text(), "DASHBOARD_GOAL_RATE")
                    if path.endswith("family=FCI"):
                        rows = page.locator("#investment-screen [data-investment-series]")
                        if installed or rows.count():
                            require(rows.count() > 0, "DASHBOARD_FUND_SERIES")
                            rows.first.locator("summary").click()
                            require("Cobertura anual" in rows.first.inner_text(), "DASHBOARD_FUND_SERIES_DETAIL")
                        else:
                            # The pinned 5 October fixture predates the 5 December IOL archive.
                            require("No se encontraron cierres" in page.locator("#investment-screen").inner_text(),
                                    "DASHBOARD_FUND_SERIES_LOOKAHEAD")
                        receipt["investment"] = {"fund_rows": rows.count(), "families": 10, "goal_rate": True}
                secondary_checks.append(page.locator("body").evaluate(UNKNOWN_AUDIT))
            receipt["secondary_routes"] = secondary_results
            receipt["secondary_unverified_labels"] = unknown_rollup(secondary_checks)
            receipt["selected_identity"] = audit_selected_identity(page, base_url, deadline - 12)

            page.goto(base_url + "/sistema", wait_until="domcontentloaded", timeout=10_000)
            link = page.locator("nav.subnav a[href='/sistema/evidencia']").first
            navigation = receipt["paper_safety_navigation"] = {}
            response = click_document(page, link, base_url + "/sistema/evidencia", navigation)
            require(response.status == 200, "DASHBOARD_PAPER_SAFETY_NAVIGATION_FAILED")
            expect(page.locator("#terminal-content")).to_have_attribute("data-view", "sistema/evidencia")
            expect(page.locator("#evidencia-ordenes-reales")).to_be_visible()
            expect(page.locator("#evidencia-selector-paper")).to_be_visible()

            page.set_viewport_size(tablet)
            page.locator("#terminal-menu").click()
            expect(page.locator("#porota-canonical-nav")).to_be_visible()
            page.locator("#porota-canonical-nav a[href='/']").click()
            expect(page.locator("#terminal-content")).to_have_attribute("data-view", "inicio/resumen")
            page.locator("#refresh-data").click()
            expect(page.locator("#refresh-status")).to_contain_text("Datos actualizados")
            expect(page.locator("#operational-strip")).to_have_count(0)
            page.locator("#terminal-menu").click()
            page.locator("#porota-canonical-nav a[href='/en-vivo']").click()
            expect(page.locator("#terminal-content")).to_have_attribute("data-view", "en-vivo/resumen")
            expect(page.locator("#operational-strip")).to_be_visible()
            page.locator("#refresh-data").click()
            expect(page.locator("#refresh-status")).to_contain_text("Datos actualizados")
            expect(page.locator("#operational-strip")).to_be_visible()
            receipt["mobile_navigation_and_refresh"] = True
            audit_learning_receipts(page, base_url, receipt, installed=installed)
            page.set_viewport_size(desktop)
            audit_analytics_history(page, base_url, receipt)
            audit_cash_receipts(page, base_url, receipt)
            receipt["javascript_error_count"] = len(errors)
            require(all(secondary_results.values()) and not errors, "DASHBOARD_ROUTES_FAILED")
            if installed:
                check_daily_hold_plan(receipt["daily_hold_plan"])


def require_full_coverage(receipt):
    require(receipt.get("paper_only_navigation") == RETIRED_PRESENTATION,
            "DASHBOARD_PAPER_ONLY_RETIREMENT_NOT_VERIFIED")
    require(receipt["menu_navigation_count"] == len(CANONICAL_PATHS) and all(
        row["menus"][key] for row in receipt["routes"] for key in
        ("primary_destinations_match", "subview_destinations_match", "active_primary", "active_subview")),
        "DASHBOARD_MENU_COVERAGE_INCOMPLETE")
    detail_counts = receipt["first_page_details"]
    tablet_details = receipt["tablet_first_page_details"]
    require(tablet_details["available"] == detail_counts["available"], "DASHBOARD_TABLET_DETAIL_COVERAGE_INCOMPLETE")
    require(all(row.get(viewport, {}).get("daily_risk_contract") is True
                for row in receipt["routes"] if row["path"] in DAILY_RISK_WORKER_ROUTES
                for viewport in ("first_page_details", "tablet_first_page_details")),
            "DASHBOARD_DAILY_RISK_DETAIL_CONTRACT_INVALID")
    later = [row["later_page_details"] for row in receipt["routes"] if "later_page_details" in row]
    selection = receipt["selected_identity"]
    require(selection["state"] == "CHECKED" and len(selection["routes"]) == 4,
            "DASHBOARD_EXACT_IDENTITY_UNVERIFIED")
    first = [row[key] for row in receipt["routes"] for key in ("first_page_details", "tablet_first_page_details")]
    for counts in (detail_counts, tablet_details, *first, *later, *(row["details"] for row in selection["routes"])):
        require("first_failure" not in counts and all(counts[key] == counts["available"] for key in DETAIL_CHECKS),
                "DASHBOARD_DETAIL_COVERAGE_INCOMPLETE")
    require(dashboard_detail_coverage_complete(receipt), "DASHBOARD_DETAIL_COVERAGE_INCOMPLETE")
    require(all(row["controls"]["filters"] == 0 for row in receipt["routes"] if row["path"] in UNFILTERED_DESKS),
            "DASHBOARD_RETIRED_SEARCH_CONTROLS_VISIBLE")
    for item in (*receipt["routes"], *selection["routes"]):
        controls = item["controls"]
        require(controls["non_row_dialogs"] == controls["dialogs_closed_by_button"]
                and controls["disclosures"] == controls["disclosures_checked"]
                and controls["filters"] == controls["filters_checked"] and controls["pagination"] != "BLOQUEADO",
                "DASHBOARD_CONTROL_COVERAGE_INCOMPLETE")
    require(sum(receipt[key]["total"] for key in ("unverified_labels", "secondary_unverified_labels", "tablet_detail_labels"))
            + selection["unverified_labels"]["total"]
            == 0,
            "DASHBOARD_GENERIC_LABELS_VISIBLE")
    # This postflight compares dialog fields against DOM rows, not every
    # displayed field against a separate SQL query. Specific source checks
    # remain valid, but they do not certify the complete Trader dataset.
    receipt.update(coverage_scope=DASHBOARD_EXPLAINED_SCOPE,
                   trader_detail_comparison=DASHBOARD_DETAIL_COMPARISON,
                   trader_sql_reconciliation_state="NO_VERIFICADO")


def keep_same_document_red(receipt):
    """A measured browser/source contradiction must not leave the job GREEN.

    Missing/partial cases remain explicitly unverified; they do not invalidate
    a separately completed navigation nor certify universal reconciliation.
    """
    if "trader_same_document_cases" not in receipt:
        return
    rows = receipt["trader_same_document_cases"]
    if (type(rows) is not list or len(rows) > POSTFLIGHT_CASE_COUNT or any(
            type(row) is not dict or row.get("schema") != SAME_DOCUMENT_SCHEMA
            or row.get("case") != _postflight_case_ids()[index]
            or row.get("state") not in ("OBSERVED", "NO_VERIFICADO")
            or row.get("universal_sql_state") != "NO_VERIFICADO"
            or row.get("runtime_binding_state") != "NO_VERIFICADO"
            or row.get("source_scope_complete") is not False
            or row.get("admission_authority") is not False or row.get("read_only") is not True
            for index, row in enumerate(rows))):
        receipt.update(state="BLOQUEADO", reason="DASHBOARD_SAME_DOCUMENT_EVIDENCE_BLOCKED",
                       trader_sql_reconciliation_state="NO_VERIFICADO")


def write_receipt(path, receipt):
    """Publish the same bounded contract the integral audit will consume."""
    try:
        raw = encode_dashboard_receipt(receipt)
    except ValueError as error:
        reason = str(error) if str(error) in DASHBOARD_RECEIPT_ERRORS else "DASHBOARD_RECEIPT_NOT_SERIALIZABLE"
        receipt = {"schema": SCHEMA, "state": "NO_VERIFICADO", "reason": reason}
        raw = encode_dashboard_receipt(receipt)
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_bytes(raw)
    pending.replace(path)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-receipt", type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--require-explained", action="store_true", help="Require full coverage and zero visible generic labels.")
    parser.add_argument("--serve", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--postflight-cases", help=argparse.SUPPRESS)
    parser.add_argument("--same-document-cases", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve:
        try:
            cases = None if args.postflight_cases is None else _postflight_chunk(json.loads(args.postflight_cases))
            serve(json.loads(args.serve[0]), Path(args.serve[1]), postflight_cases=cases,
                  same_document_cases=args.same_document_cases)
        except Exception:
            return 1
        return 0
    if args.postflight_cases is not None or args.same_document_cases:
        parser.error("--postflight-cases is only supported in the verified tunnel server")
    if args.receipt is None or args.runtime_receipt is None:
        parser.error("--receipt and --runtime-receipt are required")
    receipt = {"schema": SCHEMA, "state": "NO_VERIFICADO", "routes": [],
               "coverage_scope": "BROWSER_NAVIGATION_ONLY",
               "trader_sql_reconciliation_state": "NO_VERIFICADO"}
    try:
        runtime = decode_receipt(args.runtime_receipt.read_bytes())
        expected = coordinates(runtime)
        validate_runtime_receipt(runtime, expected, 0)
        receipt.update(expected)
        with dashboard_tunnel(expected, os.environ) as base_url:
            receipt["retrospective_reports"] = export_release_reports(base_url, runtime, args.receipt.parent / "reports")
            navigate(base_url, receipt, installed=True)
        if args.require_explained:
            require_full_coverage(receipt)
        receipt.update(state="VERIFICADO", real_orders_sent=0, browser="chromium", read_only=True)
        # Reuse the existing Chromium procedure, not a second live navigation.
        # If launch alone fails, retain the original bounded source diagnostic.
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                with playwright.chromium.launch(channel="chrome") as browser:
                    attach_bounded_postflight(receipt, expected, os.environ, browser=browser)
        except Exception:
            if "trader_bounded_postflight_cases" not in receipt:
                attach_bounded_postflight(receipt, expected, os.environ)
        keep_same_document_red(receipt)
    except Exception as error:
        receipt["reason"] = (str(error) if isinstance(error, ValueError) and
                             re.fullmatch(r"[A-Z0-9_]{1,80}", str(error)) else "DASHBOARD_PLAYWRIGHT_UNVERIFIED")
    receipt = write_receipt(args.receipt, receipt)
    return 0 if receipt["state"] == "VERIFICADO" else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Navigate the installed dashboard in Chromium through a private Actions tunnel."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
from http.client import HTTPConnection, HTTPException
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
    connection, decode_receipt, encode_dashboard_receipt, require, validate_runtime_receipt)


SCHEMA = DASHBOARD_RECEIPT_SCHEMA
BODY_LIMIT = 2 * 1024**2
PROXY_SECONDS = 420
PRIMARY_ROUTES = tuple(item.path for item in DESTINATIONS)
NAVIGATION_LABELS = {item.path: item.label for item in DESTINATIONS} | {
    view_path(item, tab): label for item in DESTINATIONS for tab, label in item.tabs if view_path(item, tab) != item.path}
SUBROUTES = {item.key: tuple(view_path(item, tab) for tab, _ in item.visible_tabs) for item in DESTINATIONS}
HISTORICAL_ANNUAL_PATH = "/analitica/anual"
DETAIL_LIMIT = 60
DETAIL_CHECKS = ("attempted", "opened", "labels_match", "fields_match", "layout_match", "focus_restored")
FCI_SOURCE_FIELDS = ("source", "nav_valuation_date", "nav_value", "nav_provider_at", "nav_known_at",
                     "last_read_at", "redemption_business_days", "redemption_known_at",
                     "nav_attempt_at", "nav_attempt_stage", "nav_attempt_state", "nav_attempt_reason")
DAILY_RISK_WORKER_ROUTES = frozenset(("/sistema", "/sistema/salud", "/sistema/workers", "/en-vivo/workers"))
SEMANTIC_PATH = "/__rc6_readonly_source_evidence"
REPORT_LIMIT = 16 * 1024 * 1024
RELEASE_REPORTS = {
    "paper_retrospective": ("rc6_paper_retrospective_latest.json", "rc6.paper-retrospective.v1", "NATIVE_PAPER_WAL", "dataset_id"),
    "scalping": ("scalping_retrospective_latest.json", "rc6.scalping-retrospective.v1", "RETAINED_NATIVE_PAPER_SQLITE", "paper_dataset_id"),
}
EVIDENCE_FIELDS = ("status", "observed_at", "source", "source_sha", "deployment_sha", "observed", "target",
                   "missing_keys", "extra_keys", "previous_keys", "ambiguous_keys", "unresolved_keys",
                   "generation", "generation_started_at", "evaluated_at", "session_date", "date_ar", "expected_session_date",
                   "reference_verified_native_series", "reference_required_native_series")
SOURCE_PROBE = """import json,sys,sqlite3
from rc6_validation_projection import read
from scripts.rc6_dashboard_playwright_postdeploy import fci_source_receipt, milestone_source_contract
from cg_paper_workspace import database_path
if sys.argv[1] in {'paper_retrospective','scalping'}:
 from scripts.rc6_dashboard_playwright_postdeploy import read_release_report
 sys.stdout.buffer.write(read_release_report(sys.argv[1],expected_sha=sys.argv[2]))
elif sys.argv[1]=='validation':
 print(json.dumps(milestone_source_contract(read()),separators=(',',':')))
elif sys.argv[1]=='daily_hold_plan':
 from scripts.rc6_dashboard_playwright_postdeploy import daily_hold_plan
 print(json.dumps(daily_hold_plan(database_path()),separators=(',',':')))
else:
 with sqlite3.connect(database_path().as_uri()+'?mode=ro',uri=True,timeout=.2) as db:
  db.execute('PRAGMA query_only=ON')
  print(json.dumps(fci_source_receipt(db,sys.argv[2]),separators=(',',':')))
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
        FROM paper_events INDEXED BY idx_shadow_event_type_at_jd WHERE event_type='FCI_PAPER_TICK'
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
    require(target.path == SEMANTIC_PATH and not target.netloc and not target.scheme
            and all(len(values) == 1 for values in query.values()), "DASHBOARD_SOURCE_REQUEST_SCOPE")
    kind, stamp = query.get("kind", [""])[0], query.get("at", [""])[0]
    require(kind in {"validation", "fci", "daily_hold_plan", *RELEASE_REPORTS}
            and set(query) == ({"kind", "at"} if kind == "fci" else {"kind"})
            and (kind != "fci" or re.fullmatch(r"[0-9T:.+Z-]{20,40}", stamp)), "DASHBOARD_SOURCE_REQUEST_SCOPE")
    return kind, stamp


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
SECONDARY_ROUTES = {"/validacion": "sistema/validacion", "/sistema/validacion?channel=campaign": "sistema/validacion",
                    "/sistema/scheduler?offset=20": "sistema/scheduler",
                    "/trading/cauciones?caucion_view=decisiones": "trading/cauciones",
                    "/trading?inversion=cartera": "trading/resumen",
                    "/trading?inversion=cartera&family=FCI": "trading/resumen",
                    "/analitica/contrafactuales?channel=momento": "analitica/contrafactuales",
                    "/analitica/contrafactuales?channel=gates": "analitica/contrafactuales",
                    "/analitica/contrafactuales?channel=exits": "analitica/contrafactuales"}
UNKNOWN_AUDIT = r"""root => {
    const normalize = value => (value || '').normalize('NFD').replace(/\p{Diacritic}/gu, '').trim().toLowerCase();
    const textPattern = /(?:^|[^\p{L}\p{N}])(NO[_\s-]+VERIFICAD[OA])(?=$|[^\p{L}\p{N}])/giu;
    const hasVisibleText = element => element && element.getClientRects().length &&
        getComputedStyle(element).visibility === 'visible' && element.textContent.trim().length > 0;
    const legacyReason = /(?:\bfalta(?:n)?\b|\brequiere\b|\brevisar\b|\bsin (?:reloj|registros|eventos|datos|recibo|evidencia|publicaci[oó]n|consulta)\b|\bausente\b|\bvencid[oa]\b|\bno (?:disponible|publicad[oa]|acreditad[oa])\b|\bfuera del l[ií]mite\b)/iu;
    const typedReason = /(?:\bSHADOW_CUT_NOT_FRESH\b|\bCOMMITTED_GENERATION_(?:NOT_PUBLISHED|REJECTED)\b|\bSELECT_EXACT_IDENTITY_FOR_(?:MARKET|CONTRACT)\b)/u;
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


def serve(expected, socket_path):
    from scripts.porota_rootless_host import DB_RELATIVE, Hold, Identity, database_snapshot, parse_env
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host

    root = Path("/opt/porota-trading")
    identity = Identity.current()
    directory = socket_path.parent
    require(re.fullmatch(r"porota-rc6-visual-[0-9a-f]{32}", directory.name) and
            directory.parent == Path("/tmp") and socket_path.name == "dashboard.sock", "DASHBOARD_SOCKET_SCOPE")
    with scheduler_lock(identity):
        manager, current, _ = verified_host(root, identity)
        require(coordinates(current) == expected, "DASHBOARD_RUNTIME_MISMATCH")
        item = manager.check_role(current, "dashboard")
        environment = parse_env("\n".join(item["Config"]["Env"]))
        token = environment.get("DASHBOARD_ACCESS_TOKEN", "")
        require(bool(token) and "\n" not in token and "\r" not in token, "DASHBOARD_AUTH_UNAVAILABLE")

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
                        kind, stamp = semantic_request(target)
                    except ValueError:
                        self.send_error(404)
                        return
                    try:
                        report = kind in RELEASE_REPORTS
                        if report:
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
                    except (Hold, OSError, ValueError, TypeError, subprocess.SubprocessError):
                        self.send_error(502)
                    return
                if (target.netloc or target.scheme or "token" in parse_qs(target.query, keep_blank_values=True) or
                        target.path not in CANONICAL_PATHS.keys() | {"/health", "/validacion", "/favicon.ico"}):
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
def dashboard_tunnel(expected, env):
    with connection(env) as (ssh, _, target):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        remote_socket = f"/tmp/porota-rc6-visual-{uuid4().hex}/dashboard.sock"
        forward = f"127.0.0.1:{port}:{remote_socket}"
        command = shlex.join(["/usr/bin/python3", "-I", "-B", "-c", REMOTE_INIT,
                             expected["source_sha"], json.dumps(expected), remote_socket])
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


def audit_row_details(page, deadline):
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout

    buttons = page.locator("#terminal-content tr[data-row='true'] button[data-detail-dialog]")
    # Snapshot the original references once. A real click must still reach
    # that same target on every row, even if a table was replaced meanwhile.
    targets = buttons.evaluate_all("rows => rows.map(b => b.getAttribute('aria-controls'))")
    observed = {"available": len(targets), **dict.fromkeys(DETAIL_CHECKS, 0)}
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

    for ordinal, target in enumerate(targets[:DETAIL_LIMIT], 1):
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
            parity = button.evaluate(r"""(button, target) => {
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
                return {label: !!title && normalize(button.textContent) === normalize(title.textContent),
                    dailyRisk: button.innerText.trim().endsWith('· Riesgo diario'),
                    layout: withinViewport(dialog) && withinViewport(dialog.querySelector('.dialog-heading button')),
                    fields: facts.length > 0 && rows.every(cell => facts.some(([field, value]) =>
                        field === normalize(cell.dataset.label) && value === normalize(cell.textContent)))};
            }""", target)
            if "error" in parity:
                failed(stage, parity["error"])
                continue
            observed["opened"] += 1
            stage = "PARITY"
            observed["labels_match"] += int(parity["label"])
            observed["fields_match"] += int(parity["fields"])
            observed["layout_match"] += int(parity["layout"])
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


def criterion_source_contract(check):
    check = check if isinstance(check, dict) else {}
    return {key: str(check[key] if check.get(key) is not None else ("NO_VERIFICADO" if key == "status" else ""))
            for key in EVIDENCE_FIELDS if check.get(key) is not None or key in EVIDENCE_FIELDS[:5]}


def milestone_source_contract(snapshot):
    """Bounded public evidence fields only, taken directly from the installed reader."""
    from em_validation_campaign_rc6 import MILESTONES
    from rc6_validation_dynamic import pending_criteria

    result = {}
    for milestone in MILESTONES:
        row = snapshot.get("milestones", {}).get(milestone.code, {})
        checks = row.get("criteria_evidence") or pending_criteria(milestone)
        groups = {"campaign-criterion": {name: checks.get(name) for name in milestone.exit_criteria},
                  "campaign-context": row.get("context_evidence") or {}}
        daily = snapshot.get("daily_evidence", {}).get("milestones", {}).get(milestone.code)
        if isinstance(daily, dict):
            groups.update({"daily-criterion": daily.get("criteria_evidence") or {},
                           "daily-context": daily.get("context_evidence") or {}})
        result[milestone.code] = {kind: {name: criterion_source_contract(check) for name, check in values.items()}
                                  for kind, values in groups.items() if values}
    return result


def validate_milestone_contract(code, groups, expected=None):
    from em_validation_campaign_rc6 import MILESTONE_BY_CODE

    criteria = groups.get("campaign-criterion", {})
    require(set(criteria) == set(MILESTONE_BY_CODE[code].exit_criteria), "DASHBOARD_MILESTONE_CRITERIA_SCOPE_MISMATCH")
    for checks in groups.values():
        for check in checks.values():
            if check.get("status") == "VERIFICADO":
                require(all(check.get(key) for key in EVIDENCE_FIELDS[:5]), "DASHBOARD_MILESTONE_VERIFIED_ATTRIBUTION_MISSING")
            if "observed" in check and "target" in check:
                require(0 <= int(check["observed"]) <= int(check["target"]), "DASHBOARD_MILESTONE_DENOMINATOR_INVALID")
    if expected is not None:
        require(groups == expected, "DASHBOARD_MILESTONE_SOURCE_VALUES_MISMATCH")


def audit_milestones(page, receipt, *, expected=None):
    from playwright.sync_api import Error, TimeoutError, expect

    scope = page.locator("#terminal-content section[aria-label='Hitos de validación']")
    receipt["milestone_details"] = []
    receipt["milestone_semantics"] = {}
    findings = []
    for code in ("M" + str(index) for index in range(12)):
        phase = "SECTION"
        try:
            expect(scope).to_be_visible()
            phase = "HEADING"
            heading = scope.get_by_role("heading", level=3, name=re.compile(r"^" + code + r" · "))
            expect(heading).to_be_visible()
            panel = heading.locator("xpath=..")
            dialog_id = "validation-" + code + "-dialog"
            button = panel.locator("button[data-detail-dialog='" + dialog_id + "']")
            dialog = panel.locator("dialog[id='" + dialog_id + "']")
            phase = "BUTTON_SCROLL"
            button.evaluate("element => element.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
            phase = "BUTTON_CLICK"
            button.click()
            phase = "DIALOG_OPEN"
            expect(dialog).to_be_visible()
            require(dialog.evaluate("element => element.open && element.matches(':modal')"), "DASHBOARD_MILESTONE_NOT_MODAL")
            phase = "VISIBLE_LABELS"
            findings.append(dialog.evaluate(UNKNOWN_AUDIT))
            phase = "EVIDENCE_CLOCKS"
            campaign = dialog.locator("[data-evidence-kind='campaign-criterion']")
            require(campaign.count() > 0, "DASHBOARD_MILESTONE_CAMPAIGN_CRITERIA_MISSING")
            current_pct = panel.locator("[data-current-compliance]")
            historic_pct = panel.locator("[data-historical-compliance]")
            require(not (current_pct.count() and historic_pct.count()), "DASHBOARD_MILESTONE_STALE_SCORE_MIXED")
            groups = {}
            for node in dialog.locator("[data-evidence-kind]").all():
                kind = node.get_attribute("data-evidence-kind")
                if kind not in {"campaign-criterion", "campaign-context", "daily-criterion", "daily-context"}:
                    continue
                key = node.get_attribute("data-criterion")
                check = {field: node.get_attribute("data-" + field.replace("_", "-"))
                         for field in EVIDENCE_FIELDS if node.get_attribute("data-" + field.replace("_", "-")) is not None}
                require(bool(node.locator("dd").inner_text().strip()), "DASHBOARD_MILESTONE_REASON_MISSING")
                groups.setdefault(kind, {})[key] = check
            validate_milestone_contract(code, groups, expected.get(code) if expected is not None else None)
            receipt["milestone_semantics"][code] = groups
            control = panel.locator(f"[data-review-progress='{code}'] [data-review-state]")
            require(control.count() == 1, "DASHBOARD_MILESTONE_CURRENT_STATUS")
            verdict = control.get_attribute("data-review-state")
            review = dialog.locator("[data-evidence-kind='review-criterion']").evaluate_all(
                "nodes=>nodes.map(n=>[n.dataset.criterion,n.dataset.status,n.dataset.reviewSource])")
            if code in ("M10", "M11"):
                require(verdict == "BLOCKED_BY_POLICY", "DASHBOARD_REAL_POLICY_STATUS")
            if verdict == "VERIFIED_CURRENT":
                require({r[0] for r in review} == set(groups["campaign-criterion"]) and
                        all(r[1] == "VERIFICADO" and (code != "M1" or r[2] == "RUNTIME") for r in review),
                        "DASHBOARD_MILESTONE_FALSE_COMPLETION")
            receipt.setdefault("milestone_reviews", {})[code] = {"status": verdict, "criteria": review}
            if code == "M1":
                selector = "[data-criterion='real_orders_sent=0']"
                require(dialog.locator("[data-evidence-kind='campaign-criterion']" + selector).count() == 1,
                        "DASHBOARD_MILESTONE_SAFETY_CRITERION_MISSING")
                counter = dialog.locator("[data-evidence-kind='technical-criterion']" + selector)
                if counter.count() == 1:
                    status = counter.get_attribute("data-status")
                    source = counter.get_attribute("data-source")
                    stamp = counter.get_attribute("data-observed-at")
                    if status == "VERIFICADO":
                        require(bool(stamp and source), "DASHBOARD_MILESTONE_SAFETY_CLOCK_MISSING")
                    receipt["milestone_m1_local_counter"] = {"status": status, "observed_at": stamp, "source": source}
            phase = "DIALOG_CLOSE"
            dialog.get_by_role("button", name="Cerrar detalle", exact=True).click()
            expect(dialog).to_be_hidden()
            expect(button).to_be_focused()
            receipt["milestone_details"].append(code)
        except (AssertionError, Error, ValueError) as error:
            category = ("TIMEOUT" if isinstance(error, TimeoutError) else "ASSERTION" if
                        isinstance(error, AssertionError) else "BROWSER_ERROR" if isinstance(error, Error) else "PROOF_FAILED")
            receipt["milestone_failure"] = {"code": code, "phase": phase, "category": category}
            raise ValueError("DASHBOARD_MILESTONE_UNVERIFIED") from None
    receipt["milestone_unverified_labels"] = unknown_rollup(findings)


def audit_learning_receipts(page, base_url, receipt, *, installed=False, milestone_expected=None):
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
    require(len(set(urls)) == len(urls) == 7 and navigation.locator("a[aria-current=page]").count() == 1,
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

    link = navigation.get_by_role("link", name="Recibos M0 a M11", exact=True)
    response = click_document(page, link, path + "?channel=receipts", learning.setdefault("receipt_navigation", {}))
    require(response.status == 200, "DASHBOARD_LEARNING_RECEIPTS_NAVIGATION_FAILED")
    audit_milestones(page, learning, expected=milestone_expected)
    require(learning["milestone_semantics"] == receipt.get("milestone_semantics"),
            "DASHBOARD_MILESTONE_ROUTES_DIFFER")

    progress = page.get_by_role("link", name="Avance por rueda", exact=True)
    response = click_document(page, progress, path + "?channel=receipt-history", learning.setdefault("history_navigation", {}))
    require(response.status == 200, "DASHBOARD_LEARNING_HISTORY_NAVIGATION_FAILED")
    expect(page.get_by_role("heading", name="Historial de avances por rueda y versión", exact=True)).to_be_visible()
    learning["history_visible"] = True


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


def audit_family_sources(page, base_url):
    from playwright.sync_api import expect

    menu = page.get_by_role("link", name="Fuentes por familia", exact=True)
    target = "/trading?family_view=fuentes"
    expect(menu).to_have_attribute("href", target)
    checks = {}
    sample = page.context.new_page()
    try:
        response = sample.goto(base_url + target, wait_until="domcontentloaded", timeout=8_000)
        require(response is not None and response.ok, "DASHBOARD_FAMILY_SOURCES_UNAVAILABLE")
        choices = sample.get_by_role("navigation", name="Elegir familia", exact=True).get_by_role("link")
        destinations = {link.inner_text(): link.get_attribute("href") for link in choices.all()}
        require(len(destinations) == len(FAMILIES), "DASHBOARD_FAMILY_SOURCE_MENU_INCOMPLETE")
        for label, family, query, key, fact, source in (
            ("CEDEARs", "CEDEARS", "XLU", "XLU", "15:1 CEDEARs por subyacente", "Fuente del programa"),
            ("Opciones", "OPCIONES", "GFGC2400DI", "GFGC2400DI", "ejercicio 2400", "Aviso BYMA 19046"),
            ("FCI", "FCI", "3697", "IOL Cash Management - Clase A", "12.769453 ARS al 2026-12-03", "Clase CAFCI"),
        ):
            href = destinations.get(label)
            require(href == target + "&family=" + family, "DASHBOARD_FAMILY_SOURCE_LINK_INVALID")
            response = sample.goto(base_url + href + "&q=" + query, wait_until="domcontentloaded", timeout=8_000)
            require(response is not None and response.ok, "DASHBOARD_FAMILY_SOURCE_SEARCH_FAILED")
            row = sample.locator("tr").filter(has=sample.get_by_role("rowheader", name=key, exact=True))
            expect(row).to_contain_text(fact)
            expect(row.get_by_role("link", name=source, exact=True)).to_be_visible()
            checks[family] = key
            if family == "FCI":
                candidate = sample.locator("tr").filter(has=sample.get_by_role("rowheader", name="IOLCAMA", exact=True))
                expect(candidate).to_contain_text("Dos cierres coinciden con IOL Cash Management - Clase A")
                expect(candidate).to_contain_text("CAFCI 3697")
                expect(candidate).to_contain_text("12.769453 el 2026-12-03")
                expect(candidate).to_contain_text("12.815083 el 2026-12-04")
                expect(candidate.get_by_role("link", name="Conciliación IOL y CAFCI", exact=True)).to_be_visible()
                checks["IOLCAMA"] = "CAFCI_3697_TWO_DATED_NAVS"
    finally:
        sample.close()
    return checks


def audit_execution_clock(panel, installed):
    from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
    from rc6_trader_dashboard.components import clock
    from rc6_trader_dashboard.family_execution import CUTS, PHASES

    fields = panel.evaluate("p => ({...p.dataset})")
    seen = datetime.fromisoformat(fields["viewedAt"])
    phase = byma_paper_spot_phase(seen)
    require(seen.tzinfo is not None and fields["dateArt"] == seen.astimezone(TZ).date().isoformat()
            and fields["phase"] == phase
            and f"Rueda spot PAPER {PHASES[phase]} al consultar el {clock(seen, include_year=True)}"
            in panel.inner_text(), "DASHBOARD_FAMILY_SESSION_CLOCK_INVALID")
    if installed:
        require(abs((datetime.now(timezone.utc) - seen).total_seconds()) <= 120,
                "DASHBOARD_FAMILY_REQUEST_CLOCK_STALE")
    require(re.fullmatch(r"\d+", fields.get("offset", "")) and
            re.fullmatch(r"\d+", fields.get("visibleTotal", "")) and
            fields.get("paginationReset") in {"true", "false"},
            "DASHBOARD_FAMILY_PAGINATION_RECEIPT_MISSING")
    result = {"market_phase": phase, "date_art": fields["dateArt"], "viewed_at": fields["viewedAt"],
              "scope": fields["scope"], "offset": int(fields["offset"]),
              "visible_total": int(fields["visibleTotal"]), "pagination_reset": fields["paginationReset"] == "true",
              "family_snapshot": fields.get("familySnapshot", "")}
    if fields["scope"] not in CUTS:
        require(fields["scope"] in {"UNAVAILABLE", "INVALID"}, "DASHBOARD_FAMILY_CUT_UNKNOWN")
        return result
    cut = datetime.fromisoformat(fields["asOf"])
    require(cut.tzinfo is not None and cut <= seen and re.fullmatch("[a-f0-9]{64}", fields.get("generation", ""))
            and CUTS[fields["scope"]] in panel.inner_text()
            and panel.locator("time").nth(1).inner_text() == clock(cut, include_year=True),
            "DASHBOARD_FAMILY_CUT_UNVERIFIED")
    require(re.fullmatch("[a-f0-9]{64}", result["family_snapshot"]),
            "DASHBOARD_FAMILY_SNAPSHOT_UNVERIFIED")
    result.update(as_of=fields["asOf"], generation_id=fields["generation"])
    for attribute, key in (("sourceSha", "source_sha"), ("sourceTree", "source_tree")):
        if fields.get(attribute):
            result[key] = fields[attribute]
    return result


def audit_execution_case(page, button, family, observation):
    from bs_instrument_contracts import CASH_CURRENCIES
    from rc6_trader_dashboard.components import clock, number, sanitized
    from rc6_trader_dashboard.family_execution import FUND_VALUATION, STATES
    from rc6_trader_dashboard.projection import age

    labels = {"instrument": "Instrumento", "family_label": "Familia", "state": "Código de estado",
              "state_label": "Estado SHADOW", "currency": "Moneda", "reason": "Código de decisión",
              "reference": "Referencia del caso", "basis": "Código de la base", "source_at": "Reloj de la evidencia",
              "age_display": "Antigüedad de la evidencia (s)",
              "entry_at": "Registro de la entrada", "exit_at": "Registro de la salida",
              "maturity_at": "Vencimiento", "panel_at": "Hora del panel IOL", "panel_captured_at": "Captura del panel",
              "entry_nav_known_at": "Valuación de entrada conocida el", "exit_nav_known_at": "Valuación de salida conocida el",
              "entry_book_at": "Dato de mercado de entrada", "exit_book_at": "Dato de mercado de salida",
              "entry_cash": "Desembolso simulado", "exit_cash": "Cobro simulado", "net_pnl": "Resultado neto simulado",
              "entry_valuation_date": "Fecha de valuación de entrada", "exit_valuation_date": "Fecha de valuación de salida",
              "valuation_source": "Fuente y alcance de la valuación", "broker_symbol": "Símbolo consultado en IOL",
              "broker_symbol_context": "Símbolo IOL en estudio", "valuation_date": "Última fecha de valuación",
              "expected_valuation_date": "Fecha de valuación exigida por la estrategia",
              "observed_nav_known_at": "Valuación conocida el", "last_iol_read_at": "Última consulta del histórico a IOL",
              "channel_settlement_days": "Rescate publicado por IOL (días hábiles)",
              "class_settlement_days": "Rescate informado por CAFCI (días hábiles)",
              "entry_nav": "Valor por cuotaparte de entrada", "exit_nav": "Valor por cuotaparte de salida",
              "cash_available_date": "Fecha de acreditación", "units": "Cuotapartes", "principal": "Capital simulado",
              "gross_interest": "Interés bruto simulado",
              "fees": "Gastos simulados", "entry_fee": "Gastos de entrada", "exit_fee": "Gastos de salida",
              "tna_percent": "TNA (%)", "quantity_vn": "Cantidad nominal"}
    button.click(timeout=2_000)
    dialog = page.locator("dialog:modal")
    try:
        raw = dialog.evaluate(r"""(dialog, labels) => {
            const text = node => (node?.textContent || '').replace(/\s+/g, ' ').trim();
            const button = document.getElementById(dialog.id).closest('td').querySelector('button');
            const facts = Object.fromEntries([...dialog.querySelectorAll('dl.facts > div')].map(el =>
                [text(el.querySelector('dt')), el.querySelector('dd')]));
            const cells = [...button.closest('tr').querySelectorAll('td[data-label]:not([data-label="Detalle"])')];
            const same = cells.every(cell => text(cell) === text(facts[cell.dataset.label]))
                && text(button) === text(document.getElementById(dialog.getAttribute('aria-labelledby')));
            const fields = {same};
            for (const [key, label] of Object.entries(labels)) {
                const field = facts[label];
                if (!field || !field.getClientRects().length || field.querySelector('.unverified-value')) continue;
                const data = field.querySelector('data'), time = field.querySelector('time');
                fields[key] = data ? {value: data.value, visible: text(data), currency: text(field.querySelector('.currency'))}
                    : time ? {value: time.dateTime, visible: text(time)} : text(field);
            }
            return fields;
        }""", labels)
        require(raw.pop("same") and raw.get("family_label") == family and raw.get("state") in STATES
                and STATES[raw["state"]] == raw.get("state_label"), "DASHBOARD_FAMILY_DIALOG_MISMATCH")
        require(dialog.evaluate(UNKNOWN_AUDIT)["total"] == 0, "DASHBOARD_FAMILY_DIALOG_GENERIC")
        state = raw["state"]
        saved = {"state": state}
        symbol = raw.get("instrument", "")
        if sanitized(symbol) == symbol and re.fullmatch(r"[\w ./|:+%$()-]{1,96}", symbol):
            saved["instrument"] = symbol
        if raw.get("reference"):
            saved["reference_sha256"] = hashlib.sha256(raw["reference"].encode()).hexdigest()
        for key in ("reason", "basis"):
            if re.fullmatch("[A-Z][A-Z0-9_]{0,120}", raw.get(key, "")):
                saved[key] = raw[key]
        if raw.get("currency") in CASH_CURRENCIES:
            saved["currency"] = raw["currency"]
        for key in ("source_at", "entry_at", "exit_at", "maturity_at", "panel_at", "panel_captured_at",
                    "entry_nav_known_at", "exit_nav_known_at", "entry_book_at", "exit_book_at",
                    "observed_nav_known_at", "last_iol_read_at"):
            if key not in raw:
                continue
            stamp = raw[key]["value"]
            require((key == "maturity_at" or datetime.fromisoformat(stamp) <= datetime.fromisoformat(observation["as_of"]))
                    and clock(stamp, include_year=True) == raw[key]["visible"], "DASHBOARD_FAMILY_SOURCE_CLOCK_INVALID")
            saved[key] = stamp
        if "source_at" in saved:
            seconds = age(saved["source_at"], datetime.fromisoformat(observation["viewed_at"]))
            require(seconds is not None and number(seconds) == raw.get("age_display"), "DASHBOARD_FAMILY_SOURCE_AGE_INVALID")
            saved["source_age_seconds"] = seconds
        for key in ("entry_cash", "exit_cash", "net_pnl", "principal", "gross_interest", "fees", "entry_fee", "exit_fee"):
            if key not in raw:
                continue
            value = raw[key]["value"]
            amount = Decimal(value)
            require(amount.is_finite() and raw[key]["currency"] == saved.get("currency")
                    and raw[key]["visible"] == number(amount, max(2, -amount.as_tuple().exponent)),
                    "DASHBOARD_FAMILY_CASH_MISMATCH")
            saved[key] = value
        for key in ("entry_valuation_date", "exit_valuation_date", "cash_available_date",
                    "valuation_date", "expected_valuation_date"):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.get(key, "")):
                saved[key] = raw[key]
        if "valuation_source" in raw:
            matches = [code for code, label in FUND_VALUATION.items() if label == raw["valuation_source"]]
            require(len(matches) == 1, "DASHBOARD_FUND_VALUATION_SOURCE_UNKNOWN")
            saved["valuation_basis"] = matches[0]
            for key in ("channel_settlement_days", "class_settlement_days"):
                if key in raw:
                    require(re.fullmatch(r"[0-9]{1,2}", raw[key]), "DASHBOARD_FUND_SETTLEMENT_DAYS_INVALID")
                    saved[key] = int(raw[key])
            for key in ("broker_symbol", "broker_symbol_context"):
                if key in raw:
                    require(re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}", raw[key]), "DASHBOARD_FUND_SYMBOL_INVALID")
                    saved[key] = raw[key]
            if saved["valuation_basis"] == "CAFCI_CLASS_CONDITIONAL_NO_IOL_BINDING":
                require("broker_symbol" not in saved and "broker_symbol_context" in saved
                        and re.fullmatch(r"CAFCI[0-9]+", saved.get("instrument", "")),
                        "DASHBOARD_CONDITIONAL_CLASS_SHOWN_AS_BROKER_SYMBOL")
        for key in ("entry_nav", "exit_nav", "units", "tna_percent", "quantity_vn"):
            if re.fullmatch(r"-?\d{1,40}(?:\.\d{1,60})?", raw.get(key, "")):
                saved[key] = raw[key]
        if state in {"CLOSED", "OPEN"}:
            require({"entry_at", "entry_cash", "source_at", "basis", "reference_sha256"} <= saved.keys()
                    and Decimal(saved["entry_cash"]) > 0, "DASHBOARD_FAMILY_OPENING_UNVERIFIED")
        if state == "CLOSED":
            require({"exit_at", "exit_cash", "net_pnl"} <= saved.keys()
                    and datetime.fromisoformat(saved["exit_at"]) >= datetime.fromisoformat(saved["entry_at"]),
                    "DASHBOARD_FAMILY_SETTLEMENT_UNVERIFIED")
            with localcontext() as context:
                context.prec = 200
                require(Decimal(saved["exit_cash"]) - Decimal(saved["entry_cash"]) == Decimal(saved["net_pnl"]),
                        "DASHBOARD_FAMILY_SETTLEMENT_NOT_RECONCILED")
        return saved
    finally:
        page.keyboard.press("Escape")
        require(button.evaluate("b => document.activeElement === b"), "DASHBOARD_FAMILY_DIALOG_FOCUS_LOST")


def family_pagination_reset(observation, pages, offset, visible_text):
    """Validate actual navigation, rather than assigning the requested offset."""
    if observation["pagination_reset"]:
        require(offset > 0 and pages and observation["offset"] == 0 and
                observation["family_snapshot"] != pages[0]["family_snapshot"] and
                "Se volvió a la primera página" in visible_text,
                "DASHBOARD_FAMILY_PAGINATION_RESET_INVALID")
        return True
    require(observation["offset"] == offset and
            (not pages or all(observation[field] == pages[0][field]
                              for field in ("family_snapshot", "generation_id", "visible_total"))),
            "DASHBOARD_FAMILY_SNAPSHOT_MIXED")
    return False


def audit_family_execution(page, base_url, receipt, *, installed):
    from rc6_trader_dashboard.family_execution import DISPLAY_PER_FAMILY, FAMILIES, FAMILY_NAMES, TITLE, execution_url
    from rc6_shadow_runtime.family_execution import INDEX_ROWS

    proof = receipt["family_execution"] = {
        "state": "NO_VERIFICADO", "families": {}, "pagination_coverage": {},
        "scope": "ROWS_VERIFIED_WITHIN_ONE_SNAPSHOT_PER_FAMILY",
    }
    path = "/trading"
    target = base_url + execution_url(path)
    link = page.get_by_role("link", name=TITLE, exact=True)
    require(click_document(page, link, target, {}).ok, "DASHBOARD_FAMILY_ENGINE_LINK_FAILED")
    try:
        for key in FAMILIES:
            links = page.get_by_role("navigation", name="Resultados por familia", exact=True)
            link = links.get_by_role("link", name=FAMILY_NAMES[key], exact=True)
            require(click_document(page, link, base_url + execution_url(path, key), {}).ok,
                    "DASHBOARD_FAMILY_ENGINE_FILTER_FAILED")
            pages = proof["families"][key] = []
            for offset in range(0, DISPLAY_PER_FAMILY + INDEX_ROWS, 10):
                panel = page.locator("#family-execution")
                observation = audit_execution_clock(panel, installed)
                # The producer keeps only its current cut. On drift the UI
                # restarts explicitly instead of pretending this is offset N
                # of the previous cut. Keep only the verified coherent prefix.
                if family_pagination_reset(observation, pages, offset,
                                           panel.inner_text() if observation["pagination_reset"] else ""):
                    proof["pagination_coverage"][key] = {
                        "state": "PARTIAL_SNAPSHOT_CHANGED", "next_offset_not_verified": offset,
                        "replacement_generation": observation.get("generation_id"),
                    }
                    break
                pages.append(observation)
                require(panel.get_by_role("link", name="Consultar fuentes de " + FAMILY_NAMES[key], exact=True).is_visible(),
                        "DASHBOARD_FAMILY_REFERENCE_LINK_MISSING")
                rows = observation["rows"] = []
                for button in page.locator("#family-cases tr[data-row] button[data-detail-dialog]").all():
                    rows.append(audit_execution_case(page, button, FAMILY_NAMES[key], observation))
                more = page.locator("#family-cases-panel").get_by_role("link", name="Mostrar 10 más", exact=True)
                if not more.count():
                    require(sum(len(cut["rows"]) for cut in pages) == observation["visible_total"],
                            "DASHBOARD_FAMILY_PAGINATION_INCOMPLETE")
                    proof["pagination_coverage"][key] = {"state": "COMPLETE_VISIBLE_SNAPSHOT"}
                    break
                href = more.get_attribute("href")
                query = parse_qs(urlsplit(href).query)
                require(urlsplit(href).path == path and query == {"family_view": ["motores"], "family": [key],
                        "offset": [str(offset + 10)], "family_snapshot": [observation["family_snapshot"]]}
                        and click_document(page, more, base_url + href, {}).ok,
                        "DASHBOARD_FAMILY_PAGINATION_INVALID")
            else:
                raise ValueError("DASHBOARD_FAMILY_INDEX_EXCEEDS_BOUND")
            coverage = proof["pagination_coverage"][key]
            coverage.update(rows_verified=sum(len(cut["rows"]) for cut in pages),
                            visible_total=pages[0]["visible_total"], family_snapshot=pages[0]["family_snapshot"])
        proof["pagination_complete"] = all(coverage["state"] == "COMPLETE_VISIBLE_SNAPSHOT"
                                           for coverage in proof["pagination_coverage"].values())
        observed = all(any(row.get("reason") and not row["reason"].startswith("SHADOW_")
                           for cut in pages for row in cut["rows"]) for pages in proof["families"].values())
        if installed:
            require(observed, "DASHBOARD_FAMILY_EXECUTION_RECEIPT_MISSING")
            require(all(cut.get("source_sha") == receipt["source_sha"] and cut.get("source_tree") == receipt["source_tree"]
                        for pages in proof["families"].values() for cut in pages), "DASHBOARD_FAMILY_EXECUTION_RELEASE_MISMATCH")
        if observed:
            proof["state"] = "VALIDADO_RUNTIME" if installed else "ARTEFACTO_VALIDADO"
    finally:
        page.goto(base_url + path, wait_until="domcontentloaded", timeout=8_000)


def source_evidence(page, base_url, kind, stamp=""):
    reply = page.request.get(base_url + SEMANTIC_PATH + "?" + urlencode({"kind": kind, **({"at": stamp} if stamp else {})}),
                             timeout=15_000)
    require(reply.ok, "DASHBOARD_DIRECT_SOURCE_READ_FAILED")
    value = reply.json()
    require(isinstance(value, dict) and bool(value), "DASHBOARD_DIRECT_SOURCE_RECEIPT_MISSING")
    return value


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
                            shadow_link = page.get_by_role("link", name="Ver observación SHADOW", exact=True)
                            expect(shadow_link).to_have_attribute("href", "/trading?family_view=shadow")
                            row["paper_family_coverage"] = sorted(labels)
                            if trading:
                                expect(families.get_by_role("columnheader", name="Motivo observado del corte", exact=True)).to_be_visible()
                                row["family_source_queries"] = audit_family_sources(page, base_url)
                                audit_family_execution(page, base_url, receipt, installed=installed)
                            else:
                                for label in ("Variantes en catálogo", "Variantes en el registro de aptitud", "Aptas en el registro de catálogo",
                                              "Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos"):
                                    expect(families.get_by_role("columnheader", name=label, exact=True)).to_be_visible()
                                expect(families.get_by_role("columnheader", name="Motivo observado del corte", exact=True)).to_have_count(0)
                                expect(page.get_by_role("link", name="Ver seguimiento PAPER por familia", exact=True)).to_have_attribute("href", "/trading")
                                expect(page.get_by_role("link", name="Resultados SHADOW por familia", exact=True)).to_have_attribute(
                                    "href", "/trading?family_view=motores")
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
                        if path == "/analitica/experimentos":
                            panel = page.locator("[data-experiment-lab]")
                            expect(panel).to_be_visible()
                            retained = panel.locator("[data-experiment-retained]")
                            if retained.count():
                                count = int(retained.get_attribute("data-experiment-retained"))
                                groups = panel.locator("[data-experiment-cases]").all()
                                require(sum(int(g.get_attribute("data-experiment-cases")) for g in groups) == count,
                                        "DASHBOARD_EXPERIMENT_COUNT_MISMATCH")
                                receipt["experiment_coverage"] = {"retained": count, "groups": len(groups)}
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
                    tenure = page.locator("#investment-tenure")
                    require(tenure.count() == 1 and "sin caja compartida" in tenure.inner_text()
                            and "1, 3 y 12 meses" in tenure.inner_text(), "DASHBOARD_TENURE_SCOPE")
                    for detail in tenure.locator("details").all():
                        detail.locator("summary").click()
                        require("Variación neta" in detail.inner_text() and "Primera salida posible" in detail.inner_text(),
                                "DASHBOARD_TENURE_DETAIL")
                        detail.locator("summary").click()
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

            page.goto(base_url + "/sistema/evidencia", wait_until="domcontentloaded", timeout=10_000)
            link = page.locator("a[href='/sistema/validacion']").first
            navigation = receipt["milestone_navigation"] = {}
            response = click_document(page, link, base_url + "/sistema/validacion", navigation)
            require(response.status == 200, "DASHBOARD_MILESTONE_NAVIGATION_FAILED")
            expect(page.locator("#terminal-content")).to_have_attribute("data-view", "sistema/validacion")
            milestone_expected = source_evidence(page, base_url, "validation") if installed else None
            audit_milestones(page, receipt, expected=milestone_expected)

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
            audit_learning_receipts(page, base_url, receipt, installed=installed, milestone_expected=milestone_expected)
            page.set_viewport_size(desktop)
            audit_analytics_history(page, base_url, receipt)
            audit_cash_receipts(page, base_url, receipt)
            receipt["javascript_error_count"] = len(errors)
            require(all(secondary_results.values()) and not errors, "DASHBOARD_ROUTES_FAILED")
            if installed:
                check_daily_hold_plan(receipt["daily_hold_plan"])


def require_full_coverage(receipt):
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
    require(all(row["controls"]["filters"] == 0 for row in receipt["routes"] if row["path"] in UNFILTERED_DESKS),
            "DASHBOARD_RETIRED_SEARCH_CONTROLS_VISIBLE")
    for item in (*receipt["routes"], *selection["routes"]):
        controls = item["controls"]
        require(controls["non_row_dialogs"] == controls["dialogs_closed_by_button"]
                and controls["disclosures"] == controls["disclosures_checked"]
                and controls["filters"] == controls["filters_checked"] and controls["pagination"] != "BLOQUEADO",
                "DASHBOARD_CONTROL_COVERAGE_INCOMPLETE")
    require(sum(receipt[key]["total"] for key in ("unverified_labels", "milestone_unverified_labels",
                                                "secondary_unverified_labels", "tablet_detail_labels"))
            + selection["unverified_labels"]["total"]
            + receipt["learning_receipts"]["milestone_unverified_labels"]["total"] == 0,
            "DASHBOARD_GENERIC_LABELS_VISIBLE")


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
    args = parser.parse_args()
    if args.serve:
        try:
            serve(json.loads(args.serve[0]), Path(args.serve[1]))
        except Exception:
            return 1
        return 0
    if args.receipt is None or args.runtime_receipt is None:
        parser.error("--receipt and --runtime-receipt are required")
    receipt = {"schema": SCHEMA, "state": "NO_VERIFICADO", "routes": []}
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
    except Exception as error:
        receipt["reason"] = (str(error) if isinstance(error, ValueError) and
                             re.fullmatch(r"[A-Z0-9_]{1,80}", str(error)) else "DASHBOARD_PLAYWRIGHT_UNVERIFIED")
    receipt = write_receipt(args.receipt, receipt)
    return 0 if receipt["state"] == "VERIFICADO" else 1


if __name__ == "__main__":
    raise SystemExit(main())

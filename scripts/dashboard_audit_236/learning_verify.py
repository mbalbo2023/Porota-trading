"""Reconcile the 02/12 learning report using the verified installed image."""
from pathlib import Path
import json
import os
import re
import subprocess
import sys

DAY = "2026-12-02"
SOURCE = "837b7b4ac4c73d9e2843d3046885678f11e923cb"
TREE = "fac9be87604a28794f23ae8c089c8ee37b170034"
V1_SOURCE = "9cc003d5f195a9040d8428d6353d89af53c20fd2"
OUTCOMES = ("WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT", "INSUFFICIENT_EVIDENCE")


def demand(value, code):
    if not value:
        raise ValueError(code)


CONTAINER_CHECK = '''
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import re
import sqlite3
import sys
import time

from cg_paper_workspace import artifact_root, checked_path, database_path
from rc6_counterfactual_close import (ART, DB_NAME, OUTCOMES, PREVIOUS_RULES, RULES,
                                      materialize, read_page, source_reader)
from rc6_decision_evidence_report import _canonical_hash
from scripts.rc6_source_cycle_dispatch import postclose_window


def demand(value, code):
    if not value:
        raise ValueError(code)


def read_revision(path, day, rules, dataset_sha):
    with closing(sqlite3.connect(checked_path(path).as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for row in db.execute("""SELECT id,dataset,manifest,completed_at,release_sha,revision,inspected,
                  decisions,auxiliary,counts FROM closures WHERE session=? AND rules=? AND revision>0
                  ORDER BY completed_at DESC""", (day, rules)):
            if sha256(row["dataset"].encode()).hexdigest() == dataset_sha:
                break
        else:
            return None, {}
        count = dict.fromkeys(OUTCOMES, 0)
        count.update(db.execute("SELECT outcome,count(*) FROM comparisons WHERE closure_id=? GROUP BY outcome", (row["id"],)))
        keys = {item[0]: tuple(item[1:]) for item in db.execute("""SELECT decision_key,source_hash,captured_at,kind
                      FROM evidence WHERE closure_id=?""", (row["id"],))}
        per_decision = db.execute("""SELECT count(*) FROM (SELECT decision_key FROM comparisons
                  WHERE closure_id=? GROUP BY decision_key HAVING count(*)=?)""", (row["id"], 2)).fetchone()[0]
        reasons = {}
        for reason, n in db.execute("""SELECT reason,count(*) FROM comparisons WHERE closure_id=?
                        AND outcome='INSUFFICIENT_EVIDENCE' GROUP BY reason ORDER BY count(*) DESC""", (row["id"],)):
            category = reason if re.fullmatch(r"[A-Z0-9_:, ]{1,130}", reason) else "OTHER"
            reasons[category] = reasons.get(category, 0) + n
        demand(set(count) == set(OUTCOMES) and count == json.loads(row["counts"]) and per_decision == row["decisions"]
               and sum(count.values()) == row["decisions"]*2 and len(keys) == row["inspected"]
               and sum(k[2]=="DECISION" for k in keys.values()) == row["decisions"], "SQL_REVISION_DIVERGES")
        stats = {k: row[k] for k in ("manifest", "completed_at", "release_sha", "revision", "inspected", "decisions", "auxiliary")}
        return stats | {"counts":count,"rules":rules,"insufficient_reasons":reasons,"two_profiles_per_decision":True}, keys


def main(day, source, v1_source, dataset_sha):
    demand(os.environ.get("POROTA_BUILD_SHA") == source, "CONTAINER_BUILD_SHA_MISMATCH")
    paper = database_path()
    reports = artifact_root(paper)/"reports"
    published_path = checked_path(reports/DB_NAME)
    v1, original = read_revision(published_path, day, PREVIOUS_RULES, dataset_sha)
    demand(v1 and v1["release_sha"] == v1_source and v1["decisions"] == 2494
           and v1["auxiliary"] == 7 and v1["counts"]["INSUFFICIENT_EVIDENCE"] == 4988, "V1_SOURCE_CUT_DIVERGES")
    day_date = date.fromisoformat(day)
    at = datetime.fromisoformat(v1["completed_at"])
    query = """SELECT decision_key,payload_sha256,payload_json,captured_at FROM decision_evidence_snapshots
               INDEXED BY idx_decision_evidence_captured WHERE captured_at>=? AND captured_at<?
               ORDER BY captured_at,decision_key"""
    bounds = ((day_date-timedelta(days=1)).isoformat(), (day_date+timedelta(days=2)).isoformat())
    with source_reader(paper) as db:
        db.execute("BEGIN")
        plan = db.execute("EXPLAIN QUERY PLAN "+query, bounds).fetchall()
        demand(any("SEARCH" in r[3] and "idx_decision_evidence_captured" in r[3] for r in plan), "SOURCE_INDEX_MISSING")
        census = set()
        for key, digest, payload, captured in db.execute(query, bounds):
            ts = datetime.fromisoformat(captured.replace("Z", "+00:00"))
            if ts.astimezone(ART).date() != day_date or ts > at:
                continue
            demand(key in original and original[key][:2] == (digest, ts.astimezone(timezone.utc).isoformat())
                   and digest == _canonical_hash(json.loads(payload)), "DECISION_NATIVE_HASH_DIVERGES")
            census.add(key)
        demand(census == original.keys(), "SOURCE_CENSUS_DIVERGES")

    published, published_keys = read_revision(published_path, day, RULES, dataset_sha)
    now = datetime.now(timezone.utc)
    publication_gate = "POSTCLOSE_SESSION_REQUIRED" if now < postclose_window(now.astimezone(ART).date())[0] else "V2_NOT_PUBLISHED"
    t = time.monotonic()
    with TemporaryDirectory(prefix="porota-rc6-learning-replay-") as tmp:
        tmp = Path(tmp)
        first = materialize(at=at, session=day_date, root=tmp)
        again = materialize(at=at, session=day_date, root=tmp)
        replay, replay_keys = read_revision(tmp/DB_NAME, day, RULES, dataset_sha)
        demand(first["manifest"] == again["manifest"] and first["revision"] == again["revision"]
               and replay and replay["release_sha"] == source and replay["manifest"] == v1["manifest"]
               and replay_keys == original, "REPLAY_IMMUTABILITY_OR_IDEMPOTENCE_FAILED")
        replay["derived_bytes"] = sum(f.stat().st_size for f in tmp.iterdir() if f.is_file())
    if published:
        demand(published["release_sha"] == source and published["manifest"] == replay["manifest"]
               and published["counts"] == replay["counts"] and published_keys == original, "PUBLISHED_V2_DIFFERS_FROM_REPLAY")
    visible = published or v1
    page = read_page(as_of=now, offset=0, limit=10, session=day)
    demand(page and page["rules"] == visible["rules"] and page["counts"] == visible["counts"]
           and page["manifest"] == visible["manifest"], "INSTALLED_READER_DIVERGES_FROM_SQL")
    demand(read_revision(published_path, day, PREVIOUS_RULES, dataset_sha) == (v1, original), "PUBLISHED_V1_CHANGED")
    return {"session":day,"source_indexed":True,"source_bytes":paper.stat().st_size,"original_hashes":len(census),
            "v1":v1,"visible":visible,"v2_replay":replay,"v2_published":bool(published),
            "publication_gate":None if published else publication_gate,"replay_idempotent":True,
            "replay_wall_seconds":round(time.monotonic()-t,3),"observed_at":now.isoformat()}


try:
    print(json.dumps(main(*sys.argv[1:]), sort_keys=True))
except Exception as exc:
    code = str(exc)
    print(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code) else "SQL_REPLAY_"+type(exc).__name__.upper())
    raise SystemExit(1)
'''


def host(expected):
    root = Path("/opt/porota-trading")
    source = Path.home()/".local/state/porota-rc6/releases"/SOURCE/"source"
    demand(os.geteuid() == os.getuid() != 0 and not any(p.is_symlink() for p in (source, *source.parents)),
           "RELEASE_PATH_UNVERIFIED")
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates

    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, release = verified_host(root, identity)
        demand(coordinates(current) == expected and current["source_sha"] == SOURCE and current["source_tree"] == TREE
               and current["market_provider"] == "IOL_REST" and current["shadow_isolated"] is True
               and release["real_order_capability"] == "BLOCKED", "INSTALLED_CANDIDATE_MISMATCH")
        for role in ("observer", "dashboard", "shadow"):
            info = manager.check_role(current, role)
            demand(info["State"]["Running"], "ROLE_NOT_RUNNING")
        paper = root/DB_RELATIVE
        before = database_snapshot(paper)
        demand(before == current["database"], "PAPER_IDENTITY_CHANGED")
        fields = subprocess.check_output(["systemctl", "show", "porota-host-general-backup-rc6.timer",
                                         "-p", "LoadState", "-p", "ActiveState"], text=True, timeout=5)
        timer = dict(line.split("=", 1) for line in fields.splitlines() if "=" in line)
        demand(timer == {"LoadState":"masked", "ActiveState":"inactive"}, "BACKUP_SUSPENSION_UNVERIFIED")
        result = manager.docker.command_result("container", "exec", "-w", "/app", current["roles"]["dashboard"],
                                                "python", "-B", "-c", CONTAINER_CHECK, DAY, SOURCE, V1_SOURCE,
                                                before["dataset_sha256"], timeout=150)
        message = result.stdout.strip()
        if result.returncode:
            raise ValueError(message if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", message) else "INSTALLED_CENSUS_FAILED")
        figures = json.loads(message)
        demand(database_snapshot(paper) == before, "PAPER_GUARD_CHANGED")
        return figures | {"expected":expected,"real_orders_sent":0,"real_order_capability":"BLOCKED",
                          "backup_timer":timer,"read_only_production_stores":True}


def browser(expected, visible):
    from decimal import Decimal
    from playwright.sync_api import sync_playwright
    from scripts.rc6_dashboard_playwright_postdeploy import dashboard_tunnel

    observations = {}
    with dashboard_tunnel(expected, os.environ) as base, sync_playwright() as pw, pw.chromium.launch(channel="chrome") as chrome:
        for device, width, height in (("desktop", 1440, 900), ("tablet", 800, 1280)):
            context = chrome.new_context(viewport={"width":width,"height":height}, service_workers="block")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda _error: errors.append(1))
            response = page.goto(base+"/analitica/contrafactuales", wait_until="domcontentloaded", timeout=18000)
            demand(response and response.status==200, "COUNTERFACTUAL_ROUTE_UNAVAILABLE")
            page.get_by_label("Rueda de aprendizaje").fill(DAY)
            page.get_by_role("button", name="Consultar rueda").click()
            demand("rueda="+DAY in page.url and visible["rules"] in page.locator("#terminal-content").inner_text(),
                   "COUNTERFACTUAL_BROWSER_REVISION_MISMATCH")
            observed = {}
            for name in OUTCOMES:
                card = page.locator(".metric-card").filter(has=page.get_by_role("heading", name=name, exact=True))
                number = Decimal(card.locator(".metric-value").inner_text().strip().replace(".", "").replace(",", "."))
                demand(number == visible["counts"][name], "COUNTERFACTUAL_BROWSER_CARD_MISMATCH")
                observed[name] = int(number)
            pager = page.locator("nav.pager").last
            paging = pager.locator("span").first.inner_text().split(" de ")[-1]
            demand(int(paging.replace(".", "")) == sum(observed.values()), "COUNTERFACTUAL_BROWSER_DENOMINATOR_MISMATCH")
            for offset in (0, 10):
                if offset:
                    pager.get_by_role("link", name="Mostrar 10 más").click()
                    demand("offset=10" in page.url and "rueda="+DAY in page.url, "COUNTERFACTUAL_PAGINATION_MISMATCH")
                button = page.locator("#terminal-content tr[data-row=true] button[data-detail-dialog]").first
                button.click()
                dialog = page.locator("dialog[open]")
                demand(dialog.count()==1 and dialog.get_by_text("Perfil SHADOW", exact=True).count()==1,
                       "COUNTERFACTUAL_DETAIL_REQUIRED")
                page.keyboard.press("Escape")
                demand(dialog.count()==0, "COUNTERFACTUAL_DETAIL_NOT_CLOSED")
            for channel in ("gates", "exits"):
                page.locator("a[href$='channel="+channel+"']").first.click()
                demand("channel="+channel in page.url, "COUNTERFACTUAL_SECONDARY_ROUTE")
            demand(not errors, "COUNTERFACTUAL_BROWSER_ERROR")
            observations[device] = {"counts":observed,"rules":visible["rules"],"detail_pages_opened":2,
                                    "secondary_routes":2,"date_filter":True,"javascript_errors":0}
            context.close()
    return observations


def run(reference, pin_path, output):
    import postdeploy_guard as guard
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    expected = guard.validate(decode_receipt(reference.read_bytes()), guard.read_pin(pin_path))
    demand(expected["source_sha"] == SOURCE and expected["source_tree"] == TREE, "CANDIDATE_MISMATCH")
    with connection(os.environ) as (ssh, _, _):
        result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-", "remote", json.dumps(expected)],
                         data=Path(__file__).read_bytes(), timeout=240)
    if result.returncode:
        message = result.stdout.decode().strip()
        raise ValueError(message if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", message) else "RUNTIME_LEARNING_FAILED")
    stats = decode_receipt(result.stdout)
    demand(stats["expected"] == expected and stats["real_orders_sent"] == 0, "LEARNING_IDENTITY_MISMATCH")
    output.write_text(json.dumps(stats, indent=2)+"\n")
    stats["playwright"] = browser(expected, stats["visible"])
    output.write_text(json.dumps(stats, indent=2)+"\n")


if __name__ == "__main__":
    if sys.argv[1] == "remote":
        try:
            print(json.dumps(host(json.loads(sys.argv[2]))))
        except Exception as exc:
            code = str(exc)
            print(code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code) else "HOST_LEARNING_VERIFICATION_FAILED")
            raise SystemExit(1)
    else:
        run(*(Path(name) for name in sys.argv[1:]))

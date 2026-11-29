"""Diagnose the #223 browser and replay receipts without changing production."""

import json
import os
import re
import sys
import time
from functools import wraps
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree


BASELINE_FAILURES = (
    "/trading/equity-spot", "/trading/scalping", "/trading/renta-fija",
    "/trading/derivados", "/trading/tesoreria", "/universo",
    "/instrumentos", "/instrumentos/ficha", "/instrumentos/contrato",
)
FILTER_PATHS = {"/trading/equity-spot", "/trading/tesoreria", "/instrumentos"}
NETWORK_ERROR = re.compile(r"net::ERR_[A-Z0-9_]+")
PROOF_ERROR = re.compile(r"DASHBOARD_[A-Z0-9_]+")
REMOTE_REPLAY = r"""
import functools
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

expected = json.loads(sys.argv[1])
source = expected["source_sha"]
assert re.fullmatch(r"[0-9a-f]{40}", source) and os.getuid() == os.geteuid() > 0
release_dir = Path.home() / ".local/state/porota-rc6/releases" / source / "source"
assert all(not path.is_symlink() for path in (release_dir, *release_dir.parents))
sys.path.insert(0, str(release_dir))

from scripts.porota_rootless_host import CID, DB_RELATIVE, Docker, Identity, database_snapshot, decode, require
from scripts.porota_rootless_jobs import scheduler_lock, verified_host
from scripts.rc6_dashboard_playwright_postdeploy import coordinates

payload = sys.stdin.read(32_769)
require(0 < len(payload) <= 32_768, "DIAGNOSTIC_REPLAY_SCRIPT_INVALID")
root = Path("/opt/porota-trading")
identity = Identity.current()
with scheduler_lock(identity):
    manager, current, release = verified_host(root, identity)
    require(coordinates(current) == expected and current.get("market_provider") == "IOL_REST",
            "DIAGNOSTIC_REPLAY_RELEASE_CHANGED")
    before = database_snapshot(root / DB_RELATIVE)
    require(before == current["database"] and before.get("real_orders_sent") == 0,
            "DIAGNOSTIC_REPLAY_DATABASE_UNVERIFIED")
    image = current["image_id"]
    name = "porota-rc6-diagnostic-replay-" + uuid4().hex
    scope = "rc6-diagnostic-replay"
    cid = manager.docker.call("container", "create", "--interactive", "--name", name,
        "--label", "io.porota.scope=" + scope, "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--user", "1000:1000", "--cpus", "0.75",
        "--memory", "512m", "--pids-limit", "96", "--env", "POROTA_IOL_OFFHOST_IPC=1",
        "--no-healthcheck", "--entrypoint", "python", image, "-B", "-", "replay")
    require(bool(CID.fullmatch(cid)), "DIAGNOSTIC_REPLAY_CONTAINER_UNVERIFIED")

    def inspect_replay():
        item = manager.inspect(cid)
        require(item["Name"] == "/" + name and item["Image"] == image and
                item["Config"]["Labels"].get("io.porota.scope") == scope,
                "DIAGNOSTIC_REPLAY_CONTAINER_UNVERIFIED")
        return item

    try:
        inspected = inspect_replay()
        config = inspected["HostConfig"]
        require(config["NetworkMode"] == "none" and not config.get("Binds")
                and not config.get("Mounts") and not inspected.get("Mounts"),
                "DIAGNOSTIC_REPLAY_ISOLATION_UNVERIFIED")
        attached = Docker(identity, run=functools.partial(subprocess.run, input=payload))
        proc = attached.command_result("container", "start", "--attach", "--interactive", cid, timeout=385)
        result = decode(proc.stdout.strip())
        require(proc.returncode == 0 and result.get("schema") == "porota.iol.focus.v1"
                and result.get("status") in {"PASS", "FAIL"} and inspect_replay()["State"]["OOMKilled"] is False,
                "DIAGNOSTIC_REPLAY_RECEIPT_INVALID")
    finally:
        if inspect_replay()["State"]["Running"] is True:
            manager.docker.call("container", "stop", "--time", "5", cid)
        manager.docker.call("container", "rm", cid)
    require(database_snapshot(root / DB_RELATIVE) == before, "DIAGNOSTIC_REPLAY_DATABASE_CHANGED")
    for role in current["roles"]:
        require(manager.check_role(current, role)["State"]["Running"] is True,
                "DIAGNOSTIC_REPLAY_RUNTIME_STOPPED")
    result.update(expected, network="NONE", operational_mounts=0, real_orders_sent=before["real_orders_sent"],
                  workspace="DROPLET_DISPOSABLE_CONTAINER", observed_at=datetime.now(timezone.utc).isoformat())
    print(json.dumps(result, sort_keys=True))
"""


def browser_error(error):
    description = str(error)
    code = NETWORK_ERROR.search(description) or PROOF_ERROR.fullmatch(description)
    if code:
        return code.group()
    if "interrupted by another navigation" in description:
        return "NAVIGATION_INTERRUPTED"
    if "Execution context was destroyed" in description:
        return "BROWSER_CONTEXT_REPLACED"
    return type(error).__name__


def navigation_event(kind, request, visual, base_url, detail):
    url = urlsplit(request.url)
    return {
        "event": kind,
        "path": url.path if url.path in visual.CANONICAL_PATHS else "OTHER",
        "same_origin": request.url.startswith(base_url + "/"),
        "filter_query": "q" in parse_qs(url.query, keep_blank_values=True),
        **detail,
    }


def traced(page, operation, visual, base_url, collected):
    def on_response(response):
        if response.request.resource_type == "document":
            collected.append(navigation_event("response", response.request, visual, base_url,
                {"status": response.status, "projection": response.headers.get("x-porota-projection") == visual.PROJECTION_SCHEMA}))

    def on_failure(request):
        if request.resource_type == "document":
            code = NETWORK_ERROR.search(request.failure or "")
            collected.append(navigation_event("request_failed", request, visual, base_url,
                {"reason": code.group() if code else "REQUEST_FAILED"}))

    page.on("response", on_response)
    page.on("requestfailed", on_failure)
    try:
        return operation()
    finally:
        page.remove_listener("response", on_response)
        page.remove_listener("requestfailed", on_failure)


def observe_navigation(visual, base_url, output):
    from playwright.sync_api import Error

    original_route, original_controls = visual.audit_route, visual.audit_controls

    def traced_audit(operation, stage):
        @wraps(operation)
        def record(page, *args):
            row = args[-1] if stage == "route" else args[0]
            events = []
            try:
                return traced(page, lambda: operation(page, *args), visual, base_url, events)
            except Error as error:
                row["failure_stage"] = stage
                row["browser_error"] = browser_error(error)
                row["navigation_events"] = events
                raise
        return record

    visual.audit_route = traced_audit(original_route, "route")
    visual.audit_controls = traced_audit(original_controls, "controls")
    canonical = output["canonical"]
    try:
        visual.navigate(base_url, canonical)
        visual.require_full_coverage(canonical)
        canonical["state"] = "VERIFICADO"
    except (Error, AssertionError, ValueError) as error:
        canonical.update(state="BLOQUEADO", reason=browser_error(error))
    finally:
        visual.audit_route, visual.audit_controls = original_route, original_controls


def independent_checks(visual, base_url, output):
    from playwright.sync_api import Error, sync_playwright

    def read_only(route):
        if route.request.method == "GET" and route.request.url.startswith(base_url + "/"):
            route.continue_()
        else:
            route.abort()

    with sync_playwright() as playwright:
        with playwright.chromium.launch(channel="chrome") as browser:
            context = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
            context.route("**/*", read_only)
            output["independent"] = []
            for path in BASELINE_FAILURES:
                page = context.new_page()
                page.set_default_timeout(5_000)
                row = {"path": path, "events": []}
                output["independent"].append(row)

                def check():
                    response = page.goto(base_url + path, wait_until="domcontentloaded", timeout=8_000)
                    content = page.locator("#terminal-content")
                    row["initial_http"] = response.status if response else None
                    row["view_matches"] = (content.get_attribute("data-view", timeout=2_000)
                                           == "/".join(visual.CANONICAL_PATHS[path]))
                    if path in FILTER_PATHS:
                        try:
                            visual.audit_controls(page, row, time.monotonic() + 12)
                        except Error as error:
                            row["filter_error"] = browser_error(error)
                        direct = page.goto(base_url + path + "?q=RC6_AUDIT_FILTER",
                                           wait_until="domcontentloaded", timeout=8_000)
                        row["direct_filter_http"] = direct.status if direct else None
                        row["direct_filter_view_matches"] = (content.get_attribute("data-view", timeout=2_000)
                                                            == "/".join(visual.CANONICAL_PATHS[path]))
                        row["direct_filter_labels"] = content.evaluate(visual.UNKNOWN_AUDIT)

                try:
                    traced(page, check, visual, base_url, row["events"])
                except (Error, ValueError) as error:
                    row["reason"] = browser_error(error)
                finally:
                    page.close()

            page = context.new_page()
            page.set_default_timeout(5_000)
            try:
                output["selected_identity"] = visual.audit_selected_identity(page, base_url, time.monotonic() + 30)
            except (Error, AssertionError, ValueError) as error:
                output["selected_identity"] = {"state": "BLOQUEADO", "reason": browser_error(error)}
            try:
                page.goto(base_url + "/sistema/validacion", wait_until="domcontentloaded", timeout=8_000)
                visual.audit_milestones(page, output)
            except (Error, AssertionError, ValueError) as error:
                output["milestone_reason"] = browser_error(error)


def dashboard(reference, destination):
    from scripts import rc6_dashboard_playwright_postdeploy as visual

    receipt = visual.decode_receipt(reference.read_bytes())
    expected = visual.coordinates(receipt)
    visual.validate_runtime_receipt(receipt, expected, 0)
    output = {**expected, "read_only": True, "real_orders_sent": receipt["real_orders_sent"],
              "canonical": {"routes": []}}
    try:
        with visual.dashboard_tunnel(expected, os.environ) as base_url:
            observe_navigation(visual, base_url, output)
            independent_checks(visual, base_url, output)
        output["release_identity_rechecked"] = True
    finally:
        destination.write_text(json.dumps(output, sort_keys=True) + "\n", encoding="utf-8")


def replay():
    from scripts import rc6_iol_offhost as suite

    summarize = suite.summarize_focus

    def summarize_with_cases(junit, exit_code, *, gateway_ipc):
        summary = summarize(junit, exit_code, gateway_ipc=gateway_ipc)
        failures = []
        if junit.is_file():
            for case in ElementTree.parse(junit).iter("testcase"):
                for kind in ("failure", "error", "skipped"):
                    entry = case.find(kind)
                    if entry is not None:
                        frames = re.findall(r"(tests/[A-Za-z0-9_/]+\.py:\d+): ([A-Za-z0-9_]+)", entry.text or "")
                        failures.append({"case": suite._test_name(case), "kind": kind, "frames": frames[-3:]})
        summary.update(failed_cases=failures, exit_code=exit_code)
        return summary

    suite.summarize_focus = summarize_with_cases
    print(json.dumps(suite.run_fixture_suite(), sort_keys=True))


def droplet_replay(reference, destination):
    from scripts import rc6_dashboard_playwright_postdeploy as visual
    from scripts.porota_actions_host import connection, require, ssh_run

    runtime = visual.decode_receipt(reference.read_bytes())
    expected = visual.coordinates(runtime)
    visual.validate_runtime_receipt(runtime, expected, 0)
    with connection(os.environ) as (ssh, _, _):
        result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-c", REMOTE_REPLAY, json.dumps(expected)],
                         data=Path(__file__).read_bytes(), timeout=410)
    require(result.returncode == 0, "DIAGNOSTIC_REPLAY_HOST_FAILED")
    proof = visual.decode_receipt(result.stdout)
    require(all(proof.get(key) == value for key, value in expected.items()) and
            proof["real_orders_sent"] == 0 and proof["network"] == "NONE" and proof["operational_mounts"] == 0,
            "DIAGNOSTIC_REPLAY_PROOF_MISMATCH")
    destination.write_text(json.dumps(proof, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "replay":
        replay()
    elif len(sys.argv) == 4 and sys.argv[1] == "dashboard":
        dashboard(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 4 and sys.argv[1] == "droplet-replay":
        droplet_replay(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        raise SystemExit("usage: diagnostics.py replay | {dashboard,droplet-replay} REFERENCE OUTPUT")

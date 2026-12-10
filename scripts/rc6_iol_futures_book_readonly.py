"""One-shot, allowlisted read of DLR market data from an existing IOL REST session."""
from __future__ import annotations

from datetime import datetime, time, timezone
import inspect
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from urllib.parse import quote
from zoneinfo import ZoneInfo

SOURCE = "50b5e81746cc941c23f38b06410874cbb98e4748"
TREE = "ede84fddbb656c10885c6062df9cf4f1f2baecae"
PRODUCT = "e709d8be4b77623f858ab1c208587046bd20dba4"
MARKET = "ROFX"
SYMBOL = "DLR/DIC26"
SCHEMA = "rc6.iol.futures-book.readonly.v1"


def sample():
    from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly, _aware_time
    from rc6_iol_market_gateway import iol_gateway_socket_path
    from time import time as clock

    database = "/app/data/paper_v17/observer_v17.db"
    result = {"observations": [], "wire_reads": 0, "reauthenticated": False,
              "observed_at": datetime.now(timezone.utc).isoformat(), "real_orders_sent": None}
    if (os.environ.get("POROTA_RELEASE_SOURCE_SHA") not in (None, SOURCE)
            or os.getenv("DASHBOARD_OPERATION_MODE") != "PRODUCTION_PAPER"
            or os.getenv("EXECUTION_MODE") != "SIMULATION"
            or os.getenv("REAL_ORDER_CAPABILITY") != "BLOCKED"
            or os.getenv("POROTA_RC6_MARKET_PROVIDER") != "IOL_REST"):
        return dict(result, state="INSTALLED_PAPER_PROFILE_UNVERIFIED")
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT mode, real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if row != ("PRODUCTION_PAPER", 0) or type(row[1]) is not int:
            return dict(result, state="PAPER_GUARD_UNVERIFIED")
        result["real_orders_sent"] = row[1]
        now = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires"))
        if now.date().isoformat() != "2026-12-10" or not time(10) <= now.time() < time(10, 20):
            return dict(result, state="OUTSIDE_ONE_SHOT_WINDOW")
        rest = IOLRestReadOnly(iol_gateway_socket_path(database).parent / "rest-session", allow_renew=False)
        try:
            token = rest._session(clock())["access_token"]
        except IOLRestError:
            return dict(result, state="NO_ACTIVE_IOL_REST_SESSION")
        for endpoint in ("quote", "depth"):
            item = {"endpoint": endpoint, "symbol_requested": SYMBOL, "market_requested": MARKET}
            result["observations"].append(item)
            try:
                payload = rest._request(f"/broker/market-data/{quote(SYMBOL, safe='')}/{endpoint}",
                    query={"market": MARKET, "term": "T0"}, token=token)
            except IOLRestError as error:
                item.update(http_status=error.status_code,
                            state="HTTP_REJECTED" if error.status_code else "RESPONSE_UNVERIFIED")
                if error.status_code in (401, 403, 429) or error.status_code is None:
                    break
                continue
            item.update(http_status=200, state="RESPONSE_RECEIVED")
            if isinstance(payload, dict):
                item["exact_symbol"] = payload.get("symbol") == SYMBOL
                item["exact_market"] = payload.get("market") == MARKET
                item["provider_last_updated"] = _aware_time(payload.get("last_updated"))
                item["has_bid"] = bool(payload.get("bids"))
                item["has_ask"] = bool(payload.get("asks"))
        result["wire_reads"] = rest.wire_attempts
        if db.execute("SELECT mode, real_orders_sent FROM observer_state WHERE id=1").fetchone() != row:
            return dict(result, state="PAPER_GUARD_CHANGED", real_orders_sent=None)
        return dict(result, state="OBSERVED")


def on_host(product, source, tree):
    account = pwd.getpwuid(os.getuid())
    if not (account.pw_name == "porotaadmin" and account.pw_uid == os.geteuid() > 0):
        raise ValueError("ROOTLESS_OPERATOR_UNVERIFIED")
    path = Path(account.pw_dir) / ".local/state/porota-rc6/current.json"
    meta = path.lstat()
    if (any(item.is_symlink() for item in path.parents) or not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != account.pw_uid or meta.st_mode & 0o077 or meta.st_size > 131072):
        raise ValueError("PRIVATE_RELEASE_STATE_UNVERIFIED")
    installed = json.loads(path.read_text())
    if (installed.get("state") != "VALIDADO_RUNTIME" or installed.get("source_sha") != source
            or installed.get("source_tree") != tree or installed.get("market_provider") != "IOL_REST"
            or type(installed.get("real_orders_sent")) is not int or installed["real_orders_sent"] != 0):
        raise ValueError("INSTALLED_RELEASE_CHANGED")
    cid = installed["roles"]["observer"]
    image_id = installed["image_id"]
    if not re.fullmatch(r"[0-9a-f]{64}", cid) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ValueError("INSTALLED_ID_UNVERIFIED")
    docker = ["/usr/bin/docker", "--host", f"unix:///run/user/{account.pw_uid}/porota-rc6-docker.sock"]
    observed = subprocess.run([*docker, "container", "inspect", "--format", "{{.Image}} {{.State.Running}}", cid],
                              capture_output=True, text=True, timeout=8, check=True).stdout.strip()
    if observed != f"{image_id} true":
        raise ValueError("INSTALLED_OBSERVER_UNVERIFIED")
    child = subprocess.run([*docker, "container", "exec", "-i", cid, "python", "-B", "-"],
                           input=sys.stdin.buffer.read(24576), capture_output=True, timeout=23)
    if child.returncode or len(child.stdout) > 4096:
        raise ValueError("OBSERVER_PROBE_UNVERIFIED")
    result = json.loads(child.stdout)
    if not isinstance(result, dict) or result.get("wire_reads", -1) not in (0, 1, 2):
        raise ValueError("OBSERVER_RECEIPT_UNVERIFIED")
    result.update(schema="rc6.iol.futures-book.readonly.v1", product_sha=product,
                  source_sha=source, source_tree=tree, read_only=True, legacy_calls=0,
                  real_order_routes_called=0)
    print(json.dumps(result, sort_keys=True, allow_nan=False))


def main():
    from scripts.porota_actions_host import connection, ssh_run

    preamble = Path(__file__).read_text().split("def sample():", 1)[0]
    to_container = (preamble + inspect.getsource(sample) + "\nprint(json.dumps(sample(), allow_nan=False))\n").encode()
    host_program = preamble + inspect.getsource(on_host) + "\non_host(*sys.argv[1:])\n"
    try:
        with connection(os.environ) as (ssh, _, _):
            remote = ssh_run(ssh, ["python3", "-B", "-c", host_program, PRODUCT, SOURCE, TREE],
                             data=to_container, timeout=50)
        if remote.returncode or len(remote.stdout) > 4096:
            raise ValueError("REMOTE_READ_UNVERIFIED")
        result = json.loads(remote.stdout)
        if result.get("schema") != SCHEMA or result.get("read_only") is not True:
            raise ValueError("REMOTE_RECEIPT_UNVERIFIED")
    except (OSError, ValueError):
        result = {"schema": SCHEMA, "state": "NO_VERIFICADO", "reason": "REMOTE_READ_UNVERIFIED"}
    Path(sys.argv[1]).write_text(json.dumps(result, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result.get("state") != "NO_VERIFICADO" else 1


if __name__ == "__main__":
    raise SystemExit(main())

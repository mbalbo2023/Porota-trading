#!/usr/bin/env python3
"""Independent PAPER alert if GitHub's RC6 market schedule goes silent.

This systemd timer job reads GitHub's public Actions metadata, never the trading
database or a provider. Its own state file is separate from trading SQLite.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from _version import MODE, EXECUTION, REAL_ORDER_CAPABILITY
from bn_telegram_bus import DeliveryError, TelegramTransport
from rc6_scheduler_snapshot import observation_calendar


RUNS_URL = ("https://api.github.com/repos/mbalbo2023/Porota-trading/actions/"
            "workflows/rc6-market-watch-readonly.yml/runs?event=schedule&per_page=3")
STATE = Path("/app/data/paper_v17/market_watch_silence.json")
ART = ZoneInfo("America/Argentina/Buenos_Aires")
WORKFLOW = ".github/workflows/rc6-market-watch-readonly.yml"
MAX_AGE_SECONDS = 25 * 60  # Two ten-minute intervals plus five minutes of jitter.
ROOT = Path(__file__).resolve().parent
RETIREMENT_POLICY = "ops/policy/retired-workflows.json"
PRODUCER_RETIRED = "PRODUCER_RETIRED_NO_ADMITTED_SUCCESSOR"
PRODUCER_UNVERIFIED = "PRODUCER_AUTHORITY_UNVERIFIED"
MAX_POLICY_BYTES = 1024 * 1024


def _unique_mapping(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("DUPLICATE_POLICY_KEY")
        result[key] = value
    return result


def producer_block_reason(root=ROOT):
    """No current source-admitted successor to the retired schedule.

    Never infer admission from a missing retirement row or a restored file.
    A successor needs its own reviewed producer/receipt identity and independent
    workflow-authority gate; the historical endpoint is not that successor.
    Read only the immutable packaged policy, never remote GitHub metadata.
    """
    path = root / RETIREMENT_POLICY
    try:
        meta = path.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > MAX_POLICY_BYTES:
            return PRODUCER_UNVERIFIED
        with path.open("rb") as stream:
            raw = stream.read(MAX_POLICY_BYTES + 1)
        if len(raw) > MAX_POLICY_BYTES:
            return PRODUCER_UNVERIFIED
        policy = json.loads(raw, object_pairs_hook=_unique_mapping)
        if policy["schema"] != "porota.retired-workflows.v1":
            return PRODUCER_UNVERIFIED
        catalog, retired = policy["workflow_catalog"], policy["retired"]
        if not isinstance(catalog, dict) or not isinstance(retired, list):
            return PRODUCER_UNVERIFIED
        rows = [row for row in retired if row["path"] == WORKFLOW]
        if (len(rows) == 1 and rows[0]["compaction"]["status"] == "SOURCE_RETIRED_ONLY_PROPOSED"
                and Path(WORKFLOW).name not in catalog
                and not (root / WORKFLOW).exists()
                and not (root / WORKFLOW).is_symlink()):
            return PRODUCER_RETIRED
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return PRODUCER_UNVERIFIED
    return PRODUCER_UNVERIFIED


def active_window(now: datetime) -> bool:
    if now.tzinfo is None:
        return False
    local = now.astimezone(ART)
    minutes = local.hour * 60 + local.minute
    # First expected scheduled run is 10:37 ART. Give two full intervals.
    if not 11 * 60 + 2 <= minutes < 17 * 60 + 15:
        return False
    calendar = observation_calendar(local.date())
    return calendar is not None and calendar.es_dia_habil_operativo(local.date())


def latest_schedule(*, opener=urlopen):
    if reason := producer_block_reason():
        raise ValueError(reason)
    request = Request(RUNS_URL, headers={"Accept": "application/vnd.github+json",
                                         "User-Agent": "porota-rc6-paper-silence/1"})
    with opener(request, timeout=6) as response:
        raw = response.read(131073)
    if len(raw) > 131072:
        raise ValueError("GITHUB_RESPONSE_OVERSIZE")
    payload = json.loads(raw)
    runs = payload.get("workflow_runs")
    if not isinstance(runs, list):
        raise ValueError("GITHUB_RESPONSE_INVALID")
    # A newly queued run must neither count as a completed check nor hide
    # the preceding genuine observation within the existing 25-minute window.
    for run in runs[:3]:
        if not isinstance(run, dict) or run.get("event") != "schedule" or (
                run.get("path") != WORKFLOW or run.get("head_branch") != "main"):
            raise ValueError("GITHUB_RUN_IDENTITY_INVALID")
        if (run.get("status") != "completed" or type(run.get("run_attempt")) is not int
                or run["run_attempt"] != 1):
            continue
        stamp = datetime.fromisoformat(str(run["run_started_at"]).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("GITHUB_RUN_CLOCK_INVALID")
        return stamp.astimezone(timezone.utc)
    return None


def classify(now: datetime, last: datetime | None) -> str:
    if last is None:
        return "SILENT"
    age = (now - last).total_seconds()
    return "OK" if 0 <= age <= MAX_AGE_SECONDS else "SILENT"


def load_state(path=STATE):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISREG(meta.st_mode) or meta.st_size > 4096:
        raise ValueError("STATE_UNVERIFIED")
    with path.open("rb") as stream:
        record = json.loads(stream.read(4097))
    message_id = record.get("message_id") if isinstance(record, dict) else None
    if (not isinstance(record, dict) or
            record.get("schema") != "rc6.market-watch-silence.v1" or
            record.get("status") not in {"OK", "SILENT", "UNKNOWN"} or
            not isinstance(message_id, str) or not message_id.isdigit() or
            int(message_id) <= 0):
        raise ValueError("STATE_UNVERIFIED")
    return record


def save_state(path: Path, status: str, message_id: str, now: datetime):
    record = {"schema": "rc6.market-watch-silence.v1", "status": status,
              "acknowledged_at": now.isoformat(), "message_id": message_id}
    fd, name = tempfile.mkstemp(prefix=".market-watch-silence-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def tick(*, now=None, path=STATE, fetch=latest_schedule, send=None):
    now = now or datetime.now(timezone.utc)
    if (MODE, EXECUTION, REAL_ORDER_CAPABILITY) != (
            "PRODUCTION_PAPER", "SIMULATED", "BLOCKED"):
        return {"status": "BLOCKED_NON_PAPER", "delivery": "NOT_CALLED"}
    if not active_window(now):
        return {"status": "OUTSIDE_WINDOW", "delivery": "NOT_CALLED"}
    if reason := producer_block_reason():
        # Do not mutate the old transition state or notify for a nonexistent
        # producer. The degraded receipt is deliberately not success.
        return {"status": reason, "delivery": "NOT_CALLED"}
    try:
        last = fetch()
        status = classify(now, last)
    except (OSError, ValueError, KeyError, TypeError, TimeoutError):
        status, last = "UNKNOWN", None
    try:
        prior = load_state(path)
    except (OSError, ValueError, TypeError):
        return {"status": "STATE_UNVERIFIED", "delivery": "NOT_CALLED"}
    if status == prior.get("status") or (status == "OK" and not prior):
        return {"status": status, "delivery": "NO_TRANSITION"}
    if send is None:
        token, chat = os.getenv("TELEGRAM_BOT_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", "")
        if not token or not chat:
            return {"status": status, "delivery": "NOT_CONFIGURED"}
        send = TelegramTransport(token, chat)
    body = ("POROTA RC6 | SIMULACIÓN | MONITOR_SCHEDULE_" + status + "\n"
            "GitHub Actions schedule; PAPER/SHADOW ONLY; este watchdog no llama rutas de órdenes.\n"
            "Última ejecución programada: " + (last.isoformat() if last else "NO_VERIFICADO")
            + "\nUTC: " + now.isoformat()
            + "\nID: RC6-MARKET-WATCH-SILENCE-" + status)
    try:
        mid = send(body)
        if not isinstance(mid, str) or not mid.isdigit() or int(mid) <= 0:
            raise ValueError("MISSING_MESSAGE_ID")
        save_state(path, status, mid, now)
    except (DeliveryError, OSError, ValueError, TypeError):
        return {"status": status, "delivery": "UNVERIFIED"}
    return {"status": status, "delivery": "SENT", "message_id": mid}


def result_exit_code(result):
    return (0 if result["delivery"] in {"SENT", "NO_TRANSITION", "NOT_CALLED"}
            and result["status"] not in {"STATE_UNVERIFIED", "BLOCKED_NON_PAPER",
                                         PRODUCER_RETIRED, PRODUCER_UNVERIFIED}
            else 2)


if __name__ == "__main__":
    result = tick()
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(result_exit_code(result))

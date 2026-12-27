"""RC6 A358: GitHub-only independent heartbeat for Market Watch schedule.

Reads GitHub Actions API, never connects to a broker, droplet, or trading DB.
It cannot make GitHub's own schedule reliable; an external consumer must also
monitor its alerts and absence. Every output is sanitized and bounded.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from scripts.rc6_market_watch_calendar import observation_day
else:  # Frozen direct-script invocation: keep its own import namespace.
    from rc6_market_watch_calendar import observation_day

REPO = "mbalbo2023/Porota-trading"
WORKFLOW_ID = 384354765
# A358 notifications route to the active successor; legacy #732 is closed to comments.
ISSUE = 1093
ART = ZoneInfo("America/Argentina/Buenos_Aires")
MAX_REPLY = 512 * 1024
GRACE_MINUTES = 12
EXPECTED_CADENCE_MINUTES = 10
FINAL_CRON_ART = time(18, 7)
DEDUPE_PAGE_SIZE = 5
DEDUPE_MAX_COMMENTS = 500
# A715: tiny bounded GitHub REST pages; never lift the 512-KiB response guard.
SCHEDULE_PAGE_SIZE = 10
SCHEDULE_MAX_PAGES = 12
LATE_SURVEILLANCE_START = date(2026, 11, 2)
LATE_SURVEILLANCE_END = date(2026, 12, 31)
SAFE_ERROR_CLASSES = frozenset({
    "A358_INVALID_ENDPOINT", "A358_API_RESPONSE_TOO_LARGE",
    "A358_INVALID_POST_TARGET", "A358_DATE_ART_INVALID",
    "A358_COMMENTS_SHAPE_INVALID", "A358_UNBOUNDED_DEDUPE",
    "A358_REPORT_TOO_LARGE", "A358_COMMENT_NOT_CREATED",
})


class A358SafeError(ValueError):
    """Expose a stable code, never a provider error body, URL or token."""

    def __init__(self, code):
        self.code = code if code in SAFE_ERROR_CLASSES else "A358_UNCLASSIFIED_ERROR"
        super().__init__(self.code)


def safe_error_class(exc):
    if isinstance(exc, A358SafeError):
        return exc.code
    if isinstance(exc, HTTPError):
        return "A358_HTTP_ERROR"
    if isinstance(exc, URLError):
        return "A358_NETWORK_ERROR"
    if isinstance(exc, json.JSONDecodeError):
        return "A358_JSON_ERROR"
    if isinstance(exc, OSError):
        return "A358_OS_ERROR"
    if isinstance(exc, KeyError):
        return "A358_KEY_ERROR"
    if isinstance(exc, TypeError):
        return "A358_TYPE_ERROR"
    return "A358_VALUE_ERROR"


def parse_clock(value):
    if not isinstance(value, str):
        return None
    try:
        d = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except ValueError:
        return None


def slots(day, *, day_status=None):
    """Only useful Market Watch slots; ignore before 10:30 ART."""
    base = datetime(day.year, day.month, day.day, tzinfo=ART)
    if day_status is None:
        day_status = observation_day(day)
    if base.weekday() >= 5 or day_status not in {"REGULAR", "LIMITED_T1_SOURCE_ONLY"}:
        return []
    minutes = [(h, m) for h in range(10, 18) for m in (7, 17, 27, 37, 47, 57)
               if (h > 10 or m >= 30)]
    minutes.append((FINAL_CRON_ART.hour, FINAL_CRON_ART.minute))
    close = host_window_close(day)
    times = (base.replace(hour=h, minute=m).astimezone(timezone.utc) for h, m in minutes)
    return [slot for slot in times if slot < close]


def host_window_close(day):
    """Mirror the existing Market Watch gate, without opening the host.

    A genuine scheduled run after this instant may be useful for diagnosing
    GitHub event delivery, but its workflow intentionally skips host evidence.
    """
    late = LATE_SURVEILLANCE_START <= day <= LATE_SURVEILLANCE_END
    return datetime(day.year, day.month, day.day, 18 if late else 17, 15,
                    tzinfo=ART).astimezone(timezone.utc)


def api_page_covers_art_day(runs, now, *, page_size=100):
    """A full first API page proves coverage only if it crosses ART midnight."""
    if not isinstance(runs, list) or len(runs) > page_size or now.tzinfo is None:
        return False
    stamps = []
    for run in runs:
        stamp = parse_clock(run.get("created_at")) if isinstance(run, dict) else None
        if stamp is None or stamp > now.astimezone(timezone.utc):
            return False
        stamps.append(stamp)
    if any(previous < following for previous, following in zip(stamps, stamps[1:])):
        return False
    if len(runs) < page_size:
        return True
    local = now.astimezone(ART)
    midnight_art = datetime(local.year, local.month, local.day, tzinfo=ART)
    return stamps[-1] < midnight_art.astimezone(timezone.utc)


def classify(runs, now, *, workflow_state=None, grace_minutes=GRACE_MINUTES,
             api_day_covered=True):
    if now.tzinfo is None:
        raise ValueError("A358_CLOCK_NAIVE")
    now = now.astimezone(timezone.utc)
    local = now.astimezone(ART)
    day_status = observation_day(local.date())
    expected = slots(local.date(), day_status=day_status)
    result = {"schema": "rc6.a358.schedule-watch.v1", "date_art": local.date().isoformat(),
              "observed_at_utc": now.isoformat().replace("+00:00", "Z"),
              "read_only": True, "workflow_id": WORKFLOW_ID, "observation_day": day_status,
              "workflow_state": workflow_state or "NO_VERIFICADO",
              "event_required": "schedule", "first_attempt_required": 1,
              "real_order_routes_called": 0, "host_access": False,
              "genuine_runs_today": 0, "overdue_slots_after_last_run": 0,
              "genuine_in_session": 0, "off_session_runs": 0,
              "after_last_declared_slot_count": 0,
              "latest_creation_after_last_slot_lower_bound_seconds": 0,
              "multi_hour_delayed_creation_proven": False,
              "distinct_mature_slot_compatible_count": 0,
              "latest_two_mature_slots_compatible": False,
              "market_watch_runtime_recovered": "NO_VERIFICADO",
              "missing_mature_run_lower_bound": 0, "api_day_covered": bool(api_day_covered),
              "detection_basis": None,
              "last_genuine_run_at_utc": None, "reason": None, "status": "NO_VERIFICADO"}
    if day_status == "NO_VERIFICADO":
        result.update(reason="OBSERVATION_CALENDAR_UNVERIFIED")
        return result
    if not expected:
        result.update(status="NOT_APPLICABLE_CLOSED", reason="WEEKEND_OR_NONSESSION")
        return result
    if workflow_state in {"disabled_manually", "disabled_inactivity", "disabled_fork", "deleted"}:
        result.update(status="P1_WORKFLOW_DISABLED", reason="WORKFLOW_NOT_ACTIVE")
        return result
    valid_by_id = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        if (run.get("event") != "schedule" or run.get("run_attempt") != 1
                or run.get("head_branch") != "main"):
            continue
        stamp = parse_clock(run.get("created_at"))
        if stamp is not None and stamp <= now and stamp.astimezone(ART).date() == local.date():
            run_id = run.get("id")
            if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
                result.update(reason="GENUINE_RUN_ID_MISSING_OR_INVALID")
                return result
            if run_id in valid_by_id and valid_by_id[run_id] != stamp:
                result.update(reason="GENUINE_RUN_ID_CONFLICT")
                return result
            valid_by_id[run_id] = stamp
    valid = sorted(valid_by_id.values())
    result["genuine_runs_today"] = len(valid)
    if valid:
        result["last_genuine_run_at_utc"] = valid[-1].isoformat().replace("+00:00", "Z")
    allowed_start = expected[0]
    # The workflow's local-time gate stops at 18:15 ART (17:15 outside the
    # bounded T+1 period). A creation after it cannot prove host observation,
    # even when the last cron's 12-minute grace has not fully elapsed.
    allowed_end = min(expected[-1] + timedelta(minutes=grace_minutes),
                      host_window_close(local.date()))
    in_session = [stamp for stamp in valid if allowed_start <= stamp < allowed_end]
    result["genuine_in_session"] = len(in_session)
    result["off_session_runs"] = len(valid) - result["genuine_in_session"]
    # The 18:07 cron is declared year-round, even when the host window closes at 17:15.
    last_declared = datetime.combine(local.date(), FINAL_CRON_ART, ART).astimezone(timezone.utc)
    after_final = [stamp for stamp in valid if stamp > last_declared]
    result["after_last_declared_slot_count"] = len(after_final)
    if after_final:
        # A GitHub run created after the FINAL declared cron of the same ART
        # date is incontrovertibly late by at least this much. This cannot
        # attribute it to a particular slot or explain provider internals.
        seconds = int((after_final[-1] - last_declared).total_seconds())
        result["latest_creation_after_last_slot_lower_bound_seconds"] = seconds
        result["multi_hour_delayed_creation_proven"] = seconds >= 3600
    mature = [s for s in expected if s + timedelta(minutes=grace_minutes) <= now]
    # GitHub's run created_at has no scheduled-slot identifier. One cron tick
    # must not be inferred from two jobs that appear in the same minute. The
    # ten-minute cron cadence admits a conservative, NON-overlapping early
    # half-interval for each mature nominal slot: a single timestamp cannot
    # match two slots, and a late burst cannot simulate two on-time slots.
    # Compatibility is not proof of provider internals or runtime recovery.
    half_cadence = timedelta(minutes=EXPECTED_CADENCE_MINUTES) / 2
    eligible_mature = [s for s in mature if allowed_start <= s < allowed_end]
    compatible_slots = [s for s in eligible_mature if any(
        s <= stamp < min(s + half_cadence, allowed_end) for stamp in in_session)]
    result["distinct_mature_slot_compatible_count"] = len(compatible_slots)
    recent_two_compatible = (
        len(eligible_mature) >= 2
        and eligible_mature[-2] in compatible_slots
        and eligible_mature[-1] in compatible_slots)
    result["latest_two_mature_slots_compatible"] = recent_two_compatible
    # A delayed run does NOT prove each individual cron slot ran. For alarms,
    # only compare current absence since the last genuine creation timestamp.
    last = valid[-1] if valid else expected[0] - timedelta(minutes=1)
    late = [s for s in mature if s > last]
    result["overdue_slots_after_last_run"] = len(late)
    result["mature_expected_slots"] = len(mature)
    result["grace_minutes"] = grace_minutes
    # Cardinality alone gives a conservative lower bound; an event created
    # after the final market slot cannot erase earlier uncreated schedule runs.
    result["missing_mature_run_lower_bound"] = max(0, len(mature) - len(valid))
    if not api_day_covered:
        result.update(status="NO_VERIFICADO", reason="SCHEDULE_API_DAY_INCOMPLETE")
    elif result["missing_mature_run_lower_bound"] >= 2:
        result.update(status="P1_SCHEDULE_SILENT", reason="TWO_MATURE_SLOTS_WITHOUT_RUN",
                      detection_basis="MATURE_RUN_COUNT_LOWER_BOUND")
    elif len(late) >= 2:
        result.update(status="P1_SCHEDULE_SILENT", reason="TWO_MATURE_SLOTS_WITHOUT_RUN",
                      detection_basis="OVERDUE_SINCE_LAST_RUN")
    elif workflow_state is not None and workflow_state != "active":
        # Complete run inventory can prove silence even if workflow metadata
        # is unavailable (P1 above); it cannot certify a healthy schedule.
        result.update(status="NO_VERIFICADO", reason="WORKFLOW_STATE_UNVERIFIED")
    elif len(in_session) >= 2:
        gaps = [(a - b).total_seconds() for a, b in zip(in_session[1:], in_session[:-1])]
        result["max_observed_gap_seconds"] = int(max(gaps)) if gaps else 0
        if recent_two_compatible and len(late) == 0:
            result.update(status="RECENT_SCHEDULE_OBSERVED", reason="TWO_GENUINE_FIRST_ATTEMPTS")
        else:
            result.update(status="NO_VERIFICADO", reason="DISTINCT_MATURE_SLOT_EVIDENCE_INSUFFICIENT")
    else:
        result.update(status="NO_VERIFICADO", reason="INSUFFICIENT_IN_SESSION_SCHEDULE_EVIDENCE")
    return result


def _get(url, token):
    if not url.startswith(f"https://api.github.com/repos/{REPO}/"):
        raise A358SafeError("A358_INVALID_ENDPOINT")
    request = Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "rc6-a358-readonly",
        "X-GitHub-Api-Version": "2022-11-28", "Authorization": "Bearer " + token})
    with urlopen(request, timeout=18) as response:
        raw = response.read(MAX_REPLY + 1)
    if len(raw) > MAX_REPLY:
        raise A358SafeError("A358_API_RESPONSE_TOO_LARGE")
    return json.loads(raw)


def fetch_schedule_runs_for_art_day(token, observed_at, *, get=None):
    """Read only the current ART day, with bounded GitHub REST pagination.

    Workflow runs have no reliable slot attribution; this collector proves only
    API-page completeness, not execution punctuality or market data. Any moving
    count, malformed page, boundary ambiguity or cap exhaustion is incomplete,
    and classify() must fail closed to NO_VERIFICADO.
    """
    if not isinstance(observed_at, datetime) or observed_at.tzinfo is None:
        raise A358SafeError("A358_DATE_ART_INVALID")
    observed_at = observed_at.astimezone(timezone.utc)
    art = observed_at.astimezone(ART)
    start_art = datetime(art.year, art.month, art.day, tzinfo=ART)
    start_utc = start_art.astimezone(timezone.utc)
    end_utc = (start_art + timedelta(days=1)).astimezone(timezone.utc)
    created = quote(
        start_utc.strftime("%Y-%m-%dT%H:%M:%SZ") + ".." +
        (end_utc - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        safe="",
    )
    get = get or _get
    collected = []
    seen_ids = set()
    expected_total = None
    for page_number in range(1, SCHEDULE_MAX_PAGES + 1):
        url = (f"https://api.github.com/repos/{REPO}/actions/workflows/"
               f"{WORKFLOW_ID}/runs?event=schedule&created={created}"
               f"&per_page={SCHEDULE_PAGE_SIZE}&page={page_number}")
        payload = get(url, token)
        if not isinstance(payload, dict):
            return collected, False
        total = payload.get("total_count")
        rows = payload.get("workflow_runs")
        if (type(total) is not int or total < 0
                or total > SCHEDULE_PAGE_SIZE * SCHEDULE_MAX_PAGES
                or not isinstance(rows, list) or len(rows) > SCHEDULE_PAGE_SIZE):
            return collected, False
        if expected_total is None:
            expected_total = total
        if total != expected_total:
            return collected, False
        for entry in rows:
            if not isinstance(entry, dict):
                return collected, False
            run_id = entry.get("id")
            when = parse_clock(entry.get("created_at"))
            if (type(run_id) is not int or run_id <= 0 or run_id in seen_ids
                    or when is None or when < start_utc
                    or when >= end_utc or when > observed_at):
                return collected, False
            if entry.get("event") != "schedule":
                return collected, False
            seen_ids.add(run_id)
            collected.append(entry)
        if len(collected) == expected_total:
            return collected, True
        if len(rows) != SCHEDULE_PAGE_SIZE or len(collected) > expected_total:
            return collected, False
    return collected, False


def _post(url, data, token):
    if url != f"https://api.github.com/repos/{REPO}/issues/{ISSUE}/comments":
        raise A358SafeError("A358_INVALID_POST_TARGET")
    request = Request(url, data=json.dumps(data).encode(), method="POST", headers={
        "Accept": "application/vnd.github+json", "Content-Type": "application/json",
        "User-Agent": "rc6-a358-readonly", "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": "Bearer " + token})
    with urlopen(request, timeout=18) as response:
        return response.status


def dedupe_issue(status, receipt, token, *, get=_get, post=_post):
    if status not in {"P1_SCHEDULE_SILENT", "P1_WORKFLOW_DISABLED"}:
        return "NOT_REQUIRED"
    date_art = receipt.get("date_art")
    try:
        if not isinstance(date_art, str) or len(date_art) != 10:
            raise A358SafeError("A358_DATE_ART_INVALID")
        midnight_art = datetime.fromisoformat(date_art).replace(tzinfo=ART)
        if midnight_art.date().isoformat() != date_art:
            raise A358SafeError("A358_DATE_ART_INVALID")
    except ValueError as exc:
        raise A358SafeError("A358_DATE_ART_INVALID") from exc
    # GitHub expects UTC timestamps. 00:00 ART is 03:00 UTC, not 00:00 UTC.
    since = midnight_art.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    marker = f"<!--RC6-A358:{date_art}:{status}-->"
    api = f"https://api.github.com/repos/{REPO}/issues/{ISSUE}/comments"
    # A438: tiny pages keep each GitHub response below MAX_REPLY. A full-page
    # boundary must not be mistaken for the end; ambiguity fails closed.
    found_end = False
    max_pages = DEDUPE_MAX_COMMENTS // DEDUPE_PAGE_SIZE
    for page in range(1, max_pages + 1):
        comments = get(api + f"?since={since}&per_page={DEDUPE_PAGE_SIZE}&page={page}", token)
        if not isinstance(comments, list) or len(comments) > DEDUPE_PAGE_SIZE:
            raise A358SafeError("A358_COMMENTS_SHAPE_INVALID")
        if any(not isinstance(c, dict) or not isinstance(c.get("body"), str)
               for c in comments):
            raise A358SafeError("A358_COMMENTS_SHAPE_INVALID")
        if any(marker in c["body"] for c in comments):
            return "ALREADY_REPORTED"
        if len(comments) < DEDUPE_PAGE_SIZE:
            found_end = True
            break
    if not found_end:
        raise A358SafeError("A358_UNBOUNDED_DEDUPE")
    cause = receipt.get("reason") or "NO_VERIFICADO"
    detail = f"Motivo `{cause}`."
    if status == "P1_SCHEDULE_SILENT":
        basis = receipt.get("detection_basis") or "NO_VERIFICADO"
        detail += (
            f" Criterio `{basis}` con gracia `{receipt.get('grace_minutes', GRACE_MINUTES)} min`.\n\n"
            f"- intervalos maduros `{receipt.get('mature_expected_slots', 'NO_VERIFICADO')}`\n"
            f"- corridas genuinas `{receipt['genuine_runs_today']}` "
            f"(en franja `{receipt.get('genuine_in_session', 'NO_VERIFICADO')}`)\n"
            f"- faltantes por conteo (mínimo) `{receipt.get('missing_mature_run_lower_bound', 'NO_VERIFICADO')}`\n"
            f"- intervalos maduros sin corrida posterior `{receipt['overdue_slots_after_last_run']}`")
    body = (f"{marker}\n## A358 P1 — Market Watch schedule ({receipt['date_art']} ART)\n"
            f"**{status}**. Workflow `{receipt['workflow_state']}` al corte UTC "
            f"`{receipt['observed_at_utc']}`.\n\n{detail}\n\n"
            "Causa en el planificador externo `NO_VERIFICADO`. "
            "Revisar el estado del workflow y su actor. Para acreditar la recuperación, "
            "verificar dos corridas genuinas `event=schedule` y sus recibos de host independientes. "
            "Estado del runtime `NO_VERIFICADO`.\n")
    if len(body) > 2000:
        raise A358SafeError("A358_REPORT_TOO_LARGE")
    response_code = post(api, {"body": body}, token)
    if response_code != 201:
        raise A358SafeError("A358_COMMENT_NOT_CREATED")
    return "ISSUE_COMMENT_CREATED"


def receipt_exit_code(result):
    """Distinguish genuine P1, verified/not-applicable, waiting and unknown evidence.

    A pre-grace wait is expected, not proof of recovery. Once two slots are
    mature, an unverified result must not silently pass the Actions job.
    Only the classifier's actual P1 statuses produce exit 2 and notifications.
    """
    status = result["status"]
    if status.startswith("P1_"):
        return 2
    if status == "NOT_APPLICABLE_CLOSED":
        return 0
    if status == "RECENT_SCHEDULE_OBSERVED":
        # Never accept a healthy status without the evidence it names.
        return 0 if (result.get("workflow_state") == "active"
                     and result.get("api_day_covered") is True
                     and result.get("latest_two_mature_slots_compatible") is True) else 3
    mature = result.get("mature_expected_slots")
    if (status == "NO_VERIFICADO"
            and result.get("reason") in {
                "INSUFFICIENT_IN_SESSION_SCHEDULE_EVIDENCE",
                "DISTINCT_MATURE_SLOT_EVIDENCE_INSUFFICIENT",
            }
            and result.get("workflow_state") == "active"
            and result.get("api_day_covered") is True
            and type(mature) is int and 0 <= mature < 2):
        return 0
    return 3


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--notify", action="store_true")
    args = p.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    result = {"schema": "rc6.a358.schedule-watch.v1", "status": "NO_VERIFICADO",
              "reason": "A358_API_UNAVAILABLE", "read_only": True, "host_access": False,
              "real_order_routes_called": 0}
    exit_code = 0
    try:
        if not token or len(token) < 10:
            raise ValueError("A358_TOKEN_UNAVAILABLE")
        root = f"https://api.github.com/repos/{REPO}/actions"
        meta = _get(root + f"/workflows/{WORKFLOW_ID}", token)
        state = str(meta.get("state", "NO_VERIFICADO"))
        if state not in {"active", "disabled_manually", "disabled_inactivity", "disabled_fork", "deleted", "NO_VERIFICADO"}:
            state = "NO_VERIFICADO"
        observed_at = datetime.now(timezone.utc)
        runs, day_complete = fetch_schedule_runs_for_art_day(token, observed_at)
        result = classify(runs, observed_at, workflow_state=state,
                          api_day_covered=day_complete)
        if args.notify:
            result["notification"] = dedupe_issue(result["status"], result, token)
        exit_code = receipt_exit_code(result)
    except (HTTPError, URLError, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        exit_code = 3
        result["notification"] = "NO_VERIFICADO"
        result["notification_error_class"] = safe_error_class(exc)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print("RC6_A358_STATUS=" + result["status"])
    print("RC6_A358_REASON=" + str(result["reason"]))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())



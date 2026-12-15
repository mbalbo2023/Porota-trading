"""Incremental, observe-only IOL lab. Never a selector, admission or order input."""
import logging
import os
import time

from rc6_dynamic_universe.common import digest, stamp
from . import entry_signals, lab
from .checkpoint_parts import CheckpointParts
from .persistence import EvidenceFiles, checkpoint_ascii_chunks
from .timing import POLL_SECONDS, SOURCE_MAX_AGE_SECONDS

LOG = logging.getLogger("dynamic_shadow")
REPORT = "live-learning.json.gz"
STATE = "live-learning-checkpoint.json.gz"
SCHEMA = "rc6.live-learning.v1"
REPORT_LIMIT = 1024**2
STATE_LIMIT = entry_signals.MAX_CHECKPOINT_BYTES + lab.MAX_CHECKPOINT_BYTES + 4096
BINDINGS = ("session", "source_identity", "runtime_configuration")


def _compatible(state, cut):
    return (isinstance(state, dict)
            and all(cut.get(k) and state.get(k) == cut[k] for k in BINDINGS))


def _live_state(files):
    # Honour the worker's protected paths and the much smaller lab ceiling
    # even if an on-disk state was truncated or expanded unexpectedly.
    state = EvidenceFiles(files.root, protected=files.protected,
                          payload_limit=min(files.payload_limit, STATE_LIMIT)).read(STATE)
    if state is None:
        return {}
    if (state.get("schema") != SCHEMA or
            any(state[k]["last_as_of"] != state["as_of"] for k in ("lab", "entry_signals"))):
        raise ValueError("SHADOW_LEARNING_STATE_INVALID")
    return state


def resume_at_close(files, previous, base):
    """Only bridge the first post-close tick, never replay an older OPEN cursor."""
    try:
        # After the bridge the normal checkpoint already owns subsequent reads.
        if (previous.get("phase") == "CLOSED" and
                previous.get("session") == base["session"]):
            return {}
        prior = _live_state(files)
        if (prior and prior["source_identity"] == base["source_identity"]
                and prior["runtime_configuration"] == base["runtime_configuration"]
                and (not previous or stamp(prior["as_of"]) > stamp(previous["as_of"]))
                and stamp(prior["as_of"]) <= stamp(base["as_of"])):
            return prior
    except (ValueError, KeyError, OSError, EOFError, TypeError, AttributeError):
        LOG.warning("SHADOW_LEARNING_HANDOFF_UNAVAILABLE")
    return {}


def _prior(files, selector):
    state = _live_state(files)
    if _compatible(state, selector):
        return state
    del state
    # Bootstrap once per session from the existing causal checkpoint. Read
    # only the two laboratory roles, never the computed COLD audit or funnel.
    with CheckpointParts(files, checkpoint_ascii_chunks) as parts:
        if _compatible(parts.head, selector):
            return {key: parts.load(key) for key in ("entry_signals", "lab")}
    return {}


def advance(worker, selector, *, clock, started, stop):
    """Publish after the selector, inside its remaining sleep, on the same writer."""
    from .worker import durable_report_view, session_context

    deadline = started + POLL_SECONDS

    def available(seconds):
        return not stop.is_set() and time.monotonic() + seconds < deadline

    if (selector.get("phase") != "OPEN" or selector.get("status") != "SHADOW_OBSERVING"
            or not all(selector.get(k) for k in BINDINGS)):
        return
    if not available(entry_signals.QUERY_SECONDS + lab.QUERY_SECONDS):
        return
    try:
        with worker.files as files:
            prior = _prior(files, selector)
            at = stamp(clock())
            context = session_context(at)
            if (context["phase"] != "OPEN" or context["session"] != selector["session"]
                    or stamp(selector["as_of"]) > at or not available(entry_signals.QUERY_SECONDS + lab.QUERY_SECONDS)):
                return
            entry, entry_state = entry_signals.evaluate_runtime_entry_signals(
                worker.database, as_of=at, previous=prior.pop("entry_signals", None))
            if not available(lab.QUERY_SECONDS):
                return
            exits, exit_state = lab.evaluate_runtime_lab(
                worker.database, as_of=at, previous=prior.pop("lab", None))
            if not available(0):
                return
            compact = durable_report_view({"engines": {}, "entry_signal_lab": entry,
                                          "economic_exit_lab": exits}, catalog_ready_count=0)
            compact["economic_exit_lab"]["source_read_truncated"] = exits["source_read_truncated"]
            del entry, exits
            binding = {k: selector[k] for k in BINDINGS}
            common = dict(binding, as_of=at.isoformat(), schema=SCHEMA)
            report = dict(common, selector_as_of=selector["as_of"], phase="OPEN",
                          source_sha=os.getenv("POROTA_BUILD_SHA"), source_tree=os.getenv("POROTA_CANDIDATE_TREE_SHA"),
                          mode="SHADOW", entry_authority=False, decision_effect="NONE",
                          provider_requests=0, real_orders_sent=0, real_routes="NOT_CALLED",
                          source_database_effect="READ_ONLY", entry_signal_lab=compact["entry_signal_lab"],
                          economic_exit_lab=compact["economic_exit_lab"])
            if not available(0):
                return
            files.write(STATE, dict(common, entry_signals=entry_state, lab=exit_state), payload_limit=STATE_LIMIT)
            files.write(REPORT, report, payload_limit=REPORT_LIMIT)
    except Exception as error:
        # The selector was already committed. Do not replace its receipt or
        # change the previous lab clock when this optional measurement fails.
        LOG.warning("SHADOW_LIVE_LEARNING_UNAVAILABLE:%s", type(error).__name__)


def read(root, *, now, selection):
    """Bind to the installed selector, with its own clock and a bounded projection."""
    if selection.get("state") != "LIVE_SELECTION":
        return {}
    try:
        report = EvidenceFiles(root, payload_limit=REPORT_LIMIT).read(REPORT)
        current = selection["report"]
        if not _compatible(report, current):
            return {}
        at = stamp(report["as_of"])
        if (report.get("schema") != SCHEMA or report.get("phase") != "OPEN"
                or report["source_sha"] != os.environ["POROTA_BUILD_SHA"]
                or report["source_tree"] != os.environ["POROTA_CANDIDATE_TREE_SHA"]
                or report["mode"] != "SHADOW" or report["source_database_effect"] != "READ_ONLY"
                or report["entry_authority"] is not False or report["decision_effect"] != "NONE"
                or report["real_routes"] != "NOT_CALLED"
                or any(type(report[k]) is not int or report[k] != 0 for k in ("provider_requests", "real_orders_sent"))
                or any(report[k]["as_of"] != report["as_of"] for k in ("entry_signal_lab", "economic_exit_lab"))
                or stamp(report["selector_as_of"]) > min(at, stamp(current["as_of"]))
                or not 0 <= (stamp(now) - at).total_seconds() <= SOURCE_MAX_AGE_SECONDS):
            return {}
        return {"state": "LIVE_LEARNING", "report": report, "pointer": {"generation_id": digest(report)}}
    except (ValueError, KeyError, OSError, EOFError, TypeError, AttributeError, OverflowError):
        return {}

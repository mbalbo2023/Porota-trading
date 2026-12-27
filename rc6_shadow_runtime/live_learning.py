"""Incremental, observe-only IOL lab. Never a selector, admission or order input."""
import logging
from functools import lru_cache
import os
import re
import sqlite3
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
                          payload_limit=min(files.payload_limit, STATE_LIMIT+16*1024)).read(STATE)
    if state is None:
        return {}
    if (state.get("schema") != SCHEMA or
            any(state[k]["last_as_of"] != state["as_of"] for k in ("lab", "entry_signals"))):
        raise ValueError("SHADOW_LEARNING_STATE_INVALID")
    return state


def _paper_close_binding(files, prior, base, expected_configuration):
    """Verify an incumbent PAPER-owned capture without equating the two owners."""
    if not expected_configuration or prior.get("runtime_configuration") != expected_configuration:
        return False
    capture = prior.get("paper_capture")
    fields = {"selector_owner", "selector_as_of", "selector_digest_at_capture", "source_sha", "source_tree"}
    if (not isinstance(capture, dict) or set(capture) != fields
            or capture["selector_owner"] != "PAPER_OPERATIONAL_SELECTOR"
            or any(not isinstance(capture[k],str) or not re.fullmatch(r"[0-9a-f]{40}",capture[k])
                   or capture[k] != os.getenv(env) for k,env in
                   (("source_sha","POROTA_BUILD_SHA"),("source_tree","POROTA_CANDIDATE_TREE_SHA")))
            or not isinstance(capture["selector_digest_at_capture"],str)
            or not re.fullmatch(r"[0-9a-f]{64}",capture["selector_digest_at_capture"])):
        return False
    from .worker import session_context
    from co_market_sessions_hf6 import TZ
    closed = session_context(base["as_of"])
    # CLOSED prepares the next trading session; its cutoff identifies the
    # actual most recently closed session (including weekends/holidays).
    if (closed["phase"] != "CLOSED" or closed["session"] != base.get("session")
            or closed["cutoff"].astimezone(TZ).date().isoformat() != prior.get("session")):
        return False
    captured_at, selector_at = stamp(prior["as_of"]), stamp(capture["selector_as_of"])
    if not 0 <= (captured_at-selector_at).total_seconds() < POLL_SECONDS:
        return False
    for at in (captured_at, selector_at):
        context = session_context(at)
        if context["phase"] != "OPEN" or context["session"] != prior["session"]:
            return False
    report = EvidenceFiles(files.root, protected=files.protected,
                           payload_limit=REPORT_LIMIT).read(REPORT)
    return (isinstance(report,dict) and _compatible(report,prior)
            and all(report.get(k)==capture[k] for k in fields)
            and report.get("schema")==SCHEMA and report.get("phase")=="OPEN"
            and report.get("as_of")==prior["as_of"] and report.get("mode")=="SHADOW"
            and report.get("source_database_effect")=="READ_ONLY"
            and report.get("entry_authority") is False and report.get("decision_effect")=="NONE"
            and report.get("real_routes")=="NOT_CALLED"
            and all(type(report.get(k)) is int and report[k]==0 for k in ("provider_requests","real_orders_sent"))
            and prior["entry_signals"]["checkpoint_sha256"]==entry_signals._fingerprint(prior["entry_signals"])
            and prior["lab"]["checkpoint_sha256"]==lab._checkpoint_hash(prior["lab"]))


def resume_at_close(files, previous, base, *, expected_paper_configuration=None):
    """Only bridge the first post-close tick, never replay an older OPEN cursor."""
    try:
        # After the bridge the normal checkpoint already owns subsequent reads.
        if (previous.get("phase") == "CLOSED" and
                previous.get("session") == base["session"]):
            return {}
        prior = _live_state(files)
        completed=prior.get("deferred_completed") if prior else None
        if (completed and completed.get("source_sha")==os.getenv("POROTA_BUILD_SHA")
                and completed.get("source_tree")==os.getenv("POROTA_CANDIDATE_TREE_SHA")
                and prior["source_identity"]==base["source_identity"]
                and (not previous or stamp(prior["as_of"])>stamp(previous["as_of"]))
                and stamp(prior["as_of"])<=stamp(base["as_of"])):
            # Selector/capacity fingerprint can change at the close. The
            # sealed prospective evaluator configuration was independently
            # checked by _sealed_bridge; normal evaluator fingerprints still
            # enforce their exact own configuration on continuation.
            return prior
        if (prior and prior["source_identity"] == base["source_identity"]
                and (not previous or stamp(prior["as_of"]) > stamp(previous["as_of"]))
                and stamp(prior["as_of"]) <= stamp(base["as_of"])):
            if "paper_capture" in prior:
                if _paper_close_binding(files,prior,base,expected_paper_configuration):
                    return prior
            elif prior["runtime_configuration"] == base["runtime_configuration"]:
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



@lru_cache(maxsize=8)
def _activation_warning(reason, source_sha):
    LOG.warning("SHADOW_DEFERRED_LEARNING_DISABLED:%s",reason)


def _bound_schedule(selection, state):
    """Verify exact receipt binding; STARTED/FAILED never authorize capture."""
    if not isinstance(selection,dict) or selection.get("state")!="PAPER_OPERATIONAL_SELECTION":
        return None
    report=selection.get("report") or {}
    attempt=selection.get("schedule") or {}
    if not isinstance(report,dict) or not isinstance(attempt,dict):
        return None
    planned=report.get("planned_attempt") or {}
    pointer=selection.get("pointer") or {}
    if not isinstance(planned,dict) or not isinstance(pointer,dict):
        return None
    sequence=planned.get("sequence")
    start_digest=planned.get("attempt_start_sha")
    if (type(sequence) is not int or sequence<1 or not isinstance(start_digest,str)
            or not re.fullmatch("[a-f0-9]{64}",start_digest) or attempt.get("state")!=state
            or attempt.get("schema")!="rc6.paper-selector-planned-attempt.v1"
            or not isinstance(attempt.get("prev_terminal_sha"),str)
            or not re.fullmatch("[a-f0-9]{64}",attempt["prev_terminal_sha"])
            or attempt.get("planned_as_of")!=report.get("as_of")
            or attempt.get("sequence")!=sequence or attempt.get("attempt_start_sha")!=start_digest
            or any(attempt.get(k)!=planned.get(k) for k in ("epoch","prev_terminal_sha","planned_as_of"))
            or not isinstance(attempt.get("epoch"),str) or not re.fullmatch("[a-f0-9]{64}",attempt["epoch"])
            or attempt.get("session")!=report.get("session")
            or attempt.get("source_identity")!=report.get("source_identity")
            or attempt.get("source_sha")!=os.getenv("POROTA_BUILD_SHA")
            or attempt.get("source_tree")!=os.getenv("POROTA_CANDIDATE_TREE_SHA")):
        return None
    report_sha=digest(report)
    if pointer.get("generation_id")!=report_sha:
        return None
    if state=="COMMITTED":
        if (not isinstance(attempt.get("terminal_sha"),str) or not re.fullmatch("[a-f0-9]{64}",attempt["terminal_sha"])
                or attempt.get("selector_as_of")!=report.get("as_of") or attempt.get("selector_digest")!=report_sha):
            return None
    elif state=="FAILED":
        if (not isinstance(attempt.get("terminal_sha"),str) or not re.fullmatch("[a-f0-9]{64}",attempt["terminal_sha"])
                or attempt.get("reason") not in {"PAPER_PLANNED_ATTEMPT_FAILED","PAPER_PLANNED_PREVIOUS_UNRESOLVED","PAPER_PLANNED_UNAVAILABLE"}
                or attempt.get("selector_as_of") is not None or attempt.get("selector_digest") is not None):
            return None
    elif state=="STARTED":
        if (attempt.get("terminal_sha") is not None or attempt.get("reason")!="PAPER_PLANNED_NOT_TERMINAL"
                or attempt.get("selector_as_of") is not None or attempt.get("selector_digest") is not None):
            return None
    else:
        return None
    return attempt


def _verified_schedule(selection):
    """Consume only a COMMITTED schedule proof issued by the verified reader."""
    return _bound_schedule(selection,"COMMITTED")


def deferred_activation_status(selection=None, *, requested=None):
    """Current producer has no durable scheduler sequence. Fail closed.

    A latest-file digest or quarter receipt never proves that every intervening
    committed selection was seen. A future producer schema + validated handoff,
    retention, resource and scheduler contract must replace this explicit gate.
    """
    schedule=_verified_schedule(selection)
    if requested is None:
        requested=os.getenv("POROTA_SHADOW_DEFERRED_LEARNING","false").lower()
    if requested in ("false","0","",False):
        status,reason="DISABLED","DEFERRED_NOT_REQUESTED"
    elif requested not in ("true","1",True):
        status,reason="BLOCKED","DEFERRED_ACTIVATION_CONFIG_INVALID"
    elif schedule is None:
        status,reason="BLOCKED","DEFERRED_ACTIVATION_NO_DURABLE_PLANNED_SEQUENCE"
    else:
        status,reason="PREPARING","DEFERRED_INCUMBENT_HANDOFF_REQUIRED"
    return {"status":status,"reason":reason,"enabled":False,"incumbent_learning_continues":True,
            "decision_effect":"NONE","provider_requests":0,"real_orders_sent":0,
            "scope":"CURRENT_PAPER_SELECTOR_PUBLICATION_CONTRACT"}


def commit_incumbent_handoff(files, state, entry_guard, lab_guard, *, selector,schedule=None):
    """Atomically bind successful incumbent native states to same-read anchors.

    Prepared helper only; not a new reading, replay, or activation. It must run
    under the existing exclusive EvidenceFiles writer and exact cut. Future
    activation may use the committed seed; old checkpoint files lack anchors.
    """
    from .deferred_learning import handoff_seed
    if files.lock is None or not _compatible(state,selector):
        raise ValueError("DEFERRED_HANDOFF_WRITER_OR_BINDING")
    if (state.get("schema")!=SCHEMA or any(state[k]["last_as_of"]!=state["as_of"] for k in ("entry_signals","lab"))
            or stamp(selector["as_of"])>stamp(state["as_of"])):
        raise ValueError("DEFERRED_HANDOFF_CLOCK_INVALID")
    sha,tree=os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA")
    if not all(isinstance(k,str) and re.fullmatch("[a-f0-9]{40}",k) for k in (sha,tree)):
        raise ValueError("DEFERRED_HANDOFF_RELEASE_UNVERIFIED")
    seed,anchors=handoff_seed(entry_guard,lab_guard,state["entry_signals"],state["lab"])
    receipt={**{k:state[k] for k in BINDINGS},"source_sha":sha,"source_tree":tree,
             "as_of":state["as_of"],"selector_digest":digest(selector),
             "checkpoints":{k:v["checkpoint_sha256"] for k,v in seed.items()},"anchors":anchors}
    if schedule is not None:
        receipt.update(producer_epoch=schedule["epoch"],producer_sequence=schedule["sequence"],
                       producer_start_digest=schedule["attempt_start_sha"],producer_terminal_sha=schedule["terminal_sha"])
    payload={**state,"deferred_handoff":{**receipt,"sha256":digest(receipt)}}
    # One existing atomic fsync+replace of both checkpoints and their anchors.
    # No standalone anchor file can race ahead of a failed checkpoint write.
    files.write(STATE,payload,payload_limit=STATE_LIMIT+16*1024)
    return payload


def verified_handoff(files, *, selector,schedule=None):
    """Read only the exact committed seed, never fabricate anchors from a later DB."""
    state=EvidenceFiles(files.root,protected=files.protected,
        payload_limit=min(files.payload_limit,STATE_LIMIT+16*1024)).read(STATE)
    receipt=state.get("deferred_handoff") if isinstance(state,dict) else None
    if not isinstance(receipt,dict) or not _compatible(state,selector):
        raise ValueError("DEFERRED_HANDOFF_NOT_COMMITTED")
    core={k:v for k,v in receipt.items() if k!="sha256"}
    selector_matches=(receipt.get("selector_digest")==digest(selector) if schedule is None else
        receipt.get("producer_epoch")==schedule["epoch"] and receipt.get("producer_sequence")==schedule["sequence"]-1
        and receipt.get("producer_terminal_sha")==schedule["prev_terminal_sha"] and stamp(receipt["as_of"])<=stamp(selector["as_of"]))
    if (receipt.get("sha256")!=digest(core) or not selector_matches
            or not _compatible(receipt,selector)
            or receipt.get("source_sha")!=os.getenv("POROTA_BUILD_SHA")
            or receipt.get("source_tree")!=os.getenv("POROTA_CANDIDATE_TREE_SHA")
            or receipt.get("as_of")!=state.get("as_of")
            or state.get("schema")!=SCHEMA):
        raise ValueError("DEFERRED_HANDOFF_MISMATCH")
    seed={"entry":state["entry_signals"],"lab":state["lab"]}
    if (any(v["last_as_of"]!=receipt["as_of"] for v in seed.values())
            or receipt["checkpoints"]!={k:v["checkpoint_sha256"] for k,v in seed.items()}
            or seed["entry"]["checkpoint_sha256"]!=entry_signals._fingerprint(seed["entry"])
            or seed["lab"]["checkpoint_sha256"]!=lab._checkpoint_hash(seed["lab"])):
        raise ValueError("DEFERRED_HANDOFF_STATE_INVALID")
    anchors=receipt["anchors"]
    if any({k:v["cursor"] for k,v in anchors[role].items()}!=state["cursors"] for role,state in seed.items()):
        raise ValueError("DEFERRED_HANDOFF_CURSOR_MISMATCH")
    return seed,anchors


def strict_downstream(worker):
    """IOL's production PAPER follower has no OPEN evaluation authority."""
    return (getattr(worker, "downstream_paper", False) is True
            and getattr(worker, "market_provider", None) == "IOL_REST")


def _closed_only_unverified(reason):
    return {"status": "DEFERRED_CAPTURE_UNRESOLVED", "unresolved_reason": reason,
            "enabled": False, "decision_effect": "NONE"}


def advance(worker, selector, *, clock, started, stop, paper_owned=False,deferred_schedule=None):
    """Publish after the selector, inside its remaining sleep, on the same writer."""
    from .worker import durable_report_view, session_context

    # Defence in depth: the isolated downstream runtime may capture exact
    # facts, but cannot silently fall back to the old online evaluator.
    if strict_downstream(worker):
        return _closed_only_unverified("DEFERRED_CLOSED_ONLY_LEARNING_REQUIRED")
    deadline = started + POLL_SECONDS

    def available(seconds):
        return not stop.is_set() and time.monotonic() + seconds < deadline

    if (selector.get("phase") != "OPEN" or selector.get("status") != ("PAPER_SELECTION_OBSERVED" if paper_owned else "SHADOW_OBSERVING")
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
            entry_kwargs={}
            lab_kwargs={}
            if deferred_schedule is not None:
                from .deferred_learning import HandoffReadGuard
                eg,lg=HandoffReadGuard(),HandoffReadGuard()
                def entry_reader(database,**kwargs):
                    return entry_signals._read_rows(database,**kwargs,_capture=eg)
                def lab_reader(database,at,previous,row_limit):
                    return lab._read(database,at,previous,row_limit,_capture=lg)
                entry_kwargs["_source_reader"]=entry_reader
                lab_kwargs["_source_reader"]=lab_reader
            entry, entry_state = entry_signals.evaluate_runtime_entry_signals(
                worker.database, as_of=at, previous=prior.pop("entry_signals", None),**entry_kwargs)
            if not available(lab.QUERY_SECONDS):
                return
            exits, exit_state = lab.evaluate_runtime_lab(
                worker.database, as_of=at, previous=prior.pop("lab", None),**lab_kwargs)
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
            if paper_owned:
                report.update(selector_owner="PAPER_OPERATIONAL_SELECTOR",
                              selector_digest_at_capture=digest(selector))
                verdict=deferred_activation_status(selector)
                if verdict["status"]!="DISABLED":
                    report["deferred_learning"]=verdict
            if not available(0):
                return
            state=dict(common, entry_signals=entry_state, lab=exit_state)
            if paper_owned:
                state["paper_capture"] = {k:report[k] for k in
                    ("selector_owner","selector_as_of","selector_digest_at_capture","source_sha","source_tree")}
            handoff=False
            if deferred_schedule is not None:
                try:
                    commit_incumbent_handoff(files,state,eg,lg,selector=selector,schedule=deferred_schedule)
                    handoff=True
                    report["deferred_learning"]={"status":"HANDOFF_READY","enabled":False,"decision_effect":"NONE"}
                except (ValueError,TypeError,AttributeError,KeyError,OSError):
                    report["deferred_learning"]={"status":"BLOCKED","reason":"DEFERRED_HANDOFF_UNAVAILABLE","enabled":False,
                        "incumbent_learning_continues":True,"decision_effect":"NONE"}
            if not handoff:
                files.write(STATE,state,payload_limit=STATE_LIMIT)
            files.write(REPORT, report, payload_limit=REPORT_LIMIT)
    except Exception as error:
        # The selector was already committed. Do not replace its receipt or
        # change the previous lab clock when this optional measurement fails.
        LOG.warning("SHADOW_LIVE_LEARNING_UNAVAILABLE:%s", type(error).__name__)


def advance_from_paper(worker, selection, *, clock, stop):
    """New producer already published; do not reconstruct another selection."""
    if selection.get("state") != "PAPER_OPERATIONAL_SELECTION":
        return block_unverified_active_epoch(worker,clock=clock)
    selector = selection["report"]
    if (selector.get("mode") != "PRODUCTION_PAPER" or
            selector.get("selection_authority") != "OBSERVATION_PRIORITY_ONLY" or
            selector.get("entry_authority") is not False):
        return block_unverified_active_epoch(worker,clock=clock)
    from rc6_paper_selection_contract import ledger_source_identity
    try:
        if ledger_source_identity(worker.database) != selector.get("source_identity"):
            return block_unverified_active_epoch(worker,clock=clock)
    except (OSError, sqlite3.Error, ValueError, AttributeError):
        return block_unverified_active_epoch(worker,clock=clock)
    # Preserve original start-to-start budget; no fresh clock for stale cut.
    age = (stamp(clock())-stamp(selector["as_of"])).total_seconds()
    if not 0 <= age < POLL_SECONDS:
        return block_unverified_active_epoch(worker,clock=clock)
    failed_schedule=_bound_schedule(selection,"FAILED")
    strict = strict_downstream(worker)
    verdict=deferred_activation_status(selection, requested=True if strict else None)
    if verdict["status"]=="DISABLED" and _deferred_root_exists(worker):
        # A requested mode change is not permission to abandon an existing
        # epoch. The original owner completes its externally sequenced prefix.
        if _verified_schedule(selection) is not None:
            active=active_deferred_epoch(worker)
            if active:
                return advance_or_capture(worker,selection,schedule=_verified_schedule(selection),
                    clock=clock,started=time.monotonic()-age,stop=stop)
        else:
            blocked=block_unverified_active_epoch(worker,clock=clock,failed_schedule=failed_schedule)
            if blocked is not None:
                return blocked
    if verdict["status"]=="PREPARING":
        return advance_or_capture(worker,selection,schedule=_verified_schedule(selection),
                                  clock=clock,started=time.monotonic()-age,stop=stop)
    if verdict["status"]=="BLOCKED":
        _activation_warning(verdict["reason"],os.getenv("POROTA_BUILD_SHA"))
        blocked=block_unverified_active_epoch(worker,clock=clock,failed_schedule=failed_schedule)
        if blocked is not None:
            return blocked
    if strict:
        # No invented missing capture, no learning from an unproven cut
        # during OPEN, and never modify the PAPER producer or its clocks.
        return _closed_only_unverified(verdict["reason"])
    # Legacy non-production owners retain their historical behaviour.
    return advance(worker, selector, clock=clock, started=time.monotonic()-age,
                   stop=stop, paper_owned=True)


def read(root, *, now, selection):
    """Bind to the installed selector, with its own clock and a bounded projection."""
    if selection.get("state") not in ("LIVE_SELECTION", "PAPER_OPERATIONAL_SELECTION"):
        return {}
    try:
        report = EvidenceFiles(root, payload_limit=REPORT_LIMIT).read(REPORT)
        current = selection["report"]
        expected_owner = "PAPER_OPERATIONAL_SELECTOR" if selection["state"] == "PAPER_OPERATIONAL_SELECTION" else "SHADOW"
        if report.get("selector_owner", "SHADOW") != expected_owner:
            return {}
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
        if expected_owner == "PAPER_OPERATIONAL_SELECTOR":
            recorded_digest = report.get("selector_digest_at_capture")
            if not isinstance(recorded_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", recorded_digest):
                return {}
            matches_current = recorded_digest == digest(current)
            if (report["selector_as_of"] == current["as_of"]) is not matches_current:
                return {}
        result = {"state": "LIVE_LEARNING", "report": report,
                  "pointer": {"generation_id": digest(report)}}
        if expected_owner == "PAPER_OPERATIONAL_SELECTOR":
            result["selector_matches_current_cut"] = matches_current
            verdict=deferred_activation_status(current)
            if verdict["status"]!="DISABLED":
                result["deferred_learning"]=verdict
        return result
    except (ValueError, KeyError, OSError, EOFError, TypeError, AttributeError, OverflowError):
        return {}


# Optional, isolated deferred lane. The incumbent advance(), read() and
# resume_at_close() contracts remain unchanged. Scheduling/ownership and explicit
# handoff from a committed incumbent checkpoint are prerequisites to activation.
def _deferred_environment(journal):
    binding = journal.meta["binding"]
    return (os.getenv("POROTA_BUILD_SHA")==binding["source_sha"]
            and os.getenv("POROTA_CANDIDATE_TREE_SHA")==binding["source_tree"]
            and os.getenv("EXECUTION_MODE")=="SIMULATION"
            and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
            and os.getenv("ALLOW_REAL_ORDERS","false").lower() in ("false","0",""))


def capture_deferred(worker, selection, *, journal, planned_sequence, clock, stop):
    """Capture after the verified PAPER selection; never call either evaluator.

    The caller supplies the external schedule sequence. A missing/stale cut
    marks this epoch incomplete instead of treating later rows as earlier data.
    """
    import sqlite3
    from pathlib import Path
    from .worker import session_context
    from .deferred_learning import Journal
    from rc6_paper_selection_contract import ledger_source_identity
    if not isinstance(journal, Journal):
        raise ValueError("DEFERRED_JOURNAL_REQUIRED")
    started=time.monotonic()
    at=stamp(clock())
    selector=selection.get("report",{})
    selector_digest=digest(selector)
    binding=journal.meta["binding"]
    reason=None
    try:
        context=session_context(at)
        if (not _deferred_environment(journal) or selection.get("state")!="PAPER_OPERATIONAL_SELECTION"
                or selector.get("mode")!="PRODUCTION_PAPER" or selector.get("status")!="PAPER_SELECTION_OBSERVED"
                or selector.get("selection_authority")!="OBSERVATION_PRIORITY_ONLY"
                or selector.get("entry_authority") is not False
                or selector.get("factual_execution")!="NOT_CALLED"
                or selector.get("source_database_effect")!="READ_ONLY"
                or selector.get("real_routes")!="NOT_CALLED"
                or selector.get("production_limits_modified") is not False
                or selection.get("pointer",{}).get("generation_id")!=selector_digest
                or Path(worker.database).resolve(strict=True) not in journal.protected
                or any(type(selector.get(k)) is not int or selector[k]!=0 for k in ("real_orders_sent","provider_requests"))
                or any(selector.get(k)!=binding[k] for k in BINDINGS)
                or context["phase"]!="OPEN" or selector.get("phase")!="OPEN"
                or context["session"]!=binding["session"]):
            reason="DEFERRED_CAPTURE_GUARD"
        elif ledger_source_identity(worker.database)!=binding["source_identity"]:
            reason="DEFERRED_CAPTURE_SOURCE_UNVERIFIED"
        else:
            age=(at-stamp(selector["as_of"])).total_seconds()
            if (stop.is_set() or not 0<=age<POLL_SECONDS-entry_signals.QUERY_SECONDS-lab.QUERY_SECONDS):
                reason="DEFERRED_CAPTURE_WINDOW_EXHAUSTED"
            else:
                journal.capture(worker.database,at,planned_sequence=planned_sequence,
                                selector_as_of=selector["as_of"],selector_digest=selector_digest,
                                deadline=started+POLL_SECONDS-age,producer_proof=selection.get("schedule"))
                return journal.status()
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
        reason="DEFERRED_CAPTURE_SOURCE_UNVERIFIED"
    # Existing unresolved marker (a failed capture) wins over generic guard.
    journal.mark_missed(planned_sequence,at,reason)
    return journal.status()


def _deferred_close_guard(worker,journal,clock,stop):
    import sqlite3
    from contextlib import closing
    from datetime import date
    from pathlib import Path
    from scripts.rc6_source_cycle_dispatch import postclose_window,phase_status
    from .worker import session_context
    from .learning_clock import downstream_learning_closed
    from rc6_paper_selection_contract import ledger_source_identity
    binding=journal.meta["binding"]
    try:
        now=stamp(clock())
        day=date.fromisoformat(binding["session"])
        start,_=postclose_window(day)
        context=session_context(now)
        # Unlike the external EOD source refresh, pure replay may use the
        # entire verified following CLOSED interval; never cross PREOPEN.
        if (stop.is_set() or not _deferred_environment(journal) or not phase_status(start,"business_day")[0]
                or now<start or context["phase"]!="CLOSED" or not downstream_learning_closed(now)
                or context["cutoff"].astimezone(start.tzinfo).date()!=day
                or Path(worker.database).resolve(strict=True) not in journal.protected
                or ledger_source_identity(worker.database)!=binding["source_identity"]):
            return False
        path=Path(worker.database).resolve(strict=True)
        before=path.stat()
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.005)) as db:
            db.execute("PRAGMA query_only=ON")
            row=db.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchone()
        after=path.stat()
        return (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino) and row is not None \
            and row[:2]==("PRODUCTION_PAPER",0) and row[2] in ("CLOSED","MARKET_CLOSED")
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,AttributeError):
        return False


def replay_deferred(worker, *, journal, clock, stop):
    """Replay one original cut under verified CLOSED PAPER safety."""
    from .deferred_learning import Journal
    if not isinstance(journal,Journal):
        raise ValueError("DEFERRED_JOURNAL_REQUIRED")
    def guard():
        return _deferred_close_guard(worker,journal,clock,stop)
    if not guard():
        return {**journal.status(),"status":"DEFERRED_POSTCLOSE_GUARD"}
    journal.replay_one(guard=guard,generated_at=clock())
    return journal.status()


def drain_deferred_postclose(worker, *, journal, clock, stop, max_cuts=8, max_seconds=15):
    """Bounded/idempotent drain primitive, not yet scheduled in current worker."""
    if type(max_cuts) is not int or not 1<=max_cuts<=32 or type(max_seconds) is not int or not 1<=max_seconds<=60:
        raise ValueError("DEFERRED_DRAIN_BUDGET_INVALID")
    deadline=time.monotonic()+max_seconds
    initial=journal.status()
    start=initial["processed"]
    outcome="DEFERRED_DRAIN_BUDGET"
    while not stop.is_set() and time.monotonic()<deadline:
        before=journal.status()
        if not before["backlog"]:
            outcome=before["status"]
            break
        if before["processed"]-start>=max_cuts:
            break
        try:
            after=replay_deferred(worker,journal=journal,clock=clock,stop=stop)
        except (OSError,ValueError,sqlite3.Error,KeyError,TypeError,AttributeError):
            outcome="DEFERRED_REPLAY_UNVERIFIED"
            break
        if after["processed"]!=before["processed"]+1:
            outcome=after["status"]
            break
    return {**journal.status(),"drain_status":outcome,"processed_this_drain":journal.status()["processed"]-start}


def _journal_config(worker,schedule,selector, *, create=False):
    from datetime import date
    from pathlib import Path
    import stat
    from .deferred_learning import MAX_EPOCHS
    parent=Path(worker.root).parent/"dynamic-shadow-deferred"
    epoch=schedule["epoch"]
    day=date.fromisoformat(schedule["session"]).isoformat()
    if any(p.is_symlink() for p in (parent,*parent.parents)):
        raise ValueError("DEFERRED_EPOCH_PATH_UNVERIFIED")
    directory=parent/(day+"-"+epoch)
    if create:
        parent.mkdir(mode=0o700,exist_ok=True)
        if not directory.exists() and len(list(parent.iterdir()))>=MAX_EPOCHS:
            raise ValueError("DEFERRED_EPOCH_RETENTION_LIMIT")
        directory.mkdir(mode=0o700,exist_ok=True)
    if directory.exists():
        for p in (parent,directory):
            st=p.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:
                raise ValueError("DEFERRED_EPOCH_PATH_UNVERIFIED")
    protected=tuple(worker.files.protected)+(worker.database,)
    binding={**{k:selector[k] for k in BINDINGS},"source_sha":schedule["source_sha"],
             "source_tree":schedule["source_tree"],"producer_epoch":epoch}
    return directory/"shadow-cuts.sqlite",binding,protected


def advance_or_capture(worker, selection, *, schedule, clock, started, stop):
    """Single SHADOW child: incumbent anchored cut, then capture-only."""
    from .deferred_learning import Journal
    selector=selection["report"]
    if schedule is None or schedule!=_verified_schedule(selection):
        raise ValueError("DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
    path,binding,protected=_journal_config(worker,schedule,selector)
    existing=active_deferred_epoch(worker)
    if existing and existing!=path:
        return {"status":"DEFERRED_PRIOR_EPOCH_UNRESOLVED","enabled":False}
    if not path.exists():
        try:
            with worker.files as files:
                state=_live_state(files)
                previous=state.get("deferred_handoff") or {}
                if (previous.get("producer_epoch")==schedule["epoch"] and previous.get("producer_sequence")==schedule["sequence"]
                        and previous.get("selector_digest")==digest(selector)):
                    return {"status":"DEFERRED_HANDOFF_READY","enabled":False}
                # A first session cut with no compatible incumbent checkpoint
                # uses the exact native bootstrap tail read, not a live evaluator.
                if schedule["sequence"]==1 and not _prior(files,selector):
                    seed=anchors=None
                else:
                    seed,anchors=verified_handoff(files,selector=selector,schedule=schedule)
            path,binding,protected=_journal_config(worker,schedule,selector,create=True)
            binding["base_producer_sequence"]=schedule["sequence"]-1
            binding["base_terminal_sha"]=schedule["prev_terminal_sha"]
            journal=Journal(path,binding=binding,seed=seed,seed_anchors=anchors,protected=protected)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,sqlite3.Error) as error:
            # No active deferred epoch and no verified handoff: keep incumbent
            # as canonical owner. Do not fabricate anchors or skip work.
            if path.exists():
                raise ValueError("DEFERRED_ACTIVATION_JOURNAL_UNVERIFIED")
            reason = ("DEFERRED_EPOCH_RETENTION_LIMIT" if str(error)=="DEFERRED_EPOCH_RETENTION_LIMIT"
                               else "DEFERRED_INCUMBENT_HANDOFF_REQUIRED")
            if strict_downstream(worker):
                return _closed_only_unverified(reason)
            advance(worker,selector,clock=clock,started=started,stop=stop,paper_owned=True,
                    deferred_schedule=schedule)
            return {"status":reason,"enabled":False}
    else:
        journal=Journal(path,binding=binding,protected=protected,resume=True)
    try:
        status=journal.status()
        if schedule["sequence"]<=status["last_planned_sequence"]:
            return status
        if status["unresolved_sequence"] is not None:
            return status
        return capture_deferred(worker,selection,journal=journal,planned_sequence=schedule["sequence"],
                                clock=clock,stop=stop)
    finally:
        journal.close()


def _sealed_bridge(worker,journal,seal,*,clock,stop):
    """Publish one atomic ordinary-close checkpoint only after exact seal."""
    if not _deferred_close_guard(worker,journal,clock,stop):
        return {"active":True,"status":"DEFERRED_POSTCLOSE_GUARD"}
    binding=journal.meta["binding"]
    expected=seal.get("final_sequence")
    if (seal.get("schema")!="rc6.paper-selector-planned-seal.v1" or seal.get("state")!="SEALED"
            or seal.get("complete") is not True or type(expected) is not int
            or seal.get("epoch")!=binding["producer_epoch"]
            or any(seal.get(k)!=binding[k] for k in ("session","source_sha","source_tree","source_identity"))
            or any(not isinstance(seal.get(k),str) or not re.fullmatch("[a-f0-9]{64}",seal[k])
                   for k in ("final_terminal_sha","seal_sha"))):
        return {"active":True,"status":"DEFERRED_CLOSE_SEAL_UNVERIFIED"}
    before=journal.status()
    if expected!=before["last_planned_sequence"] or before["unresolved_sequence"] is not None:
        if expected>before["last_planned_sequence"] and before["unresolved_sequence"] is None:
            journal.mark_missed(expected,clock(),"DEFERRED_PLANNED_CUT_GAP")
        partial=drain_deferred_postclose(worker,journal=journal,clock=clock,stop=stop)
        return {**partial,"active":True,"status":"DEFERRED_CLOSE_INCOMPLETE"}
    result=drain_deferred_postclose(worker,journal=journal,clock=clock,stop=stop)
    if result["backlog"] or result["unresolved_sequence"] is not None:
        return {**result,"active":True,"status":"DEFERRED_CLOSE_BACKLOG"}
    seed,head=journal.resume_checkpoint(final_planned_sequence=expected,final_terminal_sha=seal["final_terminal_sha"])
    resolved,_=lab._settings(None)
    if resolved!=journal.meta["lab_config"] or journal.meta["entry_config"]!={}:
        return {"active":True,"status":"DEFERRED_CLOSE_EVALUATOR_CONFIG_CHANGED"}
    if not _deferred_close_guard(worker,journal,clock,stop):
        return {"active":True,"status":"DEFERRED_POSTCLOSE_GUARD"}
    as_of=seed["entry"]["last_as_of"]
    if as_of!=seed["lab"]["last_as_of"]:
        raise ValueError("DEFERRED_CLOSE_CHECKPOINT_CLOCK_MISMATCH")
    completed={"status":"DEFERRED_CLOSE_BRIDGED","producer_epoch":binding["producer_epoch"],
               "final_sequence":expected,"seal_sha":seal["seal_sha"],"journal_head":head,
               "source_sha":binding["source_sha"],"source_tree":binding["source_tree"],
               "effective_as_of":as_of,"generated_at":stamp(clock()).isoformat(),
               "decision_effect":"NONE","real_orders_sent":0,"provider_requests":0}
    with worker.files as files:
        current=_live_state(files)
        old=current.get("deferred_completed") or {}
        if (old.get("journal_head")==head and old.get("seal_sha")==seal["seal_sha"]
                and current.get("entry_signals")==seed["entry"] and current.get("lab")==seed["lab"]):
            journal.mark_bridge(head=head,seal_sha=seal["seal_sha"])
            return {**result,"active":False,"status":"DEFERRED_CLOSE_BRIDGED","receipt":old}
        handoff=current.get("deferred_handoff") or {}
        original=journal.meta["seed"]
        if not original["entry"]:
            # Bootstrap had no compatible live state. Refuse to overwrite a
            # new compatible incumbent owner which appeared after that cut.
            if binding["base_producer_sequence"]!=0 or _compatible(current,binding):
                raise ValueError("DEFERRED_CLOSE_CHECKPOINT_OWNER_CHANGED")
        elif (handoff.get("producer_epoch")!=binding["producer_epoch"]
                or handoff.get("producer_sequence")!=binding["base_producer_sequence"]
                or current.get("entry_signals")!=original["entry"]
                or current.get("lab")!=original["lab"]):
            raise ValueError("DEFERRED_CLOSE_CHECKPOINT_OWNER_CHANGED")
        common={**{k:binding[k] for k in BINDINGS},"schema":SCHEMA,"as_of":as_of}
        files.write(STATE,{**common,"entry_signals":seed["entry"],"lab":seed["lab"],
                           "deferred_completed":completed},payload_limit=STATE_LIMIT+16*1024)
    journal.mark_bridge(head=head,seal_sha=seal["seal_sha"])
    return {**result,"active":False,"status":"DEFERRED_CLOSE_BRIDGED","receipt":completed}


# Failed custody scans can be expensive. Retrying uses the ordinary CLOSED
# poll only, never a timer or a new worker; a different source gets its turn.
_ARCHIVE_RETRY_SECONDS = 300


def _archive_completed(worker,path,*,clock,stop):
    from pathlib import Path
    from .deferred_archive import archive_epoch,archive_inventory
    from rc6_paper_selection_contract import root
    retry = getattr(worker,"_deferred_archive_retry",None)
    if retry is not None and retry[0]==path and time.monotonic()<retry[1]:
        return {"archive_state":"NO_VERIFICADO"}
    # A move can leave a new PREPARED destination even after a previous
    # empty restart scan, so invalidate that proof before every move attempt.
    worker._deferred_archive_recovery_checked=False
    try:
        outcome=archive_epoch(path,root(worker.database),clock=clock,stop=stop)
        worker._deferred_archive_retry=None
        inventory=archive_inventory(Path(worker.root).parent,clock=clock,stop=stop)
        return {"archive_state":outcome["state"],"archived_epochs":inventory.get("archived_epochs"),
                "archive_physical_bytes":inventory.get("archive_physical_bytes"),
                "archive_inventory_state":inventory.get("state")}
    except (ValueError,OSError,sqlite3.Error,TypeError,KeyError,AttributeError):
        # Already bridged learning remains authoritative. Raw evidence was
        # not deleted; a prepared but moved archive stays in private custody.
        worker._deferred_archive_retry=(path,time.monotonic()+_ARCHIVE_RETRY_SECONDS)
        return {"archive_state":"NO_VERIFICADO"}


def progress_deferred_close(worker, *, clock, stop):
    """Close scheduler hook. No active epoch means incumbent closes normally."""
    from .deferred_learning import Journal, MAX_EPOCHS
    from rc6_paper_selection_contract import root
    from pathlib import Path
    parent=Path(worker.root).parent/"dynamic-shadow-deferred"
    if not parent.exists():
        return {"active":False,"status":"DEFERRED_NOT_ACTIVE"}
    try:
        from rc6_paper_selector_schedule import planned_session_seal
        paths=sorted(parent.glob("*/shadow-cuts.sqlite"))
        if len(paths)>MAX_EPOCHS:
            return {"active":True,"status":"DEFERRED_EPOCH_RETENTION_LIMIT"}
        active=[p for p in paths if not Journal.bridge_exists(p)]
        if not active:
            if paths:
                archive=_archive_completed(worker,paths[0],clock=clock,stop=stop)
                return {"active":False,"status":"DEFERRED_ARCHIVE_COMPLETED" if archive["archive_state"]=="LOCAL_ARCHIVE_VERIFIED" else "DEFERRED_ARCHIVE_UNVERIFIED",**archive}
            # Verify prepared moves left by any interruption, including a
            # native-window crossing in this same process. Only a terminal
            # complete scan marks recovery checked; NOT_DUE and faults retry.
            if not getattr(worker,"_deferred_archive_recovery_checked",False):
                from .deferred_archive import recover_one_prepared,archive_inventory
                if time.monotonic()<getattr(worker,"_deferred_archive_recovery_retry_after",0):
                    return {"active":False,"status":"DEFERRED_ARCHIVE_UNVERIFIED","archive_state":"NO_VERIFICADO"}
                try:
                    recovered=recover_one_prepared(Path(worker.root).parent,root(worker.database),clock=clock,stop=stop)
                    if recovered["state"]=="LOCAL_ARCHIVE_VERIFIED":
                        worker._deferred_archive_recovery_retry_after=0
                        inventory=archive_inventory(Path(worker.root).parent,clock=clock,stop=stop)
                        return {"active":False,"status":"DEFERRED_ARCHIVE_COMPLETED","archive_state":recovered["state"],
                                "archived_epochs":inventory.get("archived_epochs"),"archive_physical_bytes":inventory.get("archive_physical_bytes"),
                                "archive_inventory_state":inventory.get("state")}
                    if recovered["state"] in {"NO_PREPARED_ARCHIVE","NOT_CREATED"}:
                        worker._deferred_archive_recovery_checked=True
                        worker._deferred_archive_recovery_retry_after=0
                    else:
                        worker._deferred_archive_recovery_retry_after=time.monotonic()+_ARCHIVE_RETRY_SECONDS
                        return {"active":False,"status":"DEFERRED_ARCHIVE_UNVERIFIED","archive_state":"NO_VERIFICADO"}
                except (ValueError,OSError,sqlite3.Error,TypeError,KeyError,AttributeError):
                    worker._deferred_archive_recovery_retry_after=time.monotonic()+_ARCHIVE_RETRY_SECONDS
                    return {"active":False,"status":"DEFERRED_ARCHIVE_UNVERIFIED","archive_state":"NO_VERIFICADO"}
            return {"active":False,"status":"DEFERRED_NOT_ACTIVE"}
        if len(active)!=1:
            return {"active":True,"status":"DEFERRED_CLOSE_CHECKPOINT_OWNER_UNVERIFIED"}
        state=Journal.peek_binding(active[0])
        if (state["source_sha"]!=os.getenv("POROTA_BUILD_SHA")
                or state["source_tree"]!=os.getenv("POROTA_CANDIDATE_TREE_SHA")):
            return {"active":True,"status":"DEFERRED_PRIOR_RELEASE_EPOCH_UNRESOLVED"}
        schedule={"epoch":state["producer_epoch"],"session":state["session"],
                  "source_sha":state["source_sha"],"source_tree":state["source_tree"]}
        path,binding,protected=_journal_config(worker,schedule,state)
        if not path.exists() or path!=active[0]:
            return {"active":True,"status":"DEFERRED_CLOSE_CHECKPOINT_OWNER_UNVERIFIED"}
        journal=Journal(path,binding=binding,protected=protected,resume=True)
        try:
            seal=planned_session_seal(root(worker.database),state["session"],expected_source_identity=state["source_identity"])
            result=_sealed_bridge(worker,journal,seal,clock=clock,stop=stop)
        finally:
            journal.close()
        if result.get("status")=="DEFERRED_CLOSE_BRIDGED" and result.get("active") is False:
            result.update(_archive_completed(worker,path,clock=clock,stop=stop))
        return result
    except (ValueError,OSError,sqlite3.Error,TypeError,KeyError,AttributeError,ImportError):
        # Existing epoch may own cursor. Never fall back to independently
        # advancing the old incumbent checkpoint on unknown close state.
        return {"active":True,"status":"DEFERRED_CLOSE_UNVERIFIED"}


def _deferred_root_exists(worker):
    from pathlib import Path
    try:
        return (Path(worker.root).parent/"dynamic-shadow-deferred").exists()
    except (AttributeError,TypeError):
        return False


def active_deferred_epoch(worker):
    """Return existing unbridged epoch or None; bounded scan, no new files."""
    from pathlib import Path
    from .deferred_learning import Journal, MAX_EPOCHS
    if not _deferred_root_exists(worker):
        return None
    parent=Path(worker.root).parent/"dynamic-shadow-deferred"
    paths=sorted(parent.glob("*/shadow-cuts.sqlite"))
    if len(paths)>MAX_EPOCHS:
        raise ValueError("DEFERRED_EPOCH_RETENTION_LIMIT")
    active=[p for p in paths if not Journal.bridge_exists(p)]
    if len(active)>1:
        raise ValueError("DEFERRED_MULTIPLE_ACTIVE_EPOCHS")
    return active[0] if active else None


def block_unverified_active_epoch(worker,*,clock,failed_schedule=None):
    """Unknown is pending, not a proven miss; never revert an active cursor.

    A terminal FAILED proof or later COMMITTED sequence/close seal will
    establish a true gap. A transient reader lock, STARTED receipt or stale
    duplicate alone cannot prove that the next sequence was missed.
    """
    from .deferred_learning import Journal
    if not _deferred_root_exists(worker):
        return None
    try:
        path=active_deferred_epoch(worker)
        if path is None:
            return None
        state=Journal.peek_binding(path)
        if (state["source_sha"]!=os.getenv("POROTA_BUILD_SHA")
                or state["source_tree"]!=os.getenv("POROTA_CANDIDATE_TREE_SHA")):
            return {"active":True,"status":"DEFERRED_PRIOR_RELEASE_EPOCH_UNRESOLVED"}
        schedule={"epoch":state["producer_epoch"],"session":state["session"],"source_sha":state["source_sha"],
                  "source_tree":state["source_tree"]}
        expected,binding,protected=_journal_config(worker,schedule,state)
        if expected!=path:
            return {"active":True,"status":"DEFERRED_EPOCH_OWNER_UNVERIFIED"}
        journal=Journal(path,binding=binding,protected=protected,resume=True)
        try:
            status=journal.status()
            if status["unresolved_sequence"] is not None:
                return status
            if (failed_schedule is not None
                    and failed_schedule.get("epoch")==state["producer_epoch"]
                    and all(failed_schedule.get(key)==state[key] for key in ("session","source_sha","source_tree","source_identity"))
                    and failed_schedule["sequence"]>status["last_planned_sequence"]):
                journal.mark_missed(failed_schedule["sequence"],clock(),"DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
                return journal.status()
            return {**status,"active":True,"status":"DEFERRED_STATUS_UNAVAILABLE"}
        finally:
            journal.close()
    except (ValueError,OSError,sqlite3.Error,AttributeError,KeyError,TypeError):
        return {"active":True,"status":"DEFERRED_EPOCH_OWNER_UNVERIFIED"}


DEFERRED_STATUS_FILE="deferred-learning-status.json"
DEFERRED_STATUS_SCHEMA="rc6.shadow-deferred-learning-status.v1"


def publish_deferred_status(worker,outcome,*,clock,phase,selection=None):
    """Small independent receipt for analytics only; no ledger or provider I/O."""
    # Existing detailed journaling remains private. Export only fixed public
    # counters/typed status and release/source clocks, never instruments/rows.
    o=outcome if isinstance(outcome,dict) else {}
    status=o.get("status","DEFERRED_OPEN_INCUMBENT_OR_UNAVAILABLE")
    if not isinstance(status,str) or not re.fullmatch("DEFERRED_[A-Z_]{1,70}",status):
        status="DEFERRED_STATUS_UNAVAILABLE"
    receipt={"schema":DEFERRED_STATUS_SCHEMA,"as_of":stamp(clock()).isoformat(),
             "phase":phase,"status":status,"mode":"SHADOW","source_sha":os.getenv("POROTA_BUILD_SHA"),
             "source_tree":os.getenv("POROTA_CANDIDATE_TREE_SHA"),
             "entry_authority":False,"decision_effect":"NONE","real_orders_sent":0,"provider_requests":0}
    for k in ("captured","processed","backlog","bytes","expanded_bytes","payload_limit_bytes","free_bytes","free_floor_bytes",
              "planned_base","last_planned_sequence","unresolved_sequence","processed_this_drain","archived_epochs","archive_physical_bytes"):
        v=o.get(k)
        if v is None or type(v) is int and 0<=v<2**63:
            receipt[k]=v
    reason=o.get("unresolved_reason")
    receipt["unresolved_reason"]=(reason if isinstance(reason,str) and re.fullmatch("DEFERRED_[A-Z_]{1,70}",reason) else None)
    selector=(selection or {}).get("report") or {}
    identity=o.get("source_identity",selector.get("source_identity"))
    session=o.get("session",selector.get("session"))
    if isinstance(identity,str) and re.fullmatch("[a-f0-9]{64}",identity):
        receipt["source_identity"]=identity
    if isinstance(session,str) and re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",session):
        receipt["session"]=session
    for k,v in (("selector_as_of",selector.get("as_of")),("oldest_unprocessed_at",o.get("oldest_unprocessed_at")),
                ("effective_as_of",(o.get("receipt") or {}).get("effective_as_of"))):
        if v is not None:
            try:receipt[k]=stamp(v).isoformat()
            except (TypeError,ValueError,AttributeError):pass
    for k in ("archive_state","archive_inventory_state"):
        if o.get(k) in {"LOCAL_ARCHIVE_VERIFIED","LOCAL_ARCHIVE_INVENTORY","NO_VERIFICADO","NOT_CREATED"}:receipt[k]=o[k]
    receipt["scope"]="PLANNED_CAPTURED_PREFIX_NOT_COMPLETE_UNIVERSE"
    try:
        from pathlib import Path
        from .deferred_learning import MAX_EPOCHS
        parent=Path(worker.root).parent/"dynamic-shadow-deferred"
        paths=list(parent.glob("*/shadow-cuts.sqlite")) if parent.is_dir() and not parent.is_symlink() else []
        receipt["retained_epochs"]=len(paths)
        receipt["retained_epoch_limit"]=MAX_EPOCHS
        receipt["archive_custody_required"]=len(paths)>=MAX_EPOCHS-1
        if len(paths)<=MAX_EPOCHS and all(not p.is_symlink() for p in paths):
            receipt["retained_physical_bytes"]=sum(p.stat().st_size for p in paths)
    except (OSError,ValueError,TypeError,AttributeError):
        receipt["retention_status"]="NO_VERIFICADO"
    try:
        with worker.files as files:
            files.write(DEFERRED_STATUS_FILE,receipt,payload_limit=8192)
    except (OSError,ValueError,AttributeError,TypeError):
        LOG.warning("SHADOW_DEFERRED_STATUS_UNAVAILABLE")
    return receipt

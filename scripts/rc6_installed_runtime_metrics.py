"""Functional postflight; retired resource-metric receipts remain historical-only."""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time

from scripts.porota_rootless_host import DB_RELATIVE, ROLES, controller_roles, database_snapshot, require


def _numeric(value):
    return type(value) is int or type(value) is float and math.isfinite(value)


def _aware_clock(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _nonnegative_int(value):
    return type(value) is int and 0 <= value <= 2**64-1


PERFORMANCE_RETIRED = "OPERATOR_PERFORMANCE_MEASUREMENT_RETIRED"
FUNCTIONAL_SCHEMA = "porota.rc6.installed-runtime-functional-health.v1"
FUNCTIONAL_SCOPE = "EXACT_INSTALLED_PAPER_FUNCTIONAL_HEALTH"
FUNCTIONAL_PROBE_ARG = "--functional-worker-identity"
COORDINATES = ("source_sha", "source_tree", "image_id", "attempt")
PAUSE_GATE = "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"


def _performance_retired():
    return {"state": "NO_VERIFICADO", "reason": PERFORMANCE_RETIRED}


def observe_runtime_metrics(manager, current):
    """Historical entrypoint is deliberately non-executable in any runtime."""
    require(False, PERFORMANCE_RETIRED)


def _read_process_identity(pid, proc):
    """Read only PID parent and birth tick from a bounded live proc stat."""
    if type(pid) is not int or not 0 < pid < 2**31:
        raise ValueError
    with (proc / str(pid) / "stat").open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096 or not raw.startswith(str(pid).encode() + b" ("):
        raise ValueError
    fields = raw.rsplit(b") ", 1)[1].split()
    if fields[0] not in {b"R", b"S", b"D", b"I"}:
        raise ValueError
    parent, generation = int(fields[1]), int(fields[19])
    if not 0 <= parent < 2**31 or not _nonnegative_int(generation) or generation == 0:
        raise ValueError
    return parent, generation


def _controller_parent_identity(parent_pid, proc):
    # The verified Compose observer has init:true and the exact command
    # [python, bv_paper_runtime.py]. PID 1 is init, never the controller.
    if type(parent_pid) is not int or not 1 < parent_pid < 2**31:
        raise ValueError
    parent, generation = _read_process_identity(parent_pid, proc)
    init_parent, init_generation = _read_process_identity(1, proc)
    with (proc / str(parent_pid) / "cmdline").open("rb") as stream:
        command = stream.read(1025)
    if (parent != 1 or init_parent != 0 or generation < init_generation
            or command != b"python\0bv_paper_runtime.py\0"):
        raise ValueError
    return parent_pid, generation, init_generation


def worker_functional_identity(pid, started_at, *, proc=Path("/proc"),
                               wall=time.time, boot=lambda: time.clock_gettime(time.CLOCK_BOOTTIME),
                               hz=lambda: os.sysconf("SC_CLK_TCK")):
    """Bind a live child to the current exact controller, not utilization."""
    try:
        started, ticks = _aware_clock(started_at), hz()
        if type(pid) is not int or not 1 < pid < 2**31 or started is None or type(ticks) is not int or not 0 < ticks <= 10**6:
            return None
        child = _read_process_identity(pid, proc)
        parent = _controller_parent_identity(child[0], proc)
        if (parent[0] == pid or parent[1] > child[1]
                or _read_process_identity(pid, proc) != child
                or _controller_parent_identity(child[0], proc) != parent):
            return None
        kernel_started = wall() - boot() + child[1] / ticks
        if not math.isfinite(kernel_started) or abs(kernel_started - started.timestamp()) > 2:
            return None
        return {"pid": pid, "parent_pid": parent[0], "parent_parent_pid": 1,
                "parent_start_ticks": parent[1], "init_start_ticks": parent[2],
                "start_ticks": child[1], "kernel_started_unix_s": kernel_started}
    except (OSError, ValueError, TypeError, IndexError, OverflowError, AttributeError):
        return None


def controller_worker_identities(controller, *, proc=Path("/proc"),
                                 wall=time.time, boot=lambda: time.clock_gettime(time.CLOCK_BOOTTIME),
                                 hz=lambda: os.sysconf("SC_CLK_TCK")):
    """A bounded same-generation census; never accept a mixed controller."""
    names = controller_roles("IOL_REST", paper_only=True)
    if (type(controller) is not dict or controller.get("roles_match") is not True
            or type(controller.get("children")) is not dict
            or set(controller["children"]) != set(names)):
        return {}
    identities = {}
    parent = None
    for name in names:
        child = controller["children"][name]
        if not isinstance(child, dict) or child.get("state") != "RUNNING" or child.get("alive") is not True:
            return {}
        identity = worker_functional_identity(child.get("pid"), child.get("started_at"),
                                              proc=proc, wall=wall, boot=boot, hz=hz)
        if identity is None:
            return {}
        chain = (identity["parent_pid"], identity["parent_start_ticks"], identity["init_start_ticks"])
        if parent is not None and chain != parent:
            return {}
        parent = chain
        identities[name] = identity
    if not _functional_workers_complete(controller, identities):
        return {}
    # Recheck the first children after the last has been read so a worker or
    # the common parent cannot silently change generation across the census.
    try:
        if (any(_read_process_identity(row["pid"], proc) != (parent[0], row["start_ticks"])
                for row in identities.values())
                or _controller_parent_identity(parent[0], proc) != parent):
            return {}
    except (OSError, ValueError, TypeError, IndexError, OverflowError, AttributeError):
        return {}
    return identities


def _pause_digest(intent):
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def _started(current):
    return _aware_clock(current.get("deployment_phases", {}).get("physical_installation", {}).get("containers_started_at"))


def _functional_workers_complete(controller, identities):
    children = controller["children"]
    if type(identities) is not dict or set(identities) != set(children):
        return False
    seen = set()
    parent = None
    for name, child in children.items():
        row = identities[name]
        if (type(row) is not dict or set(row) != {"pid", "parent_pid", "parent_parent_pid",
                "parent_start_ticks", "init_start_ticks", "start_ticks", "kernel_started_unix_s"}
                or type(row["pid"]) is not int or not 1 < row["pid"] < 2**31
                or row["pid"] != child["pid"] or row["pid"] in seen
                or type(row["parent_pid"]) is not int or not 1 < row["parent_pid"] < 2**31
                or type(row["parent_parent_pid"]) is not int or row["parent_parent_pid"] != 1
                or not _nonnegative_int(row["init_start_ticks"]) or row["init_start_ticks"] == 0
                or not _nonnegative_int(row["parent_start_ticks"])
                or not _nonnegative_int(row["start_ticks"])
                or not row["init_start_ticks"] <= row["parent_start_ticks"] <= row["start_ticks"]
                or not _numeric(row["kernel_started_unix_s"])
                or abs(row["kernel_started_unix_s"] - _aware_clock(child["started_at"]).timestamp()) > 2):
            return False
        chain = (row["parent_pid"], row["parent_start_ticks"], row["init_start_ticks"])
        if parent is not None and chain != parent:
            return False
        parent = chain
        seen.add(row["pid"])
    return parent is not None and parent[0] not in seen


def _functional_pause_complete(pause, current):
    transition = current.get("operator_pause")
    if transition is None:
        if current.get("managed_promotion_claim") is not None:
            return False
        # Lack of a transition PAUSE receipt never implies permission to enter.
        return pause == {"state": "NO_VERIFICADO", "reason": "NO_TRANSITION_PAUSE_RECEIPT"}
    return (type(transition) is dict and type(transition.get("intent")) is dict
            and transition.get("successor_gate") == PAUSE_GATE
            and pause == {"state": "OBSERVED", "gate": PAUSE_GATE,
                          "intent_sha256": _pause_digest(transition["intent"])})


def _functional_gateway_complete(owner, controller, current):
    from scripts.porota_rootless_host import validate_iol_rate_receipt
    children = controller["children"]
    if (type(owner) is not dict or set(owner) != {"owner_pid", "registered", "authenticated",
            "reads_per_minute", "initial_reads_per_minute", "rate_mode"}
            or type(owner.get("owner_pid")) is not int
            or owner["owner_pid"] != children["iol_gateway"]["pid"]
            or type(owner.get("authenticated")) is not bool
            or type(owner.get("registered")) is not dict
            or set(owner["registered"]) != {"scanner", "exit_reader"}
            or any(type(owner["registered"][n]) is not int or owner["registered"][n] != children[n]["pid"]
                   for n in ("scanner", "exit_reader"))):
        return False
    validate_iol_rate_receipt(current, owner)
    return True


def _functional_dashboard_complete(value):
    return (type(value) is dict and set(value) == {"state", "running", "health", "loopback_8000_published"}
            and value["state"] == "OBSERVED" and value["running"] is True
            and value["health"] == "healthy" and value["loopback_8000_published"] is True)


def runtime_functional_health_complete(proof, current):
    """Independently reject absent/mismatched/live-role or gate receipts."""
    from scripts.porota_rootless_host import (CID, Hold, paper_only_runtime, classify_controller,
                                            classify_paper_selector)
    try:
        expected = {"schema", "state", "scope", "reason", "performance_measurement", "read_only",
                    "provider_traffic_generated", "real_orders_sent", "observed_at", "roles",
                    "dashboard", "runtime", "controller", "worker_identities", "iol_gateway",
                    "paper_operational_selection", "expected_fixed_income_sale", "operator_pause",
                    *COORDINATES}
        if (type(proof) is not dict or set(proof) != expected or not paper_only_runtime(current)
                or proof["schema"] != FUNCTIONAL_SCHEMA or proof["state"] != "OBSERVED"
                or proof["scope"] != FUNCTIONAL_SCOPE or proof["reason"] is not None
                or any(proof[k] != current[k] for k in COORDINATES)
                or proof["read_only"] is not True
                or type(proof["provider_traffic_generated"]) is not int or proof["provider_traffic_generated"] != 0
                or type(proof["real_orders_sent"]) is not int or proof["real_orders_sent"] != 0
                or proof["performance_measurement"] != _performance_retired()
                or type(proof["roles"]) is not dict or proof["roles"] != current["roles"]
                or set(proof["roles"]) != set(ROLES)
                or any(type(cid) is not str or not CID.fullmatch(cid) for cid in proof["roles"].values())
                or len(set(proof["roles"].values())) != len(ROLES)):
            return False
        now, started = _aware_clock(proof["observed_at"]), _started(current)
        dashboard, runtime, controller = proof["dashboard"], proof["runtime"], proof["controller"]
        if (now is None or started is None or now < started
                or not _functional_dashboard_complete(dashboard)
                or type(runtime) is not dict or set(runtime) != {"status", "source_alert", "session_state", "heartbeat_at",
                            "paper_mode", "ppi_auth", "orders_guard"}
                or runtime["status"] != "READY" or runtime["paper_mode"] != "PRODUCTION_PAPER"
                or runtime["ppi_auth"] != "NOT_ATTEMPTED" or runtime["orders_guard"] != "BLOCKED"
                or runtime["session_state"] not in {"MARKET_CLOSED", "PREOPEN", "MARKET_OPEN"}
                or runtime["source_alert"] not in {"NONE", "AMBER_IOL_MARKET_DATA_STALE",
                           "AMBER_IOL_NO_QUALIFIED_MARKET_DATA", "AMBER_IOL_READ_LIMIT"}
                or (runtime["session_state"] != "MARKET_OPEN" and runtime["source_alert"] != "NONE")):
            return False
        heartbeat = _aware_clock(runtime["heartbeat_at"])
        if heartbeat is None or not started <= heartbeat <= now or (now-heartbeat).total_seconds() > 120:
            return False
        classified = classify_controller(controller, source_sha=current["source_sha"], source_tree=current["source_tree"],
                                         now=now, started=started, expected_sale=proof["expected_fixed_income_sale"],
                                         provider="IOL_REST", paper_only=True)
        if classified["status"] != "READY" or not _functional_workers_complete(controller, proof["worker_identities"]):
            return False
        prior = current.get("controller", {}).get("fixed_income_sale")
        if prior is not None and (type(prior) is not dict or any(
                classified.get("fixed_income_sale", {}).get(k) != prior.get(k)
                for k in ("model", "release_sha256", "policy_sha256", "variants"))):
            return False
        if not _functional_gateway_complete(proof["iol_gateway"], controller, current):
            return False
        selector = classify_paper_selector(proof["paper_operational_selection"], controller=controller,
                    session_state=runtime["session_state"], source_sha=current["source_sha"],
                    source_tree=current["source_tree"], now=now, started=started)
        return selector["status"] == "READY" and _functional_pause_complete(proof["operator_pause"], current)
    except (Hold, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def observe_runtime_functional_health(manager, current, *, installed_inventory, now=None):
    """Reuse verified_host ownership plus existing inventory and one canonical probe.

    No new timer, loop, provider request, count scan or performance sample.
    The SQL inventory already proves the dashboard/DB; only the canonical
    observer liveness/owner/entry gate needs this single recheck after it.
    """
    from scripts.porota_rootless_host import (Hold, RUNTIME_PROBE, classify_runtime,
                                            paper_only_runtime, CID)
    require(current.get("state") == "VALIDADO_RUNTIME" and current.get("market_provider") == "IOL_REST"
            and paper_only_runtime(current), "INSTALLED_IOL_RELEASE_REQUIRED")
    require(type(current.get("roles")) is dict and set(current["roles"]) == set(ROLES)
            and all(type(cid) is str and CID.fullmatch(cid) for cid in current["roles"].values())
            and len(set(current["roles"].values())) == len(ROLES), "FUNCTIONAL_ROLE_IDENTITY_UNVERIFIED")
    require(type(installed_inventory) is dict and all(installed_inventory.get(k) == current[k] for k in COORDINATES)
            and installed_inventory.get("read_only") is True
            and type(installed_inventory.get("real_orders_sent")) is int
            and installed_inventory["real_orders_sent"] == 0
            and _functional_dashboard_complete(installed_inventory.get("dashboard")), "FUNCTIONAL_INVENTORY_UNVERIFIED")
    before = database_snapshot(manager.root / DB_RELATIVE)
    require(before == current.get("database") and type(before.get("real_orders_sent")) is int
            and before["real_orders_sent"] == 0, "FUNCTIONAL_DATABASE_IDENTITY_CHANGED")
    started = _started(current)
    require(started is not None, "FUNCTIONAL_START_UNVERIFIED")
    try:
        row = manager.docker.json("container", "exec", current["roles"]["observer"],
                                  "timeout", "--kill-after=1s", "9s", "python", "-B", "-c",
                                  RUNTIME_PROBE, FUNCTIONAL_PROBE_ARG, timeout=11)
        observed = now or datetime.now(timezone.utc)
        classified = classify_runtime(row, now=observed, started=started, provider="IOL_REST")
        require(classified["status"] == "READY", "FUNCTIONAL_RUNTIME_UNVERIFIED")
        raw_owner = row.get("iol_gateway")
        require(type(raw_owner) is dict, "FUNCTIONAL_IOL_OWNER_UNVERIFIED")
        owner = {key: raw_owner.get(key) for key in ("owner_pid","registered","authenticated",
                                  "reads_per_minute","initial_reads_per_minute","rate_mode")}
        pause = {"state":"NO_VERIFICADO", "reason":"NO_TRANSITION_PAUSE_RECEIPT"}
        if current.get("operator_pause") is not None:
            transition = current["operator_pause"]
            require(type(transition) is dict and type(transition.get("intent")) is dict
                    and transition.get("successor_gate") == PAUSE_GATE
                    and manager.read_operator_pause() == transition["intent"], "FUNCTIONAL_PAUSE_CHANGED")
            gate = manager.observe_transition_pause(current, transition["intent"])
            require(gate == PAUSE_GATE, "FUNCTIONAL_PAUSE_GATE_UNVERIFIED")
            pause = {"state":"OBSERVED", "gate":gate, "intent_sha256":_pause_digest(transition["intent"])}
        after = database_snapshot(manager.root / DB_RELATIVE)
        require(after == before, "FUNCTIONAL_DATABASE_IDENTITY_CHANGED")
        proof = {"schema":FUNCTIONAL_SCHEMA, "scope":FUNCTIONAL_SCOPE, "state":"OBSERVED",
                 "reason":None, "performance_measurement":_performance_retired(),
                 **{key:current[key] for key in COORDINATES}, "roles":dict(current["roles"]),
                 "observed_at":observed.isoformat(), "read_only":True, "provider_traffic_generated":0,
                 "real_orders_sent":after["real_orders_sent"], "dashboard":installed_inventory["dashboard"],
                 "runtime":{"status":classified["status"], "source_alert":classified["source_alert"],
                            "session_state":row.get("session_state"), "heartbeat_at":row.get("heartbeat_at"),
                            "paper_mode":row.get("mode"), "ppi_auth":row.get("ppi_auth"), "orders_guard":"BLOCKED"},
                 "controller":row.get("controller"), "worker_identities":row.get("worker_identities"),
                 "iol_gateway":owner, "paper_operational_selection":row.get("paper_operational_selection"),
                 "expected_fixed_income_sale":row.get("expected_fixed_income_sale"), "operator_pause":pause}
        require(runtime_functional_health_complete(proof,current), "FUNCTIONAL_POSTFLIGHT_UNVERIFIED")
        return proof
    except Hold:
        raise
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Hold("FUNCTIONAL_POSTFLIGHT_UNAVAILABLE") from exc

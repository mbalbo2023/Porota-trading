"""Exclusive PAPER observation selector over native ledger and public BYMA.

No experimental execution, alternative signal model, order route, broker, or
source writer. The mechanical planner only grants observation priority.
"""
from rc6_iol_observation_paths import observation_root, configured_cache
from datetime import timedelta
import gc
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from rc6_dynamic_universe.common import digest, stamp
from rc6_dynamic_universe.live import plan_observations
from rc6_dynamic_universe.runtime import read_runtime
from rc6_dynamic_universe.sources import source_observations
from rc6_operational_market_profile import current_source_scope
from rc6_observation_clock import session_context
from rc6_paper_evidence_files import EvidenceFiles
import rc6_paper_preopen_revision as preopen_revision

LOG = logging.getLogger("paper_selector_core")
# The prior native PAPER checkpoint used this exact schema/configuration
# identifier. Preserve its causal continuity; this is its original causal cut.
VERSION = "WS-CLOSE-PROGRAMMING-05-RUNTIME-v2"

def release_idle_heap():
    """Return free glibc pages without sampling RSS or collecting timings.

    Preserve allocator reclamation without modifying live objects or host policy.
    """
    gc.collect()
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        trim = libc.malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        trim(0)
    except (AttributeError, OSError):
        pass


def _paper_public_source_input(path, *, limit=8 * 1024**2):
    """Read only the canonical public-capture envelope."""
    import stat
    from rc6_source_consolidation import SCHEMA as PUBLIC_SCHEMA
    path = Path(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(stream.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size > limit
                or path.resolve() != path.absolute()):
            raise ValueError("PAPER_PUBLIC_SOURCE_FILE_UNVERIFIED")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("PAPER_PUBLIC_SOURCE_FILE_UNVERIFIED")
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get("schema") != PUBLIC_SCHEMA
            or value.get("decision_effect") != "OBSERVE_ONLY"
            or value.get("real_money_authorized") is not False
            or not isinstance(value.get("sources"), list)):
        raise ValueError("PAPER_PUBLIC_SOURCE_ENVELOPE_UNVERIFIED")
    return value

def durable_report_view(report, *, catalog_ready_count):
    """Persist a bounded selection contract; preserve full in-memory evaluation.

    Immutable preopen evidence and the causal checkpoint remain separate. The
    full computed report is stored and fingerprinted separately; large derived
    inventories are not repeated in the hot-path file.
    """
    base = ("schema", "mode", "as_of", "session", "phase", "status",
            "source_database_effect", "provider_requests", "provider_additional_budget",
            "production_limits_modified", "factual_execution", "real_orders_sent",
            "real_routes", "source_identity", "runtime_configuration",
            "capacity_policy", "checkpoint_reused", "preopen_immutable",
            "preopen_file", "preopen_quality", "capacity_open_status", "observation_execution",
            "active_paper_scanner_authority", "catalog_ready_count")
    view = {key: report[key] for key in base if key in report}
    quality = report.get("input_quality")
    truncated = (quality.get("observation_read_truncated")
                 if isinstance(quality, dict) else None)
    # Keep only this bounded read-coverage verdict in the public cut. An
    # unknown source value stays unknown; it is never promoted to complete.
    view["input_quality"] = {"observation_read_truncated":
                             truncated if type(truncated) is bool else "NO_VERIFICADO"}
    event_risk = report.get("event_risk")
    if isinstance(event_risk, list):
        event_risk = {"rows": event_risk}
    if isinstance(event_risk, dict):
        event_rows = event_risk.get("rows")
        if isinstance(event_rows, list):
            keys = ("symbol", "state", "reason", "as_of", "known_at", "published_at", "source")
            view["event_risk"] = {k: event_risk[k] for k in ("source", "state", "as_of") if k in event_risk}
            # A bounded page retains the producer's observed sample size.
            view["event_risk"].update(total=event_risk.get("total", len(event_rows)),
                                      rows=[{k: row[k] for k in keys if k in row} if isinstance(row, dict)
                                            else None for row in event_rows[:100]])
    view["catalog_ready_count"] = catalog_ready_count
    view["engines"] = {}
    for engine, plan in report["engines"].items():
        needed = {tuple(key) for key in plan["selected"]}
        needed.update(tuple(key) for key in plan.get("opened_priority", []))
        rows = [row for row in plan["telemetry"]
                if tuple(row["identity"]) in needed]
        if {tuple(row["identity"]) for row in rows} != needed:
            raise ValueError("PAPER_SELECTED_TELEMETRY_INCOMPLETE")
        view["engines"][engine] = {
            "capacity": plan["capacity"],
            "phase": plan.get("phase", report.get("phase")),
            "preopen_digest": plan["preopen_digest"],
            "selected": plan["selected"],
            "opened_priority": plan.get("opened_priority", []),
            "telemetry": rows,
            "telemetry_total": len(plan["telemetry"]),
            "discovery": plan.get("discovery", {}),
        }
        for name in ("hot_count", "warm_count", "discovery_count"):
            if name in plan:
                view["engines"][engine][name] = plan[name]
    return view


def _same_frozen_json(left, right):
    """Typed canonical equality for decoded JSON; no new encoding allocation."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return (left.keys() == right.keys() and all(
            _same_frozen_json(value, right[key]) for key, value in left.items()))
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same_frozen_json(a, b) for a, b in zip(left, right))
    if type(left) is float:
        return left == right and math.copysign(1, left) == math.copysign(1, right)
    return type(left) in (str, int, bool) and left == right


def _share_equal_frozen_rows(frozen):
    """Equal immutable rankings can share storage within this private tick.

    Engines retain independent envelopes/capacity fingerprints. Compare full
    values before sharing; no row, identity or provenance field is discarded.
    """
    rows = None
    for engine in frozen.get("frozen", {}).values():
        payload = engine.get("payload", {})
        candidate = payload.get("rows")
        if isinstance(candidate, list):
            # Python equality treats e.g. 0 and False or -0.0 and 0.0 as
            # equal. A canonical comparison is required before aliasing
            # independently attested rows. The OPEN cache shares these rows
            # once; subsequent ticks take the object-identity path.
            if rows is not None and _same_frozen_json(candidate, rows):
                payload["rows"] = rows
            else:
                rows = candidate
    return frozen


def durable_checkpoint_view(checkpoint):
    """Keep only causal state required by the next PAPER tick."""
    view = {key: value for key, value in checkpoint.items()
            if key not in ("catalog_ready", "source_errors", "native_ppi_errors")}
    if "engines" in view:
        view["engines"] = {engine: {
            key: plan[key] for key in ("configuration_fingerprint", "planned_at", "instruments")
            if key in plan}
            for engine, plan in checkpoint["engines"].items()}
    return view


def paper_capacity_no_promotion():
    """Preserve the existing native IOL fail-closed report, not a promotion engine."""
    state = {"status": "BASELINE_FAIL_CLOSED", "mode": "OFF",
        "configuration_fingerprint": None,
        "reason_codes": ["IOL_DYNAMIC_CAPACITY_UNVERIFIED"], "engine_profiles": {},
        "baseline_limits": {"EQUITY_SPOT": 20, "SCALPING": 40},
        "production_limits_modified": False, "real_orders_sent": 0,
        "real_routes": "NOT_CALLED"}
    # Preserve the former IOL fail-closed fingerprint, not retired input logic.
    state["fingerprint"] = digest({k: state.get(k) for k in (
        "status", "mode", "configuration_fingerprint", "recommendation_digest",
        "approval_digest", "reason_codes", "exit_capacity")})
    return state


def _capacity_no_write_paths(database):
    """Protect retired capacity evidence without opening it or importing its controller."""
    from rc6_workspace_identity_contract import artifact_root_for_path
    legacy_policy = Path(__file__).resolve().parent / "ops/policy/rc6-dynamic-capacity-v1.json"
    return [legacy_policy, artifact_root_for_path(database) / "ppi-budget/global.sqlite",
            *(Path(value).absolute() for key, value in os.environ.items()
              if key.startswith("POROTA_CAPACITY_") and key.endswith("_PATH") and value)]


def bind_evidence(database, *, evidence_root=None, history_database=None,
                  source_roots=None, capacity_path=None, maximum_bytes=128 * 1024**2):
    """One read-only native source custody boundary, exclusive PAPER writer."""
    from rc6_workspace_identity_contract import checked_path, artifact_root_for_path
    from rc6_paper_selection_contract import root
    database = checked_path(database).resolve(strict=True)
    history_database = Path(history_database).resolve() if history_database else None
    evidence_root = Path(evidence_root or root(database))
    data_root = Path(os.getenv("DATA_DIR", str(database.parent.parent)))
    source_roots = list(dict.fromkeys(Path(p).resolve() for p in (
        source_roots if source_roots is not None else
        [data_root / "market", database.parent.parent / "market",
         observation_root(data_root / "market")])))
    capacity_path = Path(capacity_path) if capacity_path else None
    if (os.getenv("POROTA_RC6_MARKET_PROVIDER", "PPI") != "IOL_REST"
            or evidence_root.resolve() != root(database).resolve()):
        raise ValueError("PAPER_SELECTOR_DIRECTORY_OR_PROVIDER_INVALID")
    source_paths = {"BYMA": [p / "rc6_public_sources_latest.json" for p in source_roots]}
    # Preserve historical input no-write protection during migration. Only
    # public capture is ever read. These former names confer no authority.
    source_inputs = [p / name for p in source_roots for name in (
        "rc6_public_sources_latest.json", "iol_observation_latest.json",
        "iol_family_reference_latest.json", "rc6_ppi_capacity_latest.json")]
    configured_iol = configured_cache()
    if configured_iol:
        source_inputs.append(Path(configured_iol).resolve())
    retired_root = (artifact_root_for_path(database) / "dynamic-shadow").resolve()
    if any(p.resolve().is_relative_to(retired_root) for p in source_inputs):
        raise ValueError("PAPER_SELECTION_RETIRED_ANALYTICS_SOURCE_FORBIDDEN")
    protected = [database, history_database, capacity_path, *source_inputs,
                 *_capacity_no_write_paths(database)]
    files = EvidenceFiles(evidence_root, protected=protected, maximum_bytes=maximum_bytes)
    return SimpleNamespace(database=database, history_database=history_database,
        root=evidence_root, source_roots=source_roots, capacity_path=capacity_path,
        source_paths=source_paths, files=files)


class PaperSelectionCore:
    def __init__(self, database, *, evidence_root=None, history_database=None,
                 source_roots=None, capacity_path=None, policies=None,
                 maximum_bytes=128 * 1024**2, row_limit=20000, shutdown_requested=None):
        if shutdown_requested is not None and not callable(shutdown_requested):
            raise ValueError("PAPER_SELECTOR_SHUTDOWN_CALLBACK_INVALID")
        self.shutdown_requested = shutdown_requested
        binding = bind_evidence(database, evidence_root=evidence_root,
            history_database=history_database, source_roots=source_roots,
            capacity_path=capacity_path, maximum_bytes=maximum_bytes)
        self.database = binding.database
        self.history_database = binding.history_database
        self.root = binding.root
        self.source_roots = binding.source_roots
        self.capacity_path = binding.capacity_path
        self.policies = policies or {}
        self.market_provider = "IOL_REST"
        self.maximum_bytes, self.row_limit = maximum_bytes, row_limit
        self.source_paths = binding.source_paths
        self.files = binding.files
        self._paper_open_freeze_cache = preopen_revision.OpenFreezeCache(_share_equal_frozen_rows)
        self.configuration = digest({"version": VERSION, "row_limit": row_limit,
            "provider_additional_requests": 0, "tick_seconds": 30,
            "policies": self.policies, "history": str(self.history_database),
            "sources": {k: list(map(str, v)) for k, v in self.source_paths.items()},
            "source_policy": "PAPER_NATIVE_LEDGER_AND_PUBLIC_BYMA_V2",
            "capacity": str(self.capacity_path)})

    def _metadata(self, at, since):
        from rc6_workspace_identity_contract import checked_path, identity_from_connection, exact_paper_ledger_zero
        expected = checked_path(self.database).stat()
        c = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=.005)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA query_only=ON")
            end = time.monotonic() + .75
            c.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
            c.execute("BEGIN")
            if not exact_paper_ledger_zero(c):
                raise ValueError("PAPER_SELECTION_LEDGER_SAFETY_INVALID")
            dataset = identity_from_connection(c)["dataset_id"]
            info = self.database.stat()
            if (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError("PAPER_SELECTION_LEDGER_REPLACED")
            source_id = digest({"dataset": dataset, "path": str(self.database),
                "inode": info.st_ino, "device": info.st_dev})
            # Retired provider diagnostic events are historical receipts, not
            # native IOL observations. Do not read, parse, transform, or attach
            # them to current planning; malformed retained rows cannot veto it.
            return source_id, []
        finally:
            c.close()

    def _sources(self):
        reports, errors = {}, []
        for path in self.source_paths["BYMA"]:
            try:
                value = _paper_public_source_input(path)
                if value is not None:
                    reports["BYMA"] = value
                    break
            except (OSError, ValueError, TypeError):
                errors.append({"source": "BYMA", "reason": "SOURCE_UNAVAILABLE_OR_INVALID"})
        return reports, errors

    def _runtime_configuration(self, at, capacity_policy):
        # Historical tags are solely checkpoint fingerprint compatibility.
        # Start a new causal observation generation at the source-policy
        # cutover: old radar counters/events cannot attest native-only lineage.
        config = {"runtime": self.configuration,
            "capacity_policy": capacity_policy["fingerprint"],
            "entry_signal_lab": "rc6.runtime-entry-signals.v1",
            "operational_funnel": "rc6.prospective-operational-funnel.v1"}
        if current_source_scope(at):
            config["radar_source_scope"] = "NATIVE_IOL_AND_PUBLIC_BYMA_POST_CUTOVER_V1"
        return digest(config)

    def _radar(self, observations, old, at, opening):
        """Only observed last-trade timestamps count, never total venue volume.

        A repeated source clock cannot create a new business. Minute points
        retained prospectively support same-window spread/price/new-trade events.
        """
        cutoff = at - timedelta(minutes=10)
        current_scope = current_source_scope(at)

        def accepted(o):
            # The live consumer's actual input domains: native ledger and
            # the public BYMA adapter. Replay retains its historical sources.
            return (not current_scope or
                    o.get("source") in ("IOL_REST", "BYMA_PUBLIC_SCRAPER"))

        def causal(o):
            if not current_scope:
                return True
            try:
                return stamp(o["source_at"]) <= stamp(o["received_at"]) <= at
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                return False

        clock_lineage = "SOURCE_LE_RECEIPT_LE_DECISION_V1"
        old_points = old.get("points", [])
        # Prior counters cannot be authenticated under the stronger clock
        # predicate. Retain valid original observations, but do not carry
        # over cumulative trades or rewrite the immutable preopen snapshot.
        mixed = current_scope and (old.get("clock_lineage") != clock_lineage
                                  or any(not accepted(o) or not causal(o) for o in old_points))
        points = {}
        for o in old_points:
            # Exclude retired/noncausal rows before inspecting their fields.
            if not accepted(o) or not causal(o) or not cutoff <= stamp(o["source_at"]) <= at:
                continue
            if current_scope and (mixed or o.get("source") != "IOL_REST"):
                fields = {**o.get("fields", {})}
                fields.pop("trades", None)
                o = {**o, "fields": fields,
                     "trade_count_basis": "NO_VERIFICADO_COUNTER_LINEAGE"}
            points[digest((o["identity"], o.get("source"), o["source_at"]))] = o
        # Even an expired retired row can have affected the cumulative
        # per-session counters. Do not try to reconstruct missing prior data.
        counters = {} if mixed else dict(old.get("counters", {}))
        last = {} if mixed else dict(old.get("last_trade", {}))
        for o in sorted((r for r in observations if accepted(r) and causal(r)),
                        key=lambda r: (r["source_at"], r["received_at"])):
            if not o.get("useful") or o.get("endpoint") not in {"current", "radar"}:
                continue
            when = stamp(o["source_at"])
            if when < max(opening, cutoff) or (at - when).total_seconds() > 120:
                continue
            ident = digest(o["identity"])
            previous = stamp(last[ident]) if ident in last else None
            native_trade = (o.get("is_trade") is True and o.get("source") == "IOL_REST"
                            if current_scope else o.get("is_trade"))
            if native_trade and (previous is None or when > previous):
                counters[ident] = counters.get(ident, 0) + 1
                last[ident] = when.isoformat()
            # Preserve the originally observed count on repeat/revision.
            key = digest((o["identity"], o.get("source"), o["source_at"]))
            fields = dict(o.get("fields", {}))
            if native_trade:
                fields["trades"] = points.get(key, {}).get("fields", {}).get("trades", counters.get(ident))
            elif current_scope:
                fields.pop("trades", None)
            points[key] = {**o, "endpoint": "radar", "fields": fields,
                "trade_count_basis": ("WORKER_OBSERVED_DISTINCT_NATIVE_LAST_TRADE_TIMESTAMPS"
                    if native_trade else "NATIVE_SOURCE_FIELDS_ONLY; no inferred trade count")}
        if len(points) > self.row_limit:
            raise ValueError("PAPER_RADAR_CAPACITY_REACHED")
        result = {"points": list(points.values()), "counters": counters, "last_trade": last}
        if current_scope:
            result["clock_lineage"] = clock_lineage
        return result

    def tick(self, as_of, *, planned_attempt=None):
        # Safety clock bounds the optional causal trace within the native poll.
        tick_started = time.monotonic()
        at = stamp(as_of)
        with self.files as files:
            capacity_policy = paper_capacity_no_promotion()
            configuration = self._runtime_configuration(at, capacity_policy)
            checkpoint_name = "live-selection-checkpoint.json.gz"
            previous = files.read(checkpoint_name) or {}
            if previous and stamp(previous["as_of"]) > at:
                raise ValueError("PAPER_SELECTION_CHECKPOINT_FROM_FUTURE")
            source_id, _ = self._metadata(at, previous.get("as_of", at.isoformat()))
            sources, source_errors = self._sources()
            inputs = read_runtime(self.database, as_of=at, tenure_quotes=None,
                row_limit=self.row_limit, market_provider=self.market_provider,
                query_budget_seconds=2.0,
                live_selection=True)
            reuse = (previous.get("source_identity") == source_id and
                     previous.get("runtime_configuration") == configuration)
            if not reuse:
                previous = {}
            started = previous.get("started_at", at.isoformat())
            context = session_context(at)
            capacity = inputs.pop("iol_capacity_cycles")
            def build_cut(known):
                from rc6_paper_preopen import build_preopen_inputs
                pre = build_preopen_inputs(self.database, self.history_database, as_of=at,
                    session_open=context["opening"], cutoff=context["cutoff"], knowledge_cutoff=known)
                hints = {}
                if known is not None and pre["sessions"]:
                    from rc6_paper_preopen_reference import read_references
                    hints, pre["quality"]["symbol_references"] = read_references(
                        self.database, catalog=inputs["catalog"], source_identity=source_id,
                        session=pre["sessions"][-1], knowledge_cutoff=known)
                bundle = {**inputs, **pre, "as_of": at.isoformat(),
                    "session_open": context["opening"].isoformat(),
                    "preopen_cutoff": context["cutoff"].isoformat(), "frozen_at": at.isoformat(),
                    "knowledge_cutoff": known, "discovery_references": hints,
                    "capacity_report": capacity, "capacity_policy": capacity_policy,
                    "policies": self.policies, "observations": [], "market_provider": self.market_provider}
                pre_report = plan_observations(bundle, frozen_only=True, owned_frozen=True)
                return {"schema": VERSION, "source_identity": source_id,
                    "frozen": pre_report["frozen"], "quality": pre["quality"],
                    "intraday_history": pre.get("intraday_history", [])}
            cache = self._paper_open_freeze_cache
            if cache is not None:
                cache.bind((source_id, context["session"]) if context["phase"] == "OPEN" else None)
                if context["phase"] != "OPEN":
                    cache = None
            freeze_name, frozen = preopen_revision.resolve(files, source_id=source_id, context=context,
                at=at, iol=self.market_provider == "IOL_REST", build=build_cut, cache=cache)
            del build_cut
            if frozen is not None:
                _share_equal_frozen_rows(frozen)
            base = {"schema": VERSION, "mode": "OBSERVE_ONLY", "as_of": at.isoformat(),
                "session": context["session"], "phase": context["phase"],
                "source_database_effect": "READ_ONLY", "provider_requests": 0,
                "provider_additional_budget": {"current": 0, "book": 0, "intraday": 0},
                "production_limits_modified": capacity_policy["production_limits_modified"],
                "factual_execution": "NOT_CALLED",
                "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                "source_errors": source_errors,
                "checkpoint_reused": reuse, "runtime_configuration": configuration,
                "capacity_policy": capacity_policy,
                "catalog_ready": inputs["catalog"],
                "source_identity": source_id}
            checkpoint = {**base, "started_at": started}
            ready_count = len(inputs['catalog'])
            if frozen is None:
                report = {**base, "status": "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION",
                          "engines": {}, "catalog_ready_count": len(inputs["catalog"])}
            else:
                # Retain only causal radar points; re-reading a historical DB
                # row cannot create an event before this worker first existed.
                observations = [o for o in inputs["observations"]
                    if stamp(o["source_at"]) >= stamp(started)
                    and stamp(o["received_at"]) > stamp(previous.get("as_of", started))]
                compatible = previous if previous.get("session") == context["session"] else {}
                source_reports = [source_observations(value, source=name, as_of=at)
                    for name, value in sources.items() if name != "IOL_FAMILY_REFERENCE"]
                external = [{**o, "endpoint": "radar"} for r in source_reports for o in r["observations"]
                    if o.get("identity") and o.get("source_at") and o.get("received_at")
                    and stamp(started) <= stamp(o["source_at"]) <= stamp(o["received_at"]) <= at
                    and stamp(o["received_at"]) > stamp(previous.get("as_of", started))]
                radar = self._radar(observations + external, compatible.get("radar", {}), at, context["opening"])
                checkpoint["radar"] = radar
                observations += radar["points"]
                bundle = {**inputs, "as_of": at.isoformat(),
                    "session_open": context["opening"].isoformat(),
                    "preopen_cutoff": context["cutoff"].isoformat(),
                    "frozen_at": frozen["frozen"]["SCALPING"]["payload"]["frozen_at"],
                    "sessions": frozen["frozen"]["SCALPING"]["payload"]["sessions"],
                    "rankings": frozen["frozen"]["SCALPING"]["payload"],
                    "frozen": frozen["frozen"], "intraday_history": frozen["intraday_history"],
                    "capacity_report": capacity, "capacity_policy": capacity_policy,
                    "policies": self.policies, "market_provider": self.market_provider,
                    "observations": observations,
                    "source_observation_reports": source_reports,
                    "observation_not_before": started,
                    "observation_received_after": previous.get("as_of", started),
                    "sources": {k: v for k, v in sources.items() if k != "IOL_FAMILY_REFERENCE"}}
                result = plan_observations(bundle, previous=compatible)
                from rc6_paper_selection_native_evidence import enrich_pipeline
                result = enrich_pipeline(self.database, result, as_of=at, compact_missing=True,
                                         expected_source_identity=source_id)
                report = {**result, **base, "status": "OBSERVATION_PLAN_READY",
                    "preopen_quality": frozen["quality"],
                    "preopen_immutable": True, "preopen_file": freeze_name,
                    "capacity_open_status": (result["engines"]["EQUITY_SPOT"]["capacity"]["status"]
                        ),
                    "observation_execution": "LOCAL_REUSE_ONLY; IOL REST",
                    "active_paper_scanner_authority": "FACTUAL_SIGNAL_AND_ADMISSION_UNCHANGED; sampling_policy="
                        + capacity_policy["status"] + "; PAPER broker NOT_CALLED"}
                checkpoint["engines"] = result["engines"]
                # The planner has completed all reads and shared allocation
                # against its old state. New plans own their surviving values.
                # Do not retain the decoded old instruments beside the next native cycle.
                previous.pop("engines", None)
                compatible = bundle = observations = source_reports = None
                release_idle_heap()
            from rc6_paper_selection_contract import FILE, PAYLOAD_LIMIT, envelope, operational_report
            from rc6_paper_selection_measurements import retain_live_receipt, selection_measurements
            live = durable_report_view(report, catalog_ready_count=ready_count)
            if live.get("status") == "OBSERVATION_PLAN_READY":
                live["selection_measurements"] = selection_measurements(report)
            live = operational_report(live)
            if live["phase"] == "OPEN" and planned_attempt is not None:
                from rc6_paper_selector_schedule import report_binding
                if (planned_attempt.get("state") == "STARTED" and
                        planned_attempt.get("source_identity") == live["source_identity"] and
                        planned_attempt.get("session") == live["session"] and
                        planned_attempt.get("planned_as_of") == live["as_of"]):
                    live["planned_attempt"] = report_binding(planned_attempt)
                else:
                    live["planned_attempt"] = {"state":"NO_VERIFICADO"}
            fingerprint = digest(live)
            source, tree = os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA")
            try:
                receipt = retain_live_receipt(files, live, fingerprint, source, tree)
            except (ValueError, OSError, TypeError):
                receipt = {"status": "RETENTION_UNAVAILABLE"}
                LOG.warning("PAPER_SELECTION_RECEIPT_RETENTION_UNAVAILABLE")
            files.write(checkpoint_name, durable_checkpoint_view(checkpoint))
            files.write(FILE, envelope(live, receipt, source_sha=source, source_tree=tree),
                        payload_limit=PAYLOAD_LIMIT)
            if live["phase"] == "OPEN" and live["status"] == "PAPER_SELECTION_OBSERVED":
                try:
                    from rc6_paper_selection_trace import publish
                    publish(files, report, live, fingerprint, started=tick_started, stop=self.shutdown_requested)
                except Exception as error:
                    LOG.warning("PAPER_SELECTION_TRACE_UNAVAILABLE:%s", type(error).__name__)
            return live

"""Latest OPEN planner evidence, separate from the operational selection.

Each plan visits the same READY roster in catalogue order. A pattern keeps
the producer's ordered reasons, even for a selected contract. The first
recorded code is not necessarily the cause of a scheduling or admission veto.
"""
from collections import Counter
import os
from pathlib import Path
import re
from shutil import disk_usage
from time import monotonic
import zlib

from rc6_dynamic_universe.common import digest
from rc6_json_codec import CanonicalJSONStream, canonical_ascii_chunks
from rc6_paper_evidence_files import DISK_RESERVE as RESERVE
from rc6_paper_evidence_files import EvidenceFiles
from rc6_paper_selection_reader import read_paper_operational_selection, STATE
from rc6_paper_selection_measurements import DETAIL_ROWS
from rc6_observation_clock import POLL_SECONDS

DIRECTORY = "selection-trace"
FILE = "current.json.gz"
SCHEMA = "rc6.selection-trace.v1"
ENGINES = ("EQUITY_SPOT", "SCALPING")
# Match the normal selector roster, reader ceiling and query budget. A
# diagnostic may skip a cut, never increase any of the selector's limits.
MAX_ROWS = 20000
PAYLOAD_LIMIT = 4 * 1024**2
TRACE_SECONDS = 2.0
_PART = re.compile(r"[A-Z0-9][A-Z0-9./_+$%&() -]{0,127}")
_UNKNOWN = {"UNKNOWN", "NO_VERIFICADO", "UNVERIFIED", "N/A", "N/D", "NONE", "NULL"}
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,99}")


def _require(test):
    if not test:
        raise ValueError("SELECTION_TRACE_INCONSISTENT")


def _keys(values):
    _require(isinstance(values, list) and len(values) <= MAX_ROWS)
    keys = []
    for value in values:
        _require(isinstance(value, (list, tuple)) and len(value) == 5 and all(
            _PART.fullmatch(v) and v not in _UNKNOWN and not v.endswith(" ") for v in value))
        keys.append(tuple(value))
    _require(len(set(keys)) == len(keys))
    return keys


def _binding(live, fingerprint):
    sha = os.environ["POROTA_BUILD_SHA"]
    tree = os.environ["POROTA_CANDIDATE_TREE_SHA"]
    _require(all(re.fullmatch("[a-f0-9]{40}", v) for v in (sha, tree)))
    return dict(schema=SCHEMA, selection_digest=fingerprint, as_of=live["as_of"],
                source_sha=sha, source_tree=tree)


def _pattern(state, capacity, codes):
    _require(state in ("HOT", "WARM", "DISCOVERY", "EXCLUDED")
             and capacity in (None, "NO_OPEN_RECOMMENDATION", "SHARED_BUDGET_EXHAUSTED")
             and isinstance(codes, (list, tuple)) and len(set(codes)) == len(codes)
             and all(_CODE.fullmatch(code) for code in codes)
             and (capacity is None or "SCANNER_CAPACITY" in codes))
    return state, capacity, tuple(codes)


def _compact(report, live, fingerprint, check_time):
    _require(report["as_of"] == live["as_of"] and set(report["engines"]) == set(ENGINES))
    identities, plans = [], {}
    for name in ENGINES:
        plan = report["engines"][name]
        rows = plan["telemetry"]
        opened = set(_keys(plan["opened_priority"]))
        _require(len(rows) == live["catalog_ready_count"] <= MAX_ROWS)
        patterns, ids = {}, []
        references = 0
        for i, row in enumerate(rows):
            if i % 256 == 0:
                check_time()
            key = row["identity"]
            _require(row["exit_priority"] is (tuple(key) in opened) and row.get("entry_authority", False) is False)
            if name == ENGINES[0]:
                identities.append(key)
            else:
                _require(key == identities[i])
            codes = row["rejection_reason"]
            _require(isinstance(codes, list))
            references += len(codes)
            _require(references <= PAYLOAD_LIMIT // 8)
            pattern = row["state"], row["capacity_rejection"], tuple(codes)
            ids.append(patterns.setdefault(pattern, len(patterns)))
        plans[name] = dict(preopen_digest=plan["preopen_digest"], patterns=list(patterns), ids=ids)
    return dict(_binding(live, fingerprint), identities=identities, plans=plans)


def _check_plan(index, keys, plan, counts):
    _require(set(index) == {"preopen_digest", "patterns", "ids"} and
             re.fullmatch("[a-f0-9]{64}", index["preopen_digest"]) and
             plan["preopen_digest"] == index["preopen_digest"] and plan["phase"] == "OPEN")
    selected, opened = set(_keys(plan["selected"])), set(_keys(plan["opened_priority"]))
    retained = selected | opened
    _require(set(_keys([r["identity"] for r in plan["telemetry"]])) == retained)
    ids = index["ids"]
    _require(isinstance(ids, list) and len(ids) == len(keys)
             and all(type(i) is int for i in ids)
             and isinstance(index["patterns"], list) and len(index["patterns"]) <= len(keys))
    patterns = [_pattern(*item) for item in index["patterns"]]
    frequencies = Counter(ids)
    _require(len(set(patterns)) == len(patterns) and set(frequencies) == set(range(len(patterns))))
    totals, states = Counter(), Counter()
    excluded = 0
    for i, number in frequencies.items():
        states[patterns[i][0]] += number
        codes = patterns[i][2]
        if codes:
            excluded += number
            for code in codes:
                totals[code] += number
    # Bound expansion of a repeated pattern to one reader budget of pointers.
    _require(sum(totals.values()) <= PAYLOAD_LIMIT // 8
             and dict(totals) == counts["reason_counts"]
             and all(type(v) is int for v in counts["reason_counts"].values()))
    for actual, expected in ((counts["evaluated"], len(keys)), (plan["telemetry_total"], len(keys)),
                             (counts["with_reasons"], excluded), (counts["retained"], len(retained))):
        _require(type(actual) is int and actual == expected)
    for field, expected in (("hot_count", states["HOT"] - len(opened)), ("warm_count", states["WARM"]),
                            ("discovery_count", states["DISCOVERY"])):
        if field in plan:
            _require(type(plan[field]) is int and plan[field] == expected >= 0)
    examples = counts["exclusion_examples"]
    sample = []
    for key, i in zip(keys, ids):
        if patterns[i][2]:
            sample.append(key)
            if len(sample) == DETAIL_ROWS:
                break
    _require(_keys([r["identity"] for r in examples]) == sample)
    for rows in (plan["telemetry"], examples, counts["event_examples"]):
        seen = set()
        for row in rows:
            k = tuple(row["identity"])
            _require(k not in seen and row["exit_priority"] is (k in opened)
                     and patterns[ids[keys[k]]] == _pattern(row["state"], row["capacity_rejection"],
                                                           row["rejection_reason"]))
            seen.add(k)
    return selected, opened, patterns


def _validate(data, live, fingerprint, *, expand):
    binding = _binding(live, fingerprint)
    _require(set(data) == set(binding) | {"identities", "plans"}
             and all(data[k] == v for k, v in binding.items()))
    measures = live["selection_measurements"]
    _require(measures["schema"] == "rc6.live-selection-measurements.v1"
             and measures["scope"] == "EXACT_IDENTITIES_IN_PLANNER_INPUT"
             and measures["as_of"] == live["as_of"] and measures["missing_plans"] == []
             and measures["entry_authority"] is False
             and all(set(v) == set(ENGINES) for v in (data["plans"], live["engines"], measures["plans"])))
    keys = {key: i for i, key in enumerate(_keys(data["identities"]))}
    _require(type(live["catalog_ready_count"]) is int and len(keys) == live["catalog_ready_count"])
    currency_totals = {currency: counts["evaluated"] for currency, counts in measures["by_currency"].items()}
    _require(all(type(v) is int for v in currency_totals.values())
             and currency_totals == dict(Counter(key[3] for key in keys)))
    plans = {}
    for name in ENGINES:
        index = data["plans"][name]
        selected, opened, patterns = _check_plan(index, keys, live["engines"][name], measures["plans"][name])
        if expand:
            rows = []
            for key, i in zip(keys, index["ids"]):
                state, capacity, codes = patterns[i]
                rows.append(dict(identity=list(key), state=state, selected=key in selected,
                                 exit_priority=key in opened, capacity_rejection=capacity,
                                 rejection_reason=list(codes), first_reason=codes[0] if codes else None))
            plans[name] = rows
    return plans


class _TimedPayload(CanonicalJSONStream):
    def __init__(self, value, check_time):
        self.value, self.check_time = value, check_time

    def iter_bytes(self):
        for chunk in canonical_ascii_chunks(self.value):
            self.check_time()
            yield chunk


def publish(files, report, live, fingerprint, *, started, stop):
    """Called under the worker lock only after the live cut is durable."""
    deadline = monotonic() + TRACE_SECONDS
    if deadline + 4.0 >= started + POLL_SECONDS:
        return

    def check_time():
        if monotonic() >= deadline or (stop and stop()):
            raise TimeoutError

    try:
        check_time()
        # Independent directory and quota for one old file plus its staged replacement.
        budget = min(files.maximum_bytes, 2 * PAYLOAD_LIMIT)
        if files.lock is None or disk_usage(files.root).free < RESERVE + budget:
            return
        data = _compact(report, live, fingerprint, check_time)
        check_time()
        _validate(data, live, fingerprint, expand=False)
        check_time()
        with EvidenceFiles(files.root / DIRECTORY, protected=files.protected, maximum_bytes=budget,
                           payload_limit=min(files.payload_limit, PAYLOAD_LIMIT)) as out:
            out.write(FILE, _TimedPayload(data, check_time))
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        # The reader will explicitly reject the previous file for this cut.
        return


def read(root, *, as_of, selection_digest=None):
    """Read-only. Match the installed OPEN selection and optionally pin a caller's cut."""
    unavailable = {"status": "NO_VERIFICADO", "plans": {}}
    try:
        current = read_paper_operational_selection(root, as_of=as_of)
        if current["state"] != STATE:
            return {**unavailable, "reason": "LIVE_SELECTION_UNAVAILABLE"}
        fingerprint = current["pointer"]["generation_id"]
        if selection_digest is not None and selection_digest != fingerprint:
            return {**unavailable, "reason": "SELECTION_DIGEST_MISMATCH"}
        data = EvidenceFiles(Path(root) / DIRECTORY, payload_limit=PAYLOAD_LIMIT).read(FILE)
        if data is None:
            return {**unavailable, "reason": "SELECTION_TRACE_MISSING"}
        if data["as_of"] != current["report"]["as_of"] or data["selection_digest"] != fingerprint:
            return {**unavailable, "reason": "SELECTION_TRACE_DIFFERENT_CUT"}
        plans = _validate(data, current["report"], fingerprint, expand=True)
        return dict(status="VERIFICADO", as_of=data["as_of"], selection_digest=fingerprint,
                    sha256=digest(data), plans=plans)
    except (KeyError, TypeError, ValueError, OSError, EOFError, AttributeError, OverflowError,
            RecursionError, zlib.error):
        return {**unavailable, "reason": "SELECTION_TRACE_INVALID"}

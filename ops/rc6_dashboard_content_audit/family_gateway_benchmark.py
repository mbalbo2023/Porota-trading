"""Synthetic A/B native gateway benchmark; never reads an operational DB/provider.

Execute from the desired exact code checkout, with that directory first on
PYTHONPATH. The existing offhost ReplayHTTP has no network, gateway transport
is in-process, WS is a deterministic queue, and all fixture state is temporary.
"""
from __future__ import annotations
import argparse
import hashlib
import inspect
import platform
import subprocess
from collections import Counter
from datetime import timedelta
import json
import os
from pathlib import Path
from queue import Empty, Queue
from statistics import median
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import perf_counter_ns, process_time_ns
from types import SimpleNamespace
from urllib.parse import urlsplit

import iol_rest_readonly_rc6
import rc6_iol_trade_stream
import rc6_iol_market_gateway
import tests.test_rc6_iol_migration_offhost as fixture
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_gateway import IOLGatewayMarketReader
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_trade_stream import IOLTradeStreamPool
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register

CASES = {
    "zero_same_bucket": ("HOLD", 10),
    "unique_same_bucket": ("MATCH", 10),
    "multiple_same_bucket": ("HOLD", 10),
    "unique_split_bucket": ("MATCH", 29),
    "multiple_split_bucket": ("HOLD", 29),
    "same_timestamp_distinct_TS": ("HOLD", 29),
    "out_of_order_same_key": ("HOLD", 29),
    "malformed_same_key": ("HOLD", 29),
    "retire_during_http": ("HOLD", 29),
    "post_cutoff_print": ("MATCH", 29),
    "overflow_lossless_capture": ("HOLD", 29),
}
# Historical rejection volume shape only, not historical messages or rates.
# Each family label receives deterministic round-robin synthetic GGAL cases.
SHAPE_COUNTS = {"ACCIONES": 273, "CEDEARS": 267, "BONOS": 270,
                "LETRAS": 74, "OBLIGACIONES": 95, "OPCIONES": 168}


class TempFactory:
    def __init__(self, root):
        self.root, self.seq = root, 0

    def mktemp(self, name):
        self.seq += 1
        path = self.root / (name + str(self.seq))
        path.mkdir(mode=0o700)
        return path


class FixtureWS:
    def __init__(self, base, key):
        self.key, self.clock, self.q = key, [base], Queue()
        self.stop = Event()
        self.pool = IOLTradeStreamPool(lambda: "synthetic-only", clock=lambda: self.clock[0])
        self.pool.sync_catalog((key,))
        slot = self.pool._slot_for(key)
        if slot is None:
            raise RuntimeError("synthetic pool assignment missing")
        self.stream = self.pool._streams[slot]
        self.thread = Thread(target=self.stream._session, args=(self, "synthetic-only", self.stop), daemon=True)
        self.push(base, {"type": "Success", "code": 200, "msg": "Connected"})
        self.push(base, {"type": "Success", "code": 200, "msg": "Subscribed"})
        self.thread.start()

    def send(self, data):  # never forwards to a socket
        return None

    def push(self, received, frame):
        self.q.put((received, frame))

    def recv(self, *, timeout):
        while not self.stop.is_set():
            try:
                received, frame = self.q.get(timeout=timeout)
            except Empty:
                raise TimeoutError
            if isinstance(frame, Event):
                frame.set()
                continue
            self.clock[0] = received
            return json.dumps(frame)
        raise TimeoutError

    def trade(self, base, at, price, nominal, *, received=None, shares=100):
        self.push(base + timedelta(seconds=at if received is None else received),
            {"type": "T", "code": 200, "msg": dict(S=self.key[0], M=self.key[1], T=self.key[2],
            D=(base + timedelta(seconds=at)).isoformat(), P=price, X=shares, TS=nominal)})

    def flush(self):
        event = Event()
        self.push(self.clock[0], event)
        if not event.wait(4):
            raise RuntimeError("synthetic WS fixture did not consume scripted events")

    def close(self):
        self.stop.set()
        self.q.put((self.clock[0], {}))
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            raise RuntimeError("synthetic WS fixture thread leaked")


def run_case(name, root, factory):
    expected, second = CASES[name]
    with open_fixture_iol_gateway(factory.mktemp("run"), factory) as (gateway, client, transport, _):
        register(client, "scanner")
        base = AT + timedelta(seconds=second)
        transport.now = base
        key = iol_trade_stream_key(GGAL)
        ws = FixtureWS(base-timedelta(seconds=1), key)
        try:
            ws.trade(base, -1, 99, 100)
            ws.flush()
            gateway.trade_stream = ws.pool
            original_open = transport.open

            def open_market(request, timeout):
                response = original_open(request, timeout)
                if urlsplit(request.full_url).path.endswith("/quote"):
                    if name != "zero_same_bucket":
                        ws.trade(base, 1, 100, 200)
                    if name.startswith("multiple"):
                        ws.trade(base, 2, 100, 300)
                    elif name == "same_timestamp_distinct_TS":
                        ws.trade(base, 1, 100, 300, received=2)
                    elif name == "malformed_same_key":
                        ws.trade(base, 2, 100, 300, shares="malformed")
                    if name == "overflow_lossless_capture":
                        # Deliberately stress the fixed receive-queue memory
                        # budget with > 1MiB of unique observed trade metadata.
                        for i in range(1800):
                            ws.trade(base, 1.01 + i / 1000, 105, 400 + i)
                    ws.trade(base, 3, 101, 3000)
                    if name == "out_of_order_same_key":
                        ws.trade(base, 2, 100, 250, received=3.5)
                    if name == "post_cutoff_print":
                        ws.trade(base, 5, 102, 3100)
                    ws.flush()
                    if name == "retire_during_http":
                        ws.pool.retire([key])
                    transport.now = base + timedelta(seconds=4)
                return response

            transport.open = open_market
            reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: transport.now)
            cpu, wall = process_time_ns(), perf_counter_ns()
            try:
                obs = reader.observe(GGAL)
                got, diagnosis = "MATCH", None
                if obs.quote.trade_at != (base + timedelta(seconds=1)).isoformat():
                    raise RuntimeError("synthetic successful match was not the exact target")
            except IOLRestError as err:
                got = "HOLD"
                diagnosis = getattr(err, "scanner_evidence", {}).get("match_history") or str(err)
            wall, cpu = perf_counter_ns()-wall, process_time_ns()-cpu
            calls = Counter(transport.calls)
            assert calls["quote"] == 1 and calls["depth"] == (1 if got == "MATCH" else 0)
            assert calls["token"] == calls[GGAL[0]] == 1
            assert not set(calls) - {"token", GGAL[0], "quote", "depth"}
            return dict(expected=expected, actual=got, correct=(expected==got),
                        # Before=99 and after=101 or later=102; Current=100,
                        # so any successful exact target is intermediate.
                        match_path="INTERMEDIATE" if got == "MATCH" else None,
                        match_diagnostic=diagnosis, wall_ms=wall/1e6, cpu_ms=cpu/1e6, calls=dict(calls))
        finally:
            ws.close()


def summarize(rows):
    confusion = Counter()
    for row in rows:
        confusion[("T" if row["actual"] == row["expected"] else "F")
                  + ("P" if row["actual"] == "MATCH" else "N")] += 1
    result = dict(trials=len(rows), correct=sum(r["correct"] for r in rows),
        confusion={label: confusion[label] for label in ("TP", "TN", "FP", "FN")},
        outcome_counts=dict(Counter(r["actual"] for r in rows)),
        match_paths=dict(Counter(str(r["match_path"]) for r in rows)),
        diagnoses=dict(Counter(str(r["match_diagnostic"]) for r in rows)),
        calls=dict(sum((Counter(r["calls"]) for r in rows), Counter())),
        wall_ms_median=round(median(r["wall_ms"] for r in rows), 3),
        cpu_ms_median=round(median(r["cpu_ms"] for r in rows), 3))
    assert result["correct"] == confusion["TP"] + confusion["TN"]
    assert sum(confusion.values()) == len(rows)
    return result


def report(reps, shaped):
    os.environ.pop("POROTA_IOL_OFFHOST_IPC", None)
    result, all_rows = {}, []
    with TemporaryDirectory(prefix="porota-gateway-synthetic-ab-") as work:
        root = Path(work)
        factory = TempFactory(root)
        if not shaped:
            for name in CASES:
                rows = [run_case(name, root, factory) for _ in range(1 if name == "overflow_lossless_capture" else reps)]
                result[name] = dict(expected=rows[0]["expected"], **summarize(rows))
                all_rows.extend(rows)
        else:
            cases = tuple(name for name in CASES if name != "overflow_lossless_capture")
            for family,count in SHAPE_COUNTS.items():
                schedule = [cases[i % len(cases)] for i in range(count)]
                rows = [run_case(name, root, factory) for name in schedule]
                result[family] = dict(scope="VOLUME_LABEL_ONLY_SAME_SYNTHETIC_GGAL_FIXTURE",
                    assigned_synthetic_case_counts=dict(Counter(schedule)), **summarize(rows))
                all_rows.extend(rows)
            assert len(all_rows) == 1147
    return result, summarize(all_rows)


def provenance():
    modules = (rc6_iol_market_gateway, rc6_iol_trade_stream, iol_rest_readonly_rc6, fixture)
    checkout = Path(inspect.getfile(rc6_iol_market_gateway)).resolve().parent
    files = {}
    for module in modules:
        path = Path(inspect.getfile(module)).resolve()
        rel = str(path.relative_to(checkout))
        files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(python=platform.python_version(), implementation=platform.python_implementation(),
        checkout_head=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip(),
        checkout_head_tree=subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=checkout, text=True).strip(),
        code_sha256=files, script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        input_schedule="DETERMINISTIC_FIXED_CASES_NO_RNG")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    p.add_argument("--reps", type=int, default=10)
    p.add_argument("--shape-1147", action="store_true")
    args = p.parse_args()
    if not 1 <= args.reps <= 100:
        p.error("bounded synthetic trial count: 1..100")
    result, overall = report(args.reps, args.shape_1147)
    print(json.dumps(dict(label=args.label, scope=("SYNTHETIC_VOLUME_SHAPE_1147_NOT_HISTORICAL_CASES"
        if args.shape_1147 else "SYNTHETIC_OFFHOST_SAME_INPUTS_NOT_HISTORICAL_REPLAY"),
        provider_requests=0, real_orders_sent=0, provenance=provenance(),
        scenarios=result, overall=overall), indent=2, sort_keys=True))

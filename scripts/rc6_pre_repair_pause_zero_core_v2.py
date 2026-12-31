"""Unpublished read-only proof component. NO host launcher, dispatch, or repair API.

Caller of observe_cuts MUST be a separately reviewed actor: protected source,
fresh one-shot, predecessor archive/custody, exact identity, audited filesystem
reads and command adapter, source/receipt byte pinning, and zero mutation.
This module deliberately does not authenticate current.json or claim lock-bound
continuous proof. It cannot turn a metadata candidate into repair authority.
"""
from __future__ import annotations
from contextlib import contextmanager
from enum import Enum
import hashlib
import importlib
import importlib.abc
import importlib.util
import json
from pathlib import Path
import re
import sys
import types

ORIGINAL_RUNTIME_SHA = "6b3bcf3a8871079ad417f440c432e78623c07c7af65a63e3ea24eea5d836f825"
PAUSE_SHA = "3a362807bf1d88f4b752e1aa0b9daa7116055af7273fb82cc9a6b445bb83c9cc"
ROOT = Path("/opt/porota-trading")
DB = ROOT / "data/paper_v17/observer_v17.db"
GATE = "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"
ROLES = ("dashboard", "observer")
PINNED = {
    "scripts.porota_rootless_host": "4586807f385f8330f177a93187795fed61b98266b61f2b79c2fde3ec0f2ebd6a",
    "rc6_workspace_identity_contract": "15030afd775c1a10f15c8f1b1b501000a2f075b464571baf54821bfe5893318b",
    "scripts.rc6_operator_intent_read_contract": "c678ccdc773a14d300e26f72ea4b2a2495ebe95dc8405dcfdd54cc44249b6da8",
    "rc6_iol_observation_paths": "0e6d418edb0f6a6f90b0c509287ad0e39cdc5f0dbc248c5daad0329c37fada2c",
    "scripts.rc6_retired_runtime_custody": "51a2ba46364cad87ecca9c07c2a4a14024807e25580204719873366987e3e86f",
}
COORDINATES = {
    "source_sha": "59b30ab6082572754882f93b1752a8ae1652e94d",
    "source_tree": "ee302790f9a8d2f3efff3c3c4949fa6a0fa3fbfc",
    "image_id": "sha256:ff09ffe812234810821225d0f5559c2ca0a303ff4c3cb1e4d76767b01f0c3c5a",
    "attempt": "52823588537-1",
    "market_provider": "IOL_REST",
    "runtime_topology": "PAPER_ONLY_V1",
}
class Hold(ValueError): pass

class ObservationStage(str, Enum):
    BOUNDARY = "BOUNDARY"
    DB_CUSTODY = "DB_CUSTODY"
    DAEMON = "DAEMON"
    ROLE = "ROLE"
    LEDGER = "LEDGER"
    HOST_PAUSE = "HOST_PAUSE"
    OBSERVER_GATE = "OBSERVER_GATE"
    INTERCUT = "INTERCUT"

OBSERVATION_STAGES = frozenset(stage.value for stage in ObservationStage)

class ObservationHold(Hold):
    """Only these stage values are suitable for the successor's public result."""
    def __init__(self, stage):
        if type(stage) is not ObservationStage:
            raise TypeError("OBSERVATION_STAGE_INVALID")
        self.stage = stage.value
        super().__init__(self.stage)

@contextmanager
def observation_stage(stage):
    # No raw exception text or foreign-provided stage crosses this boundary.
    # A callback may itself throw a Hold/ObservationHold: use only our actual
    # execution phase, not that exception's claimed type, reason or stage.
    if type(stage) is not ObservationStage:
        raise TypeError("OBSERVATION_STAGE_INVALID")
    try:
        yield
    except Exception:
        raise ObservationHold(stage) from None

def need(x, stage):
    if not x: raise Hold(stage)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def hex64(x): return type(x) is str and re.fullmatch("[0-9a-f]{64}", x) is not None and x != "0"*64
def strict(raw, pin):
    need(type(raw) is bytes and 0 < len(raw) <= 256*1024 and hex64(pin) and sha(raw) == pin, "BYTE_CUSTODY")
    def pairs(entries):
        out = {}
        for k, v in entries:
            need(k not in out, "DUPLICATE_KEY")
            out[k] = v
        return out
    def constant(_): raise Hold("NONFINITE")
    try: value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (TypeError, ValueError) as exc: raise Hold("JSON_CUSTODY") from exc
    need(type(value) is dict, "JSON_CUSTODY")
    return value

def original_document(raw):
    d = strict(raw, ORIGINAL_RUNTIME_SHA)
    need(all(d.get(k) == v for k, v in COORDINATES.items()), "PROMOTE6_COORDINATES")
    need(d.get("phase") == "COMPLETE" and d.get("state") == "BLOQUEADO" and
         d.get("operating_mode") == "PRODUCTION_PAPER" and d.get("execution_mode") == "SIMULATION" and
         type(d.get("real_orders_sent")) is int and d["real_orders_sent"] == 0 and
         d.get("ppi_watch_touched") is False and d.get("boca_touched") is False, "PROMOTE6_SAFETY")
    roles, db, pause = d["roles"], d["database"], d["operator_pause"]
    need(type(roles) is dict and set(roles) == set(ROLES) and all(map(hex64,roles.values())) and
         len(set(roles.values())) == 2 and type(d.get("daemon_id")) is str and bool(d["daemon_id"]), "PROMOTE6_ROLES")
    need(type(db) is dict and set(db) == {"device","inode","dataset_sha256","paper_mode","real_orders_sent"} and
         all(type(db[k]) is int and db[k] > 0 for k in ("device","inode")) and hex64(db["dataset_sha256"]) and
         db["paper_mode"] == "PRODUCTION_PAPER" and type(db["real_orders_sent"]) is int and db["real_orders_sent"] == 0, "PROMOTE6_DATASET")
    need(type(pause) is dict and set(pause) == {"intent","predecessor_gate","successor_gate"} and
         pause["predecessor_gate"] == pause["successor_gate"] == GATE and
         type(pause["intent"]) is dict and pause["intent"].get("receipt_sha256") == PAUSE_SHA and
         pause["intent"].get("status") == "PAPER_PAUSED_BY_OPERATOR", "PROMOTE6_PAUSE")
    return {**COORDINATES, "roles":roles, "database":db, "daemon_id":d["daemon_id"], "operator_pause":pause}

def candidate(raw, authority_pin):
    """Input is host wire whose SHA must be independently pinned by NEW authority.
    Outer artifact/lease and complete schema validation REMAIN mandatory upstream.
    """
    x = strict(raw, authority_pin)
    need(x.get("schema") == "rc6.fixed-ancestor-disk-metadata-host-wire.v1" and
         x.get("role") == "EXACT_CURRENT_ANCESTOR_MODE_AND_BOUNDED_DISK_METADATA_ONLY_V1" and
         x.get("state") == "OBSERVED_METADATA_ONLY" and x.get("previous_diagnostic_run_id") == 52851583920 and
         x.get("previous_receipt_sha256") == "2addb9d71c6735a291468365b167ffb7e35c19e1c58df2ce7dc369d068966588" and
         x.get("current_binding") == x.get("physical_runtime") == "NO_VERIFICADO" and
         x.get("installed_source_custody") == "NOT_AUTHENTICATED" and
         "real_orders_sent" in x and x["real_orders_sent"] is None and
         all(x.get(k) is False for k in ("automatic_go","mutation_authority","repair_authority","release_authority",
              "disk_cleanup_authority","server_enforced_read_only")), "ANCESTOR_WIRE")
    m, d = x["ancestor_mode"], x["disk_metadata"]
    need(m.get("state") == "UNSAFE_ANCESTOR_OBSERVED" and m.get("ancestor_category") == "LOCAL_STATE" and
         m.get("write_class") == "GROUP_WRITE", "ANCESTOR_NOT_EXACT_CANDIDATE")
    fs = d["filesystems"]
    need(all(fs[k].get("state") == "OBSERVED" and fs[k].get("headroom") in {"GREEN","EARLY_WARNING"} for k in
             ("root","project","data")), "DISK_RESERVE")
    need(fs["release_state"] == d["release_sources"] == {"state":"HOLD","reason":"DIRECTORY_OWNER_MODE"},
         "STATE_BRANCH_NOT_CORROBORATED")
    return None

class MemoryLoader(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, sources):
        need(type(sources) is dict and set(sources) == set(PINNED), "SOURCE_SET")
        need(all(type(v) is bytes and 0 < len(v) <= 512*1024 and sha(v) == PINNED[k] for k,v in sources.items()), "SOURCE_PIN")
        self.sources = sources.copy()
        self.base = tuple(sys.path)
    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.sources:
            return importlib.util.spec_from_loader(fullname, self, origin="/__rc6_reviewed_memory__/"+fullname.replace(".","/")+".py")
        if fullname == "scripts" or fullname.startswith("scripts.") or fullname.startswith("rc6_"):
            raise ImportError("NON_REVIEWED_HOST_MODULE")
        return None
    def rc6_reviewed_source_sha256(self, name):
        need(name in self.sources, "SOURCE_PIN")
        return sha(self.sources[name])
    def create_module(self, spec): return None
    def exec_module(self, m):
        m.__file__ = "/__rc6_reviewed_memory__/"+m.__name__.replace(".","/")+".py"
        try: exec(compile(self.sources[m.__name__], m.__file__, "exec"), m.__dict__)
        finally: sys.path[:] = self.base

def load_sources(sources):
    """Strict one-use isolated child; not an installed-source fallback."""
    loader = MemoryLoader(sources)
    need(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and
         "scripts" not in sys.modules and not set(sources)&set(sys.modules) and
         all(Path(p).is_absolute() and (p.startswith("/usr/lib/python") or p.startswith("/usr/local/lib/python"))
             for p in sys.path), "ISOLATED_INTERPRETER")
    package = types.ModuleType("scripts"); package.__path__ = []
    sys.modules["scripts"] = package; sys.meta_path.insert(0,loader)
    for name in PINNED: importlib.import_module(name)
    return sys.modules["scripts.porota_rootless_host"]

def exact_docker_command(argv, identity, document, host):
    """Adapter allow-list; only these child operations may exist under new audit hook."""
    prefix = ("/usr/bin/docker","--host",f"unix://{identity.socket}")
    if type(argv) is not tuple or argv[:3] != prefix: return False
    tail = argv[3:]
    allowed = [("info","--format","{{json .}}"),
               *(("container","inspect",document["roles"][role]) for role in ROLES),
               ("container","exec",document["roles"]["observer"],"/usr/bin/timeout",
                "--signal=TERM","--kill-after=2s","12s","python","-B","-c",host.OPERATOR_PAUSE_PROBE)]
    return tail in allowed

def observe_cuts(host, identity, document, *, audited_docker, sidecar_identity):
    """LOW-LEVEL proof algorithm. No default live runner. Both adapters must be
    pinned by new authority, actual identity checked outside this module.
    sidecar_identity returns stable preexisting main/WAL/SHM tuple and rejects
    journal, traversal, mount/alias changes (see DESIGN). No locks here.
    """
    with observation_stage(ObservationStage.BOUNDARY):
        need((identity.uid,identity.gid,identity.name,identity.home) ==
             (1000,1000,"porotaadmin",Path("/home/porotaadmin")), "HOST_IDENTITY")
        # Exact paper mode numeric zero, not Python bool-equals-zero.
        target = document["database"]
        pause = document["operator_pause"]["intent"]
    with observation_stage(ObservationStage.DB_CUSTODY):
        baseline = sidecar_identity()
        need(type(baseline) is tuple and len(baseline) == 3 and all(type(row) is tuple and len(row) == 3 and
             all(type(n) is int and n >= 0 for n in row) for row in baseline) and
             len({row[0] for row in baseline}) == len({row[2] for row in baseline}) == 1 and
             len({row[1] for row in baseline}) == 3 and baseline[0][:2] == (target["device"],target["inode"]), "SIDECAR_IDENTITY")
    with observation_stage(ObservationStage.BOUNDARY):
        manager = host.Host(ROOT, identity, docker=audited_docker)
    def cut():
        with observation_stage(ObservationStage.DB_CUSTODY):
            need(sidecar_identity() == baseline, "SIDECAR_DRIFT")
        with observation_stage(ObservationStage.DAEMON):
            daemon = manager.boundary()
            need(daemon == document["daemon_id"], "DAEMON_DRIFT")
        with observation_stage(ObservationStage.ROLE):
            rows = {}
            for role in ROLES:
                item = manager.check_role(document,role)
                s = item["State"]
                need(item["Id"] == document["roles"][role] and s.get("Running") is True and
                     s.get("Restarting") is False and type(s.get("Pid")) is int and s["Pid"] > 0 and
                     type(s.get("StartedAt")) is str and bool(s["StartedAt"]) and type(item.get("RestartCount")) is int and
                     item["RestartCount"] >= 0, "ROLE_DRIFT_OR_NOT_RUNNING")
                rows[role] = (s["Pid"],s["StartedAt"],item["RestartCount"])
        with observation_stage(ObservationStage.LEDGER):
            ledger = host.database_snapshot(DB)
            need(type(ledger.get("real_orders_sent")) is int and ledger == target, "LEDGER_DRIFT")
        with observation_stage(ObservationStage.DB_CUSTODY):
            need(sidecar_identity() == baseline, "SIDECAR_DRIFT")
        with observation_stage(ObservationStage.HOST_PAUSE):
            need(manager.read_operator_pause() == pause, "PAUSE_DRIFT")
        with observation_stage(ObservationStage.OBSERVER_GATE):
            need(manager.observe_transition_pause(document,pause) == GATE, "PAUSE_DRIFT")
        with observation_stage(ObservationStage.HOST_PAUSE):
            need(manager.read_operator_pause() == pause, "PAUSE_DRIFT")
        with observation_stage(ObservationStage.DB_CUSTODY):
            need(sidecar_identity() == baseline, "SIDECAR_DRIFT")
        return daemon,rows
    first, second = cut(), cut()
    with observation_stage(ObservationStage.INTERCUT):
        need(first == second, "INTERCUT_RUNTIME_DRIFT")
    return {"schema":"rc6.pre-repair-pause-zero-component.v1", "state":"TWO_CUTS_MATCH_NOT_LOCK_BOUND",
            "paper_mode":"PRODUCTION_PAPER","real_orders_sent":0,"pause_sha256":PAUSE_SHA,
            "current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED",
            "mutation_authority":False,"repair_authority":False,"release_authority":False,"automatic_go":False}

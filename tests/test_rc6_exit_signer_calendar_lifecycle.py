"""Real parent/child Ed25519 pipe; synthetic calendar and zero operational I/O."""
import os
from pathlib import Path
import selectors
import subprocess
import sys

import pytest

import rc6_paper_causal_decision_receipt as causal
from rc6_fixed_income_sale_authority import deployed_exit_signing_model
from rc6_fixed_income_sale_witness import ExitReaderKeyChannel, EXIT_READER_FD

ROOT = Path(__file__).resolve().parents[1]
CHILD = r'''
import ctypes
import os
import sys
from types import ModuleType, SimpleNamespace
import bv_paper_runtime as runtime
import rc6_fixed_income_sale_witness as witness
import rc6_paper_causal_decision_receipt as causal

phases = ("CLOSED", "PREOPEN", "OPEN", "CLOSED", "PREOPEN", "OPEN")
attached = []
closed = []
opens = []
rounds = []
boot = []
transitions = []
factory = witness.exit_reader_witness_from_environment

def bootstrap(store):
    assert store is None, "signer cannot bootstrap a market store"
    item = factory(store)
    assert item is not None and item.store is None
    assert item.key_file is None and item.exit_signer is not None
    boot.append(item)
    return item

witness.exit_reader_witness_from_environment = bootstrap

class Stop:
    def __init__(self):
        self.index = 0
    def is_set(self):
        return self.index == len(phases)
    def wait(self, seconds):
        phase = phases[self.index]
        assert len(boot) == 1
        assert witness.EXIT_READER_FD not in os.environ
        assert ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) == 0  # PR_GET_DUMPABLE
        pin = causal.PINNED_DECISION_SIGNER_KEY_SHA256
        assert isinstance(pin, str) and len(pin) == 64
        previous_opens = phases[:self.index].count("OPEN")
        if phase != "OPEN":
            assert seconds == (5 if phase == "PREOPEN" else 60)
            assert boot[0].store is None
            assert len(opens) == len(attached) == len(closed) == previous_opens
            assert len(rounds) == previous_opens
            if previous_opens == 0:
                assert all(name not in sys.modules for name in (
                    "be_paper_engine", "bq_exit_policy", "rc6_iol_market_gateway",
                    "bf_production_paper_observer", "iol_rest_readonly_rc6"))
            assert transitions[-1] == "WAITING_MARKET"
        else:
            assert seconds == 5
            assert boot[0].store is opens[-1]
            assert len(opens) == len(attached) == len(rounds) == previous_opens + 1
            assert len(closed) == previous_opens
            assert transitions[-1] == "READY"
        print(phase, pin, flush=True)
        assert sys.stdin.readline().strip() == "continue"
        # Replace only the market transport with a synthetic module just before
        # the first open; closed startup must not import any provider module.
        if self.index == 1:
            gateway = ModuleType("rc6_iol_market_gateway")
            gateway.EXIT_POLL_SECONDS = 5
            gateway.IOLExitStatusUnavailable = type("Unavailable", (Exception,), {})
            gateway.connect_iol_gateway_reader = connect
            gateway.iol_gateway_reader_needs_reattach = lambda exc: False
            sys.modules[gateway.__name__] = gateway
        self.index += 1
        return self.is_set()

stop = Stop()
def new_store():
    assert phases[stop.index] == "OPEN"
    store = SimpleNamespace(path="/fixture/not-opened.sqlite", event=lambda *a: None)
    opens.append(store)
    return store

def connect(path, *, consumer):
    assert phases[stop.index] == "OPEN" and consumer == "exit_reader"
    assert path == "/fixture/not-opened.sqlite"
    item = SimpleNamespace(close=lambda: closed.append(True))
    attached.append(item)
    return item

def collect(reader, store, policy, at, stop, *, sale_witness, **kwargs):
    assert phases[stop.index] == "OPEN"
    assert reader is attached[-1] and store is opens[-1]
    assert sale_witness is boot[0] and sale_witness.store is store
    rounds.append(causal.PINNED_DECISION_SIGNER_KEY_SHA256)
    return "READY", "synthetic zero orders, no provider I/O", 0

def role(name):
    assert name == "PaperSessionPolicy" and phases[stop.index] == "OPEN"
    return object

runtime._role_component = role
runtime._reader_status_write = lambda s,state,detail="": transitions.append(state) or True
runtime._release_quiet_heap = lambda: None
runtime._collect_iol_exit_round = collect
runtime.run_reader(SimpleNamespace(path="/fixture/not-opened.sqlite"), stop,
    phase_fn=lambda: phases[stop.index], store_factory=new_store)
assert len(boot) == 1 and boot[0].store is None
assert len(opens) == len(closed) == len(attached) == len(rounds) == 2
assert len(set(rounds)) == 1
assert transitions == ["WAITING_MARKET", "WAITING_MARKET", "VERIFYING", "READY",
                       "WAITING_MARKET", "WAITING_MARKET", "VERIFYING", "READY", "STOPPED"]
'''


@pytest.fixture
def paper_env(monkeypatch):
    for key, value in {
        "POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_RUNTIME_SCHEMA_READY": "1",
        "DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER", "EXECUTION_MODE": "SIMULATION",
        "REAL_ORDER_CAPABILITY": "BLOCKED", "ALLOW_REAL_ORDERS": "false",
        "POROTA_BUILD_SHA": "a"*40, "POROTA_CANDIDATE_TREE_SHA": "b"*40,
    }.items():
        monkeypatch.setenv(key, value)
    for key in (EXIT_READER_FD, "POROTA_FI_MARKET_SALE_WITNESS_KEY_FILE",
                "POROTA_FI_IOL_MARKET_POLICY_SHA256"):
        monkeypatch.delenv(key,raising=False)
    monkeypatch.setattr(causal,"PINNED_RELEASE_SHA256",None)
    monkeypatch.setattr(causal,"PINNED_DECISION_SIGNER_KEY_SHA256",None)
    assert deployed_exit_signing_model() is not None


def test_real_ipc_signer_ready_closed_and_same_key_two_open_intervals(paper_env):
    channel = ExitReaderKeyChannel(deployed_exit_signing_model())
    child = channel.launch(lambda *args,**kw: subprocess.Popen(*args,**kw,
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True),
                           [sys.executable,"-B","-c",CHILD], cwd=ROOT)
    try:
        key = None
        for expected in ("CLOSED","PREOPEN","OPEN","CLOSED","PREOPEN","OPEN"):
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout,selectors.EVENT_READ)
                assert ready.select(10), "EXIT child did not acknowledge phase"
                line=child.stdout.readline()
            assert line, "EXIT child terminated before phase acknowledgment"
            phase,pin=line.split()
            assert phase==expected
            # The real supervisor reads and independently verifies signed
            # 96-byte challenge for actual child PID, no mocks.
            channel.poll(child)
            evidence=channel.status()
            assert evidence["state"]=="ACTIVE_PAPER"
            assert evidence["signer_pid"]==child.pid
            assert evidence["signer_key_sha256"]==pin
            if key is None:key=pin
            assert pin==key
            assert causal.PINNED_DECISION_SIGNER_KEY_SHA256==key
            child.stdin.write("continue\n")
            child.stdin.flush()
        assert child.wait(timeout=10)==0, child.stderr.read()
        channel.poll(child)
        assert channel.status()["state"]=="SIGNER_PENDING"
        assert causal.PINNED_DECISION_SIGNER_KEY_SHA256 is None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        channel.clear()
        child.stdin.close()
        child.stdout.close()
        child.stderr.close()


def test_closed_active_model_without_inherited_fd_fails_closed(paper_env):
    source=r'''
from types import SimpleNamespace
import bv_paper_runtime as runtime
runtime._reader_status_write=lambda *a,**k: True
def forbidden(*a,**k):
    raise AssertionError("missing signer should not reach calendar or store")
runtime._role_component=forbidden
class Stop:
    def is_set(self): return False
    wait=forbidden
try:
    runtime.run_reader(SimpleNamespace(path="/fixture/not-opened.sqlite"), Stop(),
                       phase_fn=forbidden,store_factory=forbidden)
except ValueError as exc:
    assert str(exc) == "FI_EXIT_READER_KEY_CHANNEL_REQUIRED"
else:
    raise AssertionError("unregistered child started without signer")
'''
    child=subprocess.run([sys.executable,"-B","-c",source],cwd=ROOT,
                         capture_output=True,text=True,timeout=10)
    assert child.returncode==0,child.stderr

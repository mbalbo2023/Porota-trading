"""The SHADOW fail-closed status retains bounded, non-sensitive SQLite evidence."""
import sqlite3
import tracemalloc

from be_paper_engine import PaperStore
from cg_paper_workspace import artifact_root
from rc6_shadow_runtime.persistence import EvidenceFiles, EvidencePayloadLimit
import rc6_shadow_runtime.worker as shadow


class OneTick:
    def __init__(self):
        self.stopped = False

    def is_set(self):
        return self.stopped

    def wait(self, _seconds):
        self.stopped = True


def test_shadow_sqlite_interrupt_stays_closed_with_bounded_location(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    connection = sqlite3.connect(":memory:")
    connection.set_progress_handler(lambda: 1, 1)
    try:
        connection.execute("SELECT 1")
    except sqlite3.OperationalError as exc:
        interrupted = exc
    else:
        raise AssertionError("SQLite progress handler did not interrupt")
    finally:
        connection.close()
    interrupted.rc6_stage = "CATALOG_FULL"
    interrupted.rc6_deadline_expired = True

    monkeypatch.setattr(shadow.os, "nice", lambda *_: None)

    def fail(*_args, **_kwargs):
        raise interrupted

    monkeypatch.setattr(shadow.ShadowRuntime, "tick", fail)
    shadow.run_worker(store.path, OneTick(), clock_fn=lambda: "2026-10-14T22:00:00+00:00")
    root = artifact_root(store.path) / "dynamic-shadow"
    with EvidenceFiles(root) as files:
        status = files.read("status.json")
    assert status["status"] == "FAIL_CLOSED"
    assert status["sqlite_errorname"] == "SQLITE_INTERRUPT"
    assert status["runtime_read_stage"] == "CATALOG_FULL"
    assert status["runtime_deadline_expired"] is True
    assert status["error_module"] == "worker" and status["error_line"] > 0
    assert status["real_orders_sent"] == 0 and status["real_routes"] == "NOT_CALLED"
    assert "interrupted" not in str(status).lower()

def test_shadow_value_error_records_only_allowlisted_site(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    monkeypatch.setattr(shadow.os, "nice", lambda *_: None)

    def fail(*_args, **_kwargs):
        raise ValueError("private-token=DO_NOT_PUBLISH")

    monkeypatch.setattr(shadow.ShadowRuntime, "tick", fail)
    shadow.run_worker(store.path, OneTick(), clock_fn=lambda: "2026-10-15T01:00:00+00:00")
    root = artifact_root(store.path) / "dynamic-shadow"
    with EvidenceFiles(root) as files:
        status = files.read("status.json")
    assert status["status"] == "FAIL_CLOSED"
    assert status["error_class"] == "ValueError"
    assert status["error_module"] == "worker" and status["error_line"] > 0
    assert status["real_orders_sent"] == 0 and status["real_routes"] == "NOT_CALLED"
    assert "private-token" not in str(status).lower()
    assert "DO_NOT_PUBLISH" not in str(status)


def test_shadow_payload_limit_reports_only_bounded_file_and_sizes(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    with EvidenceFiles(tmp_path / "small", payload_limit=128) as files:
        try:
            files.write("latest.json.gz", {"secret": "DO_NOT_PUBLISH" * 12})
        except EvidencePayloadLimit as exc:
            assert exc.evidence_file == "latest.json.gz"
            assert exc.measured_bytes > exc.limit_bytes == 128
            assert not (tmp_path / "small" / "latest.json.gz").exists()
        else:
            raise AssertionError("Payload should exceed the bounded evidence limit")

    monkeypatch.setattr(shadow.os, "nice", lambda *_: None)
    def fail(*_args, **_kwargs):
        raise EvidencePayloadLimit("preopen-private-token-DO_NOT_PUBLISH.json.gz", 70 * 1024**2, 64 * 1024**2)
    monkeypatch.setattr(shadow.ShadowRuntime, "tick", fail)
    shadow.run_worker(store.path, OneTick(), clock_fn=lambda: "2026-10-15T03:00:00+00:00")
    with EvidenceFiles(artifact_root(store.path) / "dynamic-shadow") as files:
        status = files.read("status.json")
    assert status["status"] == "FAIL_CLOSED" and status["error_class"] == "EvidencePayloadLimit"
    assert status["evidence_file"] == "preopen"
    assert status["evidence_measured_bytes"] == 70 * 1024**2
    assert status["evidence_limit_bytes"] == 64 * 1024**2
    assert status["real_orders_sent"] == 0 and status["real_routes"] == "NOT_CALLED"
    assert "DO_NOT_PUBLISH" not in str(status)


def test_large_shadow_checkpoint_streams_envelope_without_raw_copies(tmp_path):
    payload = {"rows": ["x" * 4096] * 2048, "mode": "SHADOW"}
    with EvidenceFiles(tmp_path / "streamed", payload_limit=12 * 1024**2) as files:
        tracemalloc.start()
        try:
            files.write("checkpoint.json.gz", payload)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 4 * 1024**2
        assert files.read("checkpoint.json.gz") == payload


def test_failed_worker_releases_traceback_payload_before_wait_and_keeps_deepest_allowed_site(tmp_path, monkeypatch):
    import gc
    import weakref

    class Payload:
        pass

    refs = []
    def allocate_and_fail():
        payload = Payload()
        payload.buffer = bytearray(16 * 1024**2)
        refs.append(weakref.ref(payload))
        raise ValueError('PRIVATE_TEXT_NOT_A_RECEIPT')

    # Include two reviewed locations, then an unreviewed deepest frame. A
    # bounded status must retain the deepest *reviewed* line, never frame
    # objects (whose f_back links otherwise keep the entire tick alive).
    inner = {'allocate_and_fail': allocate_and_fail}
    exec(compile('def reviewed_deep():\n    allocate_and_fail()\n',
                 '/synthetic/rc6_shadow_runtime/entry_signals.py', 'exec'), inner)
    outer = {'reviewed_deep': inner['reviewed_deep']}
    exec(compile('def reviewed_outer():\n    reviewed_deep()\n',
                 '/synthetic/rc6_dynamic_universe/runtime.py', 'exec'), outer)
    def fail(*_args, **_kwargs):
        outer['reviewed_outer']()

    class Stop(OneTick):
        def wait(self, seconds):
            gc.collect()
            assert refs and refs[0]() is None, 'failed computation pinned by worker traceback frame'
            super().wait(seconds)

    store = PaperStore(str(tmp_path / 'paper.db'))
    monkeypatch.setattr(shadow.os, 'nice', lambda *_: None)
    monkeypatch.setattr(shadow.ShadowRuntime, 'tick', fail)
    shadow.run_worker(store.path, Stop(), clock_fn=lambda:'2026-10-15T03:00:00+00:00')
    with EvidenceFiles(artifact_root(store.path) / 'dynamic-shadow') as files:
        status = files.read('status.json')
    assert status['status']=='FAIL_CLOSED'
    assert (status['error_module'],status['error_line'])==('entry_signals',2)
    assert 'PRIVATE_TEXT_NOT_A_RECEIPT' not in str(status)
    assert 'synthetic' not in str(status)

"""Actions receives exact, identity-bound reports through fixed private selectors."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from cg_paper_workspace import artifact_root, read_identity, runtime_store
from scripts.rc6_dashboard_playwright_postdeploy import (
    RELEASE_REPORTS, REPORT_LIMIT, SEMANTIC_PATH, export_release_reports, read_release_report,
    semantic_request, validate_release_report, container_report_bytes,
)


@pytest.fixture
def reports(tmp_path, monkeypatch):
    database = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(database))
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    runtime_store(database)
    dataset = read_identity(database)["dataset_id"]
    known = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(timespec="microseconds")
    root = artifact_root(database) / "reports"
    root.mkdir(parents=True)
    bodies, details = {}, {"known_at": known}
    for kind, (filename, schema, source, dataset_field) in RELEASE_REPORTS.items():
        value = {"schema": schema, "source": source, dataset_field: dataset, "release_sha": "a" * 40,
                 "known_at": known, "state": "COMPLETE" if kind == "paper_retrospective" else "OBSERVED",
                 "safety": {"mode": "PRODUCTION_PAPER", "native_real_orders_sent": 0}, "real_orders_sent": 0,
                 "cases": [{"symbol": "SÍMBOLO", "reason": "EVIDENCE_MISSING"}]}
        bodies[kind] = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
        (root / filename).write_bytes(bodies[kind])
        details[kind] = {"sha256": sha256(bodies[kind]).hexdigest()}
    return root, bodies, {"source_sha": "a" * 40, "release_evidence": {"details": details}}


def test_fixed_report_reader_preserves_bytes_and_rejects_symlink_foreign_identity_and_future(reports):
    root, bodies, _ = reports
    for kind in RELEASE_REPORTS:
        assert read_release_report(kind, expected_sha="a" * 40) == bodies[kind]
    kind = "paper_retrospective"
    filename = RELEASE_REPORTS[kind][0]
    real = root / "private.json"
    (root / filename).rename(real)
    (root / filename).symlink_to(real)
    with pytest.raises(ValueError, match="ALIAS"):
        read_release_report(kind, expected_sha="a" * 40)
    value = json.loads(bodies[kind])
    for field, replacement in (("dataset_id", "invalid"), ("release_sha", "b" * 40),
                               ("known_at", (datetime.now(timezone.utc) + timedelta(days=1)).isoformat())):
        bad = {**value, field: replacement}
        with pytest.raises(ValueError):
            validate_release_report(json.dumps(bad).encode(), kind, expected_sha="a" * 40)
    with pytest.raises(ValueError, match="SIZE_OR_SCOPE"):
        validate_release_report(b"x" * (REPORT_LIMIT + 1), kind, expected_sha="a" * 40)


@pytest.mark.parametrize("target_url", [
    SEMANTIC_PATH + "?kind=paper_retrospective&path=/etc/passwd",
    SEMANTIC_PATH + "?kind=../../private", SEMANTIC_PATH + "?kind=paper_retrospective&at=anything",
    SEMANTIC_PATH + "?kind=paper_retrospective&kind=scalping",
    SEMANTIC_PATH + "/../private?kind=paper_retrospective", "https://foreign.invalid" + SEMANTIC_PATH + "?kind=scalping",
])
def test_private_report_selector_cannot_select_a_path_or_an_alias(target_url):
    with pytest.raises(ValueError, match="REQUEST_SCOPE"):
        semantic_request(urlsplit(target_url))


def test_runner_exports_exact_manifest_bytes_and_rejects_hash_mismatch(reports, tmp_path):
    _, bodies, runtime = reports

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            kind, _ = semantic_request(urlsplit(self.path))
            raw = bodies[kind]
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        try:
            target = tmp_path / "exported"
            proof = export_release_reports(origin, runtime, target)
            assert set(proof) == set(RELEASE_REPORTS)
            for kind, (filename, *_) in RELEASE_REPORTS.items():
                assert (target / filename).read_bytes() == bodies[kind]
                assert sha256((target / filename).read_bytes()).hexdigest() == proof[kind]["sha256"]
            runtime["release_evidence"]["details"]["scalping"]["sha256"] = "f" * 64
            with pytest.raises(ValueError, match="MANIFEST_HASH_MISMATCH"):
                export_release_reports(origin, runtime, tmp_path / "mismatch")
        finally:
            server.shutdown()
            thread.join()


def test_private_container_export_preserves_over_one_megabyte_without_text_conversion():
    raw = b"\n" + b" " * (1024 * 1024) + b'{"cases":[]}\n'

    def run(command, **kwargs):
        assert command[:3] == ("/usr/bin/docker", "--host", "unix:///private/docker.sock")
        assert command[-2:] == ("paper_retrospective", "a" * 40)
        assert kwargs["text"] is False and kwargs["cwd"] == "/"
        return SimpleNamespace(returncode=0, stdout=raw)

    docker = SimpleNamespace(identity=SimpleNamespace(socket="/private/docker.sock", environment=lambda: {}), run=run)
    current = {"roles": {"dashboard": "d" * 64}, "source_sha": "a" * 40}
    assert container_report_bytes(docker, current, "paper_retrospective") == raw
    with pytest.raises(ValueError, match="REPORT_SCOPE"):
        container_report_bytes(docker, current, "../private")

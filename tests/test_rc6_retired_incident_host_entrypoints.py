"""Archived incident readers retain offhost contracts, not direct host authority.

Every check uses synthetic identifiers and mocks; a rejected dispatch must not
read host state, even if all former request pins are supplied.
"""
from importlib import import_module
import io
import json
from pathlib import Path
import os
import re
import runpy
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest


MODULES = (
    "rc6_a724_postfailed_physical_ro",
    "rc6_a726_postfailure_deep_ro",
    "rc6_a730_cold_recovery_readonly",
)
QUEUE_MODULE = "rc6_a665_cold_queue_readonly"
REQUEST = {
    "RC6_RO_PREVIOUS_SHA": "a" * 40,
    "RC6_RO_FAILED_DEPLOY_SHA": "b" * 40,
    "RC6_RO_FAILED_CANDIDATE_SHA": "c" * 40,
    "RC6_RO_FAILED_IMAGE_ID": "sha256:" + "d" * 64,
    "RC6_RO_FAILED_RUN_ID": "123",
}
ROOT = Path(__file__).resolve().parents[1]


def _request(monkeypatch):
    for key, value in REQUEST.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("module_name", MODULES)
@pytest.mark.parametrize("flags", [("--host",), ("--host", "--sanitize")])
def test_old_host_cli_fails_closed_before_observation(module_name, flags,
                                                        monkeypatch, capsys):
    module = import_module("scripts." + module_name)
    _request(monkeypatch)
    monkeypatch.setattr(sys, "argv", [module_name, *flags])
    # A mixed --host/--sanitize request must not reach either action. Stdin
    # may contain a private failed diagnostic and must not be read or echoed.
    with patch.object(module, "observe", side_effect=AssertionError("host read")) as host, \
         patch.object(module, "sanitize", side_effect=AssertionError("private input read")) as sanitize:
        assert module.main() == 2
        host.assert_not_called()
        sanitize.assert_not_called()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["state"] == "NO_VERIFICADO"
    assert receipt["reason"] == "RETIRED_HOST_ENTRYPOINT"
    assert receipt["mutations"] == 0
    assert receipt["provider_gets"] == 0


@pytest.mark.parametrize("module_name", MODULES)
def test_direct_old_host_program_performs_no_physical_io(module_name,
                                                        monkeypatch, capsys):
    _request(monkeypatch)
    monkeypatch.setattr(sys, "argv", [module_name, "--host"])
    with patch.object(os, "open", side_effect=AssertionError("host open")) as opener, \
         patch.object(os, "statvfs", side_effect=AssertionError("host mount read")) as mount, \
         patch.object(subprocess, "run", side_effect=AssertionError("host command")) as command, \
         patch.object(sqlite3, "connect", side_effect=AssertionError("host database")) as database:
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(str(ROOT / "scripts" / (module_name + ".py")),
                           run_name="__main__")
        assert stopped.value.code == 2
        for access in (opener, mount, command, database):
            access.assert_not_called()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["state"] == "NO_VERIFICADO"
    assert receipt["reason"] == "RETIRED_HOST_ENTRYPOINT"


def test_old_queue_cli_fails_closed_before_opening_any_data(monkeypatch, capsys):
    module = import_module("scripts." + QUEUE_MODULE)
    monkeypatch.setattr(sys, "argv", [QUEUE_MODULE])
    # Direct source execution tests the actual __main__ boundary. Mock the OS
    # read gates, not a successful host observation, so no physical root is
    # touched even when this regression is run on an older source tree.
    with patch.object(module.os, "open", side_effect=AssertionError("host read")) as opener, \
         patch.object(module.os, "statvfs", side_effect=AssertionError("host mount read")) as mount:
        with pytest.raises(SystemExit) as stopped:
            runpy.run_path(str(ROOT / "scripts" / (QUEUE_MODULE + ".py")),
                           run_name="__main__")
        assert stopped.value.code == 2
        opener.assert_not_called()
        mount.assert_not_called()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["state"] == "NO_VERIFICADO"
    assert receipt["reason"] == "RETIRED_HOST_ENTRYPOINT"
    assert receipt["mutations"] == 0
    assert receipt["provider_gets"] == 0


def test_old_queue_reader_requires_explicit_fixture_source():
    module = import_module("scripts." + QUEUE_MODULE)
    with patch.object(module, "_provenance", side_effect=AssertionError("implicit source read")) as source:
        with pytest.raises(TypeError):
            module.inspect()
        source.assert_not_called()


@pytest.mark.parametrize("module_name", MODULES)
def test_offhost_sanitize_dispatch_preserves_exact_decoder(module_name,
                                                           monkeypatch, capsys):
    module = import_module("scripts." + module_name)
    _request(monkeypatch)
    # This rejected receipt must continue using the same bounded sanitizer,
    # rather than the retired direct-host dispatcher.
    raw = '{"unverified_receipt":"not-authority"}'
    if module_name == MODULES[0]:
        expected = module.sanitize(raw, {
            "expected_previous_deploy_sha": REQUEST["RC6_RO_PREVIOUS_SHA"],
            "failed_deploy_sha": REQUEST["RC6_RO_FAILED_DEPLOY_SHA"],
            "failed_candidate_sha": REQUEST["RC6_RO_FAILED_CANDIDATE_SHA"],
            "failed_expected_image_id": REQUEST["RC6_RO_FAILED_IMAGE_ID"],
            "failed_run_id": REQUEST["RC6_RO_FAILED_RUN_ID"],
        })
    else:
        expected = module.sanitize(raw, REQUEST["RC6_RO_PREVIOUS_SHA"],
                                   REQUEST["RC6_RO_FAILED_DEPLOY_SHA"],
                                   REQUEST["RC6_RO_FAILED_CANDIDATE_SHA"])
    monkeypatch.setattr(sys, "argv", [module_name, "--sanitize"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    with patch.object(module, "observe", side_effect=AssertionError("host read")) as host:
        assert module.main() == 2
        host.assert_not_called()
    assert json.loads(capsys.readouterr().out) == expected
    assert expected["state"] == "NO_VERIFICADO"


# This is a narrow, source-level negative control. The four old diagnostic
# libraries still have useful offhost tests, but no application, host unit or
# workflow may acquire a new caller. Match their explicit module identities,
# not unrelated test selectors or generic references to historical incidents.
# It is not a proof about dynamically constructed names or installed runtime.
_RETIRED_INCIDENT_IDENTITIES = (QUEUE_MODULE, *MODULES)
_RETIRED_INCIDENT_REFERENCE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    + "|".join(map(re.escape, _RETIRED_INCIDENT_IDENTITIES))
    + r")(?![A-Za-z0-9_])"
)
_CALLER_SOURCE_SUFFIXES = frozenset({
    ".py", ".pyi", ".sh", ".bash", ".ps1", ".yml", ".yaml", ".json",
    ".toml", ".ini", ".cfg", ".conf", ".service", ".timer", ".socket",
    ".path", ".env", ".c", ".h", ".js", ".mjs", ".ts", ".html", ".sql",
})
_CALLER_SOURCE_NAMES = frozenset({"Dockerfile", "Containerfile", "Makefile", ".env.example"})
# These directories are excluded from the materialized image by .dockerignore.
# Never apply this filesystem-walk pruning to the tracked checkout inventory.
_NON_IMAGE_ROOTS = frozenset({
    ".git", ".venv", "venv", ".pytest_cache", ".hypothesis", "htmlcov",
    "data", "sre_vector_db", "model_cache", ".secrets",
})


def _incident_caller_source_paths(root):
    if (root / ".git").exists():
        raw = subprocess.check_output(
            ["git", "-C", str(root), "ls-files", "-z"], timeout=15,
        )
        return tuple(Path(os.fsdecode(value)) for value in raw.split(b"\0") if value)
    # The governed application image copies repository source but not .git.
    # Scan that materialized source instead of skipping a missing Git index.
    paths = []
    def raise_walk_error(error):
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=raise_walk_error):
        directory = Path(directory)
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and
                         (directory != root or d not in _NON_IMAGE_ROOTS))
        paths.extend((directory / name).relative_to(root) for name in files)
    return tuple(paths)


def _incident_caller_source(relative):
    if relative.parts[0] == "tests":
        return False
    # Markdown/archive bytes are out of scope, but executable and JSON
    # configuration under docs is not granted a directory-wide exemption.
    return (relative.suffix.lower() in _CALLER_SOURCE_SUFFIXES or
            relative.name in _CALLER_SOURCE_NAMES or
            (not relative.suffix and relative.parts[0] in {"scripts", "systemd", "deploy"}))


def _retired_incident_callers(root, paths):
    hits = []
    scanned = 0
    for relative in sorted(set(paths)):
        if not _incident_caller_source(relative):
            continue
        source = root / relative
        assert not source.is_symlink() and source.is_file(), (
            "RETIRED_INCIDENT_CALLER_SOURCE_INVALID", relative.as_posix(),
        )
        scanned += 1
        # Permit an owning module to identify itself, not other retired modules
        # or a duplicate copy of its identity elsewhere. No whole-file waiver
        # for control code or manifests containing historical test selectors.
        owner = next((name for name in _RETIRED_INCIDENT_IDENTITIES
                      if relative == Path("scripts") / (name + ".py")), None)
        references = set(_RETIRED_INCIDENT_REFERENCE.findall(relative.as_posix()))
        references.update(_RETIRED_INCIDENT_REFERENCE.findall(source.read_text(encoding="utf-8")))
        references.discard(owner)
        hits.extend((relative.as_posix(), name) for name in sorted(references))
    return hits, scanned


def _assert_no_retired_incident_callers(root, paths):
    hits, scanned = _retired_incident_callers(root, paths)
    assert scanned, "RETIRED_INCIDENT_CALLER_SOURCE_EMPTY"
    assert not hits, ("RETIRED_INCIDENT_CALLER", hits)


def test_retired_incident_callers_absent_from_current_source():
    paths = _incident_caller_source_paths(ROOT)
    # Both a Git checkout and the materialized application source must include
    # these execution surfaces. An empty or partial source is not a clean scan.
    assert {Path("bv_paper_runtime.py"), Path("scripts/porota_rootless_host.py"),
            Path(".github/workflows/porota-predeploy-v2.yml")} <= set(paths)
    _assert_no_retired_incident_callers(ROOT, paths)


@pytest.mark.parametrize("module_name", _RETIRED_INCIDENT_IDENTITIES)
@pytest.mark.parametrize("path,body", [
    ("runtime/producer.py", "from scripts import {name}\n"),
    (".github/workflows/reintroduced.yml", "run: python scripts/{name}.py --host\n"),
    ("systemd/porota-old.service", "ExecStart=python -m scripts.{name}\n"),
    ("ops/policy/active.json", '{{"command":"python -m scripts.{name}"}}\n'),
    ("alternate/{name}.py", "# duplicated module identity\n"),
])
def test_retired_incident_caller_mutant_fails_closed(tmp_path, module_name, path, body):
    path = path.format(name=module_name)
    relative = Path(path)
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text(body.format(name=module_name), encoding="utf-8")
    # Exercise the image-style inventory without a Git checkout and show the
    # actual assertion that would fail a future source containing this caller.
    assert not (tmp_path / ".git").exists()
    with pytest.raises(AssertionError, match="RETIRED_INCIDENT_CALLER"):
        _assert_no_retired_incident_callers(tmp_path, _incident_caller_source_paths(tmp_path))
    assert _retired_incident_callers(tmp_path, [relative]) == ([(path, module_name)], 1)


def test_retired_incident_caller_fixture_and_selector_boundary(tmp_path):
    owner = Path("scripts") / (QUEUE_MODULE + ".py")
    fixture = Path("tests") / ("test_" + QUEUE_MODULE + ".py")
    history = Path("docs/audit/incident.md")
    control = Path("scripts/current_ci_scope.py")
    contents = {
        owner: "IDENTITY = '" + QUEUE_MODULE + "'\n",
        fixture: "from scripts import " + QUEUE_MODULE + "\n",
        history: json.dumps({"historical_script": QUEUE_MODULE}),
        control: "SELECTOR = 'tests/test_" + QUEUE_MODULE + ".py::test_example'\n",
    }
    for relative, body in contents.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    _assert_no_retired_incident_callers(tmp_path, _incident_caller_source_paths(tmp_path))
    # A historical test selector does not exempt the entire control module,
    # nor does the owner of one diagnostic acquire authority over another.
    with (tmp_path / control).open("a", encoding="utf-8") as stream:
        stream.write("from scripts import " + QUEUE_MODULE + "\n")
    with (tmp_path / owner).open("a", encoding="utf-8") as stream:
        stream.write("from scripts import " + MODULES[0] + "\n")
    assert _retired_incident_callers(tmp_path, _incident_caller_source_paths(tmp_path)) == (
        [(control.as_posix(), QUEUE_MODULE), (owner.as_posix(), MODULES[0])], 2,
    )

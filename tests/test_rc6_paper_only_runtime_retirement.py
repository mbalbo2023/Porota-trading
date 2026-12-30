"""Permanent defense: no new Shadow ownership or silent history destruction."""
import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import porota_rootless_host as host
from scripts.rc6_retired_runtime_custody import inventory
from scripts.rc6_compose_contract_guard import assert_repository_split_contract


def test_new_runtime_has_only_two_roles_and_no_analytical_children():
    new = {"runtime_topology": host.PAPER_RUNTIME_TOPOLOGY}
    # Historical predecessor parsing remains, but the unused process probe
    # must not be reintroduced as a new runtime admission requirement.
    assert not hasattr(host, "observe_shadow_process")
    assert host.runtime_roles(new) == ("dashboard", "observer")
    assert host.runtime_roles({"shadow_isolated": True}) == ("dashboard", "observer", "shadow")
    assert set(host.controller_roles("IOL_REST", paper_only=True)) == {
        "iol_gateway", "scanner", "paper_operational_selector", "exit_reader",
        "notifications", "candles", "intraday_scalping", "caucion_cash_sweep"}
    with pytest.raises(host.Hold, match="RUNTIME_TOPOLOGY_INVALID"):
        host.runtime_roles(dict(new, shadow_isolated=True))
    with pytest.raises(host.Hold, match="RUNTIME_TOPOLOGY_INVALID"):
        host.runtime_roles({"runtime_topology": "other"})


def test_source_composition_guard_and_retired_cli_denial():
    assert_repository_split_contract()
    for option in ("--dynamic-shadow-worker", "--performance-worker"):
        result = subprocess.run([sys.executable, "bv_paper_runtime.py", option],
                                capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert "Argumentos desconocidos del runtime paper" in result.stderr


def test_new_resource_proof_rejects_shadow_and_equal_cpu_weights():
    profiles = {role: {"cpu_max": "max 100000", "memory_max": "max", "cpu_weight": weight}
                for role, weight in (("observer", 100), ("dashboard", 50))}
    host.validate_resource_evidence(profiles, paper_only=True)
    with pytest.raises(host.Hold, match="RUNTIME_RESOURCE_EVIDENCE"):
        host.validate_resource_evidence(dict(profiles, shadow=profiles["dashboard"]), paper_only=True)
    profiles["dashboard"]["cpu_weight"] = 100
    with pytest.raises(host.Hold, match="RUNTIME_EFFECTIVE_CPU_WEIGHTS"):
        host.validate_resource_evidence(profiles, paper_only=True)


def fixture(tmp_path):
    database = tmp_path / "data" / "paper_v17" / "observer_v17.db"
    directory = database.parent / "artifacts" / database.name / "dynamic-shadow"
    directory.mkdir(parents=True)
    archive = tmp_path / "data" / "deploy" / "rc6-failed-cold-fixture"
    archive.mkdir(parents=True)
    database.write_bytes(b"PAPER")
    (directory / "report.json").write_bytes(b"historical")
    (archive / "pack").write_bytes(b"pack")
    Path(str(database) + ".performance.sqlite-wal").write_bytes(b"old WAL")
    return database, directory, archive


def test_retirement_history_read_only_and_byte_exact(tmp_path):
    database, directory, archive = fixture(tmp_path)
    files = list(tmp_path.rglob("*"))
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest()
              for path in files if path.is_file()}
    result = inventory(database)
    assert result["schema"] == "rc6.retired-history.v3"
    assert result["cold2_archive_policy"] == "DECOMMISSIONED_OUT_OF_SCOPE"
    assert result["files"] == 2 and result["bytes"] == 17
    assert result == inventory(database)
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files if path.is_file()} == before
    assert list(tmp_path.rglob("*")) == files
    (directory / "report.json").write_bytes(b"historicaL")
    assert inventory(database)["inventory_sha256"] != result["inventory_sha256"]
    (directory / "report.json").write_bytes(b"historical")
    (archive / "pack").rename(archive / "renamed")
    assert inventory(database) == result


def test_retirement_inventory_rejects_alias_and_budget(tmp_path):
    database, directory, _ = fixture(tmp_path)
    (directory / "linked").symlink_to(database)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_PATH_INVALID"):
        inventory(database)
    (directory / "linked").unlink()
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_bytes=2)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_entries=1)

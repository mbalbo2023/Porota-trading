"""The obsolete retention task must HOLD before importing the retired motor."""
import builtins
from pathlib import Path
import sys

import pytest

import az_maintenance_job as maintenance

REASON = "RC6_RETENTION_PHYSICAL_PURGE_BLOCKED_PIN_PIT_UNVERIFIED"


def test_legacy_retention_rejects_before_retired_motor_import(monkeypatch, tmp_path, caplog):
    original_import = builtins.__import__
    attempted = []
    def guarded_import(name, *args, **kwargs):
        if name.split(".")[0] == "j_main":
            attempted.append(name)
            raise AssertionError("retired motor import attempted")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.delitem(sys.modules, "j_main", raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match=REASON):
        maintenance.run("data_retention")
    assert maintenance.main(["data_retention"]) == 1
    assert REASON in caplog.text
    assert attempted == []
    assert "j_main" not in sys.modules
    assert list(Path.cwd().iterdir()) == []

"""Negative authority contract for the withdrawn HF2 host deployment path.

The legacy package remains source evidence in Git; it must not be imported,
called from the current control plane, or escape into the release checkout.
"""
from importlib.util import find_spec
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = "v17_rc3_hf2_deploy"
RETIRED_PATHS = (
    ROOT / "scripts" / f"{MODULE}.py",
    ROOT / "tests" / "test_deploy_rc3_hf2.py",
)


def test_obsolete_host_deployer_and_its_rollback_contract_are_absent():
    for path in RETIRED_PATHS:
        # A dangling symlink is a remaining source path, too.
        assert not path.exists() and not path.is_symlink(), str(path.relative_to(ROOT))
    assert find_spec(f"scripts.{MODULE}") is None


def test_current_control_planes_do_not_reference_obsolete_host_deployer():
    roots = (
        ROOT / ".github",
        ROOT / "systemd",
        ROOT / "deploy",
        ROOT / "ops" / "systemd",
        ROOT / "scripts",
    )
    suffixes = {".py", ".sh", ".yml", ".yaml", ".json", ".service", ".timer", ".conf"}
    candidates = [
        path for base in roots for path in base.rglob("*")
        if path.is_file() and path.suffix in suffixes
    ] + [
        path for path in ROOT.iterdir()
        if path.is_file() and (path.suffix in suffixes or path.name == "Dockerfile")
    ]
    # Historic package manifests describe, rather than invoke, the old script.
    evidence = {"HF5_EXPORT_MANIFEST.json", "RC4_PACKAGE_MANIFEST.json"}
    hits = [
        str(path.relative_to(ROOT)) for path in candidates
        if path.parent != ROOT or path.name not in evidence
        if MODULE in path.read_text(encoding="utf-8")
    ]
    assert hits == []

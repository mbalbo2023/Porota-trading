"""The historical HF6 host writer is not an RC6 deployment entrypoint."""
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LEGACY = Path("scripts/v17_rc3_hf6_deploy.py")
# Source markers are specific to the withdrawn local HF5-to-HF6 transaction,
# not generic Docker or Deploy V2 operations. A plain rename is insufficient.
FINGERPRINTS = (
    b"v17_rc3_hf6_deploy",
    b"BASE_HF5_PAYLOAD_SHA256",
    b"base_hf5_payload_sha256",
)
TRANSACTION = (b"activate_candidate(candidate, repo)", b"persist_source(repo, extracted, manifest)")
SOURCE_SUFFIXES = {"", ".py", ".sh", ".bash", ".yml", ".yaml", ".json", ".service", ".timer", ".toml"}
SOURCE_DIRS = ("scripts", "deploy", "ops", "systemd", ".github")


def _retired_writers(root):
    # The product image has no .git; inspect its actual executable/config
    # surface, not inert manifests or archived evidence in docs/tests.
    paths = [path for path in root.iterdir() if path.is_file()]
    dirs = [root / name for name in SOURCE_DIRS]
    dirs.extend(path for path in root.glob("rc6_*") if path.is_dir())
    for directory in dirs:
        paths.extend(path for path in directory.rglob("*") if path.is_file())
    findings = set()
    if (root / LEGACY).exists() or (root / LEGACY).is_symlink():
        findings.add(LEGACY.as_posix())
    for path in paths:
        if path.suffix not in SOURCE_SUFFIXES:
            continue
        # Top-level JSON manifests preserve history and are not launchers.
        if path.parent == root and path.name in {"HF6_EXPORT_MANIFEST.json", "RC4_PACKAGE_MANIFEST.json"}:
            continue
        raw = path.read_bytes()
        if (any(marker in raw for marker in FINGERPRINTS)
                or all(marker in raw for marker in TRANSACTION)):
            findings.add(path.relative_to(root).as_posix())
    return sorted(findings)


def test_old_manual_host_writer_is_absent_from_rc6_source():
    assert _retired_writers(ROOT) == []


@pytest.mark.parametrize(("path", "source"), [
    (LEGACY, b"# restored original route\n"),
    (Path("scripts/ops/recovery.py"), b"BASE_HF5_PAYLOAD_SHA256 = 'historical'\n"),
    (Path("deploy/recovery"), b"activate_candidate(candidate, repo)\npersist_source(repo, extracted, manifest)\n"),
    (Path(".github/workflows/recovery.yml"), b"run: python scripts/v17_rc3_hf6_deploy.py\n"),
    (Path("systemd/recovery.service"), b"ExecStart=/opt/scripts/v17_rc3_hf6_deploy.py\n"),
])
def test_reintroduction_or_substitution_is_detected(tmp_path, path, source):
    candidate = tmp_path / path
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(source)
    assert _retired_writers(tmp_path) == [path.as_posix()]


def test_historical_manifest_provenance_is_not_a_launch_route(tmp_path):
    for name in ("HF6_EXPORT_MANIFEST.json", "RC4_PACKAGE_MANIFEST.json"):
        (tmp_path / name).write_bytes(b'{"path":"scripts/v17_rc3_hf6_deploy.py"}')
    assert _retired_writers(tmp_path) == []

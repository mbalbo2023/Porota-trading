"""Retired probe source is offhost fixture material, not deployable authority."""
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from scripts import porota_build_deploy_bundle_v2 as bundle
from scripts import porota_validate_deploy_artifact as artifact

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / artifact.RETIRED_PPI_PROBE_ARCHIVE
PINS = {
    "scripts/build_v17_ppi_probe.py": (
        "861feb679763dec349a369f37a040db61ddad9c9",
        "e4261b23e8b41202c2063d4b532e607a053628cebe661e2fa40556957f8a8dea"),
    "scripts/v17_ppi_public_probe.py": (
        "e20f8976c8ae351eeeff4c04efd231e26fd9e399",
        "e44e0125bf673083f229ecf7a2683b90bc9d0ab26e62bfd10b88c00337dceb7b"),
}


def test_archive_pins_and_sources_unchanged_and_excluded_from_product_bundle():
    manifest = json.loads((ARCHIVE / "manifest.json").read_text())
    assert manifest == {
        "schema": "porota.retired-ppi-probe-source.v1",
        "source_sha": "f7cdd37b0c8d73d7ad56a4572742714acb1141d3",
        "operational_authority": False,
        "execution_scope": "OFFHOST_MOCKED_QA_ONLY",
        "sources": {name: {"git_blob": blob, "sha256": digest} for name, (blob, digest) in PINS.items()},
    }
    tracked = set(bundle.tracked_files(ROOT))
    selected = set(bundle.select_bundle_paths(sorted(tracked)))
    assert artifact.RETIRED_PPI_PROBE_RUNTIME_PATHS == PINS.keys()
    for path, (blob, digest) in PINS.items():
        source = ARCHIVE / path
        archived_rel = source.relative_to(ROOT).as_posix()
        content = source.read_bytes()
        assert not source.is_symlink()
        assert hashlib.sha256(content).hexdigest() == digest
        assert hashlib.sha1(b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest() == blob
        assert path not in tracked and not (ROOT / path).exists()
        assert archived_rel in tracked and archived_rel not in selected
    assert not any(p.startswith(artifact.RETIRED_PPI_PROBE_ARCHIVE) for p in selected)
    assert "tests/fixtures/archive/" in (ROOT / ".dockerignore").read_text().splitlines()
    workflow = (ROOT / ".github/workflows/porota-predeploy-v2.yml").read_text()
    assert "src=$PWD/tests/fixtures/archive,dst=/app/tests/fixtures/archive,readonly" in workflow


@pytest.mark.parametrize("path", sorted(PINS))
def test_source_bundle_rejects_reintroduced_runtime_entrypoint(path):
    with pytest.raises(ValueError, match="RETIRED_PPI_PROBE_SOURCE_REINTRODUCED"):
        bundle.select_bundle_paths(["other.py", path])


@pytest.mark.parametrize("path", [*sorted(PINS),
    "tests/fixtures/archive/ppi_probe_v17/scripts/v17_ppi_public_probe.py"])
def test_physical_artifact_rejects_retired_probe_even_if_tracked(tmp_path, path):
    repo, image = tmp_path/"repo", tmp_path/"image"
    repo.mkdir(); image.mkdir()
    for root in (repo, image):
        (root / "ok.py").write_text("x = 1\n")
        item = root / path
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("x = 1\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=t@example.invalid",
                    "commit", "-qm", "fixture"], check=True)
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    preflight = artifact.validate(repo, image, ["ok.py"])
    provenance = artifact.exact_git_image_bytes(repo, image, sha)
    assert preflight["status"] == provenance["status"] == "FAILED"
    assert preflight["retired_ppi_probe_artifact_paths"] == provenance["retired_ppi_probe_artifact_paths"] == [path]


def test_artifact_without_retired_probe_passes(tmp_path):
    (tmp_path / "ok.py").write_text("x = 1\n")
    result = artifact.validate(tmp_path, tmp_path, ["ok.py"])
    assert result["status"] == "GREEN" and result["retired_ppi_probe_artifact_paths"] == []

"""OFFHOST-only archive manifest and isolated overlay checks (no SDK execution)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import porota_dependency_wheelhouse as wheelhouse


ARCHIVE = Path(__file__).resolve().parent
ROOT = ARCHIVE.parents[2]
LOCK = ARCHIVE / "requirements.archive.lock.txt"
MANIFEST = ARCHIVE / "requirements.archive.cp312-linux-amd64.json"


class ArchiveDependencyManifestTest(TestCase):
    def test_archive_has_only_two_wheel_outputs_and_exact_ancestor_build_support(self):
        archive = wheelhouse.manifest(LOCK, MANIFEST, "archive")
        runtime = wheelhouse.manifest(ROOT / "requirements.lock.txt", ROOT / "requirements.lock.cp312-linux-amd64.json")
        self.assertEqual(set(archive["archive"]), {"ppi-client", "signalrcoreppi"})
        self.assertTrue(set(archive["archive"]).isdisjoint(runtime["runtime"]))
        self.assertEqual(archive["qualification_ancestor"], runtime["qualification_ancestor"])
        self.assertEqual(archive["qualification_ancestor"]["runtime_count"],
                         len(runtime["runtime"]) + len(archive["archive"]))
        self.assertEqual({name: runtime["runtime"][name] for name in archive["build_support"]},
                         archive["build_support"])
        self.assertEqual(len(wheelhouse._input_records(archive, "archive")), 5)
        self.assertNotIn("runtime", archive)
        with self.assertRaisesRegex(AssertionError, "DEPENDENCY_PROFILE_MISMATCH"):
            wheelhouse.manifest(LOCK, MANIFEST)
        with TemporaryDirectory() as tmp:
            altered = json.loads(MANIFEST.read_text())
            altered["build_support"]["setuptools"]["sha256"] = "a" * 64
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps(altered))
            with self.assertRaises(AssertionError):
                wheelhouse.manifest(LOCK, bad, "archive")

    def test_archive_overlay_verification_is_explicit_and_never_imports_sdk(self):
        with TemporaryDirectory() as tmp:
            overlay = Path(tmp)
            # Minimal package metadata and modules: verification must use the
            # explicit target, not import these modules or affect sys.path.
            for name, version in wheelhouse.ARCHIVE_PINS.items():
                dist = overlay / f"{name.replace('-', '_')}-{version}.dist-info"
                dist.mkdir()
                (dist / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n\n")
            for module in ("ppi_client", "signalrcore"):
                package = overlay / module
                package.mkdir()
                (package / "__init__.py").write_text("raise AssertionError('SDK must not be imported')\n")
            wheelhouse.verify_archive(LOCK, overlay)
            (overlay / "untrusted.pth").write_text("raise AssertionError('path injection')\n")
            with self.assertRaisesRegex(AssertionError, "ARCHIVE_OVERLAY_PATH_INJECTION"):
                wheelhouse.verify_archive(LOCK, overlay)

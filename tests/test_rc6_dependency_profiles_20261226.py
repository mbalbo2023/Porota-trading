"""Runtime package profile guard; no network, SDK import or archive overlay."""
import importlib.metadata
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from scripts import porota_dependency_wheelhouse as wheelhouse


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements.lock.txt"
MANIFEST = ROOT / "requirements.lock.cp312-linux-amd64.json"


class RuntimeDependencyProfileTest(TestCase):
    def test_actual_runtime_manifest_has_139_pins_and_no_retired_sdk_or_graph(self):
        receipt = wheelhouse.manifest(LOCK, MANIFEST)
        records = receipt["runtime"]
        self.assertEqual(len(records), 139)
        self.assertTrue(wheelhouse.ARCHIVE_NAMES.isdisjoint(records))
        self.assertTrue(wheelhouse.RETIRED_GRAPH_NAMES.isdisjoint(records))
        self.assertEqual(receipt["qualification_ancestor"], wheelhouse.QUALIFICATION_ANCESTOR)
        self.assertNotIn("qualification_artifact_id", receipt)
        self.assertNotIn("archive", receipt)
        self.assertNotIn("build_support", receipt)
        self.assertEqual(len(wheelhouse._input_records(receipt, "runtime")), 140)
        self.assertEqual({name for name, r in records.items() if r["kind"] != "wheel"}, {"ta", "msgpack"})

    def test_runtime_rejects_cross_profile_or_archive_inputs_even_if_count_matches(self):
        with self.assertRaisesRegex(AssertionError, "DEPENDENCY_PROFILE_MISMATCH"):
            wheelhouse.manifest(LOCK, MANIFEST, "archive")
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            altered = json.loads(MANIFEST.read_text())
            altered["archive"] = {}
            manifest = path / "manifest.json"
            manifest.write_text(json.dumps(altered))
            with self.assertRaisesRegex(AssertionError, "ARCHIVE_INPUT_IN_RUNTIME"):
                wheelhouse.manifest(LOCK, manifest)
            # Swap all archive names to keep len=139. No archive name may
            # enter runtime merely because the package count still matches.
            pins = wheelhouse.pins(LOCK)
            for name in sorted(pins)[:len(wheelhouse.ARCHIVE_PINS)]:
                del pins[name]
            pins.update(wheelhouse.ARCHIVE_PINS)
            lock = path / "lock.txt"
            lock.write_text("".join(f"{n}=={v}\n" for n, v in pins.items()))
            with self.assertRaisesRegex(AssertionError, "RUNTIME_LOCK_PROFILE_MISMATCH"):
                wheelhouse.manifest(lock, MANIFEST)

    def test_runtime_rejects_sdk_distribution_and_importable_sdk_without_metadata(self):
        def fake(name, version):
            return SimpleNamespace(metadata={"Name": name}, version=version)

        installed = [fake(n, v) for n, v in wheelhouse.pins(LOCK).items()]
        for name, version in wheelhouse.ARCHIVE_PINS.items():
            with self.subTest(distribution=name), mock.patch.object(
                    importlib.metadata, "distributions", return_value=installed + [fake(name, version)]):
                with self.assertRaisesRegex(AssertionError, "ARCHIVAL_SDK_INSTALLED_IN_RUNTIME"):
                    wheelhouse.verify_runtime(LOCK)
        for name in wheelhouse.SDK_MODULES:
            with self.subTest(module=name), mock.patch.object(
                    importlib.metadata, "distributions", return_value=installed), mock.patch.object(
                    importlib.util, "find_spec", side_effect=lambda module: object() if module == name else None):
                with self.assertRaisesRegex(AssertionError, "ARCHIVAL_SDK_IMPORTABLE_IN_RUNTIME:" + name):
                    wheelhouse.verify_runtime(LOCK)

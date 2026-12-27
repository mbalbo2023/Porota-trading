"""The approved Python migration manifest cannot admit alternate closures or source URLs."""
import copy
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import scripts.porota_dependency_wheelhouse as wheelhouse

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements.lock.txt"
MANIFEST = ROOT / "requirements.lock.cp312-linux-amd64.json"


class TestFrozenDependencyWheelhouse(unittest.TestCase):
    def test_exact_155_pin_manifest_and_protected_source_pins(self):
        d = wheelhouse.manifest(LOCK, MANIFEST)
        self.assertEqual(len(d["runtime"]), 155)
        self.assertEqual(d["runtime"]["ppi-client"]["version"], "1.3.0")
        self.assertEqual(d["runtime"]["signalrcoreppi"]["version"], "0.9.2")
        self.assertEqual(d["runtime"]["websocket-client"]["version"], "1.0.0")
        self.assertEqual(d["runtime"]["msgpack"]["version"], "1.0.2")
        self.assertEqual(d["msgpack_backend"], "msgpack.fallback")

    def test_manifest_mutation_fails_closed(self):
        original = json.loads(MANIFEST.read_text())
        variants = []
        for edit in (
            lambda d: d["runtime"]["numpy"].update(version="2.5.4"),
            lambda d: d["runtime"]["signalrcoreppi"].update(sha256="0"*64),
            lambda d: d["runtime"]["pandas"].update(url="https://somewhere.invalid/pandas.whl"),
            lambda d: d["runtime"]["msgpack"].update(kind="reviewed_pure_sdist"),
            lambda d: d["runtime"].pop("ta"),
        ):
            d=copy.deepcopy(original)
            edit(d)
            variants.append(d)
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "manifest.json"
            for d in variants:
                altered.write_text(json.dumps(d))
                with self.assertRaises((AssertionError, KeyError)):
                    wheelhouse.manifest(LOCK, altered)

    def test_archive_symlink_and_parent_escape_and_unapproved_native_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"source.tar.gz"
            for name, kind in (("src/../escape", tarfile.REGTYPE),
                               ("src/link", tarfile.SYMTYPE),
                               ("src/unapproved.c",tarfile.REGTYPE)):
                with tarfile.open(path,"w:gz") as tar:
                    member=tarfile.TarInfo(name)
                    member.type=kind
                    if kind==tarfile.SYMTYPE:
                        member.linkname="/tmp/escape"
                    else:
                        member.size=1
                    tar.addfile(member, io.BytesIO(b"x") if member.size else None)
                with self.assertRaises(AssertionError):
                    wheelhouse.check_tar(path, "reviewed_pure_sdist")

    def test_source_image_must_match_manifest_and_reference_vector(self):
        from scripts.porota_validate_deploy_artifact import is_runtime_relevant
        self.assertTrue(is_runtime_relevant("requirements.lock.cp312-linux-amd64.json"))
        self.assertTrue(is_runtime_relevant("tests/fixtures/rc6_py312_parity.json"))


if __name__ == "__main__":
    unittest.main()

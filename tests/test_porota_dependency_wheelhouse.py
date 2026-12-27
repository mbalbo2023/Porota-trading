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
ARCHIVE = ROOT / "tests/fixtures/archive"
ARCHIVE_LOCK = ARCHIVE / "requirements.archive.lock.txt"
ARCHIVE_MANIFEST = ARCHIVE / "requirements.archive.cp312-linux-amd64.json"


class TestFrozenDependencyWheelhouse(unittest.TestCase):
    def test_exact_155_pin_manifest_and_protected_source_pins(self):
        d = wheelhouse.manifest(LOCK, MANIFEST)
        archive = wheelhouse.manifest(ARCHIVE_LOCK, ARCHIVE_MANIFEST, "archive")
        runtime, historic = d["runtime"], archive["archive"]
        # Preserve the full original 155-artifact pin identity, but only 139
        # belong in production. The archived transport has no runtime authority.
        self.assertEqual(len(runtime), 139)
        self.assertEqual(len(historic), 3)
        self.assertEqual(len(set(runtime) | set(historic) | wheelhouse.RETIRED_GRAPH_NAMES), 155)
        self.assertEqual(len(wheelhouse.RETIRED_GRAPH_NAMES), 14)
        self.assertTrue(set(runtime).isdisjoint(wheelhouse.RETIRED_GRAPH_NAMES))
        self.assertTrue(set(runtime).isdisjoint(historic))
        self.assertEqual(d["qualification_ancestor"], archive["qualification_ancestor"])
        self.assertEqual(d["qualification_ancestor"]["runtime_count"], 155)
        self.assertEqual(d["qualification_ancestor"]["artifact_id"], 17481514403)
        self.assertEqual(set(historic), {"ppi-client", "signalrcoreppi", "requests-toolbelt"})
        self.assertEqual(historic["requests-toolbelt"]["sha256"], wheelhouse.ARCHIVE_WHEELS["requests-toolbelt"][1])
        self.assertEqual(historic["ppi-client"]["version"], "1.3.0")
        self.assertEqual(historic["ppi-client"]["sha256"], "a930f7f4cc2531515c4e101c467126bf78d905880475b558ab1444461025d3eb")
        self.assertEqual(historic["signalrcoreppi"]["version"], "0.9.2")
        self.assertEqual(historic["signalrcoreppi"]["sha256"], "d3968eefac13f1c55313987cd77d4633cd2518efe8b341349e8ae8becc6bd091")
        self.assertEqual(runtime["websocket-client"]["version"], "1.0.0")
        self.assertEqual(runtime["msgpack"]["version"], "1.0.2")
        self.assertEqual(runtime["msgpack"]["sha256"], "fae04496f5bc150eefad4e9571d1a76c55d021325dcd484ce45065ebbdd00984")
        self.assertEqual(d["msgpack_backend"], "msgpack.fallback")
        self.assertEqual(archive["msgpack_backend"], "msgpack.fallback")
        self.assertEqual({name for name, row in runtime.items() if row["kind"] != "wheel"}, {"ta", "msgpack"})
        self.assertEqual({name for name, row in historic.items() if row["kind"] != "wheel"}, {"ppi-client", "signalrcoreppi"})

    def test_manifest_mutation_fails_closed(self):
        original = json.loads(MANIFEST.read_text())
        archive = json.loads(ARCHIVE_MANIFEST.read_text())
        def reinsert_retired(d):
            # Count alone cannot authorize a retired runtime source.
            del d["runtime"]["ta"]
            d["runtime"]["signalrcoreppi"] = copy.deepcopy(archive["archive"]["signalrcoreppi"])

        runtime_edits = (
            lambda d: d["runtime"]["numpy"].update(version="2.5.4"),
            lambda d: d["runtime"]["ta"].update(sha256="0"*64),
            lambda d: d["runtime"]["pandas"].update(url="https://somewhere.invalid/pandas.whl"),
            lambda d: d["runtime"]["msgpack"].update(kind="reviewed_pure_sdist"),
            lambda d: d["runtime"].pop("ta"),
            reinsert_retired,
            lambda d: d["qualification_ancestor"].update(runtime_count=153),
        )
        archive_edits = (
            # Preserve the exact original attack on the retired source pin.
            lambda d: d["archive"]["signalrcoreppi"].update(sha256="0"*64),
            lambda d: d["archive"]["ppi-client"].update(sha256="0"*64),
            lambda d: d["archive"]["signalrcoreppi"].update(url="https://somewhere.invalid/source.tar.gz"),
            lambda d: d["archive"].pop("ppi-client"),
            lambda d: d["archive"]["requests-toolbelt"].update(sha256="0"*64),
            lambda d: d["archive"].pop("requests-toolbelt"),
            lambda d: d["qualification_ancestor"].update(runtime_count=153),
        )
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "manifest.json"
            for profile, lock, base, edits in (
                    ("runtime", LOCK, original, runtime_edits),
                    ("archive", ARCHIVE_LOCK, archive, archive_edits)):
                for index, edit in enumerate(edits):
                    with self.subTest(profile=profile, mutation=index):
                        d = copy.deepcopy(base)
                        edit(d)
                        altered.write_text(json.dumps(d))
                        with self.assertRaises((AssertionError, KeyError)):
                            wheelhouse.manifest(lock, altered, profile)
            with self.assertRaisesRegex(AssertionError, "DEPENDENCY_PROFILE_MISMATCH"):
                wheelhouse.manifest(ARCHIVE_LOCK, ARCHIVE_MANIFEST)
            with self.assertRaisesRegex(AssertionError, "DEPENDENCY_PROFILE_MISMATCH"):
                wheelhouse.manifest(LOCK, MANIFEST, "archive")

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
        self.assertFalse(is_runtime_relevant("tests/fixtures/archive/requirements.archive.lock.txt"))
        self.assertFalse(is_runtime_relevant("tests/fixtures/archive/requirements.archive.cp312-linux-amd64.json"))


if __name__ == "__main__":
    unittest.main()

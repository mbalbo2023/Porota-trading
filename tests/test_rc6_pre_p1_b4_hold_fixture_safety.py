"""Historical fixture overlay: production imports are not executed by the archived files."""
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import zlib
import test_rc6_workflow_authority_v3_successor as fixture_module

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests/test_rc6_workflow_authority_v3_successor.py"
ARCHIVE = ROOT / "tests/fixtures/rc6_exact_pre_p1_b4_hold_fixture_20270101.json"


class OverlaySafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dest = self.root / "repo"
        self.dest.mkdir()
        self.ns = vars(fixture_module)
        original_archive = self.ns["_PRE_P1_B4_FIXTURE"]
        self.addCleanup(setattr, fixture_module, "_PRE_P1_B4_FIXTURE", original_archive)
        self.files = tuple(self.ns["_PRE_P1_B4_FILES"])
        for name in self.files:
            path = self.dest / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"current synthetic bytes")
        self.archive = self.root / "archive.json"
        self.obj = json.loads(ARCHIVE.read_bytes())
        self.ns["_PRE_P1_B4_FIXTURE"] = self.archive

    def restore(self, obj=None, raw=None):
        self.archive.write_bytes(raw if raw is not None else json.dumps(self.obj if obj is None else obj).encode())
        self.ns["restore_exact_pre_p1_b4_fixture"](self.dest)

    def check_unchanged(self):
        for name in self.files:
            self.assertEqual((self.dest / name).read_bytes(), b"current synthetic bytes")

    def test_exact_two_members(self):
        self.restore()
        for name, (size, digest, blob) in self.ns["_PRE_P1_B4_FILES"].items():
            data = (self.dest / name).read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (size, digest))
            self.assertEqual(hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(), blob)
        self.assertEqual({str(p.relative_to(self.dest)) for p in self.dest.rglob("*") if p.is_file()}, set(self.files))

    def test_wrong_second_pin_no_first_write(self):
        self.obj["files"][self.files[1]]["sha256"] = "0" * 64
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_wrong_git_blob(self):
        self.obj["files"][self.files[1]]["git_blob"] = "0" * 40
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_extra_path(self):
        self.obj["files"]["../outside"] = {}
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_wrong_commit(self):
        self.obj["commit"] = "0" * 40
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_trailing_compressed_data(self):
        row = self.obj["files"][self.files[1]]
        row["zlib_base64"] = base64.b64encode(base64.b64decode(row["zlib_base64"]) + b"extra").decode()
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_oversized_archive(self):
        with self.assertRaises(ValueError): self.restore(raw=b" " * (256 * 1024 + 1))
        self.check_unchanged()

    def test_decompression_bound(self):
        row = self.obj["files"][self.files[1]]
        row["zlib_base64"] = base64.b64encode(zlib.compress(b"x" * (row["size"] + 10))).decode()
        with self.assertRaises(ValueError): self.restore()
        self.check_unchanged()

    def test_symlink_second_no_first_write(self):
        path = self.dest / self.files[1]
        path.unlink()
        outside = self.root / "outside"
        outside.write_bytes(b"unchanged")
        path.symlink_to(outside)
        with self.assertRaises(ValueError): self.restore()
        self.assertEqual(outside.read_bytes(), b"unchanged")
        self.assertEqual((self.dest / self.files[0]).read_bytes(), b"current synthetic bytes")

    def test_hardlink_second_no_first_write(self):
        path = self.dest / self.files[1]
        outside = self.root / "outside"
        path.unlink()
        outside.write_bytes(b"unchanged")
        os.link(outside,path)
        with self.assertRaises(ValueError): self.restore()
        self.assertEqual(outside.read_bytes(), b"unchanged")
        self.assertEqual((self.dest / self.files[0]).read_bytes(), b"current synthetic bytes")

    def test_fixture_wires_overlay_once_after_pre_v3(self):
        tree = ast.parse(SOURCE.read_bytes())
        repo = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "repo")
        calls = [n.value.func.id for n in repo.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)]
        self.assertEqual(calls.count("restore_exact_pre_p1_b4_fixture"), 1)
        self.assertEqual(calls.index("restore_exact_pre_p1_b4_fixture"), calls.index("restore_exact_pre_v3_fixture")+1)


if __name__ == "__main__":
    unittest.main()

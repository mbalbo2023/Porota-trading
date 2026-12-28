"""Private synthetic Git bundles: no remote, candidate execution or release."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_control_source_preparation as prepare

class SterileCheckout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self.bundle = self.root / "source.bundle"
        self.private = self.root / "private"
        self.private.mkdir(mode=0o700)
        self.git(self.origin, "init", "-q")
        self.git(self.origin, "config", "user.name", "Synthetic")
        self.git(self.origin, "config", "user.email", "synthetic@example.invalid")
        (self.origin / "test.py").write_text("raise AssertionError('never execute')\n")
        self.git(self.origin, "add", "test.py")
        self.git(self.origin, "commit", "-qm", "fixture")
        self.previous = self.git(self.origin, "rev-parse", "HEAD")
        (self.origin / "test.py").write_text("raise AssertionError('also never execute')\n")
        self.git(self.origin, "add", "test.py")
        self.git(self.origin, "commit", "-qm", "successor")
        self.rebundle()

    def git(self, root, *args):
        return subprocess.check_output(["/usr/bin/git", "-C", str(root), *args],
                                       text=True, stderr=subprocess.DEVNULL).strip()

    def rebundle(self, *selection):
        self.bundle.unlink(missing_ok=True)
        self.git(self.origin, "bundle", "create", str(self.bundle), *(selection or ("HEAD",)))
        self.commit = self.git(self.origin, "rev-parse", "HEAD")
        self.tree = self.git(self.origin, "rev-parse", "HEAD^{tree}")
        self.digest = hashlib.sha256(self.bundle.read_bytes()).hexdigest()

    def run_prepare(self, **delta):
        return prepare.prepare_sterile_checkout(**{
            "bundle": self.bundle, "bundle_sha256": self.digest,
            "source_sha": self.commit, "source_tree_sha": self.tree,
            "private_parent": self.private, **delta})

    def reject(self, **delta):
        with self.assertRaises(prepare.SourcePreparationHold):
            self.run_prepare(**delta)
        self.assertEqual(list(self.private.iterdir()), [])

    def test_full_bundle_detached_checkout_and_no_transport_or_authority(self):
        self.git(self.origin, "remote", "add", "origin", "https://example.invalid/repo")
        self.git(self.origin, "config", "http.https://example.invalid/.extraheader", "synthetic")
        # Even malicious ambient Git configuration may not change the target.
        with patch.dict(os.environ, {"GIT_DIR": str(self.origin / ".git"), "GIT_CONFIG_COUNT": "1",
                                    "GIT_CONFIG_KEY_0": "remote.ambient.url",
                                    "GIT_CONFIG_VALUE_0": "https://example.invalid"}):
            result = self.run_prepare()
        checkout = Path(result["local_source_root"])
        self.assertEqual(checkout.parent.parent, self.private)
        self.assertTrue((checkout / ".git").is_dir())
        self.assertFalse((checkout / ".git").is_symlink())
        self.assertEqual((checkout / ".git/HEAD").read_text().strip(), self.commit)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD^{tree}"), self.tree)
        self.assertEqual(self.git(checkout, "status", "--porcelain", "--ignored"), "")
        self.assertEqual(self.git(checkout, "remote"), "")
        self.assertEqual(self.git(checkout, "for-each-ref"), "")
        self.assertFalse((checkout / ".git/objects/info/alternates").exists())
        self.assertEqual(stat.S_IMODE(checkout.parent.stat().st_mode), 0o700)
        self.assertEqual(set(checkout.parent.iterdir()), {checkout})
        self.assertEqual(result["status"], "LOCAL_STERILE_SOURCE_CHECKOUT_MATCH_ONLY")
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        for flag in ("automatic_go", "artifact_admission", "release_authority",
                     "runtime_authority", "physical_custody_certified"):
            self.assertIs(result[flag], False)
        self.assertEqual(hashlib.sha256(self.bundle.read_bytes()).hexdigest(), self.digest)

    def test_reject_wrong_digest_commit_tree_and_input_shape(self):
        for delta in ({"bundle_sha256": "a"*64}, {"bundle_sha256": "0"*64},
                      {"source_sha": "a"*40}, {"source_tree_sha": "a"*40},
                      {"source_sha": self.tree}, {"source_sha": True}):
            with self.subTest(delta=delta):
                self.reject(**delta)

    def test_reject_partial_bundle_even_with_correct_digest(self):
        self.rebundle(f"{self.previous}..HEAD")
        self.reject()

    def test_reject_link_and_nonregular_bundle(self):
        link = self.root / "source-link.bundle"
        link.symlink_to(self.bundle)
        self.reject(bundle=link)
        self.reject(bundle=self.origin)

    def test_reject_nonprivate_scratch(self):
        self.private.chmod(0o755)
        self.reject()

    def test_reject_invalid_or_unsupported_tree_before_checkout(self):
        (self.origin / "link").symlink_to("test.py")
        self.git(self.origin, "add", "link")
        self.git(self.origin, "commit", "-qm", "unsupported symlink")
        self.rebundle()
        self.reject()

    def test_reject_non_bundle_without_leaving_checkout(self):
        self.bundle.write_bytes(b"not a bundle")
        self.digest = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        self.reject()

    def test_reject_checkout_transform_despite_clean_git_status(self):
        (self.origin / ".gitattributes").write_text("test.py text eol=crlf\n")
        self.git(self.origin, "add", ".gitattributes")
        self.git(self.origin, "commit", "-qm", "checkout transform")
        self.rebundle()
        with self.assertRaisesRegex(prepare.SourcePreparationHold,
                                    "^CONTROL_SOURCE_WORKTREE_BLOB_MISMATCH$"):
            self.run_prepare()
        self.assertEqual(list(self.private.iterdir()), [])


    def test_selected_blob_size_rejected_before_checkout(self):
        # Pin a valid compressed bundle but make the selected tree exceed
        # the tiny checkout limit. A marker verifies checkout was never called.
        calls = []
        original = prepare._git
        def observe(root, *args, **kwargs):
            calls.append(args[0])
            return original(root, *args, **kwargs)
        with patch.object(prepare, "MAX_CHECKOUT", 8), patch.object(prepare, "_git", observe):
            self.reject()
        self.assertNotIn("checkout", calls)

    def test_worktree_parent_symlink_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        secret = outside / "fixture.py"
        secret.write_text("synthetic\n")
        fake_checkout = self.root / "fake"
        fake_checkout.mkdir()
        (fake_checkout / "nested").symlink_to(outside, target_is_directory=True)
        raw = secret.read_bytes()
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        with self.assertRaises(prepare.SourcePreparationHold):
            prepare._verify_worktree_bytes(fake_checkout, {"nested/fixture.py": ("100644", blob)})


class BoundedCommand(unittest.TestCase):
    def run_bytes(self, code, maximum=256, timeout=3):
        return prepare._bounded_process([sys.executable, "-c", code],
                                        env={"PATH": "/usr/bin:/bin"},
                                        maximum=maximum, timeout=timeout,
                                        failure="SYNTHETIC_GIT_FAILURE")

    def test_bounded_exact_output_plus_stderr(self):
        self.assertEqual(self.run_bytes("import os; os.write(1,b'a'*100); os.write(2,b'b'*156)"),
                         b"a"*100)

    def test_overflow_both_streams_is_rejected_before_timeout(self):
        for fd in (1, 2):
            with self.subTest(fd=fd):
                began = time.monotonic()
                with self.assertRaisesRegex(prepare.SourcePreparationHold, "^SYNTHETIC_GIT_FAILURE$"):
                    self.run_bytes(f"import os; os.write({fd},b'x'*8192); import time; time.sleep(5)")
                self.assertLess(time.monotonic()-began, 2.5)

    def test_combined_limit_is_enforced(self):
        with self.assertRaises(prepare.SourcePreparationHold):
            self.run_bytes("import os; os.write(1,b'x'*150); os.write(2,b'y'*107)")

    def test_timeout_kills_same_session_descendant(self):
        with tempfile.TemporaryDirectory() as d:
            marker = str(Path(d)/"late")
            started = str(Path(d)/"started")
            descendant = ("import pathlib,time; "
                          f"pathlib.Path({started!r}).write_text('started'); "
                          f"time.sleep(1.2); pathlib.Path({marker!r}).write_text('late')")
            with self.assertRaises(prepare.SourcePreparationHold):
                self.run_bytes(f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{descendant!r}]); time.sleep(5)",
                               timeout=0.6)
            self.assertTrue(Path(started).is_file())
            time.sleep(1.4)
            self.assertFalse(Path(marker).exists())

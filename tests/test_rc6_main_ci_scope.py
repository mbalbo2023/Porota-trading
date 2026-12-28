"""Negative CI fixtures: a skipped or absent suite never makes main green."""
from __future__ import annotations

import copy
from contextlib import redirect_stdout
import io
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import yaml

import scripts.rc6_main_ci_scope as scope
from scripts.rc6_main_ci_scope import ScopeError, classify, run_control_tests


class MainCiScopeTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="rc6-ci-scope-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        (self.root / "AGENTS.md").touch()
        workflow = self.root / ".github/workflows/checkpoint-attestation.yml"
        workflow.parent.mkdir(parents=True)
        workflow.touch()

    def _test(self, body: str, name="test_fixture.py"):
        folder = self.root / "tests"
        folder.mkdir(exist_ok=True)
        (folder / name).write_text(body)

    def test_complete_application_and_control_tree_have_distinct_scopes(self):
        self.assertEqual(classify(self.root), "CONTROL_PLANE_ONLY")
        (self.root / "requirements.txt").touch()
        (self.root / "entrypoint.py").touch()
        self.assertEqual(classify(self.root), "APPLICATION")
        with self.assertRaisesRegex(ScopeError, "CI_CONTROL_TESTS_WRONG_SCOPE"):
            run_control_tests(self.root)

    def test_partial_application_package_is_red(self):
        (self.root / "requirements.txt").touch()
        with self.assertRaisesRegex(ScopeError, "CI_APPLICATION_PACKAGE_PARTIAL"):
            classify(self.root)

    def test_unknown_tree_cannot_be_labeled_control_plane(self):
        (self.root / "AGENTS.md").unlink()
        with self.assertRaisesRegex(ScopeError, "CI_REPOSITORY_SCOPE_UNVERIFIED"):
            classify(self.root)

    def test_no_tests_is_red_even_when_discovery_finds_zero(self):
        (self.root / "tests").mkdir()
        with self.assertRaisesRegex(ScopeError, "CI_CONTROL_TESTS_EMPTY"):
            run_control_tests(self.root)

    def test_all_skipped_is_red(self):
        self._test("import unittest\nclass T(unittest.TestCase):\n"
                   " @unittest.skip('fixture')\n def test_skip(self): pass\n")
        with self.assertRaisesRegex(
                ScopeError, "CI_CONTROL_TESTS_INCOMPLETE_OR_FAILED"):
            run_control_tests(self.root)

    def test_failure_is_red_and_real_pass_has_count(self):
        self._test("import unittest\nclass T(unittest.TestCase):\n"
                   " def test_fail(self): self.fail('fixture')\n", "test_fixture_fail.py")
        with self.assertRaisesRegex(
                ScopeError, "CI_CONTROL_TESTS_INCOMPLETE_OR_FAILED"):
            run_control_tests(self.root)
        (self.root / "tests/test_fixture_fail.py").unlink()
        self._test("import unittest\nclass T(unittest.TestCase):\n"
                   " def test_pass(self): self.assertTrue(True)\n", "test_fixture_pass.py")
        self.assertEqual(run_control_tests(self.root), 1)

    def test_pytest_function_is_counted_in_addition_to_unittest_case(self):
        self._test("import unittest\nclass T(unittest.TestCase):\n"
                   " def test_case(self): self.assertTrue(True)\n"
                   "def test_pytest_function(): assert True\n")
        self.assertEqual(run_control_tests(self.root), 2)

    def test_unittest_subtests_increase_junit_denominator_without_false_red(self):
        self._test("import unittest\nclass T(unittest.TestCase):\n"
                   " def test_subtests(self):\n"
                   "  for i in range(3):\n"
                   "   with self.subTest(i=i): self.assertTrue(True)\n")
        self.assertGreater(run_control_tests(self.root), 1)

    def test_workflow_compiles_and_tests_control_code_without_building_application(self):
        workflow = yaml.load((Path(__file__).resolve().parents[1] /
                             '.github/workflows/ci.yml').read_text(), Loader=yaml.BaseLoader)
        steps = workflow['jobs']['control-source']['steps']
        commands = [step['run'] for step in steps if 'run' in step]
        self.assertIn('python -m compileall -q scripts', commands)
        self.assertIn('python -m scripts.rc6_main_ci_scope test-control', commands)
        for step in steps:
            if 'run' in step:
                self.assertNotIn('if', step)
        source = '\n'.join(commands)
        self.assertNotIn('docker build', source)
        self.assertNotIn('docker compose', source)
        self.assertIn('application_build=NOT_APPLICABLE|runtime=NO_VERIFICADO', source)

    def test_only_first_pr_attempts_share_a_cancellable_ci_group(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
        workflow = yaml.load(workflow_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow["on"]), {"pull_request", "push", "workflow_dispatch"})
        self.assertIn("concurrency", workflow)
        policy = workflow["concurrency"]
        first_pr = ("github.event_name == 'pull_request' && "
                    "github.run_attempt == '1' && github.event.number > 0")
        self.assertEqual(policy["cancel-in-progress"], "${{ " + first_pr + " }}")
        # The PR number isolates simultaneous PRs. The distinct run prefix also
        # isolates manual reruns of an earlier SHA, pushes and dispatches.
        self.assertEqual(policy["group"],
                         "${{ github.workflow }}-${{ github.repository }}-${{ " + first_pr +
                         " && format('pr-{0}', github.event.number) || format('run-{0}', github.run_id) }}")

    def test_established_required_check_names_remain_available(self):
        workflows = Path(__file__).resolve().parents[1] / '.github/workflows'
        ci = yaml.load((workflows / 'ci.yml').read_text(), Loader=yaml.BaseLoader)
        self.assertEqual({job['name'] for job in ci['jobs'].values()}, {
            'Infrastructure preflight',
            'Repository tests / application when present',
            'Isolated source product regression (no release artifact)',
            'Independent current and historical control regression',
        })
        ownership = yaml.load((workflows / 'checkpoint-attestation.yml').read_text(),
                              Loader=yaml.BaseLoader)
        self.assertEqual({job.get('name', key) for key, job in ownership['jobs'].items()},
                         {'checkpoint-attestation'})

    def test_security_scan_rejects_tracked_secrets_without_printing_their_values(self):
        workflow = yaml.load((Path(__file__).resolve().parents[1] /
                             '.github/workflows/ci.yml').read_text(), Loader=yaml.BaseLoader)
        steps = workflow['jobs']['infrastructure']['steps']
        command = next(step['run'] for step in steps
                       if step['name'] == 'Validate repository safety')
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        source = self.root / 'fixture.py'
        source.write_text('paper_mode = "SIMULATION"\n')
        subprocess.run(['git', 'add', 'fixture.py'], cwd=self.root, check=True)

        def scan():
            return subprocess.run(['bash', '-c', command], cwd=self.root,
                                  text=True, capture_output=True, check=False)

        self.assertEqual(scan().returncode, 0)
        example = self.root / '.env.example'
        example.write_text('PAPER_MODE=SIMULATION\n')
        subprocess.run(['git', 'add', '.env.example'], cwd=self.root, check=True)
        self.assertEqual(scan().returncode, 0)
        synthetic = 'AIza' + 'A' * 25
        source.write_text('synthetic_key = ' + repr(synthetic) + '\n')
        rejected = scan()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Credential-like material detected', rejected.stdout)
        self.assertNotIn(synthetic, rejected.stdout + rejected.stderr)
        source.write_text('paper_mode = "SIMULATION"\n')
        example.write_text('SYNTHETIC_KEY=' + synthetic + '\n')
        rejected = scan()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Credential-like material detected', rejected.stdout)
        self.assertNotIn(synthetic, rejected.stdout + rejected.stderr)
        example.write_text('PAPER_MODE=SIMULATION\n')
        (self.root / 'credentials.json').write_text('{}\n')
        subprocess.run(['git', 'add', 'credentials.json'], cwd=self.root, check=True)
        rejected = scan()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Potential secret-bearing file is tracked', rejected.stdout)

    def test_control_dependency_guard_requires_all_three_exact_pins(self):
        dependency_file = self.root / ".github/requirements-control-ci.txt"
        with self.assertRaisesRegex(ScopeError, "CI_CONTROL_DEPS_MISSING"):
            scope.validate_control_deps(self.root)
        bad_files = (
            "pytest==9.1.1\nPyYAML==6.0.3\n",
            "pytest>=9.1.1\nPyYAML==6.0.3\ncryptography==50.0.2\n",
            "pytest==9.1.1\nPyYAML==6.0.3\ncryptography==50.0.2\n--trusted-host=example.net\n",
            "pytest==9.1.1\nPyYAML==6.0.3\ncryptography==50.0.1\n",
        )
        for value in bad_files:
            with self.subTest(value=value):
                dependency_file.write_text(value, encoding="utf-8")
                with self.assertRaisesRegex(ScopeError, "CI_CONTROL_DEPS_MISMATCH"):
                    scope.validate_control_deps(self.root)
        dependency_file.write_text(
            "pytest==9.1.1\nPyYAML==6.0.3\ncryptography==50.0.2\n",
            encoding="utf-8")
        self.assertEqual(scope.validate_control_deps(self.root), 3)
        allowed_text = dependency_file.read_text(encoding="utf-8")
        dependency_file.write_text(allowed_text + ("x" * 513), encoding="utf-8")
        with self.assertRaisesRegex(ScopeError, "CI_CONTROL_DEPS_MISMATCH"):
            scope.validate_control_deps(self.root)
        external = self.root / "pins-external.txt"
        external.write_text(allowed_text, encoding="utf-8")
        dependency_file.unlink()
        dependency_file.symlink_to(external)
        with self.assertRaisesRegex(ScopeError, "CI_CONTROL_DEPS_MISMATCH"):
            scope.validate_control_deps(self.root)

    def test_control_cache_is_exact_pip_lock_and_never_skips_discovered_tests(self):
        project_root = Path(__file__).resolve().parents[1]
        lockfile = project_root / '.github/requirements-control-ci.txt'
        self.assertEqual(lockfile.read_text(encoding='utf-8').splitlines(), [
            'pytest==9.1.1', 'PyYAML==6.0.3', 'cryptography==50.0.2',
        ])
        workflow = yaml.load((project_root / '.github/workflows/ci.yml').read_text(),
                             Loader=yaml.BaseLoader)
        steps = workflow['jobs']['control-source']['steps']
        by_name = {step['name']: step for step in steps}
        setup = by_name['Setup control-plane Python 3.11']
        self.assertEqual(setup['with']['cache'], 'pip')
        self.assertEqual(setup['with']['cache-dependency-path'],
                         '.github/requirements-control-ci.txt')
        self.assertEqual(by_name['Install pinned control-plane test dependencies']['run'],
                         'python -m pip install --disable-pip-version-check -r .github/requirements-control-ci.txt')
        for name in ('Validate pinned control-plane dependencies',
                     'Install pinned control-plane test dependencies',
                     'Run discovered control-plane tests'):
            self.assertNotIn('if', by_name[name])

    def test_proposed_observed_control_wheel_lock_exact_published_metadata_only(self):
        import hashlib
        import re
        from packaging.utils import parse_wheel_filename

        project_root = Path(__file__).resolve().parents[1]
        lock = project_root / ".github/requirements-control-ci-cp311-proposed.lock"
        self.assertTrue(lock.is_file() and not lock.is_symlink())
        raw = lock.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "672aeda74e3fc5ea3c02ce85f1648718f89978efe036db70b479b1a4a52a4e24")
        self.assertIn(b"state=SOURCE_HOLD_PROPOSED_PUBLISHED_HASHES_ONLY", raw)
        self.assertIn(b"actual_wheel_bytes=NO_VERIFICADO dependency_closure=NO_VERIFICADO", raw)
        self.assertIn(b"python=CPython-3.11.18 platform=linux-x86_64", raw)
        self.assertIn(b"automatic_go=false release_authority=false", raw)
        pure = {"py3-none-any"}
        manylinux_cp311 = {"cp311-cp311-manylinux2014_x86_64", "cp311-cp311-manylinux_2_17_x86_64"}
        expected = {
            "cffi": ("2.1.1", manylinux_cp311, "NOT_REPORTED"),
            "cryptography": ("50.0.2", {"cp311-abi3-manylinux_2_34_x86_64"}, "PYPI_REPORTED"),
            "iniconfig": ("2.3.1", pure, "PYPI_REPORTED"),
            "packaging": ("26.4", pure, "PYPI_REPORTED"),
            "pluggy": ("1.7.0", pure, "PYPI_REPORTED"),
            "pycparser": ("3.12", pure, "NOT_REPORTED"),
            "pygments": ("2.21.1", pure, "NOT_REPORTED"),
            "pytest": ("9.1.1", pure, "PYPI_REPORTED"),
            "pyyaml": ("6.0.3", manylinux_cp311 | {"cp311-cp311-manylinux_2_28_x86_64"}, "NOT_REPORTED"),
        }
        seen = {}
        release = None
        for line in raw.decode("ascii").splitlines():
            if line.startswith("# release="):
                self.assertIsNone(release)
                release = re.fullmatch(
                    r"# release=https://pypi\.org/project/([A-Za-z0-9_.-]+)/([0-9.]+)/ provenance=(PYPI_REPORTED|NOT_REPORTED)",
                    line)
                self.assertIsNotNone(release)
                continue
            if not line or line.startswith("#"):
                self.assertIsNone(release)
                continue
            record = re.fullmatch(r"\./wheels/([A-Za-z0-9_.-]+\.whl) --hash=sha256:([0-9a-f]{64})", line)
            self.assertIsNotNone(record)
            filename, published_hash = record.groups()
            self.assertNotEqual(published_hash, "0" * 64)
            self.assertIsNotNone(release)
            name, version, build, tags = parse_wheel_filename(filename)
            release_name, release_version, provenance = release.groups()
            self.assertEqual((release_name.lower(), release_version, build), (name, str(version), ()))
            self.assertNotIn(name, seen)
            seen[name] = (str(version), {str(tag) for tag in tags}, provenance)
            release = None
        self.assertIsNone(release)
        self.assertEqual(seen, expected)
        # Do not mistake the metadata proposal for the active dependency
        # closure or authority; the existing three roots remain unchanged.
        self.assertEqual(scope.validate_control_deps(project_root), 3)
        for workflow in (project_root / ".github/workflows").glob("*.yml"):
            self.assertNotIn(lock.name, workflow.read_text(encoding="utf-8"))


class DiffAwareScopeTests(unittest.TestCase):
    REPO = "mbalbo2023/Porota-trading"

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="rc6-ci-diff-")
        self.addCleanup(self.scratch.cleanup)
        self.repo = Path(self.scratch.name)
        self._git("init", "-q", "-b", "main")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/guide.md").write_text("old\n", encoding="utf-8")
        (self.repo / "engine.py").write_text("paper_only = True\n", encoding="utf-8")
        self._commit("baseline")
        self.base = self._git("rev-parse", "HEAD").strip()

    def _git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=RC6 Test", "-c",
             "user.email=rc6@example.invalid", *args],
            cwd=self.repo, text=True,
        )

    def _commit(self, title):
        self._git("add", "-A")
        self._git("commit", "-qm", title)
        return self._git("rev-parse", "HEAD").strip()

    def _event(self, head):
        return {
            "repository": {"full_name": self.REPO},
            "pull_request": {
                "number": 1087,
                "base": {"sha": self.base, "ref": "main",
                         "repo": {"full_name": self.REPO}},
                "head": {"sha": head,
                         "repo": {"full_name": self.REPO}},
            },
            # Untrusted authored metadata must not substitute for Git's tree diff.
            "files": [{"filename": "docs/guide.md", "status": "modified"}],
        }

    def test_changed_markdown_under_docs_is_docs_only(self):
        self.assertEqual(
            scope.classify_changed_paths([("M", "docs/user-guide.md")]),
            "DOCS_ONLY",
        )

    def test_dashboard_view_only_is_advisory_dashboard_scope(self):
        self.assertEqual(
            scope.classify_changed_paths([
                ("M", "rc6_trader_dashboard/views_analytics.py"),
                ("M", "da_dashboard_ux_hf6.py"),
            ]),
            "DASHBOARD_ONLY",
        )

    def test_sensitive_or_ambiguous_paths_must_run_full(self):
        dangerous = (
            "docs/governance/release-policy.md",
            "docs/ci/verify.py",
            ".github/workflows/ci.yml",
            "scripts/rc6_main_ci_scope.py",
            "tests/test_rc6_main_ci_scope.py",
            "AGENTS.md",
            "ops/policy/porota-policy.yaml",
            "rc6_trader_dashboard/shell.py",
            "be_paper_engine.py",
            "cg_paper_workspace.py",
            "Dockerfile",
            "requirements.lock.txt",
            "docs/../src/sneaky.md",
            "docs//duplicate.md",
            "docs/escaped\\path.md",
            "docs/line\nbreak.md",
            "/docs/absolute.md",
            "docs/.hidden.md",
            "unknown/module.py",
        )
        for path in dangerous:
            with self.subTest(path=path):
                self.assertEqual(
                    scope.classify_changed_paths([("M", path)]),
                    "FULL_REQUIRED",
                )

    def test_renames_deletions_and_new_files_never_skip_full(self):
        for status in ("R100", "D", "A", "C100", "T", "U", "X", "?"):
            with self.subTest(status=status):
                self.assertEqual(
                    scope.classify_changed_paths([(status, "docs/guide.md")]),
                    "FULL_REQUIRED",
                )

    def test_mixed_scope_empty_and_bounded_diff_fail_closed(self):
        self.assertEqual(scope.classify_changed_paths([]), "FULL_REQUIRED")
        self.assertEqual(scope.classify_changed_paths([
            ("M", "docs/guide.md"),
            ("M", "rc6_trader_dashboard/views_analytics.py"),
        ]), "FULL_REQUIRED")
        self.assertEqual(scope.classify_changed_paths(
            [("M", "docs/guide.md")] * 513,
        ), "FULL_REQUIRED")

    def test_authenticated_git_diff_takes_paths_from_git_not_pr_payload(self):
        (self.repo / "docs/guide.md").write_text("new\n", encoding="utf-8")
        doc_head = self._commit("docs change")
        self.assertEqual(scope.classify_event_diff(
            self.repo, self._event(doc_head), event_name="pull_request",
            repository=self.REPO, github_sha=doc_head,
        ), "DOCS_ONLY")
        (self.repo / "engine.py").write_text("paper_only = False\n", encoding="utf-8")
        unsafe_head = self._commit("engine change")
        self.assertEqual(scope.classify_event_diff(
            self.repo, self._event(unsafe_head), event_name="pull_request",
            repository=self.REPO, github_sha=unsafe_head,
        ), "FULL_REQUIRED")

    def test_event_identity_git_sha_and_fork_must_be_unambiguous(self):
        (self.repo / "docs/guide.md").write_text("new\n", encoding="utf-8")
        head = self._commit("docs change")
        event = self._event(head)
        def check(event_value, *, event_name="pull_request", repository=None,
                  github_sha=None):
            return scope.classify_event_diff(
                self.repo, event_value, event_name=event_name,
                repository=repository if repository is not None else self.REPO,
                github_sha=github_sha if github_sha is not None else head,
            )

        self.assertEqual(check(event), "DOCS_ONLY")
        variants = (
            ("wrong repository", ("repository", "full_name"), "somebody/repo"),
            ("forked head", ("pull_request", "head", "repo", "full_name"), "fork/repo"),
            ("wrong base", ("pull_request", "base", "ref"), "security-bypass"),
            ("invalid base sha", ("pull_request", "base", "sha"), "0" * 40),
            ("missing head", ("pull_request", "head", "sha"), "BAD;echo hacked"),
            ("nonnumeric pr number", ("pull_request", "number"), "1087"),
            ("negative pr number", ("pull_request", "number"), -3),
        )
        for description, path, value in variants:
            with self.subTest(description=description):
                altered = copy.deepcopy(event)
                node = altered
                for part in path[:-1]:
                    node = node[part]
                node[path[-1]] = value
                self.assertEqual(check(altered), "FULL_REQUIRED")
        self.assertEqual(check(event, repository="attacker/repo"), "FULL_REQUIRED")
        self.assertEqual(check(event, github_sha="not-a-sha"), "FULL_REQUIRED")
        self.assertEqual(check(event, event_name="workflow_dispatch"), "FULL_REQUIRED")

    def test_push_requires_same_after_sha_and_available_base(self):
        (self.repo / "docs/guide.md").write_text("new\n", encoding="utf-8")
        head = self._commit("docs change")
        event = {
            "repository": {"full_name": self.REPO},
            "ref": "refs/heads/main", "before": self.base,
            "after": head, "forced": False, "deleted": False,
        }
        check = lambda event_value, sha: scope.classify_event_diff(
            self.repo, event_value, event_name="push",
            repository=self.REPO, github_sha=sha)
        self.assertEqual(check(event, head), "DOCS_ONLY")
        self.assertEqual(check(event, self.base), "FULL_REQUIRED")
        event["forced"] = True
        self.assertEqual(check(event, head), "FULL_REQUIRED")
        event["forced"] = False
        event["before"] = "f" * 40
        self.assertEqual(check(event, head), "FULL_REQUIRED")

    def test_git_detects_rename_deletion_and_addition_as_full(self):
        target = self.repo / "docs/guide.md"
        target.rename(self.repo / "docs/renamed.md")
        renamed = self._commit("rename docs")
        self.assertEqual(scope.classify_event_diff(
            self.repo, self._event(renamed), event_name="pull_request",
            repository=self.REPO, github_sha=renamed), "FULL_REQUIRED")

    def test_git_detects_deletion_and_addition_as_full(self):
        (self.repo / "docs/guide.md").unlink()
        deleted = self._commit("delete docs")
        self.assertEqual(scope.classify_event_diff(
            self.repo, self._event(deleted), event_name="pull_request",
            repository=self.REPO, github_sha=deleted), "FULL_REQUIRED")

    def test_git_detects_addition_as_full(self):
        (self.repo / "docs/new.md").write_text("hello\n", encoding="utf-8")
        added = self._commit("add docs")
        self.assertEqual(scope.classify_event_diff(
            self.repo, self._event(added), event_name="pull_request",
            repository=self.REPO, github_sha=added), "FULL_REQUIRED")

    def test_diff_cli_is_fail_closed_on_missing_or_malformed_payload(self):
        def call_cli():
            with io.StringIO() as output, redirect_stdout(output):
                self.assertEqual(scope.main(["classify-diff"]), 0)
                return output.getvalue().strip()
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": ""}):
            self.assertEqual(call_cli(), "FULL_REQUIRED")
        self._git("checkout", "-qb", "feature", self.base)
        (self.repo / "docs/guide.md").write_text("new\n", encoding="utf-8")
        head = self._commit("docs change")
        self._git("checkout", "main")
        self._git("merge", "--no-ff", "-qm", "synthetic PR merge", "feature")
        merge_sha = self._git("rev-parse", "HEAD").strip()
        event_path = self.repo / "event.json"
        event_path.write_text(json.dumps(self._event(head)), encoding="utf-8")
        with mock.patch.dict(os.environ, {
            "GITHUB_EVENT_PATH": str(event_path),
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REPOSITORY": self.REPO,
            "GITHUB_SHA": merge_sha,
        }):
            with mock.patch.object(Path, "cwd", return_value=self.repo):
                self.assertEqual(call_cli(), "DOCS_ONLY")
                with mock.patch.dict(os.environ, {"GITHUB_SHA": head}):
                    self.assertEqual(call_cli(), "FULL_REQUIRED")
                tampered = self._event(self.base)
                event_path.write_text(json.dumps(tampered), encoding="utf-8")
                self.assertEqual(call_cli(), "FULL_REQUIRED")
                event_path.write_text(json.dumps(self._event(head)), encoding="utf-8")
        event_path.write_text("bad json", encoding="utf-8")
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(event_path)}):
            with mock.patch.object(Path, "cwd", return_value=self.repo):
                self.assertEqual(call_cli(), "FULL_REQUIRED")

    def test_control_ci_keeps_security_and_real_tests_in_readonly_required_contexts(self):
        source = (Path(__file__).resolve().parents[1] /
                  '.github/workflows/ci.yml').read_text(encoding='utf-8')
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        self.assertEqual(set(workflow['jobs']), {'infrastructure', 'product-source', 'control-source', 'application'})
        self.assertEqual(workflow['jobs']['application']['needs'], ['infrastructure', 'product-source', 'control-source'])
        self.assertEqual(workflow['jobs']['application']['if'], '${{ always() }}')
        self.assertEqual(workflow['jobs']['product-source']['needs'], 'infrastructure')
        self.assertEqual(workflow['jobs']['control-source']['needs'], 'infrastructure')
        steps = (workflow['jobs']['infrastructure']['steps'] + workflow['jobs']['product-source']['steps']
                 + workflow['jobs']['control-source']['steps'] + workflow['jobs']['application']['steps'])
        security = next(step for step in steps if step['name'] == 'Validate repository safety')
        self.assertNotIn('if', security)
        self.assertIn('git ls-files', security['run'])
        self.assertIn('Credential-like material detected', security['run'])
        for step in steps:
            if 'run' in step:
                parsed_bash = subprocess.run(['bash', '-n', '-c', step['run']],
                                            capture_output=True, text=True, check=False)
                self.assertEqual(parsed_bash.returncode, 0, step['name'])


class MixedHistoricalControlCustodyTests(unittest.TestCase):
    def test_exact_two_sided_bytes_without_changing_historical_selector(self):
        import hashlib
        name = "tests/test_mixed_control.py"
        node = name + "::test_historical"
        old = b"def test_historical():\n    assert True\n\ndef test_current():\n    assert False\n"
        new = old.replace(b"assert False", b"assert 1 == 1")
        digest = lambda raw: hashlib.sha256(raw).hexdigest()
        with mock.patch.object(scope, "_HISTORICAL_WORKFLOW_CASES", (node,)), \
                mock.patch.object(scope, "_MIXED_CONTROL_SOURCE_PINS", {name: (digest(old), digest(new))}):
            self.assertTrue(scope.mixed_control_bytes_match(name, new, old))
            self.assertFalse(scope.mixed_control_bytes_match(name, new + b"# extra\n", old))
            self.assertFalse(scope.mixed_control_bytes_match(name, new, old + b"# extra\n"))
            self.assertFalse(scope.mixed_control_bytes_match("other.py", new, old))
        tampered = new.replace(b"assert True", b"assert False")
        with mock.patch.object(scope, "_HISTORICAL_WORKFLOW_CASES", (node,)), \
                mock.patch.object(scope, "_MIXED_CONTROL_SOURCE_PINS", {name: (digest(old), digest(tampered))}):
            self.assertFalse(scope.mixed_control_bytes_match(name, tampered, old))

    def test_reviewed_mixed_current_control_bytes_are_exact(self):
        import hashlib
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(len(scope._MIXED_CONTROL_SOURCE_PINS), 7)
        self.assertIn("tests/test_rc6_a504_systemd_cadence_ro.py", scope._MIXED_CONTROL_SOURCE_PINS)
        for name, (old_sha, current_sha) in scope._MIXED_CONTROL_SOURCE_PINS.items():
            with self.subTest(path=name):
                self.assertNotEqual(old_sha, current_sha)
                self.assertEqual(hashlib.sha256((root / name).read_bytes()).hexdigest(), current_sha)


if __name__ == "__main__":
    unittest.main()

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
            'Observe control dependency bytes only (HOLD)',
            'Observe stock Ubuntu 26.04 runner capabilities only (HOLD)',
            'V3 exact immutable V2 and current selector witness (source only)',
            'Observe V3 legacy product routes only (HOLD)',
            'Observe V3 legacy control routes only (HOLD)',
            'Authenticate prior exact V3 route diagnostics (HOLD)',
            'Observe supplemental provisioner history only (HOLD)',
        })
        # Observations are not required release quorum inputs; the selector
        # witness is mandatory while retaining every prior required check.
        self.assertEqual(ci['jobs']['application']['needs'],
                         ['infrastructure','product-source','control-source','ancestor-boundary-v3-selector'])
        for observed in ('control-custody-observation','control-resolute-observation',
                         'ancestor-boundary-v3-product-route-diagnostic','ancestor-boundary-v3-control-route-diagnostic',
                         'ancestor-boundary-v3-prior-route-receipt','a14-provisioner-history'):
            self.assertNotIn(observed,ci['jobs']['application']['needs'])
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
        from scripts import rc6_control_ci_wheelhouse as wheelhouse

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
        rows = wheelhouse.load_proposed_lock(project_root)
        self.assertEqual(len(rows), 9)
        seen = {row["name"]: (row["version"], set(row["tags"]), row["provenance"])
                for row in rows.values()}
        self.assertEqual(seen, expected)
        # Do not mistake the metadata proposal for the active dependency
        # closure or authority; the existing three roots remain unchanged.
        self.assertEqual(scope.validate_control_deps(project_root), 3)
        for workflow in (project_root / ".github/workflows").glob("*.yml"):
            self.assertNotIn(lock.name, workflow.read_text(encoding="utf-8"))


    def _staged_control_wheel_fixture(self, defect=None):
        import hashlib
        import base64
        import re
        import stat
        import warnings
        import zipfile
        from packaging.utils import parse_wheel_filename

        root = self.root
        published = (Path(__file__).resolve().parents[1] / ".github/requirements-control-ci-cp311-proposed.lock").read_text()
        (root / "wheels").mkdir()
        lines = []
        for line in published.splitlines():
            match = re.fullmatch(r"\./wheels/([^ ]+\.whl) --hash=sha256:([0-9a-f]{64})", line)
            if match is None:
                lines.append(line)
                continue
            filename, old = match.groups()
            name, version, _, tags = parse_wheel_filename(filename)
            target = root / "wheels" / filename
            dist = f"{name.replace('-', '_')}-{version}.dist-info"
            primary = name == "pytest"
            wheel_tags = sorted(map(str, tags))
            if primary and defect == "tag":
                wheel_tags = ["cp312-cp312-manylinux_2_34_x86_64"]
            metadata_name = "wrong-name" if primary and defect == "identity" else name
            requires_python = ">=3.12" if primary and defect == "python" else ">=3.10"
            wheel = "Wheel-Version: 1.0\nGenerator: synthetic-fixture\nRoot-Is-Purelib: " + (
                "true" if all(t.abi == "none" for t in tags) else "false") + "\n"
            wheel += "".join(f"Tag: {tag}\n" for tag in wheel_tags)
            metadata = f"Metadata-Version: 2.3\nName: {metadata_name}\nVersion: {version}\nRequires-Python: {requires_python}\n\n".encode()
            if primary and defect == "metadata-bound":
                metadata += b"x" * (1024 * 1024)
            if primary and defect == "duplicate-field":
                metadata = metadata.replace(b"Name: pytest\n",b"Name: pytest\nName: pytest\n")
            members = {dist + "/METADATA": metadata, dist + "/WHEEL": wheel.encode()}
            record = []
            for path, body in members.items():
                encoded = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
                if primary and defect == "record-digest":
                    encoded = "a" * 43
                record.append(f"{path},sha256={encoded},{len(body)}\n")
            record.append(f"{dist}/RECORD,,\n")
            if primary and defect == "record-path":
                record.append("../outside,sha256=" + "a"*43 + ",1\n")
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path, body in members.items():
                    archive.writestr(path, body)
                if not (primary and defect == "missing-record"):
                    archive.writestr(dist + "/RECORD", "".join(record))
                if primary and defect == "unsafe":
                    archive.writestr("../outside", "never extracted")
                if primary and defect == "duplicate":
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        archive.writestr(dist + "/METADATA", "duplicate")
                if primary and defect == "member-symlink":
                    link=zipfile.ZipInfo("link")
                    link.create_system=3
                    link.external_attr=(stat.S_IFLNK|0o777)<<16
                    archive.writestr(link,"outside")
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            lines.append(line.replace(old, digest))
            if primary and defect == "hash":
                with target.open("ab") as stream:
                    stream.write(b"drift")
            if primary and defect == "symlink":
                target.unlink()
                target.symlink_to("/nonexistent")
        path = root / ".github/requirements-control-ci-cp311-proposed.lock"
        path.write_text("\n".join(lines) + "\n")
        if defect == "extra":
            (root / "wheels" / "extra.whl").write_bytes(b"extra")
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_staged_control_wheels_exact_bytes_metadata_only_not_install_authority(self):
        from scripts import rc6_control_ci_wheelhouse as wheelhouse
        pin = self._staged_control_wheel_fixture()
        # A synthetic fixture is never admitted by the production pin.
        with self.assertRaises(wheelhouse.WheelhouseHold):
            wheelhouse.verify_staged_control_wheels(self.root, policy_root=self.root)
        with mock.patch.object(wheelhouse, "LOCK_SHA256", pin):
            result = wheelhouse.verify_staged_control_wheels(self.root, policy_root=self.root)
        self.assertEqual(result["status"], "WHEEL_CONTENT_MATCH_ONLY")
        self.assertEqual(result["wheels_verified"], 9)
        self.assertEqual(result["dependency_closure"], "NO_VERIFICADO")
        for flag in ("automatic_go", "release_authority", "installation_verified", "physical_custody_certified"):
            self.assertIs(result[flag], False)

    def test_staged_control_wheels_reject_mutated_bytes_names_and_metadata(self):
        from scripts import rc6_control_ci_wheelhouse as wheelhouse
        for defect in ("hash", "identity", "tag", "python", "unsafe", "duplicate", "missing-record",
                       "record-digest", "record-path", "symlink", "extra", "metadata-bound",
                       "duplicate-field", "member-symlink"):
            with self.subTest(defect=defect), tempfile.TemporaryDirectory() as directory:
                self.root = Path(directory)
                (self.root / ".github").mkdir()
                pin = self._staged_control_wheel_fixture(defect)
                with mock.patch.object(wheelhouse, "LOCK_SHA256", pin), self.assertRaises(wheelhouse.WheelhouseHold):
                    wheelhouse.verify_staged_control_wheels(self.root, policy_root=self.root)
        for bound in ("MAX_WHEEL", "MAX_EXPANDED"):
            with self.subTest(bound=bound), tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory)
                (self.root/".github").mkdir()
                pin=self._staged_control_wheel_fixture()
                with mock.patch.object(wheelhouse,"LOCK_SHA256",pin), mock.patch.object(
                        wheelhouse,bound,1), self.assertRaises(wheelhouse.WheelhouseHold):
                    wheelhouse.verify_staged_control_wheels(self.root,policy_root=self.root)


    def _synthetic_public_wheel_get(self, rows, defect=None):
        from contextlib import contextmanager
        calls=[]
        bodies={filename:(self.root/"wheels"/filename).read_bytes() for filename in rows}
        paths={filename:"/packages/ab/cd/"+"e"*60+"/"+filename for filename in rows}

        class Response:
            def __init__(self,body,status=200,encoding="identity"):
                self.stream=io.BytesIO(body);self.status=status
                self.headers={"Content-Length":str(len(body)),"Content-Encoding":encoding}
            def read1(self,amount):
                return self.stream.read(amount)

        @contextmanager
        def get(host,path,accept):
            calls.append((host,path,accept))
            if host=="pypi.org":
                filename,pin=next((f,r) for f,r in rows.items()
                    if path==f"/pypi/{r['name']}/{r['version']}/json")
                entry={"filename":filename,"packagetype":"bdist_wheel","yanked":False,
                       "size":len(bodies[filename]),"digests":{"sha256":pin["sha256"]},
                       "url":"https://files.pythonhosted.org"+paths[filename]}
                release={"info":{"name":pin["name"],"version":pin["version"]},"urls":[entry]}
                if pin["name"]=="pytest":
                    if defect=="digest":entry["digests"]["sha256"]="f"*64
                    elif defect=="duplicate":release["urls"].append(copy.deepcopy(entry))
                    elif defect=="yanked":entry["yanked"]=True
                    elif defect=="size":entry["size"]=True
                    elif defect=="url":entry["url"]="https://files.pythonhosted.org.evil.example"+paths[filename]
                    elif defect=="query":entry["url"]+="?substitution=1"
                    elif defect=="version":release["info"]["version"]="9.9"
                    elif defect=="sdist":entry["packagetype"]="sdist"
                    elif defect=="filename":entry["filename"]="other.whl"
                    elif defect=="metadata-redirect":
                        yield Response(b"",status=302)
                        return
                body=json.dumps(release).encode()
                if pin["name"]=="pytest" and defect=="duplicate-json":
                    body=b'{"info":{},"info":'+json.dumps(release["info"]).encode()+b',"urls":'+json.dumps(release["urls"]).encode()+b'}'
                yield Response(body)
            else:
                assert host=="files.pythonhosted.org"
                filename=next(f for f,p in paths.items() if p==path)
                body=bodies[filename]
                if rows[filename]["name"]=="pytest" and defect=="body":body=bytes([body[0]^1])+body[1:]
                if rows[filename]["name"]=="pytest" and defect=="truncated":body=body[:-1]
                if rows[filename]["name"]=="pytest" and defect=="file-redirect":
                    yield Response(b"",status=302)
                    return
                yield Response(body,encoding="gzip" if defect=="encoding" else "identity")
        return get,calls

    def test_acquire_exact_public_wheels_content_only_synthetic(self):
        from scripts import rc6_control_ci_wheelhouse as wheelhouse
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        pin=self._staged_control_wheel_fixture()
        target=self.root/"new-stage"
        with mock.patch.object(wheelhouse,"LOCK_SHA256",pin):
            rows=wheelhouse.load_proposed_lock(self.root)
            transport,calls=self._synthetic_public_wheel_get(rows)
            with mock.patch.object(acquisition,"_get",side_effect=transport):
                result=acquisition.acquire_proposed_control_wheels(target,policy_root=self.root)
        self.assertEqual(result["status"],"ACQUIRED_WHEEL_CONTENT_MATCH_ONLY")
        self.assertEqual(result["wheels_verified"],9)
        self.assertEqual(result["dependency_closure"],"NO_VERIFICADO")
        self.assertFalse(result["installation_verified"] or result["automatic_go"] or result["release_authority"])
        self.assertEqual([h for h,_,_ in calls],["pypi.org"]*9+["files.pythonhosted.org"]*9)
        self.assertEqual({p.name for p in (target/"wheels").iterdir()},set(rows))

    def test_acquire_public_wheels_rejects_metadata_and_stream_mutants(self):
        from scripts import rc6_control_ci_wheelhouse as wheelhouse
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        for defect in ("digest","duplicate","yanked","size","url","query","version","sdist",
                       "filename","metadata-redirect","duplicate-json","body","truncated","file-redirect","encoding"):
            with self.subTest(defect=defect), tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory);(self.root/".github").mkdir()
                pin=self._staged_control_wheel_fixture()
                target=self.root/"new-stage"
                with mock.patch.object(wheelhouse,"LOCK_SHA256",pin):
                    rows=wheelhouse.load_proposed_lock(self.root)
                    transport,calls=self._synthetic_public_wheel_get(rows,defect)
                    with mock.patch.object(acquisition,"_get",side_effect=transport), self.assertRaises(wheelhouse.WheelhouseHold):
                        acquisition.acquire_proposed_control_wheels(target,policy_root=self.root)
                self.assertFalse(target.exists())
                if defect not in ("body","truncated","file-redirect","encoding"):
                    self.assertTrue(all(host=="pypi.org" for host,_,_ in calls))

    def _synthetic_private_python_fixture(self, defect=None):
        """Only synthetic data; production asset/tree hashes remain unavailable."""
        import base64
        import hashlib
        import re
        import struct
        import zipfile
        from packaging.utils import parse_wheel_filename
        self._staged_control_wheel_fixture()
        private=self.root/"private"
        private.mkdir(mode=0o700)
        runtime=private/"python"
        site=private/"site"
        runtime.mkdir()
        site.mkdir()
        elf=bytearray(120)
        elf[:16]=b"\x7fELF\x02\x01\x01"+b"\0"*9
        struct.pack_into("<HHI",elf,16,3,62,1)
        struct.pack_into("<Q",elf,32,64)
        struct.pack_into("<HHH",elf,52,64,56,1)
        native=bytes(elf)
        files={
            "bin/python3.11":native,
            "include/python3.11/patchlevel.h":b'#define PY_VERSION "3.11.18"\n',
            "lib/python3.11/os.py":b"# stdlib\n",
            "lib/python3.11/encodings/__init__.py":b"",
            "lib/python3.11/importlib/__init__.py":b"",
            "lib/python3.11/sysconfig.py":b"# stdlib\n",
            "lib/python3.11/lib-dynload/_ssl.cpython-311-x86_64-linux-gnu.so":native,
            "lib/python3.11/lib-dynload/_ctypes.cpython-311-x86_64-linux-gnu.so":native,
        }
        for name,body in files.items():
            target=runtime/name
            target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(body)
            target.chmod(0o755 if name=="bin/python3.11" else 0o644)
        (runtime/"bin/python3").symlink_to("python3.11")
        entries={}
        for path in runtime.rglob("*"):
            rel=path.relative_to(runtime).as_posix()
            if path.is_symlink():
                entries[rel]={"type":"link","target":os.readlink(path)}
            elif path.is_dir():
                entries[rel]={"type":"dir","mode":path.stat().st_mode&0o777}
            else:
                raw=path.read_bytes()
                entries[rel]={"type":"file","mode":path.stat().st_mode&0o777,"size":len(raw),
                              "sha256":hashlib.sha256(raw).hexdigest()}
        asset="1"*64
        if defect=="runtime-version":
            target=runtime/"include/python3.11/patchlevel.h"
            raw=b'#define PY_VERSION "3.11.17"\n'
            target.write_bytes(raw)
            entries["include/python3.11/patchlevel.h"].update(size=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        if defect=="runtime-elf":
            target=runtime/"bin/python3.11"
            raw=bytearray(native)
            struct.pack_into("<H",raw,18,183)
            target.write_bytes(raw)
            entries["bin/python3.11"].update(sha256=hashlib.sha256(raw).hexdigest())
        if defect=="escape-link":
            (runtime/"bin/python3").unlink()
            (runtime/"bin/python3").symlink_to("../../outside")
            entries["bin/python3"]["target"]="../../outside"
        manifest={"schema":"rc6.cp311-private-runtime-inventory.v1","python":"3.11.18",
                  "platform":"linux-x86_64","abi":"cpython-311-x86_64-linux-gnu",
                  "asset_sha256":asset,"entries":entries}
        raw_manifest=json.dumps(manifest,sort_keys=True,separators=(",",":")).encode()
        manifest_pin=hashlib.sha256(raw_manifest).hexdigest()
        expected_deps={"pytest":["iniconfig>=2","packaging>=26","pluggy>=1","pygments>=2",
                                 'tomli; python_version < "3.11"','mystery; extra == "dev"'],
                       "cryptography":["cffi>=2"],"cffi":["pycparser"]}
        lock=self.root/".github/requirements-control-ci-cp311-proposed.lock"
        text=lock.read_text()
        for filename in sorted((self.root/"wheels").iterdir()):
            name,version,_,tags=parse_wheel_filename(filename.name)
            with zipfile.ZipFile(filename) as archive:
                members={item.filename:archive.read(item) for item in archive.infolist()
                         if not item.filename.endswith("/RECORD")}
            dist=next(key.split("/")[0] for key in members if key.endswith("/METADATA"))
            requirements=expected_deps.get(name,[])
            if name=="pytest":
                if defect=="missing-dependency": requirements=[*requirements,"absent>=1"]
                if defect=="wrong-version": requirements=[*requirements,"pluggy>=99"]
                if defect=="active-url": requirements=[*requirements,"pluggy @ https://example.invalid/pkg"]
                if defect=="unknown-marker": requirements=[*requirements,'pluggy; platform_release != "x"']
                if defect=="active-extra": requirements=[*requirements,"pluggy[extra]"]
            metadata=members[dist+"/METADATA"].rstrip(b"\n")+b"\n"
            metadata+="".join(f"Requires-Dist: {req}\n" for req in requirements).encode()+b"\n"
            members[dist+"/METADATA"]=metadata
            members[f"{name.replace('-','_')}/__init__.py"]=b"# synthetic\n"
            if not all(tag.abi=="none" for tag in tags):
                suffix="abi3" if name=="cryptography" else "cpython-311-x86_64-linux-gnu"
                if defect=="native-abi" and name=="cffi": suffix="cpython-312-x86_64-linux-gnu"
                members[f"{name.replace('-','_')}/_native.{suffix}.so"]=native
            if name=="pytest":
                if defect=="pth":members["hook.pth"]=b"import os"
                if defect=="data-layout":members[f"{name}-{version}.data/scripts/helper"]=b"script"
                if defect=="collision":members["cffi/__init__.py"]=b"conflicts"
            record=[]
            for path,body in members.items():
                digest=base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
                if defect=="record-payload" and name=="pytest" and path=="pytest/__init__.py":digest="a"*43
                record.append(f"{path},sha256={digest},{len(body)}\n")
            rec=dist+"/RECORD"
            members[rec]=("".join(record)+f"{rec},,\n").encode()
            with zipfile.ZipFile(filename,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                for path,body in members.items():
                    archive.writestr(path,body)
                    target=site/path
                    target.parent.mkdir(parents=True,exist_ok=True)
                    target.write_bytes(body)
            sha=hashlib.sha256(filename.read_bytes()).hexdigest()
            text=re.sub(r"(\./wheels/"+re.escape(filename.name)+r" --hash=sha256:)[a-f0-9]{64}",r"\g<1>"+sha,text)
        lock.write_text(text)
        if defect=="site-drift":(site/"pytest/__init__.py").write_bytes(b"changed")
        if defect=="extra-site":(site/"unlocked.py").write_text("unexpected")
        if defect=="runtime-drift":(runtime/"lib/python3.11/os.py").write_bytes(b"changed")
        if defect=="link-drift":
            (runtime/"bin/python3").unlink()
            (runtime/"bin/python3").symlink_to("../lib")
        if defect=="site-symlink":
            (site/"pytest/__init__.py").unlink()
            (site/"pytest/__init__.py").symlink_to("../cffi/__init__.py")
        return private,raw_manifest,manifest_pin,asset,hashlib.sha256(lock.read_bytes()).hexdigest()

    def _materialization_fixture(self, defect=None):
        import shutil
        private,manifest,pin,asset,lock=self._synthetic_private_python_fixture(defect)
        shutil.rmtree(private/"site")
        stage=self.root/"private-staged-wheels"
        stage.mkdir(mode=0o700)
        (self.root/"wheels").rename(stage/"wheels")
        (stage/"wheels").chmod(0o700)
        for path in (stage/"wheels").iterdir():
            path.chmod(0o600)
        return private,stage,manifest,pin,asset,lock

    def test_private_wheel_overlay_materialization_exact_and_sealed(self):
        import stat
        import zipfile
        from scripts import rc6_control_python_root as verifier
        private,stage,manifest,pin,asset,lock=self._materialization_fixture()
        wheel_bytes={p.name:p.read_bytes() for p in (stage/"wheels").iterdir()}
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock), \
                mock.patch.object(zipfile.ZipFile,"extract",side_effect=AssertionError("unsafe extract")), \
                mock.patch.object(zipfile.ZipFile,"extractall",side_effect=AssertionError("unsafe extractall")), \
                mock.patch.object(subprocess,"run",side_effect=AssertionError("unexpected execution")):
            result=verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
            verified=verifier.verify_private_python_root(private,stage,manifest,
                expected_inventory_sha256=pin,expected_asset_sha256=asset,policy_root=self.root)
        self.assertEqual(result["status"],"PRIVATE_WHEEL_OVERLAY_BYTE_MATCH_ONLY")
        self.assertEqual(result["wheels_verified"],9)
        self.assertEqual(result["overlay_entries"],verified["overlay_entries"])
        self.assertEqual(result["dependency_closure"],"DECLARED_BASE_REQUIREMENTS_CLOSED")
        self.assertTrue(result["wheel_record_payloads_match"])
        for flag in ("runtime_verified","installation_verified","physical_custody_certified","automatic_go","release_authority"):
            self.assertIs(result[flag],False)
        self.assertEqual(set(p.name for p in private.iterdir()),{"python","site"})
        for path in (private/"site",*(private/"site").rglob("*")):
            self.assertFalse(path.is_symlink())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o500 if path.is_dir() else 0o400)
        self.assertEqual(wheel_bytes,{p.name:p.read_bytes() for p in (stage/"wheels").iterdir()})
        self.assertNotIn(str(private),json.dumps(result))

    def test_private_wheel_overlay_rejects_wheel_payload_defects_before_writing(self):
        from scripts import rc6_control_python_root as verifier
        for defect in ("missing-dependency","wrong-version","active-url","unknown-marker","active-extra",
                       "native-abi","pth","data-layout","collision","record-payload"):
            with self.subTest(defect=defect),tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory);(self.root/".github").mkdir()
                private,stage,_manifest,_pin,_asset,lock=self._materialization_fixture(defect)
                with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock),self.assertRaises(verifier.RootHold):
                    verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
                self.assertEqual(set(p.name for p in private.iterdir()),{"python"})

    def test_private_wheel_overlay_rejects_alias_existing_or_nonprivate_input(self):
        from scripts import rc6_control_python_root as verifier
        for defect in ("existing-site","extra-root","private-mode","stage-mode","stage-alias","wheel-hardlink","wheel-symlink"):
            with self.subTest(defect=defect),tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory);(self.root/".github").mkdir()
                private,stage,_manifest,_pin,_asset,lock=self._materialization_fixture()
                if defect=="existing-site":
                    (private/"site").mkdir(); (private/"site/retained").write_text("not ours")
                if defect=="extra-root": (private/"unexpected").write_text("not ours")
                if defect=="private-mode": private.chmod(0o755)
                if defect=="stage-mode": stage.chmod(0o755)
                if defect=="stage-alias":
                    alias=self.root/"stage-alias";alias.symlink_to(stage,target_is_directory=True);stage=alias
                if defect in {"wheel-hardlink","wheel-symlink"}:
                    wheel=next((stage/"wheels").iterdir())
                    alias=self.root/"outside.whl"
                    if defect=="wheel-hardlink": os.link(wheel,alias)
                    else: wheel.rename(alias);wheel.symlink_to(alias)
                with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock),self.assertRaises(verifier.RootHold):
                    verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
                if defect=="existing-site":
                    self.assertEqual((private/"site/retained").read_text(),"not ours")
                else:
                    self.assertFalse((private/"site").exists())
                if defect=="extra-root":
                    self.assertEqual((private/"unexpected").read_text(),"not ours")

    def test_private_wheel_overlay_cleans_only_owned_partial_stage_on_write_failure(self):
        from scripts import rc6_control_python_root as verifier
        private,stage,manifest,pin,asset,lock=self._materialization_fixture()
        read=verifier._read_stream
        def fail_after_writing(file,size,limit,prefix_max=0,*,sink=None):
            if sink is not None:
                sink.write(b"partial")
                raise verifier.RootHold("CONTROL_PYTHON_ROOT_TEST_WRITE_FAILURE")
            return read(file,size,limit,prefix_max)
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock), \
                mock.patch.object(verifier,"_read_stream",side_effect=fail_after_writing), \
                self.assertRaisesRegex(verifier.RootHold,"TEST_WRITE_FAILURE"):
            verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
        self.assertEqual(set(p.name for p in private.iterdir()),{"python"})
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock):
            verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
            verifier.verify_private_python_root(private,stage,manifest,
                expected_inventory_sha256=pin,expected_asset_sha256=asset,policy_root=self.root)

    def test_private_wheel_overlay_cleans_owned_site_on_interrupt(self):
        from scripts import rc6_control_python_root as verifier
        private,stage,_manifest,_pin,_asset,lock=self._materialization_fixture()
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock), \
                mock.patch.object(verifier,"_new_site_file",side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            verifier.materialize_private_wheel_overlay(private,stage,policy_root=self.root)
        self.assertEqual(set(p.name for p in private.iterdir()),{"python"})

    def _private_root_transaction_fixture(self, defect=None):
        from test_rc6_cp311_archive_materialization import fixture
        _private,stage,_manifest,_pin,_asset,lock=self._materialization_fixture(defect)
        independent=tempfile.TemporaryDirectory(prefix="rc6-root-transaction-")
        self.addCleanup(independent.cleanup)
        args,_entries=fixture(Path(independent.name))
        parent=args.pop("destination_root").parent
        args["asset_path"].chmod(0o400)
        args.update(staging_root=stage,expected_wheel_lock_sha256=lock,
                    private_parent=parent,policy_root=self.root)
        return args

    def test_private_root_transaction_binds_archive_overlay_and_real_remeasure(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        from scripts import rc6_control_phase_orchestration as phase
        args=self._private_root_transaction_fixture()
        lock=args["expected_wheel_lock_sha256"]
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock), \
                mock.patch.object(subprocess,"run",side_effect=AssertionError("unexpected execution")):
            result=materialize.prepare_private_cp311_root(**args)
            path=Path(result["local_private_root"])
            runtime={"private_root":path,"staging_root":args["staging_root"],
                     "inventory_bytes":args["approved_inventory_bytes"],
                     "expected_inventory_sha256":args["expected_inventory_sha256"],
                     "expected_asset_sha256":args["expected_asset_sha256"]}
            measured=verifier.verify_private_python_root(**runtime,policy_root=self.root)
            expected=phase._binding_from_report(measured,runtime)
        self.assertEqual(result["status"],"LOCAL_PINNED_PRIVATE_ROOT_CONTENT_MATCH_ONLY")
        self.assertEqual(result["runtime_binding_sha256"],expected)
        self.assertEqual(result["wheel_lock_sha256"],lock)
        self.assertEqual(result["asset_sha256"],args["expected_asset_sha256"])
        self.assertEqual(result["layout_sha256"],args["expected_layout_sha256"])
        self.assertTrue(result["full_private_root_content_match"])
        self.assertTrue(result["wheel_overlay_materialized"])
        self.assertEqual(result["wheels_verified"],9)
        self.assertEqual(set(p.name for p in path.iterdir()),{"python","site"})
        self.assertEqual(set(p.name for p in path.parent.iterdir()),{"root"})
        self.assertEqual(path.parent.parent,args["private_parent"])
        for flag in ("execution_performed","runtime_verified","installation_verified","release_authority",
                     "automatic_go","physical_custody_certified","artifact_admission"):
            self.assertIs(result[flag],False)

    def test_private_root_transaction_bad_pin_disposes_empty_attempt(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        args=self._private_root_transaction_fixture()
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",args["expected_wheel_lock_sha256"]):
            for delta in ({"expected_wheel_lock_sha256":"2"*64},{"expected_asset_sha256":"3"*64},
                          {"expected_layout_sha256":"4"*64},{"expected_inventory_sha256":"5"*64},
                          {"expected_asset_size":args["expected_asset_size"]+1}):
                with self.subTest(delta=delta),self.assertRaises(materialize.TransactionHold):
                    materialize.prepare_private_cp311_root(**{**args,**delta})
                self.assertEqual(list(args["private_parent"].iterdir()),[])

    def test_private_root_transaction_failed_overlay_is_private_quarantine(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        args=self._private_root_transaction_fixture("record-payload")
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",args["expected_wheel_lock_sha256"]), \
                self.assertRaisesRegex(materialize.TransactionHold,"OVERLAY_QUARANTINED") as caught:
            materialize.prepare_private_cp311_root(**args)
        self.assertNotIn(str(args["private_parent"]),str(caught.exception))
        wrapper,=list(args["private_parent"].iterdir())
        self.assertEqual(wrapper.stat().st_mode&0o777,0o000)
        if os.geteuid()!=0:
            with self.assertRaises(PermissionError):
                (wrapper/"root").stat()
        wrapper.chmod(0o700)  # explicit test-only inspection/disposal
        self.assertEqual((wrapper/"HOLD").stat().st_mode&0o777,0o400)
        self.assertEqual((wrapper/"HOLD").read_text(),"RC6_PRIVATE_ROOT_QUARANTINED_NO_USE\n")
        self.assertEqual(set(p.name for p in (wrapper/"root").iterdir()),{"python"})

    def test_private_root_transaction_static_remeasure_detects_post_overlay_drift(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        args=self._private_root_transaction_fixture()
        real=verifier.materialize_private_wheel_overlay
        def drift(path,stage,**kwargs):
            result=real(path,stage,**kwargs)
            (Path(path)/"python/lib/python3.11/os.py").write_bytes(b"drift")
            return result
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",args["expected_wheel_lock_sha256"]), \
                mock.patch.object(verifier,"materialize_private_wheel_overlay",side_effect=drift), \
                self.assertRaisesRegex(materialize.TransactionHold,"REMEASURE_QUARANTINED"):
            materialize.prepare_private_cp311_root(**args)
        wrapper,=list(args["private_parent"].iterdir())
        self.assertEqual(wrapper.stat().st_mode&0o777,0o000)
        wrapper.chmod(0o700)  # explicit test-only inspection/disposal
        self.assertEqual((wrapper/"HOLD").read_text(),"RC6_PRIVATE_ROOT_QUARANTINED_NO_USE\n")
        self.assertEqual(set(p.name for p in (wrapper/"root").iterdir()),{"python","site"})

    def test_private_root_transaction_input_drift_quarantines_without_binding(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        args=self._private_root_transaction_fixture()
        real=verifier.materialize_private_wheel_overlay
        def drift(path,stage,**kwargs):
            result=real(path,stage,**kwargs)
            args["asset_path"].chmod(0o600)
            args["asset_path"].write_bytes(b"drift")
            return result
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",args["expected_wheel_lock_sha256"]), \
                mock.patch.object(verifier,"materialize_private_wheel_overlay",side_effect=drift), \
                self.assertRaisesRegex(materialize.TransactionHold,"REMEASURE_QUARANTINED"):
            materialize.prepare_private_cp311_root(**args)
        wrapper,=list(args["private_parent"].iterdir())
        self.assertEqual(wrapper.stat().st_mode&0o777,0o000)
        wrapper.chmod(0o700)
        self.assertEqual((wrapper/"HOLD").read_text(),"RC6_PRIVATE_ROOT_QUARANTINED_NO_USE\n")

    def test_private_root_transaction_substituted_wrapper_never_touched(self):
        from scripts import rc6_cp311_archive_materialization as materialize
        from scripts import rc6_control_python_root as verifier
        args=self._private_root_transaction_fixture()
        outside=args["private_parent"].parent/"outside"
        outside.mkdir(mode=0o700)
        (outside/"sentinel").write_text("not ours")
        def substitute(path,stage,**kwargs):
            wrapper=Path(path).parent
            wrapper.rename(wrapper.with_name("detached"))
            wrapper.symlink_to(outside,target_is_directory=True)
            raise verifier.RootHold("synthetic interruption")
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",args["expected_wheel_lock_sha256"]), \
                mock.patch.object(verifier,"materialize_private_wheel_overlay",side_effect=substitute), \
                self.assertRaisesRegex(materialize.TransactionHold,"DISPOSAL_REQUIRED"):
            materialize.prepare_private_cp311_root(**args)
        self.assertEqual((outside/"sentinel").read_text(),"not ours")
        self.assertFalse((outside/"HOLD").exists())
        self.assertTrue((args["private_parent"]/"detached").is_dir())

    def test_private_python_root_synthetic_static_contents_and_closure(self):
        from scripts import rc6_control_python_root as verifier
        private,manifest,pin,asset,lock=self._synthetic_private_python_fixture()
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock):
            result=verifier.verify_private_python_root(private,self.root,manifest,
                expected_inventory_sha256=pin,expected_asset_sha256=asset,policy_root=self.root)
        self.assertEqual(result["status"],"PRIVATE_ROOT_BYTE_MATCH_ONLY")
        self.assertEqual(result["wheels_verified"],9)
        self.assertEqual(result["dependency_closure"],"DECLARED_BASE_REQUIREMENTS_CLOSED")
        self.assertEqual(result["dynamic_linkage"],"NO_VERIFICADO")
        self.assertFalse(result["runtime_verified"])
        self.assertFalse(result["release_authority"])
        self.assertFalse(result["physical_custody_certified"])

    def test_private_python_root_rejects_mutated_inputs_and_payloads(self):
        from scripts import rc6_control_python_root as verifier
        for defect in ("missing-dependency","wrong-version","active-url","unknown-marker","active-extra",
                       "native-abi","pth","data-layout","collision","record-payload","site-drift","extra-site",
                       "runtime-version","runtime-elf","runtime-drift","escape-link","link-drift","site-symlink"):
            with self.subTest(defect=defect),tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory)
                (self.root/".github").mkdir()
                private,manifest,pin,asset,lock=self._synthetic_private_python_fixture(defect)
                with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock),self.assertRaises(verifier.RootHold):
                    verifier.verify_private_python_root(private,self.root,manifest,
                        expected_inventory_sha256=pin,expected_asset_sha256=asset,policy_root=self.root)

    def test_private_python_root_refuses_unpinned_inventory(self):
        from scripts import rc6_control_python_root as verifier
        private,manifest,pin,asset,lock=self._synthetic_private_python_fixture()
        with mock.patch.object(verifier.wheelhouse,"LOCK_SHA256",lock):
            for changed_pin,changed_asset in (("2"*64,asset),(pin,"2"*64),(None,asset),(pin,None)):
                with self.subTest(pin=changed_pin,asset=changed_asset),self.assertRaises(verifier.RootHold):
                    verifier.verify_private_python_root(private,self.root,manifest,
                        expected_inventory_sha256=changed_pin,expected_asset_sha256=changed_asset,policy_root=self.root)

    def _synthetic_cp311_tar_fixture(self, defect=None, style="CANONICAL", tar_format="USTAR", flat=False):
        import gzip
        import hashlib
        import tarfile
        from scripts import rc6_control_python_root as root
        from scripts import rc6_cp311_release_asset_metadata as metadata
        prefix="" if flat else "wrapper/python"
        runtime_name=lambda name: (prefix+"/" if prefix else "")+name
        setup_name="setup.sh" if flat else "wrapper/setup.sh"
        excluded=({} if flat else {"wrapper":{"type":"dir","mode":0o755},prefix:{"type":"dir","mode":0o755}})
        excluded[setup_name]={"type":"file","mode":0o755}
        if flat:
            excluded.update({name:{"type":"file","mode":0o644} for name in ("build_output.txt","tools_structure.txt")})
        if style=="DOT_PREFIXED":excluded[""]={"type":"dir","mode":0o755}
        layout={"schema":"rc6.cp311-archive-layout.v1","asset_filename":metadata.FILENAME,
                "tar_format":tar_format,"member_path_style":style,"runtime_prefix":prefix,"excluded_entries":excluded}
        files={name:("# synthetic "+name).encode() for name in root.REQUIRED_RUNTIME}
        if defect=="exclude_runtime":
            files["lib/python3.11/extra.py"]=b"must not be silently dropped"
            excluded[runtime_name("lib/python3.11/extra.py")]={"type":"file","mode":0o644}
        dirs={path for name in files for path in root._parents(name)}
        members=[(name,tarfile.DIRTYPE,row["mode"],b"","") for name,row in excluded.items() if row["type"]=="dir"]
        members.extend((runtime_name(name),tarfile.DIRTYPE,0o755,b"","") for name in sorted(dirs))
        members.append((setup_name,tarfile.REGTYPE,0o755,b"not executed",""))
        if flat:
            members.extend((name,tarfile.REGTYPE,0o644,b"synthetic sidecar","") for name in ("build_output.txt","tools_structure.txt"))
        for name,body in sorted(files.items()):
            if defect=="missing_file" and name=="lib/python3.11/os.py":continue
            mode=0o755 if name=="bin/python3.11" else 0o644
            if defect=="setuid" and name=="bin/python3.11":mode|=0o4000
            members.append((runtime_name(name),tarfile.REGTYPE,mode,body,""))
        target={"symlink_escape":"../../../../outside","symlink_cycle":"python3","symlink_dangling":"absent"}.get(defect,"python3.11")
        members.append((runtime_name("bin/python3"),tarfile.SYMTYPE,0o777,b"",target))
        if defect=="duplicate":members.append((runtime_name("bin/python3.11"),tarfile.REGTYPE,0o755,b"duplicate",""))
        if defect=="traversal":members.append((prefix+"/../bad",tarfile.REGTYPE,0o644,b"bad",""))
        if defect=="absolute":members.append(("/bad",tarfile.REGTYPE,0o644,b"bad",""))
        if defect=="hardlink":members.append((runtime_name("hard"),tarfile.LNKTYPE,0o644,b"",runtime_name("bin/python3.11")))
        if defect=="extra_outer":members.append(("wrapper/unreviewed",tarfile.REGTYPE,0o644,b"bad",""))
        if defect=="pax":members.append((runtime_name("meta"),tarfile.XHDTYPE,0o644,b"12 path=bad\n",""))
        if defect=="missing_dir":members=[row for row in members if row[0]!=runtime_name("bin")]
        if defect=="excluded_mode":members=[(n,t,0o644 if n==setup_name else m,b,l) for n,t,m,b,l in members]
        buffer=io.BytesIO()
        with tarfile.open(fileobj=buffer,mode="w",format=tarfile.USTAR_FORMAT if tar_format=="USTAR" else tarfile.GNU_FORMAT) as tar:
            for name,kind,mode,body,link in members:
                if style=="DOT_PREFIXED" and not (defect=="mixed_style" and name==setup_name):
                    name="./"+name
                info=tarfile.TarInfo(name)
                info.type=kind;info.mode=mode;info.size=len(body);info.linkname=link
                tar.addfile(info,io.BytesIO(body) if body else None)
        raw=bytearray(buffer.getvalue())
        if defect=="corrupt_header":raw[0]=ord("Z")
        if defect=="trailing_tar":raw[-1]=1
        compressed=gzip.compress(raw,mtime=0)
        if defect=="trailing_gzip":compressed+=gzip.compress(b"extra",mtime=0)
        if defect=="truncated_gzip":compressed=compressed[:-4]
        asset=self.root/metadata.FILENAME
        asset.write_bytes(compressed)
        if defect=="wrong_prefix":layout["runtime_prefix"]="other"
        pin_bytes=json.dumps(layout,sort_keys=True,separators=(",",":")).encode()
        return {"asset_path":asset,"expected_asset_sha256":hashlib.sha256(compressed).hexdigest(),
                "expected_asset_size":len(compressed),"layout_json":pin_bytes,
                "expected_layout_sha256":hashlib.sha256(pin_bytes).hexdigest()}

    def test_cp311_archive_inventory_exact_pinned_shape_reuses_private_inventory_schema(self):
        from scripts import rc6_cp311_archive_inventory as archive
        from scripts import rc6_control_python_root as root
        for style,fmt,flat in (("CANONICAL","USTAR",False),("DOT_PREFIXED","GNU_BASIC",False),
                              ("CANONICAL","USTAR",True)):
            with self.subTest(style=style,fmt=fmt,flat=flat),tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory)
                args=self._synthetic_cp311_tar_fixture(style=style,tar_format=fmt,flat=flat)
                receipt=archive.produce_archive_inventory(**args)
                self.assertEqual(receipt["status"],"LOCAL_PINNED_ARCHIVE_INVENTORY_MATCH_ONLY")
                entries=root._inventory(receipt["inventory_bytes"],receipt["inventory_sha256"],args["expected_asset_sha256"])
                self.assertTrue(root.REQUIRED_RUNTIME<=entries.keys())
                self.assertEqual(entries["bin/python3"],{"type":"link","target":"python3.11"})
                import hashlib
                self.assertEqual(entries["lib/python3.11/os.py"]["sha256"],
                                 hashlib.sha256(b"# synthetic lib/python3.11/os.py").hexdigest())
                self.assertNotIn("setup.sh",entries)
                self.assertTrue(receipt["local_asset_bytes_match"])
                for flag in ("inventory_independently_approved","extraction_performed","execution_performed",
                             "physical_custody_certified","release_authority"):
                    self.assertFalse(receipt[flag])
                self.assertEqual(list(self.root.iterdir()),[args["asset_path"]])

    def test_cp311_archive_inventory_refuses_unsafe_members_and_compression(self):
        from scripts import rc6_cp311_archive_inventory as archive
        defects=("duplicate","traversal","absolute","hardlink","symlink_escape","symlink_cycle","symlink_dangling",
                 "setuid","missing_dir","missing_file","extra_outer","excluded_mode","pax","corrupt_header",
                 "trailing_tar","trailing_gzip","truncated_gzip","wrong_prefix","mixed_style","exclude_runtime")
        for defect in defects:
            with self.subTest(defect=defect),tempfile.TemporaryDirectory() as directory:
                self.root=Path(directory)
                args=self._synthetic_cp311_tar_fixture(defect,style="DOT_PREFIXED" if defect=="mixed_style" else "CANONICAL")
                with self.assertRaises(archive.ArchiveHold):
                    archive.produce_archive_inventory(**args)
        with tempfile.TemporaryDirectory() as directory:
            self.root=Path(directory)
            args=self._synthetic_cp311_tar_fixture()
            with mock.patch.object(archive,"MAX_EXPANDED_TAR",1024),self.assertRaises(archive.ArchiveHold):
                archive.produce_archive_inventory(**args)

    def test_cp311_archive_inventory_requires_independent_asset_size_and_layout_pins(self):
        from scripts import rc6_cp311_archive_inventory as archive
        args=self._synthetic_cp311_tar_fixture()
        for delta in ({"expected_asset_sha256":"3"*64},{"expected_asset_size":args["expected_asset_size"]+1},
                      {"expected_layout_sha256":"3"*64},{"expected_layout_sha256":None}):
            with self.subTest(delta=delta),mock.patch.object(archive,"_GzipReader") as inflate, \
                    self.assertRaises(archive.ArchiveHold):
                archive.produce_archive_inventory(**{**args,**delta})
            inflate.assert_not_called()
        link=self.root/"alias"
        link.mkdir()
        alias=link/args["asset_path"].name
        alias.symlink_to(args["asset_path"])
        with self.assertRaises(archive.ArchiveHold):
            archive.produce_archive_inventory(**{**args,"asset_path":alias})

    def _synthetic_elf_dynamic(self, *, needed=(b"libpython3.11.so.1.0",b"libc.so.6"),
                               rpath=None, runpath=None, defect=None):
        import struct
        # Independent synthetic ELF bytes; no compiler, real image or loader.
        base=0x400000; dynamic=0x200; strtab=0x400
        strings=bytearray(b"\0"); tags=[]
        def add(tag,body):
            tags.append((tag,len(strings)))
            strings.extend(body+b"\0")
        for name in needed: add(1,name)
        if rpath is not None: add(15,rpath)
        if runpath is not None: add(29,runpath)
        if defect=="child-strtab": strings[-1]=ord("X")
        if defect=="bad-needed-offset": tags[0]=(1,0xffff)
        if defect=="duplicate-needed": tags.append(tags[0])
        if defect=="duplicate-runpath": tags.append(next(row for row in tags if row[0]==29))
        tags.extend([(5,base+strtab),(10,len(strings))])
        if defect=="bad-strtab-address": tags[-2]=(5,base+0x100000)
        if defect=="bad-strtab-size": tags[-1]=(10,0xffffffff)
        if defect=="duplicate-strtab": tags.append(tags[-2])
        if defect=="missing-strsz": tags.pop()
        if defect!="missing-null": tags.append((0,0))
        if defect=="after-null": tags.append((1,1))
        data=bytearray(max(strtab+len(strings),dynamic+16*len(tags)))
        data[:16]=b"\x7fELF\x02\x01\x01"+b"\0"*9
        struct.pack_into("<HHI",data,16,3,62,1)
        struct.pack_into("<Q",data,32,64)
        struct.pack_into("<HHH",data,52,64,56,3 if defect in {"duplicate-dynamic","ambiguous-map","partial-map","bss-map"} else 2)
        struct.pack_into("<IIQQQQQQ",data,64,1,5,0,base,base,len(data),len(data),0x1000)
        dyn_off=dynamic+1 if defect=="dynamic-offset" else dynamic
        struct.pack_into("<IIQQQQQQ",data,120,2,6,dyn_off,base+dynamic,base+dynamic,16*len(tags),16*len(tags),8)
        if defect=="duplicate-dynamic": data[176:232]=data[120:176]
        if defect=="ambiguous-map": data[176:232]=data[64:120]
        if defect in {"partial-map","bss-map"}:
            struct.pack_into("<IIQQQQQQ",data,176,1,4,strtab+1,base+strtab+1,base+strtab+1,
                             1 if defect=="partial-map" else 0,1,1)
        if defect=="header-count": struct.pack_into("<H",data,56,255)
        if defect=="wrong-machine": struct.pack_into("<H",data,18,183)
        if defect=="load-outside-file": struct.pack_into("<QQ",data,96,len(data)+1,len(data)+1)
        for i,(tag,value) in enumerate(tags): struct.pack_into("<qQ",data,dynamic+16*i,tag,value)
        data[strtab:]=strings
        return bytes(data)

    def _synthetic_elf_inventory(self, binary):
        import hashlib
        from scripts import rc6_control_python_root as verifier
        asset="1"*64; entries={}
        for name in verifier.REQUIRED_RUNTIME:
            for directory in verifier._parents(name):
                entries[directory]={"type":"dir","mode":0o755}
            body=binary if name=="bin/python3.11" else b"synthetic"
            entries[name]={"type":"file","mode":0o755 if name=="bin/python3.11" else 0o644,
                           "size":len(body),"sha256":hashlib.sha256(body).hexdigest()}
        raw=json.dumps({"schema":verifier.SCHEMA,"python":verifier.wheelhouse.TARGET_PYTHON,
            "platform":"linux-x86_64","abi":verifier.ABI,"asset_sha256":asset,"entries":entries},
            sort_keys=True,separators=(",",":")).encode()
        return raw,hashlib.sha256(raw).hexdigest(),asset

    def _observe_synthetic_elf(self,binary,prefix=None):
        from scripts import rc6_control_python_root as verifier
        raw,pin,asset=self._synthetic_elf_inventory(binary)
        return verifier.observe_pinned_python_elf_dynamic_profile(binary,raw,
            expected_inventory_sha256=pin,expected_asset_sha256=asset,approved_absolute_prefix=prefix)

    def test_pinned_python_elf_dynamic_profile_exact_paths_and_classes(self):
        prefix="/fixture/toolcache/Python/3.11.18/x64"
        private_soname=b"arbitrary-other-component.so.7"
        binary=self._synthetic_elf_dynamic(needed=(b"libpython3.11.so.1.0",b"libc.so.6",private_soname),
            runpath=prefix.encode()+b"/lib",rpath=b"$ORIGIN/../lib")
        with mock.patch.object(subprocess,"run",side_effect=AssertionError("unexpected execution")), \
                mock.patch.object(subprocess,"Popen",side_effect=AssertionError("unexpected execution")):
            result=self._observe_synthetic_elf(binary,prefix)
        self.assertEqual(result["status"],"PINNED_ELF_DYNAMIC_PROFILE_ONLY")
        self.assertEqual(result["search_tags"],"RPATH_AND_RUNPATH")
        self.assertEqual(result["runpath_classes"],["CALLER_APPROVED_ABSOLUTE_PREFIX_LIB"])
        self.assertEqual(result["rpath_classes"],["EXPLICIT_ORIGIN_PARENT_LIB"])
        self.assertEqual(result["needed_classes"],{"CP311_VERSIONED_SHARED_SONAME":1,"KNOWN_SYSTEM_SONAME":1,
                                                  "OTHER_SONAME":1})
        self.assertEqual(result["dynamic_linkage"],"NO_VERIFICADO")
        for flag in ("runtime_verified","installation_verified","physical_custody_certified","automatic_go","release_authority"):
            self.assertIs(result[flag],False)
        encoded=json.dumps(result)
        self.assertNotIn(prefix,encoded)
        self.assertNotIn(private_soname.decode(),encoded)
        self.assertNotIn("$ORIGIN/../lib",encoded)

    def test_pinned_python_elf_dynamic_profile_relative_and_missing_search_tags(self):
        result=self._observe_synthetic_elf(self._synthetic_elf_dynamic(runpath=b"${ORIGIN}/../lib"))
        self.assertEqual(result["search_tags"],"RUNPATH_ONLY")
        self.assertEqual(result["runpath_classes"],["EXPLICIT_ORIGIN_PARENT_LIB"])
        self.assertEqual(result["rpath_classes"],[])
        result=self._observe_synthetic_elf(self._synthetic_elf_dynamic())
        self.assertEqual(result["search_tags"],"NONE")
        self.assertEqual(result["runpath_classes"],[])
        self.assertEqual(result["rpath_classes"],[])

    def test_pinned_python_elf_dynamic_profile_rejects_unbound_path(self):
        from scripts import rc6_control_python_root as verifier
        prefix="/fixture/toolcache/Python/3.11.18/x64"
        for path,approved,reason in (
            (prefix.encode()+b"/lib",None,"DYNAMIC_SEARCH_ABSOLUTE_UNAPPROVED"),
            (prefix.encode()+b"/lib64",prefix,"DYNAMIC_SEARCH_ABSOLUTE_UNAPPROVED"),
            (b"/private/untrusted/path",prefix,"DYNAMIC_SEARCH_ABSOLUTE_UNAPPROVED"),
            (b"../lib",prefix,"DYNAMIC_SEARCH_FORM_UNAPPROVED"),
            (b"$ORIGIN",prefix,"DYNAMIC_SEARCH_FORM_UNAPPROVED"),
            (b"$ORIGIN/../lib:",prefix,"DYNAMIC_SEARCH_EMPTY"),
            (b"",prefix,"DYNAMIC_SEARCH_EMPTY"),
            (b"/private/untrusted/path","/private/../untrusted","DYNAMIC_APPROVED_PREFIX")):
            with self.subTest(reason=reason),self.assertRaisesRegex(verifier.RootHold,reason) as caught:
                self._observe_synthetic_elf(self._synthetic_elf_dynamic(runpath=path),approved)
            self.assertNotIn("/private",str(caught.exception))

    def test_pinned_python_elf_dynamic_profile_rejects_bad_pin(self):
        from scripts import rc6_control_python_root as verifier
        binary=self._synthetic_elf_dynamic()
        raw,pin,asset=self._synthetic_elf_inventory(binary)
        for body,expected_inventory,expected_asset in (
            (binary+b"x",pin,asset),(binary[:-1]+b"x",pin,asset),
            (bytearray(binary),pin,asset),(binary,"2"*64,asset),(binary,pin,"2"*64)):
            with self.subTest(),self.assertRaises(verifier.RootHold):
                verifier.observe_pinned_python_elf_dynamic_profile(body,raw,
                    expected_inventory_sha256=expected_inventory,expected_asset_sha256=expected_asset)

    def test_pinned_python_elf_dynamic_profile_rejects_malformed_pinned_elf(self):
        from scripts import rc6_control_python_root as verifier
        for defect in ("child-strtab","bad-needed-offset","duplicate-needed","duplicate-runpath",
                       "bad-strtab-address","bad-strtab-size","duplicate-strtab","missing-strsz",
                       "missing-null","after-null","dynamic-offset","duplicate-dynamic","ambiguous-map",
                       "partial-map","bss-map","header-count","wrong-machine","load-outside-file"):
            with self.subTest(defect=defect),self.assertRaises(verifier.RootHold):
                self._observe_synthetic_elf(self._synthetic_elf_dynamic(runpath=b"$ORIGIN/../lib",defect=defect))
        for name in (b"/private/sensitive/lib.so",b"../lib.so",b"",b"bad\nname.so",b"a"*256):
            with self.subTest(),self.assertRaisesRegex(verifier.RootHold,"DYNAMIC_NEEDED"):
                self._observe_synthetic_elf(self._synthetic_elf_dynamic(needed=(name,)))

    def test_acquire_public_wheels_parser_unavailable_before_get(self):
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        target=self.root/"stage"
        with mock.patch.object(acquisition.wheelhouse,"_PARSER_AVAILABLE",False), \
                mock.patch.object(acquisition,"_get") as get:
            with self.assertRaisesRegex(acquisition.wheelhouse.WheelhouseHold,"PARSER_UNAVAILABLE"):
                acquisition.acquire_proposed_control_wheels(target)
            get.assert_not_called()
        self.assertFalse(target.exists())

    def test_acquire_public_wheels_direct_get_tls_only(self):
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        secure=mock.Mock(check_hostname=True,verify_mode=acquisition.ssl.CERT_REQUIRED)
        with mock.patch.object(acquisition.ssl,"SSLContext",return_value=secure) as tls, \
                mock.patch.object(acquisition.http.client,"HTTPSConnection") as connection:
            conn=connection.return_value
            with acquisition._get("pypi.org","/pypi/pytest/9.1.1/json","application/json") as response:
                self.assertIs(response,conn.getresponse.return_value)
            tls.assert_called_once_with(acquisition.ssl.PROTOCOL_TLS_CLIENT)
            secure.load_verify_locations.assert_called_once_with(cafile=acquisition.CA_BUNDLE)
            connection.assert_called_once_with("pypi.org",443,timeout=acquisition.SOCKET_TIMEOUT,context=secure)
            conn.request.assert_called_once_with("GET","/pypi/pytest/9.1.1/json",headers={
                "Accept":"application/json","Accept-Encoding":"identity",
                "User-Agent":"RC6-Control-Wheel-Observation/1"})
            response.close.assert_called_once()
            conn.close.assert_called_once()
            with self.assertRaisesRegex(acquisition.wheelhouse.WheelhouseHold,"GET_TARGET"):
                with acquisition._get("evil.invalid","/thing","application/json"):
                    self.fail("unexpected GET")
            connection.assert_called_once()

    def test_acquire_public_wheels_cli_gates_discards_and_is_exclusive(self):
        import sys
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        from scripts import rc6_hosted_toolchain_measurement as measurement
        coordinates={"source_sha":"a"*40,"run_id":10,"run_attempt":1}
        output=self.root/"result.json"
        stages=[]
        def capture(stage):
            self.assertTrue(stage.parent.is_dir())
            stages.append(stage.parent)
            return {"status":"ACQUIRED_WHEEL_CONTENT_MATCH_ONLY","automatic_go":False,"release_authority":False}
        with mock.patch.object(sys,"argv",["observe","--output",str(output)]), \
                mock.patch.object(measurement,"context",return_value=coordinates) as context, \
                mock.patch.object(measurement,"gate_host") as gate, \
                mock.patch.object(acquisition,"acquire_proposed_control_wheels",side_effect=capture) as acquire:
            self.assertEqual(acquisition.main(),0)
            context.assert_called_once_with(os.environ)
            gate.assert_called_once_with(stages[0],coordinates)
            acquire.assert_called_once_with(stages[0]/"staged")
            self.assertFalse(stages[0].exists())
            receipt=json.loads(output.read_text())
            self.assertTrue(receipt["stage_discarded"])
            self.assertEqual({k:receipt[k] for k in coordinates},coordinates)
            self.assertFalse(receipt["release_authority"])
            self.assertEqual(output.stat().st_mode & 0o777,0o600)
            self.assertEqual(acquisition.main(),79)
            acquire.assert_called_once()
            self.assertEqual(json.loads(output.read_text()),receipt)
        output.unlink()
        with mock.patch.object(sys,"argv",["observe","--output",str(output)]), \
                mock.patch.object(measurement,"context",return_value=coordinates), \
                mock.patch.object(measurement,"gate_host",side_effect=measurement.MeasurementHold("HOSTED_TOOLCHAIN_CONTEXT")), \
                mock.patch.object(acquisition,"acquire_proposed_control_wheels") as acquire:
            self.assertEqual(acquisition.main(),79)
            acquire.assert_not_called()
            receipt=json.loads(output.read_text())
            self.assertEqual(receipt["status"],"BLOQUEADO")
            self.assertEqual(receipt["reason"],"HOSTED_TOOLCHAIN_CONTEXT")
            self.assertFalse(receipt["release_authority"])
            self.assertNotIn("stage_discarded",receipt)

    def test_acquire_public_wheels_refuses_existing_stage_before_get(self):
        from scripts import rc6_control_ci_wheelhouse as wheelhouse
        from scripts import rc6_control_ci_wheel_acquisition as acquisition
        pin=self._staged_control_wheel_fixture()
        target=self.root/"new-stage";target.mkdir()
        with mock.patch.object(wheelhouse,"LOCK_SHA256",pin), mock.patch.object(acquisition,"_get") as transport:
            with self.assertRaises(wheelhouse.WheelhouseHold):
                acquisition.acquire_proposed_control_wheels(target,policy_root=self.root)
            transport.assert_not_called()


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
        from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as diagnostic
        from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as contract
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as prior
        from scripts import rc6_workflow_authority_guard as guard
        from scripts import rc6_a14_ci_workflow_transition as a14
        raw=source.encode('utf-8');previous=contract.project_previous_ci_bytes(raw)
        contract.verify_ci_extension(guard._ancestor_boundary_v3_yaml_bytes(previous),
                                     guard._ancestor_boundary_v3_yaml_bytes(raw))
        self.assertEqual(set(workflow['jobs']), {'infrastructure', 'product-source', 'control-source',
                                                'control-custody-observation', 'control-resolute-observation', 'application',
                                                'ancestor-boundary-v3-selector', diagnostic.PRODUCT, diagnostic.CONTROL,prior.JOB,a14.SUPPLEMENT_JOB})
        self.assertEqual(workflow['jobs']['application']['needs'],
                         ['infrastructure','product-source','control-source','ancestor-boundary-v3-selector'])
        for key in diagnostic.JOB_KEYS:
            job=workflow['jobs'][key]
            self.assertEqual(job['permissions'], {'contents':'read'})
            self.assertEqual(job['if'],diagnostic.PULL_ONLY_IF[:-3]+a14.LEGACY_APPLICABILITY_SUFFIX+' }}')
            self.assertNotIn('environment',job)
            self.assertNotIn('outputs',job)
            self.assertNotIn(key,workflow['jobs']['application']['needs'])
        prior_job=workflow['jobs'][prior.JOB]
        self.assertEqual(prior_job['permissions'],{'contents':'read','actions':'read'})
        self.assertEqual(prior_job['if'],diagnostic.PULL_ONLY_IF)
        self.assertNotIn('environment',prior_job);self.assertNotIn('outputs',prior_job)
        self.assertNotIn(prior.JOB,workflow['jobs']['application']['needs'])
        self.assertEqual([step['env'] for step in prior_job['steps'] if 'env' in step],
                         [{prior.TOKEN:'${{ github.token }}'}])
        supplement=workflow['jobs'][a14.SUPPLEMENT_JOB]
        self.assertEqual(supplement['permissions'],{'contents':'read'})
        self.assertEqual(supplement['if'],diagnostic.PULL_ONLY_IF[:-3]+a14.SEALED_PRODUCER_SUFFIX+' }}')
        self.assertEqual(supplement['needs'],'infrastructure')
        self.assertNotIn('environment',supplement);self.assertNotIn('outputs',supplement)
        self.assertNotIn(a14.SUPPLEMENT_JOB,workflow['jobs']['application']['needs'])
        self.assertFalse(any('env' in step for step in supplement['steps']))
        self.assertEqual(workflow['jobs']['application']['if'], '${{ always() }}')
        self.assertEqual(workflow['jobs']['product-source']['needs'], 'infrastructure')
        self.assertEqual(workflow['jobs']['control-source']['needs'], 'infrastructure')
        observation = workflow['jobs']['control-custody-observation']
        self.assertNotIn('needs', observation)
        self.assertNotIn('environment', observation)
        self.assertEqual(observation['permissions'], {'contents': 'read'})
        self.assertIn("github.ref_protected == true && github.event_name == 'push'", observation['if'])
        steps = (workflow['jobs']['infrastructure']['steps'] + workflow['jobs']['product-source']['steps']
                 + workflow['jobs']['control-source']['steps'] + observation['steps']
                 + workflow['jobs']['control-resolute-observation']['steps']
                 + workflow['jobs']['ancestor-boundary-v3-selector']['steps']
                 + workflow['jobs'][diagnostic.PRODUCT]['steps']
                 + workflow['jobs'][diagnostic.CONTROL]['steps']
                 + workflow['jobs'][prior.JOB]['steps']
                 + supplement['steps']
                 + workflow['jobs']['application']['steps'])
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

"""Exact Git diff classification and the executed required-evidence branch."""
import importlib
import importlib.util
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import unittest

import yaml


class PredeployImpactTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'CI')
        self.git('config', 'user.email', 'ci@example.invalid')
        (self.root / 'docs').mkdir()
        (self.root / 'app.py').write_text('answer = 42\n')
        (self.root / 'README.md').write_text('# Porota\n')
        (self.root / 'docs/old.md').write_text('# Old documentation\n')
        self.base = self.commit()

    def git(self, *arguments):
        return subprocess.check_output(['git', '-C', str(self.root), *arguments],
                                       text=True, stderr=subprocess.DEVNULL).strip()

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def classify(self, head=None, base=None):
        self.assertIsNotNone(importlib.util.find_spec('scripts.porota_predeploy_impact'),
                             'Exact diff classifier is missing')
        module = importlib.import_module('scripts.porota_predeploy_impact')
        return module.classify(self.root, base or self.base, head or self.git('rev-parse', 'HEAD'))

    def test_markdown_only_checks_changed_links_and_exact_source_identity(self):
        (self.root / 'docs/guide.md').write_text(
            'Guide\n=======\n[Code](../app.py) [Root](../README.md#porota) '
            '[Remote](https://example.invalid/source) [Repository](../) [Reference][source]\n'
            '[source]: ../app.py\n'
            '```markdown\n[Example only](not-a-file.md)\n```\n')
        head = self.commit()
        report = self.classify()
        self.assertEqual(report['classification'], 'DOCUMENTATION_ONLY')
        self.assertTrue(report['documentation_validated'])
        self.assertEqual((report['base_sha'], report['head_sha']), (self.base, head))
        self.assertEqual(report['head_tree'], self.git('rev-parse', 'HEAD^{tree}'))
        self.assertEqual(report['changed_paths'], ['docs/guide.md'])
        self.assertEqual(report['local_links_checked'], 4)

    def test_any_nonmarkdown_change_keeps_the_full_release_path(self):
        (self.root / 'README.md').write_text('# Updated\n')
        (self.root / 'app.py').write_text('answer = 43\n')
        self.commit()
        report = self.classify()
        self.assertEqual(report['classification'], 'APPLICATION_RELEASE')
        self.assertFalse(report['documentation_validated'])

    def test_renaming_code_to_markdown_cannot_hide_code_deletion(self):
        (self.root / 'app.py').rename(self.root / 'app.md')
        self.commit()
        report = self.classify()
        self.assertEqual(report['classification'], 'APPLICATION_RELEASE')
        self.assertIn('app.py', report['changed_paths'])

    def test_removed_markdown_is_classified_without_reading_absent_head_blob(self):
        (self.root / 'docs/old.md').unlink()
        self.commit()
        self.assertEqual(self.classify()['classification'], 'DOCUMENTATION_ONLY')

    def test_broken_changed_document_link_fails(self):
        (self.root / 'README.md').write_text('# Guide\n[Missing](docs/missing.md)\n')
        self.commit()
        with self.assertRaisesRegex(ValueError, 'DOCUMENT_LINK_MISSING'):
            self.classify()

    def test_conflict_marker_or_non_utf8_markdown_fails(self):
        for value in (b'# Guide\n<<<<<<< HEAD\n', b'# Guide\n\xff'):
            with self.subTest(value=value):
                (self.root / 'README.md').write_bytes(value)
                self.commit()
                with self.assertRaises(ValueError):
                    self.classify()

    def test_symlink_named_markdown_cannot_take_documentation_path(self):
        (self.root / 'README.md').unlink()
        (self.root / 'README.md').symlink_to('app.py')
        self.commit()
        with self.assertRaisesRegex(ValueError, 'DOCUMENT_NOT_REGULAR'):
            self.classify()

    def test_missing_base_wrong_head_and_dirty_checkout_fail_closed(self):
        (self.root / 'README.md').write_text('# Updated\n')
        self.commit()
        for base, head in (('0' * 40, None), (None, self.base)):
            with self.subTest(base=base, head=head), self.assertRaises(ValueError):
                self.classify(base=base, head=head)
        (self.root / 'app.py').write_text('uncommitted = True\n')
        with self.assertRaisesRegex(ValueError, 'CHECKOUT_DIRTY'):
            self.classify()

    def test_no_changes_cannot_claim_documentation_validation(self):
        with self.assertRaisesRegex(ValueError, 'IMPACT_EMPTY_DIFF'):
            self.classify()


    def test_impact_advice_for_test_addition_requires_full_first(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/test_fci.py").write_text("def test_fci(): pass\n")
        self.commit()
        module = importlib.import_module("scripts.porota_predeploy_impact")
        report = module.regression_advice(self.root, self.base, self.git("rev-parse", "HEAD"))
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["domains"], [])
        self.assertEqual(report["focal_test_paths"], [])
        self.assertTrue(report["full_release_quorum_required"])
        self.assertFalse(report["automatic_go"])

    def test_impact_advice_test_edit_mixed_with_mapped_code_is_full_first(self):
        (self.root / "tests").mkdir()
        test_file = self.root / "tests/test_fci.py"
        test_file.write_text("def test_fci(): assert True\n")
        module_file = self.root / "rc6_fund_paper_runtime.py"
        module_file.write_text("x=1\n")
        before = self.commit()
        test_file.write_text("def test_fci(): pass\n")
        module_file.write_text("x=2\n")
        head = self.commit()
        module = importlib.import_module("scripts.porota_predeploy_impact")
        report = module.regression_advice(self.root, before, head)
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["domains"], [])
        self.assertEqual(report["focal_test_paths"], [])
        self.assertTrue(report["full_release_quorum_required"])
        self.assertFalse(report["automatic_go"])

    def test_impact_advice_existing_test_only_edit_is_full_first(self):
        (self.root / "tests").mkdir()
        test_file = self.root / "tests/test_rc6_risk.py"
        test_file.write_text("def test_risk(): assert True\n")
        before = self.commit()
        test_file.write_text("def test_risk(): pass\n")
        head = self.commit()
        module = importlib.import_module("scripts.porota_predeploy_impact")
        report = module.regression_advice(self.root, before, head)
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["focal_test_paths"], [])
        self.assertTrue(report["full_release_quorum_required"])
        self.assertFalse(report["automatic_go"])

    def test_impact_advice_unmapped_or_security_change_is_full(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        for path in ("app.py", "Dockerfile", "requirements.lock.txt", "tests/conftest.py"):
            with self.subTest(path=path):
                dest = self.root / path
                dest.parent.mkdir(exist_ok=True)
                dest.write_text("changed\n")
                head = self.commit()
                report = module.regression_advice(self.root, self.base, head)
                self.assertEqual(report["mode"], "FULL_FIRST")
                self.assertTrue(report["full_release_quorum_required"])
                self.assertFalse(report["automatic_go"])

    def test_impact_advice_removed_test_does_not_qualify_focal(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/test_fci.py").write_text("def test_fci(): pass\n")
        before = self.commit()
        (self.root / "tests/test_fci.py").unlink()
        head = self.commit()
        module = importlib.import_module("scripts.porota_predeploy_impact")
        self.assertEqual(module.regression_advice(self.root, before, head)["mode"], "FULL_FIRST")

    def test_family_private_reviewed_consumer_chains(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        cases = {
            "am_us_equity_calendar_rc6.py": ("CEDEARS", [
                ["tests/test_rc6_cedear_underlying_calendar.py"], ["tests/test_rc6_us_equity_calendar_years.py"]]),
            "rc6_etf_native_paper_model.py": ("ETFS", [["tests/test_rc6_etf_native_paper_model.py"]]),
            "rc6_option_expiry_review.py": ("OPCIONES", [["tests/test_rc6_option_expiry_review.py"]]),
            "rc6_a3_book_contract.py": ("FUTUROS", [["rc6_futures_visor.py", "tests/test_rc6_visor_futures.py"]]),
            "rc6_caucion_fee_model.py": ("CAUCIONES", [["tests/test_rc6_a150_caucion_public_model.py"]]),
            "rc6_fund_paper_strategy.py": ("FCI", [["tests/test_rc6_fund_paper_strategy.py"]]),
        }
        for path, (family, chains) in cases.items():
            with self.subTest(family=family):
                target = self.root / path
                target.write_text("x=1\n")
                for chain in chains:
                    producer = path
                    for consumer in chain:
                        dest = self.root / consumer
                        dest.parent.mkdir(exist_ok=True)
                        dest.write_text("import " + Path(producer).stem + "\n")
                        producer = consumer
                before = self.commit()
                target.write_text("x=2\n")
                report = module.regression_advice(self.root, before, self.commit())
                self.assertEqual(report["mode"], "FOCAL_FIRST")
                self.assertEqual(report["domains"], [family])
                self.assertEqual(report["focal_test_paths"], sorted(c[-1] for c in chains))
                self.assertTrue(report["full_release_quorum_required"])
                self.assertFalse(report["automatic_go"])

    def test_shared_contracts_report_family_scope_but_force_full(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        for path, families in (
                ("rc6_iol_public_equity_cost_model.py", ["ACCIONES", "CEDEARS"]),
                ("rc6_fixed_income_terms_contract.py", ["BONOS", "LETRAS", "OBLIGACIONES"])):
            with self.subTest(path=path):
                target = self.root / path
                target.write_text("x=1\n")
                before = self.commit()
                target.write_text("x=2\n")
                report = module.regression_advice(self.root, before, self.commit())
                self.assertEqual(report["mode"], "FULL_FIRST")
                self.assertEqual(report["domains"], families)
                self.assertEqual(report["focal_test_paths"], [])
                self.assertTrue(report["full_release_quorum_required"])
                self.assertFalse(report["automatic_go"])

    def test_added_private_and_shared_symlink_change_are_unqualified(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        (self.root / "tests").mkdir()
        (self.root / "tests/test_rc6_a150_caucion_public_model.py").write_text(
            "import rc6_caucion_fee_model\n")
        before = self.commit()
        (self.root / "rc6_caucion_fee_model.py").write_text("x=1\n")
        report = module.regression_advice(self.root, before, self.commit())
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["domains"], [])
        target = self.root / "rc6_iol_public_equity_cost_model.py"
        target.write_text("x=1\n")
        before = self.commit()
        target.unlink()
        target.symlink_to("app.py")
        report = module.regression_advice(self.root, before, self.commit())
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["domains"], [])
        self.assertFalse(report["automatic_go"])

    def test_preexisting_unknown_dependency_still_requires_full(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        (self.root / "tests").mkdir()
        (self.root / "tests/test_rc6_a150_caucion_public_model.py").write_text(
            "import rc6_caucion_fee_model\n")
        target = self.root / "rc6_caucion_fee_model.py"
        target.write_text("import unknown_dependency\nx=1\n")
        before = self.commit()
        target.write_text("import unknown_dependency\nx=2\n")
        report = module.regression_advice(self.root, before, self.commit())
        self.assertEqual(report["mode"], "FULL_FIRST")
        self.assertEqual(report["focal_test_paths"], [])
        self.assertFalse(report["automatic_go"])

    def test_family_private_unknown_import_or_missing_consumer_is_full(self):
        module = importlib.import_module("scripts.porota_predeploy_impact")
        target = self.root / "rc6_caucion_fee_model.py"
        (self.root / "tests").mkdir()
        anchor = self.root / "tests/test_rc6_a150_caucion_public_model.py"
        anchor.write_text("import rc6_caucion_fee_model\n")
        for source in ("import unknown_dependency\nx=2\n",
                       'x=__import__("provider")\n', "x=2\n"):
            with self.subTest(source=source):
                target.write_text("x=1\n")
                before = self.commit()
                # The last case removes the actual static importing test.
                if source == "x=2\n":
                    anchor.unlink()
                target.write_text(source)
                report = module.regression_advice(self.root, before, self.commit())
                self.assertEqual(report["mode"], "FULL_FIRST")
                self.assertEqual(report["focal_test_paths"], [])
                self.assertFalse(report["automatic_go"])


class RequiredEvidenceBranchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / '.github/workflows/porota-predeploy-v2.yml'
        cls.workflow = yaml.safe_load(path.read_text())
        cls.command = cls.workflow['jobs']['release-evidence-required']['steps'][0]['run']

    def execute(self, **changes):
        environment = dict(os.environ, ADMISSION_RESULT='success', RESULT='success', SOURCE_SHA='a' * 40,
                           EXPECTED_SHA='a' * 40, BASE_SHA='b' * 40, EXPECTED_BASE_SHA='b' * 40,
                           CLASSIFICATION='DOCUMENTATION_ONLY', DOCUMENTATION_VALIDATED='true',
                           ARTIFACT_ID='', ARTIFACT_DIGEST='')
        environment.update(changes)
        # None denotes an absent environment variable, not a blank success.
        environment = {key: value for key, value in environment.items() if value is not None}
        return subprocess.run(['bash', '-c', self.command], env=environment,
                              capture_output=True, text=True, timeout=5)

    def test_documentation_success_does_not_claim_artifact_validation(self):
        result = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('DOCUMENTATION_ONLY', result.stdout)
        self.assertNotIn('RELEASE_VALIDATED=', result.stdout)

    def test_code_checkout_can_verify_historical_metadata_excluded_from_the_image(self):
        root = Path(__file__).resolve().parents[1]
        historical = [PurePosixPath(line) for line in (root / '.dockerignore').read_text().splitlines()
                      if line.startswith(('.release/', 'RC4_'))]
        self.assertTrue(historical)
        command = next(step['run'] for step in self.workflow['jobs']['artifact-gate']['steps']
                       if step.get('name') == 'Test code and actual PAPER HTTP behavior on the same image')
        code_mounts = command.split('code="$(docker create', 1)[1].split('OWNED_CIDS', 1)[0]
        mounted = {PurePosixPath(source) for source, target in
                   re.findall(r'src=\$PWD/([^,]+),dst=/app/([^,]+),readonly', code_mounts) if source == target}
        for path in historical:
            with self.subTest(path=path):
                self.assertTrue((root / path).is_file())
                self.assertTrue(any(mount == path or mount in path.parents for mount in mounted))

    def test_unproven_documentation_or_unknown_classification_cannot_pass(self):
        for change in ({'DOCUMENTATION_VALIDATED': 'false'}, {'ARTIFACT_ID': '123'},
                       {'BASE_SHA': 'c' * 40}, {'CLASSIFICATION': ''}, {'RESULT': 'failure'},
                       {'ADMISSION_RESULT': 'failure'}, {'ADMISSION_RESULT': 'skipped'},
                       {'ADMISSION_RESULT': ''}, {'ADMISSION_RESULT': None}):
            with self.subTest(change=change):
                self.assertNotEqual(self.execute(**change).returncode, 0)

    def test_application_requires_immutable_artifact_identity(self):
        release = {'CLASSIFICATION': 'APPLICATION_RELEASE', 'DOCUMENTATION_VALIDATED': 'false'}
        self.assertNotEqual(self.execute(**release).returncode, 0)
        result = self.execute(**release, ARTIFACT_ID='123', ARTIFACT_DIGEST='d' * 64)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('RELEASE_VALIDATED=', result.stdout)
        for admission in ('failure', 'skipped', '', None):
            with self.subTest(admission=admission):
                rejected = self.execute(**release, ARTIFACT_ID='123', ARTIFACT_DIGEST='d' * 64,
                                        ADMISSION_RESULT=admission)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertNotIn('RELEASE_VALIDATED=', rejected.stdout)

    def test_all_shell_blocks_parse(self):
        for job in self.workflow['jobs'].values():
            for step in job['steps']:
                if 'run' in step:
                    with self.subTest(step=step.get('name')):
                        result = subprocess.run(['bash', '-n'], input=step['run'], text=True,
                                                capture_output=True, timeout=5)
                        self.assertEqual(result.returncode, 0, result.stderr)

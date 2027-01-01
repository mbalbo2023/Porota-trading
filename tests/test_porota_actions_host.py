import copy
import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import porota_actions_host as host


def disk_policy_fixture(repo, *, release=None):
    rel = Path('ops/policy/rc6-disk-housekeeping-v1.json')
    raw = (host.REPO/rel).read_bytes()
    target = repo / ('source' if release else '') / rel
    target.parent.mkdir(parents=True)
    target.write_bytes(raw)
    if release:
        manifest = json.dumps({
            'files': [{'path': str(rel), 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}]
        }).encode()
        (release/'porota-deploy-bundle-v2-manifest.json').write_bytes(manifest)
        release_path = release/'release.json'
        doc = json.loads(release_path.read_bytes())
        doc['members']['porota-deploy-bundle-v2-manifest.json'] = {
            'sha256': hashlib.sha256(manifest).hexdigest(), 'bytes': len(manifest)}
        release_path.write_text(json.dumps(doc))


def detail_counts(rows=3):
    return {"available": rows, **dict.fromkeys(host.DASHBOARD_DETAIL_CHECKS, rows),
            "daily_risk_contract": True,
            "table_coverage": {"tables": [{"rows": rows, "triggers": rows, "invalid_rows": 0}],
                               "unscoped_rows": 0, "other_tables": 0, "unique_targets": True}}


def full_browser_receipt():
    from scripts import rc6_dashboard_playwright_postdeploy as visual
    details = detail_counts()
    controls = {"non_row_dialogs": 0, "dialogs_closed_by_button": 0, "disclosures": 0,
                "disclosures_checked": 0, "filters": 0, "filters_checked": 0, "pagination": "NO_NEXT_PAGE"}
    unknown = {"total": 0}
    menu = dict.fromkeys(("primary_destinations_match", "subview_destinations_match",
                          "active_primary", "active_subview"), True)
    paths = list(visual.CANONICAL_PATHS)
    totals = {key: len(paths) * details[key] for key in ("available", *host.DASHBOARD_DETAIL_CHECKS)}
    return {"paper_only_navigation": dict(visual.RETIRED_PRESENTATION),
            "menu_navigation_count": len(paths), "first_page_details": totals,
            "tablet_first_page_details": totals.copy(), "unverified_labels": unknown,
            "secondary_unverified_labels": unknown, "tablet_detail_labels": unknown,
            "routes": [{"path": path, "verified": True, "menus": menu, "controls": controls,
                        "first_page_details": copy.deepcopy(details), "tablet_first_page_details": copy.deepcopy(details)}
                       for path in paths],
            "selected_identity": {"state": "CHECKED", "unverified_labels": unknown,
                                  "routes": [{"details": copy.deepcopy(details), "controls": controls} for _ in range(4)]}}


class HostTransportTests(unittest.TestCase):
    def setUp(self):
        self.release = {'source_sha': 'a'*40, 'source_tree': 'b'*40, 'image_id': 'sha256:'+'c'*64}
        self.receipt = {**self.release, 'schema': 'porota.rootless.deploy.v1', 'state': 'VALIDADO_RUNTIME',
                        'phase': 'COMPLETE', 'operating_mode': 'PRODUCTION_PAPER', 'execution_mode': 'SIMULATION',
                        'real_orders_sent': 0, 'roles': {'observer': 'd'*64, 'dashboard': 'e'*64},
                        'ppi_watch_touched': False, 'boca_touched': False,
                        'health': {'dashboard': 'healthy', 'observer': 'running', 'orders_guard': 'BLOCKED'},
                        'cleanup': {'state': 'COMPLETE', 'reclaimed_bytes': 0}}

    def paper_runtime_fixture(self):
        resources = {name: {'cpu_max': 'max 100000', 'cpu_weight': weight, 'memory_max': 'max'}
                     for name, weight in (('observer', 200), ('dashboard', 100))}
        return {**self.receipt, 'runtime_topology': 'PAPER_ONLY_V1', 'market_provider': 'IOL_REST',
                'health': {**self.receipt['health'], 'resources': resources, 'retired_history_unchanged': False,
                           'retired_non_cold2_history_unchanged': True,
                           'cold2_archive_policy': 'DECOMMISSIONED_OUT_OF_SCOPE'},
                'retired_runtime_history': {'state': 'RETIRED_NON_COLD2_HISTORY_PRESERVED',
                    'analytical_completion': 'NO_VERIFICADO', 'historical_files_modified': False,
                    'inventory': {'schema': 'rc6.retired-history.v3', 'inventory_sha256': 'a'*64,
                                  'cold2_archive_policy': 'DECOMMISSIONED_OUT_OF_SCOPE',
                                  'files': 1, 'entries': 1, 'bytes': 1}}}

    def test_current_paper_receipt_requires_explicit_native_market_provider(self):
        valid = {**self.paper_runtime_fixture(), "market_provider": "IOL_REST"}
        host.validate_runtime_receipt(valid, self.release, 0, require_paper_only=True)
        for provider in (None, "PPI", "", "UNKNOWN"):
            with self.subTest(provider=provider):
                wrong = {**valid, "market_provider": provider}
                if provider is None:
                    wrong.pop("market_provider")
                with self.assertRaisesRegex(ValueError, "PAPER_ONLY_PROVIDER_REQUIRED"):
                    host.validate_runtime_receipt(wrong, self.release, 0, require_paper_only=True)

    def test_live_v3_history_excludes_cold2_and_old_v1_is_historical_only(self):
        value = self.paper_runtime_fixture()
        host.validate_runtime_receipt(value, self.release, 0, require_paper_only=True,
                                      require_current_history=True)
        for bad in ("cold2_custody", "cold2_pending"):
            with self.assertRaisesRegex(ValueError, "RETIRED_HISTORY_CUSTODY_UNVERIFIED"):
                host.validate_runtime_receipt({**value, bad: {}}, self.release, 0, require_paper_only=True,
                                              require_current_history=True)
        for field, replacement in (("cold2_archive_policy", "PRESERVED"), ("retired_history_unchanged", True),
                                   ("retired_non_cold2_history_unchanged", False)):
            wrong = copy.deepcopy(value)
            wrong["health"][field] = replacement
            with self.assertRaisesRegex(ValueError, "RETIRED_HISTORY_CUSTODY_UNVERIFIED"):
                host.validate_runtime_receipt(wrong, self.release, 0, require_current_history=True)
        for field, replacement in (("cold2_archive_policy", "PRESERVED"), ("schema", "rc6.retired-history.v2"),
                                   ("opaque_cold2_roots", 2)):
            wrong = copy.deepcopy(value)
            wrong["retired_runtime_history"]["inventory"][field] = replacement
            with self.assertRaisesRegex(ValueError, "RETIRED_HISTORY_CUSTODY_UNVERIFIED"):
                host.validate_runtime_receipt(wrong, self.release, 0, require_current_history=True)
        historical = copy.deepcopy(value)
        historical["retired_runtime_history"]["state"] = "RETIRED_HISTORY_PRESERVED"
        historical["retired_runtime_history"]["inventory"]["schema"] = "rc6.retired-history.v1"
        historical["retired_runtime_history"]["inventory"].pop("cold2_archive_policy")
        historical["health"].pop("cold2_archive_policy")
        historical["health"].pop("retired_non_cold2_history_unchanged")
        historical["health"]["retired_history_unchanged"] = True
        host.validate_runtime_receipt(historical, self.release, 0, require_paper_only=True)
        with self.assertRaisesRegex(ValueError, "RETIRED_HISTORY_CUSTODY_UNVERIFIED"):
            host.validate_runtime_receipt(historical, self.release, 0, require_current_history=True)

    def test_only_complete_exact_paper_runtime_is_accepted(self):
        host.validate_runtime_receipt(self.receipt, self.release, 0)

    def test_shadow_maintenance_requires_explicit_pause_and_both_physical_fences(self):
        digest = '1' * 64
        proof = {'state': 'RETIRED_ZERO_EPOCHS', 'receipt_sha256': digest,
                 'issued_at_ar': '2026-12-23T10:05:47-03:00',
                 'verified_at': '2026-12-23T16:00:00+00:00',
                 'operator_comment_id': 123, 'rearm_run_id': 456,
                 'predecessor_sha': 'e' * 40, 'predecessor_tree': 'f' * 40,
                 'predecessor_attempt': '100-1', 'retired_roles': ['dashboard', 'observer', 'shadow']}
        continuity = {'schema': 'rc6.deferred-deploy-continuity.v1',
                      'checked_at': '2026-12-23T15:59:00+00:00',
                      'state': 'ACTIVE_WINDOW', 'phase': 'OPEN', 'enabled': True,
                      'source_sha': proof['predecessor_sha'], 'source_tree': proof['predecessor_tree'],
                      'epoch_count': 0, 'bridged_count': 0, 'bytes_total': 0, 'unbridged': [],
                      'maintenance_pause': proof}
        drain = {'state': 'RESTORED', 'unit': 'porota-iol-shadow-collector-rc6.timer',
                 'timer_active_before': 'active', 'timer_active_after': 'active',
                 'timer_enabled_before': 'enabled', 'timer_enabled_after': 'enabled',
                 'timer_config_sha256': '2' * 64, 'service_drained': True, 'service_force_stopped': False}
        receipt = {**self.receipt, 'deferred_deploy_continuity': continuity, 'collector_drain': drain}
        host.validate_runtime_receipt(receipt, self.release, 0, shadow_maintenance_pause_sha256=digest)
        host.validate_runtime_receipt(receipt, self.release, 0)  # persisted audit
        for wrong in (None, '3' * 64):
            with self.assertRaisesRegex(ValueError, 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt(receipt, self.release, 0, shadow_maintenance_pause_sha256=wrong)
        for field, value in (('epoch_count', 1), ('bytes_total', True), ('unbridged', [{}]),
                             ('phase', 'CLOSED'), ('schema', 'other'), ('checked_at', '2026-12-23T16:01:00+00:00'),
                             ('maintenance_pause', {**proof, 'state': 'PREPARED'}),
                             ('maintenance_pause', {**proof, 'issued_at_ar': '2026-12-22T10:05:47-03:00'}),
                             ('maintenance_pause', {**proof, 'retired_roles': ['observer', 'shadow']})):
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt({**receipt, 'deferred_deploy_continuity': {**continuity, field: value}},
                    self.release, 0, shadow_maintenance_pause_sha256=digest)
        for field, value in (('state', 'DRAINED'), ('timer_active_after', 'inactive'),
                             ('timer_enabled_after', 'disabled'), ('service_force_stopped', True),
                             ('unit', 'foreign.timer'), ('service_drained', False)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt({**receipt, 'collector_drain': {**drain, field: value}},
                    self.release, 0, shadow_maintenance_pause_sha256=digest)
        with self.assertRaisesRegex(ValueError, 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt({**receipt, 'collector_drain': {
                **drain, 'timer_active_before': 'inactive', 'timer_active_after': 'inactive'}},
                self.release, 0, shadow_maintenance_pause_sha256=digest)
        with self.assertRaisesRegex(ValueError, 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt({**self.receipt, 'deferred_deploy_continuity': {
                k: v for k, v in continuity.items() if k != 'maintenance_pause'}}, self.release, 0)

    def test_retired_maintenance_route_is_no_longer_callable(self):
        import inspect
        self.assertNotIn('shadow_maintenance_pause_sha256', inspect.signature(host.execute).parameters)
        with patch.object(host, 'connection', side_effect=AssertionError('must not connect')):
            for operation in ('deploy', 'migrate'):
                with self.subTest(operation=operation), self.assertRaises(TypeError):
                    host.execute(operation, Path('.'), shadow_maintenance_pause_sha256='1'*64)

    def test_admin_approval_is_exact_owner_candidate_target_and_plan(self):
        request = {'target_sha256': 'a'*64, 'approval_comment_id': '123', 'plan_sha256': 'b'*64}
        env = {'GITHUB_REPOSITORY': 'mbalbo2023/Porota-trading', 'GITHUB_ACTOR': 'mbalbo2023',
               'GITHUB_TRIGGERING_ACTOR': 'mbalbo2023', 'GH_TOKEN': 'fake'}
        text = ('POROTA_FI_ADMIN_CANCEL_V1 candidate_sha=' + self.release['source_sha'] +
                ' target_sha256=' + request['target_sha256'] + ' plan_sha256=' + request['plan_sha256'])
        comment = {'id': 123, 'user': {'login': 'mbalbo2023'}, 'author_association': 'OWNER',
                   'issue_url': 'https://api.github.com/repos/mbalbo2023/Porota-trading/issues/980',
                   'body': 'Explicit PAPER authorization only.\n' + text}
        with patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0,
                json.dumps(comment).encode(), b'')):
            host.verify_fi_admin_approval(request, self.release, env)
            with self.assertRaisesRegex(ValueError, 'FI_ADMIN_APPROVAL_OWNER_UNVERIFIED'):
                host.verify_fi_admin_approval(request, self.release, {**env, 'GITHUB_TRIGGERING_ACTOR': 'other'})
        for key, value in (('id', 124), ('user', {'login': 'other'}), ('author_association', 'MEMBER'),
                           ('issue_url', 'https://api.github.com/repos/other/project/issues/980'),
                           ('body', text.replace(request['target_sha256'], 'e'*64)),
                           ('body', 'not an exact approval line ' + text)):
            with self.subTest(key=key), patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps({**comment, key: value}).encode(), b'')):
                with self.assertRaisesRegex(ValueError, 'FI_ADMIN_APPROVAL_UNVERIFIED'):
                    host.verify_fi_admin_approval(request, self.release, env)

    def test_admin_request_requires_matching_poststartup_physical_receipt(self):
        request = {'target_sha256': 'a'*64, 'approval_comment_id': '123', 'plan_sha256': 'b'*64}
        proof = {**request, 'policy': 'POROTA_FI_ADMIN_CANCEL_V1', 'state': 'CANCELLED_ADMIN',
                 'count': 1, 'real_orders_sent': 0, 'market_sale_created': False, 'real_routes_used': [],
                 'writer_reserved_through_retire': True, 'fund_prefixes_unchanged_at_commit': True,
                 'verified_after_start': True, 'receipt_sha256': 'c'*64,
                 'predecessor_source_sha': 'e'*40, 'predecessor_source_tree': 'f'*40,
                 'predecessor_attempt': '99-1'}
        receipt = {**self.receipt, 'fi_admin_cancellation': proof, 'paper_exit_continuity': {
            'writer_reserved_through_retire': True, 'native_ledger_sha256': 'f'*64,
            'native_prefixes_verified_after_start': True}}
        host.validate_runtime_receipt(receipt, self.release, 0, fi_admin=request)
        host.validate_runtime_receipt(receipt, self.release, 0)  # persisted audit receipt
        with self.assertRaisesRegex(ValueError, 'FI_ADMIN_UNREQUESTED_RECEIPT'):
            host.validate_runtime_receipt(receipt, self.release, 0, fi_admin=None)
        with self.assertRaisesRegex(ValueError, 'FI_ADMIN_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt(self.receipt, self.release, 0, fi_admin=request)
        for key, value in (('state', 'PLAN_VALIDATED'), ('target_sha256', 'd'*64), ('real_orders_sent', False),
                           ('market_sale_created', True), ('verified_after_start', False),
                           ('fund_prefixes_unchanged_at_commit', False), ('predecessor_source_sha', self.release['source_sha'])):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'FI_ADMIN_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt({**receipt, 'fi_admin_cancellation': {**proof, key: value}},
                                              self.release, 0, fi_admin=request)
        with self.assertRaisesRegex(ValueError, 'FI_ADMIN_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt({**receipt, 'fi_admin_cancellation': {**proof, 'target_sha256': 'raw'}},
                                          self.release, 0)
        with self.assertRaisesRegex(ValueError, 'FI_ADMIN_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt({**receipt, 'paper_exit_continuity': {
                **receipt['paper_exit_continuity'], 'native_prefixes_verified_after_start': False}},
                self.release, 0, fi_admin=request)

    def test_incomplete_learning_custody_is_exact_and_never_completed(self):
        plan = {'schema': 'rc6.shadow-deferred-incomplete-custody.v1', 'state': 'INCOMPLETE_CUSTODY_READY',
                'source_sha': 'd'*40, 'source_tree': 'e'*40, 'session': '2026-12-22',
                'producer_epoch': '1'*64, 'source_identity': '2'*64, 'seal_sha': '3'*64,
                'final_terminal_sha': '4'*64, 'journal_head': '5'*64, 'raw_sha256': '6'*64,
                'selector_sha256': '7'*64, 'final_sequence': 627, 'committed_attempts': 326,
                'failed_attempts': 301, 'planned_base': 3, 'captured': 2, 'processed': 0,
                'backlog': 2, 'unresolved_sequence': 6, 'raw_bytes': 589824, 'selector_bytes': 1048576,
                'unresolved_reason': 'DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED',
                'real_orders_sent': 0, 'provider_requests': 0, 'seal_complete': False,
                'continuity_verified': True, 'bridge_present': False, 'learning_complete': False,
                'decision_effect': 'NONE', 'source_database_effect': 'READ_ONLY',
                'external_custody': 'NOT_CLAIMED', 'disposal': 'NOT_AUTHORIZED'}

        def build(changes=None):
            value = {**plan, **(changes or {})}
            value['plan_sha256'] = host._custody_digest(value)
            proof = {**value, 'state': 'INCOMPLETE_CUSTODY_VERIFIED', 'custody': 'LOCAL_TERMINAL_INCOMPLETE'}
            proof['receipt_sha256'] = host._custody_digest(proof)
            image = {'source_sha': value['source_sha'], 'source_tree': value['source_tree'],
                     'image_id': 'sha256:'+'8'*64, 'scope': 'EXACT_PREDECESSOR_IMAGE_OFFLINE_ONLY',
                     'release_manifest_sha256': '9'*64}
            coordinates = {k: value[k] for k in ('source_sha', 'source_tree', 'session', 'producer_epoch')}
            entry = {'state': 'INCOMPLETE_CUSTODY_VERIFIED', 'candidate_sha': self.release['source_sha'],
                     'candidate_tree': self.release['source_tree'], 'predecessor_sha': value['source_sha'],
                     'predecessor_tree': value['source_tree'], 'predecessor_attempt': '99-1',
                     'predecessor_image_id': image['image_id'], 'plan': value, 'receipt': proof}
            return {**self.receipt, 'deferred_incomplete_custody': [entry],
                    'deferred_recovery_custody': [image],
                    'deferred_deploy_continuity': {'state': 'UNBRIDGED_EVIDENCE', 'phase': 'CLOSED',
                    'recovery_state': 'INCOMPLETE_CUSTODY_VERIFIED', 'unbridged': [coordinates],
                    'incomplete_plan_sha256': value['plan_sha256'], 'predecessor_image_custody_verified': True,
                    'predecessor_image_retained': True}}

        valid = build()
        host.validate_runtime_receipt(valid, self.release, 0)
        for key, value in (('learning_complete', True), ('bridge_present', True), ('seal_complete', True),
                           ('continuity_verified', False), ('failed_attempts', 0), ('unresolved_sequence', 7),
                           ('real_orders_sent', False), ('provider_requests', 1), ('decision_effect', 'PAPER'),
                           ('disposal', 'AUTHORIZED')):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt(build({key: value}), self.release, 0)
        for key in ('deferred_incomplete_pending', 'fi_admin_pending_custody'):
            with self.assertRaisesRegex(ValueError, 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt({**valid, key: {}}, self.release, 0)
        for key in ('deferred_incomplete_custody', 'deferred_recovery_custody'):
            with self.assertRaisesRegex(ValueError, 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'):
                host.validate_runtime_receipt({**valid, key: []}, self.release, 0)
        tampered = copy.deepcopy(valid)
        tampered['deferred_incomplete_custody'][0]['receipt']['raw_bytes'] += 1
        with self.assertRaisesRegex(ValueError, 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt(tampered, self.release, 0)
        tampered = copy.deepcopy(valid)
        tampered['deferred_deploy_continuity']['predecessor_image_retained'] = False
        with self.assertRaisesRegex(ValueError, 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'):
            host.validate_runtime_receipt(tampered, self.release, 0)
        # Historical valid custody is carried forward, not tied to a new promotion.
        next_release = {**self.release, 'source_sha': 'f'*40, 'source_tree': '0'*40}
        host.validate_runtime_receipt({**valid, **next_release,
            'deferred_deploy_continuity': {'state': 'NO_ACTIVE_EPOCH'}}, next_release, 0)

    def test_green_exit_does_not_substitute_runtime_evidence(self):
        for key, value in [('state', 'DESPLEGADO'), ('phase', 'POSTFLIGHT'), ('source_sha', 'f'*40),
                           ('image_id', 'sha256:'+'f'*64), ('real_orders_sent', None),
                           ('real_orders_sent', False), ('real_orders_sent', 1),
                           ('ppi_watch_touched', True), ('boca_touched', True), ('roles', {}),
                           ('health', {'dashboard': 'starting'}), ('cleanup', {'state': 'INCOMPLETE'})]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                host.validate_runtime_receipt({**self.receipt, key: value}, self.release, 0)

    def test_nonzero_ssh_exit_is_failure_even_with_green_json(self):
        with self.assertRaises(ValueError):
            host.validate_runtime_receipt(self.receipt, self.release, 79)

    def test_promote_sends_only_the_verified_download_receipt(self):
        release = {**self.release, 'build_run_id': 70, 'build_run_attempt': 1, 'image_size_bytes': 1,
                   'members': {'porota-predeploy-image.tar.gz': {'bytes': 1},
                               'porota-deploy-bundle-v2.tgz': {'bytes': 1}}}
        download = {**self.release, 'schema': 'porota.release.download.v1',
                    'deployment_sha': 'd'*40, 'run_id': 70, 'run_attempt': 1,
                    'artifact_id': 88, 'artifact_digest': 'sha256:'+'e'*64}
        raw = json.dumps(download).encode()
        runtime = {**self.paper_runtime_fixture(), 'deployment_sha': download['deployment_sha'],
                   'download_receipt_sha256': hashlib.sha256(raw).hexdigest()}
        calls = []

        def remote(_connection, command, **_kwargs):
            calls.append(command)
            if host.STAGE_CREATE in command:
                return subprocess.CompletedProcess(command, 0,
                    b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
            if host.SCHEDULER_UNIT_PROBE in command:
                if command[-1] == 'health':
                    return subprocess.CompletedProcess(command, 0, json.dumps({
                        **self.release, 'schema': 'porota.rootless.job.v1', 'state': 'EXECUTED',
                        'real_orders_sent': 0, 'commands': [{'source': 'IOL_REST', 'exit_code': 0,
                                                           'result': 'HEALTHY'}],
                    }).encode(), b'')
                self.assertEqual(command[-1], 'paper_opening')
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    **self.release, 'schema': 'porota.rootless.job.v1',
                    'state': 'EXECUTED', 'real_orders_sent': 0, 'commands': [
                        {'source': 'PAPER_RELEASE_REVALIDATION', 'exit_code': 0,
                         'result': 'GO_PAPER_SCALPING', 'reason': 'PAPER_CURRENT_RELEASE_REVALIDATED'}],
                }).encode(), b'')
            return subprocess.CompletedProcess(command, 0, json.dumps(runtime).encode(), b'')

        def transfer(command, **_kwargs):
            self.assertEqual(Path(command[-2]).name, 'download.json')
            self.assertEqual(Path(command[-2]).read_bytes(), raw)
            return subprocess.CompletedProcess(command, 0, b'', b'')

        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo/'source/scripts').mkdir(parents=True)
            (repo/'source/scripts/rc6_iol_rest_units.py').write_bytes(b'installer')
            release_dir = repo/'release'
            release_dir.mkdir()
            (release_dir/'release.json').write_text(json.dumps(release))
            (repo/'download.json').write_bytes(raw)
            disk_policy_fixture(repo, release=release_dir)
            env = {'GITHUB_RUN_ID': '99', 'GITHUB_RUN_ATTEMPT': '1'}
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext((['ssh'], ['scp'], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=remote), \
                 patch.object(host.subprocess, 'run', side_effect=transfer), \
                 patch('scripts.porota_release.verify_release', return_value=release), \
                 patch('scripts.porota_actions_release.promotion_source',
                       return_value=(release['source_sha'], release['source_tree'])), \
                 patch.object(host, 'iol_rest_units', side_effect=lambda *_: {}), \
                 patch.object(host, 'installed_iol_postflight', return_value={'state':'OBSERVED'}), \
                 patch.object(host, 'runner_isolated_replay', return_value={'status':'PASS'}), \
                 patch.object(host, 'release_evidence_postflight', return_value={'state':'OBSERVED','result':'REFRESHED'}), \
                 patch('scripts.porota_actions_release.git', return_value='f'*40) as head:
                with self.assertRaisesRegex(ValueError, 'DOWNLOAD_DEPLOYMENT_CHECKOUT_MISMATCH'):
                    host.execute('deploy', repo, release_dir, env=env)
                self.assertEqual(calls, [])
                head.return_value = download['deployment_sha']
                observed = host.execute('deploy', repo, release_dir, env=env)
                opening = observed.pop('paper_opening')
                self.assertEqual(opening['result'], 'GO_PAPER_SCALPING')
                phases = observed.pop('deployment_phases')
                self.assertEqual(phases['physical_installation']['state'], 'DESPLEGADO')
                self.assertEqual(phases['initial_health']['state'], 'VALIDADO_RUNTIME')
                observed.pop('iol_rest')
                observed.pop('collector_retirement')
                self.assertEqual(observed.pop('installed_inventory'), {'state':'OBSERVED'})
                self.assertEqual(observed.pop('synthetic_replay'), {'status':'PASS'})
                self.assertEqual(observed.pop('release_evidence'), {'state':'OBSERVED','result':'REFRESHED'})
                self.assertEqual(observed, {**runtime, 'transfer_cleanup': 'COMPLETE'})
                runtime.pop('download_receipt_sha256')
                with self.assertRaisesRegex(host.HostFailure, 'RUNTIME_DEPLOYMENT_PROVENANCE_MISMATCH'):
                    host.execute('deploy', repo, release_dir, env=env)

    def promotion_evidence(self):
        from scripts.rc6_iol_installed_inventory import OBSERVER_TABLES, HISTORY_TABLES
        from tests.test_porota_rootless_jobs import release_details, eod_details, FUND_MARKER
        from scripts.porota_rootless_jobs import fund_collection_receipt
        def snapshot(tables):
            return dict(state='OBSERVED', query_only=True, schema_version=1, tables_missing=[],
                        query_failures={}, rows={k: 1 for k in tables})
        stamp = '2026-12-11T19:50:00+00:00'
        databases = {
            'observer': dict(snapshot(OBSERVER_TABLES), paper_mode='PRODUCTION_PAPER', real_orders_sent=0,
                             observer_state_quick_check=True, latest_candle_at=stamp, last_ingested_candle_at=stamp,
                             candle_series_by_source=[dict(source='IOL_REST_TRADE_SAMPLE', rows=1, resolution='1m')]),
            'history': dict(snapshot(HISTORY_TABLES), canonical_by_source=[dict(source='IOL_REST', rows=1)],
                            versions_by_source=[dict(source='IOL_REST', rows=1)]),
        }
        coordinates = {**self.release, 'attempt': '99-1'}
        details = {**release_details(self.release['source_sha']), 'native_eod': eod_details(self.release['source_sha'])}
        runtime = {**self.receipt, **coordinates, 'market_provider': 'IOL_REST',
                   'paper_opening': {'state': 'OBSERVED', 'reason': 'BYMA_NON_OPERATIONAL_DAY'},
                   'release_evidence': {**coordinates, 'state': 'OBSERVED', 'result': 'REFRESHED',
                                        'source': 'RC6_RELEASE_EVIDENCE', 'exit_code': 0, 'details': details,
                                        'fund_collection': 'UPDATED', 'fund_collection_receipt': fund_collection_receipt(FUND_MARKER)},
                   'installed_inventory': {**coordinates, 'runtime': databases,
                       'scheduler': {'state': 'OBSERVED', 'requested_units': 5,
                       'observed_units': 5, 'operational_ppi_units': {}, 'scheduled_t10': {'state': 'NOT_DUE'},
                       'critical_bindings': {'state': 'VALIDADO_RUNTIME'}},
                       'read_only': True, 'real_orders_sent': 0},
                   'synthetic_replay': {**coordinates, 'status': 'PASS', 'multi_instrument_replay': {'status': 'PASS'},
                       'network': 'NONE', 'operational_mounts': 0, 'real_orders_sent': 0,
                       'execution_location': 'GITHUB_ACTIONS_RUNNER',
                       'fixture_storage': {'kind': 'ANONYMOUS_LOCAL_VOLUME', 'mounted': 1, 'remaining': 0}}}
        from tests.test_rc6_runtime_functional_postflight import functional_case, NOW
        from scripts import rc6_installed_runtime_metrics as functional
        manager, live, inventory, _ = functional_case(Path('/fixture'))
        for key in ('runtime_topology', 'database', 'iol_read_rate_mode', 'iol_reads_per_minute',
                    'operator_pause', 'deployment_phases'):
            runtime[key] = live[key]
        runtime['installed_inventory']['dashboard'] = inventory['dashboard']
        with patch.object(functional, 'database_snapshot', return_value=live['database']):
            runtime['installed_inventory']['runtime_functional_health'] = functional.observe_runtime_functional_health(
                manager, runtime, installed_inventory=runtime['installed_inventory'], now=NOW)
        timer = 'porota-iol-observation-rc6.timer'
        service = 'porota-iol-observation-rc6.service'
        transition = {'timer': timer, 'archive_sha256': 'a' * 64, 'old_masked': True,
                      'calendar_preserved': True, 'service_force_stopped': False}
        runtime['collector_retirement'] = {'collector_transition': {**transition, 'state': 'FENCED'}}
        runtime['iol_rest'] = {'collector_transition': {**transition, 'state': 'EFFECTIVE',
                                                      'timer_active': 'active', 'timer_enabled': 'enabled'}}
        masks = {'load': 'masked', 'active': 'inactive', 'enabled': 'masked'}
        runtime['installed_inventory']['scheduler'].update(
            timers={timer: {'active': 'active', 'enabled': 'enabled', 'binding': 'MATCH',
                            'service_observed': service},
                    'porota-iol-shadow-collector-rc6.timer': masks.copy()},
            services={service: {'load': 'loaded'}, 'porota-iol-shadow-collector-rc6.service': masks.copy()})
        dashboard = {**coordinates, 'state': 'VERIFICADO', 'schema': 'porota.dashboard.playwright.v1',
                     'dashboard_cid': runtime['roles']['dashboard'], 'read_only': True, 'real_orders_sent': 0,
                     'coverage_scope': host.DASHBOARD_EXPLAINED_SCOPE,
                     'trader_detail_comparison': host.DASHBOARD_DETAIL_COMPARISON,
                     'trader_sql_reconciliation_state': 'NO_VERIFICADO', **full_browser_receipt()}
        from scripts.rc6_trader_sql_audit import SCHEMA, SCOPE, CHECK_NAMES, GAP_NAMES
        dashboard['trader_source_sql_audit'] = {
            'schema': SCHEMA, 'scope': SCOPE, 'state': 'NO_VERIFICADO',
            'universal_sql_state': 'NO_VERIFICADO', 'source_sha': coordinates['source_sha'],
            'source_tree': coordinates['source_tree'], 'observed_at': stamp,
            'read_only': True, 'query_only': True, 'snapshot_transaction': True,
            'provider_requests': 0, 'real_orders_sent': 0,
            'checks': {name: {'state': 'NO_VERIFICADO', 'reason': 'TRADER_SOURCE_SAFETY_UNVERIFIED'}
                       for name in CHECK_NAMES}, 'gaps': list(GAP_NAMES)}
        host.deployment_phases(runtime, host_verified=True)
        return runtime, dashboard

    def test_effective_calendar_precedes_installed_inventory_and_daily_evidence(self):
        release = {**self.release, 'build_run_id': 70, 'build_run_attempt': 1, 'image_size_bytes': 1,
                   'members': {'porota-predeploy-image.tar.gz': {'bytes': 1},
                               'porota-deploy-bundle-v2.tgz': {'bytes': 1}}}
        download = {**self.release, 'schema': 'porota.release.download.v1', 'deployment_sha': 'd'*40,
                    'run_id': 70, 'run_attempt': 1, 'artifact_id': 88, 'artifact_digest': 'sha256:'+'e'*64}
        raw = json.dumps(download).encode()
        runtime = {**self.paper_runtime_fixture(), 'market_provider': 'IOL_REST', 'deployment_sha': 'd'*40,
                   'download_receipt_sha256': hashlib.sha256(raw).hexdigest()}
        phases = []

        def remote(_ssh, command, **kwargs):
            if host.STAGE_CREATE in command:
                return subprocess.CompletedProcess(command, 0,
                    b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
            return subprocess.CompletedProcess(command, 0, json.dumps(runtime).encode(), b'')

        def units(_ssh, _installer, mode):
            phases.append(mode)
            return {'state': 'EFFECTIVE' if mode == 'install' else 'PREFLIGHT_OK'}

        def installed(_ssh, _stage, _release, _attempt, mode, **kwargs):
            phases.append(mode)
            return {'status': 'PASS'}

        def scheduled(_ssh, _release, role, _source):
            phases.append(role)
            return {'state': 'OBSERVED', 'result': 'REFRESHED'}

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / 'source/scripts').mkdir(parents=True)
            (repo / 'source/scripts/rc6_iol_rest_units.py').write_text('pass\n')
            release_dir = repo / 'release'
            release_dir.mkdir()
            (release_dir / 'release.json').write_text(json.dumps(release))
            (repo / 'download.json').write_bytes(raw)
            disk_policy_fixture(repo, release=release_dir)
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext(([], [], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=remote), \
                 patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)), \
                 patch('scripts.porota_release.verify_release', return_value=release), \
                 patch('scripts.porota_actions_release.promotion_source', return_value=(release['source_sha'], release['source_tree'])), \
                 patch('scripts.porota_actions_release.git', return_value=download['deployment_sha']), \
                 patch.object(host, 'iol_rest_units', side_effect=units), \
                 patch.object(host, 'installed_iol_postflight', side_effect=installed), \
                 patch.object(host, 'runner_isolated_replay', side_effect=lambda *_: phases.append('runner_replay') or {'status': 'PASS'}), \
                 patch.object(host, 'scheduler_postflight', side_effect=scheduled):
                host.execute('deploy', repo, release_dir, env={'GITHUB_RUN_ID': '99', 'GITHUB_RUN_ATTEMPT': '1'})
        self.assertEqual(phases, ['preflight', 'retire-collector', 'install', 'inventory', 'runner_replay', 'paper_opening',
                                  'release_evidence', 'health'])

        phases.clear()
        failure = host.IOLUnitFailure('IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED',
                                      {'canonical_execution_profile': False, 'loaded': True,
                                       'unknown': True, 'direct_command': 'private argv'})
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / 'source/scripts').mkdir(parents=True)
            (repo / 'source/scripts/rc6_iol_rest_units.py').write_text('pass\n')
            release_dir = repo / 'release'
            release_dir.mkdir()
            (release_dir / 'release.json').write_text(json.dumps(release))
            (repo / 'download.json').write_bytes(raw)
            disk_policy_fixture(repo, release=release_dir)
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext(([], [], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=AssertionError('must not stage after preflight rejection')), \
                 patch('scripts.porota_release.verify_release', return_value=release), \
                 patch('scripts.porota_actions_release.promotion_source', return_value=(release['source_sha'], release['source_tree'])), \
                 patch('scripts.porota_actions_release.git', return_value=download['deployment_sha']), \
                 patch.object(host, 'iol_rest_units', side_effect=failure):
                with self.assertRaises(host.HostFailure) as caught:
                    host.execute('deploy', repo, release_dir, env={'GITHUB_RUN_ID': '99', 'GITHUB_RUN_ATTEMPT': '1'})
        self.assertEqual(caught.exception.receipt['phase'], 'IOL_UNIT_PREFLIGHT')
        self.assertEqual(caught.exception.receipt['iol_unit_checks'],
                         {'canonical_execution_profile': False, 'loaded': True})

    def test_iol_unit_failure_keeps_only_safe_boolean_checks(self):
        receipt = {'state': 'BLOQUEADO', 'reason': 'IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED',
                   'checks': {'loaded': True, 'canonical_execution_profile': False,
                              'direct_command': 1, 'unknown': True, 'private': 'credential'}}
        response = subprocess.CompletedProcess([], 1, json.dumps(receipt).encode(), b'private stderr')
        with patch.object(host, 'ssh_run', return_value=response):
            with self.assertRaises(host.IOLUnitFailure) as caught:
                host.iol_rest_units([], b'installer', 'preflight')
        self.assertEqual(str(caught.exception), 'IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED')
        self.assertEqual(caught.exception.checks, {'loaded': True, 'canonical_execution_profile': False})
        receipt['reason'] = 'private exception text'
        response.stdout = json.dumps(receipt).encode()
        with patch.object(host, 'ssh_run', return_value=response):
            with self.assertRaisesRegex(host.IOLUnitFailure, '^IOL_UNIT_PREFLIGHT_UNVERIFIED$'):
                host.iol_rest_units([], b'installer', 'preflight')

    def test_closed_market_keeps_bounded_audit_but_deploy_integral_sql_unverified(self):
        runtime, dashboard = self.promotion_evidence()
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy', host_succeeded=True,
                                             dashboard_succeeded=True))
        phases = runtime['deployment_phases']
        self.assertEqual(phases['integral_audit']['state'], 'NO_VERIFICADO')
        self.assertEqual(phases['integral_audit']['reason'], 'UNIVERSAL_TRADER_SQL_RECONCILIATION_UNVERIFIED')
        self.assertEqual(phases['integral_audit']['bounded_postflight_state'], 'VALIDADO_RUNTIME')
        self.assertEqual(phases['integral_audit']['performance_measurement'],
                         {'state': 'NO_VERIFICADO', 'reason': 'OPERATOR_PERFORMANCE_MEASUREMENT_RETIRED'})
        self.assertEqual(phases['physical_installation']['state'], 'DESPLEGADO')
        self.assertEqual(phases['initial_health']['state'], 'VALIDADO_RUNTIME')
        self.assertTrue(all(phases['integral_audit']['checks'].values()))
        self.assertEqual(runtime['installed_inventory']['scheduler']['scheduled_t10']['state'], 'NOT_DUE')
        from scripts.rc6_rca_typed_receipts import integral_audit
        self.assertEqual(integral_audit(runtime), ('NO_VERIFICADO', ()))

    def test_missing_worker_resource_metrics_blocks_integral_audit_even_closed(self):
        runtime, dashboard = self.promotion_evidence()
        # Node preserved for CI continuity: missing functional identity, not CPU/RSS, now blocks.
        runtime['installed_inventory']['runtime_functional_health']['worker_identities'].pop('scanner')
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy', host_succeeded=True,
                                              dashboard_succeeded=True))
        self.assertFalse(runtime['deployment_phases']['integral_audit']['checks']['installed_inventory'])
        self.assertEqual(runtime['deployment_phases']['integral_audit']['state'], 'BLOQUEADO')

    def test_observation_timer_drift_blocks_integral_audit(self):
        for change in ('old_active', 'archive_drift', 'new_inactive', 'binding_drift'):
            runtime, dashboard = self.promotion_evidence()
            scheduler = runtime['installed_inventory']['scheduler']
            if change == 'old_active':
                scheduler['timers']['porota-iol-shadow-collector-rc6.timer']['active'] = 'active'
            elif change == 'archive_drift':
                runtime['iol_rest']['collector_transition']['archive_sha256'] = 'b' * 64
            elif change == 'new_inactive':
                scheduler['timers']['porota-iol-observation-rc6.timer']['active'] = 'inactive'
            elif change == 'binding_drift':
                scheduler['timers']['porota-iol-observation-rc6.timer']['binding'] = 'MISMATCH'
            self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy', host_succeeded=True,
                                                 dashboard_succeeded=True))
            self.assertFalse(runtime['deployment_phases']['integral_audit']['checks']['unique_observation_timer'])

    def test_offhost_replay_never_loads_an_image_without_exact_physical_installation(self):
        for altered in ({'image_id': 'sha256:'+'f'*64}, {'state': 'DESPLEGADO'}, {'real_orders_sent': 1}):
            with patch.object(host.subprocess, 'run', side_effect=AssertionError('no docker before physical proof')):
                result = host.runner_isolated_replay(Path('/not-used'), self.release,
                    {**self.receipt, 'attempt': '99-1', **altered})
            self.assertEqual(result['status'], 'NO_VERIFICADO')
            self.assertEqual(result['reason'], 'RUNNER_REPLAY_INSTALLED_RELEASE_MISMATCH')

    def test_offhost_replay_workspace_hold_preserves_typed_failure_and_never_starts(self):
        from scripts.porota_rootless_host import Hold
        image, cid = self.release['image_id'], 'd' * 64
        owned = {'Id': cid, 'Image': image, 'Config': {'Labels': {
            'io.porota.scope': 'rc6-iol-offhost-postflight-99-1'}}, 'State': {'Running': False}}
        calls = []

        def docker(argv, **_):
            args = argv[1:]
            calls.append(args[:2])
            out = {('image', 'load'): b'', ('image', 'inspect'): image.encode(),
                   ('container', 'create'): cid.encode(),
                   ('container', 'inspect'): json.dumps([owned]).encode(),
                   ('container', 'rm'): b''}.get(tuple(args[:2]))
            if out is None:
                raise AssertionError('unverified workspace must never start')
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr=b'')

        physical = {**self.receipt, 'attempt': '99-1'}
        with patch('scripts.porota_release.verify_release'), \
                patch('scripts.rc6_iol_installed_replay.workspace_volume',
                      side_effect=Hold('REPLAY_WORKSPACE_IDENTITY_UNVERIFIED')), \
                patch.object(host.subprocess, 'run', side_effect=docker):
            result = host.runner_isolated_replay(Path('/not-used'), self.release, physical)
        self.assertEqual(result['status'], 'NO_VERIFICADO')
        self.assertEqual(result['reason'], 'REPLAY_WORKSPACE_IDENTITY_UNVERIFIED')
        self.assertEqual(result['image_id'], physical['image_id'])
        self.assertEqual(result['attempt'], physical['attempt'])
        self.assertIn(['container', 'rm'], calls)
        self.assertNotIn(['container', 'start'], calls)
        self.assertEqual(physical['state'], 'VALIDADO_RUNTIME')

    def test_replay_location_and_cleanup_are_required_for_integral_audit(self):
        for altered in ({'execution_location': 'DROPLET'}, {'fixture_storage': {'remaining': 1}}):
            runtime, dashboard = self.promotion_evidence()
            runtime['synthetic_replay'].update(altered)
            self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                                                   host_succeeded=True, dashboard_succeeded=True))
            self.assertFalse(runtime['deployment_phases']['integral_audit']['checks']['isolated_replay'])

    def test_installed_inventory_must_reconcile_both_snapshots_even_with_healthy_scheduler(self):
        # Promote 284 reported a successful inventory while four queries were missing.
        for name, changes in (
            ('observer', dict(state='PARTIAL', query_failures={'latest_candle_at': 'INVENTORY_DB_QUERY_BUDGET'})),
            ('history', dict(state='PARTIAL')),
            ('observer', dict(query_only=False)), ('history', dict(schema_version=None)),
            ('observer', dict(tables_missing=['candle_series'])), ('history', dict(rows={})),
            ('history', dict(query_failures={'canonical_by_source': 'INVENTORY_DB_QUERY_BUDGET'})),
            ('observer', dict(latest_candle_at=None)), ('observer', dict(candle_series_by_source=[])),
            ('observer', dict(observer_state_quick_check=False)), ('observer', dict(real_orders_sent=False)),
            ('history', dict(canonical_by_source=[dict(source='IOL_REST', rows=2)])),
            ('history', dict(versions_by_source=[dict(source='IOL_REST', rows=True)])),
        ):
            with self.subTest(name=name, changes=changes):
                runtime, dashboard = self.promotion_evidence()
                runtime['installed_inventory']['runtime'][name].update(changes)
                self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                                 host_succeeded=True, dashboard_succeeded=True))
                phases = runtime['deployment_phases']
                self.assertFalse(phases['integral_audit']['checks']['installed_inventory'])
                self.assertEqual(phases['physical_installation']['state'], 'DESPLEGADO')

    def test_metrics_aggregate_claim_does_not_override_missing_role_or_resource_window(self):
        for altered in ('missing_role', 'no_verified', 'wrong_cid', 'window_not_observed', 'old_aggregate_only'):
            with self.subTest(altered=altered):
                runtime, dashboard = self.promotion_evidence()
                # The historical metric gate is superseded by exact functional identities.
                functional = runtime['installed_inventory']['runtime_functional_health']
                if altered == 'missing_role':
                    functional['roles'].pop('dashboard')
                elif altered == 'no_verified':
                    functional['state'] = 'NO_VERIFICADO'
                elif altered == 'wrong_cid':
                    functional['roles']['dashboard'] = runtime['roles']['observer']
                elif altered == 'window_not_observed':
                    functional['worker_identities'].pop('scanner')
                elif altered == 'old_aggregate_only':
                    functional.pop('worker_identities')
                self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                                 host_succeeded=True, dashboard_succeeded=True))
                phases = runtime['deployment_phases']
                self.assertFalse(phases['integral_audit']['checks']['installed_inventory'])
                self.assertEqual(phases['physical_installation']['state'], 'DESPLEGADO')

    def test_empty_candle_tables_are_a_measured_zero(self):
        runtime, dashboard = self.promotion_evidence()
        observer = runtime['installed_inventory']['runtime']['observer']
        observer['rows'].update(candle_versions=0, candle_series=0)
        observer.update(latest_candle_at=None, last_ingested_candle_at=None, candle_series_by_source=[])
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                         host_succeeded=True, dashboard_succeeded=True))
        self.assertTrue(runtime['deployment_phases']['integral_audit']['checks']['installed_inventory'])
        self.assertEqual(runtime['deployment_phases']['integral_audit']['bounded_postflight_state'], 'VALIDADO_RUNTIME')

    def test_migration_preserves_physical_only_outcome(self):
        runtime, dashboard = self.promotion_evidence()
        physical = copy.deepcopy(runtime['deployment_phases']['physical_installation'])
        self.assertTrue(host.audit_promotion(runtime, dashboard, operation='migrate',
                        host_succeeded=True, dashboard_succeeded=True))
        self.assertEqual(runtime['deployment_phases']['integral_audit']['state'], 'NO_VERIFICADO')
        self.assertEqual(runtime['deployment_phases']['integral_audit']['bounded_postflight_state'], 'NO_VERIFICADO')
        self.assertEqual(runtime['deployment_phases']['physical_installation'], physical)
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='migrate',
                         host_succeeded=False, dashboard_succeeded=True))

    def test_non_iol_final_deploy_never_succeeds_without_integral_audit(self):
        runtime, dashboard = self.promotion_evidence()
        runtime['market_provider'] = 'PPI'
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                         host_succeeded=True, dashboard_succeeded=True))
        self.assertEqual(runtime['deployment_phases']['integral_audit']['state'], 'NO_VERIFICADO')

    def test_late_failures_retain_physical_receipt_and_block_the_integral_audit(self):
        runtime, dashboard = self.promotion_evidence()
        physical = copy.deepcopy(runtime['deployment_phases']['physical_installation'])
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy', host_succeeded=True,
                                             dashboard_succeeded=False))
        phases = runtime['deployment_phases']
        self.assertEqual(runtime['source_sha'], self.release['source_sha'])
        self.assertEqual(runtime['state'], 'VALIDADO_RUNTIME')
        self.assertEqual(phases['physical_installation'], physical)
        self.assertEqual(phases['integral_audit']['state'], 'BLOQUEADO')
        self.assertFalse(phases['integral_audit']['checks']['dashboard_playwright'])
        runtime['installed_inventory']['scheduler']['critical_bindings']['state'] = 'BLOQUEADO'
        self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy', host_succeeded=True,
                                             dashboard_succeeded=True))
        self.assertTrue(phases['integral_audit']['checks']['dashboard_playwright'])
        self.assertFalse(phases['integral_audit']['checks']['critical_scheduler_bindings'])

    def test_deploy_requires_its_installed_evidence_producers(self):
        runtime, dashboard = self.promotion_evidence()
        for invalid in ({}, {**runtime['release_evidence'], 'source_sha': 'f'*40},
                        {**runtime['release_evidence'], 'result': 'PARTIAL'}):
            with self.subTest(invalid=invalid):
                runtime['release_evidence'] = invalid
                self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                                 host_succeeded=True, dashboard_succeeded=True))
                self.assertFalse(runtime['deployment_phases']['integral_audit']['checks']['release_evidence'])

    def test_audit_command_persists_verdict_before_returning_failure(self):
        runtime, _ = self.promotion_evidence()
        with tempfile.TemporaryDirectory() as temporary:
            receipt = Path(temporary) / 'runtime.json'
            receipt.write_text(json.dumps(runtime))
            argv = ['actions_host', 'audit-promotion', '--receipt', str(receipt),
                    '--dashboard-receipt', str(Path(temporary) / 'dashboard.json'),
                    '--promotion-operation', 'deploy', '--host-outcome', 'success', '--dashboard-outcome', 'failure']
            with patch('sys.argv', argv), self.assertRaises(SystemExit) as exc:
                host.main()
            self.assertEqual(exc.exception.code, 1)
            output = json.loads(receipt.read_text())
        self.assertEqual(output['deployment_phases']['integral_audit']['state'], 'BLOQUEADO')
        self.assertEqual(output['deployment_phases']['physical_installation']['state'], 'DESPLEGADO')
        self.assertEqual(output['source_sha'], self.release['source_sha'])

    def test_missing_iol_probe_is_advisory_but_explicit_wrong_runtime_blocks(self):
        with patch.object(host, 'ssh_run', return_value=subprocess.CompletedProcess([], 1, b'', b'private')):
            outcome = host.scheduler_postflight([], self.release, 'health', 'IOL_REST')
        self.assertEqual(outcome['state'], 'NO_VERIFICADO')
        self.assertEqual(outcome['reason'], 'SCHEDULER_PROBE_RECEIPT_INVALID')
        for changed, reason in (({'source_sha': 'd' * 40}, 'RUNTIME_RELEASE_MISMATCH'),
                                ({'real_orders_sent': 1}, 'RUNTIME_PAPER_ZERO_UNVERIFIED'),
                                ({'failure_signature': 'PAPER_DATABASE_SAFETY'}, 'PAPER_DATABASE_SAFETY')):
            data = {**self.release, 'state': 'BLOQUEADO', 'real_orders_sent': 0, **changed}
            with patch.object(host, 'ssh_run', return_value=subprocess.CompletedProcess([], 1, json.dumps(data).encode(), b'')):
                with self.assertRaisesRegex(ValueError, reason):
                    host.scheduler_postflight([], self.release, 'health', 'IOL_REST')

    def test_promotion_preserves_sanitized_intraday_checks_bound_to_release(self):
        command = {**self.release, 'source': 'PAPER_RELEASE_REVALIDATION', 'exit_code': 2,
                   'result': 'NO_GO_PAPER_SCALPING', 'reason': 'PAPER_INTRADAY_REVALIDATION_PROBE_FAILED',
                   't10_state': 'T10_OTHER_RELEASE', 'preopen_red_checks': ['observer_db'],
                   'preopen_red_reasons': {'observer_db': 'IOL_OWNER_STATUS_UNAVAILABLE'},
                   'checked_at_utc': '2026-11-30T19:56:00+00:00', 'checked_at_ar': '2026-11-30T16:56:00-03:00',
                   'detail': 'SENSITIVE_PROVIDER_RESPONSE'}
        data = {**self.release, 'schema': 'porota.rootless.job.v1', 'state': 'EXECUTED',
                'real_orders_sent': 0, 'commands': [command]}
        with patch.object(host, 'ssh_run', return_value=subprocess.CompletedProcess(
                [], 2, json.dumps(data).encode(), b'')):
            outcome = host.scheduler_postflight([], self.release, 'paper_opening', 'PAPER_RELEASE_REVALIDATION')
        self.assertEqual(outcome['t10_state'], 'T10_OTHER_RELEASE')
        self.assertEqual(outcome['preopen_red_reasons'], {'observer_db': 'IOL_OWNER_STATUS_UNAVAILABLE'})
        self.assertEqual(outcome['source_tree'], self.release['source_tree'])
        self.assertEqual(outcome['checked_at_ar'], '2026-11-30T16:56:00-03:00')
        self.assertNotIn('SENSITIVE_PROVIDER_RESPONSE', json.dumps(outcome))

    def test_release_evidence_retries_only_contention_before_the_producer_runs(self):
        busy = {'state': 'NO_VERIFICADO', 'reason': 'OWNER_BUSY', 'exit_code': 1}
        for result in ({'state': 'OBSERVED', 'result': 'REFRESHED'},
                       {'state': 'NO_VERIFICADO', 'reason': 'LEARNING_RELEASE_REFRESH_INCOMPLETE'}):
            with self.subTest(result=result), \
                    patch.object(host, 'scheduler_postflight', side_effect=[busy, result]) as probe, \
                    patch.object(host.time, 'monotonic', side_effect=[0, 1]), \
                    patch.object(host.time, 'sleep') as wait:
                self.assertIs(host.release_evidence_postflight([], self.release), result)
                self.assertEqual(probe.call_count, 2)
                probe.assert_called_with([], self.release, 'release_evidence', 'RC6_RELEASE_EVIDENCE')
                wait.assert_called_once_with(host.SOURCE_CYCLE_WAIT_INTERVAL)

    def test_release_evidence_stays_busy_after_bounded_wait(self):
        busy = {'state': 'NO_VERIFICADO', 'reason': 'OWNER_BUSY', 'exit_code': 1}
        with patch.object(host, 'scheduler_postflight', return_value=busy) as probe, \
                patch.object(host.time, 'monotonic', side_effect=[0, 199, 200]), \
                patch.object(host.time, 'sleep') as wait:
            self.assertIs(host.release_evidence_postflight([], self.release), busy)
            self.assertEqual(probe.call_count, 2)
            wait.assert_called_once_with(1)

    def test_credentials_validate_without_echoing_their_values(self):
        env = {'DO_HOST': 'host.example.com', 'DO_USER': 'porotaadmin',
               'DO_SSH_KEY': 'private key', 'DO_KNOWN_HOSTS': 'host ssh-ed25519 test'}
        self.assertEqual(host.connection_values(env)[:2], ('host.example.com', 'porotaadmin'))
        for key, value in [('DO_HOST', '-oProxyCommand=bad'), ('DO_USER', 'x;id'),
                           ('DO_USER', 'root'), ('DO_USER', 'otheruser'),
                           ('DO_SSH_KEY', ''), ('DO_SSH_KEY', 'invalid\0key'),
                           ('DO_KNOWN_HOSTS', 'invalid\rpin'), ('DO_SSH_KEY', None)]:
            with self.assertRaisesRegex(ValueError, '^SSH_CONFIGURATION_INVALID$'):
                host.connection_values({**env, key: value})

    def test_connection_uses_only_ephemeral_key_and_supplied_known_hosts(self):
        env = {'DO_HOST': 'host.example.com', 'DO_USER': 'porotaadmin',
               'DO_SSH_KEY': 'synthetic private key', 'DO_KNOWN_HOSTS': 'synthetic host pin',
               'RC6_EXPECTED_DO_ID': '123456789', 'RC6_EXPECTED_DO_REGION': 'lab9'}
        with patch.object(host, 'ssh_run', return_value=subprocess.CompletedProcess(
                [], 0, b'RC6_DROPLET_IDENTITY=GREEN\n', b'')) as preflight, \
                host.connection(env) as (ssh, scp, target):
            preflight.assert_called_once()
            self.assertEqual(preflight.call_args.args[0], ssh)
            self.assertEqual(preflight.call_args.args[1],
                             ['/usr/bin/python3', '-I', '-B', '-', '--expected-id', env['RC6_EXPECTED_DO_ID'],
                              '--expected-region', env['RC6_EXPECTED_DO_REGION'], '--require-fixed-account'])
            self.assertEqual(target, 'porotaadmin@host.example.com')
            self.assertEqual(ssh[0], '/usr/bin/ssh')
            self.assertEqual(scp[0], '/usr/bin/scp')
            self.assertEqual(ssh[1:-1], scp[1:])
            opts = dict(ssh[i+1].split('=', 1) for i in range(1, len(ssh)-1) if ssh[i] == '-o')
            required = {
                'BatchMode': 'yes', 'IdentitiesOnly': 'yes', 'IdentityAgent': 'none',
                'StrictHostKeyChecking': 'yes', 'GlobalKnownHostsFile': '/dev/null',
                'UpdateHostKeys': 'no', 'VerifyHostKeyDNS': 'no',
                'KnownHostsCommand': 'none', 'PreferredAuthentications': 'publickey',
                'PubkeyAuthentication': 'yes', 'PasswordAuthentication': 'no',
                'KbdInteractiveAuthentication': 'no', 'GSSAPIAuthentication': 'no',
                'HostbasedAuthentication': 'no', 'ControlMaster': 'no',
                'ControlPath': 'none', 'ProxyCommand': 'none', 'ProxyJump': 'none',
            }
            self.assertEqual({k: opts.get(k) for k in required}, required)
            # This transport is shared by the dashboard's explicit -L tunnel;
            # clearing forwarding here would disable that separately scoped path.
            self.assertNotEqual(opts.get('ClearAllForwardings'), 'yes')
            self.assertEqual(ssh[ssh.index('-F')+1], '/dev/null')
            key = Path(ssh[ssh.index('-i')+1])
            known = Path(opts['UserKnownHostsFile'])
            self.assertEqual(key.read_text(), env['DO_SSH_KEY']+'\n')
            self.assertEqual(known.read_text(), env['DO_KNOWN_HOSTS']+'\n')
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            self.assertEqual(known.stat().st_mode & 0o777, 0o600)
        self.assertFalse(key.exists())
        self.assertFalse(known.exists())

    def test_connection_requires_identity_pins_before_any_transport(self):
        env = {'DO_HOST': 'host.example.com', 'DO_USER': 'porotaadmin',
               'DO_SSH_KEY': 'synthetic', 'DO_KNOWN_HOSTS': 'synthetic',
               'RC6_EXPECTED_DO_ID': '123456789', 'RC6_EXPECTED_DO_REGION': 'lab9'}
        for bad in ({'RC6_EXPECTED_DO_ID': None}, {'RC6_EXPECTED_DO_REGION': ''},
                    {'RC6_EXPECTED_DO_ID': '1;id'}, {'RC6_EXPECTED_DO_REGION': 'lab9;id'}):
            with self.subTest(bad=bad), patch.object(host, 'ssh_run') as transport:
                with self.assertRaisesRegex(ValueError, 'EXPECTED_IDENTITY_INVALID'):
                    with host.connection(env | bad):
                        self.fail('invalid host pins must not admit transport')
                transport.assert_not_called()

    def test_connection_denies_wrong_identity_or_uid_before_yield(self):
        env = {'DO_HOST': 'host.example.com', 'DO_USER': 'porotaadmin',
               'DO_SSH_KEY': 'synthetic', 'DO_KNOWN_HOSTS': 'synthetic',
               'RC6_EXPECTED_DO_ID': '123456789', 'RC6_EXPECTED_DO_REGION': 'lab9'}
        for code, receipt in ((2, b'RC6_DROPLET_IDENTITY=RED|reason=DROPLET_IDENTITY_MISMATCH\n'),
                               (2, b'RC6_DROPLET_IDENTITY=RED|reason=HOST_ACCOUNT_MISMATCH\n'),
                               (0, b'RC6_DROPLET_IDENTITY=GREEN|id=synthetic\n'),
                               (0, b'RC6_DROPLET_IDENTITY=GREEN\nextra\n'),
                               (0, b'')):
            with self.subTest(code=code, receipt=receipt), patch.object(host, 'ssh_run',
                    return_value=subprocess.CompletedProcess([], code, receipt, b'synthetic private stderr')) as transport:
                with self.assertRaisesRegex(ValueError, '^DROPLET_IDENTITY_UNVERIFIED$'):
                    with host.connection(env):
                        self.fail('unverified physical identity must not admit transport')
                transport.assert_called_once()

    def test_explicit_empty_host_environment_does_not_fall_back_to_process(self):
        ambient = {'DO_HOST': 'fixture.invalid', 'DO_USER': 'porotaadmin',
                   'DO_SSH_KEY': 'synthetic', 'DO_KNOWN_HOSTS': 'synthetic'}
        with patch.dict(host.os.environ, ambient, clear=True):
            with patch.object(host, 'connection', side_effect=ValueError('OFFHOST_TEST_STOP')) as connection:
                with self.assertRaisesRegex(ValueError, 'OFFHOST_TEST_STOP'):
                    host.execute('inspect', host.REPO, env={})
                connection.assert_called_once_with({})

    def test_receipt_has_size_bound_and_rejects_duplicate_keys(self):
        self.assertEqual(host.decode_receipt(json.dumps(self.receipt)), self.receipt)
        for raw in ('{"state":"VALIDADO_RUNTIME","state":"NO_VERIFICADO"}', 'x'*131073, '[]'):
            with self.assertRaises(ValueError):
                host.decode_receipt(raw)

    def test_remote_stage_path_cannot_supply_shell_syntax(self):
        host.validate_stage('/home/porotaadmin/.local/state/porota-rc6/stage.A12bc')
        for path in ('/tmp/unrelated', '/home/user/../escape', '/home/user/.local/state/porota-rc6/stage.x;id'):
            with self.assertRaises(ValueError):
                host.validate_stage(path)

    def test_unknown_remote_outcome_preserves_live_stage(self):
        calls = []
        def remote(_connection, command, **_kwargs):
            calls.append(command)
            if host.STAGE_CREATE in command:
                return subprocess.CompletedProcess(command, 0,
                    b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
            raise ValueError('SSH_TRANSPORT_FAILED')
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo/'scripts').mkdir()
            disk_policy_fixture(repo)
            for name in ('porota_rootless_setup.py', 'porota_rootless_host.py'):
                (repo/'scripts'/name).write_text('# fixture\n')
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext((['ssh'], ['scp'], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=remote), \
                 patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')):
                with self.assertRaises(host.HostFailure) as caught:
                    host.execute('prepare', repo)
        self.assertEqual(caught.exception.receipt['transfer_cleanup'], 'RETAINED_COMMAND_OUTCOME_UNKNOWN')
        self.assertFalse(any(host.STAGE_REMOVE in command for command in calls))

    def test_ssh_disconnect_exit_preserves_live_stage(self):
        calls = []
        def remote(_connection, command, **_kwargs):
            calls.append(command)
            if host.STAGE_CREATE in command:
                return subprocess.CompletedProcess(command, 0,
                    b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
            return subprocess.CompletedProcess(command, 255, b'', b'disconnected')
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo/'scripts').mkdir()
            disk_policy_fixture(repo)
            for name in ('porota_rootless_setup.py', 'porota_rootless_host.py'):
                (repo/'scripts'/name).write_text('# fixture\n')
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext((['ssh'], ['scp'], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=remote), \
                 patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')):
                with self.assertRaises(host.HostFailure):
                    host.execute('prepare', repo)
        self.assertFalse(any(host.STAGE_REMOVE in command for command in calls))

    def test_preparation_failure_preserves_its_physical_reason(self):
        observed = {'state': 'BLOQUEADO', 'failure_signature': 'ROOTLESS_PACKAGES_REQUIRED'}
        def remote(_connection, command, **_kwargs):
            if host.STAGE_CREATE in command:
                return subprocess.CompletedProcess(command, 0,
                    b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
            if host.STAGE_REMOVE in command:
                return subprocess.CompletedProcess(command, 0, b'', b'')
            return subprocess.CompletedProcess(command, 79, json.dumps(observed).encode(), b'')
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            (repo/'scripts').mkdir()
            disk_policy_fixture(repo)
            for name in ('porota_rootless_setup.py', 'porota_rootless_host.py'):
                (repo/'scripts'/name).write_text('# fixture\n')
            with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext((['ssh'], ['scp'], 'user@host'))), \
                 patch.object(host, 'ssh_run', side_effect=remote), \
                 patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')):
                with self.assertRaises(host.HostFailure) as caught:
                    host.execute('prepare', repo)
        self.assertEqual(caught.exception.receipt['failure_signature'], 'ROOTLESS_PACKAGES_REQUIRED')
        self.assertEqual(caught.exception.receipt['transfer_cleanup'], 'COMPLETE')

    def test_cleanup_disconnect_cannot_discard_the_physical_receipt(self):
        for exitcode in (0, 79):
            with self.subTest(exitcode=exitcode), tempfile.TemporaryDirectory() as temporary:
                observed = {'state': 'DESARROLLADO' if exitcode == 0 else 'BLOQUEADO',
                            'failure_signature': None if exitcode == 0 else 'ROOTLESS_PACKAGES_REQUIRED',
                            'schema': 'porota.rootless.prepare.v1'}
                repo = Path(temporary)
                (repo/'scripts').mkdir()
                disk_policy_fixture(repo)
                for name in ('porota_rootless_setup.py', 'porota_rootless_host.py'):
                    (repo/'scripts'/name).write_text('# fixture\n')

                def remote(_connection, command, **_kwargs):
                    if host.STAGE_CREATE in command:
                        return subprocess.CompletedProcess(command, 0,
                            b'/home/porotaadmin/.local/state/porota-rc6/stage.A12bc\n', b'')
                    if host.STAGE_REMOVE in command:
                        raise ValueError('SSH_TRANSPORT_FAILED')
                    return subprocess.CompletedProcess(command, exitcode, json.dumps(observed).encode(), b'')

                with patch.object(host, 'REPO', repo), patch.object(host, 'connection', return_value=nullcontext((['ssh'], ['scp'], 'user@host'))), \
                     patch.object(host, 'ssh_run', side_effect=remote), \
                     patch.object(host.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'', b'')):
                    with self.assertRaises(host.HostFailure) as caught:
                        host.execute('prepare', repo)
                self.assertEqual(caught.exception.receipt['schema'], observed['schema'])
                self.assertEqual(caught.exception.receipt['failure_signature'], observed['failure_signature'])
                self.assertEqual(caught.exception.receipt['transfer_cleanup'], 'NO_VERIFICADO')
                self.assertEqual(str(caught.exception),
                    'ROOTLESS_PREPARATION_FAILED' if exitcode else 'TRANSFER_CLEANUP_INCOMPLETE')


    @staticmethod
    def bounded_case_seam(runtime, dashboard, *, sessions=4, blocked=False, incomplete=False):
        """Synthetic validator seam only; real aggregate_cases is integration-tested separately."""
        from bs_instrument_contracts import CASH_CURRENCIES, FAMILIES
        ids = (('positions', 'risk', 'fci', 'decision', 'capacity', 'budget', 'fixed-income', 'scalping')
               + tuple('family-'+name for name in sorted(FAMILIES))
               + tuple('cash-'+name for name in sorted(CASH_CURRENCIES)) + ('signals',))
        count = (0, 6, 12, 18, 23)[sessions]
        cases = [{'case': name, 'synthetic_input_not_a_case_receipt': True} for name in ids[:count]]
        states = dict.fromkeys(ids, 'NO_VERIFICADO')
        states.update(dict.fromkeys(ids[:count], 'OBSERVED'))
        if blocked:
            states[ids[0]] = 'BLOQUEADO'
        aggregate = {
            'schema': 'rc6.trader-bounded-postflight.v1', 'scope': 'SEPARATE_BOUNDED_SQL_RENDER_CAPTURES_ONLY',
            'state': 'BLOQUEADO' if blocked else ('OBSERVED' if sessions == 4 and not incomplete else 'NO_VERIFICADO'),
            'source_sha': runtime['source_sha'], 'source_tree': runtime['source_tree'],
            'release_identity_scope': 'CONTAINER_ENV_COMPARISON_NOT_RUNTIME_ATTESTATION',
            'expected_case_count': 23, 'observed_case_count': count-int(blocked),
            'missing_case_count': 23-count, 'invalid_case_count': 0, 'duplicate_case_or_digest_count': 0,
            'incomplete_component_case_count': int(incomplete), 'case_states': states,
            'global_snapshot': False, 'source_scope_complete': False, 'admission_authority': False,
            'universal_sql_state': 'NO_VERIFICADO', 'browser_same_document_state': 'NO_VERIFICADO',
            'runtime_binding_state': 'NO_VERIFICADO'}
        dashboard['trader_bounded_postflight_cases'] = cases
        dashboard['trader_bounded_postflight_transport'] = {
            'schema': 'rc6.trader-bounded-postflight-transport.v1',
            'state': 'OBSERVED' if sessions == 4 else 'NO_VERIFICADO',
            'reason': None if sessions == 4 else 'DASHBOARD_POSTFLIGHT_TRANSPORT_UNAVAILABLE',
            'read_only': True, 'verified_sessions': sessions, 'case_count': count,
            **{key: runtime[key] for key in host.RELEASE_COORDINATES},
            'dashboard_cid': runtime['roles']['dashboard'], 'admission_authority': False,
            'browser_same_document_state': 'NO_VERIFICADO', 'runtime_binding_state': 'NO_VERIFICADO'}
        return ids, cases, aggregate

    def test_telegram_ack_postflight_invalid_measured_claim_blocks_integral(self):
        runtime,dashboard = self.promotion_evidence()
        runtime['installed_inventory']['telegram_ack_postflight'] = {'state':'OBSERVED', 'raw':'private'}
        self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',host_succeeded=True,dashboard_succeeded=True))
        phase=runtime['deployment_phases']['integral_audit']
        self.assertEqual(phase['reason'],'TELEGRAM_ACK_POSTFLIGHT_BLOCKED')
        self.assertEqual(phase['telegram_ack_postflight']['state'],'BLOQUEADO')
        self.assertNotIn('private',json.dumps(phase))

    def test_telegram_ack_postflight_unavailable_does_not_claim_delivery(self):
        runtime,dashboard = self.promotion_evidence()
        runtime['installed_inventory']['telegram_ack_postflight'] = {'state':'NO_VERIFICADO','runtime_identity_state':'NO_VERIFICADO'}
        self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',host_succeeded=True,dashboard_succeeded=True))
        proof=runtime['deployment_phases']['integral_audit']['telegram_ack_postflight']
        self.assertEqual(proof['state'],'NO_VERIFICADO')
        self.assertEqual(proof['recipient_verification_state'],'NO_VERIFICADO')

    def test_bounded_case_absence_legacy_unknown_never_imports_validator(self):
        runtime, dashboard = self.promotion_evidence()
        # A caller-supplied aggregate cannot substitute for either input key.
        dashboard['trader_bounded_postflight'] = {'state': 'OBSERVED', 'universal_sql_state': 'VERIFICADO'}
        with patch.object(host, '_bounded_case_contract', create=True,
                          side_effect=AssertionError('absent optional inputs must not import validator')):
            self.assertFalse(host.audit_promotion(runtime, dashboard, operation='deploy',
                                                  host_succeeded=True, dashboard_succeeded=True))
        phase = runtime['deployment_phases']['integral_audit']
        self.assertEqual(phase['trader_bounded_postflight']['state'], 'NO_VERIFICADO')
        self.assertEqual(phase['bounded_postflight_state'], 'VALIDADO_RUNTIME')
        self.assertEqual(len(phase['checks']), 7)
        self.assertTrue(all(phase['checks'].values()))
        self.assertEqual(phase['trader_sql_reconciliation_state'], 'NO_VERIFICADO')

    def test_bounded_complete_reaggregates_actual_list_only_without_promoting_technical_scope(self):
        runtime, dashboard = self.promotion_evidence()
        ids, cases, aggregate = self.bounded_case_seam(runtime, dashboard)
        dashboard['trader_bounded_postflight'] = {'state': 'BLOQUEADO', 'PRIVATE': 'do not persist'}
        with patch.object(host, '_bounded_case_contract', create=True) as load:
            from unittest.mock import Mock
            validator=Mock(return_value=aggregate)
            load.return_value=(ids,validator)
            before=copy.deepcopy(runtime['deployment_phases']['physical_installation'])
            self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                  host_succeeded=True,dashboard_succeeded=True))
            validator.assert_called_once_with(cases,expected_release_sha=runtime['source_sha'],
                                             expected_release_tree=runtime['source_tree'])
        phase=runtime['deployment_phases']['integral_audit']
        bounded=phase['trader_bounded_postflight']
        self.assertEqual(bounded['state'],'OBSERVED')
        self.assertEqual(bounded['aggregate'],aggregate)
        self.assertEqual(bounded['verified_sessions'],4)
        self.assertEqual(bounded['case_count'],23)
        self.assertFalse(bounded['admission_authority'])
        self.assertNotIn('PRIVATE',json.dumps(phase))
        self.assertNotIn('synthetic_input_not_a_case_receipt',json.dumps(phase))
        self.assertEqual(len(phase['checks']),7)
        self.assertTrue(all(phase['checks'].values()))
        self.assertEqual(phase['state'],'NO_VERIFICADO')
        self.assertEqual(phase['bounded_postflight_state'],'VALIDADO_RUNTIME')
        self.assertEqual(phase['trader_sql_reconciliation_state'],'NO_VERIFICADO')
        self.assertEqual(runtime['deployment_phases']['physical_installation'],before)
        self.assertEqual(runtime['state'],'VALIDADO_RUNTIME')

    def test_bounded_partial_red_preserves_measured_case_despite_later_failure(self):
        from unittest.mock import Mock
        for outer_success in (True,False):
            with self.subTest(outer_success=outer_success):
                runtime,dashboard=self.promotion_evidence()
                ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard,sessions=1,blocked=True)
                if not outer_success:
                    dashboard['state']='NO_VERIFICADO'
                validator=Mock(return_value=aggregate)
                physical=copy.deepcopy(runtime['deployment_phases']['physical_installation'])
                with patch.object(host,'_bounded_case_contract',create=True,return_value=(ids,validator)):
                    self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                         host_succeeded=True,dashboard_succeeded=outer_success))
                validator.assert_called_once_with(cases,expected_release_sha=runtime['source_sha'],
                                                 expected_release_tree=runtime['source_tree'])
                phase=runtime['deployment_phases']['integral_audit']
                bounded=phase['trader_bounded_postflight']
                self.assertEqual(bounded['state'],'BLOQUEADO')
                self.assertEqual(bounded['transport_state'],'NO_VERIFICADO')
                self.assertEqual(bounded['aggregate']['case_states'][ids[0]],'BLOQUEADO')
                self.assertEqual(bounded['aggregate']['missing_case_count'],17)
                self.assertEqual(phase['state'],'BLOQUEADO')
                self.assertEqual(phase['reason'],'BOUNDED_TRADER_POSTFLIGHT_BLOCKED')
                self.assertEqual(phase['checks']['dashboard_playwright'],outer_success)
                self.assertEqual(runtime['deployment_phases']['physical_installation'],physical)
                self.assertEqual(runtime['state'],'VALIDADO_RUNTIME')

    def test_bounded_partial_complete_but_component_unmeasured_stays_unknown(self):
        from unittest.mock import Mock
        for sessions,incomplete in ((0,False),(2,False),(4,True)):
            with self.subTest(sessions=sessions,incomplete=incomplete):
                runtime,dashboard=self.promotion_evidence()
                ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard,sessions=sessions,incomplete=incomplete)
                validator=Mock(return_value=aggregate)
                with patch.object(host,'_bounded_case_contract',create=True,return_value=(ids,validator)):
                    self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                         host_succeeded=True,dashboard_succeeded=True))
                validator.assert_called_once_with(cases,expected_release_sha=runtime['source_sha'],
                                                 expected_release_tree=runtime['source_tree'])
                phase=runtime['deployment_phases']['integral_audit']
                self.assertEqual(phase['state'],'NO_VERIFICADO')
                self.assertEqual(phase['trader_bounded_postflight']['state'],'NO_VERIFICADO')
                self.assertTrue(all(phase['checks'].values()))

    def test_bounded_transport_invalid_claims_block_without_case_authority(self):
        from unittest.mock import Mock
        for defect in ('missing_cases','missing_transport','extra','schema','state','reason','count_bool',
                       'sessions_bool','wrong_chunk','order','duplicate','wrong_sha','wrong_tree',
                       'wrong_image','wrong_attempt','wrong_cid','read_only','browser','runtime','admit',
                       'top_cid','top_sha','top_real_orders','bad_cases_type'):
            with self.subTest(defect=defect):
                runtime,dashboard=self.promotion_evidence()
                ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard,sessions=1)
                transport=dashboard['trader_bounded_postflight_transport']
                if defect=='missing_cases': del dashboard['trader_bounded_postflight_cases']
                elif defect=='missing_transport': del dashboard['trader_bounded_postflight_transport']
                elif defect=='extra': transport['private']='PRIVATE_RAW'
                elif defect=='schema': transport['schema']='wrong'
                elif defect=='state': transport['state']='OBSERVED'
                elif defect=='reason': transport['reason']='PRIVATE_RAW'
                elif defect=='count_bool': transport['case_count']=True
                elif defect=='sessions_bool': transport['verified_sessions']=True
                elif defect=='wrong_chunk': transport['verified_sessions']=2
                elif defect=='order': cases.reverse()
                elif defect=='duplicate': cases[1]=cases[0]
                elif defect=='wrong_sha': transport['source_sha']='f'*40
                elif defect=='wrong_tree': transport['source_tree']='f'*40
                elif defect=='wrong_image': transport['image_id']='sha256:'+'f'*64
                elif defect=='wrong_attempt': transport['attempt']='99-2'
                elif defect=='wrong_cid': transport['dashboard_cid']='f'*64
                elif defect=='read_only': transport['read_only']=False
                elif defect=='browser': transport['browser_same_document_state']='VERIFICADO'
                elif defect=='runtime': transport['runtime_binding_state']='VERIFICADO'
                elif defect=='admit': transport['admission_authority']=True
                elif defect=='top_cid': dashboard['dashboard_cid']='f'*64
                elif defect=='top_sha': dashboard['source_sha']='f'*40
                elif defect=='top_real_orders': dashboard['real_orders_sent']=1
                else: dashboard['trader_bounded_postflight_cases']={'private':'PRIVATE_RAW'}
                validator=Mock(return_value=aggregate)
                with patch.object(host,'_bounded_case_contract',create=True,return_value=(ids,validator)):
                    self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                         host_succeeded=True,dashboard_succeeded=True))
                validator.assert_not_called()
                phase=runtime['deployment_phases']['integral_audit']
                self.assertEqual(phase['state'],'BLOQUEADO')
                self.assertEqual(phase['trader_bounded_postflight']['state'],'BLOQUEADO')
                self.assertNotIn('PRIVATE_RAW',json.dumps(phase))
                self.assertEqual(runtime['state'],'VALIDADO_RUNTIME')

    def test_bounded_validator_invalid_summary_or_unavailable_is_blocking_sanitized(self):
        from unittest.mock import Mock
        for defect in ('wrong_scope','promoted','unknown_extra','bad_count','throws','missing_validator'):
            with self.subTest(defect=defect):
                runtime,dashboard=self.promotion_evidence()
                ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard)
                if defect=='wrong_scope': aggregate['scope']='PRIVATE_RAW'
                elif defect=='promoted': aggregate['universal_sql_state']='VERIFICADO'
                elif defect=='unknown_extra': aggregate['private']='PRIVATE_RAW'
                elif defect=='bad_count': aggregate['observed_case_count']=True
                validator=Mock(return_value=aggregate)
                if defect=='throws': validator.side_effect=ValueError('PRIVATE_RAW')
                cm=(patch.object(host,'_bounded_case_contract',create=True,side_effect=ImportError('PRIVATE_RAW'))
                    if defect=='missing_validator' else
                    patch.object(host,'_bounded_case_contract',create=True,return_value=(ids,validator)))
                with cm:
                    self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                         host_succeeded=True,dashboard_succeeded=True))
                phase=runtime['deployment_phases']['integral_audit']
                self.assertEqual(phase['state'],'BLOQUEADO')
                self.assertEqual(phase['trader_bounded_postflight']['state'],'BLOQUEADO')
                self.assertNotIn('PRIVATE_RAW',json.dumps(phase))

    def test_bounded_validator_replay_diagnostic_preserves_original_observed_count(self):
        from unittest.mock import Mock
        runtime,dashboard=self.promotion_evidence()
        ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard,sessions=1,blocked=True)
        aggregate.update(observed_case_count=6,duplicate_case_or_digest_count=3)
        with patch.object(host,'_bounded_case_contract',return_value=(ids,Mock(return_value=aggregate))):
            self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                                 host_succeeded=True,dashboard_succeeded=True))
        diagnostic=runtime['deployment_phases']['integral_audit']['trader_bounded_postflight']
        self.assertEqual(diagnostic['aggregate']['duplicate_case_or_digest_count'],3)
        self.assertEqual(diagnostic['aggregate']['observed_case_count'],6)
        self.assertEqual(diagnostic['aggregate']['case_states'][ids[0]],'BLOQUEADO')

    def test_bounded_real_receipt_validator_preserves_partial_red_and_rejects_tampering(self):
        # Actual p0c producer/validator; bridge responses are synthetic, with
        # no capture, DB access, host or network. Not physical runtime evidence.
        from datetime import datetime, timezone
        from scripts import rc6_trader_bounded_postflight as proof
        runtime,dashboard=self.promotion_evidence()
        ids,_,_=self.bounded_case_seam(runtime,dashboard,sessions=1)
        self.assertEqual(ids,proof.CASE_IDS)
        cut=datetime(2026,12,11,19,50,tzinfo=timezone.utc)
        expected={'expected_release_sha':runtime['source_sha'],'expected_release_tree':runtime['source_tree']}
        def bridge(_db,case,stamp,_sha,_tree):
            if case!=ids[0]:
                raise OSError('PRIVATE_RAW')
            schema,route,_=proof.CASES[case]
            return {'schema':schema,'route':route,'observed_at':stamp.isoformat(),
                    'state':'BLOQUEADO'},None
        cases=[]
        with patch.dict(host.os.environ, {'POROTA_BUILD_SHA':runtime['source_sha'],
                                           'POROTA_CANDIDATE_TREE_SHA':runtime['source_tree']}), \
                patch.object(proof,'_capture_bridge',side_effect=bridge):
            for case in ids[:6]:
                cases.append(proof.capture_case('/not-read',case,now=cut,**expected))
        self.assertTrue(all(proof.validate_case(case,case['case'],**expected) for case in cases))
        self.assertEqual(cases[0]['state'],'BLOQUEADO')
        self.assertTrue(all(case['state']=='NO_VERIFICADO' for case in cases[1:]))
        dashboard['trader_bounded_postflight_cases']=cases
        self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                              host_succeeded=True,dashboard_succeeded=True))
        phase=runtime['deployment_phases']['integral_audit']
        result=phase['trader_bounded_postflight']
        self.assertEqual(result['aggregate'],proof.aggregate_cases(cases,**expected))
        self.assertEqual(result['aggregate']['invalid_case_count'],0)
        self.assertEqual(result['aggregate']['case_states'][ids[0]],'BLOQUEADO')
        self.assertEqual(phase['state'],'BLOQUEADO')
        cases[1]['receipt_sha256']='f'*64
        self.assertFalse(host.audit_promotion(runtime,dashboard,operation='deploy',
                                              host_succeeded=True,dashboard_succeeded=True))
        result=runtime['deployment_phases']['integral_audit']['trader_bounded_postflight']
        self.assertEqual(result['aggregate']['invalid_case_count'],1)
        self.assertEqual(result['aggregate']['case_states'][ids[0]],'BLOQUEADO')
        self.assertEqual(result['aggregate']['case_states'][ids[1]],'BLOQUEADO')
        self.assertNotIn('PRIVATE_RAW',json.dumps(result))

    def test_bounded_optional_case_red_does_not_rewrite_physical_only_migration(self):
        from unittest.mock import Mock
        runtime,dashboard=self.promotion_evidence()
        ids,cases,aggregate=self.bounded_case_seam(runtime,dashboard,sessions=1,blocked=True)
        physical=copy.deepcopy(runtime['deployment_phases']['physical_installation'])
        with patch.object(host,'_bounded_case_contract',create=True,return_value=(ids,Mock(return_value=aggregate))):
            self.assertTrue(host.audit_promotion(runtime,dashboard,operation='migrate',
                                                host_succeeded=True,dashboard_succeeded=True))
        phase=runtime['deployment_phases']['integral_audit']
        self.assertEqual(phase['trader_bounded_postflight']['state'],'BLOQUEADO')
        self.assertEqual(phase['state'],'NO_VERIFICADO')
        self.assertEqual(phase['reason'],'INTEGRAL_IOL_AUDIT_NOT_APPLIED')
        self.assertEqual(runtime['deployment_phases']['physical_installation'],physical)


if __name__ == '__main__':
    unittest.main()

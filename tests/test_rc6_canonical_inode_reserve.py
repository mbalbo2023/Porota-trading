"""Offline regressions for the production rootless Deploy V2 inode gate."""
import hashlib
import ast
import textwrap
import inspect
import json
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch

from scripts import porota_actions_host as actions
from scripts import porota_rootless_host as rootless
from scripts import rc6_disk_space_guard as disk


def vfs(available, total=1000, free=900):
    return SimpleNamespace(f_files=total, f_favail=available, f_ffree=free)


class CanonicalInodeReserveTest(TestCase):
    def stage(self, staging_vfs, docker_vfs, *, mode='release', floor='10', free_bytes=3_000_000_000):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            staging = home/'.local/state/porota-rc6'
            store = home/'.local/share/porota-rc6/docker'
            staging.mkdir(mode=0o700, parents=True)
            store.mkdir(mode=0o700, parents=True)
            uid = os.getuid() or 1000
            original_stat = Path.stat
            def path_stat(path, *args, **kwargs):
                value = original_stat(path, *args, **kwargs)
                if path == staging and value.st_uid != uid:
                    fields = list(value)
                    fields[4] = uid
                    return os.stat_result(fields)
                return value
            def statvfs(path):
                return {staging: staging_vfs, store: docker_vfs}[Path(path)]
            with patch.object(os, 'getuid', return_value=uid), patch.object(os, 'geteuid', return_value=uid), \
                 patch.object(Path, 'stat', path_stat), patch('pwd.getpwuid', return_value=SimpleNamespace(pw_dir=directory)), \
                 patch('shutil.disk_usage', return_value=SimpleNamespace(free=free_bytes)), \
                 patch.object(os, 'statvfs', side_effect=statvfs), \
                 patch('tempfile.mkdtemp', return_value=str(staging/'stage.fixture')) as create, \
                 patch('sys.argv', ['-c', '2147483648', mode, floor]), redirect_stdout(io.StringIO()):
                try:
                    exec(compile(actions.STAGE_CREATE, '<exact-stage-create>', 'exec'), {})
                except (SystemExit, ValueError, AssertionError, OSError):
                    self.assertFalse(create.called, "must block before allocating staging")
                    return False
                self.assertTrue(create.called)
                return True

    def test_stage_blocks_low_available_inodes_despite_ample_bytes_and_ffree(self):
        self.assertFalse(self.stage(vfs(99), vfs(100)))
        self.assertFalse(self.stage(vfs(100), vfs(99)))

    def test_stage_accepts_exact_floor_preserving_byte_gate(self):
        self.assertTrue(self.stage(vfs(100), vfs(100)))
        self.assertFalse(self.stage(vfs(100), vfs(100), free_bytes=1))
        self.assertFalse(self.stage(vfs(100), vfs(100), floor='15'))
        self.assertTrue(self.stage(vfs(150), vfs(150), floor='15'))

    def test_stage_unknown_inodes_unusable(self):
        for invalid in (vfs(0, 0), vfs(-1), vfs(1001), vfs(100, free=99), SimpleNamespace(f_files=1000)):
            with self.subTest(invalid=invalid):
                self.assertFalse(self.stage(invalid, vfs(900)))

    def test_stage_only_mode_checks_actual_staging_not_store(self):
        self.assertTrue(self.stage(vfs(100), vfs(1), mode='staging-only'))
        self.assertFalse(self.stage(vfs(99), vfs(900), mode='staging-only'))

    def test_policy_is_the_source_and_guard_uses_available_not_total_free(self):
        policy = disk.load_policy(Path(disk.__file__).resolve().parents[1]/'ops/policy/rc6-disk-housekeeping-v1.json')
        floor = disk.inode_minimum(policy)
        self.assertEqual(floor, policy['disk']['min_inode_free_percent'])
        self.assertTrue(disk.inode_reserve_satisfied(vfs(100), floor))
        self.assertFalse(disk.inode_reserve_satisfied(vfs(99), floor))
        self.assertFalse(disk.inode_reserve_satisfied(vfs(0, 0), floor))
        self.assertFalse(disk.inode_reserve_satisfied(vfs(True), floor))
        self.assertFalse(disk.inode_reserve_satisfied(vfs(1001), floor))
        huge = 10**18
        self.assertFalse(disk.inode_reserve_satisfied(vfs(huge//10-1, huge, huge//2), floor))
        self.assertTrue(disk.inode_reserve_satisfied(vfs(huge//10, huge, huge//2), floor))
        self.assertFalse(disk.inode_reserve_satisfied(vfs(100), float('nan')))
        with self.assertRaises(ValueError):
            disk.inode_minimum({'disk': {'min_inode_free_percent': True}})

    def test_release_policy_must_match_manifest_exact_bytes_and_size(self):
        path = Path(disk.__file__).resolve().parents[1]/'ops/policy/rc6-disk-housekeeping-v1.json'
        raw = path.read_bytes()
        row = {'path': 'ops/policy/rc6-disk-housekeeping-v1.json', 'bytes': len(raw),
               'sha256': hashlib.sha256(raw).hexdigest()}
        manifest = lambda rows: json.dumps({'files': rows}).encode()
        self.assertEqual(disk.verified_inode_minimum(raw, manifest([row])),
                         disk.inode_minimum(disk.load_policy(path)))
        for bad in ([], [row, row], [dict(row, bytes=len(raw)+1)], [dict(row, sha256='0'*64)]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                disk.verified_inode_minimum(raw, manifest(bad))
        with self.assertRaises(ValueError):
            disk.verified_inode_minimum(raw+b' ', manifest([row]))

    def test_rootless_guard_measures_actual_filesystem_and_fails_closed(self):
        for bad in (vfs(99), vfs(0, 0), SimpleNamespace(f_files=1000)):
            with self.subTest(bad=bad), patch.object(rootless.os, 'statvfs', return_value=bad), self.assertRaisesRegex(rootless.Hold, 'INODE_TEST'):
                rootless.require_inode_reserve(Path('/fixture'), 10, 'INODE_TEST')
        with patch.object(rootless.os, 'statvfs', side_effect=OSError("unavailable")), self.assertRaisesRegex(rootless.Hold, 'INODE_TEST'):
            rootless.require_inode_reserve(Path('/fixture'), 10, 'INODE_TEST')
        with patch.object(rootless.os, 'statvfs', return_value=vfs(100)) as measure:
            rootless.require_inode_reserve(Path('/fixture'), 10, 'INODE_TEST')
            measure.assert_called_once_with(Path('/fixture'))

    def test_unrelated_checkout_cannot_choose_policy_or_connect(self):
        with tempfile.TemporaryDirectory() as other, patch.object(actions, 'connection') as connect:
            with self.assertRaisesRegex(ValueError, 'HOST_CONTROL_CHECKOUT_MISMATCH'):
                actions.execute('prepare', Path(other), env={})
            connect.assert_not_called()

    def test_actual_host_binds_policy_before_any_host_mutation(self):
        from scripts import porota_release
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release_dir = root / 'release'
            release_dir.mkdir()
            policy = (rootless.REPO / disk.DISK_POLICY_PATH).read_bytes()
            (release_dir / 'code-tests.json').write_text('{}')
            entry = {'path': disk.DISK_POLICY_PATH, 'bytes': len(policy),
                     'sha256': hashlib.sha256(policy).hexdigest()}
            for row, expected in ((entry, 'BEFORE_HOST_MUTATION'),
                                (dict(entry, sha256='0'*64), 'ROOTLESS_DISK_POLICY_UNVERIFIED')):
                with self.subTest(expected=expected):
                    raw_manifest = json.dumps({'files': [row]}).encode()
                    (release_dir / 'porota-deploy-bundle-v2-manifest.json').write_bytes(raw_manifest)
                    release = {'source_sha': 'a'*40, 'source_tree': 'b'*40,
                               'image_id': 'sha256:'+'c'*64,
                               'members': {'porota-deploy-bundle-v2-manifest.json': {
                                   'sha256': hashlib.sha256(raw_manifest).hexdigest()}}}
                    docker = Mock()
                    manager = rootless.Host(root, SimpleNamespace(state=root/'state'), docker)
                    with patch.object(porota_release, 'verify_release', return_value=release), \
                         patch.object(rootless, 'private_dir', side_effect=rootless.Hold('BEFORE_HOST_MUTATION')) as first, \
                         self.assertRaisesRegex(rootless.Hold, expected):
                        manager.deploy(release_dir, 'a'*40, 'b'*40, 'fixture')
                    self.assertEqual(first.called, row == entry)
                    self.assertEqual(docker.mock_calls, [])

    def test_actual_marker_publication_keeps_release_manifest_and_paper_guards(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'data').mkdir()
            raw_manifest = b'{"files":[]}'
            release = {'source_sha': 'a'*40, 'source_tree': 'b'*40,
                       'image_id': 'sha256:'+'c'*64,
                       'members': {'porota-predeploy-image.tar.gz': {'sha256': 'd'*64},
                                   'porota-deploy-bundle-v2-manifest.json': {
                                       'sha256': hashlib.sha256(raw_manifest).hexdigest()}}}
            rootless.publish_release_marker(root, release, validated=True, manifest=raw_manifest)
            published = root/'data/deploy'
            self.assertEqual((published/'porota-deploy-bundle-v2-manifest.json').read_bytes(), raw_manifest)
            marker = json.loads((published/'CURRENT_STATE_V2.json').read_text())
            self.assertEqual(marker['real_orders_sent'], 0)
            self.assertEqual(marker['real_order_capability'], 'BLOCKED')
            self.assertEqual(marker['mode'], 'PRODUCTION_PAPER')

    def test_actual_deploy_orders_both_inode_gates_around_load_before_mapping(self):
        source = inspect.getsource(rootless.Host.deploy)
        pre = source.index('ROOTLESS_INODE_CAPACITY')
        pre_data = source.index('DATA_INODE_CAPACITY')
        load = source.index('self.docker.call("image", "load"')
        post = source.index('ROOTLESS_POSTLOAD_INODE_RESERVE')
        post_data = source.index('DATA_POSTLOAD_INODE_RESERVE')
        mapping = source.index('self.effective_mapping_probe(')
        self.assertLess(max(pre, pre_data), load)
        self.assertLess(load, min(post, post_data))
        self.assertLess(max(post, post_data), mapping)
        # Exact canonical remote sender must pass the policy floor to the stage.
        sender = inspect.getsource(actions.execute)
        self.assertIn('str(min_inode)', sender)
        self.assertIn('verified_inode_minimum', sender)
        self.assertIn("require(repository == REPO", sender)
        # Verify definition/consumption in the same actual method scope, not
        # merely the helper import or checks' text.
        tree = ast.parse(textwrap.dedent(source))
        assign = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                  and any(isinstance(x, ast.Name) and x.id == 'min_inode' for x in node.targets)]
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == 'require_inode_reserve']
        self.assertEqual(len(assign), 1)
        self.assertEqual(len(calls), 4)
        self.assertLess(assign[0].lineno, min(x.lineno for x in calls))


if __name__ == '__main__':
    main()

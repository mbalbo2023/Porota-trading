"""Regression coverage for the new managed read-only rootless route."""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
import copy
import json
import os
import socket
import stat
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from scripts import rc6_managed_host_inspect as obs


def meta(mode, uid=1000, gid=1000, kind='dir'):
    return obs.metadata(SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid), 1000, 1000, kind)


def info(**updates):
    return dict(SecurityOptions=['name=rootless'], CgroupVersion='2', CgroupDriver='systemd',
                DockerRootDir='/home/porotaadmin/.local/share/porota-rc6/docker',
                ID='fixture-id-not-public', Driver='overlay2', DriverStatus=[],
                Sensitive='CANARY_PRIVATE_SENTINEL', **updates)


def observed():
    d = obs.empty_receipt()
    d.update(observation='OBSERVED', reason='PHYSICAL_OBSERVATION_ONLY',
             daemon=obs.daemon_fields(info(), Path('/home/porotaadmin/.local/share/porota-rc6/docker')))
    d['components'] = dict(home=meta(stat.S_IFDIR | 0o700),
                           runtime=meta(stat.S_IFDIR | 0o700),
                           socket=meta(stat.S_IFSOCK | 0o666, gid=123, kind='socket'))
    return d


class ObservationTests(unittest.TestCase):
    def test_hold_receipt(self):
        self.assertEqual(obs.validate_receipt(obs.empty_receipt())['B4'], 'HOLD')

    def test_store_0710_and_mismatched_gid_reported_not_host_failure(self):
        row = meta(stat.S_IFDIR | 0o710, gid=19)
        self.assertTrue(row['uid_matches'] and row['store_mode'])
        self.assertFalse(row['gid_matches'])

    def test_socket_different_group_not_false_canonical_hold(self):
        row = obs.validate_receipt(observed())['components']['socket']
        self.assertTrue(row['uid_matches'] and row['expected_type'])
        self.assertFalse(row['gid_matches'] or row['no_other_permissions'])

    def test_parent_still_requires_owner_and_no_write(self):
        for mode, uid in ((0o770, 1000), (0o700, 0)):
            d = observed()
            d['components']['runtime'] = meta(stat.S_IFDIR | mode, uid)
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_socket_wrong_type_or_uid_denied(self):
        for mode, uid in ((stat.S_IFREG, 1000), (stat.S_IFSOCK, 0)):
            d = observed()
            d['components']['socket'] = meta(mode | 0o600, uid, kind='socket')
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_daemon_projection_private_data_removed(self):
        d = observed()
        self.assertTrue(all(d['daemon'].values()))
        self.assertNotIn('CANARY_PRIVATE_SENTINEL', json.dumps(d))
        self.assertNotIn('fixture-id-not-public', json.dumps(d))

    def test_wrong_daemon_properties_not_observed(self):
        for key, value in [('DockerRootDir', '/var/lib/docker'), ('SecurityOptions', []),
                           ('CgroupVersion', '1'), ('CgroupDriver', 'cgroupfs'),
                           ('ID', ''), ('Driver', 'vfs'),
                           ('DriverStatus', [['driver-type', 'io.containerd.snapshotter.v1']])]:
            source = info()
            source[key] = value
            d = observed()
            d['daemon'] = obs.daemon_fields(source, Path(info()['DockerRootDir']))
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_receipt_no_mutation_or_runtime_claim(self):
        for key, value in [('host_mutations', 1), ('mutation_authorized', True),
                           ('real_orders_sent', 0), ('state', 'VALIDADO_RUNTIME'),
                           ('server_enforced_read_only', True), ('B4', 'PASS'), ('B5', 'PASS'),
                           ('EXIT_continuity', 'READY'), ('B6', 'PASS')]:
            d = observed()
            d[key] = value
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_receipt_no_unknown_or_raw_values(self):
        for mutate in (lambda d: d.update(secret='sentinel'),
                       lambda d: d['components']['socket'].update(uid_matches='secret'),
                       lambda d: d['daemon'].update(ID='secret'),
                       lambda d: d.update(reason='secret'),
                       lambda d: d['P1'].update(secret='sentinel')):
            d = observed()
            mutate(d)
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_capacity_exact_floors_and_bad_values(self):
        for free, inodes, expected in [(obs.RESIDUAL, 10, True), (obs.RESIDUAL-1, 9, False)]:
            raw = SimpleNamespace(f_bavail=free, f_blocks=obs.RESIDUAL*2,
                                  f_frsize=1, f_favail=inodes, f_files=100)
            with patch.object(obs.os, 'fstatvfs', return_value=raw):
                result = obs.capacity(3)
            self.assertIs(result['residual_floor_ok'], expected)
            self.assertIs(result['inode_floor_ok'], expected)
            d = observed()
            d['P1']['docker_store'] = result
            obs.validate_receipt(d)
            d['P1']['docker_store']['inode_floor_ok'] = not expected
            with self.assertRaises(ValueError):
                obs.validate_receipt(d)

    def test_directory_fd_does_not_follow_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            p = Path(tmp)
            (p/'real').mkdir()
            (p/'alias').symlink_to(p/'real', target_is_directory=True)
            root = os.open(p, obs.DIR_FLAGS)
            stack.callback(os.close, root)
            components = {}
            self.assertIsNone(obs.open_dir(root, 'alias', stack, components, 'store', os.getuid(), os.getgid()))
            self.assertFalse(components['store']['expected_type'])
            self.assertIsNotNone(obs.open_dir(root, 'real', stack, components, 'store', os.getuid(), os.getgid()))
            self.assertIsNone(obs.open_dir(root, 'missing', stack, components, 'state', os.getuid(), os.getgid()))
            self.assertFalse(components['state']['present'])

    def test_http_request_only_fixed_get_and_bounds(self):
        client, response = MagicMock(), MagicMock()
        client.__enter__.return_value = client
        response.status = 200
        response.read.return_value = json.dumps(info()).encode()
        with patch.object(obs.socket,'socket',return_value=client), patch.object(obs.http.client,'HTTPResponse',return_value=response):
            value = obs.socket_info(Path('/proc/self/fd/7/porota-rc6-docker.sock'))
            self.assertEqual(value['ID'], info()['ID'])
            client.sendall.assert_called_once_with(b'GET /info HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            response.read.assert_called_once_with(obs.MAX_INFO+1)
            response.read.return_value = b'x'*(obs.MAX_INFO+1)
            self.assertIsNone(obs.socket_info(Path('/proc/self/fd/7/porota-rc6-docker.sock')))
            for raw in (b'{"ID":"a","ID":"b"}',b'{"ID":NaN}'):
                response.read.return_value = raw
                with self.assertRaises(ValueError):
                    obs.socket_info(Path('/proc/self/fd/7/porota-rc6-docker.sock'))

    def test_real_unix_fixture_only_get_info_through_anchored_directory(self):
        try:
            server_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except PermissionError:
            self.skipTest('sandbox prohibits UNIX socket creation; mocked request tested separately')
        with tempfile.TemporaryDirectory() as tmp, server_socket as server:
            path = Path(tmp)/'fixture.sock'
            server.bind(str(path))
            server.listen()
            server.settimeout(3)
            requests = []
            body = json.dumps(info()).encode()
            def serve():
                with server.accept()[0] as client:
                    client.settimeout(3)
                    request = b''
                    while not request.endswith(b'\r\n\r\n'):
                        chunk = client.recv(4096)
                        if not chunk:
                            break
                        request += chunk
                    requests.append(request)
                    client.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: '+str(len(body)).encode()+b'\r\nConnection: close\r\n\r\n'+body)
            t = threading.Thread(target=serve, daemon=True)
            t.start()
            fd = os.open(tmp, obs.DIR_FLAGS)
            try:
                result = obs.socket_info(Path('/proc/self/fd')/str(fd)/path.name)
            finally:
                os.close(fd)
            t.join(4)
            self.assertFalse(t.is_alive())
            self.assertEqual(requests, [b'GET /info HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n'])
            self.assertTrue(obs.daemon_fields(result, Path(info()['DockerRootDir']))['rootless'])

    def test_wrong_identity_no_filesystem_or_socket(self):
        with patch.object(obs.os, 'getuid', return_value=999), patch.object(obs.pwd,'getpwuid',return_value=SimpleNamespace(pw_name='foreign',pw_dir='/x')), patch.object(obs.os,'open') as opening:
            self.assertEqual(obs.observe()['reason'], 'HOST_ACCOUNT_MISMATCH')
            opening.assert_not_called()

    def test_transport_exact_standalone_no_raw_output(self):
        from scripts import porota_actions_host as host
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, 'connection', return_value=nullcontext((['ssh'],None,None))), patch.object(host, 'ssh_run') as run:
            p = Path(tmp)/'receipt.json'
            run.return_value = SimpleNamespace(returncode=0,stdout=json.dumps(observed()).encode())
            self.assertEqual(obs.run_inspection(p), 0)
            self.assertEqual(run.call_args.args[1], ['/usr/bin/timeout','--kill-after=2s','20s',
                                                     '/usr/bin/python3','-I','-S','-B','-','--observe'])
            self.assertEqual(run.call_args.kwargs['data'], Path(obs.__file__).read_bytes())
            self.assertEqual(json.loads(p.read_text())['real_orders_sent'], None)
            bad = observed()
            bad['daemon']['raw'] = 'CANARY_PRIVATE_SENTINEL'
            run.return_value.stdout = json.dumps(bad).encode()
            self.assertEqual(obs.run_inspection(p), 1)
            self.assertNotIn('CANARY_PRIVATE_SENTINEL', p.read_text())

    def test_transport_failed_no_old_receipt_success(self):
        from scripts import porota_actions_host as host
        with tempfile.TemporaryDirectory() as tmp, patch.object(host,'connection',side_effect=ValueError('CANARY_PRIVATE_SENTINEL')), patch.object(host,'ssh_run') as run:
            p=Path(tmp)/'receipt.json'
            p.write_text(json.dumps(observed()))
            self.assertEqual(obs.run_inspection(p), 1)
            run.assert_not_called()
            self.assertEqual(json.loads(p.read_text())['reason'], 'TRANSPORT_OR_RECEIPT_UNVERIFIED')
            self.assertNotIn('CANARY_PRIVATE_SENTINEL', p.read_text())


if __name__ == '__main__':
    unittest.main()

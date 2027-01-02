"""Regression coverage for the new managed read-only rootless route."""
from contextlib import ExitStack, nullcontext
from pathlib import Path
from types import SimpleNamespace
import copy
from datetime import datetime, timedelta, timezone
import sqlite3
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
            self.assertEqual(run.call_args.args[1], ['/usr/bin/timeout','--kill-after=2s','75s',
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



class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime.now(timezone.utc)
        self.cid='a'*64; self.obs_cid='b'*64
        self.marker={'source_sha':'c'*40,'source_tree':'d'*40,'attempt':'fixture',
            'image_id':'sha256:'+'e'*64,'roles':{'dashboard':self.cid,'observer':self.obs_cid},
            'daemon_id':'fixture-id-not-public','database':{'dataset_sha256':obs.sha(b'dataset')},
            'operator_pause':{'intent':{'receipt_sha256':obs.PAUSE_SHA}}}
        self.ns={'namespace_sha':'1'*64}
        self.db={'exit_reader':'WAITING_MARKET_NOT_READY','reader_heartbeat':self.now.isoformat(),
                 'supervisor_heartbeat':self.now.isoformat(),'session':'MARKET_CLOSED','real_orders_sent':0}
    def role(self,role='observer'):
        cid=self.marker['roles'][role]
        mounts=[dict(Type='bind',Destination='/app/data',Source='/opt/porota-trading/data',RW=True),
                dict(Type='bind',Destination='/app/operator',Source=str(obs.HOME/'.config/porota-rc6/operator'),RW=False)]
        if role=='observer':
            mounts.append(dict(Type='bind',Destination='/run/secrets/rc6_iol_rest.env',
               Source=str(obs.HOME/'.local/state/porota-rc6/attempts/fixture/iol-rest.env'),RW=False))
        return dict(Id=cid,ImageID=self.marker['image_id'],Names=[f'/porota-rc6-{role}-fixture'],
                    State='running',Labels={'io.porota.project':'rc6','io.porota.role':role,'io.porota.attempt':'fixture',
                    'unrelated':'CANARY_PRIVATE_SENTINEL'},Mounts=mounts,HostConfig={'NetworkMode':'default'})
    def report(self):
        started=self.now-timedelta(seconds=10)
        return {'paper':True,'init_ticks':1,'pause':self.marker['operator_pause']['intent'],'gate':obs.GATE,
                'health':{'schema':'rc6.runtime-child-health.v1','source_sha':self.marker['source_sha'],
                          'candidate_tree_sha':self.marker['source_tree'],'market_provider':'IOL_REST',
                          'recorded_at':self.now.isoformat(),'roles_match':True},
                'exit':{'state':'RUNNING','pid':4,'started_at':started.isoformat(),'alive':True},
                'generation':{'pid':4,'parent_pid':2,'parent_parent_pid':1,'parent_start_ticks':2,
                              'init_start_ticks':1,'start_ticks':3,'kernel_started_unix_s':started.timestamp()}}
    def fake_db(self,reader='WAITING_MARKET',session='MARKET_CLOSED',real=0):
        c=sqlite3.connect(':memory:');self.addCleanup(c.close)
        c.executescript('CREATE TABLE observer_state(id,mode,real_orders_sent,session_state,heartbeat_at);CREATE TABLE paper_workspace(id,dataset_id);CREATE TABLE paper_exit_reader_state(id,state,heartbeat_at);CREATE TABLE paper_supervisor_state(id,state,heartbeat_at)')
        c.execute('INSERT INTO observer_state VALUES(1,?,?,?,?)',('PRODUCTION_PAPER',real,session,self.now.isoformat()))
        c.execute('INSERT INTO paper_workspace VALUES(1,?)',('dataset',))
        c.execute('INSERT INTO paper_exit_reader_state VALUES(1,?,?)',(reader,(self.now-timedelta(seconds=3600) if reader=='WAITING_MARKET' else self.now).isoformat()))
        c.execute('INSERT INTO paper_supervisor_state VALUES(1,?,?)',('RUNNING',self.now.isoformat()))
        return c
    def test_general_custody_uid_not_gid_but_physical_group_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp,ExitStack() as stack:
            d=Path(tmp);(d/'own').mkdir(mode=0o700)
            parent=os.open(d,obs.DIR_FLAGS);stack.callback(os.close,parent)
            me=os.getuid();group=os.getgid()
            # Actual group is observed but not pinned for ordinary authority.
            fd=obs.open_component(parent,'own',stack,directory=True,owner=(me,None))
            self.assertEqual(os.fstat(fd).st_gid,group)
            with self.assertRaisesRegex(obs.Hold,'B4_TARGET_REQUIRED_GID'):
                obs.open_component(parent,'own',stack,directory=True,owner=(me,group+1),scope='B4_TARGET')
            with self.assertRaisesRegex(obs.Hold,'B4_TARGET_MODE'):
                obs.open_component(parent,'own',stack,directory=True,owner=(me,group),mode=0o775,scope='B4_TARGET')
    def test_only_filtered_exact_role_summary_and_no_secret_projection(self):
        row=self.role()
        self.assertEqual(obs.verify_role_summary([row],self.obs_cid,self.marker,'observer'),(self.obs_cid,self.marker['image_id']))
        for mutate in (lambda d:d.update(Id=self.cid),lambda d:d.update(ImageID='bad'),
                       lambda d:d.update(State='exited'),lambda d:d.update(Names=['/other']),
                       lambda d:d['Labels'].update({'io.porota.role':'dashboard'}),
                       lambda d:d['Mounts'][1].update(RW=True),lambda d:d['Mounts'][2].update(Source='other'),
                       lambda d:d.update(HostConfig={'NetworkMode':'host'})):
            d=copy.deepcopy(row);mutate(d)
            with self.assertRaises(obs.Hold):obs.verify_role_summary([d],self.obs_cid,self.marker,'observer')
        with self.assertRaises(obs.Hold):obs.verify_role_summary([row,row],self.obs_cid,self.marker,'observer')
        client,response=MagicMock(),MagicMock()
        client.__enter__.return_value=client;response.status=200;response.read.return_value=json.dumps([row]).encode()
        with patch.object(obs.socket,'socket',return_value=client),patch.object(obs.http.client,'HTTPResponse',return_value=response):
            self.assertEqual(obs.exact_role_summary(Path('/proc/self/fd/7/socket'),self.obs_cid,self.marker,'observer'),(self.obs_cid,self.marker['image_id']))
            raw=client.sendall.call_args.args[0]
            self.assertTrue(raw.startswith(b'GET /containers/json?all=1&filters='))
            self.assertIn(self.obs_cid.encode(),raw)
            self.assertNotIn(b'/inspect',raw)
            self.assertNotIn(b'/logs',raw)
    def test_quiet_waiting_is_not_readiness_and_exact_ledger(self):
        row=obs.db_state(self.fake_db(),self.marker,self.now)
        self.assertEqual(row['exit_reader'],'WAITING_MARKET_NOT_READY')
        self.assertEqual(obs.db_state(self.fake_db('READY','OPEN'),self.marker,self.now)['exit_reader'],'READY_FRESH')
        for c in (self.fake_db('WAITING_MARKET','OPEN'),self.fake_db(real=1),self.fake_db(real='0')):
            with self.assertRaises(obs.Hold):obs.db_state(c,self.marker,self.now)
    def test_actual_worker_generation_freshness_not_market_clock(self):
        r=self.report();r.pop('paper');r.pop('init_ticks')
        self.assertEqual(obs.verify_exit_gate(r,self.marker,None,self.now)['init_start_ticks'],1)
        for mutate in (lambda d:d.update(gate='GO'),lambda d:d.update(pause=None),
                       lambda d:d['exit'].update(alive=False),
                       lambda d:d['generation'].update(parent_parent_pid=2),
                       lambda d:d['health'].update(recorded_at=(self.now-timedelta(seconds=121)).isoformat()),
                       lambda d:d['generation'].update(kernel_started_unix_s=0)):
            d=copy.deepcopy(r);mutate(d)
            with self.assertRaises(obs.Hold):obs.verify_exit_gate(d,self.marker,None,self.now)
    def test_two_cuts_success_is_never_B4_or_ready_claim(self):
        with patch.object(obs,'namespace_cut',return_value=(self.ns,self.marker)),patch.object(obs,'db_identity',return_value=(1,2,3)), \
             patch.object(obs,'socket_info',return_value=info()),patch.object(obs.os,'stat',return_value=SimpleNamespace(st_dev=1,st_ino=2,st_mode=3,st_uid=4,st_gid=5)), \
             patch.object(obs.Path,'lstat',return_value=SimpleNamespace(st_dev=1,st_ino=2,st_mode=3,st_uid=4,st_gid=5)), \
             patch.object(obs,'exact_role_summary',side_effect=lambda p,c,m,r:(c,m['image_id'])), \
             patch.object(obs,'host_pause',return_value=self.marker['operator_pause']['intent']), \
             patch.object(obs,'observe_db',return_value=self.db), \
             patch.object(obs,'fixed_role_probe',side_effect=lambda m,r,*a:self.report() if r=='observer' else {'paper':True,'init_ticks':10}):
            result=obs.observe_runtime('/fixture',7,(1,2,3,4,5),info())
            self.assertEqual(result['state'],'TWO_FRESH_CUTS_MATCH_NOT_FENCE_BOUND')
            d=observed();d['runtime']=result
            self.assertEqual(obs.validate_receipt(d)['B4'],'HOLD')
            self.assertEqual(d['runtime']['exit_reader'],'WAITING_MARKET_NOT_READY')
            self.assertEqual(d['real_orders_sent'],None)
            self.assertEqual(d['EXIT_continuity'],'NO_VERIFICADO')
            self.assertNotIn('CANARY_PRIVATE_SENTINEL',json.dumps(d))
    def test_generation_drift_fails_closed(self):
        reports=[self.report(),{'paper':True,'init_ticks':10},self.report(),{'paper':True,'init_ticks':11}]
        with patch.object(obs,'namespace_cut',return_value=(self.ns,self.marker)),patch.object(obs,'db_identity',return_value=(1,2,3)), \
             patch.object(obs,'socket_info',return_value=info()),patch.object(obs.os,'stat',return_value=SimpleNamespace(st_dev=1,st_ino=2,st_mode=3,st_uid=4,st_gid=5)), \
             patch.object(obs.Path,'lstat',return_value=SimpleNamespace(st_dev=1,st_ino=2,st_mode=3,st_uid=4,st_gid=5)), \
             patch.object(obs,'exact_role_summary',side_effect=lambda p,c,m,r:(c,m['image_id'])), \
             patch.object(obs,'host_pause',return_value=self.marker['operator_pause']['intent']), \
             patch.object(obs,'observe_db',return_value=self.db),patch.object(obs,'fixed_role_probe',side_effect=reports):
            result=obs.observe_runtime('/fixture',7,(1,2,3,4,5),info())
            self.assertEqual(result['state'],'HOLD')
            self.assertEqual(result['stage'],'INTERCUT')
            self.assertEqual(result['reason'],'INTERCUT_DRIFT')
            self.assertIsNone(result['real_orders_sent'])
    def test_runtime_hold_cannot_claim_partial_or_unknown_fields(self):
        for key,val in [('real_orders_sent',0),('stage','raw secret'),('reason','raw secret'),('continuity','READY'),
                        ('paper_mode','PRODUCTION_PAPER'),('namespace_sha256','1'*64)]:
            d=observed();d['runtime'][key]=val
            with self.assertRaises(ValueError):obs.validate_receipt(d)
    def test_probe_source_emits_no_environment_dump_or_order_calls(self):
        for source in (obs.DASHBOARD_PROBE,obs.EXIT_GATE_PROBE):
            self.assertIn('os.environ.get(k)==v',source)
            self.assertNotIn('dict(os.environ)',source)
            self.assertNotIn('TELEGRAM_',source)
            self.assertNotIn('send_order',source)
            compile(source,'<fixed-probe>','exec')


if __name__ == '__main__':
    unittest.main()

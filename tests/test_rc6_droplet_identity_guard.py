"""Host identity must be exact before any Deploy V2 host mutation."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

from scripts import rc6_droplet_identity_guard as guard


class Response:
    status = 200

    def __init__(self, body):
        self.body = BytesIO(body)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self, size):
        return self.body.read(size)


class Opener:
    def __init__(self, identity=b'594077619\n', region=b'nyc1\n'):
        self.values = {'id': identity, 'region': region}
        self.requests = []

    def open(self, request, timeout):
        assert timeout == 3
        self.requests.append(request.full_url)
        return Response(self.values[request.full_url.rsplit('/', 1)[-1]])


class IdentityTests(unittest.TestCase):
    def test_exact_id_and_region_with_link_local_metadata(self):
        opener = Opener()
        self.assertEqual(guard.verify('594077619', 'nyc1', opener),
                         ('594077619', 'nyc1'))
        self.assertEqual(opener.requests, [guard.BASE + 'id', guard.BASE + 'region'])

    def test_wrong_host_unavailable_or_oversized_metadata_fails_closed(self):
        for opener in (Opener(identity=b'594077620\n'),
                       Opener(region=b'nyc3\n'),
                       Opener(identity=b'9' * 65),
                       Opener(identity=b'')):
            with self.assertRaises(guard.IdentityRejected):
                guard.verify('594077619', 'nyc1', opener)
        with patch.object(guard.urllib.request, 'build_opener',
                          return_value=Opener(identity=b'594077620')) as factory:
            with self.assertRaisesRegex(guard.IdentityRejected, 'MISMATCH'):
                guard.verify('594077619', 'nyc1')
            factory.assert_called_once()
            self.assertEqual(factory.call_args.args[0].proxies, {})

    def test_fixed_account_identity_uses_actual_uid_and_account_name(self):
        with patch.object(guard.os, 'getuid', return_value=1000), \
                patch.object(guard.os, 'geteuid', return_value=1000), \
                patch.object(guard.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name='porotaadmin', pw_uid=1000)):
            guard.verify_fixed_account()
        for uid, euid, name in ((0, 0, 'root'), (1000, 0, 'porotaadmin'), (1000, 1000, 'other')):
            with self.subTest(uid=uid, euid=euid, name=name), patch.object(guard.os, 'getuid', return_value=uid), \
                    patch.object(guard.os, 'geteuid', return_value=euid), \
                    patch.object(guard.pwd, 'getpwuid', return_value=SimpleNamespace(pw_name=name, pw_uid=uid)):
                with self.assertRaises(guard.IdentityRejected):
                    guard.verify_fixed_account()

    def test_guard_cli_returns_fixed_code_only_not_local_identity(self):
        args = ['--expected-id', '123456789', '--expected-region', 'lab9', '--require-fixed-account']
        with patch.object(guard, 'verify', return_value=('123456789', 'lab9')), \
                patch.object(guard, 'verify_fixed_account', create=True) as fixed, redirect_stdout(StringIO()) as output:
            self.assertEqual(guard.main(args), 0)
            fixed.assert_called_once_with()
            self.assertEqual(output.getvalue(), 'RC6_DROPLET_IDENTITY=GREEN\n')

    def test_workflow_checks_host_before_any_mutation(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/porota-deploy-v2-promote.yml').read_text()
        identity = workflow.index('Pin exact DigitalOcean Droplet before host mutation')
        first_mutation = workflow.index('Reconcile only exact A138 cleanly exited host barrier')
        self.assertLess(identity, first_mutation)
        self.assertIn('--expected-id 594077619 --expected-region nyc1', workflow)
        self.assertIn('< scripts/rc6_droplet_identity_guard.py', workflow)


if __name__ == '__main__':
    unittest.main()

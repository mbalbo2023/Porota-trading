#!/usr/bin/env python3
"""Fail closed unless SSH reached the pinned DigitalOcean RC6 Droplet."""
from __future__ import annotations

import argparse
import os
import pwd
import re
import urllib.error
import urllib.request

BASE = 'http://169.254.169.254/metadata/v1/'


class IdentityRejected(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def validate_expected_identity(expected_id, expected_region):
    if (type(expected_id) is not str or not re.fullmatch(r'[1-9][0-9]{5,19}', expected_id)
            or type(expected_region) is not str or not re.fullmatch(r'[a-z]{2,12}[0-9]{1,2}', expected_region)):
        raise IdentityRejected('EXPECTED_IDENTITY_INVALID')
    return expected_id, expected_region


def verify_fixed_account():
    try:
        uid = os.getuid()
        account = pwd.getpwuid(uid)
        if uid == os.geteuid() == 1000 and account.pw_uid == 1000 and account.pw_name == 'porotaadmin':
            return
    except (OSError, KeyError):
        pass
    raise IdentityRejected('HOST_ACCOUNT_MISMATCH')


def read_metadata(key, opener):
    if key not in {'id', 'region'}:
        raise IdentityRejected('METADATA_KEY_INVALID')
    request = urllib.request.Request(BASE + key, method='GET')
    try:
        with opener.open(request, timeout=3) as response:
            if response.status != 200:
                raise IdentityRejected('METADATA_HTTP_RED')
            value = response.read(65)
    except (OSError, urllib.error.URLError) as exc:
        raise IdentityRejected('METADATA_UNAVAILABLE') from exc
    if not value or len(value) > 64:
        raise IdentityRejected('METADATA_RESPONSE_INVALID')
    try:
        value = value.decode('ascii').removesuffix('\n')
    except UnicodeDecodeError as exc:
        raise IdentityRejected('METADATA_RESPONSE_INVALID') from exc
    pattern = r'[1-9][0-9]{5,19}' if key == 'id' else r'[a-z]{2,12}[0-9]{1,2}'
    if re.fullmatch(pattern, value) is None:
        raise IdentityRejected('METADATA_RESPONSE_INVALID')
    return value


def verify(expected_id, expected_region, opener=None):
    validate_expected_identity(expected_id, expected_region)
    # Link-local metadata must not use inherited proxies or redirects.
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    droplet_id = read_metadata('id', opener)
    region = read_metadata('region', opener)
    if droplet_id != expected_id or region != expected_region:
        raise IdentityRejected('DROPLET_IDENTITY_MISMATCH')
    return droplet_id, region


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-id', required=True)
    parser.add_argument('--expected-region', required=True)
    parser.add_argument('--require-fixed-account', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.require_fixed_account:
            verify_fixed_account()
        verify(args.expected_id, args.expected_region)
    except IdentityRejected as exc:
        print(f'RC6_DROPLET_IDENTITY=RED|reason={exc}')
        return 2
    # The protected physical selectors are not receipt payloads. In
    # particular, avoid printing or hashing the low-entropy Droplet ID.
    print('RC6_DROPLET_IDENTITY=GREEN')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

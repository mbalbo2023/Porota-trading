"""Fixed-field read-only runner capability diagnostics; never runner authority."""
import hashlib
import os
import stat
from types import SimpleNamespace

import pytest

from scripts import rc6_runner_apparmor_observation as observe


def test_fixed_observation_does_not_disclose_unrelated_profile_labels(monkeypatch):
    raw = {
        observe.ENABLED: b'Y\n',
        observe.RESTRICTED: b'1\n',
        observe.PROCESS_LABEL: b'private-label-example (enforce)\n',
        observe.LOADED: b'bwrap (enforce)\nunrelated-private-label (complain)\n',
    }
    monkeypatch.setattr(observe, '_read_kernel', lambda path, limit: raw[path])
    monkeypatch.setattr(observe, '_profile_file', lambda path: {
        'state': 'ABSENT', 'sha256': None, 'owner_uid': None, 'mode': None,
    })
    receipt = observe.observe('PROBE_UNSHARE_PERMISSION_EXIT_1')
    assert receipt['apparmor_enabled'] == 'YES'
    assert receipt['restrict_unprivileged_userns'] == 'YES'
    assert receipt['process_profile_category'] == 'OTHER'
    assert receipt['loaded_profile_names']['bwrap'] == 'ENFORCE'
    assert receipt['loaded_profile_names']['bwrap-userns-restrict'] == 'NOT_LISTED'
    assert receipt['prior_canary_label'] == 'PROBE_UNSHARE_PERMISSION_EXIT_1'
    assert receipt['prior_canary_source'] == 'CALLER_SUPPLIED_UNAUTHENTICATED'
    assert 'private-label' not in str(receipt)
    assert receipt['automatic_go'] is False and receipt['release_authority'] is False
    assert receipt['runtime'] == 'NO_VERIFICADO'


@pytest.mark.parametrize('value,expected', [(None,'UNAVAILABLE'), (b'garbage','INVALID'),
                                            (b'Y\n','YES'), (b'N\n','NO')])
def test_enabled_missing_and_invalid_are_not_truthy(value, expected):
    assert observe._scalar(value, {b'Y': 'YES', b'N': 'NO'}) == expected


def test_missing_and_invalid_loaded_observation_never_infer_absent_profile():
    assert set(observe._loaded_profiles(None).values()) == {'UNAVAILABLE'}
    assert set(observe._loaded_profiles(b'bwrap (enforce)\nbwrap (complain)\n').values()) == {'INVALID'}
    assert set(observe._loaded_profiles(b'bad record').values()) == {'INVALID'}
    assert set(observe._loaded_profiles(b'').values()) == {'INVALID'}


def test_invalid_or_unavailable_label_and_untrusted_prior_canary(monkeypatch):
    monkeypatch.setattr(observe, '_read_kernel', lambda path, limit: None)
    monkeypatch.setattr(observe, '_profile_file', lambda path: {
        'state': 'UNAVAILABLE', 'sha256': None, 'owner_uid': None, 'mode': None,
    })
    result = observe.observe('secret-unknown-label')
    assert result['process_profile_category'] == 'UNAVAILABLE'
    assert result['prior_canary_label'] == 'INVALID'
    assert 'secret-unknown-label' not in str(result)
    assert observe._label(b'\x00') == 'INVALID'
    assert observe._label(b'unconfined\n') == 'UNCONFINED'


def test_bounded_regular_read_does_not_follow_symlink_or_return_truncation(tmp_path):
    target = tmp_path / 'target'
    target.write_bytes(b'abcd')
    assert observe._read_limited(target, 4) == b'abcd'
    assert observe._read_limited(target, 3) is None
    link = tmp_path / 'link'
    link.symlink_to(target)
    assert observe._read_limited(link, 4) is None


def test_profile_file_bounded_digest_metadata_and_unsafe_modes(tmp_path, monkeypatch):
    # A synthetic root-owned path view over private test bytes. This fixture
    # is not evidence that any runner profile exists, is loaded, or is trusted.
    path = tmp_path / 'bwrap'
    raw = b'fixture-only-profile-no-disclosure'
    path.write_bytes(raw)
    path.chmod(0o644)
    monkeypatch.setattr(observe, 'PROFILE_FILES', (path,))
    real_fstat = os.fstat

    def fixture_stat(fd):
        row = real_fstat(fd)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_uid', 'st_mode', 'st_mtime_ns', 'st_ctime_ns')
        result = SimpleNamespace(**{key: getattr(row, key) for key in fields})
        result.st_uid = 0
        if stat.S_ISDIR(row.st_mode):
            result.st_mode &= ~0o022
        return result

    monkeypatch.setattr(observe.os, 'fstat', fixture_stat)
    receipt = observe._profile_file(path)
    assert receipt == {'state': 'FILESYSTEM_OBSERVED_ONLY', 'owner_uid': 0, 'mode': '0644',
                       'sha256': hashlib.sha256(raw).hexdigest()}
    assert raw.decode() not in str(receipt)
    path.chmod(0o666)
    assert observe._profile_file(path)['state'] == 'UNSAFE'
    path.chmod(0o644)
    path.write_bytes(b'')
    assert observe._profile_file(path)['state'] == 'INVALID'
    path.unlink()
    assert observe._profile_file(path)['state'] == 'ABSENT'
    path.symlink_to(tmp_path / 'target')
    assert observe._profile_file(path)['state'] == 'UNAVAILABLE'


def test_profile_files_fixed_path_scope_and_hold_cli(capsys):
    assert set(map(str, observe.PROFILE_FILES)) == {
        '/etc/apparmor.d/bwrap', '/etc/apparmor.d/bwrap-userns-restrict',
        '/usr/share/apparmor/extra-profiles/bwrap-userns-restrict',
    }
    assert observe.main(['--bad', 'untrusted-value']) == 79
    assert 'untrusted-value' not in capsys.readouterr().out

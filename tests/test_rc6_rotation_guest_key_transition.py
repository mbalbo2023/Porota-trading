"""OFFHOST synthetic file fixtures only; no real account or authorized key touched."""
from copy import deepcopy
import base64
import hashlib
import os

import pytest

from scripts import rc6_rotation_guest_inventory as inventory
from scripts import rc6_rotation_guest_key_transition as transition
from scripts.rc6_host_credential_rotation import canonical_digest


def sha(b):
    return hashlib.sha256(b).hexdigest()


def line(seed, comment):
    kind = b'ssh-ed25519'
    blob = b'\x00\x00\x00\x0b' + kind + b'\x00\x00\x00\x20' + seed*32
    return kind + b' ' + base64.b64encode(blob) + b' ' + comment + b'\n'


old = line(b'X', b'legacy')
new = line(b'Y', b'rc6-production-rotation')
other = line(b'Z', b'unrelated with whitespace')
initial = b'# preserve this comment\n\n' + old + other
staged = initial + new
final = initial.replace(old, b'') + new


def plan(phase):
    before, after = (initial, staged) if phase == 'ENROLL' else (staged, final)
    oldrow = inventory.parse_authorized_keys(old)[0]
    newrow = inventory.parse_authorized_keys(new)[0]
    return {'schema': 'rc6.rotation.guest-key-transition.v1', 'phase': phase,
            'before_sha256': sha(before), 'after_sha256': sha(after),
            'legacy_record': oldrow, 'new_record': newrow,
            'migration_id_sha256': sha(b'migration'),
            'prior_independent_probe_sha256': sha(b'new accepted') if phase == 'REVOKE' else None,
            'external_operation_authorization_sha256': sha(b'separate auth '+phase.encode())}


def test_byte_preserving_enrollment_and_revocation():
    for phase, before, after, public in [('ENROLL', initial, staged, new), ('REVOKE', staged, final, None)]:
        p=plan(phase)
        assert transition.propose_bytes(p, canonical_digest(p), before, public) == after
    assert other in final and b'# preserve this comment\n\n' in final


@pytest.mark.parametrize('variant', ['wrong_pin','old_missing','extra_key','new_dup','options','wrong_after',
                                    'stale_probe','no_revoke_probe','same_auth','other_path'])
def test_fail_closed_before_any_write(variant):
    p=deepcopy(plan('ENROLL'));raw=initial;pub=new;pin=None
    if variant=='wrong_pin':pin='a'*64
    elif variant=='old_missing':raw=initial.replace(old,b'')
    elif variant=='extra_key':raw+=new
    elif variant=='new_dup':pub=old
    elif variant=='options':pub=b'command="echo x" '+new
    elif variant=='wrong_after':p['after_sha256']='a'*64
    elif variant=='stale_probe':p['prior_independent_probe_sha256']='b'*64
    elif variant=='no_revoke_probe':p=plan('REVOKE');p['prior_independent_probe_sha256']=None;raw=staged;pub=None
    elif variant=='same_auth':p=plan('REVOKE');p['external_operation_authorization_sha256']=p['prior_independent_probe_sha256'];raw=staged;pub=None
    else:p['path']='/other'
    with pytest.raises(transition.KeyTransitionHold):transition.propose_bytes(p,pin or canonical_digest(p),raw,pub)


def test_atomic_commit_and_stale_precondition(tmp_path,monkeypatch):
    home=tmp_path/'synthetic-home';home.mkdir(mode=0o700)
    dot=home/'.ssh';dot.mkdir(mode=0o700)
    f=dot/'authorized_keys';f.write_bytes(initial);f.chmod(0o600)
    monkeypatch.setattr(inventory,'_open_home',lambda *_:os.open(home,os.O_RDONLY|os.O_DIRECTORY))
    p=plan('ENROLL')
    r=transition.apply_local_file(p,canonical_digest(p),home,os.getuid(),new)
    assert r['state']=='LOCAL_KEY_FILE_TRANSITION_MATCHED' and r['authority_verified'] is False
    assert f.read_bytes()==staged and f.stat().st_mode&0o777==0o600
    with pytest.raises(transition.KeyTransitionHold):transition.apply_local_file(p,canonical_digest(p),home,os.getuid(),new)
    assert f.read_bytes()==staged
    q=plan('REVOKE');r=transition.apply_local_file(q,canonical_digest(q),home,os.getuid(),None)
    assert f.read_bytes()==final and r['after_sha256']==sha(final)
    assert sorted(x.name for x in dot.iterdir())==['authorized_keys']


def test_refuses_symlink_or_hardlink(tmp_path,monkeypatch):
    home=tmp_path/'synthetic-home';home.mkdir(mode=0o700);dot=home/'.ssh';dot.mkdir(mode=0o700)
    f=dot/'authorized_keys';target=dot/'other';target.write_bytes(initial);target.chmod(0o600)
    monkeypatch.setattr(inventory,'_open_home',lambda *_:os.open(home,os.O_RDONLY|os.O_DIRECTORY))
    p=plan('ENROLL');f.symlink_to(target)
    with pytest.raises(transition.KeyTransitionHold):transition.apply_local_file(p,canonical_digest(p),home,os.getuid(),new)
    f.unlink();os.link(target,f)
    with pytest.raises(transition.KeyTransitionHold):transition.apply_local_file(p,canonical_digest(p),home,os.getuid(),new)
    assert target.read_bytes()==initial


@pytest.mark.parametrize('failure', ['rename', 'directory_fsync', 'cooperating_lock', 'concurrent_change'])
def test_failure_preserves_or_never_claims_rollback(tmp_path,monkeypatch,failure):
    import fcntl
    import stat
    home=tmp_path/'synthetic-home';home.mkdir(mode=0o700);dot=home/'.ssh';dot.mkdir(mode=0o700)
    f=dot/'authorized_keys';f.write_bytes(initial);f.chmod(0o600)
    monkeypatch.setattr(inventory,'_open_home',lambda *_:os.open(home,os.O_RDONLY|os.O_DIRECTORY))
    p=plan('ENROLL')
    def fault(*args,**kwargs):
        raise OSError('synthetic confidential input must not leak')
    locker=None
    if failure=='rename':
        monkeypatch.setattr(os,'replace',fault)
    elif failure=='directory_fsync':
        sync=os.fsync
        def fail_directory(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode): fault()
            return sync(fd)
        monkeypatch.setattr(os,'fsync',fail_directory)
    elif failure=='cooperating_lock':
        locker=os.open(dot,os.O_RDONLY|os.O_DIRECTORY)
        fcntl.flock(locker,fcntl.LOCK_EX|fcntl.LOCK_NB)
    else:
        sync=os.fsync
        def change_original(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                f.write_bytes(initial+b'# external change\n')
            return sync(fd)
        monkeypatch.setattr(os,'fsync',change_original)
    try:
        with pytest.raises(transition.KeyTransitionHold,match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
            transition.apply_local_file(p,canonical_digest(p),home,os.getuid(),new)
        expected=staged if failure=='directory_fsync' else (
            initial+b'# external change\n' if failure=='concurrent_change' else initial)
        assert f.read_bytes()==expected
        assert sorted(x.name for x in dot.iterdir())==['authorized_keys']
    finally:
        if locker is not None:os.close(locker)


def hardening_fixture(tmp_path, monkeypatch):
    home = tmp_path / 'synthetic-home'
    home.mkdir(mode=0o700)
    dot = home / '.ssh'
    dot.mkdir(mode=0o700)
    path = dot / 'authorized_keys'
    path.write_bytes(initial)
    path.chmod(0o600)
    monkeypatch.setattr(inventory, '_open_home',
                        lambda *_: os.open(home, os.O_RDONLY | os.O_DIRECTORY))
    return home, dot, path


def test_hardening_staged_payload_changes_before_final_signature(tmp_path, monkeypatch):
    import stat
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    sync = os.fsync
    def alter_after_sync(fd):
        sync(fd)
        if stat.S_ISREG(os.fstat(fd).st_mode):
            # Same-size valid-looking byte difference before staged fstat.
            assert os.pwrite(fd, b'!', 0) == 1
    monkeypatch.setattr(os, 'fsync', alter_after_sync)
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert path.read_bytes() == initial, 'mismatching staging must not reach rename'
    assert sorted(x.name for x in dot.iterdir()) == ['authorized_keys']


def test_hardening_failed_temp_close_sanitized_and_lock_released(tmp_path, monkeypatch):
    import fcntl
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    real_open, real_close = os.open, os.close
    tempfd, descriptors = [], []
    def spy_open(name, *args, **kwargs):
        fd = real_open(name, *args, **kwargs)
        if name == home or name == '.ssh' or str(name).startswith('.rc6-transition-'):
            descriptors.append(fd)
        if str(name).startswith('.rc6-transition-'):
            tempfd.append(fd)
        return fd
    failed = False
    def fault_close(fd):
        nonlocal failed
        real_close(fd)
        if tempfd and fd == tempfd[0] and not failed:
            failed = True
            raise OSError('synthetic sensitive close path')
    monkeypatch.setattr(os, 'open', spy_open)
    monkeypatch.setattr(os, 'close', fault_close)
    p = plan('ENROLL')
    try:
        with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
            transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
        assert failed and path.read_bytes() == staged  # post-rename HOLD, no rollback
        for fd in set(descriptors):
            with pytest.raises(OSError):
                os.fstat(fd)
        locker = real_open(dot, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(locker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            real_close(locker)
    finally:
        # RED implementation may leak raw fds. Clean test fixtures only.
        for fd in set(descriptors):
            try:
                real_close(fd)
            except OSError:
                pass


def test_hardening_cleanup_nm_substitution_does_not_unlink_foreign_inode(tmp_path, monkeypatch):
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    replace = os.replace
    substituted = []
    def swap_then_fail(src, dst, *, src_dir_fd, dst_dir_fd):
        replace(src, 'synthetic-displaced-staging', src_dir_fd=src_dir_fd, dst_dir_fd=src_dir_fd)
        fd = os.open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=src_dir_fd)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(b'foreign synthetic file')
        substituted.append(src)
        raise OSError('synthetic sensitive replacement path')
    monkeypatch.setattr(os, 'replace', swap_then_fail)
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert path.read_bytes() == initial
    assert len(substituted) == 1 and (dot / substituted[0]).read_bytes() == b'foreign synthetic file'


def test_hardening_cleanup_unlink_error_sanitized(tmp_path, monkeypatch):
    import fcntl
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    def fail(*args, **kwargs):
        raise OSError('synthetic sensitive cleanup path')
    monkeypatch.setattr(os, 'replace', fail)
    original_unlink = os.unlink
    with monkeypatch.context() as local:
        local.setattr(os, 'unlink', fail)
        p = plan('ENROLL')
        with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
            transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert os.unlink is original_unlink
    assert path.read_bytes() == initial
    locker = os.open(dot, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(locker, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(locker)


@pytest.mark.parametrize('post_rename', [False, True])
def test_hardening_home_path_drift_pre_and_post_rename(tmp_path, monkeypatch, post_rename):
    import stat
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    displaced = tmp_path / 'displaced-home'
    sync = os.fsync
    done = False
    def move_home(fd):
        nonlocal done
        sync(fd)
        is_directory = stat.S_ISDIR(os.fstat(fd).st_mode)
        if not done and is_directory == post_rename:
            done = True
            home.rename(displaced)
            home.mkdir(mode=0o700)
            (home / '.ssh').mkdir(mode=0o700)
            replacement = home / '.ssh' / 'authorized_keys'
            replacement.write_bytes(initial)
            replacement.chmod(0o600)
    monkeypatch.setattr(os, 'fsync', move_home)
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert done and path.read_bytes() == initial
    assert (displaced / '.ssh' / 'authorized_keys').read_bytes() == (staged if post_rename else initial)


def test_hardening_deep_malformed_plan_sanitized_before_digest(monkeypatch):
    p = plan('ENROLL')
    nested = []
    for _ in range(1500):
        nested = [nested]
    p['legacy_record'] = nested
    monkeypatch.setattr(transition, 'canonical_digest', lambda *_: pytest.fail('invalid shape reached canonicalizer'))
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.propose_bytes(p, 'a' * 64, initial, new)


@pytest.mark.parametrize('stage', [False, True])
def test_hardening_extended_attributes_or_unobservable_metadata_hold(tmp_path, monkeypatch, stage):
    import stat
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    original = path.stat().st_ino
    real_listxattr = os.listxattr
    calls = []
    def attribute_names(fd):
        if not isinstance(fd, int):
            return real_listxattr(fd)
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and ((info.st_ino != original) == stage):
            calls.append(fd)
            return ['user.synthetic-untrusted']
        return []
    monkeypatch.setattr(os, 'listxattr', attribute_names)
    # The primitive must not inspect or copy opaque attribute values.
    monkeypatch.setattr(os, 'getxattr', lambda *a, **k: pytest.fail('attribute value was read'))
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert calls and path.read_bytes() == initial
    assert sorted(x.name for x in dot.iterdir()) == ['authorized_keys']


@pytest.mark.parametrize("error_type", [OSError, NotImplementedError])
def test_hardening_xattr_listing_error_fail_closed(tmp_path, monkeypatch, error_type):
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    def unobservable(*args, **kwargs):
        raise error_type('synthetic confidential unsupported attribute observation')
    monkeypatch.setattr(os, 'listxattr', unobservable)
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert path.read_bytes() == initial



def test_hardening_real_synthetic_file_xattr_is_not_removed(tmp_path, monkeypatch):
    import errno
    home, dot, path = hardening_fixture(tmp_path, monkeypatch)
    actual = False
    try:
        os.setxattr(path, 'user.rc6.synthetic', b'untrusted fixture only')
    except OSError as error:
        if error.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM):
            raise
        # This filesystem cannot create a witness xattr. Verify the strict
        # unsupported-observation behavior, not a claim of actual metadata.
        def unobservable(*args, **kwargs):
            raise OSError('synthetic filesystem unsupported')
        monkeypatch.setattr(os, 'listxattr', unobservable)
    else:
        actual = True
        assert 'user.rc6.synthetic' in os.listxattr(path)
    p = plan('ENROLL')
    with pytest.raises(transition.KeyTransitionHold, match='^LOCAL_KEY_TRANSITION_UNVERIFIED$'):
        transition.apply_local_file(p, canonical_digest(p), home, os.getuid(), new)
    assert path.read_bytes() == initial
    assert sorted(x.name for x in dot.iterdir()) == ['authorized_keys']
    if actual:
        assert 'user.rc6.synthetic' in os.listxattr(path)
        assert os.getxattr(path, 'user.rc6.synthetic') == b'untrusted fixture only'

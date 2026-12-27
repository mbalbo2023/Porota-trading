"""Real-file capture/release lock contract; no provider, daemon or host access.

The exact empty owned regular 0644 / private-parent 0700 legacy profile was
observed by READ_ONLY census #115, run 48170802793, artifact 16221269567,
2026-12-08T21:56:44.770259Z (18:56:44.770259 America/Argentina/Buenos_Aires).
ZIP SHA256: ce157111ac9a458844bf49f105e2ba58c634dd4233d57d3907f1be9af18b0239.
Tests recreate that profile with their own temporary account/location/inode;
no production path, inode or permission is used as a test prerequisite.
"""
import fcntl
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from scripts import porota_rootless_host as host
from scripts import rc6_source_cycle_dispatch as dispatch


@pytest.fixture
def private_lock(tmp_path, monkeypatch):
    state = tmp_path / ".local/state/porota-rc6"
    state.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(dispatch.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    return state / "iol-source-cycle.lock"


def create_lock(path, mode=0o644, content=b""):
    path.write_bytes(content)
    path.chmod(mode)
    return path.stat()


def test_real_capture_producer_then_strict_release_consumer_retains_inode(tmp_path):
    path = tmp_path / "source.lock"
    with dispatch.source_cycle_lock(path):
        original = path.stat()
        assert stat.S_IMODE(original.st_mode) == 0o600
        with pytest.raises(host.Hold, match="^OWNER_BUSY$"):
            with host.user_lock(path):
                pytest.fail("strict consumer entered while capture held the lock")
    with host.user_lock(path):
        assert path.stat().st_ino == original.st_ino
    with dispatch.source_cycle_lock(path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert path.stat().st_ino == original.st_ino


def test_exact_private_legacy_mode_is_migrated_under_the_existing_flock(private_lock, monkeypatch):
    original = create_lock(private_lock)
    real_fchmod = os.fchmod
    calls = []

    def chmod_while_locked(fd, mode):
        with private_lock.open("r+b") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        calls.append((os.fstat(fd).st_ino, mode))
        real_fchmod(fd, mode)

    monkeypatch.setattr(dispatch.os, "fchmod", chmod_while_locked)
    with dispatch.source_cycle_lock(private_lock):
        assert private_lock.stat().st_ino == original.st_ino
        assert stat.S_IMODE(private_lock.stat().st_mode) == 0o600
    with dispatch.source_cycle_lock(private_lock):
        pass
    with host.user_lock(private_lock):
        pass
    assert calls == [(original.st_ino, 0o600)]


def test_generic_strict_lock_does_not_adopt_legacy_mode(private_lock, tmp_path):
    create_lock(private_lock)
    with pytest.raises(host.Hold, match="^LOCK_UNSAFE$"):
        with host.user_lock(private_lock):
            pytest.fail("generic consumer must stay strict")
    arbitrary = tmp_path / "another.lock"
    create_lock(arbitrary)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(arbitrary):
            pytest.fail("legacy migration escaped the fixed private path")
    assert stat.S_IMODE(arbitrary.stat().st_mode) == 0o644


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o664, 0o666, 0o620, 0o400, 0o1644, 0o4644, 0o2644])
def test_unknown_or_writable_modes_are_rejected_without_normalization(private_lock, mode):
    create_lock(private_lock, mode)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("unrecognized custody profile entered")
    assert stat.S_IMODE(private_lock.stat().st_mode) == mode


@pytest.mark.parametrize("mode", [0o644, 0o600])
def test_busy_capture_never_changes_or_replaces_the_lock(private_lock, mode, monkeypatch):
    original = create_lock(private_lock, mode)
    monkeypatch.setattr(dispatch.os, "fchmod", lambda *_: pytest.fail("busy lock was changed"))
    with private_lock.open("r+b") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_BUSY$"):
            with dispatch.source_cycle_lock(private_lock):
                pytest.fail("parallel capture entered")
        assert private_lock.stat().st_ino == original.st_ino
        assert stat.S_IMODE(private_lock.stat().st_mode) == mode


def test_release_waits_for_capture_to_finish_and_reuses_its_inode(private_lock, monkeypatch):
    original = create_lock(private_lock, 0o600)
    with private_lock.open("r+b") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        monkeypatch.setattr(dispatch.time, "sleep", lambda _: fcntl.flock(holder, fcntl.LOCK_UN))
        with dispatch.source_cycle_lock(private_lock, wait_seconds=1):
            assert private_lock.stat().st_ino == original.st_ino
            with pytest.raises(BlockingIOError):
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_nonempty_file_and_hardlink_are_not_migrated(private_lock, tmp_path):
    create_lock(private_lock, content=b"not a lock")
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("file contents were ignored")
    assert private_lock.read_bytes() == b"not a lock"
    private_lock.write_bytes(b"")
    os.link(private_lock, tmp_path / "alias.lock")
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("hardlinked lock entered")
    assert stat.S_IMODE(private_lock.stat().st_mode) == 0o644


def test_foreign_owner_is_rejected_before_fchmod(private_lock, monkeypatch):
    create_lock(private_lock)
    real_fstat = os.fstat

    def foreign(fd):
        values = list(real_fstat(fd))
        values[4] = os.getuid() + 1
        return os.stat_result(values)

    monkeypatch.setattr(dispatch.os, "fstat", foreign)
    monkeypatch.setattr(dispatch.os, "fchmod", lambda *_: pytest.fail("foreign inode was changed"))
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("foreign owner entered")


@pytest.mark.parametrize("mode", [0o750, 0o755, 0o770, 0o1700])
def test_legacy_parent_must_remain_exactly_private(private_lock, mode):
    create_lock(private_lock)
    private_lock.parent.chmod(mode)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("nonprivate state directory entered")
    assert stat.S_IMODE(private_lock.stat().st_mode) == 0o644


def test_symlink_and_fifo_are_rejected_without_following_or_blocking(private_lock, tmp_path):
    target = tmp_path / "target"
    create_lock(target, 0o600)
    private_lock.symlink_to(target)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("symlink entered")
    private_lock.unlink()
    os.mkfifo(private_lock, 0o600)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("FIFO entered")


@pytest.mark.parametrize("race", ["replace", "symlink", "hardlink", "parent_mode", "parent_symlink"])
def test_post_flock_custody_races_fail_before_chmod(private_lock, tmp_path, monkeypatch, race):
    create_lock(private_lock)
    real_flock = fcntl.flock

    def change_after_acquisition(fd, flags):
        real_flock(fd, flags)
        if race in {"replace", "symlink"}:
            previous = private_lock.with_suffix(".old")
            private_lock.rename(previous)
            if race == "replace":
                create_lock(private_lock)
            else:
                private_lock.symlink_to(previous)
        elif race == "hardlink":
            os.link(private_lock, tmp_path / "alias")
        elif race == "parent_mode":
            private_lock.parent.chmod(0o770)
        else:
            previous = private_lock.parent.with_name("old-state")
            private_lock.parent.rename(previous)
            private_lock.parent.symlink_to(previous)

    monkeypatch.setattr(dispatch.fcntl, "flock", change_after_acquisition)
    monkeypatch.setattr(dispatch.os, "fchmod", lambda *_: pytest.fail("raced inode was changed"))
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("changed named inode entered")


@pytest.mark.parametrize("failure", ["error", "noop", "replace"])
def test_migration_failure_or_named_swap_cannot_enter_body(private_lock, monkeypatch, failure):
    create_lock(private_lock)
    real_fchmod = os.fchmod

    def chmod(fd, mode):
        if failure == "error":
            raise PermissionError("fixture")
        if failure == "replace":
            real_fchmod(fd, mode)
            private_lock.rename(private_lock.with_suffix(".old"))
            create_lock(private_lock)

    monkeypatch.setattr(dispatch.os, "fchmod", chmod)
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_UNSAFE$"):
        with dispatch.source_cycle_lock(private_lock):
            pytest.fail("failed migration entered")
    assert stat.S_IMODE(private_lock.stat().st_mode) == 0o644


def test_body_io_error_is_not_reclassified_as_custody_failure(private_lock):
    with pytest.raises(OSError, match="^producer body failed$"):
        with dispatch.source_cycle_lock(private_lock):
            raise OSError("producer body failed")
    with host.user_lock(private_lock):
        pass


@pytest.mark.parametrize("path", [Path("relative.lock"), Path("/tmp/../another.lock")])
def test_relative_or_traversing_paths_are_rejected(path):
    with pytest.raises(dispatch.SourceCycleBlocked, match="^SOURCE_CYCLE_LOCK_PATH_UNSAFE$"):
        with dispatch.source_cycle_lock(path):
            pytest.fail("ambiguous path entered")

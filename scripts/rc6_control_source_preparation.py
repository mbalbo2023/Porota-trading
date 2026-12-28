"""Prepare a detached, credential-free control checkout from pinned Git bytes.

The caller must already have acquired and authenticated the full source
bundle and independent commit/tree/hash pins. This source-only helper does
not retrieve remote data, execute candidate tests, authenticate the caller's
pins, certify physical custody, or grant release authority. Use a private
disposable scratch filesystem; no claim of resource isolation is made.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import stat
import subprocess
import tempfile
import time

MAX_BUNDLE = 512 * 1024 * 1024
MAX_CHECKOUT = 512 * 1024 * 1024
MAX_TREE_OUTPUT = 8 * 1024 * 1024
MAX_FILES = 20_000
CHUNK = 1024 * 1024
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/nonexistent",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "",
    "LC_ALL": "C.UTF-8",
}


class SourcePreparationHold(ValueError):
    """Stable error code without caller paths, config or Git output."""


def require(condition, reason):
    if not condition:
        raise SourcePreparationHold(reason)


def _pin(value, pattern):
    return (type(value) is str and pattern.fullmatch(value) is not None
            and any(char != "0" for char in value))


def _bounded_process(command, *, env, maximum, timeout, failure):
    """Consume both pipes with one live byte/deadline budget, no raw diagnostics."""
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, start_new_session=True) as proc:
        succeeded = False
        try:
            stdout = bytearray()
            seen = 0
            with selectors.DefaultSelector() as active:
                active.register(proc.stdout, selectors.EVENT_READ, True)
                active.register(proc.stderr, selectors.EVENT_READ, False)
                while active.get_map():
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, failure)
                    events = active.select(remaining)
                    require(bool(events), failure)
                    for key, _ in events:
                        block = os.read(key.fd, min(CHUNK, maximum - seen + 1))
                        if not block:
                            active.unregister(key.fileobj)
                            continue
                        seen += len(block)
                        require(seen <= maximum, failure)
                        if key.data:
                            stdout.extend(block)
            remaining = deadline - time.monotonic()
            require(remaining > 0, failure)
            require(proc.wait(timeout=remaining) == 0, failure)
            succeeded = True
            return bytes(stdout)
        except subprocess.TimeoutExpired:
            raise SourcePreparationHold(failure) from None
        finally:
            if not succeeded:
                # Our trusted Git subprocess and ordinary children share a
                # new session. Kill its entire group rather than merely the
                # immediate process on overflow or timeout. This does not
                # claim namespace isolation against a malicious setsid child.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()


def _git(root, *args, failure="CONTROL_SOURCE_GIT_UNVERIFIED", timeout=30):
    return _bounded_process(
        ["/usr/bin/git", "--no-optional-locks", "-c", "core.hooksPath=/dev/null",
         "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
         "-c", "core.autocrlf=false", "-c", "core.attributesFile=/dev/null",
         "-C", str(root), *args],
        env=GIT_ENV, maximum=MAX_TREE_OUTPUT, timeout=timeout, failure=failure)


def _same_stat(a, b):
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns, a.st_ctime_ns) == (
        b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns, b.st_ctime_ns)


def _copy_bundle(source, private_copy, pin):
    # O_NONBLOCK prevents an unexpected FIFO from blocking before fstat.
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as incoming:
        before = os.fstat(incoming.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_BUNDLE,
                "CONTROL_SOURCE_BUNDLE_UNVERIFIED")
        digest = hashlib.sha256()
        size = 0
        copy_fd = os.open(private_copy, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                          0o600)
        with os.fdopen(copy_fd, "wb") as outgoing:
            while block := incoming.read(CHUNK):
                size += len(block)
                require(size <= MAX_BUNDLE, "CONTROL_SOURCE_BUNDLE_TOO_LARGE")
                digest.update(block)
                outgoing.write(block)
        require(size == before.st_size and _same_stat(before, os.fstat(incoming.fileno()))
                and digest.hexdigest() == pin, "CONTROL_SOURCE_BUNDLE_PIN_MISMATCH")


def _tree_files(root, sha):
    raw = _git(root, "ls-tree", "-r", "-l", "-z", "--full-tree", sha)
    records = raw.split(b"\0")
    require(records[-1] == b"" and 1 < len(records) <= MAX_FILES + 1,
            "CONTROL_SOURCE_TREE_UNVERIFIED")
    entries = {}
    expanded = 0
    for record in records[:-1]:
        attributes, filename = record.split(b"\t", 1)
        mode, objtype, blob, size = attributes.decode("ascii").split()
        name = filename.decode("utf-8", "strict")
        parts = name.split("/")
        require(mode in {"100644", "100755"} and objtype == "blob" and _pin(blob, COMMIT)
                and all(part and part not in {".", ".."} and part.casefold() != ".git"
                        for part in parts)
                and name not in entries, "CONTROL_SOURCE_TREE_UNSUPPORTED")
        # Count every tracked path (including repeated blobs) before Git
        # materializes compressed content. Reject unsupported/missing sizes.
        require(size.isascii() and size.isdecimal(), "CONTROL_SOURCE_TREE_SIZE_UNVERIFIED")
        expanded += int(size)
        require(expanded <= MAX_CHECKOUT, "CONTROL_SOURCE_CHECKOUT_TOO_LARGE")
        entries[name] = (mode, blob)
    return entries


def _verify_worktree_bytes(root, entries):
    size = 0
    for name, (mode, blob) in entries.items():
        # Resolve each step against an opened directory; checking names
        # before opening an absolute path would leave a symlink race.
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parts = name.split("/")
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        except OSError:
            raise SourcePreparationHold("CONTROL_SOURCE_WORKTREE_UNVERIFIED") from None
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            size += before.st_size
            require(stat.S_ISREG(before.st_mode) and size <= MAX_CHECKOUT
                    and bool(before.st_mode & stat.S_IXUSR) == (mode == "100755"),
                    "CONTROL_SOURCE_WORKTREE_UNVERIFIED")
            digest = hashlib.sha1(b"blob " + str(before.st_size).encode("ascii") + b"\0")
            count = 0
            while block := stream.read(CHUNK):
                count += len(block)
                require(count <= before.st_size, "CONTROL_SOURCE_WORKTREE_CHANGED")
                digest.update(block)
            require(count == before.st_size and _same_stat(before, os.fstat(stream.fileno()))
                    and digest.hexdigest() == blob, "CONTROL_SOURCE_WORKTREE_BLOB_MISMATCH")


def _require_local_config(root):
    config = _git(root, "config", "--local", "--no-includes", "--name-only", "--list")
    allowed = {"core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates"}
    names = config.decode("ascii").splitlines()
    require(set(names) == allowed and len(names) == len(allowed),
            "CONTROL_SOURCE_CHECKOUT_CONFIG_UNVERIFIED")


def prepare_sterile_checkout(*, bundle, bundle_sha256, source_sha, source_tree_sha,
                             private_parent):
    """Return local checkout path and non-authorizing exact-byte receipt.

    A new private child contains one fresh repository only; the temporary
    bundle copy is removed. Neither Git refs nor origin are imported. An
    incremental bundle requiring preexisting objects is rejected in the fresh
    repo, not resolved via an alternate store or network. No candidate code
    may execute in the caller's trust domain.
    """
    work = None
    try:
        require(_pin(bundle_sha256, DIGEST) and _pin(source_sha, COMMIT)
                and _pin(source_tree_sha, COMMIT), "CONTROL_SOURCE_PINS_REQUIRED")
        parent = Path(private_parent).absolute()
        info = parent.stat()
        require(parent.resolve(strict=True) == parent and stat.S_ISDIR(info.st_mode)
                and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                "CONTROL_SOURCE_PRIVATE_SCRATCH_REQUIRED")
        work = Path(tempfile.mkdtemp(prefix="rc6-sterile-source-", dir=parent))
        private_copy = work / "input.bundle"
        _copy_bundle(bundle, private_copy, bundle_sha256)
        root = work / "checkout"
        root.mkdir(mode=0o700)
        # Empty template, no external config, remote or candidate-supplied hook.
        _git(root, "init", "--quiet", "--object-format=sha1", "--template=")
        _require_local_config(root)
        _git(root, "bundle", "verify", str(private_copy),
             failure="CONTROL_SOURCE_FULL_BUNDLE_REQUIRED", timeout=120)
        _git(root, "bundle", "unbundle", str(private_copy),
             failure="CONTROL_SOURCE_BUNDLE_IMPORT_FAILED", timeout=120)
        require(_git(root, "cat-file", "-t", source_sha).strip() == b"commit"
                and _git(root, "rev-parse", source_sha + "^{tree}").strip()
                    == source_tree_sha.encode("ascii"),
                "CONTROL_SOURCE_COMMIT_TREE_MISMATCH")
        entries = _tree_files(root, source_sha)
        _git(root, "checkout", "--quiet", "--detach", "--no-recurse-submodules",
             source_sha, "--", timeout=120)
        require((root / ".git").is_dir() and not (root / ".git").is_symlink()
                and (root / ".git/HEAD").read_bytes().strip() == source_sha.encode("ascii")
                and _git(root, "rev-parse", "HEAD^{tree}").strip() == source_tree_sha.encode("ascii")
                and _git(root, "for-each-ref") == b""
                and _git(root, "remote") == b""
                and not (root / ".git/objects/info/alternates").exists()
                and _git(root, "status", "--porcelain", "--untracked-files=all",
                         "--ignored=matching") == b"", "CONTROL_SOURCE_CHECKOUT_UNVERIFIED")
        _require_local_config(root)
        _verify_worktree_bytes(root, entries)
        private_copy.unlink()
        return {"status": "LOCAL_STERILE_SOURCE_CHECKOUT_MATCH_ONLY", "local_source_root": str(root),
                "bundle_sha256": bundle_sha256, "source_sha": source_sha,
                "source_tree_sha": source_tree_sha, "tracked_regular_files": len(entries),
                "trusted_provenance": "NO_VERIFICADO", "physical_custody_certified": False,
                "artifact_admission": False, "release_authority": False,
                "runtime_authority": False, "automatic_go": False}
    except SourcePreparationHold:
        if work is not None:
            shutil.rmtree(work)
        raise
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        if work is not None:
            shutil.rmtree(work)
        raise SourcePreparationHold("CONTROL_SOURCE_PREPARATION_UNVERIFIED") from None

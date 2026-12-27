"""Publish Porota market JSON atomically with one staging slot per output."""

from contextlib import suppress
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat


def publish_market_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    staging = ".rc6-publication-" + sha256(os.fsencode(path.name)).hexdigest() + ".tmp"
    try:
        # The directory inode is shared by the host publisher and the observer's
        # bind mount. Closing the fd releases the lock even after SIGKILL.
        fcntl.flock(directory, fcntl.LOCK_EX)
        with suppress(FileNotFoundError):
            stale = os.stat(staging, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(stale.st_mode) or stale.st_nlink != 1:
                raise OSError("Unsafe Porota market publication staging file")
            os.unlink(staging, dir_fd=directory)

        fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
                os.fsync(stream.fileno())
            os.replace(staging, path.name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(staging, dir_fd=directory)
    finally:
        os.close(directory)

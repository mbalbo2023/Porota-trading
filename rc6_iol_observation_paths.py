"""Canonical market observation namespace and fail-closed migration barrier.

Historical names below are rejection-only identities. Nothing in the runtime
can read, renew, publish or alias an old observation. Physical custody of old
bytes requires an exclusive drained deploy-owner transition.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
from collections.abc import Mapping

HOST_ROOT = Path("/opt/porota-trading/data/market")
CONTAINER_ROOT = Path("/app/data/market")
ROOT_ENV = "POROTA_IOL_OBSERVATION_ROOT"
CACHE_ENV = "POROTA_IOL_OBSERVATION_CACHE_PATH"
LEGACY_ENV = frozenset({
    "POROTA_IOL_SHADOW_ROOT", "POROTA_IOL_SHADOW_CACHE_PATH",
    "POROTA_IOL_SHADOW_MODE", "POROTA_IOL_SHADOW_SCOPE", "POROTA_IOL_SHADOW_UNIVERSE",
})
FILES = ("iol_observation_latest.json", "iol_observation_rotation.json",
         "iol_observation_checkpoint.json", "iol_observation_metadata.json")
LEGACY_FILES = ("iol_shadow_latest.json", "iol_shadow_rotation.json",
                "iol_shadow_checkpoint.json", "iol_shadow_metadata.json")


def checked_environment(environ: Mapping[str, str] | None = None):
    environ = os.environ if environ is None else environ
    if LEGACY_ENV.intersection(environ):
        raise ValueError("IOL_OBSERVATION_RETIRED_CONFIGURATION")
    return environ


def _checked_path(value, *, directory: bool):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("IOL_OBSERVATION_PATH_INVALID")
    # Reject alternate symlink paths (including dangling links).
    for component in (*reversed(path.parents), path):
        try:
            properties = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(properties.st_mode):
            raise ValueError("IOL_OBSERVATION_PATH_SYMLINK")
        if component != path or directory:
            if not stat.S_ISDIR(properties.st_mode):
                raise ValueError("IOL_OBSERVATION_PATH_NOT_DIRECTORY")
        elif not stat.S_ISREG(properties.st_mode) or properties.st_nlink != 1:
            raise ValueError("IOL_OBSERVATION_PATH_NOT_SINGLE_FILE")
    return path


def observation_root(default=HOST_ROOT, *, environ=None):
    config = checked_environment(environ)
    return _checked_path(config.get(ROOT_ENV, "") or default, directory=True)


def observation_file(root, name):
    if name not in FILES:
        raise ValueError("IOL_OBSERVATION_UNKNOWN_FILE")
    base = _checked_path(root, directory=True)
    return _checked_path(base / name, directory=False)


def configured_cache(*, environ=None):
    config = checked_environment(environ)
    value = config.get(CACHE_ENV, "").strip()
    if not value:
        return None
    result = _checked_path(value, directory=False)
    if result.name in LEGACY_FILES:
        raise ValueError("IOL_OBSERVATION_RETIRED_PATH")
    return result


def cache_path(root=None, *, default=CONTAINER_ROOT, environ=None):
    # Explicit root always binds a root-relative snapshot. A default reader
    # may set a cache override for display/audit only.
    config = checked_environment(environ)
    if root is not None:
        return observation_file(root, FILES[0])
    override = configured_cache(environ=config)
    return override if override is not None else observation_file(
        observation_root(default, environ=config), FILES[0])


def writer_root(root=None, *, environ=None):
    config = checked_environment(environ)
    base = (_checked_path(root, directory=True) if root is not None
            else observation_root(CONTAINER_ROOT, environ=config))
    override = configured_cache(environ=config)
    if override is not None and override != observation_file(base, FILES[0]):
        raise ValueError("IOL_OBSERVATION_WRITER_CACHE_CONFLICT")
    # Presence (including dangling links) blocks the new writer. Never read
    # or delete historical files on an operational tick.
    for name in LEGACY_FILES:
        try:
            (base / name).lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError("IOL_OBSERVATION_CUSTODY_REQUIRED")
    for name in FILES:
        observation_file(base, name)
    return base

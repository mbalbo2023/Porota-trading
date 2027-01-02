#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path


DISK_POLICY_PATH = "ops/policy/rc6-disk-housekeeping-v1.json"


def _policy_document(raw) -> dict:
    data = json.loads(raw)
    if type(data) is not dict or int(data.get("schema_version", 0)) != 1:
        raise ValueError("unsupported disk policy schema")
    return data


def load_policy(path: str | Path) -> dict:
    return _policy_document(Path(path).read_bytes())


def _nonnegative_int(value, label: str) -> int:
    # Artifact sizes and storage measurements are integer byte counts.
    # Never truncate a float or convert a boolean into apparent capacity.
    if type(value) is not int or value < 0:
        raise ValueError("INVALID_DISK_NUMERIC:" + label)
    return value


def _percentage(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("INVALID_DISK_NUMERIC:" + label)
    if not 0 <= value <= 100 or not math.isfinite(value):
        raise ValueError("INVALID_DISK_NUMERIC:" + label)
    return float(value)


def inode_minimum(policy: dict) -> float:
    return _percentage(policy["disk"]["min_inode_free_percent"], "min_inode_free_percent")


def verified_inode_minimum(raw_policy: bytes, raw_manifest: bytes) -> float:
    """Bind a staged policy to the immutable, already verified release manifest."""
    manifest = json.loads(raw_manifest)
    if type(manifest) is not dict or type(manifest.get("files")) is not list:
        raise ValueError("DISK_POLICY_RELEASE_MISMATCH")
    rows = [row for row in manifest["files"]
            if type(row) is dict and row.get("path") == DISK_POLICY_PATH]
    if (len(rows) != 1 or type(rows[0]["bytes"]) is not int
            or rows[0]["bytes"] != len(raw_policy)
            or rows[0]["sha256"] != hashlib.sha256(raw_policy).hexdigest()):
        raise ValueError("DISK_POLICY_RELEASE_MISMATCH")
    return inode_minimum(_policy_document(raw_policy))


def inode_reserve_satisfied(probe, minimum):
    """Validate capacity available to this (non-root) deploy identity.

    This pure function also runs verbatim in the remote pre-transfer probe,
    before the reviewed source bundle exists on the host.
    """
    total = getattr(probe, "f_files", None)
    available = getattr(probe, "f_favail", None)
    free = getattr(probe, "f_ffree", None)
    if (type(total) is not int or total <= 0 or type(available) is not int
            or type(free) is not int or not 0 <= available <= free <= total
            or type(minimum) not in (int, float)
            or not 0 <= minimum <= 100):
        return False
    # Avoid rounded percentages at the exact reserve boundary.
    numerator, denominator = minimum.as_integer_ratio()
    return available * 100 * denominator >= total * numerator


def required_pretransfer_free(
    image_tar_bytes: int,
    image_unpacked_bytes: int,
    bundle_bytes: int,
    policy: dict,
) -> int:
    deploy = policy["deploy"]["pretransfer_formula"]
    disk = policy["disk"]
    calculated = (
        _nonnegative_int(image_tar_bytes, "image_tar_bytes")
        * _nonnegative_int(deploy["image_tar_multiplier"], "image_tar_multiplier")
        + _nonnegative_int(image_unpacked_bytes, "image_unpacked_bytes")
        * _nonnegative_int(deploy["image_unpacked_multiplier"], "image_unpacked_multiplier")
        + _nonnegative_int(bundle_bytes, "bundle_bytes")
        * _nonnegative_int(deploy["bundle_multiplier"], "bundle_multiplier")
        + _nonnegative_int(deploy["fixed_headroom_bytes"], "fixed_headroom_bytes")
    )
    return max(_nonnegative_int(disk["deploy_pretransfer_min_free_bytes"], "deploy_pretransfer_min_free_bytes"), calculated)


def evaluate(
    available_bytes: int,
    inode_free_percent: float,
    required_bytes: int,
    policy: dict,
) -> tuple[bool, dict]:
    min_inode = inode_minimum(policy)
    available_bytes = _nonnegative_int(available_bytes, "available_bytes")
    required_bytes = _nonnegative_int(required_bytes, "required_bytes")
    inode_free_percent = _percentage(inode_free_percent, "inode_free_percent")
    ok_space = available_bytes >= required_bytes
    ok_inode = inode_free_percent >= min_inode
    payload = {
        "available_bytes": int(available_bytes),
        "required_bytes": int(required_bytes),
        "inode_free_percent": float(inode_free_percent),
        "min_inode_free_percent": min_inode,
        "space_ok": ok_space,
        "inode_ok": ok_inode,
        "status": "GREEN" if ok_space and ok_inode else "RED",
    }
    return ok_space and ok_inode, payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", required=True)
    ap.add_argument("--phase", choices=("pretransfer", "postload"), default="pretransfer")
    ap.add_argument("--image-tar-bytes", type=int, required=True)
    ap.add_argument("--image-unpacked-bytes", type=int, required=True)
    ap.add_argument("--bundle-bytes", type=int, required=True)
    ap.add_argument("--available-bytes", type=int)
    ap.add_argument("--inode-free-percent", type=float)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        policy = load_policy(args.policy)
        required = (
            _nonnegative_int(policy["disk"]["post_cleanup_min_free_bytes"], "post_cleanup_min_free_bytes")
            if args.phase == "postload"
            else required_pretransfer_free(
                args.image_tar_bytes, args.image_unpacked_bytes, args.bundle_bytes, policy
            )
        )

        # Both absent is an explicitly calculation-only call. One absent is
        # incomplete measurement and must not use the successful calculator.
        if args.available_bytes is None and args.inode_free_percent is None:
            print(f"RC6_DISK_REQUIRED_PRETRANSFER_FREE={required}")
            return 0
        if args.available_bytes is None or args.inode_free_percent is None:
            raise ValueError("INCOMPLETE_DISK_MEASUREMENT")

        ok, payload = evaluate(
            args.available_bytes,
            args.inode_free_percent,
            required,
            policy,
        )
    except (ValueError, TypeError, KeyError, OSError):
        if args.json:
            print(json.dumps({"status": "RED", "reason": "INVALID_DISK_MEASUREMENT_OR_POLICY"}, sort_keys=True))
        print("RC6_DISK_MEASUREMENT=RED|INVALID_DISK_MEASUREMENT_OR_POLICY")
        return 42
    if args.json:
        print(json.dumps(payload, sort_keys=True))
    prefix = "RC6_DISK_POSTLOAD_RESERVE" if args.phase == "postload" else "RC6_DISK_PRETRANSFER_PREFLIGHT"
    print(
        f"{prefix}="
        f"{payload['status']}|available={payload['available_bytes']}"
        f"|required={payload['required_bytes']}"
        f"|inode_free_percent={payload['inode_free_percent']:.2f}"
        f"|inode_required_percent={payload['min_inode_free_percent']:.2f}"
    )
    return 0 if ok else 42


if __name__ == "__main__":
    raise SystemExit(main())

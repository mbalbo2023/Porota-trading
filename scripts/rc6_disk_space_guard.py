#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def load_policy(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if int(data.get("schema_version", 0)) != 1:
        raise ValueError("unsupported disk policy schema")
    return data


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
    min_inode = _percentage(policy["disk"]["min_inode_free_percent"], "min_inode_free_percent")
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

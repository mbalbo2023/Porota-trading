"""A138 #40592426296/attempt 2: bounded, OFFHOST failed-transition replay.

An exact, hash-pinned historical Git blob preserves the source control plan. The fake systemctl and
private receipts below are synthetic and cannot attest the physical runtime.
The distinct historic stdin-import regression lives in R223's dedicated test.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import porota_apply_host_control_plane_v2 as systemd
from scripts import rc6_runtime_oci_custody as custody


REPO = Path(__file__).resolve().parents[1]
A138 = "dd22a1b0761cc4f231813edb6b502d1dd21bb8de"
HISTORICAL_POLICY_SHA256 = "dbfbe7d7036075bef0cc39eb546093ce1a879b454994c87543726835cf80066e"


def _historic(path: str, digest: str) -> bytes:
    # A shallow/pruned checkout cannot be required to retain a historical ref.
    # Bytes fetched from the exact GitHub commit are kept as QA-only custody.
    assert path == "ops/policy/host-control-plane-reconciliation-v2.json"
    fixture = REPO / "tests/fixtures/archive/rc6_a138_host_control_plane_reconciliation_v2.json"
    raw = fixture.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == (
        "46acf8af9d367bd6470941fb6808ee27f975e2e1"
    )
    return raw


def test_a138_exact_44_policy_units_two_retire_are_not_44_installs(tmp_path, monkeypatch):
    """Authentic Actions log: 44 managed units, two additional legacy retirees."""
    old = json.loads(_historic(
        "ops/policy/host-control-plane-reconciliation-v2.json",
        HISTORICAL_POLICY_SHA256,
    ))
    current = json.loads((REPO / "ops/policy/host-control-plane-reconciliation-v2.json")
                         .read_text(encoding="utf-8"))
    old_plan, now_plan = systemd.build_plan(old), systemd.build_plan(current)
    old_retire, now_retire = (systemd.build_legacy_retire_plan(p)
                              for p in (old, current))
    assert len(old_plan) == len(now_plan) == 44
    assert len(old_retire) == len(now_retire) == 2
    historical_names = {row["unit_name"] for row in old_plan}
    current_names = {row["unit_name"] for row in now_plan}
    # Exact factual observation migration: the original two units are
    # withdrawn, not silently duplicated; all other historic names retained.
    assert historical_names - current_names == {
        "porota-iol-shadow-collector-rc6.timer", "porota-iol-shadow-collector-rc6.service"}
    assert current_names - historical_names == {
        "porota-iol-observation-rc6.timer", "porota-iol-observation-rc6.service"}
    assert old_retire == now_retire
    assert sum(row["install"] for row in old_plan) == 35
    assert all("ppi-watch" not in row["unit_name"].lower() for row in old_plan)

    by_name = {row["unit_name"]: row for row in now_plan}
    commands = []

    def fake_systemctl(*args, **_kwargs):
        assert args[0] == "systemctl"  # no system command is ever executed
        commands.append(args[1:])
        mode, name = args[1], args[-1]
        row = by_name.get(name, {})
        if mode == "is-enabled":
            value = "masked" if row.get("role") == "QUARANTINED_TIMER" else "enabled"
        elif mode == "is-active":
            value = "active" if row.get("preserve_during_deploy") else "inactive"
        else:
            value = ""
        return SimpleNamespace(returncode=0, stdout=value + "\n")

    monkeypatch.setattr(systemd, "_run", fake_systemctl)
    result = systemd.apply(REPO, current, tmp_path / "fake_systemd",
                           keep_active_timers_paused=True)
    assert result["count"] == 44 and result["legacy_retired_count"] == 2
    assert {name: sum(item["action"] == name for item in result["changed"])
            for name in ("INSTALL", "RETIRE", "QUARANTINE", "RETIRE_EXACT_LEGACY")} == {
                "INSTALL": 35, "RETIRE": 4, "QUARANTINE": 5,
                "RETIRE_EXACT_LEGACY": 2,
            }
    assert not any("ppi" in " ".join(cmd).lower() and
                   "watch" in " ".join(cmd).lower() for cmd in commands)
    assert not any(cmd[:2] == ("enable", "--now") for cmd in commands)


def test_a138_two_old_cids_cannot_masquerade_as_three_sealed_births():
    """An A138 two-CID stop receipt is NOT new three-role OCI custody."""
    # A138 named old observer/dashboard. Its critical approval role existed,
    # but the job log did NOT prove a trusted root-owned critical birth CID.
    legacy = {"schema_version": 1, "candidate_sha": A138,
              "candidate_tree": "b" * 40, "image_id": "sha256:" + "a" * 64,
              "artifact_digest": "sha256:" + "c" * 64,
              "generation": "d" * 32, "run_id": "40592426296",
              "run_attempt": "2", "daemon_id": "synthetic-daemon",
              "paper_mode": "PRODUCTION_PAPER", "real_orders_allowed": False,
              "sealed": True, "birth_intent_sha256": "e" * 64,
              "roles": {role: {
                  "cid": str(i + 1) * 64, "image_id": "sha256:" + "a" * 64,
                  "created": "2026-10-27T22:14:00+00:00",
                  "name": custody._birth_name(role, "d" * 32)}
                  for i, role in enumerate(("observer", "dashboard"))}}
    with pytest.raises(custody.CustodyHold, match="THREE_ROLE_SEAL"):
        custody._validate_current(legacy)
    legacy["roles"]["critical"] = dict(legacy["roles"]["observer"])
    legacy["roles"]["critical"]["name"] = custody._birth_name("critical", "d" * 32)
    with pytest.raises(custody.CustodyHold, match="BIRTH_CID"):
        custody._validate_current(legacy)

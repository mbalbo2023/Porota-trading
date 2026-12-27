"""Offline two-phase SSH credential cutover evidence contract. Never mutates.

No key generation, GH/SSH calls, secret values, CLI, or execution authority.
External security owner and independently authenticated observations required.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re

from scripts.rc6_dual_suite_plan import canonical_digest
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REPO = "mbalbo2023/Porota-trading"
PLAN_SCHEMA = "rc6.host-credential-rotation.plan.v1"
RECEIPT_SCHEMA = "rc6.host-credential-rotation.receipt.v1"
# Exact name metadata matches the source workflow authority contract; values
# are never requested. Distinct names prevent historical global fallback.
LEGACY_REPOSITORY_NAMES = frozenset({"DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS",
                                    "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION"})
PRODUCTION_NAMES = frozenset({"RC6_PRODUCTION_HOST", "RC6_PRODUCTION_USER", "RC6_PRODUCTION_SSH_KEY",
                              "RC6_PRODUCTION_KNOWN_HOSTS", "RC6_PRODUCTION_EXPECTED_DO_ID",
                              "RC6_PRODUCTION_EXPECTED_DO_REGION"})
TEMP_TOKEN_NAME = "RC6_SECURITY_ROTATION_TOKEN"
PAT = "TEMP_ENVIRONMENT_WRITE_PAT"
BREAK_GLASS = "BREAK_GLASS"
PHASES = ("SECURITY_PRECHECK", "FRESH_KEY_GENERATED", "PRODUCTION_ENVIRONMENT_STAGED",
          "NEW_KEY_REGISTERED", "NEW_ENVIRONMENT_PROBE", "LEGACY_HOST_KEY_REVOKED",
          "POST_REVOCATION_ENVIRONMENT_PROBE", "LEGACY_REPOSITORY_GLOBALS_REMOVED",
          "TEMPORARY_AUTHORITY_CLOSED", "FINAL_ENVIRONMENT_PROBE")
ACTION_PHASES = frozenset({PHASES[i] for i in (0, 1, 2, 3, 4, 5, 6, 9)})
MAX_RECEIPT = 32 * 1024
HEX40 = re.compile(r"[a-f0-9]{40}\Z")
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
SECRET_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,127}\Z")
UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")


class RotationHold(ValueError):
    """Fixed red code; no arbitrary input values, keys or secret material."""


def require(ok, reason):
    if not ok:
        raise RotationHold("ROTATION_" + reason)


def positive(value):
    return type(value) is int and value > 0


def hex_digest(value, pattern=HEX64):
    return type(value) is str and pattern.fullmatch(value) is not None and set(value) != {"0"}


def exact_keys(row, keys):
    require(type(row) is dict and set(row) == set(keys), "SCHEMA")


def same(row, expected, reason):
    # Canonical comparison distinguishes JSON true from integer 1.
    require(canonical_digest(row) == canonical_digest(expected), reason)


def timestamp(value):
    require(type(value) is str and UTC.fullmatch(value), "TIMESTAMP")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise RotationHold("ROTATION_TIMESTAMP") from None


def names(rows):
    require(type(rows) is list and len(rows) <= 500
            and all(type(value) is str and SECRET_NAME.fullmatch(value) for value in rows)
            and rows == sorted(set(rows)), "SECRET_NAME_METADATA")
    return set(rows)


def inventory(rows):
    require(type(rows) is list and 0 < len(rows) <= 64, "AUTHORIZATION_INVENTORY")
    for row in rows:
        exact_keys(row, {"fingerprint_sha256", "authorization_record_sha256"})
        require(all(hex_digest(value) for value in row.values()), "AUTHORIZATION_INVENTORY")
    fps = [row["fingerprint_sha256"] for row in rows]
    require(fps == sorted(set(fps)) and len({r["authorization_record_sha256"] for r in rows}) == len(rows),
            "AUTHORIZATION_INVENTORY")
    return rows


def expected_anchor_authority(phase, mode):
    if phase == PHASES[0]:
        return "GITHUB_ACTIONS_MAIN_SECURITY_PRECHECK"
    if phase == PHASES[3]:
        return "GITHUB_ACTIONS_MAIN_GUEST_ENROLLMENT"
    if phase == PHASES[5]:
        return "GITHUB_ACTIONS_MAIN_GUEST_REVOCATION"
    if phase in ACTION_PHASES:
        return "GITHUB_ACTIONS_MAIN"
    if phase == PHASES[7]:
        return "AUTHORIZED_REPOSITORY_SECRETS_ADMIN"
    return "AUTHORIZED_SECURITY_ADMIN"


def check_plan(plan):
    exact_keys(plan, {"schema", "repository", "owner_issue", "owner_lease_comment", "main_sha", "main_tree_sha",
                     "workflow_sha256", "migration_id_sha256", "host_identity_sha256", "host_account",
                     "host_account_uid", "authorized_keys_policy_sha256", "legacy_key_fingerprint_sha256",
                     "initial_authorizations", "initial_environment_names", "initial_repository_names",
                     "provisioning_mode", "max_probe_age_seconds"})
    require(plan["schema"] == PLAN_SCHEMA and plan["repository"] == REPO and type(plan["owner_issue"]) is int
            and plan["owner_issue"] == 980 and positive(plan["owner_lease_comment"])
            and all(hex_digest(plan[k], HEX40) for k in ("main_sha", "main_tree_sha"))
            and all(hex_digest(plan[k]) for k in ("workflow_sha256", "migration_id_sha256", "host_identity_sha256",
                                                  "authorized_keys_policy_sha256", "legacy_key_fingerprint_sha256"))
            and plan["host_account"] == "porotaadmin" and type(plan["host_account_uid"]) is int
            and plan["host_account_uid"] == 1000
            and plan["provisioning_mode"] == PAT
            and type(plan["max_probe_age_seconds"]) is int and 1 <= plan["max_probe_age_seconds"] <= 3600,
            "EXTERNAL_PLAN")
    before = inventory(plan["initial_authorizations"])
    require(plan["legacy_key_fingerprint_sha256"] in {row["fingerprint_sha256"] for row in before},
            "LEGACY_FINGERPRINT_NOT_PRESENT")
    env, repo = names(plan["initial_environment_names"]), names(plan["initial_repository_names"])
    require(not env & PRODUCTION_NAMES and not repo & (PRODUCTION_NAMES | {TEMP_TOKEN_NAME})
            and (TEMP_TOKEN_NAME in env) == (plan["provisioning_mode"] == PAT), "SECRET_SCOPE")
    return before, sorted(env | PRODUCTION_NAMES), sorted(repo - LEGACY_REPOSITORY_NAMES)


def check_anchor(anchor, raw, plan, phase):
    exact_keys(anchor, {"receipt_sha256", "observed_at_utc", "authority", "main_sha", "main_tree_sha",
                        "owner_lease_comment", "workflow_sha256", "run_id", "run_attempt", "job_id",
                        "artifact_id", "evidence_id_sha256"})
    require(anchor["receipt_sha256"] == hashlib.sha256(raw).hexdigest()
            and anchor["authority"] == expected_anchor_authority(phase, plan["provisioning_mode"])
            and anchor["main_sha"] == plan["main_sha"] and anchor["main_tree_sha"] == plan["main_tree_sha"]
            and positive(anchor["owner_lease_comment"]) and anchor["owner_lease_comment"] == plan["owner_lease_comment"]
            and hex_digest(anchor["evidence_id_sha256"]), "INDEPENDENT_ANCHOR")
    coords = tuple(anchor[k] for k in ("run_id", "run_attempt", "job_id", "artifact_id"))
    if phase in ACTION_PHASES:
        require(all(positive(v) for v in coords) and anchor["workflow_sha256"] == plan["workflow_sha256"],
                "ACTIONS_IDENTITY")
    else:
        require(all(v is None for v in coords) and anchor["workflow_sha256"] is None, "EXTERNAL_AUTHORITY_IDENTITY")
    return timestamp(anchor["observed_at_utc"]), coords


def verify_rotation_chain(plan, receipts, anchors, *, as_of_utc):
    """Validate only a sanitized prefix/complete chain, NOT authenticating it.

    Caller MUST independently obtain exact reviewed plan and source/owner pins,
    host identity and account/authorization metadata, artifact bytes & Actions
    run/job/attempt IDs and security-admin evidence. No inputs from candidate
    assertions or raw public/private keys, token values, or credentials. A
    structurally matching chain does NOT admit a mutation or release. Failed,
    stale, missing or ambiguous evidence raises RotationHold, never a fallback.
    """
    try:
        before, env_staged, repo_clean = check_plan(plan)
        plan_hash = canonical_digest(plan)
        require(type(receipts) in (list, tuple) and type(anchors) in (list, tuple)
                and len(receipts) == len(anchors) <= len(PHASES), "CHAIN_LENGTH")
        as_of = timestamp(as_of_utc)
        env_before, repo_before = plan["initial_environment_names"], plan["initial_repository_names"]
        env_clean = sorted(set(env_staged) - {TEMP_TOKEN_NAME})
        mode, old_fp = plan["provisioning_mode"], plan["legacy_key_fingerprint_sha256"]
        new_fp = both = after = generation_coords = previous_digest = None
        last_event = last_observation = None
        anchor_ids, action_jobs, artifact_producers = set(), set(), {}
        def host(rows):
            return {"host_identity_sha256": plan["host_identity_sha256"], "host_account": "porotaadmin",
                    "host_account_uid": plan["host_account_uid"],
                    "authorized_keys_policy_sha256": plan["authorized_keys_policy_sha256"], "authorizations": rows}
        def probe(rows, environment):
            return {"host": host(rows), "new_key_fingerprint_sha256": new_fp, "environment": "production",
                    "environment_names": environment, "environment_only": True, "main_only": True,
                    "key_auth_only": True, "no_fallback": True, "read_only": True, "verified_host_identity": True,
                     "runner_ephemeral": True, "accepted_fingerprint_observed": True, "temporary_token_not_used": True}
        for index, (raw, anchor) in enumerate(zip(receipts, anchors)):
            phase = PHASES[index]
            require(type(raw) is bytes and 0 < len(raw) <= MAX_RECEIPT, "RECEIPT_SIZE")
            row = rest.load_unique_json(raw)
            exact_keys(row, {"schema", "sequence", "phase", "plan_sha256", "previous_receipt_sha256",
                             "event_at_utc", "facts"})
            require(row["schema"] == RECEIPT_SCHEMA and positive(row["sequence"]) and row["sequence"] == index+1
                    and row["phase"] == phase and row["plan_sha256"] == plan_hash
                    and row["previous_receipt_sha256"] == previous_digest and type(row["facts"]) is dict,
                    "CHAIN_ORDER")
            event = timestamp(row["event_at_utc"])
            observed, coords = check_anchor(anchor, raw, plan, phase)
            require(event <= observed <= as_of and (last_event is None or last_event < event)
                    and (last_observation is None or last_observation <= observed)
                    and anchor["evidence_id_sha256"] not in anchor_ids, "CHRONOLOGY")
            # Generation/staging share the same ephemeral runner; all other
            # stages require the previous independent evidence before acting.
            if index > 0 and index != 2:
                require(last_observation < event, "PREDECESSOR_NOT_OBSERVED")
            if index in (5,7):  # NO destructive transition before fresh proof.
                require((event-last_event).total_seconds() <= plan["max_probe_age_seconds"],
                        "NEW_PROOF_STALE")
            anchor_ids.add(anchor["evidence_id_sha256"])
            if phase in ACTION_PHASES:
                require(coords[3] not in artifact_producers or artifact_producers[coords[3]] == coords[:3],
                        "ARTIFACT_REUSED_ACROSS_JOBS")
                artifact_producers[coords[3]] = coords[:3]
                if index == 2:
                    require(coords[:3] == generation_coords, "PRIVATE_TRANSFER_ACROSS_RUNNERS")
                else:
                    require(coords[2] not in action_jobs, "INDEPENDENT_PROBE_JOB")
                    action_jobs.add(coords[2])
                    if index == 1:
                        generation_coords = coords[:3]
            facts = row["facts"]
            if index == 0:
                expected = {"host": host(before), "repository_names": repo_before, "environment_names": env_before,
                            "main_protected": True, "production_main_only": True, "owner_exclusive": True,
                            "legacy_routes_quiescent": True, "legacy_routes_frozen": True, "prior_host_sessions_closed": True,
                            "security_cutover_approved": True, "legacy_fingerprint_exclusive_to_account": True}
            elif index == 1:
                new_fp = facts.get("new_key_fingerprint_sha256")
                require(hex_digest(new_fp) and new_fp not in {r["fingerprint_sha256"] for r in before}, "NOT_FRESH_KEY")
                expected = {"new_key_fingerprint_sha256": new_fp, "algorithm": "SSH_ED25519", "runner_ephemeral": True,
                            "freshly_generated": True, "old_private_not_read": True, "private_not_logged_or_artifacted": True}
            elif index == 2:
                expected = {"new_key_fingerprint_sha256": new_fp, "environment": "production",
                            "before_names": env_before, "after_names": env_staged, "encrypted_environment_only": True,
                            "no_repository_write": True, "private_not_disclosed": True, "mode": mode,
                            "temporary_pat_scope_verified": mode == PAT,
                            "secure_break_glass_transfer_verified": mode == BREAK_GLASS}
            elif index == 3:
                both = inventory(facts.get("after", {}).get("authorizations"))
                new_entries = [r for r in both if r["fingerprint_sha256"] == new_fp]
                require(len(new_entries) == 1 and [r for r in both if r["fingerprint_sha256"] != new_fp] == before,
                        "ENROLLMENT_CHANGED_EXISTING_AUTHORIZATION")
                after = [r for r in both if r["fingerprint_sha256"] != old_fp]
                expected = {"before": host(before), "after": host(both), "new_key_fingerprint_sha256": new_fp,
                            "public_key_only": True, "atomic_authorized_keys_update": True,
                            "other_accounts_unchanged": True, "exact_authorized_keys_policy_verified": True}
            elif index == 4:
                expected = probe(both, env_staged)
            elif index == 5:
                expected = {"before": host(both), "after": host(after), "revoked_key_fingerprint_sha256": old_fp,
                            "atomic_authorized_keys_update": True, "other_accounts_unchanged": True,
                            "old_sessions_closed": True, "no_old_credential_invocation": True, "revocation_approved_after_new_probe": True}
            elif index == 6:
                expected = probe(after, env_staged)
            elif index == 7:
                expected = {"before_names": repo_before, "after_names": repo_clean, "environment_names": env_staged,
                            "authority": "AUTHORIZED_REPOSITORY_SECRETS_ADMIN", "metadata_only": True}
            elif index == 8:
                expected = {"before_names": env_staged, "after_names": env_clean, "repository_names": repo_clean,
                            "temporary_pat_revoked": mode == PAT, "break_glass_session_closed": mode == BREAK_GLASS,
                            "bootstrap_sessions_closed": True, "legacy_routes_quiescent": True, "legacy_routes_frozen": True}
            else:
                expected = probe(after, env_clean)
            same(facts, expected, "PHASE_EVIDENCE_MISMATCH")
            previous_digest = hashlib.sha256(raw).hexdigest()
            last_event, last_observation = event, observed
        count = len(receipts)
        return {"status": "ROTATION_SEQUENCE_MATCH_ONLY" if count == len(PHASES) else "ROTATION_PREFIX_MATCH_ONLY",
                "matched_receipts": count, "next_expected_event": PHASES[count] if count < len(PHASES) else None,
                "phase": ("PRE_REVOKE" if count <= 5 else "POST_REVOKE"),
                "credential_custody": "NO_VERIFICADO", "automatic_go": False, "release_authority": False,
                "runtime_authority": False, "mutation_authority": False}
    except RotationHold:
        raise
    except (rest.PostrunEvidenceRed, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise RotationHold("ROTATION_INVALID_EVIDENCE") from None

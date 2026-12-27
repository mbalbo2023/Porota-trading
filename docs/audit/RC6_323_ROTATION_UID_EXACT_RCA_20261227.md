# RC6 #323 — exact fixed-account UID in credential-rotation receipt contract

**Scope:** #980/8131459531. Base `338325dfb64ff21fa225355b517208357507192a` / tree `97294a465ee93b35ca3a498f29cf56311753d0dd`. Local source-only follow-forward under SOURCE_BRIDGE_HOLD; no credentials, settings, Actions dispatch, guest access, deployment, runtime or activation.

## ERROR → RCA

The offline rotation verifier's external plan accepted any positive integer for `host_account_uid`, although the physical identity guard and staged read-only security precheck require exactly `porotaadmin` / UID 1000. Receipt observations were compared against the plan's UID, so an internally consistent but incompatible plan plus all ten re-sealed receipt/anchor pairs for UID 1001 could return `ROTATION_SEQUENCE_MATCH_ONLY`. The structural result did not grant authority, but it contradicted the fixed host account contract; checking only a mismatching individual receipt would miss this gap.

## FIX → guard

Require type `int` (not boolean, float, string or coercion) and value 1000 at the external plan boundary. The existing exact per-phase comparison remains unchanged; it now derives the only admitted UID from the validated plan. Reject a coherent invalid UID even before the first receipt and with a fully re-sealed chain. Do not weaken the independent authority, freshness, chronology or credential-custody checks.

## TEST / evidence

Synthetic digests only; no physical host or secret access. Executed on Python 3.12 with the existing project venv. New regression varies UID consistently in the plan and every host observation, recomputes all receipt digests and independent-anchor fixture metadata, and tests 1001, 0, -1, true, 1000.0, string "1000" and null.

- RED, 27/12/2026 18:58:21 ART / 21:58:21 UTC: 7 selected; 1 failed (UID 1001 unexpectedly accepted), 6 passed, 0 skipped/errors; exit 1. JUnit SHA256 `b78dc58a20c45996e6ca404d32d35ddb979efe85a5d38cb9a9016da60c04537c`.
- GREEN, 27/12/2026 18:58:28 ART / 21:58:28 UTC: complete targeted rotation-contract module, 33 passed, 0 failures/errors/skips, exit 0. JUnit SHA256 `6a20b64944f4494fa6314ad3d71ca03cdc21a2447a834f135f6fb11786dea499`. Existing valid UID 1000 prefix/complete coverage confirms `credential_custody=NO_VERIFICADO` and all automatic GO, mutation, runtime and release authority flags remain false.

The fix is structural verification only. It does not prove any actual UID, host/account identity, live authorizations, sessions, exclusive custody or independent authority. No physical rotation occurred. No workflow or policy repin included; integration owner must reconcile the exact candidate and any affected control-scope pin, and verify hosted CI before advancement. Source bridge remains HOLD.

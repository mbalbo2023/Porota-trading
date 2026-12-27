# RC6 323 — scoped credential custody / SOURCE_BRIDGE_HOLD

State: source-only, no release authorization, no host access.

## RCA
The authenticated browser showed six repository-wide Actions secret names and
no production environment secrets (2026-12-27, 20:47 UTC; values not retrieved).
The earlier remote route inventory (20:16 UTC) showed active historical promote
and rearm routes without environment gates; a source-only workflow edit cannot
revoke credentials available to an older ref. The host itself has not been
authenticated or inspected. The source guard must distinguish name inventory,
remote exclusivity, and actual credential custody.

## Fix and guard
Park all three host-writing jobs behind the existing disabled HOLD job and the
production environment, with exclusive RC6_PRODUCTION_* aliases. No trigger,
mutex, or permission to execute is added. Pin the exact changed workflow bytes
in the existing historical authority manifest. Observation V2 checks legacy
global names, repository aliases that could fall back, missing environment
names, and a temporary rotation-token name; inventory alone cannot establish GO.
Do not copy or print old key values. Secret-name evidence alone cannot prove
that the old key was revoked on the guest, that new identity is correct, that
historical workflows are closed, or that no old runner/connection is alive.

## Required cutover (not executed)
Independent authorized security custody, no active conflicting writer, exact
production guest and host-key identity, new environment-only credential,
proof of new access, revocation of old guest key and repository globals,
verification of remote route exclusion, clean token cleanup, then separate
release admission and exact artifact custody. No release/host command is
authorized by this document. The source bridge remains HOLD.

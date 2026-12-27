# RC6 #323 — native controls follow-up, 2026-12-27

Scope: source-only continuation of local candidate
`2b3d2e437a593be47bd12e0edd9355f91ef7dbdd`, tree
`597d283869046e5a47df3d511fa6fa3ada351455`.
The prior execution on `91f8c38e83` reported 13 failures in its
third application diagnostic cohort; this follow-up owns exactly three of
them. All three reproduced individually on the recovered successor.
No host, runtime, artifact or release authority is claimed.

## Native image ownership — FIX/GUARD

ERROR: `test_final_image_app_ownership_is_set_at_copy_not_recursive_payload_copy`
expected the retired package-local native binary.

RCA: commit `df02a89931169ec4bd9332f3886519354951f4c9` transferred the C
source, compiled payload and runtime codec import to their neutral owners.
The ownership test retained the earlier installation path. The final image
still uses exactly two app copies, both UID/GID 1000, and checks directory
ownership without recursively changing copied payloads.

FIX: reconcile the existing regression with the exact top-level C source
and final extension installation; require the actual neutral import/sizing
check in the final Docker stage. Retain the exact copy count, ownership
and non-recursive controls. No runtime or Dockerfile change.

## Selection projection parity — FIX/GUARD

ERROR: `test_measurement_kernel_matches_frozen_source_measurements`
failed the complete measurement digest.

RCA: the neutral kernel extracts native signal evidence under its current
key from `7c8f57e824a5e7bad0cf60e1fa949dcd2312e0f1`; routing V3
`16ce634d930a37a0c6273b7b95d8e16d757455f6` changed the three equity
families' observation-only status, strategy status and eligibility label.
The regression retained V2 digests despite the authorized metadata migration.

Independent differential: execute the exact extraction source
`3577ffda03895db2d7dd4e39d5c9c9ff11fff8a5` kernel and routing in an offhost
diagnostic namespace. Adapt only the synthetic operator signal key for
historical interpretation. First require all four historical digests already
present in its regression. Then project ONLY the three intended V3 label
fields for ACCIONES, CEDEARS and ETFS. The resulting entire structured output
equals the current kernel for each case (not merely selected counts).
This excludes any change to counts and samples, other family metadata,
missing plans or admission authority.

| Case | Historical digest | V3 expected digest |
|---|---|---|
| baseline | e5a24e1f09c315785ce931ac1e884fffa15fb6ade07132aca191b84d82d31b1e | ee61d959f400acb424eae9a78c4061e76117897e3e484d1563297afaf38a4ea8 |
| native signal | 98dec6e748f7dcac75c7303fb6c722e7f811c0036a280b05db79ecb19e36b986 | 73987b94b7fee5b6dc8b55a4e3d7ecf7f09074ab2c9787276572c7e1e064adf0 |
| missing SCALPING | 85cccd55b58561183592038ff50769e300600f765c1dcd5278d5d0a071282028 | 5fe42a378f5c79e2ba7dce03c0ca0aecb58598fef4f8c890f0475942dc1b9ccc |
| empty plans | 42e1ad3d8ef02d35b57b80399a355ab709af6c9af6e4b43cf0c07433b0900d06 | 714df0f99fecb9d56b445d081d523e52faa194053a24bb1d22c407fcd31e1e3e |

FIX: update the fixture's observation mode and four independently derived
expected digests. Assert the exact V3 observation-only semantics and absence
of family/overall entry authority; preserve the full output hash, callable
identity and nonmutation regressions. No active kernel change or compatibility
fallback.

## Kernel local IPC — BLOQUEADO (environment)

ERROR: `test_actual_unix_peer_birth_tick_and_generation_custody` reproduced
`PermissionError: [Errno 1] Operation not permitted` in
`socket.socket(AF_UNIX, ...)` before bind/start. The executor refuses actual
local kernel sockets, not an observed application protocol failure.

Existing permanent guard `scripts/rc6_ci_source_product.py::probe_sockets`
rejects this environment as `SOURCE_PRODUCT_NATIVE_SOCKET_UNAVAILABLE`;
`test_socket_environment_failure_is_red_not_skip` already verifies it.
Keep actual IPC test mandatory and unchanged. Its deterministic framing,
credential and deny-path tests are supplementary and cannot certify the
kernel path. No hidden skip/xfail, mocked physical success or permissive mode.
A compatible isolated Linux source runner must perform the actual test
before releasing the P0-D gate.

Lesson: a source-owner or schema-label migration must reconcile *all* exact
consumer assertions; proving the authorized differential is not equivalent to
regenerating goldens indiscriminately. Distinguish a runner capability failure
from a source defect, without weakening the blocking native contract.

## Scoped evidence

- Before: 3 tests, 3 failures, zero skips; JUnit SHA-256
  `f931ac73e82f41fbe832b9c91c3a9062b231e80846532f7a87e500aa074528f4`.
- Focused after: 3 PASS (two fixed regressions and existing native socket
  preflight rejection); JUnit SHA-256
  `7290fff3a4f77f0e3c8ebbb952d10a42073a386927ce18d67a84d7bbdc8c55e0`.
- Affected active nodes: 70 PASS, no failure/error/skip (9 deployment
  controls, 34 selection trace, 26 deterministic IPC/router tests, one
  socket preflight rejection); JUnit SHA-256
  `c5b924ec3fe0cb998e531a189a6881d63524bb91a30460a72a60f91552f8e157`.
  The actual kernel IPC test is explicitly blocked and not included in this
  diagnostic cohort; these counts do not represent full source CI.
- Differential witness SHA-256
  `c644fa8e7959817412cebfd796e3795d976e41899a3e65b67b2ef8fb59834c1a`.
  Native/reference SHA and source test lineage are above. Store these
  offhost diagnostic files with the coordinator's continuity custody.

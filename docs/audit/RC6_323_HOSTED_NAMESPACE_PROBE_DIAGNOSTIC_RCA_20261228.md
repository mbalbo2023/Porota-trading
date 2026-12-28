# RC6 #323 — hosted canary diagnostic correction (no release authority)

Base authenticated GitHub main `aa85798fb5271c50ca5eb5ffd1d1a375b20329cf`,
local equivalent `4f68d11c1fbea0ce79bf9c304a84f662c1465d02`, tree
`60182cf970d84ce1480cbc212e7cfc35e4c001e4`. Hosted run
[52226236677](https://github.com/mbalbo2023/Porota-trading/actions/runs/52226236677),
job 161503407578. Authenticated job log at 2026-12-28T04:43:54Z
(2026-12-28 01:43:54 America/Argentina/Buenos_Aires):
`SYNTHETIC_HOSTED_PREPARE_MATCH_ONLY`, then both actual kernel tests RED
at the inert namespace probe with `CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED`.
The old archive/installation RCA is not repeated; exact host tool pins
and setup completed successfully before entering pytest.

## ERROR → RCA (diagnostic gap)

The original process discards its stderr and reports the same reason
irrespective of outer unshare, bubblewrap, setpriv, Python startup, checked
kernel predicates or post-setup program execution. The hosted log proves
the failure but cannot identify which of these failed. Local independent
synthetic invocation succeeds (bubblewrap 0.12.0, util-linux 2.41.5;
hosted versions 0.9.0/2.39.3). This difference is not proof of tool
incompatibility or AppArmor policy. Specific hosted setup root cause
remains NO_VERIFICADO; no guesses, bypass or global sysctl change.

## FIX → GUARD

- Diagnostic mode is explicit and accepted only for exact inert `pass`,
  no arguments and no plugin files. Arbitrary candidate stderr remains
  discarded and its failure behavior unchanged.
- Diagnostic pipe drains with the existing wall timeout, retaining at most
  4 KiB, no unbounded disk or output; saturation has a fixed category.
  Existing SIGKILL parent-death cleanup remains unchanged. No raw bytes,
  paths, commands, credentials or exception strings appear in diagnostics.
- Fixed stage/exit category distinguishes observed outer unshare permission
  or setup, bwrap namespace permission or setup, setpriv setup and unknown
  conditions. Separately allocate fixed exit numbers 82–86 to the five
  existing checked kernel predicates with the same semantics. A fixed label
  is an observation, not independent proof of deeper causality.
- All four actual canary probe failures preserve strict failure and emit
  only an allowlisted label when actually required. The isolated kernel
  command, mounts, capabilities, namespace flags, pins, policies, workflow
  and permission contract are otherwise unchanged. No guest or production
  operations; no source-only test is interpreted as hosted authority.

## TEST → EVIDENCE

- Local RED diagnostic tests 2/2 failed before; XML SHA256
  `48097ed5c7a024fd14988df670afdc3794c4951fddfd6c78dfca0bd5c2980e34`.
- GREEN focal 2/2, eleven labels including saturated output, arbitrary
  code rejection and no raw leakage, XML
  `bb266991a4ad9bd7d6d677f1281271aef3c484e296552ca818b8fc3564c5339e`.
- Actual local kernel tests with RC6_REQUIRE_NAMESPACE_CANARY=1: 2/2 PASS,
  XML `165280c57a06f871d714da9aed83032593a7f58d4441ddc086a395de03a83072`.
- Full affected runner 17/17 with RC6_REQUIRE_NAMESPACE_CANARY=1, includes
  stderr saturation timeout and actual descendant drain, XML
  `e106bd315efd6d838ca9ff72292f75da2930038fd580195ba8e4b7ad182ce679`.
- Adjacent provenance suite 66/67 PASS; exact hosted source pin correctly
  rejects this new unrepinned pair `CONTROL_CANARY_HOSTED_BYTES_DRIFT`.
  XML `d23c86654be63a4f3dbb4d4d2315809f0d0e5544fbcd7b9b3c8466fd3f68252b`.
  Integrator must review and repin the change, not weaken the guard.
- Hosted exact-source successor test needed to observe actual failure
  category or success; no physical hosted isolation, release evidence or
  Predeploy/Deploy admission claimed here.
Integrated exact namespace + dependency custody candidate tests: 597 JUnit 0 F/E/S with RC6_REQUIRE_NAMESPACE_CANARY=1, local actual namespace; XML SHA256 1b83702c100a2abd0e37b7d43e447a5dca91a0ad30ab9a672effc96eebb32a4a; source plan 661c11c760170002a34e9a6fd6b6183cb60ece6f1bb40c37939a1c9dbe0f6564. Hosted namespace/source and actual independent provenance remain NO_VERIFICADO.

## Subsequent protected-main evidence (not release readiness)

- Canary 52230298051 job 161516342228: exact hosted toolchain preparation
  succeeded; both strict probes returned `PROBE_UNSHARE_PERMISSION_EXIT_1`.
  Issuer and phase collector were not executed. Exact denying syscall is
  NO_VERIFICADO. Do not repeat this unchanged canary or alter protections.
- PR #1464 integrated at `c4ed7489a79a4d9ebef6d8f65a9ffd5d45aae1b2`;
  PR product 15023/15023, 0 F/E/S, control 5961. SOURCE_ONLY_GREEN.
- Protected-main run 52234244812 attempt 1 asset 18025356834, ZIP SHA256
  `744ca29e82da9dac34a90986676ed2007b37d77db33ed87526bb9b37b728b3ae`:
  `PUBLIC_CP311_ASSET_BYTE_MATCH_ONLY`, official asset 676813336 size
  92610561 SHA256 `099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc`.
  Prior HTTP identity failure no longer reproduced. Inventory, extraction,
  independent custody, execution and runtime remain unverified.
- Same receipt: AppArmor YES, restrict_unprivileged_userns YES, process
  UNCONFINED; canonical `/etc/apparmor.d/bwrap` and
  `/etc/apparmor.d/bwrap-userns-restrict` ABSENT, extra-profile path UNSAFE,
  loaded profile names UNAVAILABLE. No exact causal syscall/loaded-policy
  identity or usable transition proven.
- GitHub-hosted Ubuntu 26.04 is supported; its official distro AppArmor
  package lists the restrictive stock Bubblewrap profile. Actual GitHub image
  profile presence, loaded enforcing transition and equivalent isolated
  execution are NO_VERIFICADO. A bounded inert observation is the next
  prerequisite; independent package/toolchain pins required, no Noble pin reuse.
- Local materialization handoff leaves `site/` absent; the wheel helper owns
  first exclusive mkdir. RED exposed the cross-stage mismatch; regression
  verifies handoff. Synthetic envelope vectors exposed distinct product/control
  cryptography 50.0.1/50.0.2 pins; the unmodified runtime gate still rejects
  mismatch. Focal integrated XML 152 cases, 0 F/E/S, SHA256
  `11d764a26a958ac5a3c112cbc4544c4f21aa1fda4dd191123f1f4fa40bd83fa1`.
  Synthetic vectors are not evidence of physical control dependency/custody.

## Protected Resolute image observation and remaining acquisition RCA

PR #1465 was integrated at `fb06ac2558c97c025287185a0ab1b0bcef64ec7e`;
PR 52236028363 product 15076/15076, 0 F/E/S, control 6061, source-only.
Protected-main run 52237948796 attempt 1 yielded:

- Asset receipt 18026029669, ZIP SHA256
  `50b9aade760acaa29d49314ea25b1295492a54a8c0e82a6e789077ed1295452e`:
  HTTP_ERROR status 403 at RELEASE_BEFORE. This is an actual denial before
  downloading; exact service reason not proven. The earlier verified public
  bytes remain evidence of that earlier run. Do not repeat the unchanged
  public route or claim the resumed inventory was observed. The next
  protected observer may explicitly use its existing ephemeral read-only
  Actions token solely for the exact API metadata GETs, never download/CDN
  requests, without opening permissions, adding credentials or retrying a
  rejected authorization. Success remains unverified until observed.
- Resolute receipt 18026646839, ZIP SHA256
  `bc598b6f85a8c7e494a4d775585e940858acaa9124589406653c65aeb809a56b`:
  stock root-owned `/etc/apparmor.d/bwrap-userns-restrict`, size 3028,
  mode 0644, SHA256 `d61facde27707b9c47ffe47921b7273e788784484cb5530eb819e6daac1f1990`,
  listed apparmor 5.0.2-0ubuntu1~26.04.1. Bubblewrap, util-linux and system
  Python exact on-disk hashes observed in the same image 20261214.36.1.
  AppArmor and restriction still enabled; loaded profile names UNAVAILABLE.
  Installed DB membership/on-disk bytes are not signed independent package
  provenance, loaded-policy identity or an enforcing transition. Obtain the
  signed package chain and compare bytes before any isolated canary.
- Existing phase composition, collection-only envelope and topology V2
  were integrated locally: 125 + 11 JUnit cases, all 0 F/E/S; XML digests
  `f2f8e7b02cff3fefd985f00c09beb647db19a4726c2347b0a4dc5ebfb2335c06`,
  `077d2e1aaa2a22f44ff84a661573e75a3ee9750f95e0c9cbb6bf48a9524f52d0`.
  The independently pinned exact source DAG and observed API behavior matter:
  while the upstream product is active, the API may omit its downstream
  aggregate job; V2 distinguishes this pre-consumer materialization state
  from missing terminal evidence, never guessing job IDs. Post-consumer
  validation requires the exact completed six-role set and chronology.
  Local synthetic tests do not constitute actual same-run receipt, keys,
  physical custody, authoritative execution, or deploy readiness.

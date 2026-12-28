# RC6 #323 — Impossible same-run partition denominator (source-only HOLD)

Exact base `1a599bdc054d840bafcc4cbb4f9d5632adffa2d7`, tree `2acb8b12f20e61bef18d95dc6c9f8073896d727d`. No workflow, guard/policy, issuer custody, credentials, release authority or host changes. No live GitHub/host observations performed.

## ERROR → RCA

The same-run REST/ZIP consumer called `validate_receipt_shape` after list/detail/raw-ZIP agreement. It required equal positive collected/executed counts and equal hex node digests, but not a possible denominator under the bound exact plan, the authoritative producer's collection size bound, or a nonzero digest. Offline RED against the **real plan bytes** at this base (SHA256 `8954e664ec5f50672ea8662d4a3c79f03cf77249779c725175d767ef8ba9e3cc`, canonical digest `72f5eeb71e596c44a57effd37f713389e073953ddf9b3d62e374445b1d01fb68`) reproves that receipt ZIPs resealed consistently with both REST projections could still return `SAME_RUN_REST_AND_BYTES_MATCH_ONLY` with impossible counts or all-zero node digests.

The actual scope mathematically requires >=120 historical nodes: 95 exact mixed-module nodes + 9 mandatory whole-module declaration nodes (covering 3 of the 19 historical modules) + at least one node in each of the other 16 historical modules. Current requires >=78 nodes, one in each of 78 current modules, after exact moved-node exclusion. These are **lower bounds**, not real pytest count observations or a substitute for independent collection. Existing authoritative `rc6_ci_shard_quorum._nodeids` refuses >100,000 node identities. The old consumer accepted historical 1/119, current 1/77, 100001 in either phase, and equal zero digests in either phase; these cannot represent the existing issuer contract.

## FIX → GUARD

Reuse existing issuer `_scope` (full strict plan and node identity scope) and its validated sets; derive the lower bound dynamically as the historical mandatory-node union plus uncovered historical modules, and current module cardinality. Extract the existing numerical producer bound to `MAX_COLLECTION_NODES` in the same shard module (no behavior/limit change), and enforce it at consumer. Reject zero SHA256 node digest. Keep exact receipt schema, REST bytes, authority flags and source HOLD. The scope guard reuses canonical plan semantics; independent trust still comes from the separate protected caller, not a digest calculated inside the shape validator. No inferred exact collection count or additional release proof.

## TEST → EVIDENCE

- RED: 9 JUnit entries, 8 failures from invalid re-sealed receipts accepted, 0 errors/skips. XML SHA256 `3afd8aaf7fc2c9e8efffe51e2d2cff4b8d9c566c2391e26f7e2c6c99915f2d5b`, 2026-12-28T02:19:52Z.
- GREEN: same-run focussed test class/related selector, 6 tests +51 subtests = 57 entries, 0 failures/errors/skips, XML SHA256 `1418b6c01a2caee1f485639c775ddd23865fcdf4ab6cdc603796d44d33958509`, 2026-12-28T02:20:17Z. Tests include exact real-plan mathematically permitted bound positive (never authority), all 8 re-sealed contradictions rejected and existing REST/ZIP adversarial regression.
- GREEN issuer compatibility: 3 tests (exact matching proof, actual full plan synthetic witnesses, sealed file matching), 0 failures/errors/skips, XML SHA256 `b1ffbd0bf9ebc695517f96310a97b0a1a05647617968fa03113ac41909c34739`, 2026-12-28T02:20:32Z. Python 3.12.16; no real collection, issuer or hosted run here.

`tests/test_rc6_main_transition_guard.py` is a current plan source-inventory test; integration requires reviewed exact refreshed source/blob/selector pins of that same classification, no scope expansion or workflow change. Reconcile trusted plugin SHA of `scripts/rc6_ci_shard_quorum.py` before a subsequent approved real driver execution. This branch intentionally leaves candidate plan and current hosted canary pins unchanged. No deployment/integration claim.

## Remaining blocking topology (no speculative change)

`_verify_same_run_rows` currently checks exact four named active-job rows. Actual Predeploy keeps the required `RC6 required release evidence (offhost)` successor (`needs: artifact-gate`, `always()`); the independent control collection is a further absent job/authority in the proposed topology. Do not delete/ignore either requirement or assume whether GitHub REST lists future/queued jobs before scheduling. The exact supported pending-successor field shape, collector chronology, actual attempt job set, and private authenticated collector/execution/issuer custody require the prior independent hosted observations. No five/six-job acceptance, changes to `_verify_same_run_rows`, release guard, or canonical workflows in this fix. Same-run content **match only** is not runtime/release GO.

## Follow-up RCA: import cycle exposed by product-source CI

Exact reviewed base d9371c834ae8ce48151956d895f7366262586c9e; PR1461
run 52214300996 product architecture regression. The original denominator
fix's reverse import (shape consumer -> issuer, whose existing dependency
is issuer -> dual plan) introduced two new strongly connected dependency
edges. This is not an acceptable debt update or a reason to weaken scope.

Fix forward: place the same pure scope validation and declaration parsing
in the existing plan owner; no added source module or duplicated validation.
The issuer delegates, translating the same fixed plan/scope/node error codes
back to its IssuerHold. The shape consumer no longer depends on issuer, and
continues deriving the exact same minima, producer maximum, nonzero digest,
and HOLD flags. The original trusted plan pin/full collection/physical
custody limitations remain unchanged. No architecture policy rebaseline.

Focal evidence (source-only):
- Architecture RED: 1 failure, no errors/skips; XML SHA256
  ee100eaa57f79142c2a931fc37c5d6fe54c6bb0626da8a9211c8de589dadf02f.
- Consumer independence RED: new test forces issuer scope helper to fail;
  the original consumer called it. 1 failure, no errors/skips; XML SHA256
  ca6cb3042f9dae4dda44431000b8c4b5e0961de6c48ce4405f474d2b8d7d1a78.
- GREEN architecture plus five directly impacted issuer/shape cases:
  6 pytest tests, 23 JUnit entries including subtests, no failures, errors
  or skips; XML SHA256
  bb6c7558d05b703ceed915eb08c11972951457084a1655e2f6d2037c00c1305b.
- GREEN exact actual-plan denominator consumer test: 1 pytest test, 9
  JUnit entries including subtests, no failures, errors or skips; XML
  SHA256 84b5543f47ea156b0b74070bec037b43397a79d611ee442f68eb0cbefc3f6c9d.
  Lower bounds 120/78 preserved, no real collection claim.

Integration pins: do not change historical pins/debt/authority or workflow.
The existing current hosted extension formerly pinned the issuer containing
scope code. Re-pin the issuer and additionally include the existing dual
plan software owner in CONTROL_HOSTED_FILES/extension files_sha256 so the
scope implementation does not become an unpinned dependency. Exact hashes:
issuer 48740c9a86ed213a38d2a5228e7e4aae8e596d6419f5c39e0c6a15edb0878a10;
dual 8dcdf22a83342246b3063441774e967872773a1ca71ea28b164485aeef80eff4;
issuer tests 81b207180776f76537c1108caafb866dbd6773f6c4697294208ae7fe98d1ad3f.
With other extension fields unchanged, proposed current hosted extension
canonical SHA256 e83d1e52745c6052e8fb4d88eea8ae74ffa2c77758eb98960f0b83b4a2ee90f6.
The changed existing test path does not occur in the current plan's
source_inventory/current_modules, nor does either script. No plan JSON
change follows from this isolated repair. Its existing raw SHA256
cc7c2889cb7e0ac7764bd49e98f3da7a66ecf3b7838fdbdf78c0b14328285c66 and
canonical SHA256 5bb221ea64d6bd03987bb15b1a0609bcb8920437680f8bb746b863f413b019de
are unchanged. If integration also changes plan-governed tests, separately
regenerate their exact reviewed pins. Guard/manifest integration is owned
by the deploy owner. No workflow execution, credentials, remote, guest or
release authority established.

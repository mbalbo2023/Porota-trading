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

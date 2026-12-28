# RC6 PAPER observation planner: retire the historical capacity ingress

Scope: source-only, offhost, WRITE_OWNER issue #980; base commit
`01393f965031fcc9a2ad9479382a5a1b97bae50a`, tree
`22b7017b8871a773de8589577fdea70258409306`. No host, provider wire,
orders, production policy activation, Predeploy, or Deploy.

## ERROR → RCA

Earlier commits retired dynamic runtime selection authority
(`2473ef222ad7664b2feb3a6452a72f86b18035df`) and made native IOL the
single capacity producer for PAPER publication
(`3e557d7b99156a655139b12fe75f5bf802e2434b`). Those protections were
already present and preserved. The current native owner
(`rc6_paper_selector_core.py`, both preopen and in-session calls)
always supplies `IOL_REST`. However, the public observation planner
still defaulted an omitted provider to PPI and could execute the old
benchmark-based capacity computation for non-IOL input. Its only
non-native callers were two historical anomaly integration fixtures.
No evidence shows an actual production invocation of that route.
In addition, importing the config-only runtime controller eagerly
imported the old PPI capacity math, even when the controller rejected
activation or used the unchanged baseline.

## FIX → GUARD

- The public planner requires explicit `IOL_REST` after preexisting
  safety checks; otherwise it raises `PAPER_SELECTION_REQUIRES_IOL`
  before parsing clocks or calculating capacity. One native reducer and
  one paired allocation path remain; no alternate historical public
  planner, policy override, old-report translation, or new entry authority.
- Defer the legacy capacity import to the explicit historical
  `build_recommendation` operation. The runtime controller remains
  config-only, rejects retired activation attempts, preserves its
  attempted APPROVED rejection coordinate for the PPI wire guard, and
  retains the baseline and protected paths. The historical resolver
  remains callable for offline review only; its existing report and digest
  semantics, as well as the lower-level historical scheduling mathematics
  required by offline fixtures, are unchanged.
- Replace the two old public-planner anomaly integrations with native IOL
  completed-cycle receipts: one proves out-of-basket WARM progression
  without entry authority and an immutable preopen freeze; one proves
  DISCOVERY and zero capacity after a synthetic rate-limit receipt.
  Keep the old synthetic intercepted benchmark as a negative test:
  an authentic fixture receipt cannot fund the native planner even if
  labelled with the current provider. Negative tests reject missing,
  PPI and invalid provider before any old capacity import. A fresh
  interpreter proves the config-only controller and native planner imports
  do not load the old module across permitted/rejected policy coordinates.
- Native IOL capacity, strategy, routing, PPI budget/EXIT guard, CI
  partition policy, release custody, and runtime/deployment are not edited.
  No claim of provider-wide capacity or live behavior follows from fixtures.

## Exact historical source custody

The previous bytes remain reconstructible with
`git show 01393f965031fcc9a2ad9479382a5a1b97bae50a:<path>`.
The old public anomaly fixtures are represented by the original test source
below (including old case names), not exposed as an alternate runnable
production planner. The offline calculation itself remains unmodified.

| Path at base | Git blob | SHA-256 |
|---|---|---|
| rc6_dynamic_universe/live.py | c00b79257fe37a09aca7929cc4e03125a80a7df5 | 0ba7afbcbe7cbcee43063990593afbaee6ce746c88009a37c42c05ac769cd6e0 |
| rc6_dynamic_universe/promotion.py | 3d68c4d784cc42e477bfb67208c99f595afe320b | 4533b19b5094fb7be4e233a22550dde4d9e2c7f1702cddc515c8b253eb2fe1be |
| rc6_dynamic_universe/capacity.py | ac8eaaa1aea708ce4dcdccea5518c2aa3404d35a | ccec1e52cb04e6ac77568b7ebf262545399e38b23bf419106ab751aec5f3ed0e |
| tests/test_rc6_dynamic_orchestrator.py | 1a359abaff1506d926e882a77a2f204db7d7a62b | bb4bce21ac84a905731c3ecb7e2f4f5636a285b6badd85aa228b200f153cb49a |
| tests/test_rc6_capacity_promotion.py | 73db23630445f98696f183e0003abca62c814af4 | 8eadcaae6034e18bed81e9c768d556c410410f6f9130a6fe673bca804e459a71 |

## TEST → EVIDENCE

Local diagnostic: selected 167 exact cases from orchestration, controller,
historical benchmark, actual PAPER selector owner, preopen ownership,
PPI arbiter, native IOL completed-cycle evidence, and IOL EXIT wire
capacity. Partitioned those cases by the unchanged exact SDK policy
(SHA-256 `9b995ed0698f5d04f7a4b9ecdee11d5ae8337b2a86233a223950e62bd1fc63c3`):
126 ACTIVE passed using the existing SDK-free venv; 41 ARCHIVE passed
using the separately prepared historical SDK overlay. The initial mixed
invocation without that overlay was invalid for archive fixtures and
failed 35 cases; correctly scoped re-execution passed both subsets.
These are focused local passes, not CI quorum or artifact validation.
The historical fixture overlay was not installed into the production
dependency set.

The unmodified lexical retirement guard measured 41 references in the
four touched files before this change and 32 after; there are no hits in
the public planner. The single additional reference is the explicit
negative controller-mode check. Other hits remain in the deliberately
retained lower-level historical/offline calculation and its rejection
tests, not a public native capacity ingress. Global guard review remains
open and its policy was not changed by this worktree.

LESSON: remove reachable public provider fallback before pruning evidence
code; distinguish historical mathematical verification from active
authority, and run the two real dependency scopes separately. Integrated
CI, artifact, and physical runtime behavior are NO_VERIFICADO.

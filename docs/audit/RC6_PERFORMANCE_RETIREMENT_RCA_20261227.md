# RCA: retired performance capture versus factual economics and archive analysis

## ERROR / RCA

Base: `01393f965031fcc9a2ad9479382a5a1b97bae50a`. The native runtime entrypoint had already rejected the retired Performance capture role and environment, with no native writer successor (see RC6_323_NATIVE_RUNTIME_TEST_CONTRACTS_RCA_20261227). But `rc6_performance/capture.py` still exposed a callable polling worker, 5-second cadence, SQLite writer, probe writer, cursor capture, automatic rollover, and latest-report publication. Its only import callers were tests. Leaving these APIs in the production source created a latent duplicate observer and potentially misleading fresh publication of old scanner facts. The package also exposed a package-wide retired mode, and both read-only archive output and pure modeled replay labeled themselves as the removed execution mode.

Native cost calculation, lineage, scanner arithmetic, observed clock metrics, snapshot writer, and realized-ledger reconciliation are current PAPER dependencies; they are not retired by this change. Historical archive files/manifests and historical scanner source coordinates are not changed or deleted.

## FIX / GUARD

- Remove capture implementation and periodic publication/rollover APIs, not merely a disabled configuration.
- Retain historical manifest v1 input parsing and bounded SQLite archived evidence analysis (SQLite read-only, query-only, committed WAL visible, archive table set validated, outer event and inner decision digest checked).
- Version the newly generated analytical view to `rc6.performance-archive-report.v2`: `ARCHIVE_READ_ONLY`, historical scope, no entry or runtime status authority, report build clock distinct from observed clocks. Recorded scanner/source and capture fields stay explicitly historical. Embedded original historical metadata is not rewritten.
- Preserve pure causal exit sensitivity math, with `rc6.exit-counterfactual.v2` output and explicit hypothetical scope / no decision or entry authority. No broker calls or simulated entry route is added.
- CLI publishes only to a new destination; no archive basename/sidecar/manifest coordinates, prior report, or concurrent output can be overwritten. Legacy Market Watch reader explicitly rejects v2 output as current publication; the v1 historical decoder and custody remain.
- Physically remove exclusively obsolete writer tests. Keep mixed native tests and exercise costs, lifecycle receipts, and tamper rejection directly in native PAPER rather than via retired capture. Read-only report and segment tests use static synthetic archived rows and committed WAL, never a duplicate capture implementation.
- All 63 removed node IDs are accounted for by exact base collection and Git blob/SHA-256 receipts in `RC6_PERFORMANCE_RETIREMENT_SOURCE_CUSTODY_20261227.json`. Production absence and no hidden release exclusions are asserted by `tests/test_rc6_performance_retirement.py`. Full source history remains at the exact base commit; do not copy the retired writer into test fixtures or container payload.

## Evidence boundary

Source-only / locally testable. This change is not proof that the host archive, runtime or deployment is valid. No live source, host, deployment, real order route, or operational provider was accessed. Tests that require the retired PPI package use the historical SDK overlay only in an isolated test invocation; that SDK is not a candidate runtime dependency.

### Focused execution

- Native environment (no retired SDK): 54 passed, 3 subtests passed.
- Separate historical SDK overlay, legacy gateway/family fixtures only: 15 passed. Without the overlay, the same 13 parameterized historical gateway tests fail to import the retired SDK (the other 2 pass). This is not a candidate dependency validation and does not justify restoring the SDK.
- Base scoped collection 124 node IDs; retained 61, retired 63, new reader regressions 5 and new retirement boundary regressions 3. Final scoped total 69. No global CI partition or release-exclusion catalog was changed.

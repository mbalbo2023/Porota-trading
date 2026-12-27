# RC6 #323 — A504/A375 source-control custody repin

Error: exact recovered HEAD 2b3d2e437a had DUAL_SUITE_PLAN_MISMATCH.
Rebuilding from the four immutable upstream origins also exposed
DUAL_SUITE_HISTORICAL_NODE_CHANGED for the mixed A504 module.

RCA: 6c3452cf0d moved current timer tests to the native observation role and
added the rejected-retired-unit regression, while the previous mixed control
pin/plan still described the earlier bytes. The two explicitly historical
workflow methods remain byte-identical by PY311_GRAMMAR_EXACT_SOURCE_SPAN_V1:
01e112b9c3640df7b5bc511165083358ed91975a534761bdea4dbf61a9843390 and
8845fd9684455b194d32a3868bd0bd783f361677bc1b0fa6c5ff9657991516ba.

Fix: exact two-sided whole-file SHA256 pair for A504, validate both historical
method spans, and regenerate only the source_inventory rows for A375, A504
and the updated scope regression. Compare all other top-level plan fields
and row identities; partition and exclusions unchanged. build_plan verifies
immutable source and history, current and historic node partition, original
product overlap, and no new retirement exclusions.

Evidence: PROPOSAL_SOURCE_VERIFIED, canonical plan SHA256
5e448332dff8d48cf0b814a172bcdcd949238703ee71af62df89e4f3e1302c6a.
110 current control cases plus 263 subtests PASS (no fail/error/skip);
the two explicit historical nodes remain delegated, not counted as passed.

Lesson: current tests in a mixed historical module may evolve only with
verified exact historical selector preservation and a narrowly repinned
source plan. A refreshed fingerprint is not an artifact or release receipt.

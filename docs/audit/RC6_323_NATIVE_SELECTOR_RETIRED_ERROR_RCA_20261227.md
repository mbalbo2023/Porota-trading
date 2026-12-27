# RC6 323: isolate native PAPER selection from archived provider errors

RCA: `rc6_paper_selector_core.py::_metadata` in source parent
`80efa245862896854c6a73d57c6ed05ec75b518b` selected retired PPI intraday
error rows from `paper_events`. `tick` appended their decoded observation
objects to the current native IOL planner, although the old receipt had no
current-provider authority. A malformed retained error could also raise
JSONDecodeError and abort the whole native tick. This is an actual local
source defect (not a measured physical outage).

Fix: keep read-only dataset/ledger identity, inode and PAPER/0-real-orders
checks; remove the obsolete provider event query and decoder from that
current reader, do not enqueue those records in the native planner or
publish them as current observations. Preserve every historical DB row.
Version source-policy fingerprint from V1 to V2; old causal checkpoints
which could have consumed obsolete errors cannot be reused, while native
preopen reference proofs and source schema remain unchanged.

Guard: demonstrate byte-equivalent current report/telemetry when valid and
malformed retired-provider event receipts are injected into the real
synthetic SQLite ledger; assert the receipt bytes and safety counter remain
unchanged. Derive the precise prior V1 fingerprint and verify it is rejected
for checkpoint reuse. Test the source retirement guard's two narrowly reviewed
negative spans (retired-path exclusion and adversarial fixture); mutation
within either span or a new reference outside it is denied. No broad file
allowlist, historical provider or retired runtime is reintroduced.

Regression migration: former node
`tests/test_issue465_capability_cache.py::test_historical_negative_event_remains_consumable_by_native_paper_metadata`
becomes
`tests/test_issue465_capability_cache.py::test_historical_negative_event_is_preserved_without_native_paper_consumption`.
It now protects the full original historical event rather than requiring
its current observation representation. Exact original test file is retained
in parent source: blob `dfbe6551db6aa2fec15456e26a0860c3c5695ca7`,
SHA256 `7ae6c75a8dcbdb375274369e35eb9f197a93bc6a1003548157d1f3002fb6365b`.
No policy exclusion or test deselection created.

Evidence: independent old-source checkout reproduced both new regressions
(2 expected FAIL: actual JSONDecodeError and unchanged prior fingerprint).
Fixed source: 73 selector/reference/trace cases, 1 migrated event negative,
44 guard cases PASS, 0 errors/skips. Exact dual suite plan verified without
partition/exclusion changes. Full source CI and physical rollout
NO_VERIFICADO.

Lesson: not granting entry authority is insufficient isolation; retired
telemetry must not enter current priority or fault handling. Reject causal
checkpoint reuse when a source contract is tightened, preserving historical
data rather than correcting it in place.

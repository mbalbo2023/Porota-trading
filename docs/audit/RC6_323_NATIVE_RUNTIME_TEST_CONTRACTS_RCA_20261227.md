# RC6 #323 — RCA: native runtime test contracts

Date 2026-12-27. Source base `b5fefaa040a91a569d028769b99facde5e181524`.
Scope WRITE_OWNER: only four diagnostic test modules and this custody record.
Offhost synthetic ledgers and inert child processes; no live provider
connection, no host/Predeploy/Deploy, no change to execution authority.

## Error and root cause

Four test modules still referenced retired runtime imports or asserted
predecessor topology as if it were the native PAPER topology. The exact
baseline run collected 84 distinct test cases (98 JUnit entries including
unittest subtests), 16 failures, zero skips or collection errors. Missing
imports, stale CLI expectations, stale selector envelope mode, a stale
postflight topology and outdated probe mocks were the causes. The historical
performance capture entry contract has no native writer successor.

## Exact original source custody

The full Git blobs below retain all replaced definitions (including obsolete
worker registration, capture enablement and historical role fixture).
Recovery is read-only, e.g.
`git show b5fefaa040a91a569d028769b99facde5e181524:tests/test_porota_runtime_controller.py`.
The hashes are of complete original file bytes, not normalized code. No
retired writer is imported or reintroduced for custody.

| Test module | Original Git blob | SHA-256 |
| --- | --- | --- |
| tests/test_porota_runtime_controller.py | `0789c70c7bedf4d2c67896f982cc7a373d4c4a2a` | `3135b6b23bf724355f95f908b9779c88e4452187cf2ea31e3ada13ddeb305546` |
| tests/test_rc6_runtime_role_imports.py | `eee10ba7740d987454b58fe8fac77f068e8cbd1b` | `688128ac59ae5799a36cb9364d262932b27f07575059ea67273a82ec2d7cefd7` |
| tests/test_rc6_postflight_290.py | `9d96e449bb314a9b52735f327708fb80b0bdff9e` | `56e54c8b8ff3273798b647594f452da2f1ab2240ebe9bbb16374a61946251e8e` |
| tests/test_rc6_scalping_confirmation_cadence.py | `ab59c16e7ffae1f179d87ce515d1af0b6671f0ef` | `c77c8da69ad691cf049d0a4c322cbb058da77213ec7875cdf10ef6dd14741fb5` |

Specifically, `test_performance_worker_entry_uses_read_only_source_path`
asserted the old worker could start; there must be no live successor.
The old test remains exactly recoverable at the above source, and the same
valid/invalid provider and flag inputs now assert rejection before database
path discovery, store construction, role startup, or any file effects. The
old subtest's affirmative learner startup and selector behavior likewise
remain in the exact original blob. Negative checks cover all retired
role activation and fresh interpreter imports. Existing factual controller
timing and real PAPER selector remain separate.

## Fix and permanent regression

- Compose dispatch and controller probe tests now use precisely the active
  native IOL eight-child topology, not an archived role list. Test exact
  commands and reject extra retired/absent required children even with
  apparently valid PIDs. Fresh interpreter guard verifies native selector
  loads no unrelated transport/trading classes or retired publisher and
  both retired CLI names reject without creating a source DB.
- Verify actual runtime-probe safety from the ledger counter, which cannot
  be overridden by a publisher; test FI signer metadata and exact exit PID,
  including live inert child/FD evidence. No retired performance receipt
  participates in readiness.
- Real postflight is now exercised with the active candidate metadata:
  signer/owner/PID link, provider read budget, current selection receipt
  retaining observation-only authority, no qualified market-data amber,
  and bounded observer/dashboard resource evidence. A missing or
  lone-scanner controller stays PENDING and times out. No provider
  readiness is inferred from amber status.
- #290 read-budget regression uses `rc6_paper_preopen._read_daily`, the actual
  owner, preserving old daily payload/time-bound pruning and surviving
  book observations when the daily read is interrupted.
- Scalping cadence test uses native `rc6_paper_evidence_files.EvidenceFiles`
  and the actual OBSERVE_ONLY transient-to-operational contract. Preserve
  every original whole-selection limit, source priority and wire-evidence
  fallback assertion; no legacy envelope is accepted.

## Lesson learned

After retiring a worker, distinguish negative lifecycle contracts from the
factual native domain contracts. Historical fixtures must not become live
admission criteria. Evaluate the active lane using exact current role set,
provider, source, and independent PAPER authority; prove negative inputs
fail before any side effect. Preserve obsolete affirmative behavior solely
as exact versioned custody, not an alias or a mock of removed code.

## Evidence

Exact four-module baseline and final test execution used the same recovered
offhost dependencies. No test bypass, no broad excludes, no skipped cases,
no source modifications. The final suite includes an additional explicit
lone-scanner controller timeout negative case. Final: 85 distinct test cases, 101 JUnit entries (with subtests), zero failures, errors or skips.

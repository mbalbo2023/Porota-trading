# RC6-323: source CI, qualified imports and successor visual contracts

Status: COMMITTEADO local, no artifact admission, no runtime or host execution.

## Evidence and RCA
Diagnostic snapshot `509f762f22a17d411291a5663199705e16df7a45`, tree
`97cb7755885171ac982b69e8fce58509cf2ffb02`: global collection 14,349
(no errors), but shard 3 failed during collection on
`tests/test_rc6_a242_retention_batches.py`. Fifteen test modules prepended
the scripts directory to global sys.path; depending on test order the
unqualified root retention import resolved the CLI sibling of the same name,
and the CLI imported itself, partially initialized. Whole-suite discovery
alone concealed this; no domain failure or new exclusion justified. Replace
each direct scripts import with the qualified namespace, and prohibit
reintroduction of scripts directory path inserts in test modules. Run in
both import orders in a fresh subprocess, checking root and CLI origins.
A prior local collection attempted during cherry-picking was discarded;
source identity must be immutable for quorum evidence.

The removed audit route, report navigation, obsolete producer names,
and automatic PR-trigger assertion were stale tests in the diagnostic
snapshot. Current controls require 50 canonical views, five learning
destinations, no links to retired routes, native SQLite read-only
counterfactual publication, and the exact negative route status map
prior to modal coverage. The visual impact gate now also includes the
new IOL collector, observation verifier and path-provenance owner.
The source transition deliberately keeps artifact execution in HOLD
and requires explicit immutable dispatch inputs; PR events may not
start Predeploy, and the checkout and build label must bind those inputs.
The sole generated native ELF is at the application root; the former
nested path is explicitly denied, not allowed as a compatibility path.

## Regression
- `ci-order.xml`: 24 passed + 11 subtests, including retention both import
  orders, static signed artifact identity and direct collection.
- `ci-visual.xml`: 8 passed (native navigation, negative route evidence,
  modal failure, browser impact, immutable dispatch and annual drilldown).
- `ci-more.xml`: 3 passed (generated ELF, route manifest, first-class
  Scalping link with retired validation route absent).
- Tests use disk-backed scratch and exact 139-distribution local runtime.
  No product CI/artifact/runtime certification implied; full candidate quorum
  and exact plan still pending.

## GitHub read-only settings observation
2026-12-27: main is default; classic rule 83430475 requires PR, branches
up-to-date, Infrastructure preflight, Repository tests / application when
present, checkpoint-attestation (all GitHub Actions). Admins cannot
bypass; no force pushes or deletions. Rulesets 25040503 and 25040409 target
only rc6-control-human-v2 and its probe; 25040548 only
rc6-control-pulses-v2. production environment 20448749821 allows main only,
zero tags, no configured required reviewers/wait timer and admin bypass
disabled. No settings changed. Trusted main checkpoint validator currently
bounds ordinary PRs to 300 changed files; this complete candidate exceeds
that count, so source-only convergence with exact reviewed scope is required
without bypassing or weakening branch protections. No Deploy owner.

Lesson: collection order can invalidate module identity even with fully
green global discovery. Test actual module origins in independent processes,
preserve exact immutable source and test scope, and independently verify
GitHub effective configuration rather than infer it from workflow YAML.

## Follow-up: nested control helper import

The independent control partition reached 2,066 historical cases, but current
control collection failed on A715 after removing global scripts path injection.
RCA: the watchdog still imported its calendar as a top-level module and that
calendar chained a second unqualified import. Both package imports now resolve
exactly under `scripts`; the old direct-script invocation remains explicitly
separate for frozen historical custody. No workflow was activated or provider
called. Regression starts a clean interpreter (no scripts path) and verifies
module/function identity and no pollution of sys.modules; A715 and A358 native
control fixtures: 67 passed, 25 subtests passed offhost. A full exact candidate
CI quorum remains required before Predeploy.

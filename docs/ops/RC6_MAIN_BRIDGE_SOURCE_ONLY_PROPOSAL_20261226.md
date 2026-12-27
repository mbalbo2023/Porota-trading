# RC6 main source-only baseline #322 transition proposal — 2026-12-26

**Local development only. Do not publish or merge before review of the complete
prep. No GitHub mutations, Predeploy, deploy, host action, security-setting
change or PPI Watch modification.**

## Custody

* Trusted main base `5116bd6a51f06c34d5d238bc8ab5fae019e026ee`, tree
  `303f21ea304929bf3fdae3e903a46b1ecbe157f9`. Actual main CI #1388
  (run 51188337026) both required checks GREEN.
* Bridge product parent `f7cdd37b0c8d73d7ad56a4572742714acb1141d3`,
  tree `b71443d3fcf45095ad6e2bd3df20f7f98e80b732`, equal to physical
  source `1cd1b943057b2f35f17ebff7d7fb11c3e6615582` tree. Not #1718 RED.
  Preserve #1431 and DevOps fixes separately for later PR to main.
* Deploy #322 run 51943299218 attempt 1. Physical
  [artifact 17910712129](https://github.com/mbalbo2023/Porota-trading/actions/runs/51943299218/artifacts/17910712129)
  ZIP SHA256 `f1c5334eebebf3902d7003c3a32275c0b75749b204557340de94580eb7de394f`
  (803036 bytes). Local ZIP matched authenticated metadata. Inner digests
  differ from ZIP: download `da801d7e41a8b1621619c0f9be8b0251cae3a6c872d94c3582f0c12736b3aee2`,
  runtime `11926d666ca77b4ff34382d36d09d7a12adec7876ba50aa94ff4b3b7252b970e`,
  dashboard `cb6cdf327eed22e82f77828534b7faecf307bd3a87fda13510eb222b7c0a1655`.
  Historical runtime VALIDADO_RUNTIME COMPLETE PAPER/SIMULATION, zero real
  orders, SHADOW isolated, PPI Watch/BOCA untouched. Verified read-only
  dashboard receipt. Release artifact 17897068364 from Predeploy run
  51906991239 attempt 1 / `sha256:3f09cf0d3a299ec829197b0a358291bdc14f9265a1629fbfec78c00243d85fe7`.
  Historical receipt is not a new runtime check or deployment authorization.

## Order and source contract

1. Existing trusted-base checkpoint-attestation enforces MAX_FILES=300,
   GitHub PR file pagination, exact scope and active #980 lease. DRAFT does
   not bypass it. This small prep PR must pass the existing trusted-base
   guard unchanged; no bypass/protection changes. Re-read actual HEAD.
2. Only after prep is reviewed/merged, assemble deterministic two-parent
   bridge (`[current main, f7cdd37b]`) as a **DRAFT** PR
   `transition/rc6-baseline322-main-v2` targeting main, workstream
   `RC6_MAIN_BASELINE322_BRIDGE_V1`. Product has 1689 product-only paths;
   main has 227 main-only paths; 25 paths overlap. The guard requires
   exact product mode/blob on all product paths, retaining main-only
   paths and ten exact explicit main control-plane overlay paths:
   CI, promote, rootless host workflow, AGENTS, SECURITY, gitignore,
   main OFFHOST R252/R251 evidence-verifier scripts and their tests.
   Product host/runtime modules remain unchanged (rc6_preopen and
   iol_rest_readonly import porota_rootless_host).
   Market Watch current observations are explicitly HOLD during the bridge:
   even its SSH read-only label does not prove host nonmutation (delivery
   may write a host-local SQLite receipt and send notifications). PPI/PPI
   Watch retired; historical #322 receipt flags are history only.
   Both parents' complete workflow inventories, source blob hashes and job
   topology are pinned: 34 main + 6 product paths, 4 overlaps, resulting
   in 36 workflows and 77 selected jobs. V2: exactly 65 new literal-false
   HOLD jobs + 1 already-false A669 sample; 11 offhost/GitHub-only jobs
   retained. Within that total the 22 redundant diagnostic workflows
   have no pull_request/push event and all their jobs are literal HOLD
   (including the dated A627 audit). Their original manual/schedule
   declarations and job bodies remain; no new trigger or job is added. Every SSH/host, PPI external/capture credential, public
   BYMA external observation and OIDC write job is HOLD. Existing four
   release gates stay HOLD. GitHub-only watchdog/canary remain bounded;
   watchdog issues permission changes write to read and NOTIFY_REQUESTED
   literal false, preserving scheduled Actions inspection and sanitized
   evidence. No host market observation/Telegram is run by the bridge.
   Exact deterministic transformations only: 31 workflow blobs changed
   and the product policy receives deployment.release_authority_state
   SOURCE_BRIDGE_HOLD and deployment.canonical_release_ref null.
   Preserve all historical workflow definitions through pinned parent Git objects
   and preserve unrelated bridge bytes. Authenticated
   parent blob bytes and Git objects, unknown path/job/credential scopes
   rejected, explicit reviewed R295 YAML-alias raw/effective scope.
   No old-main policy overlay or new image/host provenance claim.
   This catalog is the reviewed static source snapshot, not a universal
   runtime sandbox or proof of repository credential revocation.
3. The trusted-base transition guard verifies exact two commit parents,
   complete Git trees, exact deterministic blob+mode diff count+SHA256,
   current global-exclusive #980 owner lease (no competing active lease),
   PR body and current refs. Existing ordinary scoped guard remains.
   Transition is consumed once main contains application. It authenticates
   #322 run/attempt, raw ZIP and per-receipt hashes, PAPER/0, IOL_REST,
   all six exact integral postflight checks true. GREEN is printed only
   after final PR/refs recheck. Redirect
   download does not forward bearer token. Missing/expired/drifted
   receipt is HOLD. Reconcile current ownership again before merge.
4. Bridge targets main, while existing Predeploy filters old product
   branch. No Predeploy by bridge, no artifact/build/runtime from this
   source-only gate. DRAFT cannot merge. Only merge commit preserving both
   parents, not squash/rebase, upon separate review.
5. Main Promote remains disabled/held until candidate with the separately
   proposed canonical-ref policy and custody gate passes full Predeploy.
   A changed main guard cannot revoke old-ref workflow historical reruns
   with repo-level SSH credentials. A protected old-ref tombstone at HEAD
   is insufficient to revoke those credentials. Independent authorized
   credential/route exclusivity is required; no security/host changes in
   this prep. A pull_request workflow wrapper itself is PR-proposed source;
   checkout/execution of immutable trusted-base validation isolates that
   validator, but the wrapper and status could still be changed by a
   candidate. Existing required status is not an independent security
   boundary proving use of the trusted wrapper. Review exact wrapper and
   protected check configuration before any merge or promotion; no changes
   to protection/security settings are made here.
   **No CONFIGURED_MAIN or sole promotion route claim.** No
   automatic deploy, duplicate authority or rollback.

## Main-control CI separation and RCA

The current `test-control` path discovers all main control tests but
rejects APPLICATION, and control pins cannot represent product suite.
Preserve established check names, secret scan, Python 3.11 and dependency
pins, JUnit nonempty/no-skip gate and existing timeout. In control-only
mode retain complete discovery. In application mode scope manifest
partitions all 94 baseline test paths against exact historical Git
tree: 90 current control files (+ transition test) and 4 historical
host/control contracts, both executed after inventory custody. Historical
checkout executes first; current tests cannot mutate it before its result.
Both partitions attempted on RED without false GREEN. Historical checkout exact 5116bd6
is source-only; reports expressly do not prove current host capability.
Product test copies are handled by the separate full artifact Predeploy.
Current tests have independent explicit configuration, rather than being
silently governed by product pytest settings. Missing/altered path or
legacy source invalidates the gate.

The immutable product host code lacks old main rootless
config_parent_repair/cold_inspect/cold_recover/cold_resume. Explicit
transient HOLD on **all six** rootless host operations including inspect
and prepare when application appears in main, before *any* SSH credentials.
The separate source-bridge literal job hold blocks rootless execution. Existing exact main ref/owner actor
constraints remain, and a HOLD cannot trigger COLD rescue
(`failure()` now additionally requires positive admission and failure
of the actual host-operation step). Control-only pre-bridge main retains existing operation/owner checks;
no host action run, and no successor asserted.
Legacy four test modules remain in exact historical control checkout.
Do not reactivate old unsupported host procedures.

Complete workflow HOLD introduced a new static-contract collision: the old
main tests deliberately assert historical active job conditions and
notification privileges that no longer apply during SOURCE_BRIDGE_HOLD.
A real 38-module trial returned 59 failures (1479 pass/1686 subtests).
Re-running only the 57 unique red nodes on disk-backed scratch restored
23 environment-sensitive cases; 34 remained, including the known local
SQLite sorter fixture and exactly 33 old static workflow contract nodes.
All 33 exact nodes ran against the immutable historical 5116bd6 checkout:
33 pass +50 subtests. A full 91-module current trial with that exact initial
partition returned 2488 passing tests and 2595 passing subtests,
33 deselections, 2 sandbox AF_UNIX skips, and 11 failures. Seven reproduce
the unchanged control-only local baseline (one real SQLite spill fixture
and six R326 provenance cases on local Python 3.12 rather than hosted
Python 3.11). The other four are identical old active-job contract checks
in A331, A516 and A617; all four passed at historical 5116bd6. They are
added to the explicit historical partition. No functional/SQLite fixture
is moved, and no local failure or sandbox skip is considered GREEN.

V1 manifest explicitly recorded those 37 node IDs; V2 adds four proven historical
A500/A502/A503 static nodes after removing auto event selectors and holding the
retention WAL-copy job, yielding 41. All four passed on historical 5116bd6. In SOURCE_BRIDGE_HOLD
only, the runner verifies exact historical/current test source equality
and AST identity, then executes those nodes in the historical suite
(alongside the existing four historical modules) **before** current tests.
The active current suite still includes all 90 current files and new
transition tests; collection removes only those exact 41 IDs (not prefix
matches), verifies each is actually collected once, and reports the
historical admission/count. Both suites are fail-closed with no skip
allowance, and neither can compensate for the other's failure. Actual
bridge worktree regression proves all 36 workflows/77 jobs and literal
HOLDs independently of the historical assertions.
Do not confuse historical contract results with active host/workflow
authority. Local environment limitations remain visible.

## Hosted v1 source-bridge incident and permanent consolidation

Actual DRAFT PR #1433 (closed unmerged; exact head
`269f7542f5e64312e981b656f17673a6fb676181`, tree
`a25e9640830263e00b80b0d7df2b39cbdffa40f4`, main base
`1d1394648c72c99d9a6d36979e9d8a1923255fde`) never deployed.
Canonical CI run 52045272137 / job 160923330198 was GREEN:
2497 current tests +2612 subtests =5109, historical suite 422,
total 5531, skipped=0; ownership run 52045272155 / job 160923264257
verified the exact source-only bridge with deploy_authorized=false,
runtime=NO_VERIFICADO. All host/external capture jobs were skipped.

However the actual PR triggered 22 auxiliary diagnostics: 15 RED and
seven GREEN. The 15 RED job logs conclusively identified the legacy
unittest/pytest calls outside canonical CI, expecting the old active
host-job condition strings deliberately replaced by if:false.

| Job ID | Workflow / historical assertion scope |
|---|---|
| 160923265386 | A617 host namespace/gate (wrapper) |
| 160923265421 | A652 watch budget micro, same A617 wrapper |
| 160923265210 | A500 retention, A330 manual main capture |
| 160923265356 | A410 main-only host join |
| 160923264857 | A420 A551/A580 old active metadata gates |
| 160923265427 | history-fresh A331 manual host condition |
| 160923264623 | A536 owner actor gate |
| 160923264913 | Market Watch schedule/manual active job |
| 160923264423 | A669 manual and observer queue gates (3 static tests) |
| 160923264683 | R1 rootless capability/dedicated exclusive mode (2 tests) |
| 160923264798 | A729 inventory/source locator mode gates (2 tests) |
| 160923265286 | A665 host manual main gate |
| 160923265321 | A626 aggregate opt-in/main gate plus A516 budget metadata (4 tests) |
| 160923313382 | A491 push/manual condition (2 tests) |
| 160923335391 | Observer writer manual owner condition |

24 failed-test occurrences, 23 unique exact nodes from those logs, all belonged to the exact 37
historical static node inventory. These are not new product regressions,
and neither central GREEN nor host-job SKIPPED makes the old auxiliary
checks GREEN. The failed workflow run IDs and logs are preserved on
closed PR #1433. The root cause is duplicate PR/push auto-dispatch and
direct test invocation outside the reviewed typed test partition.

V2 permanently consolidates the **source-bridge** automatic control
plane: deterministic byte transform removes existing pull_request/push
event blocks from 22 explicitly catalogued diagnostic workflows, checks
exact remaining topology (manual, optional schedule), and sets every
diagnostic job literal false. The historical manual/schedule definitions
and jobs remain auditable in immutable parents. Scheduled dormant
diagnostics may create skipped records, not run a runner/provider/host.
A627's dated audit is also dormant; the GitHub-only canary/watchdog and
canonical CI/ownership remain live, with watchdog notifications denied.
Product Predeploy/IOL QA workflow ref filters are not broadened to main.
No test node is waived; canonical historical and current suites retain
their full inventory. Workflow-specific inline historical observations
remain historical, not claimed as newly run by canonical CI.
No force update: bridge v2 gets a separate branch and new reconciled
owner declaration under the same one-time V1 scope schema. Old v1 ref
must fail the exact bridge branch guard.

A later CONFIGURED_MAIN candidate is intentionally rejected by this
source-bridge CI partition until an explicit reviewed test/control
migration preserves historical tests, verifies each replacement or
retirement, and proves new active workflow/credential routes. Do not
silently reclassify the old static assertions or claim a legacy route is
operational. Reviewed canonical release authority and exact Predeploy
remain prerequisites, not a consequence of this source bridge.

Initial local synthetic bridge (before two OFFHOST overlay additions):
local head fa557aeb23909f28913545b1dd87cb31cb9bce02 / tree
a76f2e62e10d5a1169d6a4759bbc20d6be3625be; parents local prep 81e1a75b
and exact f7cdd37b. Current main credential scan PASS, compile PASS;
94-module union: 200 fail, 2419 pass, 2 skips, 2636 subtests pass in
327.84s. 159 top-level failure paths included R252 94, R321 17,
R340 15, Genesis authority 15, R326 6, config_parent_repair 4,
Genesis transaction 3, Genesis actions 2, R281 1, observer fixture 1,
legacy required release guard 1. Remaining failures were subtests.
Main R252/R251 verifiers are superset versus old product evidence
verifiers. Applying only two exact main scripts + tests and running
affected modules plus both product guard suites: 605 pass, 441 subtests
pass; 12 fail (4 legacy host operation in current product, 6 R326
STDLIB_DEPENDENCY_UNVERIFIED, 1 real SQLite spill environment, 1 old
product test requiring obsolete workflow output IDs, a known separate
DevOps contract test repair). No runtime module overlay to hide them.

All 94 main modules + guard in local sandbox before final CI changes:
2663 pass, 2765 subtests pass, 7 failures (same R326 and SQLite spill
as overlay), 2 real AF_UNIX skips, 195.68s. Exact 120s CI wrapper timed
out locally; do not change that bound on this evidence. Local Python
3.12 / cryptography 50.0.1 differs from GitHub 3.11 / 50.0.2.
No new skips or suppressed failures. Existing main #1388 GREEN does
not prove this prep. Hosted validation required before adoption.

The guard separately proves exact local Git object diff and actual
historical physical ZIP, with adversarial tests for parent/ref, fork,
truncated/mutated tree, wrong owner, competing lease, stale PR/refs,
wrong artifact/run, replay, and ordinary <300 path governance. CI scope
and legacy HOLD fixtures prove no inventory omission, no host access on
unsupported operation, no rescue from a HOLD. Current physically installed
#322 remains unchanged.

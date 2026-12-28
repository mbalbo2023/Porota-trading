# RC6 #323 — avance comprobado de continuidad y RCA (2026-12-27)

Historical engineering receipt, not runtime/release authority. Base master
#1093/8123595172, ownership #980/8124232339; interim GitHub #1093/8124399461.
Source bridge HOLD, PAPER-only, real orders blocked. No Predeploy, Deploy,
host mutation, credential change, rollback or resize in this workstream.

Exact recovered candidate: 9c1453f222fd188ca1d25cf27ff465ebb1cdc4ae,
tree 7f5e5568c78714b78a07f9eb5fd6bc4324d39648. Base PR 1456 draft
cb7ab710cacc084e0848da9f69062e39b67036be and main
d53f34648ca5a295f104b424c3d7f89b8d1edf05. ZIP digest
665f30fd066c4aa5270801cf092ddb62efd360493ad7faf060bea28136b7700b.
19 original members verified; independent index patch reproduced exact tree.
All fixes below committed locally, not published source or installed.

## RCA → permanent regression → lesson (scoped evidence; runs overlap)

| RCA | Fix / regression evidence | Prevention and scope |
|---|---|---|
| Six new cyclic imports due to sharing heavyweight owners | d25f43795b; neutral immutable contracts; 32 focal and 100 expanded PASS; architecture guard no new cycle edges. | Do not import composer/engine to obtain a pure contract. Ten stale exceptions actually removed, inherited debt remains visible. |
| Legacy test owner imports coupled native PAPER to removed evaluator | 8ca7509776, b185d6eb36, 0f36c46635, f666a38dec, 00a0006e98, d6643018a1, bf03a60fe5; exact fixture/receipt digests, 187+73+175+33 focal, Treasury/repo 98, exact 3 old baseline receipts. | Validate actual producer and native chronology. Historical golden outputs are not current live data. |
| CandleArchive.read accepted corrupted latest body or digest | f666a38dec; fail closed on corruption, no older-version resurrection. | Integrity of latest receipt before selection; no silent stale fallback. |
| Missing mileage campaign token (M0–M11) escaped retirement guard | d850014b2d; 16 tests on module/range names and exact historical custody. | Ban exact withdrawn executable paths and campaign aliases; retain ordinary factual deploy audits. |
| Inline GET gate was calculating hypothetical money | f969122a91, afce773317, 78 focused PASS; factual votes/P&L unchanged, hypothetical money unavailable without signed close publication. | View is read only; no new hypotheses or writes on dashboard fetch. Dedicated gate CF publication still pending. |
| Old closure suite called incompatible pre-close or unscheduled authority | b451ef2429, a954851469, 5d633be4a1; 59/103/61 focal; explicit signed close and calendar, no future reconstruction, late input and prior result preserved. | A single daily close authority; exact scheduled window and immutable signed version. Retired orphan recovery CLI byte custody documented separately. |
| Duplicate optional analytical process query, no production users; ETF hash coupled to historical provider | 677b06b883; 5 process observer tests, 49 ETF tests; before/after regression on exact hash. | No uncalled process probe; neutral SHA helper cannot introduce provider authority. |
| Initial migration interruption before historical inventory produced a marker in PAPER_ONLY without custody; retry failed RETIRED_HISTORY_CHANGED | f865ed90b7; exact failing prior test restored; 93 host tests +89 subtests PASS. Recovery only explicit initial migration transition, NO_VERIFICADO/QUIESCE/empty roles/cleanup complete/no prior custody; inventory bound before, exact hash only after real quiescent producer. Reject ordinary retry, altered existing custody and incomplete producer. | No blanket bypass of existing custody; validate producer receipt and lock before new runtime starts. Does not prove physical installation. |
| Legacy-source TP could still compute optional hypothetical diagnostic and write event in live EXIT | 575df981c5; all providers now factual only, 92 focal PASS including liquid/illiquid actual trigger/fill. | No historical optional calculation or write on entry/exit authority; native close handles learning. |
| Duplicate IOL MCP cache reader/writer without production calls or shared budget | 699597133d; 35 focused PASS; one separate preexisting missing ppi_client ancillary case. | Canonical bounded producer only; no duplicate writer or blind cache/environment rename; installed naming migration pending. IOL REST only; no historic provider is reactivated. |
| Stale CI tests imported withdrawn runtime, unrelated fixture or synthetic campaign owner | 35eb4d73a2, a5dc86294c, 96cb78fdae, 26f52f4793, a4b6c9f5c4, ff68c3b91f, 4f8b34d9bd, abeedf2cb1. Focal 154, 23, 45, 45, 47, 22, 21+30; additional historical exact SDK replay 30 PASS, no source edits. | Retire exclusively withdrawn nodes, preserve actual native business, transport, identity, financial economics, custody, codec and writer protections. No blanket deselection/xfail; exact scope in adjacent historical custody receipts. |
| Existing source test retirement registry contains historic path names | e73b90b2ba; registry moved byte-for-byte to historical custody; 20 combined control tests PASS. | Explicit checksum and unchanged semantic registry tests, not an exception for runtime code. |
| Native repo fee freeze/dashboard fixture referenced retired helper | a4b6c9f5c4; 45 focal PASS after reproducing two failures. | Verify actual IOL repo fee owner and withhold counterparty fill, not synthetic bid-as-fill. Native replay/metrics tests retained; inspect orphan offline replay and truth matrix before withdrawal. |

## Prior master pending inventory / status

- P0-A: scoped architectural guard PASS, six added cycle edges resolved; inherited
  dependency debt remains, no claim that architecture is globally clean. Keep
  exact role ownership, no new cycle exceptions, no dynamic route to close evaluator.
- P0-B RED: global retirement guard, active IOL module/env/cache/marker names,
  FI contract/scenario/runtime labels, history/negative fixtures/custody and
  remaining mixed test imports. Current signed schemas and historical receipts
  must not be bulk renamed/deleted. Native IOL name migration plan is proposed
  in continuity evidence, no installed environment proof. Seven residual
  mixed worker tests are not indiscriminately removed (debt_execution,
  family_runtime, fund_execution, lab_runtime, operational_funnel,
  repo_execution, runtime_wiring). Source-only topology is not physical removal.
- P0-C: scheduled daily close and independent PAPER guard focal PASS.
  Gate-specific immutable postclose publication remains OPEN, dashboard must
  deliberately show NO_VERIFICADO instead of computing a number. Exact signed
  profile protocol duplication reviewed; pure import-free fields are sealed
  in v2 receipts, do not deduplicate without versioned compatibility proof.
- P0-D RED: candidate exact collection and full source CI, application/isolated
  historical SDK, control plan, native extension/build/wheel lock, tests,
  browser and artifact parity; no false equivalence from focused tests.
  Do not run Predeploy until integral gates green.
- P0-E HOLD: main/PR remain unchanged; 7-workflow SOURCE_BRIDGE_HOLD source;
  GitHub actual ruleset/protection/environment/exclusive release activation
  not fully attested: three observed rulesets did not target main, protection
  API permission unavailable, environment verification unavailable. No release
  activation. Open PRs #1436–#1453 Dependabot: reviewed individually (18); no
  blind merge/deletion; #1453 broad lock overlaps, workflow major versions and
  Python Docker 3.15 ABI need qualified separate review. #1443 msgpack security
  update remains qualification pending: local pinned pure fallback confirmed,
  no installed runtime safety asserted, wheel lock/bytes and advisory review.
- P1-F NO_VERIFICADO: physical runtime #322 last historical only; collect
  CPU/RAM RSS/PSS/SQLite/latencies/workers/timers and scheduler/monitor evidence
  during comparable phases; no resize, stress test or manual host access.
  Verify exact one-way retirement of old services and factual IOL collector
  cache fields, timer cadence, no duplicate writer, preserve EXIT and FCI,
  A358/A386/Market Watch replacement and Telegram via read-only proof.
- P1-G BLOQUEADO: after source/CI/ownership/protection green, single immutable
  Predeploy and Deploy #323 (check real next number), evidence manifest SHA/tree,
  artifact digest, runtime/DB/API identity, mode & real_orders_sent=0, no real
  order routing, integral all ten family/market scope audit, source freshness,
  T-10, cupos/coverage/identity/readiness, entry/EXIT/MaxHold/EOD and
  estate/cash/fees settlement economics; closed period FCI/ON/caucion/FFR.
  Real browser all menus/submenu, ten details per table, SQL/API comparison,
  historical performance, signals, counterfactual uniqueness and Telegram.
  Replay historical sessions 16/17/18 only if evidence reproducible and pending;
  compare abstention/coverage/fills; verify next actual wheel. Do not resurrect
  retired campaign as a quality gate. Preserve every original checkpoint
  item from #1093/8123595172 and preceding links.

This receipt supplements, never rewrites, the historical audited master.


## Additional scope after intermediate seven collection failures

- b382bd741d: documentation-authority check exposed three unclassified
  evidence documents; registered as EVIDENCE (not operational instructions)
  and normalized custody whitespace; DOC_AUTHORITY GREEN. Lesson: classify
  every new document and anchor immutable receipts without authority.
- 4b594f058a: focused control suite found old test expecting the removed host
  rescue step. Explicit literal HOLD, only actual three operations, exact
  secret admission order, no retired rescue CLI; source-plan digest repinned
  to 262453c78bf68028cd6462860c68e0904010a5047e4bd9b8026ed165b0b31d04.
  Full transition suite 22 PASS/96 subtests; previous aggregate 293 PASS,
  one failing test, 100 subtests (do not report that aggregate as green).
  Lesson: exact control source changes require a verified source-only repin
  without altering partition or authority.
- ad6de14082 / ec755a64e3 / 1c44658022 / 519c8c085a: migrated the seven
  remaining mixed retired-runtime import blockers to native FI/FCI/repo
  evidence, bounded source custody, actual PAPER runtime, family routes and
  factual ledger/funnel. 42/42 integrated focal PASS, no skip; exact functions
  and successors in economic and CI custody artifacts and original Git.
  Renamed four factual test modules to their current native responsibilities.
  The earlier seven collection errors describe the earlier measured tree,
  not the completed focal subset; integrated recollection required.
  Native fund history ancillary cases found old owner/key references; track
  separately, no reactivation of removed cache fields. Root native repo
  fee/dashboard failures had already been corrected in a4b6c9f5c4.
- Native FCI master/holiday tests: migrated from removed evaluator to actual
  native lifecycle reader and PAPER ledger. 36/36 full file PASS; changed
  master denies entry with typed HOLD and no lifecycle event, retains prior
  NAV and knowledge clocks, FCI-only holiday refresh retains factual repo
  data and rotation but rejects the obsolete hypothetical book key.
  Lesson: no prior NAV may launder incompatible identity, and narrow
  collection must not republish the withdrawn analytic cache.

- Historical RCA-custody mismatch reproduced: previous pinned bytes a62f2cab6e68387309c58d705f25fdb0d0f0b64d2523bf9b94538752fad0e48d
  derive exactly from d06b4efdad3a2152be5ed053aaf66b784406a059; current recovered bytes
  3b7830d0823cc4bc0bf8e9d9c5894f66fc15254ac2c689baa50cd344f45c2687 derive exactly from ab6c67e9e39e687c50ce9a6bd265bc96609ae886, an audited append of
  29 lines, zero removed lines; original bytes are an exact prefix and remain
  retrievable at predecessor Git object. This is not an arbitrary rebaseline.
  Only update the one document's verified digest; all other custody entries
  unchanged. Lesson: append source evidence and reconcile digest atomically;
  guard remains fail-closed on any other drift or omitted historical record.

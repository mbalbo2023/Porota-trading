# RC6 — Terminal-incomplete deferred SHADOW custody and independent PAPER promotion

## Physical incident

Deploy V2 #315 (`51172573605-1`), tested candidate `ffb53cd75d677b077bf436c9c47678e8b01c4e55`, product `7a58eec63f81a52c748cf313f1c3de69bfa18028`, exact immutable artifact 17595102009. Predeploy #1653 passed 13,868/13,868 tests, 186 decision replays, 1,098 isolated cases, 53 Chromium routes, zero JS errors. Physical preflight blocked before transition: `DEFERRED_LEARNING_CONTINUITY_BLOCKED`, `transition_started=false`, no candidate FI cancellation and no replacement. Artifact 17595072743 ZIP SHA256 `3cdd29dbef7760eff7aea0623349de7cdddbe5ac3e71017fc9fb36a18efc0d95` checked. Physical predecessor #314 `9140671332ee4199d6aa773f6b9924c7ab8b2ad8`, tree `04ee296f90b8462c69c26b823b82b8b6f306b96e`, attempt `50958002908-1`.

The attempted preflight was 18:21:37 ART, about 82 seconds before the existing deferred replay starts at 18:23 (18:15 source floor + eight-minute cushion). That timing alone does not explain the permanent inability to bridge. One-shot independent physical read-only run `51173934827`, artifact 17596711841, ZIP SHA256 `b2dff40c36bd82e8e8bd317f0453dabd893449a96e9377497775ba248679c39a` checked; cut 18:25:58 ART after the replay window opened. All three predecessor roles running, dashboard healthy, PAPER real orders 0, query-only, no provider requests or host mutations.

| Source | Observed result |
|---|---|
| Exact epoch | `8010134421badeb5a202226be35c6868d8285d7bb7f7185402a8f7c158a8dfd3`, 2026-12-22 |
| Selector planned journal | 627 attempts, 326 COMMITTED, 301 FAILED, first failed seq 22 `PAPER_PLANNED_PREVIOUS_UNRESOLVED` |
| Selector seal | `SEALED`, `complete=false`, `continuity_verified=true`, final sequence 627, SHA `8c17e2f7d6318a4883a6dd299dc2099c0d4b02fbfd939ed23019f8ce0bfd7bdd` |
| Deferred SHADOW journal | 589824 physical bytes, base seq 3, captured=2, processed=0, backlog=2, unresolved seq 6 reason `DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED`; no bridge, 622 plans beyond captured tail |
| Existing worker | Fresh CLOSED `DEFERRED_CLOSE_SEAL_UNVERIFIED` |

The predecessor guard correctly did not falsify missing input evidence, but the host requires successful learning bridge to permit regular PAPER deployment. A sealed incomplete epoch is immutable; waiting or replaying current market data cannot legitimately create the missing cuts. This is an architecture/lifecycle dependency: optional SHADOW evidence was given authority to indefinitely prevent a PAPER release. `UNBRIDGED_EVIDENCE` by itself is not a license to move it. Must distinguish recoverable backlog from proven terminal-incomplete historical evidence. No claim that 301 failed planned cuts equal 301 failed trades, or that exact physical initiating race has been uniquely identified solely from metadata.

## Required corrective contract

- A separate terminal-incomplete custody route is admissible only for an authenticated exact running predecessor in CLOSED, canonical sealed incomplete plan, proven noncommitted attempt and durable unresolved capture, exact source/tree/epoch/session, fixed registry count and bounded private files. No generic override, artificial stopped predecessor, fake complete seal or synthetic requery. Normal transient backlog still blocks, and preopen/open remain fail-closed.
- Preflight is read-only. Preserve original journal, source evidence/selector seal, exact predecessor image and immutable release manifest; custody must be durable, atomic, independently validated, and distinct from completed learning. No deletion; no false bridge, no change to original outcomes, no fabricated learning label. Preserve failure rationale/coordinates and exact hashes. This removes old terminally incomplete evidence from the active deferred lane only after actual verified canonical retirement, not while the original worker is writing.
- A current owner handoff must verify original untouched FI admin plan, native FCI prefix, DB identity, correct real-order guard and canonical stopped predecessor. FI administrative receipt remains one-shot and distinct. Recovery after real failure must preserve durable receipts and never reapply original cancellation. No new schedule, supervisor, direct DB edit or rollback.
- The new worker cannot reinterpret archived incomplete cuts as completed learning or an operational input. New source-bound learning is independent; history stays inspectable and explicitly incomplete. Further deployment must validate retained custody, not silently lose old artifacts.
- Permanent tests for mismatched epochs, tampered journal/seal, transient incomplete states, altered paths/owner, races/locks, clock, non-PAPER mode, torn archive/retirement and replay/receipt repeat. Exact physical runtime and postdeploy SQL/UI certification still required.

Ownership record: #980 comment 7968330763. Diagnostic and RCA #1093 comment 7968330153. This document is not a declaration of deployment or completed SHADOW learning.

## Implementation and local regression (candidate #316)

- Producer: canonical JSON digest equivalent to native tuple/list data; recover only an exact durable original publication when the prior attempt was interrupted. No backfill with current input.
- Consumer: transient STARTED/NO_VERIFICADO does not establish a missed cut; bounded retry of the same token; explicit terminal FAILED and evidenced future gaps remain irrecoverable.
- Custody: require canonical postclose replay floor, authenticated latest CLOSED session, continuous but incomplete seal, actual FAILED terminals, and a durable unresolved capture. Verify original bytes, atomic directory movement and idempotent readback. The predecessor image and manifest stay in offline custody, not active operation.
- Deploy V2: exact physical read-only plan, recheck under canonical lifecycle, durable pending state, retire under existing native writer reservation, custody transfer after retirement outside the database writer reservation, no new start on a failure. Independent Actions validation verifies canonical plan and receipt digests, no bridge/no learning/no orders/no source database writes, exact predecessor custody and preserved image. No blind repeat of the FI cancellation.
- Local integrated regression: 181 collected/executed, all PASS, focused on the 9 tests modules covering Actions host, rootless host, terminal-incomplete custody, deferred activation/learning/deploy continuity, planned schedule, PAPER selector owner and real SQLite FI administrative host integration. This is not CI or physical certification.

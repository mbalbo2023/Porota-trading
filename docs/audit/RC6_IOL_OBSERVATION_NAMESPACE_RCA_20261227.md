# IOL factual observation namespace and clock custody

Status: DESARROLLADO / local source only. Installed environment, historical byte custody on the host, CI and runtime remain NO_VERIFICADO. No external request, actual order, host mutation, deploy or predeploy was performed.

## Error / RCA

The factual bounded IOL writer and read-only consumers shared retired experimental names across module, environment, cache, checkpoint, rotation and marker boundaries. A mixed release could select an alternate cache or renew older bytes. Separately the progress producer counted duplicate keys by last-row-wins, and its cycle clock could appear current even though a reinstall had retained previous observations and their original timestamps.

## Fix

The canonical writer and its readers now use one neutral namespace. Retired environment names and old active files are hard blockers, never fallback aliases. Metadata and previous-publication reuse require the current mode; historical bytes do not confer new publication credit. Explicit distinct read-only cache configuration remains supported but cannot split the writer. Provider timestamps are preserved. Ambiguous duplicated keys are excluded. Cumulative cursor completion is separate from generation-bound observations with valid source identity and clock order. A generation change cannot renew older captures.

PAPER uses a local fail-closed capacity report (same previous IOL fingerprint), protecting but never reading retired path coordinates. Native gateway's existing 5-second exit-depth reservation cadence is independent of the retired experimental controller.

## Permanent guards / tests

Tests cover old configuration, old-file blockers, hardlinked and alternate writer paths, rejection of old producer marker, rejection of copied legacy payload, exact scheduled scope, duplicate and missing keys, provider/capture/generation clock ordering, same-package reinstall cursor continuity without old generation credit, native scanner rejection of legacy reports, and independent fail-closed PAPER capacity.

The predecessor validator tests (Git blob `ccca54d7375791f7d14f314a26563491e0e02a9c`, SHA256 `13503d89688b57ca51938957220fcebe38a622498b49fac47ad0d1b4d6c09b0e`, base `4049a7123887e1239444b305ab11dbbfbb05b9f6`) are preserved historically by Git identity. Their current source regressions target the actual native factual publication rather than reintroduce the removed validation worker.

## Lesson

A filename or publication timestamp cannot confer market freshness, identity or operational authority. Migrations need one producer, exact source and provider clock custody, and a negative regression at each transition boundary. A transport success marker is not proof of runtime behavior. The physical transition must still establish exact installed configuration, drained source ownership, original bytes and digest, immutable historical custody, and a cold new namespace prior to the single final deploy.

## Full-universe evidence contract and native calendar

The new full-universe receipt is v2. It writes neutral factual/complementary status labels, one contract-readiness counter (the redundant former counter removed), and PAPER-only safety. The v1 export survives only at the read-only A420 decode boundary with exact duplicate-counter validation, historical source variant, original receipt digest and no readiness authority. No database statuses or historical receipt bytes were rewritten. The read-only rollup now verifies the actual scanner counters from each producer row instead of rejecting the actual source shape or ignoring unknown counters.

MCP inventory outputs use observation-only mode and remain MCP transport receipts, never converted to current REST authority. The native FCI regression now checks the actual release policy's 14:00 cutoff and closed/unknown audited calendar, not the removed experimental worker's 15:00 cutoff. This is a test correction to the existing native policy; no scheduling policy was changed.

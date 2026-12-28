# RC6 #323 — Current PAPER deployment requires the native IOL provider

Base source: 80efa245862896854c6a73d57c6ed05ec75b518b.
Source-only, offhost, no deployment or physical proof.

## ERROR → RCA
The new runtime environment builder explicitly requires IOL REST, but
the new topology verifier and Actions receipt boundary previously
accepted omitted, invalid or retired market-provider metadata. The
physical probe itself still had an old-provider fallback; this could
omit the IOL singleton gateway, linked scanner/EXIT, active selector and
FI signer checks if such a document arrived at postflight. The existing
old-shaped synthetic fixture even exercised the current receipt path
without those postflight obligations. No evidence establishes a live
violation; the error is reproduced directly at the two verifier seams.

## FIX → GUARD
- Reject any non-IOL identity, including missing, at container/current
  topology role validation and postflight entry, before inspecting the
  containers. Require explicit provider at the independent Actions
  physical receipt boundary.
- The current runtime probe accepts only explicit IOL REST before
  opening SQLite. Remove alternate provider guard/probe and unnecessary
  historical FI model fallback from this active path. Preserve exact
  predecessor receipt parsing for retirement and offline verification.
- Preserve the native route checks, SQLite read-only/query-only,
  real-order guard, signer identity, selector ownership and resources.
  Retain preexisting protections, especially no entry authority for
  measurement facts, no orders, and strict per-instrument admission.
- Converted the stale postflight zero-qualified fixture to a real native
  IOL contract: singleton owner, all eight child roles, source/signer
  coordinates, current selector receipt and resource probes. Keep the
  delayed startup and bounded-timeout assertions. The download test now
  also requires native inventory, isolated replay and source-evidence
  refresh, not a provider omission to skip those operations.

## TEST → EVIDENCE
Two new parameterized caller-level regressions reproduce eight failing
subtests on the base. On the corrected source, the native rootless
transport, Actions transport, runtime controller, 24x7 deploy and
two-role runtime retirement suites pass. JUnit recorded in private
continuity evidence. This is source-only, not runtime or artifact proof.

Lesson: provider identity must be enforced across generator, physical
verification and independent receipt acceptance. A green status must
not implicitly select a less restrictive inherited contract.

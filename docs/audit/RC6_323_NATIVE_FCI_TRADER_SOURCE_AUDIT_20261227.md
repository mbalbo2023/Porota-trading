# RC6 #323 — bounded first-page native FCI source audit

State: **DESARROLLADO / OFFHOST** in the later successor staging tree; no
runtime, actual trading session, or image qualification. Actual native
data and the dashboard's browser same-cut inspection remain pending.

RCA: the initial bounded positions/currency/capacity audit did not inspect
native fund lifecycle arithmetic, and a copied producer value is not an
independent check. A separate query-only shared-cut SQL pass now selects
the first ten active and first ten redeemed FCI roots, exact page order,
bounded at 256 events per cycle and 32KiB JSON per event. It independently
checks native entry scope, monotonic event sequence/clock, parent cash sum,
allocation units, fees and residual, matching allocation NAV, mark date,
redemption units, cash rounding and realized result, and compares to the
actual dashboard lifecycle producer. No raw fund names/amounts/IDs are
published, no provider calls or writes. Legacy cycles are counted but
not certified under native contract. A known contradiction cannot be
masked by another cycle's absent input; inconsistent nested proof blocks
the existing postflight consumer. Missing or legacy rows remain explicitly
NO_VERIFICADO, and full FCI and universal SQL state remain NO_VERIFICADO.

Independent review reproduced four additional RED cases: unequal applied
and settled NAV; producer exceeded bounded payload; known native wrong
currency plus missing later events; valid 23-decimal residual rejected.
Fix-forward verifies native opening scope before identifying a contradiction
(including distinguishing completely absent/legacy history), independently
compares marks and dates, skips unbounded producer input, uses bounded
wide decimal context and verifies query-only/transaction before and after.
Producer errors for missing external calendar/class evidence remain
unknown unless a persisted contradiction was independently measured.

Evidence (workspace XML files):
- fci-trader-source-red.xml: original missing implementation RED.
- fci-trader-source-review-red.xml: 4/4 additional expected RED.
- fci-trader-source-review-green.xml: 4/4 corrected GREEN.
- fci-trader-source-final.xml: 14 synthetic cases, all passed.
- fci-trader-source-native-offhost.xml: 1 real native writer and actual
  lifecycle producer synthetic-data test under local user+network namespace
  (unshare -Urn), passed; **not** release image qualification.
- fci-trader-source-integration.xml: 6 focused consumer tests passed, including
  forged nested proof, known RED, absent safety, bounded partial receipt and
  actual source probe. No blanket exclusion introduced. Existing native
  image module remains in that explicit gate.

Limit: only default first pages; full historical ledger, alternate filters,
market freshness, same-cut DOM values, exact actual IOL receipts, installed
runtime/physical integer zero and release image all still require evidence.
Do not treat accepted partial audit as integral GO.

### Final independent consumer review

Two additional RED→GREEN regressions preserve measured blocked counts
when the last snapshot query errors, and refuse OBSERVED for an empty
intermediate event that skipped producer comparison. The reviewed
native+synthetic focal suite passed 17 cases in a local isolated namespace.
The shared monotonic deadline now bounds Python cycle/row iteration and
pre-producer admission as well as SQLite progress checks; a later producer
return cannot certify observation after expiry, and the external probe
process timeout remains the outer bound. Six additional focused consumer
and exhausted-budget tests passed. No raw values, remote data, or
physical runtime evidence were used.

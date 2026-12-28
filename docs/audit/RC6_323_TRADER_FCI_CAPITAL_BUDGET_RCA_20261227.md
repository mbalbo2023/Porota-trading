# #323 — automatic ARS FCI capital retained until actual payment (OFFHOST)

State: DESARROLLADO, local focused tests. Base
`525d430f89886a4ed673c994597a36275c9f9814`. Scope only new helper/test/RCA.
No hosted/production database, provider request, credential or order.
PAPER/SIMULATION only. Existing outer Trader audit must establish integer
`real_orders_sent=0` and a query-only transaction before the helper is called.

## RCA → guard

The existing native FCI source check is limited to ten active and ten
redeemed histories, evaluating lifecycle/NAV arithmetic. It cannot establish
the total current capital reserved under the release treasury cap. A
historical recalculation applying today's soft stop to a past capital base is
informational, not present-day budget evidence. The current UI
`views_risk._reserved_funds` and `_fund_budget` are the actual comparison
target, not a second renderer, independent worker or re-run financial gate.

* Scope is every automatic ARS FCI subscription identified by the exact
  release `paper-fci-parking:v1:` prefix, the same scope as
  `portfolio_capacity` and the dashboard risk producer. Manual/nonautomatic
  FCI are outside this specific allocation policy; no universal FCI
  statement is made. A wrong-family/currency automated root or orphan
  automated event is contradictory. Whole active population up to
  MAX_OPEN_PER_FAMILY=32, not first page. Beyond the bound or on deadline,
  unknown; a verified partial lower bound can still demonstrate a breach.
* Independent SQL selects only possible unpaid roots, including future
  payment and corrupt/missing opening/payment. Historical completed roots
  may be excluded only using a single negative subscription debit and a
  positive paid REDEEMED event matching the parent payment clock, with
  redemption requested and no duplicate opening/payment. This is minimal
  recorded-payment evidence, not an audit of historical NAV/lots/cash
  settlement economics. For selected roots, inspect bounded event
  coordinates/amounts/clocks/parent state and original debit. Only a
  positive recorded payment at or before the cut releases principal;
  SUBSCRIBE_REQUESTED/PENDING/NAV_APPLIED, SETTLED/NAV_MARKED and
  REDEEM_REQUESTED remain pending, held and redeeming reserve respectively.
  Do not substitute a valuation, count requested redemption as cash, invent
  missing principal or scan full historical NAV JSON. Bound candidate
  roots, per-cycle rows, amounts/clocks and detail sizes before actual
  producer invocation. Outer SQLite progress handler provides common SQL
  deadline; helper also enforces monotonic cut.
* Read exact current ART calendar day ARS DailyRisk row. Require finite
  positive baseline, valid hard/recorded loss arithmetic, explicit dated
  evaluation no later than cut and fresh within dashboard default 180 s,
  READY or LATCHED baseline (not admission authority). Missing, old/STALE,
  future, ambiguous or STALE_MARKS gives NO_VERIFICADO, even if UI could
  render a dated historical informational projection. Compare measured
  environment release policy IOL_REST, ARS_CLASSIC_T0_REVIEW_V1,
  soft stop 2.0%, hard stop 2.5%, maximum FCI share 0.50. No default or
  reconstruction from old allocation. Compute exactly base * 2/100 then
  *0.5 = 1% of current base. At ceiling is not above; no new headroom
  implied. Above ceiling BLOQUEADO even if a producer is unavailable;
  separate from source contradiction/producer mismatch. No actual
  deployed baseline or reserve amount is claimed.
* Invoke actual `_reserved_funds(projection)` on the exact same read-only
  transaction/cut. Compare exact per-phase amounts, aggregate count,
  principal, currency and cut without exposing raw amounts. Invoke
  `_fund_budget(projection, published_principal)` on the actual producer
  principal, as the UI does; independently compare baseline/clock, soft,
  risk budget, percentage and maximum/ceiling. Do not manufacture a budget
  if the UI could not produce principal. Decimal arithmetic (fixed bound,
  exact cap, runtime Decimal display context for repeating quotient).
  A mismatch and a known above-cap reserve remain separate classifications.
  Receipt contains no IDs, prices, amounts or private payload/error text,
  only fixed schema/state strings and aggregate counts; strict validator
  accepts bounded OBSERVED/NO_VERIFICADO structure, never RED or an
  admission claim.

## Evidence (local)

TDD RED new helper missing (four targeted behavior tests failed, no errors/
skips): `/tmp/rc6-323-fci-budget-red.xml`, SHA256
`101852623ab33bfea51c50e82342fe5870af3bf26da31a64d99f0f00e0e954c6`.
GREEN final changed-module tests 22/22, 0 skipped/errors/failures:
`/tmp/rc6-323-fci-budget-green-exact.xml`, SHA256
`e7b1a054c7f9102310e362a8eb78da895b7e22a90e1a9295e33c31465759b3a0`.
Reuse existing synthetic lifecycle fixture rows with legacy details for
bounded principal comparisons; no new native NAV lifecycle repetition.
Tests cover unpaid future payment, all three phases, actual payment release,
all 14 active beyond first page, 32 bound, stale/old/missing baseline,
known source contradiction, measured over ceiling with producer unavailable
or partial lower bound, producer drift including wrong published principal,
empty versus unknown, strict receipt, repeating Decimal ratio, orphan, and
deadline/snapshot. No unrelated suites repeated.

## Exact shared SQL audit integration (owner action; not edited here)

Add a distinct check name `automatic_ars_fci_capital_budget` to the shared
outer audit's CHECK_NAMES, not a replacement for native FCI lifecycle pages.
Call `scripts.rc6_trader_fci_budget_audit.audit_fci_budget(projection,
deadline=deadline)` from the existing bounded same-cut query-only outer
transaction, AFTER outer integer-zero PAPER observer safety; do not open a
new DB/transaction, reset deadline or invoke provider/gates. The wrapper
returns `{"state": proof["state"], "fci_budget": proof}`. Preserve known
BLOQUEADO from the helper before outer Store error/transaction-missing
postconditions can turn it into unknown; the proof records source red,
producer mismatch and over-ceiling separately. If outer snapshot drops
later, retain only known independent contradiction/over-ceiling as fixed
red reason (no OBSERVED parity), invalidate nonred nested details. Preserve
a fixed distinct aggregate reason for over-ceiling (including lower bound),
source contradiction or projection mismatch, never relabel the measured
ceiling breach itself as a projection contradiction. For nested nonred
proof, require exact keys `{"state","fci_budget"}`, state matches helper
proof, `acceptable_fci_budget(proof)` true, and query-only/snapshot true; if
snapshot unavailable return the established fixed outer unknown shape.
Outer consumer must require real integer zero, query_only, snapshot and
source SHA/tree as with native_fci; include new check in all-observed
calculation. Update shared guard/consumer/outer tests and explicitly retain
full lifecycle/browser/financial-admission gaps. No addendum may be used as
release, order or financial admission authority. This helper is intentionally
not wired until the integration owner performs these changes.

Raw helper SHA256
`58092edc09a6b1bae11220a9ba663959ea256f6cb8552b31a46bf32695666593`.
Actual runtime, current dated baseline, reserved capital, budget compliance
and hosted deploy/audit remain NO_VERIFICADO pending the integrated same-cut
execution on the droplet; no local fixture licenses a live claim.

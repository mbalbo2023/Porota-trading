# RC6 #323 — factual fixed-income candidate receipts

Scope: source-only development from authenticated base
`4049a7123887e1239444b305ab11dbbfbb05b9f6`. No host, provider, deployment,
Predeploy, Promote, account mutation, or live market access. Existing
`SOURCE_BRIDGE_HOLD` remains.

## RCA and fix-forward

- **Error:** the native debt model priced three alternative exit shocks on
  every successful observed candidate despite admission consuming none of
  their results. The nested receipt also described a modeled proposal as OPEN
  and a synthetic buy as an event.
- **Root cause:** the native deterministic liquidity calculations inherited
  historical receipt vocabulary and a diagnostic ladder from the former
  evaluator; the v1 parity assertion required the entire old receipt instead
  of separating durable economic facts from diagnostic projections.
- **Fix:** candidate schema `rc6.fi-observed-entry-candidate.v2` and input
  schema `rc6.fi-native-iol-intraday-input.v2` identify new factual
  receipts. The live liquidity path calculates only its observed inputs,
  lot, entry costs and risk-relevant facts. It emits an entry candidate,
  not a fill or execution authority. No alternative outcome is calculated.
  All reviewed-lot, clock, spread, depth, budget, session, exact identity,
  and native exit gates remain. The separately pinned issuer/OOS risk
  route still binds edge, downside, and maturity/market-exit checks; it
  is imported only if a manifest pin is provided. There is no weakened
  admission in the name of removing obsolete diagnostics.
- **Custody:** the three synthetic AL30, YMCJO and S29E7 receipt bytes
  reproduced at the base SHA are stored separately as
  `RC6_323_FI_V1_SYNTHETIC_*.json`, each matching its pre-existing SHA
  assertion. The actual dated source assets and the economic policy
  digest used by existing open-position plans are not rewritten. New
  reason codes are `FI_MODEL_*`. Pinned dated receipt blockers are read
  through a finite explicit archival mapping: raw records and digests
  retain their original values, neutral output retains the conflict and
  chronology. Unknown archival reasons fail closed at the verified
  archive read. The exact dated fee/model policy preimage strings remain
  compatibility identifiers, not runtime dependencies.
- **Permanent regression:** assert both version-specific economic
  policy hashes, preserve three exact old synthetic case digests, compare
  all factual candidate fields to the old projection after explicitly
  removing the diagnostic ladder, and assert the legacy quantity-policy
  candidate prices exactly one entry (not alternative exit legs).
  Independently assert that a prior hypothetical status is rejected by
  the reviewed risk adapter, native unpinned routing does not import that
  evaluator, the entire finite dated blocker set maps without modifying
  stored values, and a newly pinned unknown code fails closed.
- **Lesson:** freeze policy digests and historical receipts independently
  of live output schemas. A proof of old-output byte parity must not
  force continued calculation of unused hypothetical outcomes. An old
  receipt, risk result, or compatibility literal cannot itself authorize
  entry. Schema changes fail closed on stale pre-admission receipts;
  existing position exits retain their economic policy SHA.

## Evidence and limitations

Local focused verification: 324 tests passed with the two known dashboard
consumer tests excluded pending their cooperating owner's label and blocker
projection migration. The test selection spans native debt models, risk
adapter, input producer, issuer, dated terms, exact archive generation,
reference routing, signed entry/exit lifecycle, IOL catalog and nominal
identity controls, capacity binding, and architecture imports.
After adding the unknown-pinned-reason blocker, the affected five archive and
receipt tests were rerun successfully. The first run found one stale removed
DTO reference in an existing test
and differing archive/live reason expectations; the fix targets these
tests without changing pinned history or actual risk predicates.

Result: source-only development and verification, not remote CI,
artifact, physical runtime, deployed state, or externally audited
provider readiness. The coordinated integrator must rerun dashboard
consumers and reconcile the retirement inventory, exact historical
custody, and artifact fixture inclusion before claiming candidate GO.

# EXIT envelope: physical supervision capacity (offline proposal)

**No product code or service edits.** The existing 5-second critical deadline (12 traversals per minute), configured book expiry and final EXIT admission proof are not relaxed. All recommendation inputs in tests are synthetic, the code never invokes a provider, DB, order route or deployment. `entry_authority=False` under every outcome.

## Observed historical evidence

`exit-rca-50713766769.zip` SHA256 `7f61cc1f0ef3d06b86057f6b39abefc36afb9bbe830b994d8bf9075b13e68694`, source SHA `23486e72...`, deployment SHA `83012fb...`, read-only provider calls=0/host mutations=0. Reproduced via `python descriptive.py ../exit-rca-50713766769.zip`.

| RCA | Decision receipts | Distinct degraded round receipts |
|---|---:|---:|
| Deadline alone (>5s, zero failed reads, every book verified) | 258 | 206 |
| Failed reads and coverage mismatch | 60 | 50 |
| Deadline + failures + mismatch | 20 | 16 |
| Other readiness predicate unresolved | 15 | 12 |
| Total | 353 | 284 |

318 futures HOLD +35 spot BUY blocked. 284 unique degraded receipts are **not all rounds**, every `budget_round=NO_VERIFICADO`. The sample cannot show overall failure rate, current budget, maximum safe portfolio or causal counterfactual trades. Event counts: 1,572 local RATE_HOLD, 453 stale FI books, 142 HTTP errors, 84 read deadlines, 29 FI exit asset expired, 1 SQLite busy. Events temporally cooccur, not one-to-one links with decisions; event write may fail. No provider-wide quota or HTTP429 inference from RATE_HOLD.

## Recommendation model

1. Owner exports the current rate, actual attempts in rolling minute, current pacing and first-call wait, actual policy/identity fingerprints and independent non-EXIT protected reservations, exact uncached physical worst cost per position (asset+depth=2 per existing `ROLE_ENDPOINTS`, must include any actual retry/extra call if applicable; no reliance on cache), independent other protected control reads. None can be assumed or invented. No hardcoded 120 requests/min. `rc6_iol_market_gateway.exit_wire_demand/scanner_exit_budget/_wire_reserves` and `RateGovernor.snapshot` already implement these current measurements; avoid another provider governor. Do not double-subtract EXIT: prospective demand replaces current EXIT reservation in calculation, not permission to reduce it in runtime. If evidence missing, no recommendation.
2. Conservative wire ceiling = minimum of sustained whole-minute allowance / (12 × worst per-position calls), rolling room / worst calls, and paced whole calls within 5s / worst calls. The latter counts a full interval per physical call plus initial wait and does not assume old attempts will expire during the intended traversal. This may understate actual schedulable throughput; not a provider capacity claim. Protected non-EXIT and control reads cannot be borrowed. Empty portfolio still preserves owner control reservations. Rate backoff or changed config/owner invalidates previous inference.
3. Time ceiling is a **tested exact portfolio size**, not floor(5/average per instrument), regression on degraded samples, or scaling based on p95. Require complete, contemporaneous exact scope series with no omitted rounds (12 observed traversals spans the existing rolling minute), each <=5s, no failure, same scope incl. position version before/after, owner/generation/config and auth/circuit valid, exact matching persisted local receipt for each book, no duplicates, current min expiry from source/receive timestamps plus existing policy book max age, heartbeat not expired. Readiness also requires global supervisor operational and all EXIT intents accounted. A hypothetical expansion's authorized read-only *service rehearsal* is separately marked; it cannot stand in for actual live ledger coverage. If no exact demonstrated expansion, no new candidate recommendation. If actual occupied scope exceeds wire cap, safety status EXISTING_CAPACITY_BREACH; no certified smaller subset or automatic liquidation recommendation, preserve exits.
4. `max_supervisable` is min(wire cap, exact time-tested portfolio count), only for matching scope. It is a diagnostic envelope, not a portfolio-wide transferable limit across different compositions. Candidate revalidation in production must use the unchanged canonical `bv_paper_runtime._collect_iol_exit_round` and `bm_exit_supervisor.admission_at_snapshot` under lock, along with risk, cash, readiness, emergency, sectors, contractual/market gates. Do not write any fake READY proof for a rehearsal. At every commit, partial exit/state change, rate/circuit/session change, or expiry, re-evaluate. Keep exit priority even if new entries blocked. The existing gate already independently checks all OPEN spot and future EXIT intents. No source call from PoC.
5. A3 DLR has independent sequenced venue feed and its own exact evidence (`rc6_futures_visor.book_clock_error`, source/clock/security/sequence, `be_paper_engine` future gate). Candidate A3 does not add IOL book-demand; requires its own exact prospective A3 proof/clock/supervisor PLUS existing global supervisor, actual IOL evidence and intact EXIT policy. No bypass of global gate or rate circuit. A3 exact-proof booleans in this PoC are synthetic inputs, not an adapter implementing A3 source authentication.

## Reproduction and outcome

```bash
cd exit_envelope_poc
python -m unittest -v
python descriptive.py ../exit-rca-50713766769.zip
```

14 tests, all pass. Fixture rate75/min, protected non-EXIT10/min, two extra protected control reads, used12, pacing0.5s/current wait0; cost2/round per position and 5s cadence -> rate ceiling2. Actual position1 proved; complete prospective series for actual1+hypothetical1 proves max2 only for that exact composition. If missing rehearsal, max certified existing1, recommendation false. One microsecond past deadline with all books rejects; failed, stale, forged expiry, partial, scope/version changed, owner/circuit changed, missing rounds, reduced budget and independent A3 but global unhealthy all reject.

## Scope limits

The minute-complete evidence criterion is a deliberately conservative proposal for the existing rolling rate window, **not** a requirement newly imposed in production. A real integration must measure whether a minute-scale exact prospective rehearsal is practical and whether it causes entry starvation; any adapted window must come from verified owner service/rolling contract without widening 5s or expiry. Actual proof receipts must be authenticated/pinned and bound to genuine owner readers, not booleans supplied by strategy; this small PoC is not a proof adapter. Its prospective rehearse refs must remain separate from ledger IDs and proof digest. It models no flow concurrency, price, return, settlement, or capital, and no provider budget increase. Do not use this unmeasured proposal for live candidate admission. Tests are offline synthetic, no runtime validation.

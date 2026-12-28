# RC6 #323 — exact neutral native SQLite index transition

**EVIDENCE. LOCAL SOURCE ONLY.** Base 69b9d46fb77df5004ea7fd50d5cc1be5e43f2a11. No physical DB, disk reserve, drain, deploy authority or installed state verified.

## ERROR → RCA

Five performance index identities retained obsolete names despite being required by current PAPER readers. They are actual schema structures, not disposable history. Merely renaming the Python strings would break explicit INDEXED BY reads on the installed DB; creating duplicates at ordinary startup risks unmeasured disk use and provider/PAPER contention. A writable_schema shortcut could corrupt the database.

## FIX → GUARD

Single storage owner rc6_sqlite_index_contract.py declares exact old-to-neutral index definitions. No key/column expression, collation, direction or query predicate changed:

| Existing exact index | Neutral index | Table / expression |
| --- | --- | --- |
| idx_shadow_snapshot_observed_jd | idx_rc6_market_snapshot_observed_jd | market_snapshots(julianday(observed_at),id) |
| idx_shadow_event_type_at_jd | idx_rc6_paper_event_type_at_jd | paper_events(event_type,julianday(event_at)) |
| idx_shadow_catalog_order | idx_rc6_catalog_contract_order | financial_instrument_catalog(instrument_type,market,currency,ticker,settlement,status,capability) |
| idx_shadow_intraday_event_jd | idx_rc6_intraday_event_jd | ppi_intraday_points(julianday(event_at) DESC) |
| idx_shadow_candidate_evaluated_jd | idx_rc6_scalping_candidate_evaluated_jd | scalping_candidates(julianday(evaluated_at),id) |

- PAPER, catalog, intraday source initializers now share the schema owner. Existing DB checked read-only before initialization, including READY child; any exact obsolete or populated missing index blocks normal startup. Only fresh/empty tables may create native indexes automatically. Canonical existing indexes are verified by exact SQLite schema identity, full normalized DDL, index_xinfo key shape and EXPLAIN SEARCH.
- All explicit hints updated together (preopen, dashboard capacity/projection/trading, postdeploy dashboard audit, Market Watch read-only); historical names survive solely in exact migration identities/negative fixtures, guarded against out-of-scope use.
- Lower-level execute_exact_index_transition checks an exact measured plan hash and mandatory external authorization callback; rechecks after BEGIN IMMEDIATE, creates/verifies neutral index before dropping only the exact matched obsolete index. Supports exact duplicate/idempotent states and populated missing indexes only with explicit review. Mismatch or drift fails closed; transaction failure leaves previous schema intact (not a deployment rollback). No table/row DROP, data mutation, VACUUM, writable_schema or generic deletion. No host integration or CLI issues authorization.

## Physical transition remains BLOCKED / NO_VERIFICADO

Trusted Deploy #323 integration must independently prove exclusive deploy mutex, actual old and new worker/readers drained, exact installed DB path/inode/writer identity, original table and index definitions, and measured available disk with an adequate reserve for simultaneous old/new index pages and transaction/WAL growth. The read-only inventory reports schema, page count/size/freelist, exact file identity and optional dbstat old index bytes; unavailable measurements or unexpected definitions require further evidence, not assumed capacity. Review populated missing-index construction cost on a verified representative copy when needed. The external authorization validator must bind this exact plan, candidate identity and actual physical constraints. No such trusted host validator is included here. Do not start new runtime until the one authorized schema transition is completed and independently checked. If no reserve or drain verified, remain HOLD, no resize, no rollback or runtime attempt.

## TEST → EVIDENCE

92/92 focused offhost tests PASS: fresh real native schema, all five populated legacy indexes, byte/data unchanged in denied startup, exact duplicates/idempotence, plan/schema drift and old/new definition mismatch blocked, late index query-plan fault aborts atomic transaction without changing prior indexes or rows, guard rejection of out-of-scope transition executor, and current affected SQLite query plans/dashboards/receipt tests. Static architecture and counterfactual authority guards PASS on isolated source. Lexical recheck 1,353 references / 320 paths REVIEW_REQUIRED; no custody errors. All 38 former index lexical hits from the earlier source cut removed outside exact new transition/fixture custody. No clean CI or deployed status inferred.

**Lesson:** indexes are operational resources even when their former names are obsolete. Separate immutable old-identity migration data from the runtime schema contract; revalidate exact DDL and actual query plans. Build/drop only after independent physical reserve, exclusive drain and exact candidate custody; never hide a schema rebuild in app startup. Permanent negative regressions must protect both data and the execution plan.

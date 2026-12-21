# POROTA RC6 — Source/algorithm RCA, family contract matrix (candidate aec0e58657036cc5f0af1c72e2f3b9c7c9403d8b)

READ_ONLY, no provider/network calls, no candidate edits by this workstream. Runtime evidence: `wheel-audit-50706805711.zip`, `wheel-complement-50707414980.zip`, `family-rca-shadow-50709945157.zip`, `fine-rca-50712237114.zip`. 16 Dec = older SHA, 17–18 = release measured by runtime artifacts. Counts are per-turn/decision, not unique trades or provider wire requests. New patches are isolated proposals against the candidate and require main integration, CI/deploy runtime verification.

## Flow

```mermaid
flowchart TD
    A[PPI exact family identity + contract bridge] --> B[Readiness per exact instrument; fail closed]
    C[IOL REST/WS complementary evidence] --> B
    D[A3 native futures + BYMA/CAFCI reference] --> B
    B --> E[Planner: measured budget, observed coverage, protected EXIT and fair turns]
    E --> F[Gateway owner: role, scope, session, rate, priority]
    F --> G[Asset metadata + REST quote + exact WS trade + depth]
    G --> H[Equity/ETF/option/fixed-income signal]
    B --> I[A3 visor → sequence, anchor, live snapshot → DLR signal]
    B --> J[Repo verified tenor book → reserve/sweep; FCI exact class NAV → allocation/redemption]
    H --> K[Shared PAPER risk/cash/concentration/EXIT: locked recheck]
    I --> K
    J --> K
    K --> L[Simulated lifecycle / ledger → reconciled metrics]
    G --> M[SHADOW observations and experiments, labeled cohorts]
    I --> M
    J --> M
    M --> N[Analysis, never entry authorization]
```

## Source, strategy, lifecycle; genuine defects vs evidence

| Family | Contract/source/algorithm route | Measured family-specific gate | Action (no relaxation) |
|---|---|---|---|
| ACCIONES | `rc6_iol_market_data.py` exact IOL spot 5-part source; PPI identity authoritative, ARS/USD venue must match native metadata. `be_paper_engine._signal_at` SMA3/SMA8 momentum + spread score, native temporal spacing then cash, risk/EXIT. | 17–18 2,769 reads, 2,439 fresh pairs, 1,100 entry evaluations, 2 PAPER opens. 394 observation without signal budget; 193 WS/REST mismatches; 152 EXIT unavailable, 125 event spacing. | #1415 fair coverage/reserved EXIT, preserve real temporal signal; record price/quantity/clock mismatch diagnostic, trace DEGRADED EXIT. |
| CEDEARS | Same spot route + exact dollar venue link, underlying US opening, no inference from suffix; same native equity signal. | 4,832 reads/4,111 fresh/1,673 entry evals; 1 scanner open plus 1 scalping open in ledger (18th). US_PREOPEN 701, 357 native dollar venue unverified, 208 match, 172 EXIT. | Same fairness, no forcing US preopen or generic USD. Verify absent/contradictory venue links against authentic native source. |
| ETF local | Only exact MERV variant; asset lot, quantity constraints, REST quote/depth lots; explicit versioned PAPER cost model `rc6_etf_native_paper_model.py`, never infer account fees. | 45 reads/0 fresh, all 45 quantity terms unmodeled. | Candidate aec0e58 models exact cash vs quantity terms with evidence; retain unknown identity/fees/constraints fail-closed. |
| BONOS | `rc6_fixed_income_iol_evidence.py` exact VN contract and books, independent native exit sale witness; `rc6_fixed_income_paper_strategy.py` dedicated debt model incl terms/cost/cashflow; not equity strategy. | 3,076/2,318/687, 33 simulated opens. 288 stale, 278 sovereign concentration, 208 no trade, 185 mismatch. Ledger net losses despite fills. | #1415 unify monetary/risk/cost assumptions; separate genuine missing source from binding sovereign concentration. Prefer evidence of liquidity/economics not more fills. |
| LETRAS | Same FI source/nominal, unique maturity cashflow and permitted execution/exit route (`native_maturity_quantity`). | 1,116/894/256, 13 opens. 99 stale, 96 sovereign concentration, 77 infeasible; 34 missing schedule, 13 unverified CER payment. | Scope exact dated reference/maturity evidence, no fabricate CER, coupon or payments; protect economic model. |
| OBLIGACIONES | FI source plus issuer sector/terms, USD currency/venue observed; lifecycle cashflow/market sale at checked authority. | 2,945/1,744/164, 40 opens; 583 stale, 409 absent, 179 infeasible, 86 dollar venue, 71 match. 1 specialized decision verification fail needs locked detail. | Source readiness by issuer and currency, patch causal trace, audit relevant strategy costs/risk, no loosening concentration. |
| OPCIONES | Exact option premium `OPCIONES/BYMA/ARS/INMEDIATA`, WS subscription T1 is transport only; REST premium T0. Exact unique READY underlying ACCION/CEDEAR ARS immediate; T1 underlying is SHADOW trend only. `evaluate_option_entry`: 8 causal underlying points spaced, CALL/PUT momentum, strike/expiry, depth, premium, spread then shared gates. | 135 reads/28 fresh/28 evaluation/0 opens (17–18). 168 mismatch total 16–18: all six clocks, no WS event arrives during REST request (all after_trade==before_trade and after_received<started). REST medians 143/131/120ms; prior WS receipt lag median 60.8/59.7/52.2s, WS transport median 2.67/2.91/17.04s. No equality of price vs shares evidence retained. | Do not fake a matching trade or choose T1 premium. Patch `trade_match_trace.diff` records bounded bookend fields; future timing follow-up can correlate continuous WS/subscriptions/market events. |
| FUTUROS | `rc6_futures_visor.py` only reviewed A3 DLR series; sequenced full positive book with session/anchor, per-symbol latest exact snapshot; independent A3 input and `futures-dlr-paper-v1`; locked shared EXIT risk/future lifecycle, time/margin/notional. | 570 EXIT/supervision holds 16–18; 444 reader unavailable = 318 DEGRADED+124 WAITING_MARKET+2 ERROR. 260 book unverified, generic historic reason cannot distinguish stale/superseded. A3 10–15, global GO/reader only from 10:30; 4 offline tests prove early no BUY authorization, not error. | `future_source_trace.diff` latest exact same predicate one lock; reason plus safe public receipt clocks/seq, no session/token/frame. Investigate DEGRADED reader from persisted reader_detail; #305 proof guard remains. |
| CAUCIONES | IOL REST `get_caucion_terms` then exact verified tenor `get_caucion_rate`; rate/amount positive, side, dates/maturity, first-level conflict checks; `rc6_caucion_repo_book` exact authority, `di_caucion_cash_sweep_runtime_hf6` EOD surplus after obligations/reserve, allocation and settlement ledger. | 5 distinct outcome digests, 3 NO_BOOK_FOR_VERIFIED_TERMS 2 REFERENCE_SOURCE_UNVERIFIED, zero allocation; exact latest cache unavailable in fine artifact (FileNotFoundError); no historical per-tenor evidence. | `repo_source_trace.diff` same already-read cache per tenor status, closed vocab and clocks; store only first unique commercial outcome, maintain commercial digest ID and evidence_hash full JSON; no raw data, no new provider requests. |
| FCI | IOL reference exact class/CAFCI validation + daily NAV provenance, no generic spot book or momentum; `rc6_fund_paper_strategy`, allocator/reconciler/treasury. Subscribe → NAV_MARKED → redeem → credited only actual approved lifecycle, preserve ARS obligations. | Active holdings 7→6→2→2; cash inflows 1811.75+7211.92+0 (not profits) and 4 conflicting same-date NAV holds 17–18. | Do not interpolate NAV or mutate class, exact source verification and no duplicate credits; review class/day conflict via native daily source. |

## Wire failure taxonomy

- `IOL_HTTP_429`: actual HTTP 429, Retry-After and shared circuit. `IOL_GATEWAY_RATE_HOLD` can be local reservation/budget/pacing, not necessarily 429. `IOL_GATEWAY_READ_DEADLINE` is local scheduler timeout with `wire_calls=NO_VERIFICADO`, not source timeout. `IOL_REST_TRANSPORT_UNAVAILABLE` is transport error; HTTP 200 invalid envelope is RESPONSE_UNVERIFIED, not good data. `IOL_HTTP_401/403` auth. `IOL_REST_HTTP_ERROR` may be other HTTP status; no infer which without wire receipt.
- `IOL_ASSET_*`, ETF quantity, option native transport mismatch = identity/metadata contract, not API quota. `IOL_TRADE_QUOTE_MISMATCH`, `IOL_LAST_TRADE_STALE`, `IOL_TRADE_SAMPLE_ABSENT` = source evidence temporal/semantic integrity, not score threshold. Scope/settlement/EOD/underlying session and financial admission are separate.
- `Gateway._wire_usage` retains only rolling 60s by role/endpoint/status, not historical per-family; `universe_cycle_metrics.detail` records scanner outcomes, not provider denominators. 17–18 first vetos RATE_HOLD 65 and READ_DEADLINE 39 across spot; no direct 429 projected, not absence of all provider 429.

## Test evidence

- 688 pass, 63 skipped across all 10 family source/strategy test suite (includes 31 new local diagnostics, 4 hour-boundary tests), `all_family_regression.log`.
- 157 pass Gateway trade-match patch, `trace_regression.log`.
- 75 pass A3 source reason patch, `trace_future_regression.log`.
- 106 pass repo source diagnostic patch, `trace_repo_regression.log`.
- Applied only to isolated tree `family_trace_work`; all three separate diff files passed `git apply --check` against aec0e58. No safety/real-order routes or provider limits changed.

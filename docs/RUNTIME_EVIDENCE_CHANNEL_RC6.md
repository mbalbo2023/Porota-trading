# RC6 runtime evidence channel

Scope: [índice de autoridad y vigencia](ACTIVE_DOCUMENTATION.md).

Technical reference for the existing evidence producer and consumer. The
deployment procedure is [RUNBOOK.md](RUNBOOK.md). Verify the relevant source
and current receipts before relying on a service or publisher described below;
this reference does not establish that it is installed or active, and does not
require installing this channel for an unrelated task. The channel retains
legacy PPI-specific projections and wire fields for compatibility. It is not the
native IOL instrument-readiness authority of the current PAPER release.

## Contract

`ops_runtime_evidence_rc6.py` is an independent producer. It does not import
the introspector, the observer, broker clients, order routers or DB writers.
Its only database connection is SQLite URI `mode=ro`; it sets and verifies
`PRAGMA query_only=ON` before reading an explicit table/column allowlist.

The producer writes one sanitized bundle to staging. The publisher copies that
bundle to the `runtime-observability` branch at:

- `runtime/evidence/latest.json`
- `runtime/evidence/daily/YYYY-MM-DD.json`

The publisher has no Docker command, no retention, no service restart and no
runtime mutation. Its Git write is limited to those two evidence paths. It
shares one host lock with the existing introspection publisher so both writers
cannot mutate the same observability clone concurrently.

The publisher service uses `ProtectHome=read-only`: Git may read the
`porotaadmin` credential configuration, but neither Git nor the publisher can
write anywhere under the home tree. `ProtectSystem=strict`,
`NoNewPrivileges=true` and the three explicit runtime/state write paths remain
in force.

## Fail-closed states

- `COMPLETE`: required schema and safety contract are evidenced.
- `INCOMPLETE`: the bundle is valid, but a schema/ledger/provenance fact is
  missing or inconsistent.
- `BLOCKED`: mode is not PAPER/SIMULATED, `real_orders_sent` is nonzero or
  cannot be proved from exactly one observer row, the real route is not
  blocked, or the route-call state is not evidenced as `NOT_CALLED`/`BLOCKED`.
  A missing or invalid counter is reported as `NO_VERIFICADO`. Only an exact
  nonnegative integer is admissible counter evidence; an integer zero alone
  does not establish the other safety conditions. Both producer and consumer
  enforce these predicates, including consumption of historical bundles.

PPI and PPI Watch are retired from the operational scope by the owner's current
decision. Do not install, activate or require them for IOL PAPER readiness or a
release. GitHub Market Watch READ_ONLY was distinct (its host job was on
HOLD during the source bridge); A358 observed its cadence using GitHub only,
with notification disabled in HOLD. Both executable definitions are absent
from this compact source tree; the [retirement manifest](../ops/policy/retired-workflows.json)
preserves their source identities and historical provenance, not proof of
remote disablement, payload custody or replacement. A386 observes native
scheduled event metadata only, not host activity, market health or restored
alert coverage. Physical monitoring and alert replacement remain NO_VERIFICADO.
This channel's description does not authorize inspection or publication by
a held host job.
The existing bundle envelope remains `porota-runtime-evidence-v1` for pinned
readers. The nested PPI Watch contract in
`ops/policy/host-control-plane-reconciliation-v2.json` is now version 2,
`operational_scope=RETIRED`, with both query and mutation forbidden. On every
publication (including the default and legacy `--skip-ppi-watch` invocations)
the compatibility field `ppi_watch` records `NO_VERIFICADO`, reason
`RETIRED_NOT_QUERIED_BY_POLICY`, `query_attempted=false`,
`enumeration_succeeded=false`, `mutation_attempted=false`,
`systemd_presence_expectation=UNKNOWN` and an empty `units` list. `checked_at`
is the receipt generation time, not a systemd observation. This is neither
verified unit presence nor verified absence; the retired field does not create
an operational `PPI_WATCH_NO_VERIFICADO` gap. Other database, provenance,
readiness and PAPER/real-orders safety gaps/blockers remain fail-closed.

The historical nested version 1 states (`VERIFIED_READ_ONLY`,
`VERIFIED_ABSENT`, `NOT_PRESENT`, `AMBIGUOUS`, `NO_VERIFICADO`) are still
validated when reading their fixed historical commit/blob. They retain their
original meaning and denial rules: verified unit metadata needs enabled,
active and hashed evidence; verified absence needs explicit ABSENT expectation,
successful enumeration and zero units. Historical publication results and gaps
are not changed. None of those states authorizes a new query, unit change, or
provider use. The former live unit-probing implementation is no longer present
in this producer. See [RCA and current owner boundary](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8110710042).

An unqueried or untouched flag proves its stated scope, not absence. For
example, Deploy #322 reports `ppi_watch_queried=false` and
`ppi_watch_touched=false`; it does not claim a global PPI Watch enumeration.
Do not reinterpret those fields or require a synthetic GREEN result.

For the current RC6 release, readiness is determined by the native IOL identity,
family-specific source and freshness contracts, and its own PAPER ledger and
gates. Historical data, ambiguous identities and unknown freshness cannot grant
READY. BYMA/A3/ROFEX may complement IOL with verified native evidence; PPI
history is preserved without operational authority.

The legacy channel's `READY_PAPER`/PPI-primary identity checks in
`ops_runtime_evidence_rc6.py` describe the audited historical PPI contract;
do not treat that projection as the current IOL gate or reinterpret its values.
`candidate_universe` remains a legacy ticker/family/market summary so existing
read-only consumers keep their schema. Reconciliation rebuilds it inside the
caller's transaction: identities removed or reclassified in the catalog cannot
survive as ghosts. `can_simulate=1` is allowed only when the summary maps to one
complete, fresh PPI-primary identity with no retry ambiguity under that legacy
contract. Catalog status and capability remain visible for historical consumers
even when this gate is zero.

The bundle reports `catalog_rows` and `candidate_rows` separately. The legacy
`ledger_rows` field is retained as a compatibility alias for `candidate_rows`;
it no longer counts catalog projections. If a future ghost is detected, its
sanitized settlement, gate, status, detail and check timestamp are included for
RCA without exposing provider payloads.

### Per-instrument evidence

The following names and meanings belong to the existing compatibility wire
schema; they do not introduce new operational dependencies on PPI.

- `identity.settlement` is the normalized key. `catalog.settlement_source`
  reports `PPI_FIELD`, `REQUEST_CANDIDATE` or `NO_VERIFICADO` for every key.
  `catalog.ppi_settlement_literal` carries a safe native literal when known.
  `catalog.settlement_state` records a literal mismatch or an unverified
  request claim. A request candidate with no override has a catalog receipt
  for the request-only case. Its observation time and the time of any literal
  are in `catalog.last_seen_at`. An exceptional catalog receipt with an
  unverified settlement uses `catalog.settlement_observed_at` when available.
- `readiness.candidate_can_simulate` reports the exact ledger flag when
  verified. With that flag present, omitted `candidate_status` and
  `candidate_checked_at` mean `AVAILABLE` and the catalog clock respectively.
  Exact ledger reasons appear in `readiness.reasons` with `CANDIDATE_REASON:`.
  When `first_block_stage` is present, its reason is `first_block_reason` or
  the first entry of `readiness.reasons` when the reason is shared. Otherwise
  `unverified_stage` identifies the first stage without evidence of a verdict.
- `market_observation` includes only available clocks, exceptions and native
  receipts. The three valid snapshot clocks with no exception indicate causal
  ordering. The snapshot source and the size of the bounded read appear in
  `database.market_snapshot_window`. `native_reads` lists separate observed
  Current and Book receipts with their own settlement fields when present.

## Pinned consumption

Never read the moving branch name as evidence. Resolve the
`runtime-observability` branch once, retain that 40-character commit SHA, read
`runtime/evidence/latest.json` at that commit and retain the returned Git blob
SHA. Consumers must verify both pins.

For a local read-only clone, run:

```bash
python scripts/porota_consume_runtime_evidence_rc6.py \
  --repo /path/to/read-only/clone \
  --commit-sha <fixed-40-character-commit> \
  --blob-sha <fixed-40-character-blob>
```

The consumer uses `git show <commit>:runtime/evidence/latest.json`; it never
checks out a branch and never triggers the producer.

## Operational boundary

Installing or changing the dedicated service and timer is host/bootstrap work
through GitHub Actions within the authorized scope, separate from normal
Deploy V2 promotion. Promotion uses the prepared environment and does not
implicitly install or enable this channel.

Merely merging this code does not prove that a current runtime bundle exists.
After a change to the producer or publisher, verify the affected behavior and
its pinned evidence. Unrelated releases do not require reinstalling this
channel or repeating its historical checks. PPI Watch is retired from the
operational scope; preserve historical receipts without reactivation or an
unsupported claim of physical absence. The nested retirement receipt is not an
IOL readiness gate or proof that the publisher is currently running.

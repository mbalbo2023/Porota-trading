# RC6 #323 — source-only provider-binding catalogue integration

State: **DESARROLLADO**, staged for successor after source bridge merge. The
existing candidate 88a7761a remains unchanged. No new dispatch, secrets,
guest access or deployment authority.

RCA: the independently proposed provider-binding-only observation workflow
would be rejected as an unclassified tenth path in the current held
catalogue. Adding it without exact static guards would instead weaken
authority. The additive manifest extension binds the exact workflow, provider
pin, metadata and precheck scripts, direct dependencies and tests; no
historic catalogue, retirement or migration pin is rewritten. The exact
workflow semantic validator applies in addition to byte pinning. Existing
canary and metadata controls retain their own superseding failure codes.
The provider-binding observation remains non-operating, no guest access,
no mutation and no release authority.

Integration tests: initial exact-catalog RED, then 174 green and 18
integration failures from older fixture copy lists and earlier failure-code
precedence (not production evidence). Fix: copy all binding inputs into
canary sandbox fixtures; maintain independent metadata/canary failure
precedence. Exact failed subset corrected: 44 passed. The negative cases
for added secret, metadata credential, weak gate, guest command, extra job,
provider pin drift and missing/deactivated extension passed in the initial
integration run. Dual plan regenerated with unchanged historical/product
partition, only three changed source inventory rows; no excluded new test.
Actual workflow dispatch requires separately approved scope and protected
main evidence and is deliberately not part of this integration.

Independent review remains open on metadata approval/secret separation
and hosted canary fixture commitment. Do not merge this review-stage
snapshot or run the observation on credentials until review findings and
scope-specific authority are resolved.

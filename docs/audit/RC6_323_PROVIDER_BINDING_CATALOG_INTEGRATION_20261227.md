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

## Follow-up: exact document authority census (PR #1459)

Remote job 161428331344 on run 52202789038: workflow authority GREEN,
then `DOC_AUTHORITY_UNCLASSIFIED` with 12 new audit Markdown paths. Local
actual-tree invocation reproduced the exact RED. Root cause: successor
integration updated the index for the preceding protected merge, but the
later independent audit-document additions were not inserted into the
explicit non-authoritative census. Focused workflow/SQL tests did not
execute the actual documentation guard before publication. This is a
source integration failure, not a guest or market-data incident.

Fix-forward: classify exactly those 12 paths as EVIDENCE in the existing
index, without treating proposed risk/portfolio policy as current operating
authority or altering document guard semantics, tests, partition or workflow.
Permanent guard already exists: `test_actual_repository_vigency_guard_is_green_and_does_not_assert_runtime`,
`test_new_active_path_needs_index_and_backlink`, and explicit unclassified
path rejection, all required in source/control CI. Lesson: run the exact
actual-tree document guard and workflow authority guard as part of the
freeze before publishing any parallel audit-document addition. Remote CI
must validate the new SHA; the earlier job failure is retained.

# RC6 323: unused old-model source shipped as runtime code

RCA (source-only): the module `rc6_on_validation.py` implemented an obsolete
PPI-primary ON composition model. Exact tracked search located no import,
invocation or test of its function; the only non-document consumers were a
Dockerfile context-presence pin and the matching test. The model was
nevertheless copied into the runtime image. Separately, the final unused
class-terms simulator in `rc6_cafci_fci_reference.py` had no callers/tests;
the active CAFCI reference parser, exact dated NAV comparisons and fund
class evidence remain distinct and actively consumed.

Fix: remove the orphan ON module, remove only its old explicit payload pin,
and add a regression that the old module is absent from the candidate and
the packaged source list. Existing context byte/owner/alias verification
remains intact for every other required payload. Remove the unused simulator
from the CAFCI module without touching its other APIs, provider facts,
current FCI contracts, receipt parsing or test cases. Explicitly test the
narrow public first-party CAFCI interface, in addition to the current native
fund history/wire authority tests. No replacement simulator or provider
authority is introduced; both old implementations are retained in exact Git
source history, not an operational namespace.

Historical custody: source parent `80efa245862896854c6a73d57c6ed05ec75b518b`
contains the full deleted code, exact bytes:

- rc6_on_validation.py: git blob `76b108c75842f69018baf7ecf49853e17f3e83f5`;
  SHA256 `04433492048cd1277fdef7c124b8930ea811124c70339da521a18176379a411a`.
- rc6_cafci_fci_reference.py: git blob `13afd8c6261ba3dfd1df10cad91c21c040b62e71`;
  SHA256 `e0104388f5099ba033ecf5407b855b2557f82ba63cbae9fdceb71ce9f42d54e9`;
  the retired simulator occupies lines 451-483 (and preceding blank lines).
  Existing public operations remain exact.

Evidence: direct broad module invocation yielded 21 failures solely in the
already-declared retired release-text selectors listed in
`ops/policy/retired-release-tests.json` (21/21 confirmed by node ID, no
metadata change). Targeted current context payload and negative regression,
CAFCI reference, native FCI history and wire authority completed 77 JUnit
cases (including unittest subtests), 0 failed/error/skipped; no current
selector is suppressed. Exact dual-suite source plan verified, unchanged
digest and exclusions not activated. Full source CI and physical host
verification remain NO_VERIFICADO.

Lesson: presence in an image completeness list is not proof of active
consumption. Validate import and invocation surfaces before retiring an
obsolete payload. Preserve the safety and historical evidence, remove the
unused operational surface and assert it does not return.

# RC6 #323 — active diagnostic fixture RCA and obsolete disk inventory

Source-only cycle #980/8129927222, integration baseline `e165197d8fa7f3a0d93a962341ee821dce4edc91`, applied on isolated parent `7b35e9cae7dd1d9b4b621b1d642ac3e8ee67630f`. The original active-suite log `active-diagnostic-cycle2.log` reported the three scoped failures below; unrelated doc/historical-source issues are outside this commit. No host call, deployment, policy, workflow or runtime producer change.

## 1. Unreviewed orphan — actual obsolete executable, not a role-map waiver

`ops_disk_inventory_hf6.py` had zero importers, zero current callers, no current workflow/control selector and no consumer of its report schema. The only tracked other mentions were historical `HF6_EXPORT_MANIFEST.json` and `RC4_PACKAGE_MANIFEST.json`. The old tool uses default host path, enumerates unscoped Docker inventory, and writes a legacy introspection report; its interface is not the current rootless measured/ownership-bounded cleanup. It does not delete files itself. Remove the obsolete executable rather than silencing the unreviewed orphan or marking it as an active manual route.

Exact removed file: Git blob `a160aa4e163ceb9b816605f0179553c29388a616`, 5352 bytes, SHA-256 `a9c6c1ce798485e2b22161f8bdbf52caec2e60e917c45cbf3898c6bbcf3b3134`. The immutable product origin `f7cdd37b0c8d73d7ad56a4572742714acb1141d3` contains that exact blob. Source bytes still available in the predecessor and product Git history. Both historic manifests remain unchanged: HF6 `300780bc6c9c12bccb7aea62d169923f56d23d93366e3989b51581fc58e9591d`, RC4 `b318b3016975a9d2c5e05cbd2b3531e7b85d412ecfc666e0af2caae892e9b4ae`.

The current rootless host controller remains untouched: its tested disk requirement, reference-safe cleanup and ambiguous-inspect denial are the relevant current contracts. Add a negative source/import absence test, not an explicit classification exception. This matters because simply referencing an obsolete module from a test could otherwise turn its inventory row into TEST_ONLY if it were reintroduced. The actual no-unreviewed-orphans contract also passes.

## 2. Positive SQLite backup/restore fixture was coupled to CI disk pressure

The diagnostic failed at the assertion that a backup artifact exists. `bi_operational_services.create_backup` intentionally denies admission before materializing files unless available bytes cover twice the measured database size plus 2 GiB reserve. The preceding full diagnostic ran in a low-free-space environment. On a later run with more free space the existing test passed without any production change, confirming the fixture is environmental. To reproduce deterministically, supplied only a synthetic disk-usage measurement of 1 GiB free to the original positive fixture; it correctly failed with `DEFERRED_DISK|available=1073741824|required=2148769792`. No large files or real disk pressure were created.

Fix only the positive test: after the real SRE check supply a sufficient test disk-usage measurement. The real production admission formula still runs; actual SQLite online backup, gzip, decompression, SQLite quick_check, VERDE/OK recording and temporary bundle cleanup all execute on the small isolated fixture. The independent negative reserve test remains intact; the exact threshold test now also asserts acceptance at equality. With the same synthetic low outer CI disk measurement, the corrected positive fixture passed and the real backup receipt reported VERDE/OK. No reserve lowered, bypass in production, or runtime authority granted.

## 3. Equity retained-dispatch test supplied a pre-native incomplete blocked receipt

The genuine native report guard rejected a test-built blocked capacity dictionary that omitted mode. The old dictionary did not come from the native calculator; changing the production validation to accept it would be an authority regression. Instead use the existing synthetic funded-cycle fixture to produce a genuinely blocked native cut via later rate limiting. Assert its mode is PRODUCTION_PAPER, status NO_VERIFICADO, safe_limit 0, and reason IOL_CAPACITY_RATE_LIMITED before adding the prior dispatch observation. The same real publication and dashboard projection execute; all existing assertions retain prior measured one-turn, 22 financed dispatch turns, four reserved turns, one equity position and zero available priority room. The current safe capacity remains unknown, never borrowed from the old measured lot. Other tests in the same drawer continue to reject invalid, stale or inconsistent retained values.

## ERROR → RCA → FIX → GUARD → TEST → EVIDENCE

Local targeted evidence (recovered Python 3.12.16, no host/provider calls):

| Artifact | Result | SHA-256 |
|---|---|---|
| `active-fixture-red.xml` | Original 3 targeted cases; orphan and incomplete native fixture failed, backup passed after free disk increased | `dbcc3bb84a54514f156100f96073c588298d3ab3bbc7ddb2eb53edc4a96be2de` |
| `active-backup-reserve-reproduction.log` | Original positive fixture deterministically deferred at synthetic 1 GiB free; no physical pressure or production patch | — |
| `active-inventory-negative-red.xml` | New absence regression fails while old path exists | `bfcc5c9e8823604342fba0b0629f1c68ef42a1feb71a0a0e059bfd00e07fe018` |
| `active-fixture-green.xml` | 34 testcase identities, 66 incl. subtests, zero failures/errors/skips across operational services, inventory and capacity integration | `eb102b0f68a7697e185a77f70dca583c4c3e13215bb10e29ab2e9c7d808d96ba` |
| `active-backup-reserve-fixed.log` | Positive fixture actual backup/restore VERDE/OK under the same outer synthetic low availability | — |
| `active-inventory-successor-green.xml` | 3 current rootless disk and reference-safe cleanup controls passed, zero failures/errors/skips | `e0d8ce827d076d6f540853dae442c001956235a0c6fb6a7a7282aea16e44f723` |

Lessons: environment-dependent positive fixtures must specify the observation input without mocking away the actual safety formula or operation. Tests of native boundaries should use actual native producer contracts, not weaken authority for synthetic dictionaries. Apparent orphan removal requires exact caller analysis and immutable custody. Full active suite, artifact admission, installed code, physical host and runtime behavior remain NO_VERIFICADO in this scope.

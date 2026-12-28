# RC6 #323 — hosted authenticated-archive metadata census

Protected main `a9ac0bab61eb72f2b36524b4ca7419d90c7e224f`, run
52213335220 attempt 1, artifact 18016683636, 921-byte ZIP SHA256
`780cc7d6d3ff0a71fff3dcffadb56396a0ae3fc76c81ded9136a8bcab7879801`.
The authenticated receipt proves the exact independently pinned Ubuntu anchor
was materialized; the runner's `/usr/share` was root-owned 0777 and was
NOT used for metadata trust. The observed failure reason is
`HOSTED_TOOLCHAIN_METADATA_MISSING`. The former source called the same
`_records` parser at both the exact-selector APT metadata lookup and the
validated .deb control-field check. Thus package, version, and stage were
NO_VERIFICADO; stale installed-version availability was not established.

Fix-forward: on one fresh authenticated APT index, enumerate all available
archive metadata for each of the four exact package names, with explicit
all-versions selection, strict bounded parsing and package/architecture/
filename/size/SHA256 validation. Require byte-identical metadata for multiple
records of the selected exact version. Select exclusively the installed
`dpkg-query` version for util-linux, python3.12-minimal and openssh-client,
and the authenticated candidate for bubblewrap. Never choose a newer version
to mask an old runner package; actual download still uses the exact version
and previously checked signed digest and size. No action against system APT.

Before ANY package download, complete the four-package census with
installed/selected/candidate versions, candidate policy count, counts of
authenticated catalog records and candidate/exact-version records; retain a
failure stage and reason per blocked target while continuing the other
three target observations. Null count/version is unknown, not zero. Report
explicit stage, package/binary (fixed vocabulary), and known denominator.
After download, distinguish archive digest, .deb control fields, extraction,
installed-byte equality, and final rechecks. An empty .deb identity record is
`HOSTED_TOOLCHAIN_DEB_METADATA_MISSING`, distinct from the observed archive
catalog's exact-version absence. A failed download/parser/census may not yield
OBSERVED. No raw command output, command environment, secrets or guest access.

An absent exact version on the next authentic receipt would establish its
availability gap for that observed snapshot of current signed indexes, but
not the version's origin timestamp or the existence of an archived snapshot.
Until exact version and date are proven there is no permitted fallback
snapshot, package substitution, metadata expiry bypass, or URL guess. This
delta adds no archive origin, weakens no existing permission policy and
does not change metadata anchor, credential handling or release authority.

Local synthetic regression demonstrates multiple signed versions with newer
candidate but exact installed match, two independently missing exact versions
producing one complete denominator and no download, separate empty .deb
identity stage, and preexisting drift, size, digest, identity, and anchor
regressions. Actual hosted success, package pins, canary and production remain
NO_VERIFICADO; receipt still has automatic_go=false/release_authority=false.

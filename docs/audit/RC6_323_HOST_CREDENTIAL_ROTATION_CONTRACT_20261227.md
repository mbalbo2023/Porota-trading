# RC6 #323 — host credential rotation: two-phase evidence contract

**Owner:** #980 / 8129927222. Base `e165197d8fa7f3a0d93a962341ee821dce4edc91`. **SOURCE_BRIDGE_HOLD**. Local pure verification only; no Actions dispatch, settings/secret/host operation, token creation, key generation, release or runtime approval.

## ERROR → RCA

The held main source and main-only production selector do not revoke credentials used directly by historical unscoped workflows. Reusing or transferring the legacy private key into a new environment does not rotate it, and revoking the old authorization before independently proving the replacement risks loss of administrative access. GitHub's environment-write authority is not guest enrollment/revocation authority or repository-Secrets administration. Actual guest account/key inventory, legacy key uniqueness, live routes/sessions and admin authorization must be acquired independently; DigitalOcean account key metadata cannot establish existing guest authorization.

## FIX → guard: two-phase checked transition, no mutator

The new `scripts/rc6_host_credential_rotation.py` is a bounded pure verifier for independently anchored raw receipts. A plan binds exact reviewed main commit/tree/workflow hash, current #980 owner lease, rotation identity, independently verified target-host identity digest (including trusted host key and target DigitalOcean identity), **porotaadmin** account/UID, authorized-keys policy digest, old key fingerprint and all original authorization-record hashes. It contains no public or private key bytes, credentials, token values, IPs or arbitrary command strings. SHA256 of full canonical SSH public-wire fingerprint material/authorization record is metadata only; complete record hashes preserve options and unrelated entries. If a legacy fingerprint is accepted by another principal/route, fail closed and separately scope the remediation; do not change other accounts or PPI Watch.

Exact credential names (metadata only) mirror the workflow authority guard:
- new production environment names: RC6_PRODUCTION_HOST, RC6_PRODUCTION_USER, RC6_PRODUCTION_SSH_KEY, RC6_PRODUCTION_KNOWN_HOSTS, RC6_PRODUCTION_EXPECTED_DO_ID, RC6_PRODUCTION_EXPECTED_DO_REGION;
- legacy repository names: DO_HOST, DO_USER, DO_SSH_KEY, DO_KNOWN_HOSTS, RC6_EXPECTED_DO_ID, RC6_EXPECTED_DO_REGION;
- temporary RC6_SECURITY_ROTATION_TOKEN only in production if used.

No production credential or temporary token at repository scope. No copying the old key, reading old secret values, plaintext key through chat/log/artifact or insecure fallback.

**Latest owner instruction:** all guest reads and mutations must be GitHub Actions on protected main. The previously considered BREAK_GLASS mode is denied and is retained only as a negative schema test. Independent security authority is still necessary, and the guest enrollment/revocation events require Actions identities.

### Phase A — before revocation

1. `SECURITY_PRECHECK`: independent security admin verifies current owner, main protection, production selector, authorized cutover scope, legacy-route freeze/quiescence and prior sessions closed, exact host identity/account/policy and current metadata inventories. Freeze old dispatch/reruns without deleting their credential before proof; exceptional bootstrap authority is separately scoped and is not the historical release path. No unverified precheck may proceed.
2. `FRESH_KEY_GENERATED`: future independently reviewed hosted ephemeral runner generates a fresh Ed25519 key locally with a distinct fingerprint; legacy private material is never read or copied. Never upload/log raw key. No active route exists here in this change.
3. `PRODUCTION_ENVIRONMENT_STAGED`: the same runner job provisions encrypted new private material only to production, alongside the independently identified target/known-host and identity-pin names. No repo globals written, unrelated environment names preserved. **TEMP_ENVIRONMENT_WRITE_PAT** is a temporary environment-only least-privilege credential for provisioning; no value is retrieved or output by this verifier. Its permission is not repository-Secrets write or SSH authority. If the secure Actions path is unavailable, HOLD rather than export the private key; no workflow is enabled now.
4. `NEW_KEY_REGISTERED`: distinct authorized, protected-main Actions security job adds only the new public authorization under the exact porotaadmin account and policy, atomic, without editing unrelated entries/accounts or legacy record. Validate host identity and policy; no private material transits guest.
5. `NEW_ENVIRONMENT_PROBE`: separate hosted job on main in production authenticates via the new environment-only credential, exact expected host key/identity and porotaadmin, and independently observes the accepted new fingerprint and original+new authorization inventory. No agent/password/repository fallback, no temporary PAT consumption, no runtime mutator. Retain the legacy authorization and global metadata until this receipt and independent anchor are observed.

**Pre-revocation stop point:** sequence match only. No automatic revocation, GO, host/runtime mutation authority or release authority is emitted. Any missing proof or failed probe retains HOLD; no rollback/copy-old-key path.

### Phase B — after freshly proven replacement

6. `LEGACY_HOST_KEY_REVOKED`: distinct guest **revocation** authorization (not enrollment) after the independently observed new-candidate probe, only within the independently agreed proof-age bound (1–3600s). Exact old record removed atomically, new and all unrelated records unchanged, old sessions closed. Do not invoke old workflow, retrieve old key, or test old credential by replay.
7. `POST_REVOCATION_ENVIRONMENT_PROBE`: separate production/main runner read-only verifies new env-only auth and exact host/porotaadmin and that only the expected old fingerprint disappeared.
8. `LEGACY_REPOSITORY_GLOBALS_REMOVED`: separately authorized repository-Secrets administrator removes only the six legacy names present in the exact initial metadata set, after freshly proving new access again. Preserve unrelated repository and production environment names; no secret value read. Environments-write PAT alone cannot do this.
9. `TEMPORARY_AUTHORITY_CLOSED`: authorized admin verifies temporary PAT **revoked at issuer** and reference removed (PAT mode), and independently verifies no manual guest session was used. Bootstrap sessions closed and old routes remain frozen/quiescent. Removing a secret name alone is not token revocation.
10. `FINAL_ENVIRONMENT_PROBE`: separate third production/main read-only job proves exact new accepted fingerprint, target identity/account and stable final authorization inventory with no old entry, fallback, or temporary token. Admin metadata chain must preserve all unrelated secrets. Never turn this result directly into release admission.

Each stage has a fixed-schema receipt with strictly ordered time, plan digest, prior receipt raw SHA256 and no credential bytes. Independent anchors bind receipt SHA256, source SHA/tree and lease, external authority category and evidence ID, and exact Actions run/attempt/job/artifact identity for hosted stages. Generation and encrypted environment staging must share the same ephemeral job; the three probes use different jobs, no reused artifact/receipt identity as substitute. Security admin, guest enrollment, guest revocation, and repository-Secrets administrative anchors are distinct, with distinct Actions anchors for guest precheck/enrollment/revocation. Each destructive transition requires the previous relevant probe independently observed **before** the event and within the specified age. If a probe ages out before old-key or globals removal, stop; acquire fresh authorized proof and reconcile current phase in a separately reviewed continuation rather than synthesize timestamps or restart a completed mutation.

A structural matching chain is not an authenticator: a separately reviewed trusted caller still has to acquire and authenticate each real external anchor, enumerate all old routes and active sessions, enforce actual guest key paths/account scope, verify credential secrecy and ownership, and coordinate cutover. Positive fixtures and canonical receipt matching cannot establish true credential custody. The output remains `credential_custody=NO_VERIFICADO`, `mutation_authority=false`, `runtime_authority=false`, `release_authority=false`, `automatic_go=false`. No CLI/mutation executor or workflow integration is provided.

## TEST / CI / evidence

Focused offline RED before module creation demonstrated missing contract (collection rejected missing module). Tests model both provisioning modes, each prefix/complete chain as MATCH_ONLY, premature removal before probes, stale/late observation, mismatched identity/account/UID/authorization, unrelated record/options preservation, reused generation job or substituted anchor, scope confusion, unsafe secret handling, incomplete token revocation, old-route freeze and no fallback. No fixture contains actual key material or tokens; only synthetic hashes, names and typed evidence flags.

Final exact focused local pytest: **25 passed**, 0 failures/errors/skips, exit 0; JUnit SHA256 `ed8342a0f3fba7c39b064cf1c1e813636af9a2ff6a8fa362070da250d9f7c53e` (2026-12-27T20:54:51.508669Z / 17:54:51 ART). Initial RED collection JUnit SHA256 `6093680b1316526fc6f52c8a1e498ee04afe8d18d5aed14151f9d7265e1ccfee`, exit 2, missing verifier import (20:51:08Z / 17:51:08 ART).

## Remaining

Actual secure bootstrap and guest enrollment/revocation route, verified production-only environment and guest identity, external metadata/authority observations, vault-only handling, physical access proof and old credential/session/invocation closure remain separate prerequisites. Existing held release workflows, main authority/dual-suite guard and independent same-run issuer remain unmodified. This does not enable CONFIGURED_MAIN, Predeploy or Promote, does not touch the guest, or prove any new credential exists.

## 18:19 ART source-only follow-forward: transport preconditions

The recovered host client admitted arbitrary users, inherited agent/global host records/default authentication, and treated an explicitly empty environment as permission to read ambient credentials. These defects could undermine production-only custody independently of the credential rotation verifier. Narrow fixes pin `porotaadmin`, exact private temporary files, host key file, public-key authentication only, no ambient fallback, no multiplex/proxy/alternate authentication, and strict expected DigitalOcean ID and region plus actual account/UID before yielding any host transport. Use the existing metadata identity guard, no console or direct host action. Current release jobs remain parked; the future independently reviewed workflow must bind both environment-only ID/region names explicitly. Positive unit checks or SSH configuration parsing never constitute physical host evidence.

ERROR → RCA → FIX → GUARD → TEST: transport/account and ambient scope negatives reproduced then passed; identity guard negatives reproduced then passed. Combined targeted JUnit 193 entries, zero failed/errors/skips (synthetic source tests, includes subtests, exact retired historical workflow selector omitted under existing governance only). Evidence SHA256 c70d31d24d9262ac85494939e1f52e9a320929a33db8eb71ee0d0887ed826f04. Related local scope commits 81e0749, 4b4a0e2, ac2f2a8, integrated under #980/8130536248. No network handshake or guest action by these tests.

Actual cutover still requires separately reviewed protected-main security Actions, independently proven route quiescence and target/account/authorized-key scope, secure production-only credential staging, independent new-key probe, then narrowly scoped revocation and cleanup. No legacy workflow or ambient credential fallback may be used; the narrowly scoped exceptional bootstrap, if authorized and independently verified, is not a historical deploy. Provider control-plane inventory alone does not establish guest identity, sessions or credential custody. CONFIGURED_MAIN, runtime and release authority remain NO_VERIFICADO / HOLD.

## Continuación 27/12 — precheck staged y observador de metadatos

**ERROR / RCA:** un inventario de nombres de secretos o dos workflows conocidos no demuestra exclusividad, quiescencia, identidad del guest ni custodia de las claves. La transición original no tenía una vía de observación protegida y mínima, y el puente de aplicación no debe autoconcederse autoridad.

**FIX / GUARD:** `scripts/rc6_rotation_security_precheck.py` y `scripts/rc6_rotation_guest_inventory.py` implementan el precheck guest read-only inactivo (sin workflow invocable), con aprobación externa separadamente fijada, SHA/tree/workflow/run/attempt exactos, lease y mutex, TTL de 600 segundos, host pin, fingerprint de la clave antes de conexión y salida sanitizada. La observación ordinaria de `authorized_keys` no prueba política efectiva sshd, exclusividad entre cuentas ni cierre de sesiones. El módulo devuelve HOLD 79 aun si coincide. No hay acceso guest en pruebas. 228 resultados JUnit verdes, SHA256 `2469733336885b816a07475313f0fa815e576041df20a2ae66c27f7f4cfdbe5e`.

El nuevo `.github/workflows/rc6-security-rotation-metadata-readonly.yml` es **distinto** del futuro precheck guest: workflow dispatch sin inputs, solo main protegido, ID exacto de repo/actor, checkout SHA y action pin, `contents: read` y `actions: read` únicamente; sin environment, secretos ni transporte guest. El observador usa GET de endpoints fijos con token efímero read-only, revalida refs/run y reporta dos rutas legacy conocidas y sus estados no terminales, sin afirmar inventario exhaustivo. Todo resultado termina HOLD 79. El catálogo/guard fija una extensión de autoridad separada conservando los siete workflows y pines anteriores, y nunca admite un whitelist arbitrario. 296 resultados verdes de 297 en QA local; el selector restante detectó correctamente el plan dual obsoleto tras el cambio de los tests. Integración debe regenerar el plan y comprobar únicamente ese selector invalidado. SHA256 del JUnit inicial `f5947488e8aab890b08df5eca4139c9dffdd9dd91a9ba1c9c33ff517a3f1a98d`.

**Límite:** no se ha despachado este workflow, conectado al guest, provisionado environment/credencial ni congelado rutas. La aprobación independiente, inventario completo, autoridad de rotación, issuer same-run, artifact admission y runtime permanecen NO_VERIFICADO/HOLD. No declarar liberado el deploy por éxito de pruebas locales.

### Continuación 21:17 ART — enlace local con el inventario del proveedor, previo a guest

RCA: el fingerprint registrado por DigitalOcean no demuestra que el secreto
legacy contenga material **privado utilizable** de esa llave, ni que su endpoint
coincida con el droplet. No se debe probar mediante un workflow histórico, leer
valores por interfaz administrativa ni abrir una conexión para deducir el pin.

El helper `observe_legacy_provider_binding` de `rc6_rotation_security_precheck`
compara los pines independientes del proveedor (ID, región, digest del IPv4
público, ID/fingerprint de llave pública; schema exacto y pin del documento)
con las variables legacy del futuro runner protegido. Deriva localmente la
clave pública Ed25519 desde el secreto privado efímero con OpenSSH, sin
transportar ni imprimir material de credencial. Reusa la comprobación de host
pins y el parser de fingerprint; no usa SSH ni prueba el guest. Un documento
alterado, otro IPv4/ID/región, otro fingerprint, clave pública sola, clave
inválida, usuario no exacto o known-hosts inválido son HOLD. Devuelve sólo
metadatos digest-bound y ``LOCAL_BINDING_MATCHED_HOLD``; no autentica la
procedencia/pin externo, host efectivo, autorización guest, sesiones, rotación
ni release. Hace falta invocación futura separadamente revisada y sólo desde
un runner de seguridad de main protegido, después del cierre de rutas legacy.

Fuente externa observada read-only: proveedor cuenta activa, droplet exacto
594077619/nyc1, una IPv4 pública, una llave pública Ed25519 registrada; el
fingerprint de blob se contrastó con el MD5 informado por el proveedor.
Compromiso canónico de pines externos
`947d7e1c05c706458713f7cd15164c778b946bae7aa87c28c03011abb223705c`;
no asumir que representa los secretos del repo ni `authorized_keys`. El
navegador interno obtuvo HTTP403 antes de login Google, pero el conector
DigitalOcean confirmó metadatos. UI GitHub verificó los seis nombres legacy,
production sin secrets/vars, main-only, sin bypass; no se mutó nada.

RED focal 1 fallo (helper ausente), JUnit SHA256
`fceabb511afd1324bd9a910eae617ceb2ff8af150c300addab37fe50f649ff38`.
GREEN suite precheck completa 10 casos, cero fallo/error/skip, JUnit SHA256
`04a6cc3e3668ad238c93dbe0990c052d6fba65244bd92574c48decd0a0d59662`.
La nueva prueba genera sólo una llave sintética local y prueba 10 variantes
adversariales, con conexión guest expresamente prohibida. No se han usado
credenciales reales en la prueba. El cierre operativo continúa HOLD.


# RC6 #323 — independent new production-key observation (HOLD)

- Base main `debfe7b34e2c22965da672361ca6aab35d74651f`. Integrated candidate PR #1467 head `c45d159edb10b7346a4c17d975a4a135d8331c3b`, source CI 52287850321 SUCCESS at 2026-12-28T12:02:46Z / 09:02:46 ART; predeploy/artifact/runtime NOT verified. Source WRITE_OWNER #980/8149557009.
- Operator authorized the limited manual staging fallback after DigitalOcean browser HTTP403 and GitHub connector could not write environment secrets. Authenticated owner comment #980/8149461233 at 2026-12-28T11:58:06Z / 08:58:06 ART reports six encrypted environment secrets, one new public key enrolled, legacy retained, scope released. Independently observed GitHub UI after refresh: exact six production secret names (values not accessed), only `main` selector, zero tags, admin bypass off, no variables. This does not prove SSH acceptance, effective host policy, old key exclusivity, or secret custody. This manual staging is not the original formal Actions rotation chain; no fabricated rotation receipt.

## ERROR → RCA → FIX → GUARD → TEST

The current protected-main workflow catalogue deliberately parks all host operations including inspect. The metadata-only route has no guest transport; the local-provider-binding route exclusively verifies legacy secret material locally, with no guest connectivity. Re-enabling either historical host workflow or feeding staged key into legacy aliases would violate the explicit source HOLD and exclusive production scope.

Add one exact protected-main manual observation route, separate from all operational workflows. Credentials resolved exclusively from the six `RC6_PRODUCTION_*` names in the single production-environment job. No credentials in dispatch inputs, metadata/report jobs or artifacts. The one non-secret lease selector must be verified against live source, run and authenticated owner ledger, not accepted as authority from input. The transport is limited to the already reviewed strict SSH account/identity preflight followed by conventional `authorized_keys` digest inventory. No key enroll/revoke, service, timer, DB, order, application or deployment mutation. All release and automatic-GO fields remain false; final report always HOLD. Reuse old and new key fingerprints as expected inventory metadata, not private material or proof of effective old authorization. Fixed code/receipt hashes and canonical workflow contract reject any changed branch/event, permissions, mutex, secret mapping, arbitrary command, report bypass or source drift.

Previous compact seven-role catalogue, retired paths, history, all disabled production workflows and their immutable pins remain intact. New additive successor records exact observation file hashes and the explicitly updated catalogue-test successor. A source CI green outcome is not physical evidence. Once reviewed and merged as source only, a distinct DEPLOY_OWNER lease scoped to read-only probe, exact main SHA and next run number is required to dispatch. No approval, deploy or legacy removal may be derived from the observation. Physical P0-A/B/C evidence, confirmed authority and configured-main activation remain separate prerequisites.

The live #980 replay observed 2,002 unique comments across 21 bounded pages and reconciled 80 global owner workstreams, zero ACTIVE DEPLOY_OWNER. Seven specific historical noncanonical resolution records require exact authenticated owner comment IDs/body hashes; composite roles and alternate workstream labels are handled without time-based release inference. The source WRITE_OWNER is intentionally excluded from the global deployment-owner count. A second credential-free metadata observation in the production job, comparing with the original envelope, runs before the isolated secret step; the report performs a third metadata observation afterward. The remaining interval is bounded, not an atomic cross-system lease. Prior source plan classification (78 current / 19 historical / 95 historical exact) unchanged; local byte/selector repin verified, full historical object regeneration not possible in this partial checkout (GitHub Git fetch certificate error), so the hosted exact CI remains required.

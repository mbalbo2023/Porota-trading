# RC6 #323 — sterile control checkout preparation (local source, HOLD)

Base d9371c834ae8ce48151956d895f7366262586c9e /
050a64c441c90ddf3af685e31598837a0a95ebf2. Isolated local scope, no
existing workflow/issuer/runner/guard/mutex modification, no remote write,
credential, guest, test partition activation or release.

## ERROR → RCA → FIX → GUARD

The strict runner rejects persisted Git transport/credential config but has
no ingress to prepare a genuine detached checkout from separately
authenticated source bytes. A regular actions/checkout working copy is not
the runner's required sterile repository; a Git bundle verified by its
caller is not yet a byte-verified worktree. Existing synthetic fixture
constructs new miniature repositories, not the real source.

Introduce `prepare_sterile_checkout` in the independent stdlib-only
`scripts/rc6_control_source_preparation.py`. Its future trusted caller must
supply independently acquired/approved SHA256 of a **full local Git bundle**,
the exact 40-hex commit and tree and a private scratch directory. The helper:

- Rejects zero/missing/malformed pins, nonprivate scratch, nonregular/link
  bundle, changed input bytes or pin mismatch. Copies bounded source bytes to
  newly created private file and verifies before Git ingestion.
- Initializes a fresh repository with empty template, exact base config,
  explicitly sterile environment, no persistent credentials, hooks or
  network protocols. Verifies/unbundles locally without importing refs,
  rejecting prerequisites missing from this empty repository. No alternate
  object store, fetch, clone to remote, or candidate execution.
- Requires exact commit and tree, only regular tracked mode 100644/100755
  blobs, detached HEAD, no refs/remote/alternate store, exact harmless config
  keys (never prints values), clean Git status, and exact raw on-disk Git
  blob hashes and executable mode. Rejects e.g. checkout transformation even
  if Git reports clean. Bounds files, byte counts, command time; disposable
  scratch remains required. Erases only its own new scratch on rejection;
  temporary bundle copy is removed after success.

The helper does not obtain/authenticate pins or prove independent
custody/network isolation. Its result is local path plus explicit
`LOCAL_STERILE_SOURCE_CHECKOUT_MATCH_ONLY`, trusted provenance
NO_VERIFICADO and every release/runtime/admission flag false. Do not put
its private local path or raw bundle on public artifacts. No actual
control collection/run/issuer occurred. No native sandbox claim for Git
parsing; use trusted Git binary and private disposable scratch filesystem,
not a credential-bearing/candidate-writable domain.

## TEST → EVIDENCE

RED initial missing entrypoint, collection error: XML SHA256
8babe1f4fa9cb08a2c5f9fc67a7d6630c489d5e05250f83782ee0adb02323e52.
GREEN seven synthetic fixture tests, including wrong pins and commit/tree,
partial/incremental bundle, symlink/nonregular input, non-private scratch,
unsupported tree mode and malformed package.
Additional transformation regression; final eight tests, zero F/E/S,
Python 3.12.16, pytest 9.1.1, XML SHA256
baa832374f0b25ceb38a9464bcc9c3b754accd26b7aa6d787b41376118eab985.
No real control tests executed.

For separate **real-source checkout only** probe, use existing local Git
objects and newly constructed complete local bundles (the local hash
is not an independent authenticated transport anchor):

| Phase | Commit / tree | Local full bundle bytes / SHA256 | Exact tracked raw file count |
| --- | --- | --- | ---: |
| CURRENT | d9371c834ae8ce48151956d895f7366262586c9e / 050a64c441c90ddf3af685e31598837a0a95ebf2 | 11631559 / f19aab321e483523abe3437d64f2987c8ceb869fb84d8a424bfe92f30e834fc9 | 2076 |
| HISTORICAL | 5116bd6a51f06c34d5d238bc8ab5fae019e026ee / 303f21ea304929bf3fdae3e903a46b1ecbe157f9 | 3083410 / 518f6bc10a57e090e45d0ce1c5acf2c6020556b6165235380d6b62bc2e1bf9f2 | 252 |

Both completed exact raw worktree verification, detached HEAD, 0 refs,
0 remotes. Local sanitized JSON receipt SHA256
d374763a4d81a0c06055aea8fe294b6fabfe40cbcef81976b4482aeeb0b9f77d.
Disposable bundle/checkouts removed. Do not substitute local d9371c8
commit hash for remote candidate 86fe241bb3a1f0e1118ac0c89a4812738cd5ce7f
despite equal tree. New protected-main source identity must independently
be observed when actual custody becomes available.

## Actual control dependency custody — not yet acquired

Existing authenticated [run 52213335220, job
161462208640](https://github.com/mbalbo2023/Porota-trading/actions/runs/52213335220/job/161462208640)
observed CPython **3.11.18**, and 2026-12-28T02:58:46.4469530Z
(27 Dec 23:58:46 ART) successful installation of exactly nine wheel
distributions: pytest 9.1.1, PyYAML 6.0.3, cryptography 50.0.2, cffi
2.1.1, iniconfig 2.3.1, packaging 26.4, pluggy 1.7.0, pycparser 3.12,
Pygments 2.21.1. Filename observations distinguish cp311 PyYAML/cffi and
cp311-abi3 cryptography. The job log does not authenticate downloaded
wheel SHA256. The local executor has Python 3.12.16 only (3.11
unavailable); actual wheel bytes including cryptography 50.0.2 and
CPython3.11 PyYAML/cffi were not available in the examined recovered
dependency cache. Cached synthetic five-wheel allowlist has different
transitive versions (e.g. pluggy 1.6.0); cached runtime cryptography
50.0.1 must not be substituted. No actual real-control lock or
interpreter/pin qualification was created.

Next: after independently approved source/toolchain acquisition, pin
and authenticate exact interpreter+all nine wheel bytes and compatible
platform/ABI, preserve current/historical control scopes and time limit,
then run real-control collection and execution in separately reviewed
isolated environment. Private authenticated ciphertext custody and
protected same-run issuer remain separate missing gates. No release
authorization.

## Follow-forward review — bounded subprocess and pre-materialization

Base local 0351fb77ff90ea59fcd4061757193c237ca2231b. Independent
review identified two concrete gaps: `subprocess.run(capture_output=True)`
consumed entire stdout/stderr before checking stdout alone; selected
compressed tree contents were counted only **after** checkout had expanded
them. Neither a bundle byte ceiling nor a post-checkout byte ceiling
bounded those two operations.

Fix: read stdout and stderr concurrently with selectors, a single strict
combined live byte ceiling, monotonic time deadline, and a new process
session. Preserve only bounded stdout; never retain or print stderr.
On overflow, timeout, exit failure, or interrupted read kill the ordinary
Git process group. This is not proof of termination of an adversarial
descendant that escapes its session. Use `ls-tree -l` with exact pinned
tree, parse and sum every selected blob (including repeated paths), and
reject overflow/unknown sizes before calling checkout. The full input
bundle copy already has the 512MiB streaming read ceiling, exact
pin and stat check; Git pack/index processing may still expand internal
objects or consume RAM/disk, so a genuinely isolated quota-limited
disposable filesystem and trusted Git toolchain remain required. No
resource-isolation certification is emitted.

For path and configuration defense in depth, disable system and external
attributes in addition to ambient config/hooks/transport; check the
fresh repository's exact harmless local config prior to bundle ingestion
and after checkout. Traverse every parent directory relative to opened
directory FDs with `O_DIRECTORY|O_NOFOLLOW`, and the final file with
`O_NOFOLLOW`, not a check-then-follow absolute path. This rejects
symlink ancestors and prevents their traversal during the read; exclusive
private scratch ownership still required, no claim against arbitrary
same-UID concurrent tampering.

Initial self-induced test typo produced collection error (XML SHA256
11cdb3d81a45f7621788a9b1f0f771bca0e335898052a34f7ea46fcd3fad6d72),
corrected before evidentiary RED. Corrected pre-fix result: 22 JUnit
entries, 6 failures (including old selected oversize tree observed
actually reaching checkout), 0 E/S, XML SHA256
ba4547dcf89a5dbcbdf883cc1735817f1abcba9588a2fb41102b3abe5c6d7720.
Exact post-fix: 14 test functions, 22 JUnit entries including subtests,
0 F/E/S, XML SHA256
f01201d316d5ec354e1a4000fb8a15b6287134d05fa87e93a3d2cfecbae0eb30.
Actual subprocess fixture floods stdout and stderr separately, rejects
combined budget overflow while accepting an exact boundary, and proves
a started same-session descendant did not write its late marker after
timeout. Negative real miniature bundle proves checkout is never
called above pre-materialization limit; direct ancestor symlink fixture
rejects. Revalidated real local full-source checkout **only** on exact
d9371c8 and historical 5116bd6, since the helper execution path changed.
Same bundle hashes and 2076/252 files, same sanitized JSON bytes
d374763a4d81a0c06055aea8fe294b6fabfe40cbcef81976b4482aeeb0b9f77d.
No actual control test suites repeated, no hosted observation or credentials.
All HOLD and release authority limitations unchanged.

## Próximo ingreso real (precursor OFFHOST posterior al PR #1462)

Coordenada pública exacta observada por el conector GitHub contra
[actions/python-versions commit 955bee08215d4a64ebeed41119915bb55c1af231](https://github.com/actions/python-versions/commit/955bee08215d4a64ebeed41119915bb55c1af231),
versions-manifest.json, blob Git da5c27bfed40eba9f756f8d76f547dc630820144:
3.11.18 estable, [tag 3.11.18-40260280589](https://github.com/actions/python-versions/releases/tag/3.11.18-40260280589).
Ubuntu 24.04 x64: python-3.11.18-linux-24.04-x64.tar.gz. La variante 26.04
es distinta. Manifiesto confirma coordenada/nombre/URL, NO digest/tamaño/ID
del asset, bytes, intérprete/stdlib/ABI ni custodia. Siguiente recibo:
metadatos REST exactos y bytes acotados sin ejecutar descarga/instalador.

Precursor de doble ingreso usa dos bundles completos distintos, pines
separados del candidato/plan/plugins/namespace y directorios privados;
no ejecuta pytest ni autoaprueba pines. Dos bundles Git reales miniatura,
15 pruebas GREEN, 0 F/E/S, JUnit SHA256
d5c44df4b5d2e85e445cc58bad8714507138d362acbb2f5c79530c13db07dae6.
Falta runner protected 24.04, CPython/ruedas exactas, bundles autenticados
y transporte/custodia independiente de los recibos reales.

Verificador de ruedas cp311: con lock publicado exacto (SHA256
672aeda74e3fc5ea3c02ce85f1648718f89978efe036db70b479b1a4a52a4e24)
exige directorio privado con exactamente nueve nombres y bytes fijados,
sin alias, faltantes, adicionales ni cambios durante lectura. Verifica
identidad/ABI, METADATA/WHEEL/RECORD acotados, pertenencia y tamaños,
sin extraer ni instalar paquetes. RED 2 ausencias de componente; GREEN
6 tests/26 XML incluida arquitectura; final guard de enumeración
5 tests/25 XML 0 F/E/S, SHA256
c7afa4c2a4ba73c0c0b5d459504d73ca705ad756a4b5e38674f18f76d15aecc6.
WHEEL_CONTENT_MATCH_ONLY; actual wheel bytes, closure, installation,
interpreter, custodia y release siguen NO_VERIFICADO/no autorizados.
No eliminar el guard original de dependencias actuales ni activar lock.

Local integrated observation: CP311 official asset REST before/after, exact stream SHA/size, no extraction or execution; 57 JUnit 0 F/E/S. Nine exact PyPI wheel bytes, private staging, no redirect/install; 21 JUnit 0 F/E/S. Existing CI only gains independent protected-main push attempt1 receipt-only job, not a quorum input. 449 JUnit RED 1 obsolete exact job-name assertion, corrected while preserving required names and asserting observer outside quorum. GREEN 449, 0 F/E/S, SHA256 6f932069d349c3bd02edc8fbb19be87019a7b8fe6fcfe7b19a03d7756431fe2c. Plan b66b4963a1a887a53b1247fdc431a3f7f65886a37845080a36668233bb569c07 unchanged 78/19/95, no authentic bytes/install/closure/custody/release yet.

Local CP311 private-root inventory verifier, exact nine wheel payload/RECORD, ELF headers/ABI and fixed CP311 markers closure; 25 JUnit 0 F/E/S SHA256 53d47de0dc27358745020fb0eb4b73e491b35c1c2fa3ff20aa43d283bf0e70b5. Real independent archive and inventory pins absent; dynamic linking, import isolation, custody, release NO_VERIFICADO. No executable/installer or download.

### 28 Dec 01:59 ART — authenticated public metadata, successor only

Official GitHub connector release tag and direct asset repeated before/after
(returned JSON exact SHA256 release d4580a9bc9a2c0304cb00002bddc91b21c1c330bd3e1fe7394cf00a58258c098,
asset bc1ad30af161bb1a9186c0f7a54b1234fdbe829e25469bc5d1a107f56d610149).
Release id 423814510, 9 assets, immutable=false; exact Ubuntu 24.04 CP311
asset 676813336, 92610561 bytes, SHA256
099ef30fc27f0d7067a67be5a5fb7fd66154cfa1e4186c88f71c3a3070c81abc.
Metadata field content_type literally `application/json; charset=utf-8`,
not an assertion of archive payload format. Prior strict MIME regex rejects
actual metadata ASSET_BYTES_PIN (observed). Narrow exact tuple exception
retains all four metadata observations and all identity/size/hash pins;
reject parameterized labels elsewhere. No installer or asset bytes accessed.
RED 6 JUnit 1 failure SHA256 0be5480671da19d1cc452a44bf2a5d28d74ae6766e7f454f602b48cd5d93532f;
GREEN 63 JUnit 0 F/E/S SHA256 ea6b8de1dbce6fbdd7b9d8f6ade414dc21b57773713252bc7ce36a7be1329593.
Actual connector metadata validated in local projection (not public download),
receipt SHA256 fb34ea3bb9aacd6a54f005af27e16c33bfa2e83ef4c8539bae1e80952b8a2c05.
All byte/runtime/custody/release flags remain false. Do not cancel PR1463
source quorum; this correction is staged on a subsequent local scope.

### Two-role ingress/collection/execution orchestration (source-only)

Local commit 65eb51d10018f46dfbb61e1314f09538c17dc1ab: distinct collector and
executor roles, both HISTORICAL/CURRENT fresh sterile roots, exact independent
canonical anchor and both collections validated before either phase runs.
Binds run/attempt, distinct job IDs, plan, ingress, private runtime, full
collection and exact source pins. Requires explicit verified runtime adapter,
no ambient pytest fallback; real CP311 runtime adapter absent. Private
sealed output mode/files/hash/JUnit denominator and post-read identity guard,
no raw artifact/public authority. Synthetic stubs only, 19 JUnit 0 F/E/S,
SHA256 e1cdba3b53bdf13f6b12cf0d93994926828ad7730717a7a4d449572694fb286b.
Actual hosted transport, distinct role identity and execution remain blocked,
no issuer in execution domain. Not release evidence.

## Observación protegida de main posterior a #1463 — 28/12 ART

Merge exacto `473a437767af39d4987b112f1991495034ef543c`, tree
`f153c9e8b2e5f287e3bb1f4ac53b104188d02717`. CI PR #1463 run 52227605319:
14934 productivas + 5952 control, 0 F/E/S; ownership GREEN. No imagen ni
artefacto de release. Protected-main run 52229953053 attempt 1; tres ZIP
adquiridos y comprobados con los digests de GitHub:

- Toolchain artifact 18024021188, 2049 bytes SHA256
  `d520060f1f4f4b04f87a74958075783bc6476402ad3d92d214b46925746bb4d6`;
  JSON `b4d71c6e1733dd495c1b12183366589966b13ce77070db6bccd51833e2c35618`.
  OBSERVED COMPLETE, 4 paquetes firmados; pins coinciden con recibo anterior.
  No confianza del keyring del runner ni autoridad.
- Wheel artifact 18022349843, 3575 bytes SHA256
  `0bebd8dbd0d96557b2199d891cc08ee42352f07def695db8f78d0c89de72bc7e`;
  JSON `09208a49f3abda9bac9f28f720e24d0fc83fb2797118fd1d6197b9d6ee8ef24d`.
  ACQUIRED_WHEEL_CONTENT_MATCH_ONLY, 9 wheels, 7656936 bytes, public PyPI
  metadata verified. Extracción, instalación, cierre y custodia pendientes.
- CP311 artifact 18024116662, 560 bytes SHA256
  `f6075e21351beba87df61ed60a137465f44421d9ffab862617a217e624412c18`;
  JSON `84a99a63d5930de5b9911886865a0e5185231d732c1a6780e67fd8f8a63fdfdb`.
  BLOQUEADO `RC6_CP311_PUBLIC_OBSERVATION_HTTP_IDENTITY`; no adquisición de
  bytes. Job success sólo acredita recibo. RCA inmediato: diagnóstico previo
  no distinguía etapa/status/condición. Fix `9dd430d6` -> `1d5b710`: enums
  acotados y HTTP status numérico, sin URLs, headers, error text; mismas
  restricciones TLS/redirects/límites. RED 17/17 XML
  `0262ad77709925f0fe60936b59c2cfeefe285b4a967f9812cdb1ac84d7babd01`;
  GREEN 80/80 XML `5744d6feeae1198f403057af7e0691a659bed3d4cb49a5a21a70634908cd76b9`.
  Causa HTTP externa NO_VERIFICADO hasta nueva observación exacta.

Canario 52230298051 job 161516342228 sobre SHA exacto: preparación GREEN,
ambos tests namespace RED `PROBE_UNSHARE_PERMISSION_EXIT_1`, current/issuer
omitidos, consumer HOLD. Log sanitizado SHA
`b238d36434ec7768ed7626b12c59eed4c782b5a00058a52aee5c418cae0df562`.
El host rechazó unshare; política subyacente AppArmor/seccomp/otra todavía
NO_VERIFICADO. No deshabilitar restricciones ni modificar el host; identificar
soporte explícito de un perfil existente o VM autorizada con checks equivalentes.
No repetir canario sin fix. Sin cambios en droplet ni autoridad de release.

### Lanzamiento CP311 y diagnóstico de capacidad, candidato sucesor

Se integró el perfil estricto (`db626eb`) y su hook (`5bf4155`): el runtime
privado CPython 3.11.18 monta sólo la raíz aprobada RO, argc/flags exactos
`-I -S -B`, stdlib antes del overlay, bootstrap y CHECK originales byte a
byte. La etapa explícita no admite el intérprete ambiental como fallback;
requiere un drain tipado y evidencia sellada por etapa, antes de ligar job,
contrato y digest de runtime. La vía legacy permanece sólo no autorizante.
Dos roles independientes siguen sujetos a custodia externa real, no a una
aserción del adaptador. El CP311 descargado/relocado y el enlace dinámico
no fueron ejecutados ni certificados. Regresión focal integrada 640 entradas
0 F/E/S XML `3eb76c00ecd460dcef0c38f11c53ae5290cd39f6c01935a6d95776aa9db61c31`.

RCA del canario: `unshare` se ejecuta antes de bwrap, por lo cual un perfil
bwrap aislado no explica ni resuelve por sí solo el rechazo. No alterar
AppArmor/sysctl/privilegios ni fallbacks. Se incorpora al mismo job
read-only existente de observación de dependencias un recibo acotado de
capacidad del runner (`bfa3df8`): escalares AppArmor, categoría etiqueta,
metadatos y hash de tres archivos exactos, sólo coincidencias de nombres
conocidos de perfiles activos; sin contenido raw ni cambios de configuración.
El recibo se conserva incluso cuando falla HTTP, sólo tras gate de contexto
protegido, nunca con transporte inyectado. No atribuye causalidad al LSM ni
prueba identidad del perfil cargado o equivalencia de un runner diferente.
55 entradas 0 F/E/S XML `146afde1228bb862503560f3a64288b6228afdbcd38b6a6218a641976041f26e`;
guard/docs/observadores 438 entradas 0 F/E/S XML
`61328e24b669828d7a4e4f5871f194a04da6443179c9248faaf93aea37354077`.
Source-only, SOURCE_BRIDGE_HOLD, no release authority. Observaciones físicas
pendientes y no repetición de canario hasta solución verificable.

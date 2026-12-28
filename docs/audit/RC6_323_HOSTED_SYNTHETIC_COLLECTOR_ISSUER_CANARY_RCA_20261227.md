# RC6 #323 — Sucesor manual de canary hosted collector/issuer sintético (HOLD)

**Base aislada:** `f91f437199316d77cf85748866a371eb5fe9e56f`.
**Estado:** DESARROLLADO y QA local; propuesta de PR **posterior** al merge de
fuente HOLD, no publicación/activación/dispatch remoto. El head source-only
que se está verificando no se modifica. Hosted real, suite real, custodia,
canal privado, autoridad y runtime NO_VERIFICADO.

## ERROR → RCA

El canary anterior de cuatro jobs `if: false` era un espécimen inerte. Los
fixes collector namespace + ingreso sellado tenían sólo canary local. Era
necesario un camino ejecutable en un futuro GitHub-hosted revisado, sin
confundir ejecución sintética, transferencia de prueba y receipt de release.
Un green por jobs skipped tampoco constituye evidencia.

## FIX → GUARD (propuesta futura exclusivamente manual)

Mismo path `.github/workflows/rc6-control-provenance-canary-readonly.yml`,
concurrency específica y no cancel. Sólo `workflow_dispatch`, ref main
protegido, repo y repo ID exactos, actor/triggering_actor y actor ID exactos,
run_attempt=1, input SHA exacto igual a github.sha. Checkout por SHA, action
pin inmutable, persist-credentials false, job contents:read únicamente;
consumer añade actions:read. No environment, producción, host secret,
workflow fanout ni autoridad de release. Terminal consumer `always()`
rechaza contexto/predecessors incorrectos y acaba **siempre exit 79**;
una observación match aparecerá únicamente en evidencia/log específico,
no en conclusión verde. No disparar este camino como parte de Predeploy.

1. Job “Synthetic historical transport” ejecuta **canary de kernel** de
   doble fork/setsid, timeout y runner sintético bajo
   `RC6_REQUIRE_NAMESPACE_CANARY=1`, no suite histórica. Instala versiones
   exactas aprobadas `bubblewrap`/`util-linux` en VM hosted efímera, coteja
   dpkg + SHA256 de unshare/bwrap/setpriv; exige Python 3.12 bin pin y UID/GID
   no-root; venv aislado con cinco wheels exactos `--require-hashes`, sin
   deps implícitas, pip check. Si tools/namespace/instalación no disponibles,
   rojo sin fallback. No hay instalación/producto real en droplet.
2. Job current ejecuta `run_control_partition` strict real con checkout
   **miniatura sintética** revisado (3 nodos reales en namespace), separa
   outputs y sella los 3 bytes files tras drain. Transporta un fixture
   acotado Base64 via job output (máximo 48 KiB, 8 KiB por miembro). Los
   bytes HISTORICAL son **test witnesses fabricados de manera explícita**,
   nunca ejecución de la suite histórica. No usar canal job output para
   datos/manifest/JUnit privados reales; el fixture no contiene datos de
   producción y el propósito es testear separación de jobs.
3. Issuer runner separado no ejecuta código del checkout candidato. Driver
   hosted revisado liga main SHA/workflow/run/attempt, scope sintético exacto,
   colección independiente de nodos sintéticos y bytes/acotaciones; llama
   al `propose_sealed_control_receipt` existente. No publica ni loguea el
   receipt con shape de release comparado internamente. Único artifact:
   `rc6-synthetic-control-transport-<run>-<attempt>` con un JSON schema
   `rc6.synthetic-control-transport.v1`, automatic_go=false, immutable
   upload (pin action, overwrite=false, 1 día, error missing).
4. Consumer read-only usa R163 REST client y descarga **raw ZIP** sin
   trasladar bearer al redirect. Re-fetchea current main ref y bytes exactos
   del workflow al SHA aprobado, actor y repo IDs, workflow ID, exact
   run/attempt, cuatro jobs y único artifact; proyecta campos necesarios,
   verifica ZIP con el contrato existente y reobserva. Resultado
   `HOSTED_SYNTHETIC_TRANSPORT_MATCH_ONLY` sólo tras lecturas reales
   autenticadas, `real_github_observed=true` únicamente como observación
   sintética, `trusted_provenance=NO_VERIFICADO`, flags todas false. Falta
   campo REST, drift, ambigüedad temporal, ZIP no soportado o fallo
   precedente → HOLD, sin inferir observación. El consumer termina HOLD
   incluso si match completo, para que ningún workflow success equivocado
   sea admitido como autorización.

Extensión aditiva exacta `source_hold_hosted_control_canary_revision_20261227`
conserva row/pin original inerte, siete compact pins, metadata extension,
paths y catálogo de producción sin cambios. Hash row independiente
`b4d8732e8758475059053c4c3a48fd26ad824d8a449dfca773419c8066d75f65`,
ocho archivos exactos pinneados. `SOURCE_BRIDGE_HOLD`, configured_ref null,
ninguna exclusión, artifact admission, runtime authority o GO. El guard
fuente sólo autoriza la definición sintética revisada, no su ejecución. Si
se quita el nuevo row, guard vuelve a exigir specimen literal-inerte.
Se repinea sólo el source blob/SHA256 del mismo test guard fixture (no
cambio de scope ni selector en plan dual).

## TEST → EVIDENCIA local

- RED inicial collection: error typo string de test, 1 caso, 0 skips; SHA256
  XML `324a60882c4cdc60d4d8f4d7d3153f1b10e9788c5f4d93a17a79a252fe933858`.
- GREEN intermedio 180 casos/180 entradas, cero F/E/S; SHA256
  `88996942aaacf931c7fcaf044de387461091ec7293ee68a5fc7a6f13ff943583`.
- GREEN final 202 casos / 265 entradas agregadas, cero F/E/S, exit 0,
  `RC6_REQUIRE_NAMESPACE_CANARY=1`, Python 3.12.16. SHA256 XML
  `f5fb95f02f2488834c258fd54d9adf01f8856a412a9c4e514fc635312c378489`,
  timestamp `2026-12-28T00:35:21.257920+00:00` (27/12 21:35:21 ART).
  Scope canary, guard, collector runner, issuer. Pruebas de gates, outputs,
  permisos, env, actor exacto, pin, checkout, terminal HOLD, drift, REST
  projection/ZIP sintéticos, real namespace local + collector → issuer
  wire, rechazo scope/no release. La prueba REST usa client inyectado
  explícitamente y no habilita `real_github_observed`.
- Verificados SHA256 de los cinco wheels locales exactos contra lock (no
  verificada adquisición vía PyPI hosted). `python -m
  scripts.rc6_dual_suite_plan` exit0 digest
  `360d3088e14f7254815a00a88858c102cc0cb712d0c69692fb2c5a1234fc7619`;
  guard real local exit0, 9 paths, HOLD, runtime NO_VERIFICADO.

## Secuencia externa de activación para la revisión **siguiente**, no este commit

No despachar sobre rama de trabajo/PR ni mutar candidato source-only en
curso. Tras merge de fuente HOLD, revisar este sucesor aislado en PR y sus
exactos SHA/tree y CI. Revisar los pins de actions checkout/upload contra
releases upstream, package/wheel availability y bytes del runner image
independientemente (no se consultaron endpoints externos ni actionlint
local). Reconciliar política Actions: confirmar que este path específico
sí está admitido por la policy y que no reabre ninguno de los 59; conservar
HOLD release y autoridad remota. Obtener fuera de este workflow el workflow
ID, SHA256 exacto, commit main, versiones apt y SHA256 binarios de la imagen
Ubuntu hosted aprobada. No usar hashes autogenerados por este mismo run para
simular pins independientes. Si no existe evidencia previa de la imagen,
observación read-only separada autorizada, sin credenciales, antes de
aprobar los pins. Sólo actor autorizado despacha una vez en main por UI o
GitHub Actions API con inputs `expected_sha`, `workflow_sha256`,
`workflow_id`, `bubblewrap_version`, `util_linux_version`,
`unshare_sha256`, `bwrap_sha256`, `setpriv_sha256`, `python_sha256`.

Esperar terminal failure HOLD; auditar metadata run/attempt, los tres jobs
predecessors exactos success, consumer y log `HOSTED_SYNTHETIC_TRANSPORT_MATCH_ONLY`
con raw artifact SHA256 REST. Si no match, RCA/fix-forward en nuevo PR; no
relajar pins o gate temporal, no rerun attempt 2. El hosted canary sólo
reduce incertidumbre de namespace + collector sintético + issuer +
transport de artifact disjunto. Aún se requiere adquisición real de
colección e independencia de ancla y transporte privado autenticado/cifrado
para tres archivos reales por fase, issuer autorizado y protección remota
antes de CONFIGURED_MAIN y Predeploy V2; ninguna acción del host aquí.


## Fix-forward: vínculo explícito fixture → issuer → ZIP (schema v2)

El registro histórico anterior describe la revisión v1. En revisión v2 se
reprodujo por regresión que un ZIP sintético correcto del mismo run/attempt
sin ningún compromiso del fixture ni resultado issuer era admitido como
match. No era GO, pero tampoco demostraba el encadenamiento pretendido.

Se requieren tres compromisos SHA-256 no nulos: CURRENT emite el del fixture
decodificado y canónico; ISSUER comprueba ese valor, ejecuta la comparación,
emite sólo el hash canónico de su receipt interno y el hash exacto de los
bytes de su envelope v2. CONSUMER lee los outputs exactos de esos jobs,
contrasta los dos valores del envelope y el hash del member extraído del
ZIP REST independientemente del digest del archivo ZIP. El envelope no
contiene ni reproduce un receipt de release. Falta o desacuerdo → HOLD.
Mutar cualquiera de los dos compromisos, aun resellando ZIP y wire,
o cambiar sólo la representación del JSON → rechazo.

Este vínculo demuestra concordancia interna de un ensayo sintético bajo
fuente revisada, **no** autenticación independiente del productor: los
compromisos provienen de outputs GitHub Actions `needs`, no de una firma ni
de una segunda lectura REST de dichos outputs. No se infiere autoridad de
artefacto, runtime, release, custodia física ni GO; el terminal sigue 79.
No se ejecutó el ensayo hosted ni se publicó un artifact real en este frente
OFFHOST; resultado remoto NO_VERIFICADO.

Evidencia focal local:
- RED (legacy unbound admitido): SHA256 XML `b79fc1f2deb4d17c753b20cc997240a09574bbe5dcf6ed17dd9dbf4712026ffb`.
- GREEN comparador/transport tests, 34 casos: SHA256 XML `cd21d4981ebe4c9f5727f5211b996c6d74552a507f14e88cf9538d47230a645d`.
- GREEN kernel obligatorio + wiring CLI, 2 casos: SHA256 XML `19fec142e97ce13fee6073f1adbce373e2304d1b449d216590f1e7c132be2023`.
- GREEN guard exacto de catálogo/revisión y 5 mutaciones semánticas de rutas de compromisos, 22 casos: SHA256 XML `7f4ce0a3fbe1c3fca588d3bb56f909a4af97ac2c8774e35adbd0eadca8c2d43a`.
- Pin row hosted v2: `6bccbb4a6ef246a4560cae92cf32106c3a056a60e19bc57294e6b0309588f790`; retiene alcance y HOLD, distinto del hash histórico v1 anterior. No se alteraron roles ni paths operativos.

## Fix-forward preparación de herramientas

El canary sintético aún invocaba sudo apt-get update/install, incompatible
con la procedencia independiente requerida del archivo Ubuntu. Ahora conserva
las nueve entradas y verifica util-linux instalado, versión, bytes de
namespace y Python exactos; obtiene bwrap de sólo el catálogo corriente
firmado por el ancla fijada fuera del keyring del runner, comprueba DEB
identidad/tamaño/digest y ejecutable, y únicamente instala el ejecutable
ausente con la operación fija root:root 0755. Nunca hace instalación APT,
ni reemplaza util-linux/Python ni toca secretos. El canary permanece HOLD.
RED 10 fallos por ruta insegura; GREEN 25 pruebas focalizadas, 0 F/E/S
(incluyendo el fixture namespace kernel local y drenaje), XML SHA256
31ba9a8704e288c4cc45ebc7f563ee6fc98ef3e64d7e1ce4c315e0f9824c870e.
No se ejecutó APT ni sudo reales ni un canary en Actions.

Integración de los tres frentes: 869 JUnit entradas (868 PASS, 1 fallo,
0 E/S), SHA256 d037f491fab59fe4f93e629581124555bf6c7be9740b449b15150448ec3485b5.
La mutación de un helper compartido era rechazada por un guard distinto
del esperado: el nuevo pin de canary era el primer guard en observarla.
Fix-forward: exigir precisamente ese guard para el helper compartido y
agregar mutación independiente del helper exclusivo de binding para
mantener ambas defensas. Regresión focal subsiguiente: 24/24, 0 F/E/S,
SHA256 44ea8459aa1e1d7403d84fd92f2eae7818a3b962ae5374cf09d2d1e43f028bd5.
No se relajó política ni se alteró un workflow; próxima validación CI
de la fuente exacta aún pendiente.

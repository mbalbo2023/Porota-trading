# RC6 #323 — aprendizaje verificable de incidentes

Scope READ_ONLY (observación histórica) / WRITE_OWNER (mecanismo offline). Base
`7a34be0440b24be742e1d11b57672755a3ca9cb7`. Estado del presente mecanismo:
DESARROLLADO, no publicado, no desplegado. PAPER/SHADOW ONLY. No GO, rollback,
resize, reinicio, mutación de DB, contacto con proveedores ni órdenes reales.

## Fuentes de verdad y reglas

- Las matrices ya auditadas son [Predeploy 1696–1715](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8106337571)
  y [Deploy 303–322](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8106332208).
  Las correcciones posteriores se documentaron en
  [1716](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8106815541),
  [1717](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8107302136)
  y [plan de continuidad](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8107589443).
- En el comentario de Deploy se invirtieron los identificadores de #307/#308;
  el vínculo correcto según los runs es #307=50716183673, #308=50730849026.
  No se deduce ningún RCA de los nombres de steps, código de salida, mensaje
  libre, excepción genérica ni ausencia de artefacto.
- Registro anterior: `signatures=[]`. Registro nuevo: siete firmas tipadas
  observadas, por run y attempt, con job, source SHA/tree, image ID, comentario
  revisado, PR/commit fix, guard, test y run posterior. Estado EN_GITHUB de
  los fixes históricos; no implica que cada caso se haya validado
  físicamente en el candidato #323. El digest del fichero histórico original
  no estaba disponible como descarga en esta revisión; no se inventa ni se
  obtiene de una proyección. Los nuevos análisis calculan y cotejan SHA256
  de los bytes exactos.
- Una coincidencia **REGISTRY_MATCH_REVIEW_REQUIRED** es de firma/síntoma,
  no de causalidad. Seguimos dejando `confirmed_rca_count=0`,
  `root_cause_confirmed_by_analyzer=false` y `NO_AUTOMATIC_GO`.
  La historia y los recibos sustentan los fixes anteriores, no habilitan
  aprobar promoción/reintento ni cambiar una condición válida de seguridad.

## Inventario individual — Deploy V2

20 runs #303–322, 21 attempts; 12 GREEN, 8 runs RED (9 attempts), sin
cancelaciones en esta ventana. GREEN significa que los seis controles de la
auditoría integral quedaron acreditados en los runs ya revisados, no GO de
otro SHA. Los campos de los seis recibos tipados se contrastaron de nuevo
sin repetir el resto de la auditoría de logs.

| Deploy | Run ID | Resultado / primer fallo | RCA, control permanente y apertura |
|---|---:|---|---|
| #303 | 49702472469 | GREEN | Validación histórica integral. |
| #304 | 49800227920 | GREEN | Ídem. |
| #305 | 49906216114 | GREEN | Ídem. |
| #306 | 49919216573 | GREEN | Ídem. |
| #307 | 50716183673 | GREEN | Ídem. |
| #308 | 50730849026 | GREEN | Ídem. |
| #309 | 50856325962 | RED: EXIT/Ledger | #1418 typed SQLite y resume. Subtipo SQLite original UNKNOWN; no firma de registry. |
| #310 | 50859154228 | RED con instalación física: Scalping `SQLITE_INTERRUPT` | Job 156976074071; #1418 página/presupuesto/cursor, guard `rc6_scalping_retrospective.py`, `test_rc6_scalping_roster_budget.py`. #311 GREEN. SQL exacto que fue interrumpido NO_VERIFICADO. |
| #311 | 50868748509 | GREEN | Verificación histórica. |
| #312 | 50899455802 | RED integral con runtime instalado: replay no clasificado | #1420, replay acotado y fallo tipado. Excepción original del replay UNKNOWN; no firma de registry. |
| #313 | 50937859294 | GREEN | Verificación histórica. |
| #314 | 50958002908 | GREEN | Ídem. |
| #315 | 51172573605 | RED preflight: `DEFERRED_LEARNING_CONTINUITY_BLOCKED`, `UNBRIDGED_EVIDENCE` | Job 158046039718; #1423 custodia exacta incompleta, guard `porota_rootless_host.py`, `test_rc6_deferred_incomplete_custody.py`; #316 GREEN. No equivale a completar aprendizaje ni permite descartar evidencia. |
| #316 | 51192957463 | GREEN | Verificación histórica. |
| #317 | 51210335664 | GREEN | Ídem. |
| #318 | 51359720485 | RED preflight `OWNER_BUSY` | Job 158676511749: mismo PID de lector collector 11/11, EX esperado 240s, [evidencia](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7997600565). #1427 writer intent/drain, guard `porota_rootless_jobs.py`, `test_porota_rootless_jobs.py`. Otro OWNER_BUSY puede ser un lock legítimo: revisar. |
| #319 a1 | 51387905905 | RED `OPEN_FUND_WINDOW` | Gate de política esperado, no bug ni firma contorneable. |
| #319 a2 | 51387905905 | RED integral, replay 0; PAPER retrospectivo `RETROSPECTIVE_QUERY_TIME_BUDGET` OPERATION_RECONCILIATION; Scalping `SCALPING_RETROSPECTIVE_TIME_BUDGET` REPORT_BUILD | Job 158777332652; #1428 pause/índices/replay offhost; `rc6_paper_retrospective.py`, `test_rc6_320_controller_resource.py`, `rc6_scalping_retrospective.py`, `test_rc6_scalping_roster_budget.py`; #320 replay1117 y componentes retrospectivos completos, fallo CF distinto. No leer este run como GREEN integral. |
| #320 | 51899140301 | RED integral con instalación: CF `SQLITE_INTERRUPT` | Job 160458240745; #1429 acota handler CF y no traga interrupción; guard `rc6_counterfactual_close.py`, `test_rc6_counterfactual_close.py`. SQL exacto original NO_VERIFICADO. #322 GREEN; el contrato candidato separa CF del deploy. |
| #321 | 51906161069 | RED preflight `COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED` | Job 160480655101; #1430 pasa contexto rootless explícito, `rc6_operator_paper_rearm.py`, `test_porota_rootless_host.py`. #322 GREEN. La pausa conserva validación fail-closed. |
| #322 | 51943299218 | GREEN | Auditoría integral histórica 12:04:40 UTC. No acredita #323. |

## Inventario individual — Predeploy V2

Ventana fija original: 20 runs #1696–1715; 16 RED y cuatro cancelados
por reemplazo. Los 16 RED bloquearon quorum, sin artefacto candidato ni OOM
según los logs revisados. Los cuatro cancelados **no** son RED de código.
La columna mecanismo es el fallo observado; no se atribuye un código tipado
al test por su línea de traceback.

| Predeploy | Run ID | Mecanismo / estado histórico |
|---|---:|---|
| #1696 | 51969389210 | RED capability warmup :723; subtipo typed UNKNOWN. |
| #1697 | 51970703796 | RED rootfs useradd :68; UNKNOWN. |
| #1698 | 51973235762 | CANCEL, reemplazado por #1699. |
| #1699 | 51974258223 | RED offline candle :271; UNKNOWN. |
| #1700 | 51978836913 | RED requirements lock155 :178; UNKNOWN. |
| #1701 | 51980495167 | RED manifest155/SDK :20; UNKNOWN. |
| #1702 | 51982264730 | RED rootless cleanup :2211; UNKNOWN. |
| #1703 | 51984931359 | RED archive timeout :298; UNKNOWN. |
| #1704 | 51987398981 | RED EXIT reconnect :119; UNKNOWN. |
| #1705 | 51993201001 | RED FI expiry :132; UNKNOWN. |
| #1706 | 51997219656 | RED Shadow :82; UNKNOWN. |
| #1707 | 51999219467 | CANCEL, reemplazado por #1708. |
| #1708 | 52000782306 | RED Shadow :114/debt :51/MaxHold :46; UNKNOWN. |
| #1709 | 52004297806 | RED debt y MaxHold; UNKNOWN. |
| #1710 | 52006646997 | CANCEL, reemplazado por #1711. |
| #1711 | 52007558775 | RED, 12 observer/policy/BYMA/scalping/PIT/EOD; UNKNOWN. |
| #1712 | 52012622177 | RED nested receipt; UNKNOWN. |
| #1713 | 52015697056 | RED dashboard :257/:405; UNKNOWN. |
| #1714 | 52017637041 | CANCEL, reemplazado por #1715. |
| #1715 | 52019481180 | RED WARM vs DISCOVERY :427; UNKNOWN. |

Fix-forward ya continuado: #1716 (52025419826, job160859169656) produjo 16/16
diagnóstico, 21 de 24 subsets PASS, tres RED, OOM0; #600 near-deadline y
dos AF_UNIX path-length (110 bytes reconstruidos; OSError sin mensaje
original tipado). #1717 (52028020043, job160867473414), 15/16 GREEN,
mismatch de diagnóstico de peer no registrado (línea55); no se acreditó un
bypass de autorización. Estos casos están documentados, no se incorporan al
registro como excepción genérica/OSError ni como una falsa equivalencia de
autorización. La corrección socket/test corresponde al scope de otro owner.

## Mecanismo permanente

`scripts/rc6_rca_typed_receipts.py` recibe exclusivamente un JSON de receipt
acotado, de schema conocido, y metadatos independientes del run/job/artifact.
Anexa source SHA, tree, image, run, intento, job, UTC y digest de bytes,
revalida el contrato del relay de learning y exige checks/componentes
coherentes antes de mapear firmas exactas. Los datos no allowlist se
descartan, no se copian paths, texto, stacktrace, credenciales, argumentos
de tests, payloads ni datos de la rueda. Los recibos code-tests sólo acreditan
fase FAIL/UNKNOWN; un nombre de test u OSError no es prueba de subtipo.
Un recibo sin identidad, bytes con digest distinto, JSON duplicado/no finito,
o relay contradictorio se rechaza sin volcar datos. Un recibo GREEN no es
incidente. Una cancelación que no produce receipt permanece sin firma.

Uso offline, con fichero de metadatos extraído y revisado independientemente
del run (campos estrictos: `run_id`, `run_attempt`, `job_id`, `source_sha`,
`source_tree`, `image_id`, `timestamp_utc`, `evidence_sha256`):

```sh
python -B scripts/rc6_rca_typed_receipts.py --receipt ruta/receipt.json \
  --metadata ruta/actions-metadata.json > ruta/rca-observation.json
```

El adaptador no obtiene ni autentica artefactos de GitHub; la huella local
evita mezclar bytes, no sustituye la recuperación confiable. Para ampliar el
registro hace falta un nuevo RCA revisado de firma tipada, dimensiones exactas
y provenance comprobable, fix SHA, guard/test existentes, comprobación de
recurrencia y run posterior con resultado especificado en la matriz.

### Integración workflow desarrollada (ejecución pendiente)

Predeploy y Promote incorporan un consumidor diagnóstico `if: always()` con
`continue-on-error: true` y artefacto separado. La identidad del job y attempt
se obtiene por la API de Actions con permiso read; la fuente/árbol/imagen
provienen del checkout exacto y la imagen probada, o del recibo de descarga
verificado independiente. El bridge sólo publica JSON saneado de observación.
Sin recibo, identidad independiente o coincidencia exacta, emite NO_VERIFICADO
y no inventa subtipo; no modifica el gate, el resultado del job ni las órdenes.
La prueba local incluye la selección exacta de job/attempt y rechaza ambigüedad.
El primer run real de este bridge, incluyendo recepción del artefacto, queda
NO_VERIFICADO hasta ejecutar el candidato. El registry revisado se amplía
mediante PR y defensa permanente, nunca mediante automerge ni auto-GO.

### Defensa del scope de observación (patch local posterior a fc94ecd)

El schema `rc6.rca.workflow-observation.v2` agrega alcance y custodia del
recibo (incluso con cero eventos), y conserva `run_conclusion=NOT_OBSERVED`.
El step ocurre antes del resultado final de workflow: un code-tests PASS no
afirma que funcional, Dashboard, export o promoción terminen GREEN. El
bridge obliga la correspondencia kind→schema, workflow_name y job/head SHA
exactos; en Predeploy el head es candidato, en Promote es la revisión
productiva checked-out y puede ser distinta del source del paquete.
`LOCAL_RECEIPT_BOUND` expresa custodia de bytes locales, no autenticación
independiente del artefacto (`NOT_ATTESTED_BY_BRIDGE`).

Una instalación física saludable y un audit integral RED son estados
distintos. Cuando el runtime.json registra integral_audit BLOQUEADO, se
emiten incidentes UNKNOWN por checks fallidos allowlisted, o UNKNOWN
genérico si la evidencia de fallo integral carece de desglose. Un host
RED propagado al audit sin checks independientes no se cuenta dos veces.
Ninguna coincidencia pasa a ser causalidad automáticamente.

Consultar y conservar la conclusión del run completo, sumar otros
recibos (funcional/dashboard/export), y recuperar el fichero original de
un RED son tareas de revisión posterior separadas. Este patch no consulta
conclusión futura, no modifica gates y queda DESARROLLADO hasta integración
y prueba real en el próximo corte autorizado.

### Regresión del consumidor de diagnóstico serial (#1718)

[Predeploy #1718, run 52034757322, job 160889411955, intento 1](https://github.com/mbalbo2023/Porota-trading/actions/runs/52034757322/job/160889411955)
fue RED con 16/16 shards intentados, 24 subsets (dos RED), functional PASS y
sin evento OOM. El receipt externo conservaba sólo el primer test en sus
campos top-level y ambos en `diagnostic_scan.subsets`. El consumidor anterior
produjo una única observación UNKNOWN sin coordenadas. El
[RCA revisado](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8108677367)
identificó los dos asserts obsoletos de texto Compose; la reparación de
esos tests es un cambio de otro scope. Una AssertionError y una línea no
constituyen una firma causal para el futuro.

El fixture local `tests/fixtures/rc6_predeploy_1718_code_tests.json` se
reconstruyó de los recibos saneados del log (SHA256 del listado code+functional
`15e1b69e9be18de848ebe0ed65e5ddbcc82ca6fce0c6039cdb0b26e8ae283182`).
La serialización ordenada con newline coincide byte-digest
`7877896385ca192d8f2d811354be07f3ec95c48602258562c3ee06c3d24d4ae9`
registrado en el artefacto RCA autenticado por digest de GitHub. No se
incluyen stdout, JUnit, argumentos pytest ni datos de rueda.

El consumidor revalida estructura, índices y scopes únicos, estado de scan,
cantidad de shards y listas de bases/detalles acotadas del productor.
Conserva todos los tests estáticos de subsets RED con custodia de ejecución
completa, excepción/fase y coordenadas source-only cuando son comprobables.
Con scan parcial preserva sólo datos de subsets completos y deja las otras
fallas sin atribución individual. Un scan inválido conserva el FAIL/UNKNOWN
del receipt envolvente, con `diagnostic_scan.state=REJECTED`; listas truncadas
o detalles ausentes conservan sus gaps. COMPLETE describe el recorrido
reportado por el productor, no garantiza ausencia de truncamiento ni
reemplaza su quorum de identidad. Los dos incidentes #1718 resultan
UNKNOWN separados por observación (no causa confirmada por el analizador):
dashboard L105 y acceptance L409, ambos AssertionError/call. NO_AUTOMATIC_GO
permanece inalterado; el bridge no se convierte en gate ni concede excepción.

### Lecciones y pendientes conservados

Conservar el principio ERROR → RCA → FIX → GUARD → TEST → EVIDENCIA.
Abortos de concurrencia son eventos de scheduling; serializar publicación de
un candidato y no perder diagnóstico por reemplazos. Separar instalación,
salud física y auditoría integral; no confundir presupuesto/contención con
OOM ni usar resize como solución. Preservar un código de fallo tipado,
su fase y componente en ambos extremos del relay. Antes de afirmar
recurrencia de una causa, contrastar artefacto, logs saneados, tests y contexto.

Subtipos pendientes: SQL específico original #309/#310/#320; excepción
replay original #312; códigos tipados de todos los RED históricos Predeploy;
causalidad de cualquier futura coincidencia. Los patches anteriores y los
sucesores observados no aportan esos detalles retrospectivamente.

## Lecciones ejecutables — actualización 26/12 ART

El operador prioriza convergencia de `main`, contratos CI y arquitectura antes
de un nuevo Predeploy. [Mandato](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8108788510).

| Incidente y causa | Defensa permanente | Evidencia | Estado |
|---|---|---|---|
| #1718: dos tests exigían texto de comentario Compose legacy que cambió al corregir documentación. | `scripts/rc6_compose_contract_guard.py` valida YAML/policy/roles/imagen/legacy antes del build y en el mismo artefacto; `test-policy.yaml` prohíbe prosa de config como contrato conductual. | Tests originales y `tests/test_rc6_compose_contract.py` con negativos; 89 pruebas focalizadas. [RCA reproducido](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8108677367). | DESARROLLADO, no Predeploy GREEN. |
| #1718: observador RCA resumía fase genérica pese a dos fallos tipados. | El relay `rc6_rca_typed_receipts.py` / `rc6_rca_workflow_observation.py` conserva cada fallo del scan; rechaza identidad incoherente y no infiere causa por AssertionError. | Fixture `tests/fixtures/rc6_predeploy_1718_code_tests.json` hash exacto `7877896385ca192d8f2d811354be07f3ec95c48602258562c3ee06c3d24d4ae9`; 89 tests/12 subtests offhost, dos UNKNOWN. | DESARROLLADO. |
| Diagnóstico local 555: cuatro fallos con `/tmp` tmpfs 1.5 GiB libres; baselines idénticos `DEFERRED_DISK_RESERVE`/`PAPER_PLANNED_DISK_RESERVE`. | Reusar `_disk_backed_temp_parent()` del runner; verificar tipo filesystem/capacidad antes de cualquier suite; no bajar reservas. | JUnit 555: 551 PASS, 4 FAIL `ee338793f3c9013551d591cb28de3137ecc54e753a5d5361ead0055ba9de8896`; base 4 FAIL `dc464a67387be5a2c6df76f0e60380f9f412660b8314316724b845a146376163`; scratch disk 4 PASS `2100ad14ccb9d984b091718367b26e2056aa15010fe38987c0502e990ad5e0aa`. No afirmar único quorum. | RCA entorno confirmado, no defecto runtime. |
| Latencia inventario histórico: 372×1167 regex sobre 13.63 MB. | `rc4_module_inventory.py` indexa tokens ASCII en una pasada y conserva regex para stems no ASCII/puntuación; sin cambiar reglas de clasificación. | `tests/test_rc4_module_inventory_refs.py` + test existente: 4 PASS. Muestra 28 archivos 17.715s→0.072s; corpus completo oráculo independiente igual; nuevo build 7.906s. No extrapolar tiempo total viejo. | DESARROLLADO, CI remoto pendiente. |

[Matriz 16 RED y defensas permanentes](https://github.com/mbalbo2023/Porota-trading/blob/274d46753561a404eb69efd847f58e0382b61ec7/docs/audit/handoff_2026-12-26_323/followup-proposals/PREDEPLOY_RCA_EXECUTABLE_TRACE_DELTA.md).
Dos subsets no acreditan PASS individual (#1697, #1702); no cerrar por
ausencia del nodo en un receipt RED. Todos los resultados deben atarse al
SHA/tree y entorno exactos. Transición `main`/exclusividad de host pendiente.


### Lecciones DevOps de la transición hacia main (26/12)

- RCA: autoridad dividida entre main control-only y rama productiva. Market Watch tiene entrega Telegram y escrituras SQLite; una etiqueta READ_ONLY no prueba ausencia de efectos. El wrapper de checkpoint en pull_request no es una barrera adversarial frente a una edición del propio wrapper.
- FIX/GUARD: catálogo exacto de roles y estados `PENDING_CUTOVER`, `SOURCE_BRIDGE_HOLD`, `CONFIGURED_MAIN`; `scripts/rc6_workflow_authority_guard.py` antes del build y aceptación docs en candidato de seis workflows. Puente main requiere catálogo unido, HOLD de todas las rutas host/PPI retiradas y verificación independiente posterior de credenciales y reruns históricos. Guard RCA exige seis controles y recibo físico positivos; ningún GO automático.
- TEST: 598 pruebas +172 subpruebas locales, cero fallos/skips (tree `d3b2917c6391dfb139101e1017ad6d587ac82118` previo a esta nota), [recibo](https://github.com/mbalbo2023/Porota-trading/blob/0674ae95998badd0211c2a32266536a0eed83870/docs/audit/handoff_2026-12-26_323/followup-proposals/rc6_devops_integrated_local_summary_v3.json). [PR #1432](https://github.com/mbalbo2023/Porota-trading/pull/1432), [CI #1389](https://github.com/mbalbo2023/Porota-trading/actions/runs/52041719063) 2676 pruebas +2794 subpruebas sin omisiones, scope control-plane.
- Estado DESARROLLADO (guard seis workflows), EN_GITHUB (prep DRAFT), NO_VERIFICADO (unión completa, exclusividad remota, arquitectura simplificada, artefacto/runtime). La admisión de release requiere cerrar ingeniería primero.

## Retirement boundary — legacy PPI Watch publication (SOURCE_ONLY)

[RCA/owner boundary #1093/8110710042](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8110710042).
The old #322 source producer (`dbcc2dac8dd5c522cc57ffbcb2d1f98d6997607e`)
was still doing read-only `systemctl` discovery on the verified publisher's
default path, although PPI Watch is retired. A zero-match synthetic run on the
exact old source produced `INCOMPLETE` and only `PPI_WATCH_NO_VERIFICADO`; its
otherwise identical explicit skipped run was `COMPLETE`. This proves the
source-level false scope gap and query attempt, not the physical absence of a
unit, nor the cause of any previous timer exit1. Fix: remove the executable
probe, enforce nested contract v2 retired/no-query/no-mutation, keep the
compatible wire enum `NO_VERIFICADO` with explicit
`RETIRED_NOT_QUERIED_BY_POLICY` and no operational gap. Keep all historical
v1 states under pinned receipt validation without reproducing the query. Guard
and regressions: default/legacy CLI and injected/tampered policy deny process
execution and false absence; historical and current pinned receivers preserve
semantics; real PAPER/DB/provenance blockers remain. Exact historical synthetic
fixture SHA256 `c38c4e47973eed05bbb64dd26adb9d08e61a4478b98259f2107dea0ca1e634d5`.
This change is local candidate preparation, not runtime validation; IOL native
identity and orders routes untouched. Physical publication success and timer
behavior still require the later authorized audit.

## Source-only CI — locale de arranque del intérprete (PR #1455)

ERROR: la fase `product-source` quedó RED en `SOURCE_PRODUCT_ENV_SCOPE_DENIED`
después de verificar los 153 paquetes operativos y el overlay archival. RCA:
el launcher `env -i` no fijaba locale; un proceso CPython 3.12.16 nuevo,
ejecutado con el mismo array `envargs` de CI, reprodujo exactamente la
aparición de `LC_CTYPE` no autorizada (coerción de locale PEP 538).
FIX/GUARD: fijar `LC_ALL=C.UTF-8` y `LANG=C.UTF-8` explícitos; exigir ambos
valores y conservar la allowlist exacta (sin autorizar `LC_*` ni credenciales).
El test ejecuta un proceso CPython limpio con el launcher real extraído del
workflow, verifica que no aparezcan claves extra y exige RED al retirar los
pines, cambiar el locale o inyectar `LC_CTYPE`. Catálogo y digest de workflow
reconciliados. Este arreglo no relaja UID/capabilities, aislamiento de red,
custodia de dependencias ni quórum; no autoriza Predeploy, imagen, artifact,
Deploy o verificación física.

## Source-only CI — diagnóstico RED acotado (prevención)

ERROR sistémico: el subprocess paralelo ya preservaba razones y casos
estáticos, pero el entrypoint source-only y el wrapper los colapsaban en
RED genérico. FIX/GUARD: contrato RED versionado, razón del enum existente,
casos estáticos declarados en el árbol Git exacto, coordenadas acotadas al
archivo, scan estructurado validado, límite de tamaño y revalidación en el
wrapper. Salida malformada, duplicada, mezclada, paramétrica o sobredimensionada
queda RED genérico; nunca se retransmiten stderr/stdout crudos, traceback,
JUnit, parámetros de casos ni valores de credenciales. Un diagnóstico RED
no es quórum y no proporciona admisión de artifact ni autorización.

## Source-only CI — pérdida de diagnóstico tipado (PR #1455)

EVIDENCE: source-only CI run 52053736762, job 160950667068, exact SHA
9c763a93659d5dd8e11d33af1f7f40ca71ae5251/tree
fe7a083c97a02a33fb767c8b48a805e03e109791 emitted
`SHARD_PYTEST_NONZERO` with `diagnostic_truncated=true`. Actual failing pytest
identities and causes are NO_VERIFICADO: raw JUnit/pytest output was not
retained and must not be reconstructed or exposed.

RCA reproducible in the exact source: the JUnit producer deliberately
flattens a selected class-method nodeid into module::method; the previous
validator accepted only top-level AST functions, rejecting real static class
methods. Any one rejected coordinate (sidecar verifies current files rather
than pinned Git blobs), invalid identity or oversized scan likewise discarded
all independently valid fields. This establishes deterministic diagnostic
loss mechanisms, not which one occurred in the unavailable hosted receipt.

FIX/GUARD: static declaration traversal includes class methods (nested test
classes, never function-local declarations). Producer salvages independently
verified identities/coordinate pairs, carries an enumerated bounded list of
truncation causes, and retains complete scan geometry untouched when valid;
invalid scan geometry is omitted, not repaired into a purported complete scan.
Size limits first remove details and then cap per-subset identities with
explicit truncation flags. The receiver revalidates canonical receipt bytes
against the exact Git tree; it does not salvage malformed child output. Raw
stdout/stderr, traceback, params, secret values and nonstatic paths remain
nonpublic. RED remains nonzero; no artifact admission or automatic GO.


## Source-only CI — rearm contract drift, independent scopes and durable plans

LESSON_ID RC6-CI-20261227-REARM-PHASE: exact source 9c763a93, active
`tests/test_porota_actions_intent.py::ActionsIntentTests::test_workflow_dispatch_and_shell_syntax`
reproduced RED in locked Python 3.12.16 / pytest 9.1.1 at line 366: expected
the old actor expression but SOURCE_BRIDGE_HOLD requires literal false.
REGRESION: preserve dispatch/shell validation, demand literal false during
HOLD and exact repository/actor/triggering actor/ref conjunction in any
configured stage; reject alternative, malformed or unknown phase. 19 focused
passes; 242 adjacent passes +16 subtests (37 explicitly pre-existing retired
selectors). Actual hosted failing identities remain NO_VERIFICADO.

LESSON_ID RC6-CI-20261227-PARALLEL-PLANES: both source RED runs skipped
current/historical control tests because the control job depended on product
success. Move unchanged test execution to separate credential-free control
job after infrastructure, in parallel with source product; both pin exact
candidate SHA/tree/scope. REGRESION: established required aggregate always
runs and denies missing, failed, cancelled, skipped, mismatched scope or
identity. This is source-level CI only, not a trusted release receipt.

LESSON_ID RC6-CI-20261227-DURABLE-REPINS: a restarted workspace cannot
regenerate the old local-only source plan (DUAL_SUITE_IMMUTABLE_GIT_UNVERIFIED).
The old v2 plan remains immutable at 9c763a93, digest e62b9950cf66df5ec9495e05e545c63f0340fb07342d502b1f8e0d84e1619888.
New v3 pins GitHub #322 source f7cdd37b, #1454 825e0de3 and previous
candidate 9c763a93, all exact trees; verify previous plan digest and immutable
historical node/module bytes, 4 actual #322 overlaps plus the two explicit
current dual-coverage controls, preserving all 91 control-only modules and
all scopes. REGRESION: clean checkout generator, positive and negative
scope/overlap tests. A lost local commit is not durable custody; do not
attach earlier test results to reconstructed bytes without re-verification.

No Predeploy/Deploy/host change from these source repairs. Release remains
HOLD pending exact CI, independent receipt issuer and remote exclusivity.

### Source CI Stage 3 — interpreter-independent selector attestation

LESSON_ID RC6-CI-20261227-AST-ABI: independent hosted control job 161096164968
(run 52099260220, tested `f50e42790600344978dc09c54156595017716fcc`, tree
`a1651bfef6be66a9da3dc29ed8bdb6021981e3f9`) revealed an actual named failure:
`SourceBridgeControlTests::test_dual_suite_source_plan_rejects_stale_or_hidden_current_product`,
`DUAL_SUITE_PLAN_MISMATCH` in `verify_source`. Historical control GREEN
(2,066 checks); current control 1 failed, 1,956 passed, 95 historical nodes
intentionally deselected, 1,636 subtests passed. The independent monitoring
plane exposed a defect previously hidden by the dependent product job.

RCA: manifest v3 used `ast.dump(node)` from Python 3.12.16 to hash selectors;
hosted control is Python 3.11.18. Python 3.12 adds `type_params` even when
empty. Locally simulated the 3.11 AST field geometry on the unchanged v3
source: all 97/97 source byte hashes and declared selector identities matched,
97/97 selector inventory digests changed when removing that field; exact
3.11 interpreter execution is not locally available. The named hosted
mismatch and this deterministic model establish the compatibility defect.

FIX/GUARD: plan v4 uses Python 3.11-compatible syntax parsing for static
selector identity and hashes the exact original source lines of each
function/method, including decorators, instead of the interpreter-specific
AST representation. Invalid grammar or span fails closed, source-file bytes
remain independently bound, and prior partition/retirement/overlap pins
remain unchanged. REGRESION: simulated AST ABI variation, CRLF, nested class
method, decorator/body mutation, unsupported generic syntax and exact
regeneration. Both installed CPython 3.12.16 and 3.13.5 verify the identical
plan, including simulated 3.11 field geometry. No claim of hosted GREEN until
run on exact corrective source. No source-job cancellation, no re-trigger
until independent product job's terminal evidence is recovered. No
Predeploy, no Promote, no host changes.

Local exact modified transition-test module: 22 cases + 96 subtests, zero
fail/error/skip; JUnit SHA256
`a93a313683b9623b527d4276d74d1b03d2341ebd13f42f9bb0fd0eca6168e9a0`.
Full current-control attempt under local 3.12.16 was *not* GREEN: 7 failures
and 2 skips (SQLite spill environment and stdlib provenance checks rejecting
`__getattr__`); these tests passed on the actual hosted 3.11.18 run before
this change. No guard was relaxed, no tests removed. Do not conflate the local
interpreter/filesystem with the required control execution environment.

### Stage 3 terminal source product RED — complete diagnostic, distinct contracts

Run 52099260220 / job 161096164992, source f50e4279/tree a1651bf, emitted a
complete bounded typed receipt: 16/16 shards, 24 subsets, 22 PASS and 2 RED,
three named failing tests, no truncation. [Exact receipt and RCA](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8119283290).
No release artifact or runtime; the aggregate is RED. The improved diagnostics
work: do not repeatedly trigger CI or Predeploy with unresolved failures.

LESSON_ID RC6-CI-20261227-SCAN-POLICY-ORDER: shard 0 test
`test_el_barrido_de_secretos_cubre_todo_el_arbol` (line 719) reproduced RED
on exact locked 3.12.16. Its minimal temporary git repository legitimately
lacks required pinned fixture exception policy; scanner produces a policy
finding and the actual synthetic sensitive assignment. The assertion
incorrectly assumed the latter was first. FIX/GUARD: verify exact both
findings, redacted metadata, all tracked extensions and explicit standalone
raw detector; no scanner/policy bytes changed, no exceptions added. 67
adjacent tests PASS, 3 exact historically retired selectors deselected as
existing policy requires; full tracked source scan GREEN (2,010 text files,
13 reviewed canaries, four binary/large). The root cause is not a leaked
credential.

LESSON_ID RC6-CI-20261227-VOLUME-UID: shard 13
`test_collector_pack_uses_only_fixed_regular_uid1000_files` and
`test_cli_pack_inspect_attest_verify_entire_offhost_chain` RED at pack.
Both reproduce in the exact source with real isolated user mapping 1001:1001:
`PACK_UID_INVALID` (in-process exception; CLI exits 79). Both pass under
actual local 1000:1000. Hosted source workflow inherited generic runner UID
rather than the required collector identity; exact hosted numeric UID was
not logged, do not invent it. Preserve literal UID/GID 1000, file identity,
read-only volume and privacy checks; adapt source-offhost test environment
rather than accepting arbitrary owners/mocking the successful pack or
skipping tests. Runtime volume ownership remains NO_VERIFICADO.

LESSON_ID RC6-RESOURCE-20261227-SHADOW-BATCH-RELEASE: exact source run_worker
retained an analytical runtime across the first normal/overdue wait after
committed COMPLETE or an ambiguous attempt without proven cursor. Two
actual weakref regressions reproduced RED. FIX: drop the owned analytical
runtime and transient cursors before allocator trim and re-dispatch to the
actual clock; preserve durable receipts and pending BACKLOG ownership. New
regressions also prove completion→PREOPEN/OPEN re-evaluates clock, no stale
parking or old batch activation; no rewrite of source freshness. 49 tests +
2 subtests PASS in isolated patch; physical RSS/PSS/CPU are NO_VERIFICADO.
A sleeping Python object and physical systemd process residency are distinct.

Combined local Stage 4+source scanner+SHADOW resource+volume UID1000 focused
suite: 140 testcase elements +98 subtests (238 tests), zero fail/error/skip,
3 already-retired exact selectors in existing policy (no added exclusions),
JUnit SHA256 `367aecb96e9fbcd795f4956b9fb3cea1162789eb58257b9aa3a3c30f650d117d`.
This is focused source evidence, not a new hosted CI or release gate.

VOLUME-UID FIX/GUARD implementation: the hosted source-only CI creates a
fresh detached local Git copy in bounded `/var/tmp/r6.XXXXXX/repo` (exact
candidate SHA/tree, clean, private 0700 repo and .git, no remotes, local HTTP
auth configuration, alternates or hardlinked regular files); original
checkout is never chowned or executed under the synthetic identity. Only
the fresh scratch is transferred to fixed 1000:1000, rootless test execution
with env-i, empty supplementary groups, no-new-privs, zero capabilities,
loopback-only namespace, no Docker and no provider/credential scope.
Independent preflight logs actual bounded numeric UID/GID and rejects any
other identity before the tests. Cleanup binds scratch path and inode and
uses one-filesystem; archive overlay remains root-owned/read-only. Exact
workflow authority bytes repinned, no gate widened / no tests retired.
Isolated 144 source-wrapper/workflow-authority tests PASS, real clone with
umask077 validates custody and original unchanged, bash syntax and credential
scan pass. Hosted sudo/chown/network namespace end-to-end still NO_VERIFICADO
until exact integrated CI. No Predeploy or actual Droplet access.

Final integrated changed-scope local suite (manifest/CI wrapper/authority,
scanner/assertion, SHADOW resource and phase, volume actual UID1000, Actions
intent): 303 testcase elements +143 subtests (446), zero fail/error/skip,
three pre-existing exact retired selectors, no new exclusion. JUnit SHA256
`dc6ad35edaf34fb12bfb43fcb95904a732c636f5ccf84e5fd28cd3824203cd11`.
Independent review confirms v4 scope and workflow pin exact, no conflict.
Source-only candidate remains HOLD; next hosted run must verify both
independent planes and aggregate, never a Predeploy.

## Cierre de CI fuente stage6, apertura stage7 (27/12/2026, no Predeploy)

[Recibo hosted exacto y revisión](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8119932949): SHA `5836b0171af822e11ee07399c204781f3a4e0ee8`, tree `e1eb2ef78a3d97bf17900512eccf944ba3e84f69`; producto 14883 (14,623 activos y 260 archivo), 0 errores/fallos/skips, Python runner UID/GID1000, colección `71409a7554258df9b0d320896d46b99a45d72ca716e12e407bb292bdcc170f58`, JUnit `f9eaa72a8e140eff630e4ed5edb20c846302adde8f1ff307030f00a4abdd896b`; histórico2066 y control actual3594. Correcciones stage6 verificadas en CI de fuente, no artefacto ni runtime. Native fund requiere prueba de imagen; el catálogo de roles sigue HOLD. La [matriz de lecciones ampliada](../auditoria-rc6/RCA_Y_LECCIONES.md) conserva causas/defensas y límites del desarrollo stage7, calendario final, rama, selector y autoridad. No modificar entradas históricas UNKNOWN para inferir una causa que no tuvo evidencia.

Confirmación independiente de `main` después de merge [CI 52106392832](https://github.com/mbalbo2023/Porota-trading/actions/runs/52106392832): 4 jobs GREEN, SHA `d53f34648ca5a295f104b424c3d7f89b8d1edf05` tree `e1eb2ef78a3d97bf17900512eccf944ba3e84f69`, mismo quorum producto14883/14883 + control histórico2066/actual3594, UID/GID1000, cero fallos/skips. Colección `31460d5ea82754e912dbae1f6a7d48ad5184c2eb79721e68cf26d17ef5f099d2` y JUnit `debba75fc46a34f1637f62b9927bb29d60d1444cd65f528fbb5e8bd9631adb4b`. Digest de colección distinto de PR esperado: la función `rc6_ci_shard_quorum._digest` liga el SHA exacto (merge ≠ PR), el árbol y los nodeids; no implica igualdad de nodeids por mero recuento. Acredita fuente independiente, no artefacto ni release. Seguir HOLD.

## Stage8 — aprendizaje de ingeniería, sin Predeploy

La [matriz consolidada de lecciones y defensas](../auditoria-rc6/RCA_Y_LECCIONES.md#27122026--stage8-rca-por-capas-fix-forward-de-fuente-release-hold) conserva las nuevas observaciones de checkout, frontera 003/005, lectura 001 y calendario US. [Custodia de evidencia local](https://github.com/mbalbo2023/Porota-trading/commit/8eaefe270a827e7f11ce53a7ce01e4cba7ecc936) incluye patches y diseño, no una branch de release. El run CI source con checkout largo no tiene causa de red confirmada ni resultado de producto mientras está en ejecución. Su corrección limita el fetch y revalida Git histórico; no relaja quorum. Los estados históricos UNKNOWN se conservan. Repetir un Predeploy para buscar fallos de CI continúa prohibido por HOLD.

**Cierre de diagnóstico Stage7:** [CI 52110711930](https://github.com/mbalbo2023/Porota-trading/actions/runs/52110711930), SHA `6c74d6966aeb7147c856d284d852bc5f5d013c25`, terminó RED 13:37:01 UTC (10:37:01 ART), 23 de 24 subsets PASS; único test rojo de advertencia de valoración quiet PAPER, línea 140, no fallo del algoritmo/deadline SQLite. Reproducción controlada demuestra que el validador histórico offline deshabilitaba globalmente warnings de otros módulos. [RCA, fix y guard de aislamiento de logging](../auditoria-rc6/RCA_Y_LECCIONES.md#27122026--rca-definitivo-del-fallo-de-producto-stage7-contaminación-del-logger-global): seis regresiones intercaladas y error-path RED antes/GREEN después, subprocess sanitizado y valoración original PASS. 109 tests focales locales sin fallos; nuevo SHA requiere CI de fuente hospedada propia. No declarar GO ni cambiar guard de release, ni atribuir el error a una adquisición PPI activa. Mantener único PR #1456 y HOLD.

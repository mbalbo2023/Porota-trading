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

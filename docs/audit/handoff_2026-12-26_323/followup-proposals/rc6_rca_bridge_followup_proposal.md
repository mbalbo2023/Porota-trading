# RC6 RCA bridge — revisión READ_ONLY / propuesta local

Base exacta `fc94ecd5f717c818062f51a5a610451d6ad65636`. No cambio de candidato,
PR, branch, Actions, Droplet o DB. No se propone cancelar #1718 ni bloquear
promoción por la salida del bridge. Estado de estas recomendaciones: PROPUESTO.

## Comprobaciones

1. Predeploy global conserva `contents: read`; exclusivamente artifact-gate
   agrega `actions: read`. Su job dependiente required conserva el scope
   global. Promote ya tenía `contents/actions/issues: read`; no nuevos writes,
   ni cambios al mutex. Checkout no persiste credenciales. Ambos steps y
   uploads son `always()` / `continue-on-error: true`; no outputs consumidos
   por gates ni mezcla con el paquete.
2. La API exacta GET `/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100`
   devuelve efectivamente `name`, `id`, `run_id`, `run_attempt` (además de
   `workflow_name`, `head_sha`, etc.). Se comprobó #1717 run 52028020043
   attempt 1, job 160867473414, y #319 run 51387905905 attempt 2, job
   158777332652. Los dos nombres son exactos. El wrapper normalizado listado
   por GitHub no trae attempt pero el REST raw que usa workflow sí lo trae.
3. La adquisición `porota_actions_release.py` filtra nombre
   `porota-predeploy-v2-{candidate_sha}` y comprueba los miembros del ZIP y
   su digest. Los artefactos `rc6-*-rca-...` no se confunden con el release.
4. El módulo importa y CLI arranca con `python3 -S -B`, sin site packages.
   No se repiten las 72 regresiones.
5. Con una **proyección** saneada del runtime histórico #319 a2 (no bytes
   originales del artefacto ni prueba de dicha custodia) y los metadatos
   job observados se ejecutó la misma CLI que usa workflow: 2 eventos,
   `learning_scalping` y `learning_paper_retrospective`, los dos
   `REGISTRY_MATCH_REVIEW_REQUIRED`; `confirmed_rca_count=0`,
   `NO_AUTOMATIC_GO`, estado NO_VERIFICADO.
6. Dos contrapruebas independientes: código `PASS` y runtime
   `VALIDADO_RUNTIME` con `deployment_phases.integral_audit.state=BLOQUEADO`
   y `isolated_replay=false`. Ambos regresan `input_failures=0`, estado
   NO_VERIFICADO, `NO_AUTOMATIC_GO`. La salida no afirma éxito, sin embargo
   no tiene una indicación explícita de que analizó sólo el scope de receipt,
   y por el segundo caso omitió un RED integral presente en el propio JSON.
7. Contraprueba de mezcla: metadata de job `predeploy` y receipt Deploy con
   firma OWNER_BUSY (sintético de identidad concordante entre args y receipt)
   se clasificó `REGISTRY_MATCH_REVIEW_REQUIRED RC6-DEPLOY-318-OWNER-BUSY`,
   incluso con `job.workflow_name=OTHER` y `job.head_sha` incongruente.
   No se demostró posibilidad de que un run real, gestionado por el workflow
   íntegro, mezcle naturalmente dichos paths. Es defecto de validación
   de frontera, no un bypass de promoción.

## Distinción obligatoria scope de recibo vs resultado del run

Definir una envoltura de observación separada (no alterar success del gate):

- `schema: rc6.rca.workflow-observation.v2`, `analysis_mode: READ_ONLY`,
  `evidence_state: NO_VERIFICADO`, `go_decision: NO_AUTOMATIC_GO`.
- `identity`: repo, workflow (id/nombre y path de run), run/attempt/job,
  source/tree/image, `job_head_sha`, `observed_at_utc`. En GREEN, vacío o
  fallback, mantener los metadatos ya verificados y dejar los desconocidos
  en null explícito en lugar de inventar valores.
- `run_scope: PREDEPLOY_V2|DEPLOY_V2_PROMOTE`,
  `run_conclusion: IN_PROGRESS|NOT_OBSERVED|SUCCESS|FAILURE|CANCELLED`.
  El bridge en el mismo job antes de terminar sólo puede acreditar
  IN_PROGRESS, o NOT_OBSERVED si el GET falla. Un job step anterior RED
  no es por sí mismo la conclusión final del run. Para conocer el desenlace
  completo, hacer revisión READ_ONLY posterior a completion con identidad
  exacta usando API (y no confundir a1 con a2).
- `receipt_scope`: CODE_TESTS|ROOTLESS_DEPLOY|INTEGRAL_AUDIT|FUNCTIONAL|
  DASHBOARD|ARTIFACT_EXPORT, `receipt_observation: PASS|FAIL|MISSING|
  CUSTODY_REJECTED|NOT_APPLICABLE`, `receipt_sha256` del archivo exacto,
  `receipt_identity_status`: VERIFIED|NOT_VERIFIED.
- `coverage`: lista de receipt scopes que efectivamente evaluó el
  analizador. `no_signature_matches` nunca equivale a "no incident" global.
  Mantener `confirmed_rca_count=0` y prohibir automerge/deploy/trade.
- Si receipt code-tests PASS y otro step (functional, dashboard, export)
  observado RED, emitir un evento **UNKNOWN** para ese gate/fase con identidad
  del run/attempt/job: no reutilizar digest de code-tests como evidencia de
  otra fase. Si no existe receipt para ese alcance, emitir evidencia del
  step de API como motivo diagnóstico y explicitar MISSING receipt; no
  inventar error_code ni usar un digest ajeno.
- Si runtime `state=VALIDADO_RUNTIME` y `integral_audit.state=BLOQUEADO`,
  conservar la evidencia física sin degradarla, agregar observación
  `deploy_integral_audit`, `INTEGRAL_POSTFLIGHT`, `UNKNOWN`,
  independiente de los eventos de host. Para cada check false, usar sólo
  nombre allowlisted: `physical_and_initial_health`, `installed_inventory`,
  `critical_scheduler_bindings`, `isolated_replay`,
  `dashboard_playwright`, `release_evidence`. No inferir RCA SQL o
  dashboard autenticado de un booleano.
- Cancelled o timeout sin receipt: registro de scheduling con run/attempt
  y conclusión API; no clasificar como RED de código o ausencia de falla;
  si fue reemplazo, requiere evidencia del reemplazo, no sólo el nombre.
- No activar gates por incidentes conocidos o UNKNOWN. Las decisiones GO
  siguen exclusivamente el expediente de release, el preflight y audit
  físico/integral.

## Defensas adicionales de seguridad y custodia propuestas

P1 (robustez diagnóstica, **no** P1 de seguridad de PAPER):

- Imponer correspondencia estricta kind→schema al normalizar; verificar
  `workflow_name` exacto y job/run/attempt/id con tipos enteros estrictos,
  no booleanos. Para Predeploy comprobar `job.head_sha` contra el head del
  run (el checkout source es candidato, no el commit sintético del merge).
  Para Promote comprobar `job.head_sha` contra `github.sha`/checkout
  productivo; source del paquete es otro SHA (candidato) y debe validarse
  adicionalmente por download receipt y árbol idéntico. La consulta del run
  debe ser independiente de lo que afirma el archivo de jobs.
- El bridge llama SHA256 de los bytes del mismo fichero que normaliza;
  esto acredita los bytes observados, no una autenticación independiente
  por sí sola. Conservar en el artefacto separado el `code-tests.json`
  saneado exacto para los RED (ni logs crudos ni JUnit). Ahora sólo se
  publica `rca.json`; el digest diagnóstico de un RED no tiene por qué
  poder verificarse retrospectivamente byte a byte una vez que el run
  termina. Deploy ya guarda runtime/download como artefacto previo a RCA;
  validar, cuando exista, `runtime.download_receipt_sha256` contra digest
  exacto de download.json y preservar su identidad de predeploy artifact.
- Cuidar la frontera de metadata: JSON de jobs/download con parser que
  rechace claves duplicadas/no finitos; exigir archivo regular no symlink
  y tamaño acotado. Se verifican source/tree/image, pero no se busca
  validar datos del mercado ni secretos. La verificación de digest de
  runtime no reemplaza la validación física.
- Quitar GH_TOKEN del entorno de Python inmediatamente después de hacer
  GET (por ejemplo `env -u GH_TOKEN python3 ...`); no conceder writes.
  Limitar GH API/bridge con timeout corto (p.ej. 20 s y timeout-minutes
  del step); `continue-on-error` no protege contra timeout del **job**.
  Reporte fallido debe generar fallback saneado con metadata conocida.
- Retención 30 días es útil pero insuficiente como memoria permanente:
  registrar en el issue y en repo sólo la proyección saneada, hash de
  evidencia original, issue/comment/run/job/attempt SHA/tree/image y
  decisión revisada antes de que expire. No publicar datos privados.

## Error → RCA → Fix → Guard → Test → evidencia

El registro de siete entradas ya vincula por máquina cada firma histórica
exacta al RCA ID, fix SHA, guard/test paths, observación run/attempt/job,
source/tree/image/review comment, PR y successor run ID. Valida paths reales
no symlink, fingerprint recalculado, evita registrar UNKNOWN y exige
provenance de receipt en la coincidencia. Los SQL exactos originales no
demostrados permanecen abiertos. La matriz histórica aclara que ciertos
sucesores no fueron GREEN integral.

Aún no es prueba automática de que un guard/test ejercita el incidente,
de que fix SHA es ancestro de un candidato, ni de éxito del successor
(el campo `successor_run_id` solo enlaza el run y no el test/job o resultado
de cada componente). No es un defecto de promoción, sino límite del
aprendizaje machine-readable. Recomendación futura:

1. Exigir revisión humana/owner y una entrada por firma con subtipo confirmado.
2. Incluir evidence SHA256 y enlace del recibo original cuando se conserve,
   causa establecida vs subtipo NO_VERIFICADO, fix PR/SHA y ancestro verificado,
   guard/test node ID exacto y run/job/resultado del regression test, y
   sucesor con **alcance** explícito (p. ej. PAPER/scalping correcto,
   integral RED por CF). No elevar estado a VALIDADO_RUNTIME por un test.
3. Añadir guard CI que compruebe sintaxis/provenance, presencia de test en
   colección gobernada y regresión ejecutada; no codegen de entradas
   automáticas a partir de logs. La ampliación del allowlist debe modificar
   adapter + registry + tests en el mismo PR; evidencia desconocida queda
   UNKNOWN y abre revisión, no una falsa causa.
4. En vez de depender únicamente del vencimiento del artefacto, registrar
   las nuevas observaciones y cerrar la revisión mediante issue/PR, y
   conservar una lista explícita de UNKNOWN sin causalidad fabricada.
   El proceso es permanente con owner y auditoría, no auto-GO.

La revisión no acredita aún que el bridge publique correctos artifacts en
#1718; se debe observar dicho step y artifact reales sin relanzar. No
bloquear la promoción por estas recomendaciones diagnósticas; conservar
gates físicos/integrales vigentes y atender en próximo ciclo autorizado.

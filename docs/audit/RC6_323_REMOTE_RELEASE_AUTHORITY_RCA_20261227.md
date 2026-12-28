# RC6 #323 — RCA de autoridad remota y custodia de fuente

**Corte de observación:** 2026-12-27T20:16:54Z / 17:16:54 ART (UTC−03),
tras lectura API GitHub y pantallas de configuración autenticadas, sin
modificaciones. Este documento es evidencia fechada, no procedimiento
activo o autorización. Candidato local base: `80efa245862896854c6a73d57c6ed05ec75b518b`.

## Error/RCA: la protección de un entorno no revoca rutas que no lo usan

El riesgo pendiente del corte a main no es una ausencia de la regla de
protección de main. Es **la separación entre configuración de fuente y
autoridad remota efectiva**. Una regla de ramas/tags de un entorno protege
los jobs que referencian ese entorno; no convierte en inerte un job
histórico sin dicha asociación. Tampoco cambia el alcance de un secreto
de repositorio ni acredita revocación física o cierre de sesiones antiguas.

### Protección observada (API y UI read-only)

- `main` remoto en `d53f34648ca5a295f104b424c3d7f89b8d1edf05`,
  default branch. [Regla 83430475](https://github.com/mbalbo2023/Porota-trading/settings/branch_protection_rules/83430475):
  PR obligatorio, checks estrictos y ramas actualizadas, bypass
  administrativo prohibido, force-push y delete prohibidos. Tres checks
  requeridos (GitHub Actions, app ID 15368): Infrastructure preflight,
  Repository tests / application when present, checkpoint-attestation.
  No exige aprobación humana ni Code Owners. La comprobación admin completa
  por API devolvió 403; se verificó visualmente la UI autenticada, sin
  guardar cambios.
- Entorno [production 20448749821](https://github.com/mbalbo2023/Porota-trading/settings/environments/20448749821/edit):
  selected branches and tags, exactamente main (1 rama), 0 tags, bypass
  administrativo deshabilitado, sin reviewers ni wait timer; sin secrets
  propios ni variables. La API de environments no estaba disponible por el
  conector; la lectura visual ratifica el antecedente 8120004958. No se
  consultaron valores o el listado de secrets de repositorio.
- Tres rulesets activos observados: [25040503](https://github.com/mbalbo2023/Porota-trading/rules/25040503),
  [25040409](https://github.com/mbalbo2023/Porota-trading/rules/25040409),
  [25040548](https://github.com/mbalbo2023/Porota-trading/rules/25040548).
  Sus inclusiones son refs de control humano/pulses, no main ni el ref de
  producto histórico.
- `deploy/rc6-pr69-isolated-20260915` sigue en
  `f7cdd37b0c8d73d7ad56a4572742714acb1141d3`,
  [regla 83430454](https://github.com/mbalbo2023/Porota-trading/settings/branch_protection_rules/83430454):
  PR y dos checks históricos estrictos (Exact artifact predeploy gate,
  RC6 required release evidence (offhost)); lock false, bypass
  administrativo permitido, force-push/delete prohibidos. Proteger un ref
  de escrituras no equivale a desautorizar sus workflows.

### Rutas históricas y sujetos de credenciales

En GitHub, los workflows conservan estado API `active`. Esto no significa
que se hayan ejecutado ahora, ni que sus credenciales existan actualmente.
Al leer los YAML del SHA histórico exacto, se observan dos rutas de host con
gate que admite ese mismo ref, referencias a las credenciales de host y
ningún `environment` en el job:

| Workflow | ID API | Blob histórico exacto |
| --- | --- | --- |
| [Promote V2](https://github.com/mbalbo2023/Porota-trading/blob/f7cdd37b0c8d73d7ad56a4572742714acb1141d3/.github/workflows/porota-deploy-v2-promote.yml) | 367852515 | `909a9fc7adf2493c34ec83aec69071592851b828` |
| [PAPER operator intent](https://github.com/mbalbo2023/Porota-trading/blob/f7cdd37b0c8d73d7ad56a4572742714acb1141d3/.github/workflows/rc6-paper-rearm.yml) | 401188487 | `9200430d7dcb5f46c37e01213222e526f8400ef5` |

Predeploy histórico (ID 366199103, blob `a443a91632d707aad035ee080bd3fd56e5c928d7`)
retiene el trigger de PR contra el ref histórico. Host rootless (ID 418814242,
blob `a61b2ac454830fd744e6a098e1cc11b0215af107`) admite main en ese YAML,
por lo que no se etiqueta como ruta histórica de host admitida en el ref
antiguo. El último Promote observado por API para el ref histórico fue
[51943299218](https://github.com/mbalbo2023/Porota-trading/actions/runs/51943299218)
success para f7cdd37b. No se despachó ni reejecutó nada.

Se confirma **riesgo estructural de autoridad histórica**, no un acceso
actual del workflow, vulneración o ejecución de host. La exclusividad
remota, alcance efectivo de credenciales y verificación de sesiones previas
siguen NO_VERIFICADO. Las reglas de entorno actuales, por sí solas, no
satisfacen la cutover contract. No se renueva o elimina ningún secret,
llave, permiso, ref o regla; no se lee ni se expone material de credencial.

## Fix/guard: separar configuración y observación remota sin autoGO

El guard existente `scripts/rc6_workflow_authority_guard.py` ya certifica
el catálogo de fuente HOLD, no la autoridad remota. Se añadió al mismo
owner `--remote-observation`, lector offhost de una observación saneada:
esquema exacto, booleanos tipados o null (no observado), coordenadas SHA
exactas, identidad de checks/app, reglas de entorno, rutas históricas
incluso si temporalmente deshabilitadas. Detecta ruta activa sin entorno
que referencia credenciales, aunque main y entorno aparezcan conformes.
Sin inventar ausencia por listado vacío, nunca da autorización. No
introduce un gate de release nuevo, acceso de red o cambios a la
configuración de workflows/policy. El modo estándar del guard permanece
estático y en SOURCE_BRIDGE_HOLD.

Ejecutar con el snapshot saneado (no incluir valores de credenciales,
ni fuentes privadas o secretos); el exit 2 es intencional HOLD. El
resultado contiene sólo códigos y coordenadas, no valores crudos:
```
python -m scripts.rc6_workflow_authority_guard --remote-observation <snapshot.json>
```

La observación saneada de este corte produjo digest
`8edc3b3286919c6c3c2b4cedb1e674d2f0d179439c19c57e0f24cdbf275e1695`
(JSON ordenado canónico), `RC6_REMOTE_RELEASE_AUTHORITY=HOLD`. Siete
atributos main y cuatro de production coinciden con política observada.
Las dos rutas antiguas dan `LEGACY_ACTIVE_UNSCOPED_HOST_ROUTE_OBSERVED`.
Códigos pendientes: CREDENTIAL_CUSTODY_NO_VERIFICADO,
NO_ENVIRONMENT_SECRETS_OBSERVED, PRIOR_EXECUTION_AND_SESSION_CLOSURE_NO_VERIFICADO,
REMOTE_EXCLUSIVITY_NO_VERIFICADO, TRUSTED_RECEIPT_ISSUER_NO_VERIFICADO.
`release_admission=false`, `automatic_go=false`, runtime NO_VERIFICADO.

Regresión focal: `python -m pytest -q tests/test_rc6_workflow_authority_guard.py`
en entorno Python 3.12.16/pinned, 85 tests, 0 fallas/errores/skips
(incluye regresiones anteriores del mismo owner); los nuevos tests
comprueban unknown distinto de false, app ID equivocado, tags extra,
ruta no ligada a environment, no autoridad con workflow disabled o
listado vacío, CLI no verde/exit 2, JSON duplicado, entrada malformada
y no volcado de campos ajenos. No equivale a CI de todo el candidato.

## Publicación exacta: información para continuar sin duplicar staging

PR [1456](https://github.com/mbalbo2023/Porota-trading/pull/1456) OPEN
DRAFT, base d53f3464, head `cb7ab710cacc084e0848da9f69062e39b67036be`,
tree `1ec06e4ab70373142f1435495503988de1e9c410`.
Los runs [52119740345](https://github.com/mbalbo2023/Porota-trading/actions/runs/52119740345)
CI y [52119740313](https://github.com/mbalbo2023/Porota-trading/actions/runs/52119740313)
scope corresponden sólo a ese head. El candidato 80efa245 no es commit remoto
(GET Git commit 404). Se comprobó existencia del árbol parcial
`4ded57c3cbb5b7f93ffa74538b4ab40ea5b276dc` (GET recursive no truncado):
1973 blobs, 1880 paths ya exactos SHA/mode/type contra los 1983 blobs del
candidato base local, 103 actualizaciones/altas y 7 bajas restantes;
103 blobs nuevos respecto de árboles staging/main/head PR, todos regulares
100644. Esto conserva la carga parcial anterior, no demuestra publicación
del candidato.

Para el candidato integrado exacto, recalcular delta sobre el staging
remoto válido, aplicar batches de tree (con contenido UTF-8 o blob SHA
verificado, preservar mode/type y null para bajas), comprobar árbol final
idéntico al Git tree local; luego crear commit hijo del HEAD remoto vigente
del PR y actualizar únicamente esa rama aislada usando expected SHA, sin
force. La API Create commit no conserva por sí sola el SHA local de autor,
fecha y parents, por lo que el nuevo SHA remoto se registra por separado,
con identidad exacta del tree y lineage preservado en el bundle. Verificar
PR scope/ownership y CI del nuevo SHA. No se ha realizado publicación desde
esta auditoría.

## Próximos pasos que no se pueden declarar satisfechos

1. Reconciliar autoridad histórica en refs/reruns/ejecuciones, delimitar
   credenciales exclusivamente a la ruta autorizada y comprobar revocación
   física y sesiones previas sin exposición. Configuración de acceso no
   se cambia como efecto implícito de promoción.
2. Tras verificar la autoridad independiente, proceder con diseño coherente
   CONFIGURED_MAIN en código, workflows, ambiente y migración de controles
   históricos. El guard de catálogo compacto actual bloquea intencionalmente
   CONFIGURED_MAIN y no debe eliminarse para abrir paso. Verificar productor
   confiable de recibos; no aceptar autoGO del candidato.
3. Sólo luego de fuente exacta, CI/controles aplicables y protección efectiva,
   obtener exclusividad DEPLOY_OWNER, Predeploy V2 único y Promote del mismo
   artefacto. No ejecutar rama antigua, no activar ruta release mientras HOLD.

### 21:29 ART — consumidor de catálogo histórico vs efectivo tras migración

Hosted CI `52194708873` / job `161402441464` en `e60d3c26` informó
**RED**: 1 falla (`SourceBridgeControlTests::test_actual_worktree_catalog_and_hold_stage`),
2058 tests y 1722 subcasos verdes; 2066 controles históricos verdes, 95
selectores históricos seleccionados separadamente, cero fallo histórico. La
aserción comparaba paths actuales con los siete nombres de COMPACT_CATALOG
**histórico**, aun después de haber validado la extensión exacta de migración
R100 de tres workflows. El guard actual sí verificó bytes, roles y HOLD.
La suite focal de migración no cubrió esta comprobación independiente de árbol.

Fix-forward: mantener el catálogo histórico de siete y todos sus pines; el
consumidor independiente declara explícitamente las tres parejas path/ID
históricas→nuevas, exige igualdad de la migración, compara los nueve paths
**efectivos** y rechaza que cualquiera de los tres legacy siga rastreado.
No se cambia guard productivo, rol, permiso, trigger, catálogo histórico,
partición ni se añade exclusión. Repin del plan sólo por bytes de ese test.
RED del mismo nodo OFFHOST, JUnit SHA256
`c294da88577f02ad4b6f0b42315938ff97d9e5d7158b90dc268f8c4fa1c73e79`;
GREEN 1/1 sin errores/fallos/skips, SHA256
`7d2fb2cf484ccde1c40afd36a8dd57fd8fd8cdeefffdf14094fb0366d67bde5b`.
Log hosted de control conservado SHA256
`a059ca6e2138100b4fca9d197e8acaacd252f909a7c45015960556431a5fd079`.
Plan repinado `23198f0af9ecad5a29886643c2498c989edcabcf7ebe16cd2ce56d9fa9e119d6`,
sin activar exclusiones ni autoridad. Se deja completar producto del SHA
`e60d3c26` antes de publicar el fix, para no cancelar y perder evidencia.

### 28 Dec 02:08 ART — held Promote identity pin mapping

RCA: `porota_actions_host.connection` requires both RC6_EXPECTED_DO_ID and
RC6_EXPECTED_DO_REGION; held Promote runtime_host and dashboard passed only
four SSH aliases. This would deterministically fail the deployment/read-only
connection contract when eventually authorized. Fix only maps the two exact
production-environment aliases step-locally, no values, no activation.
Guard admits the two keys only at compact PROMOTE named host steps, exact
production secret references, rejects missing/wrong/global/job/nonhost/other
writer. Additive pinned held revision bb77c1f289006851e1937f036eb385a3eacf6c4cf09a5acf17c00a324e2da238
preserves original migration/credential hashes and literal false/mutex. Local
original RED then mapping tests 4 GREEN; SHA256
4cf1b9f3b5633e5b569d982b57233e11dd3483bef3159b1ebb7b46e80faa59ba.
Integrated RED existing scope/pin guard plus missing extension; first source
stage 245 JUnit 1 failure due older current-bytes assertion pointing only to
historical migration. Fixed assertion preserves historical pin and demands
exact successor digest. Final 245/245 JUnit 0 F/E/S,
SHA256 0c00eaac22a1534d8d68e87899280866ceee15ab30c81f074f822c9bf230212f.
Plan c274e6d080442d25f46d181e486f42fdee9d6843a6adc83e1ac6c7c27c8f92d7
78/19/95 unchanged. No admin, environment secret values, credential rotation,
guest, release or runtime authority verified. Optional 80-route policy excluded.

# RC6 — higiene y convergencia a main
Corte 26/12/2026 ART. Evidencia y plan, no autorización de host.
Estado de continuidad: [#1093](https://github.com/mbalbo2023/Porota-trading/issues/1093).

| Ref observado | SHA | Archivos | Python | Markdown |
|---|---|---:|---:|---:|
| main default | 5116bd6a51f06c34d5d238bc8ab5fae019e026ee | 252 | 183 | 24 |
| producto | f7cdd37b0c8d73d7ad56a4572742714acb1141d3 | 1714 | 1504 | 20 |
| PR #1431 | 2442ecac70ed1abc72722982a3dc6547552d4017 | 1778 | 1560 | 25 |

Compare API: diverged, 3769 commits exclusivos de producto, 719 de main,
merge-base 20f2365a87d896acf0c215931e043b185210706f.
Diff main→producto: 1689 A, 227 D, 23 M. ls-remote: 2145 refs, 2099 SHA
distintos, 29 grupos iguales, 46 refs excedentes; no equivalen a DELETE_SAFE.
Único PR abierto #1431. Branch protection main 403, NO_VERIFICADO.

## Arquitectura
[Auditoría previa](RC6_COMPLEXITY_ARCHITECTURE_20261226.md): 208 REVIEW_REQUIRED,
SCC mayor 150, 13 servicios host sin resolver. No repetir.
940 Python QA; 620 no-QA parsean AST, cero blobs iguales y cero archivos AST
duplicados completos. 25 grupos de funciones AST iguales >=100 nodos.
Mantener contratos PAPER financiero congelado frente a SHADOW independientes:
duplicación deliberada no es deuda de acoplamiento. No inferir ahorro físico.

PR #1310 ya retiró 170 Markdown y 17 aplicadores más una vista; PPI SDK
separado, transporte neutral, QA histórico aislado, boot legacy bloqueado,
Docker COPY/chown y metadata pura. No repetir. DELETE_SAFE=0 hoy.
rc6_targeted_probe.py es candidato a archivo, no baja autorizada. Mantener
entrypoint.py/j_main.py (denegación legacy), porota_mode_manager.py (PAPER_DEFAULTS).
Inventariar consumidores import/dinámicos, YAML, systemd, manifests, host,
manuales/externos y probar equivalencia, integridad y colección antes de retirar.

## Convergencia a main — PROPUESTO, no ejecutado
1. Reconciliar cada path exclusivo y preservar ambas historias mediante
   integración con ambos padres. No reset/force ni reintroducción de boot legacy.
2. Adaptar Predeploy, Promote, rootless, intent, scripts de procedencia y
   controles del ref. Distinguir evidencia histórica y autoridad futura:
   12 QA contienen el nombre anterior. Verificar que el ref viejo no pueda promover.
3. Cinco workflows del main anterior declaran cron. Hay ejecuciones actuales
   de a386, market-watch-readonly y schedule-watchdog (A358); los cron a617/a627
   están acotados al 04/11/2026 por sus gates de fecha. Preservar las capacidades
   vigentes hasta su sustitución probada; PPI retirado, no reactivar rutas legacy
   ni PPI Watch.
4. Comprobar protección, exactitud SHA/árbol, autoridad y mutex sin cancelación.
   Verificar rama anterior con custodia antes de retiro; no dos rutas de promote.
5. Poda únicamente con ancestry, PR, evidencia, consumidores y ownership
   comprobados; recheck CAS de SHA, preservar toda evidencia única.
6. Único candidato, Predeploy exacto y Promote desde ruta validada. El gate
   actual monta el PR BASE_SHA como código del motor PAPER y ejecuta 186 casos
   comparativos: main no contiene be_paper_engine.py ni el observer. Retarget
   directo de #1431 rompería la comparación, no es una actualización de nombre.
   La transición necesita baseline operativo probado y protocolo de migración
   específico, sin relajar la paridad.
   No afirmar corte hasta evidencia. Si no pasa, conservar #322 sin rollback.
7. Auditar #323 físicamente, comparar CPU/PSS/RSS, arranque, timers y workers.
   Separar cohortes de limpieza no probadas del fix crítico.

## Observabilidad — reconciliación sin reactivar PPI

El retiro de PPI/PPI Watch es definición operativa vigente del propietario.
El recibo físico [#322 / 51943299218](https://github.com/mbalbo2023/Porota-trading/actions/runs/51943299218),
`runtime.json`, observó 76/76 unidades de la política exacta, sin fallos de
sonda: cinco unidades PPI de ingesta legacy constan INACTIVE_OR_ABSENT.
`ppi_watch_queried=false` y `ppi_watch_touched=false` no constituyen enumeración
global de ausencia. No se cambia el esquema del recibo ni se exige PPI operativo.

| Capacidad | Evidencia y límite | Decisión |
|---|---|---|
| GitHub Market Watch READ_ONLY | [#603 / 51652968238](https://github.com/mbalbo2023/Porota-trading/actions/runs/51652968238), artefacto 17794948326, 24/12 19:29 UTC; product a6da0970, estado P1, notificación NONE. #604–608 sin artefacto de host. | Independiente de PPI Watch; conservar observación externa actual y deduplicación de alertas hasta paridad. |
| A358 | [#92 / 51864582364](https://github.com/mbalbo2023/Porota-trading/actions/runs/51864582364), artefacto 17879311764; verifica estado/slots de cron, primera ejecución y paginación, notifica P1 en GitHub. | No sustituir por un heartbeat local sin análisis de slots. |
| A386 | [#68 / 51864237574](https://github.com/mbalbo2023/Porota-trading/actions/runs/51864237574), artefacto 17879047830; canario independiente de metadatos nativos de scheduler, no del host. | Conservar la capacidad de distinguir fallo de un workflow de fallo general del scheduler. |
| `porota-market-watch-silence-rc6.timer` | #322 active/enabled; último servicio exitoso 25/12 20:13:04–06 UTC, próximo trigger 28/12 14:03 UTC. Lee API pública (main, primeros tres runs), edad 25 minutos, Telegram transición y estado propio JSON; no DB de trading ni proveedor. El éxito puede ser OUTSIDE_WINDOW, no prueba entrega. | Fallback local de cron; si se retira/cambia el workflow, debe reconciliarse atómicamente su ruta o se crearían alertas falsas. |
| SRE fast / full | #322 fast COMPLETED exit0 (11:52:15 UTC), full SKIPPED_BY_CONDITION (02:20:24 UTC). Fast verifica DB/heartbeat/PAPER0; full quick_check bajo gate de fase. | No duplican observación remota, slots, logs, árbol/CID ni acuse de alerta. Mantener sus contratos y evitar scans pesados intrarrueda. |

El #322 observó tres últimas ejecuciones COMPLETED exit1: introspection
(11:35:24 UTC), introspection-publish (11:42:55 UTC), runtime-evidence
(11:50:24 UTC). Las dos primeras preceden incluso al inicio del run #322
(11:48:03 UTC); la tercera precede al arranque de contenedores del release
(11:52:47 UTC). No atribuibles sin más al runtime #322 ni al candidato.
En f7cdd37 y fc94ecd, los tres productores/publishers y sus unidades no cambian;
el gate de reportes CLOSED, bloqueo scheduler y `publish_runtime_evidence` son
la misma implementación. No repetir la corrección de parking existente.
El motivo exacto de esos exit1 queda NO_VERIFICADO hasta extraer evidencia.

Propuesta tras #323: por Actions READ_ONLY, recoger metadata systemd y recibo
sanitizado de cada invocación (unidad, inicio/fin, resultado, causa tipada,
SHA/árbol/CID del trabajo cuando exista); comprobar siguiente trigger natural,
sin iniciar servicios, ejecutar publicación manual, enviar alertas de prueba o
hacer llamadas a proveedores. Confrontar con fase y writer-intent del deploy;
un skip cerrado no prueba una publicación y un bloqueo de admisión durante
deploy debe diferenciarse de un fallo real.

Consolidar únicamente una vez atestada la paridad: una fuente ligera de
salud IOL/PAPER y scheduler, un dueño claro de clasificación/dedupe por
canal y un observador fuera del dominio de fallo correspondiente. Probar
offhost calendario, slots ausentes/tardíos, disabled, paginación, run sin
artifact, diferencia entre host muerto y cron no recibido, evidencia de
árbol/CID, mensaje_ID y recuperación; demostrar cero provider/orders,
ausencia de secretos y equivalencia de señal antes de retirar cualquier
timer/workflow. A386 y el fallback local cubren dominios diferentes; sustituirlos
por el fast health de observer perdería detección.

## Markdown — inventario de ambas puntas exactas
Documentos vigentes se reconcilian; checkpoints, RCA y evidencia fechada no se
reescriben como si fuesen observaciones actuales. No se encontraron enlaces
relativos de archivo rotos. El [índice histórico](../history/README.md)
preserva 170 retirados. Pendientes conservan estado explícito.

| Path | Candidato | main | Clasificación |
|---|---|---|---|
| `.github/pull_request_template.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `AGENTS.md` | Sí | Sí | VIGENTE/revisar |
| `POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md` | Sí | — | EVIDENCIA fechada/conservar |
| `README.md` | Sí | Sí | VIGENTE/revisar |
| `SECURITY.md` | Sí | Sí | VIGENTE/revisar |
| `docs/HF6_CONTRACT_EVIDENCE_POLICY.md` | Sí | Sí | VIGENTE/revisar |
| `docs/RC6_20261119_GATEWAY_RELEASE_BLOCKERS_HANDOFF.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/RC6_HANDOFF_2026-11-19.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/RUNBOOK.md` | Sí | Sí | VIGENTE/revisar |
| `docs/RUNTIME_EVIDENCE_CHANNEL_RC6.md` | Sí | Sí | VIGENTE/revisar |
| `docs/audit/RC6_313_TRADER_SCHEDULER_RCA_2026-12-21.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_313_WORKERS_TIMERS_INVENTORY_2026-12-21.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_315_FI_ADMIN_CLOSURE_RCA_2026-12-22.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_316_DEFERRED_CUSTODY_RCA_2026-12-22.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_317_CLOSED_CADENCE_RCA_2026-12-22.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_323_POSTCLOSE_RESOURCE_RCA_2026-12-26.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_CALENDAR_CAFCI_REFRESH_PENDING.md` | Sí | — | PENDIENTE |
| `docs/audit/RC6_CAPACIDAD_IOL_2026-12-04.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_COMPLEXITY_ARCHITECTURE_20261226.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_PORTFOLIO_RISK_HORIZONS_20261226.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/audit/RC6_SCALPING_CALIBRATION_20261226.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/ADMISION_PAPER_FCI_DASHBOARD_20261211.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/BACKTEST_PAPER_2026-11-24.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/BACKTEST_PAPER_2026-11-25.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/CENSO_DESCARTES_PRE_EVALUACION.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/CIERRE_PENDIENTES_20261208.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/FAMILIAS_ESPECIALIZADAS_20261208.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/HANDOFF.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/MATRIZ_MIGRACION_RUEDA.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/MIGRACION_IOL_OFFHOST.md` | Sí | — | EVIDENCIA fechada/conservar |
| `docs/auditoria-rc6/PLAN_FIX_FORWARD_2026-12-11.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/RCA_DATOS_PREOPEN_2026-11-25.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/RCA_RUEDA_2026-11-24.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/RCA_Y_LECCIONES.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/README.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/TIMERS.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/rueda-2026-12-04/README.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/rueda-2026-12-04/actions.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/rueda-2026-12-04/dashboard.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/rueda-2026-12-04/droplet.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/auditoria-rc6/rueda-2026-12-04/operaciones.md` | — | Sí | MAIN exclusivo/revisar custodia |
| `docs/history/README.md` | Sí | Sí | VIGENTE/revisar |

## Actualización 27/12 — fuente main y protección del entorno de producción

[PR #1455](https://github.com/mbalbo2023/Porota-trading/pull/1455) MERGED a `main` en `d53f34648ca5a295f104b424c3d7f89b8d1edf05`: GitHub compare del head verde al merge ahead=1, behind=0, files=[]; policy y workflows leídos desde main conservan `SOURCE_BRIDGE_HOLD`/ref nulo/roles bloqueados. CI de fuente post-merge [52106392832](https://github.com/mbalbo2023/Porota-trading/actions/runs/52106392832) iniciada automáticamente; no release. Main exige PR, tres contexts up-to-date, sin bypass administrativo, sin force-push/delete. Los rulesets adicionales observados no cubren main. La fuente canónica no es todavía autoridad de release.

Con confirmación específica del propietario se restringió el entorno `production` (ID 20448749821) a **una sola rama main, cero tags**, y se deshabilitó bypass administrativo. Antes admitía cualquier rama/tag y bypass. Se verificó persistencia tras recargar la configuración; [registro y límites](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8120004958). No se alteraron secretos, llaves, permisos Actions, reglas de ramas ni Droplet. El entorno sigue sin secrets propios, reviewers o temporizador; las credenciales de alcance repositorio y prerrequisitos de revocación física/no sesiones anteriores son P0 no resueltos. No presentar este ajuste como autoridad exclusiva ni GO.

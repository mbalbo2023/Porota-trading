# Porota RC6 — índice de autoridad y vigencia

Este es el **índice único** de documentos Markdown activos. No es un nuevo
runbook, ni un recibo de runtime. Las reglas de seguridad y release tienen como
fuente estructurada [porota-policy.yaml](../ops/policy/porota-policy.yaml); sus
procedimientos están en AGENTS y RUNBOOK. El propietario autoriza el alcance;
código/SHA, Actions, artefacto y runtime prueban cada capa por separado.

## Documentos activos

<!-- porota:active-documents:start -->
- [AGENTS.md](../AGENTS.md) — instrucciones de trabajo y autoridad del propietario.
- [README.md](../README.md) — presentación y acceso al índice.
- [SECURITY.md](../SECURITY.md) — canal privado de vulnerabilidades.
- [RUNBOOK.md](RUNBOOK.md) — procedimiento de desarrollo y release RC6.
- [HF6_CONTRACT_EVIDENCE_POLICY.md](HF6_CONTRACT_EVIDENCE_POLICY.md) — procedencia financiera; nomenclatura histórica de compatibilidad.
- [RUNTIME_EVIDENCE_CHANNEL_RC6.md](RUNTIME_EVIDENCE_CHANNEL_RC6.md) — referencia técnica de recibos; no acredita instalación ni readiness.
- [ACTIVE_DOCUMENTATION.md](ACTIVE_DOCUMENTATION.md) — este índice.
- [pull_request_template.md](../.github/pull_request_template.md) — alcance, ownership, revisión y evidencia de PR.
<!-- porota:active-documents:end -->

## Vigencia y límites que deben mantenerse coherentes

- PAPER ONLY: `PRODUCTION_PAPER / SIMULATION`, órdenes reales bloqueadas
  y requisito `real_orders_sent=0`. Un único runtime de ejecución PAPER.
  Los contrafácticos se producen de forma autónoma, una vez tras el cierre
  auditado, a partir de capturas factuales inmutables. No autorizan entradas,
  salidas, cambios de parámetros ni reconstrucción de información futura.
- IOL REST (`IOL_REST`) es la fuente operativa de mercado. BYMA/A3/ROFEX
  complementan con evidencia válida. PPI y PPI Watch están retirados del
  alcance operativo; conservar origen/campos históricos y no reactivarlos.
  Market Watch READ_ONLY de GitHub era un monitor distinto, no PPI Watch.
  La compactación de fuente no acredita retiro físico, deshabilitación
  remota ni ausencia de procesos. El código/entrypoints históricos PPI aún
  conservados para fixtures, evidencia y compatibilidad no son rutas
  operativas autorizadas: no ejecutarlos. No inferir desaparición de todas
  las rutas directas del código ni borrar fixtures sin auditar consumidores.
- Rama objetivo: `main`. Estado de configuración: `CONFIGURED_MAIN`.
  La política de fuente selecciona `release_provenance_mode: GITHUB_MANAGED_V1`
  y `canonical_release_ref: main`. La autoridad estructural se verifica contra
  el catálogo exacto de workflows, no contra una aprobación en Markdown.
  El límite de confianza es GitHub Actions administrado (runner/API y evidencia
  del main protegido), no un emisor externo simulado ni la autocertificación
  de Python, wheels o providers del runner. El contrato anterior de seis roles
  de custodia CP311 permanece histórico en HOLD; no se declara validado.
  Predeploy y Promote se despachan manualmente por el propietario, en main
  protegido, primer intento, SHA exacto, tras CI independiente de control
  y producto del mismo SHA/árbol. Promote reobserva el recibo de CI y el
  artefacto inmutable mediante GitHub API antes de tocar el host.
  Mantenimiento host y rearm siguen retenidos literalmente; los canarios y
  observadores conservan únicamente su alcance. No reactivar rutas retiradas.
  La configuración de fuente no acredita exclusividad o revocación remota,
  ni protección efectiva, aprobación de un run, artefacto ni estado instalado:
  cada ejecución requiere sus propios recibos y ownership. Ningún GO automático.
- El catálogo compacto de este árbol conserva el
  [canario A386](../.github/workflows/rc6-a386-schedule-canary-readonly.yml):
  observa metadatos del scheduler nativo de GitHub sin host; no acredita
  cadencia de Market Watch, actividad del Droplet, CPU/RAM, mercado ni alertas.
  Las definiciones [A358 históricas](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/.github/workflows/rc6-schedule-watchdog.yml)
  (slots/runs de Market Watch, notificación desactivada en el puente) y
  [Market Watch READ_ONLY histórico](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/.github/workflows/rc6-market-watch-readonly.yml)
  (job de host en HOLD en el puente) quedan fuera del catálogo ejecutable
  de este árbol. El [manifiesto de retiro de fuente](../ops/policy/retired-workflows.json)
  preserva SHA/blob/digest, consumidores y metadatos de evidencia; no acredita
  archivo del payload, revocación de secretos, deshabilitación remota ni
  equivalencia de un sucesor. Cobertura física y de alertas: NO_VERIFICADO;
  recuperar un sustituto IOL-safe antes de autorizarlo. Los
  [antecedentes de observabilidad](audit/RC6_REPOSITORY_HYGIENE_20261226.md)
  describen el timer de silencio local y sus riesgos de cambio, no una
  autorización para modificarlo.
- Corte de fuente integrado observado: [PR #1455](https://github.com/mbalbo2023/Porota-trading/pull/1455),
  merge `d53f34648ca5a295f104b424c3d7f89b8d1edf05`,
  árbol `e1eb2ef78a3d97bf17900512eccf944ba3e84f69`; [CI de fuente main](https://github.com/mbalbo2023/Porota-trading/actions/runs/52106392832)
  verde (14.883 producto, 5.660 controles históricos/actuales, cero fallos/skips).
  El [PR #1456](https://github.com/mbalbo2023/Porota-trading/pull/1456)
  fue fusionado mediante PR normal protegido (sin bypass) el 27/12/2026 ART:
  merge `e2fc2aa1451ae327ae8bd77698d95e4cabafeaf3`, árbol exacto
  `24c2cb458dfcbc056de10c71e78287ddf95263e9`, head probado
  `88a7761ae2101bda8a18a073209c9202c83cdbec`.
  [CI 52196977218](https://github.com/mbalbo2023/Porota-trading/actions/runs/52196977218)
  cuatro jobs verdes: 14.414 entradas producto (14.155 activas y 259 archivadas,
  cero fallos/errores/skips), 2.059 casos de control + 1.722 subtests y control
  histórico exacto separado. [Ownership 52199213924](https://github.com/mbalbo2023/Porota-trading/actions/runs/52199213924)
  posterior a ready verde; [checkpoint de merge](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8135043393)
  y [liberación del WRITE_OWNER](https://github.com/mbalbo2023/Porota-trading/issues/980#issuecomment-8135043683).
  La cohorte sucesora requiere su propia CI y receipt exacto. Ninguno de estos
  recibos acredita imagen, release, runtime, retiro remoto de credenciales o
  mercado. Esos recibos pertenecen al puente histórico y no autorizan este release. [Recibo previo de puente #1435](https://github.com/mbalbo2023/Porota-trading/pull/1435)
  y [A358 #95](https://github.com/mbalbo2023/Porota-trading/actions/runs/52047184558)
  son historia, no pruebas actuales de actividad.
- Release condicionado a evidencia y ownership vigentes: [Predeploy V2](../.github/workflows/porota-predeploy-v2.yml)
  construye una vez y prueba el artefacto; [Promote V2](../.github/workflows/porota-deploy-v2-promote-production.yml)
  lo verifica, promueve y acredita física e integralmente. No reconstruir en
  Droplet. FIX-FORWARD ONLY. Mutex `rc6-unified-paper-deploy` con
  `cancel-in-progress: false`. La salud futura no es precondición de
  instalar. Mercado cerrado o fuente externa degradada no vetan por sí
  solos un deploy técnico seguro: la admisión de mercado es por instrumento.
- Los controles de release estructurados y
  [test-policy.yaml](../ops/policy/test-policy.yaml) determinan pruebas; un
  antecedente histórico no añade gates. Éxito de workflow no equivale a
  validación de runtime. Sólo los recibos de la capa aplicable permiten
  avanzar su estado. Los cambios puramente Markdown no construyen ni
  despliegan.

## Decisiones de arquitectura

- [ADR](adr/): diseño con estado explícito **PROPUESTO.** o **ACEPTADO.**.
  Una decisión de diseño, incluso aceptada, no acredita implementación, autorización
  operativa ni runtime; el guard contrasta sus afirmaciones con las políticas.

## Evidencia, seguimiento e historia (no instrucciones activas)

- [Auditorías](audit/) y [seguimiento de migración](auditoria-rc6/) conservan
  observaciones fechadas, RCA, regresiones, decisiones, pendientes y
  fuentes. Recuperar sólo el antecedente aplicable; no convertirlo en
  procedimiento vigente ni reescribirlo para que coincida con HEAD.
- [Índice histórico](history/README.md) y [checkpoint de septiembre](../POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md)
  conservan versiones anteriores, no permisos ni gates actuales.
- Los documentos bajo `docs/evidence/` y `docs/releases/` describen
  evidencias/entregas concretas, no nuevas reglas operativas. Los pendientes
  y ownership se mantienen en las fuentes de continuidad y PR de GitHub.

## Censo explícito de documentos no normativos

Cada entrada clasifica el path exacto; pertenecer a un directorio de auditoría
no basta para registrarlo. EVIDENCE y HISTORICAL conservan el corte; DESIGN y
PROPOSAL describen diseño/propuesta sin autoridad de ejecución; los índices
HISTORY_INDEX, EVIDENCE_INDEX y LEARNING_INDEX navegan por sus antecedentes.
Las fuentes originales siguen en ambas historias de Git. En especial, las
instrucciones fechadas de noviembre y el checkpoint de septiembre son evidencia
histórica, nunca una orden de repetir acciones, restaurar PPI ni modificar lo instalado.

<!-- porota:classified-documents:start -->
- [POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md](../POROTA_TRADING_CHECKPOINT_CANONICO_RC6_2026-09-05.md) — HISTORICAL
- [docs/RC6_20261119_GATEWAY_RELEASE_BLOCKERS_HANDOFF.md](RC6_20261119_GATEWAY_RELEASE_BLOCKERS_HANDOFF.md) — HISTORICAL
- [docs/RC6_HANDOFF_2026-11-19.md](RC6_HANDOFF_2026-11-19.md) — HISTORICAL
- [docs/adr/0001-modular-monolith-capabilities-authority.md](adr/0001-modular-monolith-capabilities-authority.md) — DESIGN
- [docs/audit/RC6_313_TRADER_SCHEDULER_RCA_2026-12-21.md](audit/RC6_313_TRADER_SCHEDULER_RCA_2026-12-21.md) — EVIDENCE
- [docs/audit/RC6_313_WORKERS_TIMERS_INVENTORY_2026-12-21.md](audit/RC6_313_WORKERS_TIMERS_INVENTORY_2026-12-21.md) — EVIDENCE
- [docs/audit/RC6_315_FI_ADMIN_CLOSURE_RCA_2026-12-22.md](audit/RC6_315_FI_ADMIN_CLOSURE_RCA_2026-12-22.md) — EVIDENCE
- [docs/audit/RC6_316_DEFERRED_CUSTODY_RCA_2026-12-22.md](audit/RC6_316_DEFERRED_CUSTODY_RCA_2026-12-22.md) — EVIDENCE
- [docs/audit/RC6_317_CLOSED_CADENCE_RCA_2026-12-22.md](audit/RC6_317_CLOSED_CADENCE_RCA_2026-12-22.md) — EVIDENCE
- [docs/audit/RC6_323_FI_FACTUAL_RECEIPT_RCA_20261227.md](audit/RC6_323_FI_FACTUAL_RECEIPT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_AI_IOL_NEGATIVE_CUSTODY_20261227.md](audit/RC6_323_AI_IOL_NEGATIVE_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_LOCAL_CONTINUITY_RCA_20261227.md](audit/RC6_323_LOCAL_CONTINUITY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NEUTRAL_SQLITE_INDEX_TRANSITION_RCA_20261227.md](audit/RC6_323_NEUTRAL_SQLITE_INDEX_TRANSITION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_POSTCLOSE_RESOURCE_RCA_2026-12-26.md](audit/RC6_323_POSTCLOSE_RESOURCE_RCA_2026-12-26.md) — EVIDENCE
- [docs/audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md](audit/RC6_323_RCA_TYPED_LEARNING_2026-12-26.md) — EVIDENCE
- [docs/audit/RC6_323_CI_CD_LESSONS_20261228.md](audit/RC6_323_CI_CD_LESSONS_20261228.md) — EVIDENCE
- [docs/audit/RC6_323_REPORT_ONLY_ECONOMICS_RCA_20261227.md](audit/RC6_323_REPORT_ONLY_ECONOMICS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIREMENT_CUSTODY_RCA_20261227.md](audit/RC6_323_RETIREMENT_CUSTODY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_POLICY_LABELS_RCA_20261227.md](audit/RC6_323_RETIRED_POLICY_LABELS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_TYPED_NEGATIVE_CUSTODY_20261227.md](audit/RC6_323_TYPED_NEGATIVE_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_V1_REPORT_ONLY_CUSTODY_RCA_20261227.md](audit/RC6_323_V1_REPORT_ONLY_CUSTODY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_IOL_OBSERVATION_NAMESPACE_RCA_20261227.md](audit/RC6_IOL_OBSERVATION_NAMESPACE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_CI_CONTRACT_CUSTODY_20261227.md](audit/RC6_323_RETIRED_CI_CONTRACT_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_POSTCLOSE_CAMPAIGN_CUSTODY_20261227.md](audit/RC6_323_RETIRED_POSTCLOSE_CAMPAIGN_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_CALENDAR_CAFCI_REFRESH_PENDING.md](audit/RC6_CALENDAR_CAFCI_REFRESH_PENDING.md) — EVIDENCE
- [docs/audit/RC6_CAPACIDAD_IOL_2026-12-04.md](audit/RC6_CAPACIDAD_IOL_2026-12-04.md) — EVIDENCE
- [docs/audit/RC6_COMPLEXITY_ARCHITECTURE_20261226.md](audit/RC6_COMPLEXITY_ARCHITECTURE_20261226.md) — EVIDENCE
- [docs/audit/RC6_PORTFOLIO_RISK_HORIZONS_20261226.md](audit/RC6_PORTFOLIO_RISK_HORIZONS_20261226.md) — EVIDENCE
- [docs/audit/RC6_POST_BRIDGE_WORKFLOW_CATALOG_PROPOSAL_20261226.md](audit/RC6_POST_BRIDGE_WORKFLOW_CATALOG_PROPOSAL_20261226.md) — PROPOSAL
- [docs/audit/RC6_REPOSITORY_HYGIENE_20261226.md](audit/RC6_REPOSITORY_HYGIENE_20261226.md) — EVIDENCE
- [docs/audit/RC6_SCALPING_CALIBRATION_20261226.md](audit/RC6_SCALPING_CALIBRATION_20261226.md) — EVIDENCE
- [docs/auditoria-rc6/ADMISION_PAPER_FCI_DASHBOARD_20261211.md](auditoria-rc6/ADMISION_PAPER_FCI_DASHBOARD_20261211.md) — EVIDENCE
- [docs/auditoria-rc6/BACKTEST_PAPER_2026-11-24.md](auditoria-rc6/BACKTEST_PAPER_2026-11-24.md) — EVIDENCE
- [docs/auditoria-rc6/BACKTEST_PAPER_2026-11-25.md](auditoria-rc6/BACKTEST_PAPER_2026-11-25.md) — EVIDENCE
- [docs/auditoria-rc6/CENSO_DESCARTES_PRE_EVALUACION.md](auditoria-rc6/CENSO_DESCARTES_PRE_EVALUACION.md) — EVIDENCE
- [docs/auditoria-rc6/CIERRE_PENDIENTES_20261208.md](auditoria-rc6/CIERRE_PENDIENTES_20261208.md) — EVIDENCE
- [docs/auditoria-rc6/FAMILIAS_ESPECIALIZADAS_20261208.md](auditoria-rc6/FAMILIAS_ESPECIALIZADAS_20261208.md) — EVIDENCE
- [docs/auditoria-rc6/HANDOFF.md](auditoria-rc6/HANDOFF.md) — HISTORICAL
- [docs/auditoria-rc6/MATRIZ_MIGRACION_RUEDA.md](auditoria-rc6/MATRIZ_MIGRACION_RUEDA.md) — EVIDENCE
- [docs/auditoria-rc6/MIGRACION_IOL_OFFHOST.md](auditoria-rc6/MIGRACION_IOL_OFFHOST.md) — EVIDENCE
- [docs/auditoria-rc6/PLAN_FIX_FORWARD_2026-12-11.md](auditoria-rc6/PLAN_FIX_FORWARD_2026-12-11.md) — EVIDENCE
- [docs/auditoria-rc6/RCA_DATOS_PREOPEN_2026-11-25.md](auditoria-rc6/RCA_DATOS_PREOPEN_2026-11-25.md) — EVIDENCE
- [docs/auditoria-rc6/RCA_RUEDA_2026-11-24.md](auditoria-rc6/RCA_RUEDA_2026-11-24.md) — EVIDENCE
- [docs/auditoria-rc6/RCA_Y_LECCIONES.md](auditoria-rc6/RCA_Y_LECCIONES.md) — LEARNING_INDEX
- [docs/auditoria-rc6/README.md](auditoria-rc6/README.md) — EVIDENCE_INDEX
- [docs/auditoria-rc6/TIMERS.md](auditoria-rc6/TIMERS.md) — HISTORICAL
- [docs/auditoria-rc6/rueda-2026-12-04/README.md](auditoria-rc6/rueda-2026-12-04/README.md) — EVIDENCE
- [docs/auditoria-rc6/rueda-2026-12-04/actions.md](auditoria-rc6/rueda-2026-12-04/actions.md) — EVIDENCE
- [docs/auditoria-rc6/rueda-2026-12-04/dashboard.md](auditoria-rc6/rueda-2026-12-04/dashboard.md) — EVIDENCE
- [docs/auditoria-rc6/rueda-2026-12-04/droplet.md](auditoria-rc6/rueda-2026-12-04/droplet.md) — EVIDENCE
- [docs/auditoria-rc6/rueda-2026-12-04/operaciones.md](auditoria-rc6/rueda-2026-12-04/operaciones.md) — EVIDENCE
- [docs/history/README.md](history/README.md) — HISTORY_INDEX
- [docs/ops/RC6_MAIN_BRIDGE_SOURCE_ONLY_PROPOSAL_20261226.md](ops/RC6_MAIN_BRIDGE_SOURCE_ONLY_PROPOSAL_20261226.md) — PROPOSAL
- [docs/audit/RC6_323_CI_IMPORT_AND_NATIVE_VISUAL_RCA_20261227.md](audit/RC6_323_CI_IMPORT_AND_NATIVE_VISUAL_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_DASHBOARD_COLD_CUSTODY_RCA_20261227.md](audit/RC6_323_DASHBOARD_COLD_CUSTODY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_DUAL_CONTROL_AND_WORKFLOW_PIN_RCA_20261227.md](audit/RC6_323_DUAL_CONTROL_AND_WORKFLOW_PIN_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ACTIVE_FAMILY_ROLE_PROJECTION_RCA_20261227.md](audit/RC6_323_ACTIVE_FAMILY_ROLE_PROJECTION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_MARKET_MONITOR_PAPER_RETIREMENT_RCA_20261227.md](audit/RC6_323_MARKET_MONITOR_PAPER_RETIREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_EXACT_PAPER_LEDGER_ZERO_RCA_20261227.md](audit/RC6_323_EXACT_PAPER_LEDGER_ZERO_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_LEGACY_WORKFLOW_FREEZE_RCA_20261227.md](audit/RC6_323_LEGACY_WORKFLOW_FREEZE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ROTATION_UID_EXACT_RCA_20261227.md](audit/RC6_323_ROTATION_UID_EXACT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_CARRY_POSTCLOSE_RCA_20261227.md](audit/RC6_323_CARRY_POSTCLOSE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NEUTRAL_SOURCE_COMPARISON_RCA_20261227.md](audit/RC6_323_NEUTRAL_SOURCE_COMPARISON_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_CONTROL_PROVENANCE_CANARY_RCA_20261227.md](audit/RC6_323_CONTROL_PROVENANCE_CANARY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_BENCHMARK_REENTRY_RCA_20261227.md](audit/RC6_323_RETIRED_BENCHMARK_REENTRY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_SANITIZED_SNAPSHOT_EXACT_ZERO_RCA_20261227.md](audit/RC6_323_SANITIZED_SNAPSHOT_EXACT_ZERO_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ROOTLESS_DATABASE_EXACT_ZERO_RCA_20261227.md](audit/RC6_323_ROOTLESS_DATABASE_EXACT_ZERO_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ISSUE600_NATIVE_CAPACITY_FIXTURE_RCA_20261227.md](audit/RC6_323_ISSUE600_NATIVE_CAPACITY_FIXTURE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_REMOVED_TEST_CUSTODY_RELOCATION_RCA_20261227.md](audit/RC6_323_REMOVED_TEST_CUSTODY_RELOCATION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ACTIVE_CODEC_FUND_REASON_RCA_20261227.md](audit/RC6_323_ACTIVE_CODEC_FUND_REASON_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_MODULE_INVENTORY_NATIVE_SCALE_RCA_20261227.md](audit/RC6_323_MODULE_INVENTORY_NATIVE_SCALE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_COUNTERFACTUAL_READER_RCA_20261227.md](audit/RC6_323_NATIVE_COUNTERFACTUAL_READER_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_FAILURE_RELAY_FI_REASON_RCA_20261227.md](audit/RC6_323_NATIVE_FAILURE_RELAY_FI_REASON_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_RUNTIME_TEST_CONTRACTS_RCA_20261227.md](audit/RC6_323_NATIVE_RUNTIME_TEST_CONTRACTS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_TECHNICAL_ADMISSION_RCA_20261227.md](audit/RC6_323_NATIVE_TECHNICAL_ADMISSION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_TEST_SUCCESSORS_RCA_20261227.md](audit/RC6_323_NATIVE_TEST_SUCCESSORS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_POSTCLOSE_AND_ECONOMICS_REGRESSION_RCA_20261227.md](audit/RC6_323_POSTCLOSE_AND_ECONOMICS_REGRESSION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_SQLITE_DEPLOY_FENCE_RCA_20261227.md](audit/RC6_323_SQLITE_DEPLOY_FENCE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_CAPACITY_SELECTOR_RETIREMENT_RCA_20261227.md](audit/RC6_CAPACITY_SELECTOR_RETIREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_IOL_NATIVE_CAPACITY_LABEL_RCA_20261227.md](audit/RC6_IOL_NATIVE_CAPACITY_LABEL_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_NATIVE_REGRESSION_SEAMS_RCA_20261227.md](audit/RC6_NATIVE_REGRESSION_SEAMS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_PAPER_EVIDENCE_ERROR_OWNERSHIP_RCA_20261227.md](audit/RC6_PAPER_EVIDENCE_ERROR_OWNERSHIP_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_REFERENCE_INVENTORY_STATUS_RCA_20261227.md](audit/RC6_REFERENCE_INVENTORY_STATUS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_SCALPING_DATED_CAPABILITY_RCA_20261227.md](audit/RC6_SCALPING_DATED_CAPABILITY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_A138_HISTORICAL_BLOB_CUSTODY_RCA_20261227.md](audit/RC6_323_A138_HISTORICAL_BLOB_CUSTODY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ACTIVE_DIAGNOSTIC_FIXTURES_RCA_20261227.md](audit/RC6_323_ACTIVE_DIAGNOSTIC_FIXTURES_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_CURRENT_RUNTIME_PROVIDER_RCA_20261227.md](audit/RC6_323_CURRENT_RUNTIME_PROVIDER_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_DASHBOARD_NATIVE_CONTRACT_RCA_20261227.md](audit/RC6_323_DASHBOARD_NATIVE_CONTRACT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_DUAL_PLAN_CADENCE_REPIN_RCA_20261227.md](audit/RC6_323_DUAL_PLAN_CADENCE_REPIN_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_FI_CAPACITY_MARKER_RCA_20261227.md](audit/RC6_323_FI_CAPACITY_MARKER_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_HOST_CREDENTIAL_ROTATION_CONTRACT_20261227.md](audit/RC6_323_HOST_CREDENTIAL_ROTATION_CONTRACT_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_IOL_ROUTING_POLICY_RCA_20261227.md](audit/RC6_323_IOL_ROUTING_POLICY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_LEGACY_DIAGNOSTIC_CONTROL_CUSTODY_20261227.md](audit/RC6_323_LEGACY_DIAGNOSTIC_CONTROL_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_CADENCE_REGRESSION_RCA_20261227.md](audit/RC6_323_NATIVE_CADENCE_REGRESSION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_CONTROL_FIXTURES_RCA_20261227.md](audit/RC6_323_NATIVE_CONTROL_FIXTURES_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_LEDGER_GATE_RETIREMENT_RCA_20261227.md](audit/RC6_323_NATIVE_LEDGER_GATE_RETIREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_SELECTOR_RETIRED_ERROR_RCA_20261227.md](audit/RC6_323_NATIVE_SELECTOR_RETIRED_ERROR_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_POSTCLOSE_ADMISSION_CUTOFF_RCA_20261227.md](audit/RC6_323_POSTCLOSE_ADMISSION_CUTOFF_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_PRODUCTION_CREDENTIAL_SCOPE_RCA_20261227.md](audit/RC6_323_PRODUCTION_CREDENTIAL_SCOPE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_PUBLIC_CAPACITY_RETIREMENT_RCA_20261227.md](audit/RC6_323_PUBLIC_CAPACITY_RETIREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RECOVERED_DOCUMENT_CUSTODY_RCA_20261227.md](audit/RC6_323_RECOVERED_DOCUMENT_CUSTODY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_REMOTE_RELEASE_AUTHORITY_RCA_20261227.md](audit/RC6_323_REMOTE_RELEASE_AUTHORITY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_INCIDENT_ENTRYPOINT_CUSTODY_20261227.md](audit/RC6_323_RETIRED_INCIDENT_ENTRYPOINT_CUSTODY_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_MANUAL_DEPLOY_RCA_20261227.md](audit/RC6_323_RETIRED_MANUAL_DEPLOY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIRED_SCHEDULER_PROJECTION_RCA_20261227.md](audit/RC6_323_RETIRED_SCHEDULER_PROJECTION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIREMENT_CONFIG_COVERAGE_RCA_20261227.md](audit/RC6_323_RETIREMENT_CONFIG_COVERAGE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RETIREMENT_MIGRATED_CONTROLS_20261227.md](audit/RC6_323_RETIREMENT_MIGRATED_CONTROLS_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RUNTIME_COUNTER_PROOF_RCA_20261227.md](audit/RC6_323_RUNTIME_COUNTER_PROOF_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_SAME_RUN_CONTROL_PROVENANCE_RCA_20261227.md](audit/RC6_323_SAME_RUN_CONTROL_PROVENANCE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_SELECTOR_GOLDEN_RCA_20261227.md](audit/RC6_323_SELECTOR_GOLDEN_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_UNUSED_CLASS_TERMS_RCA_20261227.md](audit/RC6_323_UNUSED_CLASS_TERMS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_PERFORMANCE_RETIREMENT_RCA_20261227.md](audit/RC6_PERFORMANCE_RETIREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_PUBLIC_SNAPSHOT_SCOPE_RCA_20261227.md](audit/RC6_PUBLIC_SNAPSHOT_SCOPE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_RETIRED_BUDGET_BOOT_BOUNDARY_RCA_20261227.md](audit/RC6_RETIRED_BUDGET_BOOT_BOUNDARY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ROLE_RESOURCE_POSTFLIGHT_RCA_20261227.md](audit/RC6_323_ROLE_RESOURCE_POSTFLIGHT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_SEALED_CONTROL_ISSUER_INGRESS_RCA_20261227.md](audit/RC6_323_SEALED_CONTROL_ISSUER_INGRESS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_TRADER_DETAIL_COVERAGE_RCA_20261227.md](audit/RC6_323_TRADER_DETAIL_COVERAGE_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_CONTROL_COLLECTOR_NAMESPACE_DRAIN_RCA_20261227.md](audit/RC6_323_CONTROL_COLLECTOR_NAMESPACE_DRAIN_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_CANONICAL_FAMILY_SOURCE_READINESS_20261227.md](audit/RC6_323_CANONICAL_FAMILY_SOURCE_READINESS_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_GUEST_KEY_TRANSITION_ATOMIC_REVIEW_FIX_RCA_20261227.md](audit/RC6_323_GUEST_KEY_TRANSITION_ATOMIC_REVIEW_FIX_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_GUEST_LOCAL_KEY_TRANSITION_RCA_20261227.md](audit/RC6_323_GUEST_LOCAL_KEY_TRANSITION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_HOSTED_NAMESPACE_PROBE_DIAGNOSTIC_RCA_20261228.md](audit/RC6_323_HOSTED_NAMESPACE_PROBE_DIAGNOSTIC_RCA_20261228.md) — EVIDENCE
- [docs/audit/RC6_323_HOSTED_SYNTHETIC_COLLECTOR_ISSUER_CANARY_RCA_20261227.md](audit/RC6_323_HOSTED_SYNTHETIC_COLLECTOR_ISSUER_CANARY_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_HOSTED_TOOLCHAIN_MEASUREMENT_RCA_20261227.md](audit/RC6_323_HOSTED_TOOLCHAIN_MEASUREMENT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_LOCAL_PROVIDER_BINDING_SPLIT_APPROVAL_ISOLATION_RCA_20261227.md](audit/RC6_323_LOCAL_PROVIDER_BINDING_SPLIT_APPROVAL_ISOLATION_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_NATIVE_FCI_TRADER_SOURCE_AUDIT_20261227.md](audit/RC6_323_NATIVE_FCI_TRADER_SOURCE_AUDIT_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_PORTFOLIO_ALLOCATION_STRATEGY_REVIEW_20261227.md](audit/RC6_323_PORTFOLIO_ALLOCATION_STRATEGY_REVIEW_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_PROVIDER_BINDING_CATALOG_INTEGRATION_20261227.md](audit/RC6_323_PROVIDER_BINDING_CATALOG_INTEGRATION_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_TRADER_FCI_CAPITAL_BUDGET_RCA_20261227.md](audit/RC6_323_TRADER_FCI_CAPITAL_BUDGET_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_TRADER_SOURCE_SQL_RECONCILIATION_20261227.md](audit/RC6_323_TRADER_SOURCE_SQL_RECONCILIATION_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_WORKER_RESOURCE_METRICS_OFFHOST_20261227.md](audit/RC6_323_WORKER_RESOURCE_METRICS_OFFHOST_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_HOSTED_KEYRING_PINNED_ANCHOR_RCA_20261227.md](audit/RC6_323_HOSTED_KEYRING_PINNED_ANCHOR_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_ACTUAL_CONTROL_COLLECTION_INGRESS_RCA_20261227.md](audit/RC6_323_ACTUAL_CONTROL_COLLECTION_INGRESS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_RECEIPT_DENOMINATOR_RCA_20261227.md](audit/RC6_323_RECEIPT_DENOMINATOR_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_HOSTED_ARCHIVE_METADATA_CENSUS_RCA_20261227.md](audit/RC6_323_HOSTED_ARCHIVE_METADATA_CENSUS_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_323_REAL_CONTROL_STERILE_CHECKOUT_RCA_20261227.md](audit/RC6_323_REAL_CONTROL_STERILE_CHECKOUT_RCA_20261227.md) — EVIDENCE
- [docs/audit/RC6_RETIRED_HISTORY_PRECLAIM_READONLY_20261229.md](audit/RC6_RETIRED_HISTORY_PRECLAIM_READONLY_20261229.md) — EVIDENCE
- [docs/audit/RC6_RETIRED_HISTORY_ACCESS_INSPECTION_20261229.md](audit/RC6_RETIRED_HISTORY_ACCESS_INSPECTION_20261229.md) — EVIDENCE
- [docs/audit/RC6_DEPLOY_DEPENDENCY_OBSOLESCENCE_20261229.md](audit/RC6_DEPLOY_DEPENDENCY_OBSOLESCENCE_20261229.md) — EVIDENCE
- [docs/audit/RC6_323_HIGIENE_PYTHON_Y_CUSTODIA_20261230.md](audit/RC6_323_HIGIENE_PYTHON_Y_CUSTODIA_20261230.md) — EVIDENCE
- [docs/audit/RC6_323_MATRIZ_CIERRE_UNICO_PR_20261230.md](audit/RC6_323_MATRIZ_CIERRE_UNICO_PR_20261230.md) — EVIDENCE
<!-- porota:classified-documents:end -->

## Control de vigencia

El guard [porota_docs_authority.py](../scripts/porota_docs_authority.py)
clasifica los Markdown rastreados mediante las dos listas explícitas anteriores y la clasificación compatible
con cada path. Toda alta, baja o rename Markdown exige actualizar el censo;
no se acepta por prefijo de evidencia. Si se añade un documento normativo,
registrarlo como activo y enlazar el índice desde ese documento. Las reglas estructuradas y los
refs de workflows se contrastan; se detectan afirmaciones explícitas de
sentido contrario en documentos activos, sin buscar palabras aisladas ni
escanear historia como normativa. Las citas en bloque y ejemplos cercados
son citas/ejemplos, no mecanismos para introducir reglas vigentes.

El guard no entiende toda paráfrasis libre ni acredita políticas remotas,
ownership, readiness o runtime. Revisar cualquier nuevo texto normativo por
significado y mantener los tests de regresión. La configuración gestionada requiere la comprobación exacta del catálogo y el
selector versionado de la política; el guard no activa release por aceptar
esa forma. En `SOURCE_BRIDGE_HOLD` histórico no hay ref de release autorizado.
La comparación hipotética del contrato V2 de seis roles tampoco concede
autoridad. La etiqueta `CONFIGURED_MAIN` es sólo configuración de fuente,
no una afirmación de protección/custodia remota, artefacto o despliegue físico.

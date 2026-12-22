# RC6 #313: inventario workers y timers — auditoría READ_ONLY

SHA 6c263a3120b958101cebf12ae6925ed6e1adbe08 · tree a41a1b5d0b354a46dec015420d567a0014755863 · attempt 50937859294-1. Recibo físico validado. Observación 2026-12-22T00:50:54.796651+00:00; CLOSED. Las cadencias provienen de las definiciones de código exactas salvo donde se indica; el inventario efectivo acredita binding, enabled, active y último resultado, no toda la configuración efectiva ni performance OPEN. UTC convertida ART -03. No hubo reejecución ni modificación.

## 16 timers activos (de 34)

| Timer | Cadencia/ventana declarada ART | Última ejecución ART (duración) | Trabajo y decisión |
|---|---|---|---|
| `porota-byma-morning-watch-rc6.timer` | 08:30 hábil | 21/12 08:30:00 · success / exit 0 · 9 s | Captura pública estructurada + autoridad/fingerprint. PREOPEN; mantener. |
| `porota-candle-integrity-rc6.timer` | 10:35; 11–16 :05/:35; 17:05; 23:45 hábil | 21/12 17:05:00 · success / exit 0 · 5 s | Chequea 5.000 últimos candle_versions, JSON, calidad/volumen, dirty/worker. Distinto de prueba causal intramarket. Candidato a mover el barrido amplio a PREOPEN y POSTCLOSE sólo con prueba de que las alarmas online equivalentes preservan integridad; duración previa 5s, no prioridad sin medición. |
| `porota-fast-functional-health-rc6.timer` | Boot +3min / cada 5min | 21/12 21:48:43 · success / exit 0 · 1 s | Salud read-only acotada, no full DB scan; mantener durante rueda y fuera. |
| `porota-full-db-integrity-rc6.timer` | 23:20 hábil + jitter ≤120s | 18/12 23:21:01 · success / exit 0 · 257 s | SQLite integral costoso, Nice=15/IO idle, ya fuera de rueda. Mantener. |
| `porota-introspection-publish-rc6.timer` | Cada hora :42 + jitter ≤30s | 21/12 21:42:05 · success / exit 0 · 1 s | Publicación sanitizada crítica. Rootless ejecuta sólo OPEN, fuera devuelve recibo cerrado sin trabajo. No mover sin preservar publicación/alerta útil. |
| `porota-introspection-rc6.timer` | Cada hora :35 | 21/12 21:35:00 · success / exit 0 · 0 s | Introspección funcional + Telegram critical IOL auth/429/current/book; rootless skip fuera de OPEN. No mover diagnóstico vivo; desdoblar proyecciones pesadas después del cierre si medición acredita costo. |
| `porota-iol-oauth-health-rc6.timer` | Boot+2min, cada 10min; 09:30 y 10:20 hábil | 21/12 21:45:26 · success / exit 0 · 2 s | IOL auth/proactive refresh, NAV FCI pendientes y revalidación PAPER automática cuando corresponde; crítico, no mover. |
| `porota-iol-shadow-collector-rc6.timer` | 10:30–17:59 cada 1min hábil, FCI daily/late exact T+1 guards | 21/12 17:59:04 · success / exit 0 · 2 s | Source-cycle: IOL capture con guard de fuente y familia, BYMA/CNV/A3 público TTL60s, full-evidence TTL5min; late exact IOL-only. Captura causal no retroconstruible + referencias PAPER/FCI y revalidación. No posponer captura; deferir sólo proyección full evidence si consumidores/TTL y snapshot nativo demuestran independencia. |
| `porota-local-eod-history-rc6.timer` | 17:15–17:55 cada 5min; 18–22:55 cada 5min hábil | 21/12 21:50:15 · success / exit 0 · 1 s | Históricos locales/receipts; código exige floor de publicación fuente (18:15 COM19031), por ende disparos 17:15–18:10 son NOT_DUE bajo horario actual, no ingesta. Ya offhours; eliminación de disparos no prioritario y requiere clock/calendar, mantener 45s child cap. |
| `porota-market-watch-silence-rc6.timer` | 11–16 :03,13,23,33,43,53; 17:03 y 17:13 hábil | 21/12 17:13:04 · success / exit 0 · 4 s | Aviso de ausencia de market watch independiente; no impedir detección crítica. |
| `porota-preopen-rc6.timer` | 09:45 y 10:20 hábil | 21/12 10:20:24 · success / exit 0 · 3 s | Entradas PAPER fail-closed, t−10, comprobación calendario y release. Mantener. Recibo T10 21/12 era otro release, no prueba OPEN #313. |
| `porota-rc6-candle-inmarket-verify.timer` | 10:40,10:50; 11–16 cada 10min hábil | 21/12 16:50:01 · exit-code / exit 1 · 6 s | Prueba causal velas 1m/5m con muestras nativas IOL; no equivalente al audit de semántica de 5k filas. Último exit1 de release anterior: causa exacta NO_VERIFICADA sin receipt del job; no suprimir. |
| `porota-runtime-evidence-rc6.timer` | Cada hora :50 + jitter ≤30s | 21/12 21:50:15 · success / exit 0 · 1 s | Export sanitizado evidencia runtime GitHub; no confundir con supervisión. Puede revisarse compactación/publicación diferida si se preservan freshness, auditoría y incidentes. Ultimo 1s no demuestra cuello de botella. |
| `porota-scheduler-export-rc6.timer` | Boot+2min / cada 5min | 21/12 21:48:43 · success / exit 0 · 3 s | Inventario systemd sanitizado para dashboard, next clocks. No diferir (snapshot stale ocultaría timer real). Último 3s. |
| `porota-snapshot-postclose-rc6.timer` | 17:23 y 18:23 hábil; ExecCondition ventana de último cierre + floor +8..+15 | 21/12 18:23:06 · timeout / exit 15 · 122 s | Snapshot→postclose review→decision evidence→validación. Último timeout 122s antes de #313. Contrato mismatch (120s unit vs hasta 600s por child y 60s validation). Sólo POSTCLOSE; propuesta abajo. |
| `porota-snapshot-preopen-rc6.timer` | 10:10 hábil | 21/12 10:10:05 · success / exit 0 · 27 s | Snapshot + freshness 15s + proyección validación diaria 45s; mantener PREOPEN. Último éxito 27s. |

Las duraciones de jobs que se saltaron por fase no estiman su costo en OPEN. Los valores exactos del trigger/último resultado se preservan en runtime.json. Todos los active timers enabled y binding MATCH; five critical_bindings VALIDADO_RUNTIME.

## 18 timers no activos: no inducen carga de rueda

| Timer | Clasificación física | Estado | Decisión |
|---|---|---|---|
| `porota-1016-github-verify.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-a3-history-daily-rc6.timer` | QUARANTINED_TIMER | masked/masked/inactive | Mantener estado; sin reactivación. |
| `porota-a3-history-reconcile-rc6.timer` | QUARANTINED_TIMER | masked/masked/inactive | Mantener estado; sin reactivación. |
| `porota-a3-history-weekend-rc6.timer` | QUARANTINED_TIMER | masked/masked/inactive | Mantener estado; sin reactivación. |
| `porota-contract-evidence-hf6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-contract-evidence-rc6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-contract-evidence-weekend-backfill-rc6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-functional-health-rc6.timer` | RETIRED_TIMER | not-found/—/inactive | Mantener estado; sin reactivación. |
| `porota-gdelt-event-risk-rc6.timer` | RETIRED_TIMER | not-found/—/inactive | Mantener estado; sin reactivación. |
| `porota-history-postclose-rc6.timer` | QUARANTINED_TIMER | masked/masked/inactive | Mantener estado; sin reactivación. |
| `porota-host-general-backup-rc6.timer` | QUARANTINED_TIMER | masked/masked/inactive | Mantener estado; sin reactivación. |
| `porota-introspeccion-hf4.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-live-decision-cockpit-rc6.timer` | EXTERNAL_RC6 | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-log-export-hf6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-ppi-argentina-nightly-rc6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-preopen.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-scheduler-export-hf6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |
| `porota-weekend-ingestion-audit-rc6.timer` | RESIDUAL | loaded/disabled/inactive | Mantener estado; sin reactivación. |

## 42 services observados (inventario completo del scope RC6_POLICY_EXACT_UNITS)

| Service | Clasificación | Estado/final observado |
|---|---|---|
| `porota-1016-github-verify.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-a3-history-rc6@.service` | ACTIVE_SERVICE | template/N/A · NOT_APPLICABLE_TEMPLATE · — |
| `porota-a3-history-rc6@DAILY_INCREMENTAL.service` | BOUND_SERVICE | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-a3-history-rc6@RECONCILE.service` | BOUND_SERVICE | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-a3-history-rc6@WEEKEND_DEEP.service` | BOUND_SERVICE | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-byma-morning-watch-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-candle-integrity-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-contract-evidence-dashboard-hf6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-contract-evidence-hf6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-contract-evidence-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-contract-evidence-weekend-backfill-rc6.service` | RETIRED_LEGACY | not-found/inactive · UNIT_UNAVAILABLE · — |
| `porota-critical-approval-rc6.service` | EXTERNAL_RC6 | loaded/active · RUNNING · — |
| `porota-critical-github-proxy-rc6.service` | EXTERNAL_RC6 | loaded/active · RUNNING · — |
| `porota-fast-functional-health-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-full-db-integrity-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-functional-health-rc6.service` | RETIRED_SERVICE | not-found/inactive · UNIT_UNAVAILABLE · — |
| `porota-gdelt-event-risk-rc6.service` | RETIRED_SERVICE | not-found/inactive · UNIT_UNAVAILABLE · — |
| `porota-history-postclose-rc6.service` | QUARANTINED_SERVICE | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-host-general-backup-rc6.service` | QUARANTINED_SERVICE | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-introspeccion-hf4.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-introspection-publish-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-introspection-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-iol-oauth-health-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-iol-shadow-collector-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-live-decision-cockpit-rc6.service` | EXTERNAL_RC6 | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-local-eod-history-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-log-export-hf6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-market-watch-silence-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-ppi-argentina-complete-now-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-ppi-argentina-nightly-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-ppi-fullfamily-history-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-ppi-web-residual-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-preopen-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-preopen.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-private-snapshot.service` | EXTERNAL_RC6 | loaded/inactive · NO_EXECUTION_OBSERVED · — |
| `porota-rc6-candle-inmarket-verify.service` | ACTIVE_SERVICE | loaded/failed · COMPLETED · exit-code |
| `porota-runtime-evidence-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-scheduler-export-hf6.service` | RETIRED_LEGACY | not-found/inactive · UNIT_UNAVAILABLE · — |
| `porota-scheduler-export-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-snapshot-postclose-rc6.service` | ACTIVE_SERVICE | loaded/failed · COMPLETED · timeout |
| `porota-snapshot-preopen-rc6.service` | ACTIVE_SERVICE | loaded/inactive · COMPLETED · success |
| `porota-weekend-ingestion-audit-rc6.service` | RESIDUAL | loaded/inactive · NO_EXECUTION_OBSERVED · — |

No ejecutar residuales, retired, backups ni cuarentena. Los dos externos activos critical approval / critical GitHub proxy son autoridad/seguridad; no mover. Su cadencia interna y recursos no se midieron en esta evidencia.

## Controller 9/9 hijos RUNNING, supervisor y threads internos

| Worker/owner | Cadencia declarada y fase | Acción | Evidencia física #313 |
|---|---|---|---|
| controller / supervisor | 5s start-to-start; settle cauciones, DailyRisk, exit_positions, A3 future feed + broker supervision; mark_equity cada ≥30s desde último completion | No posponer supervisor/EXIT/risk ni marks necesarios para obligaciones/posición. Perfilar scopes SQL, mantener atomicidad. Dos FCI abiertos, no libro plano. | heartbeat 2.165s RUNNING; writer timings after-close DAILY_RISK 180/15min, EQUITY_MARK 26/15min ≈ cadence prevista. |
| iol_gateway | socket owner único; server watchdog 1s, scope refresh 15s; trade stream pool 1s, sesiones y subscriptions nativas | Conservar capacidad/freshness/EXIT y session owner; fuera de mercado phase guard. Optimizar sólo refresh sin cambio de catálogo/posiciones mediante igualdad verificada, no por timer ciego. | PID15 alive RUNNING; authenticated gateway; IOL wire/budget receipt separado. |
| scanner | 60s baseline configurable min15, IOL dynamic capacity; cerrado/hearbeats comando default 5s; closed contract checks 3600s; reconcil full catalog legacy fuera OPEN | Mantener señal/entrada LIVE. Full contract checks ya CLOSED. Scanner y supervisor ambos settle_cauciones: no due suele ser read transaction sin BEGIN IMMEDIATE; validación doble de fees/ledger intencional y settle idempotente bajo writer lock. Posible costo repetido, no eliminar guard sin medición y autoridad independiente. | PID52; WAITING_MARKET age5.828s |
| paper_operational_selector | 30s start-to-start OPEN/PREOPEN, provisional freeze única CLOSED y sellado de ledger; fuente exacta PAPER | No mover, es insumo directo readiness/selección para scanner. Mantener captura de corte causal; medir cálculo en OPEN, no extrapolar. | PID87; VERIFIED_NOT_DUE en CLOSED; histórico del tick CLOSED wall27.127s/CPU10.280s, real OPEN NO_VERIFICADO. |
| exit_reader | 5s critical_book_seconds IOL, WAITING_MARKET 5s fuera; round verify exact portfolio/scope/generation | No posponer ni ampliar latencia. Cuando no posiciones, prueba IDLE_NO_OPEN_POSITIONS, conserva gates. | PID54; WAITING_MARKET age8.868s |
| intraday_scalping | IOL full selection deadline min(interval default180,60)s, espera confirmación REST/WS en ventana, CLOSED heartbeat20s; batch cap40 configurable | LIVE sólo; no mover señales. Distinción frecuencia seleccionada vs default, medir capacidad real. | PID57; WAITING_MARKET age18.439s |
| candles | Causal materialización muestras, loop 2s adaptativo; closed idle poll15s con heartbeat, sólo si verified empty resume native EOD refs bounded | Conservar en rueda: ventanas/volume/prices, retroactividad no reemplaza captura. Tarea archive hecha fuera. | PID56; RUNNING heartbeat19.87s |
| caucion_cash_sweep + FCI child task | default30s (min15); caucion window 30..5 min antes cierre PAPER17:00 (16:30–16:55); FCI tick5min fuera ventana sweep | Cauciones no mover fuera de cutoff; FCI puede suscribir antes de cutoff y settle después, no diferir todo. Separar filtros de fase propia FCI y transición settlement sólo con evidencia de guard y cadencia, no por horario global. | PID58; WAITING_WINDOW heartbeat18.671s, FCI activo separado causal |
| notifications | Outbox tick1s | Mantener notificaciones críticas y SLA de entrega, incluso cerrado. No procesar recap pesado en mismo loop. | PID55; RUNNING heartbeat6.357s |
| performance | BoundedCapture report_only, local evidence separate store, poll5s; report300s or state change; capture activated; nice10 | Captura factual in situ no retroconstruible: no posponer. Report summary/compaction candidates diferir sólo si durable cursor and coverage no loss, mantener bounded/storage reserve. | PID53; CAPTURED active242MB, retained1.585GB, 0 rows this sample CLOSED |
| A3 futures feed thread | Dentro controller; reconnect5s, socket recv1s; outside future window waits5s | No mover feed/EXIT; phase guard y book causality propios de futuros. | Thread no PID independiente; código y observer controller vinculados; direct socket throughput OPEN NO_VERIFICADO. |
| dynamic-shadow isolated role | POLL30s, OPEN/PREOPEN captura committed PAPER planned cut; OPEN legacy continuation cada30s, capture poll1s; CLOSED deferred drain + full model and idle | Modelos/contrafácticos completos ya diferidos. No eliminar captura de datos viva; mantener legacy continuation causal hasta certificar equivalente. RCA idle probe shallow timeout, deep fallback patch por otro agente. | Role/container físico; FAIL_CLOSED al startup, posterior observado stage CLOSED, no prueba OPEN. |

## RCA y acciones recomendadas

1. **Postclose timeout**. El servicio base exige 120s; run_job hace tres Docker exec con timeout por comando 600s y validation 60s; decision evidence ejecuta counterfactual (20s budget), monthly, PAPER retrospective (5s query), scalping (45s y retry20s) y report. Observación histórica 122s exit15. El desajuste de contrato está probado, no hay timing por etapa para atribuir causa a un particular worker. ExecCondition ya usa calendario y ventana exacta floor+8..+15 (18:23–18:30 bajo COM19031). Propuesta: alinear hard bound outer con esta misma ventana, common deadline min(real window end, max servicio), reserve de salida, presupuesto acumulado de todas las etapas, timeout real dentro del container y JSON de etapa/failure; preservar source join exact, atomic receipts y recovery. Shared deploy lock debe permanecer durante trabajo, no correr OPEN. Setup raíz preserva TimeoutStartSec existente; modificar src sin instalar unit no es solución runtime, usar mecanismo canónico de actualización y readback. Este inventario NO implementa ni valida fix. Requerir tests no-run fuera de fase / feriado, presupuesto reducido por demora, truncamiento/partial publish, child cancellation, éxito sin relajar guards, código y unit efectivo coincidentes.
2. **Candle inmarket**. Last exit1 antes #313. Causa payload no se incluyó; no atribuir a actual release. Distinto audit de candle_integrity; valorar duplicaciones parciales de query y repartir por prioridad sin eliminar prueba de causalidad en OPEN. No modificar sin receipt.
3. **Legacy scheduler catalog**. de_scheduler_catalog_hf6 oculta CAUCION_, SCALP y CONTRACT_EVIDENCE_ por scope viejo ACCIONES/CEDEAR. Actual caución/scalping vinculados RUNNING; contratos host residual disabled, no todos activos. Legacy bg_paper_dashboard consume internal_rows (3220); canonical /sistema/scheduler usa systemd artifact y /sistema/workers otro owner. Corregir sólo semántica legacy con fuentes actuales y guards; no reactivar timers. Verificar tests antiguos literal-prefix obsoleto. Descripciones legacy introspection :15/:20 vs real :35/:42 y scheduler export cada minuto vs 5min también corregir. Otro agente integra patch.
4. **CPU CLOSED**. No steady OPEN performance: infra windows postdeploy 44.94→85.17% host, SHADOW .0269→.8115 core, CPU PSI4.39→22.70%, no OOM, no controlled baseline. SHADOW shallow proof deadline .75s y deep exact disponible ≈1.727s; parche otro agente. DAILY_RISK/EQUITY_MARK cadencia normal y lock acquisition casi0; costo interno buscar query plans, no retrasar salidas. Performance cap live manual en rueda por decisión del operador.
5. **Fuente live vs cálculo diferible**. Fuente WebSocket/REST puntual, términos IOL/FCI pendientes, evidencia causales de trades/NAV y alertas no pueden reconstruirse después de hora. Mantener captura mínima y mover únicamente análisis pesado que consume snapshots persistidos; garantizar corte inmutable, avance durable, indicador backlog/lag y fallback PREOPEN fail-closed. No habilitar automatización nueva ni escalar Droplet.
6. **No duplicación**. 18 timers inactivos no son nueva carga. Introspection y publication sólo OPEN por propósito de alerta; collector cadence/TTL independientes. Dos llamadas settlement tienen precheck lectura + transacción idempotente y guard; no demostrar cuello de botella ni retirar. Monitorización real y costos por worker requieren ventana OPEN manual, por lo que no certificar mejora ahora.

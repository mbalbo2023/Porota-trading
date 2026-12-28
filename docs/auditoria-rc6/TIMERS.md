# Scheduler instalado por Porota RC6

> **EVIDENCIA HISTÓRICA; no vigente.** Los estados, instrucciones y prioridades que siguen corresponden a la fecha de este corte. No reabrir trabajos ni reactivar rutas retiradas por esta evidencia. Consultar el [índice de autoridad actual](../ACTIVE_DOCUMENTATION.md), [continuidad #1093](https://github.com/mbalbo2023/Porota-trading/issues/1093) y [original exacto](https://github.com/mbalbo2023/Porota-trading/blob/5116bd6a51f06c34d5d238bc8ab5fae019e026ee/docs/auditoria-rc6/TIMERS.md).

El [inventario de runtime del 24/11 a las 17:04:05 ART](https://github.com/mbalbo2023/Porota-trading/issues/1259#issuecomment-7143249175) detalla los 32 timers del release posterior, incluida la falla `200/CHDIR` del servicio de salud IOL y los dos resultados sin acreditar. El [RCA de la rueda](RCA_RUEDA_2026-11-24.md#motores-timers-sqlite-fuentes-y-performance) cruza el exportador, las condiciones de systemd y la cadencia de GitHub. Los estados y horarios de la tabla siguiente corresponden al corte histórico del 22/11.

Captura 2026-11-22T19:57:50.799506-03:00 (ART) · 2026-11-22T22:57:50.799506+00:00 (UTC) · release `223725e2860b295533d480d6ad24aee46f098b8e`.

32 unidades · 16 activas · 11 deshabilitadas · 5 enmascaradas.

| Timer | Estado | Trabajo y destino | Programación visible | Última ejecución ART | Resultado |
| --- | --- | --- | --- | --- | --- |
| `porota-1016-github-verify.timer` | inactive / disabled | Verificación puntual histórica de GitHub. La finalidad está en el nombre y la fecha; cuerpo del script fuera del árbol auditado. Servicio `porota-1016-github-verify.service`. | OnCalendar=2026-09-14 10:16:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-a3-history-daily-rc6.timer` | inactive / masked | Importación incremental A3/CEM en el perfil DAILY_INCREMENTAL del servicio plantilla. Servicio `porota-a3-history-daily-rc6.service`. | — | — | sin ejecución acreditada |
| `porota-a3-history-reconcile-rc6.timer` | inactive / masked | Conciliación A3/CEM en el perfil RECONCILE del servicio plantilla. Servicio `porota-a3-history-reconcile-rc6.service`. | — | — | sin ejecución acreditada |
| `porota-a3-history-weekend-rc6.timer` | inactive / masked | Historia A3/CEM acotada de fin de semana en el perfil WEEKEND_DEEP. Servicio `porota-a3-history-weekend-rc6.service`. | — | — | sin ejecución acreditada |
| `porota-byma-morning-watch-rc6.timer` | active / enabled | Consulta fuentes públicas BYMA y prepara señal de subastas/autoridad para preopen. Servicio `porota-byma-morning-watch-rc6.service`. | OnCalendar=Mon..Fri *-*-* 08:30:00 America/Argentina/Buenos_Aires | 20/11 08:30:05 | success (0) |
| `porota-candle-integrity-rc6.timer` | active / enabled | Audita cobertura, frescura e integridad de velas en modo de observación. Servicio `porota-candle-integrity-rc6.service`. | OnCalendar=Mon..Fri *-*-* 10:35:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 11..16:05,35:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 17:05:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 23:45:00 America/Argentina/Buenos_Aires | 20/11 23:45:01 | success (0) |
| `porota-contract-evidence-hf6.timer` | inactive / disabled | Publicador HF6 de evidencia de catálogo, mantenido como legado. Servicio `porota-contract-evidence-hf6.service`. | OnCalendar=*-*-* 20:10:00 UTC | — | sin ejecución acreditada |
| `porota-contract-evidence-rc6.timer` | inactive / disabled | Lote legado matinal de evidencia contractual RC6 y selección de rueda. Servicio `porota-contract-evidence-rc6.service`. | OnCalendar=Mon..Fri *-*-* 09:15,20,25,30,35,40,45,50,55:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-contract-evidence-weekend-backfill-rc6.timer` | inactive / disabled | Backfill contractual legado en una ventana puntual. Servicio no acreditado en esta captura. Servicio `porota-contract-evidence-weekend-backfill-rc6.service`. | OnCalendar=2026-09-12 04:15:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-fast-functional-health-rc6.timer` | active / enabled | Verifica Observer, guard PAPER, DB de solo lectura y señales de salud. Servicio `porota-fast-functional-health-rc6.service`. | OnBootSec=3min · OnUnitActiveSec=5min | 22/11 19:54:15 | success (0) |
| `porota-full-db-integrity-rc6.timer` | active / enabled | Ejecuta el control integral programado de SQLite; su periodicidad evita convertirlo en healthcheck ligero. Servicio `porota-full-db-integrity-rc6.service`. | OnCalendar=Mon..Fri *-*-* 23:20:00 America/Argentina/Buenos_Aires | 20/11 23:21:00 | success (0) |
| `porota-history-postclose-rc6.timer` | inactive / masked | Reparación histórica posterior al cierre del proveedor; flujo distinto del EOD local. Servicio `porota-history-postclose-rc6.service`. | — | — | sin ejecución acreditada |
| `porota-host-general-backup-rc6.timer` | inactive / masked | Perfil de copia general del host sujeto a política operativa. Servicio `porota-host-general-backup-rc6.service`. | — | — | sin ejecución acreditada |
| `porota-introspeccion-hf4.timer` | inactive / disabled | Introspección histórica HF4 del estado operacional. Servicio `porota-introspeccion-hf4.service`. | OnCalendar=*-*-* *:15:00 | — | sin ejecución acreditada |
| `porota-introspection-publish-rc6.timer` | active / enabled | Publica por GitHub el reporte de introspección sanitizado. Servicio `porota-introspection-publish-rc6.service`. | OnCalendar=*-*-* *:42:00 | 22/11 19:42:15 | success (0) |
| `porota-introspection-rc6.timer` | active / enabled | Genera introspección de runtime y encola alertas clasificadas. Servicio `porota-introspection-rc6.service`. | OnCalendar=*-*-* *:35:00 | 22/11 19:35:04 | success (0) |
| `porota-iol-oauth-health-rc6.timer` | active / enabled | Comprueba la sesión OAuth de IOL y registra salud, renovación o reautenticación requerida. Servicio `porota-iol-oauth-health-rc6.service`. | OnBootSec=2min · OnUnitActiveSec=10min · OnCalendar=Mon..Fri *-*-* 09:30:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 10:20:00 America/Argentina/Buenos_Aires | 22/11 19:48:23 | exit-code (2) |
| `porota-iol-shadow-collector-rc6.timer` | active / enabled | Recoge referencias IOL complementarias, únicamente para observación SHADOW. Servicio `porota-iol-shadow-collector-rc6.service`. | OnCalendar=Mon..Fri *-*-* 10:30..59:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 11..16:*:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 17:*:00 America/Argentina/Buenos_Aires | 20/11 17:59:04 | success (0) |
| `porota-live-decision-cockpit-rc6.timer` | inactive / disabled | Recolector legado del cockpit de decisiones y observación. Servicio `porota-live-decision-cockpit-rc6.service`. | OnCalendar=Mon..Fri *-*-* 10:30..59:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-local-eod-history-rc6.timer` | active / enabled | Drena el delta de la base operativa hacia EOD local mediante candado e importación idempotente. Servicio `porota-local-eod-history-rc6.service`. | OnCalendar=Mon..Fri *-*-* 17:15/5:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 18..22:00/5:00 America/Argentina/Buenos_Aires | 20/11 22:55:16 | success (0) |
| `porota-log-export-hf6.timer` | inactive / disabled | Exportación de logs de soporte HF6. Conservación histórica. Servicio `porota-log-export-hf6.service`. | OnBootUSec=2min | — | sin ejecución acreditada |
| `porota-market-watch-silence-rc6.timer` | active / enabled | Verifica silencios y frescura de ingesta en ventana de mercado. Servicio `porota-market-watch-silence-rc6.service`. | OnCalendar=Mon..Fri *-*-* 11..16:03,13,23,33,43,53:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 17:03,13:00 America/Argentina/Buenos_Aires | 20/11 17:13:04 | success (0) |
| `porota-ppi-argentina-nightly-rc6.timer` | inactive / disabled | Ingesta nocturna PPI Argentina de la etapa anterior; legado deshabilitado. Servicio `porota-ppi-argentina-nightly-rc6.service`. | OnCalendar=*-*-* 02:30:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-preopen-rc6.timer` | active / enabled | Evalúa T-45 y T-10 y publica el gate de apertura PAPER ligado al release. Servicio `porota-preopen-rc6.service`. | OnCalendar=Mon..Fri *-*-* 09:45:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 10:20:00 America/Argentina/Buenos_Aires | 20/11 10:20:15 | exit-code (2) |
| `porota-preopen.timer` | inactive / disabled | Preopen legado separado de RC6 productivo. Servicio no acreditado. Servicio `porota-preopen.service`. | OnCalendar=Mon..Fri *-*-* 10:40:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |
| `porota-rc6-candle-inmarket-verify.timer` | active / enabled | Verifica progresión intrarrueda de velas con la evidencia del Observer. Servicio `porota-rc6-candle-inmarket-verify.service`. | OnCalendar=Mon..Fri *-*-* 10:40,50:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 11..16:00/10:00 America/Argentina/Buenos_Aires | 20/11 16:50:00 | success (0) |
| `porota-runtime-evidence-rc6.timer` | active / enabled | Publica identidad, estados y observación por instrumento con metadatos sanitizados. Servicio `porota-runtime-evidence-rc6.service`. | OnCalendar=*-*-* *:50:00 | 22/11 19:50:24 | success (0) |
| `porota-scheduler-export-hf6.timer` | inactive / disabled | Exportador histórico del Scheduler HF6, reemplazado por RC6. Servicio `porota-scheduler-export-hf6.service`. | OnBootUSec=2min | — | sin ejecución acreditada |
| `porota-scheduler-export-rc6.timer` | active / enabled | Lee systemd con su candado, publica JSON atómico y alimenta el dashboard. Servicio `porota-scheduler-export-rc6.service`. | OnBootSec=2min · OnUnitActiveSec=5min | 22/11 19:54:15 | success (0) |
| `porota-snapshot-postclose-rc6.timer` | active / enabled | Captura postcierre, Action 4, evidencia de decisiones y publicación de la campaña M0–M11. Servicio `porota-snapshot-postclose-rc6.service`. | OnCalendar=Mon..Fri *-*-* 17:08:00 America/Argentina/Buenos_Aires · OnCalendar=Mon..Fri *-*-* 18:08:00 America/Argentina/Buenos_Aires | 20/11 18:08:05 | success (0) |
| `porota-snapshot-preopen-rc6.timer` | active / enabled | Captura el corte previo a la rueda para auditoría del panel. Servicio `porota-snapshot-preopen-rc6.service`. | OnCalendar=Mon..Fri *-*-* 10:10:00 America/Argentina/Buenos_Aires | 20/11 10:10:24 | success (0) |
| `porota-weekend-ingestion-audit-rc6.timer` | inactive / disabled | Auditoría histórica puntual del fin de semana; ejecución en fecha fija. Servicio `porota-weekend-ingestion-audit-rc6.service`. | OnCalendar=2026-09-12 08:00:00 America/Argentina/Buenos_Aires | — | sin ejecución acreditada |

## Solapamientos

Se pudieron comparar 5 últimos intervalos del día. Estado del journal `UNAVAILABLE`.
- porota-fast-functional-health-rc6.timer y porota-scheduler-export-rc6.timer se cruzaron 2 segundos desde 2026-11-22T19:54:15-03:00.

**Calendario nominal 2026-11-22.** 72 disparos calendarizados y 0 pares con coincidencia exacta.


**Calendario nominal 2026-11-24.** 691 disparos calendarizados y 13 pares con coincidencia exacta.

- `porota-candle-integrity-rc6.timer` y `porota-introspection-rc6.timer` · 7 ocasiones · primera a las 10:35:00 ART.
- `porota-candle-integrity-rc6.timer` y `porota-iol-shadow-collector-rc6.timer` · 14 ocasiones · primera a las 10:35:00 ART.
- `porota-introspection-publish-rc6.timer` y `porota-iol-shadow-collector-rc6.timer` · 8 ocasiones · primera a las 10:42:00 ART.
- `porota-introspection-rc6.timer` y `porota-iol-shadow-collector-rc6.timer` · 8 ocasiones · primera a las 10:35:00 ART.
- `porota-introspection-rc6.timer` y `porota-local-eod-history-rc6.timer` · 6 ocasiones · primera a las 17:35:00 ART.
- `porota-iol-oauth-health-rc6.timer` y `porota-preopen-rc6.timer` · 1 ocasiones · primera a las 10:20:00 ART.
- `porota-iol-shadow-collector-rc6.timer` y `porota-local-eod-history-rc6.timer` · 9 ocasiones · primera a las 17:15:00 ART.
- `porota-iol-shadow-collector-rc6.timer` y `porota-market-watch-silence-rc6.timer` · 38 ocasiones · primera a las 11:03:00 ART.
- `porota-iol-shadow-collector-rc6.timer` y `porota-rc6-candle-inmarket-verify.timer` · 38 ocasiones · primera a las 10:40:00 ART.
- `porota-iol-shadow-collector-rc6.timer` y `porota-runtime-evidence-rc6.timer` · 8 ocasiones · primera a las 10:50:00 ART.
- `porota-iol-shadow-collector-rc6.timer` y `porota-snapshot-postclose-rc6.timer` · 1 ocasiones · primera a las 17:08:00 ART.
- `porota-local-eod-history-rc6.timer` y `porota-runtime-evidence-rc6.timer` · 6 ocasiones · primera a las 17:50:00 ART.
- `porota-rc6-candle-inmarket-verify.timer` y `porota-runtime-evidence-rc6.timer` · 7 ocasiones · primera a las 10:50:00 ART.


---

# RC6 stage7 — auditoría estática de timers, owners y workers
Fuente inmutable: db1e3b56964bbf447d1b8bc7b59af8e4be69a804/tree 18ae4b7f72847329b69b65a64500c9d43c6d354d. READ_ONLY/OFFHOST. Estado físico de todos los rows: **NO_VERIFICADO**. SOURCE_BRIDGE_HOLD. No órdenes de activar/suspender/remover unidades.
## Inventario y autoridad
69 archivos Git-tracked bajo systemd/, ops/systemd/, deploy/systemd/. host-control-plane-reconciliation-v2.json cubre exactamente 44 RC6: 17 ACTIVE_SERVICE,16 ACTIVE_TIMER,5 QUARANTINED_TIMER,2 QUARANTINED_SERVICE,2 RETIRED_SERVICE,2 RETIRED_TIMER. ACTIVE significa intención source, no systemctl. TIMERS.md: captura 22/11/2026 19:57:50 ART,32 timers,16 activos (los 16 vigentes),11 deshabilitados,5 masked; no extrapolar.
25 archivos históricos: deploy/systemd/ (contract-evidence-dashboard-hf6.service + pares contract-evidence-hf6, contract-evidence-rc5, introspeccion-hf5, introspection-publish, log-export-hf6, scheduler-export-hf6); systemd/ (pares a3-cem-history-rc4, contract-evidence-rc4, functional-deep-audit-rc4, functional-health-rc4, history-postclose-rc4, host-general-backup-rc4). Sin ruta de instalación canónica encontrada; inventory usa glob porota*rc6* (scripts/porota_rootless_setup.py:162), ausencia física NO_VERIFICADO. Tres HF6 históricamente disabled; ocho nombres host-only históricamente disabled no están en Git. No consultar PPI Watch.
11 adapted services: 8 Docker jobs + preopen/publish/inmarket. 5 preserved: runtime evidence, scheduler export, BYMA morning, IOL collector/health (override IOL_REST específico). A3 template #17 retenido sólo reparación. SchedulerPlan bootstrap adapta ExecStart, dependencias Docker y preserva calendarios/drop-ins/states revisados; no instala indiscriminadamente todas. scripts/porota_rootless_setup.py:396–540; scripts/porota_rootless_jobs.py; scripts/rc6_iol_rest_units.py.
## Timers ACTIVE propuestos (ART)
| Owner / unidad prefijo porota-...-rc6 salvo candle-inmarket | Ventana nominal | Trabajo/autoridad y costo |
|---|---|---|
| byma-morning-watch | L-V 08:30 guard 08:30–09 | Referencia pública previa, dependencia preopen; fecha desconocida no crea rueda. |
| preopen | L-V 09:45/10:20 | Gate PAPER, salud/admisión/revalidación acotadas. Necesario apertura. |
| snapshot-preopen | L-V 10:10 | Dashboard, freshness15s/validation45s child, no habilita rueda. |
| iol-shadow-collector | L-V min 10:30–17:59 | IOL REST read-only TTL público60s/evidencia5min,210s, T+1/FCI independientes; no cortar por spot. |
| iol-oauth-health (nombre legado) | Boot2min/cada10min,09:30/10:20 | IOL_REST guardian/referencia pública y FCI independiente, no OAuth esperado. |
| candle-integrity | L-V10:35;11–16 :05/:35;17:05;23:45 | Auditoría read-only, business_day, distinta del worker. |
| porota-rc6-candle-inmarket-verify | L-V10:40/:50;11–16 cada10min | OPEN 10:30–17, verificación local, no materializador. |
| market-watch-silence | L-V11–16 :03/13/23/33/43/53;17:03/13 | GitHub schedule/Telegram transición; **productor retirado**, no PPI Watch. |
| introspection | hora :35 | OPEN-only guard privado; en cierre recibo skipped. |
| introspection-publish | hora :42 | OPEN-only, publisher distinto. |
| scheduler-export | Boot2min/cada5min | Telemetría units/dashboard liviana. |
| runtime-evidence | hora :50 | Publisher no privilegiado sanitario, fuente pinneada. |
| fast-functional-health | Boot3min/cada5min | Liviano guard PAPER+schema/heartbeats, sin quick_check. |
| local-eod-history | L-V17:15–22:55 cada5min | Delta COLD local, runtime CLOSED/no OPEN unsafe,45s child+60s unit,nice15/lote acotado. |
| full-db-integrity | L-V23:20 random120s,guard23:20–23:45 | SQLite quick_check pesado read-only, unit15min. |
| snapshot-postclose | L-V17:23/18:23, una fecha determinada | close+8..+15 (18:23–18:30), snapshot/review/decision/validation/CF,7min acumulado+reserva. Fecha futura desconocida no crea rueda. |
| A3 daily/reconcile/weekend; history-postclose; host-general-backup | 18:30/23:30/03:00 finde;18:45;04:15 | Cinco QUARANTINED_TIMER: NO activar. A3 template reparación revisada; proveedor/backup suspendidos, EOD local distinto. |
| GDELT; functional-health viejo | históricos | RETIRED, install=false/remove=true, no health pesado frecuente. |
## Runtime Compose y workers
- compose.rootless observer1024/dashboard512/shadow256 CPU shares; mismo release image; legacy bot/init_permissions no autoridad producción (scripts/rc6_compose_contract_guard.py). Shadow red none, no creds, restart unless-stopped; no inferir liberación física PID.
- Observer bv_paper_runtime.py: lock, reloj5s, quiet supervision15s,mark60s/watchdog300s. IOL gateway, scanner, PAPER selector, performance, EXIT reader, notifications, candles, scalping,caucion+FCI. Dynamic Shadow sólo sin servicio aislado. Gateway/EXIT/FCI/familias deben conservar obligaciones fuera spot.
- PAPER selector PREOPEN/OPEN30s, cierre/next-session exacto; sellado 30/12 no autoriza futuro. EXIT reader OPEN vivo,preopen5s,cerrado60s sin proveedor/read; A3/FCI separados. Notifications outbox1s empty-fast-path, seguridad 24h. Candles cerrado polling15s/heartbeat60s, archivo acotado.
- Costo idle candidato: scalping cerrado20s escribe HOT worker_state; caucion WAITING30s init schema/write, FCI5min independiente. Throttle transición+bounded liveness sólo luego de lectores/obligaciones probados. Performance capture5s cursor/HOT, enabled por policy/postflight, no-data evita write, reporte300s; evaluar backoff sin perder captura/frescura. No CPU/RAM medidos.
## Brechas concretas
1. P0 productor/consumidor: retired-workflows.json:2490 SOURCE_RETIRED_ONLY_PROPOSED rc6-market-watch-readonly; ausente de siete workflows actuales. host-control-plane-reconciliation-v2.json:112–126 silence activo. rc6_market_watch_silence.py:21–26,110–151 consulta URL y permite aviso UNKNOWN. Replacement/receipt explícito o HOLD tipado sin fetch/send; no reactivar workflow viejo, distinguir Market Watch vs PPI Watch.
2. P0 custody: candle-integrity/full-db/snapshot-postclose/candle-inmarket ExecCondition usa /opt/porota-trading/scripts/rc6_source_cycle_dispatch.py. SchedulerPlan.fragment sólo adapta ExecStart; porota_rootless_host.py:66 PRESERVED_RELEASE_SOURCES cuatro fuentes scheduler snapshot/export + runtime evidence/publisher, no dispatcher/calendario. Potencial guard stale vs source privado. BYMA morning preservado igual. Condición exacta privada y release-bound, sin broadening; redundancia postclose preservada.
3. P1 timeout: scripts/porota_rootless_jobs.py:428,1239 CLI default600s(full DB900), unit candle180/fast30/market30/snapshot pre120/introspection180; inmarket sin TimeoutStartSec explícito. Terminar CLI no garantiza exec hijo muerto; EOD y postclose ya tienen child/cumulative guard. scheduler_lock SH fence deploy, no serializa timers; source_cycle exclusivo sólo collection. No global lock que degrade EXIT/PAPER. Budget child+reserva y prueba cancelación/late launch; Nice/IO host no asegura contenedor.
4. P1 full-db defer_when_market_open compara MARKET_OPEN, observer también OPEN; guard stale aumenta riesgo llamada directa. Snapshot preopen late-phase a investigar.
5. P2 ausencia física legacy exacta y CPU/RAM/cgroups/worker/PID/IO posterior #323, sin borrar por nombre ni consultar PPI Watch. Solapamientos nominales (collector min con candle/inmarket;preopen/guardian10:20) no equivalen a CPU medido.

### Fix-forward de contrato de productor (27/12, fuente, sin activar unidades)
El consumidor `rc6_market_watch_silence` ahora consulta la política inmutable local de retiro antes de cualquier consulta de GitHub/entrega y evalúa explícitamente `PRODUCER_RETIRED_NO_ADMITTED_SUCCESSOR` o `PRODUCER_AUTHORITY_UNVERIFIED`. El estado degradado sale 2 dentro de ventana, no reescribe estado de transición ni emite Telegram por productor ausente. No es un sustituto de un watchdog activo ni una afirmación de salud. No existe toggle de env que lo admita; una restauración de archivo o desaparición de fila tampoco acredita sucesor. Conserva contrato fuera de ventana y otras notificaciones; el timer todavía tiene cadencia de fuente y falta diseño atómico de unidad/reemplazo/postflight. 38 focal PASS aislados; integración exacta 142 PASS, JUnit `6c885100a41866ed2d0ea79f778b4fe5cb6e654e0140515ed5ed2449afa10b39`, sin red de proveedor. No host ni órden de suspensión/reanudación.

### Guard de fase dentro del dispatcher privado (27/12, fuente)
Las unidades candle-integrity, full-db-integrity e inmarket reciben segunda admisión en `scripts/porota_rootless_jobs.py::run_job` antes de cualquier child, bajo el fence de deploy con calendario del release vigente: business_day/db_postclose/open. Emite NOT_DUE para cierre conocido, BLOQUEADO/exit2 para calendario o fase no acreditados, sin lanzar Docker/DB work e identidad source/image en receipt. 85 PASS+74 subtests aislados, 194 PASS+26 integrados, JUnit `1dd882b0338592f3afd46a62b974bd5873edab1d87fb89d3b0d885901e10`. El guard evita falso positivo de condición vieja o llamada directa; no corrige falso negativo de la unidad host ni BYMA preservada, requiere migración coordinada de fragmentos/condiciones y mismo receipt. No modificación systemd/Compose; P1 deadlines de child y terminación efectiva pendientes. No alterar EXIT/PAPER, mutex ni CF.

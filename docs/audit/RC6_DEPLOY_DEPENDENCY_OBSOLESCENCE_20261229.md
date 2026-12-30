# #323 — Auditoría de obsolescencia de dependencias de despliegue (2026-12-29)

## Alcance y evidencia

Auditoría READ_ONLY del código del candidato local construido sobre HEAD
`484eb1dcd1b4e36051e4c24c2c09ad6ab74d5d8e`. Las coordenadas de línea
corresponden a la revisión local examinada (pueden desplazarse al integrar).
El delta v3 se encuentra DESARROLLADO localmente, no equivale a CI, artefacto,
promoción ni runtime del candidato validados. No se ejecutó operación de host
en esta auditoría ni se amplió autoridad.

- Promote fallido run **52596782086**, artefacto 18177421085: bloqueo
  `RETIRED_HISTORY_INVENTORY_UNVERIFIED` antes de claim; observación run
  **52614869777**, artefacto 18184077117, tipificó
  `RETIRED_HISTORY_ACCESS_DENIED`.
- Diagnóstico one-shot workflow 473620639, run **52636295595**, attempt 1,
  artefacto 18191814536 (ZIP SHA-256
  `82fbb9ad5e4b3f682aea87f4a96920e94d5fa7dfec8fbaf4080f9a1f9a14a20d`,
  recibo `f61b659500685a95746022b76e9a643236af56efa001e658ae13f22a82cb9317`):
  `cold2 / COLD2_ROOT / OPEN_DIRECTORY / EACCES`, profundidad 0,
  UID:GID 0:0, modo 0700 sin coincidencia de propietario/grupo. Se verificaron
  ausencia de claim, predecesor y PAUSE persistente en esa observación, no
  PAUSE efectiva, contenido físico COLD2, DB/roles vivos o PAPER/0 actual.
  Workflow deshabilitado remotamente 23:42:20Z; retirada de fuente/entrypoints
  es parte del candidato, no una nueva ejecución ni autorización.
- Antecedentes archivados runs 39373845951 (A724) y 42273650586 (A730):
  situación histórica de paquetes fallidos/quarantined, no estado presente
  ni comprobante de borrado. No reactivar diagnósticos históricos.
  Véase `RC6_RETIRED_HISTORY_ACCESS_INSPECTION_20261229.md` para cadena de
  artefactos y RCA.

## Dependencia retirada: antes / después

Antes: el inventario común recorría también los paquetes COLD2 bajo deploy;
la denegación sobre un archivo de recuperación fallida impedía pasar
preflight aunque no fuese una dependencia funcional de PAPER. No debía
solucionarse con chmod, lectura privilegiada indiscriminada ni afirmando
custodia de bytes no observados.

Después (candidato local): `scripts/rc6_retired_runtime_custody.py:15–19,
83–124` limita el inventario v3 a históricos Shadow/performance restantes
con presupuesto de 2 GiB, 8192 entradas, 90 segundos; COLD2 no se enumera
ni se atestigua. `scripts/porota_rootless_host.py:2114–2218` retiene
preflight, comprobación de pendientes independientes, fence de roles,
custodia de imágenes y comparación final de bytes no-COLD2. El recibo
v3 exige `DECOMMISSIONED_OUT_OF_SCOPE`,
`RETIRED_NON_COLD2_HISTORY_PRESERVED` y evidencia no-COLD2, no una
declaración genérica de custodia completa. El parser
`scripts/porota_actions_host.py:348–362` distingue recibos históricos de
admisión actual. No hay pasos COLD2 en workflows activos del candidato.
El predecesor #322 (artefacto 17910712129) tiene tres roles históricos y
no porta inventario v1: no corresponde inventar una migración de recibo;
la lectura de su topología sigue siendo necesaria para retiro y fence.

## Siete controles de seguridad que permanecen

| Control indispensable | Evidencia de fuente / decisión |
|---|---|
| 1. CI de producto/infra/control, sin autoridad de host | `.github/workflows/ci.yml:25–84,85–300,301–377,578–585`. Mantener suites y quórum. Observaciones HOLD-only CP311/Resolute (378–577) no autorizan promoción; revisar separadamente, no quitar indiscriminadamente. |
| 2. Build once y artefacto exacto e inmutable | `.github/workflows/porota-predeploy-v2.yml:190–405,484–529`. Enlace árbol/imagen, replay de decisiones, semántica ABI/paridad nativa, pruebas HTTP y prueba sintética browser (405–427). El overlay SDK histórico de QA (211–229) no reactiva proveedor PPI; el rendimiento diagnóstico (313–327) no implica quitar paridad financiera. |
| 3. Admisión exacta y exclusión de deploys concurrentes | `.github/workflows/porota-deploy-v2-promote-production.yml:32–106`; mutex `rc6-unified-paper-deploy`, sin cancelación; actor/repo/ref protegido, exactos SHA/CI/Predeploy/ID/digest. `acquire` aparece dos veces (67 y 101) deliberadamente en runners distintos: primero job admit sin secretos de producción y luego job promote protegido revalida/obtiene sus propios bytes antes de SSH. Es una frontera, no un rebuild ni redundancia a retirar a ciegas. |
| 4. Identidad de host, lock EX, claim, persistencia PAUSE | `scripts/porota_rootless_host.py:2528–2614`; lectura de predecesor real, inventario y DB antes claim, reserva única por árbol. `scripts/porota_apply_host_control_plane_v2.py:294–305`: referencia COLD2 es comentario histórico, no motivo para retirar la suspensión de timers. |
| 5. PAPER-only, órdenes reales 0, DB/EXIT e identidad | `scripts/porota_rootless_host.py:2637–2654,2680–2689,2723–2779,2780–2795`; continuidad de fondos/ledger, corte IOL condicionado, identidad DB y eventual índice bajo fence; retiros de roles legacy funcionalmente necesarios para el predecesor existente. |
| 6. Custodia no-COLD2 y límites de capacidad/cleanup | `scripts/porota_rootless_host.py:2114–2218,2390–2404,2655–2663,2691–2699,2816–2825`; mantener reserva física, digest de historia restante y eliminación Docker exacta de recursos propios detenidos. No sustituir por purge genérico. |
| 7. Postflight físico y auditoría integral del dashboard | `scripts/porota_rootless_host.py:2796–2825`; `.github/workflows/porota-deploy-v2-promote-production.yml:125–225`: comportamiento físico, recibo tipificado, comprobación IOL y Playwright dashboard, auditoría y preservación de evidencia incluso ante fallo. Éxito de workflow no equivale por sí solo a runtime válido. |

## Custodia histórica vs. empaquetado

Las siguientes fuentes retiradas todavía están en el árbol, sin consumidores
operativos identificados en la búsqueda de referencias:

- `scripts/rc6_a665_cold_queue_readonly.py`
- `scripts/rc6_a724_postfailed_physical_ro.py`
- `scripts/rc6_a726_postfailure_deep_ro.py`
- `scripts/rc6_a730_cold_recovery_readonly.py`

Los consumidores encontrados son pruebas, selectores y políticas de retiro
(`tests/test_rc6_retired_incident_host_entrypoints.py:22–26`,
`.github/control-ci-scopes.json`, `ops/policy/rc6-dual-suite-plan-v1.json`).
El `Dockerfile:120` contiene COPY amplio; `.dockerignore:73` excluye
fixtures de archivo pero no estas cuatro rutas. Backlog de higiene:
validar exclusiones exactas con el guard de artefacto (patrón de PPI retirado
en `scripts/porota_validate_deploy_artifact.py:26–34,813,903`), preservar
fuente y tests históricos offhost. No afirmar que un artefacto aún no
construido los contiene, ni convertir esta higiene en un gate de borrado
físico. `scripts/rc6_retired_history_preclaim.py:75` deniega contexto;
archivos/fixtures del diagnóstico anterior sólo conservan fuente verificable.
`scripts/rc6_deploy_quiescence.py` conserva referencias históricas, pero
tiene dependientes de scheduler/mutex activos
(`rc6_deploy_scheduler_suspend.py:347,455,564,604,640`,
`rc6_deploy_host_mutex.py:304–311`); no borrar por coincidencia textual.

## Limpieza física COLD2: separada, NO_VERIFICADA

No existe operación de borrado COLD2 en el transporte privilegiado canónico:
`scripts/porota_actions_host.py:946–953` vincula sudo a los modos exactos
del instalador IOL; la llamada preflight (1250–1261) ocurre antes del lock
del deploy y las llamadas de instalación/retiro del collector (1325–1332)
después del proceso host. Reutilizar ese script para borrar datos sería
ampliar privilegios semánticos y acoplar mantenimiento a IOL. El host
rootless no puede recorrer descendientes root:root 0700; su cleanup
`2390–2404` elimina únicamente recursos Docker detenidos de propiedad
exacta, no archivos. El clasificador
`scripts/rc6_retired_performance_disposition.py:85–98` tampoco da autoridad
de eliminación, y no pertenece a COLD2.

Si se decide mantenimiento definitivo, después de validar el runtime y
fuera de esta promoción, debe contar con autoridad específicamente acotada,
inventario exacto verificable, exclusión de DB/imágenes activas, PAUSE y
mutex equivalentes, verificación de identidades sin seguir enlaces,
justificación de retención y recibo pre/post. No restaurar workflow
histórico, hacer sudo genérico, chmod, borrar por wildcard ni intervenir
PPI Watch. Sin autoridad actual específica ni una evidencia física nueva:
eliminación de COLD2, bytes de archivo y runtime de #323 = **NO_VERIFICADO**.

## Fix-forward de referencias residuales detectadas por CI

- Run `52644201997`, job `162913307715`: COLLECTION_IMPORT_ERROR en `tests/test_rc6_periodic_projection_writer.py`, import de `WriterTiming` retirado. El constructor vigente de `ProjectionWriter` conserva las garantías SQLite de lock, corte consistente, riesgo y equity; conservar las ocho pruebas. Recolección local con argumentos productivos exactos: 17.418 tests, 951 módulos, salida 0.
- Run `52645563637`, job `162917937592`: completó diagnóstico 16/16 shards. Diez fallas, sin errores de colección: seis en `tests/test_rc6_gateway_scope_demand_20261226.py` (API `_dispatch` privada retirada), una en `tests/test_rc6_iol_pair_turns.py` (import de `CONTAINER_PROBE` retirado), una en `tests/test_rc6_iol_trade_stream_pool.py` (parámetro de timing retirado), una en `tests/test_rc6_native_full_catalog.py`/`tests/rc6_native_full_catalog_case.py` (dependencia del perfil retirado) y una en `tests/test_rc6_observer_complementary_reconcile.py` (campos RSS de telemetría retirados).
- Corrección: usar APIs vigentes y comprobaciones funcionales, no excluir tests. Mantener scopes/ventanas, identidad y frescura, ACKs/rotación, worker selector vivo, papel sin órdenes reales, recolección del heap y objetos activos, catálogo de dos generaciones, memoria externa de 192 MiB y tiempo de publicación <=120 s. No ampliar presupuestos ni asumir medición de host.
- Guard permanente: `tests/test_rc6_performance_timing_retirement.py` comprueba imports directos de módulos retirados tanto en fuentes como en pruebas; ejecutar focalmente antes de la CI completa. Regresión de producto local no equivale a CI exacta ni despliegue.
- Evidencia focal final: gateway/stream 26/26; selector/heap 34/34; catálogo nativo 3/3; guard de retiro e imports 12/12. Caso del catálogo: 14.611 instrumentos, 9.902 READY y por motor, RSS 145.368 KiB igual a VmHWM (<196.608 KiB), siguiente publicación 5,557 s (<120 s), ledger sin cambios y cero proveedor/órdenes. Resultado local offhost, no medición del Droplet ni autorización de promoción.

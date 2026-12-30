# RC6 #323 — matriz de cierre del candidato único PR #1492
30/12/2026, FIX-FORWARD, PAPER ONLY, real_orders_sent=0 como invariante
obligatoria; no se afirma valor actual sin una lectura nativa. Esta matriz
no otorga autoridad física ni autoriza el reuso de un Promote consumido.

## Evidencia ancla
- [Checkpoint maestro](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8218103675).
- [Promote #5](https://github.com/mbalbo2023/Porota-trading/actions/runs/52764168258):
  instalación física 13:58:34Z, recibo de salud base y posterior inventario
  13:59Z PAPER/0/PAUSE. Postflight FAILURE, reclamo irreversible consumido.
  FCI RELEASE_EVIDENCE_REFRESH_INCOMPLETE/FCI_RELEASE_SOURCE_REFRESH_FAILED,
  BYMA BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED, servicio T−10 exit 1.
  No repetir ese Promote, no reusar reclamo, no certificar runtime íntegro.
- [Diagnóstico FCI V1](https://github.com/mbalbo2023/Porota-trading/actions/runs/52774632948):
  FAILURE sin artefacto, intento consumido. El sucesor V2 corrige acceso
  /dev/null antes de instalar audit hook; resultado físico todavía desconocido.
- HEAD inicial de [PR #1492](https://github.com/mbalbo2023/Porota-trading/pull/1492)
  `7bca5c5b74e3bbeba77e98ffdccb06df8e3e08f0`:
  CI [52782365456](https://github.com/mbalbo2023/Porota-trading/actions/runs/52782365456)
  y ownership [52782366549](https://github.com/mbalbo2023/Porota-trading/actions/runs/52782366549)
  exitosos. No reutilizar esa prueba como CI de una cabeza distinta.

## Matriz: implementación versus evidencia física
| Frente | Disposición técnica y aceptación |
|---|---|
| FCI postflight | Diagnóstico V2 exacto, preapertura /dev/null fijada, causa tipada y HOLD por etapa; FCI liberación conserva comprobaciones. Diagnóstico real de configuración/namespace y fuente todavía requiere run protegido; no asumir que el síntoma es la causa final. |
| BYMA autoridad | Estado observado RED; no sobreescribir código de autoridad ni fecha por mera actualización. Nuevo diagnóstico READ_ONLY de metadatos tipados con rol separado exacto, ligado al Promote original, sin permisos de GO. Verificar autoridad revisada y recibos actuales. |
| T−10 | Corrección del validador de fase para PAUSE, recibo y diagnóstico de metadatos persistidos; no backdatear una ejecución obligatoria fallida. Requerir slot/evidencia actual aplicable. |
| IOL caché STALE | Separación relojes de cotizaciones y familias, publicación exigida por scope, fase verificable, errores tipados; no ampliar TTL, no nuevas llamadas ni status verde artificial. |
| Dos integraciones PAPER amarillas | Verificación visual + SQL/receipts de las filas concretas. PIT intencionalmente degrada evidencia si corresponde, FOCUS/ECONOMIC/ROTATION no se pintan verde por conveniencia. Identidad exacta y reloj actual faltantes. |
| Vivo/Misión ON HOLD | El HOLD fue consistente con la pausa observada, pero la constatación actual requiere runtime directo y comprobar causa exacta. No rearmar hasta seguridad, FCI/BYMA/T−10 y autorización efectiva. |
| Riesgo por familia | Capital causal en el corte del lock; sólo inicial con ledger vacío, rechaza historia futura/inconsistente, conserva límites. FCI reserva al menos principal o NAV de apertura diaria hasta pago, no cambia la tesorería. |
| CEDEAR | Gate US final causal para nuevos BUY (no EXIT), reproduce cierre anticipado/feriado/bypass; preserva liquidación y salida. |
| Opciones P0 | Detectado bypass de clock contractual sin session_policy opcional: cuatro reproducciones de BUY/SELL simulados después de expiración. Guard final del contrato exacto en entrada y posición congelada en salida, bajo lock; EXIT válido antes de vencimiento preservado. Sin ejercicio, payout ni settlement inventado. |
| Estrategias diez familias | Verificar criterio de admisión, señal, riesgo, costos, caja, entrada y salida por familia. USA e índices son referencias, no se crean rutas de ejecución sin contrato. Opciones: contradicción pública entre horarios de clearing y resumen de liquidación; no inventar payoff o liquidación terminal. Ranking económico FCI/rotación entre familias: investigación con pruebas fuera de muestra y datos PIT, no cambiar umbrales sin evidencia. |
| Calendario | Mercado/feriados por autoridad revisada, no inventar año 2027 completo. |
| Históricos y higiene | Retiro código de captura/cron/módulos ya constatado. Censo 2.979.393.526 B en 286 archivos: no se presume un fichero individual. Censo READ_ONLY nuevo de máximo lógico/asignado por mismo recorrido V3, plan puro de equivalencia/custodia incluido; eliminación física bloqueada sin prueba de contenido, ausencia de consumidores y transición verificable. Ver informe de higiene. |
| Introspección/publicación | Recibo 13:59Z observa último exit1 de ambos servicios (13:35/13:42, antes de instalación) y timers activos. HF4 residual disabled; verificar metadata actual y causa, no eliminar versiones/controles a ciegas. |
| Rendimiento y arquitectura | Auditar roles actuales, CPU/RAM/SQLite/espacio, workers/timers y no recrear mecanismos retirados. Nuevo diagnóstico READ_ONLY admite sólo cgroup de dos roles con campos fijos. No se atribuye autoridad a CPU/RAM instantánea del host ni a systemd live. Fuente verificada no equivale a memoria, latencia ni carga real. |
| CI/CD | Cap 3 GiB revisado y Docker capas de dependencias estabilizadas PR1489; firma EXIT PR1490 y paralelismo FIFO 16 shards/4 workers aislados PR1491 incorporados. Reconciliar optimizaciones restantes sólo si conservan quórums, integridad y build-once. Cache adicional raw wheel/sdist fue rebaseado como prototipo no calificado: 172,14 MiB runtime + 1,08 MiB archive, tiempo red runtime observado ~8,6s, ahorro neto desconocido, requiere revisión de autoridad, aislamiento UID y medición; no activar ni convertirlo en skip de tests. Cache de Chrome instalado/venv descartado por ABI/custodia; conservar la preparación/browser gate verificadas. No aumentar workers same-image sin quórum y memoria certificados. |
| Medición pipeline | PR1491 source 17.087/17.087; PR 379s vs previo 629s, main 610s vs previo 421s (variabilidad); Promote físico 374s vs 1.500s (−75,1% observado, no equivalencia de postflight exitoso). Predeploy misma imagen observado 18m32 vs 27m28; tiempo extremo a extremo de release íntegramente validado NO_VERIFICADO. |
| Auditoría final | Artifact exacto build-once, preflight, Deploy V2; salud actual/ledger PAPER0; coherencia dashboard visual de menús/submenús y detalles con SQL, las diez familias, caja/patrimonio, IOL, Telegram, scalping, contrafácticos postrueda, recursos y calendario. No marcar completo sin recibos físicos. |
| Rearm PAPER | Sólo tras gates, estado efectivo de PAUSE, seguridad y decisión protegida. No se permite rearmar por resultado CI, diagnóstico READ_ONLY, ni dato histórico. |

## Pruebas focales, no sumables como casos únicos
- Conjunto anterior IOL + FCI typed + T−10 PAUSE: 272 pass +41 subtests
  en pruebas focales; no sustituye CI íntegra.
- Causal risk + reserva FCI + CEDEAR + options expiry, ensambladas en el mismo árbol local:
  29 PASS +8 subtests con namespace UID0 real (`unshare -Ur`).
  No se aceptan seis skips de owner gate fuera del namespace como evidencia.
- Opciones: cuatro reproducciones RED de admisión/ejecución post-vencimiento; 124 PASS +34 subtests después de corrección independiente (clock exacto, sin inventar liquidación).
- CEDEAR antes: seis reproducciones RED; después 87 PASS en suite focal
  con calendario y salidas. FCI reserva: seis nuevas y tres históricas PASS
  en scope independiente antes de integración.
- Cruce guardia de retiro, IOL y plan histórico: 70 PASS +23 subtests;
  pin exacto del método modificado `Projection.sources` actualizado tras
  verificar que no cambian sus líneas de identidad negativa. Regresión extra
  verifica que una mutación no revisada invalida la custodia de ese método.
- CI y auditoría física de la cabeza final son puertas independientes.

El sucesor de diagnóstico amplio conserva los anclajes históricos, re-sella sólo el row V2 no mergeado y añade rol separado de un uso, protegido main, mutex y recibo. 17 pruebas focales PASS en el árbol de control integrado, incluido censo sparse sintético >2GiB; CI del árbol único aún independiente. No habilita rearm, eliminación física ni GO.

## Pendientes de evidencia
No hay una operación práctica mediante la cual un PR pueda por sí mismo
confirmar el borrado real, el estado contemporáneo de mercado/proveedor,
una calificación visual, el consumo real o la causa exacta de una ejecución
anterior cuyo actor no emitió recibo. Registrarlos de manera explícita y
cerrarlos sólo mediante autoridad y evidencia, no por texto en el PR.

## Fix-forward CI de la cabeza 2709581136f4fea56a518614a512067a4210471d
- CI [52791657555](https://github.com/mbalbo2023/Porota-trading/actions/runs/52791657555) RED: infraestructura y controles independientes GREEN (6.443 casos); producto RED con tres aserciones y un quórum JUnit inválido, diagnóstico parcial (7 de 16 shards). Ownership [52791658008](https://github.com/mbalbo2023/Porota-trading/actions/runs/52791658008) GREEN. No extrapolar a los demás shards.
- Futuros: fixture histórico simulaba ambos resultados de riesgo como exitosos, omitiendo el registro READY del corte causal exigido por el nuevo guard. Se reproduce `RISK_CAPITAL_LOCKED_UNAVAILABLE`; el test sucesor usa el motor y la evidencia real en la misma transacción, mantiene caso cap1 REJECT/cap2 admitido, sin órdenes ni fills. No se modifica la regla financiera para satisfacer el mock.
- FCI: dos aserciones históricas esperaban principal 1.000; reserva corregida de 1.007 incluye NAV previo de apertura, no libera caja con una marca intradiaria o rescate pendiente. Se refuerzan conservación de caja, P&L, historial inmutable y cero órdenes reales. No se alteran NAV/liquidación para satisfacer una aserción anterior.
- Quórum: el nuevo módulo de reserva importaba el fixture nativo aislado (exige UID0); seis skips reproducidos en entorno UID1000. El runner source exige UID1000; la política ya separa el módulo nativo de integración. El nuevo módulo debe probar cálculo/evidencias con el WAL nativo compatible sin privilegios; se preserva el replay íntegro UID0 bajo su autoridad existente. La causa de skip es demostrada localmente, compatible con el síntoma índice4, sin acceso al XML privado no se afirma identidad exacta del shard. No aceptar skips, no cambiar UID ni excluir nuevas pruebas.
- Revisión independiente: la rama de preview histórico vacío no incluía `paper_future_positions` ni detectaba eventos/marks con padre inexistente o familia incoherente. Cuatro reproducciones RED en SQLite real sintético; guard fail-closed en rama fría, no amplía el recorrido hot bajo lock ni cambia FK reales. Regresiones adicionales verifican aislamiento por moneda y ledger realmente vacío.
- Lección permanente: no introducir fixtures con autoridad de namespace privilegiada en descubrimiento genérico; validar en la identidad real de cada suite y mantener ambas capas de regresión. No considerar verde un quórum por el exit code de pytest si hubo skips o evidencia inválida.
- Verificación incremental del mismo árbol ensamblado (sin sumar cohortes solapadas): 67 PASS, cero skips bajo UID1000 local (riesgo, FCI y recursos del controller); 90 PASS, cero skips bajo `unshare -Ur`, suite nativa completa con los seis casos del fixture original incorporados al módulo de integración ya gobernado. Cohorte independiente source 100 PASS/0 skips. Política de descubrimiento, exclusión histórica exacta del módulo nativo y replay de imagen se mantienen intactos. CI protegida de la cabeza nueva y replay de imagen siguen independientes.
- Regresión de límite estático en descubrimiento normal: `test_rc6_native_fixture_source_boundary.py` impide imports estáticos directos/relativos/aliased al único módulo de integración nativa excluido por política; verifica la clasificación y no analiza strings de fixtures como código ejecutado. No afirma cobertura de imports dinámicos. Nueva guarda 10 PASS; escaneo de árbol real sin violaciones (~0,29s local), no cambia runner, UID, selector ni quórum.

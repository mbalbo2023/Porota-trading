# RC6 — RCA arquitectura/recursos #322 → candidato #323, 26/12/2026
**Estado:** preparación de candidato; no constituye aceptación de runtime. Workstream RC6_323_POST322_ARCH_RESOURCE_FIX_FORWARD_20261226, PR #1431. PAPER/SHADOW; órdenes reales bloqueadas; sin resize ni rollback. 
   
## Decisión preexistente y control perdido
El checkpoint [#1093/7949266304](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7949266304) exigía captura causal durante OPEN, cálculo SHADOW y contrafácticos diferidos al cierre real y ausencia de autoridad PAPER en SHADOW. El contrato fue reafirmado el 26/12: una admisión lógica por jornada BYMA válida, ventana postcierre común, ninguna admisión sábados, domingos, feriados ni por el despliegue. Los cortes históricos no acreditan aprendizaje actual, y no se pierde evidencia por diferir su procesamiento.
   
## Evidencia física y RCA
| Recibo | Observación | Límite de inferencia |
|---|---|---|
| [#319 51893165957](https://github.com/mbalbo2023/Porota-trading/actions/runs/51893165957) | SHADOW 0,00362 cores; cgroup 30,10 MiB | corte puntual |
| [#320 51900703264](https://github.com/mbalbo2023/Porota-trading/actions/runs/51900703264) | 0,00291 cores; cgroup 429,81 MiB | caché/working set distintos; no comparar RSS con cgroup |
| [#320 51901020273](https://github.com/mbalbo2023/Porota-trading/actions/runs/51901020273) | 237,2 MiB inactive file; PSS 186,03 MiB, FAIL_CLOSED | bloqueo de COLD, no idle sano |
| [#322 51945681892](https://github.com/mbalbo2023/Porota-trading/actions/runs/51945681892) | SHADOW 0,92245 cores, PSS 220,83 MiB, 30 s 435.605.504 B read / 146.243.584 B write; Dashboard 0,00231 cores, PSS 206.162 KiB, SwapPss 11.656 KiB | sábado, PAPER pausado; no comparar OPEN |
| [#322 exact dashboard warm audit](https://github.com/mbalbo2023/Porota-trading/actions/runs/51994565211) | ZIP 17930073649, sha256:67aeb391321eca89856e11d8d8992a86eec82f0bde39d2e5cb935a65e94e11b4; 3/3 muestras; 62/62 rutas con digest idéntico, PSS mediana cold 70.666 KiB, warm 95.846, GC 95.846, trim experimental 76.582 | fixture OFFHOST exacto; no extrapolar a RAM física ni habilitar trim periódico |
   
SHADOW: cuota COLD interrumpió el trabajo, el arreglo de custodia #322 reanudó trabajo legítimo pendiente con una autorización temporal incorrecta. `downstream_learning_closed` confundía ausencia de mercado abierto con ventana hábil de aprendizaje. La rama CLOSED podía inicializar worker, reprocesar/replay, publicar HOT y drenar COLD en sábado. `_settled_closed` usaba un cierre de día civil ficticio. Deploy podía materializar contrafácticos de la última rueda cerrada por fuera de su owner normal. No atribuir a NO_ACTIVE_EPOCH que toda analítica estuviera detenida.
   
Dashboard: bajo CPU no significa memoria insignificante. En comparación homogénea anterior PSS+SwapPss ~225,05 MiB frente a #322 ~212,71 MiB, diferencia de residencia/paging; no hay prueba de fuga sostenida. En perfil exacto aislado hay retención de páginas libres (~18,81 MiB tras trim experimental); no es atribución de todo PSS físico. `shadow_rows` copiaba y decoraba cada fila antes de paginar. Regresión 17.003 decoraciones →10; 12 pruebas locales, orden/conteo/paridad todas las páginas, pico incremental microbenchmark 6.377.545→4.522 bytes (función sola, no RAM del host).
   
## Guardas permanentes y aceptación
- Reloj real AR, calendario auditado y cierre de familias nativas, ventana de nuevo ingreso canónica; una recepción durable por session, conservar cursores/COLD; reinicio ambiguo no autoriza nuevo trabajo. Sólo continuar un lote admitido con evidencias de custodia. No fingir snapshot fresco.
- Contrafácticos: owner postclose existente; el refresh de release emite deferral verificable, nunca produce comparación. Recepción diaria persistente + guard comercial PAPER/0 y protección de source/dataset; no ejecutar rutina productora por deploy o día sin rueda. La captura causal mínima durante OPEN no otorga autoridad a SHADOW ni retrasa EXIT.
- Parking: no instancia de cálculo en día no operativo; un recibo liviano separado de CURRENT, verificable por calendario, build SHA/tree, fecha y dos observaciones. Esto comprueba NO_DUE, no aprendizaje ni frescura. Conservar fuente histórica, no inventar nueva generación.
- Gateway FI: #1705 [RED](https://github.com/mbalbo2023/Porota-trading/actions/runs/51993201001) test de scope en vuelo; el retiro del scope purga metadata FI recirculada y rechaza por CAPTURE_MISSING antes del guard EXPIRED. No se publica libro nuevo; sólo ajustar motivo específico, afirmar caché retirada y siguiente captura nueva. 15/15 casos locales del subconjunto aislado, CI completa pendiente.
- Dashboard: decorar únicamente página seleccionada después de validar las filas; preservar semántica/enlaces de detalle/paginación.
- Aceptación: CI exacta y artefacto inmutable único, promoción canónica, validación runtime y sonda pasiva comparable #322/#323, evidencias UI autenticadas y SQL, replay aislado comparado; no certificar OPEN ni ejecución postclose de lunes desde sábado. Sin redimensionar, rearmar ni enviar órdenes reales.
   
## Estado y trazabilidad
Último runtime aceptado #322 [51943299218](https://github.com/mbalbo2023/Porota-trading/actions/runs/51943299218). Este documento acompaña desarrollo; resultados locales no sustituyen Predeploy. Ente de control [#1093/8101143452](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-8101143452) y [#980](https://github.com/mbalbo2023/Porota-trading/issues/980). Los SHA y recibos finales serán registrados tras congelar candidato, artefacto y runtime.

# RC6 #307 · Auditoría técnica y económica de migración de dependencias

**Estado:** ejecutado localmente sobre recepciones autorizadas 16–18, sin red/broker/DB operativa, salida sólo agregada. No es un nuevo backtest de mercado ni una validación del lock real Py3.11 del candidato. Dos entornos locales bajo Python 3.12.16: A NumPy2.3.5/pandas2.2.3/SciPy1.17.0/sklearn1.8.0; B NumPy2.5.5/pandas3.1.2/SciPy1.17.0/sklearn1.8.0. Runtime #307 Python3.11.16, NumPy2.4.6/pandas2.3.3/SciPy1.17.1/sklearn1.9.1 son pines del artefacto, no atribuir estos benchmarks al droplet.

## Resultados históricos comprobados

Se verifica la identidad SHA/tree/imagen de recibo #307 y el baseline reconciliado de auditoría independiente, scope PAPER y real_orders_sent=0. La sonda toma los 129 cierres de fechas ART 16/17/18, calcula desde cada fill con Decimal multiplicador de caja 0.01 acreditado para deuda y 1 para las 7 posiciones equity, suma lados y costos, verifica cantidades/vínculos/reconciliación 129/129. 264 fills. No usa precio de cierre futuro para decisiones; se trata de contabilidad ex post de datos ya registrados.

| Día | Cierres / wins | Fills | Neto ARS | Fees ARS |
|--|--:|--:|--:|--:|
| 16 | 39 / 1 | 78 | -2380.602940 | 1430.74 |
| 17 | 44 / 1 | 91 | -1144.487060 | 1488.81 |
| 18 | 46 / 1 | 95 | -394.669010 | 1418.09 |
| Total | 129 / 3 | 264 | -3919.759010 | 4337.64 |

El drawdown secuencial de operaciones cerradas (no drawdown de equity) de `trade_metrics` de repo exacto = -5002.889430 ARS; cálculo int64 con escalado demostrado da el mismo número. AUC de score nativo NO MEDIDO (sin score completo). No convertir a float los valores monetarios para autorizar operaciones.

## Medición misma entrada, mismo volumen 129, 15 grupos fecha/familia/moneda

| Método | Igualdad monetaria exacta A/B | p95 ms A/B | Pico tracemalloc bytes A/B |
|--|--:|--:|--:|
| stdlib Decimal | 15/15,15/15 | 0.105 / 0.125 | 7840 / 7840 |
| pandas Decimal dtype object | 15/15,15/15 | 1.432 / 1.410 | 52257 / 54717 |
| pandas int64 exacto y overflow guard | 15/15,15/15 | 1.599 / 1.550 | 65627 / 68693 |
| pandas float64 | 0/15,0/15 | 1.241 / 1.479 | 57253 / 60705 |

Float cumple quantum observado 1e-6 en 15/15 grupos, residuo máximo absoluto 1.9827e-13 ARS: no igualdad exacta y no justifica convertir el ledger. El quantum se deriva de los valores de entrada, no es un umbral de admisión. Int64 calcula escala exacta y suma absoluta para probar ausencia de overflow, rechaza cuando no se puede representar. Cada benchmark 31 repeticiones tras warmup, entrada+conversión+agregación, no ZIP/import. Tracemalloc mide allocs rastreadas, no toda memoria nativa. Pico RSS proceso completo A 167112 KiB / B 174440 KiB (no atribuible aisladamente a librería). Los archivos registrados por importlib.metadata de NumPy/pandas neto A 94,200,486 bytes / B 141,845,563 bytes (entornos locales, posible diferencia de distribución/bytecode; no tamaño de imagen). A este volumen NO hay mejora de costo de cálculo que justifique sustituir stdlib Decimal.

SCALPING: 1827 candidatos, 1157 comparables bajo lote visible, 670 sin comparación. 1157/1157 recomputación Decimal de flags costo/rango coincide con registro y NumPy vector float en esta muestra. 24 encima del costo modelado completo, 80 encima de reducido hipotético, 56 cambiarían screen. Sin atribución de fill o P&L. Comparar Decimal p95 0.101/0.175ms vs vector NumPy 3.173/1.136 ms (incl conversiones). No obtener beneficio computacional a este tamaño; preservar guards de fuente/costo semántico.

## Revisión predictiva estrictamente previa a rueda, sin autoridad

Se comparó API scikit-learn de baseline constante histórico (DummyClassifier prior) con LogisticRegression de familia (único dato de identidad conocido antes de la operación), sin optimización de hiperparámetros ni acceso a futuros. Entrenamiento sólo con operaciones cerradas ANTES de la sesión objetivo, 16 para testar 17; 16–17 para testar 18. Del conjunto 129, las 129 capturas de economía son posteriores a admisión; eso no demuestra el momento original de cada input, pero se EXCLUYEN de features por falta de certificación PIT. No se usan gráficos, stop/target o P&L posterior como predictores.

| Rueda test | Train / wins | Test / wins | Brier prior/logística | Log loss prior/logística |
|--|--:|--:|--:|--:|
| 17 | 39/1 | 44/1 | .022219/.022405 | .108648/.111807 |
| 18 | 83/2 | 46/1 | .021272/.019606 | .104855/.081697 |

Mismos resultados en A y B. 3 resultados positivos en 129 y dos ruedas test son insuficientes para justificar promoción o estrategia, además sólo se observa cohorte seleccionada por política histórica (no el universo ni rechazo). No afirmar P&L predictivo, score comparable por familia o alfa. No hay historia OHLCV causal completa en estos recibos para GARCH/ETS/TA por instrumento; no sustituir por serie de fills que cambia composición de mercado.

## API PPI y costo de migración

`check_local_ppi_api.py`: Py3.12.16 + QA, bloqueados socket.connect/create_connection/getaddrinfo; NO instanciación de PPI, login o consulta. 10 atributos API importados, 15 dependencias históricas declaradas por paquetes selecionados verificadas contra lock; el repositorio requiere ppi-client 1.3.0 y signalrcoreppi 0.9.2 -> websocket-client==1.0.0 y msgpack==1.0.2. No forzar pyRofex en entorno principal: usa >=1.6.4 de websocket-client según requirements, conservar sidecar separado. Import correcto no acredita protocolo, ensamblado ABI, pipeline de construcción ni sesión de mercado completa. No hay wheelhouse local del lock completo y no se aprobó migración real. En e_technical_engine, q_backtest e i_auto_tuner AST no encontró asignaciones por subscripts encadenados ni argumentos inplace; no certifica pandas3 completo (cambio de inferencia de strings y APIs). Los cálculos reevaluados pasan en pandas2/pandas3; exacto runtime todavía requiere pruebas.

**Costo medido:** trabajo de agrupación/screen y RSS anterior; mejora marginal/no beneficio en computations migradas y posible aumento de bytes. No estimar horas/dólares/latencia operativa desde esto. Para costo de una promoción real, medir en runner build once: tiempo/resolución/hash completo, bytes OCI compressed y unpacked, CPU+RSS por contenedor y p95 de workers/gateway en replay aislado con mismo input, resultados exactos e invariantes de seguridad, tiempo CI, almacenamiento/egress y carga operativa; comparar tarifa efectiva del plan GitHub/DO del titular antes de traducir minutos a dinero. No hay precio ni medición real de migración todavía. Conservar actual lock/base hasta evidencia a favor.

## Laboratorio de candidatas, listo para ejecutar por integrador (no lanzado local)

QuantLib, vollib, arch, statsmodels no instalados; no wheels encontrados en cache / workspace / runtime permitido, no descarga externa intentada. Versiones/hashes oficiales: QuantLib1.44.1 y vollib1.0.11; arch9.0.0 (11-11-2026, requiere >=3.10). QuantLib release tiene attestations, vollib/arch no; hashes de publicación no sustituyen revisión de seguridad. No datos PIT/contratos reales suficientes para valorar curva o opciones americanas históricas.

Carpeta `diagnostic/`: workflow exclusivo de push aislado diagnóstico, no schedule/host/normal CI, actorizado al dueño `mbalbo2023`, exacto commit message `chore(lab): run pinned synthetic dependency comparison once`, branch `diag/rc6-dependency-lab-20261221` y run_attempt==1. Sólo GitHub-hosted, 3 matrices:
- 311: base runtime pin, stack numérico del lock y nuevas bibliotecas.
- 312: NumPy2.5.5/pandas3.1.2 + SciPy1.17.1.
- 312-scipy118: idéntico 312 cambiando sólo SciPy a 1.18.0.

La imagen 3.11 usa digest del contenedor de repo; imagen 3.12 usa tag y registra RepoDigests/ID al inicio, luego usa mismo ID inmutable en las fases. Reproducir posteriormente con digest registrado (no afirmar preseleccionado). Descarga ruedas de PyPI, sólo wheel, verifica candidatos por los hashes de publicación, registra manifest y lock de todas las transitivas. Instala offline con `--require-hashes` en contenedor efímero sin red, host, DB, source íntegro ni secretos; user sin privilegio, rootfs read-only. Los tests de QuantLib (bono cero sintético, comparación Europea/Americana), vollib (IV europea synthetic) y arch (GARCH walk-forward de series simuladas, benchmark de varianza) son independientes de producción, no rendimiento real. El resolver puede fallar si no hay wheel compatible; debe fallar cerrado y guardar recibo, no ampliar dependencia. Nada de aprobación de paquete productivo a partir de estas fixtures. Tests locales de guards (wheel hash, pin, sdist, tamper, determinismo / no lookahead de generator, paridad) 5/5; test aggregation 3/3 en ambos stacks; estructura YAML validada. No test de las 3 librerías ausentes aún. 

## Ejecución real del laboratorio aislado posterior (21/12 ART)
Run 50721802957, commit a221c7ac81fad03895b43a8cf9b458573bde2f26, tres matrices completadas SUCCESS; ZIPs descargados y digest verificado:
- 311: 17403988955 / 6721ff4925a41c1d340a388150d017cb65de7677c14cda7269ae54db02c2af23
- 312: 17405016272 / a189b32b513910ee5a53a31fcea8ed138e09b46e97526ac5bfe8c82eb2d22db9
- 312-SciPy1.18: 17404572996 / 9e8545b0f8308e2716f62f646be328c1a1f6d001ba2ebd283ecd6a536d266c46

QuantLib1.44.1, vollib1.0.11 y arch9.0.0 importaron y pasaron tests sintéticos en las tres. QuantLib bono error absoluto 1.42e-14 y call 1.24e-14; put americana prima 3.0176 en fixture sintética. vollib 8 muestras error relativo repricing máximo 8.1088e-13. arch 300/50 serie generada MSE 2.31619 vs varianza constante 2.32807. No es ventaja real medida. No se instalaron en host de Porota y no se cambió lock. No promover por estos datos. Conservar reportes inmutables y el código de laboratorio en branch diagnóstico.

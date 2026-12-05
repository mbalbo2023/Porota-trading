# Dashboard PAPER · rueda del 4 de diciembre de 2026

El censo autenticado #102 recorrió el runtime #246 a las 00:26 ART del sábado 5, con spot cerrado y cero órdenes reales. En tablet abrió y cerró **360/360 diálogos** de 53 pantallas y verificó los campos de las **297/297 filas** disponibles en primera página. Reconstruyó los siete cierres del viernes desde Salidas y cotejó cinco campos por posición contra SQL. Al intentar seleccionar el viernes en Cierre diario confirmó que faltaba el selector. En Aprendizaje sí pudo elegirlo. El viernes, el Deploy V2 #246 había comprobado 309 filas de primera página en escritorio. Las promociones #244 y #245 conservan los cortes con spot abierto. [Censo #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021) · [111 capturas y cobertura](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15912143671) · [Recibo #246](https://github.com/mbalbo2023/Porota-trading/actions/runs/47414246449/artifacts/15883468017) · [Handoff](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7430699565).

## Ventanas de negocio y origen del paquete

Horas UTC / Argentina. La fecha-hora corresponde al final registrado de la auditoría integral del runtime. El SHA de producto es el merge. El navegador se vinculó al source SHA construido, al árbol, al identificador de imagen y a la instancia instalada. El árbol de producto y del source del #246 es `512ce9e0243e067bee499d24d50243b8e3a2c97e`.

| Deploy | Fin del recibo físico | Fase física | Producto / source | Navegación | Filas con prueba de detalle | JS |
|---|---|---|---|---:|---:|---:|
| [#243](https://github.com/mbalbo2023/Porota-trading/actions/runs/47337079337) | 2026-12-04T12:57:55Z / 04/12 09:57:55 ART | MARKET_CLOSED | `36f46311ceef` / `ef285c1d8f1d` | 53/53 | 301/301 | 0 |
| [#244](https://github.com/mbalbo2023/Porota-trading/actions/runs/47353154940) | 2026-12-04T14:35:07Z / 04/12 11:35:07 ART | MARKET_OPEN | `cb029a4f4ffd` / `45503e63871f` | 53/53 | 331/331 | 0 |
| [#245](https://github.com/mbalbo2023/Porota-trading/actions/runs/47405654986) | 2026-12-04T19:24:32Z / 04/12 16:24:32 ART | MARKET_OPEN | `869d37cbb8f5` / `d74c046606fd` | 53/53 | 346/346 | 0 |
| [#246](https://github.com/mbalbo2023/Porota-trading/actions/runs/47414246449) | 2026-12-04T20:10:52Z / 04/12 17:10:52 ART | MARKET_CLOSED | `fa7f9e361c4d` / `4e13468c58e0` | 53/53 | 309/309 | 0 |
| [#247](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478029799/artifacts/15914846944) | 2026-12-05T04:27:06Z / 05/12 01:27:06 ART | MARKET_CLOSED | `312b345c5c45` / `a05e3302dbb2` | 53/53 | 301/301 | 0 |

## Cobertura de controles en el runtime #246

Escritorio 1440 × 900. La segunda página es `offset=10` con 180/180 modales de fila en 18 rutas con paginador. Los 63/63 diálogos fuera de una fila cerraron con su botón. Los 20/20 desplegables alternaron estado y lo restituyeron. La selección exacta de un instrumento conservó las cinco claves en Ficha, Mercado, Contrato y Evidencia, con otros 5/5 detalles de fila. Los 12/12 hitos M0–M11 se abrieron desde Validación y otra vez desde Aprendizaje. Ninguna ruta canónica superó el ancho de escritorio. La comprobación de tablet del Deploy cubrió menú y actualización a 800 × 1100. El Deploy conservó los resultados en JSON. El censo #102 produjo los PNG de tablet en otro horario sobre el mismo release. En la última columna el primer número cuenta filas contrastadas y el segundo, todos los diálogos abiertos (incluye controles fuera de la tabla).

| Ruta de primera página | Escritorio #246 · filas verificadas / disponibles | Segunda página | Diálogos fuera de fila | Desplegables | Tablet #102 · filas / diálogos |
|---|---:|---:|---:|---:|---:|
| `/` | 0/0 | Sin página siguiente | 0/0 | 0/0 | 0 / 0 |
| `/en-vivo` | 0/0 | Sin página siguiente | 0/0 | 0/0 | 0 / 0 |
| `/en-vivo/oportunidades` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/en-vivo/decisiones` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/en-vivo/posiciones` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/en-vivo/cierres` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/en-vivo/capacidad` | 2/2 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/en-vivo/workers` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/en-vivo/fuentes` | 10/10 | 10/10 | 1/1 | 10/10 | 10 / 11 |
| `/trading` | 10/10 | Sin página siguiente | 1/1 | 0/0 | 10 / 11 |
| `/trading/equity-spot` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/trading/scalping` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/trading/renta-fija` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/trading/derivados` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/trading/cauciones` | 6/6 | Sin página siguiente | 1/1 | 0/0 | 6 / 7 |
| `/trading/tesoreria` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/universo` | 10/10 | Sin página siguiente | 1/1 | 0/0 | 10 / 11 |
| `/universo/discovery` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/universo/tradeability` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/universo/coverage` | 2/2 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/universo/excluidos` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/universo/familias` | 10/10 | Sin página siguiente | 1/1 | 0/0 | 10 / 11 |
| `/instrumentos` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/instrumentos/ficha` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/instrumentos/contrato` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/instrumentos/mercado` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/instrumentos/evidencia` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/riesgo` | 4/4 | Sin página siguiente | 1/1 | 0/0 | 4 / 5 |
| `/riesgo/exposicion` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/riesgo/limites` | 4/4 | Sin página siguiente | 1/1 | 0/0 | 4 / 5 |
| `/riesgo/posiciones` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/riesgo/liquidez` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/riesgo/pnl` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/riesgo/event-risk` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/analitica` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/analitica/senales` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/analitica/salidas` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/analitica/historico` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/analitica/anual` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/analitica/experimentos` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/analitica/contrafactuales` | 10/10 | 10/10 | 1/1 | 10/10 | 10 / 11 |
| `/analitica/cierre-diario` | 1/1 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/analitica/reportes` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/sistema` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/sistema/salud` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/sistema/workers` | 8/8 | Sin página siguiente | 1/1 | 0/0 | 8 / 9 |
| `/sistema/integraciones` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/sistema/scheduler` | 10/10 | 10/10 | 1/1 | 0/0 | 10 / 11 |
| `/sistema/evidencia` | 0/0 | Sin página siguiente | 1/1 | 0/0 | 0 / 1 |
| `/sistema/backups` | 3/3 | Sin página siguiente | 1/1 | 0/0 | 3 / 4 |
| `/sistema/logs` | 10/10 | Sin página siguiente | 1/1 | 0/0 | 10 / 11 |
| `/sistema/configuracion` | 7/7 | Sin página siguiente | 1/1 | 0/0 | 7 / 8 |
| `/sistema/validacion` | 10/10 | Sin página siguiente | 13/13 | 0/0 | 10 / 23 |

Otras rutas verificadas mediante GET autenticado, con la proyección y el destino esperados.

- `/analitica/contrafactuales?channel=exits`
- `/analitica/contrafactuales?channel=gates`
- `/sistema/scheduler?offset=20`
- `/sistema/validacion?channel=campaign`
- `/trading/cauciones?caucion_view=decisiones`
- `/validacion`

## Censos que contrastan el DOM con SQLite

El 4/12 se obtuvieron diez artifacts `rc6-census-dashboard` entre los censos #92–#101. Tres contuvieron observaciones de navegador y siete terminaron en `SQL_RECEIPT` con `KeyError`, cero verificaciones. En esas siete salidas el error no identifica la clave ausente. Un cero en el contador JS antes de lanzar Chromium no acredita que una vista se haya renderizado.

| Run | Estado de la rueda según SQL / SHA fuente | Vistas × anchos | Resultado |
|---|---|---|---|
| [#92](https://github.com/mbalbo2023/Porota-trading/actions/runs/47346380985) | OPEN · `ef285c1d8f1d` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#93](https://github.com/mbalbo2023/Porota-trading/actions/runs/47347030371) | OPEN · `ef285c1d8f1d` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#94](https://github.com/mbalbo2023/Porota-trading/actions/runs/47355691769) | OPEN · `45503e63871f` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#95](https://github.com/mbalbo2023/Porota-trading/actions/runs/47356557024) | OPEN · `45503e63871f` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#96](https://github.com/mbalbo2023/Porota-trading/actions/runs/47392068247) | OPEN · `45503e63871f` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#97](https://github.com/mbalbo2023/Porota-trading/actions/runs/47393153439) | OPEN · `45503e63871f` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#98](https://github.com/mbalbo2023/Porota-trading/actions/runs/47396679651) | OPEN · `45503e63871f` | 0/4 | Sin corte de navegador · `NO_VERIFICADO` |
| [#99](https://github.com/mbalbo2023/Porota-trading/actions/runs/47399549813) | OPEN · `45503e63871f` | 4/4 | 2026-12-04T18:37:27Z / 04/12 15:37:27 ART a 2026-12-04T18:37:31Z / 04/12 15:37:31 ART · `OBSERVED` |
| [#100](https://github.com/mbalbo2023/Porota-trading/actions/runs/47407790525) | OPEN · `d74c046606fd` | 4/4 | 2026-12-04T19:25:15Z / 04/12 16:25:15 ART a 2026-12-04T19:25:19Z / 04/12 16:25:19 ART · `OBSERVED` |
| [#101](https://github.com/mbalbo2023/Porota-trading/actions/runs/47415928965) | CLOSED · `4e13468c58e0` | 4/4 | 2026-12-04T20:11:57Z / 04/12 17:11:57 ART a 2026-12-04T20:12:04Z / 04/12 17:12:04 ART · `OBSERVED` |

Las dos rutas fueron `/en-vivo/fuentes` y `/en-vivo/capacidad` a 1440 y 800 píxeles. El #99 comparó tres filas por ancho (auth, market data y Scalping). #100 y #101 compararon cuatro por ancho al incluir el caché referencial. En #101 el recibo de fuente de mercado fue 16:59:59 ART, con dato del proveedor 16:59:42 ART y último éxito 17:00:10 ART. Auth y recepción de datos son mediciones distintas. En capacidad, último ciclo 17:00:10 ART y vigencia STALE. El plan SHADOW tenía reloj posterior al cierre y el cupo seguro vigente aparecía sin verificar. Estos relojes no prueban tráfico del colector ni capacidad de apertura #246 en OPEN. [Censo #101](https://github.com/mbalbo2023/Porota-trading/actions/runs/47415928965).

## Inspección visual y privacidad

Antes del #246, el comparador de tablet del 2/12 sobre producto `455ec2c132d15127036e06af446a2ba632b02573` (source `c37f8c66dfac9f3b86d8bfde554ddfdb6b7c5621`) recorrió 53/53 pantallas y 358/358 botones, con 426 PNG, desde `2026-12-02T22:43:46Z` (19:43:46 ART) hasta `2026-12-02T22:45:24Z` (19:45:24 ART). En esta auditoría se leyeron visualmente las miniaturas de las 53 vistas y 6 modales de ese corte. Las vistas muestran navegación, tablas y estados diferenciados. Los modales de Decisiones, Cierres, Fuentes, Anual y Validación superponen la ficha a la pantalla; en Capacidad aparece la ficha de estado de lectura para un conjunto sin filas. En los modales históricos se vieron textos y valores dinámicos que el saneado pretendía retirar. El informe conserva sólo las conclusiones y las rutas.

El script histórico usó Playwright 1.55.0 y superposiciones `page.screenshot(mask=...)`. En una reproducción aislada con los selectores y CSS exactos de `77331dd95e05d47ce271d85155605518d89f95b6` y Chromium 140, intercambiar dos valores sintéticos hizo variar el PNG de `showModal()` aun con la máscara. La misma sustitución produjo imágenes idénticas en una página regular con máscara. La comparación incluyó controles positivos sin máscara distintos. El saneado nuevo retira los textos que no están en una lista estática autorizada antes de rasterizar, incluidos los de la capa nativa del diálogo, y recién escribe el archivo después de comprobar que el DOM se mantuvo estable. Pasaron las dos pruebas de regresión con Playwright 1.55.0 y 1.62.0.

## Trazabilidad de los dos defectos de producto

| Hallazgo | Causa reproducida en el SHA desplegado | Corrección y aceptación |
|---|---|---|
| Las posiciones del contador y del journal podían mezclar fuentes. | En `rc6_trader_dashboard/projection.py`, contadores, consultas de posiciones, agregado de performance y win rate filtraban estado sin acreditar `source`. El productor `rc6_action4_audit.build` también recogía posiciones sin criterio de origen. La consulta del censo exige `source=PRODUCTION_PAPER`. Prueba con dos orígenes: 2 aperturas y 2 cierres frente a 1 y 1. El agregado SQL independiente de la rueda enumeró siete cierres, todos `PRODUCTION_PAPER`, y cero cierres de otra fuente en ese corte. La prueba sintética demuestra el error de consulta cuando coexisten dos orígenes. | Cohorte explícita `PRODUCTION_PAPER` para medidas y detalles, recibo del productor con procedencia y guard para bases legacy. Prueba con dos ruedas contiguas, saldos netos de prueba, moneda, dos orígenes y estados OPEN/CLOSED. |
| Cierre diario no ofrecía selección del viernes al pasar a sábado ART. | El censo #102 encontró cero campos `input[name=rueda]` en Cierre diario. `routes.build_page` conservaba `rueda` sólo para Contrafactuales, mientras `views_analytics.render` usaba fecha actual y un único archivo `rc6_action4_auditoria_latest.json`. | Selector datado, límites inclusivo/exclusivo de rueda ART para el journal y sus causas, conexión con Aprendizaje de ese día y exclusión de reportes de otra fecha. La ausencia del informe no impide leer el ledger. Una publicación vieja sin el origen acreditado no certifica la cohorte. |

Commit local `069dac511262e438b9e0ea110daaea5e2a46435b` sobre `fa7f9e361c4d4e6fc7de123c91096d67726d2acd`. Las dos pruebas iniciales fallaron sobre la base. Tras el cambio, 251 regresiones de dashboards y Action4 pasaron. Chromium verificó fecha histórica sin filas y retorno a cuatro cohortes de la fecha del fixture, más apertura de su ficha y recuperación de foco. Estado de ese commit en este archivo al corte: COMMITTEADO. En los siete PR citados en el handoff (#1308, #1305, #1290, #1289, #1288, #1287 y #1216), el endpoint `/pulls/N/files` no mostró solapamiento con las rutas de producto y pruebas afectadas.

## Evidencia física del censo #102 y lectura visual

Producto `fa7f9e361c4d4e6fc7de123c91096d67726d2acd`, source `4e13468c58e0b97994018ee4c17b7daceb3391cc`, árbol `512ce9e0243e067bee499d24d50243b8e3a2c97e` e intento instalado de Deploy `47414246449-1`. La consulta física se tomó el `2026-12-05T03:25:43.675842Z` (00:25:43 ART). El navegador trabajó entre `03:26:27.949421Z` y `03:27:26.002491Z` (00:26:27–00:27:26 ART), fase `CLOSED`. El túnel autenticado usó el dashboard del release, verificó identidad de la DB y bloqueó solicitudes ajenas al GET local. El recibo acredita SQLite en modo `query_only`, contador físico en cero, rutas de órdenes bloqueadas y cero solicitudes generadas a proveedores. [Run #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021) · [Recibo físico de sólo lectura](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520).

El archivo de tablet contiene 53 vistas, 51 primeros diálogos y siete fichas individuales. Se revisaron visualmente las **111/111 miniaturas** y, a resolución 800 × 1100, la vista Cierre diario, una ficha de salida y el primer diálogo de Validación. Las vistas llevan navegación de sección y presentan tablas o estados de lectura. Las fichas se dibujan sobre el fondo oscurecido con el botón visible «Cerrar detalle». En la ficha de salida permanecen legibles las etiquetas Ticker, Familia, Mercado, Moneda, Settlement, Apertura, Cierre y Costos. Los valores dinámicos están cubiertos por rectángulos opacos. En Cierre diario se ve la pestaña activa y el encabezado `MARKET_CLOSED`; en la inspección del DOM de esa pantalla no apareció el campo para elegir fecha. Conjunto SHA-256 `8927a036ff406d280cda9037d95ccfc4d76b1c78547a24b9d7d669b6862593d3`, creado a `03:27:27Z` y con vencimiento registrado el 19/12/2026 a `03:27:26Z` (00:27:26 ART). [Artifact visual #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15912143671).

Dentro del ZIP, `view-37.png` y `view-37-detail.png` corresponden a Salidas. Las siete fichas cotejadas están en `close-01.png` a `close-07.png`. Aprendizaje figura en `view-41.png` y `view-41-detail.png`, Cierre diario en `view-42.png` y `view-42-detail.png`, y Validación en `view-53.png` y `view-53-detail.png`. `coverage.json` vincula cada ruta con su denominador y los resultados de comparación.

| Prueba en tablet sobre #246 | Denominador y resultado | Alcance |
|---|---|---|
| Menús y controles | 53/53 destinos. Apertura, cierre, devolución de foco, título y encuadre correctos en 360/360 diálogos. Coincidencia de etiquetas y valores fila/ficha en 297/297 filas; otros 63 controles. Cero errores JS, cero píxeles de overflow horizontal en las 53 rutas. | Primera página a 800 × 1100, durante CLOSED. En Inicio y en el resumen En vivo el denominador de botones fue cero. |
| `/analitica/salidas?q=<ticker>&offset=0` | Se localizaron 7/7 cierres del 4/12 por las cinco claves y ambos relojes. Cada ficha tuvo un único resultado. Coincidieron motivo, PnL bruto, PnL neto, costo de entrada y costo de salida en 35/35 comparaciones. | Los importes se contrastaron a la precisión de pantalla y en la moneda de la posición. El SQL independiente contó 4 cierres en #244 y 3 en #245, siete posiciones y 19 fills distintos, sin huérfanos. Los siete registros individuales constan como reconciliados. |
| `/analitica/contrafactuales?rueda=2026-12-04` | Selector presente y fecha conservada. Conteo visible igual a los 5.726 pares del SQL; coincidieron 10/10 filas de muestra y 10/10 códigos causales. | Comparaciones SHADOW del viernes. El control se envió mediante el botón «Consultar rueda». |
| `/analitica/cierre-diario` | Cero campos de fecha en #246 cuando ya era sábado. El primer diálogo disponible decía «Estado de lectura». | La cifra diaria del viernes por esta ruta permaneció `NO_VERIFICADO`. Permanecieron accesibles sus siete fichas individuales y su cohorte de aprendizaje por los dos recorridos anteriores. |
| `/en-vivo/cierres` y `/en-vivo/posiciones` | El sábado se abrieron los controles de estado sin filas de ese día. El viernes, `/en-vivo/cierres` había ofrecido 7/7 filas en el registro del Deploy. | La fecha corriente cambió entre los cortes de escritorio y tablet. La comparación fechada usa `/analitica/salidas`. |

La proyección `spot_execution` del #102 registró `NO_VERIFICADO` global por `buy_attempts=SQLITE_INTERRUPT`. El denominador físico de fills fue 19, los 19 IDs fueron distintos y figuraron en el detalle. El conteo de posiciones y las 35 comparaciones anteriores se sostienen en sus dos consultas y sus fichas. El alcance integral de intentos BUY requiere el recibo de decisiones de la auditoría de ledger.

## Aceptación del journal histórico tras la corrección

El guard posdeploy guarda `dated-journal.png` del panel de la fecha elegida mediante el formulario. Comprueba cada cohorte por moneda, familia y estrategia. Suma con `Decimal` el PnL neto y los costos de ambos lados de cada posición antes de redondear a la precisión de pantalla. Contrasta cantidad de operaciones, costos y neto con el detalle visible de la tabla, y exige igualdad entre los IDs de fills y su denominador independiente. Publica cantidades por moneda y flags de coincidencia. Con Chromium y datos sintéticos del producto corregido, hubo 5/5 posiciones en 4/4 cohortes de cuatro monedas. Diferencias independientes de neto o costos dieron `NO_VERIFICADO`. Faltantes de posición, otra fuente y fills huérfanos rechazaron el conjunto. En el SQL #102 se pudo formar una cohorte ARS de siete posiciones. La prueba física posterior consta en el censo #104.

El 5/12 entre 01:28:49 y 01:29:59 ART, el navegador autenticado del #104 recorrió el producto #247 en tablet de 800 × 1100. En las 53 rutas se abrieron y cerraron 360/360 fichas de primera página. Se recuperó el foco en 360/360, coincidieron 297/297 filas con su detalle y se registraron cero errores JavaScript y cero desbordes horizontales. Las 112 capturas saneadas incluyen la tabla de Cierre diario con la rueda del viernes y siete fichas de salida abiertas. [Recibo y capturas de tablet](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915521869).

| Comprobación del viernes seleccionada desde el sábado | Resultado físico |
|---|---|
| Cierre diario y procedencia | Una cohorte ARS, 7/7 posiciones de PRODUCTION_PAPER, cantidad, costos y neto iguales al SQL. |
| Salidas | 7/7 identidades, horas de entrada y salida presentes, 35/35 coincidencias de motivo, bruto, neto y costos de ambos lados. |
| Contrafactuales | Total 5.726, 10/10 filas y motivos en tablet. Una segunda prueba abarcó dos páginas, dos anchos y tres ruedas, con 12/12 consultas y 120/120 correspondencias de fila y motivo. |

El SQL y el navegador publicaron idénticos SHA de fuente y de producto y el mismo árbol. Las 301 fichas del recibo de escritorio y las 360 fichas del recorrido de tablet corresponden a los controles que cada prueba enumeró en su propia primera página. [SQL independiente](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612) · [Aprendizaje en ambas resoluciones](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915437864) · [Acta final](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431926686).

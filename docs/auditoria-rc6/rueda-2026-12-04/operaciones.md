## Rueda PAPER del 4 de diciembre de 2026

Cortes retrospectivos físicos del 5/12 a las 00:25:43 ART (2026-12-05T03:25:43Z) y 00:34:16 ART (2026-12-05T03:34:16Z). Día completo del 04/12 de 00:00:00 a 24:00:00 ART, desde 2026-12-04T03:00:00Z hasta 2026-12-05T03:00:00Z exclusivo. Zona America/Argentina/Buenos_Aires (UTC−03:00).

**Resultado realizado de −ARS 92,9979.** Las siete posiciones generaron +ARS 2.599,7821 brutos. Los costos de entrada sumaron ARS 2.461,70 y los de salida ARS 231,08. Hubo 7 compras y 12 ventas en cinco instrumentos. Se reconciliaron 19 de 19 IDs de fill, siete admisiones, las siete posiciones y sus dos saldos de frontera. Hubo cero huérfanos y cero posiciones arrastradas al inicio o al final. Las siete fueron largas, de Acciones, BYMA, ARS, A-24HS e identidad exacta. El motor nativo usó SPOT_MOMENTUM_BASELINE, versión paper-momentum-v17.0.0-rc6. Entre los siete cierres hubo cuatro ganancias, tres pérdidas, tres stops, un objetivo y tres salidas de fin de rueda. [Censo SQL #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520)

### Resultado por instrumento

| Símbolo | Posiciones | Compras / ventas | Bruto ARS | Costos ARS | Neto ARS | Fill de apertura |
|---|---|---|---|---|---|---|
| BMA | 1 | 1 / 3 | +1.772,0420 | 386,70 | +1.385,3420 | 352 |
| GGAL | 2 | 2 / 2 | −611,6095 | 833,84 | −1.445,4495 | 347,355 |
| PAMP | 2 | 2 / 2 | −1.839,5430 | 738,13 | −2.577,6730 | 348,356 |
| SUPV | 1 | 1 / 1 | +2.552,7446 | 438,17 | +2.114,5746 | 351 |
| YPFD | 1 | 1 / 4 | +726,1480 | 295,94 | +430,2080 | 353 |

### Costos y efecto en el resultado

Los siete débitos de entrada y los doce de salida coinciden al centavo con la reproducción de la política PAPER sobre cada precio, cantidad y reloj. Los dos archivos de costos conservan el mismo blob en los cuatro releases. Las compras sumaron ARS 312.994,5864 de importe negociado y los costos aplicaron 78,65 pb por tramo completo. Al vender en el día, el modelo acredita sobre la venta la comisión bonificada de la menor pata emparejada y retiene derechos e IVA modelados. En las ventas por debajo de la entrada el costo efectivo fue aproximadamente 6,05 pb. En las ganadoras varió con el excedente de la pata vendedora y el redondeo. Los costos registrados absorbieron el 103,58% del bruto. Sobre los mismos 19 fills, la tarifa PAPER completa en ambas patas habría sumado ARS 4.943,84. La diferencia de ARS 2.251,06 reproduce la bonificación. El neto bajo esa hipótesis habría sido −ARS 2.344,0579. La tarifa efectiva de una cuenta y una liquidación del bróker quedan NO_VERIFICADAS. [Regla de compra y bonificación por venta intradía](https://github.com/mbalbo2023/Porota-trading/blob/fa7f9e361c4d4e6fc7de123c91096d67726d2acd/rc6_performance/costs.py#L214-L247) · [Componentes modelados para Acciones](https://github.com/mbalbo2023/Porota-trading/blob/fa7f9e361c4d4e6fc7de123c91096d67726d2acd/au_fee_schedule.py#L91-L96).

### Una ficha por posición

Horas ART del 04/12. Para el UTC del mismo día se suman tres horas. El ID en la primera columna identifica el fill de apertura y los IDs de ejecución de todas las ventas aparecen en el cuadro siguiente. Precio de salida ponderado por cantidad. Bruto y neto mantienen cuatro decimales.

| ID compra | Símbolo | Apertura–cierre ART | Duración h:mm:ss | Cantidad | Entrada ARS | Salida ARS | Costo entrada / salida ARS | Bruto ARS | Neto ARS | Motivo |
|---|---|---|---|---|---|---|---|---|---|---|
| 347 | GGAL | 10:47:27–12:04:57 | 1:17:31 | 11 | 4.610,9220 | 4.511,5975 | 398,91 / 30,02 | −1.092,5695 | −1.521,4995 | STOP |
| 348 | PAMP | 10:50:16–12:11:00 | 1:20:43 | 11 | 4.323,3645 | 4.229,1540 | 374,04 / 28,15 | −1.036,3155 | −1.438,5055 | STOP |
| 351 | SUPV | 12:20:52–13:45:29 | 1:24:37 | 31 | 1.592,3184 | 1.674,6650 | 388,23 / 49,94 | +2.552,7446 | +2.114,5746 | TAKE_PROFIT |
| 352 | BMA | 12:57:45–16:50:19 | 3:52:34 | 5 | 8.801,7600 | 9.156,1684 | 346,13 / 40,57 | +1.772,0420 | +1.385,3420 | EOD |
| 353 | YPFD | 13:24:30–16:52:05 | 3:27:36 | 6 | 5.711,1420 | 5.832,1667 | 269,51 / 26,43 | +726,1480 | +430,2080 | EOD |
| 355 | GGAL | 13:46:14–16:50:04 | 3:03:50 | 10 | 4.735,9470 | 4.784,0430 | 372,48 / 32,43 | +480,9600 | +76,0500 | EOD |
| 356 | PAMP | 15:01:22–16:00:04 | 0:58:41 | 9 | 4.413,3825 | 4.324,1350 | 312,40 / 23,54 | −803,2275 | −1.139,1675 | STOP |

### Vínculo entre la decisión, la puerta y la posición

| Fill de compra | Decisión | Puerta | Posición PAPER nativa |
|---|---|---|---|
| 347 | 115406 | 683 | PAPER-c2f51cdea6814537a924ac0fc75f0210 |
| 348 | 115436 | 684 | PAPER-62f39a3ec00040beb331ca5080be1876 |
| 351 | 115897 | 685 | PAPER-c0506fda666f4e9baacc94e75e2f84ba |
| 352 | 116165 | 686 | PAPER-cfef9ac388a042919fa72224d08cfa5e |
| 353 | 116294 | 695 | PAPER-2f5ff27707a04cbbb271a9274febfb77 |
| 355 | 116313 | 700 | PAPER-6d9815dfad5e471085311fa3759f518d |
| 356 | 116355 | 705 | PAPER-a94a7c28038543c589f7ba66ded841fd |

[Censo SQL #103](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559)

### Cada fill y su libro

La cantidad y el precio corresponden al fill. Bid/ask y profundidad corresponden al libro consumido. La edad es la diferencia entre fill y libro, en segundos. El deslizamiento adverso se expresa en ARS por unidad y se calcula como compra menos ask o bid menos venta. En cierres simples, el resultado corresponde a la posición completa. En los parciales proviene de paper_spot_sales. La primera columna identifica inequívocamente las 19 ejecuciones.

| Fill | Instrumento / lado | Hora ART | Unid. | Precio ARS | Costo ARS | Bid / ask | Profundidad B/A (unid.) | Edad libro s | Desliz. ARS/u. | Neto realizado ARS |
|---|---|---|---|---|---|---|---|---|---|---|
| 347 | GGAL C | 10:47:27 | 11 | 4.610,9220 | 398,91 | 4.607,50 / 4.610,00 | 76 / 1009 | 11,731 | 0,9220 | — |
| 348 | PAMP C | 10:50:16 | 11 | 4.323,3645 | 374,04 | 4.320,00 / 4.322,50 | 171 / 288 | 21,405 | 0,8645 | — |
| 349 | GGAL V | 12:04:57 | 11 | 4.511,5975 | 30,02 | 4.512,50 / 4.515,00 | 200 / 495 | 0,312 | 0,9025 | −1.521,4995 |
| 350 | PAMP V | 12:11:00 | 11 | 4.229,1540 | 28,15 | 4.230,00 / 4.247,50 | 190 / 8 | 2,704 | 0,8460 | −1.438,5055 |
| 351 | SUPV C | 12:20:52 | 31 | 1.592,3184 | 388,23 | 1.585,00 / 1.592,00 | 202 / 1900 | 21,371 | 0,3184 | — |
| 352 | BMA C | 12:57:45 | 5 | 8.801,7600 | 346,13 | 8.715,00 / 8.800,00 | 15 / 918 | 20,504 | 1,7600 | — |
| 353 | YPFD C | 13:24:30 | 6 | 5.711,1420 | 269,51 | 5.705,00 / 5.710,00 | 899 / 66 | 5,363 | 1,1420 | — |
| 354 | SUPV V | 13:45:29 | 31 | 1.674,6650 | 49,94 | 1.675,00 / 1.679,00 | 2123 / 15400 | 3,422 | 0,3350 | +2.114,5746 |
| 355 | GGAL C | 13:46:14 | 10 | 4.735,9470 | 372,48 | 4.722,50 / 4.735,00 | 4500 / 11562 | 20,183 | 0,9470 | — |
| 356 | PAMP C | 15:01:22 | 9 | 4.413,3825 | 312,40 | 4.410,00 / 4.412,50 | 67 / 99 | 18,647 | 0,8825 | — |
| 357 | PAMP V | 16:00:04 | 9 | 4.324,1350 | 23,54 | 4.325,00 / 4.340,00 | 685 / 20619 | 2,280 | 0,8650 | −1.139,1675 |
| 358 | BMA V | 16:50:02 | 2 | 9.158,1680 | 16,26 | 9.160,00 / 9.170,00 | 20 / 1468 | 6,428 | 1,8320 | +558,1060 |
| 359 | GGAL V | 16:50:04 | 10 | 4.784,0430 | 32,43 | 4.785,00 / 4.795,00 | 1538 / 18124 | 11,418 | 0,9570 | +76,0500 |
| 360 | BMA V | 16:50:10 | 2 | 9.158,1680 | 16,26 | 9.160,00 / 9.170,00 | 20 / 1314 | 5,390 | 1,8320 | +558,1060 |
| 361 | BMA V | 16:50:19 | 1 | 9.148,1700 | 8,05 | 9.150,00 / 9.165,00 | 22 / 1000 | 4,579 | 1,8300 | +269,1300 |
| 362 | YPFD V | 16:51:33 | 1 | 5.838,8320 | 4,46 | 5.840,00 / 5.845,00 | 10 / 9592 | 4,056 | 1,1680 | +78,3100 |
| 363 | YPFD V | 16:51:40 | 1 | 5.833,8330 | 4,41 | 5.835,00 / 5.845,00 | 17 / 9770 | 7,805 | 1,1670 | +73,3610 |
| 364 | YPFD V | 16:51:51 | 1 | 5.833,8330 | 4,42 | 5.835,00 / 5.845,00 | 17 / 2181 | 6,012 | 1,1670 | +73,3510 |
| 365 | YPFD V | 16:52:05 | 3 | 5.828,8340 | 13,14 | 5.830,00 / 5.850,00 | 1378 / 10095 | 10,570 | 1,1660 | +205,1860 |

### Evidencia disponible a la entrada y recorrido

La señal atómica BASELINE_BUY compara medias de tres y ocho negocios. La columna momentum es (SMA3/SMA8−1) × 100. El spread nativo usa (ask−bid)/bid. El libro y el último negocio tienen relojes distintos. MFE y MAE son el máximo y mínimo retorno del bid IOL con profundidad positiva respecto al fill largo, antes de costos. La suma por ventanas dio 12.716 registros, 8.727 libros únicos utilizables para sus respectivas posiciones, 3.977 recapturas idénticas, 12 registros descartados y ningún reloj contradictorio. Así un MFE puede ser negativo y un MAE positivo. El máximo hueco interior cuantifica la cobertura entre libros.

| Fill de compra | Símbolo | Momentum % | Spread pb | Último negocio ART | Edad negocio al fill s | MAE % | MFE % | Libros válidos | Máx. hueco s |
|---|---|---|---|---|---|---|---|---|---|
| 347 | GGAL | 0,521 | 5,43 | 10:46:26 | 61,1 | −2,135 | +0,414 | 651 | 61,8 |
| 348 | PAMP | 0,317 | 5,79 | 10:48:39 | 97,6 | −2,160 | −0,078 | 544 | 55,8 |
| 351 | SUPV | 0,453 | 44,16 | 12:20:21 | 31,8 | −1,339 | +5,193 | 721 | 64,6 |
| 352 | BMA | 0,550 | 97,53 | 12:57:24 | 21,7 | −0,986 | +4,752 | 1804 | 58,4 |
| 353 | YPFD | 0,400 | 8,76 | 13:24:08 | 22,0 | −0,108 | +2,694 | 2468 | 57,9 |
| 355 | GGAL | 0,511 | 26,47 | 13:45:26 | 48,5 | +0,191 | +1,775 | 2021 | 57,5 |
| 356 | PAMP | 0,384 | 5,67 | 15:01:03 | 19,9 | −2,003 | +0,037 | 518 | 24,6 |

### Señal y volumen contemporáneo

El campo day_nominals pertenece al contador acumulado que comunicó IOL por WebSocket al negocio de la admisión. La consulta comprobó identidad, generación y reloj antes de asociarlo al fill. El tamaño de ese negocio aislado, el flujo de volumen dentro de la posición y un volumen oficial de cierre quedan NO_VERIFICADOS. Sumar estos contadores duplicaría negociación. [Censo SQL #103](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559)

| Fill de compra | Símbolo | Score / umbral | Confirmaciones / mínimo | Negocio ART | Nominales WS acumulados al negocio |
|---|---|---|---|---|---|
| 347 | GGAL | 0,7029 / 0,62 | 8 / 6 | 10:46:26 | 11.218 |
| 348 | PAMP | 0,6210 / 0,62 | 8 / 6 | 10:48:39 | 6.239 |
| 351 | SUPV | 0,6372 / 0,62 | 8 / 6 | 12:20:21 | 112.820 |
| 352 | BMA | 0,6223 / 0,62 | 8 / 6 | 12:57:24 | 46.884 |
| 353 | YPFD | 0,6513 / 0,62 | 8 / 6 | 13:24:08 | 952.411 |
| 355 | GGAL | 0,6779 / 0,62 | 20 / 6 | 13:45:26 | 1.320.463 |
| 356 | PAMP | 0,6480 / 0,62 | 8 / 6 | 15:01:03 | 850.000 |

### Lecciones por instrumento

- **GGAL.** El primer lote perdió ARS 1.521,4995. El stop era 4.518,703560, el primer bid disparador era 4.512,50 y la venta se simuló a 4.511,5975. El segundo lote ganó ARS 480,9600 brutos y conservó ARS 76,0500 después de costos. Verificar el precio ejecutable frente al stop y el retorno después de costos cambia la lectura de ambas operaciones.

- **PAMP.** Las dos entradas terminaron en stop, con neto combinado de −ARS 2.577,6730. El mejor bid posterior a la primera compra quedó por debajo de su precio de entrada. En la segunda, la mejora máxima observada fue 0,037% antes de costos. Para evaluar una regla que frene una reentrada después de un stop, el antecedente de las 12:11 ART ya estaba disponible a las 15:01. Omitir sólo esa compra habría evitado su pérdida directa de ARS 1.139,1675 bajo los demás fills observados. El efecto de reasignar caja y cupos y la conveniencia en otras ruedas quedan sin medir.

- **SUPV.** La señal nativa entró a las 12:20 ART y alcanzó el objetivo. El primer bid de 1.675 superó el umbral de 1.671,934320 y la venta se registró a 1.674,6650. La excursión adversa del bid alcanzó −1,339%. A las 13:46:23 ART, otro candidato del motor de scalping quedó bloqueado por TRADE_STALE. La ganancia fue de la operación nativa. Reutilizar el precio o el resultado del primer tiro para valorar el segundo introduciría información de otra decisión.

- **BMA.** El fill de apertura tomó un libro con 15 unidades al bid y 918 al ask, con spread de 97,53 pb. Al cierre EOD las tres ventas consumieron 2, 2 y 1 acciones en 17,23 s entre la primera y la última. El precio final ponderado fue 9.156,1684. Asignar las cinco acciones al primer bid sobreestimaría la venta. El bid máximo observado en tenencia quedó por debajo del objetivo de 9.241,8480. El #104 enlazó tres intenciones con los fills 358, 360 y 361. Desde la primera intención hasta el último fill transcurrieron 17,31 s, con ejecución en los tres intentos. [Eventos EOD](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612)

- **YPFD.** La intención EOD se registró a las 16:50:03 ART. El primer fill llegó a las 16:51:33 y el último a las 16:52:05. Transcurrieron 122,14 s entre intención y cierre y hubo 16 intentos. Las cuatro ventas consumieron 1, 1, 1 y 3 acciones. El precio de la primera venta fue 5.838,8320 y el de la última 5.828,8340. La profundidad registrada en cada fill permite reproducir el tamaño efectivamente vendido. En el #104 se enlazaron los 16 disparos con sus eventos finales. Los primeros doce contienen el motivo del ejecutor `DEPTH_BELOW_ONE_LOT` seguido de `CLOSE_NOT_CONFIRMED`. El primero venció a las 16:50:03,459 y el duodécimo a las 16:51:22,810 ART. Los siguientes cuatro tienen los fills 362–365. [Eventos de salida por ID de posición](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612)

Los cocientes recompensa/riesgo esperados que conserva la admisión atómica fueron 1,428377 en las siete entradas. Los extremos de los libros describen lo que ya ocurrió. No se obtuvo un índice o benchmark sectorial con identidad, plazo y reloj comparables para atribuir el P&L a un movimiento general del mercado.

### Embudo y contrafácticos

El ledger de puertas del día registra 23 BUY, IDs de gate 683–705. Siete fueron aperturas y 16 quedaron bloqueadas. Con los motivos directos de cada puerta, **12 llegaron al límite de concentración del sector financiero** (siete de BBAR y cinco de GGAL) y **cuatro encontraron el último negocio vencido** (tres PAMP nativas y una SUPV de scalping). La proyección resumida anterior había agrupado tres de los rechazos PAMP bajo una categoría patrimonial genérica. [Censo SQL #103](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559)

El histórico de publicaciones #245 registra al menos 1.590 eventos WebSocket muestreados, 714 confirmados, 797 vencidos sin par y 266 maduros vencidos. Hay 123/125 filas con medición y falta la secuencia ocho del primer período. Las ventanas vencidas carecen de una decisión y un fill hipotético verificables. La rueda completa registra 493 ciclos de scalping y 516 evaluaciones. Bajo #245 hubo 152 ciclos y 274 evaluaciones. [Censo #101](https://github.com/mbalbo2023/Porota-trading/actions/runs/47415928965/artifacts/15884491277) · [Censo #100](https://github.com/mbalbo2023/Porota-trading/actions/runs/47407790525/artifacts/15879084478)

El motor nativo distingue el reloj de la cotización del reloj de decisión que conserva la traza. El gate registra su propio campo de hora, que en estas filas coincide con la cotización. Para el candidato SUPV de scalping faltó el reloj de decisión independiente.

| Decisión | Puerta | Símbolo | Motor | Cotización ART | Decisión del motor ART | Reloj del gate ART | Score | Resultado |
|---|---|---|---|---|---|---|---|---|
| 115406 | 683 | GGAL | NATIVE | 10:47:15 | 10:47:16 | 10:47:15 | 0,7029 | Abierto · fill 347 |
| 115436 | 684 | PAMP | NATIVE | 10:49:56 | 10:49:56 | 10:49:56 | 0,6210 | Abierto · fill 348 |
| 115897 | 685 | SUPV | NATIVE | 12:20:36 | 12:20:37 | 12:20:36 | 0,6372 | Abierto · fill 351 |
| 116165 | 686 | BMA | NATIVE | 12:57:30 | 12:57:32 | 12:57:30 | 0,6223 | Abierto · fill 352 |
| 116193 | 687 | BBAR | NATIVE | 13:03:56 | 13:03:57 | 13:03:56 | 0,6259 | Límite financiero |
| 116197 | 688 | BBAR | NATIVE | 13:04:42 | 13:04:43 | 13:04:42 | 0,6259 | Límite financiero |
| 116199 | 689 | BBAR | NATIVE | 13:05:05 | 13:05:06 | 13:05:05 | 0,6378 | Límite financiero |
| 116205 | 690 | BBAR | NATIVE | 13:06:58 | 13:07:00 | 13:06:58 | 0,6938 | Límite financiero |
| 116209 | 691 | BBAR | NATIVE | 13:07:31 | 13:07:33 | 13:07:31 | 0,6394 | Límite financiero |
| 116272 | 692 | BBAR | NATIVE | 13:19:20 | 13:19:23 | 13:19:20 | 0,6493 | Límite financiero |
| 116291 | 693 | BBAR | NATIVE | 13:23:55 | 13:23:56 | 13:23:55 | 0,6403 | Límite financiero |
| 116293 | 694 | GGAL | NATIVE | 13:24:20 | 13:24:21 | 13:24:20 | 0,6673 | Límite financiero |
| 116294 | 695 | YPFD | NATIVE | 13:24:25 | 13:24:26 | 13:24:25 | 0,6513 | Abierto · fill 353 |
| 116298 | 696 | GGAL | NATIVE | 13:25:44 | 13:25:49 | 13:25:44 | 0,6402 | Límite financiero |
| 116299 | 697 | GGAL | NATIVE | 13:26:08 | 13:26:10 | 13:26:08 | 0,6446 | Límite financiero |
| 116300 | 698 | GGAL | NATIVE | 13:27:36 | 13:27:39 | 13:27:36 | 0,6695 | Límite financiero |
| 116311 | 699 | GGAL | NATIVE | 13:42:40 | 13:42:43 | 13:42:40 | 0,6460 | Límite financiero |
| 116313 | 700 | GGAL | NATIVE | 13:45:55 | 13:46:02 | 13:45:55 | 0,6779 | Abierto · fill 355 |
| 116318 | 701 | SUPV | SCALPING | 13:46:23 | NO_VERIFICADO | 13:46:23 | 0,9503 | Negocio vencido |
| 116329 | 702 | PAMP | NATIVE | 14:11:09 | 14:11:13 | 14:11:09 | 0,6767 | Negocio vencido |
| 116330 | 703 | PAMP | NATIVE | 14:13:10 | 14:13:13 | 14:13:10 | 0,6229 | Negocio vencido |
| 116331 | 704 | PAMP | NATIVE | 14:14:25 | 14:14:26 | 14:14:25 | 0,6256 | Negocio vencido |
| 116355 | 705 | PAMP | NATIVE | 15:01:05 | 15:01:10 | 15:01:05 | 0,6480 | Abierto · fill 356 |

El censo #104 verificó en un mismo snapshot los 2.345 registros del día, IDs consecutivos 115190–117534, todos con información disponible en ese momento. Se distribuyeron en 2.322 HOLD y 23 BUY. Por familia hubo 1.172 decisiones de Acciones, 1.159 de CEDEAR y 14 de Bonos. El censo #103 había agotado el tiempo de lectura de los IDs anteriores. El #104 examinó esas 115.189 filas en 113 páginas en 5,61 s, sin otra decisión del viernes ni tramos pendientes. En los 305 vectores con repetición temporal acreditada el evaluador devolvió `SPACED_VECTOR_STILL_HOLD`. [Censo #103](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559) · [Censo global #104](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612)

El cierre local de aprendizaje, revisión 1 de rc6.entry-profile-comparison.v2, terminó a las 18:08:27 ART (21:08:27Z). Se conciliaron 2.870 recibos, entre ellos 2.863 entradas de decisión en ese conjunto y siete admisiones auxiliares. Las dos alternativas SHADOW produjeron 5.726 comparaciones, con 333 WOULD_CONFIRM, 567 WOULD_REJECT, cero WOULD_WARN y 4.826 INSUFFICIENT_EVIDENCE. Esos valores clasifican perfiles. Para convertir cualquiera en P&L harían falta un precio y libro disponibles a la hora, tamaño aceptado, reglas de salida, costos y riesgo. La muestra persistida menciona para SUPV dos perfiles con HARD_SAFETY_EVIDENCE_MISSING. Ese renglón carece de un ID que lo vincule a una de las dos decisiones SUPV aquí reconstruidas. La atribución de un resultado SHADOW específico a cada tiro queda NO_VERIFICADA. El EOD de fuente seguía provisional en el recibo publicado a las 18:08:27 ART. [Censo SQL #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520)

### Custodia y cobertura por release

Los cuatro Promote V2 conservan producto y fuente. El tramo empieza en el arranque físico de los contenedores. Todas las ejecuciones aquí atribuidas ocurrieron después de la comprobación física del release correspondiente. Las columnas de fills provienen de SQL sobre el día completo.

| Release | Arranque ART / UTC | SHA producto | SHA fuente | Compras / ventas | Recibo |
|---|---|---|---|---|---|
| 243 | 09:51:59 / 12:51:59Z | `36f46311ceef6a7df25985c7f810f6e8b0e298ae` | `ef285c1d8f1dcfac76db8822fde3d459c1573916` | 2 / 0 | [Promote #243](https://github.com/mbalbo2023/Porota-trading/actions/runs/47337079337/artifacts/15844091112) |
| 244 | 11:27:46 / 14:27:46Z | `cb029a4f4ffda80fcb6c4821fba4d562cfb47f1c` | `45503e63871f57e962dfc975a0764c9258ce3e71` | 5 / 4 | [Promote #244](https://github.com/mbalbo2023/Porota-trading/actions/runs/47353154940/artifacts/15850994672) |
| 245 | 16:18:05 / 19:18:05Z | `869d37cbb8f560679a46158d40d12737d32aeee5` | `d74c046606fdd9f5b69294788d05851a08492c04` | 0 / 8 | [Promote #245](https://github.com/mbalbo2023/Porota-trading/actions/runs/47405654986/artifacts/15879614101) |
| 246 | 17:04:53 / 20:04:53Z | `fa7f9e361c4d4e6fc7de123c91096d67726d2acd` | `4e13468c58e0b97994018ee4c17b7daceb3391cc` | 0 / 0 | [Promote #246](https://github.com/mbalbo2023/Porota-trading/actions/runs/47414246449/artifacts/15883468017) |

El conteo SQL de eventos y el de fills coinciden por lado y release. Las tablas de futuros, cauciones y eventos de ciclo familiar no informaron aperturas o cierres en la ventana. Hubo un intento de caución HOLD por CAUCION_REPO_BOOK_AUTHORITY_MISSING. En #102 los contadores de seguridad observados fueron cero para órdenes reales y solicitudes de proveedor generadas por la auditoría, con órdenes bloqueadas y PPI Watch sin consultar. [Censo SQL #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520)

**Trazabilidad.** El censo #102 aportó los dos saldos, fills, asignaciones de costo y libros. Su consulta complementaria de BUY se interrumpió y el recibo global spot_execution conservó NO_VERIFICADO. Los 19 fill_id y las siete posiciones sí concilian. El #103 recuperó las 23 decisiones con sus puertas, los siete contadores de nominales y el límite inferior de cobertura de decisiones. Ambos registraron mode=PRODUCTION_PAPER, bloqueo de órdenes, cero órdenes reales y cero solicitudes de proveedor generadas por la auditoría. ZIP físicos SHA-256 `fdb8a7caaf8f78eb4165862a21f8c2a135270ec8312d4448a1cd93aaa9db3037` (#102) y `027588ffcac81366697c1ead0a9a0721e5b25da4886aee0af02f55fc1463f8fe` (#103). [Censo SQL #102](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520) · [Censo SQL #103](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559) · [SQL y controles del censo](https://github.com/mbalbo2023/Porota-trading/blob/ba4a84c8f45dcd69b2061446c1c7b58cca82537a/scripts/rc6_supervision_readonly.py)

La aceptación #104 concluyó con `spot_execution.state=OBSERVED`, 7 posiciones y 19 fills distintos, 23 decisiones con puerta, sin fills huérfanos ni huecos en la consulta. El contador físico de pedidos reales se mantuvo en cero. [SQL #104](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612) · [Cierre en #1093](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431926686).

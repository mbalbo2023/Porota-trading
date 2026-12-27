# Familias especializadas · corrección de despacho y límites de fuente

Estado del cambio: **DESARROLLADO** sobre la base
`2c633aab9333879f0d6a808eaaf8b857aee1a843`. Despliegue y comportamiento de rueda:
**NO_VERIFICADO**. Este recibo describe código y pruebas locales; no acredita
órdenes ni resultados del runtime.

## Renta fija y cauciones en el ledger PAPER

**ERROR → RCA.** El camino de BONOS/ON exigía un archivo externo de revisión
OOS/emisor antes de estudiar un instrumento PAPER con identidad y libro nativo
vigentes. El firmante EXIT tampoco arrancaba sin otro pin de archivo. Cauciones
consumía un libro de un publicador independiente que no tenía productor, aunque
el colector autenticado ya recibía ID, vencimiento, lado, tasa y monto de IOL.
Además, el cálculo del arancel IOL llamaba a un validador de monto mínimo PPI.

**FIX.** El modelo `rc6.fi-native-iol-intraday-paper-model.v1` reutiliza el
experimento intradiario de deuda existente. Conserva el precio/VN contrastado
con los datos fechados, las reglas del modelo, la entrada contra ask y la salida
contra un bid posterior. El recibo distingue los términos de IOL del supuesto
de profundidad en VN. No afirma una revisión de emisor, edge OOS ni tarifa
particular de cuenta. No acredita cupones proyectados. La cuenta PAPER reserva
el riesgo del principal completo. El ledger, caja, riesgo y admisión vuelven
a comprobarse bajo el bloqueo de escritura. Una revisión posterior del
cronograma o un cambio del horizonte impide comprometer efectivo con el recibo
anterior. Una política externa configurada conserva su camino revisado.

El supervisor padre deriva la política de firma del modelo empaquetado y del
SHA/árbol de release. El hijo EXIT conserva la clave privada efímera y publica
su clave pública por el canal existente. Se mantienen Book1, ACK firmado y el
primer Book2 posterior de la misma generación. La prueba cubre BONOS, ON y una
LETRA con contrato y flujos sintéticos exactos. La venta de la LETRA pertenece
al ciclo intradiario: una LETRA dollar-linked sin flujo conocido continúa HOLD.

Cauciones toma el recibo REST actual del colector y declara
`LOCAL_HTTP_RECEIPT_PAPER_MODEL`: la hora de recepción no se presenta como hora
publicada del libro. El modelo explicita ACT/365, acreditación al cierre BYMA,
paso de una unidad monetaria y costos públicos IOL. Conserva por separado el
monto y la tasa de la punta tomadora usada por el colocador. La colocación
relee exactamente los términos y la referencia dentro de la transacción del
ledger; sigue reservando obligaciones y caja pendiente de liquidar. ID/plazo
duplicado, lado incorrecto, fecha incoherente o dato vencido impiden colocar.
No se usa el mínimo PPI para evaluar el mínimo nativo IOL.

**GUARD / TEST.** Las pruebas nativas usan respuestas sintéticas del Gateway
real de sólo lectura y el worker/ledger normal. Cubren tres familias FI con
apertura, reinicio y venta causal firmada, y cauciones con colocación,
reinicio, principal de 5.000 ARS conforme a un mínimo IOL sintético de 1.000,
vencimiento y crédito una sola vez. Los recibos conservan las hipótesis y el
contador de órdenes reales leído de cada DB de prueba es cero. La revisión
final de la imagen debe repetir estas rutas y publicar sus propios SHA/digest.

El último ensayo local de este frente ejecutó **313/313 PASS**, sin fallos,
errores ni omitidos, sobre los dos modelos nativos y los consumidores FI,
ledger de cauciones, worker, dashboard y arranque IOL afectados. Los módulos
nativos aportan 18 casos. El recibo local es `native-specialized-final.xml`;
su resultado no sustituye la repetición dentro del artefacto final.
La prueba del layout instalado lee `data/market` desde la DB de
`data/paper_v17`, sin una variable de ruta adicional y sin acceso a un archivo
de autoridad de operador para el modelo nativo.

## LETRAS omitida del worker SHADOW

**ERROR.** El productor de referencias ya podía representar una LETRA con
identidad, precio por lote y flujo por VN, pero el recolector de libro, el
evaluador de deuda y el registro de ejecuciones sólo aceptaban BONOS y ON.
La LETRA no llegaba al modelo ni al selector de familia del dashboard.

**RCA.** Las listas de familias de `debt_execution` y `family_execution` no
incluían LETRAS. La ausencia de una evaluación no permitía distinguir la falta
de datos de la falta de despacho.

**FIX.** LETRAS recorre el mismo modelo intradiario SHADOW ya usado para deuda:
proyección IOL fechada por VN, libro IOL con la clave exacta, precio por lote,
costos y liquidación en la moneda de negociación. Conserva los parámetros
existentes del modelo. La salida del caso usa un bid posterior y el journal
independiente conserva el débito y el crédito durante el reinicio. Los cupones
proyectados no se contabilizan como pagos. Esta ruta modela una compra y venta;
no modela un rescate al vencimiento ni produce fills del ledger PAPER.

**GUARD.** Falta de flujo, escala incoherente, moneda de pago en conflicto y
libro vencido conservan HOLD. La fuente archivada actual no acredita un flujo
reconciliado de LETRAS: el worker muestra su falta de insumo y no crea un caso
histórico positivo.

**TEST / EVIDENCIA.**

- `test_rc6_letter_shadow_dispatch.py`: siete casos, incluido productor de
  referencia → Gateway de sólo lectura → worker → journal → reinicio → venta
  al bid posterior, con costos y caja conciliados. Todos los datos son sintéticos.
- 60 pruebas locales en el nuevo módulo y los consumidores de deuda, worker y
  dashboard: 60 PASS. La ausencia de identidad y la falta de flujo conocido
  tienen códigos distintos, sin `SHADOW_MODEL_INPUT_UNAVAILABLE` genérico.
- 124 pruebas locales de ETF, renta fija, opciones, futuros y cauciones:
  124 PASS, 0 fallos, 0 errores y 0 omitidas. Cubren rutas positivas con fixtures
  y guardas; no son evidencia de ejecución de rueda.
- El replay de tres instrumentos por cada familia no pudo recolectarse en este
  entorno por ausencia de `ppi_client`. Se requiere ejecutarlo en la imagen
  final con sus dependencias antes de atribuirle un resultado al candidato.

## Dónde se corta cada ruta de mercado

Los requisitos siguientes describen las condiciones presentes en el código;
no agregan reglas de negocio ni una autorización pendiente del usuario.

| Familia | Ruta desarrollada | Condición pendiente o causa observable |
| --- | --- | --- |
| ETFS | El scanner y `IOLMarketReader` incluyen ETFS. El broker tiene sizing, costos congelados y venta parcial/final. | Cada instrumento debe aportar identidad, tarifa y libro vigentes. Cero decisiones no prueba que la familia esté deshabilitada; se necesita la selección y su denominador de la misma rueda. |
| BONOS | Modelo intradiario nativo PAPER con recibo versionado y venta causal Book2; camino externo revisado conservado. | Clave exacta, escala/VN, cronograma conocido, libro y trade IOL vigentes. Falta de datos se informa por instrumento; ausencia de pin OOS deja de ser un veto general al modelo PAPER. |
| LETRAS | Modelo intradiario nativo PAPER con venta causal Book2 acreditado por fixture, además de la redención nativa con evidencia exacta del pago y el despacho SHADOW corregido. | La fuente archivada contiene letras dollar-linked sin flujos reconciliados. Quedan HOLD por flujo faltante; el fixture positivo usa términos sintéticos y no convierte su fórmula de fixing futura en efectivo fijo. |
| OBLIGACIONES | Modelo intradiario nativo PAPER y venta causal como BONOS, por clave y moneda de pago. | Falta de simulación de un VN, residual contradictorio o vencimiento distinto al último pago conservan su causa por instrumento. |
| OPCIONES | Señal long-only con subyacente observado, prima limitada al riesgo completo y fill/exit PAPER; transporte IOL de prima validado por separado. | El contrato exacto exige serie y ajuste conocidos. El lote público de una opción sobre título público es referencia de descubrimiento; no acredita por sí solo la escala de prima/strike. No se amplió la política mediante inferencia. |
| FUTUROS | DLR con contrato A3 y ciclo PAPER de margen, variación y cierre verificado con fixtures. | En el perfil IOL, `_future_market_source_error()` devuelve `IOL_A3_MARKET_UNVERIFIED`. El lector spot de IOL no ofrece FUTUROS y el verificador del ciclo todavía exige recibos de mercado PPI. Un cierre público A3 no reemplaza un libro intradiario. |
| CAUCIONES | Worker de colocación, reserva de obligaciones, riesgo y vencimiento, conectado al modelo explícito de referencias REST IOL. La ruta de libro independiente firmado conserva su validación. | Identidad PPI única, lado colocador, ID/plazo y vencimiento IOL consistentes, tasa/monto y captura REST vigentes. La recepción es una hipótesis de frescura PAPER, no un reloj nativo inventado. |

El cliente REST disponible no publica endpoints de analítica de renta fija ni
simulación por nominales. Su rama `REST_ANALYTICS_UNVERIFIED` conserva esa
limitación. Los cronogramas fechados provenientes del colector anterior pueden
alimentar SHADOW conservando transporte, primera recepción, moneda y unidad;
una consulta REST nueva no rejuvenece la fecha del cronograma.

PAPER/SHADOW ONLY. No se agregaron rutas de órdenes, cronogramas, supervisores ni
acceso a servicios externos. La medición de `real_orders_sent` de producción
corresponde al recibo posterior al despliegue.

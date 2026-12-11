# Censo de descartes previos a la evaluación

## Causa e impacto

El worker IOL de Scalping guarda `detail.variant_results` en
`intraday_scalping_iol_cycles`. Cada variante examinada tiene una identidad de
cinco campos y un resultado. La retrospectiva anterior conservaba el reloj y
las claves evaluadas, pero omitía esa lista al construir `cycle_records`.
El anexo del 11 de diciembre pudo ligar 371 `HOLD` con sus ciclos. El recuento
previo a evaluar y las claves rechazadas quedaron fuera del artefacto.
[Auditoría y evidencia](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7636918640)

## Controles de la exportación

| Campo | Qué acredita |
| --- | --- |
| `pre_evaluation_census.by_art_day` | Por fecha ART, ciclos conciliados, evaluaciones declaradas por el recibo, descartes observados y desgloses por familia y razón nativa. |
| `excluded_total` | Total sobre las identidades examinadas de los ciclos retenidos al corte cuando el barrido y todos los recibos de ese ámbito están conciliados. Un campo nulo indica que el total queda abierto. |
| `cycle_records[].pre_evaluation_exclusions[]` | Identidad `symbol / asset_class / market / currency / settlement`, etapa `PRE_EVALUATION`, reloj del ciclo, resultado nativo, fuente y hora de negocio cuando se registraron. El ciclo conserva `source_rowid` y `source_sha256`. |
| `gaps` y `pre_evaluation_census_gap` | Motivo por ciclo y cuenta por ámbito. Distingue recepción ausente, ciclo incompleto, desajuste de identidades o conteos, relojes inválidos y presupuesto de lectura. |
| `exclusion_rows_exported` y `exclusion_rows_omitted` | Relación entre filas visibles y descartes contados. Los límites existentes del artefacto acotan el detalle. El agregado se calcula durante el barrido. |

La unidad es una identidad exacta por ciclo. Un descarte de la misma variante
en un ciclo posterior constituye otro evento. Los resultados `EVALUATED` se
concilian con las claves y el conteo del recibo. El censo de instrumentos que
tienen resultado de estrategia usa `scalping_candidates`, que incluye `HOLD`.
La publicación conserva los límites de tiempo, filas y bytes de la
retrospectiva. El checkpoint exige una coincidencia del hash del procesador y
de la versión de reconciliación, de modo que la actualización vuelva a leer
los recibos retenidos con la nueva proyección.

El denominador comienza en la lista de variantes examinadas por el ciclo.
Para las identidades que nunca ingresaron a esa lista, se requiere el recibo
anterior de selección, cupo o adquisición. Una lectura nativa que registra
`NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY` acredita que falta el recibo exacto.
`IOL_CATALOG_IDENTITY_NOT_ELIGIBLE` acredita un rechazo de catálogo. La política
de retención del worker determina qué ciclos anteriores se pueden reexportar.

## Integración en el Fix-Forward de la auditoría

1. Incorporar este productor al candidato único junto con la acreditación del
   cupo de Equity Spot y Scalping. Vincular generación `LIVE_SELECTION`, tres
   ciclos IOL, reserva `EXIT` y aceptación o rechazo exacto del motor.
2. Acreditar las exclusiones anteriores a la lista del worker con sus recibos
   de selección o adquisición. Añadir reloj y clave por familia en las fuentes
   que hoy publican sólo un agregado. Auditar en paralelo los libros A3 de
   `DLR/DIC26`, `DLR/ENE27` y `DLR/FEB27` con sus dos relojes y secuencia nativa.
3. Predeploy V2 con el candidato único. En una rueda abierta, contrastar las
   filas y el agregado por motor contra SQLite, vincular cada descarte por
   cupo a su recibo y registrar el campo o la fuente si falta un dato.
   Verificar PAPER/SHADOW, guard bloqueado y `real_orders_sent=0` antes y
   después de la lectura.

[Plan de la auditoría del #273](https://github.com/mbalbo2023/Porota-trading/blob/f12fa1f0a0878fcfb1f42811d2b8325a4ad8c00f/docs/auditoria-rc6/PLAN_FIX_FORWARD_2026-12-11.md)

# Rueda PAPER del 4 de diciembre de 2026

La rueda cerró con **−ARS 92,9979** después de costos. Las siete posiciones y sus 19 fills están conciliados por ID. Los archivos siguientes identifican las pruebas de cada componente.

| Entrega | Prueba principal |
|---|---|
| [Operaciones e instrumentos](operaciones.md) | Las siete entradas y los 12 fills de venta con su libro, costos, motivo y resultado |
| [Timers, servicios y workers del Droplet](droplet.md) | Unidades efectivas, configuración, ventanas en ART, trabajo y diario histórico |
| [Schedules de GitHub Actions](actions.md) | Cron, ejecución efectiva, controles de calendario, déficit de cadencia y canario |
| [Dashboard y detalles](dashboard.md) | Rutas de tablet, campos, modales, fechas de rueda y procedencia de cierres |

El [recibo SQL y de seguridad](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15913035520), las [capturas de la tablet](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473163021/artifacts/15912143671) y la [lectura incremental de journal y decisiones](https://github.com/mbalbo2023/Porota-trading/actions/runs/47473962787/artifacts/15912294559) corresponden a la instalación física #246 tras la rueda. El viernes hubo actividad bajo tres releases anteriores. El viernes a las 17:11:07 ART el colector evaluó su vencimiento y omitió la captura T+1. El registro del ciclo coincide con la ventana móvil del Gateway que acreditó cero intentos HTTP. Un ensayo con reloj controlado reprodujo por separado una condición de borde en la que una solicitud nueva sí podía llegar al transporte tras las 18:00.

El [acta técnica](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431270685) vincula las causas con sus pruebas y correcciones. La fuente, el árbol, el digest y los recibos de cada promoción se consultan en [#1093](https://github.com/mbalbo2023/Porota-trading/issues/1093).

El [PR de producto #1342](https://github.com/mbalbo2023/Porota-trading/pull/1342) aplica las correcciones verificadas. El replay identificó además un nombre compartido entre el recibo de transporte y el libro firmado de renta fija. La regresión comprueba que una lectura de AL30 conserva ambos recibos. [Seguimiento del candidato y recibo final en #1093](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431410210).

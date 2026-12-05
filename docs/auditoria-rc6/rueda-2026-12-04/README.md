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

## Aceptación física del 5 de diciembre

El sábado el único Deploy V2 #247 arrancó a la 01:22:10 ART. El Droplet acreditó el producto `312b345c5c45b4185f4de300f16419ce5421f7fe` a la 01:22:58 y completó la auditoría integral a la 01:27:06 ART. La imagen instalada corresponde al paquete del Predeploy #1448. Pasaron 9.748 pruebas y un replay de 550 casos. La base y el runtime registraron `real_orders_sent=0`, `orders_guard=BLOCKED` y modo PAPER/SIMULATION. Una regresión de AL30 cubre la colisión entre el recibo de transporte y el libro firmado de renta fija que había interceptado el predeploy anterior. [Predeploy #1448](https://github.com/mbalbo2023/Porota-trading/actions/runs/47475991114) · [Recibo físico #247](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478029799/artifacts/15914846944) · [PR #1342](https://github.com/mbalbo2023/Porota-trading/pull/1342).

El censo #104 cotejó la rueda completa con SQL y abrió las 360 fichas disponibles en la primera página de 53 rutas desde una tablet. Cierre diario permitió elegir el viernes y mostró las siete posiciones en pesos, con el resultado neto y los costos conciliados. Las 2.345 decisiones del día tienen snapshot. Los doce intentos sin venta de YPFD tuvieron profundidad ejecutable inferior a un lote. El sábado permitió acreditar ejecución con mercado cerrado. La medición de oportunidad y frescura del nuevo producto requiere su próxima rueda abierta. [SQL del #104](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915616612) · [112 capturas y recibo de tablet](https://github.com/mbalbo2023/Porota-trading/actions/runs/47478791019/artifacts/15915521869) · [Acta final en #1093](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7431926686).

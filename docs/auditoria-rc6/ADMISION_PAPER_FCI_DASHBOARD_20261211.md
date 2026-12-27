# Admisión PAPER, cuotapartes FCI y revisión del dashboard

## Admisión de la rueda

| Corte ART | Resultado y causa | Recibo |
| --- | --- | --- |
| 10/12, 10:20:24 | T−10 RED por BYMA_AUTHORITY_CHANGE_REVIEW_REQUIRED. El chequeo de las 08:30 había detectado una huella nueva del calendario oficial BYMA. La revalidación presentó un fallo y la apertura de las 10:30 informó PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID. | [RCA y recibos #268](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7590933873) |
| 10/12, 16:20:29 | La corrección de la huella revisada pasó a GO mediante revalidación del #269. | [Revalidación](https://github.com/mbalbo2023/Porota-trading/actions/runs/48625909585/artifacts/16445826145) |
| 11/12, 10:20:06 y 12:10:09 | T−10 GREEN para #271. El corte intrarrueda confirma GO y registra una compra y una venta PAPER. El journal completo del 11/12 contabiliza tres aperturas y tres cierres. | [Corte de admisión y ledger](https://github.com/mbalbo2023/Porota-trading/actions/runs/48810396550/artifacts/16535488541) |
| 11/12, 21:41 y 22:37 | Recibo del #275 y lectura de Inicio en CLOSED. El motivo PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION es el cierre de la ventana spot. El T−10 Green conserva su SHA anterior y su fecha original. | [Recibo físico](https://github.com/mbalbo2023/Porota-trading/actions/runs/48906064953/artifacts/16586998653) · [Playwright](https://github.com/mbalbo2023/Porota-trading/actions/runs/48913971720/artifacts/16590795262) |

Inicio presenta «Fuera de rueda» cuando el motivo es la ventana cerrada y conserva HOLD cuando hay un impedimento técnico. La próxima apertura depende de su propio T−10 o de una revalidación vigente.

## Cinco suscripciones PAPER FCI

El recibo del #275 y la expansión «Ver resultado PAPER por símbolo» acreditaron cinco solicitudes con valuación esperada del 11/12. El histórico local exponía NAV del 10/12 y última lectura entre 00:24:41 y 00:24:52 ART del 11/12. La serie diaria de IOL para los cinco símbolos nativos BCBA/ARS entregó estos cierres del 11/12.

| Símbolo IOL/BCBA/ARS | Cuotaparte del 11/12 | Reloj nativo ART |
| --- | ---: | --- |
| IOLCAMA | 12,830271 | 19:00:23 |
| IOLPORA | 1,412787 | 19:00:23 |
| PCOMAGB | 463,091049 | 19:06:33 |
| PRCPPEB | 174,348994 | 19:06:33 |
| PRFAHOB | 917,649649 | 19:06:33 |

La causa se reproduce en tres capas. El planificador omitía la obligación si la fecha de valuación coincidía con la fecha ART actual, el Gateway rechazaba esa consulta exacta y el liquidador PAPER difería la valuación hasta medianoche. El colector regular terminó 17:59:04 ART y su próximo turno era el lunes 14 a las 10:30 ART. La espera de los cinco símbolos es independiente de los rechazos ASSET_INFO de otros fondos en la rotación. [Relojes del colector y del timer de salud IOL de 10 minutos](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7601277996).

El Fix-Forward usa la fecha exacta de cada solicitud PAPER. En la fecha de valuación exige la ventana oficial auditada y un reloj nativo posterior al piso de publicación. El reloj de IOL, la primera recepción y la última lectura quedan separados. El ciclo de salud IOL existente da turno a obligaciones pendientes fuera del mercado, con el mismo Gateway, reserva EXIT, mutex de fuentes, tope de lote y reintento de una hora por ausencia. La rotación general sigue su propia ventana. Los fondos se liquidan con su marca observada, manteniendo importe original, redondeo y trazabilidad. El rescate sigue su calendario y la variante de moneda y clase exactas. Una respuesta vacía, conflictiva, futura o de otra fecha conserva el compromiso.

Regresiones del candidato ejercitan el Gateway real con fixture IOL antes y después del cierre, la prioridad de la obligación en el ledger, la ausencia del NAV, el avance PAPER único, la presentación de los tres relojes y el uso del tick de salud con sólo obligaciones pendientes.

## Lectura del contenido autenticado

La [captura Playwright del #275](https://github.com/mbalbo2023/Porota-trading/actions/runs/48913971720/artifacts/16590795262) empezó a las 22:37:18 ART y terminó a las 22:39:18 ART. Siguió los ocho menús y las 53 vistas canónicas. Leyó también 30 variantes de filtros o canales y 29 páginas siguientes. Cada registro conserva texto visible, tablas, campos, relojes y motivos del corte. Se leyeron 844 diálogos y 40 secciones expandibles. El recibo público conserva las coordenadas de la imagen, cero errores JavaScript y contador de órdenes en cero. El texto de cuenta y los logs quedaron protegidos en la captura.

| Menú y detalle observado | Interpretación y acción |
| --- | --- |
| Inicio. Admisión, HOT y señales. | HOLD convivía con «Rueda PAPER cerrada» y los dos contadores atribuían la carencia a un número. El cambio presenta la fase fuera de rueda y el requisito de selección o señal que falta. |
| En Vivo. Oportunidades, Decisiones, Cierres y Coverage. | Los tres cierres PAPER se preservan con sus motivos y parciales. El detalle de Coverage acredita LIVE_SELECTION_RELEASE_MISMATCH. El archivo de selección es anterior al release instalado con mercado cerrado. Cupo vivo, frescura, EXIT y latencia se acreditan por el censo de la rueda, separado del inventario del dashboard. |
| Trading. Seguimiento, Scalping, FCI y familias especializadas. | El latido WAITING_MARKET de Scalping pedía valores de un ciclo que aún no existe. El cambio indica el motivo del latido. FCI expone fecha pendiente, cuotaparte, reloj nativo y primera recepción; las fichas de referencia PPI conservan su procedencia. La vista Fuentes es un corte histórico del 04/12, rotulado como tal. |
| Universo. Resumen, familias y SHADOW. | Tres variantes aptas de 17.583 observadas por el registro, con chequeo del 26/11 en los detalles. El contador cuenta aptitud de ese productor. El cambio publica la fecha de cada familia en la tabla para distinguirla del escáner de rueda. |
| Instrumentos. Ficha, contrato, mercado y evidencia. | La solicitud de identidad exacta es reproducible al entrar directamente en Mercado. La ficha de cada fila conserva razón del candidato, estado de catálogo y acreditación de plazo. La moneda o el vencimiento ambiguos siguen exigiendo evidencia nativa. |
| Riesgo. Exposición, caja y límites. | El detalle ARS concilia patrimonio con caja, cobros y exposición contable, diferencia cero. El cero de Exposición cuenta posiciones PAPER abiertas. DailyRisk mide variación patrimonial, las vistas Salidas y Performance miden cierres. Event Risk conserva la falta de productor tras el retiro de GDELT. |
| Analítica. Performance, Salidas, Históricos, Contrafácticos y Cierre diario. | Los cierres de la rueda, el journal y Performance concilian por moneda y ventana. Las velas son muestras y publican minutos faltantes. BKNG muestra HOLD y el detalle acredita observación sin evaluación agresiva por IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY. Cierre diario identifica el release histórico propietario. Rendimiento compara períodos completos y declara los campos sin IPC o valuación de cierre. |
| Sistema. Workers, Integraciones, Scheduler, Backups y M0–M11. | El supervisor seguía RUNNING y Lector/Scalping esperaban mercado. IOL Mercado tiene reloj 16:59:44 ART; Auth se comprueba con el dueño del Gateway por separado. La campaña de las 18:23 pertenece al #273, los detalles M0/M1 muestran por separado mediciones del #275. Backups y restore siguen suspendidos por política. M11 y las rutas de dinero real figuran bloqueados. |

La comprobación integral del siguiente release exige recibo físico, cuenta PAPER conciliada y corroborar cinco eventos NAV_APPLIED/SETTLED por identidad y fecha. En la apertura posterior se comparan T−10, selección, cupo y EXIT con recibos de la propia rueda.

## Respuestas con una muestra provisional y un NAV final

[Deploy V2 #276](https://github.com/mbalbo2023/Porota-trading/actions/runs/48919913916/artifacts/16594050076) quedó validado a las 23:45:48 ART del 11/12. Los asientos de PCOMAGB, PRCPPEB y PRFAHOB aplicaron los valores 463,091049, 174,348994 y 917,649649. [Contenido autenticado y ledger](https://github.com/mbalbo2023/Porota-trading/actions/runs/48920014665/artifacts/16593815376).

IOLCAMA e IOLPORA dejaron un rechazo DAILY_BARS exacto para el 11/12 a las 23:41:46–47 ART. Cada respuesta REST contenía dos valores distintos y dos relojes válidos para esa fecha. La fila intradiaria activó FCI_DAILY_NAV_PROVENANCE_INVALID. La consulta histórica IOL del mismo día identifica el cierre en ambos a las 19:00:23 ART. IOLCAMA 12,830271 e IOLPORA 1,412787. [Diagnóstico nativo](https://github.com/mbalbo2023/Porota-trading/actions/runs/48921285078/artifacts/16594185406).

La corrección complementaria filtra las muestras previas al piso de publicación cuando la respuesta de fecha exacta también contiene una observación de cierre. Conserva el digest de toda la respuesta, los relojes descartados y el conteo separado. Dos valores distintos con relojes de cierre mantienen el rechazo. Para una obligación PAPER el colector exige un reloj nativo de cierre incluso si la recepción ocurre al día siguiente. Una respuesta que sólo contiene una muestra intradiaria conserva la obligación pendiente. El rechazo del normalizador anterior puede reintentarse una vez mediante el Gateway con la regla nueva y el mismo presupuesto.

El traspaso de tenencias PAPER ya valuadas exige reconstruir la cadena y el importe original, comprobar que la marca es de la misma sesión y que el tiempo reservado para desplegar termina antes del primer rescate posible. El recibo cuenta por separado las suscripciones sin precio y las tenencias ya liquidadas. Las regresiones verifican apertura, cuotaparte exacta, idempotencia, duplicados de cierre y rechazo de un traspaso al alcanzar la ventana operativa.

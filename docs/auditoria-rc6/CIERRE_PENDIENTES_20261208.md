# RC6 · corrección integral de pendientes del 8/12

## Alcance y evidencia anterior

Orden vigente: resolver los hallazgos de esta conversación y de continuidad,
incluido FCI, integrar un candidato y promover el mismo artefacto una vez por
Deploy V2. PAPER/SHADOW, `real_orders_sent=0`, sin órdenes reales, rollback,
supervisores nuevos, tareas programadas nuevas ni cambios de PPI Watch.

Base de código: `2c633aab9333879f0d6a808eaaf8b857aee1a843`. El
[Deploy #252](https://github.com/mbalbo2023/Porota-trading/actions/runs/48120139917)
acreditó su instalación, 76 unidades observadas, 53 rutas y 295 detalles;
no acreditó apertura de FCI ni una rueda del 9/12. Su
[censo FCI #113](https://github.com/mbalbo2023/Porota-trading/actions/runs/48123889937)
demostró un caché del 4/12 sin `fci_asset_references` válido. Se reutiliza el
[punto de partida](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7521644140),
la evidencia del #251 y los recibos posteriores; no se atribuyen al nuevo SHA.

Estado de este documento al integrar: **DESARROLLADO**. SHA, PR, artefacto,
resultado de promoción y comprobación de DB se publican en el cierre de #1093.
Un resultado sintético indicado aquí no es una operación de rueda.

## ERROR → RCA → FIX → GUARD → prueba

| Pedido / error | RCA comprobable en la base | Corrección y defensa | Prueba / comprobación exigida |
|---|---|---|---|
| P1. FCI continúa bloqueado por inventario e historia | El colector y el Gateway subordinaban las lecturas diarias de fondos a la ventana spot; el último archivo tampoco tenía el mapa que exigía el lector. | Obligación diaria por fondo antes de OAuth; misma rotación y cuota del Gateway, rama exclusiva de identidad/NAV fuera de spot. Conserva el NAV fechado si un GET devuelve cero barras. Fallos de cuota compartida se difieren al siguiente tick; no se convierten en invalidez del fondo durante una hora. | `test_rc6_iol_native_fund_history`, `test_rc6_fund_refresh_wiring`; comprobar mapa, fecha NAV, primera recepción y última consulta en el archivo del Droplet. |
| P2. FCI PAPER sin camino de entrada/liquidación utilizable | El tick exigía mandato, autoridad de liquidación y rescate Ed25519; no existía productor nativo de esos archivos. Era una dependencia de implementación, no un requisito de la API de mercado. | Modelo nativo PAPER V2 con identidad IOL, NAV causal y plazo de rescate publicado para el símbolo/moneda. Conserva el camino externo V1 cuando está presente. Riesgo y obligaciones comunes; débito y unidades bajo bloqueo; NAV posterior, rescate y pago idempotentes. Supuestos de mínimos, costos y corte se publican como modelo, sin fabricar documentos de una cuenta real. | `test_rc6_fund_native_paper` recorre el rearmado real, entrada, valuación, rescate, reinicio y caja. Replay obligatorio UID0 del namespace rootless, sin red ni montajes operativos, con ejecutadas=recogidas y cero skips. |
| P3. Aprendizaje sin cierre posterior al deploy | Las nuevas tablas/materializadores no tenían una publicación sobre la fuente nativa después de instalar #252. Un feriado usaba la fecha civil en lugar del último cierre terminado. | Inicialización normal de esquema y materialización del último cierre auditado durante la promoción; nuevo `known_at` real. Lectura WAL acotada y sidecar propio, sin copiar la DB. | `test_rc6_counterfactual_close`, `test_rc6_learning_release_refresh`; recibo con sesión, decisiones, revisión y manifiesto. |
| P3. Noviembre, retorno e inflación sin valores acreditados | Faltaban valuaciones históricas comprobables y conexión entre el refresco macro y el lector mensual. No se puede obtener retorno dividiendo el P&L por una caja elegida arbitrariamente. | Reconstruir marcas previas sólo si capital, fills, cobros pendientes, ausencia de exposición/márgenes y límites del ledger concilian. Mostrar el rechazo concreto cuando no alcanzan. Importar versiones IPC recibidas por el refresco financiero existente, también con caché, conservando `known_at` y correcciones. | `test_rc6_monthly_learning`, `test_rc6_monthly_macro_publication`; contrastar neto realizado y retorno de patrimonio por separado. IPC no publicado sigue sin dato. |
| P4. Bonos/ON/Letras bloqueados por adaptadores | La ejecución PAPER pedía pines externos sin productor, incluso disponiendo de observación y cronograma fechados. Letras no estaba incluida en el despachador de deuda completo. | Adaptador intradiario nativo versionado; identidad, escala VN, moneda y cronograma explícitos. Mantiene Book1 → ACK → primer Book2, costos y liquidación. No acredita pagos futuros desde un fixing. Letras comparte el recorrido sin ocultar faltantes del contrato. | `test_rc6_native_fixed_income_paper_model` abre y cierra las tres familias con reinicio; regresiones del ledger/reducer, estrategia y autoridad de venta. |
| P4. Cauciones y mínimos inconsistentes | El consumidor requería un publicador firmado ausente. El cálculo SHADOW también aplicaba un piso PPI a una oferta IOL con mínimo distinto. | Modelo PAPER de la referencia IOL recibida y sus términos, con reloj HTTP distinguido del reloj nativo no disponible. Relee y reserva bajo bloqueo; respeta mínimo de la oferta, interés ACT/365 y costos modelados, con fuentes y supuestos visibles. | `test_rc6_native_caucion_paper_model` prueba principal pequeño y completo, worker normal, reinicio y vencimiento; regresiones de book, allocator y ledger. |
| P4. ETF, opciones, futuros y resto de familias | No es correcto deducir que todo el catálogo es ejecutable. Algunas series carecen de escala/contrato y el acceso IOL spot no es una fuente de futuros A3. | Conservar la ruta nativa disponible y publicar primer faltante por variante. Ejercitar escenarios y ciclos causales por familia. No sustituir una identidad ambigua ni una fuente ausente con valores inventados. | Matriz [por familia](FAMILIAS_ESPECIALIZADAS_20261208.md), replay y censo de fuentes del release. |
| P5. M0–M11 antiguos e inconsistentes entre rutas | El mantenimiento publicaba un compacto técnico actual que el lector no consumía; el browser comprobaba presencia sin cotejar todos los valores. | Consumir compacto sólo del mismo release, fecha ART e instalación; presentar criterios técnicos actuales y campaña histórica por separado. Comparar ambas rutas y origen instalado, con generación, denominador, faltantes/extras y clocks. M10/M11 continúan sujetos a su política. | Pruebas de proyección/dynamic/postclose y Playwright semántico contra fuente del túnel privado. Un refresco técnico del 8/12 no reescribe una campaña del 4/12. |
| Históricos / señales y cierre IOL | Se conservaba historia local SAMPLED, pero no había productor del recibo diario nativo IOL. El consumidor rechazaba IOL incondicionalmente. | Captura diaria nativa acotada por símbolo/mercado, con identidad observada y reloj de recepción; recibo de cohorte y cobertura en el proceso de cierre existente. Sigue separada de SAMPLED y no inventa plazo ni calidad oficial BYMA. | Gateway y contrato postcierre: mismo recibo/dataset/sesión, hash, cobertura y causalidad; no acreditar una barra nunca recibida. |
| Cierre e hitos antes de que existiera su fuente | El timer publicaba a las 18:08, pero el propio contrato de fuente no admitía un intento hasta las 18:15. El horario de publicación también se usaba indirectamente como cierre financiero. | Mover el mismo timer a piso de fuente + ocho minutos (18:23 desde noviembre, 17:23 antes), mediante drop-in exacto del instalador de Actions. Mantener marcas financieras en el cierre de mercado 18:00/17:00, sin moverlas quince minutos al corregir el reporte. | Contratos de fase, instalador idempotente sobre servicio rootless existente, calendario efectivo de systemd y recibos del mismo release. |
| P6. Errores del motor atribuidos a IOL | Un `try` abarcaba fuente, decisión y broker; la clasificación genérica llamaba a todo `IOL_MARKET_OBSERVATION_FAILED`. | Evento estructurado `SCANNER_FAILURE` junto al evento legado en la misma transacción; fase, clase/módulo/código seguros, identidad, clock y SHA. Sin texto privado de la excepción ni cambios de admisión. | `test_rc6_scanner_failure_attribution`: fallo de fuente, SQLite, evaluación y postcommit; no duplicar fills ni perder su causa. |
| P7. Auditoría limitada a cuatro fechas | Se habían conciliado 1–4/12, pero no se había publicado el universo anterior preservado. | Censo nativo completo acotado y fichas por posición, fills y parciales; agrupar todas las fechas retenidas y explicar qué entrada/manejo/salida permiten evaluar los registros originales. Declarar los inputs no conservados y el límite de optimalidad. | Reporte retrospectivo persistente, hash y denominadores contra los ledgers; no usar un tail como población completa. |
| P8. Contadores scalping y comparación económica | Los registros de ciclo y candidatos son etapas diferentes; una excepción SQLite posterior a evaluaciones podía publicar cero para un ciclo parcial. El rango histórico y una bonificación simulada no prueban una ganancia futura. | Conservar claves efectivamente evaluadas y atribuir la fase incompleta. Conciliar etapas por cinco campos y reloj; comparar escenarios de costo sobre las mismas muestras y cantidades declaradas. No cambiar umbrales para forzar actividad. | Prueba de error posterior a evaluaciones persistidas y reporte retrospectivo de cobertura; escenario SHADOW sin autoridad de entrada. |

## Requerimientos anteriores que se conservan

- **Performance, Salidas y Anual.** Performance usa resultado realizado por
  cierre/período; Salidas explica cada ejecución y remanente. La primera apertura
  de una cohorte no es el último dato del sistema. El menú principal elimina la
  vista anual confusa, y Aprendizaje contiene tarjetas mensuales desde noviembre,
  win rate con muestra, neto, costos, retorno e inflación cuando hay fuente.
- **Contrafácticos.** Comparación simple factual/agresivo/conservador con reloj,
  identidad, revisión, motivo y ausencia explícita cuando faltan inputs.
  Conservador tiene política independiente; ninguna columna es autoridad real.
- **Caja y patrimonio.** El #252 concilió ARS 315.363,2885 de doce ventas T+1 del
  4/12 por cobrar. Se muestra caja disponible + cobros + exposición en su moneda,
  sin computar ese principal como ganancia. La fecha esperada 9/12 y la
  disponibilidad conservadora del modelo desde 10/12 00:00 ART son distintas.
- **Max Hold y fin de rueda.** El evento de salida conserva causa ORIGINAL y
  evaluación LATEST. Para 1–4/12 hubo 21 posiciones y 59 fills, neto
  −ARS 9.987,3283: 11 stops, 8 EOD, 1 take-profit y 1 Max Hold. No existe prueba
  de que todos esos cierres fueran óptimos; una ganancia bruta inferior a los
  costos tampoco acredita edge. Los huecos originales no se rellenan con datos
  conocidos después.
- **Infraestructura y horarios.** Se reutilizan los censos de #251/#252 y los
  procesos existentes; cada ampliación de lecturas distingue referencia diaria,
  mercado de su familia y fase de sesión. No se incorpora monitoreo de rueda
  fuera de hora ni un supervisor adicional.

## Cierre y límites físicos

La promoción exige ejecutar los productores instalados y guarda un recibo
`release_evidence`, además de inventario, replay de la imagen y Playwright.
Un CLI que termina en cero, un merge y un cuadro visible no bastan.

La lectura de NAV distingue su fecha nativa del calendario de liquidación:
una barra publicada por IOL el 7/12 no se descarta sólo porque BYMA no liquide
ese día. El calendario conservador del modelo y el plazo de rescate quedan
identificados aparte. La actualización diaria de fondos no depende de CAFCI
para reconocer una identidad nativa IOL.

Los valores que sólo puede generar la rueda del 9/12 se conservan como evidencia
futura: T−10 de ese día, latencia en mercado abierto y decisiones/cierres de esa
sesión. No se publican hoy como medidos. La disponibilidad de una fuente externa,
la publicación de IPC y un primer cruce histórico nunca conservado tampoco se
pueden corregir fabricando registros. El cierre de #1093 distingue esos límites
de cualquier defecto de código que siga sin corregir.

## Escape de contrato detectado antes de instalar: Promote #253

El [Promote #253](https://github.com/mbalbo2023/Porota-trading/actions/runs/48151568151)
rechazó el candidato `315b1884b56a9f4fc73b3f0758ff1dd25ba975d2` en
`IOL_UNIT_PREFLIGHT / IOL_POSTCLOSE_ROOTLESS_SERVICE_UNVERIFIED`, antes de
staging o instalación. Recibo 16210353320, ZIP SHA256
`c32cc59137ab6b777cab82481d89e482809909d2df6488b523d091ebed8e69da`.

**RCA.** El escritor canónico `SchedulerPlan.fragment()` preserva un servicio
raíz/vacío y usa `runuser` para ejecutar el despachador como la cuenta sin
privilegios; también admite el perfil directo de esa cuenta. El nuevo lector
M3 sólo modelaba este último. Su fixture de CI no se construyó con el escritor
real, y agregó un nombre obligatorio de drop-in que el bootstrap no impone.
Los censos anteriores acreditan un despachador y un drop-in, pero no exportan
el argv literal; ese detalle físico no se infiere de la clase del comando.

**Fix y defensa.** Verificar los perfiles exactos producidos por el bootstrap,
con ruta/custodia, User/Group, directorio y argv completo; preservar el servicio
y aplicar únicamente el timer revisado. Para los drop-ins existentes, usar
las mismas restricciones de custodia, comando y dependencias del escritor.
La regresión debe construir el fragmento con `SchedulerPlan.fragment()` y
rechazar argumentos extra, identidad incorrecta y overrides de ExecStart.
Los rechazos conservan en Actions únicamente predicados booleanos de una
lista cerrada, sin copiar argv, entorno, stderr o valores privados.

El fallo del preflight no acredita una instalación nueva ni invalida los
resultados FCI del artefacto anterior: impide promover ese paquete. La
corrección genera un candidato/artefacto nuevo y exige el mismo postflight
físico y visual. El resultado final se publica en #1093 con coordenadas
exactas, sin atribuir evidencia del #252 a un SHA nuevo.

La revisión independiente agregó una defensa contra otro falso rechazo: el
control posterior del servicio compara su configuración y los bytes de los
archivos, no `ActiveState` ni los PID/tiempos/códigos transitorios que systemd
incluye en ExecStart. Una activación legítima no modifica el contrato. La
regresión acepta ese cambio de estado y sigue rechazando drift de configuración.
El recibo publica el perfil exacto observado sin exportar el comando completo.

## Evidencia física del ejecutor de salida FI nativo

El probe leía `runtime-health.json.fixed_income_sale`, pero su clasificador
conservaba el objeto sólo si se solicitaba el modelo histórico PPI. Ese flag
no representa el nuevo modelo nativo IOL. El postflight ahora contrasta el
modelo IOL esperado del release con el estado del signer, su PID del child
EXIT y hashes públicos de política/release/clave. Exporta únicamente campos
tipados permitidos, sin claves privadas ni texto libre de errores. Mantiene
las verificaciones del camino PPI. Este recibo acredita el signer instalado,
no la disponibilidad de fuente, VN, flujo ni entrada de un instrumento.

## Comparador de timers IOL: configuración frente a próximo vencimiento

La revisión extendida encontró el mismo tipo de falso veto en los timers IOL:
`TimersCalendar` y `TimersMonotonic` incluyen el próximo vencimiento dinámico
además de las reglas. Comparar sus strings completos puede rechazar un rearme
legítimo entre dos lecturas. Es un defecto demostrado del comparador; los
censos normalizados no prueban que haya causado un incidente concreto hoy.
La [API oficial de systemd](https://www.freedesktop.org/software/systemd/man/255/org.freedesktop.systemd1.html)
describe ambos componentes.

La defensa sella reglas/offsets y hashes de fragmento/drop-ins con custodia,
conservando identidad, trigger y estado operativo. Excluye sólo el próximo
vencimiento. Las regresiones usan representaciones reales con cambios de
`next_elapse` y siguen rechazando cambios de calendario, offset o bytes. No
se modifica la configuración ni el horario de los timers IOL.

El lector conserva todas las líneas repetidas de `TimersCalendar` y
`TimersMonotonic` que imprime systemctl, para no perder la primera regla de
las dos configuradas. Rechaza duplicados de propiedades escalares. Una
prueba con la salida multilineal literal recorre el parser y verifica los
dos calendarios y los dos offsets, además del rechazo de User duplicado.

## Promote 254: propiedad vectorial vacía omitida por systemctl

[Promote 254](https://github.com/mbalbo2023/Porota-trading/actions/runs/48160360470)
se bloqueó antes de staging/instalación con `IOL_TIMER_DECLARATION_UNVERIFIED`.
La causa quedó demostrada por el [censo READ_ONLY 114](https://github.com/mbalbo2023/Porota-trading/actions/runs/48162691703):
2076 bytes de stdout literal de tres timers, con/sin `--all`, cero consultas
a proveedores, cero escrituras de DB, guard bloqueado y contador nativo cero
antes/después. Artefacto 16217736475, ZIP SHA256
`e61b3eb438ad02e8690ee8b3dafbc5fb80ea15ea85ca5c4b70e0b179099a4aa2`.

**RCA.** systemctl omite por completo `TimersMonotonic` cuando ese vector
no tiene reglas, incluso con `--all`. Así ocurre en los timers collector y
poscierre observados. El normalizador pasaba `None` para una clave omitida y
la rechazaba como formato inválido. Las pruebas anteriores cubrían vector
con elementos o string vacío, pero no una clave ausente en stdout físico.
El fallo no prueba una mala configuración de los timers.

**Fix y guard.** Sólo la ausencia de una de las dos propiedades vectoriales
se normaliza a cero reglas. Un valor presente malformado sigue rechazado.
Se preservan custodia, identidad y hashes de fragmentos/drop-ins, cada regla
de Calendar/Monotonic y las defensas contra drift. La captura literal se
conserva en `tests/fixtures/rc6_systemd_timer_wire_20261208.json`, con su run,
artefacto y digest. La regresión recorre properties→timer_configuration en
los tres timers y ambos modos, valida omisión legítima, reloj que avanza,
regla eliminada y valor presente inválido. No modifica horarios ni servicios.

Lección: un adaptador del plano de control debe probar stdout físico con
propiedades repetidas y omitidas. La representación de un vector vacío en
la CLI no se puede deducir de su tipo D-Bus ni de fixtures con claves completas.
El nuevo candidato requiere artefacto propio y validación física; los
recibos de 253/254 no acreditan instalaciones.

## Postflight 255/256 y continuación verificada del mismo ciclo

El [Promote 256](https://github.com/mbalbo2023/Porota-trading/actions/runs/48178176454)
instaló fuente `03626fdc10a53be40aa2d5292617853b7f52ad06`, árbol
`003fede3756f8fb52e2fda71ee0d8f1ac4a953ce`, producto
`747303f20945d9d87723e95e4714540b3850a902` e imagen
`sha256:12b4a900b9da7e267131a0e7ae326915ab022c8fd51c15d1a0a17ddb4b1a3afe`.
El paquete pasó 10.238 pruebas y 818 replays aislados. El host quedó
VALIDADO_RUNTIME y Playwright abrió 53 rutas y 295 detalles, sin errores JS.
Su veredicto integral fue BLOQUEADO: no se convierte ese fallo en éxito ni
se reescribe el recibo original.

| Incidente | RCA demostrado | Fix y defensa del candidato de continuación |
| --- | --- | --- |
| Lock de fuente en 255 | El escritor legado dejaba su archivo propio vacío en 0644, pero el consumidor exigía 0600. | Contrato privado compartido y adopción limitada a ese archivo regular, propio, vacío y sin enlaces extra. Conserva inode y flock. El censo físico 119 acredita 0600, UID1000 e inode3145787, igual al de 115. |
| Veredicto browser en 256 | El recibo real ocupa173567 bytes; el decoder genérico admite131072 y devolvía un objeto vacío. | Contrato browser específico de1MiB compartido por escritor y lector, lectura bounded, JSON estricto, coordenadas y PAPER0 obligatorios; errores explícitos y escritura atómica. El límite genérico del host no cambia. |
| M0/M1 técnicos sin resultados | El productor omitía pasar las observaciones medidas al evaluador. Además elegía generated_at antes de la evaluación y podía publicar evidencia cuyo evaluated_at era posterior. | Leer heartbeat y hechos antes del corte, pasar runtime/observer/now explícitos y publicar después de evaluar. No renueva una campaña ni transforma evidencia vieja en observación actual. |
| Historial nativo FCI/EOD | El parser sólo admitía timestamp+datetime consciente de zona. La respuesta primaria conectada observada usa time Unix+date. En 256 sólo1de5 series EOD y ningún fondo con NAV y plazo conjuntos quedaron acreditados. | Adaptador compartido de los dos perfiles con alias, fecha ART, identidad, ventana y causalidad exactos. FCI admite NAV positivo con OHLC cero; EOD mantiene OHLCV completo. Diagnóstico saneado por el mismo Gateway y cuota. Reintento único de negativos de normalización de un parser anterior; 404 y cuota conservan sus controles. |
| Auditoría Scalping truncada | El prefijo de50000 candidatos consumía el presupuesto antes de leer ciclos. Reiniciar repetía ese prefijo y presentaba enlace no evaluado como filas sin vínculo. | Progreso durable en el SQLite de aprendizaje, ciclos primero, roster/corte congelados y cursor por PK. Tramos de50000filas/5s dentro de45s, denominadores exactos, ambigüedad explícita y detalle acotado. Nunca atribuye un candidato a un fill ni declara oportunidades perdidas sin prueba. |
| Retorno mensual sin patrimonio verificable | La reconstrucción rechazaba cualquier caución anterior al corte, incluidas seis MATURED ya liquidadas en octubre. | Probar por fecha el ciclo, costos y caja de cauciones nativas vencidas; conservar HOLD ante posición abierta, recibo inválido u otra autoridad de caja sin prueba. No sustituir retorno patrimonial por PnL/semilla. |
| ETF local sin camino PAPER | Los componentes de costos MERV quedaban siempre None, por lo que el binding no podía aprobar ninguna simulación. | Modelo explícito y versionado para identidad local exacta MERV/BYMA/ARS/T0–T1. Fuentes públicas y supuestos del simulador separados, sin extrapolar a ETF extranjero ni certificar tarifa de cuenta. El corte del modelo es su creación real de hoy; no se aplica retrospectivamente. |
| FI fuera del scanner regular | La consulta permitía recertificar plazo pendiente de PPI sólo para equity; ON además quedaba en un wrapper PAUSED derivado de esa dependencia. Los replays con quote directo no recorrían esa exclusión. | Recertificación exacta contra IOL sólo para motivos de plazo reemplazables, con contrato nominal válido. Pausa humana, identidad ambigua, flujo/costos/riesgo y fuente ausente conservan sus guards. La regresión debe comenzar en el catálogo normal y pasar por scanner y admisión. |
| Unidad FI descartada | El adaptador eliminaba units_per_lot nativo y la estrategia lo sustituía por su supuesto estático, haciendo inalcanzable un guard existente de contradicción. | El recibo conserva el campo publicado con hash; el scanner y el escritor final de Book2 firmado lo contrastan con el contrato congelado. AL30 nativo100 es compatible; un cambio conocido a1 se rechaza. Ausencia legada permanece modelada y no se completa como observación. |

Los reportes P7/P8 se conectan también al productor poscierre existente. No
deben depender de otro deploy para actualizarse tras la rueda siguiente.
El mismo corte y los límites de lectura/publicación se conservan, sin agregar
timers, workers o supervisores. La seguridad PAPER contradictoria bloquea el
productor; un reporte parcial no se presenta como completado.

La retención P8 conserva resúmenes, agregados, manifiestos y hashes históricos,
pero no replica sin límite las claves de cada cohorte. Un journal distingue
PREPARED de publicación durable; sólo después de fsync/replace/fsync del
directorio se compactan las cuatro tablas de trabajo obsoletas. Mientras una
cohorte avanza quedan current y el último DONE publicado; al completar queda
sólo current. Reanudar entre releases exige mismo algoritmo, hash del módulo,
dataset, device e inode. Un fallo revierte la compactación y reintenta la
misma cohorte; nunca borra fuente, ledger ni tablas contrafácticas.

El panel de fuentes por familia etiqueta sus brechas como históricas, para no
confundir el registro del4/12 con bloqueos actuales. La falta de feed intradiario
A3 no acredita falta de acceso de la cuenta: FUTUROS conserva su motor SHADOW y
pruebas de margen/salida, pero el release IOL no tiene libro/margen nativos A3
integrados que permitan declararlo READY. No se reutiliza un Book PPI a través
del cambio de proveedor ni se fabrican cotizaciones.

La integración local final ejecutó543pruebas,0fallos/errores/omitidas. Incluye
las16PAPER nativas FCI obligatorias en namespace UID0, las tres familias FI
por catálogo/scanner regular con parcial/reinicio/Book2, MERV sin sobrescribir
costos desde tests, mensual, P8, productores diarios y consumidores del host.
Revisiones independientes: FI39nuevas+11compatibilidad, MERV43, mensual35,
retenciónP8 36 y conexión poscierre12, todas PASS. Son conjuntos solapados,
no una suma de casos únicos. Los ensayos ampliados que importan ppi_client
registraron seis errores por ausencia local de esa dependencia; no se declaran
verdes ni se deseleccionan para el paquete. La imagen canónica de Predeploy
con requirements.lock debe ejecutar la suite completa y el IPC autorizado.

La compatibilidad de barras está DESARROLLADA y probada con respuestas
primarias conectadas, no con el cuerpo HTTP crudo del Droplet. La causa exacta
del rechazo físico y su corrección sólo se acreditan con el próximo recibo
real: debe mostrar por símbolo NAV y plazo juntos, y cobertura EOD obligatoria.
Sumar fondos con NAV por un lado y fondos con plazo por otro no prueba readiness.
Los nuevos fixes de browser, hitos, barras, Scalping, retorno y ETF requieren
un único candidato y postflight propios antes de llamarlos DESPLEGADOS.

El [censo119](https://github.com/mbalbo2023/Porota-trading/actions/runs/48187850622)
es sólo metadatos del lock, sin abrirlo ni alterar permisos: artefacto16228734701,
ZIP SHA256 `a4eeb28ffdfac1008670edd0e4b24d59168d9e44e08c257c991669a703b70903`.
El [censo118](https://github.com/mbalbo2023/Porota-trading/actions/runs/48185924666)
acredita ARS592901.5413 disponibles +315363.2885 por cobrar =908264.8298 de
patrimonio, exposición0 y delta0.0000. Las tarjetas mensuales revisadas existen:
noviembre1cierre/+217.6360 netos/costos422.52; diciembre parcial21cierres,
5ganadores/16perdedores/−9987.3283 netos/costos6789.26. El recibo conserva
return_state=NO_VERIFICADO hasta conciliar las marcas de cada período.
Su artefacto es16228498046, ZIP SHA256
`9ea2f79303974d7119565fb2eafd0726dcbeea2093e6350d6af87feb07a2655b`.

El [censo120](https://github.com/mbalbo2023/Porota-trading/actions/runs/48189900733)
exportó las tres ventanas históricas reales, las seis cauciones y la anulación
SUPV. Artefacto16231456137, ZIP SHA256
`99a3b292cc9dba09688c005cce15b1eb08d27bfdc23c7d1721529112ea44fadd`.
Los primeros cuerpos retenidos son656009 (30/10),897073 (30/11) y954769 (4/12):
patrimonios918034.5221,918252.1581 y908264.8298ARS. Todos tienen exposición,
interés devengado y principal de caución cero; los seis contratos aportan
1985.19ARS netos ya liquidados en cada corte. No hay otro lifecycle, evento
de familia, asiento FI ni posición futura retenidos. La anulación conserva
BUY y evento originales, queda OPEN un microsegundo antes de su fecha y
VOID_ZERO_CASH después, sin venta ficticia. El fix mensual reutiliza esa
prueba nativa, conserva su hash y nunca le atribuye ganancia.

Los cocientes patrimoniales de esas bases son +0.023706733762272751% para
noviembre y −1.087645502588881963% para diciembre hasta4/12. No son una
publicación nueva del productor instalado en256. El próximo postflight debe
acreditar la reconstrucción íntegra y los importes visibles del mismo período.
El IPC de noviembre sigue sin publicarse; REM es estimación y el período
parcial de diciembre no es comparable con la inflación de todo el mes.

## Auditoría PAPER completa publicada

La [auditoría por instrumento y su índice](https://github.com/mbalbo2023/Porota-trading/issues/1093#issuecomment-7534416651)
reconstruye160posiciones,365fills y706intentos retenidos en51sesiones del31/8
al4/12, con cero posiciones sin conciliar. Cada ID aparece exactamente una
vez en los casos:159cierres de mercado y1cancelación administrativa.
Se preservan23posiciones con ventas parciales y205fillsSELL.

94cierres EOD y13MaxHold representan67.30% de los159cierres de mercado.
Eso describe la distribución, no prueba que las salidas hayan sido óptimas.
ARS151cierres: bruto−33365.3302, costos60355.03 y neto−93720.3602,26ganadores.
USD_MEP8cierres: neto−5.5479 y costos3.37; no se mezclan monedas.
Las seis cauciones aportan +1985.19ARS netos, lo que concilia con el realizado
ARS−91735.1702 del patrimonio actual. No equivale a retorno mensual.

Se documentaron dos EOD que cruzaron20→21/10 (SUPV/BMA), sin libro archivado
que pruebe la causa;13MaxHold con horizonte histórico de aproximadamente3h
en agosto y6h después. Todos los160casos tienen gates mutables previos al BUY,
pero no se conservaron exportaciones atómicas de admisión ni evaluaciones
ORIGINAL de salida para ellos. Sólo seis primeros triggers tienen el reloj
causal y bid archivados necesarios. Seis filas del31/8 conservan
economics.passed=false; no se presentan como dato ausente.

La revisión financiera reprodujo los159brutos con cantidades, precios y
multiplicadores de los SELL reales. No halló un error demostrado de signo o
unidad. La relación estática objetivo/stop/costos no es expectativa estadística
ni edge fuera de muestra. No corresponde optimizar retrospectivamente los
parámetros sólo porque una alternativa habría ganado más después.

## Promote 257 y evidencia de la causa física

El 8/12 a las 21:58 ART, [Promote 257](https://github.com/mbalbo2023/Porota-trading/actions/runs/48199859822)
instaló la fuente `7c9a55e5e9a36e495b2b4b250613a4512fd9735f`. El
[recibo físico](https://github.com/mbalbo2023/Porota-trading/actions/runs/48199859822/artifacts/16237345299)
acredita instalación, salud inicial, signer FI `ACTIVE_PAPER` y 900 replays
aislados en 20 dominios. Conservó la DB dev64769/inode789823, modo
`PRODUCTION_PAPER / SIMULATION`, guard `BLOCKED` y `real_orders_sent=0`.
El ZIP verificado tiene SHA256
`9313b1aa452c15ade872af0169b4667a96d2a6da76d1319ab6c904ca4c061ccb`.

El workflow quedó **BLOQUEADO** antes de Playwright con
`LEARNING_RELEASE_REFRESH_INCOMPLETE`. El
[censo 123](https://github.com/mbalbo2023/Porota-trading/actions/runs/48203317728)
encontró el reporte P7 del corte instalado en `NO_VERIFICADO` por
`RETROSPECTIVE_QUERY_TIME_BUDGET`. Ese estado hace fallar el refresh.
El relay descartó el motivo del productor y dejó sólo el código global.
Artefacto 16237367775, ZIP SHA256
`e11c503952c41814b256a9eaace6cbd0c6cbb1f07177ee4d9a69662f94abbc0f`.

El mismo censo encontró 21 identidades FCI nativas. Hubo 18 rechazos del
histórico, dos consultas vacías y una serie con NAV. Las 18 muestras
rechazadas tenían `timestamp` y `datetime` compatibles en la primera
barra. Dieciséis rechazaron fecha duplicada o fuera de ventana y dos
devolvieron 14 filas para diez fechas. En EOD, el guard de cardinalidad
rechazó dos barras de GGAL, PAMP y SUPV y tres de YPFD antes de evaluar
la fecha. BMA conservó su captura válida. AL30 y AL35 mostraron el
mismo rechazo en la cohorte de referencia.

La [especificación REST de IOL](https://developers.iolinversiones.com/api/llms)
describe una barra diaria y los campos `timestamp` y `datetime`.
La consulta primaria conectada para 28/11–7/12 devolvió cinco barras
para IOLCAMA y ADBARFA, y la del 4/12 devolvió una para GGAL y YPFD.
Los conteos distintos del Droplet se acreditan por su diagnóstico
tipado. Se conserva la incertidumbre sobre el contenido económico de
las filas adicionales. La aceptación exige NAV y plazo coincidentes por
fondo y una barra EOD inequívoca para las cinco series obligatorias.

P8 publicó un corte completo de **100.201 filas**, con 99.332 candidatos y
869 ciclos. La partición contabiliza cada candidato. Los 869 ciclos
carecen del reloj o las claves explícitas necesarias para vincularlos.
El resultado acredita cobertura del histórico retenido y conserva el
límite de atribución causal. El censo del journal comprueba por separado
los hashes publicados y las tablas de trabajo.

El [censo 122](https://github.com/mbalbo2023/Porota-trading/actions/runs/48202452826)
confirmó la publicación de las revisiones 2 del 8/12 a las 22:03:41 ART.
El código instalado concilió las marcas de ambos meses con seis cauciones
maduras y la anulación SUPV de efecto cero. El
[censo 124](https://github.com/mbalbo2023/Porota-trading/actions/runs/48204593001)
comparó el SQL con el dashboard autenticado en escritorio y tablet.
Coincidieron los valores, las muestras, los cortes y el estado de
reconstrucción. Noviembre obtuvo +0,0237067338% con un cierre y muestra
REM de 1,8%, equivalente a −1,7448853303% real estimado. Diciembre parcial
hasta el 4/12 obtuvo −1,0876455026% y conserva la separación del REM del
mes completo. El IPC observado sigue sin publicarse.

Los dos recibos del contraste son 16237616274 (SQL, ZIP SHA256
`68b81f5d7f50d05ddb7a3cc8f3e0fce0e6d84debaf5c6b777fd61cc57d4ec9a2`)
y 16238105211 (Playwright, ZIP SHA256
`f6ca9093610226ecc751455ee0bf6952d8033c0f8d6dbd005c3defbae02a3ac5`).
La comparación vinculó el hash del SQL a la evidencia visual y registró
dos GET, cero errores JS y cero consultas a proveedores. El resto de las
rutas y los hitos del 257 conservan su estado de validación pendiente.

### Corrección de la causa y defensas

- **P7.** La reconstrucción canónica del cuerpo de fallo, con la misma
  identidad, corte y tablas completadas, coincide con el SHA256 físico
  `8b325a58f138a48c72fbf7fa082afe44e739b6a446ce8a10a7331a1548ae7c37`.
  Alcanzó 160 posiciones y 365 fills y se detuvo durante la lectura de
  `paper_decisions`. El arranque normal crea un índice parcial para las
  intenciones BUY y SELL de PAPER. El lector utiliza ese índice en
  SQLite de solo lectura, conserva el presupuesto de cinco segundos y
  registra la fase exacta de un fallo. La regresión compara la lectura
  anterior y el índice con 117.534 decisiones y 706 intenciones.
  Una evaluación económica registrada en `false` queda visible como
  rechazo del gate. Dos evaluaciones contradictorias quedan identificadas.
- **FCI y EOD.** El parser v3 separa cantidad de filas de cantidad de fechas.
  Valida identidad y reloj de cada fila, selecciona la ventana exacta ART
  y conserva el hash de la respuesta completa. Sólo agrupa NAV u OHLCV
  económicamente idénticos. Guarda los relojes del grupo y la cantidad de
  filas de borde excluidas. Una contradicción mantiene el HOLD y deja
  diagnóstico por fecha sin valores del proveedor. La regresión usa datos
  primarios del rango exacto y casos sintéticos para las cardinalidades
  observadas. El cambio reintenta una vez los negativos del parser v2 con
  el dueño y el presupuesto de IOL vigentes.
- **Acreditación FCI.** El recibo del release usa el mismo binding nativo
  del motor PAPER para los fondos ARS con NAV y plazo. Acredita la lectura
  del mismo símbolo, sus relojes y el plazo publicado. El conteo de estos
  fondos se mantiene separado del conteo de NAVs. Esto acredita insumos
  del motor. La admisión de rueda depende de sus propios controles.
- **Postflight y hitos.** El host conserva un resumen tipado del hijo fallido
  con origen, hash, fase, razón y predicados fallidos. El capturador de
  Actions valida los campos antes de adjuntarlos al recibo. El productor
  existente de M0/M1 corre después de FCI/EOD y antes de la auditoría
  histórica, con la identidad de SQLite verificada. Si el aprendizaje falla,
  el cierre integral sigue BLOQUEADO y los hitos conservan su observación
  diaria del release instalado.

### Compatibilidad SHADOW detectada en Predeploy 1474

El [run 48206834233](https://github.com/mbalbo2023/Porota-trading/actions/runs/48206834233)
compiló la imagen y detuvo el candidato antes del artefacto. El replay
aislado reprodujo tres fallos en `test_rc6_shadow_fund_execution.py`.
Dos comprobaciones detectaron la pérdida de escala del NAV publicado
(`173.70` y `1.10`). La tercera esperaba que se rechazaran incluso
los duplicados con el mismo valor.

FCI y EOD conservan la representación publicada en la fila válida
con el reloj de origen más temprano. Sólo se elige esa fila después
de comprobar igualdad exacta del NAV o del OHLCV completo. Se conservan
los relojes de todas las filas equivalentes. Las contradicciones siguen
en HOLD. Las regresiones comprueban compatibilidad del NAV en SHADOW,
estabilidad con orden de filas invertido, escala de origen y precisión
decimal. El run 1474 quedó descartado para promoción.

El [Predeploy 1475](https://github.com/mbalbo2023/Porota-trading/actions/runs/48208786439)
confirmó 900 casos de replay aislado con `AF_UNIX_PEERCRED` y cuatro
rutas HTTP PAPER en 200, con integridad SQLite y órdenes reales
bloqueadas en la prueba funcional. La colección general se detuvo con
`COLLECTION_NODEID_CHAR_LENGTH`. Pytest 9.1.1 incorporaba dos entradas
sobredimensionadas del test del recibo en los ID de caso. Se agregan
identificadores cortos explícitos a los ocho parámetros del test,
con los mismos cuerpos y aserciones. El límite del ejecutor sigue vigente.

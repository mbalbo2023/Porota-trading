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

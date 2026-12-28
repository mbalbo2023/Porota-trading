# RC6 #323 — conciliación SQL/proyección PAPER acotada, read-only

**Estado:** DESARROLLADO y verificado OFFHOST con fixtures, `SOURCE_BRIDGE_HOLD`. Base exacta `f91f437` (tree `b04f052a7c292673a1f74d19eb49238418083d33`). No altera workflow, frontend, producto de mercado, migración, autoridad, credenciales, droplet ni repositorio remoto. Integra sólo mediante el publicador único.

## RCA y defensa permanente

El postflight existente compara las filas y sus diálogos en Chromium y algunas fuentes específicas (por ejemplo, recibo FCI), pero no enumera independientemente los valores del ledger que alimentan las tablas genéricas. La afirmación de paridad DOM no acredita una segunda consulta SQL, ni un mismo corte entre la navegación y esa consulta. El alcance y la ausencia de certificación universal se documentaron en `RC6_323_TRADER_DETAIL_COVERAGE_RCA_20261227.md`. No se atribuye un incidente físico concreto sin su recibo.

Nuevo `scripts/rc6_trader_sql_audit.py`: una transacción SQLite `mode=ro`, `PRAGMA query_only=ON`, presupuesto total de progreso SQL de 5 s. Verifica cardinalidad exacta de observer_state, PAPER y contador entero zero (un contador no cero bloquea). El productivo `Projection` y SELECTs independientes de columnas explícitas comparten esa transacción y reloj; la prueba no consulta ningún provider ni solicita ninguna operación. No exporta valores monetarios, tickers, paper IDs, parámetros de cuenta, filas SQL ni mensajes de excepción. Las discrepancias producen razones/métricas agregadas fijas, y un error/ausencia produce NO_VERIFICADO, nunca un cero supuesto.

Se usa exclusivamente el túnel semántico privado existente de Playwright (kind fijo `trader_sql_audit`, sin argumentos SQL/filtros/rutas públicas), dentro del dashboard del candidato admitido. El recibo prueba el alcance sólo contra el SHA/tree del contenedor; el receptor Actions requiere coordenadas exactas, modo read-only y forma tipada de las pruebas observadas, concilia conteos, rechaza falsos scopes universales y contradicciones. Una observación no obtenida queda explícitamente NO_VERIFICADA aunque no sea una contradicción del gate técnico. Una discrepancia medida de proyección o de aritmética patrimonial bloquea la certificación técnica posterior sin reescribir el resultado físico previo.

## Matriz de cobertura exacta

| Subprueba | Evidencia concreta (no DOM duplicado) | Límites de autoridad |
|---|---|---|
| `open_positions_first_page` | `paper_positions` fuente PRODUCTION_PAPER y estado OPEN: COUNT total y SELECT primeras 10, orden apertura/paper_id, identidad ticker/familia/mercado/moneda/plazo, estrategia, source/status, apertura/cierre, cantidad original >0, precio positivo, costo no negativo. Comparación independiente contra `Projection.positions()`, fuente de `/en-vivo/posiciones`. Contrasta marca y sus dos relojes por paper_id (rechaza múltiples marcas ambiguas). Frescura según política de salida registrada y reloj del corte, no según consulta posterior. | Sin filtros ni otras páginas; no acredita cantidad residual, PnL ejecutable, salida, libro, fills o conciliación económica. Una marca stale puede estar representada correctamente sin dar GO. |
| `latest_currency_balances` | SELECT separado acotado por cada moneda canónica (último id), sin mezclar monedas; comparación de componentes y relojes con `Projection.balances()`, fuente de cartera/riesgo. Recibo `paper_equity_reconciliation` debe referir mismo id; recalcula suma de caja, exposición, acreditaciones/pending, caución principal/devengado y PnL futuro; delta exacta vs equity, estado y frescura. Cuenta deltas cero/no cero y recibos faltantes/stale. | Una diferencia real bloquea; falta de recibo/corte stale no certifica conciliación actual. No certifica todo el ledger, posición por posición ni exactitud de histórica 20 ruedas. |
| `global_occupancy_cap` | Cuando el producer `current_position_capacity` acredita su release PAPER, compara COUNT independiente de spot OPEN PAPER, futuros ACTIVE, parent FCI no REDEEMED, suma y cupo remanente. Recalcula techo técnico desde configuración release (Decimal/ceil u override explícito). Exporta únicamente conteos, basis y estados. | No es llave de admisión, cupo financiero, sectorial o por familia ni conciliación independiente de cada evento FCI. El producer conserva su guard existente que contrasta lifecycle FCI a través de eventos. |
| Fuentes FCI específicas | No se duplica el recibo FCI de SQL y los controles semánticos existentes en Playwright; la nueva subprueba sólo abarca ocupación parent FCI en cupo global. | Falta auditar identidad/NAV/clock de valuación, suscripción cuota/costo, rescate/pago y ledger FCI de cada fila, y sus campos DOM en el mismo corte. |
| Otras tablas/rueda | El recibo separa `universal_sql_state=NO_VERIFICADO`, `BOUNDED_TRADER_SOURCE_PAGE_RECONCILIATION` y seis brechas explícitas. | Otras tablas Trader, otros filtros/series, DB→DOM mismo corte, lotes/PnL/salidas, FCI financiero, admisión sectorial/instrumento, y conciliación histórica: NO_VERIFICADO. Requieren evidencia independiente del candidato instalado. |

## EVIDENCIA local

Fixtures sintéticos existentes, no respaldos ni datos productivos: fuente con 13 OPEN PAPER y otra procedencia excluida, compara exactamente 10 con identidades repetidas de ticker, marca vieja y recientes. Último corte por moneda (ARS/USD/USD_MEP) con delta cero, diferencia patrimonial y recibo viejo; comprueba y bloquea la diferencia y falsas etiquetas. Fixtures de cupo reales de pruebas (3 spot, 0 futuros, 2 fondos, cap 10, remanente 5) contrastados con producer y mutación de FCI/cupo; no son cifras del droplet. Se comprueba SHA256 DB antes/después, ejecución del SOURCE_PROBE fijo en subprocess, ausencia de valores privados en JSON, presupuesto agotado, archivo no creado, seguridad no-cero, incoherencias de cardinalidad/identidad/moneda/reloj/frescura/importe/orden, términos negativos y receipt falseado o incompleto.

- Suite consumidores: 111 passed y 90 subtests passed, 2.57 s: `tests/test_rc6_trader_sql_audit.py tests/test_porota_actions_host.py tests/test_rc6_dashboard_receipt_contract.py tests/test_rc6_dashboard_detail_scope.py`. JUnit SHA256 `13c68c9f9a6131df59b648569a877d3b53430664ed867c65eba65d087bdd7efa`.
- Focal final con guard adicional de términos de entrada: 28 passed, 1.82 s: `tests/test_rc6_trader_sql_audit.py`. JUnit SHA256 `328761ad43215eda33e0b41da236b1dba3d0738463b5c3efa17e397631106c57`.
- Arquitectura por los imports afectados: 2 passed, 24 deselected, 16.21 s, `tests/test_rc6_architecture_import_debt.py -k 'current_static_debt or native_ports'`. JUnit SHA256 `8d185e4a671a42e39d66c2b9d27469d890e8c1688b4fe0eff911b3ef08bfb7dc`.
- No se ejecutó la prueba real en el guest ni se modificó un candidato en ejecución. La cobertura SQL observada físicamente sigue NO_VERIFICADA. La prueba nueva forma parte del próximo candidato integrado, no autoriza abrir el plano de control ni repetir despliegues.

**Integración:** registrar RCA en índice y reconciliar la nueva prueba y los pins de la suite dual contra el candidato único; no alterar la política para esconder una falla. Un recibo source parcial no autoriza declarar auditoría SQL integral ni rueda completa.

### Fix-forward de revisión independiente (base eaf0eb9)

- **RCA:** un faltante posterior podía ocultar una contradicción medida anterior (importe negativo, delta patrimonial distinto de cero o contador de órdenes reales no nulo). La consulta parcial podía terminar como `NO_VERIFICADO` aceptable por el consumidor técnico.
- **GUARD:** las contradicciones SQL independientes observadas son dominantes sobre las ausencias de evidencia/proyección; nunca se convierten en una auditoría admisible. El contador de seguridad primario se inspecciona antes de exigir cardinalidad única. Se exige transacción RO activa para atribuir paridad al mismo corte; su pérdida elimina las afirmaciones observadas. Se exige cobertura de todas las monedas canónicas y recibos asociados actuales antes de emitir reconciliación financiera `OBSERVED`. Los extremos numéricos fuera de los límites de cálculo exacto (128 dígitos y exponente/orden ±128) permanecen `NO_VERIFICADO`; la suma dentro del límite conserva diferencias pequeñas aun con importes grandes.
- **CONTRATO CONSUMIDOR:** campos y tipos exactos por estado, razones de desconocimiento acotadas, SHA/tree canónicos y no se permiten recibos de reloj futuro ni afirmaciones de paridad sin transacción. La aceptación de un recibo técnicamente parcial no equivale a SQL integral ni autoriza cerrar ninguna de las seis brechas originales.
- **TEST:** regresiones sintéticas adversariales de dominancia, errores de proyección, begin fallido/transacción perdida, moneda faltante, contrato contradictorio, reloj futuro y exactitud Decimal. Sin ejecución runtime ni mutación guest, sigue pendiente la evidencia del candidato físico.

### Fix-forward del estado final (base exacta add45a8; fuente OFFHOST)

RCA: audit_promotion podía emitir integral VALIDADO_RUNTIME aunque exigía
y escribía trader_sql_reconciliation_state=NO_VERIFICADO. Las seis
subpruebas fuente acotadas y la paridad DOM no permiten certificar el
mismo corte universal. El cierre de promoción ahora conserva cada
subprueba técnica, registra bounded_postflight_state por separado y
devuelve NO_VERIFICADO con razón UNIVERSAL_TRADER_SQL_RECONCILIATION_UNVERIFIED
si todas pasan pero la evidencia universal falta; no altera una
instalación física válida ni impide la migración física-only cuando
corresponde. El CLI final de deploy no retorna éxito de auditoría por una
evaluación incompleta. RED 3/3 reproducidos; GREEN 13/13 pruebas focalizadas,
incluyendo persistencia CLI, etiquetas forjadas, migración y no-IOL.
No equivale a obtener conciliación universal ni evidencia física de rueda.

### Same-cut position table precursor (source-only, local)

Commit b46abc76c342cb7d4304ac0b29a2707067d63183: canonical `/riesgo/posiciones`
main-table and first min(10, count) details rendered with borrowed RO Store
from the exact independent audit_open_positions SQLite transaction and clock.
5 visible row and 15 detail fields bounded, exact identities/order and document
SHA; no raw HTML persisted/exported. Tests real concurrent WAL writer between
SQL and render (one snapshot), missing/empty, denied mismatch and denominator.
12 JUnit 0 F/E/S SHA256 ea7446ccfca2edb09453eafc2e9fdae20244badda953c5c5162a3423c2822865.
Coverage 1/50 canonical routes, one table and selected fields; PnL, lots,
other routes/filters, actual Playwright same document and physical release
binding NO_VERIFICADO. No universal positive claim; normal HTTP unchanged.

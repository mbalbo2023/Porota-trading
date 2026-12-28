# #323 — Revisión de estrategia y cupo general de cartera PAPER

**Fecha:** 2026-12-27. **Alcance:** READ_ONLY / fuente, sobre candidata
`71d3eaaadb2bed3eb9f240e5353b9327fce39def`; la revisión no incorpora los
cambios SQL no commiteados de otro frente. **Estado:** diagnóstico de diseño
basado en código, recomendaciones PROPUESTAS; valores efectivamente instalados,
rendimiento, replay comparativo y validación runtime **NO_VERIFICADO**.
No se cambió código, configuración, autoridad, cartera, credenciales,
política de riesgo, PPI ni droplet. PAPER ONLY, SIMULATION; el antiguo motor Shadow continúa retirado.

## 1. Dictamen de cartera

La fuente ya comparte una contabilidad de caja y de riesgo entre muchas familias:
una adquisición no debe considerar el cupo de su estrategia como independiente
del resto de las posiciones. Hay revalidaciones en el lock SQLite que evitan
consumir simultáneamente un mismo recurso. Esto es una defensa financiera
importante, no una optimización económica de cartera. Hoy no hay una única
competencia entre oportunidades de todas las familias que asigne el presupuesto
general por retorno neto esperado ajustado por riesgo, liquidez y plazo. Hay
priorización de observación, carriles de admisión distintos y un límite técnico
global de cantidad, pero el cupo de pérdida y exposición se calculan por moneda.
Una operación que pasa antes puede consumir capacidad que otra posterior
aprovecharía mejor. No se afirma que ese fenómeno haya causado un resultado
real sin recibos y replay causal.

Desde la óptica de una mesa argentina, no confundir capital con efectivo
liquidado, exposición nominal con pérdida probable/máxima, ni USD/MEP/CCL
con dinero intercambiable instantáneamente. Los CEDEAR y futuros pueden
compartir factores de subyacente o tipo de cambio aunque sus tickers,
mercados, monedas y contratos sean distintos. El presupuesto general debe
ser multiproducto; el respeto a cada instrumento y moneda no se negocia.

## 2. Qué gobierna la fuente actualmente

Jerarquía: `rc6_runtime_default_contract.PAPER_DEFAULTS` →
`porota_mode_manager.paper_settings` aplica `RC6_FROZEN_PAPER_SETTINGS` →
`scripts/porota_rootless_host.runtime_environments` aplica perfil release:
soft 2,0%, FCI share .50, política monetaria FCI ARS T+0 y deuda
PRE_REVIEW_FULL_PRINCIPAL_V1. No usar el valor genérico soft 1,5% como perfil
release, ni confundir config/default con evidencia efectiva del droplet.

| Concepto | Fuente/candidata | Significado |
|---|---|---|
| Capital inicial | defaults ARS 1.000.000, USD 1.000, USD_MEP 1.000, USD_CCL 1.000; configurables | Cuatro bolsas de caja; montos realmente instalados NO_VERIFICADO; no son un saldo real ni se suman sin FX |
| Riesgo por trade | 0,2% congelado; scalping 0,1% | Fracción de capital de la moneda, no del total convertido; dimensionamiento normal limitado al remanente concurrente |
| Pérdida diaria | soft 2,0% release (1,5% genérico); hard 2,5% congelado; por moneda | soft impide nuevas entradas; hard exige acción defensiva por los mecanismos existentes; no garantiza precio, liquidez ni pago inmediato |
| Riesgo concurrente | baseline diario × soft − pérdidas realizadas brutas consumidas − riesgo abierto | Ganancias del día no restituyen cupo; se conserva riesgo de stop original más costos; as-of y moneda coherentes |
| Exposición | default 25% por posición, 60% total por moneda, configurables | No son cuotas por familia ni el mismo concepto que riesgo de pérdida; spot suele entrar a costo, futuros a notional, FCI como exposición/compromiso/rescate |
| Tope técnico AUTO | ceil(2,0/0,2)=10 en release (8 con default 1,5%) | anti-runaway global spot+futuros+FCI, todas monedas; límite histórico 5 no decide admisión financiera normal; no contar caución como posición de este guard |
| FCI | share .50 del **presupuesto soft**, no mitad del capital | ARS, clásico money market T+0; principal impago carga íntegro riesgo concurrente y subtecho FCI; cobra al acreditar rescate, no al solicitar |
| Concentración | 2 posiciones por sector en spot; futuros límite separado 2 por subyacente/moneda | cuenta de posiciones, no concentración de riesgo o correlación entre todas las familias |
| Señal y economía | score default .62; economía general REPORT_ONLY, min net reward/risk default 1,20; expectancy OBSERVATION_ONLY y régimen ALERT_ONLY; concentración BINDING | no se puede inferir expectativa neta vinculante universal; FI y scalping tienen comprobaciones vinculantes propias, ETF condiciones específicas |

Referencias: `bv_paper_runtime.broker_from_environment`,
`be_paper_engine.PaperBroker._risk_capital` (tamaño por menor capital inicial
y último equity; no aumentar tamaño por ganancias), `_emergency_position_cap`,
`_emergency_position_preview`, `_admission_funds`;
`de_concurrent_risk_capacity_hf6.capacity`, `derive_emergency_position_cap`,
`full_trade_stop_risk`; `dh_paper_dynamic_risk_gate_hf6.portfolio_capacity` y
`_capacity_locked`; `bw_daily_risk.DailyRisk.admission_error`,
`projected_admission_error`. Hard/soft son guardas de decisión, no un
límite garantizado de pérdida en mercados con saltos o falta de ejecución.

### Ejemplo matemático (ilustrativo, sin datos de cartera reales)

Si baseline diario y capital de referencia ARS = 1.000.000:
soft 20.000, hard 25.000, trade máximo de pérdida modelada 2.000,
scalping 1.000, techo FCI = 10.000 de principal; posición/exposición con defaults
250.000/600.000. Con pérdidas realizadas de 3.000, riesgo abierto modelado
spot 4.000, futuros 3.000 y FCI impago 8.000, queda
20.000 − 3.000 − 4.000 − 3.000 − 8.000 = 2.000. Un candidato 2.000 cabe en
riesgo, no necesariamente en caja, lote, exposición, concentración o liquidez.
Ganancias realizadas auxiliares no lo elevan. Con stop teórico 2%,
2.000 / .02 = 100.000 de notional antes de costos, no permiso de gastar
100.000; spread, fees, lote, slippage y demás límites lo reducen. Una opción
larga o deuda con reserva de principal de 2.000 limita la erogación a ese
monto incluyendo costos, no a un notional calculado con stop hipotético.
El mismo soft sobre baseline USD 1.000 es USD 20, no ARS 20. No convertir
ni agregar las cuatro bolsas con una cotización supuesta.

## 3. Inventario por familia y prelación

| Carril | Controles en fuente | Gaps para un cupo verdaderamente general |
|---|---|---|
| ACCIONES / CEDEAR | Spot BUY simulado: contrato/identidad, book/trade frescos, riesgo por stop con ambos costos, liquidez/participación, caja y exposición; revalida frente a carreras | Costo de entrada no representa siempre exposición actual; mismo factor sector/issuer/FX puede concentrarse entre variantes ARS/D/C |
| ETF | Spot con contrato, ticks/lote y sizing específico; exige costos y evidencia del instrumento | Look-through de ETF, overlapping holdings y exposición al índice/FX no consolidados en un factor común |
| OPCIONES | Largo sólo, contrato y subyacente; reserva prima total + costo, no stop de prima ficticiamente garantizado | Riesgo/retorno no comparable sin horizonte, vencimiento, liquidez, sensibilidad/stress; no netear exposición con spot sin modelo probado |
| FUTUROS | Lifecycle dedicado, notional, margin/variation, costos y reserva max(stop modelado, pérdida actual); mismo subyacente cap en esa moneda; admission locked | Futuros correlacionados con spot/CEDEAR no entran juntos en sector-count spot; reserva de llamadas futuras adversas aún no integrada en un optimizador general |
| BONOS / LETRAS / OBLIGACIONES | Política release pre-review full principal; reserve residual nominal + fee; flujos y moneda de pago acreditados una vez; gate económico específico | comparabilidad por curva/duration, crédito, liquidez, dual moneda/plazo; no tratar principal como caja antes del evento |
| FCI | `_native_source`/validación nativa clase y NAV; T+0 clásico ARS, min PAPER 1.000, 0,01 de monto, buffer 1.000, reserva obligaciones, cap posición/exposición/cupo, share .50, no asumir rescate acreditado | selección de nuevos símbolos por orden alfabético; retorno y liquidez de FCI sin ranking común frente a alternativas; share existente es restricción de concentración, no recomendación de colocar automáticamente esa fracción |
| Caución colocadora | ventanilla fin de rueda; libro y términos/fees/participación, caja liquidada menos obligación, daily risk de fees; mayor plazo sólo excedente sobre reserva+capital de trabajo (default 60%), preferir mejor neto/día Y neto/capital-día robusto al redondeo | no carga automáticamente principal al stop risk/cap global, inmoviliza efectivo; haircut y riesgo residual de garantía/plazo no incluidos en comparación central; no es dinero disponible mañana por suponerlo |
| Scalping (estrategia, no familia) | activa PAPER, 0,1% riesgo, máx. una posición de carril, stop 0,8%, target 2%, máx 30 min, spread máximo .5%, margen neto mínimo .5%, score .68 congelados; comparte ledger/cap global | consume cupo general junto al scanner; no tiene presupuesto separado para recombinar ni prioridad económica sobre otros carriles |

Referencias: `be_paper_engine.py` entrada spot `_open` (sizing y
recheck de concentración, caja, riesgo y exposición; ver bloque de
`concurrent_risk_locked`), `_future_locked_admission`, `_future_exposure`,
`_reconciled_balance`, `_cash(... for_execution=True)`;
`dh_paper_dynamic_risk_gate_hf6._open_reserve` y `candidate_stop_risk`;
`rc6_fixed_income_paper_model.PROPOSAL_POLICY`;
`rc6_fund_paper_runtime._native_tick`, `_native_locked_decision`
(`portfolio_capacity(... candidate_risk=amount)`);
`rc6_fund_treasury.family_allocation`, `classify`, `review`;
`bt_caucion_paper._place_locked`, `be_paper_engine.place_caucion`,
`di_caucion_cash_sweep_runtime_hf6.required_reserve`,
`obligation_snapshot_from_ledger`, `run_worker`;
`rc6_caucion_horizon.native_review`, `compare_terms`;
`cf_intraday_scalping.py`, `es_policy_context_rc6._open_positions`,
`locked_sector_context`, `ck_policy_gate_hf6.sector_verdict`.

No todos los instrumentos de una familia están READY; jamás rellenar
identidad, NAV, book, calendario, contrato, mark, tasa ni fuente faltante.

### Prueba de la precedencia actual (fuente)

* Scanner procesa quotes y llama `broker.on_quote` dentro de cada iteración,
  primero protege/atiende salidas; apertura posterior puede consumir cupo
  en ese orden (`bf_production_paper_observer.py`, rama PAPER_ENTRY).
* Selección PAPER vigente es prioridad de consulta/observación, explícitamente
  no `entry_authority` (`rc6_paper_selection_reader`). No es un allocator de
  capital ni hace comparables scores entre familias.
* Scalp es worker paralelo propio (`bv_paper_runtime.py` listado de child
  processes, `cf_intraday_scalping`); FCI se evalúa cada cinco minutos,
  después del sweep y fuera de ventana crítica (`di_caucion_cash_sweep_runtime_hf6.run_worker`).
  En FCI primero ciclos activos, después nuevos símbolos ordenados
  alfabéticamente y con máximo de observación (`rc6_fund_paper_runtime._native_tick`).
* Caución compara alternativas de su propio contrato/plazo; no compara con
  una oportunidad spot, scalp, deuda, FCI u opción en un corte común.
* Caja por moneda incorpora flujos spot, caución, futuros, FCI, vencimientos/cupones
  y resta receivables no liquidados sin doble débito
  (`be_paper_engine._reconciled_balance`; obligaciones conciliadas en
  `di_caucion_cash_sweep_runtime_hf6.obligation_snapshot_from_ledger`). No hay
  autoridad implícita de FX. Eso reduce sobreconsumo de caja; tampoco es una
  reserva prospectiva consolidada de stress, ni demuestra que quien pasó
  el lock primero era la mejor asignación económica.

## 4. Propuesta fix-forward — general, no silos de presupuestos

**P0: especificación y recibo de estado.** Definir un presupuesto único de
riesgo total equivalente ARS para todas las familias, además de restricciones
de caja liquidada y pérdida diaria por moneda. No cambiar los porcentajes
release 2/2,5/0,2/0,1 ni el share existente sin autoridad del operador y replay.
El monto agregado y FX de conversión deben provenir de un mismo corte y fuentes
autorizadas, con timestamp, bid/ask/conservadurismo, tipo de conversión (p. ej.
MEP/CCL) y denominador. FX ausente/ambiguo → no crear autoridad de nueva
asignación global; mantener salidas y obligaciones existentes. No convertir
virtualmente saldos para permitir fills que requieren otra moneda.

**P1: ledger y reservas unificados por horizonte.** Un recibo independiente
de cartera, transaction/as-of exacto, incluye caja libre/liquidada,
receivables, deuda/cupones, vencimientos caución y posible margen adverso,
reservas FCI hasta acreditación, opciones/vencimiento, exposición gross/net
debidamente justificada, pérdida estresada y actual, FX/elasticidades,
clúster de emisor/subyacente/sector/índice. No duplicar débito y reserva;
retenidos participan del presupuesto hasta cierre **y** liquidación cuando
corresponda. Un haircut o escenario de stress es una decisión PAPER a
documentar y calibrar, no un valor de mercado inferido. No descontar riesgo
por hedge/correlación negativa sin evidencia robusta de contrato y ejecución.

**P2: candidatos comparables y cola causal.** Las familias producen propuestas
sin fill, con contrato READY, net expectancy calibrada fuera de muestra
(incluyendo fee, spread, slippage, impuestos aplicables al modelo, probabilidad
y horizonte), downside conservador/peor escenario compatible, caja/margen,
liquidez/participación, tamaño mínimo y deadline. No comparar directamente
score .62 con .68 o tasas nominales de instrumentos diferentes. Definir
ventanas de decisión cortas y límites a espera; salidas, stops, hard-risk y
obligaciones siempre prioridad y nunca esperan por el ranking de entradas.
Si falta expectativa fiable, propuesta observacional/hold, no inventar
probabilidades. Incorporar hold/defer/no-trade como alternativa legítima.

Asignar entradas deliberadamente, maximizando valor esperado neto y
liquidez con un conjunto de restricciones comunes (riesgo marginal,
presupuesto global y por moneda, exposición, caja/plazo, concentración,
lotes/participación). Ejemplo de criterio a comparar en replay:
`neto esperado marginal / riesgo incremental conservador` y
`neto esperado / capital-día`, con penalización explícita por iliquidez,
deadline y concentración. No fijar pesos numéricos sin datos y aprobación;
exigir neto positivo verificado y regla estable ante empate. Evitar
first-come por carrera de I/O: selector produce propuesta/reason, allocator
único revalida bajo el mismo lock y confirma sólo una vez. FCI/caución son
competidores por liquidez residual, no cuotas mínimas garantizadas.
El cap FCI vigente es concentración/liquidez, no otro presupuesto
independiente; discutir por autoridad si conservar/ajustar tras replay.

**P3: evidencia antes de activar.** Replay temporal causal con datos ya
observados, comparación out-of-sample del perfil actual vs propuestas y
sensibilidad a FX, spreads, gaps, fills incompletos, costos, días cerrados,
liquidación y capital. Sin lookahead ni backfill retrospectivo de decisiones.
Métricas: net PnL realizable, drawdown, pérdida estresada/hard-stop,
risk/exposure utilization, opportunity cost de bloqueos cruzados, efectivo
libre por plazo, concentración, rechazo explicable, turnaround y latencia
de decisión/exit. Registrar candidatos no seleccionados y razones exactas
en el corte. No adoptar ganador por in-sample ni declarar retorno real
garantizado. Evaluar las propuestas en replay causal OFFHOST de sólo lectura primero (sin reactivar el motor retirado), luego fijar
política revisada y regresiones; no activar órdenes reales.

### Matriz mínima de aceptación propuesta

- Misma caja/mark/FX/fecha, dos familias compiten: orden de llegada invertido
  debe producir la misma selección determinista; locks concurrentes no
  permiten doble asignación.
- Límite global por ARS equivalente y pérdida local por moneda: una mejora
  en una bolsa no financia una compra sin caja liquidada en otra. FX vencido
  o identidad ambigua no amplía presupuesto. Sin FX inyectado/estimado.
- Choque de factor: spot + CEDEAR variantes + ETF + derivados que comparten
  emisor/índice/FX son identificados; concentración y stress no elegidos por
  ticker al azar, no crédito de hedge implícito.
- FCI suscrito/valuado/en rescate, venta T+1 pendiente, caución larga y
  futuros con cambio de margen: una solicitud no es efectivo; no contar dos
  veces reservas/egresos. El presupuesto incluye todas las familias sin
  cuotas mínimas ficticias.
- Stop 2%, gap > stop y caída simultánea: stress consume capacidad, hard
  latch impide entradas aun con score alto; acciones de protección siguen
  por sus carriles existentes verificables. Cierre no implica ejecución
  o cobro inmediato.
- Candidato no rentable tras costo/fee/FX, lote no ejecutable, poca rueda o
  evidencia incompleta no obtiene fill; medir contra política REPORT_ONLY
  antes de cambiar su autoridad. Sin alterar umbrales silenciosamente.
- Mercado cerrado, calendario no auditado, proceso/lectura ausente:
  NOT_DUE sólo con evidencia; NO_VERIFICADO no es verde operativo.
- Receipts: ledger/DB y dashboards mismos SHA/tree/cut, tasas/FX y
  denominadores, reservas por moneda/familia y cupo general reconciliados.
  El resultado de CI o replay no sustituye el droplet y su auditoría integral.

**Cierre:** esta es propuesta técnica de asignación general del sistema
PAPER, no asesoramiento sobre compras de instrumentos reales, no pretende
seleccionar el mejor activo de la jornada ni reportar performance no
observada. No se ejecutaron pruebas nuevas de estrategias ni replay en este
frente READ_ONLY; pendiente de aprobación de las decisiones de política y
de evidencia runtime #323.

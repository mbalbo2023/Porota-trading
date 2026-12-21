"""Trader-oriented table contracts shared by pure views."""
from .components import fields, lookup, notice, table

OPPORTUNITIES = fields("rank|Prioridad|number;symbol|Ticker;state|Observación|status;strategy|Estrategia;tradeability|Tradeability · no direccional|score;reason_display|Motivos principales")
OPPORTUNITY_DETAIL = fields("engine|Plan de observación;priority_kind|Prioridad por posición o estrategia;capacity_effect|Efecto de capacidad;capacity_open_limit|Capacidad OPEN verificada del plan|count;capacity_clock|Medición de capacidad del plan|datetime;rank_depth|Profundidad evaluada en el ranking previo a la apertura;family|Familia;warmup|Warmup;freshness|Freshness|status;signal|Señal|status;economics|Economics|status;risk|Risk|status;entry_authority|Autoridad de entrada;rank_components|Componentes del rank;selected_at|Seleccionado|time;promoted_at|Promoción|time;demoted_at|Democión|time;last_useful_observation_at|Última observación útil|time;usable_observation_fraction|Fracción útil;revisit_seconds|Revisit planificado (s)|number;achieved_revisit_seconds|Revisit logrado (s)|number;discovery_age|Discovery age (s)|number;book_at|Reloj del book|time;pipeline|Cadena signal/economics/risk;reason_detail|Motivos de observación;rejection_reason|Códigos del productor;preopen_digest|Preopen digest;configuration_fingerprint|Config fingerprint;generation_id|Generación comprometida;provenance|Provenance")
POSITIONS = fields("symbol|Instrumento;opened_at|Apertura|datetime;strategy|Estrategia;unrealized_pnl|Ganancia/pérdida PAPER|money;quantity|Cantidad original|number;entry_price|Precio de entrada|money;freshness|Frescura de la marca|status;exit_state|Supervisor de salida|status")
EXIT_ASSESSMENTS = fields(
    "exit_original_cause|Causa original de la intención;exit_original_assessment|Ronda original de EXIT|exit_assessment;"
    "exit_latest_assessment|Última evaluación EXIT|exit_assessment;"
    "exit_remaining_before|Remanente al evaluar la salida|number;exit_first_fill_latency_ms|Intención a primer fill (ms)|number;"
    "exit_final_fill_latency_ms|Intención a último fill (ms)|number")
POSITION_DETAIL = fields("side|Lado de la posición;unit|Unidad contractual;remaining_quantity|Cantidad remanente verificada|number;mark|Marca indicativa|money;mark_as_of|Reloj de la marca|time;mark_recorded_at|Registro de la marca|time;executable_mark|Liquidez de salida observada|status;exit_quote_price|Precio de salida observado|money;bid_depth|Profundidad de salida|number;exit_quote_at|Reloj del libro de salida|time;unrealized_pnl|PnL no realizado medido|money;sale_summary|Ventas parciales;entry_cost|Costos de entrada pagados|money;paid_exit_cost|Costos de salida incurridos|money;estimated_exit_cost|Costo estimado de salida con tarifa PAPER de entrada, sin rebaja|money;time_in_position_seconds|Tiempo en posición (s)|number;stop_price|Stop|money;target_price|Objetivo|money;maxhold_at|Permanencia máxima registrada al abrir|datetime;maxhold_remaining|Permanencia restante según la apertura (s)|number;eod_at|Salida de fin de rueda registrada al abrir|datetime;eod_remaining|Tiempo hasta fin de rueda según la apertura (s)|number;supervised_at|Última supervisión|time;exit_due_at|Intención de salida desde|time;exit_reason|Estado de salida;trigger|Primer libro disparador;workers|Lectores y supervisión;mfe|MFE observada|percent;mae|MAE observada|percent;trajectory_coverage|Cobertura de libros;trajectory_reason|Alcance de la medición")
CLOSES = fields("symbol|Instrumento;opened_at|Apertura|datetime;closed_at|Cierre|datetime;reason|Motivo de salida;net_pnl|PnL neto|money;strategy|Estrategia;currency|Moneda")
CLOSE_DETAIL = fields("time_in_position_seconds|Duración (s)|number;close_reason|Código del asiento de cierre;gross_pnl|PnL bruto|money;entry_cost|Costo de entrada|money;exit_cost|Costo de salida|money;stop_price|Stop|money;target_price|Objetivo|money;maxhold_at|Permanencia máxima registrada al abrir|datetime;eod_at|Salida de fin de rueda registrada al abrir|datetime;trigger|Primer libro disparador;exit_due_at|Intención de salida desde|time;unit|Unidad contractual;exit_fills|Ventas simuladas|paper_exit_fills;admission_at|Admisión PAPER|time;entry_authority|Procedencia de la admisión;realized_net_return|Retorno neto realizado|percent;expected_economics|Economía prevista en la entrada;mfe|MFE observada|percent;mae|MAE observada|percent;trajectory_coverage|Cobertura de libros;trajectory_reason|Alcance de la medición")
POSITION_DETAIL += EXIT_ASSESSMENTS
CLOSE_DETAIL += fields("remaining_quantity|Cantidad remanente verificada|number") + EXIT_ASSESSMENTS


def _with_fixed_income_model(detail):
    def displayed(row):
        extra_analysis = fields("close_analysis|Resultado, costos y alternativas SHADOW") if row.get("close_analysis") else ()
        visible = detail + extra_analysis
        if row.get("entry_economic_scope"):
            visible += fields("entry_economic_scope|Alcance económico acreditado|status;"
                "entry_economic_scope_reason|Objetivo de la admisión;"
                "observed_liquidation_net|Neto al bid registrado · escenario, no cierre|exact_cash")
        if row.get("carry"):
            carry = fields("carry.evaluated_at|Evaluación de permanencia al cierre|datetime;"
                           "carry.decision|Decisión de permanencia PAPER;carry.reason|Motivo de permanencia o salida;"
                           "carry.resume_at|Reanudación prevista|datetime;carry.deadline_at|Plazo de la decisión|datetime;"
                           "carry.reference_net|Neto de referencia al decidir|exact_cash")
            return visible + tuple(field for field in carry if lookup(row, field.key) is not None)
        model = lookup(row, "features.fixed_income_runtime_evidence")
        if not isinstance(model, dict) or not model.get("model"):
            return visible
        extra = fields(
            "features.fixed_income_runtime_evidence.model|Modelo PAPER de renta fija;"
            "features.fixed_income_runtime_evidence.nominal_source_reference|Fuente de la convención nominal;"
            "features.fixed_income_runtime_evidence.nominal_source_known_at|Convención nominal conocida desde|time;"
            "features.fixed_income_runtime_evidence.nominal_source_at|Fecha de la fuente nominal|time;"
            "features.fixed_income_runtime_evidence.depth_size_unit|Unidad de profundidad del modelo;"
            "features.fixed_income_runtime_evidence.issuer_terms_verified|Términos del emisor acreditados;"
            "features.fixed_income_runtime_evidence.account_tariff_verified|Tarifa de cuenta acreditada;"
            "features.fixed_income_runtime_evidence.oos_edge_verified|Ventaja fuera de muestra acreditada;"
            "features.fixed_income_runtime_evidence.projected_payments_booked|Pagos proyectados contabilizados;"
            "features.economics.paper_model|Modelo económico PAPER")
        return visible + tuple(field for field in extra if lookup(row, field.key) is not None)
    return displayed


POSITION_DETAIL = _with_fixed_income_model(POSITION_DETAIL)
CLOSE_DETAIL = _with_fixed_income_model(CLOSE_DETAIL)
DECISIONS = fields("decided_at|Decisión|datetime;symbol|Instrumento;result_display|Estado de la decisión|status;strategy|Estrategia;economics_display|Economía|status;first_filter|Primer filtro o resultado")
_DECISION_STAGE = fields("action|Acción PAPER|status;first_filter|Primer filtro o resultado;signal|Señal|status;"
                         "score|Puntaje|score;economics_display|Economía|status;risk|Riesgo|status")
_DECISION_STAGE_DETAIL = fields("observed_signal_reason|Resultado de la señal observada;"
                                "scanner_opening_reason|Motivo original del scanner;"
                                "economics_reason|Alcance de la evaluación económica;"
                                "economics_detail|Evaluación económica y costos")
_DECISION_EVIDENCE = fields("reason|Motivo registrado;reason_source|Fuente exacta del motivo registrado;"
                            "reason_version|Huella del motivo registrado (v1);native_reason|Motivo de la decisión original;"
                            "gate_version_state|Estado de versión del motivo de evaluación factual;"
                            "gate_version_id|ID de versión de evaluación factual al corte;"
                            "gate_version_at|Reloj de evaluación factual al corte (UTC en recibo)|datetime;"
                            "first_capture_reason|Motivo de primera captura nativa;"
                            "first_capture_at|Reloj de primera captura nativa|datetime;"
                            "first_capture_sha256|SHA-256 del recibo inmutable de primera captura;"
                            "identity_reason|Fuente de la identidad;"
                            "exit_admission|Lector EXIT al decidir|exit_admission;provider_clock|Reloj del libro|time;"
                            "receipt_clock|Cotización observada|time;liquidity|Puntas y profundidad;"
                            "decision_key|ID de evidencia;evidence|Evidencia contemporánea;gates|Evaluación factual;"
                            "decision_source|Origen del registro de decisión;source|Fuente de identidad y cotización;"
                            "as_of|Reloj de la fuente|time;freshness|Freshness|status;entry_authority|Autoridad de entrada")


def decision_detail(row):
    horizon = fields("features.underlying_receipt.status|Estado del subyacente;"
                     "features.underlying_receipt.identity|Identidad del subyacente;"
                     "features.underlying_receipt.catalog_matches|Coincidencias de catálogo;"
                     "features.underlying_receipt.available_trades|Negocios disponibles del subyacente;"
                     "features.underlying_receipt.sample_count|Muestras del subyacente|count;"
                     "features.underlying_receipt.sample_ids|Identificadores de la muestra;"
                     "features.entry_horizon_shadow.clocks.first_clock|Primer reloj previsto SHADOW;"
                     "features.entry_horizon_shadow.clocks.seconds_to_deadline|Margen hasta el vencimiento (s)|number;"
                     "features.entry_horizon_shadow.bid_move_to_breakeven|Movimiento hasta equilibrio (fracción);"
                     "features.entry_horizon_shadow.prior_sessions.net_mean_return|Retorno medio previo SHADOW;"
                     "features.entry_horizon_shadow.prior_sessions.temporal_count|Salidas temporales previas|count;"
                     "features.entry_horizon_shadow.stressed_window.shadow_filter|Escenario sin bonificación SHADOW · sin efecto operativo;"
                     "features.entry_horizon_shadow.stressed_window.sessions|Ruedas comparadas al mismo plazo o menor|count;"
                     "features.entry_horizon_shadow.stressed_window.missing_cost_rows|Casos sin costos conciliados|count;"
                     "features.entry_horizon_shadow.prior_sessions.count|Operaciones comparables de ruedas previas|count")
    return (_DECISION_STAGE + tuple(field for field in horizon if lookup(row, field.key) is not None) + tuple(field for field in _DECISION_STAGE_DETAIL if row.get(field.key))
            + tuple(field for field in _DECISION_EVIDENCE
                    if field.key not in {"gate_version_id", "gate_version_at", "first_capture_at", "first_capture_sha256"}
                    or lookup(row, field.key) is not None))


CATALOG = fields("symbol|Ticker;family|Familia;readiness|Aptitud de catálogo|status;market|Mercado;currency|Moneda;settlement|Settlement")
CATALOG_DETAIL = fields("catalog_reason|Motivo de aptitud;identity_source|Origen de la identidad;"
                        "settlement_source|Evidencia del plazo;status|Estado del inventario de origen;"
                        "readiness_as_of|Evaluación de catálogo|datetime;last_seen_at|Último registro del catálogo|datetime;"
                        "origin_age|Antigüedad del inventario de origen")
CATALOG_OPTIONAL = fields("description|Descripción;strategy_route|Ruta registrada en la ficha;"
                          "metadata|Datos publicados en la ficha;"
                          "catalog_control_source|Fuente del control de identidad;"
                          "iol_asset_received_at|Recepción de la ficha IOL|datetime;"
                          "iol_settlement_received_at|Prueba IOL del plazo exacto|datetime;"
                          "iol_catalog_freshness|Vigencia de la confirmación IOL|status;"
                          "iol_catalog_rejected_at|Rechazo de identidad IOL|datetime;"
                          "reviewed_at|Última revisión del colector IOL|datetime;"
                          "review_reason|Resultado de la revisión IOL;review_contract_reason|Resultado contractual IOL;"
                          "catalog_scope_reason|Alcance del control")


def catalog_detail(row):
    return CATALOG_DETAIL + tuple(field for field in CATALOG_OPTIONAL if row.get(field.key))


CAPACITY = fields("engine|Motor;safe_capacity|Cupo de prioridad recomendado (variantes)|count;selection_count|Seleccionadas SHADOW (variantes)|count;state|Recomendación de apertura SHADOW|status;baseline_mode|Ampliación automática del cupo base;baseline_limit|Cupo base configurado (variantes)|count;hot|HOT prospectivos|count;warm|WARM|count")


def capacity_columns(projection):
    if getattr(projection, "market_provider", None) == "IOL_REST":
        return tuple(field for field in CAPACITY if field.key not in {"baseline_mode", "baseline_limit"})
    return CAPACITY


_CAPACITY_PLAN = fields("as_of|Hora del plan SHADOW|datetime;evaluated|Variantes evaluadas en este plan|count;retained|Variantes con detalle en la selección|count;exit_priority_count|Posiciones con prioridad de salida|count;discovery|DISCOVERY|count;p50_age_seconds|Discovery age p50 (s)|number;p95_age_seconds|Discovery age p95 (s)|number;max_discovery_age|Discovery age max (s)|number;touched_fraction_in_window|Touched fraction;fresh_useful_fraction|Useful observation fraction;distinct_observation_fraction|Distinct observation fraction;planned_revisit|Revisita prevista mín./máx. (s);achieved_revisit|Revisita medida mín./máx. (s);scanner_capacity_rejects|Scanner capacity rejects|number;opened_priority|Prioridad OPENED / EXIT;latency_p50|Latencia p50 (ms)|number;latency_p95|Latencia p95 (ms)|number;capacity|Evidencia de capacidad;by_family_source|Coverage por familia/fuente;missed_late_discovery|Late/missed discovery causal")
_CAPACITY_RECOMMENDATION = fields(
    "capacity_clock|Hora de la recomendación OPEN|datetime;capacity_pairs|Variantes medidas en la recomendación IOL|count;"
    "capacity_cycles|Ciclos que sustentan la recomendación IOL|count;endpoint_budgets|Cupos recomendados por endpoint")
_CAPACITY_SAMPLE = fields(
    "scanner.observed_at|Último ciclo observado del scanner IOL|datetime;scanner.age_seconds|Antigüedad de la medición (s)|number;"
    "scanner.freshness|Vigencia del último ciclo observado|status;scanner.completed_cycles|Ciclos completos en la ventana observada|count;scanner.latest_pair_count|Pares de negocio y libro en el último ciclo|count;"
    "scanner.serviced_cycles|Ciclos con servicio conciliado, incluidos los parciales|count;"
    "scanner.deferred_before_rest|Lecturas aplazadas antes de REST sin crédito de capacidad|count;"
    "scanner.exit_scope_changes|Cambios de cartera con reserva de salida verificada|count;"
    "scanner.protected_uncached_exit_calls|Mayor reserva de salida sin caché por minuto|count;"
    "scanner.funded_batch_limit|Menor techo financiado por lote en los tres ciclos|count;"
    "scanner.sustained_pair_count|Variantes con pares frescos sostenidos en tres ciclos|count;"
    "scanner.distinct_pairs_per_cycle|Pares con negocio nuevo por ciclo, del primero al último;"
    "scanner.fresh_measured_identities|Variantes distintas todavía frescas|count;"
    "scanner.cohort_turns|Turnos respaldados en la ventana de tres ciclos|count;"
    "scanner.cohort_reserved|Variantes frescas en reserva en esa ventana|count;"
    "scanner.scanner_batch_limit|Techo calculado del scanner por lote|count;scanner.planned_exit_calls|Llamadas planificadas para salidas por minuto|count;"
    "scanner.planned_collector_calls|Llamadas asignadas al colector por minuto|count;scanner.calls_per_minute|Presupuesto REST usado para el plan por minuto|count;"
    "scanner.rate_mode|Control de frecuencia REST;scanner.capacity_per_minute|Ritmo REST efectivo al cierre del ciclo por minuto|count;"
    "scanner.rate_reason|Motivo del ritmo vigente;scanner.rate_changes_total|Ajustes de frecuencia en esta sesión del Gateway|count;"
    "scanner.events.new_events|Nuevos negocios WS muestreados en el ciclo|count;scanner.events.confirmed|Negocios muestreados confirmados en el ciclo|count;"
    "scanner.events.expired_without_pair|Negocios muestreados que vencieron sin confirmación en el ciclo|count;"
    "scanner.events.mature_expired_without_pair|Negocios vencidos con ventana madura de scalping en el ciclo|count;"
    "scanner.events.pending|Negocios muestreados pendientes al corte|count;scanner.events.status|Continuidad de la muestra")
_CAPACITY_EVENT_TOTALS = fields(
    "scanner.events.scope_started_at|Inicio de la medición continua de negocios WS|datetime;"
    "scanner.events.scope_totals.new_events|Negocios WS muestreados desde el inicio|count;"
    "scanner.events.scope_totals.new_when_no_slot|Negocios muestreados sin cupo REST desde el inicio|count;"
    "scanner.events.scope_totals.confirmed|Negocios confirmados desde el inicio|count;"
    "scanner.events.scope_totals.expired_without_pair|Negocios vencidos sin confirmación desde el inicio|count;"
    "scanner.events.scope_totals.mature_expired_without_pair|Negocios vencidos con ventana madura desde el inicio|count;"
    "scanner.events.scope_totals.overflow_samples|Muestras descartadas por falta de espacio desde el inicio|count")
_CAPACITY_WORKER = fields(
    "paper_worker.state|Estado del worker PAPER de scalping|status;paper_worker.as_of|Último latido del worker PAPER|datetime;"
    "paper_worker.selected|Variantes seleccionadas en su último ciclo|count;paper_worker.successful|Lecturas exitosas en ese ciclo|count;"
    "paper_worker.evaluated_count|Variantes evaluadas en ese ciclo|count;paper_worker.code|Motivo del último ciclo PAPER;"
    "paper_worker.batch_limit|Cupo aplicado en la última selección PAPER|count;"
    "paper_worker.base_batch_limit|Cupo habitual del worker PAPER|count;"
    "paper_worker.shadow_prioritized_count|Prioridades SHADOW aplicadas por Scalping|count;"
    "paper_worker.capacity_reason|Motivo del cupo aplicado por Scalping")
_EQUITY_DISPATCH = fields(
    "equity_dispatch.measured_limit|Cupo SHADOW medido para ese lote|count;"
    "equity_dispatch.funded_dispatch_limit|Turnos financiados del lote compartido|count;"
    "equity_dispatch.reserved_slots|Turnos reservados, incluidas las posiciones|count;"
    "equity_dispatch.pinned_slots|Posiciones protegidas en el lote|count;"
    "equity_dispatch.pinned_equity_slots|Posiciones que descuentan cupo de Equity|count;"
    "equity_dispatch.priority_room|Turnos de prioridad de Equity antes de asignar|count;"
    "equity_dispatch.eligible_candidates|Candidatas con prioridad verificada|count;"
    "equity_dispatch.applied_limit|Límite de prioridades SHADOW en ese lote|count;"
    "equity_dispatch.promoted_slots|Prioridades SHADOW aplicadas por Equity|count;"
    "equity_dispatch.unassigned_slots|Saldo de turnos de prioridad sin asignar|count;"
    "equity_dispatch.funded_hot_turns|Prioridades HOT con turno de señal financiado|count;"
    "equity_dispatch.status|Estado de asignación Equity;"
    "equity_dispatch.promoted_started|Prioridades iniciadas|count;"
    "equity_dispatch.promoted_not_started|Prioridades asignadas sin iniciar en ese lote|count;"
    "equity_dispatch.promoted_fresh|Prioridades con dato vigente|count;"
    "equity_dispatch.promoted_by_reason|Prioridades por motivo;"
    "equity_dispatch.excluded_by_reason|Exclusiones por motivo;"
    "equity_dispatch.reason|Motivo del cupo aplicado por Equity")


def CAPACITY_DETAIL(row):
    columns = tuple(field for field in (*_CAPACITY_WORKER, *_EQUITY_DISPATCH, *_CAPACITY_SAMPLE)
                    if lookup(row, field.key) is not None or lookup(row, field.key + "_reason"))
    if row.get("engine") == "SCALPING":
        columns += tuple(field for field in _CAPACITY_EVENT_TOTALS if lookup(row, field.key) is not None)
    if row.get("safe_capacity") is not None:
        columns += tuple(field for field in _CAPACITY_RECOMMENDATION if row.get(field.key) is not None)
    elif (row.get("scanner") or {}).get("reason"):
        columns += fields("scanner.reason|Medición del scanner IOL")
    return columns + tuple(field for field in _CAPACITY_PLAN
                           if lookup(row, field.key) is not None or row.get(field.key + "_reason"))


WORKERS = fields("worker|Componente;state|Estado|status;as_of|Última observación|datetime;age_seconds|Edad (s)|number;freshness|Vigencia|status")
WORKER_EVIDENCE = fields("source|Fuente de la medición;heartbeat_budget_seconds|Vigencia del latido (s)|number")


def worker_detail(row):
    if row.get("source") == "paper_daily_risk":
        return fields("source|Fuente de la medición;risk_day|Fecha ART de la evaluación;"
                      "evaluations|Diario por moneda|daily_risk_evaluations")
    if row.get("worker") == "Scalping":
        columns = fields("code|Motivo operativo;reason_code|Código del filtro;priority|Selección del Gateway;last_attempt_at|Último intento registrado|datetime;last_success_at|Última evaluación completada|datetime;heartbeat_budget_seconds|Vigencia del heartbeat (s)|number;failed|Fallos del lote|count;fresh_count|Variantes frescas|count;evaluated_count|Variantes evaluadas|count;confirmed_identities|Ventanas confirmadas|count;candidates|Candidatas|count;real_orders_sent|Órdenes reales|count")
        if "WAITING_MARKET" in {row.get("observed_state"), row.get("state")}:
            # El latido en espera puede conservar datos explícitos del ciclo, incluso ceros.
            if not row.get("code"):
                row["code"] = "El worker espera la rueda. Este latido no contiene una evaluación de mercado."
            optional = {"reason_code", "priority", "fresh_count", "evaluated_count"}
            columns = tuple(field for field in columns
                            if field.key not in optional or row.get(field.key) not in (None, ""))
        if row.get("prioritized_count") is not None:
            columns += fields("prioritized_count|Prioridades WebSocket|count;with_window_count|Prioridades con ventana|count")
        if row.get("persisted_results") is not None:
            columns += fields("persisted_attempt|Corte de los descartes guardados|datetime;persisted_results|Resultado por variante del último intento|variant_results")
        elif row.get("variant_results") is not None:
            columns += fields("variant_results|Resultado por variante del corte|variant_results")
        return columns
    if row.get("worker") == "Selector dinámico SHADOW":
        columns = fields("source|Fuente de la medición;last_attempt_at|Último intento|datetime;"
                         "last_success_at|Última publicación válida|datetime;code|Motivo;detail|Detalle")
        return tuple(field for field in columns if row.get(field.key) is not None)
    columns = WORKER_EVIDENCE + fields("observed_state|Último estado publicado|status;detail|Detalle del productor")
    columns = tuple(field for field in columns if field.key == "source" or row.get(field.key))
    if row.get("source") == "observer_state":
        return columns + fields("real_orders_sent|Órdenes reales|count")
    if row.get("source") == "paper_caucion_cash_sweep_state":
        observed = fields("last_attempt_at|Último intento|datetime;code|Motivo operativo;real_orders_sent|Órdenes reales|count")
        return columns + tuple(field for field in observed if row.get(field.key) is not None)
    if row.get("source") == "paper_notification_worker":
        observed = fields("cooldown_until|Pausa de notificaciones hasta|datetime;"
                          "last_success_at|Último éxito informado|datetime;last_error|Último error informado")
        return columns + tuple(field for field in observed if row.get(field.key))
    return columns


SOURCES = fields("component|Fuente / scope;state|Estado|status;role|Autoridad;check_freshness|Frescura del chequeo|status;as_of|Chequeo|time")
SOURCE_DETAIL = fields("observed_state|Último estado registrado|status;check_freshness|Frescura del chequeo|status;data_freshness|Frescura del dato|status;data_quality|Calidad de datos;decision_effect|Efecto en decisiones;checked_age_seconds|Edad del chequeo (s)|number;cadence|Cadencia / autoridad;provider_clock|Provider / event clock|time;receipt_clock|Receipt / capture clock|time;lkg|Last Known Good|time;scope|Campos/familias afectados;conflicts|Conflictos;detail|Diagnóstico de la fuente")


def source_detail(row):
    market_data = row.get("grain") in {"IOL_MARKETDATA", "REFERENCE_CACHE"} or row.get("provider_clock")
    data_only = {"data_freshness", "data_quality", "provider_clock", "conflicts"}
    return tuple(field for field in SOURCE_DETAIL if (
        field.key not in data_only or market_data or row.get(field.key) not in (None, "", "NO_VERIFICADO")
    ) and (row.get(field.key) is not None or row.get(field.key + "_reason")))


BALANCES = fields("currency|Moneda;measured_at|Corte del ledger|datetime;cash|Caja disponible|exact_cash;"
                  "pending_proceeds|Cobros a liquidar|exact_cash;exposure|Exposición|exact_cash;"
                  "equity|Patrimonio PAPER|exact_cash;reconciliation_state|Conciliación;"
                  "valuation_state|Calidad de valuación|status")
BALANCE_DETAIL = fields("caucion_principal|Capital en cauciones|exact_cash;caucion_accrued|Caución devengada|exact_cash;"
                        "futures_unrealized_pnl|PnL no realizado de futuros|exact_cash;"
                        "realized_pnl|PnL realizado acumulado|money;unrealized_pnl|PnL no realizado|money;"
                        "freshness|Frescura del corte|status;stale_positions|Posiciones con marcas vencidas|number")
DAILY_RISK = fields("currency|Moneda;state|Riesgo diario|status;daily_pnl|PnL diario de DailyRisk|money;loss_budget|Presupuesto de pérdida|money;limit_pct|Límite hard (%)|percent")
RISK_DETAIL = fields("baseline_equity|Patrimonio base diario|money;last_equity|Patrimonio actual|money;latched_at|Latched desde|time;evaluated_at|Evaluado|time;detail|Guard / motivo;daily_consumed|Riesgo usado|money;soft_stop|Soft stop;position_cap|Position cap;emergency_cap|Emergency cap;family_guards|Guards por familia;risk_per_trade|Riesgo por operación|money")
PERFORMANCE = fields("currency|Moneda;strategy|Versión del motor;net_pnl|PnL neto|money;first_opened_at|Primera apertura|datetime;sample_size|Muestra (trades)|number;costs|Costos|money;profit_factor|Profit factor|number")
PERFORMANCE_DETAIL = fields("family|Familia;gross_pnl|PnL bruto|money;win_rate|Win rate · con muestra|percent;expectancy|Promedio neto por cierre PAPER (histórico)|money;avg_win|Ganancia media|money;avg_loss|Pérdida media|money;drawdown|Drawdown|money;holding_time|Duración media|number;edge|Edge / OOS;as_of|Último cierre|datetime")


def selection_context(p):
    """Keep the release-bound selector and the complete SHADOW archive distinct."""
    import os
    import re
    from .components import clock_text
    if getattr(p, "market_provider", None) != "IOL_REST":
        return ""
    live = getattr(p, "live_selection", {})
    if live.get("reason") != "LIVE_SELECTION_RELEASE_MISMATCH":
        return ""
    def sha(value):
        return value[:12] if isinstance(value, str) and re.fullmatch("[0-9a-f]{40}", value) else "sin acreditar"

    complete = getattr(p, "shadow", {}).get("report") or {}
    complete_source = complete.get("source_sha")
    if not complete and getattr(p, "shadow", {}).get("state") == "SHADOW_IDLE_MARKET_CLOSED":
        complete = getattr(p, "shadow_history", {}).get("report") or {}
        complete_source = complete.get("source_sha")
    summary = (f"Selección actual sin cohorte · SHA {sha(os.getenv('POROTA_BUILD_SHA'))} · "
               f"árbol {sha(os.getenv('POROTA_CANDIDATE_TREE_SHA'))}. "
               f"Archivo integral SHADOW · {clock_text(complete.get('as_of'))} · SHA {sha(complete_source)}. ")
    past = getattr(p, "historical_selection", {})
    if not past:
        return notice(summary + "Sin embudo histórico verificable para esta moneda.")
    return notice(summary + f"Selección histórica {past['currency']} · {clock_text(past['as_of'])} · "
                  f"SHA {sha(past['source_sha'])} · árbol {sha(past['source_tree'])}. "
                  f"Evaluadas {past['evaluated']} · elegibles {past['eligible']} · "
                  f"filtros de mercado {past['tradeable']} · WARM {past['warm']} · HOT {past['hot']} · "
                  f"prioridad de salida {past['exit_priority']}. Sin autoridad de entrada.")


def render_table(p, destination, tab, page, title, columns, detail=(), *, note="", aggregate=False, identity=True, evidence=True):
    from .navigation import view_path
    path = view_path(destination, tab)
    context = selection_context(p) if page.reason == "LIVE_SELECTION_RELEASE_MISMATCH" else ""
    return (context + (notice(note) if note else "") +
            table(page, title, columns, detail, path=path, filters=p.filters, aggregate=aggregate, identity=identity, evidence=evidence))


def selection_scope(p):
    from .components import clock_text
    data = getattr(p, "selection_measurements", {})
    if not data:
        return None
    cohort = p.live_cohort
    return (f"{p.filters.get('currency') or 'ARS'} · selección IOL en rueda · {clock_text(data.get('as_of'))} · "
            + (f"{cohort['evaluated']} variantes distintas evaluadas" if 'evaluated' in cohort
               else "la selección no publicó esta cohorte de moneda"))


def committed_funnel(p):
    from .components import PAGE_REASONS, funnel, e, clock, unverified
    from urllib.parse import urlencode
    if p.filters.get("channel") in {None, "UNIVERSE_SHADOW"}:
        context = selection_context(p)
        if context:
            return context
    scope_live = selection_scope(p)
    if scope_live and p.filters.get("channel") in {None, "UNIVERSE_SHADOW"}:
        from .components import metric
        from .datasets import iol_capacity_gaps
        current = p.live_cohort
        items = (("Elegibles por estrategia", "eligible"), ("Con filtros de mercado cumplidos", "tradeable"),
                 ("WARM", "warm"), ("HOT prospectivos", "hot"), ("Con prioridad de salida", "exit_priority"))
        gaps = iol_capacity_gaps(p, p.live_selection.get("report", {}))
        reason = " ".join(dict.fromkeys(gap for gap in gaps if gap))
        cards = "".join(metric(label, current.get(key), kind="count", reason="La selección no midió esta cohorte.")
                        for label, key in items)
        return ("<section class='panel'><h2>Embudo de observación en rueda</h2><p>" + e(scope_live) + "</p>"
                + (notice(reason) if reason else "") + "<div class='metric-grid'>" + cards + "</div></section>")
    if getattr(p, "selection_due", False) and p.filters.get("channel") in {None, "UNIVERSE_SHADOW"}:
        return notice("Embudo sin un corte verificable. " + PAGE_REASONS.get(p.live_selection.get("reason"), "La selección de rueda no publicó los conteos de esta moneda."))
    if not p.shadow_fresh:
        reason = PAGE_REASONS.get(p.shadow.get("reason") or "SHADOW_CUT_NOT_FRESH", "Falta un corte SHADOW vigente.")
        return notice("Embudo sin un corte verificable. " + reason)
    report = p.shadow["report"].get("operational_funnel", {})
    groups = report.get("by_currency_channel", []) if isinstance(report, dict) else []
    groups = [r for r in groups if isinstance(r, dict) and isinstance(r.get("stages"), dict)]
    if not groups:
        return funnel({}, p.shadow["state"])
    selected = p.funnel_group
    if not selected:
        return ("<div class='notice' role='note'>" +
                unverified("El corte comprometido no contiene la cohorte de moneda y canal solicitada.") + "</div>")
    names = {"READY": "CATALOG_READY", "ELIGIBLE": "STRATEGY_ELIGIBLE", "TRADEABLE": "TRADEABLE",
             "DISCOVERY": "DISCOVERY_TOUCHED", "WARM": "WARM", "HOT": "HOT", "SIGNAL": "SIGNAL_CANDIDATE",
             "ECONOMICS": "ECONOMICS_PASS", "RISK": "RISK_PASS", "PAPER": "PAPER_OPENED"}
    # The producer's Counter only stores reached stages. Within a committed
    # cohort a missing stage is an observed zero, not an absent dataset.
    counts = {stage: selected["stages"].get(native, 0) for stage, native in names.items()}
    timing=p.shadow_liveness
    scope = (f"{selected.get('currency')} / {selected.get('channel')} · {clock(report.get('as_of'))} · CURRENT.json"
             f" · edad {timing['age_seconds']}s / presupuesto {timing['budget_seconds']}s · {timing['basis']}")
    links = "".join(f"<a class='button' href='?{e(urlencode({'currency': r.get('currency'), 'channel': r.get('channel')}))}'>{e(r.get('currency'))} / {e(r.get('channel'))}</a>" for r in groups[:10])
    return f"<nav class='pager' aria-label='Scope del embudo'>{links}</nav>" + funnel(counts, scope)

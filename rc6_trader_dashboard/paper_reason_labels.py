"""Labels for factual and historical PAPER ledger reasons; no admission authority."""
REASONS = {
    "FI_MODEL_LIQUIDITY_ENTRY": "El libro observado permitió modelar la compra.",
    "FI_MODEL_HORIZON_EXIT": "Se cumplió el plazo de tenencia de la simulación.",
    "FI_MODEL_TARGET_EXIT": "La valuación alcanzó el objetivo de salida.",
    "FI_MODEL_STOP_EXIT": "Se alcanzó el límite de pérdida del modelo.",
    "FI_MODEL_BOOK_MISSING": "Faltan puntas de compra y venta para esta variante.",
    "FI_MODEL_PROVIDER_ANALYTICS_UNAVAILABLE": "Faltan las métricas financieras del proveedor para esta especie.",
    "FI_MODEL_PROVIDER_SIMULATION_UNAVAILABLE": "El proveedor no acreditó la simulación de pagos.",
    "FI_MODEL_PROVIDER_FLOW_BALANCE_CONSERVATION_INVALID": "El saldo inicial menos las amortizaciones difiere del saldo final.",
    "FI_MODEL_PROVIDER_FLOW_DATE_OR_PERIOD_MISMATCH": "La fecha o el período de pago no concilia entre recibos o con el plazo contractual.",
    "FI_MODEL_PROVIDER_QUOTE_UNIT_UNAVAILABLE": "Falta acreditar la base de cotización por valor nominal.",
    "FI_MODEL_IOL_FLOW_DATE_OUTSIDE_CONTRACT": "Un pago de IOL queda fuera del plazo contractual.",
    "FI_MODEL_IOL_FLOW_SETTLEMENT_MISMATCH": "El comienzo del flujo no concilia con la liquidación.",
    "FI_MODEL_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED": "El único pago informado requiere respaldo contractual.",
    "FI_MODEL_NATIVE_QUOTE_ONLY": "Sólo hay cotización de la especie. Falta el flujo en su moneda de pago.",
    "FI_MODEL_ISSUER_MATURITY_CONFLICT": "El vencimiento difiere del documento de emisión.",
    "FI_MODEL_ISSUER_FREQUENCY_CONFLICT": "La frecuencia de pago difiere de la emisión.",
    "FI_MODEL_ISSUER_AMOUNT_CONFLICT": "El importe por nominal contradice las condiciones de emisión.",
    "FI_MODEL_ISSUER_DAY_COUNT_UNVERIFIED": "El importe difiere del prorrateo mensual. Falta contrastar la convención de días.",
    "FI_MODEL_ISSUER_CURRENCY_CONFLICT": "La moneda de pago no coincide con la del contrato.",
    "FI_MODEL_ISSUER_IDENTITY_CONFLICT": "La especie no coincide con la identidad de la emisión.",
    "FI_MODEL_ISSUER_PRINCIPAL_CONFLICT": "El capital informado difiere del contractual.",
    "FI_MODEL_ISSUER_DATE_CONFLICT": "La fecha de pago difiere de la emisión.",
    "FI_MODEL_PROVIDER_FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED": "Faltan flujos de pago o las filas de los recibos difieren.",
    "FI_MODEL_PROVIDER_TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH": "El capital al vencimiento difiere del residual acreditado.",
    "FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED": "Falta un cronograma de pagos por valor nominal para esta especie.",
    "FI_MODEL_PROVIDER_CER_PAYMENT_UNVERIFIED": "Falta conciliar el capital ajustado por CER. El valor técnico actual es una estimación del pago.",
    "FI_MODEL_IOL_PROJECTION_NOT_FOUND": "IOL devolvió sin proyección de flujos para esta especie.",
    "FI_MODEL_IOL_ONE_NOMINAL_UNAVAILABLE": "IOL no aportó la simulación de un nominal para conciliar los pagos.",
    "FI_MODEL_IOL_PRINCIPAL_RESIDUAL_MISMATCH": "La suma de las amortizaciones difiere del capital residual informado.",
    "FI_MODEL_IOL_FINAL_PAYMENT_MATURITY_MISMATCH": "El último pago proyectado por IOL tiene una fecha distinta al vencimiento publicado.",
    "FI_MODEL_IOL_ANALYTICS_UNAVAILABLE": "IOL no devolvió la analítica necesaria para contrastar los flujos.",
    "FI_MODEL_BOOK_STALE": "El libro de esta variante está vencido.",
    "FI_MODEL_SESSION_CLOSED": "La sesión del instrumento está cerrada.",
    "FI_MODEL_SPREAD_LIMIT": "La diferencia entre las puntas excede el límite del modelo.",
}


def display_reason_code(code):
    """Translate only known historic labels, never a stored row or a decision."""
    if not isinstance(code, str):
        return code
    prefix = "FI_SHADOW_"
    if code.startswith(prefix):
        current = "FI_MODEL_" + code[len(prefix):]
        if current in REASONS:
            return current
    return code


SCALPING_REASONS = {
    "IOL_SCALPING_WINDOW_WARMING": "Las ventanas aún están reuniendo muestras.",
    "IOL_INTERVAL_VOLUME_UNVERIFIED": "Falta acreditar volumen en las ventanas observadas.",
    "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE": "El catálogo no confirmó la identidad apta de las variantes despachadas en este ciclo.",
    "IOL_SCALPING_MULTIPLE_PRE_SIGNAL_VETOES": "Hubo distintos bloqueos previos a la evaluación. Consultá el resultado de cada variante.",
    "IOL_FRESH_TRADE_SAMPLE_UNAVAILABLE": "Las variantes priorizadas carecen de negocios recientes acreditados en este ciclo.",
    "IOL_SCALPING_REST_CONFIRMATION_PENDING": "Hay ventanas WebSocket completas que esperan confirmación REST de Current y libro.",
    "IOL_SCALPING_EVALUATING": "El worker verificó ventanas intradía.",
}

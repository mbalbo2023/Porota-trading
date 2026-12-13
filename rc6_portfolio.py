"""Read-only portfolio diagnostics. No broker imports, capital changes or order authority."""
from decimal import Decimal, InvalidOperation

from bs_instrument_contracts import CASH_CURRENCIES

# Review questions are different from the scanner's permission to simulate an order.
REVIEW = {
    "ACCIONES": "Contado · margen después de costos y profundidad. Para tenencia, flujos del negocio, dividendos y concentración sectorial.",
    "CEDEARS": "Contado · sesión del subyacente y brecha cambiaria. Para tenencia, ratio, moneda de pago y exposición repetida al mismo emisor.",
    "ETFS": "Tenencia · composición, moneda, gastos y diferencia de rendimiento frente al índice. Revisar solapamiento con acciones.",
    "BONOS": "Renta y capital · flujos en moneda de pago, precio sucio, TIR, duración y riesgo de crédito.",
    "LETRAS": "Necesidad de caja · importe al vencimiento, días reales y reinversión. Contrastar rendimiento neto a igual plazo.",
    "OBLIGACIONES": "Renta corporativa · serie, emisor, rescate anticipado, convención de días y moneda de pago.",
    "FCI": "Liquidez o crecimiento según mandato · clase de cuotaparte, comisiones, cartera y días hasta disponer del rescate.",
    "CAUCIONES": "Caja a plazo · comparar interés neto al vencimiento con la necesidad de efectivo y la alternativa líquida.",
    "FUTUROS": "Cobertura · vencimiento, multiplicador, base, ajuste diario y margen bajo estrés. Un contrato vence.",
    "OPCIONES": "Cobertura o riesgo táctico · prima, subyacente, ejercicio, vencimiento, volatilidad y pérdida máxima.",
}


def _decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def review_horizon(row, months):
    """Return past performance and a deterministic adverse scenario, never a forecast.

    The scenario applies one extra decline as deep as the historical drawdown
    to the terminal value. Only repeat a loss from that exact window.
    """
    if months not in (1, 3, 12):
        raise ValueError("investment horizon")
    change = _decimal(row.get(f"return_{months}m_pct"))
    fall = _decimal(row.get(f"drawdown_{months}m_pct"))
    result = {"entry_authority": False, "stress_pct": None, "status": "Sólo referencia"}
    if row.get("instrument_type") not in {"ACCIONES", "CEDEARS", "ETFS", "FCI"}:
        return {**result, "status": "Usar el flujo o contrato específico de la familia"}
    if (row.get("state") not in ("HISTORICO_OBSERVADO", "COBERTURA_PARCIAL")
            or row.get("currency") not in CASH_CURRENCIES
            or not all(row.get(k) for k in ("symbol", "market", "settlement", "source", "price_basis",
                                            "adjustment_basis", "as_of", f"from_{months}m"))):
        return result
    if change is None or fall is None or not -100 < fall <= 0 or change <= -100:
        return {**result, "status": "Sin tramo comparable para este plazo"}
    stress = (1 + change / 100) * (100 + fall) - 100
    if change <= 0:
        label = "Sin avance en este tramo"
    elif stress <= 0:
        label = "El avance no cubre otra caída igual"
    else:
        label = "Para estudiar · avance resistente al escenario"
    return {**result, "stress_pct": stress, "status": label}


def attribution(store):
    """Count each CLOSED paper_id once, including previous partial liquidation costs.

    Group in SQLite using the same decimal functions as the dashboard. Never
    pool currency, strategy revisions or asset families. No inferred fees.
    """
    required = {"paper_id", "status", "source", "strategy_version", "asset_class", "currency", "net_pnl",
                "gross_pnl", "entry_cost", "exit_cost", "close_reason", "closed_at"}
    if not required <= store.columns("paper_positions"):
        return [], "Faltan columnas del registro de cierres PAPER."
    start = len(store.errors)
    data = store.query("""
        SELECT currency,asset_class,strategy_version,COUNT(*) n,COUNT(DISTINCT paper_id) ids,
            SUM(CASE WHEN decimal_sign(gross_pnl)>0 THEN 1 ELSE 0 END) gross_wins,
            SUM(CASE WHEN decimal_sign(net_pnl)>0 THEN 1 ELSE 0 END) wins,
            SUM(CASE WHEN decimal_sign(net_pnl)<0 THEN 1 ELSE 0 END) losses,
            SUM(CASE WHEN decimal_sign(gross_pnl)>0 AND decimal_sign(net_pnl)<=0 THEN 1 ELSE 0 END) cost_flips,
            SUM(CASE WHEN close_reason='EOD_PAPER' THEN 1 ELSE 0 END) eod,
            SUM(CASE WHEN close_reason IN ('MAX_HOLD_PAPER','SCALPING_MAX_HOLD_PAPER') THEN 1 ELSE 0 END) timed,
            decimal_sum(CASE WHEN close_reason IN ('EOD_PAPER','MAX_HOLD_PAPER','SCALPING_MAX_HOLD_PAPER')
                             THEN net_pnl ELSE '0' END) temporal_net,
            SUM(CASE WHEN close_reason='STOP_PAPER' THEN 1 ELSE 0 END) stops,
            decimal_sum(CASE WHEN close_reason='STOP_PAPER' THEN net_pnl ELSE '0' END) stop_net,
            decimal_sum(CASE WHEN close_reason='STOP_PAPER' THEN gross_pnl ELSE '0' END) stop_gross,
            decimal_sum(CASE WHEN close_reason='EOD_PAPER' THEN net_pnl ELSE '0' END) eod_net,
            decimal_sum(CASE WHEN close_reason IN ('EOD_PAPER','MAX_HOLD_PAPER','SCALPING_MAX_HOLD_PAPER')
                        THEN gross_pnl ELSE '0' END) temporal_gross,
            decimal_sum(gross_pnl) gross,decimal_sum(decimal_add(entry_cost,exit_cost)) fees,
            decimal_sum(net_pnl) net,
            decimal_sum(CASE WHEN decimal_sign(net_pnl)>0 THEN net_pnl ELSE '0' END) gains,
            decimal_sum(CASE WHEN decimal_sign(net_pnl)<0 THEN net_pnl ELSE '0' END) lost,
            MAX(utc_clock(closed_at)) as_of
        FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED'
          AND asset_class IN ('ACCIONES','CEDEARS','ETFS')
          AND (utc_clock(closed_at) <= utc_clock(?) OR utc_clock(closed_at) IS NULL)
        GROUP BY currency,asset_class,strategy_version ORDER BY as_of DESC""", (store.now.isoformat(),))
    if len(store.errors) != start:
        return [], "Error de lectura de los cierres PAPER."
    for row in data:
        gross, fees, net, gains, lost = (_decimal(row[k]) for k in ("gross", "fees", "net", "gains", "lost"))
        if (row["currency"] not in CASH_CURRENCIES or not row["strategy_version"] or row["ids"] != row["n"]
                or None in (gross, fees, net, gains, lost) or fees < 0 or gross - fees != net):
            row["problem"] = "Verificar identidad y conciliación de bruto, costos y neto."
            continue
        row["stop_cost"] = Decimal(row["stop_gross"]) - Decimal(row["stop_net"])
        row["temporal_cost"] = Decimal(row["temporal_gross"]) - Decimal(row["temporal_net"])
        row["timed_net"] = Decimal(row["temporal_net"]) - Decimal(row["eod_net"])
        row["expectancy"] = net / row["n"]
        row["profit_factor"] = gains / -lost if lost else None
        if row["wins"] and row["losses"]:
            win = gains / row["wins"]
            loss = -lost / row["losses"]
            row["break_even_pct"] = 100 * loss / (win + loss)
    return data, ""

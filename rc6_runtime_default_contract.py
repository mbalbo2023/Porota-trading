"""Shared default values; configuration is not entry or host authority."""

ECONOMICS_REPORT_ONLY = "REPORT_ONLY"
PAPER_ECONOMIC_MODES = frozenset({"BINDING", ECONOMICS_REPORT_ONLY})
# Read-only compatibility for immutable receipts, never a runtime setting.
HISTORICAL_ECONOMICS_MODE = "SHADOW"


def live_economics_mode(value=None):
    mode = str(value or ECONOMICS_REPORT_ONLY).upper()
    if mode not in PAPER_ECONOMIC_MODES:
        raise ValueError("PAPER_ECONOMIC_GATE_MODE debe ser BINDING o REPORT_ONLY")
    return mode


def recorded_economics_mode(value):
    """Preserve the recorded token, never infer current runtime authority."""
    if isinstance(value, str) and (value in PAPER_ECONOMIC_MODES or value == HISTORICAL_ECONOMICS_MODE):
        return value
    return None


PAPER_DEFAULTS = {
    "PAPER_INITIAL_CAPITAL_ARS": "1000000", "PAPER_INITIAL_CAPITAL_USD": "1000",
    "PAPER_INITIAL_CAPITAL_USD_MEP": "1000", "PAPER_INITIAL_CAPITAL_USD_CCL": "1000",
    "PAPER_RISK_PER_TRADE": "0.002", "PAPER_MAX_OPEN_POSITIONS": "5", "PAPER_EMERGENCY_MAX_OPEN_POSITIONS": "AUTO",
    "PAPER_MAX_POSITION_PCT": "0.25", "PAPER_MAX_TOTAL_EXPOSURE_PCT": "0.60",
    "PAPER_MAX_HOLD_MINUTES": "360", "PAPER_ACTIVE_SYMBOL_LIMIT": "20",
    "PAPER_FOCUS_MINIMUM_FOR_OPENINGS": "4",
    "PAPER_READINESS_CHECK_SECONDS": "300",
    # RC6: el freno blando deja de abrir; el límite duro recién entonces
    # ordena liquidar. El operador autorizó ampliar el duro a 2,5%.
    "PAPER_DAILY_SOFT_STOP_PCT": "1.5",
    "MAX_DAILY_LOSS_PCT": "2.5",
    "PAPER_SIGNAL_MIN_SAMPLES": "6", "PAPER_SIGNAL_WINDOW_MINUTES": "90",
    "PAPER_SCORE_THRESHOLD": "0.62", "PAPER_BOOK_MAX_AGE_SECONDS": "120",
    "PAPER_TRADE_MAX_AGE_SECONDS": "900", "PAPER_AI_GATE_MODE": "OFF",
    "PAPER_ECONOMIC_GATE_MODE": ECONOMICS_REPORT_ONLY,
    # Decisiones explícitas del operador para RC6. Expectancy y régimen conservan
    # su autoridad observacional; concentración sectorial es BINDING para nuevas entradas.
    "PAPER_EXPECTANCY_POLICY": "OBSERVATION_ONLY",
    "PAPER_MARKET_REGIME_POLICY": "ALERT_ONLY",
    "PAPER_SECTOR_CONCENTRATION_POLICY": "BINDING",
    "PAPER_MAX_POSITIONS_PER_SECTOR": "2",
    "PAPER_MIN_NET_REWARD_RISK": "1.20",
    "PAPER_STOP_LOSS_PCT": "0.02", "PAPER_TARGET_GAIN_PCT": "0.05",
    "PAPER_INTRADAY_FEE_REBATE": "true",
    "PAPER_NEWS_INGEST_ENABLED": "false",
    # Foco configurable. AAPLD/AAPLC agregan identidades MEP/CCL sin quitar
    # conserva las identidades de foco validadas; catálogo, libro y portones siguen
    # siendo obligatorios antes de cualquier fill PAPER.
    "PAPER_FOCUS_SYMBOLS": (
        "GGAL:ACCIONES:A-24HS,YPFD:ACCIONES:A-24HS,"
        "PAMP:ACCIONES:A-24HS,BMA:ACCIONES:A-24HS,"
        "BBAR:ACCIONES:A-24HS,SUPV:ACCIONES:A-24HS,"
        "CEPU:ACCIONES:A-24HS,AAPL:CEDEARS:A-24HS,"
        "AAPLD:CEDEARS:A-24HS,AAPLC:CEDEARS:A-24HS"
    ),
    "PAPER_SCALPING_MODE": "ACTIVE_PAPER",
    "PAPER_INTRADAY_SCAN_SECONDS": "180", "PAPER_INTRADAY_BATCH_LIMIT": "24",
    "PAPER_SCALPING_MIN_NET_MARGIN": "0.005",
    "PAPER_SCALPING_MAX_SPREAD": "0.005",
    "PAPER_SCALPING_SCORE_THRESHOLD": "0.68",
    "PAPER_SCALPING_RISK_PER_TRADE": "0.001",
    "PAPER_SCALPING_MAX_OPEN_POSITIONS": "1",
    "PAPER_SCALPING_MAX_HOLD_MINUTES": "30",
    "PAPER_SCALPING_STOP_LOSS_PCT": "0.008",
    "PAPER_SCALPING_TARGET_GAIN_PCT": "0.02",
    "PAPER_CAUCION_SWEEP_MODE": "ACTIVE_PAPER",
    "PAPER_CAUCION_SWEEP_START_MINUTES_BEFORE_CLOSE": "30",
    "PAPER_CAUCION_SWEEP_CUTOFF_MINUTES_BEFORE_CLOSE": "5",
}

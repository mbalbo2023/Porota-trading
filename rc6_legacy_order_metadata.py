"""Pure historical order-parameter metadata, never SDK or order authority.

Retained for diagnostics of old instrument families. No provider calls,
execution permission, order route, or current-source inference.
"""
from typing import Dict

# Ruta genérica de contado, no un adaptador de todos los productos PPI.
# REST/Python oficiales, revisados 28/08/2026: enumeran DINERO/PAPELES/
# CANTIDAD-TOTAL, no MONTO. La respuesta productiva aportada el 28/08/2026
# usa COLOCAR-CAUCION y vigencias sin tildes, a diferencia del ejemplo web.
# El enum de colocación no define por sí solo
# tasa, capital, plazo ni costos. No presupuestar/confirmar familias
# especializadas con los defaults de una acción, ni siquiera en simulación.
ORDER_PARAM_MAP = {
    "CEDEARS":  {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "ACCIONES": {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "BONOS":    {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "ETF":      {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "LETRAS":  {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "NOBAC":   {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "LEBAC":   {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
    "ON":      {"quantity_type": "PAPELES", "settlement_default": "A-24HS"},
}


def order_param_adapter(instrument_type: str) -> Dict[str, str]:
    """Default sólo de contado; no certifica contrato, costos o habilitación."""
    kind = str(instrument_type).strip().upper()
    if kind not in ORDER_PARAM_MAP:
        raise NotImplementedError('PPI_SPECIALIZED_ORDER_ROUTE_REQUIRED: '+kind)
    return dict(ORDER_PARAM_MAP[kind])

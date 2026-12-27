"""Venue-level option discovery references, not effective-dated series terms."""
import re

OPTION_DESCRIPTION_HINT = re.compile(
    r"^Opción (?P<side>compra|venta) (?P<underlying>[A-Z0-9.]+) "
    r"AR\$ (?P<strike>[0-9]+(?:\.[0-9]+)?) Vto\. "
    r"(?P<expiry>[0-9]{2}/[0-9]{2}/[0-9]{4})$"
)
OPTION_LOT_BY_UNDERLYING_FAMILY = {"ACCIONES": "100", "CEDEARS": "10"}
# BYMA also lists public-debt options. The standard size is discovery data;
# the PAPER long-option admission policy has its own, narrower scope.
BYMA_OPTION_REFERENCE_LOTS = {**OPTION_LOT_BY_UNDERLYING_FAMILY, "BONOS": "1000"}
BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT = "INMEDIATA"

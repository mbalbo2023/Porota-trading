"""Legacy import surface for shared, non-authoritative cost diagnostics."""

from rc6_published_cost_diagnostics import (
    net_take_profit,
    published_cost_diagnostic,
    settlement_diagnostic,
)

__all__ = ["net_take_profit", "published_cost_diagnostic", "settlement_diagnostic"]

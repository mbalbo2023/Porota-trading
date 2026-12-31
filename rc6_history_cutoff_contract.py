"""Immutable historical repair boundary; not a calendar or provider authority."""
from datetime import date


# The reviewed one-time repair and observer completeness receipt share this
# exact archived horizon. Changing this date needs independent review; a
# later market-calendar extension must not silently extend the repair.
HISTORY_REPAIR_CUTOFF = date(2026, 9, 21)

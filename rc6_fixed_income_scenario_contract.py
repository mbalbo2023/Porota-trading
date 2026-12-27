"""Shared immutable fixed-income scenario value type, not an entry authority.

The indicative scenario model computes hypothetical outcomes. PAPER owns
its separate admission decision; constructing this DTO proves neither.
The DTO carries only modeled risk/edge inputs. It is never an entry authority.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from bs_instrument_contracts import InstrumentContract


INDICATIVE_RESULT = "INDICATIVE_RISK_SCENARIO"


@dataclass(frozen=True)
class IndicativeScenario:
    identity: tuple[str, str, str, str, str]
    decision_at: str
    planned_exit_at: str
    exit_mode: str
    quantity_vn: Decimal
    entry_cash: Decimal | None
    exit_cash_scenario: Decimal | None
    projected_flows: tuple[tuple[str, Decimal], ...]
    scenario_net: Decimal | None
    stress_loss: Decimal | None
    fee_policy_sha256: str | None
    projected_obligations: tuple[tuple[str, str, str, str], ...]
    status: str
    reason: str
    signal: str
    pit_status: str = "EXPLICIT_INPUT_CLOCKS_ONLY"
    oos_status: str = "OOS_NO_VERIFICADO"
    cost_scope: str = "PAPER_PUBLIC_ESTIMATE_ACCOUNT_UNVERIFIED"
    observed_book_source: str = "NO_VERIFICADO"
    entry_authority: bool = False
    real_routes_used: tuple = ()


@dataclass(frozen=True)
class ContractProof:
    contract: InstrumentContract
    source_reference: str
    source_sha256: str
    source_at: str
    known_at: str


@dataclass(frozen=True)
class ProjectedFlow:
    obligation_id: str
    kind: str  # COUPON or AMORTIZATION; the latter fully redeems at maturity.
    due_at: str
    cash_per_vn: object
    payment_currency: str
    source_reference: str
    source_sha256: str
    source_at: str
    known_at: str


@dataclass(frozen=True)
class RiskLimits:
    cash_available: object
    max_allocation: object
    max_loss_budget: object
    stress_bid_drop: object
    max_spread_bps: object
    max_holding_days: int
    participation: object
    slippage_fraction: object

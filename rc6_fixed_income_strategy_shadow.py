"""SHADOW-only later receipt replay; shared indicative input model is neutral.

The legacy import surface still exposes exactly the same scenario model and
value types. Replay remains a separate observational consumer and never
creates simulated fills or approves admission.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from rc6_market_quote_contract import Quote
from bq_exit_policy import PaperSessionPolicy
from bs_instrument_contracts import (InstrumentContract, aware_datetime, cash_currency,
                                     decimal_value, family_name, utc_microseconds)
from rc6_fixed_income_event_reducer import EconomicEvent, PositionSeed, reduce_events
from rc6_fixed_income_scenario_contract import ShadowScenario, ContractProof, ProjectedFlow, RiskLimits
from rc6_fixed_income_scenario_model import (PAPER_ONLY, ENTRY_AUTHORITY, REAL_ROUTES_USED, FAMILIES,
    BOOK_SOURCES, SHA256, ZERO, _clock, _provenance, _amount, _identity, _blocked, evaluate_shadow)
from rc6_performance.costs import paper_cost_contract


@dataclass(frozen=True)
class ShadowExitReplay:
    identity: tuple[str, str, str, str, str]
    scenario_net_by_currency: tuple[tuple[str, Decimal], ...]
    receipt_cash_by_currency: tuple[tuple[str, Decimal], ...]
    cost_scope: str = "PAPER_PUBLIC_ESTIMATE_ACCOUNT_UNVERIFIED"
    status: str = "INDICATIVE_BOOK_REPLAY_NOT_LEDGER_REALIZATION"
    receipt_provenance: str = "EXTERNAL_SOURCE_AUTHENTICATION_REQUIRED"
    observed_entry_source: str = "NO_VERIFICADO"
    observed_exit_source: str = "NO_VERIFICADO"
    entry_authority: bool = False
    real_routes_used: tuple = ()


def replay_shadow_exit(plan: ShadowScenario, seed: PositionSeed,
                       receipts: Iterable[EconomicEvent], *, as_of,
                       exit_book: Quote | None = None,
                       exit_book_reference: str | None = None,
                       exit_book_sha256: str | None = None,
                       exit_book_source_kind: str | None = None) -> ShadowExitReplay:
    """Compare a scenario with later proof; never create simulated fills.

    A123 validates declared receipt type, hash shape and PIT ordering; the
    caller must authenticate its source independently. A127 remains the
    separate adapter for closed PAPER BUY/SELL fills and booked trade PnL.
    """
    if plan.status != "SHADOW_HYPOTHESIS" or plan.entry_cash is None:
        raise ValueError("FI_SHADOW_VALID_PLAN_REQUIRED")
    if (seed.symbol, family_name(seed.family), seed.market, seed.trading_currency,
            seed.settlement) != plan.identity or (
        seed.nominal_unit != "VN" or _amount(seed.initial_nominal, "INITIAL_VN") != plan.quantity_vn
        or aware_datetime(seed.opened_at) != aware_datetime(plan.decision_at)
    ):
        raise ValueError("FI_SHADOW_REPLAY_IDENTITY_MISMATCH")
    end = aware_datetime(as_of).isoformat()
    if _clock(end, "AS_OF") < _clock(plan.planned_exit_at, "PLANNED_EXIT_AT"):
        raise ValueError("FI_SHADOW_EXIT_NOT_OBSERVED")
    ledger = reduce_events(seed, receipts, as_of=end)
    if tuple(sorted((row.obligation_id, row.kind, row.effective_at, row.currency)
                    for row in ledger.cash_entries)) != plan.projected_obligations:
        raise ValueError("FI_SHADOW_RECEIPT_OBLIGATIONS_MISMATCH")
    if set(currency for currency, _ in ledger.cash_by_currency) != set(
        currency for currency, _ in plan.projected_flows
    ):
        raise ValueError("FI_SHADOW_RECEIPT_CURRENCIES_MISMATCH")
    if plan.exit_mode == "MATURITY_REDEMPTION":
        if exit_book is not None or ledger.residual_nominal != ZERO:
            raise ValueError("FI_SHADOW_MATURITY_PROOF_REQUIRED")
        exit_cash = ZERO
    else:
        if ledger.residual_nominal != ledger.initial_nominal or exit_book is None:
            raise ValueError("FI_SHADOW_MARKET_EXIT_BOOK_REQUIRED")
        if exit_book_source_kind not in BOOK_SOURCES:
            raise ValueError("FI_SHADOW_EXIT_BOOK_SOURCE_UNVERIFIED")
        _provenance(exit_book_reference, exit_book_sha256,
                    exit_book.book_at, exit_book.observed_at, _clock(end, "AS_OF"))
        if abs(_clock(exit_book.book_at, "EXIT_BOOK_AT")
               - _clock(plan.planned_exit_at, "PLANNED_EXIT_AT")) > 120_000_000:
            raise ValueError("FI_SHADOW_EXIT_NOT_AT_PLANNED_HORIZON")
        if (exit_book.symbol, family_name(exit_book.asset_class), exit_book.market,
                exit_book.currency, exit_book.settlement) != plan.identity or (
            exit_book.time_error(end, max_age_seconds=120) or
            PaperSessionPolicy().execution_error(exit_book, end)
        ):
            raise ValueError("FI_SHADOW_EXIT_BOOK_UNVERIFIED")
        bid = _amount(exit_book.bid, "EXIT_BID")
        contract = exit_book.contract
        if contract is None or contract.key != plan.identity:
            raise ValueError("FI_SHADOW_EXIT_CONTRACT_MISMATCH")
        policy = paper_cost_contract(plan.identity[1], plan.identity[3], end)
        if policy.binding_error(end) or policy.diagnostic()["policy_sha256"] != plan.fee_policy_sha256:
            raise ValueError("FI_SHADOW_EXIT_COST_POLICY_CHANGED")
        gross = bid * plan.quantity_vn * contract.cash_multiplier
        exit_cash = gross - policy.leg_cost(gross, decision_at=end)
    by_currency = dict(ledger.cash_by_currency)
    trade_currency = plan.identity[3]
    by_currency[trade_currency] = (by_currency.get(trade_currency, ZERO)
                                  + exit_cash - plan.entry_cash)
    return ShadowExitReplay(plan.identity, tuple(sorted(by_currency.items())),
                            ledger.cash_by_currency,
                            observed_entry_source=plan.observed_book_source,
                            observed_exit_source=(exit_book_source_kind or "NO_MARKET_EXIT"))

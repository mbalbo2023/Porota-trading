"""Malformed public reference is a typed HOLD, not an unhandled diagnostic error."""
from decimal import Overflow, localcontext
import pytest
from tests.test_rc6_option_expiry_review import option_contract, official_reference, AS_OF
from rc6_option_expiry_review import review_long_option_expiry_reference

@pytest.mark.parametrize("delivery", [[], {}, ["PHYSICAL"], {"mode": "CASH"}])
def test_container_delivery_rule_stays_blocked(delivery):
    contract = option_contract()
    raw = official_reference(contract)
    raw["delivery_rule"] = delivery
    result = review_long_option_expiry_reference(contract, raw, as_of=AS_OF, position_side="LONG")
    assert result.status == "BLOQUEADO"
    assert result.reason_code == "OPTION_EXERCISE_DELIVERY_RULE_UNVERIFIED"
    assert not result.contract_matched
    assert result.indicative_intrinsic_per_unit is None
    assert result.paper_exercise_authorized is False
    assert result.paper_cash_post_authorized is False
    assert result.real_routes_used == ()

@pytest.mark.parametrize("right", ["CALL", "PUT"])
@pytest.mark.parametrize("trap", [False, True])
def test_overflow_price_stays_blocked(right, trap):
    contract = option_contract(right=right)
    raw = official_reference(contract, price="1E+999999999")
    with localcontext() as context:
        context.traps[Overflow] = trap
        result = review_long_option_expiry_reference(contract, raw, as_of=AS_OF, position_side="LONG")
    assert result.status == "BLOQUEADO"
    assert result.reason_code == "OPTION_EXPIRY_UNDERLYING_REFERENCE_INVALID"
    assert not result.contract_matched
    assert result.indicative_intrinsic_per_unit is None
    assert result.paper_exercise_authorized is False
    assert result.paper_cash_post_authorized is False
    assert result.real_routes_used == ()

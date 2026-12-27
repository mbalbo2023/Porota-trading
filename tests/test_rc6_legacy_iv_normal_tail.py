"""Synthetic mathematical regression only: no market authority or trade sizing."""
import itertools
import math
import pytest
from scipy.special import ndtr
import as_greeks_engine as greeks


def independent_price(S, K, T, r, sigma, call):
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if call:
        return S * float(ndtr(d1)) - K * math.exp(-r * T) * float(ndtr(d2))
    return K * math.exp(-r * T) * float(ndtr(-d2)) - S * float(ndtr(-d1))


@pytest.mark.parametrize("x", [-20.0, -10.0, -6.0, 0.0, 6.0, 10.0, 20.0])
def test_tail_probability_against_independent_reference(x):
    reference = float(ndtr(x))
    actual = greeks._norm_cdf(x)
    assert 0.0 <= actual <= 1.0
    assert actual == pytest.approx(reference, rel=greeks.TOLERANCIA, abs=0)


def test_deep_otm_call_quantifies_cancellation_without_changing_iv_bounds():
    # Small but strictly positive theoretical premium; market tick/authority
    # are not part of this mathematical regression.
    S, K, T, r, sigma = 100.0, 140.0, 30 / 365, 0.0, 0.2
    market = independent_price(S, K, T, r, sigma, True)
    actual = greeks.volatilidad_implicita(market, S, K, T, r, True)
    assert actual is not None and math.isfinite(actual) and actual > 0
    repriced = independent_price(S, K, T, r, actual, True)
    assert abs(repriced - market) / market <= greeks.TOLERANCIA
    assert actual == pytest.approx(sigma, rel=greeks.TOLERANCIA)


def test_synthetic_finite_domain_repricings_against_independent_oracle():
    # Diverse expiries, moneyness and scales including the prior IV limits.
    # Only premiums strictly between zero/infinite-volatility bounds identify
    # an IV; tie/saturated float prices are not assigned fabricated roots.
    finite = 0
    for K, T, r, sigma, call in itertools.product(
        (60, 90, 100, 110, 140), (1 / 365, 30 / 365, 0.5, 1),
        (0, 0.29), (0.005, 0.05, 0.2, 0.8, 3, 8), (True, False),
    ):
        S = 100.0
        price = independent_price(S, K, T, r, sigma, call)
        discount = K * math.exp(-r * T)
        low = max(S - discount, 0.0) if call else max(discount - S, 0.0)
        high = S if call else discount
        if not low < price < high:
            assert greeks.volatilidad_implicita(price, S, K, T, r, call) is None
            continue
        finite += 1
        iv = greeks.volatilidad_implicita(price, S, K, T, r, call)
        assert iv is not None and math.isfinite(iv) and iv > 0, (K,T,r,sigma,call,price)
        actual = independent_price(S, K, T, r, iv, call)
        assert abs(actual - price) / price <= greeks.TOLERANCIA, (K,T,r,sigma,call,price)
    assert finite > 0


@pytest.mark.parametrize("call",[True, False])
def test_underflow_or_saturated_unidentified_volatility_remains_fail_closed(call):
    # 100% degenerate lower/upper mathematical boundaries are never tradable data.
    S = K = 100.0
    assert greeks.volatilidad_implicita(0.0, S, K, 0.5, 0.0, call) is None
    assert greeks.volatilidad_implicita(S, S, K, 0.5, 0.0, call) is None
    subnormal = math.nextafter(0.0, 1.0)
    iv = greeks.volatilidad_implicita(subnormal, S, K, 0.5, 0.0, call)
    # At this resolution a positive sigma cannot be inferred from the premium.
    assert iv is None


def test_ieee754_underflow_and_negative_tail_remain_bounded():
    # CDF underflow at the edge of binary64 is allowed, not a positive
    # market price or authorization. A representable subnormal is preserved.
    import sys
    assert 0.0 < greeks._norm_cdf(-38.0) < sys.float_info.min
    xs = [-math.inf, -40.0, -38.0, -37.0, -20.0, 0.0, 20.0, 37.0, 38.0, 40.0, math.inf]
    values = [greeks._norm_cdf(x) for x in xs]
    assert values == sorted(values)
    assert all(math.isfinite(x) and 0.0 <= x <= 1.0 for x in values)
    assert values[0] == 0.0 and values[-1] == 1.0


def test_existing_inverter_rejects_overflowing_contract_inputs():
    assert greeks.volatilidad_implicita(1.0, 100.0, 100.0, 1e308, -1e308) is None
    assert greeks.volatilidad_implicita(1.0, 1e308, 1e-308, 1.0, 0.0) is None

"""Synthetic mathematical inversion; never a trade-authorization test."""
import math
import pytest
import as_greeks_engine as greeks


@pytest.mark.parametrize('sigma,T', [(0.005,1.0),(0.01,1.0),(0.2,1.0),(6.0,0.01),(8.0,0.01)])
@pytest.mark.parametrize('scale', [0.001,1.0,1000000.0])
@pytest.mark.parametrize('call', [True, False])
def test_finite_iv_reversibility_outside_old_limits_and_across_price_scales(sigma,T,scale,call):
    S=K=100.*scale
    p=greeks.precio_teorico(S,K,T,0.,sigma,call)
    result=greeks.volatilidad_implicita(p,S,K,T,0.,call)
    assert result is not None and math.isfinite(result) and result > 0
    repriced=greeks.precio_teorico(S,K,T,0.,result,call)
    assert abs(repriced-p)/p <= greeks.TOLERANCIA
    assert result == pytest.approx(sigma, rel=1e-5)


@pytest.mark.parametrize('call',[True,False])
def test_exact_no_arbitrage_boundaries_have_no_finite_positive_solution(call):
    S,K,T,r=100.,100.,1.,0.
    assert greeks.volatilidad_implicita(0.,S,K,T,r,call) is None
    assert greeks.volatilidad_implicita(100.,S,K,T,r,call) is None
    assert greeks.volatilidad_implicita(101.,S,K,T,r,call) is None


@pytest.mark.parametrize('bad', [float('nan'),float('inf'),-float('inf')])
def test_nonfinite_input_is_not_an_inversion(bad):
    assert greeks.volatilidad_implicita(bad,100.,100.,1.,0.) is None
    assert greeks.volatilidad_implicita(10.,100.,100.,1.,bad) is None


def test_unresolvable_price_cannot_claim_convergence(monkeypatch):
    # Pricing oracle never hits the requested value even though its output
    # brackets it. The final residual must gate the result, not bracket width.
    monkeypatch.setattr(greeks,'precio_teorico',lambda S,K,T,r,sigma,es_call=True: 5. if sigma<0.7 else 15.)
    assert greeks.volatilidad_implicita(10.,100.,100.,1.,0.) is None

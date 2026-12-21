"""Numeric edge regression for legacy technical RSI, not a PAPER entry claim."""
import numpy as np
import pandas as pd
from e_technical_engine import _rsi


def test_strictly_rising_series_has_rsi_100():
    values = _rsi(pd.Series(np.arange(100., 130.)))
    assert values.iloc[0] == 50  # existing first-point neutral convention
    assert (values.iloc[1:] == 100).all()


def test_declining_and_flat_keep_distinct_existing_policies():
    down = _rsi(pd.Series(np.arange(130., 100., -1.)))
    flat = _rsi(pd.Series([100.] * 30))
    assert (down.iloc[1:] == 0).all()
    assert (flat == 50).all()


def test_mixed_history_preserves_ewm_formula():
    # alpha=1/2; first gain=2, then loss=2 yields avg_gain=1 avg_loss=1.
    values = _rsi(pd.Series([100.,102.,100.]), period=2)
    assert values.iloc[-1] == 50

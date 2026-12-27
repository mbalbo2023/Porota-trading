"""Postclose admission without an auxiliary inference engine dependency."""
from datetime import datetime, timezone
import ast
from pathlib import Path
import pytest
import rc6_counterfactual_close as close
UTC = timezone.utc

@pytest.mark.parametrize("at,expected", [
    (datetime(2026,12,28,21,23,tzinfo=UTC), True),
    (datetime(2026,12,28,21,29,59,tzinfo=UTC), True),
    (datetime(2026,12,28,21,22,59,tzinfo=UTC), False),
    (datetime(2026,12,28,21,30,tzinfo=UTC), False),
    (datetime(2026,12,28,16,0,tzinfo=UTC), False),
    (datetime(2026,12,26,21,24,tzinfo=UTC), False),
    (datetime(2026,12,27,21,24,tzinfo=UTC), False),
    (datetime(2026,12,25,21,24,tzinfo=UTC), False),
    (datetime(2030,12,27,21,24,tzinfo=UTC), False),
    (datetime(2026,12,28,21,24), False), (None,False),
])
def test_market_clock_slot(at, expected):
    assert close.scheduled_due(at) is expected

@pytest.mark.parametrize('authority,attribute,result', [
    ('am_us_equity_calendar_rc6','us_equity_phase','OPEN'),
    ('am_us_equity_calendar_rc6','us_equity_phase','UNKNOWN'),
    ('co_market_sessions_hf6','byma_paper_spot_phase','OPEN'),
    ('co_market_sessions_hf6','phase_for','OPEN'),
])
def test_any_unclosed_market_blocks(monkeypatch, authority, attribute, result):
    import importlib
    monkeypatch.setattr(importlib.import_module(authority), attribute, lambda *args: result)
    assert close.scheduled_due(datetime(2026,12,28,21,24,tzinfo=UTC)) is False


def test_gate_dependencies_are_only_clock_authorities():
    tree = ast.parse(Path(close.__file__).read_text())
    gate = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'scheduled_due')
    assert {n.module for n in ast.walk(gate) if isinstance(n, ast.ImportFrom)} == {
        'co_market_sessions_hf6','am_us_equity_calendar_rc6'}

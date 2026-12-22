"""The structural census reuses one native FI grouping, never cached readiness."""
from datetime import datetime, timedelta, timezone
from collections import Counter

import pytest
import rc6_fixed_income_paper_contract as debt
from rc6_fixed_income_paper_model import nominal_terms
from rc6_sector_coverage import _SameCutDebtReferences
from test_rc6_native_fixed_income_paper_model import contract

AT = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
KEY = ("AL30", "BONOS", "BYMA", "ARS", "A-24HS")


def row(symbol="AL30", family="BONOS", currency="ARS", at=AT, settlement="A-24HS"):
    return dict(ticker=symbol, instrument_type=family, market="BYMA", currency=currency,
                settlement=settlement, observed_at=at.isoformat())


def test_cut_preserves_exact_route_conflicts_and_invalid_clocks(monkeypatch):
    source = {"source": "IOL_MCP", "records": [
        row(), row(currency="USD_MEP"), row(family="LETRAS"),
        row(family="OBLIGACIONES", at=AT+timedelta(seconds=1)),
        {**row(), "observed_at": "invalid-clock"}, row("OTHER"),
        row(settlement="INMEDIATA"), row(family="ACCIONES"), None,
    ]}
    original = debt._receipt_groups
    calls = Counter()
    def counted(snapshot, at):
        calls[len(snapshot["records"])] += 1
        return original(snapshot, at)
    monkeypatch.setattr(debt, "_receipt_groups", counted)
    cut = _SameCutDebtReferences(source, AT)
    assert not calls
    expected = original(source, AT)
    keys = [KEY, ("AL30", "BONOS", "BYMA", "USD_MEP", "A-24HS"),
            ("AL30", "LETRAS", "BYMA", "ARS", "A-24HS"),
            ("AL30", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"), ("NONE", *KEY[1:])]
    for key in keys * 3:
        part = cut.for_key(key, AT)
        assert part["source"] == source["source"]
        assert original(part, AT).get(key, []) == expected.get(key, [])
    assert calls == {len(source["records"]): 1}
    assert cut.for_key(KEY, AT+timedelta(seconds=1)) is source


@pytest.mark.parametrize("records", [[], [row()], [row(), row(currency="USD_MEP")],
    [{**row(), "observed_at": "bad"}], [row(at=AT+timedelta(seconds=1))],
    [{"ticker": "X", "instrument_type": ["BONOS"]}, row()]])
def test_nominal_result_and_error_identical(records):
    snapshot = {"source": "IOL_MCP", "records": records}
    projected = _SameCutDebtReferences(snapshot, AT).for_key(KEY, AT)
    c = contract(KEY[0], KEY[1])
    assert c.key == KEY
    def result(source):
        try:
            return "OK", nominal_terms(KEY, c, AT, snapshot=source)
        except (ValueError, TypeError, AttributeError, KeyError) as err:
            return type(err), str(err)
    assert result(snapshot) == result(projected)


def test_invalid_global_shape_falls_back_to_original_and_does_not_retry_grouping(monkeypatch):
    source = {"source": "IOL_MCP", "records": 42}
    cut = _SameCutDebtReferences(source, AT)
    calls = []
    original = debt._receipt_groups
    def counted(*args):
        calls.append(True)
        return original(*args)
    monkeypatch.setattr(debt, "_receipt_groups", counted)
    assert cut.for_key(KEY, AT) is source
    assert cut.for_key(KEY, AT) is source
    assert len(calls) == 1

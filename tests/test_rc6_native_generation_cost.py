"""Factual option underlying identity keeps exact settlement and ambiguity rules."""
import pytest

from rc6_option_paper_strategy import iol_underlying_identity


@pytest.mark.parametrize("underlyings,selected",[
    ([("ACCIONES","INMEDIATA","ARS"),("ACCIONES","A-24HS","ARS")], ("ACCIONES","INMEDIATA","ARS")),
    ([("ACCIONES","A-24HS","ARS")], ("ACCIONES","A-24HS","ARS")),
    ([("ACCIONES","A-24HS","ARS"),("ACCIONES","A-48HS","ARS")], ("ACCIONES","A-24HS","ARS")),
    ([("ACCIONES","INMEDIATA","USD_MEP")], None),
    ([("ACCIONES","INMEDIATA","ARS"),("CEDEARS","INMEDIATA","ARS")], None),
    ([("ACCIONES","INMEDIATA","ARS"),("BONOS","INMEDIATA","ARS")], ("ACCIONES","INMEDIATA","ARS")),
])
def test_factual_option_underlying_settlement_priority_and_ambiguity(underlyings, selected):
    keys = [("GGAL", family, "BYMA", currency, settlement)
            for family, settlement, currency in underlyings]
    # The actual PAPER identity contract allows T+1 observation fallback;
    # it cannot grant an immediate settlement executable entry.
    expected = None if selected is None else ("GGAL", selected[0], "BYMA", selected[2], selected[1])
    assert iol_underlying_identity("GGAL", keys) == expected

"""Synthetic exposure evidence for offline scenarios predating the first RC6 review."""
import pytest


@pytest.fixture
def reviewed_spot_sectors(tmp_path, monkeypatch):
    """Keep W10 binding without using the September review in August replays."""
    path = tmp_path / "reviewed-spot-sectors.csv"
    path.write_text(
        "ticker,family,market,currency,settlement,sector,source,author,effective_at,reviewed\n"
        "GGAL,ACCIONES,BYMA,ARS,A-24HS,FINANCIERO,fixture:spot,TEST,2026-08-01T00:00:00-03:00,true\n"
        "ALUA,ACCIONES,BYMA,ARS,A-24HS,MATERIALES,fixture:spot,TEST,2026-08-01T00:00:00-03:00,true\n"
        "AAPL,CEDEARS,BYMA,ARS,A-24HS,TECNOLOGIA,fixture:spot,TEST,2026-08-01T00:00:00-03:00,true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(path))

import es_policy_context_rc6 as policy


def row(sector):
    return {"sector": sector, "source": "TEST_REVIEWED", "author": "TEST", "effective_at": "2026-09-10"}


def test_exact_reviewed_mapping_wins():
    exact = ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
    assert policy._reviewed_sector_mapping({exact: row("FINANCIALS")}, exact)["sector"] == "FINANCIALS"


def test_reviewed_sector_is_settlement_invariant_when_unambiguous():
    reviewed = ("AAPLD", "CEDEARS", "BYMA", "USD_MEP", "A-24HS")
    immediate = ("AAPLD", "CEDEARS", "BYMA", "USD_MEP", "INMEDIATA")
    resolved = policy._reviewed_sector_mapping({reviewed: row("TECHNOLOGY")}, immediate)
    assert resolved["sector"] == "TECHNOLOGY"
    assert resolved["resolution"] == "REVIEWED_UNAMBIGUOUS_SETTLEMENT_FALLBACK"


def test_sector_fallback_never_crosses_currency_family_or_market():
    base = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
    mapping = {base: row("FINANCIALS")}
    assert policy._reviewed_sector_mapping(mapping, ("GGAL", "ACCIONES", "BYMA", "USD_MEP", "INMEDIATA")) is None
    assert policy._reviewed_sector_mapping(mapping, ("GGAL", "CEDEARS", "BYMA", "ARS", "INMEDIATA")) is None
    assert policy._reviewed_sector_mapping(mapping, ("GGAL", "ACCIONES", "NYSE", "ARS", "INMEDIATA")) is None


def test_ambiguous_reviewed_sectors_remain_fail_closed():
    mapping = {
        ("TEST", "ACCIONES", "BYMA", "ARS", "A-24HS"): row("ENERGY"),
        ("TEST", "ACCIONES", "BYMA", "ARS", "CI"): row("FINANCIALS"),
    }
    target = ("TEST", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
    assert policy._reviewed_sector_mapping(mapping, target) is None
    assert policy._reviewed_sector_mapping(mapping, next(iter(mapping))) is None


def test_conflicting_reviewed_rows_do_not_overwrite_sector(tmp_path, monkeypatch):
    path = tmp_path / "sector-map.csv"
    path.write_text(
        "ticker,family,market,currency,settlement,sector,source,reviewed\n"
        "TEST,ACCIONES,BYMA,ARS,A-24HS,ENERGIA,source-one,true\n"
        "TEST,ACCIONES,BYMA,ARS,A-24HS,FINANCIERO,source-two,true\n"
        "TEST,ACCIONES,BYMA,ARS,INMEDIATA,ENERGIA,source-three,true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(path))

    mapping = policy._explicit_sector_map()
    assert policy._reviewed_sector_mapping(mapping, ("TEST", "ACCIONES", "BYMA", "ARS", "A-24HS")) is None
    assert policy._reviewed_sector_mapping(mapping, ("TEST", "ACCIONES", "BYMA", "ARS", "INMEDIATA")) is None
    assert policy._reviewed_underlying_sector_mapping(mapping, "TEST", "BYMA") is None


def test_option_inherits_sector_only_from_unambiguous_reviewed_underlying():
    mapping = {
        ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"): row("FINANCIERO"),
        ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA"): row("FINANCIERO"),
    }
    resolved = policy._reviewed_underlying_sector_mapping(mapping, "GGAL", "BYMA")
    assert resolved["sector"] == "FINANCIERO"
    assert resolved["resolution"] == "REVIEWED_UNDERLYING_SECTOR"


def test_option_underlying_sector_ambiguity_stays_fail_closed():
    mapping = {
        ("TEST", "ACCIONES", "BYMA", "ARS", "A-24HS"): row("ENERGIA"),
        ("TEST", "CEDEARS", "BYMA", "ARS", "A-24HS"): row("TECNOLOGIA"),
    }
    assert policy._reviewed_underlying_sector_mapping(mapping, "TEST", "BYMA") is None


def test_pinned_sector_map_passes_release_semantic_preflight(monkeypatch):
    from scripts import rc6_w10_sector_map_preflight

    monkeypatch.delenv("POROTA_SECTOR_MAP_PATH", raising=False)
    monkeypatch.delenv("PAPER_SECTOR_CONCENTRATION_POLICY", raising=False)
    assert rc6_w10_sector_map_preflight.main() == 0


def test_wheel_sector_gaps_resolve_only_with_reviewed_identities(monkeypatch):
    import ck_policy_gate_hf6 as gate

    monkeypatch.delenv("POROTA_SECTOR_MAP_PATH", raising=False)
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "BINDING")
    mapping = policy._explicit_sector_map()
    # Identidades observadas en la rueda del 11/12/2026, run 48812379871.
    reviewed = {
        "AL30": ("BONOS", "SOBERANO_ARGENTINA"),
        "AL35": ("BONOS", "SOBERANO_ARGENTINA"),
        "AO29": ("BONOS", "SOBERANO_ARGENTINA"),
        "ADBE": ("CEDEARS", "TECNOLOGIA"),
        "AVGO": ("CEDEARS", "TECNOLOGIA"),
        "BABA": ("CEDEARS", "COMUNICACIONES"),
        "BIDU": ("CEDEARS", "COMUNICACIONES"),
        "YMCJO": ("OBLIGACIONES", "ENERGIA"),
    }
    for ticker, (family, sector) in reviewed.items():
        key = (ticker, family, "BYMA", "ARS", "A-24HS")
        resolved = policy._reviewed_sector_mapping(mapping, key)
        assert resolved["source_identity"] == key
        assert resolved["source"].startswith("https://")
        assert resolved["sector"] == sector
        assert gate.evaluate(sectors={"groups": []}, candidate_sector=sector)["verdict"] == "PASS"

    sectors = policy.sector_observation([mapping[(ticker, "BONOS", "BYMA", "ARS", "A-24HS")]
                                         for ticker in ("AL30", "AL35")])
    assert gate.evaluate(sectors=sectors, candidate_sector=reviewed["AO29"][1], sector_limit=2)["verdict"] == (
        "SECTOR_CONCENTRATION_LIMIT_SOBERANO_ARGENTINA"
    )
    assert policy._reviewed_sector_mapping(mapping, ("AL30", "BONOS", "BYMA", "USD_MEP", "A-24HS")) is None

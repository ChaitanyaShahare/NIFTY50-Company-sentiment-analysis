from src import config

PILOT = ["RELIANCE", "TCS", "HDFCBANK", "BAJFINANCE", "SBILIFE", "ITC", "LT", "SUNPHARMA", "BHARTIARTL",
         "TATASTEEL"]


def test_fifty_unique_constituents():
    uni = config.load_universe(include_extra=False)
    assert len(uni) == 50
    assert len({c.symbol for c in uni.values()}) == 50
    assert all(c.isin.startswith("INE") and len(c.isin) == 12 for c in uni.values())


def test_templates_valid():
    uni = config.load_universe(include_extra=False)
    assert {c.template for c in uni.values()} == set(config.TEMPLATES)
    assert {s for s, c in uni.items() if c.template == "bank"} == {"AXISBANK", "HDFCBANK", "ICICIBANK",
                                                                    "KOTAKBANK", "SBIN"}
    assert {s for s, c in uni.items() if c.template == "insurer"} == {"HDFCLIFE", "SBILIFE"}


def test_every_company_has_entity_sector_and_resolvable_peers():
    for sym, c in config.load_universe().items():
        assert c.reporting_entity and c.sector and c.peer_group, sym
        for p in config.sector_peers(sym):
            assert config.get_company(p) is not None


def test_resolve_by_symbol_and_name():
    assert config.resolve_company("tcs").symbol == "TCS"
    assert config.resolve_company("Tata Consultancy Services").symbol == "TCS"
    assert config.resolve_company("InterGlobe Aviation").symbol == "INDIGO"
    assert config.resolve_company("nonexistent co") is None


def test_pilot_in_universe_and_manifest_well_formed():
    from src.ingestion.fetcher import read_manifest
    syms = set(config.all_symbols())
    assert set(PILOT) <= syms
    manifest = read_manifest()
    assert manifest, "filings manifest is empty"
    assert {r.symbol for r in manifest} <= syms
    assert all(r.url.startswith("https://") for r in manifest)


def test_extra_companies_are_merged(tmp_path, monkeypatch):
    extra = tmp_path / "companies_extra.csv"
    extra.write_text(
        "symbol,company_name,reporting_entity,sector,template,peer_group,kpi_pack,date_added,isin,notes\n"
        "ZYDUSLIFE,Zydus Lifesciences,Zydus Lifesciences Ltd,Healthcare,corporate,pharma,pharma,,,\n"
        "TCS,Duplicate,Duplicate Ltd,IT,corporate,it_services,it,,,\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "EXTRA_COMPANIES_CSV", extra)
    config.load_universe.cache_clear()
    try:
        uni = config.load_universe()
        assert uni["ZYDUSLIFE"].in_nifty50 is False and uni["TCS"].name == "Tata Consultancy Services"
        assert config.resolve_company("Zydus Lifesciences").symbol == "ZYDUSLIFE"
        assert "SUNPHARMA" in config.sector_peers("ZYDUSLIFE") and "ZYDUSLIFE" in config.sector_peers("SUNPHARMA")
        assert "ZYDUSLIFE" not in config.nifty50_symbols() and len(config.nifty50_symbols()) == 50
        extra.write_text(extra.read_text(encoding="utf-8").replace(",corporate,pharma", ",pharma,pharma"),
                         encoding="utf-8")
        config.load_universe.cache_clear()
        import pytest
        with pytest.raises(ValueError):
            config.load_universe()
    finally:
        config.load_universe.cache_clear()

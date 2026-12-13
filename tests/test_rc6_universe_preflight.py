"""An inventory outside the focus must be examined, never granted entry."""
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import porota_rootless_host as host
from scripts import rc6_w10_sector_map_preflight as check
import rc6_sector_coverage as coverage

NOW = datetime(2026, 12, 15, 15, 30, tzinfo=timezone.utc)
SHA, TREE = "a"*40, "b"*40


def catalog(path, size=1):
    from bu_instrument_catalog import init_schema
    path.parent.mkdir(parents=True, exist_ok=True)
    init_schema(SimpleNamespace(connect=lambda: sqlite3.connect(path)))
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE candidate_identity_v2(
            ticker,instrument_type,market,currency,settlement,can_simulate,status,detail,checked_at,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")

        def add(symbol, family="ACCIONES", market="BYMA", currency="ARS", term="A-24HS", live=True):
            key = symbol, family, market, currency, term
            raw = dict(ticker=symbol, type=family, market=market, currency=currency, _discovery_source="PPI_PRIMARY")
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (*key, "REQUEST_CANDIDATE", "", NOW.isoformat(), "a", "AVAILABLE",
                        "READY_PAPER_SPOT" if live else "NONE", json.dumps(raw)))
            if live:
                db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                           (*key, NOW.isoformat()))

        add("GGAL")
        add("GGAL", term="INMEDIATA")
        for i in range(size):
            add(f"ZZ{i}")
        add("BOND", "BONOS", live=False)
        add("XX", "CEDEARS", live=False)
        add("XX", "BONOS", live=False)
        add("CAU", "CAUCIONES", live=False)
        add("FD", "FCI", live=False)
        add("FUT", "FUTUROS", market="A3", live=False)
        add("XYZ", "OPCIONES", market="UNKNOWN", currency="UNKNOWN", live=False)
    return path


def test_new_identity_and_terms_are_mandatory_runtime_inputs():
    from scripts.porota_validate_deploy_artifact import is_runtime_relevant
    assert is_runtime_relevant("POROTA_SECTOR_IDENTITIES_V2.json")
    assert is_runtime_relevant("rc6_shadow_runtime/debt_schedule_coverage_20261213.json")


def test_all_keys_including_distinct_times_ambiguous_and_non_ohlcv(tmp_path):
    path = catalog(tmp_path / "paper.db", size=91)
    before = path.read_bytes()
    result = coverage.snapshot(path, NOW)
    assert result["paper_entry_authority"] is False and path.read_bytes() == before
    assert result["totals"]["physical"] == sum(result["identity_counts"].values()) == 100
    scanned = [r for r in result["rows"] if r["scanner"]]
    assert result["totals"]["scanner"] == len(scanned)
    assert result["by_family"]["ACCIONES"]["unmapped"] == 91
    assert result["sector_gaps"]["SECTOR_PRIMARY_ID_OR_REVIEWED_PRODUCT"] == 91
    assert result["by_family"]["ACCIONES"]["mapped"] == 2
    assert result["ambiguous_groups"] == 1 and result["totals"]["ambiguous"] == 2
    assert len([r for r in scanned if r["symbol"] == "GGAL" and r["sector"] == "FINANCIERO"]) == 2
    assert all(r["entry"] == "HOLD" and r["reason"] == "SECTOR_UNMAPPED_BINDING"
               for r in scanned if r["symbol"].startswith("ZZ"))
    assert all(r["entry"] == "HOLD" for r in result["rows"] if r["symbol"] == "XX")
    assert {r["data_route"] for r in result["rows"]} >= {
        "FUND_NAV", "A3_CONTRACT_CLOSE", "CAUCION_RATE_AND_TERM", "DAILY_ONLY",
        "AMBIGUOUS", "UNVERIFIED_IDENTITY", "SCANNER_AND_DAILY"}
    assert not any(r["entry"] in {"READY", "GO", "PASS"} for r in result["rows"])
    assert coverage.snapshot(path, NOW)["scanner_sha256"] == result["scanner_sha256"]


def test_no_write_no_fabricated_empty_snapshot(tmp_path):
    path = tmp_path / "unknown.db"
    with pytest.raises(sqlite3.OperationalError):
        coverage.snapshot(path, NOW)
    assert not path.exists()
    with pytest.raises(ValueError):
        coverage.snapshot(path, NOW.replace(tzinfo=None))


def test_actual_guard_required_for_every_key(tmp_path, monkeypatch):
    import ck_policy_gate_hf6 as gate
    path = catalog(tmp_path / "db")
    monkeypatch.setenv(gate.SECTOR_ENV, "OBSERVATION_ONLY")
    with pytest.raises(ValueError, match="W10_POLICY_NOT_BINDING"):
        coverage.snapshot(path, NOW)


def test_preflight_scans_candidate_before_switch_no_network(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    path = catalog(tmp_path / host.DB_RELATIVE)
    value = check.census_receipt(path, NOW)
    assert "rows" not in value and value["totals"]["unmapped"] > 0
    def docker_call(*args, timeout):
        assert args[args.index("--entrypoint")+2] == "immutable"
        assert args[args.index("--network")+1] == "none"
        assert "REAL_ORDER_CAPABILITY=BLOCKED" in args and "EXECUTION_MODE=SIMULATION" in args
        assert "POROTA_RC6_MARKET_PROVIDER=IOL_REST" in args
        assert "--read-only" in args and "--rm" in args
        assert args[args.index("--mount")+1] == f"type=bind,src={path.parent},dst=/audit,readonly"
        assert args[-1] == "/audit/observer_v17.db"
        return "W10_UNIVERSE=" + json.dumps(value) + "\nW10_PREFLIGHT=GREEN\n"
    deployed = SimpleNamespace(root=tmp_path, docker=SimpleNamespace(call=docker_call),
                               receipt=dict(source_sha=SHA, source_tree=TREE))
    run = lambda: host.Host.universe_preflight(deployed, "immutable", "ut")
    assert run() == value
    for field, invalid in (("source_sha", "c"*40), ("source_tree", "c"*40),
                           ("paper_entry_authority", True), ("policy", "OBSERVATION_ONLY")):
        original = value[field]
        value[field] = invalid
        with pytest.raises(host.Hold):
            run()
        value[field] = original
    value["totals"]["scanner"] += 1
    with pytest.raises(host.Hold):
        run()
    monkeypatch.setenv("POROTA_SECTOR_MAP_PATH", str(tmp_path / "alternate.csv"))
    with pytest.raises(SystemExit, match="W10_ALTERNATE_POLICY"):
        check.census_receipt(path, NOW)


def test_aggregate_eod_receipt_fits_eight_families_and_rollover_not_raw_data():
    from scripts.porota_rootless_jobs import native_eod_receipt
    from rc6_iol_daily_eod import REFERENCE_FAMILIES
    row = dict(series=40, observed=2, held=24, deferred=6, unqueried=8, retry_due=9, retry_wait=21,
               next_retry_at=NOW.isoformat(), reason_counts={f"TEST_PROVIDER_REASON_{i:02d}": 1 for i in range(24)},
               http_status_counts={"422": 24}, rate_cause_counts={"MINUTE_BUDGET": 6})
    families = {"BCBA|"+f: row.copy() for f in REFERENCE_FAMILIES}
    ext = {k: v * len(families) for k, v in row.items() if type(v) is int}
    ext.update(state="OBSERVED", by_family=families)
    data = dict(schema="rc6.iol.daily-eod.receipt.v1", source="IOL_REST", source_sha=SHA,
                scope="NATIVE_IOL_SYMBOL_MARKET_DAILY", state="NO_VERIFICADO", coverage_state="PARTIAL",
                required_native_series=0, verified_native_series=0, paper_entry_authority=False,
                density_authority=False, all_families_approved=False,
                catalog_extension=ext, catalog_rollover=dict(by_family=families))
    raw = json.dumps(data)
    assert 8192 < len(raw) < 32768 and native_eod_receipt(raw, SHA) == data
    with pytest.raises(host.Hold):
        native_eod_receipt(raw+" "*32768, SHA)
    with pytest.raises(host.Hold):
        native_eod_receipt(json.dumps(dict(data, entries={})), SHA)
    ext["deferred"] += 1
    with pytest.raises(host.Hold):
        native_eod_receipt(json.dumps(data), SHA)


def test_sector_pass_never_hides_observation_only_parent_or_currency(monkeypatch):
    from bu_instrument_catalog import contract_for
    import bu_instrument_catalog
    parent = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
    option = ("GFGCX", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
    debt = ("BONDX", "BONOS", "BYMA", "USD_MEP", "A-24HS")
    monkeypatch.setattr(bu_instrument_catalog, "contract_for", lambda _: SimpleNamespace(underlying="GGAL"))
    mapping = {parent: {"sector": "FINANCIERO"}, debt: {"sector": "SOBERANO_ARGENTINA"}}
    keys = {parent, option, debt}
    report = coverage._census(NOW, dict.fromkeys(keys, {}), keys, keys, mapping, {}, {}, {})
    assert report["totals"]["mapped"] == 3
    assert report["totals"]["scanner_hold"] == 2 and report["totals"]["requires_live"] == 1
    assert report["structural_holds"] == {"OPTION_UNDERLYING_T1_SHADOW_ONLY": 1,
                                          "FI_SHADOW_NATIVE_QUOTE_ONLY": 1}
    now_parent = (*parent[:4], "INMEDIATA")
    assert coverage._contract_block(option, {}, NOW, {"GGAL": [now_parent, parent]}, "GGAL", {}) is None
    monkeypatch.setattr(bu_instrument_catalog, "contract_for", contract_for)


def test_canonical_family_label_does_not_create_a_second_block():
    source = ("ABC", "ON", "BYMA", "ARS", "A-24HS")
    target = ("ABC", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    result = coverage._census(NOW, {}, set(), {target}, {}, {source: ("NATIVE_OHLCV", "EXACT_REFERENCE")},
                              {"NATIVE_OHLCV": 1}, {"EXACT_REFERENCE": 1})
    assert result["daily_series"] == 1
    assert {r["data_route"] for r in result["rows"]} == {"DAILY_ONLY", "ALIAS_REFERENCE"}
    assert {r["entry"] for r in result["rows"]} == {"OUT_OF_SCOPE"}

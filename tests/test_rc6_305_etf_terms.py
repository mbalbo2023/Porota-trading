"""MERV must preserve published constraints without creating market evidence."""
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from be_paper_engine import PaperStore
from bu_instrument_catalog import init_schema
from bf_production_paper_observer import _read_iol_scanner_quote
from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from rc6_dynamic_universe.iol_coverage import scanner_turns
from rc6_dynamic_universe.iol_dispatch import Dispatch, family_rechecks, trace_plan
from rc6_iol_market_data import validate_asset_identity
from rc6_iol_market_gateway import IOLGatewayMarketReader, _venue_rejection_digest
from rc6_trader_dashboard.capacity import REASONS, _vetoes
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register


T0 = ("MERV", "ETFS", "BYMA", "ARS", "INMEDIATA")
T1 = (*T0[:4], "A-24HS")
HOLD = "IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED"


def raw(info):
    return {"symbol": "MERV", "market": "BCBA", "currency": "ARS", "asset_type": "FONDOS COTIZ.",
            "trading_info": info, "units_per_lot": 1, "description": "PRIVATE_LABEL"}


def normalized(payload):
    return IOLRestReadOnly._asset(SimpleNamespace(_get=lambda *_: payload), payload["symbol"], payload["market"])


@pytest.mark.parametrize("key", [T0, T1])
@pytest.mark.parametrize("field,value,cause", [
    ("lot_size", 10, "LOT_STEP_CONFLICT"),
    ("lot_size", .4, "LOT_STEP_CONFLICT"),
    ("minimum_quantity", 2, "QUANTITY_ABOVE_ONE"),
])
def test_native_rejection_reaches_scanner_and_expires_from_original_asset(
        tmp_path, tmp_path_factory, monkeypatch, key, field, value, cause):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "paper.db"))
    init_schema(store)
    request = (key[0], key[1], key[4])
    catalog = {key: {"revision": 1}}
    plan = {"read_scopes": [dict(identity=key, request=request, priority="HOT")]}
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, _):
        register(client, "scanner")
        http.now = http.now.replace(month=12, day=16)
        monkeypatch.setattr("bf_production_paper_observer.now_iso", lambda: http.now.isoformat())
        http.responses["MERV"] = raw({field: value})
        reader = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        generation = client.owner_status()["session_generation"]
        trace_plan(plan, catalog, {}, {request: key}, [request], {}, generation=generation, at=http.now.isoformat())
        dispatch = Dispatch([request], {request: plan["read_scopes"][0]}, plan, generation)
        with pytest.raises(IOLRestError, match=HOLD) as error:
            _read_iol_scanner_quote(reader, store, request=request, identity=key, priority="HOT",
                                    catalog_read_error=False, persist_iol=True)
        assert http.calls == ["token", "MERV"] and not server._assets
        evidence = error.value.scanner_evidence
        assert (evidence["quantity_field"], evidence["quantity_value"], evidence["quantity_condition"]) == (
            field, value, cause)
        assert evidence["term"] == key[4] and evidence["asset_at"] == http.now.isoformat()
        assert "PRIVATE" not in json.dumps(evidence)
        recorded = (http.now + timedelta(seconds=2)).isoformat()
        dispatch.record(request, recorded, "QUOTE_READ", HOLD, read_started=True, source_evidence=evidence,
                        started_at=http.now.isoformat())
        outcomes = dispatch.finish(recorded)
        scanner_turns(outcomes, plan)
        row, = json.loads(json.dumps(outcomes))
        assert row["first_veto"] == HOLD and row["scanner_turn"] == "REJECTED"
        assert row["source_evidence"] == evidence
        causes = _vetoes({"outcomes": [row]})
        code = f"MERV_{key[4]}_{cause}"
        assert causes["ETFS"] == {(code, None): 1} and REASONS[code].startswith(f"MERV {key[4]}")
        assert _vetoes({"outcomes": [dict(row, started_at=recorded)]})["ETFS"] == {(HOLD, None): 1}

        def waiting(seconds=5, opened=(), version=generation, inventory=catalog, previous=plan):
            return family_rechecks(json.loads(json.dumps(previous)), inventory, opened,
                at=http.now + timedelta(seconds=seconds), generation=version, ttl=120)

        assert set(waiting(119.9)) == {key}
        assert not waiting(120) and not waiting(-1)
        assert not waiting(opened=[request]) and not waiting(opened=[key])
        assert not waiting(version="b"*64) and not waiting(inventory={key: {"revision": 2}})
        original, = plan["iol_family_rechecks"]
        assert original["at"] == evidence["asset_at"]
        carried = {}
        trace_plan(carried, catalog, {}, {}, [], waiting(80), generation=generation, at=recorded)
        assert not waiting(120, previous=carried)
        for change in (dict(at=recorded), dict(identity=T0 if key == T1 else T1),
                       dict(reason="IOL_LOCAL_ETF_UNIT_UNVERIFIED"),
                       dict(source_evidence=None), dict(source_evidence=dict(evidence, quantity_value=777))):
            assert not waiting(previous={"iol_family_rechecks": [{**original, **change}]})
        with store.connect() as db:
            for table in ("iol_catalog_receipts", "market_snapshots", "paper_decisions", "paper_fills"):
                assert db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0


@pytest.mark.parametrize("field", ["minimum_quantity", "minimum_investment"])
@pytest.mark.parametrize("value", ["1000", "0", "PRIVATE", True, False, None, -1, float("nan"), float("inf"), [], {}])
def test_adapter_preserves_malformed_minimum_veto_without_payload_or_coercion(field, value):
    asset = normalized(raw({"lot_size": 1, field: value}))
    with pytest.raises(IOLRestError, match=HOLD) as error:
        validate_asset_identity(asset, T1)
    evidence = error.value.scanner_evidence
    assert evidence["quantity_field"] == field and evidence["quantity_value"] is None
    assert "PRIVATE" not in json.dumps(evidence, allow_nan=False)
    assert "PRIVATE" not in json.dumps(asset["provider_trading_info"], allow_nan=False)


@pytest.mark.parametrize("fields", [{}, {"minimum_investment": 0, "minimum_quantity": 0},
                                   {"minimum_quantity": 1, "lot_size": .1}])
def test_no_change_to_compatible_terms_or_other_assets(fields):
    validate_asset_identity(normalized(raw(fields)), T1)
    for changes in ({"symbol": "GGAL"}, {"market": "NYSE"}, {"currency": "USD"}):
        data = {**raw({"minimum_quantity": "2"}), **changes}
        assert normalized(data) == normalized({**data, "trading_info": {}})


def test_rest_lot_route_keeps_minimum_constraints_independent_of_explicit_unit():
    data = raw({"lot_size": 1, "minimum_investment": 12})
    del data["units_per_lot"]
    # A monetary minimum is preserved for execution-time notional validation.
    # The lot itself is still independently required.
    asset = normalized(data)
    validate_asset_identity(asset, T1)
    assert asset["provider_trading_info"]["minimum_investment"] == 12
    data["trading_info"]["minimum_investment"] = 0
    validate_asset_identity(normalized(data), T1)
    data["trading_info"]["lot_size"] = 2
    with pytest.raises(IOLRestError, match="IOL_LOCAL_ETF_UNIT_UNVERIFIED"):
        validate_asset_identity(normalized(data), T1)


def test_gateway_requires_typed_exact_rejection_and_unmodified_proof(tmp_path, tmp_path_factory, monkeypatch):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, T1) as (_, client, http, _):
        register(client, "scanner")
        http.responses["MERV"] = raw({"lot_size": 10, "minimum_quantity": 20, "minimum_investment": 50})
        packet = {}
        send = client._request

        def save(*args, **kwargs):
            packet.update(send(*args, **kwargs))
            return packet

        monkeypatch.setattr(client, "_request", save)
        with pytest.raises(IOLRestError, match=HOLD):
            client.market_read("asset", T1, consumer="scanner", priority="HOT")
        fact = packet["scanner_evidence"]
        assert fact["quantity_field"] == "lot_size"  # retain validation order
        assert "payload" not in packet and packet["paper_ready"] is False and "PRIVATE" not in json.dumps(packet)
        generation = packet["session_generation"]
        proof = _venue_rejection_digest(generation, "scanner", "asset", T1, HOLD, fact)
        assert proof and proof == packet["scanner_evidence_sha256"]
        assert not _venue_rejection_digest(generation, "exit_reader", "asset", T1, HOLD, fact)
        assert not _venue_rejection_digest(generation, "scanner", "depth", T1, HOLD, fact)
        assert not _venue_rejection_digest(generation, "scanner", "asset", T0, HOLD, fact)
        for change in (dict(quantity_value=1), dict(quantity_value=True), dict(quantity_value="PRIVATE"),
                       dict(quantity_field="arbitrary"), dict(unknown="private"), dict(term=T0[4]),
                       dict(quantity_condition="QUANTITY_ABOVE_ONE"), dict(asset_at="2026-12-16")):
            assert not _venue_rejection_digest(generation, "scanner", "asset", T1, HOLD, {**fact, **change})
        for key, changed in (
                (T0, packet), (("MERV", "ACCIONES", *T1[2:]), packet),
                (T1, dict(packet, scanner_evidence={**fact, "quantity_value": 100})),
                (T1, dict(packet, wire_calls=0)), (T1, dict(packet, scanner_evidence_sha256="a"*64)),
                (T1, {k: v for k, v in packet.items() if not k.startswith("scanner_evidence")})):
            monkeypatch.setattr(client, "_request", lambda *a, **kw: changed)
            with pytest.raises(IOLRestError, match="IOL_GATEWAY_RECEIPT_UNVERIFIED"):
                client.market_read("asset", key, consumer="scanner", priority="HOT")
        assert http.calls == ["token", "MERV"]


@pytest.mark.parametrize("bad,cause", [("PRIVATE", "INVALID_TYPE"), (-1, "NEGATIVE"), (float("nan"), "NON_FINITE")])
def test_malformed_minimum_is_a_hold_but_never_suppresses_new_lookup(
        tmp_path, tmp_path_factory, bad, cause):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, T1) as (_, client, http, _):
        register(client, "scanner")
        http.responses["MERV"] = raw({"minimum_quantity": bad})
        with pytest.raises(IOLRestError, match=HOLD) as error:
            client.market_read("asset", T1, consumer="scanner", priority="HOT")
        fact = error.value.scanner_evidence
        assert fact["quantity_condition"] == cause and fact["quantity_value"] is None
        assert "PRIVATE" not in json.dumps(fact, allow_nan=False)
        plan = {"iol_family_rechecks": []}
        request = (T1[0], T1[1], T1[4])
        scopes = {request: {"identity": T1, "priority": "HOT", "catalog_digest": "a"*64}}
        dispatch = Dispatch([request], scopes, plan, fact["generation"])
        dispatch.record(request, http.now.isoformat(), "QUOTE_READ", HOLD, read_started=True, source_evidence=fact)
        assert dispatch.rows[request]["source_evidence"] == fact
        assert plan["iol_family_rechecks"] == []
        assert http.calls == ["token", "MERV"]


def test_missing_unrelated_or_future_evidence_cannot_fund_recheck_or_detailed_display(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, T1) as (_, client, http, _):
        register(client, "scanner")
        http.responses["MERV"] = raw({"minimum_quantity": 30})
        with pytest.raises(IOLRestError, match=HOLD) as error:
            client.market_read("asset", T1, consumer="scanner", priority="HOT")
        fact = error.value.scanner_evidence
        for key, at, evidence in (
                (T0, http.now, fact), (T1, http.now, None),
                (T1, http.now, dict(fact, proof_sha256="0"*64)), (T1, http.now - timedelta(seconds=1), fact)):
            request = (key[0], key[1], key[4])
            scopes = {request: {"identity": key, "priority": "WARM", "catalog_digest": "a"*64}}
            plan = {"iol_family_rechecks": []}
            dispatch = Dispatch([request], scopes, plan, fact["generation"])
            dispatch.record(request, at.isoformat(), "QUOTE_READ", HOLD, read_started=True, source_evidence=evidence)
            outcomes = dispatch.finish(at.isoformat())
            scanner_turns(outcomes, plan)
            assert "source_evidence" not in outcomes[0]
            assert plan["iol_family_rechecks"] == []
            outcomes[0]["source_evidence"] = evidence  # untrusted persisted row
            counts = _vetoes({"outcomes": json.loads(json.dumps(outcomes))})
            assert counts["ETFS"] == {(HOLD, None): 1}


SPYD = ("SPYD", "CEDEARS", "BYMA", "USD_MEP", "A-24HS")
AL30 = ("AL30", "BONOS", "BYMA", "ARS", "A-24HS")
ON = ("YMCJO", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
FAMILY_HOLD = "IOL_ASSET_FAMILY_UNVERIFIED"


def wire_asset(identity, **labels):
    asset = dict(symbol=identity[0], market="BCBA", currency="ARS", units_per_lot=1, **labels)
    if identity == SPYD:
        asset.update(currency="USD", related_symbols={"ars": "SPY", "dollar": "SPYD", "cable": "SPYC"})
    if identity in (AL30, ON):
        asset["units_per_lot"] = 100
    return asset


@pytest.mark.parametrize("identity,primary,alias", [
    (T0, "FONDOS COTIZ.", "ETFS"), (T1, "ETF", "Fondos Cotiz."),
    (SPYD, "CEDEARS", "CEDEAR"), (AL30, "TÍT. PÚBLICOS", "BONOS"),
    (ON, "OBLIGACIONES NEGOCIABLES", "ON"), (ON, "OBL.NEG.", "Obligación negociable"),
])
def test_agreeing_family_aliases_preserve_native_receipt(identity, primary, alias):
    single = normalized(wire_asset(identity, asset_type=primary))
    paired = normalized(wire_asset(identity, asset_type=primary, type=alias))
    assert paired == single and paired["provider_asset_type"] == primary
    validate_asset_identity(paired, identity)
    legacy = normalized(wire_asset(identity, type=alias))
    assert legacy["provider_asset_type"] == alias
    validate_asset_identity(legacy, identity)


@pytest.mark.parametrize("field", ["type", "asset_type", "provider_asset_type"])
@pytest.mark.parametrize("invalid", [None, True, False, 0, 1, "", "  ", [], {"private": "label"}, "PRIVATE LABEL"])
def test_malformed_or_conflicting_family_cannot_hide_behind_a_valid_label(field, invalid):
    asset = wire_asset(T1, asset_type="FONDOS COTIZ.", type="ETFS")
    asset[field] = invalid
    with pytest.raises(IOLRestError, match=FAMILY_HOLD) as rejected:
        normalized(asset)
    assert str(rejected.value) == FAMILY_HOLD
    assert rejected.value.scanner_evidence == {"mapping": "canonical_family.v1", "source_family": "UNVERIFIED"}


@pytest.mark.parametrize("label,expected", [
    ("PRIVATE LABEL", "UNVERIFIED"), (1, "UNVERIFIED"), (True, "UNVERIFIED"),
    (None, "UNVERIFIED"), ("Tít. Públicos", "TÍT. PÚBLICOS"), ("ON", "ON"),
])
def test_family_receipt_from_direct_capture_exposes_only_recognized_labels(label, expected):
    with pytest.raises(IOLRestError, match=FAMILY_HOLD) as rejected:
        validate_asset_identity(wire_asset(T1, type="ETFS", provider_asset_type=label), T1)
    assert rejected.value.scanner_evidence == {"mapping": "canonical_family.v1", "source_family": expected}


@pytest.mark.parametrize("identity,primary,conflict", [
    (T0, "FONDOS COTIZ.", "ACCIONES"), (T1, "FONDOS COTIZ.", "FCI"),
    (SPYD, "CEDEARS", "BONOS"), (AL30, "TÍT. PÚBLICOS", "LETRAS"),
    (ON, "OBLIGACIONES NEGOCIABLES", "CEDEARS"),
])
@pytest.mark.parametrize("consumer", ["scanner", "exit_reader"])
def test_conflicting_wire_family_stops_before_any_asset_cache(
        tmp_path, tmp_path_factory, monkeypatch, identity, primary, conflict, consumer):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, identity) as (server, client, http, _):
        register(client, consumer)
        http.responses[identity[0]] = wire_asset(identity, asset_type=primary, type=conflict)
        request, packet = client._request, {}

        def capture(*args, **kwargs):
            packet.update(request(*args, **kwargs))
            return packet

        monkeypatch.setattr(client, "_request", capture)
        with pytest.raises(IOLRestError, match=FAMILY_HOLD):
            client.market_read("asset", identity, consumer=consumer,
                               priority="HOT" if consumer == "scanner" else "EXIT_CRITICAL")
        assert http.calls == ["token", identity[0]]
        assert packet["state"] == FAMILY_HOLD and packet["paper_ready"] is False
        assert not {"payload", "receipt_sha256", "scanner_evidence"} & packet.keys()
        assert not server._assets and not server._fi_assets and not server._fi_exit_assets
        assert not server._last_scanner_books

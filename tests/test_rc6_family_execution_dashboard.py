"""Money and dates on the operator's family view come from the same verified SHADOW cut."""
from datetime import datetime, timedelta, timezone
from functools import partial
import sqlite3
from urllib.parse import parse_qsl, urlsplit

from bs4 import BeautifulSoup
import pytest

from rc6_shadow_runtime import family_execution as producer
from rc6_shadow_runtime.daily_work import DailyWork
from rc6_shadow_runtime.persistence import EvidenceFiles, digest, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Store


OPEN = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
CLOSED = OPEN + timedelta(days=1)
SHA, TREE = "a" * 40, "b" * 40


@pytest.fixture
def desk(tmp_path, monkeypatch):
    root, db = tmp_path / "shadow", tmp_path / "paper.sqlite"
    sqlite3.connect(db).close()
    for key, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_SHADOW_RUNTIME_ROOT": str(root),
                       "POROTA_BUILD_SHA": SHA, "POROTA_CANDIDATE_TREE_SHA": TREE}.items():
        monkeypatch.setenv(key, value)

    def page(now=CLOSED, path="/trading", **params):
        monkeypatch.setattr(routes, "Store", partial(Store, now=now))
        output = routes.build_page(path, {"family_view": "motores", **params}, db)[0]
        return BeautifulSoup(output, "html.parser").select_one("main")
    return root, page


def sample(stamp=CLOSED):
    source = (OPEN - timedelta(hours=3)).isoformat()
    row = {"family": "FCI", "instrument": "IOLCAMA", "currency": "ARS", "state": "CLOSED",
           "reason": "FCI_SHADOW_REDEMPTION_SETTLED", "basis": "HISTORICAL_REPLAY",
           "source_at": source, "entry_at": source, "exit_at": (OPEN - timedelta(hours=1)).isoformat(),
           "entry_cash": "1000.000001", "exit_cash": "999.123456", "net_pnl": "-0.876545",
           "entry_valuation_date": "2026-12-03", "exit_valuation_date": "2026-12-04",
           "reference": "clase <FCI>", "events": [{"kind": "SHADOW_CASH_SETTLED", "at": source,
                                                     "cash_delta": "999.123456", "currency": "ARS"}]}
    return {"schema": producer.SCHEMA, "mode": "SHADOW", "entry_authority": False, "real_routes_used": [],
            "source_sha": SHA, "source_tree": TREE, "as_of": stamp.isoformat(), "rows": [row],
            "counts": {"FCI": {"CLOSED": 1}}}


def cut(root, payload, kind, *, as_of=None, phase="OPEN"):
    with EvidenceFiles(root) as files:
        if kind == "family":
            files.write(producer.CUT, payload)
            return
        report = {"as_of": as_of or payload["as_of"], "family_execution": payload, "phase": phase,
                  "mode": "SHADOW", "status": "SHADOW_OBSERVING", "source_database_effect": "READ_ONLY",
                  "real_routes": "NOT_CALLED", "real_orders_sent": 0, "provider_requests": 0,
                  "factual_execution": "NOT_CALLED"}
        if kind == "live":
            files.write(LIVE_SELECTION_FILE, {"schema": LIVE_SELECTION_SCHEMA, "report": report, "sha256": digest(report),
                                              "source_sha": SHA, "source_tree": TREE})
        else:
            status = dict(report, report_digest=digest(report), configuration_fingerprint="c" * 64)
            files.write("status.json", status)
            files.publish_generation(report, status)


def facts(page):
    return {row.dt.get_text(strip=True): row.dd for row in page.select("#family-cases tr[data-row] dialog dl > div")}


def test_closed_wheel_shows_exact_replay_cash_source_date_and_escaped_reference(desk):
    root, page = desk
    cut(root, sample(), "family")
    for path in ("/trading", "/universo/familias"):
        view = page(path=path, family="FCI")
        panel = view.select_one("#family-execution")
        assert (panel["data-phase"], panel["data-date-art"], panel["data-scope"]) == ("CLOSED", "2026-12-05", "FAMILY_MODEL_CUT")
        assert panel["data-generation"] == digest(sample())
        assert panel.select_one("a[href='/en-vivo/cierres']")
        detail = facts(view)
        assert detail["Desembolso simulado"].data["value"] == "1000.000001"
        assert detail["Resultado neto simulado"].data.text == "-0,876545"
        assert detail["Resultado neto simulado"].select_one(".result-negative")
        assert detail["Cobro simulado"].data["value"] == "999.123456"
        assert detail["Reloj de la evidencia"].time["datetime"] == sample()["rows"][0]["source_at"]
        assert detail["Antigüedad de la evidencia (s)"].text == "97.200,00"
        assert detail["Base de la simulación"].text == "Reproducción histórica"
        assert detail["Referencia del caso"].text == "clase <FCI>" and detail["Referencia del caso"].find("fci") is None
        assert "Acreditación de caja" in detail["Movimientos de la simulación"].text
        assert detail["Fecha de valuación de salida"].text == "2026-12-04"


def test_latest_verified_cut_wins_without_renewing_a_historical_market_clock(desk):
    root, page = desk
    older = sample(OPEN - timedelta(seconds=15))
    cut(root, older, "family")
    cut(root, sample(OPEN), "live")
    panel = page(OPEN).select_one("#family-execution")
    # A legacy live selector cannot replace the independent family simulation receipt.
    assert panel["data-scope"] == "FAMILY_MODEL_CUT"
    assert panel["data-generation"] == digest(older)
    later = OPEN + timedelta(seconds=10)
    cut(root, sample(later), "family")
    assert page(later).select_one("#family-execution")["data-generation"] == digest(sample(later))
    assert page(CLOSED).select_one("#family-execution")["data-scope"] == "FAMILY_MODEL_ARCHIVE"
    friday = datetime(2026, 12, 4, 21, 24, tzinfo=timezone.utc)
    cut(root, sample(friday), "committed", phase="CLOSED")
    current = page(friday).select_one("#family-execution")
    assert current["data-scope"] == "COMMITTED"
    assert current["data-as-of"] == friday.isoformat()
    DailyWork(root).park(CLOSED)
    archived = page(CLOSED).select_one("#family-execution")
    assert archived["data-scope"] == "HISTORICAL"
    assert archived["data-as-of"] == current["data-as-of"]
    assert archived["data-generation"] == current["data-generation"]


def test_fund_details_show_the_native_daily_value_and_date_of_knowledge(desk):
    root, page = desk
    payload = sample()
    row = payload["rows"][0]
    row.update(valuation_basis="IOL_NATIVE_SYMBOL_DAILY", broker_symbol="IOLCAMA",
               valuation_date="2026-12-03", observed_nav="12.769453",
               observed_nav_known_at="2026-12-04T13:00:00+00:00",
               last_iol_read_at="2026-12-05T13:45:00+00:00", daily_bars_observed=2)
    cut(root, payload, "family")
    native = facts(page(family="FCI"))
    assert native["Fuente y alcance de la valuación"].text == "Histórico diario del símbolo en IOL."
    assert native["Símbolo consultado en IOL"].text == "IOLCAMA"
    assert native["Última fecha de valuación"].text == "2026-12-03"
    assert native["Valuación conocida el"].time["datetime"] == row["observed_nav_known_at"]
    assert native["Última consulta del histórico a IOL"].time["datetime"] == row["last_iol_read_at"]

    row.pop("broker_symbol")
    row.update(instrument="CAFCI5784", valuation_basis="CAFCI_CLASS_CONDITIONAL_NO_IOL_BINDING",
               broker_symbol_context="BAVBALDA", outstanding_units_reported="0")
    cut(root, payload, "family")
    conditional = facts(page(family="FCI"))
    assert "Escenario de una clase publicada por CAFCI" in conditional["Fuente y alcance de la valuación"].text
    assert conditional["Símbolo IOL en estudio"].text == "BAVBALDA" and "Símbolo consultado en IOL" not in conditional
    assert conditional["Cuotapartes emitidas informadas"].text == "0"


@pytest.mark.parametrize("change", [
    {"schema": "old"}, {"mode": "PAPER"}, {"entry_authority": True}, {"real_routes_used": ["route"]},
    {"as_of": (CLOSED + timedelta(seconds=1)).isoformat()}, {"rows": [{"family": "FCI", "state": "INVALID"}]},
])
def test_mismatched_receipt_cannot_display_cash_or_create_a_result(desk, change):
    root, page = desk
    cut(root, {**sample(), **change}, "committed", as_of=CLOSED.isoformat())
    shown = page(CLOSED)
    assert shown.select_one("#family-execution")["data-scope"] == "INVALID"
    assert not shown.select("#family-cases data")


def test_missing_wrong_release_and_no_rate_do_not_become_zero_returns(desk):
    root, page = desk
    assert page().select_one("#family-execution")["data-scope"] == "UNAVAILABLE"
    payload = sample()
    cut(root, {**payload, "source_sha": "f" * 40}, "family")
    assert page().select_one("#family-execution")["data-scope"] == "UNAVAILABLE"
    row = {"family": "CAUCIONES", "instrument": "PESOS1", "state": "HOLD", "reason": "REPO_BID_RATE_MISSING",
           "source_at": None, "reference": "PESOS1", "currency": "ARS"}
    payload["rows"] = [row]
    cut(root, payload, "family")
    detail = facts(page(family="CAUCIONES"))
    assert "la tasa para colocar" in detail["Motivo"].text and detail["Código de estado"].text == "HOLD"
    assert detail["Resultado neto simulado"].data is None and "Sin resultado realizado" in detail["Resultado neto simulado"].text


def test_open_receivable_is_distinct_from_pending_settlement_and_realized_pnl(desk):
    root, page = desk
    payload = sample()
    row = payload["rows"][0]
    row.update(state="OPEN", reason="FCI_SHADOW_REDEMPTION_CASH_PENDING", redemption_cash=row["exit_cash"])
    cut(root, payload, "family")
    detail = facts(page(family="FCI"))
    assert detail["Crédito de rescate pendiente"].data["value"] == row["redemption_cash"]
    assert detail["Cobro simulado"].data is None and "pendiente" in detail["Cobro simulado"].text
    assert detail["Resultado neto simulado"].data is None and "Pendiente" in detail["Resultado neto simulado"].text


def test_filter_pagination_and_search_preserve_family_and_state(desk):
    root, page = desk
    payload = sample()
    first = payload["rows"][0]
    payload["rows"] += [{"family": "FCI", "state": "EVALUATED", "instrument": f"FONDO{i}", "currency": "ARS",
                         "reason": "FCI_OUTSIDE_CASH_PARKING_MANDATE", "source_at": first["source_at"],
                         "reference": f"REF{i}"} for i in range(13)]
    cut(root, payload, "family")
    view = page(family="FCI", state="EVALUATED", q="FONDO")
    assert len(view.select("#family-cases tr[data-row]")) == 10
    more = view.find("a", string="Mostrar 10 más")
    assert all(item in more["href"] for item in ("family_view=motores", "family=FCI", "state=EVALUATED", "q=FONDO", "offset=10"))
    query = dict(parse_qsl(urlsplit(more["href"]).query))
    assert query["family_snapshot"] == view.select_one("#family-execution")["data-family-snapshot"]
    second = page(**query)
    assert len(second.select("#family-cases tr[data-row]")) == 3
    assert second.select_one("#family-execution")["data-offset"] == "10"
    assert second.select_one("#family-execution")["data-pagination-reset"] == "false"
    previous = dict(parse_qsl(urlsplit(second.find("a", string="Mostrar menos")["href"]).query))
    assert previous["family_snapshot"] == query["family_snapshot"]
    assert len(page(**previous).select("#family-cases tr[data-row]")) == 10
    assert not page(family="BONOS", state="EVALUATED").select("#family-cases tr[data-row]")
    assert not page(family="FCI", q="<script>").select("#family-cases tr[data-row]")

def evaluated_rows(count, start=0):
    return [{"family": "FCI", "state": "EVALUATED", "instrument": f"FONDO{i}", "currency": "ARS",
             "reason": "FCI_OUTSIDE_CASH_PARKING_MANDATE", "source_at": OPEN.isoformat(),
             "reference": f"REF{i}"} for i in range(start, start + count)]


def row_symbols(view):
    return [cell.text for cell in view.select("#family-cases tr[data-row] td[data-label='Instrumento']")]


def test_generation_drift_restarts_authenticated_http_navigation_without_mixing_rows(desk, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    root, _page = desk
    app = FastAPI()
    def authorize(_token, header, _cookie):
        if header != "Bearer local-test":
            raise HTTPException(401, "test authorization")
    routes.install(app, authorize, lambda: root.parent / "paper.sqlite")
    monkeypatch.setattr(routes, "Store", partial(Store, now=CLOSED))
    payload = {**sample(), "rows": evaluated_rows(13), "counts": {"FCI": {"EVALUATED": 13}}}
    cut(root, payload, "family")

    with TestClient(app) as client:
        for path in ("/trading", "/universo/familias"):
            # Revert to first receipt for each independent route.
            cut(root, payload, "family")
            start = path + "?family_view=motores&family=FCI&state=EVALUATED&q=FONDO"
            assert client.get(start).status_code == 401
            headers = {"Authorization": "Bearer local-test"}
            def get(url):
                response = client.get(url, headers=headers)
                assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
                return BeautifulSoup(response.text, "html.parser")
            first = get(start)
            assert row_symbols(first) == [f"FONDO{i}" for i in range(10)]
            old_more = first.find("a", string="Mostrar 10 más")["href"]
            old_snapshot = first.select_one("#family-execution")["data-family-snapshot"]
            # A publish inserts a new case and reorders existing rows.
            changed = {**payload, "rows": evaluated_rows(1, 99) + list(reversed(payload["rows"])),
                       "counts": {"FCI": {"EVALUATED": 14}}}
            cut(root, changed, "family")
            restarted = get(old_more)
            panel = restarted.select_one("#family-execution")
            assert panel["data-offset"] == "0" and panel["data-pagination-reset"] == "true"
            assert panel["data-family-snapshot"] != old_snapshot
            assert "Se volvió a la primera página" in panel.text
            assert row_symbols(restarted)[0] == "FONDO99"
            new_more = restarted.find("a", string="Mostrar 10 más")["href"]
            second = get(new_more)
            assert second.select_one("#family-execution")["data-offset"] == "10"
            assert second.select_one("#family-execution")["data-pagination-reset"] == "false"
            assert sorted(row_symbols(restarted) + row_symbols(second)) == sorted(
                row["instrument"] for row in changed["rows"])


def test_replaced_index_restarts_same_generation_without_false_completeness(desk):
    root, page = desk
    payload = {**sample(), "rows": evaluated_rows(12), "rows_total": 25,
               "counts": {"FCI": {"EVALUATED": 25}}}
    base = {k: v for k, v in payload.items() if k not in ("source_sha", "source_tree")}
    index = {"cut": digest(base), "rows": evaluated_rows(13, 12), "sha": SHA, "tree": TREE}
    payload["index_digest"] = digest(index)
    cut(root, payload, "family")
    with EvidenceFiles(root) as files:
        files.write(producer.INDEX, index)
    first = page(family="FCI", q="FONDO", state="EVALUATED")
    panel = first.select_one("#family-execution")
    assert panel["data-visible-total"] == "25"
    old_query = dict(parse_qsl(urlsplit(first.find("a", string="Mostrar 10 más")["href"]).query))
    # Same CUT, but concurrent replacement of the INDEX: no valid overflow.
    with EvidenceFiles(root) as files:
        files.write(producer.INDEX, {**index, "cut": "different-cut"})
    restarted = page(**old_query)
    changed = restarted.select_one("#family-execution")
    assert changed["data-generation"] == panel["data-generation"]
    assert changed["data-family-snapshot"] != panel["data-family-snapshot"]
    assert (changed["data-visible-total"], changed["data-offset"], changed["data-pagination-reset"]) == ("12", "0", "true")
    assert "Cobertura parcial" in restarted.text
    assert row_symbols(restarted) == row_symbols(first)
    next_query = dict(parse_qsl(urlsplit(restarted.find("a", string="Mostrar 10 más")["href"]).query))
    assert len(row_symbols(page(**next_query))) == 2


def test_offset_without_snapshot_and_changed_filters_cannot_skip_to_an_unverified_page(desk):
    root, page = desk
    payload = {**sample(), "rows": evaluated_rows(13), "counts": {"FCI": {"EVALUATED": 13}}}
    cut(root, payload, "family")
    first = page(family="FCI", state="EVALUATED")
    next_query = dict(parse_qsl(urlsplit(first.find("a", string="Mostrar 10 más")["href"]).query))
    for changed in ({"family_snapshot": ""}, {"family_snapshot": next_query["family_snapshot"] + "X"}, {"q": "FONDO1"}):
        restarted = page(**{**next_query, **changed})
        panel = restarted.select_one("#family-execution")
        assert (panel["data-offset"], panel["data-pagination-reset"]) == ("0", "true")

def test_auditor_refuses_cross_generation_offsets_and_accepts_only_explicit_reset():
    from scripts.rc6_dashboard_playwright_postdeploy import family_pagination_reset
    first = {"generation_id": "g1", "family_snapshot": "s1", "visible_total": 25,
             "pagination_reset": False, "offset": 0}
    second = {**first, "offset": 10}
    assert not family_pagination_reset(first, [], 0, "")
    assert not family_pagination_reset(second, [first], 10, "")
    for changed in ({"generation_id": "g2"}, {"family_snapshot": "s2"}, {"visible_total": 24}, {"offset": 0}):
        with pytest.raises(ValueError, match="DASHBOARD_FAMILY_SNAPSHOT_MIXED"):
            family_pagination_reset({**second, **changed}, [first], 10, "")
    reset = {**first, "family_snapshot": "s2", "visible_total": 12, "pagination_reset": True}
    assert family_pagination_reset(reset, [first], 10, "Se volvió a la primera página")
    for invalid in ({**reset, "family_snapshot": "s1"}, {**reset, "offset": 10}):
        with pytest.raises(ValueError, match="DASHBOARD_FAMILY_PAGINATION_RESET_INVALID"):
            family_pagination_reset(invalid, [first], 10, "Se volvió a la primera página")
    with pytest.raises(ValueError, match="DASHBOARD_FAMILY_PAGINATION_RESET_INVALID"):
        family_pagination_reset(reset, [first], 10, "")

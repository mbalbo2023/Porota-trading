"""Money and dates on the operator's family view come from the same verified SHADOW cut."""
from datetime import datetime, timedelta, timezone
from functools import partial
import sqlite3

from bs4 import BeautifulSoup
import pytest

from rc6_shadow_runtime import family_execution as producer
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


def cut(root, payload, kind, *, as_of=None):
    with EvidenceFiles(root) as files:
        if kind == "family":
            files.write(producer.CUT, payload)
            return
        report = {"as_of": as_of or payload["as_of"], "family_execution": payload, "phase": "OPEN",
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
    cut(root, sample(CLOSED), "committed")
    assert page(CLOSED).select_one("#family-execution")["data-scope"] == "COMMITTED"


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
    assert len(page(family="FCI", state="EVALUATED", q="FONDO", offset=10).select("#family-cases tr[data-row]")) == 3
    assert not page(family="BONOS", state="EVALUATED").select("#family-cases tr[data-row]")
    assert not page(family="FCI", q="<script>").select("#family-cases tr[data-row]")

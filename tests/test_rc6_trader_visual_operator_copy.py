"""Screenshot-derived presentation regressions. No change to producer receipts."""
from bs4 import BeautifulSoup

from rc6_trader_dashboard.components import badge
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Page, Projection, Store
from rc6_trader_dashboard.views_live import _reason_display, _workers_display, render as live
from rc6_trader_dashboard.views_trading import render as trading
from tests.test_ws_dash_trader_terminal_08 import NOW, database


def _rows(html):
    return BeautifulSoup(html, "html.parser").select("tr[data-row='true']")


def _cell(row, label):
    return row.select_one(f"td[data-label='{label}']").get_text(" ", strip=True)


def test_decision_and_closure_visible_reason_is_spanish_exact_receipt_retained(database):
    with Store(database, now=NOW) as store:
        p = Projection(store)
        decisions = _rows(live(p, BY_KEY["en-vivo"], "decisiones"))
        assert len(decisions) == 10
        for row in decisions:
            assert _cell(row, "Primer filtro o resultado") == "Bloqueado por liquidez"
            assert "LIQUIDITY_BLOCKED" in row.select_one("dialog").get_text(" ", strip=True)
        closes_html = live(p, BY_KEY["en-vivo"], "cierres")
        assert "5/5 cierres con PnL neto positivo · el denominador incluye los empates" in closes_html
        closes = _rows(closes_html)
        assert len(closes) == 5
        for row in closes:
            assert _cell(row, "Motivo de salida") == "Fin de rueda"
            assert "EOD" in row.select_one("dialog").get_text(" ", strip=True)


def test_reason_presentation_never_rewrites_unknown_or_producer_records():
    page = Page("fixture", [{"first_filter": "LIQUIDITY_BLOCKED", "reason": "LIQUIDITY_BLOCKED"},
                            {"first_filter": "UNRECOGNIZED_REASON", "reason": "UNRECOGNIZED_REASON"}])
    display = _reason_display(page, decision=True)
    assert display.rows[0]["first_filter"] == "Bloqueado por liquidez"
    assert display.rows[0]["first_filter_code"] == "LIQUIDITY_BLOCKED"
    assert display.rows[1]["first_filter"] == "UNRECOGNIZED_REASON"
    assert page.rows[0]["first_filter"] == "LIQUIDITY_BLOCKED"
    assert "first_filter_code" not in page.rows[0]


def test_worker_chips_have_short_visible_labels_and_machine_status():
    for code, label in (
        ("WAITING_WINDOW", "En espera de ventana"),
        ("WAITING_MARKET", "En espera de rueda"),
        ("PAPER_SELECTION_DATASET_UNVERIFIED", "Base PAPER sin acreditar"),
    ):
        chip = BeautifulSoup(badge(code), "html.parser").select_one(".badge")
        assert chip["data-status"] == code
        assert label in chip.get_text(" ", strip=True)
        assert code not in chip.get_text(" ", strip=True)


def test_worker_gap_explained_without_raw_table_in_primary_rows(database):
    with Store(database, now=NOW) as store:
        p = Projection(store)
        page = p.workers()
        original = next(row for row in page.rows if row["worker"] == "Supervisor de salidas")
        short = next(row for row in _workers_display(page).rows if row["worker"] == "Supervisor de salidas")
        assert original["source"] == short["source"] == "paper_supervisor_state"
        # No heartbeat means unknown, never a healthy or fabricated clock.
        assert original["state"] == short["state"] == "NO_VERIFICADO"
        assert original["freshness"] == short["freshness"] == "NO_VERIFICADO"
        assert original["as_of"] is short["as_of"] is None
        assert original["age_seconds"] is short["age_seconds"] is None
        # The canonical projection now distinguishes the four evidence gaps.
        # Its human-readable reasons already need no raw-table shortening.
        reasons = {
            "state_reason": ("Estado", "Estado sin acreditar: Sin reloj de latido"),
            "as_of_reason": ("Última observación", "Sin reloj de latido"),
            "age_seconds_reason": ("Edad (s)", "Edad no calculable: Sin reloj de latido"),
            "freshness_reason": ("Vigencia", "Vigencia sin acreditar: Sin reloj de latido"),
        }
        rows = _rows(live(p, BY_KEY["en-vivo"], "workers"))
        supervisor = next(row for row in rows if _cell(row, "Componente") == "Supervisor de salidas")
        for key, (label, reason) in reasons.items():
            assert original[key] == short[key] == reason
            assert _cell(supervisor, label) == reason
            assert "paper_supervisor_state" not in _cell(supervisor, label)
            cell = supervisor.select_one(f"td[data-label='{label}']")
            assert cell.select_one("[data-status='NO_VERIFICADO']")
            assert cell.select_one("time") is None
        assert "paper_supervisor_state" in supervisor.select_one("dialog").get_text(" ", strip=True)


def test_unverified_caucion_explains_withheld_values_without_recovering_legacy_receipt(database):
    with Store(database, now=NOW) as store:
        p = Projection(store)
        html = trading(p, BY_KEY["trading"], "cauciones")
        row = _rows(html)[0]
        assert "Dato retenido: procedencia económica y de costos sin acreditar." in _cell(row, "Principal")
        assert "Dato retenido: procedencia económica y de costos sin acreditar." in _cell(row, "TNA (%)")
        assert "CAUCION_COST_PROVENANCE_NOT_VERIFIED" in row.select_one("dialog").get_text(" ", strip=True)
        assert "100.000,00" not in html and "12,50 %" not in html
        assert "sensitive-value" not in html
        allocations = _rows(trading(Projection(store, {"caucion_view": "decisiones"}), BY_KEY["trading"], "cauciones"))
        assert {_cell(row, "Motivo") for row in allocations} == {"Ninguna oferta elegible", "Oferta seleccionada"}
        hold = next(row for row in allocations if _cell(row, "Motivo") == "Ninguna oferta elegible")
    assert "NO_ELIGIBLE_OFFER" in hold.select_one("dialog").get_text(" ", strip=True)

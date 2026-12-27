"""Scheduler/health visual facts distinguish historic receipts from current state."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from bs4 import BeautifulSoup

from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.components import Field, value_html
from rc6_trader_dashboard.projection import Page, Projection
from rc6_trader_dashboard.view_common import render_table, SOURCES, source_detail, WORKERS, worker_detail
from rc6_trader_dashboard.views_system import render

NOW = datetime(2026, 12, 2, 15, 13, tzinfo=timezone.utc)


def fields(doc):
    return {dt.get_text(strip=True): dt.find_next_sibling("dd") for dt in doc.select("tr[data-row] dialog dt")}


def test_stale_green_is_neutral_history_and_check_has_exact_date(monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    checked = (NOW - timedelta(days=21)).isoformat()
    row = {"component": "BYMA_OPEN_DATA", "source": "BYMA", "state": "VERDE", "checked_at": checked, "last_success_at": checked}
    store = SimpleNamespace(now=NOW,
                            columns=lambda _: {"component"},
                            page=lambda *args, **kwargs: Page("api_health", [dict(row)], 20, "AVAILABLE"))
    p = Projection(store, {"offset": "10"})
    source_page = p.sources()
    source, = source_page.rows
    assert (source["state"], source["check_freshness"], source["observed_state"]) == ("NO_VERIFICADO", "STALE", "VERDE")
    html = render_table(p, BY_KEY["sistema"], "integraciones", source_page, "Integraciones", SOURCES,
                        source_detail, identity=False, evidence=False)
    doc = BeautifulSoup(html, "html.parser")
    registered = fields(doc)["Último estado registrado"]
    assert registered.get_text(strip=True) == "VERDE" and not registered.select("[data-status], .badge-pass")
    assert doc.select_one("td[data-label='Estado']").find(attrs={"data-status": "NO_VERIFICADO"})
    assert doc.select_one("td[data-label='Chequeo'] time")["datetime"] == checked
    assert fields(doc)["Last Known Good"].time["datetime"] == checked
    assert fields(doc)["Receipt / capture clock"].time["datetime"] == checked


def test_stale_worker_running_is_neutral_historical_state():
    checked = (NOW - timedelta(hours=2)).isoformat()
    p = Projection(SimpleNamespace(now=NOW, one=lambda _: {"state": "RUNNING", "heartbeat_at": checked}))
    worker = p.worker_status("paper_supervisor_state", "Supervisor de salidas")
    assert (worker["state"], worker["observed_state"]) == ("STALE", "RUNNING")
    html = render_table(p, BY_KEY["sistema"], "workers", Page("canonical worker states", [worker], 1, "AVAILABLE"),
                        "Workers", WORKERS, worker_detail, identity=False, evidence=False)
    doc = BeautifulSoup(html, "html.parser")
    published = fields(doc)["Último estado publicado"]
    assert published.get_text(strip=True) == "RUNNING" and not published.select("[data-status], .badge-pass")
    assert doc.select_one("td[data-label='Estado'] [data-status='STALE']")
    assert doc.select_one("td[data-label='Última observación'] time")["datetime"] == checked


def test_scheduler_dates_and_budget_are_machine_readable_without_changing_state():
    row = dict(unit="porota-scheduler-export-rc6.timer", enabled_state="enabled", active_state="active",
               service="porota-scheduler-export-rc6.service", execution_state="COMPLETED", last_result="success",
               exec_main_status="0", service_started_at="Wed 2026-12-02 15:07:10 UTC", service_finished_at="Wed 2026-12-02 15:07:15 UTC",
               last_trigger="Wed 2026-12-02 15:07:10 UTC", next_elapse="Wed 2026-12-02 15:25:00 UTC",
               next_elapse_monotonic="12w 3d 4h 2min", next_elapse_monotonic_at="2026-12-02T15:15:00+00:00")
    for seconds, state in ((120, "TIMER_ACTIVE"),(316,"NO_VERIFICADO")):
        captured=(NOW-timedelta(seconds=seconds)).isoformat()
        data={"state":"OK","recorded_at":captured,"timers":[dict(row)]}
        p=SimpleNamespace(now=NOW,offset=0,filters={},bounded_file=lambda name,root=None:(data,"AVAILABLE"))
        doc=BeautifulSoup(render(p,BY_KEY["sistema"],"scheduler"),"html.parser")
        assert doc.select_one(f"td[data-label='Estado'] [data-status='{state}']")
        assert doc.select_one("td[data-label='Próximo disparo en la captura'] time")["datetime"] == row["next_elapse_monotonic_at"]
        assert doc.select_one("td[data-label='Último disparo en la captura'] time")["datetime"] == "2026-12-02T15:07:10+00:00"
        detail=fields(doc)
        assert detail["Captura del exportador"].time["datetime"] == captured
        assert detail["Vigencia aplicable a la captura (s)"].get_text(strip=True)=="315"
        assert detail["Servicio asociado en la captura"].get_text(strip=True)==row["service"]
        assert detail["Próximo por calendario"].time["datetime"]=="2026-12-02T15:25:00+00:00"
        assert detail["Próximo por reloj monotónico"].time["datetime"]==row["next_elapse_monotonic_at"]
        assert detail["Inicio del servicio según systemd"].time["datetime"]=="2026-12-02T15:07:10+00:00"
        assert detail["Fin del servicio según systemd"].time["datetime"]=="2026-12-02T15:07:15+00:00"
        assert "evidencia histórica" in doc.text


def test_reference_section_preserves_exact_observation_and_attempt_dates():
    old=(NOW-timedelta(days=14)).isoformat()
    latest=NOW.isoformat()
    rec={"sections":{"CEDEARS":{"as_of":old,"last_attempt_at":latest,"state":"REFERENCE_ONLY"},
                    "FUTUROS":{"state":"SOURCE_UNAVAILABLE"}}}
    doc=BeautifulSoup(value_html(rec,Field("sections","Referencia por sección","iol_sections")),"html.parser")
    assert [e["datetime"] for e in doc.select("time")]==[latest,old]
    assert "sin observación válida publicada" in doc.get_text() and "sin reloj de intento" in doc.get_text()


def test_scheduler_closed_reuse_budget_display_is_the_actual_freshness_policy():
    closed=datetime(2026,12,2,23,0,tzinfo=timezone.utc)
    captured=(closed-timedelta(minutes=10)).isoformat()
    rows=[dict(unit=f"porota-{k}.timer", enabled_state="enabled", active_state="active",last_result="success") for k in range(20)]
    data={"state":"OK","recorded_at":captured,"timers":rows}
    p=SimpleNamespace(now=closed,offset=0,filters={},bounded_file=lambda name,root=None:(data,"AVAILABLE"))
    doc=BeautifulSoup(render(p,BY_KEY["sistema"],"scheduler"),"html.parser")
    budgets=[dt.find_next_sibling("dd").get_text(strip=True) for dt in doc.find_all("dt",string="Vigencia aplicable a la captura (s)")]
    assert budgets==["855"]*10
    assert len(doc.select("td[data-label='Estado'] [data-status='TIMER_ACTIVE']"))==10

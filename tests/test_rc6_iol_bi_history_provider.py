"""OFFHOST: IOL BI must not consume legacy PPI receipts or certify IOL history."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import bi_operational_services as reports

DAY = "2026-11-02"
AT = datetime.fromisoformat(DAY + "T18:45:00-03:00")
START = DAY + "T00:00:00-03:00"
END = "2026-11-03T00:00:00-03:00"
IOL_ONLY = "IOL_HISTORY_NOT_CERTIFIED_BY_THIS_REPORT"


@pytest.mark.parametrize("period,key,start,end", [
    ("DIARIO", DAY, START, END),
    ("DIARIO", "2026-11-01", "2026-11-01T00:00:00-03:00", START),
    ("SEMANAL", "2026-10-27_2026-11-02", "2026-10-27T00:00:00-03:00", END),
])
def test_iol_report_does_not_read_legacy_ppi_receipt(monkeypatch, period, key, start, end):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    # A stale still-persisted positive legacy receipt must never certify IOL.
    legacy = Mock(return_value=True)
    monkeypatch.setattr(reports, "_postclose_history_source_ready", legacy)
    assert reports._report_eod_source_status(object(), period, key, start, end, AT) == IOL_ONLY
    legacy.assert_not_called()


def test_legacy_ppi_exact_scope_unchanged(monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    legacy = Mock(return_value=True)
    monkeypatch.setattr(reports, "_postclose_history_source_ready", legacy)
    store = object()
    assert reports._report_eod_source_status(store, "DIARIO", DAY, START, END, AT) == (
        reports.PPI_EOD_SOURCE_VERIFIED)
    legacy.assert_called_once_with(store, AT)
    legacy.reset_mock()
    assert reports._report_eod_source_status(store, "SEMANAL", DAY, START, END, AT) == (
        reports.PPI_EOD_SOURCE_PROVISIONAL)
    legacy.assert_not_called()


def empty_period(*_args, **_kwargs):
    return {"positions": [], "closed": [], "wins": None, "win_rate": None,
            "pnl": 0, "decisions": [], "news": [], "gates": []}


def test_iol_report_json_registry_and_actual_pdf_label(tmp_path, monkeypatch):
    from be_paper_engine import PaperStore
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return AT.astimezone(tz) if tz else AT

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(reports, "datetime", Clock)
    monkeypatch.setattr(reports, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(reports, "_period_data", empty_period)
    legacy = Mock(return_value=True)
    monkeypatch.setattr(reports, "_postclose_history_source_ready", legacy)
    # Inspect emitted paragraphs while exercising the actual PDF build.
    captured = []
    build = SimpleDocTemplate.build
    def record(self, flowables, *args, **kwargs):
        captured.extend(item.text for item in flowables if isinstance(item, Paragraph))
        return build(self, flowables, *args, **kwargs)
    monkeypatch.setattr(SimpleDocTemplate, "build", record)
    store = PaperStore(str(tmp_path / "paper.db"))
    pdf, ai = reports.generate_report(store, "DIARIO", DAY, START, END)
    assert Path(pdf).read_bytes().startswith(b"%PDF")
    payload = json.loads(Path(ai).read_text())
    assert payload["fuente_historial_eod"] == IOL_ONLY
    assert payload["ordenes_reales"] == "NO_VERIFICADO"
    assert any("Fuente histórica EOD IOL REST: " + IOL_ONLY in line for line in captured)
    assert not any("Fuente histórica EOD PPI:" in line for line in captured)
    assert any("no certifica PnL ni órdenes reales" in line for line in captured)
    with store.connect() as connection:
        state, detail = connection.execute("SELECT state,detail FROM report_registry").fetchone()
    assert state == "AMARILLO"
    assert IOL_ONLY in detail
    legacy.assert_not_called()


def test_pdf_label_tracks_story_not_current_environment(tmp_path, monkeypatch):
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    captured = []
    monkeypatch.setattr(SimpleDocTemplate, "build", lambda self, blocks:
                        captured.extend(x.text for x in blocks if isinstance(x, Paragraph)))
    story = reports._report_story("Fixture", DAY, empty_period(), eod_source_status=IOL_ONLY)
    reports._pdf(story, tmp_path / "fixture.pdf")
    assert any("Fuente histórica EOD IOL REST: " + IOL_ONLY in line for line in captured)
    assert not any("Fuente histórica EOD PPI:" in line for line in captured)

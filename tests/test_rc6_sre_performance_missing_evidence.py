"""The local SRE view must not substitute zero for absent measurements."""
import pytest
import bg_paper_dashboard as bg


def render(monkeypatch, cycles, snapshot):
    def rows(sql, *args, **kwargs):
        if "FROM universe_cycle_metrics" in sql:
            return cycles
        if "FROM sre_snapshots" in sql:
            return [snapshot] if snapshot else []
        return []
    monkeypatch.setattr(bg, "_rows", rows)
    monkeypatch.setattr(bg, "_table", lambda table: table in ("sre_snapshots", "universe_cycle_metrics"))
    monkeypatch.setattr(bg, "_document", lambda title, content, **kwargs: content)
    monkeypatch.setattr(bg, "_sre_current_probe_state", lambda *args: "NO_VERIFICADO")
    return bg.sre_page("performance")


def test_missing_samples_are_unverified_not_healthy_zero(monkeypatch):
    html = render(monkeypatch, [], {})
    assert "Sin medición" in html and "NO_VERIFICADO" in html
    assert "0/0" not in html and "0,0%" not in html
    assert "Presupuesto: 75%" not in html
    assert "card-green" not in html


def test_valid_cycle_summaries_do_not_use_dashboard_refresh_as_worker_budget(monkeypatch):
    monkeypatch.setattr(bg, "REFRESH_SECONDS", 0)
    html0 = render(monkeypatch, [{"duration_seconds": 2.0, "failed_count": 1, "selected_count": 10}],
                   {"memory_rss_bytes": 1048576})
    monkeypatch.setattr(bg, "REFRESH_SECONDS", 360)
    html1 = render(monkeypatch, [{"duration_seconds": 2.0, "failed_count": 1, "selected_count": 10}],
                   {"memory_rss_bytes": 1048576})
    assert html0 == html1
    assert "1/10" in html0 and "intervalo operativo no acreditado" in html0
    assert "Máximo residente" in html0 and "no acredita RSS actual" in html0


@pytest.mark.parametrize("bad", ({"duration_seconds": None, "failed_count": 0, "selected_count": 1},
                                 {"duration_seconds": 1.0, "failed_count": 2, "selected_count": 1},
                                 {"duration_seconds": -1.0, "failed_count": 0, "selected_count": 1}))
def test_invalid_samples_are_not_silently_rounded_into_valid_metrics(monkeypatch, bad):
    html = render(monkeypatch, [bad], {"memory_rss_bytes": None})
    assert "NO_VERIFICADO" in html and "Sin medición" in html and "card-green" not in html

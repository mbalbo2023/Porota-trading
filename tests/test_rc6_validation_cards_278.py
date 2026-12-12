"""Current milestone rendering stays independent of earlier campaign and static evidence."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from bs4 import BeautifulSoup
import pytest

from em_validation_campaign_rc6 import MILESTONES, MILESTONE_BY_CODE
import rc6_validation_dynamic as dynamic
from rc6_validation_review import current_review
from rc6_validation_runtime import criterion
from rc6_trader_dashboard import views_validation as view

NOW = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
RELEASE = {"candidate_sha": "a" * 40, "deployment_sha": "b" * 40,
           "recorded_at": (NOW - timedelta(hours=2)).isoformat()}


def check(status="VERIFICADO", **kw):
    return criterion(status, observed_at=NOW - timedelta(seconds=15), source="LOCAL/observer",
                     release=RELEASE, **kw)


def projection(tmp_path):
    safety = {name: check() for name in MILESTONE_BY_CODE["M1"].exit_criteria}
    infra = {name: check() for name in MILESTONE_BY_CODE["M0"].exit_criteria}
    infra["backups/restore"] = criterion("SUSPENDIDO_POR_OPERADOR", source="policy.json",
                                        detail="Suspensión de la restauración.")
    infra["timers"] = check("STALE", detail="Falta renovar el inventario del host.")
    live = {"technical_evidence": {"M0": infra, "M1": safety, "M7": {"scheduler host truth": check()}},
            "daily_evidence": {"status": "OBSERVADO", "observed_at": NOW.isoformat(),
                               "milestones": {"M1": {"criteria_evidence": deepcopy(safety)}}},
            "installed_deployment_sha": RELEASE["deployment_sha"]}
    previous = {"M1": {"claim_status": "STALE", "evidence_status": "STALE", "state": "YELLOW",
                        "implementation_status": "IMPLEMENTED", "work_status": "COMPLETED",
                        "deviation": "", "blocker": "Ninguno", "compliance_pct": None,
                        "criteria_evidence": {k: {**v, "status": "STALE"} for k, v in safety.items()},
                        "last_check": {"compliance_pct": 100, "session_date": "2026-12-11", "source": None}},
                "M10": dynamic.policy_block({"milestone": "M10"}),
                "M11": dynamic.policy_block({"milestone": "M11"})}
    return {**live, "milestones": previous,
            "snapshot_status": "STALE", "session_date": "2026-12-11",
            "generated_at": (NOW - timedelta(days=1)).isoformat(),
            "freshness_reasons": ["Campaña de release anterior", "Sin rueda PAPER normal en la fecha ART"],
            "calendar_state": "NON_TRADING_DAY", "summary": {"milestones_green": 0},
            "current_review": current_review(live, previous, RELEASE, NOW, tmp_path / "paper.db")}


def page(snapshot, monkeypatch, campaign=False):
    monkeypatch.setattr(view.projection, "read", lambda *, now: snapshot)
    return BeautifulSoup(view.render_receipts(SimpleNamespace(now=NOW), activity_url="/sistema/validacion",
        campaign_url="/sistema/validacion?channel=campaign", campaign=campaign), "html.parser")


def test_all_milestones_show_measured_work_separately_from_daily_and_historical_evidence(tmp_path, monkeypatch):
    snapshot = projection(tmp_path)
    original = deepcopy(snapshot)
    for history in (False, True):
        doc = page(snapshot, monkeypatch, history)
        summary = doc.select_one("[data-review-summary='paper']").get_text(" ", strip=True)
        assert "1/10" in summary and "8/46" in summary
        assert len(doc.select("[data-review-state]")) == 12
        assert len(doc.select("[data-evidence-kind='review-criterion']")) == 46
        assert "GRIS" not in doc.get_text()
        for milestone in MILESTONES:
            code = milestone.code
            card = doc.select_one(f"article[data-milestone='{code}']")
            dialog = card.select_one(f"#validation-{code}-dialog")
            assert "productor de esta fila" not in dialog.get_text()
            assert "Reloj sin acreditar" not in dialog.get_text()
            assert {c["data-criterion"] for c in dialog.select("[data-evidence-kind='campaign-criterion']")} == set(milestone.exit_criteria)
            criteria = dialog.select("[data-evidence-kind='review-criterion']")
            assert len(criteria) == (0 if code in {"M10", "M11"} else len(milestone.exit_criteria))
            assert all(c["data-review-source"] and c.dd.get_text(strip=True) for c in criteria)
            assert card.select_one("[data-review-reason]").get_text(strip=True)
            status = card.select_one("[data-review-state]")["data-review-state"]
            if code in {"M10", "M11"}:
                assert status == "BLOCKED_BY_POLICY"
                assert not card.select_one("[data-daily-progress]")
            elif code == "M1":
                assert status == "VERIFIED_CURRENT"
                assert "4/4" in card.select_one("[data-review-progress]").get_text()
                assert card.select_one("[data-historical-compliance]")["data-historical-compliance"] == "100"
                assert card.select_one("[data-current-compliance]") is None
                assert "Completado en ese corte" in dialog.get_text()
            elif code in {"M0", "M7"}:
                assert status == "PARTIAL"
            else:
                assert status == "PENDING"
        assert "inventario del host" in doc.select_one("[data-review-reason='M0']").get_text()
        assert "firma de revisión humana" in doc.select_one("#validation-M8-dialog").get_text()
        assert "bloqueados por política" in summary
    assert snapshot == original


@pytest.mark.parametrize("problem", ["counter", "future", "stale", "foreign", "unavailable", "partial", "old_review", "daily_substitute"])
def test_neither_daily_four_of_four_nor_historical_hundred_percent_can_override_safety(tmp_path, monkeypatch, problem):
    snapshot = projection(tmp_path)
    review = snapshot["current_review"]
    row = review["milestones"]["M1"]
    counter = row["criteria_evidence"]["real_orders_sent=0"]
    if problem == "counter":
        counter.update(status="INCUMPLIDO", detail="real_orders_sent=1")
    elif problem == "future":
        counter.update(observed_at=(NOW + timedelta(seconds=1)).isoformat())
    elif problem == "stale":
        counter.update(status="STALE")
    elif problem == "foreign":
        counter.update(deployment_sha="c" * 40)
    elif problem == "unavailable":
        snapshot.pop("current_review")
    elif problem == "partial":
        row["criteria_evidence"].pop("order routing blocked")
    elif problem == "daily_substitute":
        counter.update(review_source="DAILY")
    else:
        review["deployment_sha"] = "c" * 40
    card = page(snapshot, monkeypatch).select_one("article[data-milestone='M1']")
    assert card.select_one("[data-review-state]")["data-review-state"] != "VERIFIED_CURRENT"
    assert "4/4" in card.select_one("[data-daily-progress]").get_text()
    assert "100 %" in card.select_one("[data-historical-compliance]").get_text()
    if problem == "counter":
        assert card.select_one("[data-review-state]")["data-review-state"] == "FAILED"
        assert "real_orders_sent=1" in card.select_one("[data-review-reason]").get_text()

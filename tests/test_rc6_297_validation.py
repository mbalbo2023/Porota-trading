"""M2 at the #296 changeover. Old data may explain a gap, never fill it."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from em_validation_campaign_rc6 import MILESTONE_BY_CODE
import rc6_validation_dynamic as dynamic
from rc6_validation_review import current_review
from rc6_validation_runtime import criterion
from rc6_trader_dashboard import views_validation as view

NOW = datetime(2026, 12, 15, 3, 48, 22, tzinfo=timezone.utc)
INSTALLED = NOW.replace(minute=37, second=1)
MARKER = dict(recorded_at=INSTALLED.isoformat(), candidate_sha="a"*40, deployment_sha="b"*40,
              image_id="sha256:"+"c"*64, candidate_tree_sha="d"*40, download_receipt_sha256="e"*64,
              market_provider="IOL_REST", mode="PRODUCTION_PAPER", real_order_capability="BLOCKED",
              real_order_routes="NOT_CALLED", real_orders_sent=0)
READ = "IOL REST read-only"


def coverage(*, start=INSTALLED, published=NOW, release=MARKER, changes=None):
    scope = list(changes) if changes else ["BMA"]
    rows = []
    for sym in scope:
        row = dict(symbol=sym, family="ACCIONES", market="BCBA", currency="ARS", term="t1",
                   source="IOL_REST", captured_at=published.isoformat(), state="READY",
                   quote={"last": 12, "provider_observed_at": published.isoformat()})
        for patch in changes[sym] if changes else [{}]:
            rows.append({**row, **patch})
    payload = dict(source="IOL_REST", mode="SHADOW", decision_effect="OBSERVE_ONLY", market="BCBA",
                   term="t1", refreshed_at=published.isoformat(), symbols=rows,
                   progress=dict(generation_started_at=start.isoformat(), scheduled_symbols=scope,
                                 cycle_id=3, release=release, scheduled=len(scope),
                                 universe_fingerprint=sha256(",".join(scope).encode()).hexdigest()[:16]))
    return dynamic.iol_coverage_from_payload(payload, now=NOW, release=MARKER)


def cut(summary, at=NOW, failed=False):
    safety = {name: criterion("VERIFICADO", source="observer", observed_at=at, release=MARKER)
              for name in MILESTONE_BY_CODE["M1"].exit_criteria}
    if failed:
        safety["real_orders_sent=0"]["status"] = "INCUMPLIDO"
    return {"M1": {"criteria_evidence": safety},
            "M2": {"evaluated_at": at.isoformat(), "context_evidence": {"iol_coverage": summary}}}


def review(tmp_path, daily, intraday=None, unsafe=False):
    live = {"technical_evidence": {"M1": cut({}, failed=unsafe)["M1"]["criteria_evidence"]},
            "daily_evidence": {"status": "OBSERVADO", "milestones": daily}, "live_iol": intraday}
    before = deepcopy(live)
    result = current_review(live, {}, MARKER, NOW, tmp_path / "paper.db")
    assert before == live and not result["entry_authority"] and not result["campaign_modified"]
    assert sum(row["required_count"] for row in result["milestones"].values()) == 46
    return result["milestones"]["M2"]


def test_one_cause_per_scheduled_key_and_no_copy_of_raw_errors():
    receipt = coverage(changes={
        "AAA": [{}], "BBB": [], "CCC": [{}, {}], "DDD": [{"currency": ""}],
        "EEE": [{"captured_at": (INSTALLED - timedelta(seconds=2)).isoformat()}],
        "FFF": [{"state": "SOURCE_UNAVAILABLE", "reason": "DO_NOT_COPY"}],
        "GGG": [{"captured_at": None}], "HHH": [{"quote": {"last": 10}}],
        "III": [{"quote": {"provider_observed_at": NOW.isoformat(), "last": 0}}],
        "JJJ": [{"source": "OTHER"}]})
    assert receipt["observed"] == 1 and receipt["missing_keys"] == 9
    assert receipt["missing_by_reason"] == dict(
        ABSENT=1, DUPLICATE=1, IDENTITY=1, PREVIOUS=1, UNAVAILABLE=1,
        CAPTURE_CLOCK=1, SOURCE_CLOCK=1, PRICE=1, SOURCE=1)
    assert "DO_NOT_COPY" not in str(receipt)
    html = view._evidence_item("Cobertura", receipt, "review-context", key="iol_coverage")
    assert "1 sin fila" in html and "1 sin precio" in html and "1 sin reloj de origen" in html


def test_previous_generation_is_explained_without_changing_historical_or_daily_result(tmp_path):
    prior = datetime(2026, 12, 14, 20, 0, 15, tzinfo=timezone.utc)
    summary = coverage(start=prior-timedelta(minutes=4), published=prior,
                       release={**MARKER, "deployment_sha": "f"*40})
    result = review(tmp_path, cut(summary))
    assert result["verified_count"] == 0 and result["criteria_status"][READ] == "NO_VERIFICADO"
    note = result["criteria_evidence"][READ]["detail"]
    assert "otra fecha ART" in note and "otra versión" in note and "antes de instalar" in note
    assert "generación" in note
    assert result["context_evidence"]["iol_coverage"]["status"] == "STALE"


def test_reinstalled_release_requires_new_generation_and_legacy_gaps_remain_unknown(tmp_path):
    previous = coverage(start=INSTALLED-timedelta(seconds=1))
    assert "antes de instalar" in review(tmp_path, cut(previous))["criteria_evidence"][READ]["detail"]
    legacy = dict(previous, target=12060, missing_keys=12060, observed=0, previous_keys=12056)
    legacy.pop("missing_by_reason", None)
    html = view._evidence_item("Cobertura", legacy, "review-context", key="iol_coverage")
    assert "4 sin desglose" in html and "4 sin fila" not in html


@pytest.mark.parametrize("publication_unsafe,runtime_unsafe", [(False, False), (True, False), (False, True)])
def test_fresh_live_receipt_beats_later_recalculation_of_an_older_cache(tmp_path, publication_unsafe, runtime_unsafe):
    prior = NOW - timedelta(days=1)
    daily = cut(coverage(start=prior, published=prior))
    fresh = NOW - timedelta(seconds=10)
    live = cut(coverage(published=fresh), fresh, publication_unsafe)
    row = review(tmp_path, daily, live, runtime_unsafe)
    assert row["context_evidence"]["iol_coverage"]["observed_at"] == fresh.isoformat()
    assert row["verified_count"] == int(not publication_unsafe and not runtime_unsafe)
    assert row["required_count"] == 5


def test_newer_empty_generation_never_falls_back_to_an_older_success(tmp_path):
    fresh = NOW-timedelta(seconds=10)
    empty = coverage(changes={"AAA": []})
    row = review(tmp_path, cut(empty), cut(coverage(published=fresh), fresh))
    assert row["verified_count"] == 0
    assert "0 de 1" in row["criteria_evidence"][READ]["detail"]


def test_bootstrap_assessment_is_retained_only_as_historical_context(monkeypatch, tmp_path):
    import rc6_iol_reference_inventory as inventory
    stamp = (INSTALLED - timedelta(seconds=32)).isoformat()
    groups = {"ACCIONES": dict(checked=30, corroborated=21, contract_verified=16,
                                assessment_at=stamp, source_as_of=stamp)}
    monkeypatch.setattr(inventory, "family_catalog_assessments", lambda *_: groups)
    row = review(tmp_path, cut({}))
    assert row["verified_count"] == 0 and row["criteria_status"]["instrument identity"] == "NO_VERIFICADO"
    evidence = row["context_evidence"]["catalog_before_install"]
    assert evidence["status"] == "HISTORICAL" and not evidence["deployment_sha"]
    assert evidence["observed_at"] == stamp and "21 de 30" in evidence["detail"]


@pytest.mark.parametrize("bad", [{"PREVIOUS": True}, {"ABSENT": 3}, {"UNTRUSTED": 1}, {}, None])
def test_bad_exclusion_totals_cannot_earn_a_read_or_leak_an_untrusted_label(tmp_path, bad):
    summary = coverage(changes={"AAA": [{}], "BBB": []})
    summary["missing_by_reason"] = bad
    row = review(tmp_path, cut(summary))
    assert row["verified_count"] == 0
    assert "no concilia" in row["criteria_evidence"][READ]["detail"]
    html = view._evidence_item("Cobertura", summary, "review-context", key="iol_coverage")
    assert "no concilia" in html and "UNTRUSTED" not in html


def test_same_publication_keeps_the_later_failed_safety_cut(tmp_path):
    fresh = NOW - timedelta(seconds=8)
    summary = coverage(published=fresh)
    row = review(tmp_path, cut(summary, failed=True), cut(summary, fresh))
    assert row["verified_count"] == 0
    assert "controles de seguridad" in row["criteria_evidence"][READ]["detail"]


def test_stale_image_of_same_source_and_deployment_is_explained(tmp_path):
    summary = coverage(release={**MARKER, "image_id": "sha256:"+"f"*64})
    row = review(tmp_path, cut(summary))
    assert row["verified_count"] == 0 and "imagen" in row["criteria_evidence"][READ]["detail"]

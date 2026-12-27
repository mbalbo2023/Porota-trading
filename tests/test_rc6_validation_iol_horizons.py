"""Release and evidence tests for the IOL milestone contract in #1093."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

from em_validation_campaign_rc6 import MILESTONE_BY_CODE as M
import rc6_validation_dynamic as dynamic
from rc6_validation_review import current_review
from rc6_validation_runtime import criterion
from rc6_trader_dashboard import views_validation
from tests.test_rc6_visor_futures import frame, instant, VisorFuturesFeed
from tests.test_rc6_scalping_clock import _trade
from rc6_scalping_clock import cycle_intervals, closed_minutes

NOW = datetime(2026, 12, 11, 18, tzinfo=timezone.utc)
MARKER = dict(recorded_at=(NOW-timedelta(hours=5)).isoformat(), candidate_sha="a"*40,
              candidate_tree_sha="b"*40, deployment_sha="c"*40, image_id="sha256:"+"d"*64,
              download_receipt_sha256="e"*64, market_provider="IOL_REST", mode="PRODUCTION_PAPER",
              real_order_capability="BLOCKED", real_order_routes="NOT_CALLED", real_orders_sent=0)
KEY = "IOL REST read-only"


def evidence():
    coverage = dict(criterion("OBSERVADO", source="IOL_REST · "+dynamic.IOL_CACHE, observed_at=NOW,
                              release=MARKER, scope="IOL_SHADOW"), observed=1, target=4,
                    generation_started_at=(NOW-timedelta(minutes=1)).isoformat(), last_capture_at=NOW.isoformat())
    safety = {k: criterion("VERIFICADO", source="observer", observed_at=NOW, release=MARKER)
              for k in M["M1"].exit_criteria}
    return coverage, safety


@pytest.mark.parametrize("change", [{"source":"PPI"}, {"observed":0}, {"observed":True},
    {"observed":5}, {"status":"STALE"}, {"deployment_sha":"0"*40}, {"source_sha":"f"*40},
    {"last_capture_at":None}, {"last_capture_at":(NOW-timedelta(seconds=61)).isoformat()},
    {"last_capture_at":(NOW+timedelta(microseconds=1)).isoformat()},
    {"generation_started_at":(NOW-timedelta(days=1)).isoformat()},
    {"observed_at":(NOW+timedelta(seconds=1)).isoformat()}])
def test_wrong_provenance_cannot_credit_a_read(change):
    coverage, safety = evidence()
    assert dynamic.iol_read_check({**coverage, **change}, safety, MARKER, NOW)["status"] != "VERIFICADO"


@pytest.mark.parametrize("scenario", ["no_compact", "earlier_compact", "missing_guard"])
def test_current_campaign_read_reaches_m2_without_borrowing_a_grade(scenario, monkeypatch):
    from em_validation_campaign_rc6 import ledger_path
    import rc6_validation_projection as projection
    from tests.test_rc6_postclose_validation_publish import Campaign, RELEASE

    case = Campaign()
    case.setUp()
    try:
        monkeypatch.delenv("POROTA_IOL_SHADOW_CACHE_PATH", raising=False)
        path = case.data / "deploy" / "CURRENT_STATE_V2.json"
        marker = dict(json.loads(path.read_bytes()), market_provider="IOL_REST")
        case.write_json(path, marker)
        now = case.now
        if scenario == "earlier_compact":
            earlier = now - timedelta(hours=1)
            case.mark_session(earlier)
            with patch.object(projection, "datetime") as clock:
                clock.now.return_value = earlier
                projection.refresh(case.root, daily_audit=True, full_verify=False)
            case.mark_session(now)
        captured = (now - timedelta(minutes=30)).isoformat()
        case.write_json(case.data / dynamic.IOL_CACHE, {
            "source": "IOL_REST", "mode": "SHADOW", "decision_effect": "OBSERVE_ONLY",
            "market": "BCBA", "term": "t1", "refreshed_at": (now - timedelta(minutes=29)).isoformat(),
            "progress": {"scheduled": 1, "scheduled_symbols": ["BBAR"], "cycle_id": 1, "release": RELEASE,
                         "universe_fingerprint": sha256(b"BBAR").hexdigest()[:16],
                         "generation_started_at": (now - timedelta(minutes=45)).isoformat()},
            "symbols": [{"symbol": "BBAR", "market": "BCBA", "term": "t1", "currency": "ARS",
                         "family": "ACCIONES", "state": "READY", "source": "IOL_REST", "captured_at": captured,
                         "quote": {"provider_observed_at": captured, "last": 100}}]})
        proof = {"orders_guard": None} if scenario == "missing_guard" else {}
        assert case.publish(now, **proof)["state"] == "PUBLISHED"
        ledger = ledger_path(case.root)
        before = ledger.read_bytes()
        snapshot = projection.read(case.root, now=now)
        reviews = views_validation._review_at_cut(snapshot, now)
        view = reviews["M2"]
        if scenario == "missing_guard":
            assert snapshot["milestones"]["M2"]["criteria_status"][KEY] == "NO_VERIFICADO"
            assert snapshot["current_review"]["milestones"]["M1"]["verified_count"] == 4
            assert view["verified"] == 0
            return
        assert snapshot["milestones"]["M2"]["criteria_status"][KEY] == "VERIFICADO"
        assert (view["status"], view["verified"], len(view["checks"])) == ("PARTIAL", 1, 5)
        assert view["checks"][KEY]["review_source"] == "CAMPAIGN"
        assert view["checks"][KEY]["observed_at"] == captured
        assert view["context"]["iol_coverage"]["observed"] == 1
        html = views_validation._milestone_cards(snapshot["milestones"], {}, snapshot["technical_evidence"],
                                                 snapshot["live_preopen"], reviews, snapshot["daily_evidence"])
        doc = BeautifulSoup(html, "html.parser")
        assert "1/5 criterios acreditados" in doc.select_one("[data-review-progress=M2]").get_text()
        item = doc.select_one(f"#validation-M2-dialog [data-evidence-kind=review-criterion][data-criterion='{KEY}']")
        assert item["data-observed-at"] == captured and item["data-review-source"] == "CAMPAIGN"

        def denied():
            cut = projection.read(case.root, now=now)
            assert views_validation._review_at_cut(cut, now)["M2"]["verified"] == 0

        case.mark_session(now, real_orders=1)
        denied()
        case.mark_session(now, heartbeat=now - timedelta(seconds=121))
        denied()
        case.mark_session(now)
        case.write_json(path, dict(marker, image_id="sha256:" + "f" * 64))
        denied()
        case.write_json(path, marker)
        campaign = projection.snapshot_path(case.root)
        payload = json.loads(campaign.read_bytes())
        payload["milestones"]["M2"]["context_evidence"].pop("iol_coverage")
        case.write_json(campaign, payload)
        denied()
        assert ledger.read_bytes() == before
    finally:
        case.doCleanups()


def test_current_m2_credits_only_the_iol_read_and_keeps_the_denominator(tmp_path):
    coverage, safety = evidence()
    live = {"technical_evidence":{"M1":safety}, "daily_evidence":{"status":"OBSERVADO",
            "milestones":{"M1":{"criteria_evidence":evidence()[1]},
                          "M2":{"criteria_evidence":{"PPI read-only":next(iter(safety.values()))},
                                 "context_evidence":{"iol_coverage":coverage}}}}}
    def review():
        return current_review(live, {}, MARKER, NOW, tmp_path/"paper.db")
    result = review()
    assert set(result["milestones"]) == set(M)
    assert sum(row["required_count"] for row in result["milestones"].values()) == 46
    row = result["milestones"]["M2"]
    assert (row["verified_count"], row["required_count"]) == (1, 5)
    assert "PPI read-only" not in row["criteria_evidence"] and row["criteria_status"][KEY] == "VERIFICADO"
    assert "A3/PPI provenance" not in M["M3"].exit_criteria
    status = views_validation._review_at_cut(dict(current_review=result,
        installed_deployment_sha=MARKER["deployment_sha"]), NOW)
    assert status["M2"]["verified"] == 1 and status["M2"]["status"] == "PARTIAL"
    assert status["M10"]["status"] == status["M11"]["status"] == "BLOCKED_BY_POLICY"
    html = views_validation._milestone_cards({}, {}, {}, {}, status)
    doc = BeautifulSoup(html, "html.parser")
    text = doc.select_one("#validation-M2-dialog").get_text()
    assert "IOL REST" in text and "PPI en lectura" not in text and "1 de 4" in text
    safety["real_orders_sent=0"]["status"] = "INCUMPLIDO"
    assert review()["milestones"]["M2"]["verified_count"] == 0
    safety["real_orders_sent=0"]["status"] = "VERIFICADO"
    coverage.clear()
    assert review()["milestones"]["M2"]["verified_count"] == 0


@pytest.mark.parametrize("case", ["current", "unsafe_at_publication", "write_failed"])
def test_live_shadow_read_supersedes_preopen_without_reading_large_cache(case, monkeypatch):
    from pathlib import Path
    import rc6_validation_projection as projection
    import scripts.rc6_iol_shadow_collect as collector
    from tests.test_rc6_postclose_validation_publish import Campaign, RELEASE

    runtime = Campaign()
    runtime.setUp()
    try:
        runtime.now = datetime(2026, 12, 14, 15, 36, tzinfo=timezone.utc)
        installed = "2026-12-14T04:15:09+00:00"
        marker = runtime.data / "deploy" / "CURRENT_STATE_V2.json"
        release = dict(json.loads(marker.read_bytes()), market_provider="IOL_REST", recorded_at=installed)
        runtime.write_json(marker, release)
        mode = runtime.data / "operation_mode.json"
        runtime.write_json(mode, dict(json.loads(mode.read_bytes()), changed_at=installed))
        path = runtime.data / dynamic.IOL_CACHE
        monkeypatch.setattr(collector, "DEFAULT_ROOT", path.parent)
        monkeypatch.setattr(collector, "DEFAULT_DB", str(runtime.db))
        monkeypatch.delenv("POROTA_IOL_SHADOW_CACHE_PATH", raising=False)
        # The compact was taken before today's collector. Its previous-session
        # context must remain immutable, including on a failed live refresh.
        preopen = runtime.now.replace(hour=13, minute=10)
        runtime.mark_session(preopen)
        scope = ["BMA", "GGAL"]
        cycle = dict(release=RELEASE, seen=scope, cycle_id=3, generation_started_at="2026-12-14T13:30:08Z")
        fingerprint = collector._fingerprint(scope)
        friday = "2026-12-11T19:55:32+00:00"
        row = dict(market="BCBA", term="t1", currency="ARS", family="ACCIONES",
                   state="READY", source="IOL_REST", captured_at=friday,
                   quote={"last": 10, "provider_observed_at": friday})
        payload = dict(source="IOL_REST", mode="SHADOW", decision_effect="OBSERVE_ONLY",
                       market="BCBA", term="t1", refreshed_at=friday,
                       symbols=[dict(row, symbol=k) for k in scope],
                       progress=dict(cycle, generation_started_at=friday, scheduled=2,
                                     scheduled_symbols=scope, universe_fingerprint=fingerprint))
        runtime.write_json(path, payload)
        with patch.object(projection, "datetime") as clock:
            clock.now.return_value = preopen
            morning = projection.refresh(runtime.root, daily_audit=True, full_verify=False)
        old = morning["milestones"]["M2"]["context_evidence"]["iol_coverage"]
        assert old["status"] == "STALE" and old["last_capture_at"] == friday
        compact = runtime.root / projection.COMPACT_NAME
        before = compact.read_bytes()
        runtime.mark_session(runtime.now, real_orders=int(case == "unsafe_at_publication"))
        captured = "2026-12-14T15:33:26+00:00"
        payload["refreshed_at"] = "2026-12-14T15:35:21+00:00"
        payload["symbols"][0].update(captured_at=captured, quote={"last": 11, "provider_observed_at": captured})
        runtime.write_json(path, payload)
        if case == "write_failed":
            write = collector._atomic_json

            def fail_summary(target, payload):
                if target != path:
                    raise OSError("summary unavailable")
                write(target, payload)

            monkeypatch.setattr(collector, "_atomic_json", fail_summary)
        with patch.object(collector, "datetime", wraps=datetime) as clock:
            clock.now.return_value = runtime.now
            collector._publish_progress(scope, ["BMA"], "ALL_AUDITABLE_CATALOG", fingerprint, cycle, {})
        expected = dynamic._iol_coverage(runtime.data, now=runtime.now, release=release)
        assert (expected["observed"], expected["target"], expected["previous_keys"]) == (1, 2, 1)
        runtime.mark_session(runtime.now)
        original = Path.open

        def bounded(self, *args, **kwargs):
            assert self != path, "a dashboard read must not open the full market cache"
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", bounded)

        def inspect():
            snap = projection.read(runtime.root, now=runtime.now)
            assert compact.read_bytes() == before and not projection.snapshot_path(runtime.root).exists()
            return views_validation._review_at_cut(snap, runtime.now)["M2"]

        view = inspect()
        if case != "current":
            assert view["verified"] == 0
            return
        assert (view["verified"], len(view["checks"])) == (1, 5)
        assert view["checks"][KEY]["review_source"] == "LIVE_SESSION"
        assert view["checks"][KEY]["observed_at"] == captured
        assert view["context"]["iol_coverage"] == expected
        runtime.mark_session(runtime.now, heartbeat=runtime.now - timedelta(seconds=121))
        assert inspect()["verified"] == 0
        runtime.mark_session(runtime.now)
        runtime.write_json(marker, dict(release, image_id="sha256:" + "f" * 64))
        assert inspect()["verified"] == 0
        runtime.write_json(marker, release)
        sidecar = path.with_name(dynamic.IOL_REVIEW)
        actual = sidecar.read_bytes()
        assert 0 < len(actual) <= 16 * 1024
        altered = json.loads(actual)
        altered["coverage"]["observed"] = 2
        runtime.write_json(sidecar, altered)
        assert inspect()["verified"] == 0
        sidecar.write_bytes(actual)
        assert inspect()["verified"] == 1
        path.unlink()
        assert inspect()["verified"] == 0
    finally:
        runtime.doCleanups()


def test_scalping_distinguishes_endpoints_from_trades_and_uses_only_closed_intervals():
    points = [_trade(NOW-timedelta(seconds=t), 30) for t in (90,60,30,0)]
    points.append(_trade(NOW+timedelta(seconds=30),30,volume=4000))
    receipt = cycle_intervals({"points":points}, NOW)
    assert receipt["closed_minutes"] == 2 and receipt["span_s"] == 90 and receipt["max_gap_s"] == 30
    assert receipt["volume_in_minutes"] == "8"
    assert closed_minutes({"points":points},NOW)["endpoints_by_minute"][-2:] == [2,2]
    assert receipt["observed_endpoints"] == 4


def test_channel_clock_is_not_a_consecutive_symbol_sequence():
    from rc6_futures_visor import book_clock_error
    feed = VisorFuturesFeed(book_seconds=15, trade_seconds=120)
    feed.start_session(instant("17:11:00"))
    feed.record(frame(12, "17:11:01"), instant("17:11:02"))
    feed.record(frame(22, "17:10:01", symbol="FEB27"), instant("17:11:03"))
    later = instant("17:11:04")
    q = feed.active_quotes(later)["DLR/FEB27"]
    assert q.a3_book_evidence["anchor_scope"] == "STREAM_OTHER_SERIES"
    assert q.a3_book_evidence["previous_sequence"] is None
    q.a3_book_evidence["anchor_frame_sha256"] = "broken"
    assert book_clock_error(vars(q), later, book_seconds=15, trade_seconds=120)
    with pytest.raises(ValueError, match="BEFORE_SESSION"):
        feed.record(frame(23, "17:10:01"), instant("17:10:59"))
    assert not feed.active_quotes(later)


def test_previous_campaign_criterion_in_the_blocker_is_historical_without_mutating_the_record():
    for code, label in (("M2", "PPI read-only"), ("M3", "A3/PPI provenance")):
        campaign = {"blocker": label + ", calendario", "criteria_evidence": {label: {}}}
        html = views_validation._campaign_facts(campaign, {}, M[code])
        assert label not in html and views_validation.CRITERIA[label] in html and "calendario" in html
        assert campaign["blocker"] == label + ", calendario"

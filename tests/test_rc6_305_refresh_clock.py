"""A failed refresh is evidence of an attempt, never a new quote."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import iol_shadow_collector_rc6 as collector
import rc6_validation_dynamic as dynamic
from rc6_trader_dashboard import views_validation as view
from rc6_validation_runtime import criterion
from scripts.rc6_iol_shadow_collect import _fingerprint


NOW = datetime(2026, 12, 16, 13, 39, tzinfo=timezone.utc)
START = NOW - timedelta(minutes=9)
OLD = (NOW - timedelta(days=1)).isoformat()
RELEASE = dict(candidate_sha="a"*40, deployment_sha="b"*40, image_id="sha256:"+"c"*64,
               candidate_tree_sha="d"*40, download_receipt_sha256="e"*64)
MARKER = dict(RELEASE, recorded_at=(START-timedelta(days=2)).isoformat(), mode="PRODUCTION_PAPER",
              market_provider="IOL_REST", real_order_capability="BLOCKED",
              real_order_routes="NOT_CALLED", real_orders_sent=0)
FIELD = "previous_refresh_failed_keys"


def row(symbol="BMA", **changes):
    previous = dict(symbol=symbol, market="BCBA", term="t1", currency="ARS", asset_type="ACCIONES",
                    source="IOL_REST", captured_at=OLD, state="CACHE_STALE", source_state="SOURCE_UNAVAILABLE",
                    last_refresh_failed_at=NOW.isoformat())
    return {**previous, **changes}


def coverage(rows, *, scope=None, start=START, release=RELEASE, end=NOW):
    scope = scope or [r["symbol"] for r in rows]
    payload = dict(source="IOL_REST", mode="SHADOW", decision_effect="OBSERVE_ONLY", market="BCBA",
                   term="t1", refreshed_at=end.isoformat(), symbols=rows,
                   progress=dict(generation_started_at=start.isoformat(), scheduled_symbols=scope, release=release,
                                 cycle_id=3, scheduled=len(scope), universe_fingerprint=_fingerprint(scope)))
    return dynamic.iol_coverage_from_payload(payload, now=NOW, release=MARKER)


def read_status(summary):
    safety = {name: criterion("VERIFICADO", source="observer", observed_at=NOW, release=MARKER)
              for name in ("PRODUCTION_PAPER", "SIMULATED", "real_orders_sent=0", "order routing blocked")}
    return dynamic.iol_read_check(summary, safety, MARKER, NOW)["status"]


def test_failed_refresh_of_old_cache_in_real_collector_never_earns_a_read():
    class Offline:
        source = "IOL_REST"
        uses_wire_budget = True

        def call(self, *_):
            raise ValueError("PRIVATE_FAILURE_DETAIL")

    prior = dict(source="IOL_REST", symbols=[dict(symbol="BMA", source="IOL_REST", market="BCBA",
                                                 term="t1", state="READY", captured_at=OLD)])
    with patch.object(collector, "_load_json", return_value=prior), patch.object(collector, "_atomic_json"):
        batch = collector.run_batch(["BMA"], Offline(), now=lambda: NOW, publish_cache=False)
    assert batch["symbols"][0]["captured_at"] == OLD
    assert batch["symbols"][0]["last_refresh_failed_at"] == NOW.isoformat()
    summary = coverage(batch["symbols"])
    assert summary[FIELD] == 1 and summary["missing_by_reason"] == {"PREVIOUS": 1}
    assert summary["observed"] == 0 and summary["last_capture_at"] is None
    assert read_status(summary) == "NO_VERIFICADO"
    html = view._evidence_item("Cobertura", summary, "review-context", key="iol_coverage")
    assert "1 con actualización fallida" in html and "0/1 solicitudes" in html
    assert "PRIVATE_FAILURE_DETAIL" not in str(summary) + html


def test_subset_preserves_disjoint_gaps_existing_success_and_publication_boundaries():
    valid = row("VALO", state="READY", captured_at=NOW.isoformat(), source_state="LIVE_FRESH",
                quote={"last": 100, "provider_observed_at": NOW.isoformat()})
    summary = coverage([valid, row("A"), row("B", source_state="EMPTY_UNEXPECTED", state="CACHE_FRESH",
                                            last_refresh_failed_at=START.isoformat()),
                        row("C", state="READY"), row("D", captured_at=NOW.isoformat())])
    assert (summary["observed"], summary["target"], summary[FIELD]) == (1, 5, 2)
    assert summary["missing_by_reason"] == {"PREVIOUS": 3, "UNAVAILABLE": 1}
    assert dynamic.iol_exclusions_reconcile(summary) and read_status(summary) == "VERIFICADO"
    assert "2 con actualización fallida" in view._iol_gaps(summary)
    del summary[FIELD]
    assert read_status(summary) == "VERIFICADO" and "actualización fallida" not in view._iol_gaps(summary)


def test_failure_requires_unique_exact_source_scope_state_and_aware_clock():
    rows = [row("A"), row("A"), row("B", source="OTHER"), row("C", term="t0"), row("D", market="OTHER"),
            row("E", last_refresh_failed_at=(START-timedelta(microseconds=1)).isoformat()),
            row("F", last_refresh_failed_at=(NOW+timedelta(microseconds=1)).isoformat()),
            row("G", last_refresh_failed_at=NOW.replace(tzinfo=None).isoformat()),
            row("H", last_refresh_failed_at=None), row("I", source_state="LIVE_FRESH"),
            row("J", state="READY"), row("EXTRA")]
    summary = coverage(rows, scope=list("ABCDEFGHIJ"))
    assert summary[FIELD] == 0 and summary["extra_keys"] == 3
    assert summary["missing_by_reason"] == {"DUPLICATE": 1, "SOURCE": 1, "ABSENT": 2, "PREVIOUS": 6}


def test_spanning_cycle_uses_publication_date_in_argentina_and_rejects_unbound_generation():
    start = NOW-timedelta(days=1)
    summary = coverage([row("A", last_refresh_failed_at="2026-12-16T02:59:59Z"),
                        row("B", last_refresh_failed_at="2026-12-16T00:00:00-03:00")], start=start)
    assert summary[FIELD] == 1 and summary["previous_keys"] == 2
    assert FIELD not in coverage([row()], release=dict(RELEASE, candidate_sha="f"*40))
    assert FIELD not in coverage([row()], start=start, end=start)
    assert FIELD not in coverage([row()], end=NOW+timedelta(seconds=1))


@pytest.mark.parametrize("bad", [True, -1, 2, "1", None])
def test_malformed_subset_is_never_displayed_as_verified(bad):
    summary = coverage([row()])
    summary[FIELD] = bad
    assert not dynamic.iol_exclusions_reconcile(summary)
    assert "actualización fallida" not in view._iol_gaps(summary)


@pytest.mark.parametrize("patches", [
    {"scope": "OTHER"}, {"source": "OTHER"}, {"unbound_release_fields": ["image_id"]},
    {"observed_at": OLD}, {"generation_started_at": None},
])
def test_unbound_summary_cannot_show_a_current_refresh_count(patches):
    summary = {**coverage([row()]), **patches}
    assert "actualización fallida" not in view._iol_gaps(summary)

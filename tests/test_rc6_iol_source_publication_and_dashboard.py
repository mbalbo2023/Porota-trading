"""Synthetic publication scope and temporal display regressions; no provider/host."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import unittest
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from scripts import rc6_source_cycle_dispatch as dispatch
from scripts import rc6_iol_observation_collect as collector
from rc6_trader_dashboard.projection import Projection, Store


def cut(hour=15, minute=10, year=2026):
    return datetime(year, 12, 30, hour, minute, tzinfo=dispatch.ART)


def replace(path, body="{}"):
    tmp = path.with_suffix(".fixture")
    tmp.write_text(body)
    os.replace(tmp, path)


PUBLICATION_CASES = [
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED", 0, True, True, cut(),
     "OK", "REPUBLISHED", "REPUBLISHED"),
    ("COMPLETE FAMILY_REFERENCE=ERROR:ValueError", 0, True, False, cut(),
     "FAILED", "REPUBLISHED", "UNCHANGED"),
    ("PARTIAL QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=ERROR:FAMILY_COLLECTION_VALUE_ERROR", 2, True, False, cut(),
     "FAILED", "REPUBLISHED", "UNCHANGED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED", 0, True, False, cut(),
     "OUTPUT_NOT_REPUBLISHED", "REPUBLISHED", "UNCHANGED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED", 0, False, True, cut(),
     "OUTPUT_NOT_REPUBLISHED", "UNCHANGED", "REPUBLISHED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED", 0, True, True, cut(),
     "COLLECTOR_NOT_COMPLETED", "REPUBLISHED", "REPUBLISHED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED", 0, True, True, cut(),
     "COLLECTOR_NOT_COMPLETED", "REPUBLISHED", "REPUBLISHED"),
    ("FAILED QUOTE_REFERENCE=ERROR:QUOTE_COLLECTION_IO_ERROR FAMILY_REFERENCE=UPDATED", 2, False, True, cut(),
     "FAILED", "UNCHANGED", "REPUBLISHED"),
    ("FAMILY_REFERENCE_ONLY QUOTE_REFERENCE=NOT_DUE_FAMILY_ONLY FAMILY_REFERENCE=UPDATED", 0, False, True, cut(),
     "OK", "UNCHANGED", "REPUBLISHED"),
    ("FAMILY_REFERENCE_ONLY QUOTE_REFERENCE=NOT_DUE_FAMILY_ONLY FAMILY_REFERENCE=UPDATED", 0, True, True, cut(),
     "OUTPUT_UNVERIFIED", "REPUBLISHED", "REPUBLISHED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=NOT_DUE_LATE_T1_SCOPE", 0, True, False, cut(17),
     "OK", "REPUBLISHED", "UNCHANGED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=NOT_DUE_LATE_T1_SCOPE", 0, True, True, cut(17),
     "OUTPUT_UNVERIFIED", "REPUBLISHED", "REPUBLISHED"),
    ("COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=NOT_DUE_LATE_T1_SCOPE", 0, True, False, cut(),
     "COLLECTOR_NOT_COMPLETED", "REPUBLISHED", "UNCHANGED"),
    ("BLOCKED REASON=OBSERVATION_CUSTODY_REQUIRED", 2, False, False, cut(),
     "FAILED", "UNCHANGED", "UNCHANGED"),
]


def _assert_publication(tmp_path, marker, code, quote_new, family_new, when, stage, quote_pub, family_pub):
    quote, family = (tmp_path / n for n in ("iol_observation_latest.json", "iol_family_reference_latest.json"))
    quote.write_text('{"old":1}')
    family.write_text('{"old":1}')
    calls = []
    def run(command, **kwargs):
        name = Path(command[1]).name
        calls.append(name)
        if name == "rc6_iol_observation_collect.py":
            if quote_new:
                replace(quote)
            if family_new:
                replace(family)
            return SimpleNamespace(returncode=code, stdout="IOL_OBSERVATION_COLLECTION=" + marker)
        output = next(out for _, script, _, out in dispatch.STAGES if Path(script).name == name)
        replace(tmp_path / output)
        return SimpleNamespace(returncode=0, stdout="")
    result = dispatch.run_cycle(now=when, market_root=tmp_path, db=tmp_path / "fixture.db",
                                lock=tmp_path / "lock", runner=run)
    assert result["status"] == ("COMPLETE" if stage == "OK" else "DEGRADED")
    assert result["real_orders_sent"] == 0
    assert result["stages"]["iol"] == stage
    assert result["iol_publications"]["quote"]["publication"] == quote_pub
    assert result["iol_publications"]["family"]["publication"] == family_pub
    assert len(calls) == (1 if when.hour == 17 else 3)
    assert "fixture" not in json.dumps(result)
    if marker.startswith("BLOCKED"):
        assert result["iol_publications"]["blocked_reason"] == "OBSERVATION_CUSTODY_REQUIRED"


def _assert_not_due_child_cannot_delete_family(tmp_path):
    family = tmp_path / "iol_family_reference_latest.json"
    family.write_text("{}")
    def run(*_a, **_kw):
        family.unlink()
        return SimpleNamespace(returncode=0, stdout="IOL_OBSERVATION_COLLECTION=NOT_DUE_LATE_NO_VERIFIED_T1 SOURCE=FIXTURE")
    result = dispatch.run_cycle(now=cut(17), market_root=tmp_path, db=tmp_path / "fixture.db",
                                lock=tmp_path / "lock", runner=run)
    assert result["status"] == "DEGRADED"
    assert result["iol_publications"]["family"]["publication"] == "DISAPPEARED"


DASHBOARD_CASES = [
    (cut(), 30, 60, None, "LIVE", "FRESH", "FRESH", "FRESH", "REGULAR"),
    (cut(), 30, 600, None, "STALE", "STALE", "FRESH", "STALE", "REGULAR"),
    (cut(17), 30, 660, None, "REFERENCE_ONLY", "FRESH", "FRESH", "STALE", "LATE_T1"),
    (cut(17), 240, 660, None, "STALE", "STALE", "STALE", "STALE", "LATE_T1"),
    (cut(18), 660, 4260, None, "PARKED_NOT_DUE", "PARKED_NOT_DUE", "STALE", "STALE", "NOT_DUE"),
    (cut(), 30, None, None, "NO_VERIFICADO", "NO_VERIFICADO", "FRESH", "NO_VERIFICADO", "REGULAR"),
    (cut(), 30, None, 30, "NO_VERIFICADO", "NO_VERIFICADO", "FRESH", "NO_VERIFICADO", "REGULAR"),
    (cut(), 30, -60, None, "NO_VERIFICADO", "NO_VERIFICADO", "FRESH", "NO_VERIFICADO", "REGULAR"),
    (cut(year=2027), 30, 60, None, "NO_VERIFICADO", "NO_VERIFICADO", "FRESH", "FRESH", "CALENDAR_UNVERIFIED"),
]


def _assert_reference_scope(tmp_path, when, qa, fa, f_lkg, state, check, quote_grade, family_grade, phase):
    db = tmp_path / "observer.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE api_health(component TEXT, state TEXT, checked_at TEXT, source TEXT, last_success_at TEXT)")
        c.execute("CREATE TABLE source_sync(source TEXT, status TEXT, last_attempt_at TEXT)")
    quote_clock = (when - timedelta(seconds=qa)).isoformat()
    (tmp_path / "iol_observation_latest.json").write_text(json.dumps({
        "refreshed_at": quote_clock, "source": "IOL_REST", "cache_state": "LIVE",
        "symbols": [{"state": "LIVE", "source_state": "LIVE_FRESH", "source": "IOL_REST",
                     "captured_at": quote_clock, "quote": {"provider_observed_at": quote_clock}}]}))
    if fa is not None or f_lkg is not None:
        payload = {"source": "IOL_REST", "cache_state": "LIVE", "section_states": {"fci": "LIVE"}}
        if fa is not None:
            payload["refreshed_at"] = (when - timedelta(seconds=fa)).isoformat()
        if f_lkg is not None:
            payload["last_known_good_at"] = (when - timedelta(seconds=f_lkg)).isoformat()
        (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps(payload))
    with Store(db, now=when) as store:
        row = Projection(store).sources().rows[0]
    assert row["state"] == state and row["check_freshness"] == check
    assert row["quote_publication_freshness"] == quote_grade
    assert row["family_publication_freshness"] == family_grade
    assert row["reference_phase"] == phase
    assert row["role"] == "REFERENCE / OBSERVE_ONLY" and row["decision_effect"] == "OBSERVE_ONLY"
    assert row["data_freshness"] == ("FRESH" if qa <= 120 else "STALE")
    assert "Fase del colector:" in row["detail"]


class TestIolPublicationScope(unittest.TestCase):
    def test_independent_publications(self):
        for case in PUBLICATION_CASES:
            with self.subTest(marker=case[0], stage=case[5]), TemporaryDirectory() as root:
                with patch.object(dispatch, "_paper_zero", return_value=None):
                    _assert_publication(Path(root), *case)

    def test_not_due_child_cannot_delete_family(self):
        with TemporaryDirectory() as root, patch.object(dispatch, "_paper_zero", return_value=None):
            _assert_not_due_child_cannot_delete_family(Path(root))

    def test_reference_scope_not_price_authority(self):
        for case in DASHBOARD_CASES:
            with self.subTest(when=case[0], family_clock=case[2]), TemporaryDirectory() as root:
                values = {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_IOL_OBSERVATION_ROOT": root,
                          "POROTA_IOL_OBSERVATION_CACHE_PATH": str(Path(root) / "iol_observation_latest.json")}
                with patch.dict(os.environ, values):
                    _assert_reference_scope(Path(root), *case)

    def test_typed_collection_failure_omits_private_text(self):
        with patch.object(collector.family_reference, "collect", side_effect=ValueError("fixture-secret")):
            self.assertEqual(collector._collect_family_references(None), "ERROR:FAMILY_COLLECTION_VALUE_ERROR")
        self.assertEqual(collector._collection_error("QUOTE", OSError("private")), "ERROR:QUOTE_COLLECTION_IO_ERROR")

    def test_real_collector_main_keeps_partial_quote_and_typed_nonzero(self):
        client = SimpleNamespace(owner_status=lambda: None, calls_total=1, calls_oauth=0)
        with TemporaryDirectory() as root, ExitStack() as stack:
            root = Path(root)
            stack.enter_context(patch.dict(os.environ, {"POROTA_IOL_OBSERVATION_SCOPE": "OPERATIONAL"}))
            for name, value in {
                "DEFAULT_ROOT": root,
                "IOLGatewayReferenceClient": Mock(return_value=client),
                "_operational_universe_with_source": Mock(return_value=(["FIXTURE"], "CONFIGURED")),
                "_rotation": Mock(return_value=(["FIXTURE"], 0, {"family_first": True})),
                "_collect_family_references": Mock(return_value="ERROR:FAMILY_COLLECTION_VALUE_ERROR"),
                "_publish_asset_evidence": Mock(),
                "run_batch": Mock(return_value={}),
                "_commit_rotation": Mock(return_value={}),
                "_publish_progress": Mock(return_value={"progress": {"ready": 1}, "telemetry": {}}),
            }.items():
                stack.enter_context(patch.object(collector, name, value))
            out = StringIO()
            with redirect_stdout(out):
                code = collector.main(cut())
            self.assertEqual(code, 2)
            self.assertIn("IOL_OBSERVATION_COLLECTION=PARTIAL QUOTE_REFERENCE=UPDATED", out.getvalue())
            self.assertIn("FAMILY_REFERENCE=ERROR:FAMILY_COLLECTION_VALUE_ERROR", out.getvalue())
            self.assertEqual(collector.run_batch.call_count, 1)
            self.assertEqual(collector._collect_family_references.call_count, 1)
            self.assertEqual(collector._publish_progress.call_count, 1)

    def test_real_collector_main_quote_failure_does_not_retry_or_start_second_family(self):
        client = SimpleNamespace(owner_status=lambda: None, calls_total=0, calls_oauth=0)
        with TemporaryDirectory() as root, ExitStack() as stack:
            root = Path(root)
            stack.enter_context(patch.dict(os.environ, {"POROTA_IOL_OBSERVATION_SCOPE": "OPERATIONAL"}))
            stack.enter_context(patch.object(collector.family_reference, "cash_reference_priority", return_value=False))
            for name, value in {
                "DEFAULT_ROOT": root,
                "IOLGatewayReferenceClient": Mock(return_value=client),
                "_operational_universe_with_source": Mock(return_value=(["FIXTURE"], "CONFIGURED")),
                "_rotation": Mock(return_value=(["FIXTURE"], 0, {"family_first": False})),
                "_collect_family_references": Mock(),
                "run_batch": Mock(side_effect=OSError("fixture-sensitive-text")),
                "_publish_progress": Mock(),
            }.items():
                stack.enter_context(patch.object(collector, name, value))
            out = StringIO()
            with redirect_stdout(out):
                code = collector.main(cut())
            self.assertEqual(code, 2)
            self.assertIn("IOL_OBSERVATION_COLLECTION=FAILED QUOTE_REFERENCE=ERROR:QUOTE_COLLECTION_IO_ERROR", out.getvalue())
            self.assertIn("FAMILY_REFERENCE=NOT_ATTEMPTED", out.getvalue())
            self.assertNotIn("fixture-sensitive-text", out.getvalue())
            self.assertEqual(collector.run_batch.call_count, 1)
            collector._collect_family_references.assert_not_called()
            collector._publish_progress.assert_not_called()


def test_iol_projection_negative_scope_pin_rejects_unreviewed_change():
    from scripts.rc6_retired_component_guard import negative_scope_custody
    relative = "rc6_trader_dashboard/projection.py"
    source = (Path(__file__).resolve().parents[1] / relative).read_text(encoding="utf-8")
    reviewed, valid = negative_scope_custody(relative, source)
    assert valid and reviewed
    old = 'phase = iol_reference_phase(self.now) if iol_profile else "UNSCOPED_REFERENCE"'
    assert source.count(old) == 1
    changed = source.replace(old, old + "  # unreviewed mutation")
    assert negative_scope_custody(relative, changed) == (set(), False)

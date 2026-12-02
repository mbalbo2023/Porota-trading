"""Reproduce the dashboard findings using the release on PYTHONPATH.

Run from any working directory with PYTHONPATH pointing to the checked-out RC6
release. All market rows, hashes, times, and identities below are fixtures.
Files created by this probe live only inside temporary directories.
"""
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


def block_network(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Fixture forbids outbound network traffic")


sys.addaudithook(block_network)

from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_dynamic_universe.iol_capacity import cycle_evidence, safe_iol_capacity
from rc6_dynamic_universe.promotion import DEFAULT_POLICY, resolve_capacity_policy
from rc6_shadow_runtime.persistence import (
    EvidenceFiles, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA, digest, read_live_selection,
)
from rc6_shadow_runtime.worker import durable_report_view, publish_closed_idle
from rc6_trader_dashboard.datasets import shadow_rows
from rc6_trader_dashboard.navigation import CANONICAL_PATHS
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_rc6_wheel_dashboard_display import WheelDashboardTest


OPEN = datetime(2026, 12, 2, 15, 20, 6, tzinfo=timezone.utc)
CLOSED = datetime(2026, 12, 1, 22, 20, 6, tzinfo=timezone.utc)
BUILD_SHA = "a" * 40
BUILD_TREE = "b" * 40
IDENTITIES = [["TEST" + str(index), "ACCIONES", "BYMA", "ARS", "A-24HS"] for index in range(4)]
EXPECTED_FORMS = {
    "/riesgo/exposicion", "/riesgo/liquidez", "/riesgo/posiciones",
    "/trading/derivados", "/trading/equity-spot", "/trading/renta-fija",
    "/trading/scalping", "/trading/tesoreria",
}
INSTRUMENT_TABS = {
    "/instrumentos", "/instrumentos/ficha", "/instrumentos/mercado",
    "/instrumentos/contrato", "/instrumentos/evidencia",
}


def make_capacity():
    generation = "a" * 64
    budget = {
        "calls_per_minute": 60, "scanner_batch_limit": 4,
        "scanner_calls_per_instrument": 3, "batches_per_minute": 1, "planned_exit_calls": 2,
    }
    cycles = []
    for index in range(3):
        end = OPEN - timedelta(seconds=(2 - index) * 30)
        start = end - timedelta(seconds=6)
        metrics = {
            "provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
            "session_generation": generation, "wire_attempts": 12 * (index + 1), "rate_limited_attempts": 0,
        }
        pairs = [
            [key, start.isoformat(), (start + timedelta(seconds=1)).isoformat(), end.isoformat(), generation]
            for key in IDENTITIES
        ]
        cycle = cycle_evidence(metrics, pairs, budget, complete=True)
        cycles.append({**cycle, "started_at": start.isoformat(), "finished_at": end.isoformat()})
    result = safe_iol_capacity(cycles, as_of=OPEN)
    assert result["status"] == "SHADOW_RECOMMENDATION" and result["safe_limit"] == 3
    return result


def make_live(capacity, policy):
    telemetry = [
        {"identity": IDENTITIES[0], "state": "HOT", "strategy": "EQUITY_SPOT", "rejection_reason": []},
        {"identity": IDENTITIES[1], "state": "DISCOVERY", "strategy": "EQUITY_SPOT",
         "rejection_reason": ["SCANNER_CAPACITY"]},
    ]
    plan = {
        "capacity": capacity, "phase": "OPEN", "selected": [IDENTITIES[0]], "opened_priority": [],
        "preopen_digest": "0" * 64, "telemetry": telemetry, "hot_count": 1, "warm_count": 0, "discovery_count": 1,
    }
    report = {
        "as_of": OPEN.isoformat(), "engines": {"EQUITY_SPOT": plan}, "capacity_policy": policy,
        "status": "SHADOW_OBSERVING", "phase": "OPEN", "mode": "SHADOW", "source_database_effect": "READ_ONLY",
        "factual_execution": "NOT_CALLED", "real_routes": "NOT_CALLED", "real_orders_sent": 0, "provider_requests": 0,
    }
    return durable_report_view(report, catalog_ready_count=2), sum(bool(r["rejection_reason"]) for r in telemetry)


def write_fixture_files(root, live):
    historical = {
        "as_of": CLOSED.isoformat(), "mode": "SHADOW", "phase": "CLOSED",
        "status": "SHADOW_OBSERVING", "real_orders_sent": 0, "real_routes": "NOT_CALLED",
    }
    status = {**historical, "report_digest": digest(historical), "configuration_fingerprint": "b" * 64}
    with EvidenceFiles(root) as files:
        files.write("status.json", status)
        pointer = files.publish_generation(historical, status)
    assert publish_closed_idle(SimpleNamespace(files=EvidenceFiles(root)), CLOSED, pointer["generation_id"])
    with EvidenceFiles(root) as files:
        files.write(LIVE_SELECTION_FILE, {
            "schema": LIVE_SELECTION_SCHEMA, "report": live, "sha256": digest(live),
            "source_sha": BUILD_SHA, "source_tree": BUILD_TREE,
        })


def inspect_sources():
    assert byma_paper_spot_phase(CLOSED) == "CLOSED" and byma_paper_spot_phase(OPEN) == "OPEN"
    capacity = make_capacity()
    policy = resolve_capacity_policy(DEFAULT_POLICY, as_of=OPEN)
    live, rejected = make_live(capacity, policy)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "shadow"
        write_fixture_files(root, live)
        env = {
            "POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_SHADOW_RUNTIME_ROOT": str(root),
            "POROTA_BUILD_SHA": BUILD_SHA, "POROTA_CANDIDATE_TREE_SHA": BUILD_TREE,
        }
        with patch.dict(os.environ, env), Store(Path(temp) / "no-observer.db", now=OPEN) as store:
            p = Projection(store, {"channel": "UNIVERSE_SHADOW"})
            shown = shadow_rows(p, "capacity").rows[0]
            exclusions = shadow_rows(p, "exclusions")
            worker = next(row for row in p.workers().rows if row["worker"] == "Selector dinámico SHADOW")
            families = shadow_rows(p, "strategies")
            universe_hot = p.counts().get("HOT")
            plan = live["engines"]["EQUITY_SPOT"]
            idle_heartbeat = EvidenceFiles(root).read("idle.json")["heartbeat_at"]
            selection_state = read_live_selection(root, as_of=OPEN)["state"]
            assert shown["safe_capacity"] is None and shown["baseline"] is None
            assert (shown["hot"], shown["warm"]) == (1, 0) and universe_hot is None
            assert selection_state == "LIVE_SELECTION" and worker["state"] == "SHADOW_IDLE_MARKET_CLOSED"
            assert worker["as_of"] is None and idle_heartbeat == CLOSED.isoformat()
            assert rejected == 1 and exclusions.total == 0 and families.state != "AVAILABLE"
            return {
                "measured_capacity": capacity["safe_limit"], "displayed_capacity": shown["safe_capacity"],
                "capacity_reason": shown["safe_capacity_reason"], "policy_baseline": policy["baseline_limits"]["EQUITY_SPOT"],
                "displayed_baseline": shown["baseline"], "plan_hot": shown["hot"], "plan_warm": shown["warm"],
                "valid_live_reader": selection_state, "worker_state_on_dashboard": worker["state"],
                "worker_heartbeat_on_dashboard": worker["as_of"], "previous_idle_heartbeat": idle_heartbeat,
                "evaluated_telemetry": plan["telemetry_total"], "published_telemetry_rows": len(plan["telemetry"]),
                "full_plan_rows_with_a_rejection": rejected, "exclusions_total_on_dashboard": exclusions.total,
                "exclusions_state": exclusions.state, "exclusions_reason": exclusions.reason,
                "funnel_in_live_file": live["operational_funnel"], "family_reason": families.reason,
                "universe_hot_on_dashboard": universe_hot,
            }


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.special_forms = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("class") == "filters":
            self.special_forms += 1
        if tag == "a":
            self.links.append(attrs.get("href", ""))


def inspect_navigation():
    sample = WheelDashboardTest()
    try:
        sample.setUp()
        forms = {path for path in CANONICAL_PATHS if Controls(sample.page(path)).special_forms}
        selection = next(link for link in Controls(sample.page("/instrumentos")).links
                         if link.startswith("/instrumentos/ficha?identity="))
        exact = parse_qs(urlsplit(selection).query)["identity"][0]
        hrefs = Controls(sample.page("/instrumentos/ficha", identity=exact)).links
        tabs = {urlsplit(link).path for link in hrefs
                if link.startswith("/instrumentos") and parse_qs(urlsplit(link).query).get("identity") == [exact]}
        market = sample.page("/instrumentos/mercado")
        empty_cell = market.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        assert forms == EXPECTED_FORMS and tabs == INSTRUMENT_TABS
        assert "REQUIERE_IDENTIDAD" in empty_cell and "href=" not in empty_cell
        return {
            "canonical_routes_rendered": len(CANONICAL_PATHS), "special_filter_routes": sorted(forms),
            "direct_route_requires_identity": True, "direct_empty_cell_has_action_link": False,
            "instrument_tabs_with_exact_identity": sorted(tabs),
        }
    finally:
        sample.doCleanups()


if __name__ == "__main__":
    print(json.dumps({"evidence_kind": "SYNTHETIC_OFFHOST", "source_projection": inspect_sources(),
                      "html_navigation": inspect_navigation()}, ensure_ascii=False, indent=2, sort_keys=True))

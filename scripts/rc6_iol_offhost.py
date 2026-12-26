#!/usr/bin/env python3
"""Publish separated proof of offhost tests, live-data viability and release lock."""
from __future__ import annotations

import argparse
import builtins
import errno
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree

from scripts.porota_testing_scope import TESTING_ONLY_MARKER
from scripts.rc6_iol_offhost_timers import DISPATCH, SCHEMA as TIMER_INVENTORY_SCHEMA, timer_inventory


ROOT = Path(__file__).resolve().parents[1]
FAMILIES = ("ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES",
            "OPCIONES", "FUTUROS", "CAUCIONES", "FCI")
LAB = "tests/test_rc6_iol_migration_offhost.py"
LAB_CLASS = "tests.test_rc6_iol_migration_offhost."
NATIVE_REPLAY = "tests/test_rc6_ppi_gateway_family_ready.py"
NATIVE_CASE = NATIVE_REPLAY + "::test_one_instrument_per_family_through_gateway_and_engine"
FI_RUNTIME = "tests/test_rc6_fixed_income_runtime.py"
FI_EXIT = "tests/test_rc6_fi_market_sale_authority.py::test_exit_reader_and_supervisor_replay_archived_wheel_books"
FI_ROUNDTRIP = "tests/test_rc6_fi_market_sale_authority.py::test_reviewed_market_lot_buys_then_sells_after_signer_ack"
FI_LOCKED_EXIT_GUARD = ("tests/test_rc6_fi_market_sale_authority.py"
                       "::test_market_buy_freeze_cannot_admit_after_exit_signer_is_revoked")
COLD_TO_HOT = ("tests/test_rc6_shadow_runtime_wiring.py"
               "::test_outside_preopen_native_discovery_promotes_warm_then_hot_never_opens")
CAUCION_SWEEP = ("tests/test_ws_caucion_12_live_ppi_wiring.py"
                 "::test_caucion_reconcile_and_sweep_keep_static_terms_separate_from_live_bid")
IOL_CAUCION_SWEEP = ("tests/test_rc6_iol_caucion_book_runtime.py"
                     "::test_book_arrival_after_hold_places_once_and_settles_cash_once")
FCI_CALENDAR = ("tests/test_rc6_a232_fund_caucion_market_entry.py"
                "::test_fci_weekday_go_and_ready_catalog_still_need_authenticated_class_calendar")
FCI_SETTLEMENT = ("tests/test_rc6_fund_attested_settlement.py"
                  "::test_runtime_settlement_applies_signed_receipts_once_and_credits_exact_payment")
FCI_NATIVE = "tests/test_rc6_fund_native_paper.py"
FUTURES_VISOR = "tests/test_rc6_visor_futures.py"
FCI_NATIVE_MIN_CASES = 14
FCI_NATIVE_REQUIRED = (
    FCI_NATIVE + "::test_native_entry_uses_real_owner_release_gate_without_spot_go_or_signer",
    FCI_NATIVE + "::test_native_cash_nav_rescue_maturity_and_restart_are_idempotent",
    FCI_NATIVE + "::test_holiday_payment_waits_for_business_day_and_verified_redemption_nav",
)
ETF_NATIVE = "tests/test_rc6_etf_native_paper_model.py"
ETF_NATIVE_REQUIRED = tuple(
    ETF_NATIVE + "::test_native_merv_scanner_entry_partial_restart_exit_without_test_fee_override[" + case + "]"
    for case in ("T0_SAME_DAY", "T1_SAME_DAY", "T0_NEXT_DAY", "T1_NEXT_DAY"))
FI_CATALOG_NATIVE = "tests/test_rc6_native_fi_catalog_path.py"
FI_CATALOG_NATIVE_REQUIRED = tuple(
    FI_CATALOG_NATIVE + "::test_regular_catalog_scanner_guard_buy_signed_partial_restart_final[" + family + "]"
    for family in ("BONOS", "LETRAS", "OBLIGACIONES"))
PAPER_CYCLES = {
    "ACCIONES": ("BUY_SELL_SIMULATED", (NATIVE_CASE + "[ACCIONES]",)),
    "CEDEARS": ("BUY_SELL_SIMULATED", (NATIVE_CASE + "[CEDEARS]",)),
    "ETFS": ("NATIVE_MERV_MODEL_AND_SYNTHETIC_GENERIC_ETF",
             (NATIVE_CASE + "[ETFS]", NATIVE_CASE + "[MERV_TEST_FEE_CYCLE]", *ETF_NATIVE_REQUIRED)),
    "BONOS": ("BUY_AND_SIGNED_BOOK2_SALE_SIMULATED", (
        FI_ROUNDTRIP + "[BONOS]",
        FI_CATALOG_NATIVE_REQUIRED[0],
        FI_RUNTIME + "::test_engine_reports_precise_input_blocker_then_keeps_event_exit_unbound[BONOS]",
        FI_EXIT + "[GD30]")),
    "LETRAS": ("BUY_AND_REDEMPTION_SIMULATED", (
        FI_RUNTIME + "::test_reviewed_letter_opens_exact_vn_and_closes_only_after_the_matched_payment",
        FI_CATALOG_NATIVE_REQUIRED[1])),
    "OBLIGACIONES": ("BUY_AND_SIGNED_BOOK2_SALE_SIMULATED", (
        FI_ROUNDTRIP + "[OBLIGACIONES]",
        FI_CATALOG_NATIVE_REQUIRED[2],
        FI_RUNTIME + "::test_engine_reports_precise_input_blocker_then_keeps_event_exit_unbound[OBLIGACIONES]",
        FI_EXIT + "[YMCJO]")),
    "OPCIONES": ("BUY_SELL_SIMULATED", (NATIVE_CASE + "[OPCIONES]",)),
    "FUTUROS": ("OPEN_MARGIN_CLOSE_SIMULATED", (NATIVE_CASE + "[FUTUROS]", FUTURES_VISOR)),
    "CAUCIONES": ("PLACEMENT_AND_MATURITY_SIMULATED", (CAUCION_SWEEP + "[CURRENT_STATIC-None]",)),
    "FCI": ("NATIVE_SUBSCRIBE_NAV_REDEEM_CASH_PAPER", FCI_NATIVE_REQUIRED + (FCI_CALENDAR, FCI_SETTLEMENT)),
}
SPOT_MULTI_CASE = "tests/test_rc6_multi_replay_spot.py::test_iol_spot_gateway_paper_cycle"
ACTIVE_PAPER_CYCLES = {
    **PAPER_CYCLES,
    "ACCIONES": ("BUY_SELL_SIMULATED", (SPOT_MULTI_CASE + "[ACCIONES-",)),
    "CEDEARS": ("BUY_SELL_SIMULATED", (SPOT_MULTI_CASE + "[CEDEARS-",)),
    "ETFS": ("NATIVE_MERV_MODEL_AND_SYNTHETIC_GENERIC_ETF",
             (SPOT_MULTI_CASE + "[ETFS-", *ETF_NATIVE_REQUIRED)),
    "OPCIONES": ("BUY_SELL_SIMULATED", (
        "tests/test_rc6_option_paper_strategy.py::test_iol_option_replays_signal_and_immutable_fees_through_paper_fills",)),
    "FUTUROS": ("OPEN_MARGIN_CLOSE_SIMULATED", (
        FUTURES_VISOR + "::test_canonical_paper_entry_mark_and_exit_use_the_current_sequenced_book",)),
}
ACTIVE_ARCHIVE_MULTI_FAMILIES = frozenset({"FUTUROS", "OPCIONES"})
PROVIDER_HOLDS = {"FUTUROS": "IOL_FUTURES_BOOK_UNVERIFIED",
                  "CAUCIONES": "IOL_REPO_REFERENCE_MISSING",
                  "FCI": "IOL_FUND_TERMS_AND_NAV_UNVERIFIED"}
FAMILY_MODELS = {
    "FCI": "tests/test_rc6_shadow_fund_execution.py",
    "CAUCIONES": "tests/test_rc6_shadow_repo_execution.py",
    "BONOS": "tests/test_rc6_shadow_debt_execution.py",
    "OBLIGACIONES": "tests/test_rc6_shadow_debt_execution.py",
    "LETRAS": "tests/test_rc6_letter_shadow_dispatch.py",
}
FAMILY_WORKER = "tests/test_rc6_shadow_family_execution.py"
MULTI_REPLAY = (
    "tests/test_rc6_multi_replay_spot.py",
    "tests/test_rc6_multi_replay_fixed_income.py",
    "tests/test_rc6_multi_replay_contracts.py",
)
REPLAY_CASE_ID = re.compile(r"\[(\w+)[-:]([A-Z0-9][A-Z0-9./_-]{0,39})\]\Z")
IOL_SPOT = frozenset({"ACCIONES", "CEDEARS", "ETFS"})
IOL_SPECIALIZED = frozenset({"BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"})
DOMAINS = {
    "a3_sequenced_futures": (FUTURES_VISOR,),
    "timers": ("tests/test_rc6_a145_timer_phases.py::test_verified_art_phases_and_com19024_snapshot_switch",
               "tests/test_rc6_a145_timer_phases.py::test_nontrading_holiday_closed_2027_never_launch_provider",
               "tests/test_rc6_iol_session_boundaries.py::test_slow_iol_completion_does_not_start_a_new_public_sweep",
               "tests/test_rc6_a145_timer_phases.py::test_december_9_reopens_paper_with_independent_family_clocks"),
    "workers": ("tests/test_porota_rootless_jobs.py", "tests/test_porota_runtime_controller.py",
                "tests/test_rc6_exit_reader_quiet_20261226.py",
                "tests/test_paper_workspace_v17.py::test_offline_candle_worker_uses_new_store_and_stops_cleanly"),
    "apis_current_book": (LAB, "tests/test_rc6_iol_rest_cutover.py", "tests/test_rc6_iol_oauth_health.py",
                          "tests/test_rc6_iol_trade_stream_pool.py"),
    "history": (LAB + "::test_iol_daily_ingest_preserves_canonical_history", "test_hf6_history_data912_v2.py",
                LAB + "::test_iol_local_eod_archive_does_not_certify_postclose_provider",
                "tests/test_rc6_a510_history_trading_day.py::TestA510TradedHistoryDay::test_december_9_archive_waits_for_last_source_close_and_opens_at_floor",
                "tests/test_rc6_installed_inventory_consistency.py",
                "tests/test_rc6_postclose_review.py::test_iol_postclose_reports_missing_provider_attestation_at_the_existing_tick",
                "tests/test_rc6_issue600_regressions.py::test_local_archives_above_old_cold_cap_without_rewriting_provenance",
                "tests/test_rc6_issue600_regressions.py::test_local_disk_reserve_drop_rolls_back_receipt_and_cursor"),
    "candles": (LAB + "::test_iol_family_contract", NATIVE_REPLAY,
                LAB + "::test_iol_inmarket_candle_evidence_binds_both_frames_to_receipts",
                "tests/test_rc6_candle_inmarket_evidence.py"),
    "engines": ("tests/test_rc6_future_paper_engine.py", "tests/test_rc6_fixed_income_runtime.py",
                "tests/test_rc6_a232_fund_caucion_market_entry.py", "tests/test_cash_sweep_runtime_hf6.py",
                "tests/test_rc6_fund_paper_allocator.py",
                "tests/test_rc6_iol_public_equity_cost_20261226.py",
                "tests/test_rc6_iol_public_secondary_cost_20261226.py",
                "tests/test_rc6_native_tariff_lineage_20261226.py",
                "tests/test_rc6_iol_fi_sale_frozen_cost_20261226.py",
                "tests/test_rc6_native_fee_reserve_future_20261226.py"),
    "funnels": ("tests/test_rc6_shadow_operational_funnel.py", "tests/test_rc6_shadow_entry_signals.py",
                "tests/test_rc6_iol_coverage.py",
                "tests/test_rc6_open_fix_forward_20261209.py::test_specialized_funded_turn_reaches_the_engine_only_after_native_confirmation",
                "tests/test_rc6_open_fix_forward_20261209.py::test_specialized_turn_rotates_and_reads_an_option_dependency_within_the_same_budget",
                COLD_TO_HOT, LAB + "::test_ggal_paper_ledger_and_exit",
                LAB + "::test_iol_scalping_native_consumes_interval_receipts_and_revokes_counter_reset",
                LAB + "::test_iol_dynamic_capacity_uses_completed_live_cycle_evidence",
                "tests/test_rc6_dynamic_orchestrator.py::test_iol_book_cannot_complete_native_ppi_spot_warmup",
                "tests/test_rc6_dynamic_orchestrator.py::test_runtime_current_book_has_distinct_clocks_and_cannot_promote_unconfirmed_volume"),
    "paper_exit": ("tests/test_rc6_take_profit_regression.py", LAB + "::test_ggal_paper_ledger_and_exit",
                   "tests/test_rc6_risk_visual_basis_20261226.py",
                   "tests/test_rc6_wealth_risk_readonly_20261226.py"),
    "native_gateway_scanner": (NATIVE_REPLAY,),
    "iol_gateway_scanner_exit": (
        LAB + "::test_ggal_paper_ledger_and_exit",
        LAB + "::test_runtime_iol_profile_starts_local_workers_without_ppi",
        LAB + "::test_iol_workers_observe_samples_and_hold_unqualified_cauciones",
        LAB + "::test_runtime_parent_registers_iol_scanner_and_exit_on_owner_rotation",
        LAB + "::test_iol_profile_rejects_legacy_provider_commands_before_gateway_attach",
        LAB + "::test_iol_scanner_phases_use_only_iol_and_hold_unqualified_trade_clock",
        "tests/test_rc6_iol_rest_cutover.py::test_gateway_owner_recovers_401_and_keeps_403_local_to_the_read",
        LAB + "::test_iol_gateway_429_blocks_opening_and_exit_until_the_shared_budget_recovers",
        LAB + "::test_iol_gateway_rolling_budget_defers_without_waiting_or_requesting_book",
        LAB + "::test_iol_gateway_binds_roles_to_separate_processes_and_rejects_stale_generation",
        LAB + "::test_iol_book_selects_best_prices_and_rejects_ambiguous_best_size",
    ),
    "family_lifecycles": (FI_RUNTIME, FI_EXIT, FI_ROUNDTRIP, FI_LOCKED_EXIT_GUARD,
                          CAUCION_SWEEP, IOL_CAUCION_SWEEP, FCI_CALENDAR, FCI_SETTLEMENT,
                          "tests/test_rc6_iol_caucion_book_runtime.py::test_paper_sweep_refreshes_ars_book_before_other_references_on_the_existing_tick",
                          "tests/test_rc6_fund_attested_settlement.py",
                          "tests/test_rc6_fund_paper_runtime.py",
                          "tests/test_rc6_native_fixed_income_paper_model.py",
                          "tests/test_rc6_native_caucion_paper_model.py",
                          "tests/test_rc6_option_paper_strategy.py"),
    "connected_family_models": (FAMILY_WORKER, *sorted(set(FAMILY_MODELS.values()))),
    "native_fund_history": ("tests/test_rc6_iol_native_fund_history.py",),
    "native_fund_paper": (FCI_NATIVE,),
    "native_local_etf_paper": (ETF_NATIVE,),
    "native_fi_regular_catalog_paper": (FI_CATALOG_NATIVE,),
    "cold_fixture_storage": (
        "tests/test_rc6_shadow_cold_audit.py::test_mutable_capture_has_no_path_and_seal_links_same_inode",
        "tests/test_rc6_shadow_cold_audit.py::test_worker_deferred_full_sha_checkpoint_and_business_parity",
    ),
    "complementary_sources": ("tests/test_rc6_a234_cafci_fci_reference.py",
                              "tests/test_rc6_ppi_public_fci_reference.py",
                              "tests/test_rc6_future_contract_policy.py",
                              "tests/test_rc6_cauciones_official_contract.py",
                              "tests/test_rc6_reference_renewal_20261226.py",
                              "tests/test_rc6_iol_caucion_neutral_catalog_20261226.py",
                              "tests/test_rc6_current_operational_profile_20261226.py",
                              "tests/test_rc6_current_dashboard_scope_20261226.py"),
    "deployment_lock": (LAB + "::test_predeploy_packaging_and_promotion_reject_testing_tree",),
    "multi_instrument_paper": MULTI_REPLAY,
}


def _test_name(node):
    return node.get("classname", "") + "." + node.get("name", "")


def _selected(name, pattern):
    path, _, testcase = pattern.partition("::")
    prefix = path.removesuffix(".py").replace("/", ".") + "."
    # Pytest uses "::" for nested selectors. JUnit emits classes in the dotted classname.
    return name.startswith(prefix + testcase.replace("::", "."))


def _summarize_instrument_cases(tests, elapsed, *, sdk_free=False):
    families = {family: {} for family in FAMILIES}
    malformed = 0
    for name, passed in tests.items():
        if not any(_selected(name, module) for module in MULTI_REPLAY):
            continue
        match = REPLAY_CASE_ID.search(name)
        if match is None or match[1] not in families or match[2] in families[match[1]]:
            malformed += 1
            continue
        family, ticker = match.groups()
        families[family][ticker] = {"status": "PASS" if passed else "FAIL",
                                     "seconds": elapsed.get(name)}

    rows = {}
    for family, instruments in families.items():
        path = "IOL_GATEWAY_PAPER" if family in IOL_SPOT else "NATIVE_CONTRACT_PAPER_REPLAY"
        hold = ("IOL_SPECIALIZED_ENTRY_EVIDENCE_REQUIRED" if family in IOL_SPECIALIZED
                else "IOL_MARKET_IDENTITY_UNSUPPORTED" if family in PROVIDER_HOLDS else None)
        passed = len(instruments) >= 3 and all(case["status"] == "PASS" for case in instruments.values())
        deferred = sdk_free and family in ACTIVE_ARCHIVE_MULTI_FAMILIES and not instruments
        rows[family] = {"status": "ARCHIVE_OFFHOST_QUORUM_REQUIRED" if deferred else "PASS" if passed else "FAIL", "path": path,
                        "iol_fixture_hold": hold, "instruments": instruments}
    status = "PASS" if not malformed and all(
        row["status"] == "PASS" or (sdk_free and family in ACTIVE_ARCHIVE_MULTI_FAMILIES
                                    and row["status"] == "ARCHIVE_OFFHOST_QUORUM_REQUIRED")
        for family, row in rows.items()) else "FAIL"
    return {"status": status, "instrument_count": sum(len(items) for items in families.values()),
            "distinct_required_per_family": 3, "go_scope": "SYNTHETIC_FIXTURE",
            "clock_and_book_or_nav": "SYNTHETIC", "market_admission_effect": "NONE",
            "invalid_case_ids": malformed, "families": rows}


def _failure_details(entry):
    """Retain only known exception types, errno and locations in the shipped source."""
    if entry is None:
        return {"frames": []}
    message = entry.get("message", "")[:2048]
    trace = (entry.text or "")[-65536:]
    classes = {name for name, cls in vars(builtins).items() if isinstance(cls, type)
               and issubclass(cls, Exception)} | {"OperationalError", "DatabaseError", "IntegrityError"}
    details = {"frames": []}
    # JUnit replaces a setup/collection error's message with a generic heading.
    error_lines = [line[1:].lstrip() for line in trace.splitlines() if re.match(r"^E\s", line)]
    for description in (message, *reversed(error_lines)):
        exception = description.split(":", 1)[0].rsplit(".", 1)[-1]
        if exception not in classes:
            continue
        details.setdefault("exception", exception)
        failure_errno = re.search(r"\[Errno ([1-9][0-9]{0,3})\]", description)
        if failure_errno and (code := int(failure_errno[1])) in errno.errorcode:
            details.setdefault("errno", code)
            details.setdefault("errno_name", errno.errorcode[code])
    # Arbitrary assertion text, local paths, function arguments and source lines remain private.
    pattern = r"^((?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py):([1-9][0-9]{0,5}): (?:in (?:[A-Za-z_]\w*|<module>)|([A-Za-z_]\w*))\s*$"
    locations = {}
    for line in trace.splitlines():
        line = line.removeprefix(str(ROOT) + "/")
        frame = re.fullmatch(pattern, line)
        if frame and (ROOT / frame[1]).is_file():
            point = f"{frame[1]}:{frame[2]}"
            locations.setdefault(point, "call")
            if frame[3] in classes:
                locations[point] = frame[3]
                details.setdefault("exception", frame[3])
    details["frames"] = list(locations.items())[-3:]
    if (failure_code := re.fullmatch(r"ValueError: (SHADOW_COLD_[A-Z_]+)", message)):
        # Only producer-defined identifiers can enter a public receipt.
        source = ROOT / "rc6_shadow_runtime/cold_audit.py"
        if source.is_file() and "'" + failure_code[1] + "'" in source.read_text():
            details["code"] = failure_code[1]
    return details


def summarize_focus(junit, exit_code, *, gateway_ipc, sdk_free=False):
    tests = {}
    elapsed = {}
    failed_cases = {}
    skipped = set()
    if junit.is_file():
        for case in ElementTree.parse(junit).iter("testcase"):
            name = _test_name(case)
            problem = next((kind for kind in ("error", "skipped", "failure") if case.find(kind) is not None), None)
            if problem == "skipped":
                skipped.add(name)
            tests[name] = problem is None and name not in tests
            if not tests[name] and len(failed_cases) < 20 and re.fullmatch(r"[A-Za-z0-9_.\[\]:/,+-]{1,220}", name):
                entry = case.find(problem) if problem is not None else None
                failed_cases[name] = {"case": name, "kind": problem or "duplicate", **_failure_details(entry)}
            try:
                seconds = float(case.get("time", ""))
                if math.isfinite(seconds) and seconds >= 0:
                    elapsed[name] = round(seconds, 3)
            except ValueError:
                pass

    def passed_patterns(patterns):
        evidence = [[passed for name, passed in tests.items() if _selected(name, pattern)]
                    for pattern in patterns]
        return all(cases and all(cases) for cases in evidence)

    active_domains = dict(DOMAINS)
    if sdk_free:
        active_domains["candles"] = tuple(x for x in DOMAINS["candles"] if x != NATIVE_REPLAY)
        active_domains["native_gateway_scanner"] = DOMAINS["iol_gateway_scanner_exit"]
    domains = {area: "PASS" if passed_patterns(patterns) else "FAIL"
               for area, patterns in active_domains.items()}
    native = {name: passed for name, passed in tests.items() if _selected(name, FCI_NATIVE)}
    native_skipped = sum(name in skipped for name in native)
    native_proof = {"status": "PASS" if passed_patterns(FCI_NATIVE_REQUIRED) and len(native) >= FCI_NATIVE_MIN_CASES
                    and all(native.values()) and not native_skipped else "FAIL",
                    "collected": len(native), "executed": len(native) - native_skipped,
                    "failed": sum(not passed and name not in skipped for name, passed in native.items()),
                    "skipped": native_skipped, "owner_gate": "REAL_NAMESPACE_OWNER_FILES",
                    "real_routes_used": []}
    domains["native_fund_paper"] = native_proof["status"]
    etf_cases = {name: passed for name, passed in tests.items() if _selected(name, ETF_NATIVE)}
    etf_skipped = sum(name in skipped for name in etf_cases)
    etf_proof = {
        "status": "PASS" if passed_patterns(ETF_NATIVE_REQUIRED) and etf_cases
                  and all(etf_cases.values()) and not etf_skipped else "FAIL",
        "collected": len(etf_cases), "executed": len(etf_cases) - etf_skipped,
        "failed": sum(not passed and name not in skipped for name, passed in etf_cases.items()),
        "skipped": etf_skipped, "source": "NORMAL_IOL_SCANNER_FROZEN_MODEL_LEDGER",
        "instrument": "MERV", "currency": "ARS", "market": "BYMA",
        "tariff_scope": "EXPLICIT_PAPER_MODEL_NOT_ACCOUNT_TARIFF", "real_routes_used": [],
    }
    domains["native_local_etf_paper"] = etf_proof["status"]
    fi_cases = {name: passed for name, passed in tests.items() if _selected(name, FI_CATALOG_NATIVE)}
    fi_skipped = sum(name in skipped for name in fi_cases)
    fi_proof = {
        "status": "PASS" if passed_patterns(FI_CATALOG_NATIVE_REQUIRED) and fi_cases
                  and all(fi_cases.values()) and not fi_skipped else "FAIL",
        "collected": len(fi_cases), "executed": len(fi_cases) - fi_skipped,
        "failed": sum(not passed and name not in skipped for name, passed in fi_cases.items()),
        "skipped": fi_skipped, "source": "REGULAR_CATALOG_IOL_SCANNER_GUARD_SIGNED_NATIVE_LEDGER",
        "families": ["BONOS", "LETRAS", "OBLIGACIONES"],
        "scope": "SYNTHETIC_MARKET_RELEASED_PAPER_MODEL_NOT_LIVE_READINESS", "real_routes_used": [],
    }
    domains["native_fi_regular_catalog_paper"] = fi_proof["status"]
    multi = _summarize_instrument_cases(tests, elapsed, sdk_free=sdk_free)
    domains["multi_instrument_paper"] = multi["status"]
    families = {}
    for family in FAMILIES:
        passed = tests.get(LAB_CLASS + f"test_iol_family_contract[{family}]") is True
        native = passed if sdk_free else passed_patterns((NATIVE_CASE + f"[{family}]",))
        cycle, sources = (ACTIVE_PAPER_CYCLES if sdk_free else PAPER_CYCLES)[family]
        cycle_passed = passed_patterns(sources)
        families[family] = {
            "fixture_test": "PASS" if passed else "FAIL",
            "fixture_source_path": ("HOLD" if family in PROVIDER_HOLDS else "OBSERVED") if passed else "UNVERIFIED",
            "native_scanner": (("IOL_REFERENCE_HOLD" if family in PROVIDER_HOLDS else "IOL_FIXTURE_OBSERVED")
                               if sdk_free else ("REFERENCE_HOLD" if family in {"FCI", "CAUCIONES"} else "CONTRACT_ADMITTED"))
            if native else "UNVERIFIED",
            "paper_cycle": cycle if cycle_passed else "UNVERIFIED",
            "market_viability": "NOT_MEASURED_OFFHOST",
            "market_blocker": PROVIDER_HOLDS.get(family, "IOL_FRESH_EXECUTABLE_PAIR_UNVERIFIED"),
        }
        if family in FAMILY_MODELS:
            families[family]["worker_shadow_model"] = ("SETTLED_IN_ISOLATED_WORKER"
                if passed_patterns((FAMILY_MODELS[family], FAMILY_WORKER)) else "UNVERIFIED")
    passed = (exit_code == 0 and tests and all(tests.values()) and all(value == "PASS" for value in domains.values())
              and all(row["fixture_test"] == "PASS" and row["native_scanner"] != "UNVERIFIED"
                      and row["paper_cycle"] != "UNVERIFIED" for row in families.values()))
    return {"schema": "porota.iol.focus.v1", "status": "PASS" if passed else "FAIL",
            "failed_cases": list(failed_cases.values()),
            "count": len(tests), "failed_or_skipped": sum(not passed for passed in tests.values()),
            "native_gateway_transport": ("RETIRED_ARCHIVE_OFFHOST_ONLY" if sdk_free else
                                         "AF_UNIX_PEERCRED" if gateway_ipc and passed else "IN_PROCESS"),
            "iol_gateway_transport": ("AF_UNIX_PEERCRED" if gateway_ipc and
                                      domains["iol_gateway_scanner_exit"] == "PASS" else "IN_PROCESS"),
            "domains": domains, "families": families, "multi_instrument_replay": multi,
            "native_fund_paper": native_proof, "native_local_etf_paper": etf_proof,
            "native_fi_regular_catalog_paper": fi_proof}


def run_focus(output):
    forbidden = {"DO_HOST", "DO_USER", "DO_SSH_KEY", "IOL_PASSWORD", "PPI_API_KEY", "PPI_API_SECRET",
                 "TELEGRAM_BOT_TOKEN", "PAPER_V17_DB_PATH"}
    if (ROOT == Path("/opt/porota-trading") or os.environ.get("POROTA_IOL_OFFHOST") != "1"
            or forbidden.intersection(name for name in os.environ if os.environ[name])
            or not (ROOT / TESTING_ONLY_MARKER).is_file()):
        raise ValueError("IOL_OFFHOST_ISOLATION_REQUIRED")
    report = run_fixture_suite()
    output.write_text(json.dumps(report, sort_keys=True) + "\n")
    return report["status"] == "PASS"


FIXTURE_TIMEOUT_SECONDS = 360
_PROGRESS_SCHEMA = "porota.iol.fixture-progress.v1"
_PROGRESS_ENV = "POROTA_RC6_FIXTURE_PROGRESS"
_SDK_FREE_FOCUS = "POROTA_RC6_SDK_FREE_FOCUS"
_SDK_FREE_SELECTION = "POROTA_RC6_SDK_FREE_SELECTION"

_RUN_STATES = {
    "COMPLETED", "PYTEST_EXIT_NONZERO", "TIMEOUT", "PROCESS_UNAVAILABLE",
    "JUNIT_INVALID", "COLLECTION_PROGRESS_UNVERIFIED",
}
_progress = None


def _fixture_selection():
    selected = sorted({test for patterns in DOMAINS.values() for test in patterns})
    return [test for test in selected if "::" not in test or test.split("::", 1)[0] not in selected]


def _progress_module(nodeid):
    return nodeid.split("::", 1)[0]


def _save_progress():
    if _progress is None:
        return
    target = Path(os.environ[_PROGRESS_ENV])
    temporary = target.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(_progress, sort_keys=True))
        temporary.replace(target)
    except OSError:
        # Diagnostics are not an authority. Missing proof cannot produce PASS.
        return


def pytest_configure(config):
    if os.environ.get(_SDK_FREE_FOCUS) == "1":
        from scripts.rc6_ci_sdk_partition import begin_scope
        begin_scope()


def pytest_collection_modifyitems(config, items):
    if os.environ.get(_SDK_FREE_FOCUS) != "1":
        return
    from scripts import rc6_ci_sdk_partition as sdk
    collected = [item.nodeid for item in items]
    active, archived, digest = sdk.policy_partition(ROOT, collected, collected, require_all_rules=False)
    out = Path(os.environ[_SDK_FREE_SELECTION])
    record = {"schema": "rc6.iol.focus-sdk-selection.v1", "policy_sha256": digest,
              "active": len(active), "archive": len(archived), "archive_sha256": sdk.nodeid_set_digest(archived)}
    with out.open("x") as handle:
        json.dump(record, handle, sort_keys=True)
    excluded = [item for item in items if item.nodeid in archived]
    config.hook.pytest_deselected(items=excluded)
    items[:] = [item for item in items if item.nodeid in active]


# These hooks are activated only by the explicit private pytest invocation.
# Never retain node IDs, params, test output, environment, local paths or args.
def pytest_collection_finish(session):
    global _progress
    if not os.environ.get(_PROGRESS_ENV):
        return
    modules = {_progress_module(selector): {"collected": 0, "completed": 0, "seconds": 0.0}
               for selector in _fixture_selection()}
    _progress = {"schema": _PROGRESS_SCHEMA, "collected": len(session.items), "completed": 0,
                 "modules": modules, "last_module": None}
    for item in session.items:
        module = _progress_module(item.nodeid)
        if module in modules:
            modules[module]["collected"] += 1
    _save_progress()


def pytest_runtest_logreport(report):
    if _progress is None:
        return
    module = _progress_module(report.nodeid)
    row = _progress["modules"].get(module)
    if row is None:
        return
    changed = _progress["last_module"] != module
    _progress["last_module"] = module
    if math.isfinite(report.duration) and report.duration >= 0:
        row["seconds"] = round(row["seconds"] + report.duration, 3)
    if report.when == "teardown":
        row["completed"] += 1
        _progress["completed"] += 1
    # Bounded private receipts, including the first pending module and each
    # transition, every 16 completed cases, and at normal session close.
    if changed or (report.when == "teardown" and _progress["completed"] % 16 == 0):
        _save_progress()


def pytest_sessionfinish(session, exitstatus):
    _save_progress()
    if os.environ.get(_SDK_FREE_FOCUS) == "1" and int(exitstatus) == 0:
        from scripts.rc6_ci_sdk_partition import finish_scope
        finish_scope()


def _valid_fixture_progress(result):
    expected = {_progress_module(selector) for selector in _fixture_selection()}
    try:
        if (not isinstance(result, dict)
                or set(result) != {"schema", "collected", "completed", "modules", "last_module"}
                or result["schema"] != _PROGRESS_SCHEMA
                or not isinstance(result["modules"], dict) or set(result["modules"]) != expected
                or result["last_module"] not in (None, *expected)
                or any(type(result[k]) is not int or not 0 <= result[k] <= 100000
                       for k in ("collected", "completed"))):
            return False
        for row in result["modules"].values():
            if (not isinstance(row, dict) or set(row) != {"collected", "completed", "seconds"}
                    or any(type(row[k]) is not int or not 0 <= row[k] <= 100000
                           for k in ("collected", "completed"))
                    or row["completed"] > row["collected"]
                    or type(row["seconds"]) not in (int, float)
                    or not math.isfinite(row["seconds"]) or not 0 <= row["seconds"] <= 100000):
                return False
        return all(result[key] == sum(row[key] for row in result["modules"].values())
                   for key in ("collected", "completed"))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def _read_fixture_progress(path):
    try:
        if path.stat().st_size <= 65536:
            result = json.loads(path.read_text())
            return result if _valid_fixture_progress(result) else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        pass
    return None


def _complete_fixture_progress(progress, count):
    return (_valid_fixture_progress(progress) and type(count) is int and count > 0
            and progress["collected"] == progress["completed"] == count
            and all(row["collected"] > 0 for row in progress["modules"].values())
            and progress["last_module"] is not None)


def fixture_execution_valid(execution, report):
    """Verify bounded receipt grammar again outside the disposable container."""
    try:
        if (not isinstance(execution, dict)
                or set(execution) != {"state", "timeout_seconds", "elapsed_seconds", "pytest_exit_code", "progress"}
                or not isinstance(execution["state"], str) or execution["state"] not in _RUN_STATES
                or type(execution["timeout_seconds"]) is not int
                or execution["timeout_seconds"] != FIXTURE_TIMEOUT_SECONDS
                or type(execution["elapsed_seconds"]) not in (int, float)
                or not math.isfinite(execution["elapsed_seconds"])
                or not 0 <= execution["elapsed_seconds"] <= FIXTURE_TIMEOUT_SECONDS + 25):
            return False
        state, code, progress = execution["state"], execution["pytest_exit_code"], execution["progress"]
        if state in {"TIMEOUT", "PROCESS_UNAVAILABLE"}:
            if code is not None:
                return False
        elif state == "PYTEST_EXIT_NONZERO":
            if type(code) is not int or code == 0 or not -255 <= code <= 255:
                return False
        elif type(code) is not int or code != 0:
            return False
        if progress is not None and not _valid_fixture_progress(progress):
            return False
        complete = _complete_fixture_progress(progress, report.get("count"))
        if state == "COMPLETED" and not complete:
            return False
        if report.get("status") == "PASS":
            sdk_focus = report.get("sdk_focus")
            if sdk_focus is not None:
                selection = sdk_focus.get("selection") if isinstance(sdk_focus, dict) else None
                if (not isinstance(selection, dict) or sdk_focus.get("scope") != "ACTIVE_SDK_ABSENT"
                        or sdk_focus.get("archive_qualification") != "OFFHOST_GLOBAL_EXACT_QUORUM_REQUIRED"
                        or selection.get("active") != report.get("count")
                        or type(selection.get("archive")) is not int or selection["archive"] <= 0):
                    return False
            return state == "COMPLETED" and complete
        return report.get("status") == "FAIL"
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def run_fixture_suite(*, sdk_free=False):
    """Exercise exact focused selection; legacy SDK cases are separately offhost."""

    with tempfile.TemporaryDirectory(prefix="rc6-iol-validation-") as temporary:
        directory = Path(temporary)
        junit, progress_file = directory / "focused.xml", directory / "progress.json"
        selected = _fixture_selection()
        command = [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                   "-p", "scripts.rc6_iol_offhost", "-o", "xfail_strict=true",
                   "--basetemp", str(directory / "cases"), "--junitxml", str(junit), *selected]
        start = time.monotonic()
        code, state = None, "PROCESS_UNAVAILABLE"
        proof = None
        env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", **{_PROGRESS_ENV: str(progress_file)})
        # Nested synthetic harnesses must not inherit an outer receipt path.
        for key in (_SDK_FREE_FOCUS, _SDK_FREE_SELECTION, "RC6_CI_SDK_SCOPE", "RC6_CI_SDK_SCOPE_RECEIPT"):
            env.pop(key, None)
        if sdk_free:
            from scripts import rc6_ci_sdk_partition as sdk
            env = sdk.scope_environment(env, ROOT, "ACTIVE", directory / "sdk-scope.json")
            env.update({_SDK_FREE_FOCUS: "1", _SDK_FREE_SELECTION: str(directory / "sdk-selection.json")})
        try:
            result = subprocess.run(command, cwd=ROOT, check=False, timeout=FIXTURE_TIMEOUT_SECONDS,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            code = result.returncode
            state = "COMPLETED" if code == 0 else "PYTEST_EXIT_NONZERO"
        except subprocess.TimeoutExpired:
            state = "TIMEOUT"
        except (OSError, subprocess.SubprocessError):
            pass
        elapsed = round(time.monotonic() - start, 3)
        progress = _read_fixture_progress(progress_file)
        try:
            report = summarize_focus(junit, 0 if state == "COMPLETED" else 1,
                                     gateway_ipc=os.environ.get("POROTA_IOL_OFFHOST_IPC") == "1", sdk_free=sdk_free)
        except (OSError, ValueError, ElementTree.ParseError):
            if state == "COMPLETED":
                state = "JUNIT_INVALID"
            report = summarize_focus(directory / "absent.xml", 1, gateway_ipc=False, sdk_free=sdk_free)
        if state == "COMPLETED" and not _complete_fixture_progress(progress, report["count"]):
            state = "COLLECTION_PROGRESS_UNVERIFIED"
        if sdk_free and state == "COMPLETED":
            try:
                sdk.verify_scope_receipt(directory / "sdk-scope.json", "ACTIVE")
                records = (directory / "sdk-selection.json")
                if records.stat().st_size > 1024:
                    raise ValueError("FOCUS_SELECTION_UNVERIFIED")
                proof = json.loads(records.read_text())
                if (proof.get("schema") != "rc6.iol.focus-sdk-selection.v1"
                        or type(proof.get("active")) is not int or proof["active"] != report["count"]
                        or type(proof.get("archive")) is not int or proof["archive"] <= 0
                        or not all(type(proof.get(k)) is str and re.fullmatch(r"[0-9a-f]{64}", proof[k])
                                   for k in ("archive_sha256", "policy_sha256"))):
                    raise ValueError("FOCUS_SELECTION_UNVERIFIED")
            except (OSError, ValueError, KeyError, TypeError):
                state = "COLLECTION_PROGRESS_UNVERIFIED"
        if sdk_free:
            report["sdk_focus"] = {"scope": "ACTIVE_SDK_ABSENT",
                "selection": proof, "archive_qualification": "OFFHOST_GLOBAL_EXACT_QUORUM_REQUIRED"}
        if state != "COMPLETED":
            report.update(status="FAIL", native_gateway_transport="IN_PROCESS",
                          iol_gateway_transport="IN_PROCESS")
        report["fixture_execution"] = {"state": state, "timeout_seconds": FIXTURE_TIMEOUT_SECONDS,
                                       "elapsed_seconds": elapsed, "pytest_exit_code": code,
                                       "progress": progress}
        return report


def _read(directory, name):
    try:
        path = directory / name
        if path.is_file() and path.stat().st_size <= 1024 * 1024:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def verdict(directory, identity):
    focus = _read(directory, "focus.json")
    code = _read(directory, "code.json")
    functional = _read(directory, "functional.json")
    timer = _read(directory, "timer.json")
    timer_dispatch = _read(directory, "timer_inventory.json")
    def exact(value):
        return all(value.get(key) == expected for key, expected in identity.items())

    collected = code.get("collected")
    regression = bool(code.get("schema") == "porota.code-tests.v1" and code.get("status") == "PASS"
                      and exact(code) and type(collected) is int and 0 < collected == code.get("executed")
                      and all(type(code.get(key)) is int and code[key] == 0
                              for key in ("failed", "errors", "skipped")))
    paper = (functional.get("schema") == "porota.functional.v1" and functional.get("status") == "PASS"
             and exact(functional) and functional.get("order_routes_blocked") is True
             and type(functional.get("real_orders_sent")) is int and functional["real_orders_sent"] == 0)
    families, domains = focus.get("families"), focus.get("domains")
    focused = (focus.get("schema") == "porota.iol.focus.v1" and focus.get("status") == "PASS"
               and focus.get("native_gateway_transport") == "AF_UNIX_PEERCRED"
               and focus.get("iol_gateway_transport") == "AF_UNIX_PEERCRED"
               and isinstance(families, dict) and set(families) == set(FAMILIES)
               and all(isinstance(row, dict) and row.get("fixture_test") == "PASS"
                       and row.get("paper_cycle") == PAPER_CYCLES[family][0]
                       for family, row in families.items())
               and isinstance(domains, dict) and set(domains) == set(DOMAINS)
               and all(value == "PASS" for value in domains.values()))
    scheduled = (timer.get("schema") == "porota.iol.offhost.timer.v1"
                 and timer.get("scheduler") == "SYSTEMD_TRANSIENT_TIMER"
                 and exact(timer) and timer.get("triggered") is True
                 and timer.get("worker_completed") is True)
    expected_timers = timer_inventory(ROOT, identity["source_sha"])
    dispatched = (timer_dispatch.get("schema") == TIMER_INVENTORY_SCHEMA and exact(timer_dispatch)
                  and timer_dispatch.get("dispatch") == DISPATCH
                  and timer_dispatch.get("worker") == "READ_ONLY_SOURCE_HASH_CHECK"
                  and timer_dispatch.get("production_service_bodies") == "NOT_EXECUTED"
                  and timer_dispatch.get("timers") == {
                      name: {**source, "triggered": True, "worker_completed": True}
                      for name, source in expected_timers.items()})
    return {"schema": "porota.iol.offhost.v1", **identity,
            "environment": "OFFHOST_REPLAY", "regression": "PASS" if regression else "FAIL",
            "paper_and_http": "PASS" if paper else "FAIL", "focused": "PASS" if focused else "FAIL",
            "systemd_timer": "PASS" if scheduled else "FAIL",
            "active_timer_dispatches": len(expected_timers) if dispatched else 0,
            "native_gateway_transport": focus.get("native_gateway_transport", "UNVERIFIED"),
            "iol_gateway_transport": focus.get("iol_gateway_transport", "UNVERIFIED"),
            "offhost_tests": "PASS" if regression and paper and focused and scheduled and dispatched else "FAIL",
            "regression_tests": code.get("executed") if regression else None,
            "real_orders_sent": 0 if paper else None, "deployment_allowed": False,
            "market_viability": "NOT_MEASURED_OFFHOST", "reason": "IOL_EXECUTABLE_LIVE_COVERAGE_UNVERIFIED",
            "domains": domains if isinstance(domains, dict) else {},
            "families": families if isinstance(families, dict) else {}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("focus", "verdict"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--source-tree")
    parser.add_argument("--image-id")
    args = parser.parse_args()
    if args.action == "focus":
        return 0 if run_focus(args.output) else 1
    identity = {"source_sha": args.source_sha, "source_tree": args.source_tree, "image_id": args.image_id}
    if (not args.directory or not all(re.fullmatch("[0-9a-f]{40}", value or "") for value in
                                      (args.source_sha, args.source_tree))
            or not re.fullmatch("sha256:[0-9a-f]{64}", args.image_id or "")):
        parser.error("Exact test image identity is required")
    report = verdict(args.directory, identity)
    args.output.write_text(json.dumps(report, sort_keys=True) + "\n")
    print(json.dumps(report, sort_keys=True))
    return 0 if report["offhost_tests"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())


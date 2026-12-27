"""Retired PPI runtime routines for OFFHOST fixture replay ONLY.

The real runtime must not import these routines. This copy preserves the
historical book/receipt/EXIT assertions without reopening a production path.
HTTP replay requires the intercepted HTTPAdapter.send; the signed FI replay
accepts only its exact in-memory fixture capture. No production transport.
"""
from contextlib import nullcontext
import logging
import os
import threading
import time
import json
import sqlite3

from bv_paper_runtime import _exit_portfolio, _best_effort_runtime_event

LOG = logging.getLogger("archive_ppi_offhost_fixture")


def _require_offhost_http_fixture(fake_send):
    from requests.adapters import HTTPAdapter
    from bd_ppi_readonly_guard import ReadOnlyTransportGuard
    # The real guard wraps HTTPAdapter.send after the replay installs its
    # fixture. Verify the live guard's actual underlying transport and
    # custody, not merely the module name of the guard wrapper.
    guard = ReadOnlyTransportGuard._active_guard
    if guard is None:
        original = HTTPAdapter.send
    else:
        guard._require_owned_hooks()
        original = guard._original_send
    if (original is not fake_send or getattr(fake_send, "__module__", "") not in {
            "tests.test_rc6_ppi_gateway_family_ready", "test_rc6_ppi_gateway_family_ready"}):
        raise AssertionError("ARCHIVAL_PPI_FAKE_HTTP_TRANSPORT_REQUIRED")


def _require_issue465_fake_wire(reader, fake_send, baseline_send):
    """Only the two historical #465 wire fixtures, never a live transport."""
    from bd_ppi_readonly_guard import ProductionMarketReader, ReadOnlyTransportGuard
    from types import FunctionType

    if type(reader) is not ProductionMarketReader or type(fake_send) is not FunctionType:
        raise AssertionError("ARCHIVAL_465_FAKE_READER_REQUIRED")
    guard = ReadOnlyTransportGuard._active_guard
    if guard is None:
        raise AssertionError("ARCHIVAL_465_GUARD_REQUIRED")
    guard._require_owned_hooks()
    if guard._original_send is not fake_send:
        raise AssertionError("ARCHIVAL_465_FAKE_SEND_REQUIRED")
    baseline_modules = {"tests.test_rc6_ppi_capacity_benchmark", "test_rc6_ppi_capacity_benchmark"}
    if (type(baseline_send) is not FunctionType or baseline_send.__module__ not in baseline_modules
            or baseline_send.__qualname__ != "wire.<locals>.send"):
        raise AssertionError("ARCHIVAL_465_BASE_FIXTURE_REQUIRED")
    if fake_send is not baseline_send:
        wrapped_modules = {"tests.test_issue465_budget_adversarial", "test_issue465_budget_adversarial"}
        closure = dict(zip(fake_send.__code__.co_freevars, fake_send.__closure__ or ()))
        original = closure.get("original_send")
        if (fake_send.__module__ not in wrapped_modules or fake_send.__qualname__ !=
                "test_five_real_positions_stale_scanner_current_fresh_exit_book_independent.<locals>.stale_current_send"
                or original is None or original.cell_contents is not baseline_send):
            raise AssertionError("ARCHIVAL_465_WRAPPED_FIXTURE_REQUIRED")


def _require_historical_future_book_fixture(reader):
    """Strict in-memory PPI-era futures identity fixtures before native Visor review."""
    fixture = type(reader)
    modules = {
        "tests.test_rc6_a1115_ppi_identity_guard": {
            "test_future_exit_reader_rejects_wrong_book_with_missing_catalog.<locals>.Reader",
            "test_future_exit_reader_accepts_genuine_book_without_catalog.<locals>.Reader",
        },
        "tests.test_rc6_future_programming_complete": {
            "test_exit_book_collector_reads_active_futures_and_restores_exact_snapshot.<locals>.Reader",
        },
    }
    name = fixture.__module__
    if not name.startswith("tests."):
        name = "tests." + name
    if (fixture.__qualname__ not in modules.get(name, set())
            or vars(reader) or not callable(getattr(reader, "book", None))):
        raise AssertionError("ARCHIVAL_FUTURE_IN_MEMORY_FIXTURE_REQUIRED")


def _start_ppi_gateway_server(owner, *, fake_send):
    _require_offhost_http_fixture(fake_send)
    owner.start_gateway()
    server_thread = threading.Thread(
        target=owner.serve_gateway_forever,
        name="ppi-single-owner-unix-server", daemon=True)
    server_thread.start()
    return server_thread


def _close_ppi_gateway_server(owner, server_thread):
    if server_thread is not None and server_thread.is_alive():
        owner.shutdown_gateway()
        server_thread.join(timeout=5)
        if server_thread.is_alive():
            # Never restore the guard while a listener can dispatch reads.
            raise RuntimeError("PPI_GATEWAY_SOCKET_DRAIN_UNVERIFIED")
    owner.close_gateway()  # refuses an in-flight wire executor


def collect_archival_exit_books(reader, store, policy, at, *, fake_send=None, capture_once=None, baseline_send=None, future_fixture=False, should_stop=lambda: False,
                       pause=lambda: None, beat=lambda: None, sale_witness=None,
                       portfolio=None, verified=None, book_expiries=None):
    """Historical replay only: original book/receipt/position traversal."""
    from rc6_ppi_gateway_reader_adapter import SharedPPIReaderAdapter
    from types import SimpleNamespace, FunctionType
    if future_fixture:
        if any(value is not None for value in (fake_send, capture_once, baseline_send)):
            raise AssertionError("ARCHIVAL_FUTURE_FIXTURE_TRANSPORT_CONFLICT")
        _require_historical_future_book_fixture(reader)
    elif baseline_send is not None:
        if capture_once is not None:
            raise AssertionError("ARCHIVAL_465_FIXTURE_TRANSPORT_CONFLICT")
        _require_issue465_fake_wire(reader, fake_send, baseline_send)
    elif capture_once is not None:
        # Only the six signed FI cases' local historical capture is accepted;
        # an arbitrary duck-typed provider or callable cannot use this route.
        if (fake_send is not None or type(reader) is not SimpleNamespace
                or vars(reader) != {"book_with_native_receipt": capture_once}
                or type(capture_once) is not FunctionType
                or capture_once.__module__ not in {
                    "tests.test_rc6_fi_market_sale_authority", "test_rc6_fi_market_sale_authority"}
                or capture_once.__qualname__ !=
                    "test_exit_reader_and_supervisor_replay_archived_wheel_books.<locals>.capture_once"):
            raise AssertionError("ARCHIVAL_FI_IN_MEMORY_CAPTURE_REQUIRED")
    else:
        if not isinstance(reader, SharedPPIReaderAdapter):
            raise AssertionError("ARCHIVAL_PPI_FIXTURE_READER_REQUIRED")
        _require_offhost_http_fixture(fake_send)
    from bf_production_paper_observer import normalize_quote
    from dataclasses import replace
    from bs_instrument_contracts import contract_from_metadata
    from rc6_fixed_income_sale_authority import SALE_FAMILIES, native_book_fields, native_market_sale_enabled
    from bd_ppi_readonly_guard import retry_read, session_invalid
    from rc6_ppi_gateway_reader_adapter import gateway_reader_needs_reattach
    import bu_instrument_catalog as catalog
    from rc6_paper_family_lifecycle import future_position_contract
    positions, invalid = _exit_portfolio(store) if portfolio is None else portfolio
    failures = len(invalid)
    for p in positions:
        if should_stop():
            break
        beat()
        stage = "EXECUTION_POLICY"
        started = time.monotonic()
        try:
            is_future = p.get("asset_class") == "FUTUROS"
            if not is_future and policy.execution_error(p, at):
                continue
            original_contract = future_position_contract(p) if is_future else None
            stage = "BROKER_BOOK"
            scope = getattr(reader, "read_scope", None)
            identity = (p["symbol"], p["asset_class"], p["market"], p["currency"], p["settlement"])
            native_book_reader = getattr(reader, "book_with_native_receipt", None)
            native_book = None
            decision = None
            native_sale = (p["asset_class"] in SALE_FAMILIES and callable(native_book_reader)
                           and native_market_sale_enabled(identity))
            if native_sale and sale_witness:
                try:
                    decision = sale_witness.acknowledge(p["paper_id"])
                except (OSError, ValueError, sqlite3.Error) as exc:
                    LOG.warning("FI_EXIT_ACK_UNAVAILABLE:%s", type(exc).__name__)
            with (scope(priority="EXIT_CRITICAL", identity=identity) if callable(scope) else nullcontext()):
                if native_sale:
                    native_book = retry_read(lambda: native_book_reader(
                        p["symbol"], p["asset_class"], p["settlement"]), retries=1)
                    book = native_book["raw_payload"]
                else:
                    book = retry_read(lambda: reader.book(
                        p["symbol"],p["asset_class"],p["settlement"]), retries=1)
            if decision:
                try:
                    sale_witness.witness_first_later_book(decision)
                except (OSError, ValueError, sqlite3.Error) as exc:
                    LOG.warning("FI_EXIT_BOOK2_UNAVAILABLE:%s", type(exc).__name__)
            stage = "CATALOG_LOOKUP"
            metadata = catalog.lookup(store,p["symbol"],p["asset_class"],p["settlement"],
                                      market=p["market"], currency=p["currency"])
            stage = "NORMALIZE_QUOTE"
            q = normalize_quote(p["symbol"],p["asset_class"],p["settlement"],{},book,
                                metadata=metadata, identity=identity)
            if native_book is not None:
                try:
                    native_book_fields(native_book, identity)
                    held_contract = contract_from_metadata(p["symbol"], p["asset_class"],
                        json.loads(p["features_json"])["financial_contract"])
                    if held_contract.key == identity:
                        q = replace(q, contract=held_contract, ppi_native_rest_book=native_book)
                except (ValueError, KeyError, TypeError, ArithmeticError):
                    # Preserve the ordinary exit mark, without binding an ambiguous witness.
                    pass
            if is_future:
                # Request identity is the exact position; catalog changes cannot
                # invent new exit terms or grant fresh entry authority.
                q = replace(q, contract=original_contract, currency=p["currency"],
                            market=p["market"], opening_block_reason="FUTURES_EXIT_ONLY_DURABLE_CONTRACT")
            stage = "PERSIST_QUOTE"
            if verified is not None:
                # The IOL round only credits a book after exact identity,
                # venue time and the durable snapshot have all been checked.
                error = q.time_error(q.observed_at)
                if error or q.monetary_identity() != (p["currency"], p["market"]):
                    raise ValueError(error or "IOL_EXIT_BOOK_IDENTITY_MISMATCH")
            store.add_quote(q)
            stage = "VALIDATE_QUOTE"
            if q.time_error(q.observed_at):
                failures += 1
            q.monetary_identity()
            if verified is not None:
                verified.add(p["paper_id"])
            if book_expiries is not None:
                from bs_instrument_contracts import utc_microseconds

                max_age = min(120, int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS", "120")))
                book_expiries.append(min(utc_microseconds(q.book_at), utc_microseconds(q.observed_at))
                                     + max_age * 1_000_000)
        except Exception as exc:
            if session_invalid(exc) or (stage == "BROKER_BOOK" and
                    gateway_reader_needs_reattach(exc)):
                raise
            failures += 1
            sqlite_code = str(getattr(exc, "sqlite_errorname", "") or "")
            suffix = (";sqlite=" + sqlite_code) if sqlite_code else ""
            suffix += f";elapsed_ms={round((time.monotonic() - started) * 1000, 3)}"
            _best_effort_runtime_event(
                store, "EXIT_BOOK_ERROR",
                f"{p['symbol']}: {type(exc).__name__};stage={stage}{suffix}",
                p["paper_id"])
        pause()
    return failures



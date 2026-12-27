"""Refresh native PAPER learning once after installing an immutable release.

The deploy owner invokes this module in the installed observer. It uses the
actual wall clock, the canonical database and normal additive startup schema;
it does not replay decisions or copy the market database.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sqlite3
import time

from cg_paper_workspace import capital_profile, database_path, identity_from_connection, runtime_store
from rc6_counterfactual_close import (COUNTERFACTUAL_FAILURE_PHASES, MAX_CLOSE_WALL_SECONDS, _error,
                                      latest_complete_session, materialize, source_reader)
from rc6_monthly_learning import materialize as materialize_monthly

SCHEMA = "rc6.learning-release-refresh.v1"
SOURCE = "RC6_RELEASE_EVIDENCE"


def _paper_guard(source):
    before = source.stat()
    with source_reader(source) as read:
        deadline = time.monotonic() + 1
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("BEGIN")
        identity = identity_from_connection(read)
        guard = read.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchone()
        if (read.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal"
                or identity.get("initial_capital_json") != capital_profile()
                or guard is None or guard[0] != "PRODUCTION_PAPER" or type(guard[1]) is not int or guard[1] != 0):
            raise ValueError("LEARNING_RELEASE_PAPER_STATE_UNVERIFIED")
    after = source.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise ValueError("LEARNING_RELEASE_SOURCE_REPLACED")
    return (after.st_dev, after.st_ino), identity["dataset_id"]


def _fci_metadata(store, now):
    """Inspect the already received typed FCI reference; never construct a client."""
    from rc6_fund_nav_history import (NATIVE_NAV_REFERENCE_POLICY, latest_eligible_nav, nav_attempt,
                                      observed_history, observed_iol_redemption_terms, required_valuation_date)
    from rc6_fund_paper_runtime import _native_source, _reference
    from rc6_iol_family_reference import _fund_asset_reference_valid

    required = None
    try:
        required = required_valuation_date(now).isoformat()
        ref, _, _ = _reference(store)
        assets = ref.get("fci_asset_references")
        histories = ref.get("fci_nav_histories")
        reads = ref.get("fci_nav_reads")
        reads = reads if isinstance(reads, dict) else {}
        if not isinstance(assets, dict) or not isinstance(histories, dict):
            raise ValueError("FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING")
        if len(assets) > 256 or len(histories) > 256:
            raise ValueError("FCI_RELEASE_REFERENCE_READ_BUDGET")
        rows = []
        valid_assets = valid_histories = terms_ready = required_ready = native_ars_inputs_verified = 0
        for symbol in sorted(assets):
            asset = assets[symbol]
            row = {"symbol": symbol, "nav_freshness": "NO_VERIFICADO"}
            try:
                if (not isinstance(asset, dict) or not _fund_asset_reference_valid(
                        asset, symbol, {(asset.get("currency"), asset.get("term"))}, now)):
                    raise ValueError("FCI_NATIVE_IDENTITY_UNVERIFIED")
                valid_assets += 1
                row.update(currency=asset["currency"], identity_known_at=asset["observed_at"])
                terms = observed_iol_redemption_terms(symbol, asset["currency"], now)
                terms_ready += int(terms is not None)
                row["dated_terms_ready"] = terms is not None
                history = histories.get(symbol)
                marks = observed_history(history, symbol, asset["currency"], now) if history is not None else None
                row.update(nav_attempt(reads.get(symbol), symbol, asset["currency"], now, history))
                if history is None:
                    raise ValueError(row.get("nav_attempt_reason", "FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING"))
                valid_histories += 1
                selected = latest_eligible_nav(marks, now)
                required_ready += int(selected is not None)
                last = max(marks, default=None)
                row.update(latest_nav_date=last, nav_known_at=marks[last]["known_at"] if last else None,
                           selected_native_nav_date=selected["valuation_date"] if selected else None,
                           selected_native_nav_known_at=selected["known_at"] if selected else None,
                           last_read_at=history["last_read_at"], last_read_state=history.get("last_read_state"),
                           nav_freshness=("REQUIRED_NAV_AVAILABLE" if selected is not None else
                                          "NAV_STALE" if last else "NO_DATED_NAV"))
                if asset["currency"] == "ARS" and selected is not None and terms is not None:
                    # Verify the same identity, source read, NAV and dated term
                    # as the normal PAPER worker, without checking admission or
                    # running any order or provider method.
                    source = _native_source(ref, symbol, now)
                    native_ars_inputs_verified += 1
                    row["native_paper_source"] = {
                        "state": "VERIFIED",
                        "provider_bar_at": source["mark"]["provider_bar_at"],
                        "nav_response_sha256": source["mark"]["reference"].split(":", 1)[0],
                        "redemption_business_days": terms["business_days"],
                        "terms_known_at": terms["known_at"],
                        "terms_source": terms["source"],
                        "terms_sha256": terms["source_sha256"],
                    }
            except (OSError, ValueError, KeyError, TypeError) as exc:
                row["reason"] = _error(exc)
            if len(rows) < 64:
                rows.append(row)
        return {"state": "OBSERVED" if valid_assets else "UNAVAILABLE", "native_assets": valid_assets, "nav_histories": valid_histories,
                "dated_terms_ready": terms_ready, "required_nav_ready": required_ready,
                "native_ars_inputs_verified": native_ars_inputs_verified,
                "availability": "AVAILABLE" if required_ready else "UNAVAILABLE", "required_nav_date": required, "symbols": rows,
                "minimum_nav_date": required, "availability_scope": "CAUSAL_NATIVE_NAV_ONLY", "paper_entry_authority": False,
                "nav_reference_policy": NATIVE_NAV_REFERENCE_POLICY, "nav_reference_evaluated_at": now.isoformat(),
                "sample_truncated": len(assets) > 64, "symbol_limit": 64}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"state": "NO_VERIFICADO", "reason": _error(exc), "native_assets": None,
                "nav_histories": None, "dated_terms_ready": None, "required_nav_ready": None,
                "native_ars_inputs_verified": None,
                "availability": "UNAVAILABLE", "required_nav_date": required,
                "minimum_nav_date": required, "availability_scope": "CAUSAL_NATIVE_NAV_ONLY", "paper_entry_authority": False,
                "nav_reference_policy": NATIVE_NAV_REFERENCE_POLICY, "nav_reference_evaluated_at": now.isoformat(),
                "symbols": [], "symbol_limit": 64}


def refresh():
    """No replay clock/path flags: a publication becomes known only now."""
    started = time.monotonic()
    now = datetime.now(timezone.utc)
    if (os.getenv("ALLOW_REAL_ORDERS", "false").lower() not in {"false", "0", ""}
            or os.getenv("REAL_ORDER_CAPABILITY", "BLOCKED") != "BLOCKED"
            or os.getenv("EXECUTION_MODE", "SIMULATION") not in {"SIMULATION", "SIMULATED"}):
        raise ValueError("LEARNING_RELEASE_PAPER_SAFETY_CONTRADICTION")
    source = database_path()
    if not source.is_file():
        raise ValueError("LEARNING_RELEASE_NATIVE_SOURCE_REQUIRED")
    before = _paper_guard(source)
    session = latest_complete_session(now)
    # This one-shot deploy command is a schema parent, like normal runtime
    # startup. It restores its local READY environment before producing reads.
    ready = os.environ.get("POROTA_RUNTIME_SCHEMA_READY")
    try:
        os.environ["POROTA_RUNTIME_SCHEMA_READY"] = "0"
        store = runtime_store(source)  # PaperStore.__init__ -> the normal init_db().
    finally:
        if ready is None:
            os.environ.pop("POROTA_RUNTIME_SCHEMA_READY", None)
        else:
            os.environ["POROTA_RUNTIME_SCHEMA_READY"] = ready
    if _paper_guard(source) != before:
        raise ValueError("LEARNING_RELEASE_SOURCE_REPLACED")
    result = {"schema": SCHEMA, "state": "COMPLETE", "known_at": now.isoformat(timespec="microseconds"),
              "session": session.isoformat(), "source": SOURCE, "native_source": "NATIVE_PAPER_WAL",
              "release_sha": os.getenv("POROTA_BUILD_SHA"), "real_orders_sent": 0,
              "schema_migration": "NORMAL_PAPERSTORE_INIT_DB"}
    with source_reader(source) as read:
        phase = read.execute("SELECT session_state FROM observer_state WHERE id=1").fetchone()[0]
    for key, producer in (("counterfactual", materialize), ("monthly", materialize_monthly)):
        if phase not in {"MARKET_CLOSED", "CLOSED"}:
            result[key] = {"state": "DEFERRED_ACTIVE_SESSION", "reason": "RUNTIME_SESSION_NOT_CLOSED",
                           "runtime_session_state": phase, "latest_complete_session": session.isoformat()}
            result["state"] = "PARTIAL_SCOPE"
            continue
        try:
            options = {"deadline": started + MAX_CLOSE_WALL_SECONDS} if key == "counterfactual" else {}
            published = producer(at=now, db_path=source, session=session, **options)
            if key == "counterfactual":
                result[key] = {"state": "COMPLETE", **{name: published[name] for name in
                    ("session", "rules", "revision", "manifest", "completed_at", "inspected", "decisions", "auxiliary")}}
            else:
                result[key] = published
        except (OSError, ValueError, sqlite3.Error) as exc:
            result[key] = {"state": "BLOCKED", "reason": _error(exc)}
            failed_phase = getattr(exc, "failure_phase", None)
            if key == "counterfactual" and failed_phase in COUNTERFACTUAL_FAILURE_PHASES:
                result[key]["failure_phase"] = failed_phase
            result["state"] = "PARTIAL"
    result["fci"] = _fci_metadata(store, now)
    from rc6_paper_retrospective import materialize as retrospective
    try:
        result["paper_retrospective"] = retrospective(at=now, db_path=source)
        if result["paper_retrospective"]["state"] != "COMPLETE":
            result["state"] = "PARTIAL"
    except (OSError, ValueError, sqlite3.Error) as exc:
        result["paper_retrospective"] = {"state": "BLOCKED", "reason": _error(exc)}
        result["state"] = "PARTIAL"
    from rc6_scalping_retrospective import (MAX_PUBLICATION_RESERVE, MAX_SECONDS, SCALPING_FAILURE_PHASES,
                                            materialize_until_complete)
    try:
        # The rootless parent limits this command to 150 s. Preserve 5 s for
        # the final PAPER guard and receipt. Never borrow from a future scan.
        available = 150 - 5 - (time.monotonic() - started)
        if available < MAX_SECONDS:
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
        scan_seconds = min(45, available)
        reserve = min(MAX_PUBLICATION_RESERVE, available - scan_seconds)
        result["scalping"] = materialize_until_complete(
            at=now, db_path=source, budget_seconds=scan_seconds, publication_reserve_seconds=reserve)
        if result["scalping"]["state"] == "PARTIAL" and result["state"] == "COMPLETE":
            result["state"] = "PARTIAL_SCOPE"
    except (OSError, ValueError, sqlite3.Error) as exc:
        result["scalping"] = {"state": "BLOCKED", "reason": _error(exc)}
        phase = getattr(exc, "failure_phase", None)
        if isinstance(phase, str) and phase in SCALPING_FAILURE_PHASES:
            result["scalping"]["failure_phase"] = phase
        result["state"] = "PARTIAL"
    if _paper_guard(source) != before:
        raise ValueError("LEARNING_RELEASE_SOURCE_REPLACED")
    success = result["state"] in {"COMPLETE", "PARTIAL_SCOPE"}
    result["result"] = "REFRESHED" if success else "REFRESH_PARTIAL"
    result["exit_code"] = 0 if success else 2
    return result


def main():
    try:
        result = refresh()
    except (OSError, ValueError, sqlite3.Error) as exc:
        result = {"schema": SCHEMA, "source": SOURCE, "state": "BLOCKED", "result": "BLOCKED",
                  "reason": _error(exc), "exit_code": 2}
    print(json.dumps(result, sort_keys=True))
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())

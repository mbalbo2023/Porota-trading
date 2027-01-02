"""Bounded, independent PAPER SQL reconciliation of selected Trader source pages.

This is a read-only audit of the projection inputs, not a browser/ledger-wide
certificate. No raw identity, pricing, quantity, balance or SQL leaves it.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
import json
import math
import os
import re
import sqlite3
from contextlib import ExitStack
import time

from bs_instrument_contracts import CASH_CURRENCIES
from scripts.rc6_family_source_readiness import UNKNOWN_REASONS as FAMILY_UNKNOWN_REASONS

SCHEMA = "porota.rc6.trader-source-sql-audit.v1"
SCOPE = "BOUNDED_TRADER_SOURCE_PAGE_RECONCILIATION"
PAGE_LIMIT = 10
QUERY_BUDGET_S = 5.0
DECIMAL_BOUND = 128
POSITION_KEYS = ("paper_id", "symbol", "asset_class", "market", "currency", "settlement",
                 "source", "strategy_version", "status", "opened_at", "closed_at")
POSITION_AMOUNTS = ("quantity", "entry_price", "entry_cost")
BALANCE_AMOUNTS = ("cash", "exposure", "pending_proceeds", "caucion_principal", "caucion_accrued",
                   "unrealized_pnl", "realized_pnl", "equity")
CHECK_NAMES = ("open_positions_first_page", "latest_currency_balances", "global_occupancy_cap",
               "native_fci_first_pages", "automatic_ars_fci_capital_budget", "canonical_family_readiness")
GAP_NAMES = ("OTHER_TRADER_TABLES_AND_FILTERS", "BROWSER_TO_SQL_SAME_CUT",
             "FULL_POSITION_LOTS_EXIT_QUOTE_PNL", "FCI_FULL_NAV_LIFECYCLE_CASH_AND_FILTERS",
             "PER_INSTRUMENT_SECTOR_FAMILY_ADMISSION", "HISTORICAL_ROUND_RECONCILIATION")


class Unverified(ValueError):
    pass


class Mismatch(ValueError):
    pass


class SourceContradiction(Mismatch):
    """Measured raw SQL contradiction independent of projection availability."""


def need(condition, reason):
    if not condition:
        raise Unverified(reason)


def match(condition, reason):
    if not condition:
        raise Mismatch(reason)


def rows(connection, query, parameters=()):
    return [dict(row) for row in connection.execute(query, parameters)]


def measured_decimal(value):
    if value is None or isinstance(value, bool):
        raise Unverified("SOURCE_NUMERIC_VALUE_UNVERIFIED")
    raw = str(value)
    need(len(raw) <= 512, "SOURCE_NUMERIC_VALUE_UNVERIFIED")
    try:
        number = Decimal(raw)
    except (ValueError, InvalidOperation):
        raise Unverified("SOURCE_NUMERIC_VALUE_UNVERIFIED") from None
    need(number.is_finite(), "SOURCE_NUMERIC_VALUE_UNVERIFIED")
    parts = number.as_tuple()
    need(len(parts.digits) <= DECIMAL_BOUND and abs(parts.exponent) <= DECIMAL_BOUND
         and abs(number.adjusted()) <= DECIMAL_BOUND, "SOURCE_NUMERIC_VALUE_UNVERIFIED")
    return number


def compare_amount(raw, projected):
    amount = measured_decimal(raw)
    try:
        other = measured_decimal(projected)
    except Unverified:
        raise Mismatch("PROJECTED_NUMERIC_VALUE_MISMATCH") from None
    match(other == amount, "PROJECTED_NUMERIC_VALUE_MISMATCH")


def clock(value):
    try:
        point = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return point.astimezone(timezone.utc) if point.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def grade(value, now, budget):
    point = clock(value)
    if point is None or point > now:
        return "NO_VERIFICADO"
    return "FRESH" if round((now - point).total_seconds(), 1) <= budget else "STALE"


def mark_budget(raw):
    # The producer's per-position exit policy governs the displayed freshness.
    # Independently decode only the bounded raw JSON field, never arbitrary SQL.
    need(isinstance(raw, str) and len(raw.encode()) <= 32768, "POSITION_POLICY_UNVERIFIED")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise Unverified("POSITION_POLICY_UNVERIFIED") from None
    need(isinstance(value, dict), "POSITION_POLICY_UNVERIFIED")
    policy = value.get("exit_policy", {})
    need(isinstance(policy, dict), "POSITION_POLICY_UNVERIFIED")
    try:
        budget = float(policy.get("book_max_age_seconds", 120))
    except (TypeError, ValueError, OverflowError):
        budget = 120
    return budget if math.isfinite(budget) and budget > 0 else 120


def page_match(page, expected, total):
    if page.state != "AVAILABLE":
        raise Unverified("TRADER_PROJECTION_UNAVAILABLE")
    match(page.offset == 0 and type(page.total) is int and page.total == total
          and len(page.rows) == len(expected), "PROJECTED_PAGE_CARDINALITY_MISMATCH")


def verify_source_position_terms(raw):
    # Raw ledger invariants are independent of projection success and of a
    # different row's missing amount. Scan the bounded first page completely.
    missing = False
    for row in raw:
        for key in POSITION_AMOUNTS:
            try:
                amount = measured_decimal(row[key])
            except Unverified:
                missing = True
                continue
            if amount < 0 or (key != "entry_cost" and amount == 0):
                raise SourceContradiction("SOURCE_POSITION_TERMS_CONTRADICTION")
    need(not missing, "SOURCE_NUMERIC_VALUE_UNVERIFIED")


def audit_open_positions(projection):
    c, now = projection.store.connection, projection.now
    # An independent, named-column first-page SELECT. Do not reuse
    # Store.page/Projection.position_scope or infer data from rendered HTML.
    raw = rows(c, """SELECT paper_id,symbol,asset_class,market,currency,settlement,source,
        strategy_version,status,opened_at,closed_at,quantity,entry_price,entry_cost,
        CASE WHEN length(CAST(features_json AS BLOB))<=32768 THEN features_json END AS features_json
        FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN'
        ORDER BY opened_at,paper_id LIMIT 10""")
    verify_source_position_terms(raw)
    total = c.execute("""SELECT COUNT(*) FROM paper_positions
        WHERE source='PRODUCTION_PAPER' AND status='OPEN'""").fetchone()[0]
    page = projection.positions()
    page_match(page, raw, total)
    need(len({row["paper_id"] for row in raw}) == len(raw), "POSITION_IDENTITY_UNVERIFIED")
    freshness = dict.fromkeys(("FRESH", "STALE", "NO_VERIFICADO"), 0)
    for source, target in zip(raw, page.rows):
        need(all(isinstance(source[k], str) and source[k] for k in POSITION_KEYS if k != "closed_at")
             and source["currency"] in CASH_CURRENCIES
             and clock(source["opened_at"]) is not None and clock(source["opened_at"]) <= now
             and source["closed_at"] is None, "POSITION_IDENTITY_OR_CLOCK_UNVERIFIED")
        match(all(target.get(k) == source[k] for k in POSITION_KEYS)
              and target.get("family") == source["asset_class"]
              and target.get("strategy") == source["strategy_version"], "PROJECTED_POSITION_IDENTITY_MISMATCH")
        for key in POSITION_AMOUNTS:
            compare_amount(source[key], target.get(key))
        marks = rows(c, """SELECT mark_price,book_at,marked_at FROM paper_position_marks
            WHERE paper_id=? LIMIT 2""", (source["paper_id"],))
        need(len(marks) <= 1, "POSITION_MARK_AMBIGUOUS")
        mark = marks[0] if marks else {}
        match(target.get("mark_as_of") == mark.get("book_at")
              and target.get("mark_recorded_at") == mark.get("marked_at"), "PROJECTED_POSITION_MARK_CLOCK_MISMATCH")
        if mark.get("mark_price") is None:
            match(target.get("mark") is None, "PROJECTED_POSITION_MARK_MISMATCH")
        else:
            compare_amount(mark["mark_price"], target.get("mark"))
        budget = mark_budget(source["features_json"])
        # Independent receipt chronology, not the dashboard helper.
        book, receipt = (clock(mark.get(key)) for key in ("book_at", "marked_at"))
        opened = clock(source["opened_at"])
        if book is None or receipt is None or not (book <= receipt <= now and opened <= receipt):
            expected = "NO_VERIFICADO"
        else:
            grades = {grade(mark.get(key), now, budget) for key in ("book_at", "marked_at")}
            expected = "NO_VERIFICADO" if "NO_VERIFICADO" in grades else "STALE" if "STALE" in grades else "FRESH"
        actual = target.get("freshness")
        match((actual if actual is not None else "NO_VERIFICADO") == expected,
              "PROJECTED_POSITION_FRESHNESS_MISMATCH")
        freshness[expected] += 1
    return {"total_rows": total, "sampled_rows": len(raw), "freshness_counts": freshness,
            "execution_pnl_lot_state": "NO_VERIFICADO"}


def independent_balance_facts(c, raw):
    """Measure each available same-row receipt, never hide an already-known RED."""
    facts = []
    missing_reason = None
    red = False
    for source in raw:
        receipt = {}
        delta = None
        try:
            receipts = rows(c, """SELECT equity_id,futures_unrealized_pnl FROM paper_equity_reconciliation
                WHERE currency=? LIMIT 2""", (source["currency"],))
            need(len(receipts) <= 1, "BALANCE_RECONCILIATION_AMBIGUOUS")
            receipt = receipts[0] if receipts else {}
            if receipt.get("equity_id") == source["id"]:
                futures = measured_decimal(receipt.get("futures_unrealized_pnl"))
                # Independently sum the five components and futures before
                # checking unrelated amounts or invoking the projection.
                # The bounded magnitude/exponent span fits exactly in this
                # context even after carry from all six components.
                with localcontext() as arithmetic:
                    arithmetic.prec = 2 * DECIMAL_BOUND + 8
                    total = sum((measured_decimal(source[k]) for k in
                        ("cash", "exposure", "pending_proceeds", "caucion_principal", "caucion_accrued")), futures)
                    delta = measured_decimal(source["equity"]) - total
                red |= bool(delta)
            for key in BALANCE_AMOUNTS:
                measured_decimal(source[key])
        except Unverified as exc:
            missing_reason = missing_reason or str(exc)
        except (sqlite3.Error, OSError, ValueError, TypeError, ArithmeticError, KeyError):
            missing_reason = missing_reason or "TRADER_SOURCE_QUERY_UNAVAILABLE"
        facts.append((receipt, delta))
    if missing_reason:
        if red:
            raise SourceContradiction("TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE")
        raise Unverified(missing_reason)
    return facts, red


def _compare_currency_projection(projection, raw, facts):
    page = projection.balances()
    page_match(page, raw, len(raw))
    need(len({row["currency"] for row in raw}) == len(raw), "BALANCE_CURRENCY_AMBIGUOUS")
    reconciliation = dict.fromkeys(("matched_zero_delta", "matched_nonzero_delta", "receipt_missing_or_stale"), 0)
    freshness = dict.fromkeys(("FRESH", "STALE", "NO_VERIFICADO"), 0)
    for source, target, (receipt, delta) in zip(raw, page.rows, facts):
        match(all(target.get(key) == source[key] for key in ("id", "currency", "measured_at")),
              "PROJECTED_BALANCE_IDENTITY_MISMATCH")
        for key in BALANCE_AMOUNTS:
            compare_amount(source[key], target.get(key))
        expected_grade = grade(source["measured_at"], projection.now, 180)
        match(target.get("freshness") == expected_grade, "PROJECTED_BALANCE_FRESHNESS_MISMATCH")
        freshness[expected_grade] += 1
        if receipt.get("equity_id") != source["id"]:
            match(target.get("reconciliation_state") == "NO_VERIFICADO"
                  and target.get("futures_unrealized_pnl") is None,
                  "PROJECTED_BALANCE_RECEIPT_UNVERIFIED_PROMOTED")
            reconciliation["receipt_missing_or_stale"] += 1
            continue
        compare_amount(receipt["futures_unrealized_pnl"], target.get("futures_unrealized_pnl"))
        compare_amount(delta, target.get("reconciliation_delta"))
        match(target.get("reconciliation_state") == ("Con diferencia" if delta else "Conciliado"),
              "PROJECTED_BALANCE_RECONCILIATION_MISMATCH")
        reconciliation["matched_nonzero_delta" if delta else "matched_zero_delta"] += 1
    # Allowed currencies without a published row are not measured zero or
    # implicitly N/A; the observed subset still reconciles independently.
    coverage = {"allowed": len(CASH_CURRENCIES), "published": len(raw),
                "missing": len(CASH_CURRENCIES) - len(raw)}
    financial_state = ("BLOQUEADO" if reconciliation["matched_nonzero_delta"] else
                       "NO_VERIFICADO" if coverage["missing"] or reconciliation["receipt_missing_or_stale"]
                       or freshness["STALE"] or freshness["NO_VERIFICADO"] else "OBSERVED")
    return {"total_rows": len(raw), "sampled_rows": len(raw), "freshness_counts": freshness,
            "currency_coverage": coverage, "reconciliation_counts": reconciliation,
            "financial_reconciliation_state": financial_state}


def audit_currency_balances(projection):
    c = projection.store.connection
    # Four independent indexed latest-row reads; never combine currencies.
    raw = []
    for currency in sorted(CASH_CURRENCIES):
        raw.extend(rows(c, """SELECT id,currency,measured_at,cash,exposure,pending_proceeds,
            caucion_principal,caucion_accrued,unrealized_pnl,realized_pnl,equity
            FROM paper_equity_by_currency WHERE currency=? ORDER BY id DESC LIMIT 1""", (currency,)))
    facts, red = independent_balance_facts(c, raw)
    try:
        result = _compare_currency_projection(projection, raw, facts)
        if red and (projection.store.errors or not c.in_transaction):
            raise SourceContradiction("TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE")
        return result
    except (Unverified, Mismatch, sqlite3.Error, OSError, ValueError, TypeError, ArithmeticError, KeyError):
        if red:
            raise SourceContradiction("TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE") from None
        raise


def audit_global_capacity(projection):
    from rc6_trader_dashboard.capacity import current_position_capacity

    c = projection.store.connection
    published = current_position_capacity(projection)
    need("reason" not in published, "GLOBAL_CAPACITY_PRODUCER_UNVERIFIED")
    spot = c.execute("""SELECT COUNT(*) FROM paper_positions
        WHERE source='PRODUCTION_PAPER' AND status='OPEN'""").fetchone()[0]
    futures = c.execute("SELECT COUNT(*) FROM paper_future_positions WHERE status='ACTIVE'").fetchone()[0]
    funds = c.execute("""SELECT COUNT(*) FROM paper_family_lifecycle
        WHERE family='FCI' AND state<>'REDEEMED'""").fetchone()[0]
    # Independent arithmetic over the same pinned deployment configuration.
    soft = measured_decimal(os.environ.get("PAPER_DAILY_SOFT_STOP_PCT"))
    risk = measured_decimal(os.environ.get("PAPER_RISK_PER_TRADE"))
    hard = measured_decimal(os.environ.get("MAX_DAILY_LOSS_PCT"))
    need(0 < soft <= hard <= 100 and 0 < risk <= 1, "GLOBAL_CAPACITY_CONFIG_UNVERIFIED")
    raw_cap = os.environ.get("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "").strip().upper()
    if raw_cap in ("", "AUTO", "DERIVED"):
        cap = max(1, int((soft / 100 / risk).to_integral_value(rounding=ROUND_CEILING)))
        basis = "DERIVED"
    else:
        try:
            cap = int(raw_cap)
        except ValueError:
            raise Unverified("GLOBAL_CAPACITY_CONFIG_UNVERIFIED") from None
        need(cap > 0, "GLOBAL_CAPACITY_CONFIG_UNVERIFIED")
        basis = "OVERRIDE"
    total = spot + futures + funds
    expected = dict(spot=spot, futures=futures, funds=funds, total=total, cap=cap, remaining=max(0, cap-total))
    match(all(type(published.get(key)) is int and published[key] == value for key, value in expected.items())
          and published.get("basis") == basis, "PROJECTED_GLOBAL_CAPACITY_MISMATCH")
    # The counts are not admission authority; the detailed event chains and
    # financial capacities were not audited by the independent COUNTs.
    return {"counts_compared": len(expected), "occupancy": expected, "cap_basis": basis,
            "fci_parent_occupancy_compared": True, "financial_admission_state": "NO_VERIFICADO"}


def audit_native_fci_pages(projection, *, deadline=None):
    from scripts.rc6_trader_fci_source_audit import audit_fci_source
    proof = audit_fci_source(projection.store.connection, projection.now, deadline=deadline)
    if proof["state"] == "BLOQUEADO":
        raise SourceContradiction("NATIVE_FCI_SOURCE_CONTRADICTION")
    if proof["state"] == "NO_VERIFICADO" and not proof["snapshot_transaction"]:
        raise Unverified("TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
    # run_check preserves this explicit state (including partial counts).
    return {"state": proof["state"], "native_fci": proof}


def audit_fci_capital_budget(projection, *, deadline=None):
    from scripts.rc6_trader_fci_budget_audit import audit_fci_budget
    nested = audit_fci_budget(projection, deadline=deadline)
    if nested["state"] == "BLOQUEADO":
        if nested["ceiling_state"] in {"OVER_CEILING", "OVER_CEILING_LOWER_BOUND"}:
            reason = "FCI_CAPITAL_CEILING_EXCEEDED"
        elif any(nested[key] == "BLOQUEADO" for key in ("reserve_source_state", "policy_state", "baseline_state")):
            reason = "FCI_CAPITAL_SOURCE_CONTRADICTION"
        else:
            reason = "FCI_CAPITAL_PROJECTION_MISMATCH"
        return {"state": "BLOQUEADO", "reason": reason, "fci_budget": nested}
    need(nested.get("snapshot_transaction") is True and nested.get("query_only") is True,
         "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
    return {"state": nested["state"], "fci_budget": nested}


def audit_family_census(projection, *, deadline=None):
    from scripts.rc6_family_source_readiness import audit_family_readiness
    nested = audit_family_readiness(projection.store.connection, projection.now, deadline=deadline)
    if nested.get("snapshot_transaction") is not True:
        reason = nested.get("reason")
        raise Unverified(reason if reason in FAMILY_UNKNOWN_REASONS else "FAMILY_SOURCE_SNAPSHOT_UNVERIFIED")
    return {"state": nested["state"], "family_readiness": nested}


def run_check(projection, function):
    errors_before = len(projection.store.errors)
    try:
        need(projection.store.connection.in_transaction, "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
        detail = function(projection)
        # Independently measured FCI capital breach / source contradiction
        # survives a subsequent producer query error or loss of the cut.
        if detail.get("state") == "BLOQUEADO" and "fci_budget" in detail:
            return {"state": "BLOQUEADO", "reason": detail["reason"],
                    **({"fci_budget": detail["fci_budget"]} if projection.store.connection.in_transaction else {})}
        need(projection.store.connection.in_transaction, "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
        need(len(projection.store.errors) == errors_before, "TRADER_PROJECTION_QUERY_UNVERIFIED")
        return {"state": "OBSERVED", **detail}
    except SourceContradiction as exc:
        return {"state": "BLOQUEADO", "reason": str(exc)}
    except Mismatch as exc:
        # A query failure is absence of reliable evidence, not a mismatch.
        if len(projection.store.errors) != errors_before:
            return {"state": "NO_VERIFICADO", "reason": "TRADER_PROJECTION_QUERY_UNVERIFIED"}
        return {"state": "BLOQUEADO", "reason": str(exc)}
    except Unverified as exc:
        return {"state": "NO_VERIFICADO", "reason": str(exc)}
    except (sqlite3.Error, OSError, ValueError, TypeError, ArithmeticError, KeyError, OverflowError):
        return {"state": "NO_VERIFICADO", "reason": "TRADER_SOURCE_QUERY_UNAVAILABLE"}


def invalidate_snapshot(result):
    # No observed parity survives loss of the shared cut. Preserve already
    # measured independent contradictions, including financial RED.
    result["snapshot_transaction"] = False
    for key, proof in result["checks"].items():
        if proof.get("financial_reconciliation_state") == "BLOQUEADO":
            result["checks"][key] = {"state": "BLOQUEADO",
                "reason": "TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE"}
        elif proof["state"] == "BLOQUEADO" and "fci_budget" in proof:
            result["checks"][key] = {"state": "BLOQUEADO", "reason": proof["reason"]}
        elif (proof["state"] == "OBSERVED" or
              proof.get("reason") == "TRADER_SOURCE_SAFETY_UNVERIFIED" or
              any(field in proof for field in ("native_fci", "fci_budget", "family_readiness"))):
            result["checks"][key] = {"state": "NO_VERIFICADO",
                "reason": "TRADER_SOURCE_SNAPSHOT_UNVERIFIED"}
    if result["state"] == "OBSERVED":
        result.update(state="NO_VERIFICADO", reason="TRADER_SOURCE_SNAPSHOT_UNVERIFIED")


def audit_trader_sql(database, *, now=None):
    """One bounded RO transaction; publish findings, never the compared values."""
    from rc6_trader_dashboard.projection import Projection, Store

    cut = now or datetime.now(timezone.utc)
    result = {
        "schema": SCHEMA, "scope": SCOPE, "state": "NO_VERIFICADO",
        "universal_sql_state": "NO_VERIFICADO", "observed_at": cut.astimezone(timezone.utc).isoformat(),
        "source_sha": os.environ.get("POROTA_BUILD_SHA"), "source_tree": os.environ.get("POROTA_CANDIDATE_TREE_SHA"),
        "provider_requests": 0, "read_only": True, "query_only": False,
        "snapshot_transaction": False, "real_orders_sent": None,
        "checks": {key: {"state": "NO_VERIFICADO", "reason": "TRADER_SOURCE_SAFETY_UNVERIFIED"} for key in CHECK_NAMES},
        "gaps": list(GAP_NAMES),
    }
    deadline = time.monotonic() + QUERY_BUDGET_S
    with Store(database, now=cut) as store, ExitStack() as scope:
        c = store.connection
        if c is None:
            return result
        guard = None
        try:
            result["query_only"] = c.execute("PRAGMA query_only").fetchone()[0] == 1
            need(result["query_only"], "TRADER_SOURCE_QUERY_ONLY_UNVERIFIED")
            need(c.in_transaction and not store.errors, "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
            guard = scope.enter_context(store.guard_snapshot(deadline))
            # Inspect the authoritative id=1 even if the table cardinality has
            # drifted. A known real order or mode contradiction remains RED.
            owners = rows(c, "SELECT id,mode,real_orders_sent FROM observer_state WHERE id=1 LIMIT 2")
            need(guard.intact(), "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
            result["snapshot_transaction"] = True
            for row in owners:
                count = row["real_orders_sent"]
                if type(count) is int and count > 0:
                    result.update(state="BLOQUEADO", reason="TRADER_SOURCE_PAPER_SAFETY_CONTRADICTION",
                                  real_orders_sent=count)
                    return result
                if row["mode"] != "PRODUCTION_PAPER" or type(count) is not int or count != 0:
                    result.update(state="BLOQUEADO", reason="TRADER_SOURCE_PAPER_SAFETY_CONTRADICTION")
                    return result
            state = rows(c, "SELECT id,mode,real_orders_sent FROM observer_state LIMIT 2")
            need(guard.intact(), "TRADER_SOURCE_SNAPSHOT_UNVERIFIED")
            need(len(state) == len(owners) == 1 and type(state[0]["id"]) is int and state[0]["id"] == 1,
                 "TRADER_SOURCE_SAFETY_UNVERIFIED")
            result["real_orders_sent"] = 0
            projection = Projection(store)
            for key, function in zip(CHECK_NAMES, (audit_open_positions, audit_currency_balances, audit_global_capacity, lambda p: audit_native_fci_pages(p, deadline=deadline),
                                                   lambda p: audit_fci_capital_budget(p, deadline=deadline),
                                                   lambda p: audit_family_census(p, deadline=deadline))):
                if not guard.intact():
                    break
                if guard.expired():
                    result["checks"][key] = {"state": "NO_VERIFICADO", "reason": "TRADER_SOURCE_QUERY_BUDGET"}
                else:
                    result["checks"][key] = run_check(projection, function)
                    if (guard.expired() and result["checks"][key]["state"] == "OBSERVED"
                            and result["checks"][key].get("financial_reconciliation_state") != "BLOQUEADO"):
                        result["checks"][key] = {"state": "NO_VERIFICADO", "reason": "TRADER_SOURCE_QUERY_BUDGET"}
            if not guard.intact():
                invalidate_snapshot(result)
            statuses = {proof["state"] for proof in result["checks"].values()}
            if c.total_changes:
                result.update(state="BLOQUEADO", reason="TRADER_SOURCE_READ_ONLY_CONTRADICTION")
            elif result["checks"]["automatic_ars_fci_capital_budget"]["state"] == "BLOQUEADO":
                result.update(state="BLOQUEADO", reason=result["checks"]["automatic_ars_fci_capital_budget"]["reason"])
            elif "BLOQUEADO" in statuses:
                result.update(state="BLOQUEADO", reason="TRADER_SOURCE_PROJECTION_MISMATCH")
            elif result["checks"]["latest_currency_balances"].get("financial_reconciliation_state") == "BLOQUEADO":
                result.update(state="BLOQUEADO", reason="TRADER_SOURCE_EQUITY_RECONCILIATION_DIFFERENCE")
            elif statuses == {"OBSERVED"}:
                result["state"] = "OBSERVED"
        except Unverified as exc:
            result["reason"] = str(exc)
        except (sqlite3.Error, OSError):
            result["reason"] = "TRADER_SOURCE_SAFETY_UNVERIFIED"
        finally:
            if guard is not None and not guard.intact():
                invalidate_snapshot(result)
    return result


def _counts_match(counts, keys, total):
    return (isinstance(counts, dict) and set(counts) == set(keys)
            and all(type(value) is int and value >= 0 for value in counts.values())
            and sum(counts.values()) == total)


def _fci_check_valid(check):
    from scripts.rc6_trader_fci_source_audit import acceptable_fci_source
    proof = check.get("native_fci")
    return (set(check) == {"state", "native_fci"} and acceptable_fci_source(proof)
            and check["state"] == proof["state"] and proof["snapshot_transaction"] is True)


def _fci_budget_check_valid(check):
    from scripts.rc6_trader_fci_budget_audit import acceptable_fci_budget
    proof = check.get("fci_budget")
    return (set(check) == {"state", "fci_budget"} and acceptable_fci_budget(proof)
            and check["state"] == proof["state"] and proof["snapshot_transaction"] is True
            and proof["query_only"] is True)


def _family_check_valid(check):
    from scripts.rc6_family_source_readiness import acceptable_family_readiness
    proof = check.get("family_readiness")
    return (set(check) == {"state", "family_readiness"} and acceptable_family_readiness(proof)
            and check["state"] == proof["state"])


def _observed_check_valid(name, check):
    if name == "canonical_family_readiness":
        return _family_check_valid(check)
    if name == "automatic_ars_fci_capital_budget":
        return _fci_budget_check_valid(check)
    if name == "native_fci_first_pages":
        return _fci_check_valid(check)
    if name == "global_occupancy_cap":
        occupancy = check.get("occupancy")
        keys = ("spot", "futures", "funds", "total", "cap", "remaining")
        return (set(check) == {"state", "counts_compared", "occupancy", "cap_basis",
                               "fci_parent_occupancy_compared", "financial_admission_state"}
                and type(check.get("counts_compared")) is int and check["counts_compared"] == len(keys)
                and isinstance(occupancy, dict) and set(occupancy) == set(keys)
                and all(type(value) is int and value >= 0 for value in occupancy.values())
                and occupancy["cap"] > 0
                and occupancy["total"] == occupancy["spot"] + occupancy["futures"] + occupancy["funds"]
                and occupancy["remaining"] == max(0, occupancy["cap"] - occupancy["total"])
                and check.get("cap_basis") in ("DERIVED", "OVERRIDE")
                and check.get("fci_parent_occupancy_compared") is True
                and check.get("financial_admission_state") == "NO_VERIFICADO")
    total, sampled = check.get("total_rows"), check.get("sampled_rows")
    if (type(total) is not int or total < 0 or type(sampled) is not int or sampled != min(total, PAGE_LIMIT)
            or not _counts_match(check.get("freshness_counts"), ("FRESH", "STALE", "NO_VERIFICADO"), sampled)):
        return False
    common = {"state", "total_rows", "sampled_rows", "freshness_counts"}
    if name == "open_positions_first_page":
        return (set(check) == common | {"execution_pnl_lot_state"}
                and check.get("execution_pnl_lot_state") == "NO_VERIFICADO")
    counts, coverage = check.get("reconciliation_counts"), check.get("currency_coverage")
    if (set(check) != common | {"currency_coverage", "reconciliation_counts", "financial_reconciliation_state"}
            or total > len(CASH_CURRENCIES) or not isinstance(coverage, dict)
            or set(coverage) != {"allowed", "published", "missing"}
            or any(type(v) is not int for v in coverage.values())
            or coverage != {"allowed": len(CASH_CURRENCIES), "published": total,
                            "missing": len(CASH_CURRENCIES) - total}
            or not _counts_match(counts, ("matched_zero_delta", "matched_nonzero_delta",
               "receipt_missing_or_stale"), sampled) or counts["matched_nonzero_delta"]):
        return False
    financial_state = ("OBSERVED" if coverage["missing"] == 0 and counts["receipt_missing_or_stale"] == 0
                       and check["freshness_counts"]["FRESH"] == sampled else "NO_VERIFICADO")
    return check.get("financial_reconciliation_state") == financial_state


UNKNOWN_REASONS = frozenset({"SOURCE_NUMERIC_VALUE_UNVERIFIED", "POSITION_POLICY_UNVERIFIED",
    "TRADER_PROJECTION_UNAVAILABLE", "POSITION_IDENTITY_UNVERIFIED", "POSITION_IDENTITY_OR_CLOCK_UNVERIFIED",
    "POSITION_MARK_AMBIGUOUS", "BALANCE_CURRENCY_AMBIGUOUS", "BALANCE_RECONCILIATION_AMBIGUOUS",
    "GLOBAL_CAPACITY_PRODUCER_UNVERIFIED", "GLOBAL_CAPACITY_CONFIG_UNVERIFIED", "TRADER_PROJECTION_QUERY_UNVERIFIED",
    "TRADER_SOURCE_QUERY_UNAVAILABLE", "TRADER_SOURCE_SAFETY_UNVERIFIED", "TRADER_SOURCE_QUERY_BUDGET",
    "TRADER_SOURCE_SNAPSHOT_UNVERIFIED", "TRADER_SOURCE_QUERY_ONLY_UNVERIFIED"}) | FAMILY_UNKNOWN_REASONS
PROOF_KEYS = frozenset({"schema", "scope", "state", "universal_sql_state", "observed_at", "source_sha",
    "source_tree", "provider_requests", "read_only", "query_only", "snapshot_transaction",
    "real_orders_sent", "checks", "gaps"})


def _unknown_check_valid(check):
    return (set(check) == {"state", "reason"} and isinstance(check.get("reason"), str)
            and check["reason"] in UNKNOWN_REASONS)


def trader_source_audit_acceptable(proof, installed):
    """Accept limited observed/unverified evidence, never a mismatch or full-SQL claim."""
    if (not isinstance(proof, dict) or not isinstance(installed, dict)
            or set(proof) not in (PROOF_KEYS, PROOF_KEYS | {"reason"})
            or ("reason" in proof and (proof.get("state") != "NO_VERIFICADO"
                or not isinstance(proof["reason"], str) or proof["reason"] not in UNKNOWN_REASONS))
            or proof.get("schema") != SCHEMA or proof.get("scope") != SCOPE
            or proof.get("universal_sql_state") != "NO_VERIFICADO" or proof.get("gaps") != list(GAP_NAMES)
            or proof.get("read_only") is not True or type(proof.get("query_only")) is not bool
            or type(proof.get("snapshot_transaction")) is not bool
            or (proof["snapshot_transaction"] and proof["query_only"] is not True)
            or type(proof.get("provider_requests")) is not int or proof["provider_requests"] != 0
            or any(not isinstance(proof.get(key), str) or not re.fullmatch(r"[0-9a-f]{40}", proof[key])
                   or proof[key] != installed.get(key) for key in ("source_sha", "source_tree"))
            or clock(proof.get("observed_at")) is None
            or clock(proof["observed_at"]) > datetime.now(timezone.utc)
            or proof.get("state") not in ("OBSERVED", "NO_VERIFICADO")):
        return False
    checks = proof.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(CHECK_NAMES):
        return False
    if any(not isinstance(check, dict) or check.get("state") not in ("OBSERVED", "NO_VERIFICADO")
           or (check["state"] == "OBSERVED" and not _observed_check_valid(name, check))
           or (check["state"] == "NO_VERIFICADO" and not
               (_unknown_check_valid(check) or (name == "native_fci_first_pages" and _fci_check_valid(check))
                or (name == "canonical_family_readiness" and _family_check_valid(check))
                or (name == "automatic_ars_fci_capital_budget" and _fci_budget_check_valid(check))))
           for name, check in checks.items()):
        return False
    any_observed = any(check["state"] == "OBSERVED" for check in checks.values())
    all_observed = all(check["state"] == "OBSERVED" for check in checks.values())
    zero = type(proof.get("real_orders_sent")) is int and proof["real_orders_sent"] == 0
    if ("native_fci" in checks["native_fci_first_pages"] or
            "family_readiness" in checks["canonical_family_readiness"] or
            "fci_budget" in checks["automatic_ars_fci_capital_budget"]) and not (
            zero and proof["query_only"] is True and proof["snapshot_transaction"] is True):
        return False
    return ((proof["state"] == "OBSERVED") == all_observed
            and (zero or proof.get("real_orders_sent") is None)
            and (not any_observed or (zero and proof["query_only"] is True
                                     and proof["snapshot_transaction"] is True)))

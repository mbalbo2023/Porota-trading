"""Causal, non-binding PAPER observations for equities and CEDEARs.

A bid is a mark, never a fill. Historical returns come only from the closed
ledger. Every comparison uses the same monetary identity and the local clock.
"""
from datetime import timedelta
from decimal import Decimal
import json
import os
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, decimal_value, utc_microseconds
from rc6_performance.costs import paper_quote_cost_contract, price_sensitivity_fees, smaller_leg_rebate

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
TEMPORAL = ("MAX_HOLD_PAPER", "EOD_PAPER", "SCALPING_MAX_HOLD_PAPER")
OBSERVE = {"mode": "SHADOW", "decision_effect": "OBSERVE_ONLY"}


def clocks(opened_at, minutes, eod_at):
    opened = aware_datetime(opened_at)
    hold = opened + timedelta(minutes=minutes)
    eod = aware_datetime(eod_at) if eod_at else None
    first = min(hold, eod) if eod else hold
    return {"hold_at": hold.isoformat(), "eod_at": eod.isoformat() if eod else None,
            "first_deadline": first.isoformat(),
            "first_clock": "EOD_PAPER" if first == eod else "MAX_HOLD_PAPER",
            "simultaneous": hold == eod, "seconds_to_deadline": (first - opened).total_seconds()}


def _session_sensitivity(samples):
    """Equal-weight entry days. Re-entries do not create independent sessions.

    A sign has to survive dropping any one day. This is a sensitivity check,
    not a confidence bound, expected return estimate or approval to trade.
    """
    means = [total / n for total, n in samples.values()]
    days, total = len(means), sum(means, Decimal(0))
    result = {**OBSERVE, "scope": "SAME_CARRY_RULE_AND_PLANNED_WINDOW_NO_LONGER_THAN_CURRENT",
              "sessions": days, "operations": sum(n for _, n in samples.values()),
              "session_mean_net_return": str(total / days) if days else None,
              "evidence": "DESCRIPTIVE_ONLY_OOS_EDGE_UNVERIFIED", "shadow_filter": "NO_VERIFICADO"}
    if days >= 2:
        low, high = (total - max(means)) / (days - 1), (total - min(means)) / (days - 1)
        result.update(leave_one_session_out_min=str(low), leave_one_session_out_max=str(high))
        if high <= 0:
            result["shadow_filter"] = "ABSTAIN"
        elif low > 0:
            result["shadow_filter"] = "KEEP_BASELINE"
    return result


def _prior_results(store, q, at, version, horizon, minutes, *, full_rate=None):
    """Condition on the planned, never the realized, exit window.

    Same-session closures only identify re-entry. They are excluded from the
    empirical baseline, including after a restart. Returns already include fees.
    """
    current = aware_datetime(at).astimezone(TZ)
    count = rejected = temporal = 0
    by_cause, latest, horizons = {}, None, []
    sessions, stressed, incomplete = {}, {}, 0
    reassess = os.getenv("PAPER_SPOT_CARRY_POLICY") == "RISK_CHECKED_NEXT_SESSION"
    with store.connect() as db:
        rows = db.execute("""SELECT paper_id,opened_at,closed_at,close_reason,entry_price,
            quantity,net_pnl,gross_pnl,entry_cost,exit_cost,features_json FROM paper_positions
            WHERE status='CLOSED' AND source='PRODUCTION_PAPER' AND strategy_version=?
              AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
              AND COALESCE(currency_source,'') NOT LIKE 'LEGACY_ASSUMED%'
              AND julianday(closed_at)<=julianday(?)""",
            (version, q.symbol, q.asset_class, q.market, q.currency, q.settlement, at))
        for row in rows:
            try:
                closed = aware_datetime(row["closed_at"]).astimezone(TZ)
                if closed >= current or closed < aware_datetime(row["opened_at"]):
                    continue
                features = json.loads(row["features_json"])
                if features.get("execution_style") == "SCALPING_PAPER":
                    continue
                reason = row["close_reason"]
                if closed.date() == current.date():
                    if not latest or closed > aware_datetime(latest["closed_at"]):
                        latest = {"paper_id": row["paper_id"], "closed_at": row["closed_at"],
                                  "cause": reason, "elapsed_s": (current - closed).total_seconds(),
                                  "after_stop": reason == "STOP_PAPER"}
                    continue
                policy = features["exit_policy"]
                if int(policy["max_hold_minutes"]) != minutes:
                    continue
                eod = policy.get("eod_at")
                if policy.get("end_of_day") and not eod and policy.get("eod_disposition") != "CARRY_ELIGIBLE":
                    raise ValueError("UNVERIFIED_DEADLINE")
                opened = aware_datetime(row["opened_at"]).astimezone(TZ)
                planned = clocks(opened, minutes, eod)
                if (planned["first_clock"] != horizon["first_clock"]
                        or bool(eod) != bool(horizon["eod_at"])):
                    continue
                if not reason or planned["seconds_to_deadline"] <= 0:
                    raise ValueError("UNVERIFIED_OUTCOME")
                nominal = (decimal_value(row["entry_price"], "price", positive=True)
                           * decimal_value(row["quantity"], "qty", positive=True)
                           * decimal_value(features.get("contract_cash_multiplier", 1), "factor", positive=True))
                net_return = decimal_value(row["net_pnl"], "net") / nominal
            except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError):
                rejected += 1
                continue
            # Select by the window known at entry, never by how quickly
            # a winner/loser actually closed. Keep delayed fills and stops.
            if (planned["seconds_to_deadline"] <= horizon["seconds_to_deadline"]
                    and (policy.get("eod_disposition") == "REASSESS_AT_EOD") == reassess):
                day = opened.date()
                total, n = sessions.get(day, (Decimal(0), 0))
                sessions[day] = total + net_return, n + 1
                # Preserve all fills and realised spread/slippage. Charge at
                # least the current proportional round trip, without adding
                # the booked fees twice. A missing leg voids the comparison.
                try:
                    gross = decimal_value(row["gross_pnl"], "gross")
                    fees = sum(decimal_value(row[k], k, nonnegative=True) for k in ("entry_cost", "exit_cost"))
                    if (full_rate is None or nominal + gross <= 0
                            or gross - fees != decimal_value(row["net_pnl"], "net")):
                        raise ValueError("HORIZON_COST_UNRECONCILED")
                    cost = max(fees, full_rate * (2 * nominal + gross))
                    value, size = stressed.get(day, (Decimal(0), 0))
                    stressed[day] = value + (gross - cost) / nominal, size + 1
                except (TypeError, ValueError, ArithmeticError):
                    incomplete += 1
            horizons.append(planned["seconds_to_deadline"])
            count += 1
            temporal += reason in TEMPORAL
            n, total = by_cause.get(reason, (0, Decimal(0)))
            by_cause[reason] = n + 1, total + net_return
    mean = sum((v[1] for v in by_cause.values()), Decimal(0)) / count if count else None
    stress = _session_sensitivity(stressed)
    stress.update(model="NO_REBATE_COST_FLOOR_V1", missing_cost_rows=incomplete,
                  full_rate=str(full_rate) if full_rate is not None else None)
    if incomplete or rejected:
        stress.update(shadow_filter="NO_VERIFICADO", evidence="INCOMPLETE_MATCHED_HISTORY")
    return {"stressed_window": stress, "same_session_prior_exit": latest, "matched_window": _session_sensitivity(sessions),
            "prior_sessions": {
        "scope": "SAME_IDENTITY_STRATEGY_HOLD_POLICY_AND_FIRST_CLOCK",
        "count": count, "unverified_rows": rejected, "temporal_count": temporal,
        "planned_seconds_range": [min(horizons), max(horizons)] if horizons else None,
        "net_mean_return": str(mean) if mean is not None else None,
        "by_exit": {k: {"count": n, "net_contribution": str(total / count)}
                    for k, (n, total) in by_cause.items()},
        "evidence": "DESCRIPTIVE_ONLY_OOS_EDGE_UNVERIFIED",
        "shadow_filter": ("NO_VERIFICADO" if mean is None else
                          "ABSTAIN" if mean <= 0 else "KEEP_BASELINE")}}


def entry_horizon(broker, q, at, signal, version):
    minutes = int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360"))
    plan = clocks(at, minutes, signal.get("eod_at"))
    result = {**OBSERVE, "schema": "rc6.spot-horizon.v1", "available_at": at,
              "clocks": plan, "max_hold_minutes": minutes,
              "signal_span_s": signal["temporal_contract"].get("observed_span_seconds")}
    costs = paper_quote_cost_contract(q, at)
    eligible = (broker.intraday_fee_rebate and q.market == "BYMA" and
                aware_datetime(plan["first_deadline"]).astimezone(TZ).date()
                == aware_datetime(at).astimezone(TZ).date())
    if costs.market_data_identity is not None:
        if error := costs.binding_error(at):
            return {**result, "state": "NO_VERIFICADO", "reason": error}
        eligible = eligible and costs.rebate_policy == "COMMISSION_ON_SMALLER_INTRADAY_LEG"
        full = costs.linear_leg_rate(decision_at=at)
        low = costs.linear_leg_rate(decision_at=at, rebated=True) if eligible else full
    else:
        full = broker._leg_rate(q.asset_class, currency=q.currency)
        low = broker._leg_rate(q.asset_class, currency=q.currency, rebated=eligible)
    result.update(_prior_results(broker.store, q, at, version, plan, minutes, full_rate=full))
    if plan["seconds_to_deadline"] <= 0 or q.bid <= 0 or q.ask < q.bid or q.ask_size <= 0 or q.bid_size <= 0:
        return {**result, "state": "NO_VERIFICADO", "reason": "NO_WINDOW_OR_INVALID_BOOK"}
    entry = broker._spot_fill_price(q.ask, side="BUY", contract=q.contract, at=at)
    exit_mark = broker._spot_fill_price(q.bid, side="SELL", contract=q.contract, at=at)
    fees = price_sensitivity_fees(entry, exit_mark, full, low)
    # For a winning round trip, the rebate applies to the smaller BUY leg.
    # Spread and both sides' slippage are already in the two fill prices.
    breakeven_bid = entry * (1 + low) / ((1 - full) * (1 - broker.slippage))
    full_breakeven = entry * (1 + full) / ((1 - full) * (1 - broker.slippage))
    target = entry * (1 + broker.target_gain_pct)
    target_fill = broker._spot_fill_price(target, side="SELL", contract=q.contract, at=at)
    full_target_net = target_fill - entry - price_sensitivity_fees(entry, target_fill, full, full)
    # A target is a threshold on the bid. It is not a forecast or a return
    # measured from the present bid; include spread, slip and both fees.
    result["no_rebate_sensitivity"] = {
        "model": "PROPORTIONAL_BEFORE_TICK_AND_FEE_ROUNDING",
        "breakeven_bid": str(full_breakeven),
        "bid_move_to_breakeven": str(full_breakeven / q.bid - 1),
        "bid_move_to_target": str(target / q.bid - 1),
        "net_return_at_target": str(full_target_net / entry),
        "net_return_flat_bid": str((exit_mark - entry - price_sensitivity_fees(
            entry, exit_mark, full, full)) / entry),
        "seconds_to_first_deadline": plan["seconds_to_deadline"],
        "edge": "NO_VERIFICADO"}
    result.update(state="PRICE_SENSITIVITY_ONLY", entry=str(entry), exit_mark=str(exit_mark),
                  full_rate=str(full), matched_rate=str(low), fees_per_price_unit=str(fees),
                  flat_bid_at_deadline_net_return=str((exit_mark - entry - fees) / entry),
                  breakeven_bid_before_tick_and_fee_rounding=str(breakeven_bid),
                  bid_move_to_breakeven=str(breakeven_bid / q.bid - 1),
                  target_bid=str(target))
    return result


def _net_bid_mark(db, broker, p, q, at, *, intraday=True):
    """Value one full, still unsold lot with the ledger's actual cost policy."""
    import au_fee_schedule
    from cc_spot_liquidity import available

    qty = decimal_value(p["quantity"], "quantity", positive=True)
    if Decimal(p.get("original_quantity", qty)) != qty or db.execute(
            "SELECT 1 FROM paper_spot_sales WHERE paper_id=? LIMIT 1", (p["paper_id"],)).fetchone():
        raise ValueError("PARTIAL_SALE")
    depth = available(db, q, "SELL_SIMULATED", broker.participation)
    if depth < qty:
        raise ValueError("INSUFFICIENT_FULL_LOT_DEPTH")
    factor = broker._position_multiplier(p)
    step = decimal_value(json.loads(p["features_json"]).get("contract_quantity_step", 1),
                         "quantity_step", positive=True)
    if qty % step or (q.contract and (q.contract.quantity_step != step or
            q.contract.cash_multiplier != factor or q.contract.key != (
                q.symbol, q.asset_class, q.market, q.currency, q.settlement))):
        raise ValueError("INCOMPATIBLE_CONTRACT")
    grid = q.contract if q.contract and q.contract.price_tick is not None else broker._position_spot_grid(p)
    sell = broker._spot_fill_price(q.bid, side="SELL", contract=grid, at=at)
    entry = decimal_value(p["entry_price"], "entry", positive=True)
    buy_notional, sell_notional = entry * qty * factor, sell * qty * factor
    opened = aware_datetime(p["opened_at"])
    same_day = intraday and opened.astimezone(TZ).date() == aware_datetime(at).astimezone(TZ).date()
    terms = broker._position_versioned_cost_terms(p, connection=db)
    if terms:
        policy, eligible = terms
        fee, _ = policy.sale_cost(buy_notional=buy_notional, sell_notional=sell_notional,
                                  buy_quantity=qty, sell_quantity=qty, bought_at=opened,
                                  decision_at=at, intraday_eligible=eligible and same_day)
    else:
        fee = broker._cost(sell * factor, qty, p["asset_class"], currency=p["currency"])
        if (broker.intraday_fee_rebate and same_day and p["market"] == "BYMA"
                and p["asset_class"] in au_fee_schedule.FAMILIAS_CON_BONIFICACION_INTRADIARIA):
            full = broker._leg_rate(p["asset_class"], currency=p["currency"])
            low = broker._leg_rate(p["asset_class"], currency=p["currency"], rebated=True)
            fee = max(Decimal(0), fee - smaller_leg_rebate(buy_notional, sell_notional, full, low, rounded=True))
    net = sell_notional - buy_notional - decimal_value(p["entry_cost"], "entry_fee", nonnegative=True) - fee
    return {"available_depth": str(depth), "quantity": str(qty), "sell_mark": str(sell),
            "exit_cost": str(fee), "net_mark": str(net), "bid_return": str((q.bid - entry) / entry)}


def _observe(db, broker, p, q, at, assessment, path, cause, prior_intent):
    if not q or not assessment.get("book_at"):
        return False
    book = utc_microseconds(q.book_at)
    if not utc_microseconds(p["opened_at"]) <= book <= utc_microseconds(q.observed_at) <= utc_microseconds(at):
        return False
    if path.get("last_seen") and book <= utc_microseconds(path["last_seen"]):
        return False
    path["last_seen"] = q.book_at
    point = {k: assessment[k] for k in ("book_at", "received_at", "market_source", "bid", "bid_size")}
    point.update(evaluated_at=at, price_state=assessment["price_state"])
    crossed = point["price_state"] in ("STOP_PAPER", "TAKE_PROFIT_PAPER")
    if crossed:
        path.setdefault("first_observed_cross", {**point, "threshold_price": assessment["threshold_price"]})
    # Price the alternative on the first distinct book AFTER the signal
    # was known. Freeze failure too: never skip a thin book for a better one.
    protection = path.get("protect_on_first_net_decline")
    pending = None
    if (not prior_intent and protection and "after_protection" not in path
            and book > utc_microseconds(protection["evaluated_at"])):
        pending = {"book_at": q.book_at, "signal_at": protection["evaluated_at"],
                   "status": "NO_VERIFICADO"}
        path["after_protection"] = pending
    if not point["market_source"]:
        path["last_status"] = "BID_SOURCE_UNVERIFIED"
        return True
    try:
        point.update(_net_bid_mark(db, broker, p, q, at))
    except (ValueError, KeyError, ArithmeticError, TypeError) as exc:
        path["last_status"] = ("INSUFFICIENT_FULL_LOT_DEPTH" if str(exc) == "INSUFFICIENT_FULL_LOT_DEPTH"
                               else "FULL_LOT_MARK_UNVERIFIED")
        return True
    if pending is not None:
        pending.update(status="FULL_LOT_MARK", point=point)
    if crossed:
        path.setdefault("first_full_lot_cross", point)
    last = path.get("last_mark")
    if last:
        gap = (book - utc_microseconds(last["book_at"])) / 1_000_000
        path["max_gap_s"] = max(gap, path.get("max_gap_s", 0))
    path.update(last_mark=point, last_status="FULL_LOT_MARK", marks=path.get("marks", 0) + 1)
    if "mfe" not in path or q.bid > Decimal(path["mfe"]["bid"]):
        path["mfe"] = point
    if "mae" not in path or q.bid < Decimal(path["mae"]["bid"]):
        path["mae"] = point
    # Retain net attainability at or before the first binding decision,
    # even when the first profitable book triggers the baseline exit.
    if not prior_intent:
        if "best_net_before_intent" not in path or (
                Decimal(point["net_mark"]) > Decimal(path["best_net_before_intent"]["net_mark"])):
            path["best_net_before_intent"] = point
        if Decimal(point["net_mark"]) > 0:
            path.setdefault("first_net_above_cost", point)
    # Counterfactual: exit at the first adverse turn still positive after fees.
    # Only evaluate while baseline is still open, never after a binding intent.
    if not cause:
        if Decimal(point["net_mark"]) > 0:
            path.setdefault("first_positive", point)
            if last and Decimal(point["net_mark"]) < Decimal(last["net_mark"]):
                path.setdefault("protect_on_first_net_decline", point)
        elif "first_positive" in path:
            path.setdefault("first_nonpositive_after_gain", point)
    return True


def record_path(db, supervisor, p, q, at, assessment, previous, cause, attempted, verdict):
    """Persist bounded extrema in LATEST, preserving immutable ORIGINAL."""
    row = db.execute("SELECT evidence_json FROM paper_exit_assessments WHERE paper_id=? AND phase='LATEST'",
                     (p["paper_id"],)).fetchone()
    path = json.loads(row[0]).get("shadow_path") if row else None
    if not path:
        path = {**OBSERVE, "schema": "rc6.spot-bid-path.v1", "marks": 0,
                "scope": "OBSERVED_BIDS_FULL_LOT_BEFORE_PARTIAL_SALES"}
    observed = _observe(db, supervisor.broker, p, q, at, assessment, path, cause,
                        previous and previous["cause"])
    # A MaxHold revalidation can see the same book twice. Updating its
    # receipt must preserve the already observed path without double counting.
    if not observed and not cause and not assessment.get("max_hold_review"):
        return False
    assessment["shadow_path"] = path
    if observed and path.get("last_status") == "FULL_LOT_MARK":
        db.execute("""UPDATE paper_positions SET max_favorable=?,max_adverse=?
                      WHERE paper_id=? AND status='OPEN'""",
                   (path["mfe"]["bid_return"], path["mae"]["bid_return"], p["paper_id"]))
    if cause:
        policy = supervisor.session_policy
        eod = None
        if getattr(policy, "close_at_eod", False) and policy.supports(p):
            _, end = policy.bounds(p["opened_at"], p)
            eod = (end - timedelta(minutes=policy.exit_minutes)).isoformat()
        plan = clocks(p["opened_at"], assessment["effective_hold_minutes"],
                      assessment.get("effective_eod_at", eod))
        continuation = db.execute("SELECT deadline_at FROM paper_spot_carry WHERE paper_id=? AND decision='CARRY'",
                                  (p["paper_id"],)).fetchone()
        if continuation:
            plan.update(original_deadline=plan["first_deadline"], original_clock=plan["first_clock"],
                        first_deadline=continuation["deadline_at"], first_clock="OVERNIGHT_CARRY_EXIT",
                        seconds_to_deadline=(aware_datetime(continuation["deadline_at"])
                                             - aware_datetime(p["opened_at"])).total_seconds())
        elif "max_hold_review" in json.loads(p["features_json"]).get("exit_policy", {}):
            first = db.execute("""SELECT detail FROM paper_events
                WHERE event_type='PAPER_MAX_HOLD_REVIEW' AND paper_id=?""", (p["paper_id"],)).fetchone()
            if first:
                deadline = json.loads(first[0])["deadline_at"]
                plan.update(original_deadline=plan["first_deadline"], original_clock=plan["first_clock"],
                            first_deadline=deadline, first_clock="INTRADAY_REVIEW_LIMIT",
                            seconds_to_deadline=(aware_datetime(deadline) - aware_datetime(p["opened_at"])).total_seconds())
        intent = previous["due_at"] if previous and previous["cause"] else at
        lag = (aware_datetime(intent) - aware_datetime(plan["first_deadline"])).total_seconds()
        heartbeat = db.execute("SELECT heartbeat_at,state FROM paper_supervisor_state WHERE id=1").fetchone()
        attempts = previous["attempts"] if previous else 0
        trace = {**plan, "intent_at": intent, "binding_cause": cause, "state": verdict.state,
                 "intent_minus_deadline_s": lag, "attempts_before": attempts,
                 "attempt_failed": attempted, "heartbeat": dict(heartbeat) if heartbeat else None,
                 "entry_sha": (json.loads(p["features_json"]).get("performance_lineage") or {}).get("git_sha")}
        assessment["exit_clock"] = trace
        if (attempted or verdict.state == "EXIT_DUE" or not previous or previous["state"] != verdict.state
                or previous["blocked_reason"] != verdict.reason):
            db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                       (at, "PRODUCTION_PAPER", "PAPER_SPOT_EXIT_CLOCK", p["paper_id"],
                        json.dumps({**trace, "detail": verdict.reason}, separators=(",", ":"))))
    return True


def settlement_comparison(db, p, reason, at, total_net):
    """Join the factual close to already-frozen alternatives, without replays."""
    latest = db.execute("""SELECT evidence_json FROM paper_exit_assessments
        WHERE paper_id=? AND phase='LATEST'""", (p["paper_id"],)).fetchone()
    if not latest:
        return
    path = json.loads(latest[0]).get("shadow_path") or {}
    features = json.loads(p["features_json"])
    baseline = (features.get("entry_horizon_shadow") or {}).get("prior_sessions") or {}
    intent = db.execute("SELECT due_at,attempts FROM paper_exit_intents WHERE paper_id=?",
                        (p["paper_id"],)).fetchone()
    result = {**OBSERVE, "actual_net":str(total_net), "currency":p["currency"], "exit":reason,
              "attempts":intent["attempts"], "fill_at":at, "intent_at":intent["due_at"],
              "marks":path.get("marks",0), "entry_filter":baseline.get("shadow_filter")}
    if result["entry_filter"] == "ABSTAIN":
        result["abstention_minus_actual"] = str(-total_net)
    matched = (features.get("entry_horizon_shadow") or {}).get("matched_window") or {}
    if matched:
        result["matched_window_filter"] = matched["shadow_filter"]
        result["matched_window_sessions"] = matched["sessions"]
        if matched["shadow_filter"] == "ABSTAIN":
            result["matched_abstention_minus_actual"] = str(-total_net)
    stress = (features.get("entry_horizon_shadow") or {}).get("stressed_window") or {}
    if stress.get("model") == "NO_REBATE_COST_FLOOR_V1":
        result["stressed_window_filter"] = stress.get("shadow_filter")
        result["stressed_window_sessions"] = stress.get("sessions")
        if result["stressed_window_filter"] in {"ABSTAIN", "KEEP_BASELINE"}:
            result["stressed_delta"] = str(-total_net if result["stressed_window_filter"] == "ABSTAIN" else Decimal(0))
    best = path.get("best_net_before_intent")
    if best:
        result.update(best_observed_net_mark=best["net_mark"],
                      best_observed_net_at=best["book_at"],
                      full_lot_net_positive_observed="first_net_above_cost" in path)
        if "first_net_above_cost" in path:
            result["first_net_above_cost_at"] = path["first_net_above_cost"]["book_at"]
    protected = path.get("protect_on_first_net_decline")
    if protected:
        result["protective_mark_minus_actual"] = str(Decimal(protected["net_mark"]) - total_net)
        result["protective_mark_at"] = protected["book_at"]
        later = path.get("after_protection") or {}
        result["next_book_status"] = later.get("status", "NO_VERIFICADO")
        if later.get("status") == "FULL_LOT_MARK":
            result["next_book_at"] = later["point"]["book_at"]
            result["next_book_minus_actual"] = str(Decimal(later["point"]["net_mark"]) - total_net)
    carry = db.execute("SELECT receipt_json FROM paper_spot_carry WHERE paper_id=? AND decision='CARRY'",
                       (p["paper_id"],)).fetchone()
    if carry:
        result["actual_minus_eod_mark"] = str(total_net - Decimal(json.loads(carry[0])["immediate_exit_net"]))
    if "max_hold_review" in features.get("exit_policy", {}):
        review = db.execute("""SELECT detail FROM paper_events
            WHERE event_type='PAPER_MAX_HOLD_REVIEW' AND paper_id=?""", (p["paper_id"],)).fetchone()
        if review:
            result["actual_minus_max_hold_mark"] = str(total_net - Decimal(json.loads(review[0])["immediate_exit_net"]))
    db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
               (at,"PRODUCTION_PAPER","PAPER_SPOT_SHADOW_COMPARISON",p["paper_id"],
                json.dumps(result, separators=(",", ":"))))

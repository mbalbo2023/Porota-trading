"""Conditional PAPER MaxHold review and separate single-session BYMA carry.

No BUY, fill, cash credit, stop change or automatic renewal. Absence of proof
keeps the EOD intent. The receipt is committed before supervision can defer it.
"""
from datetime import timedelta
from decimal import Decimal
import json
import os

import ak_byma_calendar as calendar
from bs_instrument_contracts import aware_datetime, decimal_value, utc_microseconds
from zoneinfo import ZoneInfo
from rc6_performance.costs import smaller_leg_rebate

TZ = ZoneInfo("America/Argentina/Buenos_Aires")

KEY = ("paper_id", "symbol", "asset_class", "market", "currency", "settlement", "opened_at", "entry_price")
POLICY = "RISK_CHECKED_NEXT_SESSION"
GAP_INPUT_SCHEMA = "rc6.carry-gap-inputs.v1"
MAX_GAP_INPUTS = 512
MAX_GAP_DECIMAL_DIGITS = 128
MAX_GAP_DECIMAL_EXPONENT = 128


def _freeze_gap_inputs(scenarios):
    """Bounded copy of the net values already needed by the PAPER rule.

    Never drop a PAPER scenario or evaluate an alternative decision here.
    If the evidence budget is exceeded, keep the actual decision unchanged.
    """
    inputs = dict(schema=GAP_INPUT_SCHEMA, observed_sessions=len(scenarios))
    if len(scenarios) > MAX_GAP_INPUTS or any(
            not net.is_finite() or len(net.as_tuple().digits) > MAX_GAP_DECIMAL_DIGITS
            or abs(net.as_tuple().exponent) > MAX_GAP_DECIMAL_EXPONENT for net in scenarios):
        return dict(inputs, reason="CARRY_GAP_INPUT_BUDGET_EXCEEDED")
    return dict(inputs, scenario_nets=[str(net) for net in scenarios])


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


def _next_day(day):
    day += timedelta(days=1)
    while day.year in calendar.ANIOS_AUDITADOS:
        if calendar.es_dia_habil_operativo(day):
            return day
        day += timedelta(days=1)
    raise ValueError("NEXT_SESSION_UNVERIFIED")


def _persist(db, p, receipt):
    receipt.update(schema="rc6.paper-spot-carry.v1", policy=POLICY, quantity=str(p["quantity"]),
                   identity={k: p[k] for k in KEY})
    payload = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    db.execute("INSERT INTO paper_spot_carry VALUES(?,?,?,?,?,?,?)",
               (p["paper_id"], receipt["evaluated_at"], receipt["decision"], receipt.get("resume_at"),
                receipt.get("deadline_at"), receipt.get("reference_net"), payload))
    db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
               (receipt["evaluated_at"], "PRODUCTION_PAPER", "PAPER_SPOT_CARRY", p["paper_id"], payload))


def _origin_event_verified(db, paper_id, evaluated_at, payload):
    # Only the PAPER writer's exact event can attest this frozen net mark.
    # SQLite julianday rounds sub-millisecond clocks, so compare aware UTC
    # microseconds instead. An unrelated malformed candidate is not proof.
    instant = utc_microseconds(evaluated_at)
    for (event_at,) in db.execute("""SELECT event_at FROM paper_events
            WHERE source='PRODUCTION_PAPER' AND event_type='PAPER_SPOT_CARRY'
              AND paper_id=? AND detail=?""", (paper_id, payload)):
        try:
            if utc_microseconds(event_at) == instant:
                return True
        except (ValueError, TypeError, ArithmeticError):
            continue
    return False


def _validated(db, p, row):
    data = json.loads(row["receipt_json"])
    if (data.get("schema") != "rc6.paper-spot-carry.v1" or data.get("policy") != POLICY
            or data["identity"] != {k: p[k] for k in KEY}
            or p["asset_class"] not in {"ACCIONES", "CEDEARS"} or p["market"] != "BYMA"
            or any(row[k] != data.get(k) for k in ("decision", "evaluated_at", "resume_at",
                                                    "deadline_at", "reference_net"))
            or row["decision"] != "CARRY" or data["reason"] != "QUALIFIED"):
        raise ValueError("CARRY_BINDING_INVALID")
    evaluated, resume, deadline = (aware_datetime(row[k]).astimezone(TZ)
                                   for k in ("evaluated_at", "resume_at", "deadline_at"))
    opened = aware_datetime(p["opened_at"]).astimezone(TZ)
    if not (opened <= evaluated < resume < deadline and opened.date() == evaluated.date()
            and _next_day(evaluated.date()) == resume.date() == deadline.date()):
        raise ValueError("CARRY_CLOCK_INVALID")
    root = db.execute("SELECT quantity,source,features_json FROM paper_positions WHERE paper_id=?",
                      (p["paper_id"],)).fetchone()
    if (not root or root["source"] != "PRODUCTION_PAPER" or root["quantity"] != data["quantity"]
            or json.loads(root["features_json"]).get("execution_style") == "SCALPING_PAPER"
            or not _origin_event_verified(db, p["paper_id"], row["evaluated_at"],
                                          row["receipt_json"])):
        raise ValueError("CARRY_ORIGIN_INVALID")
    return data


def prior_session_reference(db, p, start):
    """Allocate the frozen net mark across the ledger's virtual partial rows."""
    try:
        row = db.execute("SELECT * FROM paper_spot_carry WHERE paper_id=?", (p["paper_id"],)).fetchone()
        if not row or row["decision"] != "CARRY":
            return None
        data = _validated(db, p, row)
        start = aware_datetime(start).astimezone(TZ)
        if not (aware_datetime(row["evaluated_at"]) < start <= aware_datetime(row["resume_at"])):
            return None
        original = decimal_value(data["quantity"], "original", positive=True)
        quantity = decimal_value(p["quantity"], "qty", positive=True)
        net = decimal_value(data["reference_net"], "net")
        if quantity == original:
            return net
        if quantity < original:
            # Allocate differences of cumulative marks so the last partial
            # receives the exact residual even when the lot divides in thirds.
            sale = dict(p).get("sale_fill_id")
            if sale is None:
                before = original - quantity
            else:
                before = sum((Decimal(item[0]) for item in db.execute(
                    """SELECT f.quantity FROM paper_spot_sales s JOIN paper_fills f ON f.id=s.fill_id
                       WHERE s.paper_id=? AND s.fill_id<?""", (p["paper_id"], sale))), Decimal(0))
            after = before + quantity
            if 0 <= before < after <= original:
                return (net if after == original else net * after / original) - net * before / original
    except (ValueError, AttributeError, KeyError, TypeError, ArithmeticError):
        return None
    return None


def _bid_history(db, broker, p, q, now, policy, deadline, *, review=None, receipt=None):
    """Source-dated bids from the exit reader. Never impute trades or opens."""
    from rc6_signal_contracts import spaced_event_indices
    start, end = policy.bounds(now, p)
    buffer = timedelta(minutes=policy.exit_minutes)
    cutoff = now - timedelta(minutes=broker.signal_window_minutes)
    source = q.metadata_source
    if source != "IOL_REST" and not (q.ppi_native_rest_book or {}).get("source") == "PPI":
        raise ValueError("CARRY_BOOK_SOURCE_UNVERIFIED")
    # Do not combine a different provider, listing, settlement or cash book.
    query = """SELECT id,book_at,observed_at,bid,ask,bid_size,ask_size,ppi_native_rest_book
        FROM market_snapshots WHERE source='PRODUCTION_PAPER' AND symbol=? AND asset_class=?
        AND market=? AND currency=? AND settlement=? AND metadata_source IS ?
        AND book_at IS NOT NULL AND julianday(observed_at)<=julianday(?)"""
    params = (p["symbol"],p["asset_class"],p["market"],p["currency"],p["settlement"],source,now.isoformat())
    count = review["samples"] if review else broker.signal_min_samples
    max_gap = min(120, broker.trade_max_age_seconds) if review else broker.trade_max_age_seconds
    if review:
        # Bounded newest-first scan of this listing, no previous sessions.
        # If the limit truncates a necessary bid the review cannot qualify.
        cutoff = max(cutoff, aware_datetime(p["opened_at"]),
                     aware_datetime(q.book_at) - timedelta(seconds=(count-1)*max_gap))
        rows = db.execute(query + " ORDER BY id DESC LIMIT 1800", params)
    else:
        rows = db.execute(query + """ AND (julianday(book_at)>=julianday(?) OR
            strftime('%H:%M',book_at,'-3 hours') BETWEEN ? AND ? OR
            strftime('%H:%M',book_at,'-3 hours') BETWEEN ? AND ?)
        ORDER BY id DESC""",
            params + (cutoff.isoformat(), start.strftime("%H:%M"),(start+buffer).strftime("%H:%M"),
                      (end-buffer).strftime("%H:%M"),end.strftime("%H:%M")))
    current, opens, closes, seen = {}, {}, {}, set()
    qty = Decimal(p["quantity"])
    veto_start = max(start, cutoff, aware_datetime(p["opened_at"]))
    stop, target = Decimal(p["stop_price"]), Decimal(p["target_price"])
    crossing = None
    identity = tuple(p[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
    late_opens = set()
    for row in rows:
        try:
            ts = aware_datetime(row["book_at"]).astimezone(TZ)
            if review and ts < cutoff:
                continue
            observed = aware_datetime(row["observed_at"]).astimezone(TZ)
            if observed > now:
                continue
            newest = ts not in seen
            seen.add(ts)
            if not ts <= observed <= ts + timedelta(seconds=broker.quote_max_age_seconds):
                continue
            if source != "IOL_REST":
                from rc6_fixed_income_sale_authority import native_book_fields
                native = json.loads(row["ppi_native_rest_book"] or "{}")
                if not isinstance(native, dict) or native.get("source") != "PPI":
                    continue
                fields = native_book_fields(native, identity)
                if (aware_datetime(fields["book_at"]) != ts or aware_datetime(fields["observed_at"]) > observed
                        or any(fields[k] != Decimal(row[k]) for k in ("bid","ask","bid_size","ask_size"))):
                    continue
            bid = decimal_value(row["bid"], "bid", positive=True)
            size = decimal_value(row["bid_size"], "size", nonnegative=True)
            if bid > decimal_value(row["ask"], "ask", positive=True):
                continue
            # A valid price can trigger a stop or target without enough size
            # for a fill. Check before filtering by depth or deduplicating
            # the signal. Historical opening gaps predate this position.
            if crossing is None and veto_start <= ts <= now and not stop < bid < target:
                crossing = {"snapshot_id":row["id"], "book_at":ts.isoformat(), "bid":str(bid),
                            "bid_size":str(size), "trigger":"STOP_PAPER" if bid <= stop else "TAKE_PROFIT_PAPER"}
            if not newest or size * broker.participation < qty:
                continue
            if max(cutoff, start) <= ts <= now:
                current[ts] = (row["id"], bid)
            if review:
                continue
            day = ts.date()
            if not calendar.es_dia_habil_operativo(day):
                continue
            # The first valid observations in each buffer are kept, not the best.
            local = ts.timetz().replace(tzinfo=None)
            slot = (opens if start.time() <= local < (start + buffer).time()
                    else closes if (end - buffer).time() <= local < end.time() else None)
            # Compare only executable time windows. A lot with 34 seconds
            # left cannot rely on an opening quote received five minutes in.
            if slot is opens and (observed.date() != day or observed.time() >= deadline.time()):
                late_opens.add(day)
                continue
            if slot is closes and (observed.date() != day or observed.time() >= end.time()):
                continue
            if slot is not None and (day not in slot or ts < slot[day][0]):
                slot[day] = (ts, row["id"], bid)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            continue
    times = sorted(current)
    indices = spaced_event_indices(times, count, minimum_gap_seconds=60, maximum_gap_seconds=max_gap)
    if receipt is not None:
        receipt["bid_evidence"] = {
            "required":count, "valid_distinct":len(times), "spaced":len(indices),
            "max_gap_seconds":max_gap, "min_gap_seconds":60,
            "latest_book_at":times[-1].isoformat() if times else None,
            "latest_matches":bool(times and times[-1] == aware_datetime(q.book_at)
                                  and current[times[-1]][1] == q.bid),
        }
    if crossing is not None:
        if receipt is not None:
            receipt["prior_threshold_cross"] = crossing
        raise ValueError("INTRADAY_PRIOR_THRESHOLD_CROSS" if review else "CARRY_PRIOR_THRESHOLD_CROSS")
    if (not indices or len(indices) < 3 or times[-1] != aware_datetime(q.book_at)
            or current[times[-1]][1] != q.bid):
        raise ValueError("CARRY_BID_SIGNAL_UNVERIFIED")
    points = [current[times[i]] for i in indices]
    pairs, outside = [], 0
    for day, (_, close_id, close) in sorted(closes.items()):
        if day < now.date():
            following = _next_day(day)
            if opening := opens.get(following):
                pairs.append((close_id, opening[1], opening[2] / close - 1))
            elif following in late_opens:
                outside += 1
    return points, pairs, outside


def _evaluate(supervisor, p, q, at, hold, receipt):
    broker, policy = supervisor.broker, supervisor.session_policy
    now = aware_datetime(at).astimezone(TZ)
    opened = aware_datetime(p["opened_at"]).astimezone(TZ)
    terms = json.loads(p["features_json"]).get("exit_policy", {})
    if (terms.get("eod_disposition") != "REASSESS_AT_EOD" or p["source"] != "PRODUCTION_PAPER"
            or terms.get("max_hold_minutes") != hold or not broker.daily_risk):
        raise ValueError("CARRY_POLICY_NOT_FROZEN")
    if opened.date() != now.date() or policy.execution_error(p, at):
        raise ValueError("CARRY_WINDOW_MISSED")
    _, close = policy.bounds(now, p)
    remaining = opened + timedelta(minutes=hold) - close
    if remaining.total_seconds() <= 0:
        raise ValueError("MAX_HOLD_BEFORE_NEXT_SESSION")
    tomorrow = now + (_next_day(now.date()) - now.date())
    resume, end = policy.bounds(tomorrow, p)
    deadline = min(resume + remaining, end - timedelta(minutes=policy.exit_minutes))
    if not (aware_datetime(terms["eod_at"]) == close - timedelta(minutes=policy.exit_minutes)
            <= now < close < resume < deadline):
        raise ValueError("CARRY_CLOCK_INVALID")
    receipt.update(resume_at=resume.isoformat(), deadline_at=deadline.isoformat(),
                   remaining_trading_seconds=(deadline - resume).total_seconds())
    if (q is None or q.time_error(at, max_age_seconds=broker.quote_max_age_seconds)
            or q.monetary_identity() != (p["currency"],p["market"])
            or (q.symbol,q.asset_class,q.settlement) != (p["symbol"],p["asset_class"],p["settlement"])
            or not Decimal(p["stop_price"]) < q.bid < Decimal(p["target_price"])):
        raise ValueError("CARRY_BOOK_UNAVAILABLE_OR_EXIT_TRIGGER")
    with broker.store.connect() as db:
        points, pairs, outside = _bid_history(db, broker, p, q, now, policy, deadline, receipt=receipt)
    receipt["gap_pairs_outside_deadline"] = outside
    bids = [price for _, price in points]
    momentum = (sum(bids[-3:]) / 3) / (sum(bids[-8:]) / len(bids[-8:])) - 1
    spread = q.ask / q.bid - 1
    score = min(Decimal(1), max(Decimal(0), Decimal("0.5") + momentum*40 - spread*10))
    receipt.update(signal="SPACED_BID_MOMENTUM", snapshots=[i for i, _ in points],
                   score=str(score), threshold=str(broker.score_threshold), spread=str(spread),
                   gap_pairs=[[c,o,str(g)] for c,o,g in pairs])
    if score < broker.score_threshold or momentum <= 0 or spread > Decimal("0.02"):
        raise ValueError("CARRY_SIGNAL_NOT_POSITIVE")
    if not pairs:
        raise ValueError("CARRY_GAP_OUTSIDE_REMAINING_WINDOW" if outside else "CARRY_GAP_HISTORY_UNVERIFIED")
    return [gap for _, _, gap in pairs]


def _scenario_net(db, broker, p, q, at, change):
    """Full fees, actual grid and slippage. No gain above the standing target."""
    qty = Decimal(p["quantity"])
    factor = broker._position_multiplier(p)
    grid = q.contract if q.contract and q.contract.price_tick else broker._position_spot_grid(p)
    bid = min(q.bid * (1 + change), Decimal(p["target_price"]))
    price = broker._spot_fill_price(bid, side="SELL", contract=grid, at=at)
    fee = broker._position_exit_fee_reserve(p, price * factor, qty, at=at, connection=db)
    return (price - Decimal(p["entry_price"])) * qty * factor - Decimal(p["entry_cost"]) - fee


def _risk(db, broker, p, q, at, receipt, gaps):
    if not broker.store.entry_book_binding(db, q):
        raise ValueError("CARRY_BOOK_REVISED")
    same_day = _net_bid_mark(db, broker, p, q, at)
    reference = _net_bid_mark(db, broker, p, q, at, intraday=False)
    scenarios = [_scenario_net(db, broker, p, q, at, gap) for gap in gaps]
    mean = sum(scenarios) / len(scenarios)
    stress = max(Decimal(0), Decimal(reference["net_mark"]) - min(scenarios))
    advantage = mean - Decimal(same_day["net_mark"]) - stress
    receipt.update(reference_net=reference["net_mark"], immediate_exit_net=same_day["net_mark"],
                   mark=reference, modeled_gap_net_mean=str(mean), gap_downside=str(stress),
                   net_advantage_after_stress=str(advantage), bid=str(q.bid), book_at=q.book_at)
    receipt["gap_inputs"] = _freeze_gap_inputs(scenarios)
    if advantage <= 0 or mean <= 0:
        raise ValueError("CARRY_NET_AFTER_GAP_INSUFFICIENT")
    _reserve(db, broker, p, q, at, receipt, reference, min(scenarios))


def _reserve(db, broker, p, q, at, receipt, reference, stressed_net):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity, position_stop_risk
    currency = p["currency"]
    qty = Decimal(p["quantity"])
    factor = broker._position_multiplier(p)
    if error := broker.daily_risk.admission_error(currency, at, connection=db, quotes={q.symbol:q}):
        raise ValueError(error)
    capacity = portfolio_capacity(broker, currency, at, connection=db, quotes={q.symbol:q})
    # Bind the same capital rule as BUY to the locked, causal snapshot.
    equity = db.execute("""SELECT measured_at,equity FROM paper_equity_by_currency
        WHERE currency=? ORDER BY id DESC LIMIT 1""", (currency,)).fetchone()
    capital = broker.initial_balances[currency]
    if equity:
        if aware_datetime(equity["measured_at"]) > aware_datetime(at):
            raise ValueError("CARRY_CAPITAL_CLOCK_UNVERIFIED")
        capital = min(capital, decimal_value(equity["equity"], "equity", nonnegative=True))
    reserved = position_stop_risk(broker, p, connection=db)
    worst_loss = max(Decimal(0), -stressed_net)
    # Preserve the original reservation and include prior gains at risk
    # across every already-approved continuation in this currency.
    if worst_loss > reserved or reserved > capital * broker.risk_pct:
        raise ValueError("CARRY_RISK_EXCEEDS_RESERVE")
    additional = max(Decimal(0), Decimal(reference["net_mark"]))
    cash = broker._cash(as_of=at, currency=currency, connection=db, for_execution=True)
    _, funds = broker._admission_funds(currency, at, connection=db)
    exposure = broker._future_exposure(currency, connection=db, as_of=at) + funds
    for lot in broker._positions_at(at, db)[0]:
        if lot["currency"] == currency:
            exposure += Decimal(lot["entry_price"]) * Decimal(lot["quantity"]) * broker._position_multiplier(lot)
            previous = db.execute("SELECT reference_net FROM paper_spot_carry WHERE paper_id=? AND decision='CARRY'",
                                  (lot["paper_id"],)).fetchone()
            if previous:
                additional += max(Decimal(0), Decimal(previous[0]))
    if capacity.open_stop_risk + capacity.realized_loss_consumed + additional > capacity.soft_stop_budget:
        raise ValueError("CARRY_SHARED_RISK_EXCEEDS_RESERVE")
    receipt.update(gains_at_risk=str(additional), cash=str(cash), exposure=str(exposure), stop_reserve=str(reserved),
                   stressed_loss=str(worst_loss), capital=str(capital))
    if (cash < Decimal(reference["exit_cost"]) or exposure > capital * broker.max_total_exposure_pct
            or Decimal(p["entry_price"]) * qty * factor > capital * broker.max_position_pct):
        raise ValueError("CARRY_CASH_OR_EXPOSURE")


def _resume(db, supervisor, p, q, at, row, hold):
    if row["decision"] != "CARRY":
        return {"decision":"EXIT", "reason":json.loads(row["receipt_json"])["reason"]}
    saved = _validated(db, p, row)
    now = aware_datetime(at)
    resume, deadline = aware_datetime(saved["resume_at"]), aware_datetime(saved["deadline_at"])
    result = {k:saved[k] for k in ("decision","reason","resume_at","deadline_at","evaluated_at")}
    result["active"] = False
    if now < aware_datetime(saved["evaluated_at"]) or saved.get("max_hold_minutes") != hold:
        return dict(result, reason="CARRY_POLICY_OR_CLOCK_CHANGED")
    policy = supervisor.session_policy
    _, close = policy.bounds(p["opened_at"], p)
    expected_open, expected_end = policy.bounds(resume, p)
    remaining = aware_datetime(p["opened_at"]) + timedelta(minutes=hold) - close
    if (resume != expected_open or deadline != min(expected_open + remaining,
            expected_end - timedelta(minutes=policy.exit_minutes))):
        return dict(result, reason="CARRY_POLICY_OR_CLOCK_CHANGED")
    if now >= deadline:
        return dict(result, reason="CARRY_DEADLINE_REACHED")
    if supervisor.session_policy.execution_error(p, at):
        return dict(result, active=now < resume, reason="AWAIT_NEXT_SESSION")
    # In the trading window a newly latched risk stop takes precedence.
    risk = supervisor.broker.daily_risk
    if not risk:
        return dict(result, reason="CARRY_RISK_UNAVAILABLE")
    if now >= resume and (not q or q.time_error(at, max_age_seconds=supervisor.broker.quote_max_age_seconds)
                          or aware_datetime(q.book_at) < resume
                          or (q.symbol,q.asset_class,q.market,q.currency,q.settlement) != tuple(
                              p[k] for k in ("symbol","asset_class","market","currency","settlement"))
                          or not 0 < q.bid <= q.ask or q.bid_size <= 0):
        return dict(result, reason="CARRY_RESUME_BOOK_UNVERIFIED")
    day = now.astimezone(TZ).date().isoformat()
    latest = db.execute("SELECT state,evaluated_at FROM paper_daily_risk WHERE day=? AND currency=?",
                        (day,p["currency"])).fetchone()
    if not latest or latest["state"] != "READY":
        return dict(result, reason="CARRY_RISK_NOT_READY")
    risk_at = aware_datetime(latest["evaluated_at"])
    if risk_at > now or (now >= resume and risk_at < resume):
        return dict(result, reason="CARRY_RISK_CLOCK_UNVERIFIED")
    return dict(result, active=True, reason="CARRY_REVALIDATED")


def supervise_carry(supervisor, p, q, at, hold):
    """At most one decision per paper_id, serialized with intents and fills."""
    broker = supervisor.broker
    query = "SELECT * FROM paper_spot_carry WHERE paper_id=?"
    with broker.store.connect() as db:
        existing = db.execute(query, (p["paper_id"],)).fetchone()
        if existing:
            return _resume(db, supervisor, p, q, at, existing, hold)
    receipt = {"evaluated_at":at, "decision":"EXIT", "max_hold_minutes":hold}
    try:
        gaps = _evaluate(supervisor, p, q, at, hold, receipt)
    except (KeyError, ValueError, ArithmeticError, TypeError) as exc:
        receipt["reason"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    with broker.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(query, (p["paper_id"],)).fetchone()
        if existing:
            return _resume(db, supervisor, p, q, at, existing, hold)
        root = db.execute("""SELECT p.status,p.quantity,x.cause,x.supervised_at FROM paper_positions p
            LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.paper_id=?""", (p["paper_id"],)).fetchone()
        if (not root or root["status"] != "OPEN" or root["cause"] or root["quantity"] != p["quantity"] or
                (root["supervised_at"] and aware_datetime(root["supervised_at"]) > aware_datetime(at))):
            return {"decision":"EXIT", "reason":"EXISTING_INTENT_OR_CHANGED_POSITION"}
        if "reason" not in receipt:
            try:
                _risk(db, broker, p, q, at, receipt, gaps)
                receipt.update(decision="CARRY", reason="QUALIFIED")
            except (KeyError, ValueError, ArithmeticError, TypeError) as exc:
                receipt["reason"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        _persist(db, p, receipt)
    return {k:v for k,v in dict(receipt, active=receipt["decision"] == "CARRY").items()
            if k in ("decision","active","reason","resume_at","deadline_at","evaluated_at")}


def intraday_plan(broker, features, opened_at):
    """One signal span, bounded by the original exit buffer. Never overnight."""
    from rc6_signal_contracts import SCALPING_TEMPORAL_CONTRACT

    terms = features["exit_policy"]
    fast = features.get("execution_style") == "SCALPING_PAPER"
    hold = terms["max_hold_minutes"]
    samples = max(8, broker.signal_min_samples)
    threshold, spread = broker.score_threshold, Decimal(".02")
    opened = aware_datetime(opened_at).astimezone(TZ)
    end = aware_datetime(terms["eod_at"]).astimezone(TZ)
    if fast:
        hold = min(hold, features["scalping_max_hold_minutes"])
        samples = max(samples, SCALPING_TEMPORAL_CONTRACT["minimum_samples"])
        threshold = max(threshold, Decimal(os.getenv("PAPER_SCALPING_SCORE_THRESHOLD", ".68")))
        spread = min(spread, Decimal(os.getenv("PAPER_SCALPING_MAX_SPREAD", ".005")))
        end = min(end, opened + timedelta(minutes=terms["max_hold_minutes"]))
    review = opened + timedelta(minutes=hold)
    if hold < samples - 1 or review >= end:
        return None
    deadline = min(end, review + timedelta(minutes=samples - 1))
    return {"schema":"rc6.paper-intraday-review.v1", "samples":samples, "hold_minutes":hold,
            "review_at":review.isoformat(), "deadline_at":deadline.isoformat(),
            "score_threshold":str(threshold), "spread_limit":str(spread)}


def review_max_hold(supervisor, p, q, at, hold, receipt):
    """Recheck on every executable book. A later bid cannot reset the clock."""
    broker, policy = supervisor.broker, supervisor.session_policy
    features = json.loads(p["features_json"])
    plan = features["exit_policy"]["max_hold_review"]
    receipt.update(plan, evaluated_at=at, decision="EXIT")
    now = aware_datetime(at).astimezone(TZ)
    due, deadline = aware_datetime(plan["review_at"]), aware_datetime(plan["deadline_at"])
    if (os.getenv("PAPER_SPOT_CARRY_POLICY") != POLICY or not broker.daily_risk
            or p["source"] != "PRODUCTION_PAPER" or p["market"] != "BYMA"
            or not getattr(policy, "close_at_eod", False) or policy.execution_error(p, at)
            or plan != intraday_plan(broker, features, p["opened_at"])
            or hold != plan["hold_minutes"] or due.date() != now.date() or now < due):
        raise ValueError("INTRADAY_POLICY_OR_CLOCK_CHANGED")
    _, close = policy.bounds(at, p)
    if now >= min(deadline, close - timedelta(minutes=policy.exit_minutes)):
        raise ValueError("INTRADAY_DEADLINE_REACHED")
    if not Decimal(p["stop_price"]) < q.bid < Decimal(p["target_price"]):
        raise ValueError("INTRADAY_PRICE_TRIGGER")
    with broker.store.connect() as db:
        points, _, _ = _bid_history(db, broker, p, q, now, policy, deadline, review=plan, receipt=receipt)
    bids = [price for _, price in points]
    momentum = (sum(bids[-3:]) / 3) / (sum(bids) / len(bids)) - 1
    spread = q.ask / q.bid - 1
    score = min(Decimal(1), max(Decimal(0), Decimal(".5") + momentum*40 - spread*10))
    receipt.update(signal="SPACED_BID_MOMENTUM", snapshots=[i for i, _ in points],
                   score=str(score), spread=str(spread), momentum=str(momentum),
                   bid=str(q.bid), book_at=q.book_at)
    if (momentum <= 0 or score < Decimal(plan["score_threshold"])
            or spread > Decimal(plan["spread_limit"]) or bids[-1] < bids[-2]):
        raise ValueError("INTRADAY_SIGNAL_NOT_POSITIVE")
    # Conditional continuation of the observed short-vs-long move, stressed
    # by the worst adjacent pullback. Neither scenario is a projected fill.
    pullback = min(Decimal(0), min(right/left - 1 for left, right in zip(bids,bids[1:])))
    with broker.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        root = db.execute("""SELECT p.*,x.cause,x.supervised_at FROM paper_positions p
            LEFT JOIN paper_exit_intents x USING(paper_id) WHERE p.paper_id=?""", (p["paper_id"],)).fetchone()
        if (not root or root["status"] != "OPEN" or root["cause"]
                or (root["supervised_at"] and aware_datetime(root["supervised_at"]) > now)
                or any(root[k] != p[k] for k in KEY + ("features_json","quantity","entry_cost",
                                                       "target_price","stop_price","source"))):
            raise ValueError("EXISTING_INTENT_OR_CHANGED_POSITION")
        if not broker.store.entry_book_binding(db, q, expected_snapshot_id=points[-1][0]):
            raise ValueError("CARRY_BOOK_REVISED")
        first = db.execute("""SELECT detail FROM paper_events
            WHERE event_type='PAPER_MAX_HOLD_REVIEW' AND paper_id=?""", (p["paper_id"],)).fetchone()
        mark = _net_bid_mark(db, broker, p, q, at)
        receipt.update(immediate_exit_net=mark["net_mark"], mark=mark, pullback=str(pullback))
        if first:
            latest = db.execute("""SELECT evidence_json FROM paper_exit_assessments
                WHERE paper_id=? AND phase='LATEST'""", (p["paper_id"],)).fetchone()
            prior = json.loads(latest[0]).get("max_hold_review") if latest else None
            if (not prior or prior["decision"] != "HOLD" or prior["deadline_at"] != plan["deadline_at"]
                    or aware_datetime(prior["book_at"]) > aware_datetime(q.book_at)
                    or (aware_datetime(prior["book_at"]) == aware_datetime(q.book_at)
                        and q.bid != Decimal(prior["bid"]))):
                raise ValueError("INTRADAY_PRIOR_UNVERIFIED")
            if q.bid < Decimal(prior["bid"]) or Decimal(mark["net_mark"]) < Decimal(prior["immediate_exit_net"]):
                raise ValueError("INTRADAY_BID_REVERSAL")
        elif now - due > timedelta(seconds=broker.quote_max_age_seconds):
            raise ValueError("INTRADAY_REVIEW_MISSED")
        # Never credit a whole observation window for the last few seconds.
        fraction = min(Decimal(1), Decimal(str((deadline-now).total_seconds())) / (60*(len(bids)-1)))
        receipt["remaining_window_fraction"] = str(fraction)
        continuation = _scenario_net(db, broker, p, q, at, momentum*fraction)
        stressed = _scenario_net(db, broker, p, q, at, pullback)
        stress = max(Decimal(0), _scenario_net(db, broker, p, q, at, 0) - stressed)
        advantage = continuation - Decimal(mark["net_mark"]) - stress
        receipt.update(continuation_net=str(continuation), stressed_net=str(stressed),
                       net_advantage_after_stress=str(advantage))
        if min(continuation - stress, advantage) <= 0:
            raise ValueError("INTRADAY_RECOVERY_INSUFFICIENT")
        try:
            _reserve(db, broker, p, q, at, receipt, mark, stressed)
        except ValueError:
            # Keep a newly latched daily-risk stop durable on rejection.
            db.commit()
            raise
        receipt.update(decision="HOLD", reason="INTRADAY_REVALIDATED" if first else "INTRADAY_QUALIFIED")
        if not first:
            db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                       (at,"PRODUCTION_PAPER","PAPER_MAX_HOLD_REVIEW",p["paper_id"],
                        json.dumps(receipt, sort_keys=True, separators=(",",":"))))

"""Causal intraday review of a fully reserved IOL nominal lot in PAPER.

No income assumption, maturity authority, cash release or SELL. If the review
cannot be established, the supervisor retains the original exit intent.
"""
from datetime import timedelta
from decimal import Decimal
import json
import os

from bs_instrument_contracts import aware_datetime, decimal_value
from bq_exit_policy import PaperSessionPolicy, TZ
from rc6_fixed_income_paper_model import SCHEMA as MODEL, PROPOSAL_POLICY, policy_digest
from rc6_fixed_income_paper_contract import HORIZON

SCHEMA = "rc6.fi-intraday-review.v1"


def review_plan(broker, q, at):
    """An economic review precedes the session's existing risk boundary."""
    policy = broker.session_policy
    if (not isinstance(policy, PaperSessionPolicy) or not policy.close_at_eod
            or not broker.daily_risk or policy.execution_error(q, at)
            or os.getenv("PAPER_FI_PROPOSAL_POLICY") != PROPOSAL_POLICY):
        return None
    minutes = int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360"))
    _, close = policy.bounds(at, q)
    deadline = min(at + timedelta(minutes=minutes), close - timedelta(minutes=policy.exit_minutes))
    if deadline <= at + HORIZON:
        return None
    return dict(schema=SCHEMA, review_at=(at + HORIZON).isoformat(),
                deadline_at=deadline.isoformat(), max_minutes=minutes,
                quote_age_s=broker.quote_max_age_seconds, participation=str(broker.participation),
                slippage=str(broker.slippage), identity=list(q.contract.key))


def scenario(bids, ask, *, elapsed_s, remaining_s, entry_price, entry_cost, quantity,
             contract, at, broker, costs):
    """Compare one observed interval of continuation with selling at the bid.

    Take the smaller of the two last increases per second and the shorter
    interval. A one-spread reversal is charged against the advantage. Neither
    the current bid nor the sensitivity is an executable sale or a forecast.
    """
    first, middle, bid = (decimal_value(x, "bid", positive=True) for x in bids)
    ask = decimal_value(ask, "ask", positive=True)
    t1, t2 = (decimal_value(x, "duration", positive=True) for x in elapsed_s)
    duration = min(t1, t2, decimal_value(remaining_s, "remaining", positive=True))
    qty = contract.quantity(quantity)
    factor = contract.cash_multiplier
    basis = decimal_value(entry_price, "entry", positive=True) * factor * qty
    paid = basis + decimal_value(entry_cost, "fee", nonnegative=True)
    spread = ask - bid
    if spread < 0 or spread * 10000 > ask * 50 or costs.binding_error(at):
        raise ValueError("FI_REVIEW_SPREAD_OR_COST")

    def mark(price):
        fill = broker._spot_fill_price(price, side="SELL", contract=contract, at=at)
        value = fill * factor * qty
        fee = costs.leg_cost(value, decision_at=at)
        return value - fee - paid, fee

    move = min((middle - first) / t1, (bid - middle) / t2) * duration
    current, fee = mark(bid)
    continuation, _ = mark(min(bid + max(Decimal(0), move),
                               Decimal(entry_price) * (1 + broker.target_gain_pct)))
    stressed, _ = mark(bid - spread)
    stress = max(Decimal(0), current - stressed)
    advantage = continuation - current - stress
    # Entry cost has already been incurred in both paths. Keeping a losing
    # lot must beat liquidation after stress, even if full recovery would
    # take longer. The entire principal remains reserved in either case.
    return dict(qualified=move > 0 and advantage > 0, full_recovery=continuation - stress > 0,
                immediate_exit_net=str(current), exit_cost=str(fee), continuation_net=str(continuation),
                stressed_net=str(stressed), net_advantage_after_stress=str(advantage),
                principal=str(paid), spread=str(spread), duration_s=str(duration),
                projected_move=str(move), stress_debit=str(stress),
                scenario_is_forecast=False, projected_payments_booked=False)


def _path(broker, p, q, now, receipt):
    from rc6_fixed_income_iol_evidence import iol_quote_book_fields
    from rc6_signal_contracts import spaced_event_indices

    identity = q.contract.key
    age = broker.quote_max_age_seconds
    last = aware_datetime(q.book_at)
    earliest = max(aware_datetime(p["opened_at"]), last - timedelta(seconds=2 * age))
    qty = Decimal(p["quantity"])
    stop, target = Decimal(p["stop_price"]), Decimal(p["target_price"])
    # Bound the lookup to this instrument. Validate prices before sampling
    # or deduplication so an intervening trigger cannot be erased by depth.
    # Apply the exact PIT upper cutoff before the cap: later snapshot receipts
    # (including late revisions of the same book instant) are not causal rows.
    # Keep malformed/NULL clocks fail-closed through the existing validation.
    with broker.store.connect() as db:
        rows = db.execute("""SELECT * FROM market_snapshots INDEXED BY idx_snapshot_identity
              WHERE symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?
              AND source='PRODUCTION_PAPER' AND julianday(book_at)>=julianday(?)
              AND CASE
                  WHEN rc6_instant_us(book_at) > rc6_instant_us(?) THEN 0
                  WHEN rc6_instant_us(observed_at) > rc6_instant_us(?) THEN 0
                  ELSE 1 END
              ORDER BY id DESC LIMIT 513""", (*identity, earliest.isoformat(),
                                               now.isoformat(), now.isoformat())).fetchall()
    if len(rows) > 512:
        raise ValueError("FI_REVIEW_PATH_TRUNCATED")
    points = {}
    for row in rows:
        clock = aware_datetime(row["book_at"])
        if not earliest <= clock <= now or aware_datetime(row["observed_at"]) > now:
            continue
        snap = broker.store.quote_from_snapshot(row)
        if snap.contract != q.contract or snap.time_error(snap.observed_at, max_age_seconds=age):
            raise ValueError("FI_REVIEW_PATH_INCOMPATIBLE")
        native = snap.iol_native_rest_book or {}
        iol_quote_book_fields(snap, identity, consumer=native.get("consumer"))
        if not stop < snap.bid < target:
            raise ValueError("FI_REVIEW_PRIOR_THRESHOLD")
        if clock > last or (clock in points and points[clock][1] != snap.bid):
            raise ValueError("FI_REVIEW_REVISED_BOOK")
        points.setdefault(clock, (row["id"], snap.bid, snap.bid_size * broker.participation >= qty))
    times = sorted(k for k, v in points.items() if v[2])
    indices = spaced_event_indices(times, 3, minimum_gap_seconds=60, maximum_gap_seconds=age)
    receipt.update(distinct_bids=len(times), spaced=len(indices))
    if not indices or times[-1] != last or points[last][1] != q.bid:
        raise ValueError("FI_REVIEW_BIDS_UNVERIFIED")
    clocks = [times[i] for i in indices]
    receipt["snapshots"] = [points[t][0] for t in clocks]
    return [points[t][1] for t in clocks], [(b - a).total_seconds() for a, b in zip(clocks, clocks[1:])]


def review(supervisor, p, q, at, receipt):
    from cc_spot_liquidity import available
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    from rc6_fixed_income_iol_evidence import iol_reviewed_policy
    from rc6_fixed_income_portfolio_bridge import position_at

    broker, session = supervisor.broker, supervisor.session_policy
    features = json.loads(p["features_json"])
    plan, evidence = features["fixed_income_exit_plan"], features["fixed_income_runtime_evidence"]
    terms = plan["intraday_review"]
    now, decision = aware_datetime(at), aware_datetime(evidence["decision_at"])
    receipt.update(terms, decision="EXIT", evaluated_at=at, bid=str(q.bid), book_at=q.book_at)
    due, deadline = aware_datetime(terms["review_at"]), aware_datetime(terms["deadline_at"])
    opened = aware_datetime(p["opened_at"])
    if (p["source"] != "PRODUCTION_PAPER" or q.metadata_source != "IOL_REST"
            or not isinstance(session, PaperSessionPolicy) or not session.close_at_eod
            or plan.get("paper_model") != MODEL or plan.get("model_policy_sha256") != policy_digest()
            or plan["identity"] != list(q.contract.key) or plan["quantity_vn"] != p["quantity"]
            or terms != evidence["intraday_review"] or terms != review_plan(broker, q, decision)
            or terms["deadline_at"] != plan["exit_at"] or terms["max_minutes"] != plan["max_hold_minutes"]
            or not decision <= opened < due <= now or now.astimezone(TZ).date() != opened.astimezone(TZ).date()
            or Decimal(p["entry_price"]) * (1 + broker.target_gain_pct) != Decimal(p["target_price"])):
        raise ValueError("FI_REVIEW_PLAN_CHANGED")
    deadline = min(deadline, opened + timedelta(minutes=supervisor.max_hold_minutes))
    if now >= deadline:
        raise ValueError("FI_REVIEW_HARD_LIMIT")
    bids, gaps = _path(broker, p, q, now, receipt)
    policy, costs, pin = iol_reviewed_policy(broker.store, q.contract.key, q.contract, now)
    if (pin != plan["model_policy_sha256"] or policy["fee_policy_sha256"] != plan["fee_policy_sha256"]
            or policy["nominal_source_reference"] != evidence["nominal_source_reference"]
            or policy["nominal_source_known_at"] != evidence["nominal_source_known_at"]):
        raise ValueError("FI_REVIEW_POLICY_CHANGED")
    qty = Decimal(p["quantity"])
    receipt.update(scenario(bids, q.ask, elapsed_s=gaps, remaining_s=(deadline - now).total_seconds(),
        entry_price=p["entry_price"], entry_cost=p["entry_cost"], quantity=qty, contract=q.contract,
        at=now, broker=broker, costs=costs))
    if not receipt["qualified"]:
        raise ValueError("FI_REVIEW_NET_INSUFFICIENT")

    with broker.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        decision_row = db.execute("""SELECT features_json FROM paper_decisions
            WHERE decision_key=? AND source='PRODUCTION_PAPER' AND action='BUY' AND symbol=?""",
            (features["native_decision_key"], p["symbol"])).fetchone()
        frozen = json.loads(decision_row[0]) if decision_row else {}
        if (frozen.get("fixed_income_exit_plan") != plan
                or frozen.get("fixed_income_runtime_evidence") != evidence):
            raise ValueError("FI_REVIEW_ORIGIN_CHANGED")
        root = db.execute("""SELECT p.*,i.cause,i.supervised_at FROM paper_positions p
            LEFT JOIN paper_exit_intents i USING(paper_id) WHERE p.paper_id=?""", (p["paper_id"],)).fetchone()
        if (not root or root["status"] != "OPEN" or root["cause"]
                or (root["supervised_at"] and aware_datetime(root["supervised_at"]) > now)
                or any(root[k] != p[k] for k in ("features_json","quantity","entry_price","entry_cost",
                                                "stop_price","target_price","opened_at","source"))
                or db.execute("SELECT 1 FROM paper_fi_sale_witness_handoff WHERE paper_id=?",
                              (p["paper_id"],)).fetchone()
                or position_at(db, p["paper_id"], now).residual_nominal != qty
                or not broker.store.entry_book_binding(db, q, expected_snapshot_id=receipt["snapshots"][-1])
                or available(db, q, "SELL_SIMULATED", broker.participation) < qty):
            raise ValueError("FI_REVIEW_LOT_OR_BOOK_CHANGED")
        first = db.execute("""SELECT 1 FROM paper_events WHERE paper_id=?
               AND event_type='PAPER_MAX_HOLD_REVIEW'""", (p["paper_id"],)).fetchone()
        if first:
            previous = db.execute("""SELECT evidence_json FROM paper_exit_assessments WHERE paper_id=?
                     AND phase='LATEST'""", (p["paper_id"],)).fetchone()
            prior = json.loads(previous[0]).get("max_hold_review") if previous else None
            if (not prior or prior["decision"] != "HOLD" or prior["deadline_at"] != terms["deadline_at"]
                    or not 0 <= (now - aware_datetime(prior["evaluated_at"])).total_seconds() <= broker.quote_max_age_seconds
                    or aware_datetime(prior["book_at"]) > aware_datetime(q.book_at)
                    or q.bid < Decimal(prior["bid"])
                    or (aware_datetime(prior["book_at"]) == aware_datetime(q.book_at)
                        and q.bid != Decimal(prior["bid"]))):
                raise ValueError("FI_REVIEW_BID_REVERSAL")
        elif now - due > timedelta(seconds=broker.quote_max_age_seconds):
            raise ValueError("FI_REVIEW_MISSED")
        # Risk already reserves the entire nominal investment. Check it in
        # place; never charge another lot or substitute an equity stop.
        principal = Decimal(receipt["principal"])
        try:
            if error := broker.daily_risk.admission_error("ARS", at, connection=db, quotes={q.symbol:q}):
                raise ValueError(error)
            capacity = portfolio_capacity(broker, "ARS", at, connection=db, quotes={q.symbol:q})
        except ValueError:
            db.commit()  # retain any daily latch on rejection
            raise
        capital = broker.initial_balances["ARS"]
        equity = db.execute("""SELECT measured_at,equity FROM paper_equity_by_currency
            WHERE currency='ARS' ORDER BY id DESC LIMIT 1""").fetchone()
        if equity:
            if aware_datetime(equity[0]) > now:
                raise ValueError("FI_REVIEW_CAPITAL_CLOCK")
            capital = min(capital, decimal_value(equity[1], "equity", positive=True))
        cash = broker._cash(as_of=at, currency="ARS", connection=db, for_execution=True)
        _, funds = broker._admission_funds("ARS", at, connection=db)
        exposure = broker._future_exposure("ARS", connection=db, as_of=at) + funds
        for lot in broker._positions_at(at, db)[0]:
            if lot["currency"] == "ARS":
                exposure += Decimal(lot["entry_price"]) * Decimal(lot["quantity"]) * broker._position_multiplier(lot)
        receipt.update(open_risk=str(capacity.open_stop_risk), budget=str(capacity.soft_stop_budget),
                       cash=str(cash), exposure=str(exposure), capital=str(capital))
        if (cash < Decimal(receipt["exit_cost"]) or exposure > capital * broker.max_total_exposure_pct
                or principal > capital * broker.max_position_pct or principal > capital * broker.risk_pct
                or capacity.open_stop_risk < principal
                or capacity.open_stop_risk + capacity.realized_loss_consumed
                + max(Decimal(0), Decimal(receipt["immediate_exit_net"])) > capacity.soft_stop_budget):
            raise ValueError("FI_REVIEW_RISK_EXCEEDED")
        receipt.update(decision="HOLD", reason="FI_REVIEW_REVALIDATED" if first else "FI_REVIEW_QUALIFIED")
        if not first:
            db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                       (at,"PRODUCTION_PAPER","PAPER_MAX_HOLD_REVIEW",p["paper_id"],
                        json.dumps(receipt, sort_keys=True, separators=(",",":"))))

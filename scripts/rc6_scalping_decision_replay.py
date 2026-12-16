"""Offline SHADOW ablation on the observed Equity book from #1093.

Run python -m scripts.rc6_scalping_decision_replay --probe PATH SHA256
--ledger PATH SHA256 with the independent read and the same release's runtime
ZIP. Test the pre-existing economic screen as a veto on actual entries. Keep
all other fills unchanged. No replacement orders or optimal-exit claims.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json

from bs_instrument_contracts import decimal_value
from scripts.rc6_family_risk import EQUITY, amount, clock, read_member, require


def keep_entry(signal):
    """Only information from the admission receipt is allowed in this decision."""
    require(signal["binding"] is True and signal["inputs_agree"] is True
            and signal["mode"] == "SHADOW" and type(signal["passed"]) is bool,
            "ENTRY_ECONOMICS_UNVERIFIED")
    ratio = decimal_value(signal["ratio"], "ratio")
    passed = ratio > 0 and ratio >= amount(signal["threshold"])
    require(signal["passed"] is passed, "ENTRY_RULE_CONFLICT")
    return passed


def _verify_link(signal, trade, through):
    entry = trade["entry_assessment"]
    gate, = entry["gate_receipts"]
    key = gate["decision_key"]
    ident = [trade[k] for k in ("symbol", "asset_class", "market", "currency", "settlement")]
    symbol, family, venue, unit, term = ident
    start = clock(trade["opened_at"])
    book = clock(gate["evaluated_at"])  # The native writer stores quote.observed_at here.
    require(all(ident) and (symbol, family) == (signal["symbol"], signal["family"])
            and not entry["gate_receipts_truncated"] and gate["technical_gate"] == "APPROVE"
            and gate["patrimonial_gate"] == "APPROVE" and gate["final_result"] == "OPENED_SIMULATED"
            and entry["state"] == "RECORDED_ATOMIC_ADMISSION"
            and entry["atomic_admission_key"] == "PAPER_ADMISSION:" + key
            and entry["recorded_economics"]["passed"] is signal["passed"]
            and book == clock(signal["art"]) <= start == clock(entry["admission_at"])
            and start <= clock(entry["captured_at"]) <= through, "ENTRY_RECEIPT_MISMATCH")
    parts = key.split(":", 6)
    if signal["engine"] == "SCALPING":
        require(parts[:6] == ["SCALPING", *ident] and book <= clock(parts[6]) <= start,
                "SCALPING_SIGNAL_MISMATCH")
    else:
        require(signal["engine"] == "SPOT" and parts[:6] == [
            trade["strategy_version"], symbol, family, term, unit, venue], "SPOT_SIGNAL_MISMATCH")


def _outcome(trade, through, seen):
    """Rebuild cashflows at unit multiplier, including every partial sale once."""
    start, end = clock(trade["opened_at"]), clock(trade["closed_at"])
    require(trade["source"] == "PRODUCTION_PAPER" and trade["ledger_state"] == "RECONCILED"
            and trade["effective_state"] == "CLOSED" and start <= end <= through,
            "UNRECONCILED_POSITION")
    gross = slip = fees = bought = sold = 0
    legs = trade["fills"]
    buys = [f for f in legs if f["side"] == "BUY_SIMULATED"]
    require(len(buys) == 1 and clock(buys[0]["filled_at"]) == start
            and max(clock(f["filled_at"]) for f in legs) == end, "INCOMPLETE_LEGS")
    for fill in legs:
        require(fill["id"] not in seen and fill["paper_id"] == trade["paper_id"]
                and fill["source"] == trade["source"] and start <= clock(fill["filled_at"]) <= end
                and fill["side"] in ("BUY_SIMULATED", "SELL_SIMULATED"), "FILL_LINK_MISMATCH")
        seen.add(fill["id"])
        quantity, price = amount(fill["quantity"]), amount(fill["price"])
        require(quantity > 0 and price > 0, "INVALID_FILL")
        if fill["side"] == "BUY_SIMULATED":
            bought += quantity
            gross -= quantity * price
        else:
            sold += quantity
            gross += quantity * price
        slip += quantity * amount(fill["slippage"])
        fees += amount(fill["costs"])
    net = gross - fees
    require(bought == sold == amount(trade["quantity"])
            and fees == amount(trade["realized_fees"])
            and gross == decimal_value(trade["realized_gross_pnl"], "gross")
            and net == decimal_value(trade["realized_net_pnl"], "net"), "FILL_SUM_MISMATCH")
    # Execution prices already contain slippage. Only add it back for attribution.
    return dict(positions=1, fills=len(legs), winners=int(net > 0), gross_positive_net_nonpositive=int(gross > 0 >= net),
                gross=gross, fees=fees, slippage_in_gross=slip, before_slippage=gross + slip, net=net)


def temporal_history(ledger, through):
    """Include older time exits without attributing unobserved recovery to them."""
    groups = defaultdict(lambda: defaultdict(Counter))
    seen = set()
    for trade in ledger["operations"]:
        if trade["asset_class"] not in (*EQUITY, "ETFS") or trade["effective_state"] != "CLOSED":
            continue
        evidence = trade["exit_assessment"]
        reason = evidence.get("original_exit_reason")
        if reason not in ("EOD_PAPER", "MAX_HOLD_PAPER", "SCALPING_MAX_HOLD_PAPER"):
            continue
        outcome = _outcome(trade, through, seen)
        outcome.update(losses=int(outcome["net"] < 0), original_assessments=int(
            bool(evidence.get("original_assessment"))))
        groups[trade["currency"]][reason].update(outcome)
    return {"scope":"ALL_CLOSED_EQUITY_AND_ETF_TIME_EXITS", "by_currency":dict(groups),
            "counterfactual_exit_pnl":"NO_VERIFICADO",
            "reason":"COMPLETE_EXECUTABLE_BID_TRAJECTORY_UNAVAILABLE"}


def compare(probe, ledger):
    chunk, = probe["chunks"]
    data = chunk["report"]["causal"]
    through = clock(ledger["known_at"])
    require(probe["state"] == "OBSERVED" and probe["read_only"] is True and chunk["query_only"] is True
            and probe["operating_mode"] == ledger["safety"]["mode"] == "PRODUCTION_PAPER"
            and probe["execution_mode"] == "SIMULATION" and probe["orders_guard"] == "BLOCKED"
            and probe["shadow_isolated"] is True
            and chunk["real_orders_sent"] == ledger["safety"]["native_real_orders_sent"] == 0
            and probe["source_sha"] == ledger["release_sha"] and ledger["state"] == "COMPLETE"
            and ledger["coverage"]["all_retained_rows_read"] and not data["integrity"]
            and through <= clock(chunk["observed_at_utc"]), "UNVERIFIED_RECEIPTS")
    signals = {s["id"]: s for s in data["equity"]}
    require(len(signals) == len(data["equity"]), "DUPLICATE_SIGNAL")
    trades = {sha256(t["paper_id"].encode()).hexdigest(): t for t in ledger["operations"]}
    require(len(trades) == len(ledger["operations"]), "DUPLICATE_POSITION")
    groups = defaultdict(lambda: defaultdict(Counter))
    seen_signals, seen_positions, seen_fills = set(), set(), set()
    for decision, symbol, family, fingerprint, bound in data["links"]:
        trade = trades[fingerprint]
        require(bound is True and decision not in seen_signals and fingerprint not in seen_positions
                and (symbol, family) == (trade["symbol"], trade["asset_class"]), "AMBIGUOUS_ADMISSION")
        seen_signals.add(decision)
        seen_positions.add(fingerprint)
        if family not in EQUITY:
            continue
        signal = signals[decision]
        keep = keep_entry(signal)
        _verify_link(signal, trade, through)
        outcome = _outcome(trade, through, seen_fills)
        group = groups[trade["currency"]]
        for label in ("observed", "retained" if keep else "vetoed", signal["engine"],
                      trade["exit_assessment"]["original_exit_reason"]):
            group[label].update(outcome)
    approved = {k for k, s in signals.items() if s["gate"] == "APPROVE"}
    require(approved and approved == seen_signals.intersection(signals), "INCOMPLETE_APPROVED_COHORT")
    return {"mode": "SHADOW", "entry_authority": False, "exits_reoptimized": False,
            "scope": "RECORDED_EQUITY_ENTRIES_ONLY_NO_REALLOCATION",
            "policy": "APPLY_RECORDED_NET_REWARD_RISK_AT_ENTRY",
            "opportunity_on_blocked_signals": "NO_VERIFICADO",
            "observed_signals": len(signals), "approved_signals": len(approved),
            "temporal_history": temporal_history(ledger, through),
            "by_currency": dict(groups)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "ledger"):
        parser.add_argument("--" + name, required=True, nargs=2, metavar=("ZIP", "SHA256"))
    args = parser.parse_args()
    result = compare(read_member(args.probe, "inspect.json"),
                     read_member(args.ledger, "reports/rc6_paper_retrospective_latest.json"))
    result["artifact_sha256"] = {"probe": args.probe[1], "ledger": args.ledger[1]}
    print(json.dumps(result, default=str, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

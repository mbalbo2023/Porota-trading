"""Differential PAPER admission gate. No feed, live ledger, preopen or P&L claim.

#1093 / 7752330915. Only the 31 instrument names come from the Equity sample
in run 49653532927. Keys are synthetic fixtures using public Caja references
from #301. Both revisions see exactly the same request, price and event clock.
The engine resolves its own version of the dated sector registry.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

UNIVERSE = {
    "ACCIONES": dict(A3=None, AGRO=19, ALUA=7, AUSO=66, BBAR=94, BMA=111, CEPU=322,
                     GGAL=534, PAMP=457, SUPV=30035, TRAN=849, TXAR=839, YPFD=710),
    "CEDEARS": dict(AAL=8564, AAPL=8445, ACN=8635, ADBE=8470, ALAB=8713, AMD=8481,
                    AMZN=8468, ANET=8728, ASML=8677, AVGO=8531, AXP=8009, B=8260,
                    BABA=8523, BAK=8591, BB=8441, BIDU=8501, MSTR=8581, VIST=8527),
}
SCENARIOS = {"catalog": ("2026-12-15T12:00:00-03:00", True),
             "missing": ("2026-12-15T12:00:00-03:00", False),
             "before_review": ("2026-12-11T12:00:00-03:00", True)}
BROKER = dict(initial_cash="1000000", risk_pct="0.002", daily_loss_pct="2.5",
              daily_soft_stop_pct="1.5", target_gain_pct="0.05", stop_loss_pct="0.02",
              slippage_bps="2", participation="0.10", max_position_pct="0.25",
              max_total_exposure_pct="0.60", ai_mode="OFF", economics_mode="SHADOW",
              min_net_reward_risk="1.20", intraday_fee_rebate=True)
CARRY = "RISK_CHECKED_NEXT_SESSION"
SAMPLE_SHA256 = "38e4d0bbb7b93417900a7e67c249bb186472857c1dea50b9c08f646a0f07869b"

# For an intentional change, review exactly one entry per changed decision.
# {base_commit: {case_id: (before_sha256, after_sha256, "#issue rationale")}}
# A past exception cannot excuse a different base, new delta or changed sample.
JUSTIFICATIONS = {}


def sha(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def cases():
    return {f"{name}/{family}/{symbol}/{term}":
            dict(symbol=symbol, family=family, settlement=term, at=at, catalog=catalog,
                 caja=caja if catalog else None, market="BYMA", currency="ARS",
                 bid="999", ask="1000", depth="1000", score="0.8")
            for name, (at, catalog) in SCENARIOS.items()
            for family, symbols in UNIVERSE.items() for symbol, caja in symbols.items()
            for term in ("INMEDIATA", "A-24HS")}


def sample():
    rows = cases()
    if len(rows) != 186 or sha([BROKER, CARRY, rows]) != SAMPLE_SHA256:
        raise ValueError("REPLAY_INPUT_CHANGED")
    return rows


def ledger(db, broker, quote, outcome, detail):
    """Compare the returned verdict to durable accounting, including rejections."""
    bought, reason, paper_id = outcome
    positions = db.execute("SELECT * FROM paper_positions").fetchall()
    fills = db.execute("SELECT * FROM paper_fills").fetchall()
    orders = db.execute("SELECT mode,real_orders_sent FROM observer_state").fetchall()
    if len(orders) != 1 or tuple(orders[0]) != ("PRODUCTION_PAPER", 0):
        raise ValueError("REPLAY_REAL_ORDER_GUARD")
    if type(bought) is not bool or len(positions) != int(bought) or len(fills) != int(bought):
        raise ValueError("REPLAY_LEDGER_COUNT")
    cash = broker._cash(as_of=quote.observed_at, connection=db)
    initial = Decimal(BROKER["initial_cash"])
    if not bought:
        if paper_id or reason != "SECTOR_UNMAPPED_BINDING" or initial != cash:
            raise ValueError("REPLAY_UNEXPECTED_REJECTION")
        return {"verdict": reason, "cash": str(cash)}
    pos, fill = positions[0], fills[0]
    identity = (quote.symbol, quote.asset_class, quote.settlement, quote.market, quote.currency)
    if (not paper_id or fill["paper_id"] != paper_id or pos["paper_id"] != paper_id
            or (pos["symbol"], pos["asset_class"], pos["settlement"], pos["market"], pos["currency"]) != identity
            or (pos["source"], fill["source"]) != ("PRODUCTION_PAPER", "PRODUCTION_PAPER")
            or fill["side"] != "BUY_SIMULATED" or pos["status"] != "OPEN"
            or fill["filled_at"] != quote.observed_at or pos["opened_at"] != quote.observed_at
            or (pos["quantity"], pos["entry_price"], pos["entry_cost"]) !=
               (fill["quantity"], fill["price"], fill["costs"])
            or Decimal(fill["quantity"]) <= 0 or Decimal(fill["costs"]) < 0
            or cash != initial - Decimal(fill["quantity"]) * Decimal(fill["price"]) - Decimal(fill["costs"])
            or cash < 0 or detail["concurrent_risk_locked"]["admitted"] is not True
            or Decimal(detail["concurrent_risk_locked"]["remaining_after_candidate"]) < 0
            or detail["sector_locked"]["state"] != "PASS"
            or detail["sector_locked"]["sector"] != detail["sector_mapping"]["sector"]):
        raise ValueError("REPLAY_LEDGER_MISMATCH")
    frozen = broker.store.financial_admission_snapshot(
        db, detail["financial_admission_snapshot_key"],
        detail["financial_admission_snapshot_sha256"], paper_id=paper_id)
    if frozen["inputs_used"]["economics"] != detail["economics"]:
        raise ValueError("REPLAY_ECONOMICS_MISMATCH")
    return {"verdict": fill["side"], "cash": str(cash), "sector": detail["sector_locked"]["sector"],
            "capacity": detail["concurrent_risk_locked"], "exit": detail["exit_policy"],
            "fill": {k: fill[k] for k in ("quantity", "price", "costs", "slippage")}}


def replay_economics_mode(broker_type):
    """Offline only: each authenticated revision receives its exact own token.

    Preserve the existing frozen sample SHA; an unexpected default is not
    silently converted into nonbinding authority.
    """
    default = inspect.signature(broker_type).parameters["economics_mode"].default
    if default not in ("SHADOW", "REPORT_ONLY"):
        raise ValueError("REPLAY_ECONOMIC_AUTHORITY")
    return default


def execute(case, directory):
    from be_paper_engine import PaperBroker, PaperStore, Quote
    from bq_exit_policy import PaperSessionPolicy
    import bu_instrument_catalog as catalog

    at = case["at"]
    store = PaperStore(str(directory / "paper.sqlite"))
    mode = replay_economics_mode(PaperBroker)
    broker = PaperBroker(store, **{**BROKER, "economics_mode": mode},
                         clock_fn=lambda: at, session_policy=PaperSessionPolicy())
    catalog.init_schema(store)
    if case["catalog"]:
        raw = dict(ticker=case["symbol"], type=case["family"], currency=case["currency"],
                   market=case["market"], cajaValoresCode=case["caja"])
        with closing(store.connect()) as db, db:
            catalog.persist(db, catalog.normalize_record(raw, case["settlement"], at, "SYNTHETIC"))
    bid, ask, depth = map(Decimal, (case["bid"], case["ask"], case["depth"]))
    quote = Quote(case["symbol"], case["family"], case["settlement"], bid, bid, ask, depth, depth,
                  at, currency=case["currency"], market=case["market"], metadata_source="PPI_CATALOG:TEST",
                  book_at=at, trade_at=at, last_kind="TRADE")
    store.add_quote(quote)
    detail = {}
    result = broker._open(quote, Decimal(case["score"]), detail)
    with closing(store.connect()) as db:
        row = ledger(db, broker, quote, result, detail)
    if detail["economics_mode"] != mode:
        raise ValueError("REPLAY_ECONOMIC_AUTHORITY")
    row["economics"] = {k: detail["economics"][k] for k in (
        "net_reward_risk", "minimum_net_reward_risk", "passed", "modeled_tariff",
        "net_loss_per_unit", "net_reward_per_unit")}
    return row


def snapshot():
    # Called in a fresh -I interpreter. No inherited repo, cache or candidate fallback.
    root = Path.cwd()
    os.environ["PAPER_SPOT_CARRY_POLICY"] = CARRY
    sys.path.insert(0, str(root))
    import be_paper_engine
    import ck_policy_gate_hf6 as policy
    if Path(be_paper_engine.__file__).resolve() != root / "be_paper_engine.py":
        raise ValueError("REPLAY_SOURCE_MISMATCH")
    if policy.active_policies()["sector_concentration"] != "BINDING":
        raise ValueError("REPLAY_SECTOR_AUTHORITY")
    rows = {}
    for name, case in sample().items():
        with tempfile.TemporaryDirectory() as directory:
            rows[name] = execute(case, Path(directory))
    return rows


def run_revision(root):
    result = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--snapshot"],
                            cwd=root, check=True, stdout=subprocess.PIPE,
                            env={"PATH": os.defpath})
    return json.loads(result.stdout)


def compare(base_sha, prior, candidate):
    expected = sample().keys()
    if prior.keys() != expected or candidate.keys() != expected:
        raise ValueError("REPLAY_INCOMPLETE")
    allowed = JUSTIFICATIONS.get(base_sha, {})
    changes = {}
    for key in sorted(expected):
        before, after = sha(prior[key]), sha(candidate[key])
        if before == after:
            continue
        change = {"before": before, "after": after,
                  "fields": sorted(k for k in prior[key].keys() | candidate[key].keys()
                                   if prior[key].get(k) != candidate[key].get(k))}
        if key in allowed:
            old, new, why = allowed[key]
            if (old, new) == (before, after) and re.fullmatch(r"#[1-9]\d* .+\S", why):
                change["justification"] = why
        changes[key] = change
    ok = set(allowed) == set(changes) and all("justification" in c for c in changes.values())
    return {"status": "PASS" if ok else "BLOCKED", "schema": "rc6.decision-replay.v1",
            "sample_sha256": SAMPLE_SHA256, "cases": len(expected), "changes": changes,
            "unused": sorted(set(allowed) - set(changes)), "before_sha256": sha(prior),
            "after_sha256": sha(candidate), "real_orders_sent": 0,
            "admitted": dict(Counter(k.split("/")[0] for k, row in candidate.items()
                                     if row["verdict"] == "BUY_SIMULATED"))}


def main():
    if sys.argv[1:] == ["--snapshot"]:
        print(json.dumps(snapshot(), allow_nan=False))
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--candidate-sha", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if (args.base.resolve() == root or args.base_sha == args.candidate_sha
            or not all(re.fullmatch("[0-9a-f]{40}", s) for s in (args.base_sha, args.candidate_sha))
            or args.candidate_sha != os.environ["POROTA_BUILD_SHA"]):
        raise ValueError("REPLAY_SOURCE_INVALID")
    with ThreadPoolExecutor(max_workers=2) as pool:
        prior, candidate = pool.map(run_revision, (args.base, root))
    report = compare(args.base_sha, prior, candidate)
    print(json.dumps(dict(report, base_sha=args.base_sha, candidate_sha=args.candidate_sha), sort_keys=True))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())

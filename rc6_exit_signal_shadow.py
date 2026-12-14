"""Observe a signal withheld by EXIT without creating a second decision or slot."""
from contextlib import closing
import re


def _sector(store, quote, at):
    import ck_policy_gate_hf6 as policy
    import es_policy_context_rc6 as context

    candidate = {"symbol": quote.symbol, "family": quote.asset_class, "market": quote.market,
                 "currency": quote.currency, "settlement": quote.settlement,
                 "underlying": getattr(quote.contract, "underlying", None)}
    with closing(store.connect()) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN")
        bound = context.locked_sector_context(db, candidate, at=at)
    verdict = policy.sector_verdict(bound["sectors"], bound["candidate_sector"])
    return {"state": verdict["state"], "reason": verdict["reason"],
            "positions": verdict.get("open_positions"), "limit": verdict.get("limit"),
            "authority": policy.active_policies()["sector_concentration"]}


def observe(store, quote, at, calculate):
    """Return a compact, inert counterfactual. Exceptions cannot replace the veto."""
    result = dict(mode="SHADOW", entry_authority=False, decision_effect="NONE",
                  state="NO_VERIFICADO", evaluated_at=at)
    try:
        if quote.asset_class != "FUTUROS":
            from bs_instrument_contracts import aware_datetime
            from rc6_paper_admission_gate import iol_market_quote_reason

            error = iol_market_quote_reason(quote, aware_datetime(at))
            if error:
                return dict(result, reason=error)
        action, score, reason, features = calculate()
        if action not in ("BUY", "HOLD"):
            return result
        code = features.get("reason_code") or reason
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,99}", code):
            code = "SIGNAL_CANDIDATE" if action == "BUY" else "SIGNAL_HOLD"
        result.update(state="OBSERVED", signal=action, score=str(score), reason=code,
                      samples=features.get("samples"))
        if action == "BUY" and quote.asset_class != "FUTUROS":
            result["sector"] = _sector(store, quote, at)
    except Exception as exc:
        result.update(diagnostic_error=type(exc).__name__)
        if result.get("signal") == "BUY":
            result["sector"] = {"state": "NO_VERIFICADO"}
    return result


def withheld(stage, veto, reason, features=None, **kwargs):
    """A shadow evaluation has no access to the live gate trace."""
    return "HOLD", kwargs.get("score", 0), veto, features or {}

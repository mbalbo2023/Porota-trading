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


def _has_room(sector):
    count = sector.get("open_positions", sector.get("positions"))
    limit = sector.get("limit")
    return (sector.get("state") == "PASS" and type(count) is int and type(limit) is int
            and 0 <= count < limit)


def _recheck(prior, quote, features, trace, generation):
    """Require both the signal-time checks and the locked native admission.

    We only link a fresh signal. A later veto still stands. This observer has
    no database handle, quote client, order interface or budget of its own.
    """
    from bs_instrument_contracts import aware_datetime
    from rc6_iol_intraday import FRESH_SECONDS
    from rc6_paper_admission_gate import iol_market_quote_reason

    signal = features.get("signal_exit_admission") or {}
    locked = features.get("exit_admission") or {}
    preview = (features.get("policy_evaluation") or {}).get("gates", {}).get("sector", {})
    sector = features.get("sector_locked") or {}
    if sector.get("state") == "FAIL" or preview.get("state") == "FAIL":
        return "SECTOR_BLOCKED"
    if locked.get("locked") is not True or locked.get("reason") != "READY":
        return "EXIT_UNVERIFIED"
    previous = prior["at"]
    for proof in (signal, locked):
        if proof.get("reader_state") != "READY" or proof.get("supervisor_state") != "RUNNING":
            return "EXIT_UNVERIFIED"
        evaluated = aware_datetime(proof["evaluated_at"])
        heartbeat = aware_datetime(proof["reader_heartbeat_at"])
        if (not prior["at"] < heartbeat <= evaluated or evaluated < previous
                or (evaluated - prior["oldest"]).total_seconds() > FRESH_SECONDS
                or iol_market_quote_reason(quote, evaluated)):
            return "CLOCK_UNVERIFIED"
        previous = evaluated
    if not _has_room(sector):
        return "SECTOR_UNVERIFIED"
    trace.update(reader_heartbeat_at=heartbeat.isoformat(), gateway_generation=generation,
                 positions=sector["open_positions"], limit=sector["limit"])
    return "SIGNAL_REOBSERVED"


def follow(pending, quote, row, features, *, funded):
    """Correlate *completed* scanner turns only. Never resubmit a signal.

    The broker retains only keys and clocks in memory for one native freshness
    window. A restart loses this optional comparison, never an EXIT or a fill.
    """
    if row is None or quote.metadata_source != "IOL_REST":
        return
    try:
        from bs_instrument_contracts import aware_datetime
        from rc6_iol_intraday import FRESH_SECONDS
        from rc6_paper_admission_gate import iol_market_quote_reason

        identity = (quote.symbol, quote.asset_class, quote.market, quote.currency, quote.settlement)
        prior = pending.pop(identity, None)
        shadow = features.get("exit_signal_shadow") or {}
        current = aware_datetime(quote.observed_at)
        generation = (quote.iol_trade_evidence or {}).get("gateway_generation")
        # No cross-session, cross-generation or out-of-order link.
        for key, item in list(pending.items()):
            if item["generation"] != generation or not 0 <= (current - item["oldest"]).total_seconds() <= FRESH_SECONDS:
                del pending[key]
        if not prior and not shadow:
            return
        trace = dict(mode="SHADOW", entry_authority=False, decision_effect="NONE", state="NO_VERIFICADO")
        row["exit_shadow_recovery"] = trace
        if prior:
            trace.update(prior_decision_key=prior["key"], prior_evaluated_at=prior["at"].isoformat())
            if prior["generation"] != generation:
                trace.update(state="GENERATION_CHANGED")
                prior = None
        if not funded:
            trace.update(state="NO_FUNDED_TURN")
            return
        if (row.get("read_started") is not True or row.get("fresh_pair") is not True
                or tuple(row.get("identity") or ()) != identity
                or (row.get("quote_at"), row.get("book_at"), row.get("trade_at")) !=
                   (quote.observed_at, quote.book_at, quote.trade_at)):
            return
        book, trade = aware_datetime(quote.book_at), aware_datetime(quote.trade_at)
        if prior and (current - prior["oldest"]).total_seconds() > FRESH_SECONDS:
            trace.update(state="EXPIRED")
            prior = None
        if not prior and not shadow:
            return
        if shadow:
            veto = features.get("exit_admission") or {}
            reason = veto.get("reason") or ""
            if ((features.get("entry_gate_trace") or {}).get("first_veto") != reason
                    or not (reason.startswith("EXIT_") or "NEEDS_SUPERVISION" in reason)
                    or shadow.get("state") != "OBSERVED"
                    or shadow.get("signal") != "BUY" or shadow.get("entry_authority") is not False
                    or shadow.get("mode") != "SHADOW" or shadow.get("decision_effect") != "NONE"):
                trace.update(state="NO_SHADOW_BUY")
                return
            at = aware_datetime(shadow["evaluated_at"])
            if at != aware_datetime(veto["evaluated_at"]) or iol_market_quote_reason(quote, at):
                return
            sector = shadow.get("sector") or {}
            if not _has_room(sector):
                trace.update(state="SECTOR_BLOCKED" if sector.get("state") == "FAIL" else "SECTOR_UNVERIFIED")
                return
        if prior:
            if current < prior["at"] or book < prior["book"] or trade < prior["trade"]:
                trace.update(state="CLOCK_REGRESSION")
                return
            if max(book, trade) <= prior["at"]:
                # Only an identical blocked pair can remain pending, without
                # moving its original expiry. A newer HOLD always supersedes it.
                if shadow and (book, trade) == (prior["book"], prior["trade"]):
                    pending[identity] = prior
                trace.update(state="NO_NEW_EVENT")
                return
        if row.get("decision_state") != "RECORDED" or not row.get("decision_key"):
            trace.update(state="NO_NEW_DECISION")
            return
        if shadow:
            if row.get("action") != "HOLD" or row.get("signal_veto") != reason:
                return
            pending[identity] = dict(key=row["decision_key"], generation=generation, at=at,
                                     book=book, trade=trade, oldest=min(book, trade))
            trace.update(state="REPLACED" if prior else "TRACKING", gateway_generation=generation)
            return
        if row.get("action") != "BUY":
            trace.update(state="SIGNAL_NOT_REPEATED")
            return
        trace["state"] = _recheck(prior, quote, features, trace, generation)
    except Exception as exc:
        pending.clear()
        row["exit_shadow_recovery"] = dict(mode="SHADOW", entry_authority=False, decision_effect="NONE",
                                          state="NO_VERIFICADO", diagnostic_error=type(exc).__name__)

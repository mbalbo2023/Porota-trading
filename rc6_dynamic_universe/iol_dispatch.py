"""Causal scanner receipts. Neither queue ordering nor these receipts grant entry."""
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal
import re

from .common import digest, stamp

FAMILY_ERROR = "IOL_ASSET_FAMILY_UNVERIFIED"
DOLLAR_VENUE_ERROR = "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"
DEFERRED = "IOL_SERVICE_WINDOW_DEFERRED"
ETF_QUANTITY_ERROR = "IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED"
_DIGEST = re.compile("[a-f0-9]{64}")


def etf_quantity_conflict(field, value):
    """Classify a positive native term against MERV's one-unit PAPER model."""
    if field == "lot_size" and 1 % value:
        return "LOT_STEP_CONFLICT"
    if field == "minimum_quantity" and value > 1:
        return "QUANTITY_ABOVE_ONE"
    if field == "minimum_investment":
        return "AMOUNT_MINIMUM_PRESENT"
    return None


def etf_quantity_digest(generation, identity, evidence):
    """Closed, exact-variant diagnostic shared by the owner, reader and replay."""
    from rc6_etf_native_paper_model import exact_variant

    if (not isinstance(identity, (list, tuple)) or not all(type(x) is str for x in identity)
            or not exact_variant(identity) or not isinstance(evidence, dict)
            or set(evidence) != {"quantity_field", "quantity_condition", "quantity_value",
                                 "term", "asset_at", "asset_sha256"}
            or evidence["term"] != identity[4] or type(evidence["asset_at"]) is not str
            or not all(type(d) is str and _DIGEST.fullmatch(d) for d in (generation, evidence["asset_sha256"]))):
        return None
    field, cause, raw = (evidence[k] for k in ("quantity_field", "quantity_condition", "quantity_value"))
    if (field not in ("trading_info", "lot_size", "minimum_quantity", "minimum_investment")
            or (field == "trading_info" and cause != "INVALID_TYPE")):
        return None
    try:
        stamp(evidence["asset_at"])
        if raw is None:
            if cause not in ("INVALID_TYPE", "NEGATIVE", "NON_FINITE", "INVALID_VALUE"):
                return None
        else:
            if type(raw) not in (int, float):
                return None
            value = Decimal(str(raw))
            if (not value.is_finite() or value <= 0 or not cause
                    or cause != etf_quantity_conflict(field, value)):
                return None
    except (ValueError, TypeError, ArithmeticError):
        return None
    return digest({"provider": "IOL_REST", "session_generation": generation, "consumer": "scanner",
                   "endpoint": "asset", "identity": list(identity), "state": ETF_QUANTITY_ERROR,
                   "scanner_evidence": evidence})


def verified_etf_quantity(identity, evidence, at, generation, *, started_at=None):
    """The asset clock belongs to the original read, never to a repeated skip."""
    if not isinstance(evidence, dict) or evidence.get("generation") != generation:
        return None
    fields = {k: v for k, v in evidence.items() if k not in ("generation", "proof_sha256")}
    proof = etf_quantity_digest(generation, identity, fields)
    try:
        if proof and proof == evidence.get("proof_sha256"):
            asset_at = stamp(fields["asset_at"])
            if asset_at <= stamp(at) and (started_at is None or stamp(started_at) <= asset_at):
                return fields
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _asset_rejection(identity, reason):
    """Only deterministic failures of the exact asset lookup can wait for its TTL."""
    if (not isinstance(identity, (tuple, list)) or len(identity) != 5
            or not all(isinstance(part, str) and part for part in identity)):
        return False
    if reason in ("IOL_LOCAL_ETF_UNIT_UNVERIFIED", ETF_QUANTITY_ERROR):
        from rc6_etf_native_paper_model import exact_variant
        return exact_variant(identity)
    return reason == FAMILY_ERROR or (
        reason == DOLLAR_VENUE_ERROR and identity[2] == "BYMA" and identity[1] != "OPCIONES"
        and identity[3] in ("USD_MEP", "USD_CCL"))


def family_rechecks(previous, catalog, opened, *, at, generation, ttl):
    """Suppress a failed asset lookup for at most one asset validity interval.

    Never suppress an open position, a changed catalog record or a different
    Gateway owner. The first rejection clock is carried, never refreshed by a skip.
    """
    if not isinstance(catalog, Mapping) or not generation or not isinstance(previous, dict):
        return {}
    pending = {}
    rows = previous.get("iol_family_rechecks")
    for row in rows if isinstance(rows, list) else ():
        try:
            if not _asset_rejection(row["identity"], row["reason"]):
                continue
            key = tuple(row["identity"])
            if row["reason"] == ETF_QUANTITY_ERROR:
                fact = verified_etf_quantity(key, row.get("source_evidence"), row["at"], generation)
                if not fact or fact["quantity_value"] is None or row["at"] != fact["asset_at"]:
                    continue
            elif isinstance(row.get("source_evidence"), dict) and "quantity_condition" in row["source_evidence"]:
                continue  # A quantity witness cannot be replayed under another veto.
            if (row["generation"] == generation and key in catalog
                    and (key[0], key[1], key[4]) not in opened and key not in opened
                    and 0 <= (stamp(at) - stamp(row["at"])).total_seconds() < ttl
                    and row["catalog_digest"] == digest(catalog[key])):
                pending[key] = row
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return pending


def trace_plan(plan, catalog, priorities, exact, selected, pending, *, generation, at):
    """Attach rejected candidates before dispatch. A WS priority is observation only."""
    selected = set(selected)
    ranked_out = []
    for identity, priority in priorities.items():
        request = (identity[0], identity[1], identity[4])
        if exact.get(request) == identity and request not in selected:
            ranked_out.append({"identity": identity, "priority": priority,
                               "reason": "IOL_WS_OUTSIDE_FUNDED_BATCH"})
    plan["iol_ws_not_selected"] = ranked_out
    plan["iol_family_rechecks"] = list(pending.values())
    if generation and isinstance(catalog, Mapping):
        # Fingerprint the selected records only. No raw catalog content is copied.
        for row in plan.get("read_scopes", ()):
            key = tuple(row["identity"])
            if key in catalog:
                try:
                    row["catalog_digest"] = digest(catalog[key])
                except (TypeError, ValueError, OverflowError):
                    # Without comparable evidence this key must be rechecked.
                    continue
    if not plan.get("iol_shadow_selection"):
        plan["iol_shadow_selection"] = {
            "status": "BASELINE", "reason_codes": ["IOL_PAPER_NO_FUNDED_READ" if not selected
                                                    else "IOL_PAPER_SELECTION_UNVERIFIED"],
            "funded_dispatch_limit": plan.get("iol_dispatch_limit", 0), "applied_limit": 0, "promoted_slots": 0}
    plan["iol_ranking_at"] = at


class Dispatch:
    """One final receipt per selected request, including unvisited tail on abort."""

    def __init__(self, symbols, scopes, plan, generation):
        self.plan, self.generation, self.scopes = plan, generation, scopes
        self.rows = {}
        promoted = set(map(tuple, plan.get("iol_shadow_priorities", ())))
        for index, request in enumerate(symbols, 1):
            scope = scopes.get(request, {})
            self.rows[request] = dict(identity=scope.get("identity"), request=request,
                                      priority=scope.get("priority", "DISCOVERY"), ordinal=index,
                                      equity_priority=request in promoted, read_started=False)
        self.abort_reason = None

    def record(self, request, at, stage, reason, **evidence):
        row = self.rows[request]
        row.update(at=at, stage=stage, reason=reason, **evidence)
        key, scope = row["identity"], self.scopes.get(request, {})
        witness = {}
        if reason == ETF_QUANTITY_ERROR:
            fact = verified_etf_quantity(key, row.get("source_evidence"), at, self.generation,
                                         started_at=row.get("started_at"))
            if not fact:
                row.pop("source_evidence", None)
                return
            if fact["quantity_value"] is None:
                return  # Malformed metadata is a veto, never grounds to postpone a fresh lookup.
            at = fact["asset_at"]
            witness["source_evidence"] = row["source_evidence"]
        if (stage == "QUOTE_READ" and row["read_started"] is True and self.generation
                and row["priority"] in ("DISCOVERY", "WARM", "HOT", "STRATEGY_HOT")
                and _asset_rejection(key, reason)
                and (key[0], key[1], key[4]) == request and tuple(key) == tuple(scope.get("identity") or ())
                and scope.get("catalog_digest")):
            self.plan["iol_family_rechecks"].append(dict(identity=key, at=at, reason=reason,
                generation=self.generation, catalog_digest=scope["catalog_digest"], **witness))

    def finish(self, at, *, stopped=False):
        for request, row in self.rows.items():
            if not row.get("stage"):
                self.record(request, at, "NOT_DISPATCHED", self.abort_reason or
                            ("SCANNER_STOP_REQUESTED" if stopped else "SCANNER_OUTCOME_UNVERIFIED"))
        promoted = [r for r in self.rows.values() if r["equity_priority"]]
        decision = self.plan.get("iol_shadow_selection")
        if decision is not None:
            decision.update(promoted_started=sum(r["read_started"] for r in promoted),
                            promoted_fresh=sum(r.get("fresh_pair", False) for r in promoted),
                            promoted_by_reason=dict(Counter(r["reason"] for r in promoted)))
        return list(self.rows.values())


def resume_fresh(rows, priorities, previous, metrics, *, at):
    """Fresh, authenticated receipts can regain their order within a priority class.

    No REST payload or prior opening permission is carried across cycles.
    """
    from rc6_iol_intraday import FRESH_SECONDS
    if (not isinstance(metrics, dict) or metrics.get("authenticated") is not True
            or metrics.get("trade_stream_state") != "SUBSCRIBED" or not metrics.get("session_generation")
            or not isinstance(previous, dict) or not isinstance(previous.get("paper_family_scan"), dict)):
        return rows, []
    last = previous["paper_family_scan"].get("outcomes")
    resume = {}
    for row in last if isinstance(last, list) else ():
        try:
            key = tuple(row["identity"])
            condition = (row["stage"], row["reason"])
            if (condition in {("BEFORE_REST", DEFERRED), ("NOT_DISPATCHED", "IOL_HTTP_401")}
                    and row.get("read_started") is False and key in priorities
                    and 0 <= (stamp(at) - stamp(row["at"])).total_seconds() <= FRESH_SECONDS):
                resume[key] = row["reason"]
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not resume:
        return rows, []

    def order(row):
        try:
            return tuple(row["identity"]) not in resume
        except (KeyError, TypeError):
            return True

    return sorted(rows, key=order), [{"identity": key, "prior_reason": reason} for key, reason in resume.items()]

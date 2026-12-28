"""Bounded independent automatic ARS FCI principal/capital-budget audit.

Reads the outer Trader query-only snapshot, never NAV/provider/execution.
Only fixed classifications and aggregate counts are returned.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
import os
import sqlite3
import time
from zoneinfo import ZoneInfo

SCHEMA = "rc6.trader-fci-budget-sql.v1"
SCOPE = "AUTOMATIC_ARS_FCI_UNPAID_PRINCIPAL"
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
PREFIX = "paper-fci-parking:v1:"
MAX_ACTIVE = 32  # release MAX_OPEN_PER_FAMILY
MAX_EVENTS = 256
MAX_JSON = 32768
FRESH_SECONDS = 180
GROUP = {"SUBSCRIBE_REQUESTED": "pending", "PENDING": "pending", "NAV_APPLIED": "pending",
         "SETTLED": "held", "NAV_MARKED": "held", "REDEEM_REQUESTED": "redeeming"}
NEXT = {None: {"SUBSCRIBE_REQUESTED"}, "SUBSCRIBE_REQUESTED": {"PENDING"},
        "PENDING": {"NAV_APPLIED"}, "NAV_APPLIED": {"SETTLED"},
        "SETTLED": {"NAV_MARKED", "REDEEM_REQUESTED"},
        "NAV_MARKED": {"NAV_MARKED", "REDEEM_REQUESTED"}, "REDEEM_REQUESTED": {"REDEEMED"}}
CONFIG = {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
          "PAPER_FCI_TREASURY_POLICY": "ARS_CLASSIC_T0_REVIEW_V1"}
CONFIG_NUMERIC = {"PAPER_DAILY_SOFT_STOP_PCT": Decimal(2),
                  "PAPER_FCI_MAX_BUDGET_SHARE": Decimal("0.5"),
                  "MAX_DAILY_LOSS_PCT": Decimal("2.5")}
STATES = {"OBSERVED", "NO_VERIFICADO", "BLOQUEADO"}
COMPARE_STATES = {"MATCHED", "NO_VERIFICADO", "MISMATCH"}
CEILING_STATES = {"BELOW_CEILING", "AT_CEILING", "OVER_CEILING",
                  "OVER_CEILING_LOWER_BOUND", "NO_VERIFICADO"}
FAILURES = (sqlite3.Error, OSError, ValueError, TypeError, ArithmeticError, KeyError, AttributeError, OverflowError)


def decimal(value, *, comparison=False):
    try:
        if value is None or type(value) is bool:
            return None
        text = str(value)
        if len(text) > (256 if comparison else 80):
            return None
        number = Decimal(text)
        if (not number.is_finite() or len(number.as_tuple().digits) > (128 if comparison else 64)
                or not (-128 if comparison else -23) <= number.as_tuple().exponent <= (128 if comparison else 20)
                or not (-128 if comparison else -23) <= number.adjusted() <= (128 if comparison else 20)):
            return None
        return number
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def clock(value):
    try:
        if type(value) is not str or len(value) > 80:
            return None
        point = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return point.astimezone(timezone.utc) if point.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def proof():
    return {"schema": SCHEMA, "scope": SCOPE, "state": "NO_VERIFICADO",
            "reserve_source_state": "NO_VERIFICADO", "policy_state": "NO_VERIFICADO",
            "baseline_state": "NO_VERIFICADO", "ceiling_state": "NO_VERIFICADO",
            "reserve_projection_state": "NO_VERIFICADO", "budget_projection_state": "NO_VERIFICADO",
            "active_counts": None, "query_only": False, "snapshot_transaction": False,
            "provider_requests": 0, "admission_authority": False}


def state(result):
    if (any(result[k] == "BLOQUEADO" for k in ("reserve_source_state", "policy_state", "baseline_state"))
            or any(result[k] == "MISMATCH" for k in ("reserve_projection_state", "budget_projection_state"))
            or result["ceiling_state"] in {"OVER_CEILING", "OVER_CEILING_LOWER_BOUND"}):
        return "BLOQUEADO"
    if (result["query_only"] and result["snapshot_transaction"]
            and all(result[k] == "OBSERVED" for k in ("reserve_source_state", "policy_state", "baseline_state"))
            and all(result[k] == "MATCHED" for k in ("reserve_projection_state", "budget_projection_state"))
            and result["ceiling_state"] in {"BELOW_CEILING", "AT_CEILING"}):
        return "OBSERVED"
    return "NO_VERIFICADO"


def rows(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def candidates(db, at):
    # Exclude only a completed, positively paid historical parent; do not
    # replay every historical subscription/mark. A future payment, missing
    # opening/request, duplicate payment, malformed date or amount remains
    # a candidate. SQL normalizes timestamp offsets without floating amounts.
    # Active histories are read separately and bounded before producer use.
    return rows(db, """SELECT CASE WHEN length(CAST(l.lifecycle_id AS BLOB))<=512 THEN l.lifecycle_id END AS lifecycle_id,
       l.family,l.currency,l.state,
       CASE WHEN length(CAST(l.updated_at AS BLOB))<=80 THEN l.updated_at END AS updated_at,
       CASE WHEN length(CAST(l.ledger_total AS BLOB))<=80 THEN l.ledger_total END AS ledger_total
       FROM paper_family_lifecycle l
       WHERE l.lifecycle_id GLOB ? AND COALESCE(
           l.family='FCI' AND l.currency='ARS' AND l.state='REDEEMED'
           AND (CASE WHEN length(CAST(l.updated_at AS BLOB))<=80 THEN utc_clock(l.updated_at) END)<=?
           AND (SELECT COUNT(*) FROM paper_family_lifecycle_events e
                WHERE e.lifecycle_id=l.lifecycle_id AND e.to_state='REDEEMED')=1
           AND EXISTS(SELECT 1 FROM paper_family_lifecycle_events e
                WHERE e.lifecycle_id=l.lifecycle_id AND e.family='FCI'
                  AND e.from_state='REDEEM_REQUESTED' AND e.to_state='REDEEMED'
                  AND (CASE WHEN length(CAST(e.occurred_at AS BLOB))<=80 THEN utc_clock(e.occurred_at) END)=(CASE WHEN length(CAST(l.updated_at AS BLOB))<=80 THEN utc_clock(l.updated_at) END)
                  AND CASE WHEN length(CAST(e.amount AS BLOB))<=80 THEN decimal_sign(e.amount) END=1)
           AND (SELECT COUNT(*) FROM paper_family_lifecycle_events e
                WHERE e.lifecycle_id=l.lifecycle_id AND e.to_state='SUBSCRIBE_REQUESTED')=1
           AND EXISTS(SELECT 1 FROM paper_family_lifecycle_events e
                WHERE e.lifecycle_id=l.lifecycle_id AND e.family='FCI'
                  AND e.from_state IS NULL AND e.to_state='SUBSCRIBE_REQUESTED'
                  AND (CASE WHEN length(CAST(e.occurred_at AS BLOB))<=80 THEN utc_clock(e.occurred_at) END)<=(CASE WHEN length(CAST(l.updated_at AS BLOB))<=80 THEN utc_clock(l.updated_at) END)
                  AND CASE WHEN length(CAST(e.amount AS BLOB))<=80 THEN decimal_sign(e.amount) END=-1)
           AND EXISTS(SELECT 1 FROM paper_family_lifecycle_events e
                WHERE e.lifecycle_id=l.lifecycle_id AND e.family='FCI'
                  AND e.to_state='REDEEM_REQUESTED' AND (CASE WHEN length(CAST(e.occurred_at AS BLOB))<=80 THEN utc_clock(e.occurred_at) END)<=(CASE WHEN length(CAST(l.updated_at AS BLOB))<=80 THEN utc_clock(l.updated_at) END)),0)=0
       ORDER BY l.lifecycle_id LIMIT ?""", (PREFIX + "*", at.astimezone(timezone.utc).isoformat(timespec="microseconds"), MAX_ACTIVE+1))


def reserve_cycle(db, root, cut, deadline):
    """Check only principal/payment and phase; not NAV/full lifecycle."""
    key = root.get("lifecycle_id")
    if type(key) is not str or not key or root.get("family") != "FCI" or root.get("currency") != "ARS":
        return ("BLOQUEADO" if key and (root.get("family") != "FCI" or root.get("currency") != "ARS")
                else "NO_VERIFICADO"), None, None
    events = rows(db, """SELECT family,from_state,to_state,
        CASE WHEN length(CAST(amount AS BLOB))<=80 THEN amount END AS amount,
        CASE WHEN length(CAST(occurred_at AS BLOB))<=80 THEN occurred_at END AS occurred_at,
        length(CAST(detail_json AS BLOB)) AS detail_size
        FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT ?""", (key,MAX_EVENTS+1))
    if not events or len(events)>MAX_EVENTS:
        return "NO_VERIFICADO",None,None
    bad = unknown = False
    previous = previous_at = None
    chronological_unknown = False
    debit = total = None
    root_at = clock(root.get("updated_at"))
    if root_at is None:
        unknown = True
    # Validate the bounded event coordinates without deserializing NAV.
    # Bound all event detail sizes, including future rows the real producer
    # may load for a native cycle.
    for item in events:
        if time.monotonic() >= deadline:
            unknown = True
            break
        stamp = clock(item["occurred_at"])
        if stamp is None:
            unknown = chronological_unknown = True
            continue
        if type(item["detail_size"]) is not int or item["detail_size"] > MAX_JSON:
            unknown = True
        if stamp > cut:
            continue
        phase = item["to_state"]
        bad |= item["family"] != "FCI" or phase not in GROUP and phase != "REDEEMED"
        if not chronological_unknown:
            bad |= (item["from_state"] != previous or phase not in NEXT.get(previous,())
                    or (previous_at is not None and stamp < previous_at))
        amount = decimal(item["amount"])
        if amount is None:
            unknown = True
            total = None
        elif phase == "SUBSCRIBE_REQUESTED":
            bad |= amount >= 0
            debit = -amount
            total = amount
        else:
            bad |= (amount <= 0 if phase == "REDEEMED" else amount != 0)
            if total is not None:
                total += amount
        previous, previous_at = phase, stamp
    if root_at is not None and root_at <= cut and not chronological_unknown:
        if previous is None:
            unknown = True
        else:
            bad |= root["state"] != previous or root_at != previous_at
            ledger = decimal(root.get("ledger_total"))
            if ledger is None or total is None:
                unknown = True
            else:
                bad |= ledger != total
    if bad:
        return "BLOQUEADO",None,None
    if unknown:
        return "NO_VERIFICADO",None,None
    if previous is None:  # future subscription, not at this cut
        return "OBSERVED",None,None
    if previous == "REDEEMED":
        return "OBSERVED",None,None
    if debit is None or previous not in GROUP:
        return "NO_VERIFICADO",None,None
    return "OBSERVED",GROUP[previous],debit


def reserve(db, cut, deadline):
    amounts = dict.fromkeys(("pending","held","redeeming"), Decimal(0))
    counts = dict.fromkeys(amounts,0)
    result = "OBSERVED"
    # An automatic FCI event with no parent is not safely a completed
    # subscription; it cannot silently disappear from the reserve.
    if db.execute("""SELECT 1 FROM paper_family_lifecycle_events e
        WHERE e.lifecycle_id GLOB ? AND NOT EXISTS
        (SELECT 1 FROM paper_family_lifecycle l WHERE l.lifecycle_id=e.lifecycle_id) LIMIT 1""",
        (PREFIX+"*",)).fetchone() is not None:
        result = "BLOQUEADO"
    selected = candidates(db, cut)
    if len(selected) > MAX_ACTIVE and result != "BLOQUEADO":
        result = "NO_VERIFICADO"
    with localcontext() as ctx:
        ctx.prec = 160
        seen=set()
        for root in selected[:MAX_ACTIVE]:
            if time.monotonic() >= deadline:
                result = "BLOQUEADO" if result == "BLOQUEADO" else "NO_VERIFICADO"
                break
            key=root.get("lifecycle_id")
            if key is not None and key in seen:
                result="BLOQUEADO"
                continue
            seen.add(key)
            try:
                status, group, principal = reserve_cycle(db,root,cut,deadline)
            except FAILURES:
                status,group,principal = "NO_VERIFICADO",None,None
            if status == "BLOQUEADO" or (status == "NO_VERIFICADO" and result == "OBSERVED"):
                result = status
            if group is not None:
                amounts[group] += principal
                counts[group] += 1
        total = sum(amounts.values(),Decimal(0))
    return result, amounts, counts, total


def policy(projection):
    missing = bad = False
    for name, expected in CONFIG.items():
        value = os.environ.get(name)
        if value is None:
            missing = True
        else:
            bad |= value != expected
    for name, expected in CONFIG_NUMERIC.items():
        value = decimal(os.environ.get(name))
        if value is None:
            missing = True
        else:
            bad |= value != expected
    bad |= projection.market_provider not in {"IOL_REST", "NO_VERIFICADO"} and not missing
    return "BLOQUEADO" if bad else "NO_VERIFICADO" if missing or projection.market_provider!="IOL_REST" else "OBSERVED"


def baseline(db, cut):
    day = cut.astimezone(TZ).date().isoformat()
    data = rows(db, """SELECT day,baseline_equity,limit_pct,loss_budget,evaluated_at,state
        FROM paper_daily_risk WHERE currency='ARS' AND day=? LIMIT 2""",(day,))
    if len(data)!=1:
        return "NO_VERIFICADO",None
    row = data[0]
    base,hard,loss = (decimal(row[k]) for k in ("baseline_equity","limit_pct","loss_budget"))
    if None not in (base,hard,loss):
        with localcontext() as ctx:
            ctx.prec=160
            if not (base>0 and 0<hard<=100 and loss==base*hard/100):
                return "BLOQUEADO",None
    stamp = clock(row["evaluated_at"])
    if (None in (base,hard,loss) or stamp is None or stamp>cut
            or stamp.astimezone(TZ).date().isoformat()!=day
            or round((cut-stamp).total_seconds(),1)>FRESH_SECONDS
            or row["state"] not in {"READY","LATCHED"}):
        return "NO_VERIFICADO",None
    with localcontext() as ctx:
        ctx.prec=160
        budget=base*CONFIG_NUMERIC["PAPER_DAILY_SOFT_STOP_PCT"]/100
        ceiling=budget*CONFIG_NUMERIC["PAPER_FCI_MAX_BUDGET_SHARE"]
    return "OBSERVED",(base,row["evaluated_at"],budget,ceiling)


def compare_reserve(actual, amounts, counts, total, cut):
    if type(actual) is not dict or not actual:
        return "NO_VERIFICADO"
    if (type(actual.get("count")) is not int or actual["count"]!=sum(counts.values())
            or actual.get("currency")!="ARS" or actual.get("cut")!=cut.isoformat()
            or any(decimal(actual.get(k),comparison=True)!=amounts[k] for k in amounts)
            or decimal(actual.get("principal"),comparison=True)!=total):
        return "MISMATCH"
    return "MATCHED"


def compare_budget(actual, facts, total):
    if type(actual) is not dict or not actual:
        return "NO_VERIFICADO"
    base, stamp, budget, ceiling=facts
    # Exact cap arithmetic above. Percent display may be a nonterminating
    # decimal; compare using the same runtime Decimal context, not float.
    fraction=Decimal(100)*total/budget
    expected={"baseline":base,"soft":Decimal(2),"budget":budget,
              "fraction":fraction,"maximum":Decimal(50),"ceiling":ceiling}
    if actual.get("evaluated")!=stamp or any(decimal(actual.get(k),comparison=True)!=v for k,v in expected.items()):
        return "MISMATCH"
    return "MATCHED"


def audit_fci_budget(projection, *, deadline=None, _display=None):
    """Public receipt unchanged; optional private render handoff, never exported.

    The same validated producer fields are reused for display parity. No second
    budget or reserve calculation accepts a different cut or policy.
    """
    from rc6_trader_dashboard import views_risk
    result=proof()
    if _display is not None:
        _display.clear()
    reserve_display=budget_display=None
    db,cut=projection.store.connection,projection.now
    deadline = time.monotonic()+5.0 if deadline is None else deadline
    if db is None or cut.tzinfo is None:
        return result
    try:
        result["query_only"] = db.execute("PRAGMA query_only").fetchone()[0]==1
        result["snapshot_transaction"] = bool(result["query_only"] and db.in_transaction)
        if not result["snapshot_transaction"] or time.monotonic()>=deadline:
            return result
    except FAILURES:
        return result
    amounts=counts=total=facts=None
    try:
        result["reserve_source_state"],amounts,counts,total=reserve(db,cut,deadline)
        if result["reserve_source_state"]=="OBSERVED":
            result["active_counts"]=counts
    except FAILURES:
        pass
    try:
        result["policy_state"]=policy(projection)
        if time.monotonic()<deadline:
            result["baseline_state"],facts=baseline(db,cut)
    except FAILURES:
        pass
    if total is not None and facts is not None and result["policy_state"]=="OBSERVED":
        ceiling=facts[3]
        if total>ceiling:
            result["ceiling_state"] = ("OVER_CEILING" if result["reserve_source_state"]=="OBSERVED"
                                       else "OVER_CEILING_LOWER_BOUND")
        elif result["reserve_source_state"]=="OBSERVED":
            result["ceiling_state"]="AT_CEILING" if total==ceiling else "BELOW_CEILING"
    # Use the actual same-cut producer. A failed/unknown producer cannot
    # erase a separately measured over-ceiling or source contradiction.
    if result["reserve_source_state"]=="OBSERVED" and time.monotonic()<deadline and db.in_transaction:
        errors=len(projection.store.errors)
        published_principal=None
        try:
            actual=views_risk._reserved_funds(projection)
            if len(projection.store.errors)==errors and db.in_transaction:
                result["reserve_projection_state"]=compare_reserve(actual,amounts,counts,total,cut)
                if type(actual) is dict and decimal(actual.get("principal"),comparison=True) is not None:
                    published_principal=actual["principal"]
                if _display is not None and result["reserve_projection_state"]=="MATCHED":
                    # Preserve the verified numeric representation (including
                    # decimal scale) used by the renderer's exact_cash fields.
                    reserve_display={"currency":"ARS","cut":actual["cut"],"count":actual["count"],
                        **{key:decimal(actual[key],comparison=True) for key in ("principal","pending","held","redeeming")}}
        except FAILURES:
            pass
        if (facts is not None and published_principal is not None and result["policy_state"]=="OBSERVED"
                and time.monotonic()<deadline and db.in_transaction):
            errors=len(projection.store.errors)
            try:
                # Match the real UI path: fund_budget consumes the producer
                # principal, while the expected fraction uses raw SQL total.
                actual=views_risk._fund_budget(projection,published_principal)
                if len(projection.store.errors)==errors and db.in_transaction:
                    result["budget_projection_state"]=compare_budget(actual,facts,total)
                    if _display is not None and result["budget_projection_state"]=="MATCHED":
                        budget_display={"evaluated":actual["evaluated"],**{key:decimal(actual[key],comparison=True)
                            for key in ("baseline","soft","budget","fraction","maximum","ceiling")}}
            except FAILURES:
                pass
    try:
        result["snapshot_transaction"]=bool(db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1)
    except FAILURES:
        result["snapshot_transaction"]=False
    if not result["snapshot_transaction"]:
        # Only already measured independent RED survives loss of the cut.
        for key in ("reserve_source_state","policy_state","baseline_state"):
            if result[key]=="OBSERVED":
                result[key]="NO_VERIFICADO"
        result["reserve_projection_state"]=result["budget_projection_state"]="NO_VERIFICADO"
        result["active_counts"]=None
        result["ceiling_state"]=("OVER_CEILING_LOWER_BOUND" if result["ceiling_state"] in
                {"OVER_CEILING","OVER_CEILING_LOWER_BOUND"} else "NO_VERIFICADO")
    result["state"]=state(result)
    if (_display is not None and result["snapshot_transaction"] and time.monotonic()<deadline
            and reserve_display is not None and budget_display is not None
            and result["reserve_source_state"]==result["policy_state"]==result["baseline_state"]=="OBSERVED"
            and result["reserve_projection_state"]==result["budget_projection_state"]=="MATCHED"):
        _display.update(reserve_display,**budget_display)
    return result


def acceptable_fci_budget(result):
    """Accept exact bounded OBSERVED/NO_VERIFICADO proof, never a financial RED."""
    if (type(result) is not dict or set(result)!=set(proof()) or result.get("schema")!=SCHEMA
            or result.get("scope")!=SCOPE or result.get("state") not in ("OBSERVED","NO_VERIFICADO")
            or type(result.get("provider_requests")) is not int or result["provider_requests"]!=0
            or result.get("admission_authority") is not False
            or type(result.get("query_only")) is not bool or type(result.get("snapshot_transaction")) is not bool
            or (result["snapshot_transaction"] and not result["query_only"])
            or any(type(result.get(k)) is not str or result[k] not in STATES for k in ("reserve_source_state","policy_state","baseline_state"))
            or any(type(result.get(k)) is not str or result[k] not in COMPARE_STATES for k in ("reserve_projection_state","budget_projection_state"))
            or type(result.get("ceiling_state")) is not str or result["ceiling_state"] not in CEILING_STATES):
        return False
    counts=result["active_counts"]
    source=result["reserve_source_state"]=="OBSERVED"
    policy_known=result["policy_state"]=="OBSERVED" and result["baseline_state"]=="OBSERVED"
    if source:
        if (type(counts) is not dict or set(counts)!={"pending","held","redeeming"}
                or any(type(v) is not int or v<0 for v in counts.values()) or sum(counts.values())>MAX_ACTIVE):
            return False
    elif counts is not None:
        return False
    if source and sum(counts.values())==0 and result["ceiling_state"]=="AT_CEILING":
        return False
    if (result["reserve_projection_state"]=="MATCHED" and not source
            or result["budget_projection_state"]=="MATCHED" and not(source and policy_known)
            or (result["ceiling_state"] in {"BELOW_CEILING","AT_CEILING"}) != (source and policy_known)):
        return False
    if not (result["query_only"] and result["snapshot_transaction"]) and (
            source or result["policy_state"]=="OBSERVED" or result["baseline_state"]=="OBSERVED"
            or result["reserve_projection_state"]=="MATCHED"
            or result["budget_projection_state"]=="MATCHED"):
        return False
    return state(result)==result["state"]

"""Bounded native FCI SQL arithmetic vs the dashboard's lifecycle producer.

Only reads one already-open query-only transaction. No market requests, no
state advancement, no raw ledger values/identifiers in the receipt. A known
contradiction dominates missing or stale data. This is not full FCI coverage
or browser-to-SQL same-cut evidence.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext, ROUND_DOWN, ROUND_HALF_UP
import json
import sqlite3
import time
from zoneinfo import ZoneInfo

SCHEMA = "rc6.trader-fci-source-sql.v1"
PAGE = 10
MAX_EVENTS = 256
MAX_JSON = 32768
TZ = ZoneInfo("America/Argentina/Buenos_Aires")
NATIVE = "rc6.fci.native-paper-entry.v2"
EVENT = "rc6.fci.native-paper-event.v2"
NEXT = {None: {"SUBSCRIBE_REQUESTED"}, "SUBSCRIBE_REQUESTED": {"PENDING"},
        "PENDING": {"NAV_APPLIED"}, "NAV_APPLIED": {"SETTLED"},
        "SETTLED": {"NAV_MARKED", "REDEEM_REQUESTED"},
        "NAV_MARKED": {"NAV_MARKED", "REDEEM_REQUESTED"}, "REDEEM_REQUESTED": {"REDEEMED"}}
MARK_STATES = {"NAV_APPLIED", "SETTLED", "NAV_MARKED", "REDEEMED"}


def utc(value):
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return d.astimezone(timezone.utc) if d.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def unique_pairs(pairs):
    obj = {}
    for k,v in pairs:
        if k in obj:
            raise ValueError("DUPLICATE")
        obj[k] = v
    return obj


class Review:
    def __init__(self):
        self.blocked = False
        self.unknown = False

    def check(self, condition):
        if not condition:
            self.blocked = True

    def need(self, condition):
        if not condition:
            self.unknown = True

    def decimal(self, value):
        try:
            text = str(value)
            if type(value) is bool or value is None or len(text) > 80:
                raise ValueError
            d = Decimal(text)
            if (not d.is_finite() or len(d.as_tuple().digits) > 64
                    or not -23 <= d.as_tuple().exponent <= 20 or not -23 <= d.adjusted() <= 20):
                raise ValueError
            return d
        except (InvalidOperation, ValueError, TypeError, OverflowError):
            self.unknown = True
            return None

    def obj(self, raw):
        try:
            if type(raw) is not str or len(raw.encode()) > MAX_JSON:
                raise ValueError
            value = json.loads(raw, object_pairs_hook=unique_pairs)
            if type(value) is not dict:
                raise ValueError
            return value
        except (ValueError, TypeError, RecursionError):
            self.unknown = True
            return {}

    def flag(self, value, expected):
        if value is None:
            self.unknown = True
        else:
            self.check(type(value) is type(expected) and value == expected)

    @property
    def state(self):
        return "BLOQUEADO" if self.blocked else "NO_VERIFICADO" if self.unknown else "OBSERVED"


def _mark(r, detail, occurred, state):
    mark = detail.get("mark")
    if state not in MARK_STATES:
        if mark is not None:
            r.check(False)
        return None
    if not isinstance(mark, dict):
        r.need(False)
        return None
    price = r.decimal(mark.get("nav"))
    if price is not None:
        r.check(price > 0)
    native, known = utc(mark.get("provider_bar_at")), utc(mark.get("known_at"))
    r.need(native is not None and known is not None and occurred is not None)
    if native is not None and known is not None:
        r.check(native <= known)
        if mark.get("valuation_date") is None:r.need(False)
        else:r.check(mark["valuation_date"]==native.astimezone(TZ).date().isoformat())
        if occurred is not None:
            r.check(known <= occurred)
    if "conflict_known_at" in mark:
        r.check(False)
    return price


def cycle(db, root, cut, validator, deadline):
    r=Review()
    sid=root.get("lifecycle_id")
    if type(sid) is not str or not sid:
        return "BLOQUEADO" if r.blocked else "NO_VERIFICADO"
    cursor=db.execute("""SELECT event_id,family,from_state,to_state,amount,occurred_at,
        CASE WHEN length(CAST(detail_json AS BLOB))<=? THEN detail_json END AS detail_json
        FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT ?""",
        (MAX_JSON,sid,MAX_EVENTS+1))
    rows=[dict(x) for x in cursor]
    if not rows:
        return "NO_VERIFICADO"
    # Legacy SUBSCRIBE and other FCI schemas remain in the page denominator.
    # Scope is proven only by the persisted native opening, never a root ID.
    opening=r.obj(rows[0].get("detail_json")).get("fci_entry_v1")
    if not isinstance(opening,dict) or opening.get("schema")!=NATIVE:
        return "NO_VERIFICADO"
    r.flag(root.get("currency"),"ARS")
    if len(rows)>MAX_EVENTS:
        return "BLOQUEADO" if r.blocked else "NO_VERIFICADO"
    actual, prior, previous_time, amounts, details, marks = None, None, None, [], [], []
    for i,row in enumerate(rows):
        if time.monotonic() >= deadline:return "BLOQUEADO" if r.blocked else "NO_VERIFICADO"
        st=row.get("to_state")
        r.flag(row.get("family"),"FCI")
        r.check(row.get("from_state")==prior and st in NEXT.get(prior,()))
        stamp=utc(row.get("occurred_at"))
        r.need(stamp is not None)
        if stamp is not None:
            r.check(stamp<=cut and (previous_time is None or stamp>=previous_time))
            previous_time=stamp
        amount=r.decimal(row.get("amount")); amounts.append(amount)
        if amount is not None:
            r.check(amount<0 if not i else amount>0 if st=="REDEEMED" else amount==0)
        detail=r.obj(row.get("detail_json")); details.append(detail)
        if i:
            r.need(bool(detail))
            for key,expected in (("schema",EVENT),("paper_only",True),("execution","SIMULATION"),
                                 ("source","LOCAL_PAPER_MODEL_NOT_BROKER_RECEIPT"),("real_routes_used",[])):
                r.flag(detail.get(key),expected)
            marks.append(_mark(r,detail,stamp,st))
        else:
            marks.append(None)
        prior=actual=st
    r.flag(root.get("state"),actual)
    root_time=utc(root.get("updated_at"))
    r.need(root_time is not None and previous_time is not None)
    if root_time is not None and previous_time is not None:
        r.check(root_time==previous_time)
    total=r.decimal(root.get("ledger_total"))
    with localcontext() as ctx:
        ctx.prec=160
        if None not in amounts and total is not None:
            r.check(sum(amounts,Decimal(0))==total)
        entry=details[0].get("fci_entry_v1")
        if not isinstance(entry,dict):
            r.need(False); entry={}
        for k,expected in (("schema",NATIVE),("market","BCBA"),
                           ("currency","ARS"),("real_routes_used",[])):
            r.flag(entry.get(k),expected)
        if entry.get("symbol") is None or root.get("instrument") is None:
            r.need(False)
        else:
            r.check(entry["symbol"]==root["instrument"])
        policy=entry.get("paper_policy")
        if not isinstance(policy,dict):
            r.need(False);policy={}
        r.flag(policy.get("schema"),"rc6.fci.native-paper-policy.v2")
        r.flag(policy.get("paper_only"),True)
        fee=r.decimal(policy.get("subscription_fee_ars")); red_fee=r.decimal(policy.get("redemption_fee_ars"))
        incr=r.decimal(policy.get("unit_increment"))
        if fee is not None:r.check(fee>=0)
        if red_fee is not None:r.check(red_fee>=0)
        if incr is not None:r.check(incr>0 and incr==Decimal("0.0000001"))
        paid=-amounts[0] if amounts[0] is not None else None
        units=residual=last_mark=realized=None
        application_mark=None
        request_day=None
        opening_at=utc(rows[0]["occurred_at"])
        for i,row in enumerate(rows[1:],1):
            if time.monotonic() >= deadline:return "BLOQUEADO" if r.blocked else "NO_VERIFICADO"
            st=row["to_state"]; detail=details[i]; price=marks[i]
            if st in MARK_STATES and price is not None:
                last_mark=price
            if st in ("NAV_APPLIED","SETTLED") and isinstance(detail.get("mark"),dict) and opening_at is not None:
                r.flag(detail["mark"].get("valuation_date"),opening_at.astimezone(TZ).date().isoformat())
            if st=="NAV_APPLIED" and isinstance(detail.get("mark"),dict):
                application_mark=detail["mark"]
            if st=="SETTLED":
                if application_mark is not None and isinstance(detail.get("mark"),dict):
                    r.check(detail["mark"]==application_mark)
                else:r.need(False)
                units=r.decimal(detail.get("units")); residual=r.decimal(detail.get("residual_cash_ars"))
                allocated_fee=r.decimal(detail.get("subscription_fee_ars"))
                if units is not None:r.check(units>0)
                if residual is not None:r.check(residual>=0)
                if allocated_fee is not None and fee is not None:r.check(allocated_fee==fee)
                if None not in (paid,fee,price,incr,units,residual) and price>0 and incr>0 and incr==Decimal("0.0000001"):
                    expected=((paid-fee)/price).quantize(incr,rounding=ROUND_DOWN)
                    r.check(units==expected and residual==paid-fee-units*price)
            if st in ("REDEEM_REQUESTED","REDEEMED"):
                event_units=r.decimal(detail.get("units"))
                if units is not None and event_units is not None:r.check(units==event_units)
                else:r.need(False)
            if st=="REDEEM_REQUESTED":
                request_time=utc(row.get("occurred_at"))
                if request_time is None:r.need(False)
                else:request_day=request_time.astimezone(TZ).date().isoformat()
            if st=="REDEEMED":
                if isinstance(detail.get("mark"),dict) and request_day is not None:
                    r.flag(detail["mark"].get("valuation_date"),request_day)
                else:r.need(False)
                event_fee=r.decimal(detail.get("redemption_fee_ars"))
                rounding=r.decimal(detail.get("rounding_cash_ars"))
                if event_fee is not None and red_fee is not None:r.check(event_fee==red_fee)
                if None not in (units,residual,price,red_fee,amounts[i],rounding):
                    base=units*price+residual-red_fee
                    expect=base.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
                    r.check(amounts[i]==expect and rounding==expect-base)
                    if paid is not None:realized=expect-paid
        if actual in ("SETTLED","NAV_MARKED","REDEEM_REQUESTED","REDEEMED"):
            value=units*last_mark+residual if None not in (units,last_mark,residual) else None
            r.need(value is not None)
        else:
            value=paid
        # Actual dashboard lifecycle producer, independently compared against
        # the source arithmetic; a producer read error stays unknown.
        if not r.blocked and time.monotonic() < deadline and all(type(row.get("detail_json")) is str and detail
                                 for row,detail in zip(rows,details)):
            try:
                projected=validator(db,sid,cut)
                if time.monotonic() >= deadline:r.need(False)
                if type(projected) is not dict:
                    r.need(False)
                else:
                    r.flag(projected.get("state"),actual)
                    for expected,key in ((paid,"paid"),(value,"value"),(realized,"realized")):
                        got=projected.get(key)
                        if expected is not None:
                            number=r.decimal(got)
                            if number is not None:r.check(number==expected)
                        elif key=="realized" and actual!="REDEEMED":
                            r.check(got is None)
                        else:r.need(False)
            except (ArithmeticError,KeyError,TypeError,ValueError,OSError,sqlite3.Error):
                r.need(False)
        elif not r.blocked:
            r.need(False)
    return r.state


def _empty():
    return {"total":None,"sampled":0,"matched":0,"blocked":0,"unknown":0}


def audit_fci_source(db,cut,*,validator=None,deadline=None):
    result={"schema":SCHEMA,"state":"NO_VERIFICADO","full_fci_ledger_state":"NO_VERIFICADO",
            "snapshot_transaction":False,"active":_empty(),"redeemed":_empty()}
    if cut.tzinfo is None:
        return result
    deadline = time.monotonic()+5.0 if deadline is None else deadline
    if validator is None:
        from rc6_fund_paper_runtime import validate_native_lifecycle
        validator=validate_native_lifecycle
    try:
        if not db.in_transaction or db.execute("PRAGMA query_only").fetchone()[0]!=1:
            return result
        result["snapshot_transaction"]=True
        # Same visible page coordinates as the dashboard, independent bounded
        # SELECT and no call into its rendered HTML. Malformed root clocks
        # prevent whole-page observation rather than silently disappearing.
        malformed=db.execute("""SELECT COUNT(*) FROM paper_family_lifecycle
            WHERE family='FCI' AND (utc_clock(updated_at) IS NULL OR state IS NULL)""").fetchone()[0]
        for key,op in (("active","<>"),("redeemed","=")):
            if time.monotonic() >= deadline:break
            page=result[key]
            try:
                where=f"family='FCI' AND state{op}'REDEEMED' AND utc_clock(updated_at)<=utc_clock(?)"
                args=(cut.isoformat(),)
                page["total"]=db.execute(f"SELECT COUNT(*) FROM paper_family_lifecycle WHERE {where}",args).fetchone()[0]
                roots=list(db.execute(f"""SELECT lifecycle_id,instrument,currency,state,updated_at,ledger_total
                  FROM paper_family_lifecycle WHERE {where} ORDER BY utc_clock(updated_at) DESC,lifecycle_id LIMIT 10""",args))
                for root in roots:
                    if not db.in_transaction or time.monotonic() >= deadline:break
                    page["sampled"]+=1
                    try:state=cycle(db,dict(root),cut,validator,deadline)
                    except (ArithmeticError,KeyError,TypeError,ValueError,OSError,sqlite3.Error):state="NO_VERIFICADO"
                    page[{"OBSERVED":"matched","BLOQUEADO":"blocked","NO_VERIFICADO":"unknown"}[state]]+=1
            except sqlite3.Error:
                pass
        pages=[result["active"],result["redeemed"]]
        if any(p["blocked"] for p in pages):
            result["state"]="BLOQUEADO"
        # Clear the previous snapshot assertion before the final potentially
        # failing query; do not erase a contradiction already measured.
        result["snapshot_transaction"]=False
        result["snapshot_transaction"]=bool(db.in_transaction and db.execute("PRAGMA query_only").fetchone()[0]==1)
        if result["state"]!="BLOQUEADO" and result["snapshot_transaction"] and not malformed and all(
                type(p["total"]) is int and p["sampled"]==min(p["total"],PAGE) and p["matched"]==p["sampled"] for p in pages):
            result["state"]="OBSERVED"
    except (sqlite3.Error,TypeError,ValueError):
        result["snapshot_transaction"]=False
        if any(result[key]["blocked"] for key in ("active","redeemed")):
            result["state"]="BLOQUEADO"
    return result


def acceptable_fci_source(proof):
    """Accept only bounded observations or explicit unknown, not known RED."""
    if (type(proof) is not dict or set(proof)!={"schema","state","full_fci_ledger_state","snapshot_transaction","active","redeemed"}
            or proof["schema"]!=SCHEMA or proof["state"] not in ("OBSERVED","NO_VERIFICADO")
            or proof["full_fci_ledger_state"]!="NO_VERIFICADO" or type(proof["snapshot_transaction"]) is not bool):
        return False
    complete=True
    for key in ("active","redeemed"):
        p=proof[key]
        if (type(p) is not dict or set(p)!=set(_empty())
                or (p["total"] is not None and (type(p["total"]) is not int or p["total"]<0))
                or any(type(p[k]) is not int or p[k]<0 for k in ("sampled","matched","blocked","unknown"))
                or p["blocked"] or p["sampled"]!=p["matched"]+p["unknown"] or p["sampled"]>PAGE
                or p["total"] is not None and p["sampled"]>p["total"]):
            return False
        complete &= p["total"] is not None and p["sampled"]==min(p["total"],PAGE) and p["matched"]==p["sampled"]
        if p["sampled"] and not proof["snapshot_transaction"]:return False
    return proof["state"]!="OBSERVED" or (complete and proof["snapshot_transaction"])

"""Read-only census of exact catalog identities and independent IOL clocks.

AVAILABLE/can_simulate is the persisted candidate projection, never an
operational entry approval. No provider requests, private values or writes.
The caller owns the single SQLite read transaction and its query budget.
"""
from datetime import datetime, timezone
import json
import re
import sqlite3
import time

from bs_instrument_contracts import FAMILIES
from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
from rc6_iol_catalog_receipt import KEY, clocks
from rc6_iol_intraday import FRESH_SECONDS
from rc6_iol_reference_inventory import IOL_CATALOG_UNAMBIGUOUS

SCHEMA = "rc6.family-source-readiness.v1"
SCOPE = "CANONICAL_EXACT_CATALOG_CENSUS_AND_PERSISTED_IOL_CLOCKS"
MAX_ROWS = 25000
MAX_JSON = 4096
MISSING = "NO_VERIFICADO"
IOL_STATES = ("FRESH", "STALE", "BLOCKED", MISSING)
MARKET_STATES = ("FRESH", "STALE", MISSING)
REASONS = frozenset({"IDENTITY_INCOMPLETE", "PPI_FRESHNESS_STALE", "CATALOG_STATUS_BLOCKED",
    "CAPABILITY_NOT_READY", "PPI_PRIMARY_IDENTITY_NOT_VERIFIED", "PPI_SETTLEMENT_NOT_PROVIDER_ATTESTED",
    "PPI_FULL_KEY_NOT_PROVIDER_ATTESTED", "OPTION_IOL_SERIES_CONTRACT_UNVERIFIED",
    "RETRY_IDENTITY_AMBIGUOUS", "OTHER_REDACTED"})
UNKNOWN_REASONS = frozenset({"FAMILY_SOURCE_SNAPSHOT_UNVERIFIED", "FAMILY_SOURCE_QUERY_UNAVAILABLE",
    "FAMILY_SOURCE_ROW_LIMIT", "FAMILY_SOURCE_QUERY_BUDGET", "FAMILY_SOURCE_IDENTITY_UNVERIFIED"})


class Unavailable(ValueError):
    pass


def _clock(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.utcoffset() is not None else None
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def _fresh(stamp, now, ttl):
    if stamp is None or stamp > now:
        return MISSING
    return "FRESH" if (now-stamp).total_seconds() <= ttl else "STALE"


def _check_budget(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise Unavailable("FAMILY_SOURCE_QUERY_BUDGET")


def _query(db, sql, deadline):
    _check_budget(deadline)
    result=[]
    for row in db.execute(sql, (MAX_ROWS+1,)):
        _check_budget(deadline)
        if len(result) == MAX_ROWS:
            raise Unavailable("FAMILY_SOURCE_ROW_LIMIT")
        result.append(dict(row))
    return result


def _index(rows):
    unique = {}
    duplicates = 0
    for row in rows:
        key=tuple(row[k] for k in KEY)
        if not all(type(v) is str and len(v) <= 256 for v in key):
            raise Unavailable("FAMILY_SOURCE_IDENTITY_UNVERIFIED")
        if key in unique:
            duplicates += 1
            unique[key] = None
        else:
            unique[key] = row
    return unique, duplicates


def _key_complete(key):
    return all(value.strip() and value == value.strip() and
               value.upper() not in ("UNKNOWN", "NO_VERIFICADO", "N/A") for value in key)


def _reason(detail):
    if isinstance(detail, str) and len(detail) <= 512:
        for part in detail.split(";"):
            if part.strip() in REASONS:
                return part.strip()
            if part.startswith("CATALOG_STATUS:"):
                return "CATALOG_STATUS_BLOCKED"
            if part.startswith("CAPABILITY:"):
                return "CAPABILITY_NOT_READY"
    return "OTHER_REDACTED"


def _catalog_state(key, catalog, candidate, complete, cut):
    if not _key_complete(key):
        return "catalog_blocked", "IDENTITY_INCOMPLETE"
    if catalog is None:
        return "catalog_unknown", None
    origin = _clock(catalog["last_seen_at"])
    freshness = _fresh(origin, cut, PAPER_PPI_IDENTITY_LKG_SECONDS)
    if freshness == "STALE":
        return "catalog_blocked", "PPI_FRESHNESS_STALE"
    if not isinstance(catalog["status"],str) or not catalog["status"]:
        return "catalog_unknown", None
    if catalog["status"] != "AVAILABLE":
        return "catalog_blocked", "CATALOG_STATUS_BLOCKED"
    if not isinstance(catalog["capability"],str) or not catalog["capability"]:
        return "catalog_unknown", None
    if not catalog["capability"].startswith("READY_PAPER_"):
        return "catalog_blocked", "CAPABILITY_NOT_READY"
    if freshness == MISSING or not complete or candidate is None:
        return "catalog_unknown", None
    flag, state = candidate["can_simulate"], candidate["status"]
    if type(flag) is not int or flag not in (0, 1) or type(state) is not str:
        return "catalog_unknown", None
    if flag == 1 and state == "AVAILABLE":
        # An identity can keep the same five-key while its origin advances.
        # Never attach a prior positive candidate decision to a newer ficha.
        evaluated = _clock(candidate["checked_at"])
        if evaluated is None or not origin <= evaluated <= cut:
            return "catalog_unknown", None
        return "catalog_eligible", None
    if flag == 0:
        return "catalog_blocked", _reason(candidate["detail"])
    return "catalog_unknown", None


def _iol_identity(key, catalog, row, now):
    if not _key_complete(key) or not catalog or not row:
        return MISSING
    rejected = row["rejected_at"]
    asset = _clock(row["asset_received_at"])
    if rejected:
        rejection = _clock(rejected)
        if rejection is None or rejection > now:
            return MISSING
        if asset is None or asset <= rejection:
            return "BLOCKED"
    witness = clocks(row, now)
    origin = _clock(catalog["last_seen_at"])
    if not witness or origin is None or origin > now or witness[0] < origin:
        return MISSING
    return _fresh(witness[0], now, PAPER_PPI_IDENTITY_LKG_SECONDS)


def _market_clock(key, row, now):
    # Persisted native scanner trade receipt and book clock only. This is NOT
    # a bid/ask, executable depth, price, NAV or admission certificate.
    if not _key_complete(key) or not row or row["last_kind"] != "TRADE":
        return MISSING
    observed, trade, book = map(_clock, (row["observed_at"],row["trade_at"],row["book_at"]))
    try:
        raw=row["trade_receipt"]
        if not isinstance(raw,str) or len(raw.encode())>MAX_JSON:
            return MISSING
        event=json.loads(raw)
        received=_clock(event.get("received_at")) if isinstance(event,dict) else None
        if (not all((observed,trade,book,received)) or not trade <= received <= observed <= now
                or book > observed or event.get("identity") != list(key)
                or _clock(event.get("trade_at")) != trade
                or not isinstance(event.get("gateway_generation"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", event["gateway_generation"])):
            return MISSING
    except (ValueError,TypeError,RecursionError):
        return MISSING
    return _fresh(min(trade,book,observed),now,FRESH_SECONDS)


def _empty_family():
    return {"catalog_identities":0, "candidate_identities":0, "candidate_orphans":0,
            "catalog_eligible":0, "catalog_blocked":0, "catalog_unknown":0,
            "blocked_reasons":{}, "iol_identity":dict.fromkeys(IOL_STATES,0),
            "iol_market_clocks":dict.fromkeys(MARKET_STATES,0),
            "eligible_with_fresh_iol_identity":0, "eligible_with_fresh_iol_market_clocks":0}


def audit_family_readiness(db, now, *, deadline=None):
    base={"schema":SCHEMA,"scope":SCOPE,"state":MISSING,"snapshot_transaction":False,
          "runtime_entry_authority":False,"full_runtime_readiness_state":MISSING}
    try:
        if now.utcoffset() is None or not db.in_transaction or db.execute("PRAGMA query_only").fetchone()[0]!=1:
            raise Unavailable("FAMILY_SOURCE_SNAPSHOT_UNVERIFIED")
        base["snapshot_transaction"]=True
        catalog, cduplicates=_index(_query(db, """SELECT ticker,instrument_type,market,currency,settlement,
             status,capability,last_seen_at FROM financial_instrument_catalog LIMIT ?""", deadline))
        candidate, rduplicates=_index(_query(db, """SELECT ticker,instrument_type,market,currency,settlement,
             can_simulate,status,CASE WHEN length(detail)<=512 THEN detail END detail,checked_at
             FROM candidate_identity_v2 LIMIT ?""", deadline))
        try:
            marker=list(db.execute("SELECT id,state,checked_at FROM candidate_refresh_state LIMIT 2"))
        except sqlite3.Error:
            marker=[]
        generation = (_clock(marker[0]["checked_at"]) if len(marker)==1 and
                      marker[0]["id"]==1 and marker[0]["state"]=="COMPLETE" else None)
        complete=bool(generation and generation<=now and not cduplicates and not rduplicates
                      and set(catalog)==set(candidate)
                      and all(row and _clock(row["checked_at"])==generation for row in candidate.values()))
        # Use the same source's authoritative unambiguous receipt predicate.
        # Missing optional tables do not erase the physical catalog census.
        identity_read=True
        try:
            identity,_=_index(_query(db, f"""SELECT ticker,instrument_type,market,currency,settlement,
                 asset_received_at,settlement_received_at,asset_sha256,settlement_sha256,rejected_at
                 FROM iol_catalog_receipts i WHERE {IOL_CATALOG_UNAMBIGUOUS} LIMIT ?""", deadline))
        except sqlite3.Error:
            identity={};identity_read=False
        market_read=True
        try:
            # Require the existing exact-key index. Read the latest persisted
            # IOL row for each catalog key; never scan a history fallback.
            index=[r[2] for r in db.execute("PRAGMA index_info(idx_snapshot_identity)")]
            if index != ["symbol","asset_class","settlement","currency","market","id"]:
                raise sqlite3.OperationalError("index unavailable")
            market,_=_index(_query(db, """SELECT c.ticker,c.instrument_type,c.market,c.currency,c.settlement,
                m.observed_at,m.trade_at,m.book_at,m.last_kind,
                CASE WHEN length(CAST(m.iol_trade_evidence AS BLOB))<=4096 THEN m.iol_trade_evidence END trade_receipt
                FROM financial_instrument_catalog c JOIN market_snapshots m ON m.id=(
                  SELECT x.id FROM market_snapshots x INDEXED BY idx_snapshot_identity
                  WHERE x.symbol=c.ticker AND x.asset_class=c.instrument_type AND x.market=c.market
                  AND x.currency=c.currency AND x.settlement=c.settlement
                  AND x.source='PRODUCTION_PAPER' AND x.metadata_source='IOL_REST'
                  ORDER BY x.id DESC LIMIT 1) LIMIT ?""",deadline))
        except sqlite3.Error:
            market={};market_read=False
        groups={f:_empty_family() for f in sorted(FAMILIES)}
        for key,row in candidate.items():
            _check_budget(deadline)
            if key[1] in groups:
                family=groups[key[1]]
                family["candidate_identities"]+=1
                family["candidate_orphans"]+=int(key not in catalog)
        for key,row in catalog.items():
            _check_budget(deadline)
            if key[1] not in groups:
                continue
            family=groups[key[1]]
            family["catalog_identities"]+=1
            kind,reason=_catalog_state(key,row,candidate.get(key),complete,now)
            family[kind]+=1
            if reason:
                family["blocked_reasons"][reason]=family["blocked_reasons"].get(reason,0)+1
            iol=_iol_identity(key,row,identity.get(key),now)
            quote=_market_clock(key,market.get(key),now)
            family["iol_identity"][iol]+=1
            family["iol_market_clocks"][quote]+=1
            if kind=="catalog_eligible":
                family["eligible_with_fresh_iol_identity"]+=int(iol=="FRESH")
                family["eligible_with_fresh_iol_market_clocks"]+=int(quote=="FRESH")
        if not db.in_transaction or db.execute("PRAGMA query_only").fetchone()[0]!=1:
            raise Unavailable("FAMILY_SOURCE_SNAPSHOT_UNVERIFIED")
        _check_budget(deadline)
        # OBSERVED certifies denominator and candidate partition only. IOL
        # clocks, including missing/stale observations, remain separately typed.
        observed=complete and all(not f["catalog_unknown"] for f in groups.values())
        return {**base,"state":"OBSERVED" if observed else MISSING, "generation_complete":complete,
                "catalog_rows":len(catalog)+cduplicates,"candidate_rows":len(candidate)+rduplicates,
                "catalog_duplicate_rows":cduplicates,"candidate_duplicate_rows":rduplicates,
                "outside_canonical_catalog_identities":sum(key[1] not in FAMILIES for key in catalog),
                "outside_canonical_candidate_identities":sum(key[1] not in FAMILIES for key in candidate),
                "iol_identity_read":identity_read,"iol_market_clock_read":market_read,"families":groups}
    except Unavailable as exc:
        return {**base,"snapshot_transaction":False,"reason":str(exc)}
    except (sqlite3.Error,KeyError,TypeError,ValueError,OverflowError):
        return {**base,"snapshot_transaction":False,"reason":"FAMILY_SOURCE_QUERY_UNAVAILABLE"}


def _count(value):
    return type(value) is int and value>=0


def _partition(value, keys, total):
    return (type(value) is dict and set(value)==set(keys) and all(_count(n) for n in value.values())
            and sum(value.values())==total)


def acceptable_family_readiness(proof):
    """Strict aggregate contract; never accept an asserted runtime-ready count."""
    base={"schema","scope","state","snapshot_transaction","runtime_entry_authority","full_runtime_readiness_state"}
    numeric={"catalog_rows","candidate_rows","catalog_duplicate_rows","candidate_duplicate_rows",
             "outside_canonical_catalog_identities","outside_canonical_candidate_identities"}
    if (type(proof) is not dict or set(proof)!=base|numeric|{"families","generation_complete","iol_identity_read","iol_market_clock_read"}
            or proof["schema"]!=SCHEMA or proof["scope"]!=SCOPE or proof["state"] not in ("OBSERVED",MISSING)
            or proof["runtime_entry_authority"] is not False or proof["full_runtime_readiness_state"]!=MISSING
            or proof["snapshot_transaction"] is not True or any(not _count(proof[k]) for k in numeric)
            or any(type(proof[k]) is not bool for k in ("generation_complete","iol_identity_read","iol_market_clock_read"))):
        return False
    groups=proof["families"]
    if type(groups) is not dict or set(groups)!=FAMILIES:
        return False
    attributes=set(_empty_family())
    counts=attributes-{"blocked_reasons","iol_identity","iol_market_clocks"}
    for group in groups.values():
        if (type(group) is not dict or set(group)!=attributes or any(not _count(group[k]) for k in counts)):
            return False
        total=group["catalog_identities"]
        eligible=group["catalog_eligible"]
        reasons=group["blocked_reasons"]
        if (total!=eligible+group["catalog_blocked"]+group["catalog_unknown"]
                or group["candidate_orphans"]>group["candidate_identities"]
                or group["candidate_identities"]-group["candidate_orphans"]>total
                or eligible>group["candidate_identities"]-group["candidate_orphans"]
                or type(reasons) is not dict or not set(reasons)<=REASONS
                or any(not _count(n) or not n for n in reasons.values())
                or sum(reasons.values())!=group["catalog_blocked"]
                or not _partition(group["iol_identity"],IOL_STATES,total)
                or not _partition(group["iol_market_clocks"],MARKET_STATES,total)
                or group["eligible_with_fresh_iol_identity"]>min(eligible,group["iol_identity"]["FRESH"])
                or group["eligible_with_fresh_iol_market_clocks"]>min(eligible,group["iol_market_clocks"]["FRESH"])
                or (not proof["iol_identity_read"] and group["iol_identity"][MISSING]!=total)
                or (not proof["iol_market_clock_read"] and group["iol_market_clocks"][MISSING]!=total)
                or (not proof["generation_complete"] and eligible)):
            return False
    for prefix,field in (("catalog","catalog_identities"),("candidate","candidate_identities")):
        if proof[prefix+"_rows"] != (sum(group[field] for group in groups.values())
            +proof["outside_canonical_"+prefix+"_identities"]+proof[prefix+"_duplicate_rows"]):
            return False
    if proof["generation_complete"] and (proof["catalog_duplicate_rows"] or proof["candidate_duplicate_rows"]
            or proof["catalog_rows"]!=proof["candidate_rows"]
            or any(g["catalog_identities"]!=g["candidate_identities"] or g["candidate_orphans"] for g in groups.values())):
        return False
    observed=proof["generation_complete"] and all(not g["catalog_unknown"] for g in groups.values())
    return (proof["state"]=="OBSERVED")==observed

"""Bounded, same-cut SQL reconciliation of native FCI movement details.

The two native groups are logical tables (not the ordinary catalogue table).
A persisted cycle must first pass the existing independent arithmetic audit.
Its rendered summary, ordered fields and pagination then match independently
selected raw facts from the same guarded snapshot. Worker-tick-dependent
narrative may be explicitly unverified; no universal/browser/runtime claim.
Optional HTML bytes are private transient input for a later browser audit.
"""
from datetime import datetime, timezone
from decimal import localcontext
import hashlib
import json
import secrets
import sqlite3
import time
from urllib.parse import parse_qsl, urlsplit

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import clock, number
from rc6_trader_dashboard.projection import Store
from rc6_fund_nav_history import business_date
from rc6_fund_paper_runtime import validate_native_lifecycle
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_fci_source_audit import PAGE, MAX_EVENTS, MAX_JSON, TZ, Review, cycle, utc
from scripts.rc6_trader_same_cut_position_render import TableParser, normalize, require, sole

SCHEMA = "rc6.trader-fci-native-same-cut-render.v1"
ROUTE = "/trading/tesoreria"
BUDGET_S = 5.0
MAX_DOCUMENT = 2 * 1024**2
GROUPS = (("active", "fci_activos", "Ciclos activos", "<>"),
          ("redeemed", "fci_rescates", "Rescates acreditados", "="))
# A small pinned display contract, independent of the producer's translation
# map; changing either the sequence or labels must have an explicit regression.
LABEL = {"SUBSCRIBE_REQUESTED": "Suscripción solicitada", "PENDING": "Pendiente de valuación",
         "NAV_APPLIED": "Cuotaparte aplicada", "SETTLED": "Suscripción liquidada",
         "NAV_MARKED": "Valuación actualizada", "REDEEM_REQUESTED": "Rescate solicitado",
         "REDEEMED": "Rescate acreditado"}


class SourceUnavailable(ValueError):
    pass


class LedgerParser(TableParser):
    """Reuse the bounded strict parser; FCI's target is an attribute, not id."""
    TARGET = "rc6-private-parse-target"
    def __init__(self):
        super().__init__(self.TARGET, target_tag="section")

    def handle_starttag(self, tag, attrs):
        if any(key == "data-fund-ledger" for key, _ in attrs):
            require(tag == "section" and not any(key == "id" for key, _ in attrs))
            # Synthetic selector only in the private parsed tree, never in the
            # exact document bytes or evidence supplied to Playwright.
            attrs = [*attrs, ("id", self.TARGET)]
        else:
            require(not any(key == "id" and value == self.TARGET for key, value in attrs))
        super().handle_starttag(tag, attrs)


def _offset(value):
    return type(value) is int and 0 <= value <= 9_999_990 and value % PAGE == 0


def _empty(offset):
    return {"total": None, "sampled": 0, "source_matched": 0, "blocked": 0, "unknown": 0,
            "page_offset": offset, "page_limit": PAGE, "visible_rows": None,
            "matched_details": None, "rendered_details": None,
            "summary_row_matches": None, "obligation_narrative_fields": None,
            "unverified_narrative_fields": None, "pager_parity": False}


def _marks(mark):
    # The existing source cycle validates mark chronology and the installed
    # native validator checks immutable NAV confirmation policy. Compare each
    # displayed clock to its raw event receipt, not its projected result.
    fields = [("Fecha del valor diario", mark["valuation_date"]),
              ("Hora de origen en IOL", clock(mark["provider_bar_at"], include_year=True))]
    if "nav_confirmation" in mark:
        fields.append(("Primera lectura del valor",
                       clock(mark["nav_confirmation"]["first_received_at"], include_year=True)))
    fields.append(("Valor confirmado en Porota", clock(mark["known_at"], include_year=True)))
    return fields


def _expected_detail(db, root, cut, no_worker_tick):
    # Only called after cycle() checked every event within equal count/JSON
    # bounds and compared the native producer's arithmetic. Read the raw
    # fields for the HTML comparison without borrowing the producer's values.
    events = [dict(r) for r in db.execute("""SELECT occurred_at,to_state,amount,
          CASE WHEN length(CAST(detail_json AS BLOB))<=? THEN detail_json END AS detail_json
          FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid LIMIT ?""",
          (MAX_JSON,root["lifecycle_id"],MAX_EVENTS+1))]
    if not events or len(events)>MAX_EVENTS:
        raise SourceUnavailable("FCI_EVENT_BOUND")
    review=Review()
    for item in events:
        item["detail"]=review.obj(item.pop("detail_json"))
    if review.state!="OBSERVED":
        raise SourceUnavailable("FCI_EVENT_JSON")
    opening=events[0]
    entry=opening["detail"]["fci_entry_v1"]
    paid=-review.decimal(opening["amount"])
    fields=[("Suscripción",clock(opening["occurred_at"],include_year=True)),
            ("Importe aplicado al ciclo",number(paid)+" ARS")]
    allocation=next((v for v in events if v["to_state"]=="SETTLED"),None)
    request=next((v for v in events if v["to_state"]=="REDEEM_REQUESTED"),None)
    if allocation is not None:
        detail=allocation["detail"]
        fields.extend([("Suscripción liquidada",clock(allocation["occurred_at"],include_year=True)),
                       ("Cuotapartes",number(detail["units"],7)),
                       ("Valor de suscripción",number(detail["mark"]["nav"],6)+" ARS")])
        fields.extend(_marks(detail["mark"]))
    if request is not None:
        day=utc(request["occurred_at"]).astimezone(TZ).date()
        days=entry["redemption_terms"]["business_days"]
        if type(days) is not int or not 0<=days<=32:
            raise SourceUnavailable("FCI_DATED_TERMS")
        # Shared audited calendar is an explicitly typed non-SQL authority,
        # not a second call to the dashboard's schedule projection.
        due=business_date(day,days).isoformat()
        fields.extend([("Rescate solicitado",clock(request["occurred_at"],include_year=True)),
                       ("Fecha de valuación",day.isoformat()),
                       ("Plazo registrado","En el día" if days==0 else "1 día hábil" if days==1 else f"{days} días hábiles"),
                       ("Fecha prevista por plazo",due)])
    if root["state"]=="REDEEMED":
        last=events[-1]
        mark=last["detail"]["mark"]
        cash=review.decimal(last["amount"])
        with localcontext() as ctx:
            ctx.prec=160
            realized=cash-paid
        fields.extend(_marks(mark))
        fields.extend([("Cuotaparte de rescate",number(mark["nav"],6)+" ARS"),
                       ("Acreditación",clock(last["occurred_at"],include_year=True)),
                       ("Efectivo acreditado",number(cash)+" ARS"),
                       ("Resultado realizado",number(realized)+" ARS")])
    elif root["state"]=="REDEEM_REQUESTED":
        if request is None:
            raise SourceUnavailable("FCI_REQUEST_UNVERIFIED")
        if cut.astimezone(TZ).date().isoformat()<due:
            hint=f"Espera la fecha prevista del {due} a partir de las {entry['paper_policy']['settlement_hhmm']} ART."
        elif no_worker_tick:
            hint="Espera la cuotaparte exacta de la fecha solicitada."
        else:
            hint=None  # Do not certify a worker-specific claim from ledger alone.
        fields.append(("Efectivo sin acreditar",hint))
    elif allocation is None:
        hint=("Espera el valor de la cuotaparte de la fecha de suscripción." if no_worker_tick else None)
        fields.append(("Pendiente",hint))
    fields.append(("Secuencia"," → ".join(LABEL[e["to_state"]] for e in events)))
    if review.state!="OBSERVED" or any(value=="NO_VERIFICADO" for _,value in fields):
        raise SourceUnavailable("FCI_RENDER_FIELD_SOURCE")
    return {"instrument":root["instrument"],"state":root["state"],
            "summary":f"{root['instrument']} · {LABEL[root['state']]} · {clock(root['updated_at'])}",
            "fields":fields}


def _source_groups(c, cut, deadline, result):
    all_expected={}
    # A malformed root must not silently vanish because SQL clock comparison
    # with NULL is false. Keep both otherwise valid page denominators.
    malformed=c.execute("""SELECT COUNT(*) FROM paper_family_lifecycle WHERE family='FCI'
                           AND (state IS NULL OR utc_clock(updated_at) IS NULL)""").fetchone()[0]
    # Absence can be proven without asserting that a present or stale worker
    # tick conveys exact external NAV authority. In the latter case dynamic
    # narrative is left partial even if the ledger dates/amounts match.
    try:
        no_worker_tick=(c.execute("SELECT 1 FROM paper_events WHERE event_type='FCI_PAPER_TICK' LIMIT 1").fetchone() is None)
    except sqlite3.Error:
        no_worker_tick=False
    for name, _filter, _title, op in GROUPS:
        out=result[name]
        if time.monotonic()>=deadline:
            break
        where=f"family='FCI' AND state {op} 'REDEEMED' AND utc_clock(updated_at)<=utc_clock(?)"
        args=(cut.isoformat(),)
        out["total"]=c.execute("SELECT COUNT(*) FROM paper_family_lifecycle WHERE "+where,args).fetchone()[0]
        roots=[dict(r) for r in c.execute(f"""SELECT lifecycle_id,instrument,currency,state,updated_at,ledger_total
            FROM paper_family_lifecycle WHERE {where}
            ORDER BY utc_clock(updated_at) DESC,lifecycle_id LIMIT ? OFFSET ?""",
            (*args,PAGE,out["page_offset"]))]
        expected=[]
        for root in roots:
            if time.monotonic()>=deadline:
                break
            out["sampled"]+=1
            try:
                state=cycle(c,root,cut,validate_native_lifecycle,deadline)
                if state=="OBSERVED":
                    detail=_expected_detail(c,root,cut,no_worker_tick)
                    expected.append(detail)
                    out["source_matched"]+=1
                elif state=="BLOQUEADO":
                    out["blocked"]+=1
                else:
                    out["unknown"]+=1
            except (SourceUnavailable,ArithmeticError,KeyError,ValueError,TypeError,IndexError,OSError,sqlite3.Error,RecursionError):
                out["unknown"]+=1
        all_expected[name]=expected
    # Identical private displayed summaries+details cannot distinguish
    # independent roots, and the actual native markup has no lifecycle ID.
    identities=[json.dumps(row,ensure_ascii=False,sort_keys=True)
                for group in all_expected.values() for row in group]
    return all_expected, malformed, len(set(identities))==len(identities)


def _check_pager(links, title, target_filter, params, offset, total):
    expected=[]
    for to, caption in ((offset-PAGE,"Anteriores"),(offset+PAGE,"Siguientes")):
        if 0<=to<total:
            expected.append((caption+" · "+title.lower(), {**params,target_filter:str(to)}))
    require(len(links)==len(expected))
    for link,(caption,query) in zip(links,expected):
        require(link.tag=="a" and normalize(link.text())==caption)
        parts=urlsplit(link.attrs.get("href",""))
        parsed=parse_qsl(parts.query,keep_blank_values=True,strict_parsing=True)
        require(not parts.scheme and not parts.netloc and parts.path==ROUTE and parts.fragment=="fondos"
                and len(parsed)==len(query) and dict(parsed)==query)


def _compare_document(document, expected, groups, params):
    panel=LedgerParser().result(document)
    children=panel.elements()
    headings=[i for i,n in enumerate(children) if n.tag=="h3"]
    require(len(headings)==2 and headings[0]==2
            and [n.tag for n in children[:2]]==["h2","p"]
            and children[1].attrs.get("id")=="fondos")
    progress={}
    for index,(name,filter_key,title,_op) in enumerate(GROUPS):
        out=groups[name]
        heading=children[headings[index]]
        require(heading.attrs.get("data-fund-count")==str(out["total"])
                and normalize(heading.text())==f"{title} · {out['total']}")
        following=children[headings[index]+1:(headings[index+1] if index==0 else len(children))]
        require(bool(following))
        body,*links=following
        rows=expected[name]
        if rows:
            require(body.tag=="ul")
            items=body.elements()
            require(len(items)==len(rows) and all(item.tag=="li" for item in items))
        else:
            items=[]
            require(body.tag in {"p","div"} and not list(body.descendants("details"))
                    and normalize(body.text())==("Sin registros al corte." if not out["total"] else "No hay movimientos en esta página."))
        _check_pager(links,title,filter_key,params,out["page_offset"],out["total"])
        rendered_counts,matched_counts=[],[]
        hints=0
        narratives=0
        for item,row in zip(items,rows):
            detail=sole(item.elements())
            require(detail.tag=="details" and detail.attrs.get("data-fund-movement")==row["state"]
                    and detail.attrs.get("data-fund-instrument")==row["instrument"])
            parts=detail.elements()
            require([part.tag for part in parts]==["summary","dl"]
                    and normalize(parts[0].text())==row["summary"])
            values=parts[1].elements()
            fields=row["fields"]
            require(len(values)==len(fields)*2)
            for i,(label,value) in enumerate(fields):
                label_node,value_node=values[2*i:2*i+2]
                require(label_node.tag=="dt" and value_node.tag=="dd"
                        and normalize(label_node.text())==label)
                if label in {"Pendiente","Efectivo sin acreditar"}:
                    narratives+=1
                if value is None:
                    # The hint's presence is structural only. No narrative
                    # equality or external NAV/cash proof is asserted.
                    require(bool(normalize(value_node.text())))
                    hints+=1
                else:
                    require(normalize(value_node.text())==normalize(value))
            rendered_counts.append(len(fields))
            matched_counts.append(sum(v is not None for _,v in fields))
        progress[name]={"visible_rows":len(rows),"summary_row_matches":len(rows),
                        "rendered_details":rendered_counts,"matched_details":matched_counts,
                        "obligation_narrative_fields":narratives,
                        "unverified_narrative_fields":hints,"pager_parity":True}
    return progress


def _lose_cut(result):
    """A failed shared snapshot cannot retain positive same-cut row claims."""
    result.update(snapshot_transaction=False,real_orders_sent=None,observable_identity_unique=False)
    for name,*_ in GROUPS:
        group=result[name]
        # Attempt and contradiction counts are diagnostics, not certified
        # rows/denominator from a single surviving transaction.
        group["unknown"]+=group["source_matched"]
        group["source_matched"]=0
        group["total"]=None


def capture_fci_render(database, *, now=None, active_offset=0, redeemed_offset=0):
    """Return sanitized source-group receipt and transient exact HTML, never provider data."""
    result={"schema":SCHEMA,"route":ROUTE,"scope":"NATIVE_FCI_MOVEMENT_GROUPS_ONLY",
            "variant":"fci_native_groups","source_kind":"SQL_PLUS_DATED_SETTLEMENT_CALENDAR",
            "state":"NO_VERIFICADO","reason":None,"observed_at":None,
            "read_only":True,"query_only":False,"snapshot_transaction":False,"real_orders_sent":None,
            "provider_requests":0,"active":_empty(active_offset if _offset(active_offset) else None),
            "redeemed":_empty(redeemed_offset if _offset(redeemed_offset) else None),
            "malformed_root_count":None,"observable_identity_unique":False,
            "table_source_fields_complete":False,"source_scope_complete":False,"admission_authority":False,
            "full_fci_ledger_state":"NO_VERIFICADO","obligation_narrative_state":"NO_VERIFICADO",
            "universal_sql_state":"NO_VERIFICADO","browser_same_document_state":"NO_VERIFICADO",
            "runtime_binding_state":"NO_VERIFICADO","catalogue_table_state":"NO_VERIFICADO",
            "cut_sha256":None,"source_revision_sha256":None,"document_sha256":None,"capture_sha256":None}
    cut=now or datetime.now(timezone.utc)
    deadline=time.monotonic()+BUDGET_S
    try:
        if not (_offset(active_offset) and _offset(redeemed_offset) and isinstance(cut,datetime) and cut.utcoffset() is not None):
            raise SourceUnavailable("FCI_VARIANT_OR_CUT")
        params={"fci_activos":str(active_offset),"fci_rescates":str(redeemed_offset)}
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database)
        identity=database.stat()
        with Store(database,now=cut) as store:
            if store.errors or store.connection is None:
                raise SourceUnavailable("FCI_SQL_SNAPSHOT")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                if not guard.valid():
                    raise SourceUnavailable("FCI_SQL_SNAPSHOT")
                result["snapshot_transaction"],result["real_orders_sent"]=True,0
                expected,malformed,unique=_source_groups(c,cut,deadline,result)
                result["malformed_root_count"]=malformed
                if any(result[name]["blocked"] for name, *_ in GROUPS):
                    if not guard.intact():
                        _lose_cut(result)
                    return {**result,"state":"BLOQUEADO","reason":"FCI_SOURCE_CONTRADICTION"},None
                if not guard.valid():
                    raise SourceUnavailable("FCI_SQL_SNAPSHOT")
                if malformed or not unique or any(
                      type(result[name]["total"]) is not int or result[name]["unknown"]
                      or result[name]["sampled"]!=min(PAGE,max(0,result[name]["total"]-result[name]["page_offset"]))
                      or result[name]["source_matched"]!=result[name]["sampled"] for name,*_ in GROUPS):
                    return {**result,"reason":"FCI_SOURCE_PAGE_UNVERIFIED"},None
                result["observable_identity_unique"]=True
                before=len(store.errors)
                document,_headers=routes.build_page(ROUTE,params,database,_store=store)
                if type(document) is not str or len(document)>MAX_DOCUMENT:
                    raise SourceUnavailable("FCI_DOCUMENT")
                raw=document.encode("utf-8")
                if len(raw)>MAX_DOCUMENT or not guard.valid() or len(store.errors)!=before:
                    raise SourceUnavailable("FCI_DOCUMENT")
                try:
                    rendered=_compare_document(document,expected,result,params)
                except ValueError:
                    if not guard.valid():
                        raise SourceUnavailable("FCI_SQL_SNAPSHOT")
                    return {**result,"state":"BLOQUEADO","reason":"FCI_NATIVE_RENDER_PARITY_MISMATCH"},None
                current=checked_path(database).stat()
                if (current.st_dev,current.st_ino)!=(identity.st_dev,identity.st_ino) or not guard.valid():
                    raise SourceUnavailable("FCI_SQL_SNAPSHOT")
                # Source revision covers bounded checked visible fields/rows,
                # not a stable full database digest or authenticated release.
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+
                        json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                cut_hash=digest(b"fci-cut",[cut.isoformat(),identity.st_dev,identity.st_ino])
                source_hash=digest(b"fci-native-checked",[params,[result[n]["total"] for n,*_ in GROUPS],expected])
                doc_hash=hashlib.sha256(raw).hexdigest()
                completed={**result,"state":"OBSERVED","cut_sha256":cut_hash,"source_revision_sha256":source_hash,
                    "document_sha256":doc_hash,"capture_sha256":digest(b"fci-capture",[ROUTE,params,cut_hash,source_hash,doc_hash])}
                for name,*_ in GROUPS:
                    completed[name]={**result[name],**rendered[name]}
                complete=all(not completed[n]["unverified_narrative_fields"] and
                    (completed[n]["total"]==0 or completed[n]["visible_rows"]>0) for n,*_ in GROUPS)
                completed["table_source_fields_complete"]=complete
                completed["obligation_narrative_state"]=("OBSERVED" if
                    sum(completed[n]["obligation_narrative_fields"] for n,*_ in GROUPS)>0 and
                    not any(completed[n]["unverified_narrative_fields"] for n,*_ in GROUPS)
                    else "NO_VERIFICADO")
                if not guard.valid():
                    raise SourceUnavailable("FCI_SQL_SNAPSHOT")
                return completed,raw
    except (SourceUnavailable,OSError,sqlite3.Error,ValueError,TypeError,ArithmeticError,KeyError,RecursionError):
        # An already measured independent contradiction stays RED even if a
        # later count/render read fails or the shared cut is invalidated.
        red=any(result[name]["blocked"] for name,*_ in GROUPS)
        _lose_cut(result)
        return {**result,"state":"BLOQUEADO" if red else "NO_VERIFICADO",
                "reason":"FCI_SOURCE_CONTRADICTION" if red else "FCI_CUT_OR_SOURCE_UNAVAILABLE",
                "snapshot_transaction":False,"real_orders_sent":None},None

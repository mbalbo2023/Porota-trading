"""Bounded Scalping reference catalogue and separate persisted cycle diagnosis.

A catalogue identity is not an evaluated variant or admitted trade. Compare
source-backed fields on one protected SQLite cut; external selection/market/
admission narratives and strategy economics remain unverified. Private HTML
is transient, never an audit artifact.
"""
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo
import hashlib
import json
import os
import secrets
import sqlite3
import time

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import Field, clock_text, fields, number
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_trading import (
    TRADING_CATALOG, TRADING_CATALOG_DETAIL, catalog_detail, published_family_detail)
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_same_cut_family_render import (
    KEY, compare_source, CATALOGUE_SOURCE_ALIASES, private_catalogue_rows,
    append_private_catalogue_row, verify_private_catalogue_rows)
from scripts.rc6_trader_same_cut_position_render import (
    RenderMismatch, TableParser, _private_field, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import (
    Mismatch, SourceContradiction, Unverified, clock, match, need, rows)

SCHEMA="rc6.trader-scalping-same-cut-render.v1"
ROUTE,TABLE_ID="/trading/scalping","main-table"
FAMILIES=("ACCIONES","CEDEARS","CEDEAR","ETF","ETFS")
BUDGET_S=5.0
MAX_DOCUMENT=2*1024**2
MAX_VARIANTS=50
MISSING="NO_VERIFICADO"
RECEIPT_FIELDS=fields("routing_evidence|Estrategia y alcance de selección;"
    "market_evidence|Evidencia de mercado de la variante;admission_evidence|Recibo PAPER de la variante")
WORKER_DETAILS=fields("last_attempt_at|Hora del intento|time;prioritized_count|Priorizadas|count;"
    "with_window_count|Con ventana|count;native_window_count|Con ventana WebSocket|count;"
    "variant_results|Motivo por variante|variant_results")
METRICS=(("state","Worker SCALPING","status"),("fresh_count","Ventanas recientes del ciclo","count"),
         ("evaluated_count","Variantes evaluadas","count"),("confirmed_identities","Ventanas confirmadas","count"),
         ("candidates","Candidatos de entrada","count"),("cycle_count","Ciclos registrados en la rueda","count"))
OPTIONAL_METRICS=(("batch_limit","Cupo por selección completa"),("ranking_limit","Techo técnico del ranking"),
                  ("prioritized_count","Prioridades elegibles"),("measured_safe_limit","Capacidad segura medida"),
                  ("dispatched_count","Enviadas a observación"),("deferred_count","Postergadas en este ciclo"))


def exact_identity(key):
    return (type(key) in (tuple,list) and len(key)==5 and
            all(type(v) is str and 0<len(v)<=64 and v.isprintable() and v==v.strip() and
                v.upper() not in {"NO_VERIFICADO","UNKNOWN","N/A","N/D","NULL","NONE"} for v in key)
            and key[1] in FAMILIES)


def catalogue_source_page(c,offset):
    """Independent full filtered denominator and combined ordered page."""
    for name in ("financial_instrument_catalog","candidate_identity_v2"):
        need(c.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'",(name,)).fetchone(),
             "SCALPING_CATALOGUE_SOURCE_UNAVAILABLE")
    clause=" WHERE instrument_type IN (?,?,?,?,?)"
    total=c.execute("SELECT COUNT(*) FROM financial_instrument_catalog"+clause,FAMILIES).fetchone()[0]
    if c.execute("SELECT 1 FROM financial_instrument_catalog"+clause+
                 " GROUP BY ticker,instrument_type,market,currency,settlement HAVING COUNT(*)>1 LIMIT 1",
                 FAMILIES).fetchone():
        raise SourceContradiction("SCALPING_CATALOGUE_IDENTITY_AMBIGUOUS")
    page=rows(c,"""SELECT ticker,instrument_type,market,currency,settlement,status,
      capability,last_seen_at,description,settlement_source,
      CASE WHEN length(CAST(metadata_json AS BLOB))<=32768 THEN metadata_json END metadata_json,
      length(CAST(metadata_json AS BLOB)) metadata_size FROM financial_instrument_catalog"""+clause+
      " ORDER BY ticker,instrument_type,market,currency,settlement LIMIT 10 OFFSET ?",(*FAMILIES,offset))
    need(type(total) is int and len(page)==min(10,max(0,total-offset)),"SCALPING_CATALOGUE_DENOMINATOR_UNVERIFIED")
    need(all(exact_identity([r[k] for k in KEY]) for r in page),"SCALPING_CATALOGUE_KEY_UNVERIFIED")
    return total,page


def _json(raw):
    need(type(raw) is str and len(raw.encode())<=32768,"SCALPING_WORKER_DETAIL_UNAVAILABLE")
    def unique(pairs):
        result={}
        for k,v in pairs:
            need(k not in result,"SCALPING_WORKER_DETAIL_AMBIGUOUS")
            result[k]=v
        return result
    def invalid(_):
        raise ValueError("SCALPING_WORKER_DETAIL_INVALID")
    result=json.loads(raw,object_pairs_hook=unique,parse_constant=invalid)
    need(type(result) is dict,"SCALPING_WORKER_DETAIL_UNAVAILABLE")
    return result


def _count(value):
    return type(value) is int and 0<=value<=2**63-1


def _identity_list(value):
    need(type(value) is list and len(value)<=MAX_VARIANTS and all(exact_identity(k) for k in value),
         "SCALPING_VARIANTS_UNVERIFIED")
    keys={tuple(k) for k in value}
    if len(keys)!=len(value):
        raise SourceContradiction("SCALPING_VARIANTS_DUPLICATE")
    return keys


def worker_source(c,cut):
    """Only coherent complete heartbeat + exact persisted cycle, never guessed."""
    need(c.execute("SELECT 1 FROM sqlite_master WHERE name='intraday_scalping_worker_state' AND type='table'").fetchone(),
         "SCALPING_WORKER_SOURCE_UNAVAILABLE")
    heartbeat=rows(c,"""SELECT id,heartbeat_at,state,selected,successful,failed,confirmed_identities,candidates,
      real_orders_sent,CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END detail
      FROM intraday_scalping_worker_state LIMIT 2""")
    if any(type(r.get("real_orders_sent")) is int and r["real_orders_sent"]!=0 for r in heartbeat):
        raise SourceContradiction("SCALPING_WORKER_PAPER_CONTRADICTION")
    need(len(heartbeat)==1 and type(heartbeat[0]["id"]) is int and heartbeat[0]["id"]==1,
         "SCALPING_WORKER_SINGLETON_UNVERIFIED")
    row=heartbeat[0]
    need(type(row["real_orders_sent"]) is int and row["real_orders_sent"]==0,"SCALPING_WORKER_PAPER_UNVERIFIED")
    stamp=clock(row["heartbeat_at"])
    try:
        interval=int(os.getenv("PAPER_INTRADAY_SCAN_SECONDS","180"))
    except (TypeError,ValueError):
        interval=180
    budget=max(60,min(3600,interval))+120
    need(stamp is not None and stamp<=cut and round((cut-stamp).total_seconds(),1)<=budget,
         "SCALPING_WORKER_HEARTBEAT_UNVERIFIED")
    need(row["state"] in {"RUNNING","OBSERVING_IOL"},"SCALPING_WORKER_NO_COMPLETE_CYCLE")
    need(all(_count(row[k]) for k in ("selected","successful","failed","confirmed_identities","candidates")),
         "SCALPING_WORKER_COUNTER_UNVERIFIED")
    detail=_json(row["detail"])
    need(detail.get("source")=="IOL_WS_TRADE_TS" and detail.get("incomplete") is False,
         "SCALPING_WORKER_NO_COMPLETE_CYCLE")
    attempted=clock(detail.get("attempted_at"))
    evaluated_at=clock(detail.get("evaluated_at"))
    need(attempted is not None and evaluated_at is not None and attempted<=evaluated_at<=stamp,
         "SCALPING_CYCLE_CLOCK_UNVERIFIED")
    need(c.execute("SELECT 1 FROM sqlite_master WHERE name='intraday_scalping_iol_cycles' AND type='table'").fetchone(),
         "SCALPING_CYCLE_SOURCE_UNAVAILABLE")
    cycle=rows(c,"""SELECT attempted_at,completed_at,evaluated_count,
      CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END detail
      FROM intraday_scalping_iol_cycles WHERE attempted_at=? LIMIT 2""",(detail["attempted_at"],))
    need(len(cycle)==1,"SCALPING_CYCLE_RECEIPT_UNAVAILABLE")
    recorded=cycle[0]
    match(recorded["detail"]==row["detail"] and clock(recorded["completed_at"])==stamp,
          "SCALPING_HEARTBEAT_CYCLE_MISMATCH")
    variants=detail.get("variant_results")
    need(type(variants) is list and len(variants)<=MAX_VARIANTS and all(type(v) is dict for v in variants),
         "SCALPING_VERBOSE_VARIANTS_UNVERIFIED")
    universe=_identity_list([v.get("identity") for v in variants])
    evaluated=_identity_list(detail.get("evaluated"))
    observed=_identity_list(detail.get("observed"))
    observed_results=set()
    for v in variants:
        need(type(v.get("result")) is str and 0<len(v["result"])<=128 and v["result"].isprintable(),
             "SCALPING_VARIANT_RESULT_UNVERIFIED")
        if v.get("local_trade_at") is not None:
            qclock=clock(v["local_trade_at"])
            need(qclock is not None and qclock<=evaluated_at,"SCALPING_VARIANT_CLOCK_UNVERIFIED")
        if v["result"]=="EVALUATED":
            observed_results.add(tuple(v["identity"]))
    match(observed_results==evaluated and evaluated<=observed<=universe,"SCALPING_VARIANT_EVALUATION_MISMATCH")
    match(row["failed"]==0 and row["confirmed_identities"]<=len(evaluated)
          and row["candidates"]<=len(evaluated),"SCALPING_WORKER_EVALUATION_COUNTER_MISMATCH")
    match(type(recorded["evaluated_count"]) is int and recorded["evaluated_count"]==len(evaluated)
          and type(detail.get("evaluated_count")) is int and detail["evaluated_count"]==len(evaluated),
          "SCALPING_EVALUATED_COUNT_MISMATCH")
    match(type(detail.get("fresh_count")) is int and detail["fresh_count"]==len(observed)==row["selected"]==row["successful"],
          "SCALPING_FRESH_COUNT_MISMATCH")
    for name in ("with_window_count","native_window_count","dispatched_count","deferred_count"):
        need(_count(detail.get(name)),"SCALPING_CYCLE_COUNT_UNVERIFIED")
    match(detail["dispatched_count"]+detail["deferred_count"]==len(universe)
          and detail["native_window_count"]<=detail["with_window_count"]<=len(universe),
          "SCALPING_CYCLE_DENOMINATOR_MISMATCH")
    if detail.get("prioritized_count") is not None:
        match(type(detail["prioritized_count"]) is int and detail["prioritized_count"]==len(universe),
              "SCALPING_PRIORITY_COUNT_MISMATCH")
    tz=ZoneInfo("America/Argentina/Buenos_Aires")
    start=cut.astimezone(tz).replace(hour=0,minute=0,second=0,microsecond=0)
    bounds=tuple(t.astimezone(timezone.utc).isoformat(timespec="microseconds") for t in (start,cut))
    need(not c.execute("SELECT 1 FROM intraday_scalping_iol_cycles WHERE utc_clock(attempted_at) IS NULL LIMIT 1").fetchone(),
         "SCALPING_CYCLE_DENOMINATOR_UNVERIFIED")
    cycles=c.execute("""SELECT COUNT(*) FROM intraday_scalping_iol_cycles
        WHERE utc_clock(attempted_at) BETWEEN ? AND ?""",bounds).fetchone()[0]
    return {**row,**{name:detail.get(name) for name in ("fresh_count","evaluated_count","variant_results",
            "prioritized_count","with_window_count","native_window_count")},
            "last_attempt_at":detail["attempted_at"],"cycle_count":cycles,
            **{k:detail[k] for k,_ in OPTIONAL_METRICS if k in detail}}


def compare_catalogue(document,page,verified_keys,iol,*,private_rows=None):
    parser=TableParser(TABLE_ID+"-panel",target_tag="section")
    panel=parser.result(document)
    table=sole(n for n in panel.elements("table") if n.attrs.get("id")==TABLE_ID)
    require(parser.id_counts[TABLE_ID]==1 and "terminal-table" in table.attrs.get("class","").split())
    require(normalize(sole(table.elements("caption")).text())=="Catálogo de referencia para SCALPING")
    headers=sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers]==[s.label for s in TRADING_CATALOG]+["Detalle"])
    count=len(page.rows)
    pager=sole(n for n in panel.elements("nav") if "pager" in n.attrs.get("class","").split())
    range_text=f"{page.offset+1}–{page.offset+count}" if count else "0"
    require(pager.attrs.get("aria-label")=="Paginación de "+TABLE_ID
            and normalize(sole(pager.elements("span")).text())==f"{range_text} de {number(page.total,0)}")
    targets=[]
    if page.offset:
        targets.append((max(0,page.offset-10),"Mostrar menos"))
    if page.offset+count<page.total:
        targets.append((page.offset+10,"Mostrar 10 más"))
    links=pager.elements("a")
    require(len(links)==len(targets))
    for link,(offset,label) in zip(links,targets):
        url=urlsplit(link.attrs.get("href",""))
        require(link.attrs.get("aria-controls")==TABLE_ID and normalize(link.text())==label and url.path==ROUTE
                and not(url.scheme or url.netloc or url.fragment)
                and parse_qsl(url.query,keep_blank_values=True)==[("offset",str(offset))])
    actual=sole(table.elements("tbody")).elements("tr")
    if not count:
        empty=sole(actual)
        require(empty.attrs.get("data-row")!="true" and len(empty.elements())==1
                and "empty" in sole(empty.elements("td")).attrs.get("class","").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    else:
        require(len(actual)==count)
    require(len(verified_keys)==count)
    seen=set();details=[];n_row=n_detail=projection_row=projection_detail=0
    receipt_keys={f.key for f in RECEIPT_FIELDS}
    for index,(tr,target,verified) in enumerate(zip(actual,page.rows,verified_keys)):
        row={**target,"_dataset":page.source,"_read_reason":page.reason}
        rid=TABLE_ID+"-"+hashlib.sha256(f"{row['identity']}:{page.offset+index}".encode()).hexdigest()[:12]
        did=rid+"-dialog"
        require(tr.attrs.get("data-row")=="true" and tr.attrs.get("id")==rid and rid not in seen
                and parser.id_counts[rid]==parser.id_counts[did]==1)
        seen.add(rid)
        cells=tr.elements("td")
        require([n.attrs.get("data-label") for n in cells]==[s.label for s in TRADING_CATALOG]+["Detalle"])
        button=sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog=sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog")==button.attrs.get("aria-controls")==did and dialog.attrs.get("id")==did)
        body=sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class","").split())
        facts=sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class","").split()).elements("div")
        specs=tuple(dict.fromkeys((*TRADING_CATALOG,*TRADING_CATALOG_DETAIL,
           *(f for f in catalog_detail(row) if f.key not in {"catalog_reason","readiness_as_of"}),
           *published_family_detail(row,"scalping"),*(RECEIPT_FIELDS if iol else ()))))
        detail_labels=[s.label for s in specs]
        require([normalize(sole(f.elements("dt")).text()) for f in facts]==detail_labels)
        row_fields,detail_fields=[],[]
        for cell,spec in zip(cells[:-1],TRADING_CATALOG):
            expected=expected_value(row,spec)
            require(cell.signature()==expected)
            projection_row+=1
            if spec.key in verified:
                n_row+=1
                if private_rows is not None:
                    row_fields.append(_private_field(spec,expected))
        for fact,spec in zip(facts,specs):
            value=sole(fact.elements("dd"))
            checked=CATALOGUE_SOURCE_ALIASES.get(spec.key,spec.key) in verified
            if spec.key not in receipt_keys:
                expected=expected_value(row,spec)
                require(value.signature()==expected)
                projection_detail+=1
                if checked:
                    n_detail+=1
                    if private_rows is not None:
                        detail_fields.append(_private_field(spec,expected))
            else:
                # The variant receipts are not part of the independent source
                # oracle; never reclassify them as SQL-checked facts.
                require(not checked)
        append_private_catalogue_row(private_rows,rid,row_fields,detail_fields,
                                     [s.label for s in TRADING_CATALOG],detail_labels)
        details.append(len(specs))
    return {"row_identity_matches":count,"dialog_identity_matches":count,
            "row_source_field_matches":n_row,"dialog_source_field_matches":n_detail,
            "row_projection_field_matches":projection_row,"dialog_projection_field_matches":projection_detail,
            "detail_field_counts":details,"pager_parity":True}


class WorkerPanel(TableParser):
    """Reuse bounded tree parser with exact aria-label, not a fragile regex."""
    def __init__(self):
        super().__init__("rc6-audit-worker-panel",target_tag="section")
    def handle_starttag(self,tag,attrs):
        if tag=="section" and dict(attrs).get("aria-label")=="Corte del worker SCALPING":
            require("id" not in dict(attrs))
            attrs=[*attrs,("id",self.table_id)]
        super().handle_starttag(tag,attrs)


def compare_worker(document,source):
    root=WorkerPanel().result(document)
    lead=sole(n for n in root.elements("p") if "source-line" in n.attrs.get("class","").split())
    require(normalize(lead.text()).startswith("Corte del worker · "+clock_text(source["heartbeat_at"])))
    grid=sole(n for n in root.elements("div") if "metric-grid" in n.attrs.get("class","").split())
    specs=[*METRICS,*[(k,label,"count") for k,label in OPTIONAL_METRICS if _count(source.get(k))]]
    cards=grid.elements("article")
    require(len(cards)==len(specs))
    for card,(key,label,kind) in zip(cards,specs):
        require(normalize(sole(card.elements("h2")).text())==label)
        value=sole(n for n in card.elements("div") if "metric-value" in n.attrs.get("class","").split())
        require(value.signature()==expected_value({"v":source[key]},Field("v",label,kind)))
    details=sole(root.elements("details"))
    require(normalize(sole(details.elements("summary")).text())=="Ver diagnóstico por variante")
    facts=sole(details.elements("dl")).elements("div")
    require([normalize(sole(n.elements("dt")).text()) for n in facts]==[v.label for v in WORKER_DETAILS])
    for fact,spec in zip(facts,WORKER_DETAILS):
        require(sole(fact.elements("dd")).signature()==expected_value(source,spec))
    total=len(source["variant_results"])
    dd=sole(facts[-1].elements("dd"))
    if total:
        require(len(sole(dd.elements("ul")).elements("li"))==total)
    return {"worker_diagnostic_state":"OBSERVED","worker_variant_total":total,
            "worker_variant_sampled":min(10,total),"worker_variant_render_matches":total,
            "worker_evaluated_count":source["evaluated_count"],"worker_cycle_count":source["cycle_count"]}


def capture_scalping_render(database,*,now=None,offset=0,expected_release_sha=None,
                            expected_release_tree=None,private_fields_sink=None):
    """Redacted proof; optional private first-page catalogue facts, not worker authority."""
    result={"schema":SCHEMA,"route":ROUTE,"table_id":TABLE_ID,"variant":"default",
            "catalogue_scope":"REFERENCE_CATALOGUE_NOT_SCALPING_EVALUATED","source_kind":"SQL",
            "state":MISSING,"reason":None,"read_only":True,"query_only":False,
            "snapshot_transaction":False,"real_orders_sent":None,"provider_requests":0,
            "source_scope_complete":False,"table_source_fields_complete":False,"admission_authority":False,
            "current_admission_state":MISSING,"runtime_binding_state":MISSING,"browser_same_document_state":MISSING,
            "universal_sql_state":MISSING,"market_routing_receipt_state":MISSING,"strategy_profitability_state":MISSING,
            "worker_diagnostic_state":MISSING,"worker_diagnostic_scope":"PERSISTED_CYCLE_RENDER_FIELDS_ONLY",
            "worker_source_scope_complete":False,"worker_variant_total":None,"worker_variant_sampled":None,
            "worker_variant_render_matches":None,"worker_evaluated_count":None,"worker_cycle_count":None,
            "total_rows":None,"sampled_rows":None,"visible_rows":None,"page_offset":None,"page_limit":10,
            "row_identity_matches":None,"dialog_identity_matches":None,"row_source_field_matches":None,
            "dialog_source_field_matches":None,"row_projection_field_matches":None,
            "dialog_projection_field_matches":None,"detail_field_counts":None,"pager_parity":False,
            "observed_at":None,"cut_sha256":None,"source_revision_sha256":None,"document_sha256":None,"capture_sha256":None}
    cut=now or datetime.now(timezone.utc)
    deadline=time.monotonic()+BUDGET_S
    try:
        private_rows=private_catalogue_rows(private_fields_sink,expected_release_sha,expected_release_tree,offset)
        need(isinstance(cut,datetime) and cut.utcoffset() is not None and type(offset) is int
             and 0<=offset<=100000 and offset%10==0,"SCALPING_SCOPE_UNVERIFIED")
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database);identity=database.stat()
        with Store(database,now=cut) as store:
            need(not store.errors and store.connection is not None,"SCALPING_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                need(guard.valid(),"SCALPING_CUT_UNVERIFIED")
                result["snapshot_transaction"],result["real_orders_sent"]=True,0
                total,raw_page=catalogue_source_page(c,offset)
                params={"offset":str(offset)} if offset else {}
                p=Projection(store,params)
                page=p.catalog(families=FAMILIES)
                verified,_,_,_=compare_source(c,page,raw_page,total,None,offset,cut)
                worker=None
                iol=p.market_provider=="IOL_REST"
                if iol:
                    try:
                        worker=worker_source(c,cut)
                    except (Unverified,sqlite3.Error,ValueError) as error:
                        if isinstance(error,(Mismatch,SourceContradiction)):
                            raise
                        # Stale/missing/incomplete cycle is not zero or observed.
                        worker=None
                need(guard.valid(),"SCALPING_CUT_UNVERIFIED")
                prior=len(store.errors)
                document,_=routes.build_page(ROUTE,params,database,_store=store)
                need(type(document) is str and len(document)<=MAX_DOCUMENT,"SCALPING_DOCUMENT_UNVERIFIED")
                raw=document.encode("utf-8")
                need(len(raw)<=MAX_DOCUMENT and guard.valid() and len(store.errors)==prior,"SCALPING_CUT_UNVERIFIED")
                facts=compare_catalogue(document,page,verified,iol,private_rows=private_rows)
                if worker is not None:
                    facts.update(compare_worker(document,worker))
                current=checked_path(database).stat()
                need(guard.valid() and (current.st_dev,current.st_ino)==(identity.st_dev,identity.st_ino),"SCALPING_CUT_UNVERIFIED")
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+json.dumps(value,sort_keys=True,default=str,allow_nan=False).encode()).hexdigest()
                completed={**result,**facts,"state":"OBSERVED","total_rows":total,"page_offset":offset,
                           "sampled_rows":len(page.rows),"visible_rows":len(page.rows),
                           "cut_sha256":digest(b"scalp-cut",[cut.isoformat(),identity.st_dev,identity.st_ino]),
                           "source_revision_sha256":digest(b"scalp-source",[params,total,raw_page,worker]),
                           "document_sha256":hashlib.sha256(raw).hexdigest()}
                completed["capture_sha256"]=digest(b"scalp-capture",[ROUTE,params,completed["cut_sha256"],
                    completed["source_revision_sha256"],completed["document_sha256"]])
                need(guard.valid(),"SCALPING_CUT_UNVERIFIED")
                verify_private_catalogue_rows(private_rows,completed["sampled_rows"],
                    facts["row_source_field_matches"],facts["dialog_source_field_matches"])
        if private_rows is not None:
            try:
                private_fields_sink({TABLE_ID:private_rows})
            except Exception:
                # Caller is trusted memory-only; don't export its exception.
                raise ValueError("PRIVATE_CATALOGUE_SINK_UNAVAILABLE") from None
        return completed,raw
    except (RenderMismatch,SourceContradiction,Mismatch):
        return {**result,"state":"BLOQUEADO","reason":"SCALPING_SOURCE_OR_RENDER_MISMATCH",
                "snapshot_transaction":False,"real_orders_sent":None},None
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,ArithmeticError,RecursionError):
        return {**result,"reason":"SCALPING_CUT_OR_SOURCE_UNAVAILABLE","snapshot_transaction":False,
                "real_orders_sent":None},None

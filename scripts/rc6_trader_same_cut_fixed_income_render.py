"""First-ten actual fixed-income catalogue dialogues against one RO SQL cut.

This is the combined /trading/renta-fija catalogue, not the per-family
/instrumentos oracle, position inventory, prices, receivables or admission.
A convention string is evidence of a persisted display label only. Missing
terms are not inferred from a ticker, family, market or any other variant.
"""
from datetime import datetime, timezone
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qsl, urlsplit

from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import Field, number, unknown_value
from rc6_trader_dashboard.projection import Store
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_family_source_readiness import _key_complete
from scripts.rc6_trader_same_cut_family_render import (
    KEY, IDENTITY_FIELDS, private_catalogue_rows, append_private_catalogue_row,
    verify_private_catalogue_rows)
from scripts.rc6_trader_same_cut_position_render import (
    TableParser, RenderMismatch, _private_field, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import Mismatch, SourceContradiction, need, rows

SCHEMA="rc6.trader-fixed-income-catalogue-same-cut-render.v1"
ROUTE="/trading/renta-fija"
TABLE="main-table"
NO="NO_VERIFICADO"
FAMILIES=("BONOS","LETRAS","OBLIGACIONES","ON","OBLIGACIONES_NEGOCIABLES")
KEY_LABELS=("Símbolo del catálogo","Familia","Mercado","Moneda","Settlement")
IDENTITY_SPECS=tuple(Field(key,label) for key,label in zip(IDENTITY_FIELDS,KEY_LABELS))
HEADERS=(*KEY_LABELS[:2],"Aptitud de catálogo",*KEY_LABELS[2:],"Detalle")
SETTLEMENT=Field("settlement_source","Evidencia del plazo")
NOMINAL=Field("metadata.nominal_unit","Convención nominal")
PRICE=Field("metadata.price_convention","Convención de precio")
MISSING_LABEL_REASONS={
    SETTLEMENT.key:"El registro de catálogo carece del recibo que acredita el plazo.",
    NOMINAL.key:"Falta el recibo de convención nominal de esta variante."}
MAX_DOCUMENT=2*1024**2
MAX_METADATA=32768
BUDGET_SECONDS=5.0


def unique_object(pairs):
    value={}
    for key,item in pairs:
        need(key not in value,"FI_CATALOG_METADATA_AMBIGUOUS")
        value[key]=item
    return value


def invalid_constant(_):
    need(False,"FI_CATALOG_METADATA_UNVERIFIED")


def observed_label(value):
    if value is None or value=="" or unknown_value(value):
        return None
    need(type(value) is str and 0<len(value)<=256 and value.isprintable() and
         value==value.strip() and value.upper() not in {"UNKNOWN","N/A"},
         "FI_CATALOG_LABEL_UNVERIFIED")
    return value


def source_page(c):
    """A physical denominator over the exact union, never one family at a time."""
    where="instrument_type IN ("+",".join("?" for _ in FAMILIES)+")"
    total=c.execute("SELECT COUNT(*) FROM financial_instrument_catalog WHERE "+where,FAMILIES).fetchone()[0]
    records=rows(c,"""SELECT ticker,instrument_type,market,currency,settlement,settlement_source,
                  CASE WHEN length(CAST(metadata_json AS BLOB))<=? THEN metadata_json END metadata_json,
                  length(CAST(metadata_json AS BLOB)) metadata_size
                  FROM financial_instrument_catalog WHERE """+where+
                 " ORDER BY ticker,instrument_type,market,currency,settlement LIMIT 10",
                 (MAX_METADATA,*FAMILIES))
    need(type(total) is int and total>=0 and len(records)==min(10,total),"FI_CATALOG_DENOMINATOR_UNVERIFIED")
    if c.execute("SELECT 1 FROM financial_instrument_catalog WHERE "+where+
                 " GROUP BY ticker,instrument_type,market,currency,settlement HAVING COUNT(*)>1 LIMIT 1",
                 FAMILIES).fetchone() is not None:
        raise SourceContradiction("FI_CATALOG_KEY_AMBIGUOUS")
    facts=[]
    for raw in records:
        key=tuple(raw[k] for k in KEY)
        need(all(type(v) is str and 0<len(v)<=256 and v.isprintable() for v in key)
             and _key_complete(key) and key[1] in FAMILIES,"FI_CATALOG_KEY_UNVERIFIED")
        need(raw["metadata_size"] is None or 0<=raw["metadata_size"]<=MAX_METADATA,
             "FI_CATALOG_METADATA_UNVERIFIED")
        # Strict, bounded JSON; a duplicated field is not an independent fact.
        metadata=json.loads(raw["metadata_json"],object_pairs_hook=unique_object,
                            parse_constant=invalid_constant) if raw["metadata_json"] is not None else {}
        need(isinstance(metadata,dict),"FI_CATALOG_METADATA_UNVERIFIED")
        facts.append({**dict(zip(IDENTITY_FIELDS,key)),
                      "identity":json.dumps(key,separators=(",",":")),
                      "settlement_source":observed_label(raw["settlement_source"]),
                      "metadata":{"nominal_unit":observed_label(metadata.get("nominal_unit")),
                                  "price_convention":observed_label(metadata.get("price_convention"))}})
    return total,facts


def exact_local_link(link, path, query):
    url=urlsplit(link.attrs.get("href",""))
    require(not(url.scheme or url.netloc or url.fragment) and url.path==path and
            sorted(parse_qsl(url.query,keep_blank_values=True))==sorted(query))


def detail_fact(facts,label):
    return [sole(f.elements("dd")) for f in facts
            if normalize(sole(f.elements("dt")).text())==label]


def compare_label(facts,row,spec,value,*,optional=False,private_fields=None):
    found=detail_fact(facts,spec.label)
    if value is None:
        if optional:
            require(not found)
        else:
            # Check the entire expected missing-value rendering, not just
            # presence of an unknown badge: a fabricated sibling/value must
            # not masquerade as measured alongside that badge.
            unknown_row={**row,spec.key+"_reason":MISSING_LABEL_REASONS[spec.key]}
            require(sole(found).signature()==expected_value(unknown_row,spec))
        return 0
    expected=expected_value(row,spec)
    require(sole(found).signature()==expected)
    if private_fields is not None:
        private_fields.append(_private_field(spec,expected))
    return 1


def compare_render(document,total,source,*,private_rows=None):
    parser=TableParser(TABLE+"-panel",target_tag="section")
    panel=parser.result(document)
    table=sole(n for n in panel.elements("table") if n.attrs.get("id")==TABLE)
    require(parser.id_counts[TABLE]==1 and "terminal-table" in table.attrs.get("class","").split())
    require(normalize(sole(table.elements("caption")).text())=="Renta Fija")
    header=sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require(tuple(normalize(n.text()) for n in header)==HEADERS)
    pager=sole(n for n in panel.elements("nav") if "pager" in n.attrs.get("class","").split())
    count=len(source)
    range_text=f"1–{count}" if count else "0"
    require(pager.attrs.get("aria-label")=="Paginación de "+TABLE and
            normalize(sole(pager.elements("span")).text())==f"{range_text} de {number(total,0)}")
    links=pager.elements("a")
    if count<total:
        link=sole(links)
        require(link.attrs.get("aria-controls")==TABLE and normalize(link.text())=="Mostrar 10 más")
        exact_local_link(link,ROUTE,[("offset","10")])
    else:
        require(not links)
    actual=sole(table.elements("tbody")).elements("tr")
    if not count:
        empty=sole(actual)
        require(empty.attrs.get("data-row")!="true" and len(empty.elements())==1 and
                "empty" in sole(empty.elements("td")).attrs.get("class","").split() and
                not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    else:
        require(len(actual)==count)
    settlement=nominal=price=0
    seen=set();detail_counts=[]
    for index,(tr,row) in enumerate(zip(actual,source)):
        rid=TABLE+"-"+hashlib.sha256(f"{row['identity']}:{index}".encode()).hexdigest()[:12]
        did=rid+"-dialog"
        require(tr.attrs.get("data-row")=="true" and tr.attrs.get("id")==rid and rid not in seen and
                parser.id_counts[rid]==parser.id_counts[did]==1)
        seen.add(rid)
        cells=tr.elements("td")
        require(tuple(n.attrs.get("data-label") for n in cells)==HEADERS)
        button=sole(n for n in tr.descendants("button") if "data-detail-dialog" in n.attrs)
        dialog=sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog")==button.attrs.get("aria-controls")==dialog.attrs.get("id")==did)
        body=sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class","").split())
        facts=sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class","").split()).elements()
        require(facts and all(f.tag=="div" and [n.tag for n in f.elements()]==["dt","dd"] for f in facts))
        detail_labels=[normalize(sole(f.elements("dt")).text()) for f in facts]
        require(all(detail_labels))
        # Exact observed denominator includes unverified fields, deliberately
        # not a source assertion or a count inferred from the checked subset.
        detail_counts.append(len(facts))
        row_fields=[] if private_rows is not None else None
        detail_fields=[] if private_rows is not None else None
        # Direct SQL→HTML comparison, including the exact identity in the
        # dialog link. No projection-derived row is a source of truth.
        for spec in IDENTITY_SPECS:
            cell=sole(n for n in cells if n.attrs.get("data-label")==spec.label)
            expected=expected_value(row,spec)
            require(cell.signature()==expected and sole(detail_fact(facts,spec.label)).signature()==expected)
            if private_rows is not None:
                row_fields.append(_private_field(spec,expected))
                detail_fields.append(_private_field(spec,expected))
        anchor=sole(n for n in body.elements("a") if "text-link" in n.attrs.get("class","").split())
        exact_local_link(anchor,"/instrumentos/ficha",[("identity",row["identity"])])
        settlement+=compare_label(facts,row,SETTLEMENT,row["settlement_source"],private_fields=detail_fields)
        nominal+=compare_label(facts,row,NOMINAL,row["metadata"]["nominal_unit"],private_fields=detail_fields)
        price+=compare_label(facts,row,PRICE,row["metadata"]["price_convention"],optional=True,private_fields=detail_fields)
        append_private_catalogue_row(private_rows,rid,row_fields,detail_fields,list(KEY_LABELS),detail_labels)
    return {"row_identity_matches":count,"dialog_identity_matches":count,
            "row_identity_field_matches":5*count,"dialog_identity_field_matches":5*count,
            "settlement_source_matches":settlement,"settlement_source_unmeasured":count-settlement,
            "nominal_convention_matches":nominal,"nominal_convention_unmeasured":count-nominal,
            "price_convention_matches":price,"price_convention_unmeasured":count-price,
            "detail_field_counts":detail_counts,"pager_parity":True}


def capture_fixed_income_render(database, *, now=None, expected_release_sha=None,
                                expected_release_tree=None, private_fields_sink=None):
    """Sanitized denominators; optional private first-page persisted-label facts."""
    result={"schema":SCHEMA,"route":ROUTE,"table_id":TABLE,"state":NO,"reason":None,"observed_at":None,
            "read_only":True,"query_only":False,"snapshot_transaction":False,"real_orders_sent":None,
            "source_kind":"SQL_PERSISTED_CATALOGUE_LABELS_ONLY","source_scope_complete":False,
            "admission_authority":False,"provider_requests":0,"page_offset":0,"page_limit":10,
            "total_rows":None,"sampled_rows":None,"visible_rows":None,"pager_parity":False,"detail_field_counts":None,
            "row_identity_matches":None,"dialog_identity_matches":None,
            "row_identity_field_matches":None,"dialog_identity_field_matches":None,
            "settlement_source_matches":None,"settlement_source_unmeasured":None,
            "nominal_convention_matches":None,"nominal_convention_unmeasured":None,
            "price_convention_matches":None,"price_convention_unmeasured":None,
            "document_sha256":None,"cut_sha256":None,"source_revision_sha256":None,"capture_sha256":None}
    for name in ("quantity_state","economic_terms_state","economic_authority_state","exit_authority_state",
                 "admission_state","browser_same_document_state","runtime_binding_state","universal_sql_state",
                 "strategy_receipt_state","market_receipt_state","candidate_readiness_state","catalog_clock_state"):
        result[name]=NO
    cut=now or datetime.now(timezone.utc)
    deadline=time.monotonic()+BUDGET_SECONDS
    try:
        private_rows=private_catalogue_rows(private_fields_sink,expected_release_sha,expected_release_tree)
        need(isinstance(cut,datetime) and cut.utcoffset() is not None,"FI_CATALOG_CUT_UNVERIFIED")
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database)
        identity=database.stat()
        with Store(database,now=cut) as store:
            need(not store.errors and store.connection is not None,"FI_CATALOG_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                need(guard.valid(),"FI_CATALOG_CUT_UNVERIFIED")
                result["real_orders_sent"]=0
                total,source=source_page(c)
                need(guard.valid(),"FI_CATALOG_CUT_UNVERIFIED")
                document,_=routes.build_page(ROUTE,{},database,_store=store)
                need(type(document) is str and len(document)<=MAX_DOCUMENT,"FI_CATALOG_DOCUMENT_UNVERIFIED")
                raw=document.encode()
                need(len(raw)<=MAX_DOCUMENT and guard.valid() and not store.errors,"FI_CATALOG_CUT_UNVERIFIED")
                measured=compare_render(document,total,source,private_rows=private_rows)
                current=checked_path(database).stat()
                need(guard.valid() and (current.st_dev,current.st_ino)==(identity.st_dev,identity.st_ino),
                     "FI_CATALOG_CUT_UNVERIFIED")
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+
                        json.dumps(value,sort_keys=True,allow_nan=False).encode()).hexdigest()
                completed={**result,**measured,"state":"OBSERVED","snapshot_transaction":True,
                           "total_rows":total,"sampled_rows":len(source),"visible_rows":len(source),
                           "document_sha256":hashlib.sha256(raw).hexdigest(),
                           "cut_sha256":digest(b"fi-catalog-cut",[cut.isoformat(),identity.st_dev,identity.st_ino]),
                           "source_revision_sha256":digest(b"fi-catalog-source",[total,source])}
                completed["capture_sha256"]=digest(b"fi-catalog-capture",completed)
                need(guard.valid(),"FI_CATALOG_CUT_UNVERIFIED")
                verify_private_catalogue_rows(private_rows,completed["sampled_rows"],
                    measured["row_identity_field_matches"],measured["dialog_identity_field_matches"]+
                    measured["settlement_source_matches"]+measured["nominal_convention_matches"]+
                    measured["price_convention_matches"])
        if private_rows is not None:
            private_fields_sink({TABLE:private_rows})
        return completed,raw
    except (RenderMismatch,Mismatch,SourceContradiction):
        return {**result,"state":"BLOQUEADO","reason":"FI_CATALOG_SOURCE_OR_RENDER_MISMATCH"},None
    except Exception:
        # Never publish private rows, raw exception messages or DB paths.
        return {**result,"reason":"FI_CATALOG_SOURCE_OR_CUT_UNVERIFIED"},None

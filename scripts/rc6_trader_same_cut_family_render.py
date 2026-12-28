"""One bounded /instrumentos family catalogue page, independently checked SQL to HTML.

The exact five-key and historical candidate records are not current PAPER
admission. The full-generation census remains rc6_family_source_readiness;
collector files and other specialized circuits cannot become same-cut SQL by
being rendered. Private HTML is transient caller-only, not an artifact.
"""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import secrets
import sqlite3
import time
from urllib.parse import parse_qsl, urlsplit

from bs_instrument_contracts import FAMILIES
from bu_instrument_catalog import PAPER_PPI_IDENTITY_LKG_SECONDS
from rc6_iol_reference_inventory import IOL_CATALOG_UNAMBIGUOUS
from rc6_reference_observation_status import CURRENT_REFERENCE_READ_STATES
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import number
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_instruments import CATALOG, catalog_detail, prepare_catalog
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_family_source_readiness import (
    _clock, _fresh, _iol_identity, _market_clock, _key_complete, IOL_STATES, MARKET_STATES)
from scripts.rc6_trader_same_cut_position_render import (
    TableParser, RenderMismatch, _private_field, _release_sha, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import Mismatch, SourceContradiction, match, need, rows

SCHEMA = "rc6.trader-family-catalogue-same-cut-render.v1"
ROUTE, TABLE_ID = "/instrumentos", "main-table"
KEY = ("ticker", "instrument_type", "market", "currency", "settlement")
IDENTITY_FIELDS = ("symbol", "family", "market", "currency", "settlement")
PREDICATE = " AND ".join(k + "=?" for k in KEY)
MISSING = "NO_VERIFICADO"
BUDGET_S = 5.0
MAX_DOCUMENT = 2 * 1024**2
CANDIDATE_LABELS = {
    "eligible": "Candidato disponible para simulación",
    "blocked": "Candidato con impedimento registrado",
    "pending": "Evaluación pendiente de publicación",
}
CANDIDATE_CODES = {"eligible": "CATALOG_ELIGIBLE", "blocked": "CATALOG_BLOCKED",
                   "pending": "CATALOG_PENDING"}


def source_page(c, family, offset):
    """Separate query, physical exact-key ordering, no ticker-only join."""
    total = c.execute("SELECT COUNT(*) FROM financial_instrument_catalog "
                      "WHERE instrument_type=? COLLATE NOCASE", (family,)).fetchone()[0]
    data = rows(c, """SELECT ticker,instrument_type,market,currency,settlement,status,
        capability,last_seen_at,description,settlement_source,
        CASE WHEN length(CAST(metadata_json AS BLOB))<=32768 THEN metadata_json END metadata_json,
        length(CAST(metadata_json AS BLOB)) metadata_size
        FROM financial_instrument_catalog WHERE instrument_type=? COLLATE NOCASE
        ORDER BY ticker,instrument_type,market,currency,settlement LIMIT 10 OFFSET ?""",
        (family, offset))
    need(type(total) is int and total >= 0 and len(data) == min(10,max(0,total-offset)),
         "CATALOG_DENOMINATOR_UNVERIFIED")
    # A physical count is not an identity denominator if a malformed schema
    # permits duplicate keys even beyond this sampled page.
    if c.execute("SELECT 1 FROM financial_instrument_catalog WHERE instrument_type=? COLLATE NOCASE "
                 "GROUP BY ticker,instrument_type,market,currency,settlement HAVING COUNT(*)>1 LIMIT 1",
                 (family,)).fetchone() is not None:
        raise SourceContradiction("CATALOG_KEY_AMBIGUOUS")
    for raw in data:
        key = tuple(raw[k] for k in KEY)
        need(all(type(v) is str and len(v) <= 256 for v in key) and _key_complete(key)
             and key[1] == family, "CATALOG_KEY_UNVERIFIED")
        duplicates = c.execute("SELECT COUNT(*) FROM financial_instrument_catalog WHERE " +
                               PREDICATE, key).fetchone()[0]
        if duplicates != 1:
            raise SourceContradiction("CATALOG_KEY_AMBIGUOUS")
    return total, data


def candidate(c, key):
    candidates = rows(c, """SELECT can_simulate,status,checked_at,
        CASE WHEN length(CAST(detail AS BLOB))<=32768 THEN detail END detail,
        length(CAST(detail AS BLOB)) detail_size FROM candidate_identity_v2 WHERE """ +
        PREDICATE + " LIMIT 2", key)
    if len(candidates) > 1:
        raise SourceContradiction("CANDIDATE_KEY_AMBIGUOUS")
    if not candidates:
        return "pending", {}, "Falta publicar la evaluación de catálogo de esta variante."
    record = candidates[0]
    need(record["detail_size"] is None or record["detail_size"] <= 32768,
         "CANDIDATE_REASON_UNBOUNDED")
    eligible = record["can_simulate"] == 1 and str(record["status"]).upper() == "AVAILABLE"
    grade = "eligible" if eligible else "blocked"
    reason = record["detail"] or ("Candidato disponible para simulación." if eligible else
                                str(record["status"] or "Evaluación pendiente."))
    return grade, record, reason


def native_sources(c, key, raw, cut, market_index):
    """Reuse the native scanner grades, not the global census nor selection."""
    try:
        found = rows(c, """SELECT asset_received_at,settlement_received_at,
            asset_sha256,settlement_sha256,rejected_at FROM iol_catalog_receipts i WHERE """ +
            PREDICATE + " AND " + IOL_CATALOG_UNAMBIGUOUS + " LIMIT 2", key)
        receipt = found[0] if len(found) == 1 else {}
    except sqlite3.Error:
        receipt = {}
    grade = _iol_identity(key, raw, receipt, cut)
    quote = []
    if market_index:
        try:
            quote = rows(c, """SELECT observed_at,trade_at,book_at,last_kind,
                CASE WHEN length(CAST(iol_trade_evidence AS BLOB))<=4096 THEN iol_trade_evidence END trade_receipt
                FROM market_snapshots INDEXED BY idx_snapshot_identity WHERE symbol=? AND asset_class=?
                AND market=? AND currency=? AND settlement=? AND source='PRODUCTION_PAPER'
                AND metadata_source='IOL_REST' ORDER BY id DESC LIMIT 1""", key)
        except sqlite3.Error:
            pass
    return grade, receipt, _market_clock(key, quote[0] if quote else {}, cut)


def compare_source(c, page, raw_page, total, family, offset, cut):
    need(page.state == "AVAILABLE" and not page.reason, "CATALOG_PROJECTION_UNAVAILABLE")
    match(page.total == total and page.offset == offset and len(page.rows) == len(raw_page),
          "CATALOG_PAGE_MISMATCH")
    market_index = [r[2] for r in c.execute("PRAGMA index_info(idx_snapshot_identity)")] == [
        "symbol","asset_class","settlement","currency","market","id"]
    counts = Counter()
    identities, clocks = dict.fromkeys(IOL_STATES,0), dict.fromkeys(MARKET_STATES,0)
    verified_keys = []
    for target, raw in zip(page.rows, raw_page):
        key = tuple(raw[k] for k in KEY)
        match(tuple(target.get(k) for k in KEY) == key and
              tuple(target.get(k) for k in IDENTITY_FIELDS) == key and
              target.get("identity") == json.dumps(key,separators=(",",":")),
              "CATALOG_IDENTITY_MISMATCH")
        match(target.get("entry_authority") == MISSING, "CATALOG_ADMISSION_PROMOTED")
        verified = set(IDENTITY_FIELDS)
        for field in ("status","capability","last_seen_at","description","settlement_source"):
            match(target.get(field) == raw[field], "CATALOG_NATIVE_FIELD_MISMATCH")
            if raw[field] is not None:
                verified.add(field)
        grade, original, reason = candidate(c, key)
        counts[grade] += 1
        match(target.get("readiness") == CANDIDATE_CODES[grade] and target.get("catalog_reason") == reason
              and target.get("readiness_as_of") == original.get("checked_at"),
              "CATALOG_CANDIDATE_MISMATCH")
        verified.update(("candidate_evaluation","catalog_reason"))
        if original.get("checked_at") is not None:
            verified.add("readiness_as_of")
        stamp = _clock(raw["last_seen_at"])
        freshness = _fresh(stamp,cut,PAPER_PPI_IDENTITY_LKG_SECONDS)
        if stamp is None or stamp > cut:
            origin_age = "Reloj de origen ausente, inválido o posterior al corte."
        else:
            days = int(round((cut-stamp).total_seconds(),1)//86400)
            origin_age = ("1 día" if days==1 else f"{days} días") + (
                " · fuera del plazo del inventario de origen" if freshness=="STALE" else
                " · dentro del plazo del inventario de origen")
            verified.add("origin_age")
        match(target.get("freshness") == freshness and target.get("origin_age") == origin_age,
              "CATALOG_ORIGIN_CLOCK_MISMATCH")
        need(raw["metadata_size"] is None or raw["metadata_size"] <= 32768,
             "CATALOG_METADATA_UNBOUNDED")
        try:
            metadata = json.loads(raw["metadata_json"]) if raw["metadata_json"] is not None else {}
        except (ValueError,TypeError,RecursionError):
            metadata = {}
        if not isinstance(metadata,dict):
            metadata = {}
        origin = metadata.get("_discovery_source") or metadata.get("source")
        match(target.get("identity_source") == origin, "CATALOG_SOURCE_MISMATCH")
        if origin is not None:
            verified.add("identity_source")
        iol, receipt, market = native_sources(c,key,raw,cut,market_index)
        identities[iol] += 1
        clocks[market] += 1
        # Only independently reproducible scanner-attributed native facts
        # count as measured; a collector or debt-book source may supersede it.
        check = None
        if "AMBIG" in str(reason).upper():
            check = "Identidad ambigua · revisar variante"
        elif raw["status"] not in CURRENT_REFERENCE_READ_STATES:
            check = "Registro histórico · revisar estado de origen"
        elif stamp is None or stamp > cut:
            check = "Reloj de origen sin verificar"
        elif target.get("catalog_control_source") == "Escáner IOL · ficha y plazo":
            match(iol in ("FRESH","STALE") and
                  target.get("iol_catalog_freshness") == iol and
                  _clock(target.get("iol_asset_received_at")) == _clock(receipt["asset_received_at"]) and
                  _clock(target.get("iol_settlement_received_at")) == _clock(receipt["settlement_received_at"]),
                  "CATALOG_SCANNER_RECEIPT_MISMATCH")
            check = ("Ficha corroborada por IOL" if iol == "FRESH" else
                     "Confirmación IOL anterior al plazo de vigencia")
            verified.update(("iol_asset_received_at","iol_settlement_received_at","iol_catalog_freshness",
                             "catalog_control_source"))
        elif target.get("catalog_control_source") == "Escáner IOL":
            match(iol == "BLOCKED" and target.get("iol_catalog_freshness") == iol and
                  _clock(target.get("iol_catalog_rejected_at")) == _clock(receipt["rejected_at"]),
                  "CATALOG_SCANNER_REJECTION_MISMATCH")
            check = "Identidad con conflicto · revisar variante"
            verified.update(("iol_catalog_rejected_at","iol_catalog_freshness","catalog_control_source"))
        if check is not None:
            match(target.get("identity_check") == check, "CATALOG_APTITUDE_MISMATCH")
            verified.add("contract_readiness")
        verified_keys.append(verified)
    prepare_catalog(page)
    for target, verified in zip(page.rows,verified_keys):
        grade = next(key for key,value in CANDIDATE_CODES.items() if value==target["readiness"])
        match(target["candidate_evaluation"] == CANDIDATE_LABELS[grade], "CATALOG_CANDIDATE_LABEL_MISMATCH")
        if "contract_readiness" in verified:
            match(target["contract_readiness"] == target["identity_check"], "CATALOG_APTITUDE_LABEL_MISMATCH")
    return verified_keys, dict.fromkeys(CANDIDATE_CODES,0) | dict(counts), identities, clocks


# Shared catalogue plan machinery: only independently checked expected display
# fields enter this private memory sink, never any parsed HTML value.
CATALOGUE_SOURCE_ALIASES = {"_catalog_inventory_state_display": "status",
                            "_catalog_capability_display": "capability"}


def private_catalogue_rows(sink, sha, tree, offset=0):
    if sink is None and sha is None and tree is None:
        return None
    need(_release_sha(sha) and _release_sha(tree), "PRIVATE_CATALOGUE_RELEASE_UNVERIFIED")
    if sink is None:
        return None
    need(callable(sink) and type(offset) is int and offset == 0,
         "PRIVATE_CATALOGUE_SCOPE_UNVERIFIED")
    return []


def append_private_catalogue_row(private_rows, row_id, row_fields, detail_fields,
                                 row_labels, detail_labels):
    if private_rows is None:
        return
    for selected, denominator in ((row_fields, row_labels), (detail_fields, detail_labels)):
        labels = [field[0] for field in selected]
        require(len(labels) == len(set(labels)) and all(denominator.count(label) == 1 for label in labels))
        need(0 < len(selected) <= 100 and all(
            0 < len(label) <= 160 and len(sig[0]) <= 8192 and len(sig[1]) <= 100
            and all(0 < len(member) <= 1024 for attr in sig[1] for member in attr)
            for label, sig in selected), "PRIVATE_CATALOGUE_FACT_BOUND")
    private_rows.append({"row_id": row_id, "row_fields": row_fields,
                         "detail_fields": detail_fields})


def verify_private_catalogue_rows(private_rows, count, row_matches, detail_matches):
    if private_rows is not None:
        require(len(private_rows) == count
                and sum(len(row["row_fields"]) for row in private_rows) == row_matches
                and sum(len(row["detail_fields"]) for row in private_rows) == detail_matches)


def compare_render(document, page, family, verified_keys, *, private_rows=None):
    parser = TableParser(TABLE_ID+"-panel",target_tag="section")
    panel = parser.result(document)
    table = sole(t for t in panel.elements("table") if t.attrs.get("id")==TABLE_ID)
    require(parser.id_counts[TABLE_ID]==1 and "terminal-table" in table.attrs.get("class","").split())
    require(tuple(spec.key for spec in CATALOG)==("symbol","family","contract_readiness",
                                                  "market","currency","settlement"))
    headers = sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers]==[s.label for s in CATALOG]+["Detalle"])
    count = len(page.rows)
    pager = sole(nav for nav in panel.elements("nav") if "pager" in nav.attrs.get("class","").split())
    range_text = f"{page.offset+1}–{page.offset+count}" if count else "0"
    require(pager.attrs.get("aria-label")=="Paginación de "+TABLE_ID and
            normalize(sole(pager.elements("span")).text())==f"{range_text} de {number(page.total,0)}")
    targets = []
    if page.offset:
        targets.append((max(0,page.offset-10),"Mostrar menos"))
    if page.offset+count<page.total:
        targets.append((page.offset+10,"Mostrar 10 más"))
    links = pager.elements("a")
    require(len(links)==len(targets))
    for link,(offset,label) in zip(links,targets):
        url = urlsplit(link.attrs.get("href",""))
        require(link.attrs.get("aria-controls")==TABLE_ID and normalize(link.text())==label and
                not(url.scheme or url.netloc or url.fragment) and url.path==ROUTE and
                sorted(parse_qsl(url.query,keep_blank_values=True))==[("family",family),("offset",str(offset))])
    actual = sole(table.elements("tbody")).elements("tr")
    if not count:
        empty = sole(actual)
        require(empty.attrs.get("data-row")!="true" and len(empty.elements())==1
                and "empty" in sole(empty.elements("td")).attrs.get("class","").split()
                and not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    else:
        require(len(actual)==count)
    require(len(verified_keys) == count)
    row_source = detail_source = 0
    details = []
    seen = set()
    for index,(tr,target,verified) in enumerate(zip(actual,page.rows,verified_keys)):
        row = {**target,"_dataset":page.source,"_read_reason":page.reason}
        row_id = TABLE_ID+"-"+hashlib.sha256(f"{row['identity']}:{page.offset+index}".encode()).hexdigest()[:12]
        dialog_id = row_id+"-dialog"
        require(tr.attrs.get("data-row")=="true" and tr.attrs.get("id")==row_id and row_id not in seen and
                parser.id_counts[row_id]==parser.id_counts[dialog_id]==1)
        seen.add(row_id)
        cells = tr.elements("td")
        require([cell.attrs.get("data-label") for cell in cells]==[s.label for s in CATALOG]+["Detalle"])
        button = sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog = sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog")==button.attrs.get("aria-controls")==dialog.attrs.get("id")==dialog_id)
        body = sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class","").split())
        facts = sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class","").split()).elements("div")
        row_fields, detail_fields = [], []
        for cell,spec in zip(cells[:-1],CATALOG):
            expected=expected_value(row,spec)
            require(cell.signature()==expected)
            if spec.key in verified:
                row_source += 1
                if private_rows is not None:
                    row_fields.append(_private_field(spec, expected))
        specs = tuple(dict.fromkeys((*CATALOG,*catalog_detail(row))))
        detail_labels=[s.label for s in specs]
        require([normalize(sole(f.elements("dt")).text()) for f in facts]==detail_labels)
        for fact,spec in zip(facts,specs):
            expected=expected_value(row,spec)
            require(sole(fact.elements("dd")).signature()==expected)
            if CATALOGUE_SOURCE_ALIASES.get(spec.key,spec.key) in verified:
                detail_source += 1
                if private_rows is not None:
                    detail_fields.append(_private_field(spec,expected))
        append_private_catalogue_row(private_rows,row_id,row_fields,detail_fields,
                                     [s.label for s in CATALOG],detail_labels)
        details.append(len(specs))
    return {"row_identity_matches":count,"dialog_identity_matches":count,
            "row_source_field_matches":row_source,"dialog_source_field_matches":detail_source,
            "row_projection_field_matches":count*len(CATALOG),"dialog_projection_field_matches":sum(details),
            "detail_field_counts":details,"pager_parity":True}


def capture_family_render(database, *, family, now=None, offset=0,
                          expected_release_sha=None, expected_release_tree=None,
                          private_fields_sink=None):
    """Return redacted bounded proof; optional first-page private source facts.

    The trusted in-memory sink is called only after the guarded Store exits.
    Release coordinates are caller metadata, not runtime authentication.
    """
    result = {"schema":SCHEMA,"route":ROUTE,"table_id":TABLE_ID,"family":None,"source_kind":"SQL",
              "state":MISSING,"reason":None,"observed_at":None,"query_only":False,"read_only":True,
              "snapshot_transaction":False,"real_orders_sent":None,"provider_requests":0,
              "source_scope_complete":False,"table_source_fields_complete":False,"admission_authority":False,
              "candidate_evaluation_scope":"HISTORICAL_PERSISTED_PAGE_ONLY",
              "native_clock_scope":"LATEST_EXACT_PERSISTED_RECEIPTS_PAGE_ONLY",
              "strict_generation_state":MISSING,"current_admission_state":MISSING,"sector_cap_state":MISSING,
              "universal_sql_state":MISSING,"browser_same_document_state":MISSING,"runtime_binding_state":MISSING,
              "total_rows":None,"sampled_rows":None,"visible_rows":None,"page_offset":None,"page_limit":10,
              "row_identity_matches":None,"dialog_identity_matches":None,"row_source_field_matches":None,
              "dialog_source_field_matches":None,"row_projection_field_matches":None,
              "dialog_projection_field_matches":None,"detail_field_counts":None,"pager_parity":False,
              "candidate_evaluation_counts":None,"source_iol_identity_counts":None,
              "source_iol_market_clock_counts":None,"document_sha256":None,"cut_sha256":None,
              "source_revision_sha256":None,"capture_sha256":None}
    cut = now or datetime.now(timezone.utc)
    deadline = time.monotonic()+BUDGET_S
    try:
        private_rows=private_catalogue_rows(private_fields_sink,expected_release_sha,expected_release_tree,offset)
        need(type(family) is str and family in FAMILIES and type(offset) is int and 0<=offset<=100000
             and offset%10==0, "CATALOG_VARIANT_UNVERIFIED")
        need(isinstance(cut,datetime) and cut.utcoffset() is not None, "CATALOG_CUT_UNVERIFIED")
        result.update(family=family,observed_at=cut.astimezone(timezone.utc).isoformat())
        database=checked_path(database)
        identity=database.stat()
        with Store(database,now=cut) as store:
            need(not store.errors and store.connection is not None,"CATALOG_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                need(guard.valid(),"CATALOG_CUT_UNVERIFIED")
                result["real_orders_sent"]=0
                original_total,original_rows=source_page(c,family,offset)
                params={"family":family,"offset":str(offset)}
                projection=Projection(store,params)
                need(projection.market_provider=="IOL_REST","CATALOG_PROVIDER_UNVERIFIED")
                page=projection.catalog()
                verified,candidates,iol,market=compare_source(c,page,original_rows,original_total,family,offset,cut)
                need(guard.valid() and not store.errors,"CATALOG_CUT_UNVERIFIED")
                document,_=routes.build_page(ROUTE,params,database,_store=store)
                need(type(document) is str and len(document)<=MAX_DOCUMENT,"CATALOG_DOCUMENT_UNVERIFIED")
                raw=document.encode()
                need(len(raw)<=MAX_DOCUMENT and guard.valid() and not store.errors,"CATALOG_CUT_UNVERIFIED")
                observed=compare_render(document,page,family,verified,private_rows=private_rows)
                current=checked_path(database).stat()
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+
                        json.dumps(value,sort_keys=True,default=str,allow_nan=False).encode()).hexdigest()
                completed={**result,**observed,"state":"OBSERVED","snapshot_transaction":True,
                           "total_rows":original_total,"sampled_rows":len(original_rows),"visible_rows":len(page.rows),
                           "page_offset":offset,"candidate_evaluation_counts":candidates,
                           "source_iol_identity_counts":iol,"source_iol_market_clock_counts":market,
                           "document_sha256":hashlib.sha256(raw).hexdigest(),
                           "cut_sha256":digest(b"family-cut",[cut.isoformat(),identity.st_dev,identity.st_ino]),
                           "source_revision_sha256":digest(b"family-source",[original_rows,page.rows,candidates,iol,market])}
                completed["capture_sha256"]=digest(b"family-capture",completed)
                need(guard.valid() and (current.st_dev,current.st_ino)==(identity.st_dev,identity.st_ino),
                     "CATALOG_CUT_UNVERIFIED")
                verify_private_catalogue_rows(private_rows,completed["sampled_rows"],
                    observed["row_source_field_matches"],observed["dialog_source_field_matches"])
        if private_rows is not None:
            private_fields_sink({TABLE_ID:private_rows})
        return completed,raw
    except (RenderMismatch,Mismatch,SourceContradiction):
        return {**result,"state":"BLOQUEADO","reason":"CATALOG_SOURCE_OR_RENDER_MISMATCH"},None
    except Exception:
        # No private exception, raw row, path or provider payload in evidence.
        return {**result,"reason":"CATALOG_SOURCE_OR_CUT_UNVERIFIED"},None

"""Independent bounded decision-ledger read to the real /en-vivo/decisiones HTML.

Native and legacy sources are counted separately. A recorded gate or signal,
or a local PIT hash, is never a current admission/position/order certificate.
All HTML is ephemeral caller-only. The public receipt contains counts only.
"""
from datetime import datetime, timezone
from collections import Counter
import hashlib
import json
import secrets
import sqlite3
import time

from rc6_paper_causal_decision_receipt import read_verified_freeze
from rc6_runtime_default_contract import recorded_economics_mode
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.components import EVIDENCE, IDENTITY, fields as display_fields, number
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import DECISIONS
from rc6_trader_dashboard.views_live import _decision_detail, _reason_display
from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero
from scripts.rc6_trader_same_cut_position_render import (
    TableParser, RenderMismatch, _private_field, _release_sha, expected_value, normalize, require, sole)
from scripts.rc6_trader_sql_audit import Mismatch, SourceContradiction, clock, match, need, rows

SCHEMA = "rc6.trader-decisions-same-cut-render.v1"
ROUTE, TABLE_ID = "/en-vivo/decisiones", "main-table"
SIGNAL_SCHEMA = "rc6.trader-native-signals-same-cut-render.v1"
SIGNAL_ROUTE = "/analitica/senales"
# Independently declared public column/field contract; compare against actual
# renderer rather than selecting the expected fields from the returned DOM.
SIGNAL_COLUMNS = display_fields("symbol|Ticker;family|Familia;signal|Señal registrada;score|Puntaje|number;"
                                "final|Resultado PAPER;as_of|Reloj|datetime")
SIGNAL_DETAIL = display_fields("reason|Motivo;decision_source|Fuente;strategy|Versión de estrategia")
SOURCES = ("PRODUCTION_PAPER","PAPER","LEGACY_IMPORT")
SCOPE = "source IN ('PRODUCTION_PAPER','PAPER','LEGACY_IMPORT')"
NATIVE_SCOPE = "source='PRODUCTION_PAPER'"
GATE_COUNTS = ("gate_recorded","buy_candidate_without_gate","hold_without_gate","other_no_gate","schema_unverified")
RAW_FIELDS = ("id","source","strategy_version","decision_key","decided_at","symbol","action","score","reason")
GATE_FIELDS = ("id","evaluated_at","decision_key","symbol","technical_gate","ai_gate","patrimonial_gate","final_result","reason","paper_id")
RECEIPT_FIELDS = {"decision_key","captured_at","schema_version","payload_sha256","payload_json"}
QUOTE_FIELDS = ("symbol","asset_class","market","currency","settlement")
VISIBLE_IDENTITY = ("symbol","family","market","currency","settlement")
MISSING = "NO_VERIFICADO"
ABSENT = ("","UNKNOWN",MISSING,"UNAVAILABLE")
BUDGET_S = 5.0
MAX_DOCUMENT = 2*1024**2
SPECIAL_HOLD = ("IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY","IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED",
                "COLD_DISCOVERY_NO_SIGNAL_BUDGET","OBSERVATION_NO_SIGNAL_BUDGET")


def columns(c, table):
    return {r[1] for r in c.execute("PRAGMA table_info("+table+")")}


def json_object(raw):
    try:
        value = json.loads(raw) if raw is not None else {}
        return value if isinstance(value,dict) else {}
    except (ValueError,TypeError,RecursionError):
        return {}


def source_page(c,offset,*,native_only=False):
    scope=NATIVE_SCOPE if native_only else SCOPE
    population=dict.fromkeys(SOURCES,0)
    for source,count in c.execute("SELECT source,COUNT(*) FROM paper_decisions WHERE "+scope+" GROUP BY source"):
        need(source in population and type(count) is int and count>=0,"DECISION_PROVENANCE_DENOMINATOR_UNVERIFIED")
        population[source]=count
    total=sum(population.values())
    page=rows(c,"SELECT "+",".join(RAW_FIELDS)+""",
        CASE WHEN length(CAST(features_json AS BLOB))<=32768 THEN features_json END features_json,
        length(CAST(features_json AS BLOB)) feature_size FROM paper_decisions WHERE """+
        scope+" ORDER BY id DESC LIMIT 10 OFFSET ?",(offset,))
    need(type(total) is int and len(page)==min(10,max(0,total-offset)),"DECISION_DENOMINATOR_UNVERIFIED")
    for row in page:
        key=row["decision_key"]
        need(type(row["id"]) is int and row["id"]>0 and type(key) is str and 0<len(key)<=512 and
             type(row["symbol"]) is str and 0<len(row["symbol"])<=256 and
             (row["feature_size"] is None or row["feature_size"]<=32768),
             "DECISION_IDENTITY_UNVERIFIED")
        if c.execute("SELECT COUNT(*) FROM paper_decisions WHERE decision_key=?",(key,)).fetchone()[0]!=1:
            raise SourceContradiction("DECISION_KEY_AMBIGUOUS")
        if c.execute("SELECT COUNT(*) FROM paper_decisions WHERE id=?",(row["id"],)).fetchone()[0]!=1:
            raise SourceContradiction("DECISION_ID_AMBIGUOUS")
    return total,page,population


def source_gate(c,record,cut,gate_schema):
    if not gate_schema:
        return {}
    found=rows(c,"SELECT "+",".join(GATE_FIELDS)+""",
        CASE WHEN length(CAST(detail_json AS BLOB))<=32768 THEN detail_json END detail_json,
        length(CAST(detail_json AS BLOB)) detail_size FROM trade_gate_evaluations WHERE decision_key=? LIMIT 2""",
        (record["decision_key"],))
    if len(found)>1:
        raise SourceContradiction("DECISION_GATE_AMBIGUOUS")
    if not found:
        return {}
    gate=found[0]
    match(gate["symbol"]==record["symbol"],"DECISION_GATE_KEY_CONFLICT")
    stamp=clock(gate["evaluated_at"])
    need(type(gate["id"]) is int and gate["id"]>0 and stamp is not None and stamp<=cut
         and (gate["detail_size"] is None or gate["detail_size"]<=32768),"DECISION_GATE_CLOCK_UNVERIFIED")
    return gate


def reason_digest(table, record, stamp):
    if not isinstance(record.get("reason"),str) or not record["reason"]:
        return None
    return hashlib.sha256(json.dumps(["rc6.dashboard.decision-reason.v1",table,record["decision_key"],
                                      record["id"],record[stamp],record["reason"]],
                                     ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def source_pit(c,record,cut,pit_schema):
    if not pit_schema:
        return {},{}
    found=rows(c,"""SELECT decision_key,captured_at,schema_version,payload_sha256,
        CASE WHEN length(CAST(payload_json AS BLOB))<=131072 THEN payload_json END payload_json
        FROM decision_evidence_snapshots WHERE decision_key=? LIMIT 2""",(record["decision_key"],))
    if len(found)>1:
        raise SourceContradiction("DECISION_PIT_AMBIGUOUS")
    if not found:
        return {},{}
    receipt=found[0]
    raw=receipt["payload_json"]
    if not isinstance(raw,str) or hashlib.sha256(raw.encode()).hexdigest()!=receipt["payload_sha256"]:
        return {},{}
    pit=json_object(raw)
    if pit.get("decision_key")!=record["decision_key"]:
        return {},{}
    # A local hash does not prove custody. A mismatched or future persisted
    # clock, however, must not be promoted even if the display trusts it.
    stamp=clock(pit.get("captured_at"))
    need(pit.get("schema")==receipt["schema_version"]=="rc6.decision-inputs.v1" and
         stamp is not None and stamp==clock(receipt["captured_at"]) and stamp<=cut,"DECISION_PIT_CLOCK_UNVERIFIED")
    quote=pit.get("quote_used")
    if isinstance(quote,dict) and clock(quote.get("observed_at")) is not None:
        need(clock(quote["observed_at"])<=stamp,"DECISION_PIT_QUOTE_AFTER_CAPTURE")
    decision=pit.get("decision")
    if isinstance(decision,dict) and decision.get("symbol"):
        match(decision["symbol"]==record["symbol"],"DECISION_PIT_SYMBOL_CONFLICT")
    return receipt,pit


def identity(values):
    return tuple(str(values.get(k) or "").strip().upper() for k in QUOTE_FIELDS)


def source_identity(c,record,features,pit,cut,freeze_schema):
    fallback=identity({"symbol":record["symbol"],"asset_class":features.get("asset_class") or features.get("family"),
                       "market":features.get("market"),"currency":features.get("currency"),
                       "settlement":features.get("settlement")})
    quote=pit.get("quote_used")
    quote=quote if isinstance(quote,dict) else {}
    exact=identity(quote)
    exists=not set(exact).intersection(ABSENT)
    match(not any(a not in ABSENT and b not in ABSENT and a!=b for a,b in zip(exact,fallback)),
          "DECISION_QUOTE_IDENTITY_CONFLICT")
    decided,observed=clock(record["decided_at"]),clock(quote.get("observed_at"))
    if observed is not None:
        need(observed<=cut,"DECISION_QUOTE_FUTURE")
    trusted=exists and observed is not None and observed<=decided
    source="paper_decisions + decision_evidence_snapshots"
    if not trusted and freeze_schema and record["source"]=="PRODUCTION_PAPER" and record["action"] in ("BUY","SELL"):
        duplicate=c.execute("SELECT COUNT(*) FROM paper_causal_decision_freezes WHERE decision_key=?",
                            (record["decision_key"],)).fetchone()[0]
        if duplicate>1:
            raise SourceContradiction("DECISION_FREEZE_AMBIGUOUS")
        frozen,_,_=read_verified_freeze(c,record["decision_key"])
        if frozen and isinstance(frozen.get("identity"),list) and len(frozen["identity"])==5:
            values=tuple(frozen["identity"])
            frozen_at=clock(frozen.get("quote_observed_at"))
            if (not set(values).intersection(ABSENT) and frozen_at==decided and
                all(b in ABSENT or a==b for a,b in zip(values,fallback)) and (not exists or values==exact)):
                exact=values
                quote={**(frozen.get("quote_used") or {}),"observed_at":frozen.get("quote_observed_at"),
                       "book_at":frozen.get("quote_native_book_at")}
                observed=frozen_at
                trusted=True
                source="paper_decisions + paper_causal_decision_freezes"
    values=exact if trusted else tuple(v if v not in ABSENT else None for v in fallback)
    book=clock(quote.get("book_at"))
    return values, trusted, source if trusted else "paper_decisions", (
        quote.get("observed_at") if trusted else None), (
        quote.get("book_at") if trusted and book is not None and book<=observed else None)


def economics(record,gate,known_skip):
    """Only straightforward independently measurable stage states."""
    detail=json_object(gate.get("detail_json"))
    econ=detail.get("economics")
    if not isinstance(econ,dict) or not econ:
        precheck=(record["action"]=="BUY" and bool(set(detail)-{"reason"}) and "economics" not in detail and
                  tuple(gate.get(k) for k in ("technical_gate","ai_gate","patrimonial_gate","final_result"))==
                  ("APPROVE","NOT_USED","NOT_EVALUATED","BLOCKED"))
        state="NOT_EVALUATED" if known_skip or precheck else MISSING
    elif econ.get("error"):
        state="ECONOMICS_UNAVAILABLE"
    elif econ.get("quantity_pending") is True:
        state="PENDING_QUANTITY"
    elif econ.get("paper_model") and econ.get("passed") is not False:
        # Specialized model computations (e.g. debt liquidity) are not
        # independently verified by this bridge.
        return None,None
    elif type(econ.get("passed")) is bool:
        state="PASS" if econ["passed"] else "FAIL"
    else:
        state=econ.get("state") or MISSING
    mode=detail.get("economics_mode")
    display=state
    if state in ("PASS","FAIL"):
        display=f"{state} · "+(mode if recorded_economics_mode(mode) is not None else "modo sin acreditar")
    return state,display


def compare_source(c,page,source,total,offset,cut):
    need(page.state=="AVAILABLE" and not page.reason,"DECISION_PROJECTION_UNAVAILABLE")
    match(page.total==total and page.offset==offset and len(page.rows)==len(source),"DECISION_DENOMINATOR_MISMATCH")
    gate_schema=(set(GATE_FIELDS)|{"detail_json"}) <= columns(c,"trade_gate_evaluations")
    pit_schema=RECEIPT_FIELDS <= columns(c,"decision_evidence_snapshots")
    freeze_schema={"decision_key","freeze_payload_json","freeze_sha256"} <= columns(c,"paper_causal_decision_freezes")
    source_counts=dict.fromkeys(SOURCES,0)
    gate_counts=dict.fromkeys(GATE_COUNTS,0)
    native_quotes=native_first=0
    measured=[]
    for raw,target in zip(source,page.rows):
        at=clock(raw["decided_at"])
        need(at is not None and at<=cut,"DECISION_CLOCK_UNVERIFIED")
        native=raw["source"]=="PRODUCTION_PAPER"
        source_counts[raw["source"]]+=1
        fields=set()
        for key in ("id","decision_key","symbol","decided_at","action","strategy_version"):
            match(target.get(key)==raw[key],"DECISION_NATIVE_FIELD_MISMATCH")
            fields.add(key)
        match(target.get("decision_source")==raw["source"] and target.get("as_of")==raw["decided_at"] and
              target.get("native_reason")==raw["reason"] and target.get("entry_authority") in (None,MISSING),
              "DECISION_PROVENANCE_MISMATCH")
        fields.update(("decision_source","as_of","native_reason"))
        features=json_object(raw["features_json"])
        match(target.get("features")==features,"DECISION_FEATURES_MISMATCH")
        gate=source_gate(c,raw,cut,gate_schema)
        if gate_schema:
            match(all(target.get("gates",{}).get(k)==gate.get(k) for k in GATE_FIELDS) and
                  bool(target.get("gates"))==bool(gate) and
                  target.get("gates",{}).get("detail_json")==gate.get("detail_json"),
                  "DECISION_GATE_FIELDS_MISMATCH")
        else:
            need(not target.get("gates"),"DECISION_GATE_SCHEMA_PARTIAL")
        receipt,pit=source_pit(c,raw,cut,pit_schema)
        if pit_schema:
            match(target.get("evidence")==pit,"DECISION_PIT_PAYLOAD_MISMATCH")
        else:
            need(not target.get("evidence"),"DECISION_PIT_SCHEMA_PARTIAL")
        outcome=gate.get("final_result") or raw["action"] or MISSING
        reason=gate.get("reason") or raw["reason"]
        table="trade_gate_evaluations" if gate.get("reason") else "paper_decisions"
        digest=reason_digest(table,gate if gate.get("reason") else raw,
                             "evaluated_at" if gate.get("reason") else "decided_at")
        gate_digest=reason_digest("trade_gate_evaluations",gate,"evaluated_at")
        skipped=gate_schema and not gate and raw["action"]=="HOLD"
        expected_version=("ESQUEMA_DE_EVALUACION_SIN_ACREDITAR" if not gate_schema else
                          ("VERSION_AL_CORTE" if gate_digest else "VERSION_SIN_ACREDITAR") if gate else
                          "SIN_EVALUACION_DE_ENTRADA_AL_CORTE" if skipped else "SIN_RECIBO_DE_EVALUACION_AL_CORTE")
        match(target.get("reason")==reason and target.get("reason_source")==table and
              target.get("reason_version")==digest and target.get("gate_reason_version")==gate_digest and
              target.get("gate_version_state")==expected_version and
              target.get("gate_version_id")== (gate.get("id") if gate_digest else None) and
              target.get("gate_version_at")== (gate.get("evaluated_at") if gate_digest else None),
              "DECISION_REASON_VERSION_MISMATCH")
        fields.update(("reason","reason_source","gate_version_state"))
        if digest: fields.add("reason_version")
        if gate_digest: fields.update(("gate_version_id","gate_version_at"))
        expected_display="BUY_CANDIDATE" if raw["action"]=="BUY" and not gate.get("final_result") else outcome
        if raw["action"]=="HOLD" and reason in SPECIAL_HOLD:
            expected_display=("OBSERVATION_PAIR_UNVERIFIED" if reason=="IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED"
                              else "OBSERVATION_ONLY")
        match(target.get("final")==outcome and target.get("result_display")==expected_display and
              target.get("risk")== (gate.get("patrimonial_gate") or ("NOT_EVALUATED" if skipped else MISSING)),
              "DECISION_ADMISSION_STAGE_MISMATCH")
        fields.update(("result_display","final","risk"))
        if raw["action"]!="HOLD" or reason not in SPECIAL_HOLD:
            if not (raw["action"]=="HOLD" and str(reason).startswith("EXIT_")):
                match(target.get("signal")== (gate.get("technical_gate") or MISSING),"DECISION_SIGNAL_MISMATCH")
                fields.add("signal")
            match(target.get("score")==raw["score"],"DECISION_SCORE_MISMATCH")
            fields.add("score")
        if not (raw["action"]=="HOLD" and str(reason).startswith("STRATEGY_NOT_VALIDATED:")):
            match(target.get("strategy")==raw["strategy_version"],"DECISION_STRATEGY_MISMATCH")
            fields.add("strategy")
        state,display=economics(raw,gate,skipped)
        if state is not None:
            match(target.get("economics")==state and target.get("economics_display")==display,
                  "DECISION_ECONOMIC_STAGE_MISMATCH")
            fields.add("economics_display")
        values,exact,origin,received,book=source_identity(c,raw,features,pit,cut,freeze_schema)
        match(tuple(target.get(k) for k in VISIBLE_IDENTITY[1:])==tuple(values[1:]) and
              target.get("source")==origin and target.get("receipt_clock")==received and
              target.get("provider_clock")==book,"DECISION_QUOTE_PROVENANCE_MISMATCH")
        fields.update(k for k,v in zip(VISIBLE_IDENTITY,values) if v is not None)
        fields.add("source")
        if received: fields.add("receipt_clock")
        if book: fields.add("provider_clock")
        if exact:
            match(target.get("identity")==json.dumps(values,separators=(",",":")),"DECISION_QUOTE_KEY_MISMATCH")
        else:
            match(not target.get("identity"),"DECISION_UNVERIFIED_QUOTE_PROMOTED")
        first=pit.get("decision") if isinstance(pit.get("decision"),dict) else {}
        first_ok=(pit.get("capture_phase")=="NATIVE_DECISION" and first.get("symbol")==raw["symbol"]
                  and isinstance(first.get("reason"),str) and bool(first["reason"]))
        match(target.get("first_capture_reason")== (first.get("reason") if first_ok else None) and
              target.get("first_capture_at")== (pit.get("captured_at") if first_ok else None) and
              target.get("first_capture_sha256")== (receipt.get("payload_sha256") if first_ok else None),
              "DECISION_FIRST_CAPTURE_MISMATCH")
        if first_ok: fields.update(("first_capture_reason","first_capture_at","first_capture_sha256"))
        if native:
            native_quotes+=int(exact)
            native_first+=int(first_ok)
            gate_counts[("schema_unverified" if not gate_schema else "gate_recorded" if gate else
                         "buy_candidate_without_gate" if raw["action"]=="BUY" else
                         "hold_without_gate" if skipped else "other_no_gate")]+=1
        measured.append(fields)
    return measured,source_counts,gate_counts,native_quotes,native_first


def compare_render(document,page,measured,*,native_only=False,private_rows=None):
    route=SIGNAL_ROUTE if native_only else ROUTE
    visible_columns=SIGNAL_COLUMNS if native_only else DECISIONS
    parser=TableParser(TABLE_ID+"-panel",target_tag="section")
    panel=parser.result(document)
    table=sole(t for t in panel.elements("table") if t.attrs.get("id")==TABLE_ID)
    require(parser.id_counts[TABLE_ID]==1 and "terminal-table" in table.attrs.get("class","").split())
    require(tuple(s.key for s in visible_columns)==(("symbol","family","signal","score","final","as_of") if native_only else
            ("decided_at","symbol","result_display","strategy","economics_display","first_filter")))
    headers=sole(sole(table.elements("thead")).elements("tr")).elements("th")
    require([normalize(h.text()) for h in headers]==[s.label for s in visible_columns]+["Detalle"])
    count=len(page.rows)
    pager=sole(nav for nav in panel.elements("nav") if "pager" in nav.attrs.get("class","").split())
    span=f"{page.offset+1}–{page.offset+count}" if count else "0"
    require(pager.attrs.get("aria-label")=="Paginación de "+TABLE_ID and
            normalize(sole(pager.elements("span")).text())==f"{span} de {number(page.total,0)}")
    links=[]
    if page.offset: links.append((max(0,page.offset-10),"Mostrar menos"))
    if page.offset+count<page.total: links.append((page.offset+10,"Mostrar 10 más"))
    actual_links=pager.elements("a")
    require(len(actual_links)==len(links))
    for link,(offset,label) in zip(actual_links,links):
        require(link.attrs.get("href")==route+"?offset="+str(offset) and
                link.attrs.get("aria-controls")==TABLE_ID and normalize(link.text())==label)
    trs=sole(table.elements("tbody")).elements("tr")
    if count:
        require(len(trs)==count)
    else:
        empty=sole(trs)
        require(empty.attrs.get("data-row")!="true" and len(empty.elements())==1 and
                "empty" in sole(empty.elements("td")).attrs.get("class","").split() and
                not list(empty.descendants("button")) and not list(empty.descendants("dialog")))
    row_source=detail_source=0
    details=[]
    seen=set()
    identity_specs=tuple(s for s in IDENTITY if s.key not in {x.key for x in visible_columns})
    for index,(tr,target,fields) in enumerate(zip(trs,page.rows,measured)):
        row={**target,"_dataset":page.source,"_read_reason":page.reason}
        row_id=TABLE_ID+"-"+hashlib.sha256(f"{row['decision_key']}:{page.offset+index}".encode()).hexdigest()[:12]
        dialog_id=row_id+"-dialog"
        require(tr.attrs.get("data-row")=="true" and tr.attrs.get("id")==row_id and row_id not in seen and
                parser.id_counts[row_id]==parser.id_counts[dialog_id]==1)
        seen.add(row_id)
        cells=tr.elements("td")
        require([c.attrs.get("data-label") for c in cells]==[s.label for s in visible_columns]+["Detalle"])
        button=sole(b for b in tr.descendants("button") if "data-detail-dialog" in b.attrs)
        dialog=sole(tr.descendants("dialog"))
        require(button.attrs.get("data-detail-dialog")==button.attrs.get("aria-controls")==dialog.attrs.get("id")==dialog_id)
        body=sole(n for n in dialog.elements("div") if "dialog-body" in n.attrs.get("class","").split())
        facts=sole(n for n in body.elements("dl") if "facts" in n.attrs.get("class","").split()).elements("div")
        specs=tuple(dict.fromkeys((*identity_specs,*visible_columns,*(SIGNAL_DETAIL if native_only else _decision_detail(row)),
                                   *(EVIDENCE if native_only else ()))))
        require([normalize(sole(f.elements("dt")).text()) for f in facts]==[s.label for s in specs])
        # Signals currently present two distinct facts labelled "Fuente".
        # Static ordinal parity is still checked, but a private browser field
        # plan keyed by label cannot unambiguously select either. Do not count
        # these as browser-comparable independent values.
        detail_labels=Counter(s.label for s in specs)
        private_row={"row_id":row_id,"row_fields":[],"detail_fields":[]}
        for cell,spec in zip(cells[:-1],visible_columns):
            expected=expected_value(row,spec)
            require(cell.signature()==expected)
            if private_rows is not None and spec.key in fields:
                private_row["row_fields"].append(_private_field(spec,expected))
        for fact,spec in zip(facts,specs):
            expected=expected_value(row,spec)
            require(sole(fact.elements("dd")).signature()==expected)
            if private_rows is not None and spec.key in fields and detail_labels[spec.label]==1:
                private_row["detail_fields"].append(_private_field(spec,expected))
        if private_rows is not None:
            private_rows.append(private_row)
        row_source+=sum(s.key in fields for s in visible_columns)
        detail_source+=sum(s.key in fields and detail_labels[s.label]==1 for s in specs)
        details.append(len(specs))
    return {"row_identity_matches":count,"dialog_identity_matches":count,
            "row_source_field_matches":row_source,"dialog_source_field_matches":detail_source,
            "row_projection_field_matches":count*len(visible_columns),"dialog_projection_field_matches":sum(details),
            "detail_field_counts":details,"pager_parity":True}


def capture_decision_render(database, *, now=None, offset=0,expected_release_sha=None,
                            expected_release_tree=None,private_fields_sink=None):
    """Existing mixed native/historical decision scope; never entry authority."""
    return _capture(database,now=now,offset=offset,native_only=False,
                    expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree,
                    private_fields_sink=private_fields_sink)


def capture_signal_render(database, *, now=None, offset=0,expected_release_sha=None,
                          expected_release_tree=None,private_fields_sink=None):
    """Independent native-only factual signal table; one guarded SQL cut."""
    return _capture(database,now=now,offset=offset,native_only=True,
                    expected_release_sha=expected_release_sha,expected_release_tree=expected_release_tree,
                    private_fields_sink=private_fields_sink)


def _capture(database, *, now,offset,native_only,expected_release_sha,expected_release_tree,
             private_fields_sink):
    route=SIGNAL_ROUTE if native_only else ROUTE
    result={"schema":SIGNAL_SCHEMA if native_only else SCHEMA,"route":route,"table_id":TABLE_ID,"state":MISSING,"reason":None,
            "source_kind":"SQL","row_grain":"DECISION_KEY_NOT_CONTRACT_IDENTITY",
            "native_quote_scope":"LOCAL_RECEIPT_EXACT_KEY_CAUSAL_OBSERVATION_NOT_EXECUTABLE_BOOK",
            "source_scope_complete":False,"table_source_fields_complete":False,
            "admission_authority":False,"current_admission_state":MISSING,"universal_sql_state":MISSING,
            "browser_same_document_state":MISSING,"runtime_binding_state":MISSING,"query_only":False,
            "read_only":True,"snapshot_transaction":False,"provider_requests":0,"real_orders_sent":None,
            "observed_at":None,"total_rows":None,"sampled_rows":None,"visible_rows":None,"page_offset":None,
            "page_limit":10,"population_source_counts":None,"page_source_counts":None,"native_gate_counts":None,"native_exact_quote_receipts":None,
            "native_first_capture_receipts":None,"row_identity_matches":None,"dialog_identity_matches":None,
            "row_source_field_matches":None,"dialog_source_field_matches":None,"row_projection_field_matches":None,
            "dialog_projection_field_matches":None,"detail_field_counts":None,"pager_parity":False,
            "cut_sha256":None,"source_revision_sha256":None,"document_sha256":None,"capture_sha256":None}
    cut=now or datetime.now(timezone.utc)
    deadline=time.monotonic()+BUDGET_S
    try:
        need(not (expected_release_sha is not None or expected_release_tree is not None or private_fields_sink is not None)
             or (_release_sha(expected_release_sha) and _release_sha(expected_release_tree)),"DECISION_RELEASE_METADATA_UNVERIFIED")
        need(private_fields_sink is None or callable(private_fields_sink),"DECISION_PRIVATE_FIELDS_UNVERIFIED")
        private_rows=[] if private_fields_sink is not None else None
        need(type(offset) is int and 0<=offset<=100000 and offset%10==0,"DECISION_OFFSET_UNVERIFIED")
        need(isinstance(cut,datetime) and cut.utcoffset() is not None,"DECISION_CUT_UNVERIFIED")
        result["observed_at"]=cut.astimezone(timezone.utc).isoformat()
        database=checked_path(database)
        inode=database.stat()
        with Store(database,now=cut) as store:
            need(not store.errors and store.connection is not None,"DECISION_CUT_UNVERIFIED")
            c=store.connection
            with store.guard_snapshot(deadline) as guard:
                result["query_only"]=True
                if not exact_paper_ledger_zero(c):
                    return {**result,"state":"BLOQUEADO","reason":"PAPER_LEDGER_ZERO_UNVERIFIED"},None
                need(guard.valid(),"DECISION_CUT_UNVERIFIED")
                result["real_orders_sent"]=0
                total,records,population=source_page(c,offset,native_only=native_only)
                params={"offset":str(offset)}
                page=Projection(store,params).decisions(paper_only=native_only)
                measured,source_counts,gate_counts,quotes,first=compare_source(c,page,records,total,offset,cut)
                need(guard.valid() and not store.errors,"DECISION_CUT_UNVERIFIED")
                document,_=routes.build_page(route,params,database,_store=store)
                need(type(document) is str and len(document)<=MAX_DOCUMENT,"DECISION_DOCUMENT_UNVERIFIED")
                raw=document.encode()
                need(len(raw)<=MAX_DOCUMENT and guard.valid() and not store.errors,"DECISION_CUT_UNVERIFIED")
                visible=page if native_only else _reason_display(page,decision=True)
                observed=compare_render(document,visible,measured,native_only=native_only,private_rows=private_rows)
                current=checked_path(database).stat()
                nonce=secrets.token_bytes(32)
                def digest(domain,value):
                    return hashlib.sha256(domain+b"\0"+nonce+b"\0"+
                         json.dumps(value,sort_keys=True,default=str,allow_nan=False).encode()).hexdigest()
                completed={**result,**observed,"state":"OBSERVED","snapshot_transaction":True,
                           "total_rows":total,"sampled_rows":len(records),"visible_rows":len(visible.rows),
                           "page_offset":offset,"population_source_counts":population,"page_source_counts":source_counts,"native_gate_counts":gate_counts,
                           "native_exact_quote_receipts":quotes,"native_first_capture_receipts":first,
                           "document_sha256":hashlib.sha256(raw).hexdigest(),
                           "cut_sha256":digest(b"decision-cut",[cut.isoformat(),inode.st_dev,inode.st_ino,route]),
                           "source_revision_sha256":digest(b"decision-source",[route,total,records,page.rows])}
                completed["capture_sha256"]=digest(b"decision-capture",completed)
                need(guard.valid() and (current.st_dev,current.st_ino)==(inode.st_dev,inode.st_ino),"DECISION_CUT_UNVERIFIED")
                if private_rows is not None:
                    require(len(private_rows)==len(records)
                            and sum(len(row["row_fields"]) for row in private_rows)==observed["row_source_field_matches"]
                            and sum(len(row["detail_fields"]) for row in private_rows)==observed["dialog_source_field_matches"])
        if private_rows is not None:
            private_fields_sink({TABLE_ID:private_rows})
        return completed,raw
    except (RenderMismatch,Mismatch,SourceContradiction):
        return {**result,"state":"BLOQUEADO","reason":"DECISION_SOURCE_OR_RENDER_MISMATCH"},None
    except Exception:
        return {**result,"reason":"DECISION_SOURCE_OR_CUT_UNVERIFIED"},None

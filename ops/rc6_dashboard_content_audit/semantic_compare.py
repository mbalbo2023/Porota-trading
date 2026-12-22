"""Interpret actual visible text against bounded independent SQL facts."""
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import re
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

ART=ZoneInfo("America/Argentina/Buenos_Aires")
PREFIX="PnL de cierres PAPER hoy · "
MONEY_FMT=re.compile(r"[-+]?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
ERROR_TEXT=("Error 500","Traceback (most recent call last)","NaN","undefined","[object Object]","Invalid Date")

def norm(text):
    return " ".join((text or "").split())

def money(value,currency="",decimals=2):
    amount=Decimal(str(value))
    assert amount.is_finite()
    return format(amount,f",.{decimals}f").translate(str.maketrans(",.",".,"))+(" "+currency if currency else "")

def key(text):
    return hashlib.sha256(text.encode()).hexdigest()

def stamp(value):
    d=datetime.fromisoformat(value.replace("Z","+00:00"))
    assert d.utcoffset() is not None
    return d.astimezone(ART)

def clock(value,year=True):
    return stamp(value).strftime(("%d/%m/%Y" if year else "%d/%m")+" %H:%M:%S ART")

def extract_cards(root):
    return root.evaluate("""n => Array.from(n.querySelectorAll('article.metric-card')).filter(k=>k.getClientRects().length).map(c=>{
        const v=c.querySelector('.metric-value').cloneNode(true);
        v.querySelectorAll('.sr-only').forEach(e=>e.remove());
        const norm=t=>t.replace(/\\s+/g,' ').trim();
        return [norm(c.querySelector('h2').innerText),norm(v.textContent),norm(c.querySelector('p').innerText)];
    })""")

def home(cards,snapshot):
    checks={}
    for currency,ref in snapshot["balances"].items():
        for label,k in (("Caja disponible","cash"),("Patrimonio PAPER","equity"),("Exposición","exposure")):
            checks[f"{k}_{currency}"]=[v for title,v,_ in cards if title==f"{label} · {currency}"]==[money(ref[k],currency)]
    for label in ("Caja disponible","Patrimonio PAPER","Exposición"):
        currencies=[t.removeprefix(label+" · ") for t,_,_ in cards if t.startswith(label+" · ")]
        checks[f"currencies_{label.split()[0]}"]=Counter(currencies)==Counter(snapshot["balances"].keys())
    checks["open"]=[v for t,v,_ in cards if t=="Operaciones abiertas"]==[money(snapshot["open"])]
    actual=Counter()
    for title,amount,subtitle in cards:
        if not title.startswith(PREFIX):
            continue
        try:
            currency,version=title.removeprefix(PREFIX).split(" · ",1)
            match=re.fullmatch(r"Cerradas: (\d+) · Costos: ([0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?)",subtitle)
            if not match:
                raise ValueError("SUBTITLE")
            actual[currency,key(version),int(match[1]),amount,Decimal(match[2])]+=1
        except (ValueError,InvalidOperation):
            actual["INVALID"]+=1
    # Home shows first ten groups; latest Performance verifies totals for all.
    expected=Counter((r["currency"],r["strategy"],r["n"],money(r["net"],r["currency"]),Decimal(r["fees"]))
                     for r in snapshot["today"]["groups"][:10])
    checks["close_groups"]=actual==expected
    if not expected:
        checks["empty_close_message"]=any(title=="PnL de cierres PAPER hoy por moneda/estrategia"
            and "0,00" not in value and bool(subtitle.strip()) for title,value,subtitle in cards)
    return {"matched":all(checks.values()),"checks":checks,"groups_compared":sum(expected.values()),
            "groups_in_sql":len(snapshot["today"]["groups"])}

def performance(root,snapshot):
    panels=root.evaluate("""n => [...n.querySelectorAll('section.panel')].filter(s=>s.querySelector(':scope > h2')?.innerText.startsWith('Totales del período · ')).map(s=>{
      const labels=[...s.querySelectorAll('article.metric-card')].map(c=>{
        const v=c.querySelector('.metric-value').cloneNode(true);v.querySelectorAll('.sr-only').forEach(x=>x.remove());
        const norm=t=>t.replace(/\\s+/g,' ').trim();
        return [norm(c.querySelector('h2').innerText),norm(v.textContent),norm(c.querySelector('p').innerText)];
      }); return [s.querySelector(':scope > h2').innerText,labels]
    })""")
    body=norm(root.inner_text())
    latest=datetime.fromisoformat(snapshot["latest_day"]).strftime("%d/%m/%Y")
    checks={"period":f"Período ART · {latest} al {latest}" in body}
    expected=snapshot["latest"]["currencies"]
    actual={}
    for title,cards in panels:
        currency=title.removeprefix("Totales del período · ")
        if currency not in expected or currency in actual:
            checks["unexpected_currency_panel"]=False
            continue
        ref=expected[currency]
        if len({x[0] for x in cards})!=len(cards):
            checks[f"duplicate_{currency}"]=False
        actual[currency]=cards
        by_label={label:(value,subtitle) for label,value,subtitle in cards}
        wins=money(100*ref["wins"]/ref["n"])+" %"
        # The net win rate is exactly factual positive net closes / all closes.
        checks[f"net_{currency}"]=by_label.get("Resultado neto",(None,))[0]==money(ref["net"],currency)
        win=next((by_label[k] for k in ("Win rate","Win rate neto PAPER") if k in by_label),(None,None))
        checks[f"win_{currency}"]=win==(wins,f"{ref['wins']} ganadoras de {ref['n']} cierres PAPER")
        checks[f"fees_{currency}"]=by_label.get("Costos",(None,))[0]==money(ref["fees"],currency)
        checks[f"last_{currency}"]=by_label.get("Último cierre",(None,))[0]==clock(ref["last"])
    checks["currency_scope"]=set(actual)==set(expected)
    return {"matched":all(checks.values()),"checks":checks,"close_count":snapshot["latest"]["count"],
            "currency_count":len(expected)}

def read_fund_rows(root,kind,deadline):
    import time
    from playwright.sync_api import Error
    selector='details[data-fund-movement="REDEEMED"]' if kind=="redeemed" else 'details[data-fund-movement]:not([data-fund-movement="REDEEMED"])'
    observations=[]
    for detail in root.locator(selector).all():
        if time.monotonic()>=deadline:
            raise ValueError("FUND_PAGE_DEADLINE")
        control=detail.locator("summary").first
        was_open=detail.evaluate("n=>n.open")
        if not was_open:
            control.click(timeout=1800)
        if not detail.evaluate("n=>n.open") or not detail.locator("dl").is_visible():
            raise ValueError("FUND_DETAIL_NOT_VISUAL")
        observations.append(detail.evaluate("""item=>[item.dataset.fundInstrument,item.dataset.fundMovement,
            Object.fromEntries([...item.querySelectorAll('dt')].filter(d=>d.getClientRects().length)
            .map(d=>[d.innerText.trim(),d.nextElementSibling.innerText.trim()]))]"""))
        if not was_open:
            control.click(timeout=1800)
    return observations

def full_ledger(items,book):
    if len(items)!=len(book):
        return False
    for (symbol,state,fields),record in zip(items,book,strict=True):
        if (symbol,state)!=(record["symbol"],record["state"]):
            return False
        if fields.get("Suscripción")!=clock(record["opened"]) or fields.get("Importe aplicado al ciclo")!=money(record["principal"],"ARS"):
            return False
        if state=="REDEEMED":
            if (fields.get("Efectivo acreditado")!=money(record["credit"],"ARS")
                or fields.get("Resultado realizado")!=money(record["realized"],"ARS")
                or fields.get("Acreditación")!=clock(record["credited"])):
                return False
        elif any(k in fields for k in ("Acreditación","Efectivo acreditado","Resultado realizado")):
            return False
        if not fields.get("Secuencia"):
            return False
    return True

def fund_ledger(root,page,base,snapshot,deadline):
    """Each category has independent pagination; follow only rendered links."""
    counts=[len(snapshot["book"][k]) for k in ("active","redeemed")]
    checks={}
    records_read=0
    for kind,label,field in (("active","ciclos activos","fci_activos"),("redeemed","rescates acreditados","fci_rescates")):
        page.goto(base+"/trading/tesoreria",wait_until="domcontentloaded",timeout=8500)
        box=root.locator("[data-fund-ledger]")
        checks[f"count_{kind}"]=box.locator("h3[data-fund-count]").evaluate_all("ns=>ns.map(n=>Number(n.dataset.fundCount))")==counts
        expected=snapshot["book"][kind]
        offset=0
        while True:
            items=read_fund_rows(box,kind,deadline)
            book=expected[offset:offset+10]
            checks[f"{kind}_{offset}"]=full_ledger(items,book)
            records_read+=len(items)
            more=box.get_by_role("link",name=f"Siguientes · {label}",exact=True)
            if offset+10>=len(expected):
                checks[f"end_{kind}"]=more.count()==0
                break
            if more.count()!=1 or not more.is_visible():
                checks[f"link_{kind}_{offset}"]=False
                break
            target=urlsplit(more.get_attribute("href") or "")
            q=parse_qs(target.query)
            if (target.netloc or target.scheme or target.path!="/trading/tesoreria"
                    or q.get(field)!=[str(offset+10)] or set(q)-{"fci_activos","fci_rescates"}):
                checks[f"link_{kind}_{offset}"]=False
                break
            # Never fabricate the next URL or loop on unchanged offsets.
            more.click(timeout=4000)
            page.wait_for_url(lambda u: urlsplit(str(u)).path==target.path and parse_qs(urlsplit(str(u)).query)==q,
                              wait_until="domcontentloaded",timeout=7500)
            offset+=10
    return {"matched":all(checks.values()) and records_read==sum(counts),
            "checks":checks,"records_read":records_read,"records_expected":sum(counts)}

def row_expectations(root):
    return root.evaluate("""n=>{
      const visible=e=>{
        if(!e.getClientRects().length||getComputedStyle(e).visibility!=='visible'||e.closest('dialog:not([open]),[hidden]'))return false;
        for(let p=e.parentElement;p;p=p.parentElement){
          if(p.tagName==='DETAILS'&&!p.open){
            const summary=[...p.children].find(c=>c.tagName==='SUMMARY');
            if(!summary||!summary.contains(e))return false;
          }
        }
        return true;
      };
      return Object.fromEntries([...n.querySelectorAll('tr[data-row=true] button[data-detail-dialog]')].filter(visible).map(b=>[
        b.getAttribute('aria-controls'),[...b.closest('tr').querySelectorAll('td[data-label]:not([data-label="Detalle"])')].filter(visible).map(c=>[c.dataset.label,c.innerText])
      ]));
    }""")

def interpret(item,expected_rows,header):
    """Every visible text block and associated controls processed; only counts leave RAM."""
    blocks=[header,item["surface"]]+[d["content"] for d in item["dialogs"]]+item["disclosures"]
    numeric_total=numeric_mismatch=clock_total=clock_mismatch=win_total=win_mismatch=0
    for block in blocks:
        for _,raw,visible in block["structured"]:
            numeric_total+=1
            try:
                val=Decimal(raw)
                shown=norm(visible)
                parsed=Decimal(shown.replace(".","").replace(",","."))
                assert val.is_finite() and parsed.is_finite() and MONEY_FMT.fullmatch(shown) and val==parsed
            except (AssertionError,InvalidOperation,TypeError,ValueError):
                numeric_mismatch+=1
        for shown,raw in block["clocks"]:
            clock_total+=1
            try:
                assert norm(shown) in (clock(raw),clock(raw,year=False))
            except (AssertionError,TypeError,ValueError,OverflowError):
                clock_mismatch+=1
        for label,shown in block["fields"]:
            if ("win rate" in label.lower() or "hit rate" in label.lower()) and re.fullmatch(MONEY_FMT.pattern+r"\s*%",norm(shown)):
                win_total+=1
                v=Decimal(norm(shown).rstrip("%").strip().replace(".","").replace(",","."))
                win_mismatch+=int(not 0<=v<=100)
    details={d["target"]:d for d in item["dialogs"]}
    row_mismatch=0
    for target,cells in expected_rows.items():
        fact=details.get(target,{}).get("content",{}).get("fields",())
        rows={(norm(k),norm(v)) for k,v in fact}
        if not all((norm(k),norm(v)) in rows for k,v in cells):
            row_mismatch+=1
    body="\n".join(x["text"] for x in blocks)
    summary=dict(text_characters=len(body),fields=sum(len(x["fields"]) for x in blocks),
         tables=sum(len(x["tables"]) for x in blocks),numeric_compared=numeric_total,numeric_mismatch=numeric_mismatch,
         clocks_compared=clock_total,clock_mismatch=clock_mismatch,
         closed_disclosure_clocks_excluded=sum(x.get("closed_disclosure_clocks_excluded",0) for x in blocks),
         closed_disclosure_clocks_blank=sum(x.get("closed_disclosure_clocks_blank",0) for x in blocks),
         win_rates_compared=win_total,win_mismatch=win_mismatch,
         rows_compared=len(expected_rows),row_mismatch=row_mismatch,detail_controls=item["detail_controls"],
         details_read=len(item["dialogs"]),disclosure_controls=item["disclosure_controls"],
         disclosures_read=len(item["disclosures"]),interaction_failures=len(item["failed"]),
         apparent_render_errors=[term for term in ERROR_TEXT if re.search(r"(?<!\w)"+re.escape(term)+r"(?!\w)",body,re.I)])
    summary["verified"]=bool(item["surface"]["text"].strip()) and not any(summary[k] for k in ("numeric_mismatch","clock_mismatch",
        "win_mismatch","row_mismatch","interaction_failures","apparent_render_errors")) and summary["detail_controls"]==summary["details_read"] and summary["disclosure_controls"]==summary["disclosures_read"]
    return summary

def current_capacity_checks(fields, current_text, cut, sector_text, ref, lower, upper):
    """Compare visible text with the independent SQL facts (never renderer data)."""
    checks={"current_sql_observed":ref.get("state")=="OBSERVED"}
    if not checks["current_sql_observed"]:
        return checks
    labels={"spot":"Spot abiertas", "futures":"Futuros activos", "funds":"FCI comprometidos o en tenencia/rescate",
            "total":"Posiciones registradas que ocupan cupo", "cap":"Tope técnico de emergencia configurado",
            "remaining":"Margen técnico respecto del inventario registrado"}
    fields=[(norm(k),norm(v)) for k,v in fields]
    current_text,sector_text=norm(current_text),norm(sector_text)
    for key_name,label in labels.items():
        checks[f"current_{key_name}"]=[v for k,v in fields if k==label]==[money(ref[key_name],decimals=0)]
    try:
        checks["current_cut_bracket"]=stamp(lower)<=stamp(cut)<=stamp(upper)
        checks["current_cut_visible"]=[v for k,v in fields if k=="Corte de consulta"]==[clock(cut)]
        checks["sector_cut_day"]=stamp(cut).date().isoformat()==ref["day"]
    except (AssertionError,TypeError,ValueError,AttributeError,OverflowError):
        checks.update(current_cut_bracket=False,current_cut_visible=False,sector_cut_day=False)
    basis=("Derivado del freno diario blando y el riesgo por operación de referencia" if ref["basis"]=="DERIVED"
           else "Tope explícito de la configuración")
    checks["current_risk_derivation"]=f"{basis}. Freno blando {ref['soft_stop_pct']} %; riesgo de referencia {ref['reference_risk_pct']} %." in current_text
    checks["current_not_authority"]=all(x in current_text for x in ("Todas las monedas y familias.",
        "No acredita capacidad financiera ni autorización de otra posición; la admisión transaccional revalida sus guardas."))
    checks["sector_authority"]=f"Límite configurado SPOT: {ref['sector_limit']} posiciones por sector · Autoridad de la política: {ref['authority']}." in sector_text
    authority_text=("Un sector puede bloquear una entrada aunque exista margen global." if ref["authority"]=="BINDING"
                    else "La política no tiene autoridad vinculante.")
    checks["sector_not_global"]=authority_text in sector_text and "No acredita ocupación actual por sector." in sector_text
    try:
        counts=" · ".join(f"{k.replace('_',' ')}: {n}" for k,n in sorted(ref["blocks"].items()))
        history=(f"Fecha ART {ref['day']} · hasta {clock(cut,year=False)} · Decisiones BUY PAPER con último resultado registrado BLOCKED por límite de concentración: {ref['total_blocks']}. "
                 +(counts+". " if counts else "")+"Fuente: trade_gate_evaluations vinculada a paper_decisions.")
        checks["sector_history_counts_and_cut"]=history in sector_text
    except (AssertionError,TypeError,ValueError,AttributeError,OverflowError):
        checks["sector_history_counts_and_cut"]=False
    checks["sector_history_not_inventory"]="No son posiciones simultáneas ni una prueba de aplicación histórica de la configuración actual." in sector_text
    return checks


def capacity(root,snapshot,lower=None,upper=None):
    """Compare historical receipt and independently witnessed current inventory and sector facts."""
    panel=root.locator("#paper-capacity")
    if panel.count()!=1 or not panel.is_visible():
        return {"matched":False,"checks":{"panel_visible":False}}
    text=norm(panel.inner_text())
    ref=snapshot["capacity"]
    checks={"three_limits":all(label in text for label in ("Tres límites distintos","Lecturas:","Posiciones:","Riesgo y capital:")),
            "no_live_quota_from_history":"no se deduce de los pares frescos" in text,
            "links":all(panel.locator("a[href="+url+"]").count()>=1 for url in ('"/en-vivo/posiciones"','"/riesgo/limites"','"/riesgo/exposicion"'))}
    state=ref["state"]
    if state=="OBSERVED":
        control="control transaccional" if ref["control"]=="LOCKED" else "control preliminar"
        expected=(f"{control} · {clock(ref['as_of'],year=False)} · {ref['total']}/{ref['cap']} posiciones antes del intento "
                  f"(Spot {ref['spot']}, Futuros {ref['futures']}, FCI {ref['funds']}) · margen técnico de ese control "
                  f"{max(0,ref['cap']-ref['total'])}. No acredita el cupo disponible ahora ni una compra autorizada.")
        checks["historical_receipt"]=expected in text
    else:
        message={"ABSENT":"Sin recibo de cupo de posiciones de esta versión en los últimos 24 controles de admisión.",
                 "RELEASE_MISMATCH":"El recibo de cupo de posiciones no acredita la versión instalada.",
                 "INVALID_FORMAT":"El recibo de cupo de posiciones tiene un formato inválido.",
                 "INVALID_FACT":"El recibo de cupo de posiciones no concilia cantidades o reloj."}[state]
        checks["source_gap_explained"]=message in text
    current=panel.locator("#current-position-capacity")
    sector=panel.locator("#sector-position-capacity")
    checks["current_panel_visible"]=current.count()==1 and current.is_visible()
    checks["sector_panel_visible"]=sector.count()==1 and sector.is_visible()
    current_checks={"current_sql_observed":False}
    if checks["current_panel_visible"] and checks["sector_panel_visible"]:
        fields=current.evaluate("""n=>[...n.querySelectorAll('dt')].map(d=>[d.innerText,d.nextElementSibling.innerText])""")
        clocks=current.locator("time[datetime]")
        cut=clocks.first.get_attribute("datetime") if clocks.count()==1 else None
        current_checks=current_capacity_checks(fields,current.inner_text(),cut,sector.inner_text(),
                snapshot.get("current_capacity",{}),lower,upper)
    checks.update(current_checks)
    return {"matched":all(checks.values()),"checks":checks,"receipt_state":state,
            "current_inventory_and_sector_fields_matched":all(current_checks.values()) and checks["current_panel_visible"] and checks["sector_panel_visible"],
            "live_position_quota_certified":False}

# These labels are the operator-facing RC6 contract, not CSS or JS roles.
SIGNAL_RATES=(
    ("Observaciones medidas","Positivas bruto","gross"),
    ("Candidatas medidas bruto","Positivas bruto de candidatas","candidate_gross"),
    ("Con neto modelado","Positivas neto modelado","modeled_net"),
    ("Candidatas con neto modelado","Positivas neto modelado de candidatas","candidate_net"),
)
COST_BASES={
    "FROZEN_VERSIONED_PAPER_COST_CONTRACT":"Contrato PAPER congelado",
    "LEGACY_GENERIC_FAMILY_SENSITIVITY":"Sensibilidad genérica",
    "NATIVE_FROZEN_MULTIPLIER_FEE_SENSITIVITY":"Multiplicador/tarifa nativa congelada",
    "LEGACY_BASIS_NO_VERIFICADO":"Base de costos histórica sin método acreditado",
}

def signal_rows_from_text(visible_rows,body,source):
    """Compare actual visible dialog text to independently re-read labels.
    Return only counts/boolean verdicts, never percentages or raw identities.
    """
    import json
    checks={"source":source.get("status")=="OBSERVED"}
    counts={"rate_fields":0,"denominator_fields":0,"cost_basis_fields":0,"identities":0}
    body=norm(body)
    checks["meaning"]=all(x in body for x in (
        "no cierres de cartera","sensibilidad de costos PAPER y no garantiza un fill",
        "su propio denominador","no son una única tarifa","no son independientes",
        "No comparar con el win rate de cierres PAPER","requieren una muestra independiente"))
    expected=source.get("visible_hot_page",[])
    checks["row_count"]=checks["source"] and len(visible_rows)==len(expected) and len(expected)>0
    if checks["row_count"]:
        for i,(pairs,row) in enumerate(zip(visible_rows,expected,strict=True)):
            prefix=f"row_{i+1}_"
            # A repeated label with contradictory values is a visual defect.
            fields={}
            for label,shown in pairs:
                label,shown=norm(label),norm(shown)
                if label in fields and fields[label]!=shown:
                    checks[prefix+"duplicate_field"]=False
                fields[label]=shown
            ident=fields.get("Identidad exacta","").split(" · ")
            actual_hash=hashlib.sha256(json.dumps(ident,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()
            checks[prefix+"identity"]=(len(ident)==5 and actual_hash==row["identity_sha256"]
                and fields.get("Familia")==row["family"] and fields.get("Moneda")==row["currency"]
                and fields.get("Estrategia")==row["strategy"] and fields.get("Variante")==row["variant"]
                and fields.get("Variante de cohorte")==row["variant"]
                and fields.get("Horizonte (s)")==money(row["horizon_seconds"])
                and fields.get("Hora de entrada ART")==str(row["entry_hour_art"])
                and fields.get("Generación")==source["generation_id"])
            counts["identities"]+=1
            checks[prefix+"distinct_and_censored"]=(fields.get("Entradas de mercado distintas")==money(row["distinct_market_inputs"],decimals=0)
                and fields.get("Trayectorias censuradas")==money(row["path_censored"],decimals=0))
            for denominator,rate,keyname in SIGNAL_RATES:
                n=row[keyname+"_positive"]; d=row[keyname+"_denominator"]
                correct=type(n) is int and type(d) is int and 0<=n<=d
                checks[prefix+keyname+"_denominator"]=correct and fields.get(denominator)==money(d,decimals=0)
                shown=fields.get(rate,"")
                checks[prefix+keyname+"_rate"]=correct and (
                    shown==money(Decimal(n)*100/Decimal(d))+" %" if d else
                    "Sin observaciones medidas en este denominador."==shown)
                counts["rate_fields"]+=1
                counts["denominator_fields"]+=1
            vals=row.get("net_cost_basis_counts")
            candidates=row.get("net_candidate_cost_basis_counts")
            def valid(value,den):
                return (isinstance(value,dict) and set(value)<=set(COST_BASES)
                        and all(type(n) is int and n>0 for n in value.values()) and sum(value.values())==den)
            valid_bases=(valid(vals,row["modeled_net_denominator"]) and valid(candidates,row["candidate_net_denominator"])
                         and all(n<=vals.get(k,0) for k,n in candidates.items()))
            expected_basis=("; ".join(f"{COST_BASES[k]}: {n} (candidatas: {candidates.get(k,0)})" for k,n in sorted(vals.items()))
                if valid_bases and vals else "Sin neto medido")
            checks[prefix+"cost_bases"]=valid_bases and fields.get("Bases de costo y denominadores")==expected_basis
            counts["cost_basis_fields"]+=1
    from semantic_audit_status import signal_scope
    result={"matched":all(checks.values()),"checks":checks,**counts,"rows_expected":len(expected),
            "rows_observed":len(visible_rows),"source_generation":source.get("generation_id"),"source_state":source.get("status")}
    result.update(signal_scope(source,result))
    return result

def rendered_signal_generation(item,expected_rows):
    """Exactly one generation tick per rendered first-page row; no CURRENT inference."""
    if not expected_rows:
        return None
    dialogs={d["target"]:d["content"]["fields"] for d in item["dialogs"]}
    generations=[]
    for target in expected_rows:
        pairs=dialogs.get(target,[])
        values=[norm(v) for k,v in pairs if norm(k)=="Generación"]
        if len(values)!=1 or re.fullmatch(r"[0-9a-f]{64}",values[0]) is None:
            return None
        generations.extend(values)
    return generations[0] if len(set(generations))==1 else None


def signals(item,expected_rows,source):
    dialogs={d["target"]:d["content"]["fields"] for d in item["dialogs"]}
    # Preserve exact rendered order; compare only actual row-target details,
    # not the separate technical "Estado de lectura" detail control.
    visible=[dialogs[target] for target in expected_rows if target in dialogs]
    return signal_rows_from_text(visible,item["surface"]["text"],source)


def dialog_fields(item):
    """Only fields that were actually displayed after opening each detail."""
    return [{norm(k):norm(v) for k,v in d["content"]["fields"]} for d in item["dialogs"]]


def family_scope_text(panel,body,dialogs,cards,snapshot,path):
    """Verify visible reference namespace counts and all 10 PAPER catalog rows against SQL."""
    expected=snapshot["catalog"]
    checks={"reference_panel":panel.get("title")=="Referencias SHADOW fuera de las 10 familias PAPER",
            "reference_disclaimer":"Estos inventarios no otorgan admisión ni se suman a las variantes de ejecución PAPER." in norm(panel.get("text",""))}
    labels_expected={tuple(row["labels"]):(f,row["n"]) for f,row in expected["reference"].items()}
    actual=set()
    for li in panel.get("items",[]):
        try:
            labels=tuple(norm(label) for label,href in li["links"])
            family,n=labels_expected[labels]
            assert labels not in actual
            actual.add(labels)
            assert all(urlsplit(href).path=="/instrumentos" and parse_qs(urlsplit(href).query)=={"family":[label]}
                       for label,href in li["links"])
            assert f" · {n} variantes del inventario." in norm(li["text"])
            assert "SHADOW" in li["text"] and "sin admisión PAPER" in li["text"]
        except (AssertionError,KeyError,TypeError,ValueError):
            checks["invalid_reference"]=False
    checks["reference_denominator"]=actual==set(labels_expected) and len(panel.get("items",[]))==len(labels_expected)
    observed={}
    for fields in dialogs:
        family=fields.get("Familia")
        n=fields.get("Variantes en catálogo")
        if family is None or n is None:
            continue
        if family in observed or family not in expected["paper"]:
            checks["paper_duplicate_or_wrong_scope"]=False
        observed[family]=fields
    checks["paper_family_denominator"]=set(observed)==set(expected["paper"])
    for family,row in expected["paper"].items():
        fields=observed.get(family,{})
        ready_label="Aptas según el registro original" if path=="/universo" else "Aptas en el registro de catálogo"
        checks[f"paper_{family}"]=(fields.get("Variantes en catálogo")==money(row["n"],decimals=0)
                                    and fields.get(ready_label)==money(row["ready"],decimals=0))
    if path=="/universo":
        total=sum(row["n"] for row in expected["paper"].values())
        checks["physical_total"]=[v for t,v,_ in cards if t=="Inventario físico por familia"]==[money(total,decimals=0)]
        checks["all_registry_not_admission"]="catálogo completo, no admisión PAPER" in norm(body)
    elif path=="/universo/familias":
        checks["coverage_not_activity"]=("Cobertura PAPER por familia · catálogo y escáner" in norm(body)
            and "son universos con relojes propios" in norm(body)
            and "no admisión ni ejecución PAPER" in norm(body)
            and "Motivo observado del corte" not in norm(body))
        required={"Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos", "Corte del escáner", "Último inventario de origen", "Evaluación original de candidatos"}
        checks["coverage_clock_and_count_fields"]=all(required<=set(fields) and "Motivo observado del corte" not in fields
            for fields in observed.values())
        for family,row in expected["paper"].items():
            checks[f"ledger_{family}"]=observed.get(family,{}).get("Variantes en el registro de aptitud")==money(row["ledger"],decimals=0)
    else:
        checks["sampled_motive"]=("Motivo observado del corte" in norm(body) or any("Motivo observado del corte" in fields for fields in dialogs)) and "muestra de hasta 256 registros del ciclo" in norm(body) and "no es la causa de toda la familia" in norm(body)
    return {"matched":all(checks.values()),"checks":checks,"paper_families":len(observed),"reference_families":len(actual)}


def family_scope(root,item,snapshot,path):
    panel=root.evaluate("""n => {const matches=[...n.querySelectorAll('section.panel')].filter(s=>s.getClientRects().length &&
      s.querySelector(':scope > h2')?.innerText==='Referencias SHADOW fuera de las 10 familias PAPER');
      if(matches.length!==1)return {};
      const s=matches[0];return {title:s.querySelector('h2').innerText,text:s.innerText,items:[...s.querySelectorAll('li')].map(li=>({
      text:li.innerText,links:[...li.querySelectorAll('a')].map(a=>[a.innerText,a.getAttribute('href')])}))};}""")
    return family_scope_text(panel,item["surface"]["text"],dialog_fields(item),extract_cards(root),snapshot,path)



def trader_navigation_text(path, body, surface, dialogs):
    """Visible source/UX assertions, not independent market or ledger proof."""
    from semantic_scope import PAPER_SELECTION_ROUTES
    body=norm(body)
    title=surface["title"]
    columns=surface["columns"]
    links=[tuple(pair) for pair in surface["links"]]
    n=surface["rows"]
    checks={}
    if path in PAPER_SELECTION_ROUTES:
        sources=[norm(line) for line in surface["sources"]]
        checks["paper_selection_source_label"]=any("Fuente: operational-selection.json.gz · selección operativa PAPER" in line for line in sources)
        checks["no_shadow_fallback"]=not any("Fuente: CURRENT.json · laboratorio SHADOW" in line for line in sources)
    elif path=="/universo/familias":
        checks["coverage_not_activity"]=(title=="Cobertura PAPER por familia · catálogo y escáner"
            and "Motivo observado del corte" not in columns and "Estado PAPER" not in columns)
        expected={"Variantes en catálogo", "Variantes en el registro de aptitud", "Aptas en el registro de catálogo",
                  "Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos"}
        checks["coverage_columns"]=expected<=set(columns)
        for label,href in (("Ver seguimiento PAPER por familia","/trading"),
            ("Ver observación SHADOW","/trading?family_view=shadow"),
            ("Resultados SHADOW por familia","/trading?family_view=motores"),
            ("Fuentes por familia","/trading?family_view=fuentes")):
            checks["single_"+label]=(links.count((label,href))==1)
    elif path=="/riesgo/liquidez":
        expected={"Liquidez de salida observada","Cantidad remanente verificada","Profundidad del lado de salida",
                  "Precio de salida observado","Reloj del libro de salida","Supervisor de salida"}
        checks["exit_liquidity_not_position_duplicate"]=(title=="Liquidez de salida de posiciones PAPER · libro spot"
            and expected<=set(columns) and "Cantidad original" not in columns and "Ganancia/pérdida PAPER" not in columns)
        checks["quote_not_guaranteed_fill"]=("su unidad puede diferir de la del lote" in body
            and "no acredita capacidad de cerrar todo el remanente ni continuidad de ejecución" in body)
        checks["capacity_reservation_owner"]=links.count(("Consultar reserva y prioridad de lecturas de salida","/en-vivo/capacidad"))==1
        # Actual row dialogs, not the separate technical reading-status dialog.
        visible=[d for d in dialogs if "Instrumento" in d]
        detail=expected | {"Unidad contractual", "Recepción del libro de salida", "Última supervisión", "Cobertura y lado de los libros"}
        checks["visible_exit_detail_fields"]=len(visible)==n and all(detail<=set(d) for d in visible)
    elif path=="/riesgo/pnl":
        checks["realized_pnl_menu"]=(surface["menu"]=="P&L realizado" and title=="PnL por moneda · cierres PAPER")
        checks["not_mislabeled_drawdown"]=("Drawdown" not in columns and all("Drawdown" not in fields for fields in dialogs)
            and "El resultado de cierres no es drawdown patrimonial." in body)
        checks["patrimonial_drawdown_owner"]=links.count(("Consultar drawdown de cartera PAPER ARS · Rendimiento real",
            "/analitica/contrafactuales?channel=rendimiento"))==1
    else:
        raise ValueError("TRADER_NAV_SCOPE_NOT_MAPPED")
    checks["no_duplicate_column_labels"]=len(columns)==len(set(columns))
    return {"matched":all(checks.values()),"checks":checks,"row_samples":n,"independent_source_verified":False}


def trader_navigation_scope(root,item,path):
    # Keep raw DOM local. Even on tablet, the generic dialog witness proves
    # secondary columns appear in the opened detail; compare their contracts here.
    surface=root.evaluate("""n => {const t=n.querySelector('#main-table');
       return {title:t?.querySelector('caption')?.textContent.trim()||'',
       columns:[...(t?.querySelectorAll('thead th')||[])].map(e=>e.textContent.trim()),
       rows:t?.querySelectorAll('tr[data-row]').length||0,
       sources:[...n.querySelectorAll('#main-table-panel .source-line')].filter(e=>e.getClientRects().length).map(e=>e.innerText),
       menu:document.querySelector('.subnav a[aria-current="page"]')?.innerText.trim()||'',
       links:[...n.querySelectorAll('a[href]')].filter(e=>e.getClientRects().length&&!e.closest('dialog:not([open])')).map(a=>[a.innerText.trim(),a.getAttribute('href')])};}""")
    return trader_navigation_text(path,item["surface"]["text"],surface,dialog_fields(item))


def performance_scope_text(body,dialogs,snapshot):
    body=norm(body)
    checks={"version_label":"Versión del motor" in body or any("Versión del motor" in fields for fields in dialogs),
            "liquidity_not_edge":"El agregado por familia y versión del motor incluye todos los resultados, también los de pruebas de liquidez." in body
              and "No es una medición de ventaja económica por objetivo de estrategia." in body}
    groups={(r["currency"],r["family"],r["strategy"]):r for r in snapshot["latest"]["groups"]}
    actual=set()
    for fields in dialogs:
        if "Versión del motor" not in fields: continue
        identity=(fields.get("Moneda"),fields.get("Familia"),key(fields["Versión del motor"]))
        ref=groups.get(identity)
        if ref is None or identity in actual:
            checks["invalid_group"]=False
            continue
        actual.add(identity)
        cur=ref["currency"]
        net=money(ref["net"],cur)
        sign=Decimal(ref["net"])
        accessible=("Resultado positivo: " if sign>0 else "Resultado negativo: " if sign<0 else "Resultado neutro: ")
        if (fields.get("Cierres")!=money(ref["n"],decimals=0)
            or fields.get("PnL neto") not in (net,accessible+net)
            or fields.get("Costos")!=money(ref["fees"],cur)
            or fields.get("Win rate")!=money(100*ref["wins"]/ref["n"])+" %"):
            checks["groups_amounts"]=False
    checks["visible_group_count"]=len(actual)==min(10,len(groups))
    return {"matched":all(checks.values()),"checks":checks,"visible_groups":len(actual),"all_groups":len(groups)}


def fi_detail_scope(item):
    """Semantic claim only; never credit a model as an OOS result from visible text."""
    observed=invalid=0
    for fields in dialog_fields(item):
        state=fields.get("Alcance económico acreditado")
        if state!="Prueba de liquidez PAPER":
            continue
        observed+=1
        if ("sin pronóstico de ganancia" not in fields.get("Objetivo de la admisión","")
            or "Neto al bid registrado · escenario, no cierre" not in fields
            or "sin pronóstico de ganancia" not in fields.get("Economía prevista en la entrada","")):
            invalid+=1
    return {"matched":not invalid,"scope":"VISIBLE_TEXT_ONLY","liquidity_receipts_visible":observed,
            "contradictions":invalid,"sample_state":"OBSERVED" if observed else "NO_VISIBLE_SAMPLE"}


def table_detail_expectations(root):
    """Enumerate actual table rows/buttons before opening, per visible table."""
    return root.evaluate("""n=>{const covered=e=>{
       for(let p=e.parentElement;p;p=p.parentElement){
         if(p.tagName==='DETAILS'&&!p.open){
           const summary=[...p.children].find(c=>c.tagName==='SUMMARY');
           if(!summary||!summary.contains(e))return true;
         }
       }
       return false;
     };
     const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible'
     && !e.closest('dialog:not([open])') && !e.closest('[hidden]') && !covered(e);
     return [...n.querySelectorAll('table')].filter(visible).map(table=>({
       rows:[...table.querySelectorAll(':scope > tbody > tr[data-row=true]')].filter(visible).map((tr,index)=>{
         const buttons=[...tr.querySelectorAll('button[data-detail-dialog]')].filter(visible);
         const values=[...tr.querySelectorAll(':scope > td[data-label]:not([data-label="Detalle"])')].filter(visible)
           .map(c=>[c.dataset.label,c.innerText]);
         return {index:index+1,buttons:buttons.map(b=>({target:b.getAttribute('aria-controls'),label:b.innerText})),values};
       })
     }));}""")


def detail_title_and_table_coverage(tables,item):
    """Audit every successfully opened title, and first ten actual rows per table.
    No raw headings, titles, tickers or fields leave RAM.
    """
    details=item["dialogs"]
    by_target={d["target"]:d for d in details}
    title_bad=title_count=table_bad=identity_bad=bound_identities=generic_titles=0
    required=observed=static_tables=0
    if len(by_target)!=len(details):
        title_bad+=1
    for d in details:
        title_count+=1
        if not norm(d.get("title")) or norm(d.get("title"))!=norm(d.get("label")):
            title_bad+=1
    per_table=[]
    visited=set()
    for table in tables:
        rows=table["rows"]
        if not rows:
            static_tables+=1
        req=got=0
        for row in rows[:10]:
            req+=1
            buttons=row["buttons"]
            if len(buttons)!=1:
                table_bad+=1
                continue
            target=buttons[0]["target"]
            if not target or target in visited:
                table_bad+=1
                continue
            visited.add(target)
            d=by_target.get(target)
            if d is None:
                table_bad+=1
                continue
            got+=1
            label,title=norm(buttons[0]["label"]),norm(d.get("title"))
            if title!=label:
                table_bad+=1
            # Direct row fields must still be the same actual rendered text.
            facts={(norm(k),norm(v)) for k,v in d["content"]["fields"]}
            if not row["values"] or not all((norm(k),norm(v)) in facts for k,v in row["values"]):
                table_bad+=1
            # Product generic title includes a local row ordinal. When it also
            # carries an identity, require its exact visible context, not an
            # arbitrary match against the entire document. Custom "Ver
            # evidencia" labels identify a ticker/decision by name.
            standard=re.fullmatch(r"Detalle fila (\d+)(?: · (.+))?",title)
            custom=re.fullmatch(r"Ver evidencia (.+) · (\d+)",title)
            name=None
            if standard:
                if int(standard[1])!=row["index"]:
                    identity_bad+=1
                name=standard[2]
            elif custom:
                name=custom[1] if custom[1]!="de decisión" else None
            else:
                # All other custom titles are checked exactly against the
                # clicked button plus that row's complete visible fields.
                generic_titles+=1
            if name:
                candidates=[norm(v) for _,v in row["values"]]+[v for _,v in facts]
                # Exact named fields, explicit decorated identity components,
                # and the same validated date prefix in a visible clock.
                tokens={part.strip() for value in candidates for part in value.split(" · ")}
                date_match=False
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}",name):
                    try:
                        date_display=datetime.fromisoformat(name).strftime("%d/%m/%Y")
                        date_match=any(v.startswith(date_display+" ") or v==date_display for v in candidates)
                    except ValueError:
                        pass
                if name in candidates or name in tokens or date_match:
                    bound_identities+=1
                else:
                    # A generic source ID not displayed in a field does not
                    # prove identity. Report separately; don't infer it.
                    identity_bad+=1
            elif standard or custom:
                generic_titles+=1
        required+=req
        observed+=got
        per_table.append({"visible_rows":len(rows),"first_page_required":req,"first_page_opened":got})
    return {"matched":not(title_bad or table_bad or identity_bad) and required==observed,
            "titles_compared":title_count,"title_mismatch":title_bad,
            "named_titles_bound":bound_identities,"named_title_mismatch":identity_bad,
            "generic_titles":generic_titles,"tables":len(tables),"tables_without_data_rows":static_tables,
            "table_first10_required":required,"table_first10_opened":observed,
            "table_mismatch":table_bad,"per_table":per_table}


def ledger_row_witness(item,expected_rows,snapshot,path,query=""):
    """Source compare first-page detail values only when canonical filter scope matches.
    An independently read empty ledger is a proven zero, not a synthetic PASS.
    """
    from urllib.parse import parse_qs
    filters=parse_qs(query,keep_blank_values=True)
    # An explicit default empty filter or offset 0 doesn't change the SQL.
    if any(any(v not in (("","0") if k=="offset" else ("",)) for v in vals) or k not in
           {"q","family","market","currency","strategy","settlement","desde","hasta","offset"}
           for k,vals in filters.items()):
        return {"matched":False,"state":"SOURCE_FILTER_SCOPE_UNVERIFIED","rows_compared":0,"checks":{"canonical_filter":False}}
    dialogs={d["target"]:d["content"]["fields"] for d in item["dialogs"]}
    rows=[]
    for target in expected_rows:
        if target not in dialogs:
            continue
        fields={}
        for label,val in dialogs[target]:
            fields.setdefault(norm(label),norm(val))
        rows.append(fields)
    scopes={"/en-vivo/posiciones":"open","/en-vivo/cierres":"today","/analitica/salidas":"all"}
    expected=snapshot["decision_rows"] if path=="/en-vivo/decisiones" else snapshot["position_rows"][scopes[path]]
    checks={"row_count":len(rows)==len(expected)}
    # Explicitly require the successful empty-table message, never count an
    # unavailable-source or filtered-out error as a proven empty ledger.
    if not expected:
        body=norm(item["surface"]["text"])
        checks["empty_message"]=("Sin registros en este scope." in body and "AVAILABLE" in body)
    source_fields_compared=0
    rendered_provenance_fields=0
    reason_scope_gaps=0
    if path=="/en-vivo/decisiones":
        body=norm(item["surface"]["text"])
        checks["record_origin_distinct_from_quote_provenance"]=(
            "El origen del registro identifica el productor declarado al conservar la decisión;" in body
            and "la fuente de identidad y cotización identifica los recibos que acreditan esos datos o sólo el registro si faltan." in body)
    def amount(text,raw,currency=""):
        predicted=money(raw,currency)
        n=Decimal(raw)
        accessible="Resultado positivo: " if n>0 else "Resultado negativo: " if n<0 else "Resultado neutro: "
        return text in (predicted,accessible+predicted)
    if checks["row_count"]:
        for i,(row,ref) in enumerate(zip(rows,expected,strict=True)):
            prefix=f"row_{i+1}_"
            if path=="/en-vivo/decisiones":
                checks[prefix+"keys"]=(key(row.get("ID de evidencia",""))==ref["key"]
                    and key(row.get("Instrumento",""))==ref["symbol"] and key(row.get("Estrategia",""))==ref["strategy"])
                checks[prefix+"clock"]=row.get("Decisión")==clock(ref["at"])
                checks[prefix+"action"]=row.get("Acción PAPER") in (ref["action"],"· "+ref["action"],"✓ "+ref["action"],"! "+ref["action"])
                # The raw SQL source is the recorded origin, not the
                # derived quote/dataset provenance in decision_terms.
                checks[prefix+"record_origin"]=row.get("Origen del registro de decisión")==ref["record_origin"]
                checks[prefix+"rendered_quote_provenance"]=row.get("Fuente de identidad y cotización") in {
                    "paper_decisions","paper_decisions (recibo en conflicto)",
                    "paper_decisions + decision_evidence_snapshots","paper_decisions + paper_causal_decision_freezes"}
                rendered_provenance_fields+=1
                source_fields_compared+=6
                if ref.get("reason"):
                    checks[prefix+"reason"]=key(row.get("Motivo registrado",""))==ref["reason"]
                    source_fields_compared+=1
                else:
                    reason_scope_gaps+=1
                continue
            cur=ref["currency"]
            checks[prefix+"identity"]=(key(row.get("Instrumento",row.get("Ticker","")))==ref["symbol"]
                and row.get("Familia")==ref["family"] and row.get("Moneda")==cur
                and row.get("Mercado")==ref["market"] and row.get("Settlement")==ref["settlement"])
            checks[prefix+"source"]=row.get("Fuente")=="PRODUCTION_PAPER"
            source_fields_compared+=6
            if path=="/en-vivo/posiciones":
                checks[prefix+"clock"]=row.get("Apertura")==clock(ref["opened"])
                checks[prefix+"version"]=key(row.get("Estrategia",""))==ref["strategy"]
                checks[prefix+"quantity"]=amount(row.get("Cantidad original"),ref["quantity"])
                checks[prefix+"entry_price"]=amount(row.get("Precio de entrada"),ref["entry_price"],cur)
                checks[prefix+"entry_fee"]=amount(row.get("Costos de entrada pagados"),ref["entry_cost"],cur)
                source_fields_compared+=5
            else:
                label="Cierre" if path=="/en-vivo/cierres" else "Cierre ART"
                checks[prefix+"clock"]=row.get(label)==clock(ref["closed"])
                checks[prefix+"net"]=amount(row.get("PnL neto"),ref["net"],cur)
                checks[prefix+"gross"]=amount(row.get("PnL bruto"),ref["gross"],cur)
                checks[prefix+"entry_cost"]=amount(row.get("Costo de entrada"),ref["entry_cost"],cur)
                checks[prefix+"exit_cost"]=amount(row.get("Costo de salida"),ref["exit_cost"],cur)
                checks[prefix+"close_reason"]=key(row.get("Código del asiento de cierre",""))==ref["reason"]
                source_fields_compared+=6
                if path=="/en-vivo/cierres":
                    checks[prefix+"opened"]=row.get("Apertura")==clock(ref["opened"])
                    checks[prefix+"version"]=key(row.get("Estrategia",""))==ref["strategy"]
                    source_fields_compared+=2
    return {"matched":all(checks.values()),"checks":checks,"rows_expected":len(expected),"rows_compared":len(rows),
            "source_fields_compared":source_fields_compared,"rendered_provenance_fields":rendered_provenance_fields,
            "reason_scope_gaps":reason_scope_gaps,
            "state":"OBSERVED" if expected else "EMPTY_SQL_CONFIRMED",
            "scope":"PERSISTED_VISIBLE_LEDGER_FIELDS_NOT_LIVE_MARK_OR_PROVIDER_BOOK"}

